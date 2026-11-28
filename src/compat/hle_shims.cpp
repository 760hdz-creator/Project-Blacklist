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

static void lfq_push_body(ppu_context* c)
{
    uint32_t r;
    if (c->gpr[5]) {
        r = (uint32_t)cellSyncLFQueuePush(gp(c->gpr[3]), gp(c->gpr[4]));
    } else {
        r = (uint32_t)cellSyncLFQueueTryPush(gp(c->gpr[3]), gp(c->gpr[4]));
        if (r == CELL_SYNC_ERROR_OVERFLOW || r == CELL_SYNC_ERROR_BUSY) r = CELL_SYNC_ERROR_AGAIN;
    }
    ret(c, r);
}

static void lfq_pop_body(ppu_context* c)
{
    uint32_t r;
    if (c->gpr[5]) {
        r = (uint32_t)cellSyncLFQueuePop(gp(c->gpr[3]), gp(c->gpr[4]));
    } else {
        r = (uint32_t)cellSyncLFQueueTryPop(gp(c->gpr[3]), gp(c->gpr[4]));
        if (r == CELL_SYNC_ERROR_EMPTY || r == CELL_SYNC_ERROR_BUSY) r = CELL_SYNC_ERROR_AGAIN;
    }
    ret(c, r);
}

/* CellFiberPpuContext* cellFiberPpuContextSelf(void): NULL when not on a fiber.
 * It takes NO argument. This shim used to treat r3 as an out-pointer and store 0
 * through it; r3 is whatever the caller last had there, and func_0018E260 calls
 * it with the freshly created "MyLevel" object in r3, so the store zeroed that
 * object's vtable pointer: NULL calls on tid 6 every frame and no press-start
 * menu (found with PPU_WWATCH on the heap band, out/m4/diag2.log). */
static void fiber_context_self(ppu_context* c) { c->gpr[3] = 0; }

/* CellFiberPpu* cellFiberPpuSelf(void): NULL when not on a fiber. */
static void fiber_self(ppu_context* c) { c->gpr[3] = 0; }

static void unimplemented_fiber(ppu_context* c, const char* name)
{
    static unsigned n = 0;
    if (n++ < 16) printf("[hle-shim] %s called: fiber contexts not implemented yet\n", name);
    ret(c, 0x80760001u);   /* CELL_FIBER_ERROR_AGAIN */
}
static void fiber_ctx_init(ppu_context* c) { unimplemented_fiber(c, "cellFiberPpuContextInitialize"); }
static void fiber_ctx_run(ppu_context* c) { unimplemented_fiber(c, "cellFiberPpuContextRun"); }
static void fiber_ctx_switch(ppu_context* c) { unimplemented_fiber(c, "cellFiberPpuContextSwitch"); }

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

/* cellSpursDestroyTaskset2(CellSpursTaskset2*): nothing for the host to free. */
static void spurs_destroy_taskset2(ppu_context* c) { ret(c, CELL_OK); }

static void shims_start(const char*)
{
    ps3_hle_register_ctx(0xA7A94892u, "cellSpursJoinTask2", spurs_join_task2);
    ps3_hle_register_ctx(0x1EBCF459u, "cellSpursDestroyTaskset2", spurs_destroy_taskset2);
    ps3_hle_register_ctx(0xBA5961CAu, "_cellSyncLFQueuePushBody", lfq_push_body);
    ps3_hle_register_ctx(0xE1BC7ADDu, "_cellSyncLFQueuePopBody", lfq_pop_body);
    ps3_hle_register_ctx(0x34A81091u, "cellFiberPpuContextSelf", fiber_context_self);
    ps3_hle_register_ctx(0x5D9A7034u, "cellFiberPpuSelf", fiber_self);
    ps3_hle_register_ctx(0x72086315u, "cellFiberPpuContextInitialize", fiber_ctx_init);
    ps3_hle_register_ctx(0xABA1C563u, "cellFiberPpuContextRun", fiber_ctx_run);
    ps3_hle_register_ctx(0xD0066B17u, "cellFiberPpuContextSwitch", fiber_ctx_switch);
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
