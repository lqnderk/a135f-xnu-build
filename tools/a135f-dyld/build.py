"""Build the signed v0.5 fixture with LLVM and its Mach-O linker."""

import argparse
import os
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
COMMON = HERE.parent / "a135f-dynamic"
sys.path.insert(0, str(COMMON))
from wrap_loader import load_mkinit, sign_strict, wrap


def build(out, mkinit, llvm):
    out.mkdir(parents=True, exist_ok=True)
    extension = ".exe" if os.name == "nt" else ""
    clang = str(llvm / f"clang{extension}")
    ld = str(llvm / f"ld.lld{extension}")
    target = ["-arch", "arm64", "-platform_version", "ios", "16.0", "16.0", "-adhoc_codesign"]

    def compile(source, obj, *options):
        subprocess.run([clang, "--target=arm64-apple-ios16.0", "-Os", "-Wall", "-Wextra",
                        "-Werror", "-ffreestanding", "-fno-stack-protector", "-fno-unwind-tables",
                        "-fno-asynchronous-unwind-tables", *options, "-c", source,
                        "-o", out / obj], check=True)

    def link(name, *options):
        subprocess.run([ld, "-flavor", "darwin", *target, "-o", out / name, *options], check=True)

    for role in ("leaf", "middle", "app"):
        compile(HERE / "probe.c", f"{role}.o", f"-D{role.upper()}")
    chains = ["-fixup_chains", "-init_offsets"]
    leaf = "liba135fleaf.dylib"
    middle = "liba135fprobe.dylib"
    for role, name, deps in (("leaf", leaf, []), ("middle", middle, [out / leaf])):
        link(name, *chains, "-dylib", "-install_name", f"/usr/lib/{name}", out / f"{role}.o", *deps)
    link("a135f-probe", *chains, "-e", "_main", out / "app.o", out / middle)
    for name in (leaf, middle, "a135f-probe"):
        path = out / name
        path.write_bytes(sign_strict(path.read_bytes()))

    compile(COMMON / "probe-init.S", "probe-init.o")
    compile(COMMON / "loader-entry.S", "loader-entry.o")
    compile(HERE / "loader.c", "loader.o")
    link("loader.tmp", "-no_fixup_chains", "-headerpad", "0x400", "-e", "_start",
         out / "loader-entry.o", out / "loader.o")
    if mkinit:
        helpers = load_mkinit(mkinit)
        (out / "dyld").write_bytes(wrap((out / "loader.tmp").read_bytes(), helpers))
        (out / "probe-init").write_bytes(sign_strict(helpers.build((out / "probe-init.o").read_bytes())))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("mkinit", type=Path, nargs="?", help="Omit to build only linked Mach-O files")
    parser.add_argument("--llvm", type=Path, required=True)
    args = parser.parse_args()
    build(args.out, args.mkinit, args.llvm)
