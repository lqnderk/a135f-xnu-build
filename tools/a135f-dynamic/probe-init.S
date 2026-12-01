.text
.globl _start
.p2align 2
_start:
    mov x9, sp
    and x9, x9, #-16
    mov sp, x9
    adr x0, console
    mov x1, #2
    mov x16, #5
    svc #0x80
    b.cs sleep
    mov x1, #1
    mov x16, #90
    svc #0x80
    b.cs sleep
    adr x1, started
    adr x2, fork_error
    bl report
    mov x16, #2
    svc #0x80
    b.cs failed_fork
    cbnz x1, child
    sub sp, sp, #16
    str wzr, [sp]
    mov x1, sp
    mov x2, #0
    mov x3, #0
    mov x16, #7
    svc #0x80
    ldr w9, [sp]
    add sp, sp, #16
    b.cs sleep
    cbnz w9, sleep
    adr x1, child_success
    adr x2, child_success_end
    bl report
    b sleep
child:
    mov x0, #1
    adr x1, nobody_group
    mov x16, #80
    svc #0x80
    b.cs failed_creds
    mov x0, #65534
    mov x16, #181
    svc #0x80
    b.cs failed_creds
    mov x0, #65534
    mov x16, #23
    svc #0x80
    b.cs failed_creds
    /* The SWEET build uses XNU's OSX target. Its normal iOS launch path
       takes PLATFORM_IOS in the spawn attributes, even for this fixture. */
    sub sp, sp, #416
    mov x9, sp
    add x10, sp, #416
Lzero:
    stp xzr, xzr, [x9], #16
    cmp x9, x10
    b.ne Lzero
    add x9, sp, #128          // user__posix_spawn_args_desc is 128 bytes
    mov x10, #256
    stp x10, x9, [sp]         // attr_size, attrp
    mov w10, #0x40            // POSIX_SPAWN_SETEXEC
    strh w10, [x9]
    mov w10, #2               // PLATFORM_IOS
    str w10, [x9, #108]       // psa_platform in xnu-8796 ARM64 spawn_internal.h
    adr x1, program
    str x1, [sp, #384]
    mov x0, #0
    mov x2, sp
    add x3, sp, #384
    add x4, sp, #400
    mov x16, #244
    svc #0x80
    adr x1, exec_error
    adr x2, strings_end
    b failed_child
failed_creds:
    adr x1, creds_error
    adr x2, exec_error
failed_child:
    bl report
    mov x0, #1
    mov x16, #1
    svc #0x80
    brk #0
failed_fork:
    adr x1, fork_error
    adr x2, creds_error
    bl report
sleep:
    mov x0, #0
    mov x1, #0
    mov x2, #0
    mov x3, #0
    adr x4, delay
    mov x16, #93
    svc #0x80
    b sleep
report:
    mov x0, #1
    sub x2, x2, x1
    mov x16, #4
    svc #0x80
    ret
.p2align 3
delay: .quad 5, 0
nobody_group: .long 65534
console: .asciz "/dev/console"
program: .asciz "/sbin/a135f-probe"
started: .ascii "DYNAMIC: init starting\n"
fork_error: .ascii "DYNAMIC: fork failed\n"
creds_error: .ascii "DYNAMIC: dropping groups/gid/uid failed\n"
exec_error: .ascii "DYNAMIC: posix_spawn failed\n"
strings_end:
child_success: .ascii "DYNAMIC: PID 1 reaped child with exit status 0\n"
child_success_end:
