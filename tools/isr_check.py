#!/usr/bin/env python3
# Copyright 2026 the kmicro authors (NOTICE).
# SPDX-License-Identifier: Apache-2.0
"""Static check of a firmware image: no interrupt handler can reach a Kotlin allocation.

    python tools/isr_check.py firmware.elf [--vectors SECTION] [--handlers SECTION] [--callback NAME ...] [--boxing]
                              [--strict]

    --vectors   the section that holds the vector table of a Cortex-M, when the linker script does not call it
                .isr_vector (.vectors, .intvec, .vector_table ...). A section that goes on with code (.text, with
                the table at its start) is read up to its first function
    --handlers  the section that holds a table of handler addresses and nothing else, when it is not called
                .irq_handlers
    --callback  a function handlers reach only through a pointer (a callback registered with a driver): C functions
                by name, Kotlin ones by their mangled name, e.g. 'kfun:app#onTimer(){}' (an alias is no label)
    --boxing    also list every call outside the standard library that boxes an Int, Long, Short or Byte, in any
                code (an unsigned == / != or a generic container of a primitive), and fail on them. kbuild keeps the
                box functions out of line, so the call is there to find
    --strict    also fail on a handler that is not proven clean: one that reaches a call through a pointer, which
                cannot be followed here (a lambda, a virtual call, a C function pointer). The report says
                "--strict: N handler(s) with indirect calls not followed"

The handlers are the entries of the vector table (.isr_vector, without the initial stack pointer and the reset
handler), whatever their names: under LTO the C name kbuild --c-api gives a Kotlin handler (SysTick_Handler) is
folded into the Kotlin function, so only the table still shows it. A Cortex-A or Cortex-R core has no such table:
its IRQ vector is one instruction, and the board's interrupt entry finds the handler. Where that entry calls the
handlers through a table of their addresses in a section of its own (.irq_handlers), every entry of that table is a
handler too. Functions named like handlers (C names ending in _Handler or _IRQHandler, Kotlin functions ending in
Handler) are checked as well, for handlers installed at run time. An image with neither section is checked by those
names alone, and the report says so: a handler that only a table shows was not looked at then.

Walks the machine code (arm-none-eabi-objdump -d) from every handler along direct calls and tail branches, and along
the calls and tail calls through a register that holds the address of a function, loaded by the calling function
itself from its literal pool or built with movw and movt: a build for size (kbuild --size, clang -Oz) calls a function
that one block calls three times or more so (ldr r4, [pc, #68], then blx r4 for each call). It reports each path
that ends in the Kotlin allocator (AllocInstance, AllocArrayInstance and kmicro's allocation functions) or in a
boxing function. The heap is not reentrant, so a handler that allocates can corrupt it (kmicro also stops at run
time with "allocation inside an interrupt handler"). Paths through the throw helpers of the
runtime and the standard library (ThrowException, kfun:kotlin.native.internal#Throw...) are not followed: those only
run on a bug (an index out of bounds, a null), and the run-time guard covers them. The same holds for the exception
that a function of the standard library creates in its own body (digitToInt() of a character that is no digit,
nativeHeap's allocation when the native-memory arena is full): what a function does when it can do nothing more
than throw as the standard library does is left out. That is read from the branches of the machine code, so it holds
for a library function the link has inlined, and the standard library throws through a function of its own
(kmicro_library_throw, toolchain/retarget.py): a `throw` in the program's own code allocates and is reported. A
call of the program's own code on the way to a library throw is followed: the function can throw the program's
exception or never return, and the compiler can put such a call, of a function that returns Nothing, right before
the code of a library throw that the call never reaches. A `catch` is not seen: a library exception that the function
catches itself is left out too, though the function goes on, and a handler still creates it (docs/writing-kotlin.md).
Other indirect calls (function pointers, virtual calls) cannot be followed here and are counted per handler, also
those on the way to a library throw: a handler that has one is not proven clean. --callback names the functions such
a call reaches; --strict makes such a handler fail, also when --callback names them, as this tool cannot see that the
call reaches only those.

Exit status: 0 when no handler reaches an allocation, 1 when one does (or --boxing finds a box, or --strict a handler
that is not proven clean), 2 when the image cannot be read or has no handler.
"""
import argparse
import re
import sys
from collections import deque
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'toolchain'))
import binutils  # noqa: E402

ALLOC = {'AllocInstance', 'AllocArrayInstance', 'kmicro_alloc_object', 'kmicro_alloc_array', 'alloc_block'}
BOX = re.compile(r'<U?(Int|Byte|Short|Long)-box>')
HANDLER_NAME = re.compile(r'\w+_(IRQ)?Handler|kfun:[^#]*#\w*Handler\(\)\{\}')
# A transfer through a register or a loaded address: a call (blx r3), a tail call (bx r3, mov pc, r3) or a load into
# pc. A function's own return is not one: bx lr, mov pc, lr, pop {.., pc}, ldr pc, [sp], #4. Nor is the jump of a
# switch in ARM code, which loads pc from the table of addresses behind it, the entry chosen by a register:
# ldr pc, [r2, r1, lsl #2] (clang), ldrls pc, [pc, r3, lsl #2] (GCC). Thumb-2 code has tbb and tbh for that.
INDIRECT = re.compile(r'\t(?:blx\w*\s|bx\w*\s+(?!lr\b)|mov\w*\s+pc, (?!lr\b)'
                      r'|ldr\S*\s+pc, \[(?!sp\b)(?!\w+, \w+, lsl #2\]))')


def lazy(name):
    """Kotlin create-on-first-use points: a file's globals, an object or a companion, @ThreadLocal ones included.
    Safe in a handler only if the thread code used them first; kmicro stops at run time otherwise. Listed so each one
    can be checked."""
    return (name in ('CallInitGlobalPossiblyLock', 'CallInitThreadLocal',     # and those of Kotlin/Native 2.5:
                     'kmicro_init_global', 'kmicro_init_thread_local')
            or '<get-$companion>' in name or '<get-$instance>' in name)


def throw_helper(name):
    """The functions that exist only to throw: the runtime's C functions (ThrowException, ThrowNullPointerException)
    and the standard library's own helpers (kfun:kotlin.native.internal#ThrowNoWhenBranchMatchedException), among
    them StaticInitializationFailure, which Kotlin/Native 2.5 calls in the place of
    ThrowFileFailedToInitializeException when a file's or a class's initializer has failed. A user function such as
    sendOrThrow is followed like any other."""
    return name.startswith('Throw') or name == 'StaticInitializationFailure' or (
        name.startswith(('kfun:kotlin.', 'kfun:kotlin#')) and name.split('#')[-1].startswith('Throw'))


# The standard library's own `throw`: toolchain/retarget.py makes every function of the standard library throw through
# this function, which is never inlined, so that the call is still there to find where the link inlined the library
# function into the program's code.
LIBRARY_THROW = 'kmicro_library_throw'
LIBRARY = re.compile(r'kfun:kotlin(?:x\.cinterop)?[.#]')       # the standard library, as retarget.py finds it
BRIDGE = re.compile(r'_kn(?:bridge|cfun)\d+$')                  # a cinterop bridge (toolchain/bridges.py)
INSTRUCTION = re.compile(r'^\s*([0-9a-f]+):\t(\S+)[ \t]*([^\t]*)')      # address, mnemonic, operands (no comment)
TARGET = re.compile(r'(?:^|, )([0-9a-f]+) <(.+?)(\+0x[0-9a-f]+)?>\s*$')
CONDITION = '(eq|ne|cs|hs|cc|lo|mi|pl|vs|vc|hi|ls|ge|lt|gt|le|al)?(?:\\.[nw])?'
BRANCH = re.compile('(blx|bl|bx|b)' + CONDITION)                        # bls is b + ls, blls is bl + ls
NO_BRANCH = re.compile('(?:bics?|bfc|bfi|bkpt)' + CONDITION)            # the other mnemonics that start with b
# An instruction after which the function is left, or goes on where this tool cannot follow: a return (bx lr,
# pop {.., pc}, ldm with pc, mov pc, lr), a jump through a register or a table (bx r3, tbb, ldr pc), an exception
# return, a branch that names no target, and what is no instruction (.word, udf, the dump of data in the code).
WAY_OUT = re.compile(r'(?:b|tb[bh]|eret|rfe|udf|[^a-z])|\S+\tpc\b|(?:pop|ldm)\S*\t.*\bpc\}')
# The registers whose values register_targets() follows, r0-r12, as objdump names them.
REG = r'\b(?:r1[0-2]|r[0-9]|sb|sl|fp|ip)\b'
NUMBER = {'sb': 9, 'sl': 10, 'fp': 11, 'ip': 12}
NAMED = re.compile(f'({REG})(?:-({REG}))?')                     # r4, and the range r4-r7 of a list
LITERAL = re.compile(rf'ldr(?:\.[nw])?\t({REG}), \[pc(?:, #-?\d+)?\]')     # ldr r4, [pc, #68], from the pool
MOVW = re.compile(rf'mov([wt])\t({REG}), #(\d+)')               # movw r4, #31745 (the low half), movt r4, #2048
COPY = re.compile(rf'movs?(?:\.w)?\t({REG}), ({REG})')          # mov r2, r5
POOL = re.compile(r'\t@ \(?([0-9a-f]+)\b')                      # objdump's comment: the address of the pool entry
IT = re.compile(r'it([te]{0,3})')
OPPOSITE = dict(eq='ne', ne='eq', cs='cc', cc='cs', hs='lo', lo='hs', mi='pl', pl='mi', vs='vc', vc='vs', hi='ls',
                ls='hi', ge='lt', lt='ge', gt='le', le='gt')
# An instruction after which the code does not go on to the next one, when it is in no IT block: a branch, a return,
# a tail call (b.w f, bx r2), a jump through a table, and what is no instruction.
END = re.compile(r'(?:b(?:\.[nw])?|bx|tb[bh](?:\.w)?|udf(?:\.w)?|\.\w+)\t.*|(?:pop|ldm(?:ia|fd)?)(?:\.w)?\t.*\bpc\}.*'
                 r'|(?:mov|add|ldr)(?:\.w)?\tpc\b.*')
# The jump of a switch: tbb, tbh, and pc loaded or computed (ldr pc, [pc, r3, lsl #2], add pc, r4, mov pc, r0); a
# return (mov pc, lr, ldr pc, [sp], #4, subs pc, lr, #4) is none.
SWITCH = re.compile(r'tb[bh]\S*\t.*|(?!st|cmp|cmn|tst|teq)\S+\tpc, (?!lr\b|\[sp\b).*')


def own_code(name):
    """A function of the program's own code: a Kotlin function outside the standard library, or a cinterop bridge
    that the link did not fold into the call of the C function. A C function of the program has no name that tells
    it from one of the runtime."""
    return name.startswith('kfun:') and not LIBRARY.match(name) or bool(BRIDGE.search(name))


def library_throw_only(code, through=None):
    """The instructions of one function, [(address, mnemonic, operands)], after which the function can do nothing
    more than throw as the standard library does, as a set of indices: every way from them ends in a call of
    LIBRARY_THROW or of a throw helper, and one of them in LIBRARY_THROW. A way out of the function, a `throw` of the
    program's own code (ThrowException), a call of its code (own_code) and a way that can go round for ever end
    otherwise: a function that never returns, such as a loop that a library throw branches off, keeps what the loop
    does. A call of the program's code can throw the program's exception or never return (a Kotlin function that
    returns Nothing), and LLVM puts the cold blocks of a function one after the other, so the code after such a call
    can be a library throw that the call never reaches. Calls of the standard library and of the runtime are taken to
    return, and so are calls through a register that register_targets() does not resolve: on a throw's way they make
    the exception and its message. A call or tail call through a register that it does resolve (through: index ->
    the functions) counts as one of those functions. An instruction that is not known here counts as a way out, so
    that a mistake reports a path too many."""
    at = {address: i for i, (address, _, _) in enumerate(code)}
    after = [[] for _ in code]                  # the instructions that can run directly after each one
    before = [[] for _ in code]
    throws, ends, out = set(), set(), set()     # ends: a way from the instruction is a throw
    through = through or {}
    for i, (_, mnemonic, operands) in enumerate(code):
        b, t = BRANCH.fullmatch(mnemonic), TARGET.search(operands)
        callees = through.get(i) or ([t.group(2)] if t and not t.group(3) else [])     # the start of a function
        thrower = bool(callees) and all(c == LIBRARY_THROW or c != 'ThrowException' and throw_helper(c)
                                        for c in callees)
        jump, goes_on = None, True              # where a branch goes; whether the next instruction can follow
        if b and b.group(1) == 'bl' and not b.group(2) and t and t.group(3) and int(t.group(1), 16) in at:
            jump, goes_on, way_out = at[int(t.group(1), 16)], False, False      # Thumb-1's far branch, bl <f+0x..>
        elif b and b.group(1) in ('bl', 'blx'):                     # a call; one through a register returns too
            goes_on = bool(b.group(2)) or not thrower
            way_out = any(c == 'ThrowException' or own_code(c) for c in callees)   # the program's throw, its code
        elif t and (b and b.group(1) == 'b' or not mnemonic.startswith('b')):   # b, beq, cbz, le; or a tail call
            jump, goes_on = at.get(int(t.group(1), 16)), not b or bool(b.group(2))
            way_out = jump is None and not thrower
        elif i in through:                      # a tail call through a register, bx r2
            goes_on, way_out = bool(b.group(2)), not thrower
        else:
            way_out = not NO_BRANCH.fullmatch(mnemonic) and bool(WAY_OUT.match(mnemonic + '\t' + operands))
        if thrower and LIBRARY_THROW in callees:
            throws.add(i)
        if thrower:
            ends.add(i)
        if way_out or goes_on and i + 1 == len(code):               # what follows the function is not its code
            out.add(i)
            continue
        for j in [i + 1] * goes_on + ([jump] if jump is not None else []):
            after[i].append(j)
            before[j].append(i)
    # Every way from an instruction ends in a throw once each instruction that can follow it does, and the throw
    # itself ends its way: found from the throws backwards. An instruction on a way round that no throw cuts is
    # never found, and neither is one that can reach a way out.
    left, must = [len(a) for a in after], set()
    todo = [i for i in ends if i not in out and not after[i]]
    while todo:
        i = todo.pop()
        must.add(i)
        for p in before[i]:
            left[p] -= 1
            if not left[p] and p not in out:
                todo.append(p)
    reach, todo = set(throws), list(throws)     # and of those, the ones from which LIBRARY_THROW can be reached
    while todo:
        for p in before[todo.pop()]:
            if p not in reach:
                reach.add(p)
                todo.append(p)
    return must & reach


def number(name):
    """r4 -> 4, sb -> 9, ip -> 12."""
    return NUMBER[name] if name in NUMBER else int(name[1:])


def named(operands):
    """The registers r0-r12 that operands name, a range of a list (r4-r7) included."""
    regs = set()
    for a, b in NAMED.findall(operands):
        regs.update(range(number(a), number(b or a) + 1))
    return regs


def meet(a, b):
    """The values of the registers where two ways meet: each value that one of them brings; None is not known."""
    return tuple(None if x is None or y is None else x | y for x, y in zip(a, b))


def switch_targets(code, j, at):
    """The instructions (indices) that the jump of a switch at code[j] lands on, read from the table of offsets right
    behind it: Thumb-2's tbb [pc, r4] and tbh [pc, r4, lsl #1], and what LLVM builds in their place for Thumb-1 (add
    r4, pc; ldrb r4, [r4, #4]; lsls r4, r4, #1; add pc, r4, or ldrh). Each case is at the jump's address + 4 + twice
    its entry. None for another jump, or when objdump shows no table there. at: address -> index."""
    address, mnemonic, operands, _ = code[j]
    if mnemonic in ('tbb', 'tbh') and operands.startswith('[pc, '):
        size = 1 if mnemonic == 'tbb' else 2
    elif mnemonic == 'add' and re.fullmatch(f'pc, {REG}', operands) and j >= 3 and code[j - 2][1] in ('ldrb', 'ldrh') \
            and code[j - 2][2].endswith(', #4]') and code[j - 3][1:3] == ('add', operands[4:] + ', pc'):
        size = 1 if code[j - 2][1] == 'ldrb' else 2
    else:
        return None
    data = bytearray()
    for _, mnemonic, operands, _ in code[j + 1:]:
        width = {'.word': 4, '.short': 2, '.byte': 1}.get(mnemonic)
        if not width:
            break
        data += int(operands, 16).to_bytes(width, 'little')
    entries = data if size == 1 else [int.from_bytes(data[k:k + 2], 'little') for k in range(0, len(data) - 1, 2)]
    return [at[a] for a in (address + 4 + 2 * e for e in entries) if a in at] if data else None


def register_targets(code, word, start):
    """The calls and tail calls through a register (blx r4, bx r2) of one function, [(address, mnemonic, operands,
    line)], that go to the start of a function: {index: [the functions]}. word: address -> the 32-bit words of the
    literal pools (objdump's .word); start: address -> function.

    A build for size (LLVM's minsize) calls a function that one block calls three times or more through a register:
    the address is loaded once from the literal pool (ldr r4, [pc, #68]) and each call is a 16-bit blx r4. Clang's
    -Oz does it too. The values of r0-r12 are followed forward through the function's branches: a register gets the
    word of the literal pool it is loaded from, the value of movw and movt, or that of another register (mov r2, r5,
    before a tail call bx r2), and is not known after any other instruction that names it, unless that only stores or
    compares it, nor (r0-r3, r12) after a call. Where ways meet, it holds what each of them brings: an if/else that
    calls one of two functions, by a branch or in an IT block, gives both. r4-r11 hold the caller's values when the
    function starts, which compiled code saves and never calls: a way on which such a register is not loaded yet
    brings no value, and a call through a register that holds no known value stays a call through a pointer. Code
    that no branch of the function reaches (an exception's landing pad) starts with nothing known. The cases of a
    switch are read from its table of offsets (switch_targets); another jump of a switch (ldr pc, [pc, r3, lsl #2])
    can land on any instruction, so what it carries is added everywhere. bx r3 leaves the function, except after
    mov lr, pc, where it is a call (ARMv4T has no blx)."""
    uses = {}
    for i, (_, mnemonic, operands, _) in enumerate(code):
        b = BRANCH.fullmatch(mnemonic)
        if b and b.group(1) in ('blx', 'bx') and re.fullmatch(REG, operands):
            uses[i] = number(operands)
    if not uses:
        return {}
    n, at = len(code), {address: i for i, (address, *_) in enumerate(code)}
    slot = [None] * n                       # the condition of an instruction in an IT block
    for i, (_, mnemonic, operands, _) in enumerate(code):
        m = IT.fullmatch(mnemonic)
        if m and operands in OPPOSITE:
            for k, c in enumerate('t' + m.group(1)):
                if i + 1 + k < n:
                    slot[i + 1 + k] = operands if c == 't' else OPPOSITE[operands]
    before, switches, calls = [[] for _ in code], [], set()
    for i, (_, mnemonic, operands, _) in enumerate(code):
        b, t = BRANCH.fullmatch(mnemonic), TARGET.search(operands)
        insn = mnemonic + '\t' + operands
        far = b and b.group(1) == 'bl' and not b.group(2) and t and t.group(3)     # Thumb-1's far branch
        if b and b.group(1) in ('bl', 'blx') and not far or mnemonic in ('svc', 'bkpt') or (
                i in uses and b.group(1) == 'bx' and i and code[i - 1][1:3] == ('mov', 'lr, pc')):
            calls.add(i)
        jump = at.get(int(t.group(1), 16)) if t and i not in calls else None
        if jump is not None:
            before[jump].append(i)
        if i + 1 < n and (slot[i] or i in calls or not (far or END.fullmatch(insn))):
            before[i + 1].append(i)
        if SWITCH.fullmatch(insn):
            cases = switch_targets(code, i, at)
            if cases is None:
                switches.append(i)
            for j in cases or ():
                before[j].append(i)

    def step(i, s):
        """The values after instruction i, s those before it."""
        _, mnemonic, operands, _ = code[i]
        if slot[i]:                         # in an IT block: ldrlt is ldr when lt holds
            m = re.fullmatch(f'(.+?){slot[i]}(\\.[nw])?', mnemonic)
            mnemonic = m.group(1) + (m.group(2) or '') if m else '?'
        insn, v = mnemonic + '\t' + operands, list(s)
        if slot[i] and END.fullmatch(insn):     # popge {r4, pc}: the code goes on where it did not run
            return s
        literal, mov, copy = LITERAL.fullmatch(insn), MOVW.fullmatch(insn), COPY.fullmatch(insn)
        if literal:
            pool = POOL.search(code[i][3])
            v[number(literal.group(1))] = frozenset([word[int(pool.group(1), 16)]]) if pool and int(
                pool.group(1), 16) in word else None
        elif mov:
            r, half = number(mov.group(2)), int(mov.group(3))
            v[r] = frozenset([half]) if mov.group(1) == 'w' else s[r] and frozenset(
                x & 0xffff | half << 16 for x in s[r]) or None
        elif copy:
            v[number(copy.group(1))] = s[number(copy.group(2))]
        elif i in calls:
            v[0:4], v[12] = [None] * 4, None
        elif BRANCH.fullmatch(mnemonic) or mnemonic.startswith(('cb', 'cmp', 'cmn', 'tst', 'teq', 'it', '.')):
            pass
        elif mnemonic.startswith(('st', 'push', 'vst', 'vpush')):    # a store: the base it moves, strex's result
            moved = ''.join(map(''.join, re.findall(rf'\[({REG})[^]]*\]!|\[({REG})\], |({REG})!', operands)))
            for x in named(operands if 'ex' in mnemonic else moved):
                v[x] = None
        else:
            for x in named(operands):
                v[x] = None
        return meet(s, v) if slot[i] else tuple(v)

    entry = (None,) * 4 + (frozenset(),) * 8 + (None,)
    ins, outs, changed = [None] * n, [None] * n, True
    while changed:
        changed = False
        floor = None
        for j in switches:
            if outs[j] is not None:
                floor = outs[j] if floor is None else meet(floor, outs[j])
        for i in range(n):
            s = entry if i == 0 else None if before[i] else (None,) * 13
            for p in before[i]:
                if outs[p] is not None:
                    s = outs[p] if s is None else meet(s, outs[p])
            if floor is not None:
                s = floor if s is None else meet(s, floor)
            if s is not None:
                ins[i], out = s, step(i, s)
                changed |= out != outs[i]
                outs[i] = out
    found = {}
    for i, r in uses.items():
        values = ins[i] and ins[i][r]
        if values and all((x & ~1) in start for x in values):
            found[i] = sorted({start[x & ~1] for x in values})
    return found


def parse_disassembly(text):
    """objdump -d output -> (calls: function -> the functions it calls or tail-branches to, directly or through a
    register that holds their address (register_targets), indirect: function -> number of indirect calls, start:
    address -> function). What a function does when it can only throw as the standard library does
    (library_throw_only) is not in calls; an indirect call there is counted, as the tool cannot know where it goes."""
    calls, indirect, start, word, functions = {}, {}, {}, {}, []
    for line in text.splitlines():
        m = re.match(r'^([0-9a-f]+) <(.+)>:$', line)
        if m:
            functions.append((m.group(2), []))
            start.setdefault(int(m.group(1), 16), m.group(2))
            calls.setdefault(m.group(2), set())
            indirect.setdefault(m.group(2), 0)
            continue
        m = INSTRUCTION.match(line) if functions else None
        if m:
            functions[-1][1].append((int(m.group(1), 16), m.group(2), m.group(3), line))
            if m.group(2) == '.word':
                word[int(m.group(1), 16)] = int(m.group(3), 16)
    for cur, code in functions:
        through = register_targets(code, word, start)
        skip = library_throw_only([c[:3] for c in code], through)
        for i, (*_, line) in enumerate(code):
            # Kotlin names contain '<' and '>' (kotlin#<UInt-box>, <get-$companion>): take everything up to the
            # last '>' of the line, minus a +0x offset.
            # A call or tail call lands on a function's first instruction; a target inside another function
            # (+0x..) comes from padding or a literal pool decoded as an instruction, and is no edge.
            m = re.search(r'\t(b[a-z]*(?:\.[nw])?)\s+[0-9a-f]+ <(.+?)(\+0x[0-9a-f]+)?>\s*$', line)
            if m and m.group(3):
                m = None
            if m and m.group(2) != cur:
                if i not in skip:
                    calls[cur].add(m.group(2))
            elif i in through:
                if i not in skip:
                    calls[cur].update(f for f in through[i] if f != cur)
            elif INDIRECT.search(line):
                indirect[cur] += 1
    return calls, indirect, start


def vector_words(text, start=()):
    """objdump -s -j SECTION output -> (the section's 32-bit words in order, None). start (address -> function): when
    a function starts inside the section, the table ends there: (the words before it, that function)."""
    data, base = bytearray(), None
    for line in text.splitlines():
        if not re.match(r'^ [0-9a-f]+ [0-9a-f]', line):
            continue
        hexpart = line[1:].split('  ')[0].split()      # address, up to 4 groups of bytes, then the ASCII
        base = int(hexpart[0], 16) if base is None else base
        data += bytes.fromhex(''.join(hexpart[1:]))
    words = [int.from_bytes(data[i:i + 4], 'little') for i in range(0, len(data) - 3, 4)]
    end = min((a for a in start if data and base < a < base + len(data)), default=None)
    return (words, None) if end is None else (words[:(end - base) // 4], start[end])


def handler_roots(words, calls, start, callbacks=(), table=()):
    """The functions to check: every vector table entry (without the stack pointer and the reset handler), every
    entry of a table of handlers, the functions named like handlers, the callbacks. Returns (roots, notes)."""
    roots, notes = [], []
    entries = [(f'vector {i}', w) for i, w in enumerate(words[2:], 2)]
    entries += [(f'handler table entry {i}', w) for i, w in enumerate(table)]
    for what, w in entries:
        f = start.get(w & ~1)
        if w and f is None:
            notes.append(f'note   {what} (0x{w:08x}) is not the start of a function')
        elif f and f not in roots:
            roots.append(f)
    reset = start.get(words[1] & ~1) if len(words) > 1 else None
    for f in sorted(calls):
        if HANDLER_NAME.fullmatch(f) and f not in roots and f not in ('Reset_Handler', reset):
            roots.append(f)
    roots += [f for f in callbacks if f not in roots]
    return roots, notes


def walk(root, calls, indirect):
    """Breadth-first from root: (hits, lazies, indirect call count). Each hit or lazy is the path that reaches it."""
    prev, q, hits, lazies, ind = {root: None}, deque([root]), [], [], 0

    def path(n):
        p = []
        while n:
            p.append(n)
            n = prev[n]
        return ' -> '.join(reversed(p))
    while q:
        f = q.popleft()
        ind += indirect.get(f, 0)
        for g in sorted(calls.get(f, ())):
            if g in prev or throw_helper(g):
                continue
            prev[g] = f
            if g in ALLOC:
                hits.append(('ALLOC', path(g)))
            elif BOX.search(g):
                hits.append(('BOX', path(g)))
            elif lazy(g):
                lazies.append(path(g))
            else:
                q.append(g)
    return hits, lazies, ind


def analyse(disasm, vectors, callbacks=(), boxing=False, section='.isr_vector', handlers='', strict=False):
    """The report: (lines, number of failures, number of handlers). vectors: the dump of the vector table's section,
    empty when the image has no section of that name; handlers: the same for a table of handler addresses; strict: a
    handler with an indirect call that is not followed counts as a failure. Raises ValueError when there is nothing
    to check."""
    calls, indirect, start = parse_disassembly(disasm)
    if not calls:
        raise ValueError('no functions in the disassembly')
    unknown = [c for c in callbacks if c not in calls]
    if unknown:
        raise ValueError('no such function: ' + ', '.join(unknown))
    (words, code), table = vector_words(vectors, start), vector_words(handlers)[0]
    roots, lines = handler_roots(words, calls, start, callbacks, table)
    if code:            # `.text : { KEEP(*(.isr_vector)) *(.text*) }`: the words after the table are no vectors
        lines.insert(0, f'note   the section {section} goes on with code: its first {len(words)} words, up to the '
                     f'function {code}, were read as the vector table')
    if not roots:
        raise ValueError('no interrupt handler found (no vector table, no function named like a handler)')
    if not words and not table:
        lines.append(f'note   no vector table: the image has no section {section}. Only the functions named like '
                     'handlers were checked; --vectors SECTION names the section that holds the table')
    bad = unproven = 0
    for root in roots:
        hits, lazies, ind = walk(root, calls, indirect)
        for kind, p in hits:
            lines.append(f'{kind:6s} {root}: {p}')
        lines += [f'LAZY   {root}: {p}' for p in lazies]
        if ind:
            lines.append(f'note   {root}: {ind} indirect call site(s) not followed: not proven clean')
        bad += len(hits)
        unproven += bool(ind)
    lines.append(f'{len(roots)} interrupt handler(s) checked: '
                 + ('no path to an allocation' if not bad else f'{bad} path(s) to an allocation'))
    if strict:
        lines.append(f'--strict: {unproven} handler(s) with indirect calls not followed')
        bad += unproven
    if boxing:          # boxing anywhere in the program's own code, handler or not
        boxes = sorted((f, g) for f, gs in calls.items() for g in gs if BOX.search(g)
                       and not f.startswith('kfun:kotlin'))
        lines += [f'BOX    {f[:90]} -> {g}' for f, g in boxes]
        lines.append(f'--boxing: {len(boxes)} boxing call(s) outside the standard library')
        bad += len(boxes)
    return lines, bad, len(roots)


def objdump(elf, *args):
    """The output of objdump ARGS ELF."""
    r = binutils.run('objdump', elf, *args)
    if r.returncode != 0:
        print(f'isr_check: objdump {" ".join(args)} {elf} failed: {r.stderr.strip()[-500:]}', file=sys.stderr)
        sys.exit(2)
    return r.stdout


def main():
    ap = argparse.ArgumentParser(usage='python tools/isr_check.py firmware.elf [--vectors SECTION] '
                                 '[--handlers SECTION] [--callback NAME ...] [--boxing] [--strict]',
                                 description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('elf', type=Path, help=argparse.SUPPRESS)
    ap.add_argument('--vectors', metavar='SECTION', help=argparse.SUPPRESS)
    ap.add_argument('--handlers', metavar='SECTION', help=argparse.SUPPRESS)
    ap.add_argument('--callback', action='append', default=[], help=argparse.SUPPRESS)
    ap.add_argument('--boxing', action='store_true', help=argparse.SUPPRESS)
    ap.add_argument('--strict', action='store_true', help=argparse.SUPPRESS)
    args = ap.parse_args()
    if not args.elf.is_file():
        print(f'isr_check: no such file: {args.elf}', file=sys.stderr)
        sys.exit(2)
    disasm = objdump(args.elf, '-d', '--no-show-raw-insn')
    sections = objdump(args.elf, '-h')
    section = args.vectors or '.isr_vector'
    found = re.search(rf'\s{re.escape(section)}\s', sections)
    if args.vectors and not found:                      # the default name may be absent, a name that was given may not
        print(f'isr_check: {args.elf}: no section {section} (--vectors); arm-none-eabi-objdump -h lists the sections',
              file=sys.stderr)
        sys.exit(2)
    vectors = objdump(args.elf, '-s', '-j', section) if found else ''
    table = args.handlers or '.irq_handlers'
    has_table = re.search(rf'\s{re.escape(table)}\s', sections)
    if args.handlers and not has_table:
        print(f'isr_check: {args.elf}: no section {table} (--handlers); arm-none-eabi-objdump -h lists the sections',
              file=sys.stderr)
        sys.exit(2)
    handlers = objdump(args.elf, '-s', '-j', table) if has_table else ''
    try:
        lines, bad, _ = analyse(disasm, vectors, args.callback, args.boxing, section, handlers, args.strict)
    except ValueError as e:
        print(f'isr_check: {args.elf}: {e}', file=sys.stderr)
        sys.exit(2)
    print('\n'.join(lines))
    sys.exit(1 if bad else 0)


if __name__ == '__main__':
    main()
