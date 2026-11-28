# Copyright 2026 the kmicro authors (NOTICE).
# SPDX-License-Identifier: Apache-2.0
"""Differential test: the same Kotlin program on the official runtime (built for this computer) and on kmicro
(Cortex-M, QEMU). The outputs must be byte-identical.

usage: python tools/difftest.py [NAME ...] [--cpu CORE] [--stress] [--size]

    NAME      a program in tests/diff (d_strings, d_collections ...). Default: every tests/diff/d_*.kt except the
              d_known_* ones, which show what kmicro does not support yet and run only when named
    --cpu     the core of the kmicro side (toolchain/paths.py CORES; default cortex-m4f); each core has its own
              build folder, build/diff-<core>. The host side is the same for every core and is built once, in
              build/diff/host
    --stress  the kmicro side collects garbage at every allocation (KM_GC_STRESS)
    --size    the kmicro side is built for size, as tools/kbuild.py --size does

The kmicro side is built the way tools/kbuild.py builds a program (toolchain/kn.py build(), with --single-core) and
linked by tools/qbuild.py with the runtime's default 16 KB heap. The host side is built by kotlinc-native for this
computer (mingw_x64, linux_x64, linux_arm64, macos_x64 or macos_arm64).

A program can declare, each on a comment line of its own:

    // difftest: heap BYTES -- reason     a bigger kmicro heap
    // difftest: large -- reason          allowed to exceed the STM32L431 (256 KB of flash, 64 KB of RAM): linked
                                          with qbuild --large
    // difftest: ulp N -- reason          floating-point numbers in the output may differ by N units in the last
                                          place: of a Float where the program prints an `f` after the number
                                          ("${sin(x)}f"), of a Double elsewhere. Integers must be equal
    // difftest: frame -- reason          allowed to have a stack frame larger than the 4 KB stack guard, or of a
                                          size the function computes
    // difftest: uncaught -- reason       ends with an uncaught exception: the report that the runtime prints is
                                          compared too (the host's standard error after its standard output), without
                                          its lines of stack frames ("at 0x08001234", "... and N more common stack
                                          frames skipped"), which differ between the targets. Only the report loses
                                          lines: what the program printed before it is compared whole. The host
                                          program must not exit with 0 and the kmicro program must stop with "kmicro
                                          panic: uncaught Kotlin exception" (exit 98); that line is taken off

Each line of the report shows SAME, DIFF, OVER (same output, but the image does not fit the STM32L431), FRAME (same
output, but a function of the image has a stack frame larger than the stack guard, which it could step over without a
fault: tools/frames.py) or ERROR (the program could not be built or run), with the image size and the heap's peak and
live bytes at the end of the run.
"""
import argparse
import difflib
import math
import platform
import re
import struct
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'toolchain'))
import kn  # noqa: E402
import paths  # noqa: E402
sys.path.insert(0, str(ROOT / 'tools'))
import frames  # noqa: E402
import qbuild  # noqa: E402

OUT = ROOT / 'build/diff'
HOST = OUT / 'host'                             # the host side does not depend on --cpu: one build for every core
DIFF = ROOT / 'tests/diff'
FLASH, RAM = 256 * 1024, 64 * 1024              # the STM32L431
STATS = re.compile(rb'kmicro-difftest: heap (\d+) peak (\d+) live (\d+)\n\Z')   # driver.c's last line
NUMBER = re.compile(r'-?(?:\d+(?:\.\d+)?(?:E-?\d+)?|Infinity)|NaN')
INTEGER = re.compile(r'-?\d+')
FLOAT_MARK = re.compile(r'f(?!\w)')                # after a number: the program says that it printed a Float
REPORT = b'Uncaught Kotlin exception:'             # where the report of either runtime starts
# A frame line of the report. kmicro prints an address ("at 0x08001234"); the stock runtime a number, the module, the
# address (without 0x on Windows) and the function ("at 0   d_x.kexe   0x41a3f1   kfun:#main(){} + 97"). Another
# line that begins with "at " is text of the program: a line of an exception's message. kmicro's line under a trace
# that it cut ("... more frames left out (KM_TRACE_MAX is 12)") goes too: the stock runtime keeps every frame.
FRAME = re.compile(rb'^[ \t]*(?:at (?:0x[0-9a-f]{8}|\d+ +\S+ +(?:0x)?[0-9a-fA-F]{6,} .*)'
                   rb'|\.\.\. and \d+ more common stack frames skipped'
                   rb'|\.\.\. more frames left out \(KM_TRACE_MAX is \d+\))\r?\n', re.M)
PANIC = b'kmicro panic: uncaught Kotlin exception\n'    # eh.c's last line after the report
VALUE, FLAG = {'heap', 'ulp'}, {'large', 'frame', 'uncaught'}   # the directives with a number and those without


class Failure(Exception):
    pass


def host_target():
    system, arm = platform.system(), platform.machine().lower() in ('arm64', 'aarch64')
    target = {'Windows': 'mingw_x64', 'Linux': 'linux_arm64' if arm else 'linux_x64',
              'Darwin': 'macos_arm64' if arm else 'macos_x64'}.get(system)
    if not target:
        sys.exit(f'difftest: no Kotlin/Native host target for {system} {platform.machine()}')
    return target


def directives(src):
    """The `// difftest: ...` lines of a program: {'heap': 32768, 'large': True, 'ulp': 2, 'frame': True}; also
    'uncaught': True."""
    d = {}
    for line in src.read_text(encoding='utf-8').splitlines():
        m = re.match(r'\s*//\s*difftest:\s*(\w+)\s*(\d*)', line)
        if m:
            if m.group(1) not in VALUE | FLAG or (m.group(1) in FLAG) != (m.group(2) == ''):
                raise Failure(f'bad directive: {line.strip()}')
            d[m.group(1)] = int(m.group(2)) if m.group(2) else True
    return d


def kotlinc(args, where):
    """kotlinc-native with an argument file: UTF-8, every argument quoted (paths with spaces or non-ASCII letters)."""
    where.mkdir(parents=True, exist_ok=True)
    quoted = ['"' + str(a).replace('\\', '\\\\').replace('"', '\\"') + '"' for a in args]
    (where / 'args.txt').write_text('\n'.join(quoted) + '\n', encoding='utf-8')
    r = paths.run_kn('kotlinc-native', ['@' + (where / 'args.txt').as_posix()])
    if r.returncode != 0:
        raise Failure('kotlinc-native failed (host)\n' + (r.stdout + r.stderr)[-2000:])


def exit_code(rc):
    return f'0x{rc & 0xffffffff:08X}' if rc < 0 or rc > 255 else str(rc)


def frameless(out):
    """The output of a program that ends with the report of an exception, without the stack frame lines of the
    report. What comes before the report stays as it is."""
    start = out.find(REPORT)
    return out if start < 0 else out[:start] + FRAME.sub(b'', out[start:])


def host(name, src, uncaught=False):
    d = HOST / name
    exe = d / (name + ('.exe' if paths.WINDOWS else '.kexe'))   # what kotlinc-native -p program writes
    args = [src.as_posix(), '-target', host_target(), '-p', 'program', '-opt', '-o', (d / name).as_posix()]
    # Built again when the arguments, the compiler or the source changed, as kn.compile_ir keeps the kmicro side:
    # the reference must come from the stock runtime of the compiler that built the kmicro side.
    key = '\n'.join(['[arguments]', *args, '[compiler]', *kn._compiler_key(), '[inputs]', *kn._stamps([src])])
    if not exe.exists() or not kn._up_to_date(d / 'key.txt', key):
        kotlinc(args, d)
        (d / 'key.txt').write_text(key, encoding='utf-8')
    r = subprocess.run([str(exe)], capture_output=True, timeout=300)  # the runtime writes UTF-8 bytes (::write)
    if uncaught:
        if r.returncode == 0:
            raise Failure('host program exited with 0, and `// difftest: uncaught` says that it ends with an '
                          'uncaught exception')
        return frameless((r.stdout + r.stderr).replace(b'\r\n', b'\n'))
    if r.returncode != 0:
        raise Failure(f'host program exited with {exit_code(r.returncode)} (the reference output would be cut '
                      f'short); its output ends with: {r.stdout[-200:].decode("utf-8", "replace")!r}')
    return r.stdout.replace(b'\r\n', b'\n')


def kmicro(name, src, opts, stress, size):
    d = OUT / 'kmicro' / (name + ('-size' if size else ''))
    objs = kn.build([src], d, size=size)
    if re.search(r'load atomic i32, ptr @"state_global', (d / 'm4.ll').read_text(encoding='utf-8')):
        raise Failure('m4.ll still checks file initialisation with atomic loads: not built with --single-core')
    elf = d / (name + ('-stress' if stress else '') + '.elf')
    defs = [*(['-D', f'KM_HEAP_BYTES={opts["heap"]}'] if 'heap' in opts else []),
            *(['-D', 'KM_GC_STRESS=1'] if stress else []), *(['--large'] if opts.get('large') else [])]
    r = subprocess.run([sys.executable, ROOT / 'tools/qbuild.py', elf, DIFF / 'driver.c', *objs, *defs],
                       capture_output=True, encoding='utf-8', errors='replace')
    if r.returncode != 0:
        raise Failure('qbuild failed\n' + (r.stdout + r.stderr)[-2000:])
    notes = [l for l in r.stdout.splitlines() if l.startswith('qbuild: warning')]
    m = re.search(r' text (\d+)\s+data (\d+)\s+bss (\d+)', r.stdout)
    text, data, bss = map(int, m.groups())
    frame = None if opts.get('frame') else frames.over_guard(elf)
    timeout = 3000 if stress else 300                # stress collects before every allocation: legitimately slow
    try:
        # in the image's folder, with its bare name: on Windows QEMU opens files through the ANSI code page
        machine = qbuild.qemu_machine(qbuild.DEFAULT_TARGET.get(paths.cpu(), 'l475'))
        q = subprocess.run([str(paths.qemu_system_arm().resolve()), *machine, '-nographic',
                            '-semihosting-config', 'enable=on,target=native', '-kernel', elf.name, '-serial', 'none',
                            '-monitor', 'none'], capture_output=True, timeout=timeout, cwd=elf.parent)
    except subprocess.TimeoutExpired:
        raise Failure(f'QEMU timed out after {timeout} s') from None
    out = q.stderr.replace(b'\r\n', b'\n')           # QEMU writes semihosting output to stderr
    stats = STATS.search(out)
    if stats:
        out = out[:stats.start()]
    if opts.get('uncaught') and out.endswith(PANIC):
        out = frameless(out[:-len(PANIC)])
    return out, q.returncode, notes, (text + data, data + bss), frame, stats and tuple(map(int, stats.groups()))


def place(text, fmt):
    """Where the number lies among the Floats (fmt '<f') or the Doubles ('<d'), counted from zero: the next larger
    number of the type is one more, and -0.0 is 0 like 0.0. None when the type has no such number (1.0E300 as a
    Float). The printed digits are the shortest that read back as the number, up to half a unit away from it, so
    the numbers are counted and not their digits subtracted."""
    try:
        packed = struct.pack(fmt, float(text))
    except OverflowError:
        return None
    bits, sign = int.from_bytes(packed, 'little'), 1 << (8 * len(packed) - 1)
    return sign - bits if bits & sign else bits


def close(golden, got, ulps):
    """Equal text, and floating-point numbers at most `ulps` units in the last place apart: of a Float when the
    text goes on with the mark `f` ("0.84147096f"), of a Double otherwise. What a number is cannot be told from its
    digits: the Double 2.5 prints as short as a Float. Integers (no `.`, no `E`) must be equal."""
    a, b = golden.decode('utf-8', 'replace'), got.decode('utf-8', 'replace')
    if NUMBER.split(a) != NUMBER.split(b):
        return False
    for mx, my in zip(NUMBER.finditer(a), NUMBER.finditer(b)):
        x, y = mx.group(0), my.group(0)
        if x == y:
            continue
        if INTEGER.fullmatch(x) or INTEGER.fullmatch(y):
            return False
        if not (math.isfinite(float(x)) and math.isfinite(float(y))):
            return False
        fmt = '<f' if FLOAT_MARK.match(a, mx.end()) else '<d'     # the text after the number is the same on both sides
        px, py = place(x, fmt), place(y, fmt)
        if px is None or py is None or abs(px - py) > ulps:
            return False
    return True


def kb(n):
    return f'{n / 1024:.1f} KB'


def main():
    sys.stdout.reconfigure(encoding='utf-8', errors='replace', line_buffering=True)
    ap = argparse.ArgumentParser(usage='python tools/difftest.py [NAME ...] [--cpu CORE] [--stress] [--size]', description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('names', nargs='*', help=argparse.SUPPRESS)
    ap.add_argument('--cpu', choices=sorted(paths.CORES), help=argparse.SUPPRESS)
    ap.add_argument('--stress', action='store_true', help=argparse.SUPPRESS)
    ap.add_argument('--size', action='store_true', help=argparse.SUPPRESS)
    args = ap.parse_args()
    global OUT
    if paths.select_cpu(args.cpu) != paths.DEFAULT_CPU:
        OUT = ROOT / f'build/diff-{paths.cpu()}'
    available = sorted(p.stem for p in DIFF.glob('d_*.kt'))
    unknown = [n for n in args.names if n not in available]
    if unknown:
        ap.error(f'no such program: {", ".join(unknown)} (tests/diff has: {" ".join(available)})')
    names = args.names or [n for n in available if not n.startswith('d_known_')]
    bad = 0
    for name in names:
        src = DIFF / (name + '.kt')
        try:
            opts = directives(src)
            golden = host(name, src, opts.get('uncaught'))
            got, rc, notes, (flash, ram), frame, stats = kmicro(name, src, opts, args.stress, args.size)
        except (Exception, SystemExit) as e:          # noqa: BLE001 - kn.py stops with SystemExit; report, go on
            first, *rest = str(e).strip().splitlines() or ['']
            print(f'ERROR {name}: {first}')
            for line in rest[-12:]:
                print('      ' + line)
            bad += 1
            continue
        same = rc == (98 if opts.get('uncaught') else 0) and (
            got == golden or 'ulp' in opts and close(golden, got, opts['ulp']))
        fits = flash <= FLASH and ram <= RAM
        status = 'DIFF' if not same else 'OVER' if not (fits or opts.get('large')) else 'FRAME' if frame else 'SAME'
        heap = f'  heap {stats[0]}: peak {stats[1]} live {stats[2]}' if stats else ''
        exact = '' if got == golden or not same else f'  (within {opts["ulp"]} ulp)'
        lines = golden.count(b'\n')
        print(f'{status:5s} {name}  ({len(golden)} bytes, {lines} lines, qemu exit {rc})'
              f'  flash {kb(flash)}  RAM {kb(ram)}{heap}{exact}')
        for n in notes:
            print('      ' + n)
        if status == 'OVER':
            print('      the image does not fit the STM32L431 (256 KB flash, 64 KB RAM): shrink it, or say '
                  '`// difftest: large -- reason` in the program')
        if frame:
            print(f'      {frame}: shrink it, or say `// difftest: frame -- reason` in the program')
        if status != 'SAME':
            bad += 1
        if not same:
            for line in list(difflib.unified_diff(golden.decode('utf-8', 'replace').splitlines(),
                                                  got.decode('utf-8', 'replace').splitlines(),
                                                  'official runtime (host)', f'kmicro ({paths.cpu()})', lineterm='',
                                                  n=0))[:30]:
                print('      ' + line)
        (OUT / f'{name}.golden.txt').write_bytes(golden)
        (OUT / f'{name}.kmicro.txt').write_bytes(got)
    print(f'{len(names) - bad} same, {bad} different')
    sys.exit(1 if bad else 0)


if __name__ == '__main__':
    main()
