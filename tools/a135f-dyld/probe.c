/* Own iOS 16 fixture. Each constructor consumes its dependency's state. */
#if defined(LEAF)
static int state;
static int *volatile rebased = &state;

__attribute__((constructor))
static void initialize(void)
{
    *rebased = 0x13;
}

int leaf_value(void)
{
    return state;
}
#elif defined(MIDDLE)
extern int leaf_value(void);
static int (*volatile imported)(void) = leaf_value;
static int state;

__attribute__((constructor))
static void initialize(void)
{
    if (imported() == 0x13) {
        state = 0x135;
    }
}

int middle_value(void)
{
    return state;
}
#else
extern int middle_value(void);
static int (*volatile imported)(void) = middle_value;
static int state;

__attribute__((constructor))
static void initialize(void)
{
    if (imported() == 0x135) {
        state = 0x135f;
    }
}

int main(void)
{
    if (state != 0x135f || imported() != 0x135) {
        return 0x51;
    }
    register unsigned long value __asm("x0");
    __asm volatile("mov x16, #24\n\tsvc #0x80\n\tcneg %0, %0, cs"
                   : "=r"(value) :: "x1", "x16", "cc", "memory");
    if (value != 65534) {
        return 0x52;
    }
    __asm volatile("mov x16, #20\n\tsvc #0x80\n\tcneg %0, %0, cs"
                   : "=r"(value) :: "x1", "x16", "cc", "memory");
    return (long)value > 1 ? 0 : 0x53;
}
#endif
