/* Copyright 2026 the kmicro authors (NOTICE).
 * SPDX-License-Identifier: Apache-2.0 */
/* Double addition and subtraction on a core without a double-precision FPU, and the conversions to Double that
 * libgcc keeps in the same object.
 *
 * On such a core the compiler turns a Double sum or difference into a call of __aeabi_dadd or __aeabi_dsub, and
 * newlib's libm calls them too. libgcc's routine for ARM and Thumb-2 code (_arm_addsubdf3.o, written in assembly) is
 * one unit in the last place off for operands of opposite sign whose exponents differ by exactly 33, the larger a
 * power of two or barely above: 1024.0 - 1.2e-7 comes out cut towards minus infinity. The functions here round to
 * nearest, ties to even, as IEEE 754 says, and the link takes them ahead of libgcc's. That object of libgcc also has
 * the conversions of Int, UInt, Long, ULong and Float to Double: a program that converts one would pull it into the
 * link, and its __aeabi_dadd would meet the one of this file. So they are here as well, and the object is never
 * linked (tests/unit/test_double_add.py compares the names with libgcc's). The Thumb-1 cores have other routines in
 * libgcc, written in C and right, and larger; they are replaced too, so that every core without the FPU adds with
 * the same code. On a core with a double-precision FPU the compiler uses its instructions, and this file is empty.
 *
 * The functions take and return the bits of a Double in integer registers, as the run-time ABI of ARM passes them in
 * either calling convention, and do no floating-point arithmetic themselves. A NaN result has the bits that libgcc's
 * routine for ARM and Thumb-2 code gives it (km_dadd), on the Thumb-1 cores as well, where libgcc's C routine chooses
 * other ones. There are no rounding modes and no exception flags, as in libgcc. */
#if defined(__ARM_ARCH) && !(defined(__ARM_FP) && (__ARM_FP & 8))
#include <stdint.h>

#define SIGN (1ull << 63)
#define INF (0x7ffull << 52)                    /* the exponent field, all ones */
#define QUIET (1ull << 51)
#define FRAC ((1ull << 52) - 1)

/* x + y. The significands are kept with the leading bit at bit 62, which leaves bit 63 for the carry of a sum and
 * the 10 bits below the last place of the result for rounding. The bits that the smaller operand loses when it is
 * shifted to the exponent of the larger end in bit 0, as one bit that says whether any was set: the rounding needs
 * no more of them, as the result keeps at least 9 bits below its last place, and only a difference of operands with
 * exponents at most 1 apart, which loses nothing, is shifted left by more than one place. */
__attribute__((noinline)) static uint64_t km_dadd(uint64_t x, uint64_t y)    /* one copy for three names */
{
    if ((~x & INF) == 0 || (~y & INF) == 0) {
        /* As libgcc's routine does: the operand that is an infinity or a NaN, quieted when it is a NaN. When both
         * are, the first one, quieted when either is a NaN or they are infinities of opposite sign. */
        if (~x & INF)
            x = y;
        else if (~y & INF)
            y = x;
        return (x & FRAC) || (y & FRAC) || x != y ? x | QUIET : x;
    }
    if (__builtin_expect((x & ~SIGN) < (y & ~SIGN), 0)) {   /* x the larger in magnitude: its sign is the result's */
        uint64_t t = x;
        x = y;
        y = t;
    }
    uint64_t ax = x & ~SIGN, ay = y & ~SIGN;
    if (ay == 0)
        return ax == 0 ? x & y : x;             /* -0 + -0 is -0, and +0 with either zero is +0 */
    uint32_t ex = (uint32_t)(ax >> 52), ey = (uint32_t)(ay >> 52);
    uint64_t mx = (ax & FRAC) << 10 | 1ull << 62, my = (ay & FRAC) << 10 | 1ull << 62;
    if (__builtin_expect(ey == 0, 0)) {         /* subnormal: no leading bit, and the exponent of 1 */
        my &= ~(1ull << 62);
        ey = 1;
        if (ex == 0) {
            mx &= ~(1ull << 62);
            ex = 1;
        }
    }
    uint32_t d = ex - ey;
    if (d) {                                    /* in halves: a shift of 64 bits by a variable is long code */
        uint32_t hi = (uint32_t)(my >> 32), lo = (uint32_t)my, lost;
        if (d < 32) {
            lost = lo << (32 - d);
            lo = lo >> d | hi << (32 - d);
            hi >>= d;
        } else if (d < 64) {
            lost = lo | hi << 1 << (63 - d);
            lo = hi >> (d - 32);
            hi = 0;
        } else {
            lost = 1;
            lo = hi = 0;
        }
        my = (uint64_t)hi << 32 | lo | (lost != 0);
    }
    uint64_t m;
    if ((x ^ y) & SIGN) {
        m = mx - my;
        if (!(m >> 62)) {                       /* normalise, but not below the exponent of the subnormals */
            if (m >> 61 && ex > 1) {
                m <<= 1;
                ex--;
            } else {
                if (m == 0)
                    return 0;                   /* x - x is +0 */
                uint32_t n = (uint32_t)__builtin_clzll(m) - 1;
                if (n >= ex)
                    n = ex - 1;
                m <<= n;
                ex -= n;
            }
        }
    } else {
        m = mx + my;
        if (m >> 63) {
            m = m >> 1 | (m & 1);
            if (++ex == 0x7ff)
                return (x & SIGN) | INF;
        }
    }
    /* Round to nearest, ties to even: adding just under half a unit of the last place, and the last bit, carries
     * into it exactly when the bits below are above half, or half with an odd last bit. The leading bit, when there
     * is one (bit 62), adds 1 to the exponent field: a subnormal result has exponent 1 here and none. A carry of the
     * rounding goes on into the exponent, up to infinity. */
    m += 0x1ff + (m >> 10 & 1);
    return (x & SIGN) | (((uint64_t)(ex - 1) << 52) + (m >> 10));
}

/* Int and UInt to Double: exact, as 32 bits fit the significand. */
__attribute__((noinline)) static uint64_t km_u2d(uint32_t v)
{
    if (v == 0)
        return 0;
    int n = __builtin_clz(v);
    return ((uint64_t)(1023 + 30 - n) << 52) + ((uint64_t)v << (21 + n));
}

/* Long and ULong to Double, rounded to nearest, ties to even. */
__attribute__((noinline)) static uint64_t km_ul2d(uint64_t v)
{
    if (v == 0)
        return 0;
    int n = __builtin_clzll(v);
    v <<= n;
    uint64_t r = ((uint64_t)(1023 + 62 - n) << 52) + (v >> 11);
    uint32_t low = (uint32_t)v & 0x7ff;
    return r + (low > 0x400 || (low == 0x400 && (r & 1)));
}

/* Float to Double: exact. A NaN keeps its sign and payload and is quieted, as in libgcc. */
static uint64_t km_f2d(uint32_t f)
{
    uint64_t s = (uint64_t)(f >> 31) << 63;
    int e = (int)(f >> 23 & 0xff);
    uint32_t m = f & 0x7fffff;
    if (e == 0xff)
        return s | INF | (uint64_t)m << 29 | (m ? QUIET : 0);
    if (e) {
        m |= 0x800000;
    } else {
        if (m == 0)
            return s;
        int n = __builtin_clz(m) - 8;           /* a subnormal: its leading bit to bit 23 */
        m <<= n;
        e = 1 - n;
    }
    return s | (((uint64_t)(e + 895) << 52) + ((uint64_t)m << 29));
}

/* The run-time ABI's names, and the GNU names libgcc gives the same functions. The compiler calls them from the
 * code it generates after LTO has optimised the program: LTO sees no call and would drop those it does not know as
 * library functions, and the link would then fail on them. `used` keeps them; --gc-sections still drops what the
 * image does not call. */
#define KM_LIBCALL __attribute__((used))
#define KM_ALIAS(name) __attribute__((used, alias(name)))
KM_LIBCALL uint64_t __aeabi_dadd(uint64_t a, uint64_t b) { return km_dadd(a, b); }
KM_LIBCALL uint64_t __aeabi_dsub(uint64_t a, uint64_t b) { return km_dadd(a, b ^ SIGN); }
KM_LIBCALL uint64_t __aeabi_drsub(uint64_t a, uint64_t b) { return km_dadd(a ^ SIGN, b); }    /* b - a */
KM_LIBCALL uint64_t __aeabi_ui2d(uint32_t v) { return km_u2d(v); }
KM_LIBCALL uint64_t __aeabi_i2d(int32_t v) { return v < 0 ? SIGN | km_u2d(-(uint32_t)v) : km_u2d((uint32_t)v); }
KM_LIBCALL uint64_t __aeabi_ul2d(uint64_t v) { return km_ul2d(v); }
KM_LIBCALL uint64_t __aeabi_l2d(int64_t v) { return v < 0 ? SIGN | km_ul2d(-(uint64_t)v) : km_ul2d((uint64_t)v); }
KM_LIBCALL uint64_t __aeabi_f2d(uint32_t f) { return km_f2d(f); }
uint64_t __adddf3(uint64_t a, uint64_t b) KM_ALIAS("__aeabi_dadd");
uint64_t __subdf3(uint64_t a, uint64_t b) KM_ALIAS("__aeabi_dsub");
uint64_t __floatunsidf(uint32_t v) KM_ALIAS("__aeabi_ui2d");
uint64_t __floatsidf(int32_t v) KM_ALIAS("__aeabi_i2d");
uint64_t __floatundidf(uint64_t v) KM_ALIAS("__aeabi_ul2d");
uint64_t __floatdidf(int64_t v) KM_ALIAS("__aeabi_l2d");
uint64_t __extendsfdf2(uint32_t f) KM_ALIAS("__aeabi_f2d");
#else
typedef int km_dadd_unused;                     /* ISO C: a translation unit is not empty */
#endif
