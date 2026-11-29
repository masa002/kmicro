// Copyright 2026 the kmicro authors (NOTICE).
// SPDX-License-Identifier: Apache-2.0
package isr

import kotlin.concurrent.Volatile

// Built with --size. LLVM's minsize calls a function that one block calls three times or more through a register:
// the address is loaded once from the literal pool and each call is a blx. isr_check must follow those calls as it
// follows bl: this handler allocates, and so does the thread code that boxes.

class Sample(val channel: Int, val value: Int)

val log = arrayOfNulls<Sample>(8)
@Volatile var next = 0
@Volatile var ticks = 0

// Keeps a sample: a new object, which an interrupt handler must not create.
fun record(channel: Int, value: Int) {
    log[next and 7] = Sample(channel, value)
    next++
}

// SysTick_Handler, which the vector table calls: three samples on every tick. A C handler that called it would get it
// inlined by the link, and the code of a C function is not built for size.
fun sysTickHandler() {
    record(0, ticks)
    record(1, ticks)
    record(2, ticks)
    ticks++
}

fun ticksSeen(): Int = ticks

val seen = ArrayList<Int>()

// Thread code: every add() boxes its Int, three boxes in one block.
fun keep(a: Int, b: Int, c: Int): Int {
    seen.add(a)
    seen.add(b)
    seen.add(c)
    return seen.size
}

fun keepAll(n: Int): Int {
    var total = 0
    for (i in 0 until n) total += keep(1000 + i, 2000 + i, 3000 + i)
    for (i in 0 until n) total += keep(4000 + i, 5000 + i, 6000 + i)
    return total
}
