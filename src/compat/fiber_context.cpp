/*
 * cellFiber PPU contexts (cellFiberPpuContext*): user-level contexts a PPU thread
 * runs and that switch among themselves. Upstream has the scheduler API only
 * (libs/spurs/cellFiber.c); the context API was faked, so nothing ran.
 *
 * Blacklist uses them for its streaming/loader coroutines (wrapper func_00196A58):
 *   self = cellFiberPpuContextSelf()  (NULL on the thread itself)
 *   thread -> context:   cellFiberPpuContextRun(ctx, &cause, NULL, NULL)
 *   context -> context:  cellFiberPpuContextSwitch(ctx, NULL, NULL)
 *   context -> thread:   cellFiberPpuContextReturnToThread(0)
 * Contexts come from cellFiberPpuContextInitialize(ctx, entryOpd, arg, stack,
 * stackSize, attr) with entry(u64 arg, CellFiberPpuContext* fiberFrom).
 *
 * Each guest context gets a Win32 fiber with its own host stack and its own
 * ppu_context. A context runs on the host thread that called Run (Switch keeps it
 * there); ReturnToThread and the end of the entry function switch back to that
 * thread's fiber, and Run returns. Recompiled code only switches inside these HLE
 * calls, so g_trampoline_fn is clear at every switch.
 */
#include "ppu_recomp.h"
#include "port_extension.h"
#include "ps3emu/error_codes.h"

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <windows.h>

extern uint8_t* vm_base;
extern "C" void ps3_hle_register_ctx(uint32_t nid, const char* name, void (*fn)(ppu_context*));
extern "C" void vm_write32(uint64_t a, uint32_t v);
extern "C" void (*g_ppu_thread_entry_trampoline)(ppu_context*);   /* sys_ppu_thread.c */
extern "C" PPU_THREAD_LOCAL ppu_context* g_active_ctx;
extern "C" PPU_THREAD_LOCAL void (*g_trampoline_fn)(void*);

/* libs/spurs/cellFiber.h values */
#define FIBER_ERR_INVAL        0x80760002u
#define FIBER_ERR_NOMEM        0x80760004u
#define FIBER_ERR_PERM         0x80760009u
#define FIBER_ERR_STAT         0x8076000Fu
#define FIBER_ERR_NULL_POINTER 0x80760011u

/* Cause Run reports when the context's entry function returned. */
#define CTX_RETURN_FROM_EXIT 0

#define HOST_STACK_RESERVE (16u * 1024u * 1024u)
#define STACK_TOP_PAD      0x100u

enum { C_NEW, C_SUSPENDED, C_RUNNING, C_EXITED };

struct GuestCtx {
    GuestCtx* next;
    uint32_t  ea, opd, stack, size;
    uint64_t  arg;
    int       state;
    uint32_t  from;          /* fiberFrom handed to the context when it resumes */
    DWORD     host_tid;      /* host thread it first ran on (0 = not yet) */
    void*     host;
    ppu_context ctx;
};

static SRWLOCK   s_lock = SRWLOCK_INIT;
static GuestCtx* s_ctxs;

/* Per host thread: the context running on it, and the thread's own fiber while a
 * Run is in progress, with what Run reports when control comes back. */
static thread_local GuestCtx*    t_cur;
static thread_local void*        t_thread_fiber;
static thread_local int32_t      t_cause;
static thread_local uint32_t     t_from;

static void ret(ppu_context* c, uint32_t v) { c->gpr[3] = (uint64_t)(int64_t)(int32_t)v; }

/* Every error return is logged (capped): a silent PERM/STAT looks just like the old fake. */
static void fail(ppu_context* c, const char* fn, uint32_t ea, uint32_t err)
{
    static unsigned n = 0;
    if (n++ < 32) printf("[fiber-ctx] %s(0x%08X) -> 0x%08X\n", fn, ea, err);
    ret(c, err);
}

/* Switch host fibers with g_trampoline_fn cleared, restored on resume. clang-cl has no
 * fiber-safe TLS, so a context must stay on one host thread (warned below). */
static void host_switch(void* to)
{
    void (*tf)(void*) = g_trampoline_fn;
    g_trampoline_fn = nullptr;
    SwitchToFiber(to);
    g_trampoline_fn = tf;
}

static GuestCtx* find_locked(uint32_t ea)
{
    for (GuestCtx* g = s_ctxs; g; g = g->next)
        if (g->ea == ea) return g;
    return nullptr;
}

static GuestCtx* find(uint32_t ea)
{
    AcquireSRWLockShared(&s_lock);
    GuestCtx* g = find_locked(ea);
    ReleaseSRWLockShared(&s_lock);
    return g;
}

/* Leave the current fiber for `g`, handing it `from`; returns when someone resumes us. */
static void enter(GuestCtx* g, uint32_t from, const ppu_context* runner)
{
    g->from = from;
    g->ctx.thread_id = runner->thread_id;
    if (g->state == C_NEW) g->ctx.gpr[13] = runner->gpr[13];
    g->state = C_RUNNING;
    const DWORD tid = GetCurrentThreadId();
    if (!g->host_tid) g->host_tid = tid;
    else if (g->host_tid != tid) {
        static unsigned n = 0;
        if (n++ < 4) printf("[fiber-ctx] WARNING: context 0x%08X moved host thread %lu -> %lu\n",
                            g->ea, g->host_tid, tid);
        g->host_tid = tid;
    }
    t_cur = g;
    g_active_ctx = &g->ctx;
    host_switch(g->host);
}

/* The current context gives up the host thread: back into the Run that holds it. */
static void back_to_thread(GuestCtx* self, int32_t cause)
{
    t_cause = cause;
    t_from = self->ea;
    host_switch(t_thread_fiber);
}

static VOID CALLBACK fiber_main(void* p)
{
    GuestCtx* g = (GuestCtx*)p;
    g->ctx.gpr[1] = (uint64_t)((g->stack + g->size - STACK_TOP_PAD) & ~0xFu);
    *(uint64_t*)(vm_base + (uint32_t)g->ctx.gpr[1]) = 0;   /* back chain */
    g->ctx.gpr[3] = g->arg;
    g->ctx.gpr[4] = g->from;
    g->ctx.cia = g->opd;
    if (g_ppu_thread_entry_trampoline) g_ppu_thread_entry_trampoline(&g->ctx);

    g->state = C_EXITED;
    static unsigned n = 0;
    if (n++ < 16) printf("[fiber-ctx] context 0x%08X exited\n", g->ea);
    back_to_thread(g, CTX_RETURN_FROM_EXIT);
    fprintf(stderr, "[fiber-ctx] exited context 0x%08X resumed\n", g->ea);
    abort();
}

/* _cellFiberPpuContextAttributeInitialize(attr, sdkVersion): nothing in it matters here. */
static void ctx_attr_init(ppu_context* c) { ret(c, CELL_OK); }

/* cellFiberPpuContextInitialize(ctx, entry, arg, stack, stackSize, attr) */
static void ctx_initialize(ppu_context* c)
{
    const uint32_t ea = (uint32_t)c->gpr[3], opd = (uint32_t)c->gpr[4];
    const uint32_t stack = (uint32_t)c->gpr[6], size = (uint32_t)c->gpr[7];
    if (!ea || !opd || !stack) { fail(c, "Initialize", ea, FIBER_ERR_NULL_POINTER); return; }
    if (size < 0x400) { fail(c, "Initialize", ea, FIBER_ERR_INVAL); return; }

    GuestCtx* g = new GuestCtx();
    g->ea = ea; g->opd = opd; g->arg = c->gpr[5]; g->stack = stack; g->size = size;
    g->state = C_NEW;
    g->host = CreateFiberEx(64 * 1024, HOST_STACK_RESERVE, FIBER_FLAG_FLOAT_SWITCH, fiber_main, g);
    if (!g->host) { delete g; fail(c, "Initialize", ea, FIBER_ERR_NOMEM); return; }

    AcquireSRWLockExclusive(&s_lock);
    const bool dup = find_locked(ea) != nullptr;
    if (!dup) { g->next = s_ctxs; s_ctxs = g; }
    ReleaseSRWLockExclusive(&s_lock);
    if (dup) { DeleteFiber(g->host); delete g; fail(c, "Initialize", ea, FIBER_ERR_STAT); return; }

    static unsigned n = 0;
    if (n++ < 16) printf("[fiber-ctx] init 0x%08X entry 0x%08X arg 0x%llX stack 0x%08X+0x%X\n",
                         ea, opd, (unsigned long long)g->arg, stack, size);
    ret(c, CELL_OK);
}

/* cellFiberPpuContextFinalize(ctx) */
static void ctx_finalize(ppu_context* c)
{
    const uint32_t ea = (uint32_t)c->gpr[3];
    AcquireSRWLockExclusive(&s_lock);
    GuestCtx** pp = &s_ctxs;
    while (*pp && (*pp)->ea != ea) pp = &(*pp)->next;
    GuestCtx* g = *pp;
    if (g && g->state != C_RUNNING) *pp = g->next;
    ReleaseSRWLockExclusive(&s_lock);
    if (!g) { fail(c, "Finalize", ea, FIBER_ERR_INVAL); return; }
    if (g->state == C_RUNNING) { fail(c, "Finalize", ea, FIBER_ERR_STAT); return; }
    DeleteFiber(g->host);
    delete g;
    ret(c, CELL_OK);
}

/* cellFiberPpuContextRun(ctx, s32* cause, CellFiberPpuContext** fiberFrom, option): from a thread. */
static void ctx_run(ppu_context* c)
{
    const uint32_t ea = (uint32_t)c->gpr[3], cause_ea = (uint32_t)c->gpr[4], from_ea = (uint32_t)c->gpr[5];
    if (t_cur) { fail(c, "Run", ea, FIBER_ERR_PERM); return; }
    GuestCtx* g = find(ea);
    if (!g) { fail(c, "Run", ea, FIBER_ERR_INVAL); return; }
    if (g->state == C_RUNNING || g->state == C_EXITED) { fail(c, "Run", ea, FIBER_ERR_STAT); return; }

    if (!IsThreadAFiber()) ConvertThreadToFiber(nullptr);
    void* saved_fiber = t_thread_fiber;
    ppu_context* saved_active = g_active_ctx;
    t_thread_fiber = GetCurrentFiber();

    enter(g, 0, c);                     /* back here on ReturnToThread or exit */

    GuestCtx* last = find(t_from);
    if (last && last->state == C_RUNNING) last->state = C_SUSPENDED;
    t_cur = nullptr;
    g_active_ctx = saved_active;
    t_thread_fiber = saved_fiber;
    if (cause_ea) vm_write32(cause_ea, (uint32_t)t_cause);
    if (from_ea) vm_write32(from_ea, t_from);
    static unsigned n = 0;
    if (n++ < 24) printf("[fiber-ctx] Run(0x%08X) returned: cause %d from 0x%08X\n", ea, t_cause, t_from);
    ret(c, CELL_OK);
}

/* cellFiberPpuContextSwitch(ctx, CellFiberPpuContext** fiberFrom, option): from a context. */
static void ctx_switch(ppu_context* c)
{
    const uint32_t ea = (uint32_t)c->gpr[3], from_ea = (uint32_t)c->gpr[4];
    GuestCtx* self = t_cur;
    if (!self) { fail(c, "Switch", ea, FIBER_ERR_PERM); return; }
    GuestCtx* g = find(ea);
    if (!g) { fail(c, "Switch", ea, FIBER_ERR_INVAL); return; }
    if (g == self) { if (from_ea) vm_write32(from_ea, self->ea); ret(c, CELL_OK); return; }
    if (g->state == C_RUNNING || g->state == C_EXITED) { fail(c, "Switch", ea, FIBER_ERR_STAT); return; }

    self->state = C_SUSPENDED;
    enter(g, self->ea, c);              /* back here when something resumes self */

    t_cur = self;
    g_active_ctx = &self->ctx;
    if (from_ea) vm_write32(from_ea, self->from);
    ret(c, CELL_OK);
}

/* cellFiberPpuContextReturnToThread(s32 cause): from a context, back to its Run. */
static void ctx_return_to_thread(ppu_context* c)
{
    GuestCtx* self = t_cur;
    if (!self || !t_thread_fiber) { fail(c, "ReturnToThread", self ? self->ea : 0, FIBER_ERR_PERM); return; }
    self->state = C_SUSPENDED;
    back_to_thread(self, (int32_t)c->gpr[3]);

    t_cur = self;                       /* resumed by a later Run or Switch */
    g_active_ctx = &self->ctx;
    ret(c, CELL_OK);
}

/* Watchdog (watchdog.cpp): every guest context with its state and guest stack. The
 * PPU thread that runs a context shows only its own parked frame in the thread
 * report, so a context that is suspended while it holds a lock is visible only here. */
extern "C" void ppu_dump_guest_stack(ppu_context*, const char*);
extern "C" void bl_fiber_report(void)
{
    static const char* const names[] = { "new", "suspended", "running", "exited" };
    AcquireSRWLockShared(&s_lock);
    for (GuestCtx* g = s_ctxs; g; g = g->next) {
        fprintf(stderr, "[WATCHDOG]   fiber-ctx 0x%08X %s guest-tid %u host-tid %lu lr=0x%08X sp=0x%08X\n",
                g->ea, names[g->state & 3], (unsigned)g->ctx.thread_id, g->host_tid,
                (uint32_t)g->ctx.lr, (uint32_t)g->ctx.gpr[1]);
        if (g->state == C_SUSPENDED || g->state == C_RUNNING)
            ppu_dump_guest_stack(&g->ctx, "fiberctx");
    }
    ReleaseSRWLockShared(&s_lock);
}

/* Profiler (profiler.cpp): the context running on guest thread `tid` right now, or
 * NULL. A thread inside cellFiberPpuContextRun executes in that context, whose
 * ppu_context is not one of the registered thread contexts. */
extern "C" ppu_context* bl_fiber_running_ctx(uint32_t tid)
{
    ppu_context* r = nullptr;
    AcquireSRWLockShared(&s_lock);
    for (GuestCtx* g = s_ctxs; g; g = g->next)
        if (g->state == C_RUNNING && (uint32_t)g->ctx.thread_id == tid) { r = &g->ctx; break; }
    ReleaseSRWLockShared(&s_lock);
    return r;
}

/* CellFiberPpuContext* cellFiberPpuContextSelf(void): takes NO argument (see hle_shims.cpp). */
static void ctx_self(ppu_context* c) { c->gpr[3] = t_cur ? t_cur->ea : 0; }

static void fiber_ctx_start(const char*)
{
    ps3_hle_register_ctx(0x31252EC3u, "_cellFiberPpuContextAttributeInitialize", ctx_attr_init);
    ps3_hle_register_ctx(0x72086315u, "cellFiberPpuContextInitialize", ctx_initialize);
    ps3_hle_register_ctx(0xB3A48079u, "cellFiberPpuContextFinalize", ctx_finalize);
    ps3_hle_register_ctx(0xABA1C563u, "cellFiberPpuContextRun", ctx_run);
    ps3_hle_register_ctx(0xD0066B17u, "cellFiberPpuContextSwitch", ctx_switch);
    ps3_hle_register_ctx(0x01036193u, "cellFiberPpuContextReturnToThread", ctx_return_to_thread);
    ps3_hle_register_ctx(0x34A81091u, "cellFiberPpuContextSelf", ctx_self);
}

namespace {
struct Register {
    Register()
    {
        static const PortExtensionCallbacks cb = { nullptr, fiber_ctx_start, nullptr, nullptr };
        port_extension_register(&cb);
    }
} s_register;
}
