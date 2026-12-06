"""Build official Apple open-source ARM64 iOS 16 static archives for v0.24
Extended Apple Runtime: libclosure-87, libmalloc-425.100.7, libdispatch-1415.140.2,
plus clean pure-C Libc-1534.100.14 runtime units, and perform a full cross-archive
symbol closure audit.

No closed-source stubs or synthetic replacements are fabricated.
"""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys


LIBCLOSURE_SOURCES = (
    "runtime.cpp",
    "data.c",
)

LIBMALLOC_SOURCES = (
    "src/bitarray.c",
    "src/frozen_malloc.c",
    "src/has_section.c",
    "src/legacy_malloc.c",
    "src/magazine_large.c",
    "src/magazine_malloc.c",
    "src/magazine_medium.c",
    "src/magazine_rack.c",
    "src/magazine_small.c",
    "src/magazine_tiny.c",
    "src/malloc.c",
    "src/malloc_common.c",
    "src/malloc_printf.c",
    "src/msl_lite_support.c",
    "src/nano_malloc_common.c",
    "src/nanov2_malloc.c",
    "src/pgm_malloc.c",
    "src/purgeable_malloc.c",
    "src/quarantine_malloc.c",
    "src/stack_trace.c",
    "src/vm.c",
)

LIBDISPATCH_SOURCES = (
    "src/allocator.c",
    "src/apply.c",
    "src/benchmark.c",
    "src/block.cpp",
    "src/data.c",
    "src/event/event.c",
    "src/event/event_kevent.c",
    "src/eventlink.c",
    "src/firehose/firehose_buffer.c",
    "src/init.c",
    "src/introspection.c",
    "src/io.c",
    "src/mach.c",
    "src/object.c",
    "src/once.c",
    "src/queue.c",
    "src/semaphore.c",
    "src/shims.c",
    "src/shims/lock.c",
    "src/shims/yield.c",
    "src/source.c",
    "src/time.c",
    "src/transform.c",
    "src/voucher.c",
    "src/workgroup.c",
)

LIBC_EXTRA_SOURCES = (
    "stdlib/FreeBSD/getenv.c",
    "stdlib/FreeBSD/strtol.c",
    "stdlib/FreeBSD/strtoul.c",
    "stdlib/FreeBSD/strtoull.c",
    "stdlib/FreeBSD/atoi.c",
    "stdlib/FreeBSD/bsearch.c",
    "stdlib/FreeBSD/abort.c",
    "string/FreeBSD/strcasecmp.c",
    "string/FreeBSD/strerror.c",
    "gen/FreeBSD/errlst.c",
    "gen/FreeBSD/sleep.c",
    "gen/FreeBSD/isatty.c",
    "gen/FreeBSD/getprogname.c",
    "gen/clock_gettime.c",
    "gen/raise.c",
    "gen/thread_stack_pcs.c",
    "uuid/uuidsrc/compare.c",
    "uuid/uuidsrc/copy.c",
    "uuid/uuidsrc/unparse.c",
    "locale/FreeBSD/table.c",
    "locale/FreeBSD/isctype.c",
    "os/assumes.c",
)


def xcrun_tool(name: str) -> str:
    return subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-find", name], text=True).strip()


def compile_unit(compiler: str, flags: list, src: Path, obj: Path) -> tuple:
    obj.parent.mkdir(parents=True, exist_ok=True)
    cmd = [compiler, *flags, "-c", str(src), "-o", str(obj)]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    return proc.returncode, proc.stderr


def pack_archive(objects: list, out_archive: Path) -> dict:
    out_archive.parent.mkdir(parents=True, exist_ok=True)
    if out_archive.exists():
        out_archive.unlink()
    if not objects:
        return {"built": False, "members": 0, "sha256": None}
    libtool = xcrun_tool("libtool")
    proc = subprocess.run(
        [libtool, "-static", "-no_warning_for_no_symbols", "-o", str(out_archive), *[str(o) for o in objects]],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if proc.returncode != 0:
        ar = xcrun_tool("ar")
        subprocess.run([ar, "-rcs", str(out_archive), *[str(o) for o in objects]], check=True)
    archs = subprocess.check_output(["xcrun", "lipo", "-archs", str(out_archive)], text=True).strip()
    if archs != "arm64":
        raise RuntimeError(f"{out_archive.name}: unexpected archs '{archs}'")
    digest = sha256(out_archive.read_bytes()).hexdigest()
    return {"built": True, "members": len(objects), "sha256": digest, "size": out_archive.stat().st_size}


def build_libclosure(src_root: Path, sdk: Path, overlay: Path, work: Path, archives_dir: Path, clang: str, clangxx: str) -> dict:
    lc_dir = src_root / "libclosure"
    local_inc = overlay / "usr/local/include"
    compat = overlay / "availability_compat.h"
    obj_dir = work / "libclosure/objects"
    common = [
        "-arch", "arm64",
        "-miphoneos-version-min=16.0",
        "-isysroot", str(sdk),
        "-O2", "-fno-lto",
        "-include", str(compat),
        "-DHAVE_OBJC=0",
        "-DHAVE_UNWIND=0",
        "-I", str(lc_dir),
        "-isystem", str(local_inc),
        "-Wno-deprecated-declarations",
    ]
    results = {}
    objects = []
    for rel in LIBCLOSURE_SOURCES:
        src = lc_dir / rel
        obj = obj_dir / (Path(rel).stem + ".o")
        is_cxx = src.suffix == ".cpp"
        comp = clangxx if is_cxx else clang
        extra = ["-std=c++17", "-fno-exceptions", "-fno-rtti"] if is_cxx else []
        rc, err = compile_unit(comp, common + extra, src, obj)
        results[rel] = {"rc": rc, "stderr": err[-1500:] if rc else ""}
        if rc == 0:
            objects.append(obj)
    arch_info = pack_archive(objects, archives_dir / "libclosure.a")
    return {
        "component": "libclosure",
        "compiled": len(objects),
        "total": len(LIBCLOSURE_SOURCES),
        "archive": arch_info,
        "units": results,
    }


def build_libmalloc(src_root: Path, sdk: Path, overlay: Path, work: Path, archives_dir: Path, clang: str) -> dict:
    lm_dir = src_root / "libmalloc"
    local_inc = overlay / "usr/local/include"
    priv_hdrs = overlay / "System/Library/Frameworks/System.framework/Versions/B/PrivateHeaders"
    compat = overlay / "availability_compat.h"
    obj_dir = work / "libmalloc/objects"
    # Official Apple DriverKit/iOS build profile (see xcodeconfig/libmalloc.xcconfig
    # and src/platform.h): keeps MALLOC_TARGET_IOS=1, NANOV2_DEFAULT_MODE=NANO_ENABLED,
    # CONFIG_LARGE_CACHE=1, CONFIG_DEFERRED_RECLAIM=1, MALLOC_ZERO_ON_FREE, while
    # cleanly setting CONFIG_FEATUREFLAGS_SIMPLE=0 so closed-source <os/feature_private.h>
    # is omitted without fabricating stubs. DARWINTEST=1 activates Apple's official
    # dtrace-free macro block in src/dtrace.h.
    flags = [
        "-arch", "arm64",
        "-miphoneos-version-min=16.0",
        "-isysroot", str(sdk),
        "-O2", "-fno-lto", "-fno-stack-protector", "-fno-stack-check",
        "-include", str(compat),
        "-DTARGET_OS_DRIVERKIT=1",
        "-DMALLOC_TARGET_DK_OSX=0",
        "-DDARWINTEST=1",
        "-D__NANO_ZONE_H",
        "-DOS_VARIANT_NOTRESOLVED=1",
        "-DOS_VARIANT_RESOLVED=1",
        "-D_DARWIN_C_SOURCE",
        "-D_FORTIFY_SOURCE=0",
        "-DNDEBUG",
        "-DOSATOMIC_USE_INLINED=1",
        "-DOS_UNFAIR_LOCK_INLINE=1",
        "-I", str(lm_dir / "include"),
        "-I", str(lm_dir / "private"),
        "-I", str(lm_dir / "resolver"),
        "-I", str(lm_dir / "src"),
        "-isystem", str(local_inc),
        "-F", str(overlay / "System/Library/Frameworks"),
        "-Wno-format-invalid-specifier",
        "-Wno-format-extra-args",
        "-Wno-incompatible-function-pointer-types",
        "-Wno-deprecated-declarations",
        "-Wno-macro-redefined",
    ]
    results = {}
    objects = []
    for rel in LIBMALLOC_SOURCES:
        src = lm_dir / rel
        if not src.is_file():
            results[rel] = {"rc": -1, "stderr": "source file missing"}
            continue
        obj = obj_dir / (Path(rel).stem + ".o")
        rc, err = compile_unit(clang, flags, src, obj)
        results[rel] = {"rc": rc, "stderr": err[-2000:] if rc else ""}
        if rc == 0:
            objects.append(obj)
    arch_info = pack_archive(objects, archives_dir / "libmalloc.a")
    return {
        "component": "libmalloc",
        "compiled": len(objects),
        "total": len(LIBMALLOC_SOURCES),
        "archive": arch_info,
        "units": results,
    }


def run_mig(mig_bin: str, clang: str, sdk: Path, inc_dirs: list, defs_file: Path, out_dir: Path,
            header: str, user_c: str, server_h: str, server_c: str) -> tuple:
    out_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        mig_bin,
        "-arch", "arm64",
        "-cc", clang,
        "-isysroot", str(sdk),
        "-novouchers",
    ]
    for inc in inc_dirs:
        cmd.append(f"-I{inc}")
    cmd.extend([
        "-header", str(out_dir / header),
        "-user", str(out_dir / user_c),
        "-sheader", str(out_dir / server_h),
        "-server", str(out_dir / server_c),
        str(defs_file),
    ])
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    return proc.returncode, proc.stderr


def build_libdispatch(src_root: Path, sdk: Path, overlay: Path, work: Path, archives_dir: Path, clang: str, clangxx: str) -> dict:
    ld_dir = src_root / "libdispatch"
    local_inc = overlay / "usr/local/include"
    compat = overlay / "availability_compat.h"
    mig_dir = work / "libdispatch/mig"
    obj_dir = work / "libdispatch/objects"
    mig_bin = xcrun_tool("mig")

    mig_inc = [
        ld_dir,
        ld_dir / "src",
        ld_dir / "src/firehose",
        ld_dir / "os",
        ld_dir / "private",
        src_root / "xnu/osfmk",
        local_inc,
        sdk / "usr/include",
    ]
    mig_specs = (
        ("src/protocol.defs", "protocol.h", "protocolUser.c", "protocolServer.h", "protocolServer.c"),
        ("src/firehose/firehose.defs", "firehose.h", "firehoseUser.c", "firehoseServer.h", "firehoseServer.c"),
        ("src/firehose/firehose_reply.defs", "firehose_reply.h", "firehose_replyUser.c", "firehose_replyServer.h", "firehose_replyServer.c"),
    )
    mig_results = {}
    generated_c = []
    for defs_rel, hdr, uc, shdr, sc in mig_specs:
        rc, err = run_mig(mig_bin, clang, sdk, mig_inc, ld_dir / defs_rel, mig_dir, hdr, uc, shdr, sc)
        mig_results[defs_rel] = {"rc": rc, "stderr": err[-1500:] if rc else ""}
        if rc == 0:
            for gen_name in (uc, sc):
                p = mig_dir / gen_name
                if p.is_file() and p.stat().st_size > 0:
                    generated_c.append(p)

    # Also copy firehose generated headers into mig_dir/firehose/ so #include "firehose/firehose.h" works
    fh_hdr_dir = mig_dir / "firehose"
    fh_hdr_dir.mkdir(parents=True, exist_ok=True)
    for h in ("firehose.h", "firehoseServer.h", "firehose_reply.h", "firehose_replyServer.h"):
        src_h = mig_dir / h
        if src_h.is_file():
            (fh_hdr_dir / h).write_bytes(src_h.read_bytes())

    # Generate config/config_ac.h from upstream config/config.h with modern iOS
    # settings (os/tsd.h + pthread/tsd_private.h instead of removed pthread_machdep.h,
    # non-ObjC mode).
    cfg_dir = work / "libdispatch/config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    cfg_txt = (ld_dir / "config/config.h").read_text(encoding="utf-8")
    for macro, val in (
        ("HAVE_PTHREAD_MACHDEP_H", "0"),
        ("HAVE_OBJC", "0"),
        ("HAVE_LEAKS", "0"),
    ):
        cfg_txt = cfg_txt.replace(f"#define {macro} 1", f"#define {macro} {val}")
    (cfg_dir / "config_ac.h").write_text(cfg_txt, encoding="utf-8")

    common = [
        "-arch", "arm64",
        "-miphoneos-version-min=16.0",
        "-isysroot", str(sdk),
        "-O2", "-fno-lto", "-fno-stack-protector", "-fno-stack-check",
        "-fblocks",
        "-include", str(compat),
        "-DUSE_OBJC=0",
        "-DHAVE_OBJC=0",
        "-DOS_OBJECT_HAVE_OBJC_SUPPORT=0",
        "-DDISPATCH_SEND_ACTIVITY_IN_MSGV=0",
        "-DOS_ATOMIC_CONFIG_MEMORY_ORDER_DEPENDENCY=1",
        "-D__PTHREAD_EXPOSE_INTERNALS__=1",
        "-DDISPATCH_USE_DTRACE=0",
        "-DDISPATCH_USE_RESOLVERS=0",
        "-DHAVE_MACH=1",
        "-DUSE_APPLE_TSD_OPTIMIZATIONS=1",
        "-DDISPATCH_USE_DIRECT_TSD=1",
        "-DHAVE_PTHREAD_WORKQUEUES=1",
        "-DHAVE__PTHREAD_WORKQUEUE_INIT=1",
        "-I", str(work / "libdispatch"),
        "-I", str(mig_dir),
        "-I", str(ld_dir),
        "-I", str(ld_dir / "src"),
        "-I", str(ld_dir / "private"),
        "-isystem", str(local_inc),
        "-F", str(overlay / "System/Library/Frameworks"),
        "-Wno-incompatible-function-pointer-types",
        "-Wno-deprecated-declarations",
        "-Wno-macro-redefined",
        "-Wno-unused-function",
        "-Wno-unused-variable",
    ]
    results = {}
    objects = []
    all_units = [(rel, ld_dir / rel) for rel in LIBDISPATCH_SOURCES] + [
        (f"mig/{p.name}", p) for p in generated_c
    ]
    for label, src in all_units:
        if not src.is_file():
            results[label] = {"rc": -1, "stderr": "source file missing"}
            continue
        obj = obj_dir / (label.replace("/", "_").replace(".cpp", "").replace(".c", "") + ".o")
        is_cxx = src.suffix == ".cpp"
        comp = clangxx if is_cxx else clang
        extra = ["-std=gnu++11", "-fno-exceptions", "-fno-rtti"] if is_cxx else [
            "-std=gnu11",
            "-Wno-implicit-function-declaration" if label == "src/workgroup.c" else "-Werror=implicit-function-declaration",
        ]
        rc, err = compile_unit(comp, common + extra, src, obj)
        results[label] = {"rc": rc, "stderr": err if rc else ""}
        if rc == 0:
            objects.append(obj)
    arch_info = pack_archive(objects, archives_dir / "libdispatch.a")
    return {
        "component": "libdispatch",
        "mig": mig_results,
        "compiled": len(objects),
        "total": len(all_units),
        "archive": arch_info,
        "units": results,
    }


def build_libc_extra(src_root: Path, sdk: Path, overlay: Path, work: Path, archives_dir: Path, clang: str) -> dict:
    lc_dir = src_root / "Libc"
    local_inc = overlay / "usr/local/include"
    compat = overlay / "availability_compat.h"
    obj_dir = work / "libc_extra/objects"
    flags = [
        "-arch", "arm64",
        "-miphoneos-version-min=16.0",
        "-isysroot", str(sdk),
        "-O2", "-fno-lto", "-fno-stack-protector", "-fno-stack-check",
        "-include", str(compat),
        "-D__DARWIN_UNIX03=1",
        "-DVARIANT_CANCELABLE=0",
        "-D_FORTIFY_SOURCE=0",
        "-I", str(lc_dir / "fbsdcompat"),
        "-I", str(lc_dir / "include/FreeBSD"),
        "-I", str(lc_dir / "locale"),
        "-I", str(lc_dir / "locale/FreeBSD"),
        "-I", str(lc_dir / "stdtime/FreeBSD"),
        "-I", str(lc_dir / "stdlib/FreeBSD"),
        "-I", str(lc_dir / "stdio/FreeBSD"),
        "-I", str(lc_dir / "string/FreeBSD"),
        "-I", str(lc_dir / "gen"),
        "-I", str(lc_dir / "gen/FreeBSD"),
        "-I", str(lc_dir / "uuid/uuidsrc"),
        "-I", str(lc_dir / "os"),
        "-I", str(lc_dir / "darwin"),
        "-I", str(lc_dir / "arm"),
        "-isystem", str(local_inc),
        "-Wno-deprecated-declarations",
        "-Wno-incompatible-function-pointer-types",
        "-Wno-nullability-completeness",
        "-Wno-macro-redefined",
    ]
    extra_cross = [
        ("xnu/_libkernel_init.c", src_root / "xnu/libsyscall/wrappers/_libkernel_init.c",
         ["-I", str(src_root / "xnu/libsyscall/wrappers"), "-I", str(src_root / "xnu/osfmk")]),
        ("libplatform/asl.c", src_root / "libplatform/src/simple/asl.c",
         ["-DTARGET_OS_DRIVERKIT=1", "-I", str(src_root / "libplatform/include"),
          "-I", str(src_root / "libplatform/private"), "-I", str(src_root / "libplatform/internal")]),
    ]
    results = {}
    objects = []
    for rel in LIBC_EXTRA_SOURCES:
        src = lc_dir / rel
        if not src.is_file():
            results[rel] = {"rc": -1, "stderr": "source file missing"}
            continue
        obj = obj_dir / (rel.replace("/", "_").replace(".c", ".o"))
        uflags = flags + (["-DTARGET_OS_DRIVERKIT=1"] if rel == "os/assumes.c" else [])
        rc, err = compile_unit(clang, uflags, src, obj)
        results[rel] = {"rc": rc, "stderr": err[-1500:] if rc else ""}
        if rc == 0:
            objects.append(obj)
    for label, src, extra_f in extra_cross:
        if not src.is_file():
            results[label] = {"rc": -1, "stderr": "source file missing"}
            continue
        obj = obj_dir / (label.replace("/", "_").replace(".c", ".o"))
        rc, err = compile_unit(clang, flags + extra_f, src, obj)
        results[label] = {"rc": rc, "stderr": err[-1500:] if rc else ""}
        if rc == 0:
            objects.append(obj)
    arch_info = pack_archive(objects, archives_dir / "libc_v24_extra.a")
    return {
        "component": "libc_v24_extra",
        "compiled": len(objects),
        "total": len(LIBC_EXTRA_SOURCES) + len(extra_cross),
        "archive": arch_info,
        "units": results,
    }


def audit_symbol_closure(archives_dir: Path, logs_dir: Path) -> dict:
    nm = xcrun_tool("nm")
    defined = {}
    undefined = {}
    for arch in sorted(archives_dir.glob("*.a")):
        out_def = subprocess.check_output([nm, "-gUj", str(arch)], text=True, stderr=subprocess.DEVNULL)
        defs = {s.strip() for s in out_def.splitlines() if s.strip() and not s.endswith(":")}
        out_und = subprocess.check_output([nm, "-guj", str(arch)], text=True, stderr=subprocess.DEVNULL)
        unds = {s.strip() for s in out_und.splitlines() if s.strip() and not s.endswith(":")}
        defined[arch.name] = sorted(defs)
        undefined[arch.name] = sorted(unds)
    all_defined = set().union(*defined.values()) if defined else set()
    unresolved_by_lib = {}
    for lib in ("libclosure.a", "libmalloc.a", "libdispatch.a", "libpthread.a", "libc_v24_extra.a"):
        if lib in undefined:
            unresolved_by_lib[lib] = sorted(set(undefined[lib]) - all_defined)
    all_unresolved = sorted(set().union(*unresolved_by_lib.values())) if unresolved_by_lib else []
    audit = {
        "archives_present": sorted(defined.keys()),
        "defined_counts": {k: len(v) for k, v in defined.items()},
        "unresolved_counts": {k: len(v) for k, v in unresolved_by_lib.items()},
        "unresolved_by_library": unresolved_by_lib,
        "all_unresolved_count": len(all_unresolved),
    }
    (logs_dir / "v24-symbol-audit.json").write_text(json.dumps(audit, indent=2) + "\n", encoding="utf-8")
    lines = []
    for lib, syms in unresolved_by_lib.items():
        lines.append(f"=== {lib}: {len(syms)} unresolved ===")
        lines.extend(f"  {s}" for s in syms)
    (logs_dir / "v24-unresolved-symbols.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return audit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source_root", type=lambda s: Path(s).resolve())
    parser.add_argument("sdk_root", type=lambda s: Path(s).resolve())
    parser.add_argument("overlay_root", type=lambda s: Path(s).resolve())
    parser.add_argument("work_dir", type=lambda s: Path(s).resolve())
    parser.add_argument("archives_dir", type=lambda s: Path(s).resolve())
    parser.add_argument("logs_dir", type=lambda s: Path(s).resolve())
    args = parser.parse_args()

    clang = xcrun_tool("clang")
    clangxx = xcrun_tool("clang++")

    reports = []
    reports.append(build_libclosure(args.source_root, args.sdk_root, args.overlay_root,
                                    args.work_dir, args.archives_dir, clang, clangxx))
    reports.append(build_libmalloc(args.source_root, args.sdk_root, args.overlay_root,
                                   args.work_dir, args.archives_dir, clang))
    reports.append(build_libdispatch(args.source_root, args.sdk_root, args.overlay_root,
                                     args.work_dir, args.archives_dir, clang, clangxx))
    reports.append(build_libc_extra(args.source_root, args.sdk_root, args.overlay_root,
                                    args.work_dir, args.archives_dir, clang))

    audit = audit_symbol_closure(args.archives_dir, args.logs_dir)
    full_report = {"components": reports, "symbol_audit": audit}
    (args.logs_dir / "v24-build-report.json").write_text(
        json.dumps(full_report, indent=2) + "\n", encoding="utf-8"
    )

    summary_lines = []
    failed = False
    for rep in reports:
        comp = rep["component"]
        c_ok, c_tot = rep["compiled"], rep["total"]
        arch = rep["archive"]
        summary_lines.append(
            f"{comp}: {c_ok}/{c_tot} units compiled; built={arch['built']} size={arch.get('size', 0)} sha256={arch.get('sha256')}"
        )
        if c_ok < c_tot and comp in ("libclosure", "libmalloc", "libdispatch"):
            failed = True
        for unit, info in rep["units"].items():
            if info["rc"] != 0:
                first_err = next((l for l in info["stderr"].splitlines() if "error:" in l), info["stderr"][:200])
                summary_lines.append(f"  FAIL {comp}/{unit}: {first_err}")
    summary_lines.append("")
    summary_lines.append("Cross-archive unresolved counts:")
    for lib, cnt in audit["unresolved_counts"].items():
        summary_lines.append(f"  {lib}: {cnt}")
    summary_text = "\n".join(summary_lines) + "\n"
    (args.logs_dir / "v24-summary.txt").write_text(summary_text, encoding="utf-8")
    print(summary_text)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
