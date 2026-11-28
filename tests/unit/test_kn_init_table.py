# Copyright 2026 the kmicro authors (NOTICE).
# SPDX-License-Identifier: Apache-2.0
"""toolchain/kn.py --init-all: the table in the section km_init, linked as a board links it (ld.lld, --gc-sections,
LTO). A module in the shape kotlinc-native writes, with four objects of the standard-library list and the
kt_init_all() that add_init_all() makes for it, and a C main that uses two of the objects, are linked with linker
scripts of the shapes boards have (skipped without the LLVM of Kotlin/Native and the xPack GCC):

- the section left to the linker, as the scripts of this repository do: the entries of the two objects the program
  uses lie between its ends;
- the section taken into another output section (`*(km_init)` in .text): the link fails and names the ends of the
  table, which the linker does not define then;
- the vector table in a memory region of its own: in this module, which has no unwind tables, the linker puts the
  section behind the vector table, into that region, and the link fails naming the section;
- an output section km_init of its own, in both scripts: the link works;
- a main that does not call kt_init_all(): the link works.

python -m unittest discover -s tests/unit
"""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'toolchain'))
import binutils  # noqa: E402
import kn  # noqa: E402
import paths  # noqa: E402

HAVE_TOOLS = all(paths._find(t.env, t.patterns, t.what) for t in (paths.llvm, paths.arm_gcc))

# The objects of the list in the module; main.c makes the first use of the first two only.
OBJECTS = ['kotlin.native.internal.NativePtr', 'kotlin.ranges.UIntRange', 'kotlin.random.Random',
           'kotlinx.cinterop.IntVarOf']
USED = ['kotlin.native.internal.NativePtr', 'kotlin.ranges.UIntRange']


def module():
    """The objects' states, initialisers and first-use calls (use_a .. use_d), in the shape kotlinc-native writes
    them, and the kt_init_all() of package app that add_init_all() makes for them."""
    lines = ['@made = global i32 0', 'declare void @CallInitGlobalPossiblyLock(ptr, ptr)',
             'define void @"kfun:app#main(){}"() {', '  ret void', '}']
    for i, name in enumerate(OBJECTS):
        lines += [f'@"state_global${name}" = internal global i32 0',
                  f'define internal void @"kfun:{name}.$init_global#internal"() {{', '  %v = load i32, ptr @made',
                  f'  %w = or i32 %v, {1 << i}', '  store i32 %w, ptr @made', '  ret void', '}',
                  f'define void @use_{"abcd"[i]}() {{',
                  f'  call void @CallInitGlobalPossiblyLock(ptr noundef @"state_global${name}", '
                  f'ptr noundef @"kfun:{name}.$init_global#internal")', '  ret void', '}']
    text = '\n'.join(lines) + '\n'
    return text + '\n'.join(kn.add_init_all(text, 'app')) + '\n'


MAIN = '''#include <stdint.h>
extern int made;
void kt_init_all(void);
void use_a(void);
void use_b(void);
void CallInitGlobalPossiblyLock(int *state, void (*init)(void))
{
    if (*state != 2) { *state = 1; init(); *state = 2; }
}
int main(void)
{
#ifndef NO_INIT_ALL
    kt_init_all();
#endif
    use_a();
    use_b();
    return made;
}
extern uint32_t _estack;
void Reset_Handler(void) { main(); for (;;) { } }
__attribute__((section(".isr_vector"), used)) const void *const vectors[16] = { &_estack, Reset_Handler };
'''

LEFT = '''MEMORY { FLASH (rx) : ORIGIN = 0x08000000, LENGTH = 256K
         RAM (rwx) : ORIGIN = 0x20000000, LENGTH = 64K }
ENTRY(Reset_Handler)
_estack = ORIGIN(RAM) + LENGTH(RAM);
SECTIONS
{
  .isr_vector : { KEEP(*(.isr_vector)) } > FLASH
%s  .text : { *(.text .text.*) *(.rodata .rodata.*)%s } > FLASH
  .ARM.exidx : { *(.ARM.exidx*) } > FLASH
  .data : { *(.data .data.*) } > RAM AT > FLASH
  .bss (NOLOAD) : { *(.bss .bss.* COMMON) } > RAM
}
'''
# the vector table in a region of its own, exactly as long as the table (the scripts of NXP's parts do that)
REGION = '''MEMORY { m_interrupts (rx) : ORIGIN = 0x00000000, LENGTH = 0x40
         m_text (rx) : ORIGIN = 0x00000400, LENGTH = 255K
         RAM (rwx) : ORIGIN = 0x20000000, LENGTH = 64K }
ENTRY(Reset_Handler)
_estack = ORIGIN(RAM) + LENGTH(RAM);
SECTIONS
{
  .isr_vector : { KEEP(*(.isr_vector)) } > m_interrupts
%s  .text : { *(.text .text.*) *(.rodata .rodata.*) } > m_text
  .ARM.exidx : { *(.ARM.exidx*) } > m_text
  .data : { *(.data .data.*) } > RAM AT > m_text
  .bss (NOLOAD) : { *(.bss .bss.* COMMON) } > RAM
}
'''


@unittest.skipUnless(HAVE_TOOLS, 'needs LLVM and arm-none-eabi-gcc (python toolchain/paths.py)')
class InitTableLink(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.d = Path(cls.tmp.name)
        flags = [str(f) for f in paths.target_flags()]
        (cls.d / 'k.ll').write_text(module(), encoding='utf-8', newline='\n')
        (cls.d / 'main.c').write_text(MAIN, encoding='utf-8', newline='\n')
        for src, obj, more in (('k.ll', 'k.o', ['-x', 'ir']), ('main.c', 'main.o', []),
                               ('main.c', 'main_without.o', ['-DNO_INIT_ALL'])):
            subprocess.run([str(paths.clang()), *flags, '-O2', '-flto', '-ffunction-sections', '-fdata-sections',
                            *more, '-c', str(cls.d / src), '-o', str(cls.d / obj)], check=True)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def link(self, name, script, main='main.o'):
        """ld.lld with the script: (exit code, its messages, {symbol: address} of the image's km_init symbols)."""
        (self.d / f'{name}.ld').write_text(script, encoding='utf-8', newline='\n')
        elf = self.d / f'{name}.elf'
        r = subprocess.run([str(paths.ld_lld()), '-T', str(self.d / f'{name}.ld'), '--gc-sections', '--lto-O2',
                            '-o', str(elf), str(self.d / main), str(self.d / 'k.o')], capture_output=True,
                           text=True)
        if r.returncode != 0:
            return r.returncode, r.stderr, {}
        syms = {}
        for line in binutils.output('nm', elf).splitlines():
            fields = line.split()
            if len(fields) == 3 and 'km_init' in fields[2]:
                syms[fields[2]] = int(fields[0], 16)
        return 0, r.stderr, syms

    def table(self, syms):
        """The objects whose entries lie between the ends of the table."""
        start, stop = syms['__start_km_init'], syms['__stop_km_init']
        return sorted(s.split('$', 1)[1] for s, a in syms.items() if s.startswith('km_init$') and start <= a < stop)

    def test_left_to_the_linker(self):
        rc, err, syms = self.link('left', LEFT % ('', ''))
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.table(syms), USED)

    def test_taken_into_another_output_section(self):
        rc, err, _ = self.link('merged', LEFT % ('', ' *(km_init)'))
        self.assertNotEqual(rc, 0)
        self.assertIn('undefined hidden symbol: __start_km_init', err)

    def test_vector_table_in_a_region_of_its_own(self):
        rc, err, _ = self.link('region', REGION % '')
        self.assertNotEqual(rc, 0)
        self.assertIn("section 'km_init' will not fit in region 'm_interrupts'", err)

    def test_an_output_section_of_its_own(self):
        for name, script in (('named', LEFT % ('  km_init : { *(km_init) } > FLASH\n', '')),
                             ('region_named', REGION % '  km_init : { *(km_init) } > m_text\n')):
            with self.subTest(name):
                rc, err, syms = self.link(name, script)
                self.assertEqual(rc, 0, err)
                self.assertEqual(self.table(syms), USED)

    def test_not_called(self):
        # a program that has the generated function and does not call it (the selftest built with --init-all)
        rc, err, _ = self.link('without', LEFT % ('', ''), main='main_without.o')
        self.assertEqual(rc, 0, err)


if __name__ == '__main__':
    unittest.main()
