/* Copyright 2026 the kmicro authors (NOTICE).
 * SPDX-License-Identifier: Apache-2.0 */
/* Double sums of a power of two and a number of the other sign 33 exponents below it, the operands that libgcc's
 * routine for ARM and Thumb-2 code rounds towards minus infinity (runtime/dadd.c): 2^e - y and -2^e + y for 2000
 * numbers y, and the five differences of tests/diff/d_double_add.kt. The right result of each is worked out with
 * integers, so the program runs on a PC as well (cc dadd.c && ./a.out), and prints 0 wrong there. */
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define H(u) ((unsigned long)((u) >> 32))
#define L(u) ((unsigned long)((u) & 0xffffffffu))
static uint64_t bits(double d) { uint64_t u; memcpy(&u, &d, 8); return u; }
static double dbl(uint64_t u) { double d; memcpy(&d, &u, 8); return d; }

/* 2^e - m * 2^(e-85), correctly rounded (to nearest, ties to even), for 2^52 <= m < 2^53; e is the biased exponent.
   The exact difference is 2^(e-85) * (2^85 - m), and 2^85 - m = ((2^53 - 2^21) << 32) + (2^53 - m). */
static uint64_t want(unsigned e, uint64_t m)
{
    uint64_t d = (1ull << 53) - m;
    uint64_t hi = (1ull << 53) - (1ull << 21) + (d >> 32);
    uint32_t lo = (uint32_t)d;
    if (lo > 0x80000000u || (lo == 0x80000000u && (hi & 1))) hi++;
    return ((uint64_t)(e - 1) << 52) + (hi - (1ull << 52));
}

int main(void)
{
    static const uint64_t named[5][3] = {                       /* a, b, and a - b correctly rounded */
        {0x3fe0000000000000, 0x3dd0c47e4f1fc318, 0x3fdfffffffef3b82},
        {0x4090000000000000, 0x3e801b2b29a4692b, 0x408fffffffefe4d5},
        {0x40f0000000000000, 0x3ee132576b20e04a, 0x40efffffffeecda9},
        {0x41f0000000000000, 0x3fe3333333333333, 0x41efffffffeccccd},
        {0x43e0000000000000, 0x41d425067f800000, 0x43dfffffffebdafa},
    };
    static const char *const text[5] = {"0.5 - 6.1e-11", "1024.0 - 1.2e-7", "65536.0 - 8.2e-6", "4294967296.0 - 0.6",
                                        "2^63 - 1351883262"};
    for (int i = 0; i < 5; i++) {
        volatile double a = dbl(named[i][0]), b = dbl(named[i][1]);
        uint64_t got = bits(a - b);
        printf("%s = %08lx%08lx, right %08lx%08lx%s\n", text[i], H(got), L(got), H(named[i][2]), L(named[i][2]),
               got == named[i][2] ? "" : "  WRONG");
    }
    uint64_t seed = 1;
    int below = 0, above = 0;
    for (int i = 0; i < 2000; i++) {
        seed = seed * 6364136223846793005ull + 1442695040888963407ull;
        unsigned e = 100 + (unsigned)(seed >> 33) % 1900;
        seed = seed * 6364136223846793005ull + 1442695040888963407ull;
        uint64_t m = (1ull << 52) | (seed >> 12);
        uint64_t neg = (i & 1) ? 1ull << 63 : 0;                /* odd i: -2^e + y */
        volatile double a = dbl(neg | (uint64_t)e << 52);
        volatile double b = dbl((neg ^ 1ull << 63) | (uint64_t)(e - 33) << 52 | (m & ((1ull << 52) - 1)));
        uint64_t got = bits(i & 2 ? b + a : a + b), right = neg | want(e, m);
        if (got != right) {
            if (dbl(got) < dbl(right)) below++; else above++;
            if (below + above <= 2)
                printf("%08lx%08lx + %08lx%08lx = %08lx%08lx, right %08lx%08lx\n", H(bits(a)), L(bits(a)), H(bits(b)),
                       L(bits(b)), H(got), L(got), H(right), L(right));
        }
    }
    printf("2000 sums of a power of two and a number of the other sign 33 exponents below it: %d wrong (%d below the "
           "right value, %d above)\n", below + above, below, above);
    return below + above != 0;
}
