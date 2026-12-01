.text
.globl _start
.p2align 2
_start:
    mov x0, sp
    and x9, x0, #-16
    mov sp, x9
    bl _load_probe
    mov x16, #1
    svc #0x80
    brk #0
