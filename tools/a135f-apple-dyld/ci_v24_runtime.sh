#!/bin/bash
# Build official Apple open-source ARM64 iPhoneOS static archives for v0.24
# Extended Apple Runtime (libsystem_kernel, libplatform_dyld, full libpthread,
# libc_dyld, libclosure, libmalloc, libdispatch, and clean Libc runtime units).
set -euo pipefail

source_root="$1"
work="$2"
tools_dir="$(cd "$(dirname "$0")" && pwd)"
mkdir -p "$work/logs" "$work/archives"
work="$(cd "$work" && pwd)"
source_root="$(cd "$source_root" && pwd)"
logs="$work/logs"

sdk="$(xcrun --sdk iphoneos --show-sdk-path)"
overlay="$work/overlay"

xcodebuild -version | tee "$logs/xcode-version.txt"

python3 "$tools_dir/stage_oss_overlay.py" "$source_root" "$sdk" "$overlay" \
    >"$logs/overlay-stage.log" 2>&1
cp "$overlay/overlay-manifest.json" "$logs/overlay-manifest.json"

bsd_xcconfig="$overlay/CoreOSMakefiles/Xcode/BSD.xcconfig"
if [[ ! -f "$bsd_xcconfig" ]]; then
    echo "Missing official CoreOSMakefiles BSD.xcconfig" >&2
    exit 1
fi

local_inc="$overlay/usr/local/include"
fw_root="$overlay/System/Library/Frameworks"
compat_hdr="$overlay/availability_compat.h"

# Redirect CoreOSMakefiles BSD.xcconfig in disposable CI checkouts.
for cfg in \
    "$source_root/xnu/libsyscall/Libsyscall.xcconfig" \
    "$source_root/libpthread/xcodescripts/pthread.xcconfig" \
    "$source_root/Libc/xcodescripts/libc.xcconfig"; do
    if [[ -f "$cfg" ]]; then
        python3 - "$cfg" "$bsd_xcconfig" <<'PY'
import pathlib, sys
p = pathlib.Path(sys.argv[1])
bsd = sys.argv[2]
txt = p.read_text(encoding="utf-8")
needle = "<DEVELOPER_DIR>/Makefiles/CoreOS/Xcode/BSD.xcconfig"
if needle in txt:
    p.write_text(txt.replace(needle, bsd), encoding="utf-8")
PY
    fi
done

compile_syscalls="$source_root/xnu/libsyscall/xcodescripts/compile-syscalls.pl"
if [[ -f "$compile_syscalls" ]]; then
    python3 - "$compile_syscalls" "$local_inc" "$source_root/xnu/osfmk" <<'PY'
import pathlib, sys
p = pathlib.Path(sys.argv[1])
local_inc, osfmk = sys.argv[2], sys.argv[3]
txt = p.read_text(encoding="utf-8")
needle = '"/System/Library/Frameworks/System.framework/PrivateHeaders",'
if needle in txt:
    extra = f'{needle}\n\t"-I{local_inc}",\n\t"-I{osfmk}",'
    p.write_text(txt.replace(needle, extra, 1), encoding="utf-8")
PY
fi

mig_script="$source_root/xnu/libsyscall/xcodescripts/mach_install_mig.sh"
if [[ -f "$mig_script" ]]; then
    python3 - "$mig_script" <<'PY'
import pathlib, sys
p = pathlib.Path(sys.argv[1])
txt = p.read_text(encoding="utf-8")
needle = 'export MIGCC'
if needle in txt and 'IPHONEOS_DEPLOYMENT_TARGET=10.0' not in txt:
    p.write_text(txt.replace(needle, needle + '\nexport IPHONEOS_DEPLOYMENT_TARGET=10.0', 1), encoding="utf-8")
PY
fi

pthread_cfg="$source_root/libpthread/xcodescripts/pthread.xcconfig"
if [[ -f "$pthread_cfg" ]]; then
    python3 - "$pthread_cfg" <<'PY'
import pathlib, sys
p = pathlib.Path(sys.argv[1])
txt = p.read_text(encoding="utf-8")
needle = "DISABLED_WARNING_CFLAGS ="
if needle in txt and "-Wno-incompatible-function-pointer-types" not in txt:
    p.write_text(
        txt.replace(needle, needle + " -Wno-incompatible-function-pointer-types", 1),
        encoding="utf-8",
    )
PY
fi

arc4_src="$source_root/Libc/gen/FreeBSD/arc4random.c"
if [[ -f "$arc4_src" ]]; then
    python3 - "$arc4_src" <<'PY'
import pathlib, sys
p = pathlib.Path(sys.argv[1])
txt = p.read_text(encoding="utf-8")
needle = "#if !TARGET_OS_DRIVERKIT\n#define OS_CRASH_ENABLE_EXPERIMENTAL_LIBTRACE 1"
repl = "#if !TARGET_OS_DRIVERKIT && !defined(VARIANT_STATIC)\n#define OS_CRASH_ENABLE_EXPERIMENTAL_LIBTRACE 1"
if needle in txt:
    p.write_text(txt.replace(needle, repl, 1), encoding="utf-8")
PY
fi

record_archive() {
    local name="$1" archive="$2" destination="$3"
    if [[ ! -f "$archive" ]] || [[ "$(xcrun lipo -archs "$archive")" != arm64 ]]; then
        printf '%s: expected an arm64 static archive at %s\n' "$name" "$archive"
        return 1
    fi
    xcrun ar -t "$archive" >"$logs/$name.members"
    xcrun nm -gUj "$archive" >"$logs/$name.symbols" 2>/dev/null || true
    install -m 644 "$archive" "$work/archives/$destination"
    shasum -a 256 "$work/archives/$destination" >>"$logs/archives.sha256"
    printf '%s: built arm64 archive %s (%s members, %s exported symbols)\n' \
        "$name" "$destination" "$(wc -l <"$logs/$name.members" | tr -d ' ')" \
        "$(wc -l <"$logs/$name.symbols" | tr -d ' ')" | tee -a "$logs/bootstrap-summary.txt"
}

build_archive() {
    local name="$1" project="$2" target="$3" product="$4" destination="$5" version="$6"
    shift 6
    local output="$work/$name"
    local log="$logs/$name.log"
    local archive=""
    local count=0
    if ! xcodebuild -project "$source_root/$project" -target "$target" -configuration Release \
        -sdk iphoneos ARCHS=arm64 ONLY_ACTIVE_ARCH=NO IPHONEOS_DEPLOYMENT_TARGET=16.0 \
        CODE_SIGNING_ALLOWED=NO CODE_SIGNING_REQUIRED=NO CODE_SIGN_IDENTITY= \
        GCC_TREAT_WARNINGS_AS_ERRORS=NO LLVM_LTO=NO \
        "GCC_PREFIX_HEADER=$compat_hdr" GCC_PRECOMPILE_PREFIX_HEADER=NO \
        "SYSTEM_HEADER_SEARCH_PATHS=\"$local_inc\" \$(inherited)" \
        "SYSTEM_FRAMEWORK_SEARCH_PATHS=\$(inherited) \"$fw_root\"" \
        "RC_ProjectSourceVersion=$version" "SYMROOT=$output/products" "OBJROOT=$output/objects" \
        "$@" build >"$log" 2>&1; then
        printf '%s: Apple target build failed, see %s\n' "$name" "$(basename "$log")" \
            | tee -a "$logs/bootstrap-summary.txt"
        return 1
    fi
    while IFS= read -r match; do
        archive="$match"
        count=$((count + 1))
    done < <(find "$output/products" -name "$product" -type f -print)
    if [[ "$count" != 1 ]]; then
        printf '%s: expected exactly one %s, found %d\n' "$name" "$product" "$count" \
            | tee -a "$logs/bootstrap-summary.txt"
        return 1
    fi
    record_archive "$name" "$archive" "$destination"
}

failed=0

# 1. Libsyscall_static (libsystem_kernel.a) + generated private MIG headers
mig_flags="-novouchers -I\"$source_root/xnu/osfmk\" -I\"$local_inc\" -I\"$sdk/usr/include\" -DKOBJECT_SERVER"
build_archive libsystem_kernel xnu/libsyscall/Libsyscall.xcodeproj Libsyscall_static \
    libsystem_kernel.a libsystem_kernel.a 8796.141.3 \
    "OTHER_MIGFLAGS=$mig_flags" || failed=1

mig_local_mach="$work/libsystem_kernel/products/Release-iphoneos/mig_hdr/local/include/mach"
if [[ -d "$mig_local_mach" ]]; then
    mkdir -p "$local_inc/mach"
    cp -f "$mig_local_mach"/*.h "$local_inc/mach/" 2>/dev/null || true
fi
mig_pub_mach="$work/libsystem_kernel/products/Release-iphoneos/mig_hdr/include/mach"
if [[ -d "$mig_pub_mach" ]]; then
    mkdir -p "$local_inc/mach"
    for h in mach_voucher.h mach_eventlink.h; do
        if [[ -f "$mig_pub_mach/$h" ]]; then
            cp -f "$mig_pub_mach/$h" "$local_inc/mach/$h"
        fi
    done
fi

# Declare _os_xbs_chrooted (defined in xnu/libsyscall/wrappers/_libkernel_init.c
# and exported by libsystem_kernel.a) for libpthread/src/pthread_mutex.c.
pmtx_src="$source_root/libpthread/src/pthread_mutex.c"
if [[ -f "$pmtx_src" ]]; then
    python3 - "$pmtx_src" <<'PY'
import pathlib, sys
p = pathlib.Path(sys.argv[1])
txt = p.read_text(encoding="utf-8")
decl = "extern bool _os_xbs_chrooted;\n"
if decl not in txt:
    p.write_text(txt.replace('#include "internal.h"\n', '#include "internal.h"\n' + decl, 1), encoding="utf-8")
PY
fi

# 2. Full official libpthread (libpthread generic -> libpthread.a with __pthread_init,
#    pthread_tsd.c, pthread_asm.s thread_start/start_wqthread, workqueue APIs)
mkdir -p "$overlay/libpthread_spis"
if [[ -f "$source_root/libpthread/include/pthread/pthread_spis.h" ]]; then
    cp -f "$source_root/libpthread/include/pthread/pthread_spis.h" "$overlay/libpthread_spis/pthread_spis.h"
fi
build_archive libpthread_generic libpthread/libpthread.xcodeproj 'libpthread generic' \
    libpthread.a libpthread.a 514.100.2 \
    "HEADER_SEARCH_PATHS=\$(inherited) \"$overlay/libpthread_spis\"" || failed=1

# 3. Libc libc_dyld (libc.a)
build_archive libc Libc/Libc.xcodeproj libc_dyld libc_dyld.a libc.a 1534.100.14 \
    "SDK_SYSTEM_FRAMEWORK_HEADERS=$sdk/usr/include" \
    "SYSTEM_FRAMEWORK_HEADERS=$sdk/usr/include" \
    "WARNING_CFLAGS=-Wall -Wno-nullability-completeness" || failed=1

# 3b. Diagnostic probes of the full open-source Libc static archive (libc_static).
# A failure documents which closed-source components (libtrace os/log_private.h,
# CrashReporterClient, xpc) block a full libsystem_c on the iPhoneOS SDK.
build_archive libc_full_ios Libc/Libc.xcodeproj libc_static libc.a libc_full_ios.a 1534.100.14 \
    "SDK_SYSTEM_FRAMEWORK_HEADERS=$sdk/usr/include" \
    "SYSTEM_FRAMEWORK_HEADERS=$sdk/usr/include" \
    "WARNING_CFLAGS=-Wall -Wno-nullability-completeness" || true
build_archive libc_full_dk Libc/Libc.xcodeproj libc_static libc.a libc_full_dk.a 1534.100.14 \
    "SDK_SYSTEM_FRAMEWORK_HEADERS=$sdk/usr/include" \
    "SYSTEM_FRAMEWORK_HEADERS=$sdk/usr/include" \
    "GCC_PREPROCESSOR_DEFINITIONS=\$(inherited) TARGET_OS_DRIVERKIT=1" \
    "WARNING_CFLAGS=-Wall -Wno-nullability-completeness" || true

# 4. libplatform_dyld.a
if python3 "$tools_dir/build_libplatform_dyld.py" \
    "$source_root/libplatform" "$sdk" "$overlay" \
    "$work/libplatform/libplatform_dyld.a" --work "$work/libplatform" \
    >"$logs/libplatform.log" 2>&1; then
    record_archive libplatform "$work/libplatform/libplatform_dyld.a" libplatform_dyld.a || failed=1
else
    failed=1
fi

# In libdispatch-1415.140.2/src/queue_internal.h, struct dispatch_workloop_attr_s
# (line 482) embeds dispatch_pthread_root_queue_observer_hooks_s by value before
# its typedef at line 696. Hoist the typedef above dispatch_workloop_attr_s in
# the disposable CI checkout.
qint_src="$source_root/libdispatch/src/queue_internal.h"
if [[ -f "$qint_src" ]]; then
    python3 - "$qint_src" <<'PY'
import pathlib, sys
p = pathlib.Path(sys.argv[1])
txt = p.read_text(encoding="utf-8")
block = (
    "typedef struct dispatch_pthread_root_queue_observer_hooks_s {\n"
    "\tvoid (*queue_will_execute)(dispatch_queue_t queue);\n"
    "\tvoid (*queue_did_execute)(dispatch_queue_t queue);\n"
    "} dispatch_pthread_root_queue_observer_hooks_s;\n"
    "typedef dispatch_pthread_root_queue_observer_hooks_s\n"
    "\t\t*dispatch_pthread_root_queue_observer_hooks_t;\n"
)
anchor = "typedef struct dispatch_workloop_attr_s *dispatch_workloop_attr_t;\n"
if block in txt and anchor in txt and txt.index(block) > txt.index(anchor):
    txt = txt.replace(block, "", 1).replace(anchor, block + "\n" + anchor, 1)
    p.write_text(txt, encoding="utf-8")
PY
fi

# In TARGET_OS_DRIVERKIT=1 mode, public iPhoneOS SDK <stdlib.h> hides BSD reallocf,
# even though reallocf is exported by our official libc.a (Libc-1534.100.14).
lm_src="$source_root/libmalloc/src/malloc.c"
if [[ -f "$lm_src" ]]; then
    python3 - "$lm_src" <<'PY'
import pathlib, sys
p = pathlib.Path(sys.argv[1])
txt = p.read_text(encoding="utf-8")
needle = "void *\nreallocarrayf("
decl = "extern void *reallocf(void *, size_t);\n"
if needle in txt and decl not in txt:
    p.write_text(txt.replace(needle, decl + needle, 1), encoding="utf-8")
PY
fi

# 5. v0.24 extended runtime archives: libclosure.a, libmalloc.a, libdispatch.a, libc_v24_extra.a
if ! python3 "$tools_dir/build_v24_archives.py" \
    "$source_root" "$sdk" "$overlay" "$work/v24" "$work/archives" "$logs" \
    >"$logs/v24-archives.log" 2>&1; then
    failed=1
fi

# Record SHA-256 and symbol inventories for the new v0.24 archives
for name in libclosure libmalloc libdispatch libc_v24_extra; do
    arch="$work/archives/${name}.a"
    if [[ -f "$arch" ]]; then
        xcrun ar -t "$arch" >"$logs/$name.members" || true
        xcrun nm -gUj "$arch" >"$logs/$name.symbols" 2>/dev/null || true
        shasum -a 256 "$arch" >>"$logs/archives.sha256"
    fi
done

cat "$logs/v24-summary.txt" 2>/dev/null || true
exit "$failed"
