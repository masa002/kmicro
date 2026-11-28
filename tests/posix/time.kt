// Copyright 2026 the kmicro authors (NOTICE).
// SPDX-License-Identifier: Apache-2.0
@file:OptIn(kotlin.time.ExperimentalTime::class, kotlinx.cinterop.ExperimentalForeignApi::class)

import kotlin.time.Clock
import kotlinx.cinterop.alloc
import kotlinx.cinterop.allocArray
import kotlinx.cinterop.get
import kotlinx.cinterop.memScoped
import kotlinx.cinterop.ptr
import kotlinx.cinterop.set
import platform.posix.gettimeofday
import platform.posix.time
import platform.posix.time_tVar
import platform.posix.timeval
import platform.posix.timezone

// time() and gettimeofday() of platform.posix are the board's wall clock (kmicro_wall_time_ns, through newlib's), and
// they write the klib's time_t and timeval: glibc's, which the klib is made for, has a time_t of 32 bits, newlib's 64.
fun main() = memScoped {
    val now = time(null)
    val clock = Clock.System.now().epochSeconds
    println("time(null) is the wall clock: ${clock - now in 0L..1L}")
    val t = allocArray<time_tVar>(2)
    t[1] = 12345
    val r = time(t)
    println("time(t) wrote t: ${t[0] == r}, and nothing after it: ${t[1] == 12345}")

    val tv = allocArray<timeval>(2)
    tv[1].tv_sec = 12345
    tv[1].tv_usec = 678
    val s = time(null)
    val g = gettimeofday(tv, null)
    println("gettimeofday(tv) returned $g: the wall clock ${tv[0].tv_sec - s in 0..1}, " +
        "microseconds ${tv[0].tv_usec in 0..999999}, nothing after it ${tv[1].tv_sec == 12345 && tv[1].tv_usec == 678}")
    // No timeval, and a timezone, which comes back as UTC without daylight saving time.
    val tz = alloc<timezone>()
    tz.tz_minuteswest = -540
    tz.tz_dsttime = 1
    val z = gettimeofday(null, tz.ptr)
    println("gettimeofday(null, tz) returned $z: tz is UTC ${tz.tz_minuteswest == 0 && tz.tz_dsttime == 0}")
}
