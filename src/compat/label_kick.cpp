/*
 * Default ON (BLACKLIST_LABEL_KICK=0 = off): wake the FIFO walker when the game
 * starts waiting on an RSX label.
 *
 * fb_run134/139 (2026-11-30): the main thread and the guest render-submit thread
 * spend 16% / 46% in func_00BDE8B8(obj, target), which reads
 * cellGcmGetLabelAddress([obj+0x6710] & 0xFF) (label 252) and loops
 * sys_timer_usleep(100) until the label reaches target. The label is written by
 * the FIFO walker on the present thread when it reaches the release, and that
 * thread idles in cellGcm_fifo_kick_wait(4) between drains (main.cpp); lifted
 * code stores put inline, so nothing wakes it (PS3RECOMP_GCM_PPU_PUT_KICK only
 * sees out-of-line stores). The host profile shows the render thread running
 * only ~24% while the game waits.
 *
 * The wait function calls cellGcmGetLabelAddress first (it is a direct bl in
 * lifted code, so a function-registry wrapper would never run; the import is
 * HLE, so this ctx handler replaces it). It returns the same address as
 * upstream (GCM label window 0x20000000 + index * 0x10, 256 labels) and, when
 * on, signals the walker's kick event. Every call counts (printed every 10 s
 * when on), so the call rate is known.
 */
#include "ppu_recomp.h"
#include "port_extension.h"

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#define WIN32_LEAN_AND_MEAN
#include <windows.h>

extern "C" void ps3_hle_register_ctx(uint32_t nid, const char* name, void (*fn)(ppu_context*));
extern "C" void* cellGcm_fifo_kick_event(void);

static const uint32_t kLabelBase = 0x20000000u;   /* GCM_LABEL_GUEST_BASE (label 252 = 0x20000FC0) */
static const uint32_t kLabelStride = 0x10u;
static const uint32_t kLabelCount = 256u;

static HANDLE s_kick;
static volatile LONG64 s_calls, s_kicks;
static volatile LONG64 s_next_ms;

static void get_label_address_kick(ppu_context* c)
{
    const uint32_t index = (uint32_t)c->gpr[3] & 0xFFu;   /* u8 argument */
    c->gpr[3] = index < kLabelCount ? kLabelBase + index * kLabelStride : 0u;
    InterlockedIncrement64(&s_calls);
    if (s_kick) {
        SetEvent(s_kick);
        InterlockedIncrement64(&s_kicks);
    }
    const LONG64 now = (LONG64)GetTickCount64();
    LONG64 next = s_next_ms;
    if (now >= next && InterlockedCompareExchange64(&s_next_ms, now + 10000, next) == next)
        fprintf(stderr, "[label-kick] GetLabelAddress calls %lld, walker kicks %lld\n",
                (long long)s_calls, (long long)s_kicks);
}

static void label_kick_start(const char*)
{
    const char* e = getenv("BLACKLIST_LABEL_KICK");
    if (e && e[0] == '0') { fprintf(stderr, "[label-kick] off (BLACKLIST_LABEL_KICK=0)\n"); return; }
    s_kick = (HANDLE)cellGcm_fifo_kick_event();
    s_next_ms = (LONG64)GetTickCount64() + 10000;
    ps3_hle_register_ctx(0xF80196C1u, "cellGcmGetLabelAddress", get_label_address_kick);
    fprintf(stderr, "[label-kick] on: cellGcmGetLabelAddress wakes the FIFO walker (kick event %s)\n",
            s_kick ? "ok" : "MISSING");
}

namespace {
struct Register {
    Register()
    {
        static const PortExtensionCallbacks cb = { nullptr, label_kick_start, nullptr, nullptr };
        port_extension_register(&cb);
    }
} s_register;
}
