"""Wrap the project's linked loader code in a signed, ARM64 iOS MH_DYLINKER."""
import argparse
import importlib.util
from pathlib import Path
import struct


PAGE = 0x4000
BASE = 0x140000000


def load_mkinit(path):
    spec = importlib.util.spec_from_file_location("sweet_mkinit", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def strict_signature(blob):
    blob = bytearray(blob)
    _, length, count, slot, directory = struct.unpack_from(">5I", blob)
    assert length == len(blob) and count == 1 and slot == 0
    flags, = struct.unpack_from(">I", blob, directory + 12)
    assert flags & 2
    struct.pack_into(">I", blob, directory + 12, flags | 0x300)
    return blob


def sign_strict(image):
    image = bytearray(image)
    ncmds, = struct.unpack_from("<I", image, 16)
    at = 32
    for _ in range(ncmds):
        kind, size = struct.unpack_from("<II", image, at)
        if kind == 0x1d:
            offset, length = struct.unpack_from("<II", image, at + 8)
            assert length == len(image) - offset
            image[offset:] = strict_signature(image[offset:])
            return image
        at += size
    raise ValueError("LC_CODE_SIGNATURE missing")


def wrap(image, mkinit):
    extents = []
    entry = None
    at = 32
    magic, cpu, subtype, kind, ncmds, size, _, _ = struct.unpack_from("<8I", image)
    assert (magic, cpu, subtype, kind) == (0xfeedfacf, 0x100000c, 0, 2)
    for _ in range(ncmds):
        kind, length = struct.unpack_from("<II", image, at)
        if kind == 0x19:
            name, original_base, _, offset, used = struct.unpack_from("<16s4Q", image, at + 8)
            if name.rstrip(b"\0") == b"__TEXT":
                assert offset == 0 and used % PAGE == 0 and used <= len(image)
                text = bytearray(image[:used])
                count, = struct.unpack_from("<I", image, at + 64)
                for i in range(count):
                    section = bytearray(image[at + 72 + 80*i:at + 152 + 80*i])
                    address, used, offset = struct.unpack_from("<QQI", section, 32)
                    assert address == original_base + offset and offset + used <= len(text)
                    struct.pack_into("<Q", section, 32, BASE + offset)
                    extents.append((offset, section))
            else:
                assert name.rstrip(b"\0") in (b"__PAGEZERO", b"__LINKEDIT"), name
        elif kind == 0x80000028:
            entry, = struct.unpack_from("<Q", image, at + 8)
        elif kind == 0x80000022:
            assert not any(struct.unpack_from("<8I", image, at + 8)), "loader cannot require fixups"
        elif kind == 0xc:
            raise ValueError("loader cannot import dylibs")
        at += length
    assert at == 32 + size and extents and entry is not None
    assert any(section[:16].rstrip(b"\0") == b"__text" and
               offset <= entry < offset + struct.unpack_from("<Q", section, 40)[0]
               for offset, section in extents)
    command_limit = min(offset for offset, _ in extents)
    state = [0] * 32 + [BASE + entry]
    thread = struct.pack("<IIII33QII", 5, 288, 6, 68, *state, 0, 0)
    name = b"/usr/lib/dyld\0"
    id_size = (12 + len(name) + 7) & ~7
    identity = struct.pack("<III", 0xf, id_size, 12) + name.ljust(id_size - 12, b"\0")
    signature_size = len(mkinit.code_signature(text, len(text), len(text)))
    cmds = [
        mkinit.segment("__TEXT", BASE, len(text), 0, len(text), 5, [sect for _, sect in extents]),
        mkinit.segment("__LINKEDIT", BASE + len(text), PAGE, len(text), signature_size, 1),
        thread,
        identity,
        struct.pack("<6I", 0x32, 24, 2, 0x100000, 0x100000, 0),
        struct.pack("<4I", 0x1d, 16, len(text), signature_size),
    ]
    commands = b"".join(cmds)
    header = struct.pack("<8I", magic, cpu, subtype, 7, len(cmds), len(commands), 0x200001, 0)
    assert len(header) + len(commands) <= command_limit
    text[:command_limit] = (header + commands).ljust(command_limit, b"\0")
    return sign_strict(text + mkinit.code_signature(text, len(text), len(text)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mkinit", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("loader", type=Path)
    parser.add_argument("init", type=Path)
    args = parser.parse_args()
    helpers = load_mkinit(args.mkinit)
    (args.output / "dyld").write_bytes(wrap(args.loader.read_bytes(), helpers))
    (args.output / "probe-init").write_bytes(sign_strict(helpers.build(args.init.read_bytes())))
    for name in ("a135f-probe", "liba135fprobe.dylib"):
        path = args.output / name
        path.write_bytes(sign_strict(path.read_bytes()))
