/* Freestanding loader for the three signed v0.5 fixture images. */
#include "../a135f-dynamic/loader-common.h"

enum { MAX_SEGMENTS = 8, MAX_FILE = 8 * PAGE };
enum {
    LC_SEGMENT_64 = 0x19, LC_LOAD_DYLIB = 0xc, LC_ID_DYLIB = 0xd,
    LC_CODE_SIGNATURE = 0x1d, LC_MAIN = 0x80000028,
    LC_EXPORTS = 0x80000033, LC_FIXUPS = 0x80000034
};
enum { MAP_PRIVATE = 2, MAP_FIXED = 0x10, MAP_ANON = 0x1000 };

struct segment {
    u64 address, memory, offset, bytes;
    u32 prot, flags;
};

struct image {
    struct segment seg[MAX_SEGMENTS];
    const u8 *base;
    u64 preferred, extent, rx, entry, init;
    u32 segment_count, fixups, fixup_bytes, exports, export_bytes, sig, sig_bytes;
};

static int
path_matches(const u8 *p, u32 size, const char *path, u64 length)
{
    return path && size >= 24 && word(p + 8) == 24 &&
        match(p + 24, size - 24, path, length);
}

static int
parse(struct image *out, const u8 *header, u32 type,
    const char *dependency, u64 dep_length, const char *identity, u64 id_length)
{
    struct commands iter;
    if (!commands(header, type, &iter)) {
        return 0;
    }
    out->segment_count = out->extent = out->rx = out->entry = out->init = 0;
    out->fixups = out->fixup_bytes = out->exports = out->export_bytes = out->sig = out->sig_bytes = 0;
    u32 kind, size, deps = 0, ids = 0;
    const u8 *p;
    while ((p = next(&iter, &kind, &size))) {
        if (kind == LC_SEGMENT_64) {
            if (size < 72 || out->segment_count == MAX_SEGMENTS) {
                return 0;
            }
            struct segment *s = &out->seg[out->segment_count++];
            s->address = quad(p + 24);
            s->memory = quad(p + 32);
            s->offset = quad(p + 40);
            s->bytes = quad(p + 48);
            s->prot = word(p + 60);
            s->flags = word(p + 68);
            if (!s->prot && !s->offset && !s->bytes && type == 2 && !out->rx) {
                continue; /* __PAGEZERO still has a segment ordinal. */
            }
            if (!out->rx) {
                if (s->offset || s->prot != 5 || s->bytes < PAGE) {
                    return 0;
                }
                out->preferred = s->address;
                out->rx = s->bytes;
            }
            u64 relative = s->address - out->preferred;
            if (relative != s->offset || relative < out->extent || relative % PAGE ||
                !s->bytes || s->bytes > s->memory || !inside(relative, s->memory, MAX_FILE) ||
                (s->prot != 1 && s->prot != 3 && s->prot != 5)) {
                return 0;
            }
            out->extent = (relative + s->memory + PAGE - 1) & ~(u64)(PAGE - 1);
            u32 sections = word(p + 64);
            if (!inside(72, (u64)sections * 80, size)) {
                return 0;
            }
            for (u32 i = 0; i < sections; ++i) {
                const u8 *section = p + 72 + 80 * i;
                if ((word(section + 64) & 255) == 0x16) { /* S_INIT_FUNC_OFFSETS */
                    u64 at = quad(section + 32) - out->preferred;
                    if (out->init || s->prot != 5 || quad(section + 40) != 4 ||
                        at != word(section + 48) || !inside(at, 4, out->rx)) {
                        return 0;
                    }
                    out->init = at;
                }
            }
        } else if (kind == LC_LOAD_DYLIB || kind == LC_ID_DYLIB) {
            if (kind == LC_LOAD_DYLIB) {
                if (++deps != 1 || !path_matches(p, size, dependency, dep_length)) {
                    return 0;
                }
            } else if (++ids != 1 || !path_matches(p, size, identity, id_length)) {
                return 0;
            }
        } else if (kind == LC_MAIN && size == 24) {
            out->entry = quad(p + 8);
        } else if (kind == LC_FIXUPS && size == 16) {
            out->fixups = word(p + 8);
            out->fixup_bytes = word(p + 12);
        } else if (kind == LC_EXPORTS && size == 16) {
            out->exports = word(p + 8);
            out->export_bytes = word(p + 12);
        } else if (kind == LC_CODE_SIGNATURE && size == 16) {
            out->sig = word(p + 8);
            out->sig_bytes = word(p + 12);
        }
    }
    if (!out->segment_count || !out->rx || iter.count || iter.remaining || !out->init ||
        deps != !!dependency || ids != !!identity || !out->sig_bytes ||
        (type == 2 && (!out->entry || !inside(out->entry, 4, out->rx)))) {
        return 0;
    }
    const struct segment *link = &out->seg[out->segment_count - 1];
    return link->prot == 1 && out->sig >= link->offset &&
        inside(out->sig - link->offset, out->sig_bytes, link->bytes) &&
        out->fixups >= link->offset && out->fixup_bytes >= 28 &&
        inside(out->fixups, out->fixup_bytes, out->sig) &&
        out->exports >= link->offset && out->export_bytes &&
        inside(out->exports, out->export_bytes, out->sig);
}

static int
map_library(struct image *image, const char *path, u64 path_length,
    const char *dependency, u64 dep_length)
{
    i64 fd = call(5, (u64)path, 0, 0, 0, 0, 0);
    if (fd < 0) {
        return 0;
    }
    u8 header[PAGE];
    i64 count = call(153, fd, (u64)header, PAGE, 0, 0, 0);
    if (count != PAGE || !parse(image, header, 6, dependency, dep_length, path, path_length)) {
        return 0;
    }
    u64 sig[3] = {0, image->sig, image->sig_bytes};
    if (call(92, fd, 97, (u64)sig, 0, 0, 0) < 0 || sig[0] < image->sig) {
        return 0;
    }
    i64 address = call(197, 0, image->extent, 0, MAP_PRIVATE | MAP_ANON, -1, 0);
    if (address < 0) {
        return 0;
    }
    for (u32 i = 0; i < image->segment_count; ++i) {
        const struct segment *s = &image->seg[i];
        u64 at = (u64)address + s->offset;
        if (call(197, at, s->bytes, s->prot, MAP_PRIVATE | MAP_FIXED, fd, s->offset) != (i64)at) {
            return 0;
        }
    }
    call(6, fd, 0, 0, 0, 0, 0);
    image->base = (const u8 *)address;
    return 1;
}

static int
uleb(const u8 **cursor, const u8 *end, u64 *value)
{
    *value = 0;
    for (unsigned shift = 0; shift < 64 && *cursor < end; shift += 7) {
        u8 byte = *(*cursor)++;
        if (shift == 63 && byte > 1) {
            return 0;
        }
        *value |= (u64)(byte & 127) << shift;
        if (byte < 128) {
            return 1;
        }
    }
    return 0;
}

static u64
resolve(const struct image *image, const u8 *name, u64 length)
{
    const u8 *trie = image->base + image->exports;
    const u8 *end = trie + image->export_bytes;
    u64 node = 0;
    while (node < image->export_bytes) {
        const u8 *p = trie + node;
        u64 terminal, flags, target;
        if (!uleb(&p, end, &terminal) || terminal >= (u64)(end - p)) {
            return 0;
        }
        if (!length) {
            const u8 *limit = p + terminal;
            if (uleb(&p, limit, &flags) && !flags && uleb(&p, limit, &target) &&
                target >= PAGE && inside(target, 4, image->rx)) {
                return (u64)image->base + target;
            }
            return 0;
        }
        p += terminal;
        u32 children = *p++;
        int found = 0;
        while (children-- && p < end) {
            const u8 *edge = p;
            while (p < end && *p) {
                ++p;
            }
            u64 edge_length = p - edge;
            if (p == end || !edge_length) {
                return 0;
            }
            ++p;
            if (!uleb(&p, end, &node)) {
                return 0;
            }
            if (match(name, length, (const char *)edge, edge_length)) {
                name += edge_length;
                length -= edge_length;
                found = 1;
                break;
            }
        }
        if (!found) {
            return 0;
        }
    }
    return 0;
}

static int
fix_segment(const struct image *image, const struct segment *s, const u8 *record, u64 length,
    u64 target, u32 *binds, u32 *rebases)
{
    if (length < 22 || word(record + 4) != ((2u << 16) | PAGE) ||
        quad(record + 8) != s->offset || s->prot != 3) {
        return 0;
    }
    u32 pages = record[20] | (u32)record[21] << 8;
    if (!inside(22, (u64)pages * 2, word(record)) || word(record) > length ||
        (u64)pages * PAGE > s->memory) {
        return 0;
    }
    for (u32 page = 0; page < pages; ++page) {
        const u8 *start = record + 22 + page * 2;
        u32 at = start[0] | (u32)start[1] << 8;
        if (at == 0xffff) {
            continue;
        }
        while (inside(at, 8, PAGE) && !(at & 3)) {
            u64 offset = (u64)page * PAGE + at;
            if (!inside(offset, 8, s->bytes)) {
                return 0;
            }
            u8 *slot = (u8 *)image->base + s->offset + offset;
            u64 pointer = quad(slot), value;
            u32 delta = (pointer >> 51) & 0xfff;
            if (pointer >> 63) {
                if (!target || (pointer & ((1ul << 51) - 1))) {
                    return 0; /* Import index 0, no addend. */
                }
                ++*binds;
                value = target;
            } else {
                u64 preferred = pointer & ((1ul << 36) - 1);
                u64 relative = preferred - image->preferred;
                if ((pointer & (0x7ffful << 36)) || relative >= image->extent) {
                    return 0;
                }
                ++*rebases;
                value = (u64)image->base + relative;
            }
            for (unsigned b = 0; b < 8; ++b) {
                slot[b] = value >> (b * 8);
            }
            if (!delta) {
                break;
            }
            at += delta * 4;
            if (at > PAGE - 8) {
                return 0;
            }
        }
        if (!inside(at, 8, PAGE) || (at & 3)) {
            return 0;
        }
    }
    return 1;
}

static int
fix(const struct image *image, const struct image *dependency)
{
    const u8 *data = image->base + image->fixups;
    u32 starts = word(data + 4), imports = word(data + 8), symbols = word(data + 12);
    u32 length = image->fixup_bytes;
    if (word(data) || word(data + 16) != !!dependency || word(data + 20) != 1 ||
        word(data + 24) || starts < 28 || !inside(starts, 4 + 4 * image->segment_count, imports) ||
        !inside(imports, dependency ? 4 : 0, symbols) || symbols > length ||
        word(data + starts) != image->segment_count) {
        return 0;
    }
    u64 target = 0;
    if (dependency) {
        u32 import = word(data + imports), name = import >> 9;
        if ((import & 511) != 1 || name >= length - symbols) {
            return 0;
        }
        const u8 *symbol = data + symbols + name;
        u64 count = 0;
        while (symbol + count < data + length && symbol[count]) {
            ++count;
        }
        if (symbol + count == data + length || !(target = resolve(dependency, symbol, count))) {
            return 0;
        }
    }
    u32 binds = 0, rebases = 0;
    for (u32 i = 0; i < image->segment_count; ++i) {
        u32 offset = word(data + starts + 4 + i * 4);
        const struct segment *s = &image->seg[i];
        if (offset && (offset < 4 + 4 * image->segment_count ||
            offset >= imports - starts ||
            !fix_segment(image, s, data + starts + offset, imports - starts - offset,
                         target, &binds, &rebases))) {
            return 0;
        }
        if (s->prot == 3 && (s->flags & 0x10) &&
            call(74, (u64)image->base + s->offset, s->memory, 1, 0, 0, 0) < 0) {
            return 0;
        }
    }
    return dependency ? binds == 1 : rebases >= 1;
}

typedef int (*main_function)(int, const char **, const char **, const char **);
typedef void (*init_function)(int, const char **, const char **, const char **, void *);

static void
log_address(u64 address)
{
    char line[17];
    for (unsigned i = 0; i < 16; ++i) {
        line[i] = "0123456789abcdef"[(address >> (60 - 4 * i)) & 15];
    }
    line[16] = '\n';
    call(4, 1, (u64)line, sizeof(line), 0, 0, 0);
}

#define FAIL(code, message) do { SAY("V05 FAIL " message "\n"); return code; } while (0)

int
load_probe(const u64 *stack)
{
    static const char middle_path[] = "/usr/lib/liba135fprobe.dylib";
    static const char leaf_path[] = "/usr/lib/liba135fleaf.dylib";
    static const char app_path[] = "/sbin/a135f-probe";
    static const char executable_key[] = "executable_path=";
    struct image images[3];
    struct image *leaf = &images[0], *middle = &images[1], *app = &images[2];
    app->base = (const u8 *)stack[0];
    if (stack[1] != 1 || !stack[2] || stack[3] || stack[4] || !stack[5] ||
        !match((const u8 *)stack[2], sizeof(app_path), app_path, sizeof(app_path)) ||
        !match((const u8 *)stack[5], sizeof(executable_key) - 1,
               executable_key, sizeof(executable_key) - 1) ||
        !match((const u8 *)stack[5] + sizeof(executable_key) - 1,
               sizeof(app_path), app_path, sizeof(app_path))) {
        FAIL(0x41, "entry stack");
    }
    if (!parse(app, app->base, 2, middle_path, sizeof(middle_path), 0, 0)) {
        FAIL(0x42, "main commands");
    }
    if (!map_library(middle, middle_path, sizeof(middle_path), leaf_path, sizeof(leaf_path))) {
        FAIL(0x43, "middle signature or mapping");
    }
    if (!map_library(leaf, leaf_path, sizeof(leaf_path), 0, 0)) {
        FAIL(0x44, "leaf signature or mapping");
    }
    SAY("V05 main slide="); log_address((u64)app->base - app->preferred);
    SAY("V05 middle slide="); log_address((u64)middle->base - middle->preferred);
    SAY("V05 leaf slide="); log_address((u64)leaf->base - leaf->preferred);
    if (!fix(leaf, 0) || !fix(middle, leaf) || !fix(app, middle)) {
        FAIL(0x45, "bind/rebase");
    }
    const char **argv = (const char **)(stack + 2), **env = argv + 2, **apple = env + 1;
    u64 initializers[3];
    for (unsigned i = 0; i < 3; ++i) {
        u64 offset = word(images[i].base + images[i].init);
        if (offset < PAGE || (offset & 3) || !inside(offset, 4, images[i].rx)) {
            FAIL(0x46, "initializer offset");
        }
        initializers[i] = (u64)images[i].base + offset;
    }
    for (unsigned i = 0; i < 3; ++i) {
        ((init_function)initializers[i])(1, argv, env, apple, 0);
    }
    int status = ((main_function)(app->base + app->entry))(1, argv, env, apple);
    if (!status) {
        SAY("V05 PASS bind/rebase; leaf, middle, app initializers; EL0 getuid/getpid\n");
    }
    return status;
}
