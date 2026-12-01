"""Verify iOS 16 Mach-O metadata and strict CodeDirectory page hashes."""

import argparse
from pathlib import Path
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "a135f-dynamic"))
from verify import command, load_commands, verify_code_directory


def verify(probe_dir):
    middle = "liba135fprobe.dylib"
    leaf = "liba135fleaf.dylib"
    for name, kind, dependency, symbol in (
        ("a135f-probe", 2, middle, b"_middle_value\0"),
        (middle, 6, leaf, b"_leaf_value\0"),
        (leaf, 6, None, b""),
    ):
        blob = (probe_dir / name).read_bytes()
        cmds = load_commands(blob, kind)
        verify_code_directory(blob, cmds)
        assert struct.unpack_from("<II", command(cmds, 0x32), 8) == (2, 0x100000)
        if kind == 2:
            command(cmds, 0x80000028)
        paths = [raw[struct.unpack_from("<I", raw, 8)[0]:].split(b"\0", 1)[0].decode()
                 for tag, raw in cmds if tag == 0xc]
        assert paths == ([f"/usr/lib/{dependency}"] if dependency else [])
        starts = []
        for tag, raw in cmds:
            if tag != 0x19:
                continue
            for i in range(struct.unpack_from("<I", raw, 64)[0]):
                section = raw[72 + 80 * i:152 + 80 * i]
                if struct.unpack_from("<I", section, 64)[0] & 255 == 0x16:
                    size, offset = struct.unpack_from("<QI", section, 40)
                    assert size == 4
                    starts.append(struct.unpack_from("<I", blob, offset)[0])
        init, = starts
        assert init >= 0x4000 and init % 4 == 0
        _, _, offset, size = struct.unpack("<4I", command(cmds, 0x80000034))
        fixups = blob[offset:offset + size]
        version, starts_off, imports, strings, count, fmt, compression = struct.unpack_from("<7I", fixups)
        assert (version, count, fmt, compression) == (0, int(bool(dependency)), 1, 0)
        if symbol:
            assert struct.unpack_from("<I", fixups, imports)[0] == 1
            assert fixups[strings:].startswith(symbol)
        segment_count, = struct.unpack_from("<I", fixups, starts_off)
        records = [relative for relative in struct.unpack_from(f"<{segment_count}I", fixups, starts_off + 4)
                   if relative]
        relative, = records
        record = starts_off + relative
        page_size, pointer_fmt, segment = struct.unpack_from("<HHQ", fixups, record + 4)
        assert (page_size, pointer_fmt) == (0x4000, 2)
        page_count, start = struct.unpack_from("<HH", fixups, record + 20)
        assert page_count == 1 and start < page_size
        pointer, = struct.unpack_from("<Q", blob, segment + start)
        assert pointer >> 63 == bool(dependency)
        _, _, trie_off, trie_len = struct.unpack("<4I", command(cmds, 0x80000033))
        assert 0 < trie_len <= len(blob) - trie_off
        print(f"{name}: iOS 16 ARM64, strict CodeDirectory, "
              f"{'bind' if dependency else 'rebase'}, init offset {init:#x}, exports trie")
    for name, kind in (("dyld", 7), ("probe-init", 2)):
        path = probe_dir / name
        if path.exists():
            blob = path.read_bytes()
            verify_code_directory(blob, load_commands(blob, kind))
            print(f"{name}: strict CodeDirectory")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    verify(parser.parse_args().fixture)
