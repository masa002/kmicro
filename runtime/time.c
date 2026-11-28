/* Copyright 2010-2024 JetBrains s.r.o. and Kotlin Programming Language contributors.
 * Copyright 2026 the kmicro authors (NOTICE).
 * SPDX-License-Identifier: Apache-2.0 */
/* kotlin.time and kotlin.random natives (Time.cpp of the stock runtime), and the usleep and sleep of platform.posix,
 * on hooks the board provides (kmicro.h):
 *
 *   int64_t kmicro_time_ns(void)       monotonic nanoseconds from any origin: measureTime, TimeSource.Monotonic
 *   int64_t kmicro_wall_time_ns(void)  nanoseconds since 1970-01-01 UTC: Clock.System
 *   uint64_t kmicro_random_seed(void)  the seed of Random.Default
 *
 * A board without a clock leaves the first two out. The program then stops with a panic that names the missing hook
 * when it first asks for the time, instead of measuring with a made-up clock. Random needs no clock: constructing any
 * Random creates Random.Default, which seeds itself from the monotonic clock, and toolchain/retarget.py points that
 * read at kmicro_random_seed. Its default is a constant: Random(seed) gives the same numbers as on every Kotlin
 * platform, and Random.Default repeats its sequence after every reset unless the board returns something that varies
 * (a hardware RNG, ADC noise, a free-running timer). */
#include "kmicro.h"

/* The default of kmicro_time_ns is an alias, so that the runtime can tell whether the board has a clock without
 * calling it (GC.lastGCInfo, system.c). */
int64_t km_no_clock(void)
{
    kmicro_panic("measureTime and TimeSource.Monotonic need the board clock: int64_t kmicro_time_ns(void)");
}
int64_t kmicro_time_ns(void) __attribute__((weak, alias("km_no_clock")));

/* An alias too, so that newlib's time() can tell a board without the wall clock (_gettimeofday, system.c). */
int64_t km_no_wall_clock(void)
{
    kmicro_panic("Clock.System needs the board's wall clock: int64_t kmicro_wall_time_ns(void)");
}
int64_t kmicro_wall_time_ns(void) __attribute__((weak, alias("km_no_wall_clock")));

__attribute__((weak)) uint64_t kmicro_random_seed(void) { return 0; }

KM_NOTHROW int64_t Kotlin_system_getSteadyTimeNanos(void) { return kmicro_time_ns(); }
KM_NOTHROW int64_t Kotlin_system_getSteadyTimeMicros(void) { return kmicro_time_ns() / 1000; }
KM_NOTHROW int64_t Kotlin_system_getSteadyTimeMillis(void) { return kmicro_time_ns() / 1000000; }
KM_NOTHROW int64_t Kotlin_system_getSystemTimeNanos(void) { return kmicro_wall_time_ns(); }

/* usleep and sleep of platform.posix (and of C), which newlib does not have: they wait on the monotonic clock, so a
 * board without kmicro_time_ns stops with the panic that names it. Interrupts run while they wait. They return when
 * the clock has gone on by the time asked: one that counts timer interrupts stands still in an interrupt handler and
 * with interrupts masked, and there they never return. Weak: a board can wait in a low-power mode instead. */
static void wait_ns(int64_t ns)
{
    int64_t end = kmicro_time_ns() + ns;
    while (kmicro_time_ns() < end) {
    }
}

__attribute__((weak)) int usleep(unsigned int us)
{
    wait_ns((int64_t)us * 1000);
    return 0;
}

__attribute__((weak)) unsigned int sleep(unsigned int s)
{
    wait_ns((int64_t)s * 1000000000);
    return 0;
}
