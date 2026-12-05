"""Stage an official Apple Open Source SDK overlay for iPhoneOS ARM64 builds.

Uses only pinned official apple-oss-distributions checkouts. Explicitly excludes
non-redistributable evaluation-only headers (such as corecrypto) and does not
fabricate stubs for closed-source Apple components.
"""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


EXCLUDED_SUBTREES = (
    "EXTERNAL_HEADERS/corecrypto",
)

# XNU kernel-only headers that share a relative path with closed-source
# userspace headers (e.g. libtrace's <os/log_private.h>) and must never
# masquerade as userspace SPI headers.
KERNEL_ONLY_HEADERS = (
    "libkern/os/log_private.h",
)

# Matches XNU MakeInc.def SPINCFRAME_UNIFDEF for System.framework/PrivateHeaders.
UNIFDEF_FLAGS = (
    "-UMACH_KERNEL_PRIVATE",
    "-UBSD_KERNEL_PRIVATE",
    "-UIOKIT_KERNEL_PRIVATE",
    "-ULIBKERN_KERNEL_PRIVATE",
    "-ULIBSA_KERNEL_PRIVATE",
    "-UPEXPERT_KERNEL_PRIVATE",
    "-UXNU_KERNEL_PRIVATE",
    "-UKERNEL_PRIVATE",
    "-UKERNEL",
    "-DPRIVATE",
    "-UDRIVERKIT",
    "-U_OPEN_SOURCE_",
    "-U__OPEN_SOURCE__",
)

_CLANG_PRED_RE = re.compile(
    r"__(?:has_feature|has_extension|has_builtin|has_attribute|has_c_attribute|has_cpp_attribute|has_include|has_include_next)\s*\([^)]*\)"
)


def install_header(src, dst, unifdef_bin=None, stats=None):
    dst.parent.mkdir(parents=True, exist_ok=True)
    if unifdef_bin and src.suffix == ".h":
        # Match XNU installhdrs header sanitation: remove kernel-only guards,
        # keep PRIVATE definitions. unifdef returns 0 (unchanged) or 1 (edited).
        proc = subprocess.run(
            [unifdef_bin, *UNIFDEF_FLAGS, str(src)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if proc.returncode in (0, 1):
            dst.write_bytes(proc.stdout)
            return True
        # BSD unifdef exits 2 on Clang function-like predicates such as
        # '#if __has_feature(address_sanitizer)' in bsd/sys/commpage.h.
        # Mask those predicates as opaque identifiers so unifdef can still
        # sanitize KERNEL/PRIVATE guards, then restore them verbatim.
        raw = src.read_text(encoding="utf-8", errors="surrogateescape")
        saved = {}

        def _mask(match):
            key = f"__A135F_UNIFDEF_PRED_{len(saved)}__"
            saved[key] = match.group(0)
            return key

        masked = _CLANG_PRED_RE.sub(_mask, raw)
        if saved:
            with tempfile.NamedTemporaryFile("w", suffix=".h", delete=False,
                                             encoding="utf-8", errors="surrogateescape") as tf:
                tf.write(masked)
                tmp_path = Path(tf.name)
            try:
                proc2 = subprocess.run(
                    [unifdef_bin, *UNIFDEF_FLAGS, str(tmp_path)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
            finally:
                tmp_path.unlink(missing_ok=True)
            if proc2.returncode in (0, 1):
                out_text = proc2.stdout.decode("utf-8", errors="surrogateescape")
                for key, orig in saved.items():
                    out_text = out_text.replace(key, orig)
                dst.write_bytes(out_text.encode("utf-8", errors="surrogateescape"))
                if stats is not None:
                    stats["unifdef_masked_ok"] = stats.get("unifdef_masked_ok", 0) + 1
                return True
        if stats is not None:
            stats.setdefault("unifdef_fallback", []).append(src.name)
    shutil.copyfile(src, dst)
    return True


def stage_tree(src_dir, dst_dir, sdk_include=None, unifdef_bin=None, skip_existing_in_sdk=False,
               recursive=True, stats=None):
    staged = []
    if not src_dir.is_dir():
        return staged
    iterator = src_dir.rglob("*.h") if recursive else src_dir.glob("*.h")
    for src in sorted(iterator):
        if not src.is_file():
            continue
        rel = src.relative_to(src_dir)
        rel_posix = rel.as_posix()
        if any(excl in src.as_posix() for excl in EXCLUDED_SUBTREES):
            continue
        if any(kern in src.as_posix() for kern in KERNEL_ONLY_HEADERS):
            continue
        if skip_existing_in_sdk and sdk_include is not None:
            if (sdk_include / rel).exists():
                continue
        dst = dst_dir / rel
        install_header(src, dst, unifdef_bin=unifdef_bin, stats=stats)
        staged.append(rel_posix)
    return staged


def stage_file(src, dst, sdk_include=None, rel_check=None, unifdef_bin=None):
    if not src.is_file():
        return False
    if sdk_include is not None and rel_check is not None and (sdk_include / rel_check).exists():
        return False
    install_header(src, dst, unifdef_bin=unifdef_bin)
    return True


def redirect_bsd_xcconfig(src_file, dst_bsd_xcconfig):
    text = src_file.read_text(encoding="utf-8")
    needle = '<DEVELOPER_DIR>/Makefiles/CoreOS/Xcode/BSD.xcconfig'
    if needle not in text:
        return False
    updated = text.replace(needle, str(dst_bsd_xcconfig))
    src_file.write_text(updated, encoding="utf-8")
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source_root", type=lambda s: Path(s).resolve())
    parser.add_argument("sdk_root", type=lambda s: Path(s).resolve())
    parser.add_argument("overlay_root", type=lambda s: Path(s).resolve())
    args = parser.parse_args()

    src = args.source_root
    sdk = args.sdk_root
    overlay = args.overlay_root
    sdk_include = sdk / "usr/include"
    unifdef_bin = None
    if sys.platform == "darwin":
        try:
            unifdef_bin = subprocess.check_output(
                ["xcrun", "-find", "unifdef"], text=True
            ).strip()
        except Exception:
            unifdef_bin = shutil.which("unifdef")

    priv_hdrs = overlay / "System/Library/Frameworks/System.framework/Versions/B/PrivateHeaders"
    local_inc = overlay / "usr/local/include"
    dyld_lib = overlay / "usr/local/lib/dyld"
    coreos_dst = overlay / "CoreOSMakefiles/Xcode/BSD.xcconfig"

    for directory in (priv_hdrs, local_inc, dyld_lib, coreos_dst.parent):
        directory.mkdir(parents=True, exist_ok=True)

    # Create standard System.framework symlinks and <System/...> compatibility link.
    fw_root = overlay / "System/Library/Frameworks/System.framework"
    fw_priv_link = fw_root / "PrivateHeaders"
    if not fw_priv_link.exists() and not fw_priv_link.is_symlink():
        try:
            os.symlink("Versions/B/PrivateHeaders", fw_priv_link)
        except OSError:
            pass
    system_inc_link = local_inc / "System"
    if not system_inc_link.exists() and not system_inc_link.is_symlink():
        try:
            os.symlink("../../System/Library/Frameworks/System.framework/Versions/B/PrivateHeaders",
                       system_inc_link)
        except OSError:
            pass

    manifest = {
        "sdk_root": str(sdk),
        "unifdef": unifdef_bin,
        "excluded_non_redistributable": list(EXCLUDED_SUBTREES),
        "bsd_xcconfig": None,
        "availability_generated": [],
        "counts": {},
        "key_headers": {},
    }

    # 1. Official Apple CoreOSMakefiles BSD.xcconfig
    bsd_src = src / "CoreOSMakefiles/Xcode/BSD.xcconfig"
    if bsd_src.is_file():
        shutil.copyfile(bsd_src, coreos_dst)
        manifest["bsd_xcconfig"] = str(coreos_dst)

    # 2. Official Apple AvailabilityVersions -> dyld/VersionMap.h and dyld/for_dyld_priv.inc
    avail_dir = src / "AvailabilityVersions"
    ruby_bin = shutil.which("ruby")
    if avail_dir.is_dir() and ruby_bin:
        dyld_inc = local_inc / "dyld"
        dyld_inc.mkdir(parents=True, exist_ok=True)
        for script_name, out_name in (
            ("build_version_map.rb", "VersionMap.h"),
            ("print_dyld_os_versions.rb", "for_dyld_priv.inc"),
        ):
            script = avail_dir / script_name
            avail_pl = avail_dir / "availability.pl"
            if script.is_file() and avail_pl.is_file():
                out_path = dyld_inc / out_name
                generated = subprocess.check_output([ruby_bin, str(script), str(avail_pl)])
                out_path.write_bytes(generated)
                manifest["availability_generated"].append(f"dyld/{out_name}")

    # 3. XNU private headers -> System.framework/Versions/B/PrivateHeaders
    xnu = src / "xnu"
    xnu_priv_count = 0
    unifdef_stats = {}
    xnu_mappings = (
        ("bsd/sys", "sys", True),
        ("bsd/pthread", "pthread", False),
        ("bsd/net", "net", False),
        ("bsd/netinet", "netinet", False),
        ("bsd/netinet6", "netinet6", False),
        ("bsd/nfs", "nfs", False),
        ("bsd/skywalk", "skywalk", False),
        ("bsd/skywalk/core", "skywalk", False),
        ("bsd/skywalk/channel", "skywalk", False),
        ("bsd/skywalk/mem", "skywalk", False),
        ("bsd/skywalk/nexus", "skywalk", False),
        ("bsd/skywalk/packet", "skywalk", False),
        ("bsd/skywalk/namespace", "skywalk", False),
        ("bsd/bsm", "bsm", False),
        ("bsd/machine", "machine", False),
        ("bsd/arm", "arm", False),
        ("osfmk/machine", "machine", False),
        ("osfmk/arm", "arm", False),
        ("osfmk/arm64", "arm64", False),
        ("osfmk/mach", "mach", True),
        ("libsyscall/mach/mach", "mach", False),
        ("osfmk/kern", "kern", False),
        ("osfmk/vm", "vm", False),
        ("libkern/firehose", "firehose", False),
        ("libkern/os", "os", True),
        ("libsyscall/os", "os", True),
        ("EXTERNAL_HEADERS/architecture", "architecture", True),
        ("EXTERNAL_HEADERS/mach-o", "mach-o", True),
        ("EXTERNAL_HEADERS/sys", "sys", True),
    )
    for rel_src, rel_dst, recursive in xnu_mappings:
        staged = stage_tree(
            xnu / rel_src,
            priv_hdrs / rel_dst,
            unifdef_bin=unifdef_bin,
            recursive=recursive,
            stats=unifdef_stats,
        )
        xnu_priv_count += len(staged)
    manifest["unifdef_stats"] = unifdef_stats

    for rel_src, rel_dst in (
        ("osfmk/arm64/asm.h", "mach/arm64/asm.h"),
        ("libsyscall/wrappers/_libkernel_init.h", "_libkernel_init.h"),
        ("libsyscall/wrappers/libproc/libproc.h", "libproc.h"),
        ("libsyscall/wrappers/libproc/libproc_private.h", "libproc_private.h"),
        ("libsyscall/wrappers/libproc/libproc_internal.h", "libproc_internal.h"),
        ("libsyscall/wrappers/spawn/spawn_private.h", "spawn_private.h"),
        ("libkern/libkern/OSReturn.h", "libkern/OSReturn.h"),
        ("libkern/libkern/OSKextLib.h", "libkern/OSKextLib.h"),
        ("libkern/libkern/OSCrossEndian.h", "libkern/OSCrossEndian.h"),
        ("iokit/IOKit/IOReturn.h", "IOKit/IOReturn.h"),
    ):
        if stage_file(xnu / rel_src, priv_hdrs / rel_dst, unifdef_bin=unifdef_bin):
            xnu_priv_count += 1

    # Also stage official apple-oss-distributions/architecture (e.g. arm/asm_help.h)
    arch_dir = src / "architecture"
    arch_count = 0
    if arch_dir.is_dir():
        arch_count = len(stage_tree(
            arch_dir,
            local_inc / "architecture",
            sdk_include=sdk_include / "architecture",
            skip_existing_in_sdk=True,
            recursive=True,
        ))
    manifest["counts"]["architecture_headers"] = arch_count

    # Also copy non-colliding XNU private headers into usr/local/include so both
    # <System/...> and direct <machine/cpu_capabilities.h> / <os/base_private.h> work
    # without shadowing public SDK headers in usr/include.
    xnu_local_count = len(stage_tree(
        priv_hdrs,
        local_inc,
        sdk_include=sdk_include,
        skip_existing_in_sdk=True,
        recursive=True,
    ))
    # Explicitly expose XNU's unifdef-cleaned PRIVATE extensions whose PRIVATE
    # sections are stripped out of public iPhoneOS SDK headers:
    # - sys/attr.h (FSOPT_UTIMES_NULL for Libsyscall/wrappers/utimensat.c)
    # - sys/dirent.h (getdirentries64_flags_t for Libc)
    # - sys/event.h (struct kevent_qos_s for sys/proc_info.h / Libsyscall / dyld)
    # - mach/thread_switch.h (SWITCH_OPTION_OSLOCK_DEPRESS for libplatform)
    # - mach/thread_policy.h (thread_qos_t / THREAD_QOS_* for libpthread)
    # - mach/message.h (mach_msg2 / MACH64_SEND_KOBJECT_CALL for Libsyscall)
    # - mach/mach_traps.h (semaphore_*_trap prototypes for Libsyscall/mach/semaphore.c)
    # - mach/semaphore.h (SEMAPHORE_* private flags for Libsyscall)
    # - mach/{host,task,thread}_special_ports.h (align special port counts with xnu-8796.141.3 port_descriptions.c)
    # - sys/proc.h (pid_shutdown_sockets for Libsyscall/wrappers/pid_shutdown_networking.c)
    # - sys/fcntl.h (F_OFD_* / F_OPENFROM for Libsyscall/wrappers/fcntl.c & open-base.c)
    # - sys/resource.h (IOPOL_CMD_GET / IOPOL_CMD_SET for Libsyscall/wrappers/getiopolicy_np.c)
    # - sys/commpage.h, sys/kdebug.h, sys/log_data.h, sys/snapshot.h, sys/clonefile.h
    #   (present in public SDK with PRIVATE sections stripped; needed by mach_init.c & wrappers)
    # - mach/mach_time.h (mach_boottime_usec / mach_get_times for Libsyscall/wrappers/mach_*.c)
    # - net/if_var.h, netinet/in.h, netinet/tcp.h (PRIVATE sub-includes for Skywalk wrappers)
    for force_rel in (
        "sys/attr.h",
        "sys/dirent.h",
        "sys/event.h",
        "sys/proc.h",
        "sys/fcntl.h",
        "sys/resource.h",
        "sys/commpage.h",
        "sys/kdebug.h",
        "sys/log_data.h",
        "sys/snapshot.h",
        "sys/clonefile.h",
        "net/if_var.h",
        "netinet/in.h",
        "netinet/tcp.h",
        "mach/thread_switch.h",
        "mach/thread_policy.h",
        "mach/message.h",
        "mach/mach_traps.h",
        "mach/semaphore.h",
        "mach/mach_time.h",
        "mach/host_special_ports.h",
        "mach/task_special_ports.h",
        "mach/thread_special_ports.h",
    ):
        src_h = priv_hdrs / force_rel
        if src_h.is_file():
            dst_h = local_inc / force_rel
            dst_h.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src_h, dst_h)
            xnu_local_count += 1
    manifest["counts"]["xnu_private_headers"] = xnu_priv_count
    manifest["counts"]["xnu_local_non_colliding"] = xnu_local_count

    # 4. libplatform private headers
    lp_count = len(stage_tree(
        src / "libplatform/private",
        local_inc,
        sdk_include=sdk_include,
        skip_existing_in_sdk=True,
        recursive=True,
    ))
    manifest["counts"]["libplatform_private"] = lp_count

    # 5. Libsystem alloc_once_private.h
    if stage_file(src / "Libsystem/alloc_once_private.h", local_inc / "os/alloc_once_private.h"):
        manifest["counts"]["libsystem_private"] = 1

    # 6. Libc private headers (including System/atexit.h, libc_private.h, subsystem.h)
    libc = src / "Libc"
    libc_count = 0
    if stage_file(libc / "stdlib/FreeBSD/atexit.h", priv_hdrs / "atexit.h"):
        libc_count += 1
    for rel_src, rel_dst in (
        ("darwin/libc_private.h", "libc_private.h"),
        ("darwin/subsystem.h", "subsystem.h"),
        ("darwin/os_variant_private.h", "os/variant_private.h"),
        ("include/crt_externs.h", "crt_externs.h"),
        ("include/_libc_init.h", "_libc_init.h"),
        ("include/libc.h", "libc.h"),
        ("gen/thread_stack_pcs.h", "thread_stack_pcs.h"),
        ("os/assumes.h", "os/assumes.h"),
    ):
        if stage_file(libc / rel_src, local_inc / rel_dst, sdk_include=sdk_include, rel_check=rel_dst):
            libc_count += 1
    # Also stage Libc private/os headers if present
    libc_count += len(stage_tree(
        libc / "darwin",
        local_inc,
        sdk_include=sdk_include,
        skip_existing_in_sdk=True,
        recursive=False,
    ))
    manifest["counts"]["libc_private"] = libc_count

    # 7. libpthread private headers
    lpt = src / "libpthread"
    lpt_count = 0
    lpt_count += len(stage_tree(lpt / "private/pthread", local_inc / "pthread",
                                sdk_include=sdk_include / "pthread", skip_existing_in_sdk=True))
    lpt_count += len(stage_tree(lpt / "private/sys", local_inc / "sys",
                                sdk_include=sdk_include / "sys", skip_existing_in_sdk=True))
    lpt_count += len(stage_tree(lpt / "private", local_inc,
                                sdk_include=sdk_include, skip_existing_in_sdk=True, recursive=False))
    lpt_count += len(stage_tree(lpt / "include/pthread", local_inc / "pthread",
                                sdk_include=sdk_include / "pthread", skip_existing_in_sdk=True))
    # Keep XNU's newer pthread/priority_private.h authoritative (defines _pthread_priority_relpri / _pthread_priority_has_qos)
    if (priv_hdrs / "pthread/priority_private.h").is_file():
        shutil.copyfile(priv_hdrs / "pthread/priority_private.h", local_inc / "pthread/priority_private.h")
    manifest["counts"]["libpthread_private"] = lpt_count

    # 8. libmalloc and libclosure private headers
    lm_count = len(stage_tree(src / "libmalloc/private", local_inc / "malloc",
                              sdk_include=sdk_include / "malloc", skip_existing_in_sdk=True))
    lm_count += len(stage_tree(src / "libmalloc/private", local_inc,
                               sdk_include=sdk_include, skip_existing_in_sdk=True, recursive=False))
    manifest["counts"]["libmalloc_private"] = lm_count

    lc_count = 0
    for hdr in ("Block.h", "Block_private.h"):
        if stage_file(src / "libclosure" / hdr, local_inc / hdr,
                      sdk_include=sdk_include, rel_check=hdr):
            lc_count += 1
    manifest["counts"]["libclosure_private"] = lc_count

    # 9. dyld private headers (dlfcn_private.h, mach-o/dyld_priv.h)
    dyld_priv_count = 0
    for rel_src, rel_dst in (
        ("include/dlfcn_private.h", "dlfcn_private.h"),
        ("include/mach-o/dyld_priv.h", "mach-o/dyld_priv.h"),
    ):
        if stage_file(src / "dyld" / rel_src, local_inc / rel_dst,
                      sdk_include=sdk_include, rel_check=rel_dst):
            dyld_priv_count += 1
    manifest["counts"]["dyld_private"] = dyld_priv_count

    # 10. Generate Availability compatibility header for bridgeos/driverkit tokens
    # omitted from public iPhoneOS 18.5 SDK AvailabilityInternal.h while preserving
    # all iOS availability checks unchanged.
    compat_lines = [
        "/* Auto-generated SDK availability compatibility for Apple OSS headers */",
        "#ifndef __A135F_AVAILABILITY_COMPAT_H__",
        "#define __A135F_AVAILABILITY_COMPAT_H__",
        "#ifndef __ASSEMBLER__",
    ]
    debug_lines = []
    avail_files = [
        sdk_include / "Availability.h",
        sdk_include / "AvailabilityInternal.h",
        sdk_include / "AvailabilityInternalLegacy.h",
    ]
    avail_text = ""
    for af in avail_files:
        if af.is_file():
            avail_text += af.read_text(encoding="utf-8", errors="ignore") + "\n"
    import re
    defined_macros = set(re.findall(r"^\s*#\s*define\s+([A-Za-z0-9_]+)", avail_text, re.M))
    # Mirror watchos macro patterns for bridgeos and driverkit only if absent in SDK.
    watchos_defs = re.findall(
        r"^\s*#\s*define\s+([A-Za-z0-9_]*watchos[A-Za-z0-9_]*)(\([^)]*\))?\s+(.+)$",
        avail_text,
        re.M,
    )
    for mname, margs, mbody in watchos_defs:
        if not any(tok in mname for tok in ("API_A", "API_U", "API_D", "API_O", "PLATFORM_")):
            continue
        debug_lines.append(f"#define {mname}{margs} {mbody}")
        for plat in ("bridgeos", "driverkit"):
            pname = mname.replace("watchos", plat)
            if pname in defined_macros:
                continue
            pbody = mbody.replace("watchos", plat)
            compat_lines.append(f"#ifndef {pname}")
            compat_lines.append(f"#define {pname}{margs} {pbody}")
            compat_lines.append("#endif")
            defined_macros.add(pname)
    # Fallback explicit definitions if SDK used a different prefix pattern
    for plat in ("bridgeos", "driverkit"):
        fallbacks = (
            (f"__API_AVAILABLE_PLATFORM_{plat}", "(x)", f"{plat},introduced=x"),
            (f"__API_UNAVAILABLE_PLATFORM_{plat}", "", f"{plat},unavailable"),
            (f"__API_DEPRECATED_PLATFORM_{plat}", "(x,y)", f"{plat},introduced=x,deprecated=y"),
            (f"__API_OBSOLETED_PLATFORM_{plat}", "(x,y,z)", f"{plat},introduced=x,deprecated=y,obsoleted=z"),
            (f"__API_A_{plat}", "(x)", f"{plat},introduced=x"),
            (f"__API_U_{plat}", "", f"{plat},unavailable"),
            (f"__API_D_{plat}", "(x,y)", f"{plat},introduced=x,deprecated=y"),
            (f"__API_O_{plat}", "(x,y,z)", f"{plat},introduced=x,deprecated=y,obsoleted=z"),
        )
        for pname, pargs, pbody in fallbacks:
            if pname not in defined_macros:
                compat_lines.append(f"#ifndef {pname}")
                compat_lines.append(f"#define {pname}{pargs} {pbody}")
                compat_lines.append("#endif")
                defined_macros.add(pname)
    compat_lines.extend([
        "/* XNU bsd/sys/cdefs.h PRIVATE branch-prediction macros stripped from public SDK */",
        "#ifndef __probable",
        "#define __probable(x) __builtin_expect(!!(x), 1)",
        "#endif",
        "#ifndef __improbable",
        "#define __improbable(x) __builtin_expect(!!(x), 0)",
        "#endif",
        "#endif /* !__ASSEMBLER__ */",
        "#endif /* __A135F_AVAILABILITY_COMPAT_H__ */",
        "",
    ])
    (overlay / "availability_compat.h").write_text("\n".join(compat_lines), encoding="utf-8")
    (overlay / "availability-debug.txt").write_text("\n".join(debug_lines) + "\n", encoding="utf-8")
    manifest["availability_compat_macros"] = len([l for l in compat_lines if l.startswith("#define ")]) - 1

    # Record verification status of key SPI headers
    key_checks = (
        "_simple.h",
        "os/lock_private.h",
        "os/base_private.h",
        "os/atomic_private.h",
        "os/alloc_once_private.h",
        "os/tsd.h",
        "platform/string.h",
        "libproc.h",
        "libproc_internal.h",
        "libc_private.h",
        "subsystem.h",
        "machine/cpu_capabilities.h",
        "mach/arm64/asm.h",
        "architecture/arm/asm_help.h",
        "sys/kdebug_private.h",
        "kern/kcdata.h",
        "pthread/tsd_private.h",
        "dlfcn_private.h",
        "dyld/VersionMap.h",
        "dyld/for_dyld_priv.inc",
        "System/sys/codesign.h",
        "System/sys/csr.h",
        "System/sys/reason.h",
        "System/machine/cpu_capabilities.h",
        "System/mach/dyld_pager.h",
        "System/atexit.h",
    )
    for rel in key_checks:
        if rel.startswith("System/"):
            p = priv_hdrs / rel[len("System/"):]
        else:
            p = local_inc / rel
        manifest["key_headers"][rel] = p.is_file()

    (overlay / "overlay-manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    main()
