typedef unsigned char u8;
typedef unsigned int u32;
typedef unsigned long u64;
typedef long i64;

enum { PAGE = 0x4000 };

static i64
call(u64 number, u64 a, u64 b, u64 c, u64 d, u64 e, u64 f)
{
    register u64 x0 __asm("x0") = a, x1 __asm("x1") = b, x2 __asm("x2") = c;
    register u64 x3 __asm("x3") = d, x4 __asm("x4") = e, x5 __asm("x5") = f;
    register u64 x16 __asm("x16") = number;
    __asm volatile("svc #0x80\n\tcneg %0, %0, cs"
        : "+r"(x0), "+r"(x1) : "r"(x2), "r"(x3), "r"(x4), "r"(x5), "r"(x16) : "cc", "memory");
    return (i64)x0;
}

#define SAY(message) ((void)call(4, 1, (u64)(message), sizeof(message) - 1, 0, 0, 0))
static u32
word(const u8 *p)
{
    return (u32)p[0] | (u32)p[1] << 8 | (u32)p[2] << 16 | (u32)p[3] << 24;
}

static u64
quad(const u8 *p)
{
    return word(p) | (u64)word(p + 4) << 32;
}

static int
match(const u8 *data, u64 n, const char *literal, u64 size)
{
    if (n < size) {
        return 0;
    }
    for (u64 i = 0; i < size; i++) {
        if (data[i] != (u8)literal[i]) {
            return 0;
        }
    }
    return 1;
}

struct commands {
    const u8 *next;
    u32 remaining;
    u32 count;
};

static int
commands(const u8 *image, u32 kind, struct commands *iter)
{
    if (word(image) != 0xfeedfacf || word(image + 4) != 0x100000c ||
        word(image + 8) != 0 || word(image + 12) != kind || word(image + 20) > PAGE - 32) {
        return 0;
    }
    *iter = (struct commands){image + 32, word(image + 20), word(image + 16)};
    return 1;
}

static const u8 *
next(struct commands *iter, u32 *kind, u32 *size)
{
    if (!iter->count || iter->remaining < 8) {
        return 0;
    }
    const u8 *p = iter->next;
    *kind = word(p);
    *size = word(p + 4);
    if (*size < 8 || *size > iter->remaining || (*size & 7)) {
        return 0;
    }
    iter->next += *size;
    iter->remaining -= *size;
    iter->count--;
    return p;
}

static int
inside(u64 start, u64 count, u64 limit)
{
    return start <= limit && count <= limit - start;
}
