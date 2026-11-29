# Writing Kotlin® for a microcontroller

Most Kotlin runs on kmicro unchanged: classes, interfaces, generics, lambdas, collections, strings, exceptions,
coroutines (see [examples/selftest](../examples/selftest), `tests/diff` and the feature list in
[kotlin-support.md](kotlin-support.md)). What changes is the cost of things:
64 KB of RAM, a heap that never moves objects, interrupt handlers that must not allocate, and a CPU at 16-80 MHz.

The rules below come from a device firmware with 24 Kotlin modules on an STM32L431 (64 KB RAM, 256 KB flash) and
from kmicro's own tests. That firmware is not part of this repository, so the numbers taken from it are reported,
not reproducible here. Times are at 16 MHz on the STM32L431, from the board run recorded on 2026-10-16 with an
earlier version of the runtime, before release 0.1.0 ([report](../examples/selftest/stm32l431-report.txt)); the run
has not been repeated with the current runtime. Sizes and instruction counts were measured on QEMU's emulated
STM32L475 (`qemu-l475`, the target qbuild links for) with the current runtime, for the default core, the
Cortex-M4F; [roadmap.md](roadmap.md#targets) has the size of the selftest for each of the other cores.

## Memory

The RAM holds `.data`, `.bss` and the stack. `.bss` holds the Kotlin heap, a fixed arena of `KM_HEAP_BYTES` (16 KB
by default), and the runtime's tables; the stack is the RAM that is left above it. Objects live on the heap; local
arrays of constant size can live on the stack (below).

What common standard-library features cost: a program that prints one line and then uses the feature once,
compared with the same program without it.

| Feature | Flash (`--size`) | Heap kept | Heap peak | Stack |
|---|---|---|---|---|
| one `Regex`: `Regex("[a-z]+[0-9]").containsMatchIn("abc1")` | 276.6 KB (199.1 KB) | 11,768 B | 13,360 B | 4,708 B |
| three small `Regex` patterns | 277.5 KB (199.6 KB) | 11,768 B | 16,032 B: runs on the default 16 KB heap | 4,772 B |
| `"3.14".toDouble()` | 46.9 KB (42.5 KB), and 1 KB of RAM for the native-memory arena | 48 B | 136 B | 1,348 B |
| `"Grüße".uppercase()`, `"ÉCOLE".lowercase()`; ASCII text takes the same flash | 40.1 KB (34.4 KB) | 0 B | 56 B: the result strings | 460 B |
| `Char.isLetter()` on `'é'` and `'ж'` | 3.7 KB (3.5 KB) | 0 B | 0 B | 64 B |
| `Char.category` | 27.6 KB (23.9 KB) | 984 B: the 30 `CharCategory` entries | 984 B | 852 B |
| `val buf = ByteArray(4096)` in a function | 0.4 KB (0.1 KB) | 0 B | 0 B | 4,148 B |
| one `throw`, caught in the same function | 0.4 KB (0.4 KB) | 0 B | 112 B: the exception and its stack trace | 1,064 B |

- **Flash** is the growth of the image, without and with `kbuild.py --size`. Parts are shared: the features do not
  add up. A program that uses one `Regex` is 325 KB of flash (243 KB with `--size`), against the STM32L431's 256 KB.
- **Heap kept** is still live after the call and a full collection: tables the standard library keeps for good.
- **Heap peak** is the most live data during the call, measured with `-D KM_GC_STRESS=1` (a collection before every
  allocation). A heap needs more than that when free memory comes in pieces: three `Regex` patterns peak at
  16,032 B and still run on the 16 KB heap, but patterns made one after the other can stop a heap four times as
  large that has the memory, in pieces too small (below).
- **Stack** is the deepest the stack went below the caller, a collection inside the call included.
- Number parsing (`toDouble`, `toFloat`, `toDoubleOrNull`) does not use `Regex`. Its scratch memory comes from the
  1 KB native-memory arena (`KM_INTEROP_BYTES`), not from the heap.
- Case mapping and character classes read their tables from flash; only `Char.category` puts something on the heap,
  and `isTitleCase()`, which reads it.

1. **Allocate up front.** The collector does not move objects, so a list that keeps growing fragments the heap. Keep
   buffers in arrays sized at start, and use ring buffers for queues.
2. **An allocation may run a full collection** (1.8 ms for a 16 KB heap in the recorded run). Keep allocation out
   of timing-critical code.
3. **Size the heap from `live_peak_bytes`, with a margin.** `kmicro_stats()` reports it: the most live data a
   collection found. It is a lower bound (live data between two collections can be higher) and 0 before the first
   collection. `peak_bytes` counts garbage too, so it reaches the heap size at the first collection. The selftest
   prints both: `heap 16384 B, peak 16384 B, live peak 3584 B`. Run the program once with `-D KM_GC_STRESS=1`
   (`python tests/run_all.py --stress` does this for the tests): a collection before every allocation makes
   `live_peak_bytes` the true peak. Set the heap with `-D KM_HEAP_BYTES=N` when the runtime is compiled.
4. **Keep big buffers off the stack.** Kotlin/Native puts a local array of constant size that never leaves its
   function on the stack, up to 64 KB per function. kbuild warns above 512 bytes (`--stack-array-limit BYTES` sets
   the limit, `--stack-array-error` makes it an error), and `tools/frames.py` lists the largest frames of the linked
   image, after LTO has merged functions. Keep big buffers in a top-level `val` or a class field.

   ```kotlin
   // buf.kt
   fun checksum(): Int {
       val buf = ByteArray(4096)
       for (i in buf.indices) buf[i] = (i * 7).toByte()
       return buf.sum()
   }

   fun main() {
       println(checksum())
   }
   ```

   ```
   $ python tools/kbuild.py build/buf buf.kt
   kotlinc-native: compiling 1 file...
   single-core: 113 init-state loads made plain
   kmicro: warning: checksum() puts arrays on the stack: ByteArray(4096) 4096 B (limit 512 B)
   A local array of constant size that never leaves its function lives on the stack (Kotlin/Native, up to 64 KB per function). Keep a big buffer in a top-level val or a class field; --stack-array-limit sets the limit. tools/frames.py shows the frames after linking.
   build\buf\k.o
   $ python tools/qbuild.py build/buf/buf.elf targets/common/kotlin_main.c build/buf/k.o
   qbuild: buf.elf  text 50540  data 80  bss 18748  stack 40960
   $ python tools/frames.py build/buf/buf.elf --top 3
   largest stack frames of buf.elf (bytes a call takes, LTO-merged):
       4160  run_main
       1024  unwind_phase2_forced
        600  __gnu_Unwind_Backtrace
   ```

   `checksum()` was inlined into `run_main`, the start code's call of `main`. frames.py follows what each function
   takes from the stack and gives back along its branches, so it also sees a prologue placed after an early return,
   and an argument area that a call takes and gives back counts once, however many calls take one. `--limit BYTES`
   makes it exit 1 when a frame is larger. A C function with a variable-length array or `alloca()` takes an amount
   it computes when it runs, and so does one that calls `alloca()` inside a loop, which takes the bytes again on
   every pass: frames.py lists it first, with a `+` after the bytes of its prologue, and `--limit` fails for it
   unless `--allow FUNCTION` names it.
5. **Use loops, or `tailrec`, instead of deep recursion.** There is no `StackOverflowError`. On `qemu-l475` an MPU
   guard below the stack stops the program with `kmicro fault: stack overflow` (exit 99) before the stack reaches
   `.bss`; a board without such a guard ([porting.md](porting.md#optional-a-fault-report-and-mpu-guards)) lets the
   stack run into the heap. The guard is 4 KB, larger than any frame of the runtime's C code (1024 bytes at most)
   and of the standard library (2976 bytes, in `Regex`), so a call cannot step over it; only a function of your own
   with a larger frame could (rule 4, `tools/frames.py`). qbuild's size line shows the RAM above the guard
   (`stack 40960` above); on `qemu-l475` the guard, the 256 unused bytes below it and its alignment take 4352 to
   8444 bytes, which the size line counts neither as `bss` nor as stack.
   Reading through null is not an exception either: a property read before its initializer ran (a constructor
   that calls an overridden function) or a null C pointer stops the program on `qemu-l475` with
   `kmicro fault: null pointer access`, exit 99, not with a `NullPointerException`.
6. **Put large temporaries in a helper function.** A local stays reachable until its function returns, even after
   its last use, so a long function keeps every object it made. Moved into a function of its own, the temporary is
   garbage once that function returns.

When the heap runs out, the program stops; it cannot catch this:

```
kmicro: out of memory: wanted 264 B, live after GC 15936 of 16384 B, largest free 168 B in 8 free blocks
kmicro panic: out of memory
```

Read it this way: when "live after GC" is close to the heap size, the heap is too small for what the program keeps.
When it is well below the heap size but "largest free" is smaller than "wanted", the heap is fragmented: the free
memory is there, in pieces too small for the request. A single request larger than the whole heap throws
`OutOfMemoryError` instead, and that one can be caught: `IntArray(5000)` kept in a top-level `var` asks for 20,008
bytes, more than the 16 KB heap.

A heap gets fragmented by the objects that stay. The collector runs only when the heap is full. Until then new
objects take the free memory from both ends, small ones from the bottom and blocks of 256 bytes and more from the
top, and nearly all of them are garbage at the next collection. An object that stays, such as a table a library
builds the first time it is needed, is left where the allocation had got to, and after the collection it stands
alone in the middle of free memory. A collection puts the next allocations back at the two ends. So build what
stays at the start (rule 1), and call `GC.collect()` (`kotlin.native.runtime.GC`) at a quiet moment after something
long-lived was built or dropped. [tests/diff/d_regex_spread.kt](../tests/diff/d_regex_spread.kt) uses Regex
patterns in 67 calls, one after the other, with a collection after each, and runs on a 48 KB heap. Without the
collections it stops at the 37th, which needs one block of 16 KB, on a 64 KB heap too:
`wanted 16080 B, live after GC 20144 of 65536 B, largest free 3224 B in 55 free blocks`.

Native memory (`nativeHeap`, `memScoped`, `cstr`) comes from its own arena of `KM_INTEROP_BYTES` (1 KB), which
`toDouble` also uses for scratch. Freed blocks are reused in any order and merged with free neighbours. A request that
does not fit throws `OutOfMemoryError("unable to allocate native memory")`; an alignment above 8 bytes is not
supported and stops the program, and so does freeing a block twice, unless the block was handed out again in
between. Inside an interrupt handler the `OutOfMemoryError` cannot be created: a request that does not fit stops
the program there with the allocation panic (isr_check leaves the exceptions of the standard library out of its
report, see [Interrupt handlers](#interrupt-handlers)).

The runtime's other tables have fixed sizes too, each settable with `-D`; a full one stops the program with a panic
that names its macro, such as `too many globals (raise KM_GLOBALS, now 160)`.
[how-it-works.md](how-it-works.md#sizes) lists them all.

### Cleaners and weak references

`createCleaner(resource) { ... }` runs its action once, after the collector has found the object that holds the
`Cleaner` dead. The stock runtime runs it on another thread. kmicro has one thread and runs it between two steps of
the program:

- at the start of the next allocation after that collection, whoever allocates: the action then runs in the middle
  of that code, on its stack;
- inside the allocation that collected, when it still finds no room: what the actions held, such as a buffer given
  to `createCleaner`, is free after they have run and the heap is collected once more;
- before `GC.collect()`, `GC.schedule()` or `kmicro_gc()` returns, for the objects that collection found;
- when the StableRef table is full (below).

It never runs inside the collector or inside an interrupt handler. The action may allocate, collect and create
cleaners; an exception it throws is dropped, as in the stock runtime. As there, it must not count on the state of
data that other code is in the middle of changing, and an action whose object is still alive when the program ends
does not run. A program that stops allocating leaves the actions waiting: call `GC.collect()`, or `kmicro_gc()` from
the C main loop, where they should run.

No action runs while the initializer of a file or of an object is running, the code that creates its top-level
properties at their first use: an action that ran in the middle of it could read a property that does not exist
yet. The actions wait for the first of the places above after the initializer has ended, and a `GC.collect()` inside
an initializer returns without them. Until then the cleaners keep their slots and what their actions hold, so an
initializer that drops more cleaners than the table has slots stops with the panic below: such work belongs in a
function that the program calls, not in the initial value of a property.

A `Cleaner` holds one slot of the StableRef table (`KM_STABLE_REFS`, 16, shared with `StableRef`) from
`createCleaner` until its action has run. When the table is full the runtime collects and runs the actions of the
cleaners that are dead; if no slot comes free the program stops with a panic, `too many StableRefs`, that names the
macro. The slots of all the cleaners that are due are free before the first of their actions runs, so an action may
itself make StableRefs and cleaners in their place; when it is an action that finds the table full, the actions of
the cleaners that died since run inside it. A program that keeps more cleaners alive than that sets
`-D KM_STABLE_REFS=N`, 8 bytes of RAM each, and 4 bytes of stack each while actions run.

A `WeakReference` needs no slot: it takes 16 bytes of heap besides itself, and `get()` is null from the collection
that finds its object dead.

## Interrupt handlers

A handler can run while the collector is working, and the heap is not reentrant, so **a handler must not allocate**.
The runtime checks every allocation, its own included, and every collection, and stops the program when one comes
from a handler:

```
kmicro panic: allocation inside an interrupt handler at 0x0800....
kmicro panic: garbage collection inside an interrupt handler at 0x0800....
```

`python tools/symbolize.py app.elf log.txt` names the function at that address. Before the program runs,
[tools/isr_check.py](../tools/isr_check.py) finds such paths in the machine code: `python tools/isr_check.py app.elf`
follows every entry of the vector table, so handlers aliased with `--c-api` are found too; `--callback NAME` adds a
function that handlers reach only through a pointer ([how-it-works.md](how-it-works.md#interrupts)). It reads the
table from the section `.isr_vector`; when the linker script of the board gives it another name, pass
`--vectors SECTION`, or only the functions named like handlers are checked (the report says so). When the script
puts the table at the start of the code section, name that one (`--vectors .text`): the table is read up to the
first function. It also takes
every entry of a section `.irq_handlers` (`--handlers SECTION` for another name) as a handler: a plain table of
handler addresses, for start code that calls its handlers through one and has no Cortex-M vector table.

isr_check follows direct calls, and a call through a register that holds the address of a function which the
calling function loads itself, from its literal pool or with `movw` and `movt`: code built for size calls a function
that one block calls three times or more in this way (`ldr r4, [pc, #68]`, then `blx r4` for each call), Kotlin
built with `--size` and C built with `-Oz` alike (rule 17). A call through a pointer that comes from memory (a
lambda, a virtual call, a C function pointer in a struct) cannot be followed: the report counts such calls for each
handler (`note ... indirect call site(s) not followed: not proven clean`), and `--callback NAME` checks a function
they reach. A handler with such a call passes the check unless `--strict` is given, for a build that must show
that every way from every handler was read: then it fails (exit 1, with the line `--strict: 1 handler(s) with
indirect calls not followed`), also when `--callback` names the functions the pointer reaches, since isr_check
cannot see that the call reaches only those.

isr_check does not report the exception that a function of the standard library throws: that of `digitToInt()` for
a character that is no digit, of `nativeHeap.alloc` when the arena is full, of an index out of bounds. Such an
exception is created only when the program has a bug, and inside a handler it cannot be created: the program stops
there with the allocation panic. What is left out is what a function does once it can do nothing more than throw in
this way: the exception, its message, its constructor. An allocation after which the function can go on is
reported, and so is a `throw` in the program's own code (rule 9), also one that an inline function of the standard
library writes there, as `require` and `check` do. A call of a function of the program counts as going on too: the
function can throw the program's own exception or never return, as a `fail()` that returns `Nothing`, and the
compiler can put its call right before the code of a library throw that the call never reaches. A call through a
pointer there is counted with the handler's indirect calls. A loop counts as going on: what a loop does is reported
also when a throw branches off it and the function never returns, as a handler's fault loop or a program's main loop.

What a handler may do:

- **Read and store object references**: fields, array elements, globals. When a handler stores a reference while the
  collector is marking, the collector marks again; after `KM_GC_REMARKS` passes (3) it marks the last time with
  interrupts masked. This costs one byte store per reference store. C code that stores a Kotlin reference from a
  handler calls `km_ref_stored()` ([runtime/kmicro.h](../runtime/kmicro.h)). An array element that a handler reads
  while the main code copies inside the array or fills it (`copyInto`, `fill`, `ArrayList.removeAt`) is the old
  value or the new one, never a part of each; an element of a `LongArray` or `DoubleArray` is two words, as any
  `Long` that is not atomic.
- **Read a `WeakReference`**: `get()` does not allocate. It gives the object or null, never an object the collector
  has freed, and an object the handler stores somewhere stays alive like any other. Creating a `WeakReference`
  allocates.
- **Use the atomics**: `AtomicInt`, `AtomicLong`, `AtomicReference`, the atomic arrays, and `@Volatile` fields of any
  type. They are atomic against handlers: 32-bit values and references with LDREX/STREX (an interrupt in between
  makes the update retry), 64-bit values with interrupts masked. ARMv6-M (Cortex-M0, M0+, M1) has no LDREX/STREX:
  there the runtime masks interrupts for the smaller values too.
- **Use native memory** with `nativeHeap.alloc` and `nativeHeap.free`: the arena masks interrupts. Their first use
  creates objects of the standard library, which `kt_init_all()` does at boot (rule 11). Not `memScoped` or `cstr`,
  which may create Kotlin objects.
- **Classify and convert characters**: `isLetter()`, `isDigit()`, `isUpperCase()`, `isLowerCase()`,
  `isWhitespace()`, `uppercaseChar()`, `lowercaseChar()`, `digitToInt()`. Their tables are constants in flash, in
  place from the start: a handler may be the first code to read them, also for a character above U+007F. Not
  `Char.category` or `isTitleCase()`: their first use creates the 30 `CharCategory` entries.
- **Print a string that already exists**: `println` of it does not allocate.
- **Throw and catch an exception that already exists**, such as an `object` that is an exception, created before
  interrupts are enabled. It reaches its catch also when the handler interrupted the thread code between a throw
  and its catch: the runtime keeps one exception record for the thread code and one for each nested handler
  (`KM_EH_DEPTH`, 4). A new exception allocates, like any object.

What a handler must not do:

- **Create an object**, including the runtime's own allocations: `Int.toString()`, string templates and
  concatenation, decoding UTF-8, the stack trace of a new exception. An exception that the standard library throws
  is a new one: `digitToInt()` of a character that is no digit stops the program with the allocation panic, also
  when the handler catches it, as in `try { c.digitToInt() } catch (e: IllegalArgumentException) { -1 }`. isr_check
  does not see a `catch` and leaves that exception out of its report as any other of the standard library (above):
  such a handler passes the check and stops at the first character that is no digit. Check the input first:
  `if (c.isDigit()) c.digitToInt() else -1`.
- **Run a collection**: `GC.collect()` and `kmicro_gc()` stop the program. `GC.schedule()` does nothing inside a
  handler.
- **Use a file's globals for the first time** (rule 11): that initialises them, which allocates, and stops the
  program with `Kotlin globals first used inside an interrupt handler`. A handler that interrupts the thread code
  in the middle of that first use finds the globals still unset, and the program stops with
  `Kotlin globals used inside an interrupt handler while the thread code creates them`. Both lines end with
  `at 0x0800....`, the place of that use, which `tools/symbolize.py` names.

An exception that escapes a handler is reported and stops the program (exit 98). The Kotlin hook set with
`setUnhandledExceptionHook` does not run for it, because it may allocate; the C hook `kmicro_on_uncaught`
([porting.md](porting.md#the-board-contract)) does. [examples/irq](../examples/irq) is a worked example: a SysTick
handler written in Kotlin that touches registers and keeps its state in `@Volatile` fields.

Allocations hide in these places:

7. **`==` and `!=` on `UInt`, `UByte`, `UShort`, `ULong` box their operands.** Compare `a.toInt() == b.toInt()`
   (`toLong()` for a `ULong`). A range check on an unsigned value, `x in 10u..20u`, builds a `UIntRange`: on the
   stack, so it does not allocate, but `x >= 10u && x <= 20u` costs nothing. **The open-ended range of an unsigned
   type comes from the heap**: `x in 10u..<20u` and `for (i in 0u..<n)`, on a `UInt`, `ULong` or `UByte`, allocate
   it. Write `x in 10u until 20u` and `for (i in 0u until n)`, which do not (nor does `..<` on an `Int`). **So do
   the ranges of `x.coerceIn(10u..20u)` and `Random.nextInt(1..6)`**: pass the bounds, `x.coerceIn(10u, 20u)` and
   `Random.nextInt(1, 7)`.
8. **Nullable unsigned types (`UInt?`) are boxed.** Use a sentinel value instead. **So is the old value of `x++`
   as the last expression of a `when` branch** (or of a `try` or `catch` block that ends one): it becomes the value
   of the `when`, which has the type `Any` when another branch gives `Unit`, and it is boxed although nothing uses
   it, also in a `when` that is a statement: an allocation from 128 on. Write `x += 1`.
   `python tools/isr_check.py app.elf --boxing` lists every such box outside the standard library.
9. **`throw` allocates the exception, and `IntArray.fill()` can allocate too.** Return an error code, and write a loop.
   **So does `maxOf` on two `Duration`s**, which boxes them to compare them as `Comparable` values: write
   `if (a >= b) a else b`.
10. **Every conversion between a `CPointer` and an address** (`toLong()`, `toCPointer()`, also on a pointer that is
    not null) uses the `NativePtr` companion object, which is created on first use. `kt_init_all()` creates it at
    boot (rule 11). **A C function that returns an enum allocates** when cinterop makes the enum a Kotlin
    `enum class`, as it does for one named in `strictEnums` and, by default, for a plain one such as
    `enum state { IDLE, BUSY, DONE }`: the generated code finds the entry with `byValue`, which copies the entries
    and boxes the value. Passing such an enum to C costs nothing. An enum named in `nonStrictEnums` comes as a
    `UInt` (compare it as rule 7 says).
11. **The first use of a file's globals initialises the whole file.** Generate a boot-time initialiser
    (`kbuild.py --init-all kt_init_all`; the `--c-api` header may declare it) and call it before enabling
    interrupts. It creates the globals of the package, and the objects of the standard library that these calls
    need, those of them the linked program uses: conversions between pointers and addresses and `nativeHeap` (with
    the variable types of cinterop and of the `--def` files), a range check on an unsigned value (`x in 10u..20u`),
    `Random` and `Duration`. Every other object of the standard library is created by its first use, as
    `Char.category` or a collection's companion: the main code has to be the first to use it. The initialiser
    allocates on the Kotlin heap and takes no native memory. In a program that uses `Random` it also calls the
    board's seed hook, `kmicro_random_seed()`, because creating `Random.Default` takes its seed: call the initialiser
    after the board code that the hook needs, such as the clock of a hardware random number generator
    ([porting.md](porting.md#the-board-contract)).

## Speed

12. **Exceptions are for errors.** One throw and catch took about 1.6 ms in the recorded run, which still walked some
    stack frames more than once. On QEMU a throw that the same small function catches now executes about 9,450
    instructions: 7,150 to create the exception with its message and stack trace, 2,300 from the throw to the
    catch. The catch costs more in a large function: the unwinder reads the function's table of calls from its
    start to the call that threw (the compiler writes its records without a fixed size, so the table cannot be
    searched by halves), and in the selftest, whose checks are all inlined into one `main`, the same throw takes
    3,400 instructions from the throw to the catch. The unwinder reads its tables from flash.
13. **Hoist globals and arrays into locals before a loop,** and check the size once before it. LLVM then drops the
    bounds check of every element.
14. **Mark small per-element helpers `inline`.**
15. **`@Volatile` costs a `DMB` barrier on every access.** Use it for fields that an interrupt handler writes, and
    nowhere else.
16. **A function that holds object references sets up a garbage-collector frame on entry.** On a path with a
    budget of a few microseconds, use primitives and `hw_*` calls only. One such path in the firmware took 475
    cycles in C and 714 in Kotlin written this way (990 before).
17. **Build with `--size --hot REGEX`:** minimum size everywhere, full speed for the functions the regex matches
    (interrupt handlers and the code they call). The regex matches the symbol as Kotlin/Native writes it
    (`kfun:app#sysTickHandler(){}`), so `^` and `$` work. kbuild stops when it matches nothing or is not a valid
    regular expression; otherwise it prints how many functions keep full speed, such as
    `size: minsize everywhere except 1 hot functions`. isr_check checks a build with `--size` alone as it checks one
    for speed: a function built for size calls a function that it calls three times or more in one block through a
    register, and isr_check follows those calls as it follows `bl` ([interrupt handlers](#interrupt-handlers)).

## Size

18. **`data class` and `enum class` generate many members** (`toString`, `equals`, `hashCode`, `copy`,
    `componentN`, `values`, `valueOf`, `entries`). The firmware saved 9.5 KB by using plain classes and `Int`
    constants instead.
19. **`const val MASK = 1u shl 3` is not a constant expression.** Write the literal: `const val MASK = 0x8u`.
20. **Mind the big features**: `Regex`, case mapping and `Char.category` cost tens to hundreds of KB of flash (the
    table under [Memory](#memory)). kbuild warns when a program uses `Regex`, and names the functions that do.

## Hardware

21. **Reach registers through `hw_rd32` / `hw_wr32`** ([support/hw.h](../support/hw.h)), never through a plain
    `CPointer` read. Kotlin has no volatile memory access: the optimiser may merge or drop an ordinary one.
    `kbuild.py --def support/hw.def` makes them the Kotlin package `c`, and `support/hw.c` is linked with the program
    ([examples/irq](../examples/irq)).
22. **Generate register names from the vendor's CMSIS headers** with [tools/gen_regs.py](../tools/gen_regs.py)
    instead of typing addresses.

## Build

- kbuild shows the compiler's warnings and errors on stderr.
- A public top-level function whose backtick name contains a space breaks the C export of Kotlin/Native
  (`-p static`); kbuild shows the error with a hint. Make such a function `internal` or `private`.
- `kbuild.py --kotlinc ARG` passes an option to kotlinc-native, for example `--kotlinc -opt-in=...`. An option
  whose value is a word of its own takes two: `--kotlinc -language-version --kotlinc 2.3`.
- An API that needs threads or an operating system stops the program with
  `kmicro panic: <API> is not supported on kmicro` (exit 98). `RegexOption.CANON_EQ` is the exception: it throws an
  `IllegalArgumentException` that can be caught.
