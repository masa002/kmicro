# Copyright 2026 the kmicro authors (NOTICE).
# SPDX-License-Identifier: Apache-2.0
"""The largest stack frames of a linked image, read from its machine code.

    python tools/frames.py app.elf [--top N] [--limit BYTES] [--allow FUNCTION]

    --top    how many functions to list (default 10)
    --limit  exit 1 when a frame is larger than BYTES, or of a size the function computes (for a build script)
    --allow  a function whose computed size --limit accepts

A frame is what a function takes from the stack: the registers it pushes (push/stmdb, vpush, `str lr, [sp, #-8]!`)
and the space its prologue reserves (sub sp), and a constant it takes later (GCC's alloca() of constant size). It is
the most the function has taken at one time: an argument area that it takes before a call and gives back after it
(clang's `sub sp, #N` ... `add sp, #N` for a large struct passed by value) counts once, not once for every call.
This is counted after linking because LTO inlines functions into their callers and
merges their frames: a Kotlin `fun main()` with a local `IntArray(14000)` shows up as a 56 KB frame of whatever it
was inlined into, often the start code's run_main. kbuild warns about such arrays by function name before linking
(--stack-array-limit); a frame is the stack a call needs, on top of its callers' frames.

A function with a variable-length array or alloca() takes more than its prologue does, by an amount it computes when
it runs. It is listed first, with a `+` after the bytes of its prologue. So is a function with a loop that takes
stack on every pass, as GCC's alloca() of constant size inside a loop does: frames.py follows the branches of each
function and finds an instruction that takes a constant on a way back to itself along which more is taken than
given back. The ways through the table of a `switch` (tbb, tbh, ldr pc) are not followed: an alloca in a loop that
goes through one of its cases is counted for one pass.
"""
import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'toolchain'))
import binutils  # noqa: E402

PROLOGUE = 24                                  # instructions looked at per function
STACK_GUARD = 4096                             # bytes below the stack of the QEMU targets (targets/qemu-l475/*.ld)
READS = ('str', 'cmp', 'cmn', 'tst', 'teq', 'cb')      # instructions that only read their first operand
CONDITIONS = ('eq', 'ne', 'cs', 'hs', 'cc', 'lo', 'mi', 'pl', 'vs', 'vc', 'hi', 'ls', 'ge', 'lt', 'gt', 'le')
BRANCH = re.compile(r'b(%s)?(?:\.[nw])?$' % '|'.join(CONDITIONS))     # b, bne.n, b.w; not bl, bx
# the instructions that can move sp, whose mnemonic can end in a condition (popne, addls)
SP_OPS = {'push', 'pop', 'vpush', 'vpop', 'stmdb', 'stmfd', 'ldmia', 'ldmfd', 'ldm', 'vstmdb', 'vldmia', 'sub', 'subw',
          'add', 'addw', 'mov', 'str', 'ldr', 'strd', 'ldrd', 'bic', 'and'}
LABEL = re.compile(r'^[0-9a-f]+ <(.+)>:$')
INSTRUCTION = re.compile(r'^\s*([0-9a-f]+):\s+(\S+)\s*(.*)$')
# sp moved by a constant (sub sp, #8; addw sp, sp, #2184), which no frame pointer is needed to give back
CONSTANT_STEP, CONSTANT = re.compile(r'(?:add|sub)w?(?:\.w)?$'), re.compile(r'sp,\s*(?:sp,\s*)?#\d+(?:\s|$)')


def reg_count(regs):
    """'{r4, r5, r6, r7, r8, r9, sl, lr}' or '{r4-r11, lr}' or '{d8-d15}' -> number of registers."""
    n = 0
    for r in regs.strip('{} ').split(','):
        a, _, b = r.strip().partition('-')
        n += int(b[1:]) - int(a[1:]) + 1 if b else 1
    return n


class Depth:
    """The stack one function has taken, followed through its code in address order: what each instruction takes and
    gives back, the most taken at one time, and the sum of all it takes, which is the frame when the order of the
    addresses cannot be trusted for the ways the code goes."""

    def __init__(self, name):
        self.name, self.now, self.most, self.total = name, 0, 0, 0
        self.before = 0             # the depth before the instructions that give the frame back ahead of a return
        self.reached = {}           # address -> the most stack a branch to it was seen to carry
        self.start = {}             # address -> the stack taken when the instruction there starts
        self.ended = False          # the code does not go on from the last instruction into the next one
        self.doubtful = False       # a branch back to code that was counted with less, or more given back than taken

    def arrive(self, at):
        """Before the instruction at `at`: the code behind a return or an unconditional branch is reached by a branch
        and has the depth of the branches to it; without one, the depth from before the return gave anything back.
        Where ways meet, the larger depth counts."""
        self.now = self.reached.get(at, self.before) if self.ended else max(self.now, self.reached.get(at, 0))
        self.start[at] = self.now

    def take(self, n):
        """n bytes taken; a negative n gives them back."""
        self.total += max(n, 0)
        self.now += n
        self.most = max(self.most, self.now)
        self.doubtful |= self.now < 0

    def leave(self, op, args, rest, given):
        """After the instruction: what a branch carries, and whether the code goes on into the next instruction.
        given: the instruction gave stack back."""
        kind = branch(op, args)
        if kind:
            to = branch_target(rest, self.name)
            if to in self.start:
                self.doubtful |= self.now > self.start[to]
            elif to is not None:
                self.reached[to] = max(self.reached.get(to, 0), self.now)
            self.ended = kind == 'always'
        elif op.startswith(('pop', 'ldm', 'tb', 'bx', 'rfe', 'eret')) or args.startswith('pc,'):
            self.ended = stops(op, args) == 'always'
        else:
            self.ended = False
        if not (self.ended or given or op.startswith(('pop', 'vpop', 'ldm', 'vldm', 'mov')) or '[sp], #' in args):
            self.before = self.now              # not of an epilogue: add sp, pop, ldm sp!, vpop, mov r8, r2

    def frame(self):
        """The most taken at one time; the sum when the ways could not be followed."""
        return self.total if self.doubtful else self.most


def frames(disasm, dynamic=None):
    """objdump -d text -> {function: the most stack it takes at one time}. dynamic: a set that gets the functions
    that take more by an amount they compute (a variable-length array, alloca, a loop that takes stack on every
    pass)."""
    depth, name, seen, imm, held, last = {}, None, 0, {}, {}, None
    # literal pools: ARMv6-M code loads a frame size that no instruction can hold from one (ldr r7, [pc, #N])
    words = {int(a, 16): int(v, 16)
             for a, v in re.findall(r'^\s*([0-9a-f]+):\s+\.word\s+0x([0-9a-f]+)', disasm, re.M)}
    if dynamic is not None:
        dynamic.update(loops(disasm, words))
    for line in disasm.splitlines():
        m = re.match(r'^[0-9a-f]+ <(.+)>:$', line)
        if m:
            name, seen, imm, held = m.group(1), 0, {}, {}
            depth[name] = d = Depth(name)
            continue
        m = re.match(r'^\s*([0-9a-f]+):\s+(\S+)\s*(.*)$', line)
        if not name or not m or m.group(2).startswith('.'):
            continue                                   # data: a literal pool, the table of a switch
        op, rest = m.group(2), m.group(3)
        args = rest.split('@')[0].split(';')[0].strip()
        d.arrive(int(m.group(1), 16))
        # Stack taken by an amount the function computes, anywhere in it: sp is set from a register that holds sp
        # less something (`sub.w r4, sp, r0; mov sp, r4`, on ARMv6-M `mov r2, sp; subs r4, r2, r0; mov sp, r4`), or a
        # register is taken from sp. A constant that no subtract instruction holds is loaded as a negative number and
        # added: `ldr r0, [pc, #24]; mov r2, sp; adds r0, r2, r0; mov sp, r0`, or `add r0, sp; mov sp, r0`. held: a
        # register -> 'sp' when it is a copy of sp, 'below' when it is sp less something or sp plus a register. The
        # frame pointer is neither: `mov sp, r7` gives the stack back.
        a = [x.strip() for x in args.split(',')]
        if dynamic is not None and len(a) >= 2 and not op.startswith(READS):
            if op.startswith('sub') and a[0] == 'sp':
                if seen >= PROLOGUE and not a[-1].startswith('#'):             # in the prologue: counted below
                    dynamic.add(name)
            elif op.startswith('mov') and a[0] == 'sp':
                if held.get(a[1]) == 'below':
                    dynamic.add(name)
            elif op.startswith('mov') and (a[1] == 'sp' or a[1] in held):
                held[a[0]] = held.get(a[1], 'sp')
            elif op.startswith('sub') and (a[len(a) > 2] == 'sp' or a[len(a) > 2] in held):
                held[a[0]] = 'below'                   # `sub.w r4, sp, r0`, `subs r4, r2, r0`, `subs r4, #8`
            elif (op.startswith('add') and a[0] != 'sp' and not a[-1].startswith('#')
                  and any(x == 'sp' or x in held for x in a[len(a) > 2:])):
                held[a[0]] = 'below'                   # `adds r0, r2, r0`, `add r0, sp`, `add.w r0, sp, r1`
            else:
                held.pop(a[0], None)
        loaded, last = last, None                      # last: (register, word) of a load from a literal pool
        if op == 'ldr' and re.match(r'^(\w+), \[pc, ', args) and '@ (' in rest:
            literal = int(rest.split('@ (')[1].split()[0].rstrip(')'), 16)
            if literal in words:
                last = (args.split(',')[0], words[literal])
        elif loaded and op == 'mov' and args.endswith(', ' + loaded[0]):
            last = (args.split(',')[0], loaded[1])     # GCC -O0: `ldr r3, [pc, #36]; mov ip, r3; add sp, ip`
        # The stack an argument area or a frame takes is given back with `add sp, #N`, or on ARMv6-M with a positive
        # number from the literal pool (`ldr r6, [pc, #16]; add sp, r6`). Registers are pushed and popped anywhere,
        # also after the prologue: __aeabi_ldivmod of ARMv6-M pushes 12 bytes on one way and 16 on the other.
        sp = re.match(r'^sp,\s*(?:sp,\s*)?(?:#(\d+)|(\w+))$', args)
        given = sp and sp.group(1) and op in ('add', 'add.w', 'addw')
        if given:
            d.take(-int(sp.group(1)))
        stacked = sp_change(op, args, None) if '{' in args or '[sp' in args else None
        if isinstance(stacked, int) and (stacked > 0 or plain(op) == re.sub(r'\.(?:[nw]|32|64)$', '', op)):
            d.take(stacked)                            # push, pop, `str lr, [sp, #-4]!`; not a pop under a condition
            given = given or stacked < 0
        if seen >= PROLOGUE:
            # After the prologue only a constant is counted: GCC takes an alloca() of constant size where the call
            # stands (`sub.w sp, sp, #8192`; on ARMv6-M `ldr r3, [pc, #12]; add sp, r3` with -8192 in the pool), and
            # a frame can be set up after more than PROLOGUE instructions.
            if sp and sp.group(1) and op in ('sub', 'sub.w', 'subw'):
                d.take(int(sp.group(1)))
            elif sp and op == 'add' and loaded and loaded[0] == sp.group(2):
                given = loaded[1] < 1 << 31
                d.take((1 << 32) - loaded[1] if not given else -loaded[1])
            d.leave(op, args, rest, given)
            continue
        seen += 1
        if op in ('movw', 'mov.w', 'mov', 'movs') and re.match(r'^(\w+), #(\d+)$', args):
            r, v = re.match(r'^(\w+), #(\d+)$', args).groups()
            imm[r] = int(v)
        elif last:
            imm[last[0]] = last[1]
        elif op == 'add' and re.match(r'^sp,\s*(?:sp,\s*)?(\w+)$', args):
            v = imm.get(re.match(r'^sp,\s*(?:sp,\s*)?(\w+)$', args).group(1), 0)
            given = v < 1 << 31                # add sp, rN with a negative size from a literal pool takes it
            d.take((1 << 32) - v if not given else -v)
        elif op in ('sub', 'sub.w', 'subw') and args.startswith('sp,'):
            m2 = re.match(r'^sp,\s*(?:sp,\s*)?(#(\d+)|(\w+))$', args)
            if m2:
                d.take(int(m2.group(2)) if m2.group(2) else imm.get(m2.group(3), 0))
                if dynamic is not None and m2.group(3) and m2.group(3) not in imm:
                    dynamic.add(name)              # a register with no constant in it
        elif op in ('bl', 'blx'):
            seen = PROLOGUE                    # the prologue ends at the first call; an early return may come
                                               # before it (bxeq lr, cbz), the frame only on the longer path
        d.leave(op, args, rest, given)
    return {name: d.frame() for name, d in depth.items()}


def functions(disasm):
    """objdump -d text -> [(function, [(address, mnemonic, operands)])]. A function's code ends at the next label or
    at a blank line: in an archive the next member starts at address 0 again."""
    out, name, insns = [], None, []
    for line in disasm.splitlines() + ['']:
        m = INSTRUCTION.match(line) if line.startswith(' ') else None
        if m:
            if name is not None:
                insns.append((int(m.group(1), 16), m.group(2), m.group(3)))
            continue
        m = LABEL.match(line)
        if m or not line.strip() or line.startswith('Disassembly'):
            if name is not None and insns:
                out.append((name, insns))
            name, insns = (m.group(1) if m else None), []
    return out


def plain(op):
    """The mnemonic without .n/.w, and without the condition of an instruction that can move sp (popne -> pop)."""
    op = re.sub(r'\.(?:[nw]|32|64)$', '', op)
    return op[:-2] if op[-2:] in CONDITIONS and op[:-2] in SP_OPS else op


def sp_change(op, args, value):
    """What the instruction does to sp: the bytes it takes (a negative number: gives back), 'set' when sp gets a value
    that does not follow from the old one by a constant (`mov sp, r7`), None when sp stays. value: the constant in
    the register of the last operand, when it is known."""
    base = plain(op)
    if '{' in args and (base in ('push', 'pop', 'vpush', 'vpop') or args.startswith('sp!')):
        regs = args[args.index('{'):]
        size = (8 if base[0] == 'v' and 'd' in regs else 4) * reg_count(regs)
        return size if base in ('push', 'vpush', 'stmdb', 'stmfd', 'vstmdb') else -size
    m = re.search(r'\[sp, #(-?\d+)\]!$|\[sp\], #(-?\d+)$', args)
    if m:                                       # a load or store that moves sp: str lr, [sp, #-4]!; ldr pc, [sp], #4
        return -int(m.group(1) or m.group(2))
    if not args.startswith('sp,') or base.startswith(READS) or '{' in args:
        return None                             # sp is read, or is the address of a load or store: ldm sp, {r0, r1}
    m = re.match(r'^sp,\s*(?:sp,\s*)?(?:#(\d+)|(\w+))$', args)
    if m and m.group(1) and base in ('sub', 'subw', 'add', 'addw'):
        return int(m.group(1)) * (1 if base.startswith('sub') else -1)
    if m and m.group(2) and base in ('add', 'sub') and value is not None:
        signed = value - (1 << 32) if value >= 1 << 31 else value
        return signed if base == 'sub' else -signed
    return 'set'


def stops(op, args):
    """'always' when the function's code does not go on behind the instruction: a return, or a jump through a
    register or a table (tbb, tbh: the disassembly does not give the targets); 'conditional' for such an instruction
    with a condition; None for the others."""
    o = re.sub(r'\.[nw]$', '', op)
    if '{' in args and 'pc' in args[args.index('{'):] and o.startswith(('pop', 'ldm')):
        return 'conditional' if o[-2:] in CONDITIONS else 'always'
    if o.startswith(('tbb', 'tbh', 'rfe', 'eret')):    # rfe, eret: the return of an exception handler
        return 'always'
    if o.startswith('bx'):
        return 'conditional' if o[2:] in CONDITIONS else 'always'
    if args.startswith('pc,') and o.startswith(('mov', 'ldr', 'add', 'sub')):
        return 'conditional' if o[3:] in CONDITIONS else 'always'
    return None


def branch(op, args):
    """'always' for a branch that does not go on behind it (b, b.w, ARMv8.1-M's `le <start>`), 'conditional' for one
    that can (bne, cbz; `le lr, <start>` and `letp`, which go back while lr is not 0; `wls lr, rN, <end>` and `wlstp`,
    which go over the loop when rN is 0); None for an instruction that is no branch."""
    b = BRANCH.match(op)
    if b:
        return 'conditional' if b.group(1) else 'always'
    o = op.split('.')[0]
    if o in ('cbz', 'cbnz', 'letp', 'wls', 'wlstp') or o == 'le' and args.startswith('lr,'):
        return 'conditional'
    return 'always' if o == 'le' else None


def written(op, args, a):
    """The registers an instruction writes: its first operand; both of ldrd and umull; the list of a pop or ldm."""
    if op.startswith(('ldrd', 'ldrexd', 'umull', 'smull', 'umlal', 'smlal', 'vmov')):
        return a[:2]
    if op.startswith(('pop', 'ldm')) and '{' in args:
        return re.findall(r'\w+', args[args.index('{'):])
    return a[:1]


def branch_target(rest, name):
    """The address a branch of function `name` goes to, from its operands (`8000010 <f+0xc>`, `r0, 8000010 <f+0xc>`,
    `lr, r2, 8000030 <f+0x30>`); None when it goes to another function. Kotlin names contain '<', '>', '+' and ';':
    the label is all of the text between the first '<' and the last '>', and is the function's name, alone or with an
    offset."""
    m = re.match(r'^(?:\w+, )*([0-9a-f]+) <(.+)>$', rest.strip())
    if m and (m.group(2) == name or m.group(2).startswith(name + '+0x')
              and re.fullmatch(r'[0-9a-f]+', m.group(2)[len(name) + 3:])):
        return int(m.group(1), 16)
    return None


def grows(name, insns, words):
    """Whether a loop of the function takes stack on every pass: an instruction that takes a constant (sub sp, #N;
    add sp, rN with a negative number) lies on a way back to itself along which more is taken than given back. An
    instruction that sets sp anew (mov sp, r7) cuts every way through it. Only a function that sets sp from a register
    somewhere is looked at. One in which sp moves under a condition (subeq sp, sp, #8; addeq sp, #8 in an IT block)
    is not followed, and is reported: that is the safe side. words: the literal pools."""
    if not any(rest.startswith('sp,') and not (CONSTANT_STEP.match(op) and CONSTANT.match(rest))
               for _, op, rest in insns):
        return False                            # sp only moves by constants: nothing gives back an alloca
    n = len(insns)
    index = {at: i for i, (at, _, _) in enumerate(insns)}
    change, cut, succ, takes = [0] * n, set(), [[] for _ in range(n)], []
    value = {}                                  # register -> the constant it holds, followed in address order
    unfollowed = False                          # sp moves under a condition somewhere
    for i, (at, op, rest) in enumerate(insns):
        args = rest.split('@')[0].split(';')[0].strip()
        if op.startswith('.'):                  # data: no instruction goes on into it
            cut.add(i)
            value = {}
            continue
        a = [x.strip() for x in args.split(',')]
        e = sp_change(op, args, value.get(a[-1]))
        literal = re.search(r'@ \(?([0-9a-f]+)[ )]', rest)
        if re.match(r'ldr(\.[nw])?$', op) and a[1:2] == ['[pc'] and literal and int(literal.group(1), 16) in words:
            value[a[0]] = words[int(literal.group(1), 16)]
        elif re.match(r'mov[ws]?(\.w)?$', op) and re.match(r'^\w+, #\d+$', args):
            value[a[0]] = int(args.split('#')[1])
        elif op == 'mov' and len(a) == 2 and a[1] in value:
            value[a[0]] = value[a[1]]
        elif op.startswith('bl') and not BRANCH.match(op):
            value = {r: v for r, v in value.items() if r not in ('r0', 'r1', 'r2', 'r3', 'ip', 'r12', 'lr')}
        elif not (op.startswith(('str', 'cmp', 'cmn', 'tst', 'teq', 'cb', 'push', 'it', 'bx')) or BRANCH.match(op)):
            for r in written(op, args, a):
                value.pop(r, None)
        end = stops(op, args)
        if e is not None and plain(op) != re.sub(r'\.(?:[nw]|32|64)$', '', op) and not end:
            unfollowed = True                   # sp moves under a condition
        if e == 'set':
            cut.add(i)
        elif e and not end:
            change[i] = e
            if e > 0 and args.startswith('sp,'):
                takes.append(i)
        to, kind = branch_target(rest, name), branch(op, args)
        if op == 'bl' and to is not None and to != insns[0][0]:
            kind = 'always'                     # Thumb-1's far branch inside the function, bl <f+0x..>: no call
        nxt, there = [i + 1] if i + 1 < n else [], [index[to]] if to in index else []
        if end:
            succ[i] = nxt if end == 'conditional' else []
        elif kind:
            succ[i] = (nxt if kind == 'conditional' else []) + there
        else:
            succ[i] = nxt
    if not any(insns[i][1][0] != '.' for i in cut):
        return False                            # no frame pointer to give the stack back from: no alloca
    if unfollowed:
        return True
    succ = [[j for j in s if j not in cut] for s in succ]
    pred = [[] for _ in range(n)]
    for i, s in enumerate(succ):
        for j in s:
            pred[j].append(i)

    def reach(start, edges):
        seen, todo = set(), list(edges[start])
        while todo:
            i = todo.pop()
            if i not in seen:
                seen.add(i)
                todo.extend(edges[i])
        return seen

    entry = reach(0, succ) | {0}
    for t in takes:
        loop = reach(t, succ) & reach(t, pred) if t in entry else set()
        depth, todo = {t: 0}, [t] if t in loop else []
        while todo:                             # the stack taken since t, along the ways of the loop
            u = todo.pop()
            for v in succ[u]:
                if v in loop and v not in depth:
                    depth[v] = depth[u] + change[u]
                    todo.append(v)
                elif v in loop and depth[v] != depth[u] + change[u]:
                    return True                 # two ways to v take different amounts: one way round takes more
    return False


def loops(disasm, words):
    """The functions with a loop that takes stack on every pass, as GCC's alloca() of constant size in a loop does.
    A call is taken to return, also one of a function that cannot return: what follows it is then counted as a way
    on, which can only add a loop to the report, never take one out of it. words: the literal pools."""
    return {name for name, insns in functions(disasm) if grows(name, insns, words)}


def of_image(elf):
    """([(function, bytes)], the functions that take more by an amount they compute) for a linked image; those
    functions first, then the largest frame first."""
    r = binutils.run('objdump', elf, '-d', '--no-show-raw-insn')
    if r.returncode != 0:
        sys.exit(f'frames.py: objdump failed: {r.stderr.strip()[:500]}')
    dynamic = set()
    f = frames(r.stdout, dynamic)
    if all(name.startswith('.') for name in f):   # a stripped image: the code of a section under its name, `<.text>:`
        sys.exit(f'frames.py: {Path(elf).name} has no function symbols: its functions cannot be told apart')
    return sorted(f.items(), key=lambda kv: (kv[0] not in dynamic, -kv[1])), dynamic


def over_guard(elf):
    """What run_all and difftest report for an image with a frame larger than the stack guard, or of a size the
    function computes; None without one."""
    f, dynamic = of_image(elf)
    name, size = max(f, key=lambda kv: kv[1])
    if size > STACK_GUARD:
        return (f'{name} has a stack frame of {size} bytes, larger than the {STACK_GUARD}-byte stack guard of '
                f'qemu-l475, which it could step over without a fault')
    if dynamic:
        return (f'{f[0][0]} has a stack frame of a size it computes (a variable-length array or alloca), which could '
                f'step over the {STACK_GUARD}-byte stack guard of qemu-l475 without a fault')
    return None


def main():
    p = argparse.ArgumentParser(prog='frames.py', description=__doc__.split('\n\n')[0])
    p.add_argument('elf', type=Path, help='the linked image (qbuild output or your board build)')
    p.add_argument('--top', type=int, default=10, metavar='N', help='how many functions to list (default 10)')
    p.add_argument('--limit', type=int, metavar='BYTES',
                   help='exit 1 when a frame is larger than BYTES, or of a size the function computes')
    p.add_argument('--allow', action='append', default=[], metavar='FUNCTION',
                   help='a function with a variable-length array or alloca that --limit accepts (may be repeated)')
    a = p.parse_args()
    if not a.elf.exists():
        p.error(f'{a.elf}: not found')
    f, dynamic = of_image(a.elf)
    print(f'largest stack frames of {a.elf.name} (bytes a call takes, LTO-merged):')
    for name, size in f[:a.top]:
        print(f'{size:8d}{"+" if name in dynamic else " "} {name}')
    if dynamic & {name for name, _ in f[:a.top]}:
        print('       +: and what the function computes when it runs (a variable-length array or alloca)')
    if a.limit is None:
        return
    name, size = max(f, key=lambda kv: kv[1])
    if size > a.limit:
        sys.exit(f'frames.py: {name} takes {size} bytes of stack, more than --limit {a.limit}')
    for name in sorted(dynamic - set(a.allow)):
        sys.exit(f'frames.py: {name} takes stack of a size it computes (a variable-length array or alloca), which '
                 f'--limit cannot check; --allow {name} accepts it')


if __name__ == '__main__':
    main()
