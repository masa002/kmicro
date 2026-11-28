/* Copyright 2026 the kmicro authors (NOTICE).
 * SPDX-License-Identifier: Apache-2.0 */
/* Bare-metal start for QEMU's raspi0 machine, a Raspberry Pi Zero: a BCM2835 with an ARM1176JZF-S (ARMv6KZ).
 * Exception vectors, a stack per mode, VFP on, .data/.bss init, MMU null and stack guards, an interrupt entry for
 * the chip's interrupt controller, init_array, main, semihosting output, exit and clocks, a fault report. The
 * program runs in Supervisor mode, the mode the core starts in, with the MMU on and a flat map.
 *
 * All of it is ARM code: this core has no Thumb-2, and its Thumb code cannot reach the FPU or the CPSR. So the
 * entries below need no target("arm"), as those of targets/qemu-virt do, whose layout this file follows. */
#include <stdint.h>
#include <string.h>
#include "kmicro.h"

extern uint32_t _estack, _sidata, _sdata, _edata, _sbss, _ebss, _sguard, _eguard;
extern uint32_t _sram, _ttb, _ttb2, _irq_guard, _exc_guard;
extern void (*__init_array_start[])(void), (*__init_array_end[])(void);
int main(void);
void kmicro_exit(int code);

#define ENTRY __attribute__((naked, used))
#define NULL_GUARD (1u << 20)                                   /* the first megabyte of the address space */
#define IRQ_BASIC_PENDING (*(volatile uint32_t *)0x2000B200u)  /* the interrupt controller of the BCM2835 */
#define IRQ_PENDING_1     (*(volatile uint32_t *)0x2000B204u)
#define IRQ_PENDING_2     (*(volatile uint32_t *)0x2000B208u)

/* The exception vectors: VBAR points here (this core has the Security Extensions, and with them that register),
 * and QEMU enters the image here too (ENTRY in raspi0.ld), as a reset does. */
__attribute__((section(".vectors"))) ENTRY void vectors(void)
{
    __asm volatile("b Reset_Handler\n"
                   "b undefined_entry\n"
                   "b svc_entry\n"
                   "b prefetch_abort_entry\n"
                   "b data_abort_entry\n"
                   "b .\n"                                      /* not used */
                   "b irq_entry\n"
                   "b fiq_entry\n");
}

/* Each mode has its own stack pointer. IRQ mode gets a stack for the handlers; FIQ, Abort and Undefined mode share
 * one, since each of them ends in the fault report. Then the vectors, and VFP before any compiled C code runs: with
 * LTO, main and the Kotlin code it calls can be inlined into the C start function, whose prologue then saves FP
 * registers (vpush). lr is set to 0xFFFFFFFF, the address of no function, where a stack trace and the search for an
 * exception handler end. ARMv6 has no isb: the write to CP15 that flushes the prefetch buffer stands for it. */
ENTRY void Reset_Handler(void)
{
    __asm volatile("cpsid aif, #0x11\n"                         /* FIQ mode, interrupts masked */
                   "ldr sp, =_exc_stack\n"
                   "cps #0x12\n"                                /* IRQ */
                   "ldr sp, =_irq_stack\n"
                   "cps #0x17\n"                                /* Abort */
                   "ldr sp, =_exc_stack\n"
                   "cps #0x1B\n"                                /* Undefined */
                   "ldr sp, =_exc_stack\n"
                   "cps #0x13\n"                                /* Supervisor: the program's mode */
                   "ldr sp, =_estack\n"
                   "ldr r0, =vectors\n"
                   "mcr p15, 0, r0, c12, c0, 0\n");             /* VBAR */
#if defined(__ARM_FP)
    __asm volatile("mrc p15, 0, r0, c1, c0, 2\n"                /* CPACR */
                   "orr r0, r0, #0x00F00000\n"                  /* CP10/CP11 full access (VFP) */
                   "mcr p15, 0, r0, c1, c0, 2\n"
                   "mov r0, #0\n"
                   "mcr p15, 0, r0, c7, c5, 4\n"                /* flush the prefetch buffer */
                   "mov r0, #0x40000000\n"                      /* FPEXC.EN */
                   "vmsr fpexc, r0\n");
#endif
    __asm volatile("mvn lr, #0\n"                               /* no return address: a stack walk ends here */
                   "ldr r0, =start_c\n"
                   "bx r0\n"
                   ".ltorg\n");
}

/* The MMU, with a flat map, for two guards without access that turn silent memory corruption into a fault report.
 * The first-level table maps the 4 GB in sections of 1 MB, each readable and writable.
 * Guard 0, address 0: the first megabyte is not mapped. The machine has RAM there, so reading a null object or a
 * null C pointer would return data instead of faulting. (So the image is not where the firmware of a Raspberry Pi
 * loads one, at 0x8000, but in the megabyte above: raspi0.ld.)
 * Guard 1: the 4 KB between .bss and the stack (raspi0.ld). An overflowing stack faults there before it writes
 * .bss, which holds the Kotlin heap and the runtime's globals. A function whose frame is larger than the guard
 * could step over it without writing into it (targets/qemu-l475/start.c has the sizes). The megabyte the RAM lies
 * in has a second-level table of 4 KB pages for this, which also leaves a page below each of the two exception
 * stacks unmapped.
 * The table entries are those of ARMv6, without the subpages of ARMv5: SCTLR.XP chooses that form.
 * SCTLR.A is set with it: a load or store of a word or halfword at an address that is not a multiple of its size
 * then faults. As the core leaves reset it would read the aligned word and rotate it (SCTLR.U is 0), which is not
 * what any code means; the compiler makes no such access (tests/qbuild/unaligned.c checks the setting). */
static void mmu_guards(void)
{
    uint32_t *l1 = &_ttb, *l2 = &_ttb2;
    uint32_t ram = (uint32_t)&_sram;                            /* raspi0.ld: at the start of a megabyte */
    for (uint32_t i = 0; i < 4096u; i++)
        l1[i] = (i << 20) | 0xC02u;                             /* section, AP = 11 (read and write), domain 0 */
    l1[0] = 0;
    for (uint32_t i = 0; i < 256u; i++)
        l2[i] = (ram + (i << 12)) | 0x032u;                     /* small page, AP = 11 */
    l2[((uint32_t)&_sguard - ram) >> 12] = 0;
    l2[((uint32_t)&_irq_guard - ram) >> 12] = 0;
    l2[((uint32_t)&_exc_guard - ram) >> 12] = 0;
    l1[ram >> 20] = (uint32_t)l2 | 1u;                          /* a second-level table, domain 0 */
    uint32_t sctlr;
    __asm volatile("mcr p15, 0, %1, c2, c0, 0\n"                /* TTBR0 */
                   "mcr p15, 0, %2, c2, c0, 2\n"                /* TTBCR = 0: TTBR0 maps everything */
                   "mcr p15, 0, %3, c3, c0, 0\n"                /* DACR: domain 0 checks the permissions */
                   "mcr p15, 0, %2, c8, c7, 0\n"                /* invalidate the TLBs */
                   "mrc p15, 0, %0, c1, c0, 0\n"                /* SCTLR */
                   "orr %0, %0, #0x00800000\n"                  /* XP: the table entries of ARMv6 */
                   "orr %0, %0, #3\n"                           /* A: unaligned accesses fault; M: the MMU on */
                   "mcr p15, 0, %0, c1, c0, 0\n"
                   "mcr p15, 0, %2, c7, c5, 4\n"                /* flush the prefetch buffer */
                   : "=&r"(sctlr) : "r"(l1), "r"(0u), "r"(1u) : "memory");
    (void)sctlr;
}

/* main in a function of its own: whatever LTO inlines into it, start_c keeps a small frame, so clearing .bss can
 * never clear start_c's own stack. */
__attribute__((noinline)) static int run_main(void) { return main(); }

__attribute__((noinline, used, noreturn)) void start_c(void)
{
    memcpy(&_sdata, &_sidata, (size_t)((char *)&_edata - (char *)&_sdata));
    memset(&_sbss, 0, (size_t)((char *)&_ebss - (char *)&_sbss));
    mmu_guards();
    /* The core takes IRQs from here on, as a Cortex-M does from its reset: those a program enables in the interrupt
     * controller, where none is enabled yet. FIQ stays masked: nothing here handles it. */
    __asm volatile("cpsie i");
    for (void (**f)(void) = __init_array_start; f < __init_array_end; f++)
        (*f)();
    kmicro_exit(run_main());
    for (;;) {
    }
}

/* ---- faults: a report, then exit 99 ----
 * Each entry runs in the mode of its exception, on the stack that mode shares with the two other fault modes: it
 * sets the stack pointer again, since a report never returns. It passes on what the mode banks: lr, which is the
 * address of the faulting instruction plus an offset per exception, and the SPSR, the CPSR of the faulting code.
 * The stack pointer and lr of that code are banked in its own mode, so the entry visits that mode to read them;
 * r3 to r7 are the same registers in every mode. An SVC of the program is taken in the program's own mode,
 * Supervisor mode: there is no other mode to visit. Its stack pointer is the one the entry had before it set its
 * own, kept in r3, and its lr is gone, because the exception wrote the return address over it: the report says
 * "lr unknown". tools/symbolize.py resolves the report's "at 0x..." address. */
enum { UNDEFINED = 1, SVC = 2, PREFETCH_ABORT = 3, DATA_ABORT = 4, FIQ = 7 };               /* the vector's index */
typedef struct { uint32_t vector, lr, spsr, sp_usr, lr_usr; } fault_t;

#define FAULT_ENTRY(name, vector)                                                                              \
    ENTRY void name(void)                                                                                      \
    {                                                                                                          \
        __asm volatile("mov r3, sp\n"                                                                          \
                       "ldr sp, =_exc_stack\n"                                                                 \
                       "mov r4, #" #vector "\n"                                                                \
                       "b fault_entry\n"                                                                       \
                       ".ltorg\n");                                                                            \
    }
FAULT_ENTRY(undefined_entry, 1)
FAULT_ENTRY(svc_entry, 2)
FAULT_ENTRY(prefetch_abort_entry, 3)
FAULT_ENTRY(data_abort_entry, 4)
FAULT_ENTRY(fiq_entry, 7)

ENTRY void fault_entry(void)
{
    __asm volatile("mov r5, lr\n"
                   "mrs r6, spsr\n"
                   "mrs r7, cpsr\n"
                   "and r0, r6, #0x1F\n"
                   "cmp r0, #0x10\n"                            /* User mode has the registers of System mode, */
                   "moveq r0, #0x1F\n"                          /* from which there is a way back */
                   "orr r0, r0, #0xC0\n"                        /* IRQ and FIQ stay masked */
                   "msr cpsr_c, r0\n"
                   "mov r1, sp\n"
                   "mov r2, lr\n"
                   "msr cpsr_c, r7\n"
                   "eor r0, r6, r7\n"
                   "tst r0, #0x1F\n"                            /* the faulting code ran in this very mode: */
                   "moveq r1, r3\n"                             /* its sp, as the entry found it */
                   "push {r1, r2}\n"                            /* fault_t, from its end */
                   "push {r4, r5, r6}\n"
                   "mov r0, sp\n"
                   "sub sp, sp, #4\n"                           /* 8-byte alignment for the C code */
                   "bl start_fault\n");                         /* never returns */
}

static void put_hex(const char *label, uint32_t v)
{
    char b[11] = "0x";
    for (int i = 0; i < 8; i++) {
        unsigned d = (v >> (28 - 4 * i)) & 0xFu;
        b[2 + i] = (char)(d < 10u ? '0' + d : 'a' + d - 10u);
    }
    b[10] = 0;
    kmicro_puts(label);
    kmicro_puts(b);
}

static int within(uintptr_t a, uintptr_t lo, uintptr_t hi) { return a >= lo && a < hi; }

__attribute__((used, noreturn)) void start_fault(const fault_t *f)
{
    static const char *const names[] = { 0, "undefined instruction", "SVC", "prefetch abort", "data abort", 0, 0,
                                         "FIQ" };
    static const uint8_t back[] = { 0, 4, 4, 4, 8, 0, 4, 4 };  /* lr minus this is the instruction (ARM state) */
    uint32_t dfsr, dfar, ifsr, ifar;
    __asm volatile("mrc p15, 0, %0, c5, c0, 0\n"
                   "mrc p15, 0, %1, c6, c0, 0\n"
                   "mrc p15, 0, %2, c5, c0, 1\n"
                   "mrc p15, 0, %3, c6, c0, 2\n" : "=&r"(dfsr), "=&r"(dfar), "=&r"(ifsr), "=&r"(ifar));
    int thumb = (f->spsr & 0x20u) != 0u;
    /* In Thumb state lr is 2 less far for an undefined instruction or an SVC, and as in ARM state for the others. */
    uint32_t pc = f->lr - back[f->vector] + (thumb && f->vector <= SVC ? 2u : 0u);
    uintptr_t gs = (uintptr_t)&_sguard, ge = (uintptr_t)&_eguard, ig = (uintptr_t)&_irq_guard;
    uint32_t mode = f->spsr & 0x1Fu, cpsr;
    __asm volatile("mrs %0, cpsr" : "=r"(cpsr));
    int lr_lost = mode == (cpsr & 0x1Fu);                       /* the exception was taken in the code's own mode */
    /* Only an access to memory that is not mapped is one of the guards: a translation fault, of a section (status
     * 5) or of a page (7). A breakpoint is a prefetch abort too, with another status and no address. */
    int data = f->vector == DATA_ABORT && ((dfsr & 0x40Du) == 0x005u);
    int prefetch = f->vector == PREFETCH_ABORT && ((ifsr & 0x40Du) == 0x005u);
    int overflow = data && (within(dfar, gs, ge) || within(dfar, ig, ig + 4096u)        /* a store into a guard */
                            || (mode != 0x12u && within(f->sp_usr, (uintptr_t)&_sram, ge))  /* SP in it or past it */
                            || (mode == 0x12u && f->sp_usr < ig + 4096u));
    int null_access = (data && dfar < NULL_GUARD)                                        /* a load or store */
                      || (prefetch && ifar < NULL_GUARD);                                /* a call through null */
    const char *kind = overflow ? "stack overflow" : null_access ? "null pointer access" : 0;
    kmicro_puts("kmicro fault: ");
    if (kind) {
        kmicro_puts(kind);
        kmicro_puts(" (");
    }
    kmicro_puts(names[f->vector]);
    if (f->vector == FIQ)
        kmicro_puts(" without a handler");
    if (kind)
        kmicro_puts(")");
    put_hex(" at ", pc);
    put_hex("\n    sp ", f->sp_usr);
    if (lr_lost)
        kmicro_puts("  lr unknown");
    else
        put_hex("  lr ", f->lr_usr);
    put_hex("  cpsr ", f->spsr);
    put_hex("  dfsr ", dfsr);
    put_hex("  dfar ", dfar);
    put_hex("  ifsr ", ifsr);
    put_hex("  ifar ", ifar);
    kmicro_puts("\n");
    kmicro_exit(99);
    for (;;) {
    }
}

/* ---- interrupts ----
 * The core has one vector for all of them, and the interrupt controller says which one came. The entry saves what a
 * handler may change and the interrupted code still needs: r0-r3, r12 and lr, and with an FPU the registers that no
 * function has to keep (d0-d7) and the FPSCR. A Cortex-M saves these itself when it takes an exception; here nothing
 * does, and a handler, Kotlin or C, is compiled to use them freely.
 * The handler runs in IRQ mode, on that mode's stack, with IRQs masked: handlers do not nest, and the mode is how
 * the runtime knows that a handler is running (runtime/km_cpu.h). clrex before the return: the atomics are
 * exclusive loads and stores, and the store of the interrupted code must fail after a handler ran (the test
 * qbuild_exclusive fails without this line, as on the Cortex-A7). */
ENTRY void irq_entry(void)
{
    __asm volatile("sub lr, lr, #4\n"                           /* the instruction to return to */
                   "push {r0-r3, r12, lr}\n"
                   "mov r0, lr\n"
#if defined(__ARM_FP)
                   "vpush {d0-d7}\n"
                   "vmrs r1, fpscr\n"
                   "push {r1, r2}\n"                            /* r2: 8-byte alignment for the C code */
#endif
                   "bl start_irq\n"
#if defined(__ARM_FP)
                   "pop {r1, r2}\n"
                   "vmsr fpscr, r1\n"
                   "vpop {d0-d7}\n"
#endif
                   "clrex\n"
                   "ldm sp!, {r0-r3, r12, pc}^\n");           /* and the CPSR back from the SPSR */
}

/* The handlers: IRQ0_Handler to IRQ71_Handler. 0 to 63 are the interrupts of the chip's peripherals, numbered as
 * the two pending and enable registers of its interrupt controller number them (1 and 3 are compare registers of
 * the system timer, 29 is the auxiliary peripherals, 57 the UART); 64 to 71 are the eight of the basic pending
 * register (64 is the ARM timer). A program defines the ones it uses, in C or in Kotlin (--c-api), and enables them
 * in the controller. One that is enabled without a handler ends in a fault report, which names its number. The
 * table is in a section of its own, where tools/isr_check.py finds the handlers: nothing else in the image says
 * that these functions are called from an interrupt. */
static void irq_unhandled(void) {}
#define IRQ(n) void IRQ##n##_Handler(void) __attribute__((weak, alias("irq_unhandled")));
#define IRQ10(t) IRQ(t##0) IRQ(t##1) IRQ(t##2) IRQ(t##3) IRQ(t##4) IRQ(t##5) IRQ(t##6) IRQ(t##7) IRQ(t##8) IRQ(t##9)
#define IRQS IRQ(0) IRQ(1) IRQ(2) IRQ(3) IRQ(4) IRQ(5) IRQ(6) IRQ(7) IRQ(8) IRQ(9) \
             IRQ10(1) IRQ10(2) IRQ10(3) IRQ10(4) IRQ10(5) IRQ10(6) IRQ(70) IRQ(71)
IRQS
#undef IRQ
#define IRQ(n) IRQ##n##_Handler,

__attribute__((section(".irq_handlers"), used))
void (*const irq_handlers[72])(void) = { IRQS };

/* The controller has no register that names the interrupt and none that acknowledges it: the three pending
 * registers have a bit for each one that is asking and enabled. The lowest number is served; its handler makes the
 * peripheral stop asking, and another one that asks interrupts again as soon as this one has returned.
 * In a section of its own, which the linker script puts between _sirq_entry and _eirq_entry: a handler returns to
 * this function, and by that address the runtime knows a handler from the functions a handler calls
 * (runtime/km_cpu.h). */
__attribute__((used, section(".irq_entry"))) void start_irq(uint32_t pc)
{
    uint32_t low = IRQ_PENDING_1, high = IRQ_PENDING_2, basic = IRQ_BASIC_PENDING & 0xFFu;
    if (!(low | high | basic))                                  /* none after all: it was withdrawn */
        return;
    uint32_t n = low ? (uint32_t)__builtin_ctz(low) : high ? 32u + (uint32_t)__builtin_ctz(high)
                                                           : 64u + (uint32_t)__builtin_ctz(basic);
    if (irq_handlers[n] == irq_unhandled) {
        kmicro_puts("kmicro fault: interrupt ");
        kmicro_put_int((int32_t)n);
        put_hex(" without a handler at ", pc);
        kmicro_puts("\n");
        kmicro_exit(99);
    }
    /* Through a volatile pointer: the link knows the table, and with few handlers in it, it would put a handler's
     * code into this function. The handler would then return into irq_entry, outside the two symbols. */
    void (*volatile handler)(void) = irq_handlers[n];
    handler();
}

/* ARM semihosting (QEMU -semihosting): the call is an SVC, with this number in ARM state. */
static int semi(int op, void *arg)
{
    register int r0 __asm("r0") = op;
    register void *r1 __asm("r1") = arg;
    __asm volatile("svc 0x123456" : "+r"(r0) : "r"(r1) : "memory", "lr");
    return r0;
}
void kmicro_puts(const char *s) { semi(0x04, (void *)s); }     /* SYS_WRITE0 */
void kmicro_exit(int code)
{
    uint32_t args[2] = { 0x20026u, (uint32_t)code };          /* ADP_Stopped_ApplicationExit, exit code */
    semi(0x20, args);                                           /* SYS_EXIT_EXTENDED */
    for (;;) {
    }
}

/* ---- clocks for kotlin.time and kotlin.random (the hooks in kmicro.h): the host's clocks through semihosting, so
 * the timers stay free for the program ---- */
int64_t kmicro_time_ns(void)
{
    static uint32_t s_hz;
    uint32_t t[2];
    if (s_hz == 0u)
        s_hz = (uint32_t)semi(0x31, 0);                         /* SYS_TICKFREQ */
    if (s_hz == 0u || s_hz == 0xFFFFFFFFu || semi(0x30, t) != 0)   /* SYS_ELAPSED */
        kmicro_panic("semihosting SYS_ELAPSED / SYS_TICKFREQ failed");
    uint64_t ticks = (uint64_t)t[1] << 32 | t[0];
    return (int64_t)(ticks / s_hz * 1000000000u + ticks % s_hz * 1000000000u / s_hz);
}

int64_t kmicro_wall_time_ns(void)
{
    static int64_t s_offset;                                    /* wall clock minus monotonic clock, taken once */
    if (s_offset == 0)
        s_offset = (int64_t)(uint32_t)semi(0x11, 0) * 1000000000 - kmicro_time_ns();   /* SYS_TIME: whole seconds */
    return s_offset + kmicro_time_ns();
}

uint64_t kmicro_random_seed(void) { return (uint64_t)kmicro_time_ns(); }   /* a different Random.Default each run */
