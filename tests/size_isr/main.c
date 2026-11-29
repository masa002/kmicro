/* Copyright 2026 the kmicro authors (NOTICE).
 * SPDX-License-Identifier: Apache-2.0 */
/* A Kotlin interrupt handler built with --size that allocates: the runtime must stop it ("allocation inside an
 * interrupt handler"), and isr_check must find the path to the allocation. The handler is the Kotlin function itself
 * (isr.h), which the vector table of a Cortex-M core calls. */
#include "kmicro.h"
#include "isr.h"
#include "tick.h"

int main(void)
{
    kmicro_init();
    kt_init_all();
    if (keep_all(2) != 30)              /* thread code may box: 3 + 6 + 9 + 12 */
        return 1;
    tick_start(4000u);
    for (volatile int i = 0; i < 50000000 && ticks_seen() < 3; i++) {
    }
    tick_stop();
    kmicro_puts("the handler ran three times\n");
    return 1;
}
