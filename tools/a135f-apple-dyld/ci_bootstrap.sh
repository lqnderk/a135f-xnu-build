#!/bin/bash
# Try the official static products against the active public iPhoneOS SDK.
set -euo pipefail

source_root="$1"
work="$2"
tools_dir="$(cd "$(dirname "$0")" && pwd)"
mkdir -p "$work/logs"
work="$(cd "$work" && pwd)"
source_root="$(cd "$source_root" && pwd)"
logs="$work/logs"

sdk="$(xcrun --sdk iphoneos --show-sdk-path)"
overlay="$work/overlay"
xcodebuild -version | tee "$logs/xcode-version.txt"

# Stage individual open SPI headers alongside the active SDK.
for header in _simple.h os/lock_private.h; do
    destination="$overlay/usr/local/include/$header"
    mkdir -p "$(dirname "$destination")"
    install -m 644 "$source_root/libplatform/private/$header" "$destination"
done
install -m 644 "$source_root/xnu/libsyscall/wrappers/libproc/libproc_internal.h" \
    "$overlay/usr/local/include/libproc_internal.h"

mkdir -p "$overlay/usr/local/lib/dyld"

build_archive() {
    local name="$1" project="$2" target="$3" product="$4" destination="$5" version="$6"
    local output="$work/$name"
    local log="$logs/$name.log"
    local archive=""
    local count=0
    if ! xcodebuild -project "$source_root/$project" -target "$target" -configuration Release \
        -sdk iphoneos ARCHS=arm64 ONLY_ACTIVE_ARCH=NO IPHONEOS_DEPLOYMENT_TARGET=16.0 \
        "SYSTEM_HEADER_SEARCH_PATHS=\$(inherited) \"$overlay/usr/local/include\"" \
        "RC_ProjectSourceVersion=$version" "SYMROOT=$output/products" "OBJROOT=$output/objects" \
        build >"$log" 2>&1; then
        printf '%s: Apple target build failed, see %s\n' "$name" "$(basename "$log")"
        return 1
    fi
    while IFS= read -r match; do
        archive="$match"
        count=$((count + 1))
    done < <(find "$output/products" -name "$product" -type f -print)
    if [[ "$count" != 1 ]] || [[ "$(xcrun lipo -archs "$archive")" != arm64 ]] ||
        ! xcrun ar -t "$archive" >"$logs/$name.members"; then
        printf '%s: expected exactly one arm64 archive\n' "$name"
        return 1
    fi
    if ! install -m 644 "$archive" "$overlay/usr/local/lib/dyld/$destination"; then
        return 1
    fi
    shasum -a 256 "$overlay/usr/local/lib/dyld/$destination" >>"$logs/archives.sha256"
}

failed=0
build_archive libsystem_kernel xnu/libsyscall/Libsyscall.xcodeproj Libsyscall_static \
    libsystem_kernel.a libsystem_kernel.a 8796.141.3 || failed=1
build_archive libpthread libpthread/libpthread.xcodeproj 'libpthread dyld' \
    libpthread_dyld.a libpthread_dyld.a 514.100.2 || failed=1
build_archive libc Libc/Libc.xcodeproj libc_dyld libc_dyld.a libc.a 1534.100.14 || failed=1

if python3 "$tools_dir/build_full.py" "$source_root/dyld" "$sdk" \
    --build "$work/full" --overlay "$overlay" --diagnose >"$logs/full-preflight.log" 2>&1; then
    cp "$work/full/products.json" "$logs/products.json"
else
    failed=1
fi

shopt -s nullglob
for log in "$work"/full/*.build.log; do
    cp "$log" "$logs/"
done

# Test real translation units even if Xcode rejects project configuration or
# provisioning early. These objects are diagnostic and never linked or uploaded.
if [[ "$failed" != 0 ]]; then
    clang="$(xcrun --sdk iphoneos --find clang)"
    mkdir -p "$work/clang-objects"
    compiler_flags=(
        --target=arm64-apple-ios16.0 -mcpu=cortex-a55 -isysroot "$sdk" -fblocks
        -I "$overlay/usr/local/include" -I "$source_root/Libc/darwin"
        -I "$source_root/dyld/include" -I "$source_root/dyld/dyld"
        -I "$source_root/dyld/common" -I "$source_root/dyld/libdyld"
    )
    compile_unit() {
        local name="$1" source="$2"
        shift 2
        if "$clang" "${compiler_flags[@]}" "$@" -c "$source_root/$source" \
            -o "$work/clang-objects/$name.o" >"$logs/clang-$name.log" 2>&1; then
            printf '%s: compiled original source to an object\n' "$name" |
                tee -a "$logs/clang-results.txt"
        else
            printf '%s: Apple Clang rejected the source\n' "$name" |
                tee -a "$logs/clang-results.txt"
        fi
    }
    compile_unit dyld-main dyld/dyld/dyldMain.cpp -std=c++20 -DBUILDING_DYLD=1
    compile_unit dyld-loader dyld/dyld/Loader.cpp -std=c++20 -DBUILDING_DYLD=1
    compile_unit dyld-glue dyld/dyld/glue.c -std=gnu2x -DBUILDING_DYLD=1
    compile_unit libdyld-glue dyld/libdyld/libdyldGlue.cpp -std=c++20 -DBUILDING_LIBDYLD=1
    compile_unit libc-subsystem Libc/darwin/subsystem.c -std=gnu11
    compile_unit libsyscall-mach-init xnu/libsyscall/mach/mach_init.c -std=gnu11
    compile_unit libpthread libpthread/src/pthread.c -std=gnu11 -DVARIANT_DYLD=1 \
        -I "$source_root/libpthread/private"
    compile_unit libplatform libplatform/src/init.c -std=gnu11 \
        -I "$source_root/libplatform/include" -I "$source_root/libplatform/internal"
fi

for log in "$logs"/*.log; do
    printf '\n%s\n' "$(basename "$log")"
    grep -m 12 -Ei 'fatal error:|error:|failed|undefined symbol' "$log" || true
done
exit "$failed"
