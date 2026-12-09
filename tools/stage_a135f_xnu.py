"""Stage the A135F recipe in a checkout of the SWEET-pinned Darwin builder."""

import argparse
from pathlib import Path
import shutil

PROFILE = Path(__file__).resolve().parents[1] / 'xnu/patches/9000-a135f-native.patch'
IIG_PATCH = PROFILE.with_name('0153-xcode16-iig-iorpc-kernelcontent.patch')
ENTRY_PATCH = PROFILE.with_name('9001-a135f-defer-entry-prefault.patch')
FB_PATCH = PROFILE.with_name('9100-a135f-fb-blit.patch')
SWEET_GUARD = b'[[ "${MACHINE_CONFIG:-}" == SWEET ]] || exit 0'
SWEET_INCLUDE_PATCHES = {
    '0019-sweet-builtin-pthread.patch',
    '0020-sweet-portable-aes-cbc.patch',
}


def stage(donor, builder):
    source = donor / 'xnu/patches'
    destination = builder / 'patches'
    if not (builder / 'build.sh').is_file() or not destination.is_dir():
        raise ValueError('Expected the pinned darwin-xnu-build checkout')
    inputs = sorted(source.glob('*.patch')) + sorted(source.glob('*.sh'))
    if not (source / '0078-sweet-smp-8-cores.patch').is_file() or not inputs:
        raise ValueError('Expected the pinned ios-sweet patch stack')
    for item in [*inputs, IIG_PATCH, PROFILE, ENTRY_PATCH, FB_PATCH]:
        contents = item.read_bytes()
        if item.name in SWEET_INCLUDE_PATCHES:
            guard = b'+ifeq ($(CURRENT_MACHINE_CONFIG),SWEET)'
            if contents.count(guard) != 1:
                raise ValueError(f'Unexpected include-path guard in {item.name}')
            contents = contents.replace(
                guard, b'+ifneq ($(filter SWEET A135F,$(CURRENT_MACHINE_CONFIG)),)')
        if item.suffix == '.sh':
            if contents.count(SWEET_GUARD) != 1:
                raise ValueError(f'Unexpected target check in {item.name}')
            contents = contents.replace(
                SWEET_GUARD, b'[[ "${MACHINE_CONFIG:-}" == SWEET || "${MACHINE_CONFIG:-}" == A135F ]] || exit 0')
        target = destination / item.name
        if target.exists() and target.read_bytes() != contents:
            raise ValueError(f'Refusing to overwrite {target}')
        target.write_bytes(contents)
        if item.suffix == '.sh':
            target.chmod(0o755)

    # The pinned SWEET workflow builds the same plain-arm64 support library.
    script = builder / 'build.sh'
    old = b'ARCHS="x86_64 arm64e" VALID_ARCHS="x86_64 arm64e"'
    new = b'ARCHS="x86_64 arm64e arm64" VALID_ARCHS="x86_64 arm64e arm64"'
    contents = script.read_bytes()
    if not contents.count(old) and new not in contents:
        raise ValueError('Could not locate the libfirehose architecture settings in build.sh')
    patched = contents.replace(old, new)
    # The CI image pins DEVELOPER_DIR to a preinstalled Xcode. Only install
    # xcodes when the upstream builder actually has to install Xcode.
    eager_check = b' || [ ! -x "$(command -v xcodes)" ]'
    eager_install = b'brew install jq gum xcodes bash cmake ninja'
    xcode_install = b'        running "Installing XCode"\n'
    lazy_install = xcode_install + b'        if [ ! -x "$(command -v xcodes)" ]; then brew install xcodes; fi\n'
    if lazy_install not in patched:
        if any(patched.count(text) != 1 for text in (eager_check, eager_install, xcode_install)):
            raise ValueError('Could not locate pinned Xcode dependency installation')
        patched = patched.replace(eager_check, b'', 1)
        patched = patched.replace(eager_install, b'brew install jq gum bash cmake ninja', 1)
        patched = patched.replace(xcode_install, lazy_install, 1)
    anchor = b'        cd "${WORK_DIR}"\n    fi\n}\n\nbuild_bootstrap_cmds()'
    profile_config = b'''        if [ "$MACHINE_CONFIG" = A135F ]; then
            test -f osfmk/arm64/a135f_uart.h || { echo 'A135F patch was skipped' >&2; exit 1; }
            grep -q kernelContent iokit/IOKit/IORPC.h || { echo 'iig patch was skipped' >&2; exit 1; }
            echo '4c64da99f1032732b1ca5431d426156c9fc18a9e5d9125b15bea441db935bddd  bsd/kern/kern_exec.c' | shasum -a 256 -c - || exit 1
            test -f iokit/Kernel/arm/A135FBlit.cpp || { echo "graphics patch was skipped" >&2; exit 1; }
            grep -q A135FBlit iokit/KernelConfigTables.cpp || exit 1
            grep -q A135FBlit iokit/conf/files.arm64 || exit 1
            cp config/MASTER.arm64.sweet config/MASTER.arm64.a135f
        fi
'''
    if profile_config not in patched:
        if patched.count(anchor) != 1:
            raise ValueError('Could not locate the post-patch configuration step')
        patched = patched.replace(anchor, profile_config + anchor)
    if patched != contents:
        if not (builder / 'build.sh.sweet-original').exists():
            shutil.copy2(script, builder / 'build.sh.sweet-original')
        script.write_bytes(patched)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('donor', type=Path)
    parser.add_argument('builder', type=Path)
    args = parser.parse_args()
    try:
        stage(args.donor, args.builder)
    except (OSError, ValueError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()
