"""Verify v0.4 framebuffer diagnostics in the isolated A135F XNU test guest."""

import argparse
from pathlib import Path
import struct
import sys


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "out" / "a135f-v0.3-first-userspace"))
import verify_userspace as vm


LABELS = ("DYLD", "DYER", "MACH", "CSLD", "CSOF", "CSPG", "DSIG", "DMAP",
          "DUID", "DPID", "DRET")
BACKGROUND = 0xff164770


def decode(screen, font):
    font = bytes(font)
    def pixel(x, y):
        return struct.unpack_from("<I", screen, (vm.WIDTH * y + x) * 4)[0]

    fields = {}
    glyphs = {font[ord(c) * 16:ord(c) * 16 + 16]: c for c in "0123456789ABCDEF"}
    for index, label in enumerate(LABELS, start=10):
        x = 416 if index % 2 else 32
        y = 1480 + 36 * (index // 2)
        if pixel(x, y) not in (BACKGROUND, 0xffffffff):
            continue
        value = ""
        for i in range(20):
            left = x + i * 16
            glyph = bytes(sum((pixel(left + c * 2, y + r * 2) == 0xffffffff) << c
                              for c in range(8)) for r in range(16))
            if i < 4:
                letter = ord(label[i])
                assert glyph == font[letter * 16:letter * 16 + 16], label
                continue
            value += glyphs[glyph]
        fields[label] = int(value, 16)
    return fields


def check_fields(fields, tamper):
    for label, value in fields.items():
        print(f"{label}={value:016X}")
    if tamper in ("Main", "Dylinker"):
        assert fields["MACH"] != 0 and fields["CSOF"] == 0, fields
        assert "DSIG" not in fields and "DRET" not in fields, fields
        if tamper == "Dylinker":
            assert fields["DYLD"] == 3 and fields["DYER"] != 0, fields
        return
    expected = {"DYLD": 2, "DYER": 0, "MACH": 0, "CSLD": 0, "DSIG": 0, "DUID": 65534}
    assert all(fields[label] == value for label, value in expected.items()), fields
    assert fields["DMAP"] > 0x100000000 and fields["DMAP"] % 0x4000 == 0, fields
    if tamper == "Library":
        assert fields["CSPG"] == fields["DMAP"] + 0x4000, fields
        assert "DPID" not in fields and "DRET" not in fields, fields
    else:
        assert fields["DPID"] > 1 and fields["DRET"] == 0, fields
        assert "CSOF" not in fields and "CSPG" not in fields, fields


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("qemu", "nm", "kernel", "payload", "ramdisk", "output"):
        parser.add_argument(name, type=lambda s: Path(s).resolve())
    parser.add_argument("--tamper", choices=("None", "Main", "Dylinker", "Library"), default="None")
    args = parser.parse_args()
    args.output.mkdir()
    names = vm.symbols(args.nm, args.kernel)
    base, font, pc = vm.fixtures(args.output, args.kernel.read_bytes(), args.payload.read_bytes(),
                                 names, None, True, None, args.ramdisk.read_bytes())
    vm.SCANOUT_BYTES = vm.WIDTH * 4 * 1880
    console = (names["_sweet_log_total"], names["_sweet_log_ring"])
    screen = vm.snapshot(args.qemu, args.output, base, runtime=15, console=console)
    vm.check_scanout(screen, font, pc, False, None, None, None)
    check_fields(decode(screen, font), args.tamper)


if __name__ == "__main__":
    main()
