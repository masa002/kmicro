# Copyright 2026 the kmicro authors (NOTICE).
# SPDX-License-Identifier: Apache-2.0
"""port_dtoa and missing_natives: help and argument errors need no compiler or source files.

python -m unittest discover -s tests/unit
"""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[2] / 'tools'


class ToolHelp(unittest.TestCase):
    def run_tool(self, script, *args):
        return subprocess.run([sys.executable, TOOLS / script, *args], capture_output=True, text=True)

    def test_help(self):
        for script, option in [('port_dtoa.py', 'DIR'), ('missing_natives.py', '--ir')]:
            for flag in ('--help', '-h'):
                with self.subTest(script=script, flag=flag):
                    r = self.run_tool(script, flag)
                    self.assertEqual(r.returncode, 0, r.stderr)
                    self.assertIn(script, r.stdout)
                    self.assertIn(option, r.stdout)
                    self.assertEqual(r.stderr, '')

    def test_port_dtoa_checks_all_files_before_porting(self):
        with tempfile.TemporaryDirectory() as folder:
            for name in ('dblparse.cpp', 'fltparse.cpp', 'cbigint.h'):
                with self.subTest(missing=name):
                    r = self.run_tool('port_dtoa.py', folder)
                    self.assertEqual(r.returncode, 1)
                    self.assertEqual(r.stdout, '')
                    self.assertEqual(r.stderr.splitlines(), [f'port_dtoa: no {name} in {folder}'])
                (Path(folder) / name).touch()  # Trying to port an empty file would fail before the next check.

    def test_missing_natives_names_the_unknown_option(self):
        r = self.run_tool('missing_natives.py', '--bad-option')
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('--bad-option', r.stderr)


if __name__ == '__main__':
    unittest.main()
