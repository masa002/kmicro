/* Copyright 2026 the kmicro authors (NOTICE).
 * SPDX-License-Identifier: Apache-2.0 */
/* Double sums, differences and conversions to Double of many kinds of operands, each kind summed up in a hash of the
 * results. On a core without a double-precision FPU they are the runtime's functions (runtime/dadd.c); on one with
 * it they are the FPU's instructions, which give the same hashes, as a PC does (cc sweep.c && ./a.out): the expected
 * output is the correctly rounded results of IEEE 754. A NaN counts as one value, whatever its bits, as an FPU gives
 * other NaN bits than the runtime. The operands come from a fixed sequence of random numbers, so that the compiler
 * cannot work the results out. */
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define H(u) ((unsigned long)((u) >> 32))
#define L(u) ((unsigned long)((u) & 0xffffffffu))
#define SIGN (1ull << 63)
#define EXP (0x7ffull << 52)
#define FRAC ((1ull << 52) - 1)

static uint64_t bits(double d) { uint64_t u; memcpy(&u, &d, 8); return u; }
static double dbl(uint64_t u) { double d; memcpy(&d, &u, 8); return d; }
static float flt(uint32_t u) { float f; memcpy(&f, &u, 4); return f; }

static uint64_t s_seed = 1;
static uint64_t rnd(void)
{
    s_seed = s_seed * 6364136223846793005ull + 1442695040888963407ull;
    uint64_t hi = s_seed >> 32;
    s_seed = s_seed * 6364136223846793005ull + 1442695040888963407ull;
    return hi << 32 | s_seed >> 32;
}

static uint64_t s_hash;
static unsigned long s_count;
static void take(double d)
{
    uint64_t u = bits(d);
    if ((u & ~SIGN) > EXP)
        u = 0x7ff8000000000000ull;
    for (int i = 0; i < 8; i++)                         /* FNV-1a */
        s_hash = (s_hash ^ (u >> 8 * i & 0xff)) * 0x100000001b3ull;
    s_count++;
}

/* a + b, b + a, a - b and b - a */
static void four(uint64_t a, uint64_t b)
{
    volatile double x = dbl(a), y = dbl(b);
    take(x + y);
    take(y + x);
    take(x - y);
    take(y - x);
}

static uint64_t make(uint64_t sign, unsigned e, uint64_t frac)
{
    return (sign & 1) << 63 | (uint64_t)e << 52 | (frac & FRAC);
}

/* a significand of one of the kinds that matter: random, zero, all ones, a few low bits, all ones but a few */
static uint64_t frac(unsigned i)
{
    switch (i % 6) {
    case 0: return 0;
    case 1: return FRAC;
    case 2: return rnd() & 0xff;
    case 3: return FRAC - (rnd() & 0xff);
    default: return rnd();
    }
}

static void start(void)
{
    s_hash = 0xcbf29ce484222325ull;
    s_count = 0;
}

static void end(const char *what)
{
    printf("%s: %lu results, hash %08lx%08lx\n", what, s_count, H(s_hash), L(s_hash));
}

int main(void)
{
    start();
    for (int i = 0; i < 20000; i++)
        four(rnd(), rnd());
    end("random bits");

    /* every distance of the exponents from 0 to 70 and a few beyond, both signs (four() gives both orders) */
    start();
    for (unsigned d = 0; d < 80; d++)
        for (unsigned i = 0; i < 400; i++) {
            unsigned dist = d <= 70 ? d : 100u * (d - 70), eb = (unsigned)(rnd() % 2047);
            unsigned ea = eb + dist > 2046 ? 2046 : eb + dist;
            four(make(rnd(), ea, frac(i)), make(rnd(), ea - dist, frac(i / 6)));
        }
    end("exponents 0 to 900 apart");

    /* ties and near ties: the bits of the smaller operand below the last place of the larger are 10..0, 01..1,
     * 10..01, 0 or 1..1 */
    start();
    for (unsigned d = 1; d <= 54; d++)
        for (unsigned i = 0; i < 200; i++) {
            unsigned ea = 60 + (unsigned)(rnd() % 1980), below = d < 53 ? d : 53;
            uint64_t low = (1ull << below) - 1, half = 1ull << (below - 1), m = rnd();
            static const int64_t step[5] = {0, -1, 1, 0, 0};
            uint64_t pat = i % 5 == 3 ? 0 : i % 5 == 4 ? low : half + (uint64_t)step[i % 5];
            four(make(rnd(), ea, frac(i)), make(rnd(), ea - d, (m & ~low) | (pat & low)));
        }
    end("ties and near ties");

    /* the shape that libgcc's ARM routine rounds the wrong way: a power of two, or barely above, and an operand
     * 33 exponents below */
    start();
    for (unsigned i = 0; i < 4000; i++) {
        unsigned ea = 34 + (unsigned)(rnd() % 2012);
        four(make(rnd(), ea, i % 4 ? 0 : rnd() & 0xff), make(rnd(), ea - 33, rnd()));
    }
    end("33 exponents apart");

    /* carries into the next exponent, up to overflow */
    start();
    for (unsigned i = 0; i < 6000; i++) {
        unsigned ea = i % 3 ? 1 + (unsigned)(rnd() % 2046) : 2046 - (unsigned)(rnd() % 2);
        unsigned d = (unsigned)(rnd() % 60), eb = ea > d ? ea - d : 0;
        uint64_t sign = rnd();
        four(make(sign, ea, FRAC - (rnd() >> (12 + rnd() % 52))), make(sign, eb, FRAC - (rnd() >> (12 + rnd() % 52))));
    }
    end("carries and overflow");

    /* cancellation: the other operand is the first one k units away, of the other sign, down to zero and to the
     * subnormals */
    start();
    for (unsigned i = 0; i < 6000; i++) {
        uint64_t a = make(rnd(), (unsigned)(i % 4 ? rnd() % 2047 : rnd() % 60), rnd());
        int64_t k = i % 5 ? (int64_t)(rnd() % 2001) - 1000 : 0;
        uint64_t mag = (a & ~SIGN) + (uint64_t)k;
        if (mag < EXP)
            four(a, (a & SIGN) ^ SIGN ^ mag);
    }
    end("cancellation");

    /* subnormal operands, with other subnormals, the smallest normals and any number */
    start();
    for (unsigned i = 0; i < 6000; i++) {
        uint64_t b = i % 3 == 0 ? make(rnd(), 0, rnd() >> (rnd() % 64))
                   : i % 3 == 1 ? make(rnd(), (unsigned)(rnd() % 3), rnd()) : rnd();
        four(make(rnd(), 0, rnd() >> (rnd() % 64)), b);
    }
    end("subnormal operands");

    /* zeros, infinities and NaNs with each other and with numbers */
    start();
    {
        static const uint64_t v[] = {0, SIGN, EXP, SIGN | EXP, EXP | 1ull << 51, EXP | 1, SIGN | EXP | 0x12345,
                                     1, SIGN | 1, FRAC, 1ull << 52, 0x7fefffffffffffffull, 0xffefffffffffffffull,
                                     0x3ff0000000000000ull, 0xbff0000000000000ull};
        const unsigned n = sizeof v / sizeof v[0];
        for (unsigned i = 0; i < n; i++)
            for (unsigned j = 0; j < n; j++)
                four(v[i], v[j]);
        for (unsigned i = 0; i < 2000; i++)
            four(v[i % n], rnd());
    }
    end("zeros, infinities, NaNs");

    /* conversions to Double: Int, UInt, Long and ULong of every length, with ties; Float of every kind */
    start();
    for (unsigned i = 0; i < 20000; i++) {
        uint64_t u = rnd() >> (i % 64);
        if (i % 4 == 1) {                               /* 54 bits or more, a tie or a near tie below the 53rd */
            static const uint64_t pat[3] = {0x400, 0x3ff, 0x401};
            u = (((rnd() | 1ull << 63) & ~0x7ffull) | pat[i % 3]) >> (i % 11);
        }
        volatile uint64_t vu = u;
        volatile int64_t vs = (int64_t)u;
        volatile uint32_t wu = (uint32_t)u;
        volatile int32_t ws = (int32_t)u;
        volatile float f = flt((uint32_t)(u >> 32) ^ (i % 3 ? 0 : (uint32_t)u >> 9));
        take((double)vu);
        take((double)vs);
        take((double)wu);
        take((double)ws);
        take((double)f);
    }
    end("conversions to Double");
    return 0;
}
