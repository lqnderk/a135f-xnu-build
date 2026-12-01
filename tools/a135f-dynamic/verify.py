"""Verify the signed Mach-O fixtures and run the main image in a PC model.

The model resolves one fixup and supplies test syscall returns. XNU exec and
kernel code-signing behavior are exercised separately in the guest.
"""

import argparse
from hashlib import sha256
from pathlib import Path
import re
import struct
import subprocess


SYMBOL = "_a135f_probe_value"
INSTALL_NAME = "/usr/lib/liba135fprobe.dylib"
PAGE = 0x4000


def load_commands(blob, kind):
    magic, cpu, subtype, actual, count, size, _, _ = struct.unpack_from("<8I", blob)
    assert (magic, cpu, subtype, actual) == (0xfeedfacf, 0x100000c, 0, kind)
    assert size <= len(blob) - 32
    result = []
    offset = 32
    for _ in range(count):
        command, length = struct.unpack_from("<II", blob, offset)
        assert 8 <= length <= 32 + size - offset
        result.append((command, blob[offset:offset + length]))
        offset += length
    assert offset == 32 + size
    return result


def command(commands, kind):
    match, = [data for cmd, data in commands if cmd == kind]
    return match


def verify_code_directory(blob, commands):
    _, _, offset, size = struct.unpack("<4I", command(commands, 0x1d))
    assert offset + size == len(blob)
    signature = blob[offset:]
    magic, length, count, slot, directory = struct.unpack_from(">5I", signature)
    assert (magic, length, count, slot) == (0xfade0cc0, size, 1, 0)
    cd = signature[directory:]
    magic, length, version, flags, hashes, _, special, slots, limit = struct.unpack_from(">9I", cd)
    hashsize, hashtype, _, shift = struct.unpack_from(">4B", cd, 36)
    assert (magic, length, hashsize, hashtype, special, limit) == (0xfade0c02, len(cd), 32, 2, 0, offset)
    assert version >= 0x20400 and flags & 0x302 == 0x302 and shift in (12, 14)
    step = 1 << shift
    assert slots == (limit + step - 1) // step and hashes + slots * 32 == length
    for i, start in enumerate(range(0, limit, step)):
        if sha256(blob[start:min(start + step, limit)]).digest() != cd[hashes + i * 32:hashes + (i + 1) * 32]:
            raise ValueError(f"CodeDirectory mismatch in page {i}")


def segments(commands):
    for kind, raw in commands:
        if kind == 0x19:
            _, _, name, va, mem, off, used, _, prot, _, _ = struct.unpack_from("<II16sQQQQiiII", raw)
            if name.rstrip(b"\0") != b"__PAGEZERO":
                assert va % PAGE == 0 and used <= mem and prot in (1, 3, 5)
                yield va, mem, off, used, prot


def run_model(exe, lib, commands, dylib_commands, link, export):
    from unicorn import UC_ARCH_ARM64, UC_HOOK_CODE, UC_HOOK_INTR, UC_MODE_ARM, Uc
    from unicorn.arm64_const import (
        UC_ARM64_REG_LR, UC_ARM64_REG_NZCV, UC_ARM64_REG_PC, UC_ARM64_REG_SP,
        UC_ARM64_REG_X0, UC_ARM64_REG_X16,
    )

    vm = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    lib_base = 0x200000000
    for image, entries, slide in ((exe, commands, 0), (lib, dylib_commands, lib_base)):
        for va, mem, off, used, prot in segments(entries):
            assert off + used <= len(image)
            extent = (mem + PAGE - 1) & -PAGE
            vm.mem_map(slide + va, extent)
            vm.mem_write(slide + va, image[off:off + used])
            vm.mem_protect(slide + va, extent, prot)

    got_start, _, _, _, got_prot = next(s for s in segments(commands) if s[0] <= link < s[0] + s[1])
    assert got_prot == 3 and vm.mem_read(link, 8) == bytes(8)
    vm.mem_write(link, struct.pack("<Q", lib_base + export))
    vm.mem_protect(got_start, PAGE, 1)

    stack = 0x300000000
    stop = 0x400000000
    vm.mem_map(stack, PAGE, 3)
    vm.mem_map(stop, PAGE, 5)
    vm.reg_write(UC_ARM64_REG_SP, stack + PAGE)
    vm.reg_write(UC_ARM64_REG_LR, stop)
    events = []
    syscalls = {24: 65534, 20: 42}

    def at_export(_vm, address, _size, _data):
        events.append(address)

    def syscall(machine, _number, _data):
        pc = machine.reg_read(UC_ARM64_REG_PC)
        assert machine.mem_read(pc - 4, 4) == bytes.fromhex("01 10 00 d4")
        kind = machine.reg_read(UC_ARM64_REG_X16)
        events.append(kind)
        machine.reg_write(UC_ARM64_REG_X0, syscalls[kind])
        machine.reg_write(UC_ARM64_REG_NZCV, 0)

    vm.hook_add(UC_HOOK_CODE, at_export, begin=lib_base + export, end=lib_base + export)
    vm.hook_add(UC_HOOK_INTR, syscall)
    entry, = struct.unpack_from("<Q", command(commands, 0x80000028), 8)
    image_base = next(va for va, _, off, _, _ in segments(commands) if off == 0)
    vm.emu_start(image_base + entry, stop, count=100)
    assert vm.reg_read(UC_ARM64_REG_PC) == stop and vm.reg_read(UC_ARM64_REG_X0) == 0
    assert events == [24, lib_base + export, 20], events


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--objdump", required=True)
    args = parser.parse_args()
    exe = args.directory / "a135f-probe"
    lib = args.directory / "liba135fprobe.dylib"
    main_blob, lib_blob = exe.read_bytes(), lib.read_bytes()
    main_cmds, lib_cmds = load_commands(main_blob, 2), load_commands(lib_blob, 6)
    loader = (args.directory / "dyld").read_bytes()
    loader_cmds = load_commands(loader, 7)
    init = (args.directory / "probe-init").read_bytes()
    for image, commands in ((main_blob, main_cmds), (lib_blob, lib_cmds), (loader, loader_cmds)):
        assert struct.unpack_from("<3I", command(commands, 0x32), 8)[:2] == (2, 0x100000)
    for image, commands, offset in ((main_blob, main_cmds, 0x4000), (lib_blob, lib_cmds, 0x4000),
                                     (loader, loader_cmds, 0x4000), (init, load_commands(init, 2), 0x400)):
        verify_code_directory(image, commands)
        tampered = bytearray(image)
        tampered[offset] ^= 1
        try:
            verify_code_directory(tampered, commands)
        except ValueError:
            pass
        else:
            raise AssertionError("altered code accepted by the host verifier")
    assert command(main_cmds, 0x0e)[12:].rstrip(b"\0") == b"/usr/lib/dyld"
    assert command(loader_cmds, 0x0f)[12:].rstrip(b"\0") == b"/usr/lib/dyld"
    assert len(command(loader_cmds, 5)) == 288
    assert command(main_cmds, 0x0c)[24:].rstrip(b"\0").decode() == INSTALL_NAME
    binds = subprocess.check_output([args.objdump, "--macho", "--bind", str(exe)], text=True)
    pattern = rf"(?m)^__DATA_CONST\s+__got\s+(0x\w+)\s+pointer\s+0\s+liba135fprobe\s+{SYMBOL}$"
    link, = re.findall(pattern, binds)
    exports = subprocess.check_output([args.objdump, "--macho", "--exports-trie", str(lib)], text=True)
    export, = re.findall(rf"(?m)^(0x\w+)\s+{SYMBOL}$", exports)
    run_model(main_blob, lib_blob, main_cmds, lib_cmds, int(link, 16), int(export, 16))
    print("All four ARM64 CodeDirectories verified, altered code rejected by the host verifier.")
    print("PC model: getuid(65534), imported dylib function returned 0x4a13, getpid(42), main returned 0.")


if __name__ == "__main__":
    main()
