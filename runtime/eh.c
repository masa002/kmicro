/* Copyright 2010-2024 JetBrains s.r.o. and Kotlin Programming Language contributors.
 * Copyright 2026 the kmicro authors (NOTICE).
 * SPDX-License-Identifier: Apache-2.0 */
/* Kotlin exceptions on ARM EHABI, bare metal: libgcc's unwinder plus kmicro's own personality routine.
 *
 * How the compiler lowers exceptions (docs/research/R_eh.md, CodeGenerator.kt / IrToBitcode.kt at v2.4.21):
 *   - throw out of a function: call ThrowException(exception);
 *   - every try gets one landing pad `landingpad catch null` (catch-all at the LLVM level); it calls
 *     SetCurrentFrame, __cxa_begin_catch(r0), Kotlin_getExceptionObject, __cxa_end_catch and then matches the
 *     Kotlin catch clauses in Kotlin code, rethrowing when none matches; finally is lowered to catch + rethrow;
 *   - Kotlin -> C bridges get "filtering" pads `catch @_ZTI18ExceptionObjHolder, catch null` that compare the
 *     selector with the type index of _ZTI18ExceptionObjHolder; cleanup pads end in __cxa_end_cleanup.
 * So the personality never matches Kotlin types: a frame with a catch action handles the exception, the selector
 * handed to the pad is the filter of its first action record, and a cleanup-only pad runs and unwinding resumes.
 * Phase 1 finds the handler frame and remembers its SP; phase 2 runs cleanups on the way and installs the handler.
 * If nothing handles the exception (or unwinding reaches code without unwind tables), ThrowException runs the hook
 * set by setUnhandledExceptionHook, reports the exception with its Kotlin type, message, the stack trace captured
 * at construction and its causes, then stops.
 */
#include <string.h>
#include "kmicro.h"

/* Without -fexceptions this file's functions get [cantunwind] entries: phase 1 stops at ThrowException and every Kotlin
 * exception is reported as uncaught. Clang and GCC define __EXCEPTIONS for C exactly when -fexceptions is given. */
#ifndef __EXCEPTIONS
#error "compile the kmicro runtime with -fexceptions -funwind-tables (docs/porting.md)"
#endif

/* ARM EHABI interface of libgcc (unwind-arm-common.h, GCC 15.2), declared here because clang's own <unwind.h>
 * describes a different (LLVM libunwind) layout. */
typedef enum {
    _URC_OK = 0, _URC_NO_REASON = 0, _URC_FOREIGN_EXCEPTION_CAUGHT = 1, _URC_END_OF_STACK = 5,
    _URC_HANDLER_FOUND = 6, _URC_INSTALL_CONTEXT = 7, _URC_CONTINUE_UNWIND = 8, _URC_FAILURE = 9
} _Unwind_Reason_Code;
typedef int _Unwind_State;
enum { _US_VIRTUAL_UNWIND_FRAME = 0, _US_UNWIND_FRAME_STARTING = 1, _US_UNWIND_FRAME_RESUME = 2,
       _US_ACTION_MASK = 3, _US_FORCE_UNWIND = 8 };
typedef struct _Unwind_Context _Unwind_Context;
typedef struct _Unwind_Control_Block {
    char exception_class[8];
    void (*exception_cleanup)(_Unwind_Reason_Code, struct _Unwind_Control_Block *);
    struct { uint32_t reserved1, reserved2, reserved3, reserved4, reserved5; } unwinder_cache;
    struct { uint32_t sp; uint32_t bitpattern[5]; } barrier_cache;
    struct { uint32_t bitpattern[4]; } cleanup_cache;
    struct { uint32_t fnstart; uint32_t *ehtp; uint32_t additional; uint32_t reserved1; } pr_cache;
    long long : 0;
} _Unwind_Control_Block;
typedef _Unwind_Reason_Code (*_Unwind_Trace_Fn)(_Unwind_Context *, void *);
enum { _UVRSC_CORE = 0, _UVRSD_UINT32 = 0 };
int _Unwind_VRS_Get(_Unwind_Context *, int regclass, uint32_t regno, int repr, void *value);
int _Unwind_VRS_Set(_Unwind_Context *, int regclass, uint32_t regno, int repr, void *value);
void *_Unwind_GetLanguageSpecificData(_Unwind_Context *);
uintptr_t _Unwind_GetRegionStart(_Unwind_Context *);
_Unwind_Reason_Code _Unwind_RaiseException(_Unwind_Control_Block *);
__attribute__((noreturn)) void _Unwind_Resume(_Unwind_Control_Block *);
_Unwind_Reason_Code _Unwind_Backtrace(_Unwind_Trace_Fn, void *);
_Unwind_Reason_Code __gnu_unwind_frame(_Unwind_Control_Block *, _Unwind_Context *);
static inline uint32_t _Unwind_GetGR(_Unwind_Context *c, int r)
{
    uint32_t v;
    _Unwind_VRS_Get(c, _UVRSC_CORE, (uint32_t)r, _UVRSD_UINT32, &v);
    return v;
}
static inline void _Unwind_SetGR(_Unwind_Context *c, int r, uint32_t v)
{
    _Unwind_VRS_Set(c, _UVRSC_CORE, (uint32_t)r, _UVRSD_UINT32, &v);
}
typedef uint32_t _Unwind_Word;

void EnterFrame(ObjHeader **start, int parameters, int count);
void LeaveFrame(ObjHeader **start, int parameters, int count);

/* ---- the exceptions being thrown or caught: one record per running context ----
 *
 * Kotlin catches an exception at once and `finally` rethrows a fresh one, so the thread code has at most one exception
 * between its throw and the end of its catch. An interrupt handler can throw and catch one of its own in the middle of
 * that (an exception that already exists: creating one allocates), and a handler of higher priority inside that one.
 * Each takes the next record and gives it back before the code it interrupted goes on, so the records are a stack:
 * the top one always belongs to the code that is running. KM_EH_DEPTH is the thread code plus the handlers that can be
 * nested inside each other while they throw. */

#ifndef KM_EH_DEPTH
#define KM_EH_DEPTH 4
#endif

typedef struct {
    _Unwind_Control_Block ucb;                       /* first: r0 at the landing pad points here */
    ObjHeader *exception;                            /* from ThrowException to __cxa_begin_catch: a GC root */
    ObjHeader *caught;                               /* from __cxa_begin_catch to __cxa_end_catch: a GC root */
    uint32_t context;                                /* who threw it: 0 the thread code, else km_handler() */
} km_exception_t;

static km_exception_t s_recs[KM_EH_DEPTH] __attribute__((aligned(8)));
static int s_depth;                                  /* records in use: s_recs[0 .. s_depth) */
/* &s_recs[s_depth - 1], or NULL. Not static: __cxa_end_cleanup reads it by name in assembly. */
__attribute__((used)) km_exception_t *km_eh_current;
const void *const _ZTI18ExceptionObjHolder[2] = { 0, "18ExceptionObjHolder" };   /* identity only */

/* A handler that interrupts push or pop takes and returns records above the ones in use and leaves s_depth and
 * km_eh_current as it found them, so neither needs interrupts masked: push raises s_depth before it writes the
 * record. */
static km_exception_t *push_record(void)
{
    int n = s_depth;
    s_depth = n + 1;
    km_eh_current = &s_recs[n];
    return &s_recs[n];
}

static void pop_record(void)
{
    int n = s_depth - 1;
    s_recs[n].exception = s_recs[n].caught = NULL;
    s_depth = n;
    km_eh_current = n > 0 ? &s_recs[n - 1] : NULL;
}

void kmicro_eh_roots(void (*visit)(ObjHeader *))
{
    for (int i = 0; i < s_depth; i++) {
        visit(s_recs[i].exception);
        visit(s_recs[i].caught);
    }
}

/* ---- LSDA reading (GCC exception table format, as LLVM emits it after the EHABI opcodes) ---- */

enum { DW_EH_PE_omit = 0xff, DW_EH_PE_uleb128 = 0x01, DW_EH_PE_udata2 = 0x02, DW_EH_PE_udata4 = 0x03,
       DW_EH_PE_sleb128 = 0x09, DW_EH_PE_sdata2 = 0x0a, DW_EH_PE_sdata4 = 0x0b, DW_EH_PE_pcrel = 0x10 };

static inline uint32_t uleb(const uint8_t **p)
{
    uint32_t r = 0;
    unsigned shift = 0;
    uint8_t b;
#pragma clang loop unroll(disable)                   /* inlined into every reader: one copy of the loop each */
    do {
        b = *(*p)++;
        r |= (uint32_t)(b & 0x7f) << shift;
        shift += 7;
    } while (b & 0x80);
    return r;
}

static int32_t sleb(const uint8_t **p)
{
    int32_t r = 0;
    unsigned shift = 0;
    uint8_t b;
    do {
        b = *(*p)++;
        r |= (int32_t)(b & 0x7f) << shift;
        shift += 7;
    } while (b & 0x80);
    if (shift < 32 && (b & 0x40))
        r |= -(1 << shift);
    return r;
}

/* Out of line: the compiler writes call-site records as uleb128, which find_site reads itself. */
__attribute__((noinline)) static uint32_t read_enc(const uint8_t **p, uint8_t enc)
{
    const uint8_t *start = *p;
    uint32_t v;
    switch (enc & 0x0f) {
    case DW_EH_PE_uleb128: v = uleb(p); break;
    case DW_EH_PE_sleb128: v = (uint32_t)sleb(p); break;
    case DW_EH_PE_udata2: case DW_EH_PE_sdata2: {
        uint16_t x;
        memcpy(&x, *p, 2);
        *p += 2;
        v = (enc & 0x0f) == DW_EH_PE_sdata2 ? (uint32_t)(int32_t)(int16_t)x : x;
        break;
    }
    default:                                         /* absptr / udata4 / sdata4 */
        memcpy(&v, *p, 4);
        *p += 4;
        break;
    }
    if (v != 0 && (enc & 0x70) == DW_EH_PE_pcrel)
        v += (uint32_t)(uintptr_t)start;
    return v;
}

typedef struct { uint32_t lp; int32_t filter; } km_site_t;

static inline const uint8_t *skip_uleb(const uint8_t *p)
{
    while (*p++ & 0x80) {
    }
    return p;
}

/* The call-site record covering ip: its landing pad (0 = none) and the first action's filter (0 = cleanup).
 * A record is four numbers: where its range starts in the function, its length, the landing pad and the action.
 * The compiler writes them as uleb128 (for ARM it has no other form), so a record has no fixed size and the table,
 * though sorted, cannot be searched by halves: it is read from its start. On the way only the start of each record
 * is decoded, and the other three numbers are stepped over; the record found is then read in full. */
static km_site_t find_site(_Unwind_Context *ctx)
{
    km_site_t s = { 0, 0 };
    const uint8_t *p = _Unwind_GetLanguageSpecificData(ctx);
    if (p == NULL)
        return s;
    uint32_t fstart = (uint32_t)_Unwind_GetRegionStart(ctx);
    uint32_t ip = (uint32_t)(_Unwind_GetGR(ctx, 15) & ~1u) - 1u - fstart;   /* inside the call instruction */
    uint8_t lp_enc = *p++;
    uint32_t lpstart = lp_enc == DW_EH_PE_omit ? fstart : read_enc(&p, lp_enc);
    uint8_t tt_enc = *p++;
    if (tt_enc != DW_EH_PE_omit)
        (void)uleb(&p);                              /* type table offset: never read */
    uint8_t cs_enc = *p++;
    uint32_t cs_len = uleb(&p);
    const uint8_t *cs_end = p + cs_len, *actions = cs_end, *rec = NULL;
    uint32_t start = 0, len, lp;
    if (cs_enc == DW_EH_PE_uleb128) {
        while (p < cs_end) {                         /* the last record that starts at or before ip */
            uint32_t next = uleb(&p);
            if (ip < next)
                break;
            start = next;
            rec = p;
            p = skip_uleb(skip_uleb(skip_uleb(p)));
        }
        if (rec == NULL)
            return s;
        len = uleb(&rec);
        lp = uleb(&rec);
    } else {                                         /* another encoding: every record in full */
        do {
            if (p >= cs_end)
                return s;
            start = read_enc(&p, cs_enc);
            len = read_enc(&p, cs_enc);
            lp = read_enc(&p, cs_enc);
            rec = p;
            (void)uleb(&p);
        } while (ip >= start + len);
    }
    if (ip < start || ip >= start + len || lp == 0)
        return s;
    s.lp = lpstart + lp;
    uint32_t action = uleb(&rec);
    if (action != 0) {
        const uint8_t *act = actions + action - 1;
        s.filter = sleb(&act);
    }
    return s;
}

static _Unwind_Reason_Code continue_unwinding(_Unwind_Control_Block *ucbp, _Unwind_Context *ctx)
{
    return __gnu_unwind_frame(ucbp, ctx) == _URC_OK ? _URC_CONTINUE_UNWIND : _URC_FAILURE;
}

static _Unwind_Reason_Code install(_Unwind_Control_Block *ucbp, _Unwind_Context *ctx, uint32_t lp, int32_t sel)
{
    _Unwind_SetGR(ctx, 0, (_Unwind_Word)(uintptr_t)ucbp);
    _Unwind_SetGR(ctx, 1, (_Unwind_Word)sel);
    /* The landing pad is Kotlin code, built for the same core as this file and in the same state: Thumb for every
     * Cortex core, ARM for the cores before them, where a set bit 0 would take the core into Thumb state. */
#if defined(__thumb__)
    _Unwind_SetGR(ctx, 15, lp | 1u);
#else
    _Unwind_SetGR(ctx, 15, lp);
#endif
    return _URC_INSTALL_CONTEXT;
}

_Unwind_Reason_Code __gxx_personality_v0(_Unwind_State state, _Unwind_Control_Block *ucbp, _Unwind_Context *ctx)
{
    _Unwind_SetGR(ctx, 12, (_Unwind_Word)(uintptr_t)ucbp);   /* the unwinder reads the LSDA through r12 */
    switch (state & _US_ACTION_MASK) {
    case _US_VIRTUAL_UNWIND_FRAME: {                 /* phase 1: is there a catch here? */
        if (state & _US_FORCE_UNWIND)                /* _Unwind_Backtrace walking the stack: just step past the frame */
            return continue_unwinding(ucbp, ctx);
        km_site_t s = find_site(ctx);
        if (s.lp != 0 && s.filter > 0) {             /* remembered for phase 2, which then need not look again */
            ucbp->barrier_cache.sp = _Unwind_GetGR(ctx, 13);
            ucbp->barrier_cache.bitpattern[0] = (uint32_t)_Unwind_GetRegionStart(ctx);
            ucbp->barrier_cache.bitpattern[1] = s.lp;
            ucbp->barrier_cache.bitpattern[2] = (uint32_t)s.filter;
            return _URC_HANDLER_FOUND;
        }
        return continue_unwinding(ucbp, ctx);
    }
    case _US_UNWIND_FRAME_STARTING: {                /* phase 2 */
        /* The frame phase 1 stopped at: the same stack pointer, in the same function (a function that only throws
         * may have no frame of its own, and then shares its caller's stack pointer). */
        if (ucbp->barrier_cache.sp == _Unwind_GetGR(ctx, 13)
            && ucbp->barrier_cache.bitpattern[0] == (uint32_t)_Unwind_GetRegionStart(ctx))
            return install(ucbp, ctx, ucbp->barrier_cache.bitpattern[1], (int32_t)ucbp->barrier_cache.bitpattern[2]);
        km_site_t s = find_site(ctx);
        if (s.lp != 0 && s.filter <= 0)              /* a cleanup pad: __cxa_end_cleanup resumes with ucbp, */
            return install(ucbp, ctx, s.lp, 0);      /* the top record while the pad runs */
        return continue_unwinding(ucbp, ctx);
    }
    case _US_UNWIND_FRAME_RESUME:                    /* this frame's cleanup ran: go on */
        return continue_unwinding(ucbp, ctx);
    default:
        return _URC_FAILURE;
    }
}

/* End of a cleanup pad: resume the exception whose pad ran, the top record (its control block is its first member).
 * Called with the pad's own registers (but lr, which the pad's function has saved): _Unwind_Resume snapshots them, and
 * the PC comes from the control block (UCB_SAVED_CALLSITE_ADDR). The jump is a bl, which never returns: on ARMv6-M a
 * plain branch reaches 2 KB only. */
__attribute__((naked)) void __cxa_end_cleanup(void)
{
    __asm volatile("ldr r0, =km_eh_current\n"
                   "ldr r0, [r0]\n"
                   "bl _Unwind_Resume\n"
                   ".ltorg\n");
}

/* The record stays in use until __cxa_end_catch: a handler that interrupts the catch takes the one above it. */
void *__cxa_begin_catch(void *exn)
{
    km_exception_t *e = exn;
    e->caught = e->exception;
    e->exception = NULL;
    return e;
}
KM_NOTHROW void __cxa_end_catch(void) { pop_record(); }
/* for C++ catch(...) in the runtime */
KM_NOTHROW ObjHeader *kmicro_caught_exception(void) { return km_eh_current != NULL ? km_eh_current->caught : NULL; }

KM_NOTHROW ObjHeader *Kotlin_getExceptionObject(void *holder, ObjHeader **result)
{
    (void)holder;                                    /* what __cxa_begin_catch returned: the top record */
    return km_return(result, kmicro_caught_exception());
}

/* ---- throwing ---- */

ObjHeader *Kotlin_Throwable_getMessage(ObjHeader *throwable, ObjHeader **result);
ObjHeader *Kotlin_Throwable_getStackTrace(ObjHeader *throwable, ObjHeader **result);
void Kotlin_io_Console_print(const ObjHeader *message);   /* strings.c: any length, in chunks, no allocation */
void km_print_from(const ObjHeader *s, uint32_t from);    /* strings.c: the same, from the character at an index */
KM_NOTHROW int32_t Kotlin_String_getStringLength(const ObjHeader *s);
uint16_t Kotlin_String_get(const ObjHeader *s, int32_t index);
__attribute__((weak)) ObjHeader *km_throwable_cause(ObjHeader *throwable, ObjHeader **result)
    __asm__("kfun:kotlin.Throwable#<get-cause>(){}kotlin.Throwable?");   /* the virtual getter */
__attribute__((weak)) ObjHeader *km_throwable_to_string(ObjHeader *throwable, ObjHeader **result)
    __asm__("kfun:kotlin.Throwable#toString(){}kotlin.String-impl");     /* what a class without its own inherits */
/* The exceptions added with addSuppressed, a MutableList or null, and the two interface calls that read a List. */
__attribute__((weak)) ObjHeader *km_throwable_suppressed(ObjHeader *throwable, ObjHeader **result)
    __asm__("kfun:kotlin.Throwable#<get-suppressedExceptionsList>(){}"
            "kotlin.collections.MutableList<kotlin.Throwable>?");
__attribute__((weak)) int32_t km_list_size(ObjHeader *list)
    __asm__("kfun:kotlin.collections.List#<get-size>(){}kotlin.Int");
__attribute__((weak)) ObjHeader *km_list_get(ObjHeader *list, int32_t index, ObjHeader **result)
    __asm__("kfun:kotlin.collections.List#get(kotlin.Int){}1:0");
void Kotlin_runUnhandledExceptionHook(ObjHeader *throwable);   /* stdlib: the hook, or rethrows when none is set */
ObjHeader *kmicro_call_catching(void (*fn)(ObjHeader *), ObjHeader *arg, ObjHeader **frame, ObjHeader **slot);
__attribute__((weak)) void kmicro_on_uncaught(ObjHeader *exception) { (void)exception; }

static bool s_hook_ran;                              /* the Kotlin hook runs once, for the first uncaught exception */
static int s_reports;                                /* reports started: one that throws starts another */

static void put_hex(uint32_t v)
{
    char b[11] = "0x00000000";
    for (int i = 0; i < 8; i++)
        b[9 - i] = "0123456789abcdef"[(v >> (4 * i)) & 15u];
    kmicro_puts(b);
}

static void put_kstr(const ObjHeader *s)
{
    if (s != NULL)
        Kotlin_io_Console_print(s);
}

/* What toString() of the exception gives. For Throwable's own toString() that is "<Class>: <message>", printed here
 * without a string being built. The class is its qualifiedName ?: simpleName ?: "Throwable" (TypeInfoNames.kt): the
 * flags tell which names a class has. A local class has only a simple name, the end of its relative name
 * ("local$LocalError"); the class of an anonymous object has none. A class with a toString() of its own has it in
 * its vtable, after equals and hashCode, and it is called: Kotlin code that may allocate, so not inside an interrupt
 * handler, where the line is the one Throwable's would give. */
#define KM_VTABLE_TO_STRING 2

#define KM_REPORT __attribute__((cold))              /* the report runs once: built for size, kept out of the way */

KM_REPORT static void put_throwable(ObjHeader *e, ObjHeader **text)
{
    const TypeInfo *t = km_type_info(e);
    typedef ObjHeader *(*to_string_t)(ObjHeader *, ObjHeader **);
    to_string_t to_string = ((const to_string_t *)(t + 1))[KM_VTABLE_TO_STRING];
    if (km_throwable_to_string != NULL && to_string != km_throwable_to_string && !km_in_interrupt()) {
        put_kstr(to_string(e, text));
        return;
    }
    const ObjHeader *pkg = (t->flags_ & KM_TF_REFLECTION_SHOW_PKG_NAME) ? t->packageName_ : NULL;
    const ObjHeader *rel = (t->flags_ & KM_TF_REFLECTION_SHOW_REL_NAME) ? t->relativeName_ : NULL;
    int32_t from = 0;                                /* where the name to print starts in rel */
    if (rel == NULL) {
        kmicro_puts("Throwable");
    } else if (pkg == NULL) {                        /* the simple name: after the last '.', then after the last '$' */
        for (int32_t i = 0, n = Kotlin_String_getStringLength(rel); i < n; i++) {
            uint16_t c = Kotlin_String_get(rel, i);
            if (c == '.' || c == '$')
                from = i + 1;
        }
    } else if (Kotlin_String_getStringLength(pkg) > 0) {
        put_kstr(pkg);
        kmicro_puts(".");
    }
    if (rel != NULL)
        km_print_from(rel, (uint32_t)from);
    Kotlin_Throwable_getMessage(e, text);
    if (*text != NULL) {
        kmicro_puts(": ");
        put_kstr(*text);
    }
}

static void put_indent(int depth)
{
    while (depth-- > 0)
        kmicro_puts("    ");
}

/* A stack trace keeps the first KM_TRACE_MAX frames. One that was cut there has one more element, the first frame
 * that it left out. Kotlin code does not see that element: the array's length and its strings are those of the
 * frames kept (the natives of NativePtrArray below, a type that only stack traces have), so getStackTrace() and
 * stackTraceToString() give one entry for each of them and nothing else. The report says that frames are missing.
 * Not how many: the walk would have to go on to the end of the stack for every exception that is created, about
 * 1900 instructions for each frame on a Cortex-M4, while the frame after the last one kept is reached anyway. */
#ifndef KM_TRACE_MAX
#define KM_TRACE_MAX 12                              /* frames a stack trace keeps (-D KM_TRACE_MAX=...) */
#endif

static inline uint32_t trace_frames(const ObjHeader *trace)
{
    uint32_t n = ((const ArrayHeader *)trace)->count_;
    return n > KM_TRACE_MAX ? KM_TRACE_MAX : n;
}

/* The frames of a trace. A later exception's frames end with the ones it shares with the first exception: all but
 * one of those are left out, as printStackTrace() does. */
KM_REPORT static void put_frames(const ObjHeader *trace, const ObjHeader *top, int depth)
{
    uint32_t n = trace != NULL ? trace_frames(trace) : 0, common = 0;
    const uint32_t *pc = trace != NULL ? km_array_data((ArrayHeader *)trace) : NULL;
    if (top != NULL) {
        uint32_t m = trace_frames(top);
        const uint32_t *tpc = km_array_data((ArrayHeader *)top);
        while (common < n && common < m && pc[n - 1 - common] == tpc[m - 1 - common])
            common++;
        if (common > 0)
            common--;
    }
    for (uint32_t i = 0; i < n - common; i++) {
        put_indent(depth);
        kmicro_puts("    at ");
        put_hex(pc[i]);
        kmicro_puts("\n");
    }
    if (common > 0) {
        put_indent(depth);
        kmicro_puts("    ... and ");
        kmicro_put_int((int32_t)common);
        kmicro_puts(" more common stack frames skipped\n");
    }
    if (trace != NULL && ((const ArrayHeader *)trace)->count_ > KM_TRACE_MAX) {
        put_indent(depth);
        kmicro_puts("    ... more frames left out (KM_TRACE_MAX is " KM_STR(KM_TRACE_MAX) ")\n");
    }
}

/* The report of the stock runtime (ReportUnhandledException, which is printStackTrace(): Throwable.kt
 * ExceptionTraceBuilder): the exception, then every cause, each with its frames and, four spaces further in, the
 * exceptions it suppressed with their own causes. Written in C, it links none of the stdlib's printing code (about
 * 30 KB) and needs no heap unless a class has its own toString(), so it also works inside an interrupt handler and,
 * for the standard exceptions, on a full heap. */
#ifndef KM_REPORT_MAX
#define KM_REPORT_MAX 16                             /* exceptions one report prints (-D KM_REPORT_MAX=...) */
#endif

typedef struct {
    const ObjHeader *seen[KM_REPORT_MAX];            /* printed so far: one that comes up again is only named */
    int n;
    bool cut;                                        /* the list is full: the report said so, nothing more follows */
    ObjHeader **top;                                 /* the first exception's trace, in a frame slot of the caller */
} km_report_t;

static void report_chain(km_report_t *r, ObjHeader *e, int depth, const char *qualifier);

/* One exception (dumpSelfTrace). False when its causes must not follow: it was printed before or the list is full. */
KM_REPORT static bool report_one(km_report_t *r, ObjHeader *e, int depth, const char *qualifier)
{
    if (r->cut)
        return false;
    struct { FrameOverlay f; ObjHeader *text, *trace, *list, *item; } fr = { { 0, 0, 0 }, 0, 0, 0, 0 };
    EnterFrame((ObjHeader **)&fr, 0, sizeof fr / sizeof(ObjHeader *));
    bool fresh = true;
    for (int i = 0; i < r->n; i++)
        fresh &= r->seen[i] != e;
    put_indent(depth);
    kmicro_puts(qualifier);
    if (!fresh) {
        kmicro_puts("[CIRCULAR REFERENCE, SEE ABOVE: ");
        put_throwable(e, &fr.text);
        kmicro_puts("]\n");
    } else if (r->n == KM_REPORT_MAX) {
        kmicro_puts("... more exceptions left out (KM_REPORT_MAX is " KM_STR(KM_REPORT_MAX) ")\n");
        r->cut = true;
        fresh = false;
    } else {
        r->seen[r->n++] = e;
        put_throwable(e, &fr.text);
        kmicro_puts("\n");
        Kotlin_Throwable_getStackTrace(e, &fr.trace);
        put_frames(fr.trace, r->n == 1 ? NULL : *r->top, depth);
        if (r->n == 1)
            *r->top = fr.trace;
        if (km_throwable_suppressed != NULL && km_list_size != NULL && km_list_get != NULL
            && km_throwable_suppressed(e, &fr.list) != NULL)
            for (int32_t i = 0; i < km_list_size(fr.list); i++)
                report_chain(r, km_list_get(fr.list, i, &fr.item), depth + 1, "Suppressed: ");
    }
    LeaveFrame((ObjHeader **)&fr, 0, sizeof fr / sizeof(ObjHeader *));
    return fresh;
}

/* An exception and its causes (dumpFullTrace). */
KM_REPORT static void report_chain(km_report_t *r, ObjHeader *e, int depth, const char *qualifier)
{
    struct { FrameOverlay f; ObjHeader *cur; } fr = { { 0, 0, 0 }, e };
    EnterFrame((ObjHeader **)&fr, 0, sizeof fr / sizeof(ObjHeader *));
    while (report_one(r, fr.cur, depth, qualifier) && km_throwable_cause != NULL
           && km_throwable_cause(fr.cur, &fr.cur) != NULL)
        qualifier = "Caused by: ";
    LeaveFrame((ObjHeader **)&fr, 0, sizeof fr / sizeof(ObjHeader *));
}

KM_REPORT void kmicro_report_exception(ObjHeader *e)
{
    struct { FrameOverlay f; ObjHeader *top; } fr = { { 0, 0, 0 }, 0 };
    EnterFrame((ObjHeader **)&fr, 0, sizeof fr / sizeof(ObjHeader *));
    km_report_t r;
    r.n = 0;
    r.cut = false;
    r.top = &fr.top;
    report_chain(&r, e, 0, "Uncaught Kotlin exception: ");
    LeaveFrame((ObjHeader **)&fr, 0, sizeof fr / sizeof(ObjHeader *));
}

/* The hook set by setUnhandledExceptionHook (Exceptions.cpp processUnhandledException). Returns NULL when it ran and
 * returned, else the exception to terminate with: the hook's own when it threw, e itself when no hook is set. Inside an
 * interrupt handler the hook is skipped (it may allocate); kmicro_on_uncaught is the C hook that runs there too.
 * The stdlib creates the object that holds the hook on first use: with no hook ever set, that takes two small
 * allocations, and on a heap that is full at that moment the program stops with "out of memory" before the report. */
static ObjHeader *run_hook(ObjHeader *e, ObjHeader **frame, ObjHeader **slot)
{
    if (km_in_interrupt())
        return e;
    return kmicro_call_catching(Kotlin_runUnhandledExceptionHook, e, frame, slot);
}

/* Report e and stop; with hook, as for an exception nothing caught: the Kotlin hook runs first, then the exception it
 * leaves is reported. A hook may itself call terminateWithUnhandledException. An exception that escapes from the
 * report (a message getter that throws) is reported in turn. */
__attribute__((noreturn)) static void terminate(ObjHeader *e, bool hook)
{
    struct { FrameOverlay f; ObjHeader *e, *thrown; } fr = { { 0, 0, 0 }, e, 0 };
    EnterFrame((ObjHeader **)&fr, 0, sizeof fr / sizeof(ObjHeader *));
    if (hook && !s_hook_ran && s_reports == 0) {
        s_hook_ran = true;
        ObjHeader *t = run_hook(fr.e, (ObjHeader **)&fr, &fr.thrown);
        if (t != NULL)
            fr.e = t;
    }
    if (s_reports == 2)
        kmicro_panic("uncaught Kotlin exception while reporting an uncaught exception");
    if (s_reports++ > 0)
        kmicro_puts("\n");                           /* the report before stopped mid-line */
    kmicro_report_exception(fr.e);
    kmicro_on_uncaught(fr.e);
    kmicro_panic("uncaught Kotlin exception");
}

__attribute__((noreturn)) void ThrowException(ObjHeader *exception)
{
    uint32_t context = km_handler();
    /* The same code throwing again before its own exception reached a catch: a cleanup pad that throws. */
    if (s_depth > 0 && s_recs[s_depth - 1].exception != NULL && s_recs[s_depth - 1].context == context)
        kmicro_panic("exception thrown while another one is being unwound");
    if (s_depth == KM_EH_DEPTH)
        kmicro_panic("interrupt handlers that throw are nested deeper than KM_EH_DEPTH");
    km_exception_t *r = push_record();
    memset(&r->ucb, 0, sizeof r->ucb);
    memcpy(r->ucb.exception_class, "KMICROKT", 8);
    r->caught = NULL;
    r->context = context;
    r->exception = exception;
    _Unwind_Reason_Code rc = _Unwind_RaiseException(&r->ucb);
    /* Only returns when no handler was found (end of stack, or a frame without unwind tables). The hook and the
     * report run Kotlin code that may throw and catch exceptions of its own, so this one is no longer in flight. */
    (void)rc;
    ObjHeader *e = r->exception;
    pop_record();
    terminate(e, true);
}

/* kotlin.native.processUnhandledException: the hook, and termination when there is none or it throws. */
void Kotlin_processUnhandledException(ObjHeader *e)
{
    struct { FrameOverlay f; ObjHeader *thrown; } fr = { { 0, 0, 0 }, 0 };
    EnterFrame((ObjHeader **)&fr, 0, sizeof fr / sizeof(ObjHeader *));
    ObjHeader *t = run_hook(e, (ObjHeader **)&fr, &fr.thrown);
    if (t != NULL)
        terminate(t, false);
    LeaveFrame((ObjHeader **)&fr, 0, sizeof fr / sizeof(ObjHeader *));
}
__attribute__((noreturn)) void Kotlin_terminateWithUnhandledException(ObjHeader *e) { terminate(e, false); }
__attribute__((noreturn)) void _ZSt9terminatev(void) { kmicro_panic("std::terminate"); }

/* ---- a frame that unwinds to itself ----
 *
 * A naked function compiled with unwind tables has an unwind entry that says "nothing on the stack, return through
 * lr" (KM_EXIDX_FINISH). Once the function has made a call with bl, lr points into the function itself, and
 * unwinding its frame gives the same frame again. A reset entry that reaches the C start function with bl is such a
 * frame at the end of every stack (docs/porting.md), and libgcc's search for a handler would look at it forever: an
 * exception that nothing catches would hang instead of being reported.
 *
 * libgcc asks __gnu_Unwind_Find_exidx, when a program has it, for the unwind index before it looks a return address
 * up. The same address twice in a row is a recursive call or that frame, and the frame's entry tells which: through
 * that entry nothing changes but pc, so the walk cannot go on. NULL ends the walk: the search fails and
 * ThrowException reports the exception. Weak, in case the C library has this function. */
#define KM_EXIDX_FINISH 0x80b0b0b0u                  /* the short form with three `finish` opcodes */
typedef struct { uint32_t fn, entry; } km_exidx_t;   /* fn: a 31-bit offset from this word to the function */
extern const km_exidx_t __exidx_start[], __exidx_end[];
static uint32_t s_looked_up;

__attribute__((weak)) const void *__gnu_Unwind_Find_exidx(uint32_t return_address, int *count)
{
    uint32_t n = (uint32_t)(__exidx_end - __exidx_start);
    if (return_address == s_looked_up) {
        uint32_t lo = 0, hi = n;                     /* the last entry at or below the address: its function's */
        while (hi - lo > 1) {
            uint32_t mid = (lo + hi) / 2;
            const uint32_t *fn = &__exidx_start[mid].fn;
            if ((uint32_t)(uintptr_t)fn + (uint32_t)((int32_t)(*fn << 1) >> 1) <= return_address)
                lo = mid;
            else
                hi = mid;
        }
        if (__exidx_start[lo].entry == KM_EXIDX_FINISH)
            return NULL;
    }
    s_looked_up = return_address;
    *count = (int)n;
    return __exidx_start;
}

/* ---- stack traces: return addresses through the same unwind tables ---- */

/* The trace leaves out the frames that only build the exception, as the stock runtime does: Kotlin_getCurrentStackTrace
 * itself and the Throwable primary constructor that calls it. They are recognised by their function's address, not
 * counted: LTO often inlines the constructor into a subclass constructor or into the function that throws, and a fixed
 * count then drops that function instead. A constructor that was inlined somewhere stays as the frame it became. */
__attribute__((noinline)) ObjHeader *Kotlin_getCurrentStackTrace(ObjHeader **result);
__attribute__((weak)) void km_throwable_init(void)
    __asm__("kfun:kotlin.Throwable#<init>(kotlin.String?;kotlin.Throwable?){}");

typedef struct { uint32_t pc[KM_TRACE_MAX + 1], last_pc, last_sp; int n, seen; } km_trace_t;

/* Whether the frame at pc, in the unwind region that starts at `region`, is that of the function fn. The region
 * starts at fn, or before it: ld.lld leaves out the unwind entry of a function that unwinds as the function before it
 * does, and both then share the earlier entry. So the function lies between the region's start and pc. (A function
 * after fn that shares the entry too would pass as well: one that unwinds exactly as fn does and follows it directly.) */
static int trace_frame_of(uint32_t region, uint32_t pc, void (*fn)(void))
{
    uint32_t start = (uint32_t)(uintptr_t)fn & ~1u;
    return start != 0 && region <= start && start <= pc;
}

static _Unwind_Reason_Code trace_fn(_Unwind_Context *ctx, void *arg)
{
    km_trace_t *t = arg;
    uint32_t pc = (uint32_t)(_Unwind_GetGR(ctx, 15) & ~1u), sp = _Unwind_GetGR(ctx, 13);
    if (pc == t->last_pc && sp == t->last_sp)
        return _URC_END_OF_STACK;                    /* the walk did not move: never one frame twice */
    t->last_pc = pc;
    t->last_sp = sp;
    if (t->n == 0 && t->seen++ < 2) {                /* the two frames are the first two of the walk, or absent */
        uint32_t region = (uint32_t)_Unwind_GetRegionStart(ctx) & ~1u;
        if (trace_frame_of(region, pc, (void (*)(void))Kotlin_getCurrentStackTrace)
            || trace_frame_of(region, pc, km_throwable_init))
            return _URC_NO_REASON;
    }
    t->pc[t->n++] = pc;                              /* one more than a trace keeps: it was cut (trace_frames) */
    return t->n > KM_TRACE_MAX ? _URC_END_OF_STACK : _URC_NO_REASON;
}

extern const TypeInfo *theNativePtrArrayTypeInfo;
ObjHeader *Kotlin_getCurrentStackTrace(ObjHeader **result)
{
    km_trace_t t;
    t.n = t.seen = 0;
    t.last_pc = t.last_sp = 0;
    _Unwind_Backtrace(trace_fn, &t);
    ObjHeader *a = kmicro_alloc_array(theNativePtrArrayTypeInfo, t.n, result);
    memcpy(km_array_data((ArrayHeader *)a), t.pc, (size_t)t.n * 4u);
    return a;
}

/* NativePtrArray (Arrays.cpp), the type of a stack trace: printStackTrace() of an exception with a cause or a
 * suppressed exception compares its frames with the top exception's. Elements are 4-byte addresses, the frames
 * kept: the element after them in a trace that was cut is not one of them (trace_frames). */
KM_NOTHROW int32_t Kotlin_NativePtrArray_getArrayLength(const ObjHeader *a) { return (int32_t)trace_frames(a); }
void *Kotlin_NativePtrArray_get(const ObjHeader *a, int32_t i)
{
    if ((uint32_t)i >= trace_frames(a))
        ThrowArrayIndexOutOfBoundsException();
    return ((void **)km_array_data((ArrayHeader *)a))[i];
}
void Kotlin_NativePtrArray_set(ObjHeader *a, int32_t i, void *v)
{
    if ((uint32_t)i >= trace_frames(a))
        ThrowArrayIndexOutOfBoundsException();
    ((void **)km_array_data((ArrayHeader *)a))[i] = v;
}

/* Addresses as text: the host tool turns them into Kotlin function names from the ELF symbols. */
ObjHeader *CreateStringFromCString(const char *c, ObjHeader **result);
ObjHeader *Kotlin_getStackTraceStrings(const ObjHeader *trace, ObjHeader **result)
{
    const ArrayHeader *t = (const ArrayHeader *)trace;
    uint32_t n = trace_frames(trace);
    struct { FrameOverlay f; ObjHeader *arr, *s; } fr = { { 0, 0, 0 }, 0, 0 };
    EnterFrame((ObjHeader **)&fr, 0, sizeof fr / sizeof(ObjHeader *));
    kmicro_alloc_array(theArrayTypeInfo, (int32_t)n, &fr.arr);
    for (uint32_t i = 0; i < n; i++) {
        char b[11] = "0x00000000";
        uint32_t v = ((const uint32_t *)km_array_data((ArrayHeader *)t))[i];
        for (int k = 0; k < 8; k++)
            b[9 - k] = "0123456789abcdef"[(v >> (4 * k)) & 15u];
        CreateStringFromCString(b, &fr.s);
        km_array_refs((ArrayHeader *)fr.arr)[i] = fr.s;
    }
    ObjHeader *r = km_return(result, fr.arr);
    LeaveFrame((ObjHeader **)&fr, 0, sizeof fr / sizeof(ObjHeader *));
    return r;
}
