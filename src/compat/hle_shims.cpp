/*
 * HLE entry points Blacklist imports that the runtime does not register.
 *
 * - _cellSyncLFQueuePushBody / _cellSyncLFQueuePopBody: what the SDK's inline
 *   cellSyncLFQueuePush/TryPush/Pop/TryPop call, with r5 = isBlocking. Mapped onto
 *   upstream's cellSyncLFQueue* (libs/sync/cellSync.c), which keeps the queue state.
 *   Non-blocking and full/empty -> CELL_SYNC_ERROR_AGAIN, as firmware (and RPCS3) do.
 * - cellFiberPpuContextSelf / cellFiberPpuSelf: "not running on a fiber". Blacklist
 *   and libspurs_jq ask this from ordinary PPU threads; real fiber contexts are not
 *   implemented yet, so a caller that does create one is logged.
 *
 * Registered as ctx handlers in the start hook. NIDs were resolved against RPCS3's
 * module function names (compute_nid).
 */
#include "ppu_recomp.h"
#include "port_extension.h"
#include "ps3emu/error_codes.h"

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>   /* getenv (BLACKLIST_DIAG_LFQ) */
#include <windows.h>   /* Sleep */

extern uint8_t* vm_base;

extern "C" void ps3_hle_register_ctx(uint32_t nid, const char* name, void (*fn)(ppu_context*));
extern "C" void vm_write32(uint64_t a, uint32_t v);

extern "C" int32_t cellSyncLFQueuePush(void* queue, const void* data);
extern "C" int32_t cellSyncLFQueueTryPush(void* queue, const void* data);
extern "C" int32_t cellSyncLFQueuePop(void* queue, void* data);
extern "C" int32_t cellSyncLFQueueTryPop(void* queue, void* data);

#define CELL_SYNC_ERROR_AGAIN    0x80410101u
#define CELL_SYNC_ERROR_BUSY     0x8041010Au
#define CELL_SYNC_ERROR_OVERFLOW 0x80410112u
#define CELL_SYNC_ERROR_EMPTY    0x80410113u

static void* gp(uint64_t ea) { return (void*)(uintptr_t)(uint32_t)ea; }   /* upstream applies GUEST_PTR */
static void ret(ppu_context* c, uint32_t v) { c->gpr[3] = (uint64_t)(int64_t)(int32_t)v; }

/* Upstream cellSyncLFQueueTryPush/TryPop return BUSY when their single CAS on the
 * host-side queue lock fails, even if the queue has room / data (cellSync.c
 * TryPush ~659, TryPop ~717). On hardware a non-blocking push only fails when the
 * queue is FULL (AGAIN). The game ignores the result of its non-blocking pushes
 * (TaskWorkerThread job submit, ppu_recomp_003.cpp ~133761), so a push that lost
 * the CAS to a concurrent pop vanished: in fb_run45 the job that sends port 51
 * was dropped and tid 6 waited on queue 52 forever while holding the lock the
 * render thread needed (the "early stall", see STATE.md). The lock is held for
 * one memcpy only, so retry contention here and report AGAIN only for FULL/EMPTY. */
typedef int32_t (*lfq_try_fn)(void*, void*);
static int32_t lfq_try_push(void* q, void* d) { return cellSyncLFQueueTryPush(q, d); }
static int32_t lfq_try_pop(void* q, void* d) { return cellSyncLFQueueTryPop(q, d); }
static uint32_t lfq_retry_busy(lfq_try_fn fn, void* q, void* d)
{
    for (unsigned spins = 0;; spins++) {
        const uint32_t r = (uint32_t)fn(q, d);
        if (r != CELL_SYNC_ERROR_BUSY) return r;
        if ((spins & 63) == 63) SwitchToThread();
    }
}

/* Blocking mode: loop over the Try variants instead of calling upstream
 * cellSyncLFQueuePush/Pop. Those retry a lost race by calling themselves with the
 * pointers they already passed through GUEST_PTR (cellSync.c ~646 and the Pop
 * twin); GUEST_PTR truncates to 32 bits and adds vm_base again, and vm_base is
 * only 64 KiB aligned (VirtualAlloc in main.cpp), so the retry used a wrong
 * address. It fires when two consumers race for the last element. */
static uint32_t lfq_blocking(lfq_try_fn fn, uint32_t not_ready, void* q, void* d)
{
    for (unsigned spins = 0;; spins++) {
        const uint32_t r = lfq_retry_busy(fn, q, d);
        if (r != not_ready) return r;
        if ((spins & 1023) == 1023) Sleep(0); else if ((spins & 63) == 63) SwitchToThread();
    }
}

/* A non-blocking push the game ignores is lost if the queue is really full:
 * say so once per queue address range instead of failing silently. */
static void lfq_note_full(uint64_t q)
{
    static volatile long n = 0;
    if (InterlockedIncrement(&n) <= 8)
        fprintf(stderr, "[lfq] non-blocking push on FULL queue 0x%08X -> AGAIN (callers that ignore it drop the item)\n",
                (uint32_t)q);
}

/* BLACKLIST_DIAG_LFQ=1 (session D, purely additive): per-queue counters for the two shims,
 * printed every 5 s as "[lfq-diag] q=<ea> push in/ok/again pop in/ok/again inflight lr.. hdr=..".
 * "in" counts entries and "ok"/"again" exits, so in - ok - again = threads still inside a
 * blocking call. hdr = upstream cellSync's own queue state, which it keeps IN the guest's
 * 128-byte CellSyncLFQueue as host little-endian fields: head, tail, count, depth, elemSize,
 * buffer (64-bit host pointer at +24), direction (+32), lock (+36). A producer or consumer that
 * bypasses the shim (inline SDK code, an SPU using the real SDK layout) would desync from it.
 * Used to find where the S_AFB sector stream requests stop (STATE.md "[session D] fb_run63"). */
static int s_lfqd = -1;
static struct { volatile LONG q; volatile LONG pin, pok, pag, oin, ook, oag; volatile LONG plr, olr; } s_lfqd_t[64];
static volatile LONG64 s_lfqd_last;

static int lfqd_slot(uint32_t q)
{
    for (int i = 0; i < 64; i++) {
        const LONG cur = s_lfqd_t[i].q;
        if (cur == (LONG)q) return i;
        if (cur == 0 && InterlockedCompareExchange(&s_lfqd_t[i].q, (LONG)q, 0) == 0) return i;
        if (s_lfqd_t[i].q == (LONG)q) return i;
    }
    return -1;
}

static void lfqd_report(void)
{
    const LONG64 now = (LONG64)GetTickCount64(), last = s_lfqd_last;
    if (now - last < 5000 || InterlockedCompareExchange64(&s_lfqd_last, now, last) != last) return;
    for (int i = 0; i < 64; i++) {
        const uint32_t q = (uint32_t)s_lfqd_t[i].q;
        if (!q) continue;
        const uint32_t* h = (const uint32_t*)(vm_base + q);   /* host-endian upstream fields */
        fprintf(stderr, "[lfq-diag] q=0x%08X push in/ok/again %ld/%ld/%ld pop in/ok/again %ld/%ld/%ld "
                        "inflight push %ld pop %ld lr push 0x%08X pop 0x%08X hdr head=%u tail=%u count=%u "
                        "depth=%u elem=%u dir=%u lock=%u\n",
                q, s_lfqd_t[i].pin, s_lfqd_t[i].pok, s_lfqd_t[i].pag, s_lfqd_t[i].oin, s_lfqd_t[i].ook,
                s_lfqd_t[i].oag, s_lfqd_t[i].pin - s_lfqd_t[i].pok - s_lfqd_t[i].pag,
                s_lfqd_t[i].oin - s_lfqd_t[i].ook - s_lfqd_t[i].oag, (uint32_t)s_lfqd_t[i].plr,
                (uint32_t)s_lfqd_t[i].olr, h[0], h[1], h[2], h[3], h[4], h[8], h[9]);
    }
    fflush(stderr);
}

/* enter: returns the slot (or -1); leave: count the result */
static int lfqd_enter(ppu_context* c, int pop)
{
    if (s_lfqd < 0) { const char* e = getenv("BLACKLIST_DIAG_LFQ"); s_lfqd = (e && *e && e[0] != '0'); }
    if (!s_lfqd) return -1;
    const int s = lfqd_slot((uint32_t)c->gpr[3]);
    if (s < 0) return -1;
    if (pop) { InterlockedIncrement(&s_lfqd_t[s].oin); s_lfqd_t[s].olr = (LONG)(uint32_t)c->lr; }
    else     { InterlockedIncrement(&s_lfqd_t[s].pin); s_lfqd_t[s].plr = (LONG)(uint32_t)c->lr; }
    lfqd_report();
    return s;
}

static void lfqd_leave(int s, int pop, uint32_t r)
{
    if (s < 0) return;
    if (pop) InterlockedIncrement(r == 0 ? &s_lfqd_t[s].ook : &s_lfqd_t[s].oag);
    else     InterlockedIncrement(r == 0 ? &s_lfqd_t[s].pok : &s_lfqd_t[s].pag);
}

static void lfq_push_body(ppu_context* c)
{
    const int dslot = lfqd_enter(c, 0);
    uint32_t r;
    if (c->gpr[5]) {
        r = lfq_blocking(lfq_try_push, CELL_SYNC_ERROR_OVERFLOW, gp(c->gpr[3]), gp(c->gpr[4]));
    } else {
        r = lfq_retry_busy(lfq_try_push, gp(c->gpr[3]), gp(c->gpr[4]));
        if (r == CELL_SYNC_ERROR_OVERFLOW) { lfq_note_full(c->gpr[3]); r = CELL_SYNC_ERROR_AGAIN; }
    }
    lfqd_leave(dslot, 0, r);
    ret(c, r);
}

static void lfq_pop_body(ppu_context* c)
{
    const int dslot = lfqd_enter(c, 1);
    uint32_t r;
    if (c->gpr[5]) {
        r = lfq_blocking(lfq_try_pop, CELL_SYNC_ERROR_EMPTY, gp(c->gpr[3]), gp(c->gpr[4]));
    } else {
        r = lfq_retry_busy(lfq_try_pop, gp(c->gpr[3]), gp(c->gpr[4]));
        if (r == CELL_SYNC_ERROR_EMPTY) r = CELL_SYNC_ERROR_AGAIN;
    }
    lfqd_leave(dslot, 1, r);
    ret(c, r);
}

/* cellFiberPpuContextSelf and the rest of the context API live in fiber_context.cpp.
 * Note: ContextSelf takes NO argument. An earlier shim treated r3 as an out-pointer
 * and stored 0 through it; func_0018E260 calls it with the freshly created
 * "MyLevel" object in r3, so the store zeroed that object's vtable pointer: NULL
 * calls on tid 6 every frame and no press-start menu (out/m4/diag2.log). */

/* CellFiberPpu* cellFiberPpuSelf(void): NULL when not on a scheduler fiber. */
static void fiber_self(ppu_context* c) { c->gpr[3] = 0; }

/* cellSpursJoinTask2(CellSpursTaskset2* taskset, CellSpursTaskId id, s32* exitCode)
 *
 * Not registered upstream, so the call was faked as CELL_OK: it "joined" a task
 * that had not run yet. Blacklist creates a Taskset2, starts one task, joins it
 * and destroys the taskset (cellSpursDestroyTaskset2) while loading the menu;
 * whatever the task produces was read before it existed (the "MyLevel" object
 * came back with a NULL vtable and the press-start menu never started).
 *
 * Wait the way the PPU library does: until the task's bit in the taskset's
 * enabled bitset (+0x30, 128 bits, task 0 = MSB) is clear -- the runtime clears
 * it when the task exits (spu_taskset_task_exited). The exit code is in the
 * Taskset2 exit-code array (+0x1980, 16 bytes per task: code at +8, state in the
 * low nibble of byte 15, 2 = exited, 4 = joined). */
static void spurs_join_task2(ppu_context* c)
{
    const uint32_t ts = (uint32_t)c->gpr[3], id = (uint32_t)c->gpr[4], out = (uint32_t)c->gpr[5];
    if (!ts || (ts & 0x7Fu)) { ret(c, 0x80410902u); return; }   /* CELL_SPURS_TASK_ERROR_NULL_POINTER / ALIGN */
    if (id >= 128) { ret(c, 0x80410902u); return; }
    volatile uint8_t* en = vm_base + ts + 0x30 + id / 8;
    const uint8_t m = (uint8_t)(0x80u >> (id & 7));
    unsigned ms = 0;
    while (*en & m) {
        Sleep(1);
        if (++ms == 30000) {
            printf("[hle-shim] cellSpursJoinTask2(ts=0x%08X id=%u): task still enabled after 30 s, "
                   "returning\n", ts, id);
            break;
        }
    }
    uint8_t* e = vm_base + ts + 0x1980 + 16u * id;
    uint32_t code = ((uint32_t)e[8] << 24) | ((uint32_t)e[9] << 16) | ((uint32_t)e[10] << 8) | e[11];
    if ((e[15] & 0xF) == 2) e[15] = (uint8_t)((e[15] & 0xF0) | 4);
    if (out) vm_write32(out, code);
    static unsigned n = 0;
    if (n++ < 8) printf("[hle-shim] cellSpursJoinTask2(ts=0x%08X id=%u) -> exit 0x%08X after %u ms\n",
                        ts, id, code, ms);
    ret(c, CELL_OK);
}

/* cellSpursTryJoinTask2(CellSpursTaskset2* taskset, CellSpursTaskId id, s32* exitCode)
 *
 * Also unregistered upstream and faked as CELL_OK: tid 6 polls task 0 of taskset
 * 0x11379C00 with it right before the post-cinematic task burst (run22) and was
 * told the task had already finished. Same state as JoinTask2, without waiting:
 * CELL_SPURS_TASK_ERROR_AGAIN while the task's enabled bit is still set (the
 * caller, func_001993DC, treats only 0x80410901 as "still running"). */
static void spurs_try_join_task2(ppu_context* c)
{
    const uint32_t ts = (uint32_t)c->gpr[3], id = (uint32_t)c->gpr[4], out = (uint32_t)c->gpr[5];
    if (!ts || (ts & 0x7Fu) || id >= 128) { ret(c, 0x80410902u); return; }
    const uint8_t m = (uint8_t)(0x80u >> (id & 7));
    static unsigned n = 0;
    if (vm_base[ts + 0x30 + id / 8] & m) {
        if (n++ < 16) printf("[hle-shim] cellSpursTryJoinTask2(ts=0x%08X id=%u) -> AGAIN\n", ts, id);
        ret(c, 0x80410901u);   /* CELL_SPURS_TASK_ERROR_AGAIN */
        return;
    }
    uint8_t* e = vm_base + ts + 0x1980 + 16u * id;
    uint32_t code = ((uint32_t)e[8] << 24) | ((uint32_t)e[9] << 16) | ((uint32_t)e[10] << 8) | e[11];
    if ((e[15] & 0xF) == 2) e[15] = (uint8_t)((e[15] & 0xF0) | 4);
    if (out) vm_write32(out, code);
    if (n++ < 16) printf("[hle-shim] cellSpursTryJoinTask2(ts=0x%08X id=%u) -> exit 0x%08X\n", ts, id, code);
    ret(c, CELL_OK);
}

/* cellSpursSendWorkloadSignal(CellSpurs* spurs, CellSpursWorkloadId wid): set the
 * workload's bit in wklSignal1 (+0x70, be16, wid 0 = MSB) or wklSignal2 (+0x78) for
 * wid 16..31. Called once by LLE libspurs_jq (wid 0) and was faked before. */
static void spurs_send_workload_signal(ppu_context* c)
{
    const uint32_t sp = (uint32_t)c->gpr[3], wid = (uint32_t)c->gpr[4];
    if (!sp || (sp & 0x7Fu)) { ret(c, 0x80410711u); return; }   /* CELL_SPURS_POLICY_MODULE_ERROR_NULL_POINTER */
    if (wid >= 32) { ret(c, 0x80410702u); return; }             /* ..._INVAL */
    const uint32_t w = wid & 15, off = (wid < 16 ? 0x70u : 0x78u) + w / 8;
    _InterlockedOr8((volatile char*)(vm_base + sp + off), (char)(0x80u >> (w & 7)));
    ret(c, CELL_OK);
}

/* cellSpursDestroyTaskset2(CellSpursTaskset2*): nothing for the host to free. */
static void spurs_destroy_taskset2(ppu_context* c) { ret(c, CELL_OK); }

static void shims_start(const char*)
{
    ps3_hle_register_ctx(0xA7A94892u, "cellSpursJoinTask2", spurs_join_task2);
    ps3_hle_register_ctx(0x1EBCF459u, "cellSpursDestroyTaskset2", spurs_destroy_taskset2);
    ps3_hle_register_ctx(0x838FA4F0u, "cellSpursTryJoinTask2", spurs_try_join_task2);
    ps3_hle_register_ctx(0x1D2BCA4Bu, "cellSpursSendWorkloadSignal", spurs_send_workload_signal);
    ps3_hle_register_ctx(0xBA5961CAu, "_cellSyncLFQueuePushBody", lfq_push_body);
    ps3_hle_register_ctx(0xE1BC7ADDu, "_cellSyncLFQueuePopBody", lfq_pop_body);
    ps3_hle_register_ctx(0x5D9A7034u, "cellFiberPpuSelf", fiber_self);
}

namespace {
struct Register {
    Register()
    {
        static const PortExtensionCallbacks cb = { nullptr, shims_start, nullptr, nullptr };
        port_extension_register(&cb);
    }
} s_register;
}
