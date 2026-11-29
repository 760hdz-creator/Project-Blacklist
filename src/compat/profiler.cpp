/*
 * BLACKLIST_PROF="<from_s>,<to_s>": sampling profiler for the gameplay fps work.
 * Between from_s and to_s (seconds after start) a host thread samples every guest
 * thread about once per millisecond: "HLE <name>" when the thread is inside an HLE call
 * (g_hle_inflight), else "lr <addr>" (the return address of its last call, which
 * names the guest function it is running or the call site it is in). At to_s it
 * prints, per guest thread, the sample count and the top entries.
 *
 * It answers "which thread limits the frame rate and what is it doing": a thread
 * that is mostly "HLE sys_lwcond_wait" is waiting, one that is mostly in a few
 * lr values is busy there.
 */
#include "ppu_recomp.h"
#include "port_extension.h"

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <windows.h>

#include <algorithm>
#include <string>
#include <unordered_map>
#include <vector>

extern "C" const char* g_hle_inflight[64];          /* ppu_hle.cpp */
extern "C" long bl_ppu_contexts(ppu_context*** out); /* patched ppu_loader.cpp */
extern "C" ppu_context* bl_fiber_running_ctx(uint32_t tid); /* fiber_context.cpp */
extern "C" uint8_t* vm_base;

/* Return address saved by the caller of the frame at `sp` (back chain at +0, LR save
 * word of the caller's frame at +0x10, 64-bit big-endian), 0 if it looks invalid. */
static uint32_t frame_ret(uint32_t* sp)
{
    if (!*sp || (*sp & 0xF) || *sp < 0x10000u) { *sp = 0; return 0; }
    const uint8_t* p = vm_base + *sp;
    uint32_t back = (uint32_t)p[4] << 24 | (uint32_t)p[5] << 16 | (uint32_t)p[6] << 8 | p[7];
    if (!back || (back & 0xF) || back <= *sp || back - *sp > 0x100000u) { *sp = 0; return 0; }
    const uint8_t* q = vm_base + back + 0x10;
    *sp = back;
    return (uint32_t)q[4] << 24 | (uint32_t)q[5] << 16 | (uint32_t)q[6] << 8 | q[7];
}

static int s_from, s_to;

struct ThreadProfile {
    uint64_t samples = 0;
    std::unordered_map<std::string, uint64_t> hits;
};

static DWORD WINAPI prof_thread(LPVOID)
{
    Sleep((DWORD)s_from * 1000u);
    std::unordered_map<uint32_t, ThreadProfile> prof;
    const ULONGLONG end = GetTickCount64() + (ULONGLONG)(s_to - s_from) * 1000u;
    char key[128];
    uint64_t ticks = 0;
    while (GetTickCount64() < end) {
        ppu_context** ctxs = nullptr;
        const long n = bl_ppu_contexts(&ctxs);
        for (long i = 0; i < n; i++) {
            ppu_context* c = ctxs[i];
            if (!c) continue;
            const uint32_t tid = (uint32_t)c->thread_id;
            const char* hle = tid < 64u ? g_hle_inflight[tid] : nullptr;
            ppu_context* f = bl_fiber_running_ctx(tid);
            const char* tag = f ? "fiber " : "";
            if (f) c = f;
            uint32_t sp = (uint32_t)c->gpr[1];
            const uint32_t r1 = frame_ret(&sp), r2 = frame_ret(&sp);
            if (hle) snprintf(key, sizeof key, "%sHLE %s < 0x%08X < 0x%08X", tag, hle, r1, r2);
            else     snprintf(key, sizeof key, "%slr 0x%08X < 0x%08X < 0x%08X", tag, (uint32_t)c->lr, r1, r2);
            ThreadProfile& p = prof[tid];
            p.samples++;
            p.hits[key]++;
        }
        ticks++;
        Sleep(1);   /* 1-16 ms depending on the timer resolution; the shares stay valid */
    }

    fprintf(stderr, "[PROF] %d-%d s: %llu sample ticks\n", s_from, s_to, (unsigned long long)ticks);
    std::vector<uint32_t> tids;
    for (auto& kv : prof) tids.push_back(kv.first);
    std::sort(tids.begin(), tids.end());
    for (uint32_t tid : tids) {
        ThreadProfile& p = prof[tid];
        std::vector<std::pair<std::string, uint64_t>> v(p.hits.begin(), p.hits.end());
        std::sort(v.begin(), v.end(), [](const auto& a, const auto& b) { return a.second > b.second; });
        fprintf(stderr, "[PROF] guest-tid %u: %llu samples\n", tid, (unsigned long long)p.samples);
        for (size_t k = 0; k < v.size() && k < 12; k++)
            fprintf(stderr, "[PROF]     %5.1f%%  %s\n", 100.0 * (double)v[k].second / (double)p.samples,
                    v[k].first.c_str());
    }
    fflush(stderr);
    return 0;
}

static void prof_start(const char*)
{
    const char* e = getenv("BLACKLIST_PROF");
    if (!e || sscanf(e, "%d,%d", &s_from, &s_to) != 2 || s_to <= s_from || s_from < 0) return;
    fprintf(stderr, "[PROF] sampling %d-%d s\n", s_from, s_to);
    CreateThread(NULL, 0, prof_thread, NULL, 0, NULL);
}

namespace {
struct Register {
    Register()
    {
        static const PortExtensionCallbacks cb = { nullptr, prof_start, nullptr, nullptr };
        port_extension_register(&cb);
    }
} s_register;
}
