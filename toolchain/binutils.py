# Copyright 2026 the kmicro authors (NOTICE).
# SPDX-License-Identifier: Apache-2.0
"""Run a program of the xPack arm-none-eabi binutils (nm, size, objdump, readelf, addr2line, objcopy) on a file.

On Windows these programs open files through the ANSI code page, so they cannot reach a folder whose name has a
character outside it (an accented letter on Japanese Windows). run() starts the program in the file's folder and
gives it the bare file name: such a folder then works. A file name outside the code page still does not.
"""
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paths  # noqa: E402


# objdump's name of the architecture, for a core whose image does not say it: the ARMv8.1-M cores, whose newlib is
# that of ARMv8-M Mainline, the ARM1176JZF-S, whose newlib is ARMv5TE, and the ARM926EJ-S, whose newlib is ARMv4T.
MACHINES = {'thumbv8.1m.main': 'armv8.1-m.main', 'armv6kz': 'armv6kz', 'armv5e': 'armv5tej'}


def machine(tool, options):
    """The options that tell objdump the architecture of the core (KMICRO_CPU) where the image says another one.
    objdump takes it from the build attributes of the image, and ld.lld gives an image the attributes of the first
    object that has any: a member of newlib, which the xPack GCC builds for an older architecture for these cores
    (MACHINES). Left alone, objdump shows an MVE instruction as a coprocessor instruction (ldc2) or as undefined, and
    an instruction that ARMv6 or ARMv5 added (ldrex, cpsid, blx, clz) as another instruction."""
    if tool == 'objdump' and '-m' not in options and paths.arch() in MACHINES:
        return ['-m', MACHINES[paths.arch()]]
    return []


def run(tool, file, *options, after=()):
    """arm-none-eabi-TOOL OPTIONS FILE AFTER, run in FILE's folder: the finished process, its output as text. A file
    named in AFTER (objcopy's output) is given by its name in that folder."""
    file = Path(file)
    return subprocess.run([str(paths.gcc_bin(tool).resolve()), *machine(tool, options), *options, file.name, *after],
                          cwd=file.parent, capture_output=True, text=True, errors='replace')


def output(tool, file, *options, after=()):
    """What run() prints, for a script that cannot go on without it: a failure ends the script with the message."""
    r = run(tool, file, *options, after=after)
    if r.returncode != 0:
        sys.exit(f'FAILED: arm-none-eabi-{tool} {" ".join(options)} {file}\n{r.stderr[-3000:]}')
    return r.stdout
