"""Build a tiny HFS+ RAM disk for the fixed Dynamic Userspace test tree."""

import argparse
from pathlib import Path
import struct


BLOCK = 4096
BLOCKS = 2048
EPOCH = 3800000000


def unicode_name(name):
    return struct.pack(">H", len(name)) + name.encode("utf-16be")


def node(kind, height, records):
    data = bytearray(BLOCK)
    struct.pack_into(">IIbBHH", data, 0, 0, 0, kind, height, len(records), 0)
    cursor = 14
    for index, record in enumerate([*records, b""]):
        assert cursor + len(record) <= BLOCK - 2 * (len(records) + 1)
        struct.pack_into(">H", data, BLOCK - 2 * (index + 1), cursor)
        data[cursor:cursor + len(record)] = record
        cursor += len(record)
    return data


def tree(records, max_key, compare, attrs):
    present = bool(records)
    count = 2 if present else 1
    header = struct.pack(">HIIIIHHIIHIBBI", int(present), int(present), len(records),
                         int(present), int(present), BLOCK, max_key, count, 0, 0,
                         BLOCK, 0, compare, attrs) + bytes(64)
    map_record = bytes([0xc0 if present else 0x80]) + bytes(BLOCK - 257)
    return node(1, 0, (header, bytes(128), map_record)) + (
        node(-1, 1, records) if present else b""
    )


def fork(data_length, block, count):
    return struct.pack(">QIIII", data_length, BLOCK, count, block, count) + bytes(56)


def catalog_record(cnid, mode, children, data_fork):
    folder = data_fork is None
    fields = struct.pack(">hHII5I", 1 if folder else 2, 0, children, cnid, *([EPOCH] * 5))
    permissions = struct.pack(">IIBBHI", 0, 0, 0, 0, mode, 0)
    return fields + permissions + bytes(40) + (b"" if folder else data_fork + bytes(80))


def image(init, app, lib, loader, leaf=None):
    disk = bytearray(BLOCK * BLOCKS)
    records = []
    next_block = 5

    def add(parent, name, cnid, data=None, children=0):
        nonlocal next_block
        data_fork = None
        if data is not None:
            count = (len(data) + BLOCK - 1) // BLOCK
            start = next_block * BLOCK
            disk[start:start + len(data)] = data
            data_fork = fork(len(data), next_block, count)
            next_block += count
        item = catalog_record(cnid, 0o40755 if data is None else 0o100755, children, data_fork)
        records.append((parent, name, item))
        thread = struct.pack(">hHI", 3 if data is None else 4, 0, parent) + unicode_name(name)
        records.append((cnid, "", thread))

    add(1, "A135F", 2, children=3)
    add(2, "dev", 16)
    add(2, "sbin", 17, children=2)
    add(2, "usr", 18, children=1)
    add(18, "lib", 19, children=1 + bool(loader) + bool(leaf))
    add(17, "launchd", 20, init)
    add(17, "a135f-probe", 21, app)
    add(19, "liba135fprobe.dylib", 22, lib)
    if loader:
        add(19, "dyld", 23, loader)
    if leaf:
        add(19, "liba135fleaf.dylib", 24, leaf)
    assert next_block < BLOCKS - 1

    catalog = []
    for parent, name, item in sorted(records, key=lambda row: (row[0], row[1].casefold())):
        key = struct.pack(">I", parent) + unicode_name(name)
        catalog.append(struct.pack(">H", len(key)) + key + item)
    disk[BLOCK * 2:BLOCK * 3] = tree([], 10, 0, 2)
    disk[BLOCK * 3:BLOCK * 5] = tree(catalog, 516, 0xcf, 6)
    for block in [*range(next_block), BLOCKS - 1]:
        disk[BLOCK + block // 8] |= 0x80 >> (block % 8)

    vh = bytearray(512)
    struct.pack_into(">HHI4sI4I10I", vh, 0, 0x482b, 4, 0x100, b"10.0", 0,
                     EPOCH, EPOCH, 0, EPOCH, 3 + bool(loader) + bool(leaf), 4, BLOCK, BLOCKS,
                     BLOCKS - next_block - 1, next_block, BLOCK, BLOCK, 24 + bool(leaf), 1)
    struct.pack_into(">Q", vh, 72, 1)
    vh[112:192] = fork(BLOCK, 1, 1)
    vh[192:272] = fork(BLOCK, 2, 1)
    vh[272:352] = fork(2 * BLOCK, 3, 2)
    disk[1024:1536] = vh
    disk[-1024:-512] = vh
    return disk


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("init", type=Path)
    parser.add_argument("app", type=Path)
    parser.add_argument("lib", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--loader", type=Path)
    parser.add_argument("--leaf", type=Path)
    args = parser.parse_args()
    with args.output.open("xb") as file:
        file.write(image(args.init.read_bytes(), args.app.read_bytes(), args.lib.read_bytes(),
                         args.loader.read_bytes() if args.loader else None,
                         args.leaf.read_bytes() if args.leaf else None))
