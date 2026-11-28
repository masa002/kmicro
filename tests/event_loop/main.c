/* Copyright 2026 the kmicro authors (NOTICE).
 * SPDX-License-Identifier: Apache-2.0 */
/* The C side of the event loop (event_loop.kt) on QEMU: a 1 kHz clock from the target's periodic interrupt (tick.h),
 * injected button presses, WFI between steps. Interrupts are masked and waited for with support/hw.h, which does
 * it on every core: an ARM core before ARMv6 has no cpsid, cpsie and wfi. */
#include "kmicro.h"
#include "hw.h"
#include "tick.h"
#include <stdint.h>

void kt_start(void);                            /* Kotlin: @CName("kt_start") fun startApp() */
int32_t kt_step(int32_t events, int32_t now);   /* Kotlin: @CName("kt_step") fun step(events: Int, nowMs: Int): Int */
int32_t kt_result(void);                        /* Kotlin: @CName("kt_result") fun result(): Int */

static volatile uint32_t s_ms;
static volatile uint32_t s_events;
void TICK_HANDLER(void)
{
    s_ms++;
    if (s_ms == 1200 || s_ms == 2300)           /* the "button" presses */
        s_events |= 1u;
}

int main(void)
{
    kmicro_init();
    tick_start(4000u);                  /* 1 ms at the 4 MHz clock (MSI) the STM32L4 and QEMU's model start with */
    kt_start();
    uint32_t steps = 0, sleeps = 0;
    while (s_ms < 3000u) {
        uint32_t m = hw_irq_save();
        uint32_t ev = s_events;
        s_events = 0;
        hw_irq_restore(m);
        int32_t next = kt_step((int32_t)ev, (int32_t)s_ms);
        steps++;
        if (next == 0)
            continue;
        /* every coroutine waits: sleep until the next timer or an event (the device enters Stop 1 here) */
        uint32_t until = next < 0 ? 0xFFFFFFFFu : s_ms + (uint32_t)next;
        while (s_ms < until && s_ms < 3000u) {
            m = hw_irq_save();
            if (s_events) {
                hw_irq_restore(m);
                break;
            }
            hw_wfi();                   /* a pending interrupt still wakes the core */
            hw_irq_restore(m);
            sleeps++;
        }
    }
    int32_t r = kt_result();
    kmicro_puts("event loop: ticks*100+presses = "); kmicro_put_int(r);
    kmicro_puts("   steps "); kmicro_put_int((int32_t)steps);
    kmicro_puts(", WFI sleeps "); kmicro_put_int((int32_t)sleeps);
    kmicro_puts(r == 502 ? "  OK\n" : "  WRONG (expected 502)\n");
    return r == 502 ? 0 : 1;
}
