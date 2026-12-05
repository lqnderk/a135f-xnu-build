"""Compile and audit all 36 dyld and 18 libdyld.dylib translation units on macOS.

Compiles unmodified Apple dyld-1066.8 sources against the active public iPhoneOS
SDK and the staged official Apple Open Source overlay (with zero synthetic stubs
for closed-source components), records per-file results, and cross-checks
undefined symbols against the built open-source bootstrap archives.
"""

import argparse
import json
from pathlib import Path
import subprocess
import sys


DYLD_SOURCES = (
    "dyld/dyldStartup.s",
    "dyld/dyldMain.cpp",
    "dyld/DyldProcessConfig.cpp",
    "common/SwiftVisitor.cpp",
    "dyld/DyldRuntimeState.cpp",
    "lsl/PVLEInt64.cpp",
    "libdyld_introspection/dyld_introspection.cpp",
    "common/OptimizerSwift.cpp",
    "dyld/PrebuiltSwift.cpp",
    "dyld/Loader.cpp",
    "dyld/JustInTimeLoader.cpp",
    "dyld/PrebuiltLoader.cpp",
    "dyld/DyldDelegates.cpp",
    "common/CachePatching.cpp",
    "common/FileManager.cpp",
    "lsl/Allocator.cpp",
    "common/MurmurHash.cpp",
    "dyld/DebuggerSupport.cpp",
    "dyld/SharedCacheRuntime.cpp",
    "lsl/CRC32c.cpp",
    "dyld/RemoteNotificationResponder.cpp",
    "dyld/DyldAPIs.cpp",
    "dyld/PrebuiltObjC.cpp",
    "dyld/Tracing.cpp",
    "dyld/glue.c",
    "common/ProcessAtlas.cpp",
    "common/DyldSharedCache.cpp",
    "common/ObjCVisitor.cpp",
    "common/MachOFile.cpp",
    "common/MachOLoaded.cpp",
    "common/MachOLayout.cpp",
    "common/Utils.cpp",
    "common/MachOAnalyzer.cpp",
    "common/MetadataVisitor.cpp",
    "common/Diagnostics.cpp",
    "common/PerfectHash.cpp",
)

LIBDYLD_SOURCES = (
    "common/Diagnostics.cpp",
    "libdyld/libdyldGlue.cpp",
    "common/ProcessAtlas.cpp",
    "common/Utils.cpp",
    "libdyld/LibSystemHelpers.cpp",
    "common/MachOLayout.cpp",
    "common/DyldSharedCache.cpp",
    "libdyld_introspection/dyld_introspection.cpp",
    "lsl/PVLEInt64.cpp",
    "libdyld/threadLocalHelpers.s",
    "libdyld/dyld_process_info.cpp",
    "lsl/CRC32c.cpp",
    "common/MachOFile.cpp",
    "common/FileManager.cpp",
    "common/MachOLoaded.cpp",
    "lsl/Allocator.cpp",
    "libdyld/dyld_process_info_notify.cpp",
    "libdyld/utils.cpp",
)


def extract_symbols(nm_bin, path, flags):
    proc = subprocess.run(
        [nm_bin, *flags, str(path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    if proc.returncode != 0:
        return set()
    syms = set()
    for line in proc.stdout.splitlines():
        tok = line.strip()
        if not tok or tok.endswith(":"):
            continue
        syms.add(tok.split()[-1])
    return syms


def compile_group(name, sources, dyld_src, sdk, overlay, derived_dir, out_dir, clang, nm_bin, extra_defs):
    local_inc = overlay / "usr/local/include"
    compat_hdr = overlay / "availability_compat.h"
    obj_dir = out_dir / f"{name}-objects"
    log_dir = out_dir / f"{name}-logs"
    obj_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)

    # Keep PrivateHeaders ONLY under -F System.framework (and <System/...>),
    # never as bare -isystem, so public SDK <sys/*> and <mach/*> are never shadowed.
    common_flags = [
        clang,
        "--target=arm64-apple-ios16.0",
        "-mcpu=cortex-a55",
        "-Os",
        "-isysroot", str(sdk),
        "-fblocks",
        "-F", str(overlay / "System/Library/Frameworks"),
        "-I", str(derived_dir),
        "-I", str(dyld_src / "dyld"),
        "-I", str(dyld_src / "common"),
        "-I", str(dyld_src / "libdyld"),
        "-I", str(dyld_src / "lsl"),
        "-I", str(dyld_src / "libdyld_introspection"),
        "-I", str(dyld_src / "include"),
        "-I", str(dyld_src / "include/mach-o"),
        "-I", str(dyld_src / "cache-builder"),
        "-I", str(dyld_src / "cache_builder"),
        "-isystem", str(local_inc),
        *extra_defs,
    ]

    results = []
    defined = set()
    undefined = set()
    for rel in sources:
        src_path = dyld_src / rel
        stem = rel.replace("/", "_")
        obj_path = obj_dir / f"{stem}.o"
        log_path = log_dir / f"{stem}.log"
        if src_path.suffix == ".cpp":
            lang_flags = ["-std=c++20", "-fno-exceptions", "-fno-rtti", "-D_LIBCPP_NO_EXCEPTIONS=1"]
            if compat_hdr.is_file():
                lang_flags += ["-include", str(compat_hdr)]
        elif src_path.suffix == ".c":
            lang_flags = ["-std=gnu2x"]
            if compat_hdr.is_file():
                lang_flags += ["-include", str(compat_hdr)]
        else:
            lang_flags = ["-x", "assembler-with-cpp"]

        proc = subprocess.run(
            [*common_flags, *lang_flags, "-c", str(src_path), "-o", str(obj_path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        log_path.write_text(proc.stdout, encoding="utf-8")
        if proc.returncode == 0:
            obj_def = extract_symbols(nm_bin, obj_path, ["-gUj"])
            obj_undef = extract_symbols(nm_bin, obj_path, ["-uj"])
            defined |= obj_def
            undefined |= obj_undef
            results.append({
                "source": rel,
                "status": "compiled",
                "size": obj_path.stat().st_size,
                "defined_count": len(obj_def),
                "undefined_count": len(obj_undef),
            })
        else:
            errors = [
                line for line in proc.stdout.splitlines()
                if "fatal error:" in line or "error:" in line
            ]
            results.append({
                "source": rel,
                "status": "failed",
                "first_error": errors[0] if errors else f"exit {proc.returncode}",
                "error_count": len(errors),
            })

    external_undef = sorted(undefined - defined)
    return {
        "target": name,
        "total": len(sources),
        "compiled": sum(1 for r in results if r["status"] == "compiled"),
        "failed": sum(1 for r in results if r["status"] == "failed"),
        "units": results,
        "external_undefined": external_undef,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dyld_src", type=lambda s: Path(s).resolve())
    parser.add_argument("sdk", type=lambda s: Path(s).resolve())
    parser.add_argument("overlay", type=lambda s: Path(s).resolve())
    parser.add_argument("output_dir", type=lambda s: Path(s).resolve())
    args = parser.parse_args()

    clang = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "--find", "clang"], text=True).strip()
    nm_bin = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "--find", "nm"], text=True).strip()

    args.output_dir.mkdir(parents=True, exist_ok=True)
    derived_dir = args.output_dir / "derived"
    derived_dir.mkdir(parents=True, exist_ok=True)

    # Generate PrebuiltLoader_version.h using Apple's upstream script with overlay includes.
    pbl_script = args.dyld_src / "build-scripts/prebuilt-loader-hash.sh"
    if pbl_script.is_file():
        script_txt = pbl_script.read_text(encoding="utf-8")
        inject = f'-isystem "{args.overlay / "usr/local/include"}" -F "{args.overlay / "System/Library/Frameworks"}" '
        compat = args.overlay / "availability_compat.h"
        if compat.is_file():
            inject += f'-include "{compat}" '
        patched = script_txt.replace("-Ilsl ", f"-Ilsl {inject}")
        tmp_script = derived_dir / "prebuilt-loader-hash.sh"
        tmp_script.write_text(patched, encoding="utf-8")
        env = dict(**__import__("os").environ, DERIVED_FILE_DIR=str(derived_dir))
        subprocess.run(["bash", str(tmp_script)], cwd=args.dyld_src, env=env,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    # Collect symbols provided by all built open-source bootstrap archives
    archive_dir = args.overlay / "usr/local/lib/dyld"
    provided_by_archives = {}
    all_archive_syms = set()
    for archive in sorted(archive_dir.glob("*.a")):
        syms = extract_symbols(nm_bin, archive, ["-gUj"])
        provided_by_archives[archive.name] = len(syms)
        all_archive_syms |= syms

    dyld_report = compile_group(
        "dyld",
        DYLD_SOURCES,
        args.dyld_src,
        args.sdk,
        args.overlay,
        derived_dir,
        args.output_dir,
        clang,
        nm_bin,
        ["-DBUILDING_DYLD=1", "-DDYLD_VERSION=1066.8"],
    )
    libdyld_report = compile_group(
        "libdyld",
        LIBDYLD_SOURCES,
        args.dyld_src,
        args.sdk,
        args.overlay,
        derived_dir,
        args.output_dir,
        clang,
        nm_bin,
        ["-DBUILDING_LIBDYLD=1", "-DDYLD_VERSION=1066.8"],
    )

    dyld_undef = set(dyld_report["external_undefined"])
    dyld_resolved = sorted(dyld_undef & all_archive_syms)
    dyld_unresolved = sorted(dyld_undef - all_archive_syms)

    summary = {
        "prebuilt_loader_version_generated": (derived_dir / "PrebuiltLoader_version.h").is_file(),
        "bootstrap_archives_symbol_counts": provided_by_archives,
        "dyld": {
            "total": dyld_report["total"],
            "compiled": dyld_report["compiled"],
            "failed": dyld_report["failed"],
            "resolved_by_bootstrap_archives": len(dyld_resolved),
            "still_unresolved_count": len(dyld_unresolved),
            "still_unresolved_sample": dyld_unresolved[:120],
            "units": dyld_report["units"],
        },
        "libdyld": {
            "total": libdyld_report["total"],
            "compiled": libdyld_report["compiled"],
            "failed": libdyld_report["failed"],
            "units": libdyld_report["units"],
        },
    }

    (args.output_dir / "dyld-audit.json").write_text(
        json.dumps(summary, indent=2) + "\n", encoding="utf-8"
    )
    (args.output_dir / "dyld-unresolved-symbols.txt").write_text(
        "\n".join(dyld_unresolved) + "\n", encoding="utf-8"
    )
    (args.output_dir / "dyld-resolved-symbols.txt").write_text(
        "\n".join(dyld_resolved) + "\n", encoding="utf-8"
    )

    lines = [
        f"dyld: {dyld_report['compiled']}/{dyld_report['total']} compiled, {dyld_report['failed']} failed",
        f"libdyld: {libdyld_report['compiled']}/{libdyld_report['total']} compiled, {libdyld_report['failed']} failed",
        f"dyld external symbols resolved by built OSS bootstrap archives: {len(dyld_resolved)}/{len(dyld_undef)}",
        "",
        "=== dyld failed units ===",
    ]
    for u in dyld_report["units"]:
        if u["status"] != "compiled":
            lines.append(f"  {u['source']}: {u['first_error']}")
    lines.append("")
    lines.append("=== libdyld failed units ===")
    for u in libdyld_report["units"]:
        if u["status"] != "compiled":
            lines.append(f"  {u['source']}: {u['first_error']}")

    report_txt = "\n".join(lines) + "\n"
    (args.output_dir / "audit-summary.txt").write_text(report_txt, encoding="utf-8")
    print(report_txt)


if __name__ == "__main__":
    main()
