# Copyright 2026 the kmicro authors (NOTICE).
# SPDX-License-Identifier: Apache-2.0
"""tools/frames.py: the stack a function takes, read from objdump -d text."""
import contextlib
import io
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools'))
import frames  # noqa: E402

THUMB2 = """
08000100 <small>:
 8000100:	push	{r4, r5, r7, lr}
 8000102:	sub	sp, #24
 8000104:	bl	8000200 <other>

08000200 <big>:
 8000200:	stmdb	sp!, {r4, r5, r6, r7, r8, r9, sl, lr}
 8000204:	vpush	{d8-d9}
 8000208:	movw	r12, #56000
 800020c:	sub.w	sp, sp, r12
 8000210:	bl	8000100 <small>
"""

# ARMv6-M has no instruction that holds a large constant: the size comes from a literal pool, as a negative number
# that is added to sp.
THUMB1 = """
08001b5c <run_main>:
 8001b5c:	push	{r4, r5, r6, r7, lr}
 8001b5e:	ldr	r7, [pc, #744]	@ (8001e48 <run_main+0x2ec>)
 8001b60:	add	sp, r7
 8001b62:	ldr	r0, [pc, #696]	@ (8001e1c <run_main+0x2c0>)
 8001b64:	bl	8005800 <other>
 8001e1c:	.word	0x20000010
 8001e48:	.word	0xffff2504

08002000 <leaf>:
 8002000:	push	{r7, lr}
 8002002:	sub	sp, #8
 8002004:	add	r0, sp, #4
 8002006:	bl	8005800 <other>
"""

# A variable-length array or alloca(): clang for ARMv7-M, clang for ARMv6-M, GCC after a call, and clang's alloca of
# 8 bytes inside a loop. Then what is none: a frame pointer that gives the stack back, a constant in a register, a
# stack that is aligned for a local.
DYNAMIC = """
08000004 <vla_thumb2>:
 8000004:	push	{r4, r6, r7, lr}
 8000006:	add	r7, sp, #8
 8000008:	adds	r1, r0, #7
 800000a:	bic.w	r1, r1, #7
 800000e:	sub.w	r1, sp, r1
 8000012:	mov	sp, r1
 8000014:	sub.w	r4, r7, #8
 8000018:	mov	sp, r4
 800001a:	pop	{r4, r6, r7, pc}

08000020 <vla_thumb1>:
 8000020:	push	{r4, r6, r7, lr}
 8000022:	add	r7, sp, #8
 8000024:	mov	r6, sp
 8000026:	adds	r0, r0, #7
 8000028:	movs	r2, #7
 800002a:	bics	r0, r2
 800002c:	mov	r2, sp
 800002e:	subs	r4, r2, r0
 8000030:	mov	sp, r4
 8000032:	subs	r6, r7, #7
 8000034:	subs	r6, #1
 8000036:	mov	sp, r6
 8000038:	pop	{r4, r6, r7, pc}

08000040 <vla_after_a_call>:
 8000040:	push	{r7, lr}
 8000042:	add	r7, sp, #0
 8000044:	bl	8000200 <get>
 8000048:	adds	r3, r0, #7
 800004a:	bic.w	r3, r3, #7
 800004e:	sub.w	sp, sp, r3
 8000052:	mov	sp, r7
 8000054:	pop	{r7, pc}

08000060 <alloca_in_a_loop>:
 8000060:	push	{r4, r5, r6, r7, lr}
 8000062:	add	r7, sp, #12
 8000064:	mov	r4, sp
 8000066:	subs	r4, #8
 8000068:	mov	sp, r4
 800006a:	bl	8000200 <get>
 800006e:	bne.n	8000064 <alloca_in_a_loop+0x4>
 8000070:	sub.w	r4, r7, #12
 8000074:	mov	sp, r4
 8000076:	pop	{r4, r5, r6, r7, pc}

08000080 <frame_pointer>:
 8000080:	push	{r7, lr}
 8000082:	sub	sp, #24
 8000084:	add	r7, sp, #0
 8000086:	mov	r3, sp
 8000088:	str	r3, [r7, #4]
 800008a:	bl	8000200 <get>
 800008e:	mov	sp, r7
 8000090:	add	sp, #24
 8000092:	pop	{r7, pc}

080000a0 <aligned_local>:
 80000a0:	push	{r4, r6, r7, lr}
 80000a2:	add	r7, sp, #8
 80000a4:	sub	sp, #96
 80000a6:	mov	r4, sp
 80000a8:	bfc	r4, #0, #5
 80000ac:	mov	sp, r4
 80000ae:	sub.w	r4, r7, #8
 80000b2:	mov	sp, r4
 80000b4:	pop	{r4, r6, r7, pc}
"""

# An alloca() of constant size that is not taken in the prologue (in an `if`, in a loop). clang sets sp from a
# register: a size that no subtract instruction holds is loaded as a negative number and added (every size above 255
# for ARMv6-M, one above 65535 for ARMv8-M Baseline).
ADDED = """
08000000 <clang_armv6m>:
 8000000:	push	{r4, r6, r7, lr}
 8000002:	add	r7, sp, #8
 8000004:	mov	r6, sp
 8000006:	cmp	r0, #0
 8000008:	beq.n	8000014 <clang_armv6m+0x14>
 800000a:	ldr	r0, [pc, #24]	@ (8000024 <clang_armv6m+0x24>)
 800000c:	mov	r2, sp
 800000e:	adds	r0, r2, r0
 8000010:	mov	sp, r0
 8000014:	bl	8000200 <use>
 8000018:	subs	r6, r7, #7
 800001a:	subs	r6, #1
 800001c:	mov	sp, r6
 800001e:	pop	{r4, r6, r7, pc}
 8000024:	.word	0xffffe000

08000030 <clang_armv6m_in_a_loop>:
 8000030:	push	{r1, r2, r3, r4, r5, r6, r7, lr}
 8000032:	add	r7, sp, #24
 8000034:	mov	r6, sp
 8000036:	mov	r4, sp
 8000038:	ldr	r0, [pc, #32]	@ (800005c <clang_armv6m_in_a_loop+0x2c>)
 800003a:	adds	r0, r4, r0
 800003c:	mov	sp, r0
 800003e:	bl	8000200 <use>
 8000042:	b.n	8000036 <clang_armv6m_in_a_loop+0x6>
 800005c:	.word	0xfffffda8

08000060 <clang_added_to_sp>:
 8000060:	push	{r4, r6, r7, lr}
 8000062:	add	r7, sp, #8
 8000064:	cbz	r0, 800006c <clang_added_to_sp+0xc>
 8000066:	ldr	r0, [pc, #16]	@ (8000078 <clang_added_to_sp+0x18>)
 8000068:	add	r0, sp
 800006a:	mov	sp, r0
 800006c:	bl	8000200 <use>
 8000070:	sub.w	r4, r7, #8
 8000074:	mov	sp, r4
 8000076:	pop	{r4, r6, r7, pc}
 8000078:	.word	0xfffe7958

08000080 <clang_for_size>:
 8000080:	push	{r4, r6, r7, lr}
 8000082:	add	r7, sp, #8
 8000084:	cbz	r0, 800008e <clang_for_size+0xe>
 8000086:	sub.w	r0, sp, #8192	@ 0x2000
 800008a:	mov	sp, r0
 800008e:	bl	8000200 <use>
 8000092:	sub.w	r4, r7, #8
 8000096:	mov	sp, r4
 8000098:	pop	{r4, r6, r7, pc}

080000a0 <an_address_in_the_frame>:
 80000a0:	push	{r4, r6, r7, lr}
 80000a2:	add	r7, sp, #8
 80000a4:	sub	sp, #64
 80000a6:	mov	r4, sp
 80000a8:	adds	r0, r4, r1
 80000aa:	add	r2, sp, #4
 80000ac:	bl	8000200 <use>
 80000b0:	sub.w	r4, r7, #8
 80000b4:	mov	sp, r4
 80000b6:	pop	{r4, r6, r7, pc}
"""

# GCC takes it from sp where the call stands, here after the first call: with an immediate, with a negative number
# from the literal pool on ARMv6-M, and at -O0 through a second register. The bytes are added to the frame. A frame
# from the literal pool that is given back the same way is counted once.
LATE = """
08000100 <gcc_thumb2>:
 8000100:	push	{r7, lr}
 8000102:	add	r7, sp, #0
 8000104:	bl	8000200 <get>
 8000108:	cbz	r0, 8000110 <gcc_thumb2+0x10>
 800010a:	sub.w	sp, sp, #8192	@ 0x2000
 800010e:	mov	r0, sp
 8000110:	bl	8000200 <use>
 8000114:	mov	sp, r7
 8000116:	pop	{r7, pc}

08000120 <gcc_armv6m>:
 8000120:	push	{r7, lr}
 8000122:	add	r7, sp, #0
 8000124:	bl	8000200 <get>
 8000128:	cmp	r1, #0
 800012a:	beq.n	8000132 <gcc_armv6m+0x12>
 800012c:	ldr	r3, [pc, #12]	@ (800013c <gcc_armv6m+0x1c>)
 800012e:	add	sp, r3
 8000130:	mov	r0, sp
 8000132:	bl	8000200 <use>
 8000136:	mov	sp, r7
 8000138:	pop	{r7, pc}
 800013c:	.word	0xffffe000

08000140 <gcc_armv6m_O0>:
 8000140:	push	{r7, lr}
 8000142:	sub	sp, #16
 8000144:	add	r7, sp, #0
 8000146:	bl	8000200 <get>
 800014a:	ldr	r3, [pc, #36]	@ (8000170 <gcc_armv6m_O0+0x30>)
 800014c:	mov	ip, r3
 800014e:	add	sp, ip
 8000150:	bl	8000200 <use>
 8000154:	mov	sp, r7
 8000156:	add	sp, #16
 8000158:	pop	{r7, pc}
 8000170:	.word	0xffffe000

08000180 <given_back_from_the_pool>:
 8000180:	push	{r4, r5, r6, lr}
 8000182:	ldr	r6, [pc, #20]	@ (8000198 <given_back_from_the_pool+0x18>)
 8000184:	add	sp, r6
 8000186:	bl	8000200 <use>
 800018a:	ldr	r6, [pc, #16]	@ (800019c <given_back_from_the_pool+0x1c>)
 800018c:	add	sp, r6
 800018e:	pop	{r4, r5, r6, pc}
 8000198:	.word	0xffffe890
 800019c:	.word	0x00001770
"""

# ARM code (clang for an ARM1176JZF-S and for an ARM7TDMI). An instruction holds a constant of eight bits, shifted by
# an even number of places, so a large frame is taken in two steps; a variable-length array; a register of the FPU.
ARM = """
00100000 <arm_small>:
  100000:	push	{r4, lr}
  100004:	sub	sp, sp, #16
  100008:	mov	r4, r0
  10000c:	mov	r0, sp
  100010:	bl	100200 <use>
  100014:	ldr	r0, [sp]
  100018:	add	sp, sp, #16
  10001c:	pop	{r4, pc}

00100024 <arm_big>:
  100024:	push	{r4, r5, fp, lr}
  100028:	sub	sp, sp, #6848	@ 0x1ac0
  10002c:	sub	sp, sp, #49152	@ 0xc000
  100030:	mov	r5, sp
  100034:	mov	r0, r5
  100038:	bl	100200 <use>
  10003c:	add	sp, sp, #6848	@ 0x1ac0
  100040:	add	sp, sp, #49152	@ 0xc000
  100044:	pop	{r4, r5, fp, lr}
  100048:	bx	lr

0010007c <arm_vla>:
  10007c:	push	{r4, r5, r6, r7, fp, lr}
  100080:	add	fp, sp, #16
  100084:	mov	r1, #7
  100088:	add	r0, r1, r0, lsl #2
  10008c:	bic	r4, r0, #7
  100090:	mov	r5, sp
  100094:	sub	r0, r5, r4
  100098:	mov	sp, r0
  10009c:	bl	100200 <use>
  1000a0:	ldr	r0, [r5, -r4]
  1000a4:	sub	sp, fp, #16
  1000a8:	pop	{r4, r5, r6, r7, fp, pc}

001000ac <arm_alloca>:
  1000ac:	push	{r4, r5, fp, lr}
  1000b0:	sub	sp, sp, #8192	@ 0x2000
  1000b4:	mov	r5, sp
  1000b8:	mov	r0, r5
  1000bc:	bl	100200 <use>
  1000c0:	add	sp, sp, #8192	@ 0x2000
  1000c4:	pop	{r4, r5, fp, pc}

001000d0 <arm_fp>:
  1000d0:	push	{fp, lr}
  1000d4:	vpush	{d8}
  1000d8:	sub	sp, sp, #16
  1000dc:	mov	r0, sp
  1000e0:	vstr	d0, [sp]
  1000e4:	bl	100200 <use>
  1000e8:	add	sp, sp, #16
  1000ec:	vpop	{d8}
  1000f0:	pop	{fp, pc}
"""

# GCC takes an alloca() of constant size where the call stands, so inside a loop every pass takes it again, and the
# frame pointer gives the bytes back where the function ends (GCC 15.2.1, -O2 unless named): a `for` loop, the same
# at -Os (the way out lies between the loop's test and its body, which ends with a branch back), on ARMv6-M with the
# size from the literal pool (5000 bytes), in ARM code (cortex-a7, -marm), a call of the function itself that GCC
# makes a branch back, and a loop without a call on the Cortex-M55, which GCC closes with the low-overhead branch of
# ARMv8.1-M (`le lr, <start>`). Last the same loop written in assembly, entered with `wls lr, r0, <end>`.
LOOPS = """
08000300 <for_loop>:
 8000300:	stmdb	sp!, {r4, r5, r6, r7, r8, lr}
 8000304:	subs.w	r8, r0, #0
 8000308:	add	r7, sp, #0
 800030a:	ble.n	800032e <for_loop+0x2e>
 800030c:	movs	r4, #0
 800030e:	mov	r6, r4
 8000310:	sub	sp, #8
 8000312:	movs	r1, #8
 8000314:	mov	r0, sp
 8000316:	bl	8000200 <use>
 800031a:	adds	r4, #1
 800031c:	ldrb.w	r3, [sp]
 8000320:	cmp	r8, r4
 8000322:	add	r6, r3
 8000324:	bne.n	8000310 <for_loop+0x10>
 8000326:	mov	r0, r6
 8000328:	mov	sp, r7
 800032a:	ldmia.w	sp!, {r4, r5, r6, r7, r8, pc}
 800032e:	movs	r6, #0
 8000330:	mov	r0, r6
 8000332:	mov	sp, r7
 8000334:	ldmia.w	sp!, {r4, r5, r6, r7, r8, pc}

08000340 <for_loop_Os>:
 8000340:	stmdb	sp!, {r4, r5, r6, r7, r8, lr}
 8000344:	movs	r4, #0
 8000346:	add	r7, sp, #0
 8000348:	mov	r8, r0
 800034a:	mov	r5, r4
 800034c:	cmp	r4, r8
 800034e:	blt.n	8000358 <for_loop_Os+0x18>
 8000350:	mov	r0, r5
 8000352:	mov	sp, r7
 8000354:	ldmia.w	sp!, {r4, r5, r6, r7, r8, pc}
 8000358:	sub	sp, #8
 800035a:	movs	r1, #8
 800035c:	mov	r0, sp
 800035e:	bl	8000200 <use>
 8000362:	ldrb.w	r3, [sp]
 8000366:	adds	r4, #1
 8000368:	add	r5, r3
 800036a:	b.n	800034c <for_loop_Os+0xc>

08000380 <armv6m_big_step>:
 8000380:	push	{r4, r5, r6, r7, lr}
 8000382:	mov	lr, r8
 8000384:	push	{lr}
 8000386:	mov	r8, r0
 8000388:	add	r7, sp, #0
 800038a:	cmp	r0, #0
 800038c:	ble.n	80003b4 <armv6m_big_step+0x34>
 800038e:	movs	r4, #0
 8000390:	movs	r6, #0
 8000392:	ldr	r3, [pc, #36]	@ (80003b8 <armv6m_big_step+0x38>)
 8000394:	movs	r1, r4
 8000396:	add	sp, r3
 8000398:	mov	r5, sp
 800039a:	mov	r0, sp
 800039c:	bl	8000200 <use>
 80003a0:	ldrb	r3, [r5, #0]
 80003a2:	adds	r4, #1
 80003a4:	adds	r6, r6, r3
 80003a6:	cmp	r8, r4
 80003a8:	bne.n	8000392 <armv6m_big_step+0x12>
 80003aa:	mov	sp, r7
 80003ac:	movs	r0, r6
 80003ae:	pop	{r7}
 80003b0:	mov	r8, r7
 80003b2:	pop	{r4, r5, r6, r7, pc}
 80003b4:	movs	r6, #0
 80003b6:	b.n	80003aa <armv6m_big_step+0x2a>
 80003b8:	.word	0xffffec78

080003c0 <tail_recursion>:
 80003c0:	push	{r3, r4, r5, r6, r7, lr}
 80003c2:	subs	r4, r0, #0
 80003c4:	add	r7, sp, #0
 80003c6:	mov	r6, r1
 80003c8:	ble.n	80003de <tail_recursion+0x1e>
 80003ca:	sub	sp, #8
 80003cc:	mov	r1, r4
 80003ce:	mov	r0, sp
 80003d0:	bl	8000200 <use>
 80003d4:	ldrb.w	r3, [sp]
 80003d8:	subs	r4, #1
 80003da:	add	r6, r3
 80003dc:	bne.n	80003ca <tail_recursion+0xa>
 80003de:	mov	r0, r6
 80003e0:	mov	sp, r7
 80003e2:	pop	{r3, r4, r5, r6, r7, pc}

00100100 <arm_for_loop>:
  100100:	push	{r4, r5, r6, r7, fp, lr}
  100104:	subs	r7, r0, #0
  100108:	add	fp, sp, #20
  10010c:	ble	100148 <arm_for_loop+0x48>
  100110:	mov	r4, #0
  100114:	mov	r6, r4
  100118:	sub	sp, sp, #8
  10011c:	mov	r1, #8
  100120:	mov	r0, sp
  100124:	add	r4, r4, #1
  100128:	bl	100200 <use>
  10012c:	ldrb	r3, [sp]
  100130:	cmp	r7, r4
  100134:	add	r6, r6, r3
  100138:	bne	100118 <arm_for_loop+0x18>
  10013c:	mov	r0, r6
  100140:	sub	sp, fp, #20
  100144:	pop	{r4, r5, r6, r7, fp, pc}
  100148:	mov	r6, #0
  10014c:	mov	r0, r6
  100150:	sub	sp, fp, #20
  100154:	pop	{r4, r5, r6, r7, fp, pc}

08000580 <counted_loop_m55>:
 8000580:	cmp	r0, #0
 8000582:	ble.n	80005a6 <counted_loop_m55+0x26>
 8000584:	movs	r2, #0
 8000586:	push	{r7, lr}
 8000588:	dls	lr, r0
 800058c:	mov	r0, r2
 800058e:	add	r7, sp, #0
 8000590:	sub	sp, #8
 8000592:	strb.w	r2, [sp]
 8000596:	ldrb.w	r3, [sp]
 800059a:	adds	r2, #1
 800059c:	add	r0, r3
 800059e:	le	lr, 8000590 <counted_loop_m55+0x10>
 80005a2:	mov	sp, r7
 80005a4:	pop	{r7, pc}
 80005a6:	movs	r0, #0
 80005a8:	bx	lr
 80005aa:	nop

080005c0 <wls_loop>:
 80005c0:	push	{r7, lr}
 80005c2:	mov	r7, sp
 80005c4:	movs	r2, #0
 80005c6:	movs	r3, #0
 80005c8:	wls	lr, r0, 80005de <wls_loop+0x1e>
 80005cc:	sub	sp, #8
 80005ce:	strb.w	r2, [sp]
 80005d2:	ldrb.w	r1, [sp]
 80005d6:	adds	r2, #1
 80005d8:	add	r3, r1
 80005da:	le	lr, 80005cc <wls_loop+0xc>
 80005de:	mov	r0, r3
 80005e0:	mov	sp, r7
 80005e2:	pop	{r7, pc}
"""

# Loops that take nothing on every pass: GCC's alloca before the loop; clang's argument area of a call with six
# arguments, taken and given back on every pass (a function with a variable-length array has no room for it in its
# frame); GCC's variable-length array that every pass gives back from a copy of sp (`mov sp, r6`).
CALM = """
08000400 <once_then_loop>:
 8000400:	stmdb	sp!, {r4, r5, r6, r7, r8, lr}
 8000404:	subs.w	r8, r0, #0
 8000408:	add	r7, sp, #0
 800040a:	sub	sp, #64	@ 0x40
 800040c:	ble.n	8000432 <once_then_loop+0x32>
 800040e:	movs	r4, #0
 8000410:	mov	r5, sp
 8000412:	mov	r6, r4
 8000414:	mov	r1, r4
 8000416:	mov	r0, r5
 8000418:	bl	8000200 <use>
 800041c:	and.w	r3, r4, #63	@ 0x3f
 8000420:	adds	r4, #1
 8000422:	ldrb	r3, [r5, r3]
 8000424:	cmp	r8, r4
 8000426:	add	r6, r3
 8000428:	bne.n	8000414 <once_then_loop+0x14>
 800042a:	mov	r0, r6
 800042c:	mov	sp, r7
 800042e:	ldmia.w	sp!, {r4, r5, r6, r7, r8, pc}
 8000432:	movs	r6, #0
 8000434:	mov	r0, r6
 8000436:	mov	sp, r7
 8000438:	ldmia.w	sp!, {r4, r5, r6, r7, r8, pc}

08000440 <vla_args_in_loop>:
 8000440:	stmdb	sp!, {r4, r5, r6, r7, r8, r9, sl, fp, lr}
 8000444:	add	r7, sp, #12
 8000446:	sub	sp, #4
 8000448:	mov	r9, r0
 800044a:	adds	r0, r1, #7
 800044c:	bic.w	r0, r0, #7
 8000450:	sub.w	fp, sp, r0
 8000454:	mov	sp, fp
 8000456:	cmp.w	r9, #1
 800045a:	blt.n	8000492 <vla_args_in_loop+0x52>
 800045c:	mov	r8, r1
 800045e:	movs	r5, #0
 8000460:	mov.w	sl, #5
 8000464:	movs	r4, #0
 8000466:	nop
 8000468:	mov	r0, fp
 800046a:	mov	r1, r5
 800046c:	bl	8000200 <use>
 8000470:	ldrb.w	r6, [fp]
 8000474:	sub	sp, #8
 8000476:	mov	r0, r5
 8000478:	mov	r1, r9
 800047a:	mov	r2, r8
 800047c:	mov	r3, r4
 800047e:	strd	sl, r6, [sp]
 8000482:	bl	8000200 <pick>
 8000486:	add	sp, #8
 8000488:	adds	r5, #1
 800048a:	cmp	r9, r5
 800048c:	add	r4, r0
 800048e:	bne.n	8000468 <vla_args_in_loop+0x28>
 8000490:	b.n	8000494 <vla_args_in_loop+0x54>
 8000492:	movs	r4, #0
 8000494:	mov	r0, r4
 8000496:	sub.w	r4, r7, #12
 800049a:	mov	sp, r4
 800049c:	ldmia.w	sp!, {r4, r5, r6, r7, r8, r9, sl, fp, pc}

080004c0 <scoped_vla>:
 80004c0:	stmdb	sp!, {r3, r4, r5, r6, r7, r8, r9, lr}
 80004c4:	subs.w	r9, r0, #0
 80004c8:	add	r7, sp, #0
 80004ca:	ble.n	80004fc <scoped_vla+0x3c>
 80004cc:	movs	r4, #0
 80004ce:	add.w	r8, r1, #7
 80004d2:	mov	r5, r4
 80004d4:	bic.w	r8, r8, #7
 80004d8:	mov	r6, sp
 80004da:	sub.w	sp, sp, r8
 80004de:	mov	r1, r4
 80004e0:	mov	r0, sp
 80004e2:	bl	8000200 <use>
 80004e6:	adds	r4, #1
 80004e8:	ldrb.w	r3, [sp]
 80004ec:	cmp	r9, r4
 80004ee:	add	r5, r3
 80004f0:	mov	sp, r6
 80004f2:	bne.n	80004d8 <scoped_vla+0x18>
 80004f4:	mov	r0, r5
 80004f6:	mov	sp, r7
 80004f8:	ldmia.w	sp!, {r3, r4, r5, r6, r7, r8, r9, pc}
 80004fc:	movs	r5, #0
 80004fe:	mov	r0, r5
 8000500:	mov	sp, r7
 8000502:	ldmia.w	sp!, {r3, r4, r5, r6, r7, r8, r9, pc}
 8000506:	nop
"""

# sp moved under a condition (assembled ARM code; newlib's scanf for ARMv5TE does it with `subeq sp, sp, #8`): the
# ways are not followed, and a function that sets sp from a register somewhere is reported. One that never sets
# it, as the Kotlin functions whose early return gives the frame back in an IT block (`addle sp, #60`), is not
# looked at.
CONDITIONAL = """
00100300 <conditional_alloca>:
  100300:	push	{fp, lr}
  100304:	mov	fp, sp
  100308:	cmp	r0, #0
  10030c:	subeq	sp, sp, #8
  100310:	mov	r0, sp
  100314:	bl	100200 <use>
  100318:	mov	sp, fp
  10031c:	pop	{fp, pc}
"""

# clang keeps a large argument area out of the frame: it takes it before each call and gives it back after it. The
# three calls of #336 that pass a struct of 2200 bytes (ARMv7E-M); two calls with one of 600 bytes on ARMv6-M, taken
# in two steps of 508 and 76; and 1008 bytes of locals, which an early return gives back, followed by a block that
# takes 2184 bytes for an argument (ARMv6-M: -2184 from the literal pool).
ARGS = """
08000600 <three_calls>:
 8000600:	push	{r4, r5, r7, lr}
 8000602:	subw	sp, sp, #2184	@ 0x888
 8000606:	movw	r3, #180	@ 0xb4
 800060a:	movt	r3, #2050	@ 0x802
 800060e:	mov	r0, sp
 8000610:	add.w	r1, r3, #16
 8000614:	movw	r2, #2184	@ 0x888
 8000618:	ldr.w	r4, [r1], #4
 800061c:	subs	r2, #4
 800061e:	str.w	r4, [r0], #4
 8000622:	bne.n	8000618 <three_calls+0x18>
 8000624:	ldmia	r3, {r0, r1, r2, r3}
 8000626:	bl	8000200 <apply>
 800062a:	addw	sp, sp, #2184	@ 0x888
 800062e:	mov	r4, r0
 8000630:	subw	sp, sp, #2184	@ 0x888
 8000634:	movw	r3, #2380	@ 0x94c
 8000638:	movt	r3, #2050	@ 0x802
 800063c:	mov	r0, sp
 800063e:	add.w	r1, r3, #16
 8000642:	movw	r2, #2184	@ 0x888
 8000646:	ldr.w	r5, [r1], #4
 800064a:	subs	r2, #4
 800064c:	str.w	r5, [r0], #4
 8000650:	bne.n	8000646 <three_calls+0x46>
 8000652:	ldmia	r3, {r0, r1, r2, r3}
 8000654:	bl	8000200 <apply>
 8000658:	addw	sp, sp, #2184	@ 0x888
 800065c:	add	r4, r0
 800065e:	subw	sp, sp, #2184	@ 0x888
 8000662:	movw	r3, #4580	@ 0x11e4
 8000666:	movt	r3, #2050	@ 0x802
 800066a:	mov	r0, sp
 800066c:	add.w	r1, r3, #16
 8000670:	movw	r2, #2184	@ 0x888
 8000674:	ldr.w	r5, [r1], #4
 8000678:	subs	r2, #4
 800067a:	str.w	r5, [r0], #4
 800067e:	bne.n	8000674 <three_calls+0x74>
 8000680:	ldmia	r3, {r0, r1, r2, r3}
 8000682:	bl	8000200 <apply>
 8000686:	addw	sp, sp, #2184	@ 0x888
 800068a:	add	r0, r4
 800068c:	pop	{r4, r5, r7, pc}
 800068e:	bmi.n	800063a <three_calls+0x3a>

08000700 <two_takes>:
 8000700:	push	{r4, r5, r6, lr}
 8000702:	mov	r6, sp
 8000704:	sub	sp, #508	@ 0x1fc
 8000706:	sub	sp, #76	@ 0x4c
 8000708:	ldr	r5, [pc, #84]	@ (8000760 <two_takes+0x60>)
 800070a:	mov	r0, r5
 800070c:	adds	r0, #16
 800070e:	mov	r1, sp
 8000710:	ldr	r2, [pc, #80]	@ (8000764 <two_takes+0x64>)
 8000712:	ldr	r3, [r0, #0]
 8000714:	adds	r0, #4
 8000716:	str	r3, [r1, #0]
 8000718:	adds	r1, #4
 800071a:	subs	r2, #4
 800071c:	bne.n	8000712 <two_takes+0x12>
 800071e:	ldmia	r5!, {r0, r1, r2, r3}
 8000720:	subs	r5, #16
 8000722:	bl	8000200 <take>
 8000726:	add	sp, #508	@ 0x1fc
 8000728:	add	sp, #76	@ 0x4c
 800072a:	mov	r4, r0
 800072c:	movs	r0, #77	@ 0x4d
 800072e:	lsls	r0, r0, #3
 8000730:	adds	r0, r5, r0
 8000732:	sub	sp, #508	@ 0x1fc
 8000734:	sub	sp, #76	@ 0x4c
 8000736:	mov	r1, sp
 8000738:	ldr	r2, [pc, #40]	@ (8000764 <two_takes+0x64>)
 800073a:	ldr	r3, [r0, #0]
 800073c:	adds	r0, #4
 800073e:	str	r3, [r1, #0]
 8000740:	adds	r1, #4
 8000742:	subs	r2, #4
 8000744:	bne.n	800073a <two_takes+0x3a>
 8000746:	movs	r0, #75	@ 0x4b
 8000748:	lsls	r1, r0, #3
 800074a:	ldr	r0, [r5, r1]
 800074c:	adds	r3, r5, r1
 800074e:	adds	r3, r3, #4
 8000750:	ldmia	r3, {r1, r2, r3}
 8000752:	bl	8000200 <take>
 8000756:	add	sp, #508	@ 0x1fc
 8000758:	add	sp, #76	@ 0x4c
 800075a:	adds	r0, r0, r4
 800075c:	pop	{r4, r5, r6, pc}
 800075e:	nop			@ (mov r8, r8)
 8000760:	.word	0x08021a64
 8000764:	.word	0x00000248

08000800 <early_return>:
 8000800:	push	{r4, r5, r6, lr}
 8000802:	sub	sp, #508	@ 0x1fc
 8000804:	sub	sp, #500	@ 0x1f4
 8000806:	mov	r6, sp
 8000808:	mov	r4, r0
 800080a:	adds	r5, r6, #7
 800080c:	adds	r5, #1
 800080e:	mov	r0, r5
 8000810:	bl	8000200 <use_big>
 8000814:	ldr	r0, [pc, #60]	@ (8000854 <early_return+0x54>)
 8000816:	ands	r0, r4
 8000818:	ldrb	r0, [r5, r0]
 800081a:	cmp	r0, #0
 800081c:	bne.n	8000826 <early_return+0x26>
 800081e:	movs	r0, #1
 8000820:	add	sp, #508	@ 0x1fc
 8000822:	add	sp, #500	@ 0x1f4
 8000824:	pop	{r4, r5, r6, pc}
 8000826:	ldr	r0, [pc, #56]	@ (8000860 <early_return+0x60>)
 8000828:	add	sp, r0
 800082a:	ldr	r3, [pc, #44]	@ (8000858 <early_return+0x58>)
 800082c:	mov	r0, r3
 800082e:	adds	r0, #16
 8000830:	mov	r1, sp
 8000832:	ldr	r2, [pc, #40]	@ (800085c <early_return+0x5c>)
 8000834:	ldr	r4, [r0, #0]
 8000836:	adds	r0, #4
 8000838:	str	r4, [r1, #0]
 800083a:	adds	r1, #4
 800083c:	subs	r2, #4
 800083e:	bne.n	8000834 <early_return+0x34>
 8000840:	ldmia	r3, {r0, r1, r2, r3}
 8000842:	bl	8000200 <apply>
 8000846:	ldr	r1, [pc, #20]	@ (800085c <early_return+0x5c>)
 8000848:	add	sp, r1
 800084a:	adds	r1, r6, #7
 800084c:	adds	r1, #1
 800084e:	ldrb	r1, [r1, #3]
 8000850:	adds	r0, r0, r1
 8000852:	b.n	8000820 <early_return+0x20>
 8000854:	.word	0x000003ff
 8000858:	.word	0x08020098
 800085c:	.word	0x00000888
 8000860:	.word	0xfffff778
"""

# Registers pushed after the prologue, and stores that move sp, in libgcc: ARMv6-M's __aeabi_ldivmod pushes 12 bytes
# on its way to the division-by-zero handler and 16 on the other way, the second push after 23 instructions;
# ARMv7E-M's __aeabi_dcmpeq keeps lr with `str.w lr, [sp, #-8]!`.
PUSHES = """
08000900 <__aeabi_ldivmod>:
 8000900:	cmp	r3, #0
 8000902:	bne.n	8000930 <__aeabi_ldivmod+0x30>
 8000904:	cmp	r2, #0
 8000906:	bne.n	8000930 <__aeabi_ldivmod+0x30>
 8000908:	cmp	r1, #0
 800090a:	blt.n	800091a <__aeabi_ldivmod+0x1a>
 800090c:	bgt.n	8000912 <__aeabi_ldivmod+0x12>
 800090e:	cmp	r0, #0
 8000910:	beq.n	8000920 <__aeabi_ldivmod+0x20>
 8000912:	movs	r0, #0
 8000914:	mvns	r0, r0
 8000916:	lsrs	r1, r0, #1
 8000918:	b.n	8000920 <__aeabi_ldivmod+0x20>
 800091a:	movs	r1, #128	@ 0x80
 800091c:	lsls	r1, r1, #24
 800091e:	movs	r0, #0
 8000920:	push	{r0, r1, r2}
 8000922:	ldr	r0, [pc, #8]	@ (800092c <__aeabi_ldivmod+0x2c>)
 8000924:	add	r1, pc, #4	@ (adr r1, 800092c <__aeabi_ldivmod+0x2c>)
 8000926:	adds	r0, r0, r1
 8000928:	str	r0, [sp, #8]
 800092a:	pop	{r0, r1, pc}
 800092c:	.word	0xffffc5b9
 8000930:	push	{r0, r1}
 8000932:	mov	r0, sp
 8000934:	push	{r0, lr}
 8000936:	ldr	r0, [sp, #8]
 8000938:	bl	8000200 <__gnu_ldivmod_helper>
 800093c:	ldr	r3, [sp, #4]
 800093e:	mov	lr, r3
 8000940:	add	sp, #8
 8000942:	pop	{r2, r3}
 8000944:	bx	lr
 8000946:	nop			@ (mov r8, r8)

08000980 <__aeabi_dcmpeq>:
 8000980:	str.w	lr, [sp, #-8]!
 8000984:	bl	8000200 <__aeabi_cdcmpeq>
 8000988:	ite	eq
 800098a:	moveq	r0, #1
 800098c:	movne	r0, #0
 800098e:	ldr.w	pc, [sp], #8
 8000992:	nop
"""

# Thumb-1 code branches beyond the reach of b with bl <f+0x..> (LLVM's tBfar, and GCC): here the bl closes the loop
FAR = """
08000700 <armv6m_far_loop>:
 8000700:	push	{r4, r5, r7, lr}
 8000702:	add	r7, sp, #0
 8000704:	movs	r4, r0
 8000706:	ldr	r3, [pc, #20]	@ (800071c <armv6m_far_loop+0x1c>)
 8000708:	add	sp, r3
 800070a:	mov	r0, sp
 800070c:	bl	8000200 <use>
 8000710:	subs	r4, #1
 8000712:	beq.n	8000718 <armv6m_far_loop+0x18>
 8000714:	bl	8000706 <armv6m_far_loop+0x6>
 8000718:	mov	sp, r7
 800071a:	pop	{r4, r5, r7, pc}
 800071c:	.word	0xfffff000
"""

# `ld.lld --strip-all`, `arm-none-eabi-strip`: one label per section
STRIPPED = """
Disassembly of section .text:

08000000 <.text>:
 8000000:	push	{r4, lr}
 8000002:	sub	sp, #600
"""


class Frames(unittest.TestCase):
    def test_thumb2_prologues(self):
        f = frames.frames(THUMB2)
        self.assertEqual(f['small'], 16 + 24)
        self.assertEqual(f['big'], 32 + 16 + 56000)

    def test_thumb1_size_from_a_literal_pool(self):
        f = frames.frames(THUMB1)
        self.assertEqual(f['run_main'], 20 + (0x100000000 - 0xffff2504))
        self.assertEqual(f['leaf'], 8 + 8)                # `add r0, sp, #4` is not a frame

    def test_a_size_the_function_computes(self):
        dynamic = set()
        f = frames.frames(DYNAMIC + THUMB2 + THUMB1, dynamic)
        self.assertEqual(dynamic, {'vla_thumb2', 'vla_thumb1', 'vla_after_a_call', 'alloca_in_a_loop'})
        self.assertEqual((f['vla_thumb2'], f['frame_pointer'], f['big']), (16, 8 + 24, 32 + 16 + 56000))

    def test_a_constant_added_as_a_negative_number(self):
        dynamic = set()
        f = frames.frames(ADDED + THUMB1, dynamic)
        self.assertEqual(dynamic, {'clang_armv6m', 'clang_armv6m_in_a_loop', 'clang_added_to_sp', 'clang_for_size'})
        self.assertEqual(f['an_address_in_the_frame'], 16 + 64)

    def test_a_constant_taken_after_the_prologue_is_counted(self):
        dynamic = set()
        f = frames.frames(LATE, dynamic)
        self.assertEqual(f, {'gcc_thumb2': 8 + 8192, 'gcc_armv6m': 8 + 8192, 'gcc_armv6m_O0': 8 + 16 + 8192,
                             'given_back_from_the_pool': 16 + 6000})
        self.assertEqual(dynamic, set())

    def test_arm_code(self):
        dynamic = set()
        f = frames.frames(ARM, dynamic)
        self.assertEqual(f, {'arm_small': 8 + 16, 'arm_big': 16 + 6848 + 49152, 'arm_vla': 24,
                             'arm_alloca': 16 + 8192, 'arm_fp': 8 + 8 + 16})
        self.assertEqual(dynamic, {'arm_vla'})

    def test_a_loop_that_takes_stack_on_every_pass(self):
        dynamic = set()
        f = frames.frames(LOOPS, dynamic)
        self.assertEqual(dynamic, {'for_loop', 'for_loop_Os', 'armv6m_big_step', 'arm_for_loop', 'tail_recursion',
                                   'counted_loop_m55', 'wls_loop'})
        self.assertEqual((f['for_loop'], f['armv6m_big_step']), (24 + 8, 24 + 5000))     # one pass, and the `+`

    def test_a_loop_that_gives_back_what_it_takes(self):
        self.assertEqual(frames.loops(CALM, {}), set())
        dynamic = set()
        f = frames.frames(CALM, dynamic)
        self.assertEqual(dynamic, {'vla_args_in_loop', 'scoped_vla'})       # for their variable-length arrays
        self.assertEqual(f['once_then_loop'], 24 + 64)

    def test_sp_moved_under_a_condition_is_reported(self):
        self.assertEqual(frames.loops(CONDITIONAL, {}), {'conditional_alloca'})
        without_fp = CONDITIONAL.replace('mov\tsp, fp', 'add\tsp, sp, #8')        # sp is never set from fp
        self.assertEqual(frames.loops(without_fp, {}), set())

    def test_a_loop_closed_by_a_far_branch(self):
        self.assertEqual(frames.loops(FAR, {0x800071c: 0xfffff000}), {'armv6m_far_loop'})
        self.assertEqual(frames.loops(FAR.replace('bl\t8000706 <armv6m_far_loop+0x6>', 'bl\t8000200 <use>'),
                                      {0x800071c: 0xfffff000}), set())       # a call: no loop

    def test_an_argument_area_is_given_back_after_its_call(self):
        f = frames.frames(ARGS, set())
        self.assertEqual(f['three_calls'], 16 + 2184)               # not 16 + 3 * 2184
        self.assertEqual(f['two_takes'], 16 + 508 + 76)
        self.assertEqual(f['early_return'], 16 + 1008 + 2184)       # the return gives the locals back on its way only

    def test_a_push_after_the_prologue_and_a_store_that_moves_sp(self):
        f = frames.frames(PUSHES, set())
        self.assertEqual(f['__aeabi_ldivmod'], 8 + 8)               # the longer way, not 12 + 8 (the two added)
        self.assertEqual(f['__aeabi_dcmpeq'], 8)

    def image(self, disasm):
        """frames.of_image() for an image with this disassembly."""
        done = subprocess.CompletedProcess([], 0, disasm, '')
        with mock.patch.object(frames.binutils, 'run', return_value=done):
            return frames.of_image('app.elf')

    def test_of_image_lists_a_computed_size_first(self):
        f, dynamic = self.image(THUMB2 + DYNAMIC)
        self.assertEqual(dynamic, {'vla_thumb2', 'vla_thumb1', 'vla_after_a_call', 'alloca_in_a_loop'})
        self.assertEqual([name for name, _ in f[:6]],
                         ['alloca_in_a_loop', 'vla_thumb2', 'vla_thumb1', 'vla_after_a_call', 'big', 'aligned_local'])

    def test_a_stripped_image_is_an_error(self):
        with self.assertRaises(SystemExit) as e:
            self.image(STRIPPED)
        self.assertEqual(e.exception.code, 'frames.py: app.elf has no function symbols: its functions cannot be told '
                         'apart')

    def test_over_guard_reports_a_frame_larger_than_the_stack_guard(self):
        with mock.patch.object(frames, 'of_image', return_value=([('big', frames.STACK_GUARD + 4), ('s', 40)], set())):
            self.assertEqual(frames.over_guard('app.elf'), 'big has a stack frame of 4100 bytes, larger than the '
                             '4096-byte stack guard of qemu-l475, which it could step over without a fault')
        with mock.patch.object(frames, 'of_image', return_value=([('main', frames.STACK_GUARD), ('s', 40)], set())):
            self.assertIsNone(frames.over_guard('app.elf'))
        with mock.patch.object(frames, 'of_image', return_value=([('fill', 16), ('main', 40)], {'fill'})):
            self.assertEqual(frames.over_guard('app.elf'), 'fill has a stack frame of a size it computes (a '
                             'variable-length array or alloca), which could step over the 4096-byte stack guard of '
                             'qemu-l475 without a fault')

    def run_main(self, *options):
        """(exit code or message, output) of frames.py on an image with a 40-byte frame and a computed one."""
        out = io.StringIO()
        with mock.patch.object(frames, 'of_image', return_value=([('fill', 16), ('main', 40)], {'fill'})), \
                mock.patch.object(sys, 'argv', ['frames.py', __file__, *options]), contextlib.redirect_stdout(out):
            try:
                frames.main()
            except SystemExit as e:
                return e.code, out.getvalue()
        return 0, out.getvalue()

    def test_limit_and_a_size_the_function_computes(self):
        code, out = self.run_main()
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines()[1:], [
            '      16+ fill', '      40  main',
            '       +: and what the function computes when it runs (a variable-length array or alloca)'])
        self.assertEqual(self.run_main('--limit', '32')[0], 'frames.py: main takes 40 bytes of stack, more than '
                         '--limit 32')
        self.assertEqual(self.run_main('--limit', '64')[0], 'frames.py: fill takes stack of a size it computes (a '
                         'variable-length array or alloca), which --limit cannot check; --allow fill accepts it')
        self.assertEqual(self.run_main('--limit', '64', '--allow', 'fill')[0], 0)
        self.assertEqual(self.run_main('--limit', '32', '--allow', 'fill')[0], 'frames.py: main takes 40 bytes of '
                         'stack, more than --limit 32')


if __name__ == '__main__':
    unittest.main()
