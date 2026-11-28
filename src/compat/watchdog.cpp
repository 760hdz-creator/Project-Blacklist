/*
 * BLACKLIST_WATCHDOG="<s1>,<s2>,...": at each time (seconds after start) print which
 * HLE every guest thread is inside and each guest thread's lr + guest call chain
 * (upstream ppu_report_guest_lrs). Used for the post-cinematic stall, where flips
 * stop and the log only shows a SPURS signal ping-pong.
 */
#include "port_extension.h"

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <windows.h>

extern "C" const char* g_hle_inflight[64];   /* ppu_hle.cpp, PS3_HLE_INFLIGHT_MAX */
extern "C" void ppu_report_guest_lrs(void);  /* ppu_loader.cpp */
extern "C" uint8_t* vm_base;
extern "C" void bl_fiber_report(void);       /* fiber_context.cpp */

static uint32_t guest_be32(uint32_t ea)
{
    const uint8_t* p = vm_base + ea;
    return (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3];
}

/* lwmutex a guest thread is blocked on in sys_lwmutex_lock (patched ppu_sysprx.cpp
 * copy, see CMakeLists.txt), 0 when it is not blocked. */
extern "C" volatile uint32_t bl_lwm_wait[64];
volatile uint32_t bl_lwm_wait[64];

static void report_lwmutex_waits(void)
{
    for (unsigned t = 0; t < 64u; t++) {
        const uint32_t lwm = bl_lwm_wait[t];
        if (!lwm) continue;
        /* sys_lwmutex_t: +0x00 owner thread id, +0x0C recursion count (LWM_OWNER/LWM_RECUR) */
        fprintf(stderr, "[WATCHDOG]   guest-tid %-3u blocked on lwmutex 0x%08X: owner tid %u, recursion %u\n",
                t, lwm, guest_be32(lwm), guest_be32(lwm + 0x0C));
    }
}

static int s_times[32], s_ntimes;

static DWORD WINAPI watchdog_thread(LPVOID)
{
    int prev = 0;
    for (int i = 0; i < s_ntimes; i++) {
        Sleep((DWORD)(s_times[i] - prev) * 1000u);
        prev = s_times[i];
        fprintf(stderr, "[WATCHDOG] ---- %d s ----\n", s_times[i]);
        for (unsigned t = 0; t < 64u; t++)
            if (g_hle_inflight[t]) fprintf(stderr, "[WATCHDOG]   guest-tid %-3u in HLE %s\n", t, g_hle_inflight[t]);
        report_lwmutex_waits();
        ppu_report_guest_lrs();
        bl_fiber_report();
        fflush(stderr);
    }
    return 0;
}

static void watchdog_start(const char*)
{
    const char* e = getenv("BLACKLIST_WATCHDOG");
    if (!e) return;
    for (const char* p = e; *p && s_ntimes < 32;) {
        int v = atoi(p);
        if (v > (s_ntimes ? s_times[s_ntimes - 1] : 0)) s_times[s_ntimes++] = v;
        p = strchr(p, ',');
        if (!p) break;
        p++;
    }
    if (s_ntimes) CreateThread(NULL, 0, watchdog_thread, NULL, 0, NULL);
}

namespace {
struct Register {
    Register()
    {
        static const PortExtensionCallbacks cb = { nullptr, watchdog_start, nullptr, nullptr };
        port_extension_register(&cb);
    }
} s_register;
}
