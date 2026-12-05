"""Build Apple's open-source libplatform_dyld.a for ARM64 iPhoneOS.

Apple's open-source libplatform-292.120.1.0.1 omits its Xcode project file while
publishing the complete source tree and xcconfig settings. This script compiles
the ARM64 and generic sources using the upstream dyld variant definitions and
archives them into libplatform_dyld.a with Apple's libtool.
"""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys


# Upstream libplatform.xcconfig dyld variant settings:
# GCC_PREPROCESSOR_DEFINITIONS_dyld = VARIANT_DYLD=1 VARIANT_NO_RESOLVERS=1 VARIANT_STATIC=1
# OSATOMIC_PREPROCESSOR_DEFINITIONS = OSATOMIC_USE_INLINED=0 OSATOMIC_DEPRECATED=0 OSSPINLOCK_USE_INLINED=1 OS_UNFAIR_LOCK_INLINE=0
DYLD_DEFINES = (
    "-D_FORTIFY_SOURCE=0",
    "-DVARIANT_DYLD=1",
    "-DVARIANT_NO_RESOLVERS=1",
    "-DVARIANT_STATIC=1",
    "-DOSATOMIC_USE_INLINED=0",
    "-DOSATOMIC_DEPRECATED=0",
    "-DOSSPINLOCK_USE_INLINED=1",
    "-DOS_UNFAIR_LOCK_INLINE=0",
)

# Files required for dyld's static bootstrap subset (simple, os, atomics,
# cachecontrol, string, setjmp). Exclude init.c (libSystem initializer) and
# ucontext/sigaction/asl which depend on full libSystem/ASL runtime.
DYLD_SOURCES = (
    # simple (_simple_salloc, _simple_vsprintf, _simple_vdprintf, _simple_getenv, ...)
    "src/simple/getenv.c",
    "src/simple/string_io.c",
    # os (os_unfair_lock_*, _os_once, _os_alloc_once, os_semaphore)
    "src/os/alloc_once.c",
    "src/os/atomic.c",
    "src/os/lock.c",
    "src/os/semaphore.c",
    # atomics (OSAtomic*, OSMemoryBarrier)
    "src/atomics/arm64/OSAtomic.c",
    "src/atomics/init.c",
    # cachecontrol (sys_icache_invalidate, sys_dcache_flush)
    "src/cachecontrol/arm64/cache.s",
    "src/cachecontrol/generic/cache.c",
    # string (bzero, memcpy, memmove, strcmp, strlen, strlcpy, ...)
    "src/string/generic/bzero.c",
    "src/string/generic/ffsll.c",
    "src/string/generic/flsll.c",
    "src/string/generic/memccpy.c",
    "src/string/generic/memchr.c",
    "src/string/generic/memcmp.c",
    "src/string/generic/memcmp_zero.c",
    "src/string/generic/memmove.c",
    "src/string/generic/memset_pattern.c",
    "src/string/generic/strchr.c",
    "src/string/generic/strcmp.c",
    "src/string/generic/strcpy.c",
    "src/string/generic/strlcat.c",
    "src/string/generic/strlcpy.c",
    "src/string/generic/strlen.c",
    "src/string/generic/strncmp.c",
    "src/string/generic/strncpy.c",
    "src/string/generic/strnlen.c",
    "src/string/generic/strstr.c",
    # setjmp
    "src/setjmp/arm64/setjmp.s",
    "src/setjmp/generic/setjmperr.c",
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("libplatform_src", type=lambda s: Path(s).resolve())
    parser.add_argument("sdk", type=lambda s: Path(s).resolve())
    parser.add_argument("overlay", type=lambda s: Path(s).resolve())
    parser.add_argument("output_archive", type=lambda s: Path(s).resolve())
    parser.add_argument("--work", type=lambda s: Path(s).resolve(), required=True)
    args = parser.parse_args()

    clang = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "--find", "clang"], text=True).strip()
    libtool = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "--find", "libtool"], text=True).strip()

    obj_dir = args.work / "objects"
    obj_dir.mkdir(parents=True, exist_ok=True)
    log_dir = args.work / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)

    local_inc = args.overlay / "usr/local/include"
    compat_hdr = args.overlay / "availability_compat.h"

    base_flags = [
        clang,
        "--target=arm64-apple-ios16.0",
        "-mcpu=cortex-a55",
        "-Os",
        "-isysroot", str(args.sdk),
        "-F", str(args.overlay / "System/Library/Frameworks"),
        "-I", str(args.libplatform_src / "private"),
        "-I", str(args.libplatform_src / "include"),
        "-I", str(args.libplatform_src / "internal"),
        "-isystem", str(local_inc),
        "-fno-stack-protector",
        "-fdollars-in-identifiers",
        "-fno-common",
        *DYLD_DEFINES,
    ]

    compiled = []
    failed = []
    for rel in DYLD_SOURCES:
        src_path = args.libplatform_src / rel
        if not src_path.is_file():
            failed.append({"source": rel, "error": "missing source file"})
            continue
        stem = rel.replace("/", "_").replace("\\", "_")
        obj_path = obj_dir / f"{stem}.o"
        if src_path.suffix == ".c":
            extra = ["-std=gnu11", "-Wno-int-conversion"]
            if compat_hdr.is_file():
                extra += ["-include", str(compat_hdr)]
        else:
            extra = ["-x", "assembler-with-cpp"]
        if rel.startswith("src/os/"):
            # Match upstream libplatform/xcodeconfig/os.xcconfig line 23
            extra += [
                "-I" + str(args.libplatform_src / "src/os/resolver"),
                "-UOSSPINLOCK_USE_INLINED",
                "-DOSSPINLOCK_USE_INLINED=0",
                "-DOSSPINLOCK_DEPRECATED=0",
            ]
        cmd = [*base_flags, *extra, "-c", str(src_path), "-o", str(obj_path)]
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        (log_dir / f"{stem}.log").write_text(proc.stdout, encoding="utf-8")
        if proc.returncode == 0:
            compiled.append(str(obj_path))
        else:
            first_err = next(
                (line for line in proc.stdout.splitlines() if "error:" in line),
                proc.stdout.splitlines()[0] if proc.stdout else f"exit {proc.returncode}",
            )
            failed.append({"source": rel, "error": first_err})

    summary = {
        "total": len(DYLD_SOURCES),
        "compiled": len(compiled),
        "failed": failed,
        "archive": None,
        "sha256": None,
    }

    if compiled:
        args.output_archive.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [libtool, "-static", "-o", str(args.output_archive), *compiled],
            check=True,
        )
        summary["archive"] = str(args.output_archive)
        summary["sha256"] = sha256(args.output_archive.read_bytes()).hexdigest()

    (args.work / "libplatform-summary.json").write_text(
        json.dumps(summary, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(summary, indent=2))
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
