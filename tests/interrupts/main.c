/* Copyright 2026 the kmicro authors (NOTICE).
 * SPDX-License-Identifier: Apache-2.0 */
/* Kotlin code in an interrupt handler: what the runtime refuses, and what works. run_all builds this file once per test
 * case, with one TEST_* macro defined; the handler of the target's periodic interrupt (tick.h) then calls that
 * case's Kotlin function (isr.h). */
#include "kmicro.h"
#include "isr.h"
#include "tick.h"

#ifndef RVR
#define RVR 4000u                       /* the tick's period: 1 ms at the 4 MHz clock QEMU's STM32L475 starts with */
#endif
#ifndef ROUNDS
#define ROUNDS 2000
#endif

static volatile int s_done, s_ticks, s_handled;
static int32_t s_word = 1234;            /* TEST_LIBRARY: read by Kotlin through a pointer made of its address */

#if defined(TEST_BOOT)
/* The board's seed hook, which counts its calls. The start code of the QEMU targets has one too: this test compiles
 * every C file with -D kmicro_random_seed=km_qemu_random_seed, which gives that one, and the runtime's default, a
 * name that the Kotlin code does not call. */
#undef kmicro_random_seed
static volatile int s_seeds;
uint64_t kmicro_random_seed(void);
uint64_t kmicro_random_seed(void)
{
    s_seeds++;
    return 0x2545F4914F6CDD1Du;
}
void *Kotlin_interop_malloc(int64_t size, int32_t align);   /* runtime/interop.c: native memory */
void Kotlin_interop_free(void *ptr);
#ifndef KM_INTEROP_BYTES
#define KM_INTEROP_BYTES 1024u                                /* the runtime's default */
#endif
#endif

void TICK_HANDLER(void)
{
    s_ticks++;
#if defined(TEST_ALLOC)
    if (!s_done) { s_done = 1; alloc_in_handler(s_ticks); }
#elif defined(TEST_TO_STRING)
    if (!s_done) { s_done = 1; to_string_in_handler(12345); }
#elif defined(TEST_GC)
    if (!s_done) { s_done = 1; kmicro_gc(); }
#elif defined(TEST_COLLECT)
    if (!s_done) { s_done = 1; collect_in_handler(); }
#elif defined(TEST_SCHEDULE)
    if (!s_done) { s_done = 1; schedule_gc(); }
#elif defined(TEST_LAZY) || defined(TEST_INIT_ALL)
    if (s_ticks <= 5) read_settings();
    if (s_ticks == 5) s_done = 1;
#elif defined(TEST_THROW)
    s_handled += throw_in_handler();
#elif defined(TEST_THROW_NEW)
    if (!s_done) { s_done = 1; throw_new_in_handler(s_ticks); }
#elif defined(TEST_SWAP_FIELDS)
    swap_fields();
#elif defined(TEST_SWAP_SLOTS)
    swap_slots();
#elif defined(TEST_COPY)
    copy_read();
#elif defined(TEST_WEAK)
    weak_read();
#elif defined(TEST_LIBRARY) || defined(TEST_BOOT)
    if (s_ticks <= 5) s_handled += library_in_handler((int32_t)(intptr_t)&s_word, s_ticks);
    if (s_ticks == 5) s_done = 1;
#elif defined(TEST_ATOMICS)
    if (s_ticks <= 5) s_handled += atomics_in_handler(s_ticks);
    if (s_ticks == 5) s_done = 1;
#elif defined(TEST_STRUCTS)
    if (s_ticks <= 5) s_handled += structs_in_handler(s_ticks);
    if (s_ticks == 5) s_done = 1;
#elif defined(TEST_CHARS)
    if (s_ticks <= 64) s_handled += classify(s_ticks);
    if (s_ticks == 64) s_done = 1;
#endif
}

static void wait_for_handler(void)
{
    for (volatile int i = 0; i < 50000000 && !s_done; i++) {
    }
    tick_stop();
}

int main(void)
{
    kmicro_init();
    kmicro_stats_t a, b;
#if defined(TEST_SCHEDULE)
    kmicro_stats(&a);
    tick_start(RVR);
    wait_for_handler();
    kmicro_stats(&b);
    kmicro_puts("collections by GC.schedule(): in a handler ");
    kmicro_put_int((int32_t)(b.gc_count - a.gc_count));
    schedule_gc();
    kmicro_stats(&a);
    kmicro_puts(", in thread mode ");
    kmicro_put_int((int32_t)(a.gc_count - b.gc_count));
    kmicro_puts("\n");
    return 0;
#elif defined(TEST_INIT_ALL)
    kt_init_all();                      /* every global of package isr: objects, sub-packages, @ThreadLocal */
    kmicro_stats(&a);
    tick_start(RVR);
    wait_for_handler();
    int32_t settings = read_settings();
    kmicro_stats(&b);
    kmicro_puts("settings ");
    kmicro_put_int(settings);
    kmicro_puts(" after 5 handler calls; allocations after kt_init_all: ");
    kmicro_put_int((int32_t)(b.alloc_count - a.alloc_count));
    kmicro_puts("\n");
    return settings == 258 && b.alloc_count == a.alloc_count ? 0 : 1;
#elif defined(TEST_THROW)
    kt_init_all();                      /* creates the exception the handler throws */
    tick_start(RVR);
    int32_t thrown = 0, caught = 0;
    while (s_ticks < 20 && thrown < 200000) {   /* until 20 handler calls came, most of them during a throw */
        caught += throw_in_thread(500);
        thrown += 500;
    }
    tick_stop();
    int ok = caught == thrown && s_ticks >= 20 && s_handled == s_ticks;
    kmicro_puts("thread code: thrown ");
    kmicro_put_int(thrown);
    kmicro_puts(", caught ");
    kmicro_put_int(caught);
    kmicro_puts("; handler: calls ");
    kmicro_put_int(s_ticks);
    kmicro_puts(", caught ");
    kmicro_put_int(s_handled);
    kmicro_puts(ok ? "  OK\n" : "  BROKEN\n");
    return !ok;
#elif defined(TEST_SWAP_FIELDS) || defined(TEST_SWAP_SLOTS)
    swap_setup();
    tick_start(RVR);
#if defined(TEST_SWAP_FIELDS)
    int32_t bad = check_fields(ROUNDS);
#else
    int32_t bad = check_slots(ROUNDS);
#endif
    tick_stop();
    kmicro_stats(&a);
    kmicro_puts("swapped in ");
    kmicro_put_int(s_ticks);
    kmicro_puts(" handler calls, collections ");
    kmicro_put_int((int32_t)a.gc_count);
    kmicro_puts(", bad reads ");
    kmicro_put_int(bad);
    kmicro_puts(bad == 0 && s_ticks > 100 ? "  OK\n" : "  BROKEN\n");
    return bad != 0 || s_ticks <= 100;
#elif defined(TEST_COPY)
    (void)b;
    int32_t size = copy_setup() - 40;   /* four arrays of 8 */
    tick_start(RVR);
    int32_t torn = copy_rotate(ROUNDS, size / 4);
    tick_stop();
    kmicro_stats(&a);
    kmicro_puts("copied and filled under ");
    kmicro_put_int(s_ticks);
    kmicro_puts(" handler calls, torn elements ");
    kmicro_put_int(torn);
    kmicro_puts(torn == 0 && s_ticks > 100 ? "  OK\n" : "  BROKEN\n");
    return torn != 0 || s_ticks <= 100;
#elif defined(TEST_WEAK)
    (void)b;
    kt_init_all();
    tick_start(RVR);
    int32_t bad = weak_rounds(ROUNDS);
    tick_stop();
    kmicro_stats(&a);
    int ok = bad == 0 && s_ticks > 100 && weak_taken() > 100;
    kmicro_puts("weak references read in ");
    kmicro_put_int(s_ticks);
    kmicro_puts(" handler calls, objects taken ");
    kmicro_put_int(weak_taken());
    kmicro_puts(", collections ");
    kmicro_put_int((int32_t)a.gc_count);
    kmicro_puts(", bad reads ");
    kmicro_put_int(bad);
    kmicro_puts(ok ? "  OK\n" : "  BROKEN\n");
    return !ok;
#elif defined(TEST_LIBRARY)
    kt_init_all();                      /* with the objects of the standard library that package isr refers to */
    kmicro_stats(&a);
    tick_start(RVR);
    wait_for_handler();
    kmicro_stats(&b);
    kmicro_puts("native memory, pointers, an unsigned range, Random and Duration first used in a handler: ");
    kmicro_put_int(s_handled);
    kmicro_puts(" of 25 checks; allocations after kt_init_all: ");
    kmicro_put_int((int32_t)(b.alloc_count - a.alloc_count));
    kmicro_puts("\n");
    return s_handled == 25 && b.alloc_count == a.alloc_count ? 0 : 1;
#elif defined(TEST_ATOMICS)
    kt_init_all();                      /* creates the atomics the handler uses */
    kmicro_stats(&a);
    tick_start(RVR);
    wait_for_handler();
    kmicro_stats(&b);
    kmicro_puts("the atomics, a @Volatile field and println used in a handler: ");
    kmicro_put_int(s_handled);
    kmicro_puts(" of 25 checks; allocations after kt_init_all: ");
    kmicro_put_int((int32_t)(b.alloc_count - a.alloc_count));
    kmicro_puts("\n");
    return s_handled == 25 && b.alloc_count == a.alloc_count ? 0 : 1;
#elif defined(TEST_BOOT)
    (void)a;
    (void)b;
    int seeds_before = s_seeds;         /* nothing has used kotlin.random yet */
    kt_init_all();                      /* creates Random.Default, which takes its seed from the hook */
    int seeds_init = s_seeds;
    void *all = Kotlin_interop_malloc(KM_INTEROP_BYTES - 8, 8);   /* the whole native memory: none of it is taken */
    Kotlin_interop_free(all);
    tick_start(RVR);
    wait_for_handler();                 /* the handler uses Random, native memory and the rest of library.kt */
    int32_t empty = cstr_size(0);       /* "".cstr: EmptyCString is created now */
    int ok = seeds_before == 0 && seeds_init == 1 && s_seeds == 1 && all != 0 && s_handled == 25 && empty == 1;
    kmicro_puts("seed hook calls: ");
    kmicro_put_int(seeds_before);
    kmicro_puts(" before kt_init_all, ");
    kmicro_put_int(seeds_init);
    kmicro_puts(" after it, ");
    kmicro_put_int(s_seeds);
    kmicro_puts(" after the handler used Random; native memory after kt_init_all: ");
    kmicro_puts(all ? "all free" : "taken");
    kmicro_puts("; handler checks ");
    kmicro_put_int(s_handled);
    kmicro_puts(" of 25; \"\".cstr is ");
    kmicro_put_int(empty);
    kmicro_puts(" byte");
    kmicro_puts(ok ? "  OK\n" : "  BROKEN\n");
    return !ok;
#elif defined(TEST_STRUCTS)
    kt_init_all();                      /* with the companions of the struct types of the .def files */
    kmicro_stats(&a);
    tick_start(RVR);
    wait_for_handler();
    kmicro_stats(&b);
    kmicro_puts("struct types of two .def files first used in a handler: ");
    kmicro_put_int(s_handled);
    kmicro_puts(" of 10 checks; allocations after kt_init_all: ");
    kmicro_put_int((int32_t)(b.alloc_count - a.alloc_count));
    kmicro_puts("\n");
    return s_handled == 10 && b.alloc_count == a.alloc_count ? 0 : 1;
#elif defined(TEST_CHARS)
    (void)a;
    (void)b;
    tick_start(RVR);                    /* no kt_init_all(): the handler is the first to read the Unicode tables */
    wait_for_handler();
    int32_t sum = 0;
    for (int i = 1; i <= 64; i++)
        sum += classify(i);
    int ok = s_done && s_handled == sum;
    kmicro_puts("64 characters classified by a handler first: checksum ");
    kmicro_put_int(s_handled);
    kmicro_puts(", by the main code afterwards ");
    kmicro_put_int(sum);
    kmicro_puts(ok ? "  OK\n" : "  BROKEN\n");
    return !ok;
#else                                  /* the cases the runtime must stop */
    (void)a;
    (void)b;
    tick_start(RVR);
    wait_for_handler();
    kmicro_puts("the handler returned\n");
    return 1;
#endif
}
