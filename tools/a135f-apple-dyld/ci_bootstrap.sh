#!/bin/bash
# Build official Apple open-source ARM64 iPhoneOS bootstrap archives and audit
# upstream dyld-1066.8 + libdyld.dylib against the active public iPhoneOS SDK.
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
ls -1d /Applications/Xcode*.app >"$logs/installed-xcodes.txt" 2>&1 || true
ls -la "$sdk/usr/lib/system" >"$logs/sdk-usr-lib-system.txt" 2>&1 || true
if [[ -f "$sdk/usr/include/Availability.h" ]]; then
    nl -ba "$sdk/usr/include/Availability.h" | sed -n '495,530p' >"$logs/sdk-availability-snippet.txt" || true
fi

# Stage the complete official Apple OSS overlay (no fake closed-source stubs,
# no evaluation-only corecrypto headers).
python3 "$tools_dir/stage_oss_overlay.py" "$source_root" "$sdk" "$overlay" \
    >"$logs/overlay-stage.log" 2>&1
cp "$overlay/overlay-manifest.json" "$logs/overlay-manifest.json"
cp "$overlay/availability_compat.h" "$logs/availability_compat.h" 2>/dev/null || true
cp "$overlay/availability-debug.txt" "$logs/availability-debug.txt" 2>/dev/null || true

bsd_xcconfig="$overlay/CoreOSMakefiles/Xcode/BSD.xcconfig"
if [[ ! -f "$bsd_xcconfig" ]]; then
    echo "Missing official CoreOSMakefiles BSD.xcconfig" >&2
    exit 1
fi

priv_hdrs="$overlay/System/Library/Frameworks/System.framework/Versions/B/PrivateHeaders"
local_inc="$overlay/usr/local/include"
fw_root="$overlay/System/Library/Frameworks"
compat_hdr="$overlay/availability_compat.h"

# Redirect only the CoreOSMakefiles BSD.xcconfig include in the disposable CI
# checkouts to the pinned official Apple CoreOSMakefiles-79 copy.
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

# Allow xnu/libsyscall/xcodescripts/compile-syscalls.pl to locate staged open-source
# ARM64 syscall macros (<mach/arm/syscall_sw.h>) in the overlay alongside the SDK.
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

# Allow xnu/libsyscall/xcodescripts/mach_install_mig.sh to keep upstream
# MACHINE_ARCH=armv7 (required so mach_vm_internal.h matches vm_map.h) even when
# the outer ARM64 build sets IPHONEOS_DEPLOYMENT_TARGET=16.0 (armv7 max is 10.0).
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

# Xcode 16.4 / Clang 17 promotes -Wincompatible-function-pointer-types to an
# error; libpthread-514.100.2 (Xcode 14 era) passes void(pthread_globals_t) to
# os_alloc_once(os_function_t) in src/inline_internal.h:256. Append the flag to
# DISABLED_WARNING_CFLAGS in the disposable CI checkout.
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

# In Libc/gen/FreeBSD/arc4random.c, VARIANT_STATIC (libc_dyld) explicitly
# avoids both corecrypto/ccrng.h and os_crash() (lines 56, 139, 148 use abort()),
# but line 47 omitted '&& !defined(VARIANT_STATIC)' before defining
# OS_CRASH_ENABLE_EXPERIMENTAL_LIBTRACE, unnecessarily pulling closed-source
# libtrace <os/log_private.h>. Guard line 47 in the disposable CI checkout.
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
    install -m 644 "$archive" "$overlay/usr/local/lib/dyld/$destination"
    install -m 644 "$archive" "$work/archives/$destination"
    shasum -a 256 "$overlay/usr/local/lib/dyld/$destination" >>"$logs/archives.sha256"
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

# 1. Libsyscall_static (libsystem_kernel.a)
mig_flags="-novouchers -I\"$source_root/xnu/osfmk\" -I\"$local_inc\" -I\"$sdk/usr/include\" -DKOBJECT_SERVER"
build_archive libsystem_kernel xnu/libsyscall/Libsyscall.xcodeproj Libsyscall_static \
    libsystem_kernel.a libsystem_kernel.a 8796.141.3 \
    "OTHER_MIGFLAGS=$mig_flags" || failed=1

# Propagate generated private MIG headers (notably mach/mach_vm.h, which public
# iPhoneOS SDK replaces with an '#error unsupported' stub) into the overlay.
mig_local_mach="$work/libsystem_kernel/products/Release-iphoneos/mig_hdr/local/include/mach"
if [[ -d "$mig_local_mach" ]]; then
    mkdir -p "$local_inc/mach"
    cp -f "$mig_local_mach"/*.h "$local_inc/mach/" 2>/dev/null || true
fi

# 2. libpthread dyld (libpthread_dyld.a)
# Stage only pthread_spis.h in an isolated include dir so #include "pthread_spis.h"
# resolves to libpthread-514.100.2's header without letting include/pthread/spawn.h
# shadow public SDK <spawn.h>.
mkdir -p "$overlay/libpthread_spis"
if [[ -f "$source_root/libpthread/include/pthread/pthread_spis.h" ]]; then
    cp -f "$source_root/libpthread/include/pthread/pthread_spis.h" "$overlay/libpthread_spis/pthread_spis.h"
fi
build_archive libpthread libpthread/libpthread.xcodeproj 'libpthread dyld' \
    libpthread_dyld.a libpthread_dyld.a 514.100.2 \
    "HEADER_SEARCH_PATHS=\$(inherited) \"$overlay/libpthread_spis\"" || failed=1

# 3. Libc libc_dyld (libc_dyld.a -> libc.a)
# Keep SDK usr/include first for sys/cdefs.h feature macros and header patching.
build_archive libc Libc/Libc.xcodeproj libc_dyld libc_dyld.a libc.a 1534.100.14 \
    "SDK_SYSTEM_FRAMEWORK_HEADERS=$sdk/usr/include" \
    "SYSTEM_FRAMEWORK_HEADERS=$sdk/usr/include" \
    "WARNING_CFLAGS=-Wall -Wno-nullability-completeness" || failed=1

# 4. libplatform dyld static archive (libplatform_dyld.a)
if python3 "$tools_dir/build_libplatform_dyld.py" \
    "$source_root/libplatform" "$sdk" "$overlay" \
    "$work/libplatform/libplatform_dyld.a" --work "$work/libplatform" \
    >"$logs/libplatform.log" 2>&1; then
    record_archive libplatform "$work/libplatform/libplatform_dyld.a" libplatform_dyld.a || failed=1
else
    printf 'libplatform: partial or failed build, see libplatform.log\n' | tee -a "$logs/bootstrap-summary.txt"
    if [[ -f "$work/libplatform/libplatform_dyld.a" ]]; then
        record_archive libplatform "$work/libplatform/libplatform_dyld.a" libplatform_dyld.a || true
    fi
    failed=1
fi
cp "$work/libplatform/libplatform-summary.json" "$logs/libplatform-summary.json" 2>/dev/null || true

# 5. Attempt stock Xcode dyld + libdyld.dylib build with overlay + built archives
if python3 "$tools_dir/build_full.py" "$source_root/dyld" "$sdk" \
    --build "$work/full" --overlay "$overlay" --diagnose >"$logs/full-preflight.log" 2>&1; then
    cp "$work/full/products.json" "$logs/products.json"
    for prod in dyld libdyld.dylib; do
        found="$(find "$work/full/products" -name "$prod" -type f -print -quit || true)"
        if [[ -n "$found" ]]; then
            install -m 755 "$found" "$work/archives/$prod"
        fi
    done
else
    failed=1
fi

shopt -s nullglob
for log in "$work"/full/*.build.log; do
    cp "$log" "$logs/"
done

# 6. Full 36-unit dyld + 18-unit libdyld Apple Clang audit + cross-archive symbol ledger
python3 "$tools_dir/audit_dyld_units.py" \
    "$source_root/dyld" "$sdk" "$overlay" "$work/audit" \
    >"$logs/dyld-audit.log" 2>&1 || true
for f in dyld-audit.json audit-summary.txt dyld-unresolved-symbols.txt dyld-resolved-symbols.txt; do
    if [[ -f "$work/audit/$f" ]]; then
        cp "$work/audit/$f" "$logs/$f"
    fi
done

for log in "$logs"/*.log; do
    printf '\n=== %s ===\n' "$(basename "$log")"
    grep -m 15 -Ei 'fatal error:|error:|failed|undefined symbol' "$log" || true
done

exit "$failed"
