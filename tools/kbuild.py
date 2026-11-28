# Copyright 2026 the kmicro authors (NOTICE).
# SPDX-License-Identifier: Apache-2.0
"""Kotlin sources -> Cortex-M objects to link with the kmicro runtime (toolchain/kn.py build()).

usage: python tools/kbuild.py <outdir> <file.kt or folder>... [options]      (--help lists the options)

Prints the objects: <outdir>/k.o, plus <outdir>/bridges.o when the program calls C through cinterop. Link them with
runtime/*.c, runtime/*.cpp, runtime/dtoa/*.cpp and your C code; tools/qbuild.py does that for the QEMU target.
Compiler warnings and progress go to stderr.

A program with a `fun main()` needs no C code of its own: link targets/common/kotlin_main.c, which calls it.
    python tools/kbuild.py build/app app.kt
    python tools/qbuild.py build/app/app.elf targets/common/kotlin_main.c build/app/k.o --run
"""
import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'toolchain'))
import kn  # noqa: E402
import paths  # noqa: E402

VALUE_OPTIONS = ('--kotlinc',)            # their value starts with '-': `--kotlinc -ea` is read as `--kotlinc=-ea`
# The kotlinc-native options whose value is the next word (kotlinc-native -help). Typed as for kotlinc-native they are
# misread: the value is taken for a Kotlin source, and argparse reads `-language-version` as `-l anguage-version`.
KOTLINC_VALUE_OPTIONS = ('-api-version', '-e', '-entry', '-friend-modules', '-ib', '-include-binary', '-kotlin-home',
                         '-l', '-language-version', '-library', '-linker-option', '-linker-options', '-manifest',
                         '-memory-model', '-module-name', '-native-library', '-nl', '-o', '-opt-in', '-output', '-p',
                         '-P', '-produce', '-target')


class Parser(argparse.ArgumentParser):
    def error(self, message):                  # one line, without the usage block (--help shows it)
        self.exit(2, f'{self.prog}: error: {message}\n')


def parser():
    p = Parser(prog='kbuild.py', description=__doc__.split('\n\n')[0], allow_abbrev=False,
               formatter_class=argparse.RawDescriptionHelpFormatter,
               epilog='Examples:\n'
                      '  python tools/kbuild.py build/app app.kt           (fun main(): run it with '
                      'targets/common/kotlin_main.c)\n'
                      '  python tools/kbuild.py build/app app.kt --c-api app.h --package app')
    p.add_argument('outdir', type=Path, help='build folder (k.o, the saved IR, ...)')
    p.add_argument('sources', nargs='+', type=Path, metavar='source', help='Kotlin file, or a folder of .kt files')
    p.add_argument('-l', dest='libs', action='append', default=[], type=Path, metavar='LIB.klib',
                   help='a klib the sources use (cinterop output); repeatable')
    p.add_argument('--c-api', action='append', default=[], type=Path, metavar='HEADER.h',
                   help='a C header whose prototypes the Kotlin code implements: `int32_t gc_chains(int32_t)` becomes '
                        'a C name for the Kotlin function <package>.gcChains (needs --package); repeatable')
    p.add_argument('--def', dest='defs', action='append', default=[], type=Path, metavar='FILE.def',
                   help='run cinterop on FILE.def (the C functions the Kotlin code calls) and use its klib, '
                        '<outdir>/FILE.klib; the .def folder and -I folders are on the include path; repeatable')
    p.add_argument('-I', dest='include_dirs', action='append', default=[], type=Path, metavar='DIR',
                   help='a folder the C headers include from (for --def and --c-api); repeatable')
    p.add_argument('--package', metavar='NAME', help='the Kotlin package of the --c-api and --init-all functions')
    p.add_argument('--init-all', metavar='NAME',
                   help='generate `void NAME(void)`, which initialises the globals of --package and its sub-packages '
                        '(file-level ones and those of objects); call it at boot, before interrupts are enabled, and '
                        'no interrupt handler runs a first-use initialisation of that code. It also creates the '
                        'objects of the standard library that the program uses for cinterop pointers and native '
                        'memory, unsigned ranges, Random and Duration; the rest of the standard library is still '
                        'created on first use')
    paths.add_cpu_option(p)
    p.add_argument('--size', action='store_true', help='optimise all Kotlin code for size (minsize)')
    p.add_argument('--hot', metavar='REGEX', help='with --size: keep full speed for the functions whose symbol '
                                                  'matches REGEX')
    p.add_argument('--kotlinc', dest='kotlinc_args', action='append', default=[], metavar='ARG',
                   help='pass ARG to kotlinc-native, e.g. --kotlinc -Xbinary=latin1Strings=true or --kotlinc '
                        '-opt-in=kotlin.ExperimentalUnsignedTypes; repeatable, and an option with a value of its '
                        'own takes two: --kotlinc -language-version --kotlinc 2.3')
    p.add_argument('--main', action='store_true',
                   help='require a `fun main()` (an error when there is none); one is found without this flag too '
                        'and gets the C name kmicro_kotlin_main, which targets/common/kotlin_main.c calls')
    p.add_argument('--stack-array-limit', type=int, default=512, metavar='BYTES',
                   help='warn about a function whose local arrays live on the stack and take more than BYTES '
                        '(default 512); Kotlin/Native puts a constant-size array that stays in its function there')
    p.add_argument('--stack-array-error', action='store_true', help='make that warning an error')
    p.add_argument('--kotlin', dest='force', action='store_true',
                   help='recompile even when the saved IR is current')
    return p


def check_kotlinc_values(p, argv):
    """An error for a kotlinc-native option that is typed with its value as for kotlinc-native: without --kotlinc (also
    as one word, -name=value), or with one --kotlinc for the two words."""
    i = 0
    while i < len(argv):
        opt, through = argv[i], False
        if opt == '--kotlinc' and i + 1 < len(argv):
            opt, through, i = argv[i + 1], True, i + 1
        elif opt.startswith('--kotlinc='):
            opt, through = opt[len('--kotlinc='):], True
        i += 1
        # -name=value, one word: argparse reads -language-version=2.3 as kbuild's -l with the klib anguage-version=2.3
        name, equals, given = opt.partition('=')
        if equals and not through and name in KOTLINC_VALUE_OPTIONS and name != '-l':       # -l=x.klib is kbuild's
            if name == '-library':
                p.error(f'unknown option {opt}: kbuild takes a klib with its own -l: -l {given or "LIB.klib"}')
            p.error(f'unknown option {opt} (a kotlinc-native option goes through --kotlinc: --kotlinc {opt})')
        if opt not in KOTLINC_VALUE_OPTIONS or (opt == '-l' and not through):       # -l alone is kbuild's own
            continue
        value = [w for w in argv[i:i + 1] if not w.startswith('-')]
        right = ' '.join(f'--kotlinc {w}' for w in [opt, *value])
        if opt in ('-l', '-library') and (value or not through):
            p.error(f'{"--kotlinc " if through else "unknown option "}{opt}: kbuild takes a klib with its own -l: '
                    + ' '.join(['-l', *(value or ['LIB.klib'])]))
        if not through:
            p.error(f'unknown option {opt} (a kotlinc-native option goes through --kotlinc'
                    f'{", each word through its own" if value else ""}: {right})')
        if value:
            p.error(f'--kotlinc {opt} {value[0]}: each word of a kotlinc-native option goes through its own '
                    f'--kotlinc: {right}')
        if argv[i:i + 1] == ['--kotlinc']:      # the value, passed through its own --kotlinc: it is no option
            i += 2
        elif i < len(argv) and argv[i].startswith('--kotlinc='):
            i += 1


def parse(argv):
    p = parser()
    check_kotlinc_values(p, argv)
    joined, i = [], 0
    while i < len(argv):
        if argv[i] in VALUE_OPTIONS and i + 1 < len(argv):
            joined.append(f'{argv[i]}={argv[i + 1]}')
            i += 2
        else:
            joined.append(argv[i])
            i += 1
    args, rest = p.parse_known_intermixed_args(joined)
    for r in rest:
        if r.startswith('--'):
            p.error(f'unknown option {r}')
        if r.startswith('-'):
            p.error(f'unknown option {r} (a kotlinc-native option goes through --kotlinc: --kotlinc {r})')
        p.error(f'unexpected argument {r}')
    if args.hot and not args.size:
        p.error('--hot needs --size (it chooses the functions that --size leaves at full speed)')
    if (args.c_api or args.init_all) and args.package is None:
        p.error('--c-api and --init-all need --package (the Kotlin package that implements them)')
    for flag, files in (('-l', args.libs), ('--def', args.defs), ('--c-api', args.c_api), ('-I', args.include_dirs)):
        for f in files:
            if not f.exists():
                word = f'{flag}{f}'             # typed as one word, it may be meant as an option: -list-targets
                if flag == '-l' and word in joined and re.fullmatch('-[a-z]+(-[a-z]+)*', word):
                    p.error(f'{flag} {f}: not found ({word} is read as {flag} {f}; a kotlinc-native option goes '
                            f'through --kotlinc: --kotlinc {word})')
                p.error(f'{flag} {f}: not found')
    for s in args.sources:
        if not s.exists():
            p.error(f'{s}: not found')
    return args


def main():
    for stream in (sys.stdout, sys.stderr):      # UTF-8, as qbuild writes: any file name prints, also into a pipe
        stream.reconfigure(encoding='utf-8', errors='replace')
    a = parse(sys.argv[1:])
    paths.select_cpu(a.cpu)
    objs = kn.build(a.sources, a.outdir, libs=a.libs, c_api=a.c_api, package=a.package, init_all=a.init_all,
                    size=a.size, hot=a.hot, force=a.force, kotlinc_args=a.kotlinc_args, include_dirs=a.include_dirs,
                    main=True if a.main else None, defs=a.defs, stack_array_limit=a.stack_array_limit,
                    stack_array_error=a.stack_array_error)
    print('\n'.join(str(o) for o in objs))


if __name__ == '__main__':
    main()
