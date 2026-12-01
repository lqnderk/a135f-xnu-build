"""Exercise the v0.5 fixture on the v0.4 XNU kernel inside offline Cortex-A55 QEMU."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools" / "a135f-dynamic"))
from mkfixture import image
from verify_pc_guest import check_fields, decode, vm

NAMES = ("probe-init", "a135f-probe", "liba135fprobe.dylib", "dyld", "liba135fleaf.dylib")
CMDLINE = ("debug=0xc serial=3 cpus=1 keepsyms=1 -v rd=md0 launchdsuffix=release "
           "a135f_firstuser=1 a135f_dynamic_diag=1 cs_debug=1")


def run(args, label, tamper=None, *, missing_leaf=False):
    output = args.output / label
    guest = output / "guest"
    guest.mkdir(parents=True)
    blobs = [(args.fixture / name).read_bytes() for name in NAMES]
    if missing_leaf:
        blobs[4] = None
    if tamper is not None:
        at = 0x4000 if tamper in (2, 4) else 0x800
        blob = bytearray(blobs[tamper])
        blob[at] ^= 0x20
        blobs[tamper] = blob
    disk = output / "root.img"
    disk.write_bytes(image(*blobs))
    payload = output / "kernel.payload"
    with (output / "packing.log").open("w") as log:
        subprocess.run([sys.executable, args.mkpayload, args.kernel, args.adt, payload,
                        "--ramdisk", disk, "--cmdline", CMDLINE], check=True, stdout=log)
    names = vm.symbols(args.nm, args.kernel)
    base, font, pc = vm.fixtures(guest, args.kernel.read_bytes(), payload.read_bytes(), names,
                                 None, True, None, disk.read_bytes())
    screen = vm.snapshot(args.qemu, guest, base, runtime=15,
                         console=(names["_sweet_log_total"], names["_sweet_log_ring"]))
    vm.check_scanout(screen, font, pc, False, None, None, None)
    fields = decode(screen, font)
    console = (guest / "kernel-console.txt").read_text(encoding="utf-8")
    evidence = list(dict.fromkeys(re.findall(
        r"(?m)hfs: mounted .+|V05.*|DYNAMIC.*|CODE SIGNING:.*|CRASH a135f-probe.*", console)))
    (output / "result.log").write_text(
        "\n".join([*(f"{key}={value:016X}" for key, value in fields.items()), *evidence]) + "\n",
        encoding="utf-8")
    slides = {role: int(value, 16) for role, value in
              re.findall(r"^V05 (main|middle|leaf) slide=([\da-f]{16})$", console, re.M)}
    if missing_leaf:
        assert fields["DYLD"] == 2 and fields["DRET"] == 0x44, fields
        assert "V05 FAIL leaf signature or mapping" in console and "V05 PASS" not in console
        assert "DPID" not in fields
    elif tamper is None:
        check_fields(fields, "None")
        assert slides.keys() == {"main", "middle", "leaf"} and all(
            slide and slide % 0x4000 == 0 for slide in slides.values()), slides
        assert "V05 PASS bind/rebase; leaf, middle, app initializers; EL0 getuid/getpid" in console
        assert "DYNAMIC: PID 1 reaped child with exit status 0" in console
    else:
        assert "V05 PASS" not in console and "DRET" not in fields
        assert re.search(r"CODE SIGNING:.*actual \[.* != expected \[", console)
        if tamper in (2, 4):
            role = "middle" if tamper == 2 else "leaf"
            assert fields["CSPG"] == slides[role] + 0x4000, fields
            assert re.search(r"rejecting invalid page[^\r\n]*/usr/lib/" + re.escape(NAMES[tamper]), console)
            assert "CRASH a135f-probe reason ns 3 code 0x2" in console
        else:
            check_fields(fields, "Main" if tamper == 1 else "Dylinker")
            assert re.search(r"invalid initial page.*tainted:1", console)
    print(f"{label}: verified")
    return slides


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for argument in ("fixture", "output", "kernel", "adt", "mkpayload", "qemu", "nm"):
        parser.add_argument(argument, type=lambda s: Path(s).resolve())
    args = parser.parse_args()
    vm.SCANOUT_BYTES = vm.WIDTH * 4 * 1880
    cases = (("aslr-1", None), ("aslr-2", None), ("changed-app", 1),
             ("changed-loader", 3), ("changed-middle", 2), ("changed-leaf", 4))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(run, args, label, tamper) for label, tamper in cases]
        results.append(pool.submit(run, args, "missing-leaf", missing_leaf=True))
        first, second, *_ = [result.result() for result in results]
    assert all(first[role] != second[role] for role in first), (first, second)
    print("Distinct ASLR slides confirmed for all three images.")
