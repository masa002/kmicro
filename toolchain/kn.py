# Copyright 2026 the kmicro authors (NOTICE).
# SPDX-License-Identifier: Apache-2.0
"""Kotlin sources -> Cortex-M LTO objects, the steps every kmicro build shares.

    compile_ir()   the official kotlinc-native 2.4.21, unmodified, for linux_arm32_hfp (a 32-bit EABI target whose
                   data layout equals that of the Cortex-M targets): textual LLVM IR after Codegen (+ the C stubs of
                   cinterop)
    retarget()     toolchain/retarget.py: the triple and the attributes of the core (paths.CORES), TLS -> plain
                   storage ...
    lto_object()   clang -flto: the IR becomes an object that ld.lld optimises together with the runtime and the C code
    bridges()      the cinterop call bridges (toolchain/bridges.py), when the program calls C through cinterop
    cinterop()     a .def file -> klib (C declarations Kotlin can call)
    add_c_aliases()   C names for Kotlin functions (`crc32_update` -> app.crc32Update): C calls Kotlin directly
    add_cname_aliases()  the same for the functions marked @CName("name")
    add_init_all()    one C-callable function that initialises a package's globals (files, objects) at boot
    build()        all of the above in order: Kotlin sources -> the objects to link (tools/kbuild.py is its
                   command line)

A program built this way runs on the kmicro runtime (runtime/): see docs/how-it-works.md.
"""
import bisect
import hashlib
import json
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import paths  # noqa: E402

KOTLINC_BASE = ['-target', 'linux_arm32_hfp', '-p', 'static', '-opt', '-nomain']


def sh(args, **kw):
    r = subprocess.run([str(a) for a in args], capture_output=True, text=True, errors='replace', **kw)
    if r.returncode != 0:
        sys.exit(f'FAILED: {" ".join(map(str, args))[:400]}\n{r.stdout[-3000:]}{r.stderr[-3000:]}')
    return r


def stale(target, *sources):
    target = Path(target)
    return not target.exists() or any(target.stat().st_mtime < Path(s).stat().st_mtime for s in sources)


def argfile(path, args):
    """kotlinc's argument file: UTF-8, every argument quoted (a path may hold spaces; a backslash escapes)."""
    Path(path).write_text(''.join('"' + str(a).replace('\\', '\\\\').replace('"', '\\"') + '"\n' for a in args),
                          encoding='utf-8')


def kotlin_files(srcs):
    """The Kotlin files a compile reads: each source, a folder standing for the .kt files under it. A missing one is
    an error."""
    files = []
    for s in map(Path, srcs):
        if not s.exists():
            sys.exit(f'kmicro: Kotlin source not found: {s}')
        files += sorted(s.rglob('*.kt')) if s.is_dir() else [s]
    return files


def _stamps(files):
    """One line per file (every file under a folder): path, size, modification time."""
    lines = []
    for f in map(Path, files):
        if not f.exists():
            sys.exit(f'kmicro: not found: {f}')
        for x in (sorted(y for y in f.rglob('*') if y.is_file()) if f.is_dir() else [f]):
            st = x.stat()
            lines.append(f'{os.path.abspath(x)} {st.st_size} {st.st_mtime_ns}')
    return lines


def _compiler_key():
    jar = paths.kotlin_native() / 'konan/lib/kotlin-native-compiler-embeddable.jar'
    return [f'kotlin-native {os.path.abspath(paths.kotlin_native())} {paths.kotlin_native_version()}',
            *_stamps([jar] if jar.exists() else [])]


def _up_to_date(keyfile, key):
    """Whether the last successful run had exactly this key (its arguments, compiler and input files). When not, the
    old key is removed first, so a failed or interrupted run is never taken as current."""
    keyfile = Path(keyfile)
    if keyfile.exists() and keyfile.read_text(encoding='utf-8') == key:
        return True
    keyfile.unlink(missing_ok=True)
    return False


def compile_ir(srcs, out, extra=(), deps=(), force=False):
    """kotlinc-native -> out/ir/out.Codegen.ll and out/ir/out.LinkBitcodeDependencies.ll. Skipped while the saved IR
    came from the same arguments, the same compiler and unchanged sources and dependencies (klibs): any difference,
    a removed source included, recompiles. Returns the compiler's warnings (empty when skipped)."""
    out = Path(out)
    files = kotlin_files(srcs)
    o = Path(os.path.abspath(out))             # absolute: paths.run_kn may start the compiler in another folder
    args = [Path(os.path.abspath(s)).as_posix() for s in srcs] + KOTLINC_BASE + [str(a) for a in extra] + [
        '-o', (o / 'lib').as_posix(), '-Xsave-llvm-ir-after=Codegen,LinkBitcodeDependencies',
        f'-Xsave-llvm-ir-directory={(o / "ir").as_posix()}', f'-Xtemporary-files-dir={(o / "tmp").as_posix()}']
    key = '\n'.join(['[arguments]', *args, '[compiler]', *_compiler_key(), '[inputs]', *_stamps([*files, *deps])])
    if (out / 'ir/out.Codegen.ll').exists() and _up_to_date(out / 'ir/key.txt', key) and not force:
        return []
    (out / 'ir').mkdir(parents=True, exist_ok=True)
    (out / 'tmp').mkdir(exist_ok=True)
    (out / 'ir/key.txt').unlink(missing_ok=True)
    argfile(out / 'args.txt', args)
    print(f'kotlinc-native: compiling {len(files)} file{"s" if len(files) != 1 else ""}...', file=sys.stderr,
          flush=True)
    r = paths.run_kn('kotlinc-native', ['@' + (out / 'args.txt').as_posix()])
    errors, warnings = compiler_messages(r.stdout + r.stderr)
    if r.returncode != 0:
        sys.exit('kotlinc-native FAILED:\n' + '\n'.join(errors + warnings or
                                                        (r.stdout + r.stderr).splitlines()[-30:]))
    (out / 'ir/key.txt').write_text(key, encoding='utf-8')
    return warnings


TARGET_NOTICE = 'warning: target linux_arm32_hfp is deprecated'   # kmicro's choice, not the program's
MESSAGE = re.compile(r'^(?:\S.*?:\d+:\d+: )?(error|warning|note|exception): ')
API_CPP_HINT = ("kmicro: kotlinc-native's C export (-p static) cannot handle the name of a public declaration (see "
                'api.cpp above): make it internal or private, or give it a plain name')


def compiler_messages(output):
    """kotlinc-native's output -> (errors, warnings): each message with the lines that follow it (source line and
    caret), without the linux_arm32_hfp notice, the C adapter's (api.cpp) warnings and Java stack traces. A failure
    of the C adapter keeps clang's errors and adds a hint."""
    blocks = []
    for line in output.splitlines():
        m = MESSAGE.match(line)
        if m and blocks and blocks[-1][0] == 'exception':
            m = None                           # the exception's own copy of the messages
        if m and m.group(1) == 'exception' and any(b[0] == 'error' for b in blocks):
            break                              # the failure already reported, again with a stack trace
        if m:
            blocks.append([m.group(1), line])
        elif blocks and line.strip() and not line.startswith(('\tat ', ' * ', 'output:')):
            blocks[-1].append(line)
    api_cpp = [b for b in blocks if 'api.cpp:' in b[1]]
    errors, warnings = [], []
    for kind, *lines in blocks:
        text = '\n'.join(lines)
        if lines[0].startswith(TARGET_NOTICE) or ('api.cpp:' in lines[0] and kind == 'warning'):
            continue
        if kind == 'note' and not any(k == 'error' for k, *_ in api_cpp):
            continue
        (warnings if kind == 'warning' else errors).append(text)
    if any(k == 'error' for k, *_ in api_cpp):
        errors.append(API_CPP_HINT)
    return list(dict.fromkeys(errors)), list(dict.fromkeys(warnings))


def retarget(ir, ll_out, *opts):
    sys.stderr.write(sh([sys.executable, HERE / 'retarget.py', ir, ll_out, *opts]).stderr)   # its summaries
    return Path(ll_out)


def lto_object(ll, obj, opt='-O2'):
    sh([paths.clang(), *paths.target_flags(), opt, '-flto', '-c', '-x', 'ir', ll, '-o', obj])
    return Path(obj)


def bridges(out):
    """The cinterop bridges of a compile_ir() output as an LTO object, or [] when the program calls no C."""
    out = Path(out)
    lbd = out / 'ir/out.LinkBitcodeDependencies.ll'
    if not lbd.exists() or 'knbridge' not in lbd.read_text(encoding='utf-8', errors='replace'):
        return []
    sh([sys.executable, HERE / 'bridges.py', lbd, out / 'bridges_raw.ll'])
    retarget(out / 'bridges_raw.ll', out / 'bridges.ll')
    return [lto_object(out / 'bridges.ll', out / 'bridges.o')]


def cinterop(def_file, out_base, include_dirs=(), deps=(), force=False):
    """def_file -> out_base.klib, rebuilt when the .def, a dependency (typically the headers), the include folders or
    the compiler change."""
    klib = Path(str(out_base) + '.klib')
    key = '\n'.join(['[arguments]', os.path.abspath(def_file), *(os.path.abspath(d) for d in include_dirs),
                     os.path.abspath(out_base), '[compiler]', *_compiler_key(), '[inputs]',
                     *_stamps([def_file, *deps])])
    keyfile = Path(str(out_base) + '.key.txt')
    if force or not klib.exists() or not _up_to_date(keyfile, key):
        Path(out_base).parent.mkdir(parents=True, exist_ok=True)
        keyfile.unlink(missing_ok=True)
        # cinterop takes no argument file: its arguments go on Java's command line (paths.arg_path)
        args = ['-def', paths.arg_path(def_file), '-target', 'linux_arm32_hfp']
        for d in include_dirs:
            args += ['-compiler-option', '-I' + paths.arg_path(d)]
        args += ['-o', paths.arg_path(out_base)]
        print(f'cinterop: {def_file} -> {klib}', file=sys.stderr, flush=True)
        r = paths.run_kn('cinterop', args)
        if r.returncode != 0:
            text = r.stdout + r.stderr
            # the first C error, reported as a Java exception about cinterop's own temporary .c file
            msgs = [re.sub(r'^.*?java\.lang\.\w+: (?:\S+\.c:\d+:\d+: )?', '', l) for l in text.splitlines()
                    if re.search(r'\b(?:fatal )?error\b', l) and not l.startswith('\tat ')]
            hint = ('\n(add the folder of a header that is not found with -I)' if 'file not found' in text else '')
            sys.exit(f'kmicro: cinterop failed for {def_file}:\n' + '\n'.join(msgs or text.splitlines()[-20:]) + hint)
        keyfile.write_text(key, encoding='utf-8')
    return klib


def _unescape(text):
    """The escapes of a Java properties file: \\t \\n \\r \\f, \\uXXXX, and a backslash before any other character."""
    return re.sub(r'\\(u[0-9a-fA-F]{4}|.)', lambda m: chr(int(m.group(1)[1:], 16)) if len(m.group(1)) == 5 else
                  {'t': '\t', 'n': '\n', 'r': '\r', 'f': '\f'}.get(m.group(1), m.group(1)), text)


def def_properties(def_file):
    """The keys of a .def file, read as cinterop reads them (DefFile.kt of Kotlin/Native). The lines before the first
    line that is `---` and nothing else, which may be the first line, are a Java properties file; the lines after it
    are C text. Before it loads them, cinterop doubles every backslash between double quotes (the quotes counted over
    all these lines) that does not end a line, so that there a backslash stays a backslash. Then, as in Java: between
    a key and its value stand `=`, `:` or blanks; a line that ends in an odd number of backslashes goes on in the next
    one, whose leading blanks are dropped; a line that starts with `#` or `!` is a comment; of two lines of one key,
    the last counts; a backslash escapes the character after it. The quotes stay in the values (def_list reads them).
    Returns ({key: value}, the C text after the line `---`)."""
    lines = Path(def_file).read_text(encoding='utf-8', errors='replace').split('\n')
    if lines[-1] == '':
        lines.pop()                            # the line break that ends the file starts no line
    cut = lines.index('---') if '---' in lines else len(lines)
    # cinterop's `\\(?=.)` in the parts between quotes (the odd ones): Java's `.` matches none of these line ends
    parts = '\n'.join(lines[:cut]).split('"')
    text = '"'.join(re.sub(r'\\(?=[^\n\x85\u2028\u2029])', r'\\\\', p) if i % 2 else p for i, p in enumerate(parts))
    props, line, more = {}, '', False
    for natural in [*text.split('\n'), '']:
        part = natural.lstrip(' \t\f')
        if not more and (not part or part[0] in '#!'):
            continue
        more = (len(part) - len(part.rstrip('\\'))) % 2 == 1
        line += part[:-1] if more else part
        if not more:
            m = re.match(r'((?:[^\\=: \t\f]|\\.)*)[ \t\f]*[=:]?[ \t\f]*(.*)', line)
            props[_unescape(m.group(1))] = _unescape(m.group(2))
            line = ''
    return props, ''.join(f'{t}\n' for t in lines[cut + 1:])


def def_list(value):
    """A list in a .def file (`headers`, `compilerOpts`) split as cinterop splits it (parseSpaceSeparatedArgs of
    Kotlin/Native): at blanks outside double quotes. The quotes are dropped, and a closing quote ends an item, so
    `-I"a b"/c` gives the two items `-Ia b` and `/c`, and `""` an empty one. A quote that is not closed makes cinterop
    fail; here it ends at the end of the value."""
    items, item, quoted = [], '', False
    for c in value:
        if c == '"':
            quoted = not quoted
            if not quoted:
                items.append(item)
                item = ''
        elif not quoted and c.isspace() and c != '\x85':      # Kotlin's Char.isWhitespace()
            if item:
                items.append(item)
            item = ''
        else:
            item += c
    return [*items, item] if item else items


def def_headers(def_file, include_dirs=()):
    """The files a .def depends on, as clang lists them (-M): the headers its `headers` lines name, the C text after
    `---`, and every file these include, in any folder and at any depth. clang searches the .def's folder,
    include_dirs and the folders of the .def's `compilerOpts`, as cinterop does. The lines `headers.linux`,
    `headers.arm32` and `headers.linux_arm32_hfp` count too (cinterop adds them for the target), and the same forms
    of `compilerOpts`; the file and these lists are read as cinterop reads them (def_properties, def_list). A header
    that is not found is left out: cinterop reports it."""
    def_file = Path(def_file)
    props, tail = def_properties(def_file)

    def values(name):
        # cinterop joins the forms in this order, with a blank between them, before it splits the list
        keys = (name, *(f'{name}.{s}' for s in ('linux_arm32_hfp', 'arm32', 'linux')))
        return def_list(' '.join(props[k] for k in keys if k in props))
    src = ''.join(f'#include <{h}>\n' for h in values('headers')) + tail
    r = subprocess.run([str(a) for a in [paths.clang(), *paths.target_flags(), '-isystem', paths.newlib_include(),
                                         *(x for d in [def_file.parent, *include_dirs] for x in ('-I', d)),
                                         *values('compilerOpts'), '-x', 'c', '-M', '-MG', '-MV', '-MT', 'x', '-']],
                       input=src, capture_output=True, text=True, encoding='utf-8', errors='replace')
    listed = re.findall(r'"([^"]+)"|(\S+)', r.stdout.partition(':')[2].replace('\\\n', ' '))
    if r.returncode != 0 and not listed:
        print(f'kmicro: warning: clang cannot list the headers of {def_file}, so a change in them will not run '
              f'cinterop again: {(r.stderr.strip().splitlines() or ["?"])[0]}', file=sys.stderr)
    return [p for p in dict.fromkeys(Path(a or b) for a, b in listed) if p.is_file()]


def camel(cname):
    """C name -> the Kotlin function name kmicro expects, in lowerCamelCase: crc32_update -> crc32Update,
    DMA1_Channel3_IRQHandler -> dma1Channel3IrqHandler, SysTick_Handler -> sysTickHandler, TIM1_UP_TIM16_IRQHandler
    -> tim1UpTim16IrqHandler (an all-caps word keeps only its first capital), EXTI15_10_IRQHandler ->
    exti15_10IrqHandler (an underscore stays between two numbers)."""
    suffix = ''
    for c_end, k_end in (('_IRQHandler', 'IrqHandler'), ('_Handler', 'Handler')):
        if cname.endswith(c_end) and len(cname) > len(c_end):
            cname, suffix = cname[:-len(c_end)], k_end
            break
    out = ''
    for w in filter(None, cname.split('_')):
        if not out:
            w = w.lower() if w.isupper() else w[0].lower() + w[1:]
        else:
            w = w[0] + w[1:].lower() if w.isupper() else w[0].upper() + w[1:]
            if out[-1].isdigit() and w[0].isdigit():
                out += '_'
        out += w
    return (out or cname) + suffix


def legacy_camel(cname):
    """The Kotlin name earlier kmicro versions expected (SysTickHandler, tim1UPTIM16IrqHandler, USBSend), still
    accepted with a note."""
    if cname.endswith('_IRQHandler'):
        head, *rest = cname[:-len('_IRQHandler')].split('_')
        return head.lower() + ''.join(w[:1].upper() + w[1:] for w in rest) + 'IrqHandler'
    head, *rest = cname.split('_')
    return head + ''.join(w[:1].upper() + w[1:] for w in rest)


def kotlin_names(cname):
    """The Kotlin names that may implement a C name: camel(), then the legacy spelling when it differs."""
    return list(dict.fromkeys([camel(cname), legacy_camel(cname)]))


def _type_list(params):
    return ', '.join(p.split()[0] for p in filter(None, (x.strip() for x in params.split(','))))


IR_TYPES = ('void', 'i1', 'i8', 'i16', 'i32', 'i64', 'float', 'double', 'ptr', '...')


def ir_signature(ret_words, params):
    """IR declaration parts -> ((return type, extension), [(parameter type, extension)]): the ABI a C caller sees.
    The extension is signext, zeroext or '' (an i8/i16/i1 argument is widened by the caller)."""
    def one(words):
        t = next((w for w in words if w in IR_TYPES or w.startswith(('{', '%', '['))), '?')
        return t, next((w for w in words if w in ('signext', 'zeroext')), '')
    return one(ret_words.split()), [one(p.split()) for p in filter(None, (x.strip() for x in params.split(',')))]


def kotlin_functions(ll_text, package):
    """Top-level functions of `package` defined in the IR: Kotlin name -> [(symbol, return type, parameter types,
    ir_signature())]."""
    defs = {}
    pat = r'^define ([^@]*?)@"(kfun:' + re.escape(package) + r'#([A-Za-z0-9_]+)\([^"]*)"\(([^)]*)\)'
    for m in re.finditer(pat, ll_text, re.M):
        ret = [w for w in m.group(1).split() if w not in ('internal', 'dso_local', 'zeroext', 'signext', 'noundef',
                                                          'nonnull', 'hidden', 'local_unnamed_addr')][-1]
        defs.setdefault(m.group(3), []).append((m.group(2), ret, _type_list(m.group(4)),
                                                ir_signature(m.group(1), m.group(4))))
    return defs


C_PRIMITIVES = {'kotlin.Int', 'kotlin.Long', 'kotlin.Short', 'kotlin.Byte', 'kotlin.Float', 'kotlin.Double',
                'kotlin.Boolean', 'kotlin.Char', 'kotlin.UInt', 'kotlin.ULong', 'kotlin.UShort', 'kotlin.UByte'}


def kotlin_signature(sym):
    """A Kotlin function symbol -> (parameter types, return type), '' for Unit:
    'kfun:app#hello(kotlin.Int;kotlin.String){}kotlin.String' -> (['kotlin.Int', 'kotlin.String'], 'kotlin.String')."""
    s = sym.split('#', 1)[1]
    start = s.index('(')
    depth, params, cur = 0, [], ''
    for i in range(start + 1, len(s)):
        c = s[i]
        if c == ')' and depth == 0:
            break
        if c in '<(':
            depth += 1
        elif c in '>)':
            depth -= 1
        if c == ';' and depth == 0:
            params.append(cur)
            cur = ''
        else:
            cur += c
    params += [cur] if cur else []
    rest = s[i + 1:]
    return params, rest[rest.index('}') + 1:] if rest.startswith('{') else rest


def crosses_to_c(kotlin_type, result=False):
    """Whether a Kotlin parameter or result type has a plain C equivalent: a primitive (not nullable: that is a boxed
    object), an unsigned number, a CPointer or NativePtr, or Unit ('') or Nothing (void) as a result."""
    return (kotlin_type in C_PRIMITIVES or (result and kotlin_type in ('', 'kotlin.Nothing'))
            or kotlin_type.startswith('kotlinx.cinterop.CPointer<')
            or kotlin_type in ('kotlin.native.internal.NativePtr', 'kotlinx.cinterop.NativePtr'))


def _show_sig(sig):
    (rt, rx), ps = sig
    return f'{rt} ({", ".join(t for t, _ in ps)})'


def check_c_signature(cname, sym, kotlin_sig, c_sig=None, c_text=None):
    """Error messages (empty when fine) for a C name that becomes an alias of the Kotlin function `sym`: every Kotlin
    parameter and result must have a plain C type, and the C prototype (c_sig, an ir_signature() of what clang made
    of it) must have the same IR types and argument extensions."""
    params, ret = kotlin_signature(sym)
    kname = sym.split('#', 1)[1].split('(', 1)[0]
    bad = [f'returns {ret}'] if not crosses_to_c(ret, result=True) else []
    bad += [f'takes {t}' for t in params if not crosses_to_c(t)]
    if bad:
        return [f'{cname}: Kotlin {kname} {" and ".join(bad)}; only primitives, unsigned numbers and CPointer can '
                'cross to C (pass other data through a CPointer, or keep it on the Kotlin side)']
    if c_sig is None or c_sig == kotlin_sig:
        return []
    if c_sig[1] == [('...', '')] and not kotlin_sig[1] and c_sig[0] == kotlin_sig[0]:
        return []                              # `void f();` (no parameter list) for a Kotlin function without any
    if c_sig[1] and c_sig[1][-1][0] == '...':
        return [f'{cname}: the C prototype is variadic or has no parameter list; declare it as `{cname}(void)` or '
                'with its parameters']
    return [f'{cname}: the C prototype {c_text or _show_sig(c_sig)} does not match Kotlin {kname}({";".join(params)})'
            f'{": " + ret if ret else ""} (C: {_show_sig(c_sig)}; Kotlin: {_show_sig(kotlin_sig)}'
            + ('; signed/unsigned differs' if [t for t, _ in c_sig[1]] == [t for t, _ in kotlin_sig[1]]
               and c_sig[0][0] == kotlin_sig[0][0] else '') + ')']


def c_signatures(headers, names, include_dirs=(), defines=(), work=None):
    """C name -> ir_signature() of its prototype as clang lowers it for the core (the ABI a C caller uses)."""
    if not names:
        return {}
    headers = [Path(h).resolve() for h in headers]
    src = Path(work or '.') / 'c_api_check.c'
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_text(''.join(f'#include "{h.as_posix()}"\n' for h in headers)
                   + 'void *const kmicro_c_api[] = {\n' + ''.join(f'    (void *)&{n},\n' for n in names) + '};\n',
                   encoding='utf-8')
    dirs = [*dict.fromkeys(h.parent for h in headers), *include_dirs]
    ll = _clang_c([*c_flags(headers[0], dirs, defines), '-S', '-emit-llvm', '-O0', '-o', '-', src],
                  ', '.join(map(str, headers)))
    sigs = {}
    for m in re.finditer(r'^declare ([^@]*)@"?([\w.$]+)"?\(([^)]*)\)', ll, re.M):
        sigs[m.group(2)] = ir_signature(m.group(1), m.group(3))
    return sigs


def add_c_aliases(ll_text, cnames, package, prefix='', c_sigs=None, c_texts=None):
    """`@<prefix><cname> = alias ...` for every C name whose camelCase Kotlin function exists in `package`. Returns the
    alias lines and the C names that found no Kotlin function. Two C names with one Kotlin name are an error, and so
    is a Kotlin function whose types cannot cross to C or (with c_sigs from c_signatures()) do not match the C
    prototype."""
    cnames = list(dict.fromkeys(cnames))
    seen = {}
    for cname in cnames:
        other = seen.setdefault(camel(cname), cname)
        if other != cname:
            sys.exit(f'kmicro: the C names {other} and {cname} both become the Kotlin name {camel(cname)}: rename '
                     'one of them')
    defs = kotlin_functions(ll_text, package)
    lines, missing, errors = [], [], []
    for cname in cnames:
        name = next((n for n in kotlin_names(cname) if n in defs), None)
        if name is None:
            missing.append(cname)
            continue
        if name != camel(cname):
            print(f'kmicro: note: {cname} is implemented by {name}, an old spelling: rename it {camel(cname)} (the '
                  'old one will stop working)', file=sys.stderr)
        k = defs[name]
        if len(k) > 1:
            sys.exit(f'kmicro: overloaded Kotlin function for {cname}: {[x[0] for x in k]}')
        sym, ret, params, sig = k[0]
        errors += check_c_signature(cname, sym, sig, (c_sigs or {}).get(cname), (c_texts or {}).get(cname))
        lines.append(f'@{prefix}{cname} = alias {ret} ({params}), ptr @"{sym}"')
    if errors:
        sys.exit('kmicro: ' + '\nkmicro: '.join(errors))
    return lines, missing


def add_cname_aliases(lbd_text, ll_text):
    """`@<name> = alias ...` for every @CName("name") function. kotlinc-native puts the @CName export only into its C
    adapter (LinkBitcodeDependencies: `define i32 @name(...)`, which calls @_konan_function_N), and kmicro links only
    Codegen, where @_konan_function_N calls the Kotlin function: the alias gives that function the C name. Only plain
    C types can cross (the adapter's conversions of strings and objects are not linked): anything else is an error."""
    lines, errors, done = [], [], set()
    for m in re.finditer(r'(?:call|invoke) [^\n]*?@_konan_function_(\d+)\(', lbd_text):
        start = lbd_text.rfind('\ndefine ', 0, m.start()) + 1
        d = re.match(r'define ([^@\n]*)@([A-Za-z_]\w*)\(([^)]*)\)', lbd_text[start:start + 4000])
        if not d or m.group(1) in done or set(d.group(1).split()) & {'internal', 'private', 'linkonce_odr', 'weak'}:
            continue
        done.add(m.group(1))
        cname = d.group(2)
        body = re.search(r'^define [^\n]*@_konan_function_' + m.group(1) + r'\([^\n]*\n(.*?)^\}', ll_text, re.M | re.S)
        sym = re.search(r'@"(kfun:[^"]+)"\(', body.group(1)) if body else None
        k = sym and re.search(r'^define ([^@\n]*?)@"' + re.escape(sym.group(1)) + r'"\(([^)]*)\)', ll_text, re.M)
        if not k:
            errors.append(f'@CName("{cname}"): its Kotlin function was not found in the IR')
            continue
        e = check_c_signature(f'@CName("{cname}")', sym.group(1), ir_signature(k.group(1), k.group(2)),
                              ir_signature(d.group(1), d.group(3)), 'that kotlinc-native exports')
        if e:
            errors += [x + ' (--c-api has the same rule)' for x in e]
            continue
        if re.search(r'^(?:define [^\n@]*@|@)' + re.escape(cname) + r'[( ]', ll_text, re.M):
            errors.append(f'@CName("{cname}"): the name is already defined in the program')
            continue
        ret = [w for w in k.group(1).split() if w in IR_TYPES][-1]
        lines.append(f'@{cname} = alias {ret} ({_type_list(k.group(2))}), ptr @"{sym.group(1)}"')
    return lines, errors


IR_SIZES = {'i1': 1, 'i8': 1, 'i16': 2, 'i32': 4, 'float': 4, 'ptr': 4, 'i64': 8, 'double': 8}


def kotlin_name(sym):
    """A readable name for a function symbol: 'kfun:app.Foo#bar(kotlin.Int){}kotlin.Int' -> 'app.Foo.bar(Int)'."""
    if not sym.startswith('kfun:') or '#' not in sym:
        return sym
    where, rest = sym[5:].split('#', 1)
    if '(' not in rest:
        return f'{where + "." if where else ""}{rest}'
    params = ', '.join(p.replace('kotlin.', '') for p in kotlin_signature(sym)[0])
    return f'{where + "." if where else ""}{rest.split("(", 1)[0]}({params})'


def stack_arrays(ll_text):
    """Arrays Kotlin/Native puts on the stack: its escape analysis turns a local array of constant size that does not
    escape into an alloca (up to 64 KB per function). [(function symbol, [(array type, length, bytes)])]."""
    elem = {m.group(1): IR_SIZES.get(m.group(2), 4) for m in re.finditer(
        r'^%"(local#\w+?#internal)" = type <?\{ %struct\.ArrayHeader, \[\d+ x (\w+)\] \}>?', ll_text, re.M)}
    defs = [(m.start(), m.group(1).strip('"')) for m in re.finditer(r'^define [^@\n]*@("[^"]+"|[\w.$]+)\(', ll_text,
                                                                  re.M)]
    found = {}
    for m in re.finditer(r'alloca %"(local#([A-Za-z]+?)(\d+)#internal)"', ll_text):
        i = bisect.bisect(defs, (m.start(), '￿')) - 1
        if i >= 0:
            n = int(m.group(3))
            found.setdefault(defs[i][1], []).append((m.group(2), n, n * elem.get(m.group(1), 4)))
    return list(found.items())


def check_stack_arrays(ll_text, limit=512, error=False):
    """Report (or with `error`, refuse) the functions whose stack arrays take more than `limit` bytes."""
    msgs = []
    for sym, arrays in stack_arrays(ll_text):
        total = sum(b for _, _, b in arrays)
        if total > limit:
            msgs.append(f'{kotlin_name(sym)} puts arrays on the stack: '
                        + ', '.join(f'{t}({n}) {b} B' for t, n, b in arrays) + f' (limit {limit} B)')
    if not msgs:
        return
    note = ('A local array of constant size that never leaves its function lives on the stack (Kotlin/Native, up to '
            '64 KB per function). Keep a big buffer in a top-level val or a class field; --stack-array-limit sets '
            'the limit. tools/frames.py shows the frames after linking.')
    if error:
        sys.exit('kmicro: ' + '\nkmicro: '.join(msgs) + '\n' + note)
    print('kmicro: warning: ' + '\nkmicro: warning: '.join(msgs) + '\n' + note, file=sys.stderr)


def regex_users(ll_text):
    """The program's functions that call something with a kotlin.text.Regex in its signature (a constructor, a member,
    split or replace with one), by symbol: they link the Regex engine. The stdlib's own functions do not count: every
    String.toDouble() brings the engine and the hexadecimal parser that uses it into the IR, and retarget.py replaces
    that parser, so they are not linked."""
    return [name for name, body in ((m.group(1).strip('"'), m.group(2)) for m in re.finditer(
                r'^define [^@\n]*@("[^"]+"|[\w.$]+)\([^\n]*\{$(.*?)^\}$', ll_text, re.M | re.S))
            if not name.startswith('kfun:kotlin.') and re.search(r'@"kfun:[^"]*kotlin\.text\.Regex\b', body)]


def check_regex(ll_text):
    """Warn about a program that uses Regex: it does not fit the STM32L431 unless it is built for size."""
    users = [kotlin_name(u) for u in regex_users(ll_text)]
    if not users:
        return
    names = ', '.join(users[:3]) + (f' and {len(users) - 3} more' if len(users) > 3 else '')
    print(f'kmicro: warning: {names} use{"s" if len(users) == 1 else ""} Regex: a program with the Regex engine is at '
          'least 322 KB of flash, or 240 KB with --size (the STM32L431 has 256 KB)\n'
          'split(","), indexOf, startsWith or a matcher written by hand need no Regex engine. '
          'docs/writing-kotlin.md lists what features cost.', file=sys.stderr)


# Only a top-level function is an entry point. A member function `main` of a class or an object has the same symbol
# with the class where the package is; it takes `this` before its other parameters, so the IR parameter list tells
# them apart: nothing or the args array for a main, the continuation and the result slot after it for a suspend one.
_PTR = r'ptr [^,)\n]*'
MAIN = re.compile(r'^define [^@\n]*@"(kfun:([\w.]*)#main\((kotlin\.Array<kotlin\.String>)?\)\{\})"\((?(3)' + _PTR
                  + r')\)', re.M)
SUSPEND_MAIN = re.compile(r'^define [^@\n]*@"kfun:([\w.]*)#main#suspend\((kotlin\.Array<kotlin\.String>;)?'
                          r'kotlin\.coroutines\.Continuation<kotlin\.Unit>\)[^"\n]*"\((?(2)' + _PTR + ', )' + _PTR
                          + ', ' + _PTR + r'\)', re.M)


def kotlin_mains(ll_text):
    """The program's `fun main()` / `fun main(args: Array<String>)`: [(package, symbol, takes args)]."""
    return [(m.group(2), m.group(1), bool(m.group(3))) for m in MAIN.finditer(ll_text)
            if not m.group(2).startswith(('kotlin.', 'kotlinx.')) and m.group(2) not in ('kotlin', 'kotlinx')]


def add_kotlin_main(ll_text, required=False, name='kmicro_kotlin_main'):
    """`void <name>(void)` that runs the Kotlin `fun main()` (with an empty args array for `main(args)`), for
    targets/common/kotlin_main.c. Kotlin/Native compiles with -nomain, so nothing else calls main. Returns the IR lines
    ([] when there is no main and it is not `required`); a missing main (when required) or mains in several packages
    are errors. A `suspend fun main()` cannot be the entry point (stock Kotlin/Native refuses it): a warning, and an
    error when it is the only main and one is `required`."""
    mains = kotlin_mains(ll_text)
    for pkg in dict.fromkeys(m.group(1) for m in SUSPEND_MAIN.finditer(ll_text)):
        msg = (f'`suspend fun main()` in package {pkg or "<root>"}: entry point can not be a suspend function. Start '
               'the coroutine from a plain `fun main()` with startCoroutine')
        if required and not mains:
            sys.exit(f'kmicro: --main: {msg}')
        print(f'kmicro: warning: {msg}', file=sys.stderr)
    pkgs = sorted({p or '<root>' for p, _, _ in mains})
    if len(pkgs) > 1 or len(mains) > 1:
        msg = f'fun main() is in several places ({", ".join(pkgs)}): keep one'
        if required:
            sys.exit(f'kmicro: --main: {msg}')
        print(f'kmicro: note: {msg} to run it with targets/common/kotlin_main.c', file=sys.stderr)
        return []
    if not mains:
        if required:
            sys.exit('kmicro: --main: the Kotlin sources have no `fun main()` (a public top-level one)')
        return []
    _, sym, args = mains[0]
    if not args:
        return [f'@{name} = alias void (), ptr @"{sym}"']
    return [f'define void @{name}() uwtable {{', f'  call void @"{sym}"(ptr @theEmptyArray)', '  ret void', '}']


def root_classes(ll_text):
    """The classes of the root package, by their names in the IR (`Outer.Inner`; `\\C3\\89cran` for Écran): those whose
    class record (@"kclass:<name>", a TypeInfo) has the empty string as its package name, the 12th field. The name
    alone does not tell: `calibration.Table` is an object inside a root-package class or one of the package
    calibration, and a package without top-level functions leaves no other trace."""
    empty = set(re.findall(r'^(@\d+) = [^\n]*@"kclass:kotlin\.String"[^\n]*\[0 x i8\] zeroinitializer \}$', ll_text,
                           re.M))
    return [m.group(1) for m in re.finditer(
        r'^@"kclass:([^"]+?)(?:#internal)?" = [^\n]*?%struct\.TypeInfo \{ (?:[^,\n]+, ){11}ptr (@\d+), ', ll_text, re.M)
        if m.group(2) in empty]


# The objects of the standard library that kt_init_all() creates with the package's own globals, when the program
# uses them: what cinterop pointers and native memory, range checks on unsigned values, Random and Duration need.
# Their first use allocates, so an interrupt handler must not be the first to use them. Their initialisers allocate
# Kotlin objects, no native memory, and one does more: Random.Default reads its seed, which retarget.py takes from
# the board's kmicro_random_seed(), so kt_init_all() calls that hook. No clock, no thread. EmptyCString is left out:
# it takes a block of native memory for `"".cstr`, which is not for a handler. (The rest of the standard library is
# left to its first use: some of its objects cannot be created at boot, as the one that asks for the thread's id.)
LIBRARY_GLOBALS = ('kotlin.native.internal.NativePtr', 'kotlinx.cinterop.', 'kotlin.ranges.UIntRange',
                   'kotlin.ranges.ULongRange', 'kotlin.random.', 'kotlin.time.Duration', 'kotlin.time.DurationUnit')
LIBRARY_LEFT_OUT = ('kotlinx.cinterop.EmptyCString',)
INIT_TABLE = 'km_init'                         # the section of the table; a C name, so the linker defines its ends


def klib_package(klib):
    """The Kotlin package of the declarations in a klib that cinterop made, from the klib's manifest. cinterop reads a
    .def file as Java properties, so `package: hw.board` and `package hw.board` name the package too and the last such
    line counts; without one it reads the file's name backwards: uart.driver.def gives driver.uart."""
    with zipfile.ZipFile(klib) as z:
        m = re.search(r'^package=(\S+)', z.read('default/manifest').decode('utf-8', 'replace'), re.M)
    return m.group(1) if m else None


def library_globals(ll_text, packages=()):
    """[(function, state, initialiser, class)] of the first-use calls the module makes for the globals of
    LIBRARY_GLOBALS (but LIBRARY_LEFT_OUT) and of `packages` (the cinterop packages of the program: the companion of
    a C struct), as add_init_all() reads the package's own."""
    names = '|'.join(re.escape(n) + (r'[^"]*' if n.endswith('.') else '') for n in
                     (*LIBRARY_GLOBALS, *(p + '.' for p in packages)))
    left_out = {f'@"state_global${n}"' for n in LIBRARY_LEFT_OUT}
    return sorted({t for t in re.findall(
        r'call void @(CallInitGlobalPossiblyLock|kmicro_init_global)\(ptr noundef (@"state_global\$(?:' + names
        + r')"), ptr noundef (@"kfun:[^"]*\$init_global[^"]*")((?:, ptr noundef (?:null|@"kclass:[^"]*"))?)\)',
        ll_text) if t[1] not in left_out}, key=lambda t: t[1])


def library_thread_locals(ll_text, library, packages=()):
    """[(function, state, thread-local state, initialiser, class)] of the thread-local first-use calls the module
    makes for the globals of LIBRARY_GLOBALS (but LIBRARY_LEFT_OUT) and of `packages`. Kotlin/Native 2.5 has them:
    a class of its standard library has a thread-local state beside its state (classes are initialised as on the
    JVM), and Random.Default uses `defaultRandom`, a @ThreadLocal global of a file of kotlin.random; 2.4.21 has none
    in these packages. The compiled code creates the thread-local part after the state that the call names first
    (null for a file without other globals): a call is taken when that state is null or one of `library`, which the
    table creates first, and else left to its first use."""
    names = '|'.join(re.escape(n[:-1]) + r'[.$][^"]*' if n.endswith('.') else re.escape(n) for n in
                     (*LIBRARY_GLOBALS, *(p + '.' for p in packages)))
    left_out = {f'@"state_thread_local${n}"' for n in LIBRARY_LEFT_OUT}
    first = {'null', *(st for _, st, _, _ in library)}
    return sorted({t for t in re.findall(
        r'call void @(CallInitThreadLocal|kmicro_init_thread_local)\(ptr noundef (null|@"state_global\$[^"]*"), '
        r'ptr noundef (@"state_thread_local\$(?:' + names + r')"), ptr noundef (@"kfun:[^"]*\$init_thread_local[^"]*")'
        r'((?:, ptr noundef (?:null|@"kclass:[^"]*"))?)\)', ll_text) if t[2] not in left_out and t[1] in first},
        key=lambda t: t[2])


GLOBAL_OF = {'CallInitThreadLocal': 'CallInitGlobalPossiblyLock', 'kmicro_init_thread_local': 'kmicro_init_global'}


def init_table(ll_text, library, name='kt_init_all', local=()):
    """The IR of the table that the function `name` walks: one entry { state, initialiser, class } per library global,
    in the section INIT_TABLE. An entry is tied to its state with !associated: the link (--gc-sections) keeps it only
    when the program still uses that state, so an object the program never uses is not created, and its code is not
    kept. With thread-local first-use calls (`local`, library_thread_locals) every entry is { state, thread-local
    state, initialiser, class }, null in the second field for an ordinary global, and the function walks the table
    twice: the ordinary globals first, then the thread-local ones, as the compiled code orders the two calls.
    Returns (lines, the lines of the loop over the table)."""
    if not library and not local:
        return [], []
    if '@llvm.compiler.used' in ll_text:
        sys.exit('kmicro: init_all (--init-all): the module defines @llvm.compiler.used, which kn.py does not expect')
    f, with_class = (library[0][0], bool(library[0][3])) if library else (GLOBAL_OF[local[0][0]], bool(local[0][4]))
    ty = '{ ptr, ptr, ptr, ptr }' if local else '{ ptr, ptr, ptr }'

    def entry(sym, fields, state):
        return (f'{sym} = internal constant {ty} {{ {", ".join(fields)} }}, section "{INIT_TABLE}", align 4, '
                f'!associated !{{ptr {state}}}')
    entries = [entry(st.replace('@"state_global$', f'@"{INIT_TABLE}$', 1),
                     [f'ptr {st}', *(['ptr null'] if local else []), f'ptr {fn}',
                      f'ptr {c.rsplit(" ", 1)[-1] if c else "null"}'], st) for _, st, fn, c in library]
    entries += [entry(tl.replace('@"state_thread_local$', f'@"{INIT_TABLE}.local$', 1),
                      [f'ptr {st}', f'ptr {tl}', f'ptr {fn}', f'ptr {c.rsplit(" ", 1)[-1] if c else "null"}'], tl)
                for _, st, tl, fn, c in local]
    states = [st for _, st, _, _ in library] + [tl for _, _, tl, _, _ in local]
    # The ends of the table are the symbols the linker defines for an output section of its name. An empty entry tied
    # to the function keeps the section in every image that has the function, also when the link drops every entry,
    # so the ends are always defined and the references to them are strong: a linker script that takes the section
    # into another output section makes the link fail naming them, instead of a table that looks empty.
    anchor = f'@{INIT_TABLE}.anchor'
    entries.append(f'{anchor} = internal constant [0 x ptr] zeroinitializer, section "{INIT_TABLE}", align 4, '
                   f'!associated !{{ptr @{name}}}')
    # The compiler must keep the entries, which nothing refers to, and must leave each state a global of its own:
    # with minsize (--size) the ARM backend merges small globals into one, and an entry tied to a part of that one
    # is dropped by the link. A global in @llvm.compiler.used is not merged; the link may still drop it. The function
    # too: in a program that does not call it, LTO would delete it and leave the empty entry tied to nothing, which
    # stops ld.lld (Illegal instruction); kept, the link drops it with the empty entry.
    used = ', '.join([*(f'ptr {x}' for e, st in zip(entries, states) for x in (e.split(' = ', 1)[0], st)),
                      f'ptr {anchor}', f'ptr @{name}'])
    lines = [f'@__start_{INIT_TABLE} = external hidden global ptr',
             f'@__stop_{INIT_TABLE} = external hidden global ptr', *entries,
             f'@llvm.compiler.used = appending global [{2 * len(states) + 2} x ptr] [{used}], section "llvm.metadata"']
    cls = ', ptr %class' if with_class else ''
    if not local:
        loop = ['  br label %library', 'library:',
                f'  %entry = phi ptr [ @__start_{INIT_TABLE}, %0 ], [ %next, %create ]',
                f'  %done = icmp eq ptr %entry, @__stop_{INIT_TABLE}', '  br i1 %done, label %own, label %create',
                'create:', '  %state = load ptr, ptr %entry, align 4',
                f'  %init.p = getelementptr {ty}, ptr %entry, i32 0, i32 1', '  %init = load ptr, ptr %init.p, align 4',
                f'  %class.p = getelementptr {ty}, ptr %entry, i32 0, i32 2',
                '  %class = load ptr, ptr %class.p, align 4', f'  call void @{f}(ptr %state, ptr %init{cls})',
                f'  %next = getelementptr {ty}, ptr %entry, i32 1', '  br label %library', 'own:']
        return lines, loop

    def walk(block, v, before, after, skip, call):
        """One walk over the table: the entries whose second field is null (skip `ne`) or the others (`eq`)."""
        return [f'{block}:', f'  %{v} = phi ptr [ @__start_{INIT_TABLE}, %{before} ], [ %{v}.next, %{block}.step ]',
                f'  %{v}.done = icmp eq ptr %{v}, @__stop_{INIT_TABLE}',
                f'  br i1 %{v}.done, label %{after}, label %{block}.load', f'{block}.load:',
                *(x for i, field in enumerate(('local', 'init', 'class'), 1)
                  for x in (f'  %{v}.{field}.p = getelementptr {ty}, ptr %{v}, i32 0, i32 {i}',
                            f'  %{v}.{field} = load ptr, ptr %{v}.{field}.p, align 4')),
                f'  %{v}.skip = icmp {skip} ptr %{v}.local, null',
                f'  br i1 %{v}.skip, label %{block}.step, label %{block}.create', f'{block}.create:',
                f'  %{v}.state = load ptr, ptr %{v}, align 4', call.format(v=v), f'  br label %{block}.step',
                f'{block}.step:', f'  %{v}.next = getelementptr {ty}, ptr %{v}, i32 1', f'  br label %{block}']
    cls = cls.replace('%class', '%{v}.class')
    loop = ['  br label %globals',
            *walk('globals', 'g', '0', 'locals', 'ne', f'  call void @{f}(ptr %{{v}}.state, ptr %{{v}}.init{cls})'),
            *walk('locals', 'l', 'globals', 'own', 'eq', f'  call void @{local[0][0]}(ptr %{{v}}.state, '
                  f'ptr %{{v}}.local, ptr %{{v}}.init{cls})'), 'own:']
    return lines, loop


def add_init_all(ll_text, package, name='kt_init_all', packages=()):
    """`void <name>(void)`: the globals of `package` and its sub-packages created now, file-level ones and those of
    object declarations (and companion objects), @ThreadLocal ones included. Kotlin initialises each on first use;
    called at boot (thread context, before interrupts), no interrupt handler ever does that allocation. A package with
    no Kotlin code is an error. The calls are those of the compiled code, as retarget.py left them: with
    Kotlin/Native 2.5 they go to kmicro_init_global and kmicro_init_thread_local and end with the class.
    The objects of the standard library and of the cinterop `packages` that the program uses come first, from a table
    (library_globals, init_table): the package's own initialisers may use them."""
    if package:
        mine = re.escape(package) + r'[.$][^"]*'
    else:                                      # the root package: its files, and classes outside any package
        mine = '(?:' + '|'.join([r'<root>\$[^"]*', *map(re.escape, root_classes(ll_text))]) + ')'
    with_class = r'((?:, ptr noundef (?:null|@"kclass:[^"]*"))?)\)'      # Kotlin/Native 2.5: the class, null for a file
    pairs = sorted(set(re.findall(
        r'call void @(CallInitGlobalPossiblyLock|kmicro_init_global)\(ptr noundef (@"state_global\$' + mine + r'"), '
        r'ptr noundef (@"kfun:[^"]*\$init_global[^"]*")' + with_class, ll_text)), key=lambda t: t[1:])
    # The @ThreadLocal globals of a file or an object have a state and an initializer of their own. The compiled code
    # runs it after that of the file's other globals, whose state is the first argument (null when there are none).
    local = sorted(set(re.findall(
        r'call void @(CallInitThreadLocal|kmicro_init_thread_local)\(ptr noundef (null|@"state_global\$[^"]*"), '
        r'ptr noundef (@"state_thread_local\$' + mine + r'"), '
        r'ptr noundef (@"kfun:[^"]*\$init_thread_local[^"]*")' + with_class, ll_text)), key=lambda t: t[2])
    if not pairs and not local and not re.search(r'^define [^\n]*@"kfun:' + re.escape(package) + r'[#.]', ll_text,
                                                 re.M):
        sys.exit(f'kmicro: init_all (--init-all): no Kotlin code in package {package or "<root>"} (--package)')
    library = library_globals(ll_text, packages)
    table, loop = init_table(ll_text, library, name, library_thread_locals(ll_text, library, packages))
    return [*table, f'define void @{name}() {{', *loop,
            *[f'  call void @{f}(ptr {st}, ptr {fn}{c.replace(" noundef", "")})' for f, st, fn, c in pairs],
            *[f'  call void @{f}(ptr {gl}, ptr {st}, ptr {fn}{c.replace(" noundef", "")})'
              for f, gl, st, fn, c in local],
            '  ret void', '}']


def c_flags(header, include_dirs=(), defines=()):
    """clang flags that read a C header as qbuild compiles C: the core, newlib, runtime/ and support/ on the include
    path, then the header's own folder and `include_dirs`; `defines` as NAME or NAME=VALUE."""
    root = HERE.parent
    return [*paths.target_flags(), '-isystem', paths.newlib_include(), '-I', root / 'runtime', '-I', root / 'support',
            '-I', Path(header).resolve().parent, *(x for d in include_dirs for x in ('-I', d)),
            *('-D' + d for d in defines)]


def _clang_c(args, what):
    r = subprocess.run([str(a) for a in [paths.clang(), '-x', 'c', '-std=gnu11', *args]], capture_output=True,
                       text=True, encoding='utf-8', errors='replace')
    if r.returncode != 0:
        errs = [l for l in r.stderr.splitlines() if ' error: ' in l or l.startswith('error:')] or r.stderr.splitlines()
        sys.exit(f'kmicro: clang cannot read {what}:\n' + '\n'.join(errs[:10])
                 + '\n(a header it includes is not found? add its folder with -I)')
    return r.stdout


def c_prototypes(*headers, include_dirs=(), defines=()):
    """Names of the functions the headers themselves declare without a body, exactly as a C compiler reads them
    (clang's syntax tree): extern prototypes and prototypes made by macros count; static inline functions, calls
    inside their bodies, inactive #if blocks and the headers they include do not."""
    return list(c_declarations(*headers, include_dirs=include_dirs, defines=defines))


def c_declarations(*headers, include_dirs=(), defines=()):
    """c_prototypes() with each function's C type: name -> 'int32_t (int32_t)'."""
    names = {}
    for h in headers:
        h = Path(h)
        if not h.exists():
            sys.exit(f'kmicro: header not found: {h}')
        tree = json.loads(_clang_c([*c_flags(h, include_dirs, defines), '-fsyntax-only', '-Xclang', '-ast-dump=json',
                                    h.resolve()], h))
        here, state, bodies = os.path.normcase(str(h.resolve())), [None], set()

        def walk(x):                           # clang writes a location's file only when it changes, in this order
            if isinstance(x, dict):
                if 'offset' in x and 'file' in x:
                    state[0] = x['file']
                for v in x.values():
                    walk(v)
            elif isinstance(x, list):
                for v in x:
                    walk(v)
        found = []
        for node in tree.get('inner', []):
            walk(node.get('loc', {}))
            in_header = state[0] is not None and os.path.normcase(os.path.abspath(state[0])) == here
            walk({k: v for k, v in node.items() if k != 'loc'})
            if node.get('kind') != 'FunctionDecl' or node.get('isImplicit') or not in_header:
                continue
            if any(c.get('kind') == 'CompoundStmt' for c in node.get('inner', [])):
                bodies.add(node['name'])
            elif node.get('storageClass') != 'static':
                found.append((node['name'], node.get('type', {}).get('qualType', '?')))
        names.update((n, t) for n, t in found if n not in bodies and n not in names)
    return names


def klib_base(def_file, out, defs):
    """Where the klib of `def_file`, one of the build's `defs`, goes (without .klib): out/<file name>. When another
    .def of the build has the same file name (uart/driver.def, spi/driver.def), out/<file name>-<the first 8 hex
    digits of the SHA-1 of its absolute path>: the two klibs and their key files stay apart."""
    def where(d):
        return os.path.normcase(os.path.abspath(d))
    stem = Path(def_file).stem
    if len({where(d) for d in defs if Path(d).stem.lower() == stem.lower()}) > 1:
        stem += '-' + hashlib.sha1(where(def_file).encode('utf-8')).hexdigest()[:8]
    return Path(out) / stem


def build(srcs, out, libs=(), deps=(), c_api=(), package=None, init_all=None, size=False, hot=None, force=False,
          kotlinc_args=(), include_dirs=(), main=None, defs=(), stack_array_limit=512, stack_array_error=False):
    """Kotlin sources -> [out/k.o] (+ out/bridges.o when the program calls C through cinterop), ready to link with
    the kmicro runtime. A function marked @CName("name") gets that C name (add_cname_aliases), and the program's
    `fun main()` the name kmicro_kotlin_main, which targets/common/kotlin_main.c calls (add_kotlin_main).

    libs     klibs the sources use (cinterop output); deps: other files whose change means a recompile
    c_api    C headers whose prototypes the Kotlin code implements: `int32_t gc_chains(int32_t)` becomes a C name for
             the Kotlin function <package>.gcChains, so C calls Kotlin by plain names (a prototype without its
             Kotlin function is an error; the init_all name may be declared there too)
    init_all the name of a generated C function `void <init_all>(void)` that initialises the globals of <package> and
             its sub-packages, objects included: called at boot, before interrupts, it leaves no first-use
             initialisation of that code to a handler (add_init_all)
    size     minsize for every Kotlin function except those whose symbol matches the regex `hot`
    kotlinc_args  more kotlinc-native options (-Xbinary=latin1Strings=true, -opt-in=..., -language-version ...)
    defs     .def files: cinterop makes each a klib in `out` (C declarations the Kotlin code calls), used as a lib
    include_dirs  folders the .def and c_api headers include from (besides their own, runtime/, support/, newlib)
    main     True: the sources must have one `fun main()` (else an error); False: no kmicro_kotlin_main; None: made
             when there is exactly one main
    stack_array_limit  warn about a function whose arrays on the stack take more bytes (check_stack_arrays);
             stack_array_error makes it an error
    """
    out = Path(out)
    if hot and not size:
        sys.exit('kmicro: hot (--hot) needs size (--size)')
    def_libs = [cinterop(d, klib_base(d, out, defs), [Path(d).parent, *include_dirs], def_headers(d, include_dirs),
                         force) for d in defs]
    libs = [*libs, *def_libs]
    extra = [*(x for lib in libs for x in ('-l', Path(os.path.abspath(lib)).as_posix())), *kotlinc_args]
    for w in compile_ir(srcs, out, extra, [*libs, *deps], force):
        print(w, file=sys.stderr)             # (stdout is kbuild's list of objects)
    ll = retarget(out / 'ir/out.Codegen.ll', out / 'm4.ll', '--no-tls', '--single-core',
                  *(['--size', *(['--hot', hot] if hot else [])] if size else []))
    text, lines = ll.read_text(encoding='utf-8'), []
    if c_api or init_all:
        if package is None:
            sys.exit('kmicro: c_api and init_all (--c-api, --init-all) need the Kotlin package (--package)')
        decls = c_declarations(*c_api, include_dirs=include_dirs)
        names = [n for n in decls if n != init_all]
        lines, missing = add_c_aliases(text, names, package, c_sigs=c_signatures(c_api, names, include_dirs, work=out),
                                       c_texts=decls)
        if missing:
            sys.exit(f'kmicro: no Kotlin function in package {package or "<root>"} for: '
                     + ', '.join(f'{c} (expected {camel(c)})' for c in missing))
        if init_all:
            lines += add_init_all(text, package, init_all, [p for p in map(klib_package, def_libs) if p])
    check_stack_arrays(text, stack_array_limit, stack_array_error)
    check_regex(text)
    if main is not False:
        lines += add_kotlin_main(text, required=bool(main))
    lbd = out / 'ir/out.LinkBitcodeDependencies.ll'
    if lbd.exists():
        cname_lines, errors = add_cname_aliases(lbd.read_text(encoding='utf-8', errors='replace'), text)
        if errors:
            sys.exit('kmicro: ' + '\nkmicro: '.join(errors))
        have = {line.split(' ', 1)[0] for line in lines}
        lines += [line for line in cname_lines if line.split(' ', 1)[0] not in have]   # (also a --c-api name)
    if lines:
        ll.write_text(text + '\n' + '\n'.join(lines) + '\n', encoding='utf-8', newline='\n')
    objects = [lto_object(ll, out / 'k.o'), *bridges(out)]
    (out / 'core.txt').write_text(paths.cpu() + '\n', encoding='utf-8')     # qbuild refuses them for another core
    return objects
