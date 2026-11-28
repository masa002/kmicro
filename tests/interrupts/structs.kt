// Copyright 2026 the kmicro authors (NOTICE).
// SPDX-License-Identifier: Apache-2.0
@file:OptIn(kotlinx.cinterop.ExperimentalForeignApi::class)
package isr

import kotlinx.cinterop.alloc
import kotlinx.cinterop.free
import kotlinx.cinterop.nativeHeap

// The struct types of two .def files, each in the package cinterop gives its file (uart.driver.def, timer.def).
// nativeHeap.alloc uses the companion of the type, which is created on first use: kt_init_all() (kbuild --init-all)
// creates it at boot, and the handler may be the first code to allocate either. Returns the checks that held: 2.
fun structsInHandler(n: Int): Int {
    var ok = 0
    val uart = nativeHeap.alloc<driver.uart.uart_config>()
    uart.baud = 9600 * n
    if (uart.baud == 9600 * n) ok += 1
    nativeHeap.free(uart)
    val timer = nativeHeap.alloc<hw.timer.timer_config>()
    timer.period = n
    if (timer.period == n) ok += 1
    nativeHeap.free(timer)
    return ok
}
