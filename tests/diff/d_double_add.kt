// Copyright 2026 the kmicro authors (NOTICE).
// SPDX-License-Identifier: Apache-2.0
// Double sums and differences of a power of two (or barely above) and a number of the other sign whose exponent is
// 33 below it, the operands that libgcc's routine for ARM and Thumb-2 code rounds towards minus infinity; kmicro adds
// with its own (runtime/dadd.c) where the core has no double-precision FPU. Then sums of that shape from a fixed
// sequence of random numbers, both signs and both orders, printed as bits. (All kinds of operands:
// tests/double/sweep.c.)

fun hex(d: Double): String = d.toRawBits().toULong().toString(16)

var seed = 1L
fun next(): Long {
    seed = seed * 6364136223846793005L + 1442695040888963407L
    return seed
}

fun main() {
    // the operands are parsed at run time, so that the compiler cannot work the differences out itself
    val cases = listOf("0.5" to "6.1e-11", "1024.0" to "1.2e-7", "65536.0" to "8.2e-6", "4294967296.0" to "0.6",
                       "9.223372036854776E18" to "1351883262", "1.0" to "1.5e-10", "1.0" to "2.3e-10")
    for ((a, b) in cases) {
        val d = a.toDouble() - b.toDouble()
        val s = -a.toDouble() + b.toDouble()
        println("$a - $b = $d (${hex(d)}), -$a + $b = $s (${hex(s)})")
    }
    val total = Long.MAX_VALUE.toDouble() + "-1351883262".toInt()
    println("Long.MAX_VALUE.toDouble() + (-1351883262) = $total")
    println("4294967296.0 - 0.75 = ${"4294967296.0".toDouble() - "0.75".toDouble()}")

    // x = 2^e (or a few units above), y of the other sign 33 exponents below, z = -y: x + y, y + x, x - z, z - x
    var line = StringBuilder()
    for (i in 0 until 300) {
        val e = 100 + ((next() ushr 33) % 1900).toInt()
        val sign = if (i % 2 == 1) 1L shl 63 else 0L
        val x = Double.fromBits(sign or (e.toLong() shl 52) or (if (i % 5 == 4) (next() ushr 60) else 0L))
        val yBits = (sign xor (1L shl 63)) or ((e - 33).toLong() shl 52) or (next() ushr 12)
        val y = Double.fromBits(yBits)
        val z = Double.fromBits(yBits xor (1L shl 63))
        line.append("${hex(x + y)} ${hex(y + x)} ${hex(x - z)} ${hex(z - x)} ")
        if (i % 3 == 2) {
            println(line.trimEnd())
            line = StringBuilder()
        }
    }
}
