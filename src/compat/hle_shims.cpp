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

/* cellFiberPpuContextSelf(CellFiberPpuContext** context): NULL when not on a fiber. */
static void fiber_context_self(ppu_context* c)
{
    if (c->gpr[3]) vm_write32((uint32_t)c->gpr[3], 0);
    ret(c, CELL_OK);
}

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

static void shims_start(const char*)
{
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
