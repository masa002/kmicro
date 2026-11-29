/* Copyright 2026 the kmicro authors (NOTICE).
 * SPDX-License-Identifier: Apache-2.0 */
/* A C driver API in the shapes vendor headers use: structs by value, callbacks, globals, varargs and static inline
 * helpers. Kotlin calls it through cinterop (drv.def, package drv); drv.c implements it. */
#ifndef DRV_H
#define DRV_H
#include <stdint.h>

extern int32_t drv_counter;                     /* a C global Kotlin reads and writes */

typedef struct { int32_t x, y; } pt_t;
pt_t pt_make(int32_t x, int32_t y);             /* a struct returned by value */
int32_t pt_sum(pt_t p);                         /* a struct passed by value */

/* Structs of floating-point numbers returned by value: in registers on a core with an FPU, in memory on one
 * without (there kbuild rewrites the bridges: toolchain/aapcs.py). To Kotlin, and from a Kotlin callback to C. */
typedef struct { float x, y; } vec2_t;
typedef struct { double re, im; } cplx_t;
vec2_t vec_scale(vec2_t v, float k);
cplx_t cplx_conj(cplx_t z);
typedef vec2_t (*vec_cb_t)(vec2_t, float);
int32_t vec_apply(vec_cb_t cb);                 /* calls cb({ 1.5, -2.5 }, 2) and returns x * 100 + y */
typedef struct { float v; } one_t;              /* 4 bytes: in r0 on a core without an FPU */
one_t one_half(one_t a);

/* such a call in a loop of a header's inline function: 6000 passes must not take 6000 result slots of stack */
static inline int32_t vec_count(int32_t n)
{
    float s = 0;
    for (int32_t i = 0; i < n; i++) {
        vec2_t one = { 1.0f, 0.0f };
        s += vec_scale(one, 1.0f).x;
    }
    return (int32_t)s;
}

typedef int32_t (*drv_cb_t)(int32_t);
void drv_set_cb(drv_cb_t cb);                   /* the driver keeps a callback ... */
int32_t drv_fire(int32_t v);                    /* ... and calls it later */
void drv_sort(int32_t *v, int32_t n, int (*cmp)(const void *, const void *));       /* qsort with a comparator */
int32_t drv_poll(int32_t n);                    /* C that calls Kotlin again: kt_on_sample(n) + 1 */

int32_t sum_va(int32_t n, ...);                 /* varargs */

uint32_t plain_fn(uint32_t v);

/* static inline helpers, compiled into the program by cinterop: a loop, an immediate in inline assembly, a string
 * constant with a '#' in it, and restrict pointers (inlined, they leave a noalias scope in the code) */
static inline uint32_t sum_to(uint32_t n)
{
    uint32_t s = 0;
    for (uint32_t i = 1; i <= n; i++)
        s += plain_fn(i);
    return s;
}

static inline uint32_t add_one_asm(uint32_t v)
{
    uint32_t r;
    __asm__("adds %0, %1, #1" : "=l"(r) : "l"(v) : "cc");    /* a form every Cortex-M has, ARMv6-M included */
    return r;
}

static inline const char *slot_name(void) { return "slot #1"; }

static inline void copy_n(int32_t *restrict dst, const int32_t *restrict src, int32_t n)
{
    for (int32_t i = 0; i < n; i++)
        dst[i] = src[i];
}

static inline int32_t copy_sum(int32_t *restrict dst, const int32_t *restrict src, int32_t n)
{
    copy_n(dst, src, n);
    int32_t s = 0;
    for (int32_t i = 0; i < n; i++)
        s += dst[i];
    return s;
}

#endif
