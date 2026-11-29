# Changelog

What changed in each release of kmicro. [docs/roadmap.md](docs/roadmap.md#releases-and-versions) says how versions
are numbered. The open problems are the [issues](https://github.com/masa002/kmicro/issues).

## 0.3.1 (2026-11-29)

The fixes of the three most serious problems that a check of the whole repository after 0.3.0 found (#387 to
#474). Each gave a wrong program without a message: a Kotlin exception that came back through C skipped the `catch`
and `finally` of the Kotlin function that had called C, isr_check passed an interrupt handler that allocates when the
image was built with `kbuild --size`, and `Double` sums were one unit in the last place off for some operands on the
cores without a double-precision FPU, the default Cortex-M4F among them. The other problems of that check are open
([Known issues](#known-issues), below). The supported compiler is still Kotlin/Native 2.4.21.

### What a build script or a board has to change

- **Rebuild a firmware that calls C through cinterop** (#400). An exception thrown in a `staticCFunction` now
  reaches a `try` around the C call that ran it, where the program stopped with `Uncaught Kotlin exception` (exit
  98). One thrown by a Kotlin function that C calls by its C name (`@CName`, `--c-api`) now reaches the `catch` and
  `finally` of the Kotlin function that called that C code, where it passed them. A program or a test that expected
  the stop now goes on in the `catch`. An image grows by the landing pads of its calls of C functions that can
  unwind (newlib's `printf`, `strtol` and `time`, the program's own C): by 0.1 to 0.6 KB in the tests on cortex-m4f.
  A program whose C calls are all inline functions that cannot throw keeps its size.
- **Rebuild a firmware for a core without a double-precision FPU that uses `Double`** (#453). On these 16 cores,
  the default cortex-m4f among them, `Double` addition and subtraction and the conversions of `Int`, `UInt`, `Long`,
  `ULong` and `Float` to `Double` are the runtime's ([runtime/dadd.c](runtime/dadd.c)), not libgcc's; a board that
  compiles `runtime/*.c` gets the file without a change ([docs/porting.md](docs/porting.md#the-link)). A sum that
  libgcc rounded the wrong way changes in its last bit. On QEMU a sum takes 72 instructions on cortex-m4f and
  arm926ej-s, where libgcc's took 57 and 51, and 124 on cortex-m0plus (119); the conversions take fewer
  (`Int.toDouble()` 11 instead of 27 on cortex-m4f). The functions take less flash than libgcc's: in a C program
  that adds, subtracts and converts, 1.1 KB on cortex-m4f as before and 1.3 KB on cortex-m0plus, where they took 6.2
  KB. On the Thumb-1 cores (M0, M0+, M1, M23) a NaN result has the bits it has on the other cores; only
  `toRawBits()` and C code see them.
- **isr_check fails more images** (#407). It follows a call through a register that holds the address of a function,
  which a build for size (`kbuild --size`, C with `-Oz`) makes when one block calls a function three times or more.
  An image built with `--size` alone now fails where a handler reaches an allocation that way, and `--boxing` lists
  the boxes called that way. The new `--strict` also fails a handler that still has a call through a pointer that
  isr_check cannot follow (a virtual call, a C function pointer), even when `--callback` names the functions it
  reaches; without it the exit status is what it was.
- Nothing changes in `runtime/kmicro.h`, in the options of kbuild and qbuild, or in the QEMU targets.

### Fixed

- **A Kotlin exception that came back out of a C call skipped the `catch` and `finally` of the Kotlin function that
  made the call (#400).** retarget.py gave the cinterop bridges `nounwind`, and the link then dropped the compiler's
  handler at the call. A lock, a `memScoped` block or a `use { }` around the call into C stayed as it was and the
  program went on, or it ended with `Uncaught Kotlin exception` although a `catch` matched. The bridges may unwind
  now (#476). The documents called the stop of a throwing `staticCFunction` the behaviour of stock Kotlin/Native;
  stock catches it in the caller's `try`, as kmicro now does. Not changed: an exception that leaves a Kotlin function
  called by its C name goes on through the C code, where the C export of stock Kotlin/Native stops the program
  (#406 asks whether kmicro should stop there too).
- **isr_check passed an allocating handler in an image built with `kbuild --size` (#407).** It counted the calls
  through a register as indirect calls, printed a note and exited 0 with `no path to an allocation`, while the
  program stopped with the allocation panic. It follows those calls now (#475), and `--strict` is new (#477).
- **`Double` addition and subtraction could be one unit in the last place off (#453)** on the twelve cores whose
  libgcc does them in its ARM and Thumb-2 assembly: arm7tdmi, arm926ej-s, cortex-a7-nofp, cortex-m3, cortex-m4,
  cortex-m4f, cortex-m7-sp, cortex-m33, cortex-m33f, cortex-m55-nofp, cortex-m85-nofp and cortex-r5. For two operands
  of opposite sign whose exponents differ by exactly 33, the larger a power of two or barely above, the sum was cut
  towards minus infinity: `1024.0 - 1.2e-7`, `4294967296.0 - 0.6`, and newlib's `tanh` and `expm1` near 1. The cause
  is libgcc's routine (`_arm_addsubdf3.o`, from `ieee754-df.S`), which a program of libgcc alone shows as well. The
  runtime has its own routine now (#478). It was compared with the `double` arithmetic of a PC on 5.6 billion
  results, with no difference.
- **Documentation:** the sizes, sample outputs and counts that the documents quote are measured again (#479). The
  selftest is 0.7 to 0.9 KB smaller on the twelve cores above.

### Tests and CI

- New run_all tests: `cinterop_through_c` and `cinterop_throws_size` (an exception through C, also with `--size`),
  `isr_size_alloc` (a handler built with `--size` that allocates: isr_check and `--boxing` must fail it),
  `double_add` (the sums of #453) and `double_sweep` (448,100 sums, differences and conversions of every kind,
  against the results of a PC, which the cores with a double-precision FPU give as well). `cinterop_callback_throws`
  expects the `catch` now. The irq example is also checked with `isr_check --strict`.
- New difftest program: `d_double_add`. New tool tests: the calls through a register in real listings of cortex-m4f
  and cortex-m0plus code, the names that `runtime/dadd.c` defines against the libgcc of each core, and the
  attributes that retarget.py gives the bridges.

### Tested with

- Kotlin/Native 2.4.21 with the LLVM 21 it downloads, xPack GNU Arm Embedded GCC 15.2.1-1.1, xPack QEMU Arm 9.2.4-1
  ([toolchain/versions.txt](toolchain/versions.txt)); Python 3.10 (the unit tests) and 3.12 in CI.
- Hosts: Windows and Linux x64, both in CI. macOS is untested.
- Cores: as for 0.3.0. run_all passes in CI for cortex-m0plus, cortex-m3, cortex-m4, cortex-m4f, cortex-m7,
  cortex-m23, cortex-m33, cortex-m33f, cortex-m55, cortex-a7, cortex-r52, arm926ej-s, arm1176jzf-s and arm7tdmi on
  QEMU ([docs/roadmap.md](docs/roadmap.md#targets)).
- Suites: 116 run_all tests, on the default core also with a collection at every allocation; 52 difftest programs,
  the same way, and once a week for cortex-m0plus, cortex-m33 and cortex-m55; 317 tool tests.
- In the run of CI started by hand on main with the code of this release (run 46235186959, at dd75a1b), every job
  passed: arm1176jzf-s and arm7tdmi, difftest with 52 programs the same as stock in each of its five runs, and the
  job for the newest Kotlin release, 2.5.0-RC2, with run_all 115 passed and 1 skipped, as with 2.4.21.

### Known issues

- The board times in the README are from a runtime older than 0.1.0; the run has not been repeated (#111).
- Kotlin 2.5 is not supported yet (#149).
- The other 85 problems that the check after 0.3.0 filed (#387 to #474) are open. These can give a wrong result, a
  hang or a missing report without a message:
  - `toDouble()` of text just below the smallest normal `Double` gives a wrong neighbour (#431).
  - cinterop: kbuild reads the headers of a `.def` file with the predefined macros of the ARM1176 on Linux, whatever
    the core, so a struct under `#if __ARM_ARCH` can differ from the C code's (#441); on a core without an FPU, a
    header inline function that returns a struct of floats and is passed to C as a callback gives a wrong result
    (#449); the `time_t` functions of `platform.posix` read the wrong bytes (#403); `--c-api` accepts some prototypes
    that do not match (#446, #450).
  - `exit()`, `abort()` and a failed `assert()` hang (#401); newlib's `malloc` never fails and hands out the
    memory of the running stack (#390); on a nearly full heap an uncaught exception is not reported (#461); the
    periodic interrupt of the raspi0 target stops for 71 minutes after one late tick (#452).
  - isr_check still passes some handlers that allocate or stop: one that runs a collection (#408), calls through a
    linker thunk (#412) or an interface (#414), the first use of globals (#418), and an ARM926EJ-S image checked
    without `KMICRO_CPU` (#409). frames.py misses an `alloca` aligned above 8 bytes (#411).

  The others are tests that do not notice a break, document fixes and design questions.

## 0.3.0 (2026-11-28)

kmicro builds for the ARMv8.1-M cores (Cortex-M55 and M85) and, for the first time, for cores outside the M
profile: Cortex-A and Cortex-R cores, and ARM cores from before the Cortex names, the ARM1176JZF-S, the ARM926EJ-S
and code for the ARM7TDMI, all tested on QEMU. `WeakReference`, `createCleaner` and `GC.lastGCInfo` work, and so do
`errno`, `usleep`, `sleep`, `time` and `gettimeofday` of `platform.posix` and the getters of the GC tuning
properties. A new tool, insn_check, checks that an image holds only instructions of its core, and the tools that
check an image report more than before. The problems that 0.2.1 listed as open (#213 to #238) are fixed. The
supported compiler is still Kotlin/Native 2.4.21.

### What a build script or a board has to change

- **The checks of an image fail more images:**
  - `frames.py` lists a function whose frame has a computed size (`alloca()`, a variable-length array) with a `+`,
    and `--limit` fails on it unless the new `--allow FUNCTION` names it; an image without symbols is an error
    (#222). It also counts a constant taken from sp as a negative number or after the prologue (#311), and a loop
    that takes stack on every pass, as GCC compiles a constant `alloca()` in a loop (#347). It follows the depth of
    the stack through each function (#355): an argument area that clang takes before a call and gives back after it
    counts once, not once for every call, and a push after the prologue or a store that moves sp counts, so some
    frames of libgcc and newlib are larger, by up to 16 bytes (`__aeabi_ldivmod`, `__aeabi_uldivmod`, the
    `__aeabi_dcmp*` functions). A Thumb-1 `bl` to an address inside its own function is a branch (#364). The
    stack-guard check of run_all and difftest follows the same rules.
  - `isr_check.py --boxing` exits 1 on the boxes it missed where LTO had inlined the box function: retarget.py
    keeps the box functions of the integer types out of line (#240). On cortex-m4f the selftest runs 0.08 % more
    instructions, and a loop that puts 64 Ints into an `ArrayList<Int>` and takes them out again 1.4 to 14.8 % more.
    isr_check also lists the first use of `@ThreadLocal` globals as a `LAZY` line (#346).
  - `insn_check.py` is new (below), and run_all runs it on three images of the core it builds (#278).
- **isr_check fails fewer correct handlers:** what a function of the standard library does once it can only throw
  is left out of the report, such as the exception of `digitToInt()`, of `Duration` or of `nativeHeap.alloc` when
  the arena is full (#315, #335); a `throw` in the program's own code is still reported. An instruction is left out
  only when every way from it ends in such a throw: a loop on the way, as a firmware's main loop that a
  `digitToInt()` branches off, is reported (#364), and so is a call of the program's own code there, which can
  throw the program's exception or never return; a call through a register on such a way is counted with the
  handler's indirect calls (#379). isr_check does not see a `catch`: a library exception that a handler catches
  itself still allocates, and it is left out of the report (#367, [docs/writing-kotlin.md](docs/writing-kotlin.md)).
  The jump of a `switch` in ARM code is no indirect call (#328), and a vector table at the start of the code section
  (`--vectors .text`) ends at the first function (#251).
- **kbuild** misread a kotlinc-native option typed as for kotlinc-native, without `--kotlinc` or with one
  `--kotlinc` for an option and its value; it now stops with an error that shows the working command line (#246,
  #266, #345). Each word goes through its own `--kotlinc` (`--kotlinc -language-version --kotlinc 2.3`, or
  `--kotlinc -language-version=2.3`), and a klib through kbuild's own `-l`. kbuild writes its standard output and
  error as UTF-8 (#280).
- **`--init-all`** also creates `@ThreadLocal` globals and objects (#217), and the objects of the standard library
  that pointers, native memory, unsigned ranges, `Random` and `Duration` need, from a table in a section `km_init`
  (#314). A board's linker script leaves that section to ld.lld, which places it with the read-only data and
  defines `__start_km_init` and `__stop_km_init`, or gives it an output section of its own name,
  `km_init : { *(km_init) } > FLASH`. A script that takes it into another output section, such as `*(km_init)` in
  `.text`, now fails the link with `undefined hidden symbol: __start_km_init`, where `kt_init_all()` skipped the
  table without a word (#370). Do not `KEEP` it ([docs/porting.md](docs/porting.md)). Linkers other than ld.lld were
  not tried. In a program that uses `Random`, `kt_init_all()` calls the board's `kmicro_random_seed()`, so call it
  after the board code that the hook needs; it takes no native memory (#362). It finds the struct types of a `.def`
  file under the package that cinterop gives the file, also for a name with dots or a `package:` line (#348).
- **The uncaught-exception report** prints what stock `printStackTrace()` prints: each suppressed exception with its
  causes, then the causes, and a class's own `toString()` (#257). It prints at most 16 exceptions in all, where it
  printed 8 of a cause chain, and a line says where a trace or the report was cut (#334); `-D KM_TRACE_MAX=N` and
  `-D KM_REPORT_MAX=N` change the limits of 12 frames and 16 exceptions (#332). A trace no longer begins with a
  `kotlin.Throwable#<init>` frame when ld.lld merged the unwind entry of that function (#270). A script that compares
  the report follows.
- **The first-use panic of an interrupt handler** ends with the address of that use, ` at 0x...`, which
  `tools/symbolize.py` names (#275).
- **`runtime/kmicro.h`** includes the new `runtime/km_cpu.h` (#212). No board hook is new, and some have more
  callers. `kmicro_time_ns()` also times each collection once `GC.lastGCInfo` was read (#269), and `usleep` and
  `sleep` wait on it, so it must go on where they are called: a clock that counts timer interrupts stands still in an
  interrupt handler and with interrupts masked (#357, #380). `kmicro_wall_time_ns()` also gives newlib's `time()`
  and `gettimeofday()`, from C too, through a weak `_gettimeofday` of the runtime, which takes a null `timeval`,
  gives the `timezone` UTC and fails with `ENOSYS` on a board without the hook (#366, #380). `kmicro_random_seed()`
  is called by `kt_init_all()` (above). The runtime's `usleep`, `sleep`, `_gettimeofday` and `__errno_location` are
  weak: a board's own takes their place. `kmicro_gc()` runs the actions of the Cleaners it found dead after its
  collection (#231).
- **difftest:** `ulp N` counts the values of the type between two numbers on their bit patterns (#241). The host
  programs are built once for every core, in `build/diff/host`, and again when the compiler changes (#262, #312).
  The line that kmicro's report prints under a trace it cut is no difference (#365).
- **Other tools whose output changes:** symbolize.py names a function without a size, as a reset entry written in
  assembly (#245); irstat.py prints whole Kotlin names and counts overloads apart (#274); gen_regs.py computes
  constants with the types of C and leaves out, with a warning, a value that no 32-bit type holds, an enumerator
  that a header gives two values and a macro that it defines twice with different values (#214, #290);
  `missing_natives.py --check --ir` no longer lists the cinterop bridges (#253); `toolchain/paths.py` takes only
  folders, not a downloaded archive next to one (#242); `toolchain/binutils.py` tells objdump the architecture of
  an ARMv8.1-M core (#254), and of the ARM1176JZF-S and the ARM926EJ-S, whose images carry the build attributes of
  an older architecture from newlib (#375).

### Cores

- `--cpu` (kbuild, qbuild, run_all, difftest, or `KMICRO_CPU`) takes new entries;
  [docs/roadmap.md](docs/roadmap.md#targets) says what was checked on each:
  - ARMv8.1-M: `cortex-m55` and `cortex-m85` with the FPU and MVE, each also as `-nomve` (the FPU only) and `-nofp`
    (neither) (#235, #244). They run on QEMU `mps3-an547` (`qbuild --target an547`, #228), Cortex-M85 code on its
    Cortex-M55: QEMU has no Cortex-M85. The compiler puts MVE instructions into ordinary code, so the reset entry
    enables CP10 and CP11, as the start code does when `__ARM_FP` is defined. PACBTI is not used.
  - Cortex-A: `cortex-a7` on QEMU `virt` (`--target virt`: ARM-code vectors, MMU guards, a GIC v2; #249, #264), and
    `cortex-a7-nofp`, `cortex-a5`, `cortex-a8`, `cortex-a9` and `cortex-a15`, whose code runs on that Cortex-A7
    (#282, #292).
  - Cortex-R: `cortex-r52` (ARMv8-R) on QEMU `mps3-an536` (`--target an536`: the start code leaves Hyp mode, an
    ARMv8-R MPU, a GIC v3; #271, #277), and `cortex-r5` and `cortex-r5f` (ARMv7-R), whose code runs on the
    Cortex-R52 (#276, #292). A Cortex-R5 board needs start code of its own.
  - ARM cores from before the Cortex names, built as ARM code: `arm1176jzf-s` (ARMv6KZ with VFPv2, the core of the
    first Raspberry Pi) on QEMU `raspi0` (`--target raspi0`, a Raspberry Pi Zero: the vectors at VBAR, MMU guards,
    the interrupt controller of the BCM2835; #352, #369), and `arm926ej-s` (ARMv5TEJ, no FPU) on QEMU `versatilepb`
    (`--target versatilepb`: the vectors at 0xFFFF0000, MMU guards, the PL190; #375). `arm7tdmi` (ARMv4T) builds
    the code of the ARM7TDMI, which runs on the TI925T of `versatilepb` (`--target versatilepb-ti925t`, the
    default for it): QEMU has no ARM7 core (#378). The xPack GCC has no multilib of ARMv6: the ARM1176JZF-S links
    the newlib and libgcc of ARMv5TE with VFPv2, the other two those of ARMv4T with soft float.
- On a Cortex-A or R core the runtime masks interrupts through the CPSR and knows a handler by the mode (#212). A
  board's interrupt entry must call the handler without leaving IRQ mode. The QEMU start code calls `IRQ0_Handler` to
  `IRQ99_Handler` from a table in a section `.irq_handlers`, which isr_check reads as a table of handlers
  (`--handlers SECTION` for another name, #243), and marks its entry with `_sirq_entry` and `_eirq_entry`, so that
  a panic in a handler names the handler (#325); the start code of raspi0 and versatilepb does the same for the 72
  and 32 inputs of their interrupt controllers. [docs/porting.md](docs/porting.md) has a section on each profile and
  one on the ARM cores from before the Cortex names.
- The runtime and `support/hw.c` compile for the ARM cores from before the Cortex names (ARM11, ARM9, ARM7), with
  the interrupt mask and the atomics they need (#327), and frames.py and isr_check read ARM code (#328). None of
  these cores has run on a board. An ARM7TDMI itself was not run either: it has no CP15, so no MMU, no guards and
  no wait for an interrupt, and its vectors are at address 0; a board with one needs start code of its own. The
  other ARM11, ARM9 and ARM7 cores are no entries.

### New in the runtime

- **`WeakReference` works** (#215): `get()` gives the object while something else holds it, and null from the
  collection that finds it dead. It does not allocate, so an interrupt handler may call it. A reference takes 16
  bytes of heap.
- **`createCleaner` works** (#231): the action runs at the next allocation after the collection that found the
  object dead, or before `GC.collect()`, `GC.schedule()` or `kmicro_gc()` returns, never in the collector or in an
  interrupt handler. Each Cleaner holds one of the 16 `KM_STABLE_REFS` slots until its action has run. An
  allocation runs the actions of dead Cleaners before it gives up (#308), the slots of all dead Cleaners are free
  before the first action runs (#324), and no action runs while a file's globals are being created (#329).
- **`GC.lastGCInfo`** describes the last collection (#269). It is null until a collection has run after the first
  read, and always on a board without `kmicro_time_ns`.
- **The getters of the GC tuning properties** answer for the one arena (#368): `autotune` false, `targetHeapBytes`,
  `minHeapBytes` and `maxHeapBytes` the heap, `pauseOnTargetHeapOverflow` true, and `regularGCInterval` what
  `Duration.INFINITE` gives. The setters, `heapTriggerCoefficient` and `targetHeapUtilization` still stop the
  program.
- **`platform.posix`** has more of what a program calls (#356, #357, #366, #380): `errno` and `set_posix_errno`
  are newlib's errno, which the C functions set and `strerror` explains; `usleep` and `sleep`, which newlib does not
  have, are the runtime's and wait on `kmicro_time_ns`; `time` and `gettimeofday` give the board's wall clock and
  write the klib's `time_t` and `timeval`, whose `time_t` has 32 bits where newlib's has 64. Before, `errno`,
  `usleep` and `sleep` did not link, and `time` and `gettimeofday` returned -1, or wrote past the klib's struct
  where the C library had a clock. The klib is made for glibc: its other functions with a `time_t` read or write the
  wrong bytes, and most of its `E...` constants are not newlib's numbers;
  [docs/kotlin-support.md](docs/kotlin-support.md) names those that are (#376).
- **A catch reads the call-site table once** (#293): from the throw to the catch, 3,379 instructions instead of
  7,687 in the selftest, and 2,286 instead of 2,769 in a small program (cortex-m4f).
- **An interrupt handler may be the first** to classify a character above U+007F (#281) and, after `kt_init_all()`,
  the first to use pointers, native memory, unsigned ranges, `Random` and `Duration` (#314).

### Fixed

- **Runtime and build:** `--init-all` left out `@ThreadLocal` globals and objects, so a handler's first use of one
  stopped the program (#217); a member function named `main()` was taken for the program's `fun main()` (#223);
  the uncaught-exception report left out the suppressed exceptions (#257); kbuild kept a stale klib when a header
  of a `.def` file changed and its `headers` or `compilerOpts` line had `:` or a blank after the key (#363), a
  folder in double quotes, or the file began with the line `---` (#381).
- **Tools:** frames.py missed frames of a computed size (#222), a constant taken from sp as a negative number
  (#311), GCC's `alloca()` in a loop (#347), and a push after the prologue or a store that moves sp (#355);
  isr_check missed the boxes that LTO inlined (#240), failed handlers that use native memory (#315), `digitToInt()`
  or `Duration` (#335), gave no `LAZY` line for `@ThreadLocal` globals (#346), and read the code after a vector table
  at the start of `.text` as vectors (#251); kbuild misread a kotlinc-native option typed with its value (#246, #266,
  #345) and stopped with a `UnicodeEncodeError` on Windows when its output went into a pipe (#280); gen_regs.py
  wrote wrong values for `LL` constants and for a macro inside an expression, and took the last of two definitions
  under `#if` and `#else` (#214, #290); symbolize.py showed `?` for a function without a size (#245); irstat.py cut
  Kotlin names (#274); `missing_natives.py --check --ir` listed the cinterop bridges as missing (#253); paths.py
  took a downloaded archive for the tool (#242), and its error for a path that Java cannot take now says what works
  (#250); difftest `ulp N` compared printed digits (#241), and difftest kept the host program of another compiler
  (#312).
- **Documentation:** the allocations that hide in a handler: `ULong` equality and `x++` at the end of a `when`
  branch (#317), the open-ended range of an unsigned type, a range passed to a function, `maxOf` on two `Duration`s
  and an enum that a C function returns (#354); the sample outputs, the sizes and the table of cores in the
  documents are measured again (#384): a program that uses `Regex` is about 325 KB of flash without `--size`
  (it was 369 KB), three small patterns now run on the default 16 KB heap, and the selftest of a Cortex-M core
  is 8 to 11 KB smaller; Regex and a fragmented heap, with a collection as the remedy
  (#316); the number of tests that run on `mps2-an386` (#260).

### New in the tools

- **`tools/insn_check.py`** (#252) fails an image with an instruction that its core does not have: an image is
  often tested on a larger core, which runs it (QEMU has no Cortex-M0+ and no Cortex-M23). What a core has comes
  from its flags in `toolchain/paths.py`, and the unit tests compare the tool with clang's assembler for every
  Cortex-M core. It also judges the 32-bit conditional branch, which ARMv8-M Baseline lacks (#322), the MVE lane
  moves, the special registers of `msr` and `mrs`, the system registers of ARMv8.1-M, `vlstm` and `vlldm` (#349),
  and MVFR2 (#353). For a core outside the M profile it exits 2 (#261).
- **difftest** compares the report of a program that ends with an uncaught exception (`// difftest: uncaught`,
  #255, #323).
- **run_all** reads `tests/expected/kotlin-<release>/` first, for the outputs that another Kotlin release changes
  (#291), and says why a test does not run for a core (#247).

### Kotlin 2.5

The supported compiler stays Kotlin/Native 2.4.21; the changes for 2.5 leave what 2.4.21 builds as it was (#259,
#289, #377). A program built with 2.5.0-RC links and initialises its globals (the runtime has the functions that
take the class, #259), retarget.py finds its hexadecimal parser (#289), run_all has the outputs that 2.5 changes in
`tests/expected/kotlin-2.5` (#291), difftest builds its host program again when the compiler changes (#312), and
`kt_init_all()` also creates the thread-local state that the standard library of 2.5 gives its objects (#377).
isr_check takes `StaticInitializationFailure`, the function of 2.5 that throws for an initialiser that failed, for
a throw helper, as it takes `ThrowFileFailedToInitializeException` of 2.4.21 (#382). With 2.5.0-RC, run_all and the
unit tests passed at #313. In a run of CI started by hand on main at #335 with 2.5.0-RC2 (run 46106657532), run_all
passed 103 of its 105 tests; the two that failed, `isr_init_all_library` and `isr_init_all_library_size`, stopped
with the first-use panic of a handler. With #377 and #382 six handler tests (`isr_init_all`,
`isr_init_all_library`, `isr_init_all_library_size`, `isr_init_all_structs`, `isr_init_all_boot` and `isr_chars`)
pass with their checks with 2.5.0-RC, run by hand on the default core, cortex-m0plus and cortex-m33.
In the run of CI started by hand on main with the code of this release (run 46136551431, at d513655), the
job for the newest Kotlin release, 2.5.0-RC2, passed: run_all 110 passed and 1 skipped, as with 2.4.21
(`qbuild_hvc`, which runs on `mps3-an536` only), and the 309 tool tests.
[docs/roadmap.md](docs/roadmap.md#kotlin-25) lists what the change to 2.5 still needs (#313), and
[a note](docs/research/R_arm32_target.md) says where the compiler's 32-bit ARM target stands (#256).

### Tests and CI

- CI runs run_all for cortex-m55, cortex-a7, cortex-r52 and arm926ej-s too, on every pull request eleven cores
  besides the default one (#235, #249, #271, #375), with insn_check in each Cortex-M job (#278); arm1176jzf-s and
  arm7tdmi run in the weekly run and in a run started by hand (#352, #378, #383). The weekly run also runs difftest
  for cortex-m0plus, cortex-m33 and cortex-m55 (#318), and a push to main no longer cancels it (#344).
- The tests take their periodic interrupt from the target's `tick.h` (#218).
- New run_all tests: `weak_reference` (in the place of `natives_weak_reference`), `isr_weak`, `cleaner`, `cleaners`,
  `cleaner_memory`, `cleaner_slots`, `cleaner_init`, `gc_info`, `isr_chars`, `isr_atomics`, `isr_throw_new`,
  `isr_init_all_library`, `isr_init_all_library_size`, `isr_init_all_structs`, `isr_init_all_boot`,
  `uncaught_suppressed`, `uncaught_limits`, `uncaught_cut_trace`, `uncaught_long_chain`, `qbuild_exclusive`,
  `qbuild_svc`, `qbuild_hvc`, `natives_usleep` and `posix_time`. New difftest programs: `d_weak_reference`,
  `d_cleaner`, `d_cleaner_init`, `d_gc_info`, `d_uncaught_report` and `d_regex_spread`. A unit test checks a count
  that the documents give (#260), and one links the table of `kt_init_all()` with ld.lld under the linker scripts
  it must take or refuse (#370).

### Tested with

- Kotlin/Native 2.4.21 with the LLVM 21 it downloads, xPack GNU Arm Embedded GCC 15.2.1-1.1, xPack QEMU Arm 9.2.4-1
  ([toolchain/versions.txt](toolchain/versions.txt)); Python 3.10 (the unit tests) and 3.12 in CI, 3.11 on
  Windows by hand.
- Hosts: Windows and Linux x64, both in CI. macOS is untested.
- Cores: run_all passes in CI for cortex-m0plus, cortex-m3, cortex-m4, cortex-m4f, cortex-m7, cortex-m23,
  cortex-m33, cortex-m33f, cortex-m55, cortex-a7, cortex-r52, arm926ej-s, arm1176jzf-s and arm7tdmi on QEMU; the
  other entries were run by hand, as [docs/roadmap.md](docs/roadmap.md#targets) says for each. Code for a core
  without a QEMU target of its own runs on another core of its profile: the Cortex-M0, M0+, M1 and M4 on the
  Cortex-M4F, the Cortex-M23 on the Cortex-M33, the Cortex-M85 on the Cortex-M55, the Cortex-A5, A8, A9 and A15 on
  the Cortex-A7, the Cortex-R5 on the Cortex-R52, the ARM7TDMI on the TI925T. No board but the STM32L431 of
  [a run recorded before 0.1.0](examples/selftest/stm32l431-report.txt).
- Suites: 111 run_all tests, on the default core also with a collection at every allocation; 51 difftest programs,
  the same way, and once a week for cortex-m0plus, cortex-m33 and cortex-m55; 309 tool tests.

### Known issues

- The board times in the README are from a runtime older than 0.1.0; the run has not been repeated (#111).
- Kotlin 2.5 is not supported yet (#149, above).

## 0.2.1 (2026-11-16)

The fixes of a check of the whole repository after 0.2.0. Three of the problems gave a wrong program without a
message: an exception lost with `kbuild --size`, array copies under an interrupt handler, and C functions that
return a struct of floats on a core without an FPU.

### What a build script or a board has to change

- **Rebuild a firmware that was built with `kbuild --size`** (#197, below). Its image is now 1 to 3 % larger: a
  program close to the flash limit may no longer fit.
- **qbuild refuses a `k.o` that kbuild built for another core,** and a `--target` whose machine does not run the
  code of the core: give kbuild and qbuild the same `--cpu` (or `KMICRO_CPU`). kbuild leaves the core's name in
  `core.txt` next to `k.o` and `bridges.o`. A link that succeeds now prints the linker's warnings.
- **`hw_cycles_enable()` returns a `bool`** ([support/hw.h](support/hw.h)): false where there is no cycle counter,
  and `hw_cycles()` then stays 0. Code that ignores the result needs no change.
- **The QEMU start code has vectors for the external interrupts:** `IRQ0_Handler` to `IRQ99_Handler`, numbered as
  the NVIC numbers them. A program for a QEMU target gives its handler that name; an interrupt that is enabled
  without one ends in the fault report. The table takes 0.5 KB of flash in a QEMU image.
- **isr_check** has `--vectors SECTION` for a linker script that does not call the vector table `.isr_vector`; without
  that section it now prints a note that only the functions named like handlers were checked.
- **difftest:** under `// difftest: ulp N` a number is compared as a Float only when the program prints an `f`
  after it.
- The hello example and the selftest say `Cortex-M` where they said `Cortex-M4` (#167): a script that compares
  their output follows.
- Nothing changes in `runtime/kmicro.h` except that a C++ file can include it.

### Fixed

- **`kbuild --size` could lose an exception (#197).** An exception thrown below a call that LLVM's machine outliner
  had moved out of a Kotlin function passed the `try` that should have caught it, and the program ended with
  `Uncaught Kotlin exception`. Seen on the Cortex-M4F, M7 and M33; code for the Cortex-M0+ was not affected. `--size`
  now keeps the outliner away from Kotlin code (#199), and the sizes the documents give for `--size` are measured
  again (#206).
- **An interrupt handler could read a half-copied array element (#178).** `copyInto`, and with it
  `ArrayList.removeAt` and `add(0, x)`, copied byte by byte: a handler that read an element in the middle of a copy
  got bytes of two values, for a reference a pointer to nowhere, and one that stored into the array could leave
  such a pointer in it. Copies and fills now go element by element, each element with one load and one store; an
  element of a `LongArray` or `DoubleArray` is two words, as any `Long` (#205, #211).
- **cinterop on a core without an FPU: a C function that returns a struct of floats or doubles by value (#171)**
  wrote its result through its first argument: wrong values, or a fault far from the cause. A `staticCFunction`
  that returns such a struct to C failed the same way. The bridges now pass the result as C compiled for the core
  does (#210, #219). One shape is not handled there and stops the build with a message that says what to do: a
  struct of floats returned through a C function pointer that Kotlin calls. The cores with an FPU were not affected.
- **Runtime:** `-D KM_GC_STRESS=0` turned GC stress on (#189); `kmicro.h` and `support/hw.h` could not be included
  from C++ (#181); `hw_cycles()` stayed 0 without a word on ARMv6-M, on ARMv8-M Baseline and on Cortex-M7 chips that
  lock the DWT: `hw_cycles_enable()` opens the lock and says whether a counter counts (#183; not run on a chip,
  QEMU models no DWT); `toDouble()` and `toFloat()` could free native memory twice when the arena ran out in a later
  round of the parser (#188); a C `main` without `kmicro_init()` stopped with `unknown TLS key`, and the panic now
  names the missing call (#190); the compare-and-set functions for ARMv6-M had a parameter that the compiler's call
  does not pass (#191).
- **Tools:** qbuild linked a `k.o` built for another core without a word and hid the linker's warnings (#172), built
  for a `--target` on which the stack and null guards do nothing (#164), and wrote stubs for missing runtime
  functions that did not assemble on ARMv6-M (#173); the QEMU start code had no vectors for the external interrupts:
  a handler was dropped and the interrupt jumped into code (#180); `gen_regs.py` gave every register after a nested
  struct of 8- or 16-bit registers a wrong address (#174), read interrupt numbers in hexadecimal or octal wrong and
  computed some constants as C does not (#175); `isr_check.py` did not say when it found no vector table (#176);
  difftest `ulp N` compared short Doubles and integers with the tolerance of a Float (#177) and headed the kmicro
  side `Cortex-M4` for every core (#166).
- **Documentation:** `printf` of `platform.posix` prints nothing for `%f` and reads the wrong arguments after `%lld`,
  where the documents said it works: they now say which conversions work and how to get the others (#198);
  [docs/porting.md](docs/porting.md) says what the null guard needs on a chip whose flash begins at address 0 (#179),
  that a board hook in a static library is not linked (#182), and that ARMv6-M and ARMv8-M Baseline fault on an
  unaligned access (#170); the instruction counts of a throw say what they depend on (#169); the sample outputs
  and sizes in the documents, and the sizes in kbuild's warning about Regex, are measured again (#236).

### Tests and CI

- The QEMU start code turns on the fault for an unaligned access (CCR.UNALIGN_TRP) for the cores that have it on
  the chip, so the tests that run ARMv6-M and ARMv8-M Baseline code on a larger core find such an access (#168).
- New tests for the fixes above: `size_throw`, `isr_copy`, `no_init`, `app_gc_stress_0`, `qbuild_cxx`, `qbuild_irq`,
  `qbuild_irq_an386`, `qbuild_unaligned`, `stdio_float`, and struct results of floats in `cinterop_shapes`.
- The bug report form asks for the core (#165).

### Tested with

- Kotlin/Native 2.4.21 with the LLVM 21 it downloads, xPack GNU Arm Embedded GCC 15.2.1-1.1, xPack QEMU Arm 9.2.4-1,
  Python 3.10 to 3.12 ([toolchain/versions.txt](toolchain/versions.txt)).
- Hosts: Windows and Linux x64, both in CI. macOS is untested.
- Cores: run_all passes for cortex-m0plus, cortex-m3, cortex-m4, cortex-m4f, cortex-m7, cortex-m23, cortex-m33 and
  cortex-m33f on QEMU; an STM32L431 board in [a run recorded before 0.1.0](examples/selftest/stm32l431-report.txt).
- Suites: 88 run_all tests, on the default core also with a collection at every allocation; 45 difftest programs,
  the same way; 169 tool tests.

### Known issues

- The board times in the README are from a runtime older than 0.1.0; the run has not been repeated (#111).
- Kotlin 2.5.0-RC: programs do not link, because its standard library no longer has a function that the runtime
  calls (#149). The supported version is 2.4.21.
- A second check, made after these fixes, found more problems; they are open at this release as #213 to #238. Two
  of them can stop a correct program: `--init-all` leaves out `@ThreadLocal` globals and objects, so an interrupt
  handler's first use of one still stops the program (#216), and a member function named `main()` is taken for the
  program's `fun main()` (#220). The others are in the tools and their messages: gen_regs, frames, symbolize,
  isr_check, difftest, missing_natives, irstat, kbuild's option parsing and the search for the installed tools.

## 0.2.0 (2026-11-15)

kmicro builds for every Cortex-M core from the Cortex-M0 to the Cortex-M33, and the problems listed with 0.1.0 are
fixed.

### What a build script or a board has to change

- **qbuild gives a program the memory of the STM32L431:** 256 KB of flash and 64 KB of RAM on `l475` (and on the new
  targets `an385`, `an500` and `an505`), where it gave 1 MB and 96 KB. A program that does not fit fails to link, and
  with the default heap the stack is 40,960 bytes instead of 73,728. `qbuild --large` gives the old memory.
- **stdio:** the runtime has a weak `_write` that sends `printf` output where `println` goes. A board's own `_write`
  still replaces it. A `kmicro_puts` or `kmicro_write` that itself prints through stdio would now call itself: write
  to the device directly.
- **The uncaught-exception report** names a local class by its simple name and the class of an anonymous object
  `Throwable`, as `Throwable.toString()` does; it printed the compiler's internal names.
- Nothing changes in `runtime/kmicro.h`, and a build for the Cortex-M4F needs no new option.

### Cores

- `--cpu CORE` on kbuild, qbuild, run_all and difftest (or `KMICRO_CPU`) chooses the core: `cortex-m0`,
  `cortex-m0plus`, `cortex-m1`, `cortex-m3`, `cortex-m4`, `cortex-m4f` (the default), `cortex-m7`, `cortex-m7-sp`,
  `cortex-m23`, `cortex-m33`, `cortex-m33f`. A core without an FPU uses the soft-float calling convention.
  [docs/roadmap.md](docs/roadmap.md#targets) lists them with what was checked on each and the size of the selftest;
  [docs/porting.md](docs/porting.md#another-core) says what a board with another core changes.
- The runtime and the start code build for ARMv6-M (atomics without LDREX/STREX, Thumb-1 assembly) and for ARMv8-M
  (the MPU guards of the start code, IPSR on ARMv8-M Baseline).
- QEMU targets for the tests: `an385` (Cortex-M3), `an500` (Cortex-M7), `an505` (Cortex-M33, which also runs the
  code built for the Cortex-M23). Code for the Cortex-M0, M0+, M1 and M4 runs on the Cortex-M4F of the STM32L475.
- Not supported: Cortex-M55 and M85, Cortex-R, 32-bit Cortex-A, 64-bit ARM.

### Fixed

- **Runtime:** `printf` printed nothing on `qemu-l475` and on a board (#102); `String.toDouble()` failed on text with
  400 or more significant digits (#93); the uncaught-exception report showed internal class names (#94); an uncaught
  exception hung when the reset entry called the start function with `bl` (#143); the start code relied on the reset
  value of lr, which a Cortex-M0 does not define.
- **Build:** a header included from a subfolder did not trigger a rebuild of its cinterop library (#98); two `.def`
  files with the same name collided (#92); `--init-all` skipped root-package objects whose name does not start with
  A-Z (#113); `-Xbinary=latin1Strings=true` failed on a string that contains `thread_local ` (#105);
  `suspend fun main()` is refused with a message (#107); the LLVM is found under `KONAN_DATA_DIR` (#109).
- **Tools:** `--target an386` has a SysTick vector (#104); `gen_regs.py` reads more of C and names what it leaves out
  (#103); `symbolize.py` and `frames.py` work in a folder outside the ANSI code page on Windows (#90);
  `isr_check.py` counts indirect tail calls (#106); `retarget.py` and `missing_natives.py` stop with a message on a
  file that is not LLVM IR (#108).

### New in the tools

- `qbuild --icount` runs QEMU on its instruction count instead of the host's clock, so a timer interrupt lands on the
  same instruction in every run (#114). run_all uses it.
- kbuild warns about a program that uses Regex, which does not fit 256 KB of flash without `--size`; the Regex rows
  of [docs/kotlin-support.md](docs/kotlin-support.md) say "partly" (#99).
- `retarget.py` warns when one of its rewrites of the standard library matches nothing in a module that contains its
  target, the first sign that a compiler version writes that code in another way (#115).

### Tests and CI

- CI runs run_all for eight cores and on Windows on every pull request, and a weekly job builds and tests with the
  newest Kotlin release without failing the others (#95, #115, #119).
- The size budget counts the stack (#97); run_all builds the STM32L431 example (#110); difftest checks the stack
  frames of its programs (#142).
- Every source file carries its copyright and license header (#91).

### Tested with

- Kotlin/Native 2.4.21 with the LLVM 21 it downloads, xPack GNU Arm Embedded GCC 15.2.1-1.1, xPack QEMU Arm 9.2.4-1,
  Python 3.10 to 3.12 ([toolchain/versions.txt](toolchain/versions.txt)).
- Hosts: Windows and Linux x64, both in CI. macOS is untested.
- Cores: run_all passes for cortex-m0plus, cortex-m3, cortex-m4, cortex-m4f, cortex-m7, cortex-m23, cortex-m33 and
  cortex-m33f on QEMU; an STM32L431 board in [a run recorded before 0.1.0](examples/selftest/stm32l431-report.txt).
- Suites: 79 run_all tests, on the default core also with a collection at every allocation; 45 difftest programs,
  the same way; 143 tool tests.

### Known issues

- The board times in the README are from a runtime older than 0.1.0; the run has not been repeated (#111).
- Kotlin 2.5.0-RC: programs do not link, because its standard library no longer has a function that the runtime
  calls (#149). The supported version is 2.4.21.

## 0.1.0 (2026-11-14)

The first release.

### What it is

kmicro runs the output of the unmodified Kotlin/Native 2.4.21 compiler on a Cortex-M4F with no operating system:
`tools/kbuild.py` compiles Kotlin sources for the microcontroller, and the runtime in `runtime/` replaces the stock
Kotlin/Native runtime.

- **Language and standard library.** Classes, generics, lambdas, coroutines, exceptions with stack traces,
  collections, strings, numbers, `kotlin.time`, `kotlin.random`, atomics.
  [docs/kotlin-support.md](docs/kotlin-support.md) lists every feature with its status; most behave as on stock
  Kotlin/Native, checked by comparing program output byte for byte (`tools/difftest.py`).
- **Runtime.** A precise, non-moving mark-sweep garbage collector on a heap of 16 KB by default, ARM EHABI
  exceptions, `fun main()` or a C `main` that calls Kotlin.
- **C interop.** cinterop through `kbuild.py --def`, C calling Kotlin by plain names (`--c-api`, `@CName`),
  register access from Kotlin (`support/hw.h`, `tools/gen_regs.py`).
- **Interrupt handlers in Kotlin**, with run-time guards and a static check (`tools/isr_check.py`).
- **Tools.** `qbuild.py` (link and run on QEMU), `symbolize.py`, `frames.py`, `missing_natives.py`.
- **Documentation.** How it works, writing Kotlin for a microcontroller, porting to a board.

### Tested with

- Kotlin/Native 2.4.21 with the LLVM 21 it downloads, xPack GNU Arm Embedded GCC 15.2.1-1.1, xPack QEMU Arm 9.2.4-1,
  Python 3.10 to 3.12 ([toolchain/versions.txt](toolchain/versions.txt)).
- Hosts: Windows 10 and Linux x64 (CI). macOS is untested.
- Targets: QEMU's STM32L475 (`qemu-l475`), every test; QEMU's MPS2-AN386 for programs that need more memory; an
  STM32L431 board in [a run recorded earlier](examples/selftest/stm32l431-report.txt).
- Suites: 70 run_all tests and 44 difftest programs, each also with a collection at every allocation, and 107 tool
  tests.

### Known issues

The limits by design and the known gaps are in [README.md](README.md#known-gaps). Open problems found so far:

- **Runtime:** `printf` prints nothing on `qemu-l475` and on a board (#102); `String.toDouble()` fails on text with
  400 or more significant digits (#93); the uncaught-exception report shows internal names for local and anonymous
  classes (#94).
- **Build:** a header included from a subfolder does not trigger a rebuild of its cinterop library (#98); two `.def`
  files with the same name collide (#92); `--init-all` skips root-package objects whose name does not start with
  A-Z (#113); `-Xbinary=latin1Strings=true` fails on a string that contains `thread_local ` (#105); a
  `suspend fun main()` is not refused (#107); `KONAN_DATA_DIR` is ignored (#109).
- **Tools:** `--target an386` has no SysTick vector (#104); `gen_regs.py` fails on some ordinary C headers (#103);
  `symbolize.py` and `frames.py` fail in a folder outside the ANSI code page on Windows (#90); `isr_check.py` does
  not report an indirect tail call (#106); two tools print a traceback for a file that is not LLVM IR (#108).
- **Tests and CI:** the size budget does not count the stack (#97); no Windows job (#95); no test builds the
  STM32L431 example (#110); interrupt tests follow the host clock (#114); no early warning for the next compiler
  release (#115).
- **Documentation and repository:** files derived from Kotlin/Native do not carry its copyright line (#91); the
  Regex rows say "works" although a Regex program does not fit 256 KB of flash without `--size` (#99); the board
  times in the README are from an earlier runtime (#111).
