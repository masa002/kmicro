// Copyright 2026 the kmicro authors (NOTICE).
// SPDX-License-Identifier: Apache-2.0
@file:OptIn(kotlin.time.ExperimentalTime::class, kotlinx.cinterop.ExperimentalForeignApi::class)

import kotlin.time.Clock
import kotlinx.cinterop.allocArray
import kotlinx.cinterop.get
import kotlinx.cinterop.memScoped
import kotlinx.cinterop.set
import platform.posix.time
import platform.posix.time_tVar

// time() of platform.posix is the board's wall clock (kmicro_wall_time_ns, through newlib's time()), and it writes
// the 4 bytes of the klib's time_t: glibc's, which the klib is made for, has 32 bits, newlib's 64.
fun main() = memScoped {
    val now = time(null)
    val clock = Clock.System.now().epochSeconds
    println("time(null) is the wall clock: ${clock - now in 0L..1L}")
    val t = allocArray<time_tVar>(2)
    t[1] = 12345
    val r = time(t)
    println("time(t) wrote t: ${t[0] == r}, and nothing after it: ${t[1] == 12345}")
}
