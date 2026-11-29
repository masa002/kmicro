# Kotlin® on kmicro: what works

Each row was checked by building a test program twice, for the host with the stock Kotlin/Native runtime and for
kmicro on an emulated Cortex-M4 (QEMU), and comparing the output ([tools/difftest.py](../tools/difftest.py)), or by
running it on kmicro alone where the host output naturally differs (time, memory, C interop). The kmicro side runs
on the default 16 KB heap; a program that needs more says so, with the reason, in a `// difftest: heap` line, and the
notes below give the costs. The programs are in [tests/diff](../tests/diff); the `d_known_*.kt` ones show what does
not work and run only when named.

- **works**: behaves as on stock Kotlin/Native; for the standard library, the output is byte-identical.
- **partly**: works with the limits in the note.
- **does not work**: fails as the note says.
- **not supported**: left out by design (it needs threads or an OS); the note says what happens instead.
- **not applicable**: not part of Kotlin/Native either, or deprecated with an error.

This page describes Kotlin/Native 2.4.21 on the current kmicro and changes as fixes land. The rows were checked
for the default core, the Cortex-M4F; [roadmap.md](roadmap.md#targets) lists the other cores kmicro builds for,
from the Cortex-M0 to the Cortex-M85, and what was checked on each.

| feature | status on kmicro | note |
|---|---|---|
| **Language** | | |
| classes, open/abstract, overrides, super calls, init order | works | difftest probes, also under GC stress and --size |
| interfaces with default methods/properties, diamond `super<A>.f()` | works | |
| sealed classes/interfaces, exhaustive `when`, guards in `when` | works | guards need no flag in 2.4.21 |
| data classes, `data object`, destructuring, componentN | works | |
| enum classes (entries, valueOf and its error, abstract members) | works | |
| objects, companion objects, first-use init order | works | |
| nested, inner, local, anonymous classes, object expressions | works | |
| constructors, default/named arguments, vararg and spread | works | |
| properties: custom get/set, lateinit, `by lazy` (all modes) | works | |
| delegated properties: observable, vetoable, notNull, map, provideDelegate | works | |
| class delegation (`by`) | works | |
| generics: variance, star projections, bounds, `where`, reified | works | |
| value classes | works | write `value class`; `@JvmInline` does not exist on Kotlin/Native |
| typealias, typeOf, KClass simpleName/qualifiedName, isInstance | works | |
| extension functions/properties, infix, operator overloading | works | |
| lambdas, closures, function references, fun interfaces/SAM | works | |
| inline functions, crossinline/noinline, non-local return/break/continue | works | |
| scope functions, DSL builders, buildString/buildList/buildMap | works | |
| smart casts, safe calls, elvis, `!!`, `as`/`as?` messages | works | messages as in stock Kotlin/Native |
| ranges, progressions, loops, labeled break/continue | works | |
| string templates, raw strings, `$$` multi-dollar strings | works | |
| context parameters | works | no flag needed in 2.4.21 |
| annotations, @OptIn/@RequiresOptIn, @Deprecated | works | |
| unsigned types, bitwise ops, overflow, numeric conversions | works | |
| tailrec | works | 100000 deep |
| deep recursion | partly | no StackOverflowError: on the qemu-l475 target an MPU guard below the stack stops the program with 'kmicro fault: stack overflow' (exit 99); a board needs the same guard, 4 KB there: larger than any frame of the runtime (1024 B) and of the standard library (2976 B, `Regex`), so only a larger frame of the program could step over it |
| large constant-size local arrays | partly | placed on the stack (up to 64 KB per function); kbuild warns above 512 B (`--stack-array-limit`, `--stack-array-error`); `tools/frames.py` shows the largest frames |
| reading a non-null property before it is initialised (null read) | partly | the host segfaults; on qemu-l475 kmicro stops with 'kmicro fault: null pointer access' (exit 99), not a catchable exception |
| public function with a backtick name containing spaces | does not work | the C export of -p static fails, and kbuild names the cause; private/internal works |
| assert() | not applicable | not evaluated without -ea, as in stock Kotlin/Native |
| `@CName` | works | same type rules as `--c-api`: primitives, unsigned numbers and pointers. An exception that leaves the function goes on through the C code that called it, to the Kotlin code that called that C code; stock Kotlin/Native's C export stops the program there |
| unicode identifiers, long string constants | works | |
| many top-level reference properties | works | more than `KM_GLOBALS` (160) needs `-D KM_GLOBALS=N` for the runtime; the panic names the macro |
| **Exceptions** | | |
| throw/catch/finally, nested, rethrow, throw in finally, catch order | works | also under GC stress |
| standard exception messages (div by zero, index, cast, NumberFormat, lateinit, require/check) | works | byte-identical |
| cause chains, addSuppressed, `use`, Result/runCatching | works | |
| exceptions from init blocks, lazy, toString, sequences, file initializers | works | |
| stack trace of a single exception (getStackTrace, stackTraceToString) | partly | addresses, at most 12 frames (`KM_TRACE_MAX`), the nearest to where the exception was created, and nothing tells a program that a trace was cut (the uncaught-exception report does); `tools/symbolize.py` names them (with file:line under `-g`); LTO folds inlined functions into their callers |
| printStackTrace()/stackTraceToString() with cause or suppressed | works | |
| uncaught exception report | works | what `printStackTrace()` prints: `toString()` of each exception, its frames (addresses, as above), its suppressed exceptions and every cause (`d_uncaught_report`); at most 16 exceptions (`KM_REPORT_MAX`). Where a trace had more than 12 frames or the report more than 16 exceptions, a line says that some were left out, with the name of the limit. A class's own `toString()` is Kotlin code that may allocate: on a full heap the report then ends in the out-of-memory report, and inside an interrupt handler it is not called (the line is the class and the message) |
| setUnhandledExceptionHook | works | not for an exception that escapes an interrupt handler; the C hook `kmicro_on_uncaught` runs in every case |
| processUnhandledException | works | |
| terminateWithUnhandledException | works | |
| OutOfMemoryError | partly | catchable only for one request larger than the heap; heap exhaustion stops the program with a report (stock aborts too) |
| **Coroutines** | | |
| suspend functions, lambdas, references, suspend interface members | works | |
| startCoroutine/createCoroutine, suspendCoroutine, intercepted continuations | works | |
| CoroutineContext elements, ContinuationInterceptor | works | |
| try/finally across suspension points | works | |
| sequence/iterator builders | works | |
| event loop with timers, GC while suspended | works | |
| **Memory** | | |
| garbage collection, cyclic garbage, wide graphs | works | precise non-moving mark-sweep |
| GC.collect / collectCyclic | works | not inside an interrupt handler |
| GC.schedule | partly | collects at once (and does nothing inside an interrupt handler) |
| GC.lastGCInfo | partly | the last collection: its number, its start and end (the one pause), the roots, the objects marked, kept and swept, and the heap in use before and after, under the name `heap` (`d_gc_info`). Collections are timed with the board hook `kmicro_time_ns` from the first read on: a read is null until a collection has run after the first read, and always on a board without the hook. The second pause and `postGcCleanupTimeNs` are null |
| GC heap tuning (autotune, targetHeapBytes, ...) | partly | the getters say what is true of the one arena: `autotune` false, `targetHeapBytes`, `minHeapBytes` and `maxHeapBytes` the heap (`KM_HEAP_BYTES`), `pauseOnTargetHeapOverflow` true (an allocation that finds the heap full collects at once), `regularGCInterval` what `Duration.INFINITE` gives on the stock runtime (no collection on a timer); `heapTriggerCoefficient`, `targetHeapUtilization` and every setter stop the program with '... is not supported on kmicro' |
| Debugging.dumpMemory, ImmutableBlob, MemoryUsageInfo.peakResidentSetSizeBytes, the settings of GC.MainThreadFinalizerProcessor | not supported | the program stops with '... is not supported on kmicro'; GC.MainThreadFinalizerProcessor.available is false |
| WeakReference | works | `get()` is null from the collection that finds the object dead; each one takes 16 B of heap besides itself; an interrupt handler may call `get()` |
| createCleaner | works | the action runs once, on the one thread there is: at the next allocation after the collection that found the object dead, or before `GC.collect()` returns; never inside an interrupt handler, and not while the initializer of a file or of an object runs: after it (`d_cleaner_init`); a Cleaner holds one of the `KM_STABLE_REFS` (16) slots until then; a full table collects first and runs the actions that are due, also when it is an action that finds it full (`cleaner_slots`) ([the rules](writing-kotlin.md#cleaners-and-weak-references)) |
| @ThreadLocal objects and properties | works | |
| dead objects referenced by frame slots | partly | stay alive until the function returns; matters on a small heap |
| **Concurrency** | | |
| AtomicInt/AtomicLong/AtomicBoolean/AtomicReference (both APIs), @Volatile | works | also atomic against interrupt handlers, reference CAS and exchange included |
| AtomicIntArray/AtomicLongArray/AtomicArray | works | |
| Worker | not supported | single-threaded runtime: the program stops with '... is not supported on kmicro' |
| synchronized | not applicable | not in the Kotlin/Native stdlib |
| **Collections and sequences** | | |
| List/Set/Map/ArrayDeque, all common operations and errors | works | byte-identical, also under GC stress |
| arrays of all primitive types, Array<T>, content* functions | works | |
| UIntArray/UByteArray | works | |
| sequences, generateSequence, sequence builder | works | |
| shuffle/shuffled/random on collections | works | |
| **Strings and text** | | |
| String functions, StringBuilder, split/replace/trim/pad | works | byte-identical |
| uppercase/lowercase, Char classification, digitToInt | works | the Unicode tables stay in flash and have no first use, so an interrupt handler may classify and convert characters; Char.category and isTitleCase() create the 30 CharCategory entries (984 B) on first use |
| encodeToByteArray, strict decoding | works | |
| decodeToString of invalid or truncated UTF-8 | works | |
| println of a string containing U+0000 | partly | the default `kmicro_write` drops the U+0000 itself and prints the rest; a board's `kmicro_write` gets it |
| Latin-1 string mode (-Xbinary=latin1Strings) | partly | `kbuild.py --kotlinc -Xbinary=latin1Strings=true` enables it; one test, `strings_latin1`, runs the string checks of run_all in this mode, difftest does not use it |
| String.format | not applicable | not in the Kotlin/Native stdlib |
| **Numbers** | | |
| integer parsing, toString(radix), arithmetic, bit operations | works | byte-identical |
| Double/Float toString, rounding, toBits | works | byte-identical |
| String.toDouble/toFloat/toDoubleOrNull | works | no Regex engine; runs on the 16 KB default heap |
| kotlin.math | partly | newlib libm: results within 2 ulp of stock |
| unsigned types: arithmetic, parsing, printing | works | |
| **Regex** | | |
| matches/find/findAll/groups/named groups/replace/split, options | partly | does not fit 256 KB of flash without `--size`: a program that uses Regex is about 324 KB of flash (242 KB with `--size`), and kbuild warns when a program uses it; the first pattern keeps 11.5 KB of the heap and three small ones peak at 15.7 KB, nearly the whole 16 KB heap ([costs](writing-kotlin.md#memory)) |
| lookaround, backreferences, lazy/possessive, Unicode classes | partly | does not fit 256 KB of flash without `--size`, as every use of Regex; `\p{L}` alone runs on the 16 KB heap (13.1 KB kept); about 30 patterns created in one function run out of memory even at 64 KB (`d_known_regex_heap`) |
| many patterns, one after the other | partly | the engine keeps the tables of the character classes it has met (about 17 KB after 20 different patterns), and they end up spread over the heap: a pattern that needs one large block then finds none although memory is free. A class with a supplementary character (`[😀-😂]`) needs 16 KB in one piece. `GC.collect()` after a pattern is made or dropped keeps the free memory together: `d_regex_spread` runs its patterns on a 48 KB heap that way, and stops at the 37th without it, on 64 KB too ([why](writing-kotlin.md#memory)) |
| deep backtracking over long input | does not work | needs ~64 KB of stack; stops with 'kmicro fault: stack overflow' (exit 99) |
| RegexOption.CANON_EQ | not supported | throws IllegalArgumentException: 'RegexOption.CANON_EQ is not supported on kmicro' |
| **Time and random** | | |
| Duration arithmetic, toString(), parse, ISO format, toComponents | works | |
| Duration.toString(unit, decimals) | works | |
| Random(seed), Random.Default, random(), shuffled() | works | Random.Default takes its seed from the board hook `kmicro_random_seed` (the QEMU targets seed it from the clock); without one it repeats after every reset |
| measureTime, TimeSource.Monotonic | works | through the board hook `kmicro_time_ns` (the QEMU targets have it); without it the program stops naming the hook |
| Clock.System.now() | works | through the board hook `kmicro_wall_time_ns` (the QEMU targets have it) |
| getTimeMillis/measureTimeMillis, kotlin.native.internal.GC, @SharedImmutable | not applicable | deprecated with ERROR since 2.1 |
| **Other stdlib** | | |
| Uuid parse/toString/fromLongs/fromByteArray | works | |
| Uuid.random() | partly | needs the board hook `kmicro_random_bytes` (a hardware random number generator); without it, as on QEMU, the program stops naming the hook |
| HexFormat, Base64 | works | |
| Pair/Triple, comparators, lazy, require/check/TODO | works | |
| kotlin.native.Platform | works | osFamily UNKNOWN, cpuArchitecture ARM32, isLittleEndian true, canAccessUnaligned false, isDebugBinary false, getAvailableProcessors() 1, programName null |
| exitProcess | works | calls the board's `kmicro_exit(status)` |
| readln/readlnOrNull | works | through the board hook `kmicro_getc`; without it the input is empty |
| ByteArray.getIntAt/setIntAt family | works | |
| findAssociatedObject | works | |
| **C interop** | | |
| calling C functions with scalars and pointers, C strings | works | `kbuild.py --def FILE.def` runs cinterop |
| C globals, #define constants, enums, struct fields, sizeOf | works | |
| variadic C functions | works | |
| memScoped, usePinned/addressOf (on a String too), readBytes, cValuesOf, vectorOf | works | `d_natives` |
| nativeHeap alloc/free in any order | works | freed blocks are reused and merged with their neighbours |
| native memory beyond `KM_INTEROP_BYTES` (1 KB) | partly | throws OutOfMemoryError; raise the arena with `-D KM_INTEROP_BYTES=N` |
| structs by value (CValue, useContents, cValue{}) | works | [tests/cinterop_shapes](../tests/cinterop_shapes), structs of floats and doubles included, on cores with and without an FPU. Not on a core without an FPU: a struct of floats returned through a C function pointer that Kotlin calls; kbuild stops with a message |
| staticCFunction callbacks | works | an exception thrown inside one comes back through C to a Kotlin try around the C call, as on stock ([tests/cinterop_shapes](../tests/cinterop_shapes)) |
| header static inline functions, with loops, inline assembly or restrict pointers | works | |
| StableRef | works | at most `KM_STABLE_REFS` (16) live at once, the Cleaners whose actions have not run included |
| C calling Kotlin by plain names (--c-api) | works | the prototypes are checked against the Kotlin functions; an exception goes on through C as for `@CName` |
| platform.posix | partly | the string functions, `snprintf` and `printf` work, and `printf` prints where `println` does ([tests/stdio](../tests/stdio)). They are newlib-nano's: `%d %i %u %x %X %o %c %s %ld %lu` with widths and flags work; `%f %e %g` print nothing unless the link has `_printf_float` (10 to 13 KB of flash, [porting.md](porting.md#the-link)); there is no `ll`, `hh` or `z` length, so `%lld` prints `ld` and every argument after it is read from the wrong place (a `%s` there faults): print a `Long` with `%s` and `toString()`. `errno` and `set_posix_errno` are newlib's errno, which the C functions set and `strerror` explains; the `E...` constants are glibc's numbers, which are newlib's from `EPERM` to `ERANGE` (1 to 34), from `ENOSTR` to `EPROTO` (60 to 71) and for `EOPNOTSUPP`, `EPFNOSUPPORT`, `ECONNRESET`, `ENOBUFS` and `ECONNREFUSED`, and not for the others (glibc's `EDEADLK`, 35, is newlib's `ENOMSG`). `usleep` and `sleep`, which newlib does not have, are the runtime's: they wait on the board clock `kmicro_time_ns`, which must go on where they are called ([porting.md](porting.md#the-link)), and `nanosleep` and `clock_gettime` are missing. `time` and `gettimeofday` give the board's wall clock (`kmicro_wall_time_ns`), -1 without it; the klib's other functions and structs with a `time_t` (`localtime`, `gmtime`, `ctime`, `difftime`, `struct timespec`) are glibc's, whose `time_t` has 32 bits, newlib's 64, and read or write the wrong bytes |
| **Build and tools** | | |
| a Kotlin-only program with `fun main()` | works | link [targets/common/kotlin_main.c](../targets/common/kotlin_main.c) as the C main |
| interrupt handlers written in Kotlin | works | the allocation guard covers the runtime's own allocations and collections; isr_check reads the vector table; [examples/irq](../examples/irq) |
| --init-all | works | file-level globals, objects, companions and sub-packages, `@ThreadLocal` ones included; and the standard-library objects of cinterop pointers, native memory, unsigned ranges, Random and Duration that the program uses |
| --size --hot | works | |
| board build | works | [porting.md](porting.md): the board contract, start-up, runtime flags, linker script and libraries; [examples/selftest/stm32l431](../examples/selftest/stm32l431) is a complete one |
| Windows paths with spaces or non-ASCII characters | partly | folders work; a file name outside the ANSI code page fails in the xPack tools |
| program start with an inlined floating-point main | works | |
