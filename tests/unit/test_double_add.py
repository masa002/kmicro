# Copyright 2026 the kmicro authors (NOTICE).
# SPDX-License-Identifier: Apache-2.0
"""runtime/dadd.c against libgcc, for every core of toolchain/paths.py: where the compiler calls a function for a
Double sum, the runtime defines it, and no member of the core's libgcc that defines one of the runtime's functions
has another one besides. Such a member would be linked for that other one and bring its own Double addition with it,
which is the routine runtime/dadd.c replaces. Where the core adds Doubles with its FPU, the file defines nothing.
Nothing runs here: the test reads the symbols (skipped when LLVM or arm-none-eabi-gcc is not installed). The results
are tested on QEMU (tests/run_all.py double_add double_sweep).

python -m unittest discover -s tests/unit
"""
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'toolchain'))
import binutils  # noqa: E402
import paths  # noqa: E402

HAVE_TOOLS = all(paths._find(t.env, t.patterns, t.what) for t in (paths.llvm, paths.arm_gcc))
PROBE = 'double probe_add(double a, double b) { return a + b; }\n'


def core(cpu):
    return mock.patch.dict(os.environ, {'KMICRO_CPU': cpu})


@unittest.skipUnless(HAVE_TOOLS, 'needs LLVM and arm-none-eabi-gcc (python toolchain/paths.py)')
class DoubleAdd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name)
        (cls.dir / 'probe.c').write_text(PROBE, encoding='utf-8')
        cls.libs = {}                                   # libgcc.a -> members(), for the cores that share one

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def symbols(self, cpu, source):
        """(defined, undefined) global symbols of `source` compiled for the core, as qbuild compiles the runtime
        but without LTO."""
        obj = self.dir / f'{cpu}-{source.stem}.o'
        with core(cpu):
            flags = paths.target_flags()
        r = subprocess.run([str(paths.clang()), *flags, '-isystem', str(paths.newlib_include()), '-O2', '-Wall',
                            '-Wextra', '-Werror', '-c', str(source), '-o', str(obj)],
                           capture_output=True, text=True, errors='replace')
        self.assertEqual(r.returncode, 0, f'{cpu} {source}\n{r.stderr}')
        out = binutils.output('nm', obj, '-g')
        return (set(re.findall(r'^[0-9a-f]+ [TW] (\S+)$', out, re.M)),
                set(re.findall(r'^ +U (\S+)$', out, re.M)))

    def members(self, cpu):
        """The global symbols that each member of the core's libgcc.a defines."""
        with core(cpu):
            lib = paths.libgcc()
        if lib in self.libs:
            return self.libs[lib]
        defined = self.libs[lib] = {}
        for line in binutils.output('nm', lib, '-A', '-g', '--defined-only').splitlines():
            _, member, symbol = line.split(':')                         # libgcc.a:member.o:00000000 T name
            defined.setdefault(member, set()).add(symbol.split()[-1])
        return defined

    def test_the_runtime_has_the_double_sums_of_every_core_that_calls_for_them(self):
        software = []
        for cpu, (_, _, multilib) in paths.CORES.items():
            with self.subTest(cpu=cpu):
                ours, _ = self.symbols(cpu, ROOT / 'runtime/dadd.c')
                if '__aeabi_dadd' not in self.symbols(cpu, self.dir / 'probe.c')[1]:
                    self.assertEqual(ours, set(), f'{cpu} adds Doubles with its FPU')
                    continue
                software.append(cpu)
                self.assertLessEqual({'__aeabi_dadd', '__aeabi_dsub', '__aeabi_drsub', '__aeabi_l2d'}, ours)
                for member, names in self.members(cpu).items():
                    if names & ours:
                        self.assertLessEqual(names, ours, f'{multilib}/libgcc.a({member}) would come into the link '
                                                          f'for {sorted(names - ours)}')
        # the twelve cores with libgcc's ARM and Thumb-2 routine, and the four Thumb-1 cores
        self.assertEqual(len(software), 16, software)


if __name__ == '__main__':
    unittest.main()
