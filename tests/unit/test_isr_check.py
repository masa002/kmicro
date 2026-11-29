# Copyright 2026 the kmicro authors (NOTICE).
# SPDX-License-Identifier: Apache-2.0
"""tools/isr_check.py on canned objdump output: which handlers it finds and what it reports.

usage: python tests/unit/test_isr_check.py      (or python -m unittest discover tests/unit)
"""
import io
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tools'))
import isr_check  # noqa: E402

FIXTURE = Path(__file__).resolve().parent / 'fixtures/register_calls.txt'


def images():
    """The images of fixtures/register_calls.txt, each the objdump text of some of its functions: {title: text}."""
    out, title = {}, None
    for line in FIXTURE.read_text(encoding='utf-8').splitlines():
        if line.startswith('# image: '):
            title = line[len('# image: '):]
            out[title] = ''
        elif title:
            out[title] += line + '\n'
    return out


def disassembly(functions):
    """objdump -d --no-show-raw-insn text: functions = [(address, name, [called function names])]."""
    addr = {name: a for a, name, _ in functions}
    out = ['image.elf:     file format elf32-littlearm', '', '', 'Disassembly of section .text:']
    for a, name, called in functions:
        out += ['', f'{a:08x} <{name}>:', f' {a:7x}:\tpush\t{{r7, lr}}']
        out += [f' {a + 2 + 4 * i:7x}:\tbl\t{addr[c]:x} <{c}>' for i, c in enumerate(called)]
        out.append(f' {a + 2 + 4 * len(called):7x}:\tpop\t{{r7, pc}}')
    return '\n'.join(out) + '\n'


def vector_table(words, base=0x08000000):
    """objdump -s -j .isr_vector text for these 32-bit words."""
    out = ['image.elf:     file format elf32-littlearm', '', 'Contents of section .isr_vector:']
    for i in range(0, len(words), 4):
        groups = [w.to_bytes(4, 'little').hex() for w in words[i:i + 4]]
        out.append(f' {base + 4 * i:x} ' + ' '.join(groups).ljust(35) + '  ' + '.' * (4 * len(groups)))
    return '\n'.join(out) + '\n'


def listing(address, name, code, functions):
    """One more function in objdump's form, with its instructions written out, 2 bytes each in this listing: an
    operand '<f>' becomes the address and the name of function f, and '@3' the function's own fourth instruction."""
    start = {n: a for a, n, _ in functions}
    out = ['', f'{address:08x} <{name}>:']
    for i, insn in enumerate(code):
        mnemonic, _, operands = insn.partition('\t')
        head, _, last = operands.rpartition(', ')
        if last.startswith('@'):
            n = 2 * int(last[1:])
            last = f'{address + n:x} <{name}' + (f'+0x{n:x}>' if n else '>')
        elif last.startswith('<'):
            last = f'{start[last[1:-1]]:x} {last}'
        out.append(f' {address + 2 * i:7x}:\t{mnemonic}\t' + (head + ', ' if head else '') + last)
    return '\n'.join(out) + '\n'


IAE = 'kfun:kotlin.IllegalArgumentException#<init>(kotlin.String?){}'
FUNCS = [
    (0x08000100, 'Reset_Handler', ['main']),
    (0x08000140, 'main', ['kfun:app#loop(){}', 'kfun:kotlin#<Int-box>(kotlin.Int){}kotlin.Any']),
    (0x08000180, 'fault', []),
    (0x080001c0, 'kfun:app#loop(){}', ['AllocInstance']),
    (0x08000200, 'kfun:irq#onTick(){}', ['kfun:irq#count(){}']),        # the vector table's only name for it
    (0x08000240, 'kfun:irq#count(){}', []),
    (0x08000280, 'kfun:irq#record(){}', ['kfun:irq#count(){}', 'alloc_block']),
    (0x080002c0, 'kfun:irq#check(){}', ['ThrowIndexOutOfBounds']),
    (0x08000300, 'ThrowIndexOutOfBounds', ['AllocInstance']),
    (0x08000340, 'AllocInstance', ['alloc_block']),
    (0x08000380, 'alloc_block', []),
    (0x080003c0, 'kfun:kotlin#<Int-box>(kotlin.Int){}kotlin.Any', ['AllocInstance']),
]


def table(systick):
    """A Cortex-M vector table: stack, reset, faults, SysTick (vector 15) = systick (a Thumb address)."""
    words = [0x20018000, 0x08000101] + [0x08000181] * 13 + [systick | 1]
    words[7:11] = [0, 0, 0, 0]
    return words


class IsrCheck(unittest.TestCase):
    def run_check(self, systick, funcs=FUNCS, **kw):
        return isr_check.analyse(disassembly(funcs), vector_table(table(systick)), **kw)

    def test_vector_table_words(self):
        self.assertEqual(isr_check.vector_words(vector_table(table(0x08000200))), (table(0x08000201), None))

    def test_clean_handler_passes(self):
        lines, bad, n = self.run_check(0x08000200)
        self.assertEqual((bad, n), (0, 2), lines)                     # fault and onTick, not Reset_Handler
        self.assertIn('2 interrupt handler(s) checked: no path to an allocation', lines)

    def test_allocating_handler_found_through_the_vector_table(self):
        # kfun:irq#record(){} has no handler-like name: only the vector table shows that it is one
        lines, bad, _ = self.run_check(0x08000280)
        self.assertEqual(bad, 1, lines)
        self.assertIn('ALLOC  kfun:irq#record(){}: kfun:irq#record(){} -> alloc_block', lines)

    def test_handler_named_like_a_handler_is_checked(self):
        funcs = FUNCS + [(0x08000400, 'kfun:irq#SysTickHandler(){}', ['kfun:irq#record(){}'])]
        lines, bad, n = self.run_check(0x08000200, funcs)
        self.assertEqual((bad, n), (1, 3), lines)
        self.assertTrue(any(l.startswith('ALLOC  kfun:irq#SysTickHandler(){}') for l in lines), lines)

    def test_callback(self):
        lines, bad, _ = self.run_check(0x08000200, callbacks=['kfun:irq#record(){}'])
        self.assertEqual(bad, 1, lines)
        with self.assertRaises(ValueError):
            self.run_check(0x08000200, callbacks=['kfun:irq#nope(){}'])

    def test_first_use_of_globals_is_listed_and_not_followed(self):
        # the functions the compiled code calls for it, for ordinary globals and for @ThreadLocal ones: the first two
        # with Kotlin/Native 2.4, the other two with 2.5. Each runs the initializer through a pointer
        for first_use in ('CallInitGlobalPossiblyLock', 'CallInitThreadLocal', 'kmicro_init_global',
                          'kmicro_init_thread_local'):
            funcs = FUNCS + [(0x08000400, 'kfun:irq#count(){}', [first_use]),
                             (0x08000440, first_use, ['AllocInstance'])]
            text = disassembly(funcs).replace(f'<{first_use}>:\n', f'<{first_use}>:\n 8000440:\tblx\tr2\n')
            lines, bad, _ = isr_check.analyse(text, vector_table(table(0x08000400)))
            self.assertEqual(lines, [f'LAZY   kfun:irq#count(){{}}: kfun:irq#count(){{}} -> {first_use}',
                                     '2 interrupt handler(s) checked: no path to an allocation'], first_use)
            self.assertEqual(bad, 0)

    def test_throw_paths_are_not_followed(self):
        lines, bad, _ = self.run_check(0x080002c0)
        self.assertEqual(bad, 0, lines)
        # a helper of the standard library, and the function that throws for an initializer that failed: Kotlin/Native
        # 2.5 calls StaticInitializationFailure there (2.4: ThrowFileFailedToInitializeException), which builds the
        # message with the class's name
        for helper in ('kfun:kotlin.native.internal#ThrowNoWhenBranchMatchedException(){}kotlin.Nothing',
                       'StaticInitializationFailure'):
            funcs = FUNCS + [(0x08000400, 'kfun:irq#pick(){}', [helper]), (0x08000440, helper, ['AllocInstance'])]
            lines, bad, _ = self.run_check(0x08000400, funcs)
            self.assertEqual(bad, 0, (helper, lines))

    def throwing(self, code, more=()):
        """isr_check on a handler kfun:irq#digit(){} with these instructions (listing()), beside FUNCS and the
        exception's constructor, which allocates the stack trace."""
        funcs = FUNCS + [(0x08000440, IAE, ['alloc_block']), (0x08000480, 'kmicro_library_throw', ['ThrowException']),
                         (0x080004c0, 'ThrowException', []), *more]
        text = disassembly(funcs) + listing(0x08000400, 'kfun:irq#digit(){}', code, funcs)
        return isr_check.analyse(text, vector_table(table(0x08000400)))

    def test_the_exception_a_library_function_creates_itself_is_not_followed(self):
        # digitToInt() inlined into the handler: the exception, its message and its constructor, then the throw. The
        # call through a register on the way is counted: a build for size makes the message so, but such a call
        # could go anywhere
        throw = ['bl\t<AllocInstance>', 'blx\tr3', f'bl\t<{IAE}>', 'bl\t<kmicro_library_throw>']
        lines, bad, _ = self.throwing(['push\t{r7, lr}', 'cmp\tr0, #9', 'bhi.n\t@4', 'pop\t{r7, pc}', *throw])
        self.assertEqual(lines, ['note   kfun:irq#digit(){}: 1 indirect call site(s) not followed: not proven clean',
                                 '2 interrupt handler(s) checked: no path to an allocation'])
        # also with a branch and a throw helper on the way, and when the throw is a tail call
        last = 'bl\t<kmicro_library_throw>'
        for code in (['bl\t<AllocInstance>', 'cbz\tr0, @3', 'bl\t<ThrowIndexOutOfBounds>', last],
                     ['it\tne', 'popne\t{r7, pc}', 'bl\t<AllocInstance>', 'b.w\t<kmicro_library_throw>']):
            lines, bad, _ = self.throwing(code)
            self.assertEqual(bad, 0, (code, lines))

    def test_an_allocation_that_is_not_part_of_a_library_throw_is_found(self):
        alloc = 'ALLOC  kfun:irq#digit(){}: kfun:irq#digit(){} -> AllocInstance'
        for why, code in (
                ('the throw of the program itself', ['bl\t<AllocInstance>', f'bl\t<{IAE}>', 'bl\t<ThrowException>']),
                ('the function may go on', ['bl\t<AllocInstance>', 'cbz\tr0, @3', 'bl\t<kmicro_library_throw>',
                                            'pop\t{r7, pc}']),
                ('the function may go on', ['bl\t<AllocInstance>', 'it\teq', 'bxeq\tlr', 'bl\t<kmicro_library_throw>']),
                ('a throw helper alone', ['bl\t<AllocInstance>', 'bl\t<ThrowIndexOutOfBounds>']),
                ('never returns, never throws', ['bl\t<AllocInstance>', 'b.n\t@1']),
                ('a loop on the way to the throw', ['bl\t<AllocInstance>', 'subs\tr4, #1', 'bne.n\t@0',
                                                    'bl\t<kmicro_library_throw>']),
                ('a far branch of Thumb-1 to the return', ['bl\t<AllocInstance>', 'bl\t@3',
                                                          'bl\t<kmicro_library_throw>', 'pop\t{r7, pc}']),
                ('a jump through a table', ['bl\t<AllocInstance>', 'tbb\t[pc, r0]', 'bl\t<kmicro_library_throw>']),
                ('a conditional throw at the end', ['bl\t<AllocInstance>', 'blne\t<kmicro_library_throw>']),
                ('a tail call elsewhere', ['bl\t<AllocInstance>', 'bne.w\t<fault>', 'bl\t<kmicro_library_throw>']),
                ('data in the code', ['bl\t<AllocInstance>', '.word\t0x08000481', 'bl\t<kmicro_library_throw>'])):
            lines, bad, _ = self.throwing(code)
            self.assertIn(alloc, lines, why)
        # the same call before the throw and on a path that returns: the second counts
        code = ['cbz\tr0, @3', f'bl\t<{IAE}>', 'pop\t{r7, pc}', f'bl\t<{IAE}>', 'bl\t<kmicro_library_throw>']
        lines, bad, _ = self.throwing(code)
        self.assertEqual(bad, 1, lines)
        self.assertIn(f'ALLOC  kfun:irq#digit(){{}}: kfun:irq#digit(){{}} -> {IAE} -> alloc_block', lines)

    def test_a_loop_that_a_library_throw_branches_off_is_followed(self):
        # a function that never returns, as a handler's fault loop or a firmware's main loop: the loop goes round for
        # ever, so what it does is reported; the exception that digitToInt() creates when it throws is still left out
        box = 'kfun:kotlin#<Int-box>(kotlin.Int){}kotlin.Any'
        code = ['bl\t<AllocInstance>', f'bl\t<{box}>', 'cmp\tr0, #9', 'bhi.n\t@5', 'b.n\t@0', f'bl\t<{IAE}>',
                'bl\t<kmicro_library_throw>']
        lines, bad, _ = self.throwing(code)
        self.assertIn('ALLOC  kfun:irq#digit(){}: kfun:irq#digit(){} -> AllocInstance', lines)
        self.assertIn(f'BOX    kfun:irq#digit(){{}}: kfun:irq#digit(){{}} -> {box}', lines)
        self.assertFalse(any(IAE in line for line in lines), lines)
        funcs = FUNCS + [(0x08000440, IAE, ['alloc_block']), (0x08000480, 'kmicro_library_throw', ['ThrowException']),
                         (0x080004c0, 'ThrowException', [])]
        text = disassembly(funcs) + listing(0x08000400, 'kfun:irq#digit(){}', code, funcs)
        lines, _, _ = isr_check.analyse(text, vector_table(table(0x08000200)), boxing=True)    # not a handler here
        self.assertIn(f'BOX    kfun:irq#digit(){{}} -> {box}', lines)

    def before_a_library_throw(self, call):
        """A handler that calls a function that never returns, its argument boxed, when the character is a 4, and
        whose next instructions are the throw of digitToInt(): LLVM puts the cold blocks one after the other."""
        box = 'kfun:kotlin#<Int-box>(kotlin.Int){}kotlin.Any'
        return ['push\t{r7, lr}', 'cmp\tr0, #4', 'beq.n\t@6', 'cmp\tr0, #9', 'bhi.n\t@8', 'pop\t{r7, pc}',
                f'bl\t<{box}>', call, 'bl\t<AllocInstance>', f'bl\t<{IAE}>', 'bl\t<kmicro_library_throw>']

    def test_a_call_of_the_program_before_a_library_throw_is_followed(self):
        # the call does not go on into the throw: what the program's function does is reported, here its own
        # exception, also when the function is in no package or is C behind a cinterop bridge; the box of its
        # argument is reported, and the exception of digitToInt() is still left out
        for fail in ('kfun:irq#fail(kotlin.Any){}kotlin.Nothing', 'kfun:#fail(kotlin.Any){}kotlin.Nothing',
                     '_1d9a2c_3_knbridge4'):
            lines, bad, _ = self.throwing(self.before_a_library_throw(f'bl\t<{fail}>'),
                                          [(0x08000500, fail, ['AllocInstance', 'ThrowException'])])
            self.assertIn(f'ALLOC  kfun:irq#digit(){{}}: kfun:irq#digit(){{}} -> {fail} -> AllocInstance', lines)
            self.assertIn('BOX    kfun:irq#digit(){}: kfun:irq#digit(){} -> kfun:kotlin#<Int-box>(kotlin.Int){}'
                          'kotlin.Any', lines)
            self.assertFalse(any(IAE in line for line in lines), (fail, lines))
            self.assertEqual(bad, 2, (fail, lines))

    def test_a_call_through_a_pointer_before_a_library_throw_is_counted(self):
        # the same place, the function called through a pointer (a lambda that returns Nothing): it is counted with
        # the handler's indirect calls
        lines, bad, _ = self.throwing(self.before_a_library_throw('blx\tr3'))
        self.assertIn('note   kfun:irq#digit(){}: 1 indirect call site(s) not followed: not proven clean', lines)
        self.assertFalse(any(IAE in line for line in lines), lines)

    def test_the_program_s_own_code(self):
        for name in ('kfun:app#fail(kotlin.Int){}kotlin.Nothing', 'kfun:#main(){}', 'kfun:app.Port#<init>(){}',
                     'kfun:platform.posix#write(kotlin.Int;kotlinx.cinterop.CValuesRef<*>?;kotlin.ULong){}kotlin.Long',
                     'kfun:kotlinx.coroutines#delay(kotlin.Long){}', '_1d9a2c_3_knbridge4', '_drv_kncfun12'):
            self.assertTrue(isr_check.own_code(name), name)
        for name in ('kfun:kotlin.text.StringBuilder#<init>(){}', IAE, 'kfun:kotlin#<Int-box>(kotlin.Int){}kotlin.Any',
                     'kfun:kotlinx.cinterop#toKString@kotlinx.cinterop.CPointer<kotlinx.cinterop.ByteVar>(){}'
                     'kotlin.String', 'AllocInstance', 'kmicro_library_throw', 'ThrowException', 'memcpy',
                     'kfun_like_c', 'knbridge4'):
            self.assertFalse(isr_check.own_code(name), name)

    def test_a_user_function_named_like_a_throw_helper_is_followed(self):
        for name in ('kfun:irq#sendOrThrow(kotlin.Int){}kotlin.Int', 'kfun:irq#ThrowAway(){}',
                     'kfun:kotlin#getOrThrow(){}'):
            funcs = FUNCS + [(0x08000400, 'kfun:irq#tick(){}', [name]), (0x08000440, name, ['AllocInstance'])]
            lines, bad, _ = self.run_check(0x08000400, funcs)
            self.assertEqual(bad, 1, (name, lines))
            self.assertIn(f'ALLOC  kfun:irq#tick(){{}}: kfun:irq#tick(){{}} -> {name} -> AllocInstance', lines)

    def test_boxing_in_thread_code_only_with_the_flag(self):
        lines, bad, _ = self.run_check(0x08000200)
        self.assertEqual(bad, 0, lines)
        lines, bad, _ = self.run_check(0x08000200, boxing=True)
        self.assertEqual(bad, 1, lines)
        self.assertIn('BOX    main -> kfun:kotlin#<Int-box>(kotlin.Int){}kotlin.Any', lines)

    def test_boxing_in_a_handler(self):
        funcs = FUNCS + [(0x08000400, 'kfun:irq#boxes(){}', ['kfun:kotlin#<Int-box>(kotlin.Int){}kotlin.Any'])]
        lines, bad, _ = self.run_check(0x08000400, funcs)
        self.assertEqual(bad, 1, lines)
        self.assertIn('BOX    kfun:irq#boxes(){}: kfun:irq#boxes(){} -> kfun:kotlin#<Int-box>(kotlin.Int){}kotlin.Any',
                      lines)

    def test_strict_fails_a_handler_that_is_not_proven_clean(self):
        # kfun:irq#onTick(){} calls count(), which calls through a pointer
        text = disassembly(FUNCS).replace('<kfun:irq#count(){}>:\n', '<kfun:irq#count(){}>:\n 8000240:\tblx\tr3\n')
        lines, bad, _ = isr_check.analyse(text, vector_table(table(0x08000200)))
        self.assertEqual(bad, 0, lines)
        lines, bad, _ = isr_check.analyse(text, vector_table(table(0x08000200)), strict=True)
        self.assertEqual(bad, 1, lines)
        self.assertEqual(lines, ['note   kfun:irq#onTick(){}: 1 indirect call site(s) not followed: not proven clean',
                                 '2 interrupt handler(s) checked: no path to an allocation',
                                 '--strict: 1 handler(s) with indirect calls not followed'])
        # --callback does not change that: the call can still go elsewhere. A path to an allocation counts as well
        lines, bad, _ = isr_check.analyse(text, vector_table(table(0x08000280)), callbacks=['kfun:irq#onTick(){}'],
                                          strict=True)
        self.assertEqual(bad, 3, lines)
        self.assertEqual(lines[-1], '--strict: 2 handler(s) with indirect calls not followed')
        lines, bad, _ = isr_check.analyse(disassembly(FUNCS), vector_table(table(0x08000200)), strict=True)
        self.assertEqual((bad, lines[-1]), (0, '--strict: 0 handler(s) with indirect calls not followed'))

    def test_indirect_calls_are_counted(self):
        # a call through a pointer, also as a tail call (bx r0) or a load into pc; none of them is a return
        for insn in ('blx\tr3', 'blx\tip', 'bx\tr0', 'bxne\tr3', 'mov\tpc, r2', 'ldr.w\tpc, [r4, #8]'):
            text = disassembly(FUNCS).replace('<fault>:\n', f'<fault>:\n 8000180:\t{insn}\n')
            lines, bad, _ = isr_check.analyse(text, vector_table(table(0x08000200)))
            self.assertEqual(bad, 0, lines)
            self.assertIn('note   fault: 1 indirect call site(s) not followed: not proven clean', lines, insn)

    def test_returns_are_no_indirect_calls(self):
        returns = ('bx\tlr', 'bxeq\tlr', 'mov\tpc, lr', 'ldr.w\tpc, [sp], #4', 'ldmia.w\tsp!, {r4, r5, pc}')
        text = disassembly(FUNCS).replace('<fault>:\n', '<fault>:\n' + ''.join(f' 8000180:\t{i}\n' for i in returns))
        lines, _, _ = isr_check.analyse(text, vector_table(table(0x08000200)))
        self.assertEqual(lines, ['2 interrupt handler(s) checked: no path to an allocation'])

    def test_the_jump_of_a_switch_in_arm_code_is_no_indirect_call(self):
        # pc loaded from the table of addresses behind the instruction, or the offset added to pc (libgcc)
        jumps = ('ldr\tpc, [r2, r0, lsl #2]', 'ldrls\tpc, [pc, r3, lsl #2]', 'add\tpc, pc, r1, lsl #2')
        text = disassembly(FUNCS).replace('<fault>:\n', '<fault>:\n' + ''.join(f' 8000180:\t{i}\n' for i in jumps))
        lines, _, _ = isr_check.analyse(text, vector_table(table(0x08000200)))
        self.assertEqual(lines, ['2 interrupt handler(s) checked: no path to an allocation'])

    def test_arm_code(self):
        # the cores before the Cortex names run ARM code. A call through a pointer is blx there too, and on
        # ARMv4T, which has no blx, `mov lr, pc` and bx; a load into pc from an object is one as well
        for insn in ('blx\tr1', 'blxne\tr2', 'bx\tr1', 'ldr\tpc, [r4, #8]'):
            text = disassembly(FUNCS).replace('<fault>:\n', f'<fault>:\n 8000180:\tmov\tlr, pc\n 8000184:\t{insn}\n')
            lines, bad, _ = isr_check.analyse(text, vector_table(table(0x08000200)))
            self.assertEqual(bad, 0, lines)
            self.assertIn('note   fault: 1 indirect call site(s) not followed: not proven clean', lines, insn)
        returns = ('pop\t{r4, pc}', 'popne\t{fp, pc}', 'ldm\tsp!, {r0, r1, r2, r3, ip, pc}^', 'ldmfd\tsp!, {r4, pc}',
                   'pop\t{fp, lr}', 'bx\tlr', 'bxeq\tlr')
        text = disassembly(FUNCS).replace('<fault>:\n', '<fault>:\n' + ''.join(f' 8000180:\t{i}\n' for i in returns))
        lines, _, _ = isr_check.analyse(text, vector_table(table(0x08000200)))
        self.assertEqual(lines, ['2 interrupt handler(s) checked: no path to an allocation'])
        # a direct call with a condition, and one that changes to Thumb code (newlib's strlen in an ARMv5TE image)
        for call in ('bleq', 'blx', 'bne'):
            text = disassembly(FUNCS).replace('<fault>:\n', f'<fault>:\n 8000180:\t{call}\t8000340 <AllocInstance>\n')
            lines, bad, _ = isr_check.analyse(text, vector_table(table(0x08000200)))
            self.assertEqual(bad, 1, lines)
            self.assertIn('ALLOC  fault: fault -> AllocInstance', lines, call)

    def test_a_function_called_through_a_register(self):
        # kbuild --size: the handler calls record() three times and the getter of `ticks` four times, each through a
        # register loaded once from its literal pool (ldr r6, [pc, #68]; blx r6). Those are calls of record(), and
        # the handler allocates
        text = images()['a SysTick handler that calls record() three times, cortex-m4f, kbuild --size']
        calls, indirect, _ = isr_check.parse_disassembly(text)
        handler, record = 'kfun:app#sysTickHandler(){}', 'kfun:app#record(kotlin.Int;kotlin.Int){}'
        self.assertEqual(calls[handler], {'CallInitGlobalPossiblyLock', 'kfun:app#<get-ticks>(){}kotlin.Int', record})
        self.assertEqual(indirect[handler], 0)
        lines, bad, _ = isr_check.analyse(text, vector_table([0x20018000, 0, 0x08007d05]))
        self.assertEqual(lines, [f'ALLOC  {handler}: {handler} -> {record} -> AllocInstance',
                                 f'LAZY   {handler}: {handler} -> CallInitGlobalPossiblyLock',
                                 '1 interrupt handler(s) checked: 1 path(s) to an allocation'])
        self.assertEqual(bad, 1)

    def test_the_shapes_of_calls_through_a_register(self):
        # code built for size, Kotlin and C: an if/else that calls one of two functions three times (an IT block on
        # Thumb-2, branches on Thumb-1), a tail call (mov r2, r5; ldmia.w sp!, {r4, r5, r7, lr}; bx r2), the cases
        # of a when (tbb on Thumb-2, add pc, r4 on Thumb-1), a pointer chosen by a condition, a loop
        record, quiet = 'kfun:app#record(kotlin.Int;kotlin.Int){}', 'kfun:app#quiet(kotlin.Int;kotlin.Int){}'
        expected = {'kfun:app#branchHandler(kotlin.Int){}': {record, quiet},
                    'kfun:app#tailHandler(kotlin.Int){}': {record},
                    'kfun:app#whenHandler(kotlin.Int){}kotlin.Int': {record, quiet},
                    'c_select': {'c_note', 'c_other'}, 'c_loop': {'c_note'}}
        seen = 0
        for title, text in images().items():
            calls, indirect, _ = isr_check.parse_disassembly(text)
            for f in expected.keys() & calls.keys():
                self.assertLessEqual(expected[f], calls[f], (title, f))
                self.assertEqual(indirect[f], 0, (title, f))
                seen += 1
        self.assertEqual(seen, 8)

    def through(self, code, more=()):
        """parse_disassembly of FUNCS and kfun:irq#tick(){} with these instructions (listing()), in which '=k' is a
        load from the literal pool, of the k-th instruction: (the functions tick calls, its indirect calls)."""
        name, at = 'kfun:irq#tick(){}', 0x08000400

        def pool(m):
            k = 2 * int(m.group(1))
            return f'[pc, #{k}]\t@ ({at + k:x} <{name}+0x{k:x}>)'
        funcs = FUNCS + list(more)
        text = disassembly(funcs) + listing(at, name, [re.sub(r'=(\d+)', pool, c) for c in code], funcs)
        calls, indirect, _ = isr_check.parse_disassembly(text)
        return calls[name], indirect[name]

    def test_calls_through_a_register_on_other_cores(self):
        record, count = 'kfun:irq#record(){}', 'kfun:irq#count(){}'
        # ARMv4T has no blx: a call is mov lr, pc and bx, and the code goes on after it
        code = ['push\t{r4, lr}', 'ldr\tr4, =7', 'mov\tlr, pc', 'bx\tr4', 'mov\tlr, pc', 'bx\tr4', 'pop\t{r4, pc}',
                '.word\t0x08000280']
        self.assertEqual(self.through(code), ({record}, 0))
        # movw and movt, and a tail call through a register that was copied
        code = ['movw\tr3, #641', 'movt\tr3, #2048', 'mov\tip, r3', 'bx\tip']
        self.assertEqual(self.through(code), ({record}, 0))
        # a register that r4-r11 get on one way only: the other way brings the caller's value, which compiled code
        # never calls
        code = ['push\t{r4, lr}', 'cbz\tr0, @3', 'ldr\tr4, =6', 'blx\tr4', 'pop\t{r4, pc}', 'nop', '.word\t0x08000281']
        self.assertEqual(self.through(code), ({record}, 0))

    def test_calls_through_a_register_that_are_not_resolved(self):
        word = '.word\t0x08000281'
        for why, code in (
                ('loaded again from memory', ['ldr\tr4, =4', 'ldr\tr4, [r4, #0]', 'blx\tr4', 'pop\t{r4, pc}', word]),
                ('changed', ['ldr\tr4, =4', 'adds\tr4, #4', 'blx\tr4', 'pop\t{r4, pc}', word]),
                ('r0-r3 and r12 after a call', ['ldr\tr3, =4', 'bl\t<fault>', 'blx\tr3', 'pop\t{r4, pc}', word]),
                ('an argument on the other way', ['cbz\tr0, @2', 'ldr\tr3, =4', 'blx\tr3', 'pop\t{r4, pc}', word]),
                ('in ARM code, with a condition', ['ldr\tr3, =4', 'movne\tr3, r0', 'blx\tr3', 'pop\t{r4, pc}', word]),
                ('a word that is not a function', ['ldr\tr3, =4', 'blx\tr3', 'pop\t{r4, pc}', 'nop',
                                                   '.word\t0x08000283']),
                ('no word in the pool', ['ldr\tr3, =4', 'blx\tr3', 'pop\t{r4, pc}', 'nop', 'nop'])):
            self.assertEqual(self.through(code)[1], 1, why)
        # an address that is only passed or stored is no call
        code = ['ldr\tr0, =5', 'bl\t<fault>', 'ldr\tr1, =5', 'str\tr1, [r4, #0]', 'pop\t{r4, pc}', word]
        self.assertEqual(self.through(code), ({'fault'}, 0))

    def test_the_jump_of_a_switch_can_land_anywhere(self):
        # ARM's ldr pc, [r2, r0, lsl #2] has no table that this tool reads: r4 can still hold what it held at the
        # jump where the case loads count() and calls
        code = ['push\t{r4, lr}', 'ldr\tr4, =7', 'ldr\tpc, [r2, r0, lsl #2]', 'ldr\tr4, =8', 'blx\tr4',
                'pop\t{r4, pc}', 'nop', '.word\t0x08000281', '.word\t0x08000241']
        self.assertEqual(self.through(code), ({'kfun:irq#record(){}', 'kfun:irq#count(){}'}, 0))

    def test_a_call_of_the_program_through_a_register_before_a_library_throw_is_followed(self):
        # the call of before_a_library_throw() through a register that holds the address of the program's function
        fail = 'kfun:irq#fail(kotlin.Any){}kotlin.Nothing'
        box = 'kfun:kotlin#<Int-box>(kotlin.Int){}kotlin.Any'
        code = ['push\t{r4, lr}', 'cmp\tr0, #4', 'beq.n\t@6', 'cmp\tr0, #9', 'bhi.n\t@9', 'pop\t{r4, pc}',
                'ldr\tr4, [pc, #24]\t@ (8000418 <kfun:irq#digit(){}+0x18>)', f'bl\t<{box}>', 'blx\tr4',
                'bl\t<AllocInstance>', f'bl\t<{IAE}>', 'bl\t<kmicro_library_throw>', '.word\t0x08000501']
        lines, bad, _ = self.throwing(code, [(0x08000500, fail, ['AllocInstance', 'ThrowException'])])
        self.assertIn(f'ALLOC  kfun:irq#digit(){{}}: kfun:irq#digit(){{}} -> {fail} -> AllocInstance', lines)
        self.assertFalse(any(IAE in line or line.startswith('note') for line in lines), lines)

    def test_an_image_without_the_table_says_so(self):
        # kfun:irq#record(){} allocates and is a handler only by the table: without the table nobody looks at it
        lines, bad, n = isr_check.analyse(disassembly(FUNCS + [(0x08000400, 'HardFault_Handler', [])]), '')
        self.assertEqual((bad, n), (0, 1), lines)
        self.assertEqual(lines[-1], '1 interrupt handler(s) checked: no path to an allocation')
        self.assertEqual(lines[0], 'note   no vector table: the image has no section .isr_vector. Only the functions '
                         'named like handlers were checked; --vectors SECTION names the section that holds the table')
        lines, bad, _ = self.run_check(0x08000280)                     # the same image with its table
        self.assertEqual(bad, 1, lines)
        self.assertFalse(any('no vector table' in l for l in lines), lines)

    def test_the_table_in_a_section_of_another_name(self):
        def objdump(elf, *args):
            if args == ('-h',):
                return 'Idx Name          Size\n  0 .vectors      00000040\n  1 .text         00000400\n'
            if args == ('-s', '-j', '.vectors'):
                return vector_table(table(0x08000280)).replace('.isr_vector', '.vectors')
            return disassembly(FUNCS + [(0x08000400, 'HardFault_Handler', [])]) if args[0] == '-d' else self.fail(args)

        def run(*argv):
            out = io.StringIO()
            with mock.patch.object(sys, 'argv', ['isr_check.py', __file__, *argv]), \
                    mock.patch.object(isr_check, 'objdump', objdump), mock.patch.object(sys, 'stdout', out), \
                    mock.patch.object(sys, 'stderr', out), self.assertRaises(SystemExit) as e:
                isr_check.main()
            return e.exception.code, out.getvalue()

        code, out = run('--vectors', '.vectors')
        self.assertEqual(code, 1, out)
        self.assertIn('ALLOC  kfun:irq#record(){}: kfun:irq#record(){} -> alloc_block', out)
        code, out = run()                                              # the default name: not in this image
        self.assertEqual(code, 0, out)
        self.assertIn('note   no vector table: the image has no section .isr_vector.', out)
        code, out = run('--vectors', '.intvec')
        self.assertEqual(code, 2, out)
        self.assertIn('no section .intvec (--vectors)', out)

    def test_every_entry_of_a_handler_table_is_a_handler(self):
        # no vector table: a plain table has no stack pointer and no reset handler to leave out, so its first two
        # entries are handlers too. kfun:irq#record(){} allocates and has no handler-like name
        handlers = vector_table([0x08000280, 0x08000201, 0, 0x08000181]).replace('.isr_vector', '.irq_handlers')
        lines, bad, n = isr_check.analyse(disassembly(FUNCS), '', handlers=handlers)
        self.assertEqual((bad, n), (1, 3), lines)
        self.assertIn('ALLOC  kfun:irq#record(){}: kfun:irq#record(){} -> alloc_block', lines)
        self.assertFalse(any('no vector table' in l for l in lines), lines)
        lines, _, _ = isr_check.analyse(disassembly(FUNCS), '', handlers=handlers.replace('81010008', '85010008'))
        self.assertIn('note   handler table entry 3 (0x08000185) is not the start of a function', lines)

    def test_the_handler_table_is_found_by_its_section(self):
        def objdump(elf, *args):
            if args == ('-h',):
                return 'Idx Name          Size\n  0 .vectors      00000020\n  1 .irq_table    00000010\n'
            if args == ('-s', '-j', '.irq_table'):
                return vector_table([0x08000280, 0x08000201]).replace('.isr_vector', '.irq_table')
            return disassembly(FUNCS) if args[0] == '-d' else self.fail(args)

        def run(*argv):
            out = io.StringIO()
            with mock.patch.object(sys, 'argv', ['isr_check.py', __file__, *argv]), \
                    mock.patch.object(isr_check, 'objdump', objdump), mock.patch.object(sys, 'stdout', out), \
                    mock.patch.object(sys, 'stderr', out), self.assertRaises(SystemExit) as e:
                isr_check.main()
            return e.exception.code, out.getvalue()

        code, out = run('--handlers', '.irq_table')
        self.assertEqual(code, 1, out)
        self.assertIn('ALLOC  kfun:irq#record(){}: kfun:irq#record(){} -> alloc_block', out)
        code, out = run()                                              # the default name: not in this image
        self.assertEqual(code, 2, out)
        self.assertIn('no interrupt handler found', out)
        code, out = run('--handlers', '.nope')
        self.assertEqual(code, 2, out)
        self.assertIn('no section .nope (--handlers)', out)

    def test_the_table_at_the_start_of_the_code_section(self):
        # `.text : { KEEP(*(.isr_vector)) *(.text*) }`: after the 16 vectors the section goes on with Reset_Handler's
        # code. One of its words is a literal pool entry, the address of the allocating thread function
        # kfun:app#loop(){}: no vector.
        code = [0xbd80b580, 0xf000b580, 0x080001c1, 0x46c04770]
        text = vector_table(table(0x08000200) + code, base=0x080000c0).replace('.isr_vector', '.text')
        lines, bad, n = isr_check.analyse(disassembly(FUNCS), text, section='.text')
        self.assertEqual((bad, n), (0, 2), lines)
        self.assertEqual(lines, ['note   the section .text goes on with code: its first 16 words, up to the function '
                                 'Reset_Handler, were read as the vector table',
                                 '2 interrupt handler(s) checked: no path to an allocation'])
        text = vector_table(table(0x08000280) + code, base=0x080000c0).replace('.isr_vector', '.text')
        lines, bad, _ = isr_check.analyse(disassembly(FUNCS), text, section='.text')
        self.assertEqual(bad, 1, lines)                                # a handler of the table is still found
        self.assertIn('ALLOC  kfun:irq#record(){}: kfun:irq#record(){} -> alloc_block', lines)

    def test_nothing_to_check_is_an_error(self):
        with self.assertRaises(ValueError):
            isr_check.analyse('', '')
        with self.assertRaises(ValueError):                            # functions, but no handler
            isr_check.analyse(disassembly([(0x08000100, 'main', [])]), '')

    def test_missing_elf_exits_2(self):
        with mock.patch.object(sys, 'argv', ['isr_check.py', 'no_such.elf']), \
                mock.patch.object(sys, 'stderr'), self.assertRaises(SystemExit) as e:
            isr_check.main()
        self.assertEqual(e.exception.code, 2)


if __name__ == '__main__':
    unittest.main()
