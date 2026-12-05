"""Build the full Apple dyld and libdyld targets with a prepared iPhoneOS SDK.

The SDK can be a local staging SDK assembled from authorized inputs. The
script uses Apple's project and does not modify the SDK, source or products.
"""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
from uuid import UUID

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS / "a135f-dynamic"))
from verify import command, load_commands


VERSION = "1066.8"
PROJECT_FILES = {
    "dyld.xcodeproj/project.pbxproj": "8cef43a3d6f033ebc826e80a39551da9fa87c5d6820f923319d24f94655c63a0",
    "configs/dyld.xcconfig": "0cdba61230b3b2039d76f4fba04e74924edc0cd7fffefc3c4079d9d19bcef980",
    "build-scripts/configure-dyld-archives.sh": "ebe175b5df257de995786aefc4204503a048dd240297ae8791a1b772e8fcc512",
    "dyld/dyldMain.cpp": "4488c9e498bac0cda401a44ab2114cf70226e9325fad5e10ff515b5290b5b61b",
    "dyld/glue.c": "069cd55fe0eca719eff6b7e77a90a131962c6ac17ab4a0a168be37f58fea1b0c",
    "configs/libdyld.xcconfig": "5be1f032c0a2192b31b64b901ed364938de364c93d4c6a23ca5dcd783430239a",
    "libdyld/libdyldGlue.cpp": "bd7942dbe56a7118b5563d5b4f23b6af9514960573d7d1ae2eb099d42a0d0910",
}
BOOTSTRAP_PROVIDERS = (
    ("libc.a", "libc_dyld.a"),
    ("libsystem_kernel.a",),
    ("libpthread_dyld.a",),
    ("libplatform_dyld.a",),
)
SPI_HEADERS = (
    "_simple.h", "os/lock_private.h", "CrashReporterClient.h", "libproc_internal.h",
    "libc_private.h", "corecrypto/ccdigest.h", "corecrypto/ccsha1.h", "corecrypto/ccsha2.h",
)


def describe_inputs(apple, sdk, overlay=None):
    for name, digest in PROJECT_FILES.items():
        if sha256((apple / name).read_bytes()).hexdigest() != digest:
            raise ValueError(f"{name}: expected the Apple dyld-{VERSION} source")
    archive_dir = (overlay or sdk) / "usr/local/lib/dyld"
    archives = sorted(
        p.name for p in archive_dir.glob("*.a")
        if p.is_file() and not any(lib in str(p) for lib in ("libcompiler_rt", "libunwind", "libc++abi"))
    )
    roots = (
        sdk / "usr/include",
        sdk / "usr/local/include",
        sdk / "System/Library/Frameworks/System.framework/PrivateHeaders",
    )
    if overlay:
        roots += (overlay / "usr/local/include",)
    headers = {
        name: [str(root / name) for root in roots if (root / name).is_file()]
        for name in SPI_HEADERS
    }
    return {
        "revision": VERSION,
        "sdk": str(sdk),
        "bootstrap_archives": archives,
        "missing_bootstrap_archives": [names[0] for names in BOOTSTRAP_PROVIDERS
                                       if not any(name in archives for name in names)],
        "headers": headers,
        "missing_headers": [name for name, matches in headers.items() if not matches],
        "optional_archives": {
            name: (sdk / "usr/local/lib" / name).is_file()
            for name in ("libCrashReporterClient.a", "libcorecrypto_static.a")
        },
        "native_xcode_available": sys.platform == "darwin" and bool(shutil.which("xcodebuild")),
    }


def inspect_product(path, kind):
    blob = path.read_bytes()
    try:
        commands = load_commands(blob, kind)
        uuid = str(UUID(bytes=command(commands, 0x1B)[8:]))
        platform, minimum_os, sdk_version, _ = struct.unpack_from("<4I", command(commands, 0x32), 8)
        _, _, sig_offset, sig_size = struct.unpack("<4I", command(commands, 0x1D))
    except (AssertionError, ValueError, struct.error) as error:
        raise ValueError(f"{path.name}: invalid Mach-O or missing iPhoneOS build metadata") from error
    if platform != 2:
        raise ValueError(f"{path.name}: expected iPhoneOS platform, found {platform}")
    rendezvous = False
    for tag, data in commands:
        if tag != 0x19:
            continue
        name, _, _, offset, size, maximum, initial, count, _ = struct.unpack_from("<16s4Q4I", data, 8)
        name = name.rstrip(b"\0")
        if len(data) != 72 + 80 * count or offset + size > len(blob):
            raise ValueError(f"{path.name}: invalid segment extent for {name!r}")
        if maximum & 6 == 6 or initial & 6 == 6:
            raise ValueError(f"{path.name}: writable executable segment {name!r}")
        if name == b"__DATA":
            rendezvous = any(data[72 + 80*i:88 + 80*i].rstrip(b"\0") == b"__dyld4"
                             for i in range(count))
    if not sig_offset or not sig_size or sig_offset + sig_size > len(blob):
        raise ValueError(f"{path.name}: invalid signature bounds")
    if kind == 7:
        identity = command(commands, 0xF)
        name_offset, = struct.unpack_from("<I", identity, 8)
        if not 12 <= name_offset < len(identity):
            raise ValueError(f"{path.name}: invalid LC_ID_DYLINKER")
        dependencies = any(tag in (0xC, 0x20, 0x80000018, 0x8000001F, 0x80000023) for tag, _ in commands)
        if identity[name_offset:].split(b"\0", 1)[0] != b"/usr/lib/dyld" or dependencies:
            raise ValueError(f"{path.name}: incorrect install name or dynamic dependencies")
        command(commands, 5)  # LC_UNIXTHREAD
        _, _, fixup_offset, fixup_size = struct.unpack("<4I", command(commands, 0x80000034))
        if not fixup_offset or not fixup_size or fixup_offset + fixup_size > sig_offset:
            raise ValueError(f"{path.name}: invalid chained self-fixups extent")
    else:
        identity = command(commands, 0xD)
        name_offset, = struct.unpack_from("<I", identity, 8)
        if not 24 <= name_offset < len(identity):
            raise ValueError(f"{path.name}: invalid LC_ID_DYLIB")
        if identity[name_offset:].split(b"\0", 1)[0] != b"/usr/lib/system/libdyld.dylib":
            raise ValueError(f"{path.name}: incorrect install name")
        if not rendezvous:
            raise ValueError(f"{path.name}: missing the plain ARM64 libdyld rendezvous section")
    return {
        "sha256": sha256(blob).hexdigest(), "uuid": uuid, "cpu_subtype": 0, "file_type": kind,
        "platform": platform, "minimum_os": minimum_os, "sdk_version": sdk_version,
    }


def build(apple, sdk, output, diagnose=False, overlay=None):
    inputs = describe_inputs(apple, sdk, overlay)
    print(json.dumps(inputs, indent=2), flush=True)
    if not inputs["native_xcode_available"]:
        raise ValueError("the stock project needs xcodebuild and Apple's Mach-O linker")
    if not diagnose and (inputs["missing_bootstrap_archives"] or inputs["missing_headers"]):
        raise ValueError("the iPhoneOS SDK is missing bootstrap inputs required for this source revision")
    output.mkdir()
    extra_settings = []
    sdk_selector = sdk
    if overlay:
        # Keep Xcode's built-in SDK registration. Use a disposable copy of
        # the source to redirect only Apple's static archive inventory.
        native_sdk = subprocess.check_output(
            ["xcrun", "--sdk", "iphoneos", "--show-sdk-path"], text=True).strip()
        if Path(native_sdk).resolve() != sdk:
            raise ValueError("the overlay requires the active public iPhoneOS SDK")
        sdk_selector = "iphoneos"
        copied = output / "apple-source"
        shutil.copytree(apple, copied, ignore=shutil.ignore_patterns(".git"), symlinks=True)
        apple = copied
        recipe = apple / "build-scripts/configure-dyld-archives.sh"
        original = recipe.read_text(encoding="utf-8")
        selector = '${SDKROOT}/usr/local/lib/dyld/*.a'
        if original.count(selector) != 1:
            raise ValueError("upstream archive selector changed")
        recipe.write_text(original.replace(selector, '"${DYLD_BOOTSTRAP_ARCHIVE_DIR}"/*.a'), encoding="utf-8")
        pbl_script = apple / "build-scripts/prebuilt-loader-hash.sh"
        if pbl_script.is_file():
            pbl_txt = pbl_script.read_text(encoding="utf-8")
            inject = f'-isystem "{overlay / "usr/local/include"}" -F "{overlay / "System/Library/Frameworks"}" '
            if (overlay / "availability_compat.h").is_file():
                inject += f'-include "{overlay / "availability_compat.h"}" '
            pbl_script.write_text(pbl_txt.replace("-Ilsl ", f"-Ilsl {inject}"), encoding="utf-8")
        compat_settings = []
        if (overlay / "availability_compat.h").is_file():
            compat_settings = [
                f"GCC_PREFIX_HEADER={overlay / 'availability_compat.h'}",
                "GCC_PRECOMPILE_PREFIX_HEADER=NO",
            ]
        extra_settings = [
            f"DYLD_BOOTSTRAP_ARCHIVE_DIR={overlay / 'usr/local/lib/dyld'}",
            f'SYSTEM_HEADER_SEARCH_PATHS=$(inherited) "{overlay / "usr/local/include"}"',
            f'SYSTEM_FRAMEWORK_SEARCH_PATHS=$(inherited) "{overlay / "System/Library/Frameworks"}"',
            *compat_settings,
        ]
    settings = [
        "xcodebuild", "-project", apple / "dyld.xcodeproj", "-sdk", sdk_selector, "-configuration", "Release",
        "ARCHS=arm64", "ONLY_ACTIVE_ARCH=NO", "IPHONEOS_DEPLOYMENT_TARGET=16.0",
        "CODE_SIGNING_ALLOWED=NO", "CODE_SIGNING_REQUIRED=NO", "CODE_SIGN_IDENTITY=",
        "SUPPORTS_TEXT_BASED_API=NO", "GENERATE_TEXT_BASED_STUBS=NO",
        f"RC_ProjectSourceVersion={VERSION}", f"SYMROOT={output / 'products'}",
        f"OBJROOT={output / 'objects'}",
        *extra_settings,
    ]
    # The published device libdyld settings use Apple's internal embedded SDK
    # selector. Apply that same library list to the staged iPhoneOS SDK.
    libdyld_config = (apple / "configs/libdyld.xcconfig").read_text(encoding="utf-8")
    ios_libs, = re.findall(r"^LIBSYSTEM_LIBS\[sdk=embedded\*\]\s*=\s*(.+)$", libdyld_config, re.M)
    products = {}
    failed_targets = []
    for target, kind, extra in (("dyld", 7, []), ("libdyld.dylib", 6, [f"LIBSYSTEM_LIBS={ios_libs}"])):
        with (output / f"{target}.build.log").open("xb") as log:
            result = subprocess.run([*settings, "-target", target, *extra, "build"], cwd=apple,
                                    stdout=log, stderr=subprocess.STDOUT)
        if result.returncode:
            failed_targets.append(target)
            print(f"{target}: xcodebuild exited with {result.returncode}", flush=True)
            continue
        product, = (path for path in (output / "products").rglob(target) if path.is_file())
        # Public Xcode 16 rejects ad-hoc signing during iphoneos xcodebuild;
        # apply and strictly verify an ad-hoc signature explicitly post-build.
        subprocess.run(["codesign", "--force", "--sign", "-", product], check=True)
        products[target] = inspect_product(product, kind)
        subprocess.run(["codesign", "--verify", "--strict", product], check=True)
    if failed_targets:
        raise ValueError(f"Xcode failed to build {', '.join(failed_targets)}; see the per-target build logs")
    (output / "products.json").write_text(json.dumps(products, indent=2) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("apple", type=lambda value: Path(value).resolve())
    parser.add_argument("sdk", type=lambda value: Path(value).resolve())
    parser.add_argument("--build", metavar="OUTPUT", type=lambda value: Path(value).resolve(),
                        help="run both Apple targets on macOS with a reviewed source checkout and SDK")
    parser.add_argument("--diagnose", action="store_true",
                        help="attempt both targets even when the SDK inputs are incomplete")
    parser.add_argument("--overlay", type=lambda value: Path(value).resolve(),
                        help="additional headers and archives beside the active iPhoneOS SDK")
    args = parser.parse_args()
    if not args.sdk.is_dir():
        parser.error("SDK directory does not exist")
    if args.diagnose and not args.build:
        parser.error("--diagnose requires --build")
    try:
        if args.build:
            build(args.apple, args.sdk, args.build, diagnose=args.diagnose, overlay=args.overlay)
        else:
            print(json.dumps(describe_inputs(args.apple, args.sdk, args.overlay), indent=2))
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
