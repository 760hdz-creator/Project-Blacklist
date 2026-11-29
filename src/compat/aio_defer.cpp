/*
 * Deferred cellFsAio completion callbacks (Project Blacklist).
 *
 * Upstream runtime/ppu/ppu_fs.cpp (fs_aio_submit) performs an AIO read synchronously and calls the guest's
 * completion callback BEFORE cellFsAioRead returns (its own "ponytail" note warns about exactly this).
 * Blacklist's only caller, Gear::AsynchDevice vf26 (0x00034680), writes the done-event AFTER the call
 * returns: aio+0x28 = return value, byte [dev+0x49C] = 1, then 0004B6B4(dev+0x254, r4 = 0) = lwmutex lock,
 * byte [ev+0x20] = r4, sys_lwcond_signal_all, unlock. The completion callback 000347EC does the same with
 * r4 = the aio pointer (non-zero). Called first, the callback's "done" was always overwritten with 0 by the
 * submit path, so no streamed read ever completed: the level's .asstrm sectors (near world, ground, fence)
 * never arrived and only the resident far LOD was drawn. Found by session D (static analysis) and
 * session B (2026-11-29).
 *
 * Fix: ppu_fs.cpp calls bl_aio_complete() instead of ps3_invoke_guest(); a host worker thread fires the
 * callbacks in submit order, each no earlier than BLACKLIST_AIO_DELAY_US (default 2000 us) after its submit,
 * i.e. after the guest has returned from cellFsAioRead and armed its state, as on hardware where the AIO
 * thread completes later. ppu_guest_call works from host-only threads (per-host-thread callback stack and a
 * sentinel thread id, like the GCM ticker). BLACKLIST_AIO_SYNC=1 = upstream behaviour (callback inline).
 * "[aio-defer]" logs the first completions and then every power of two.
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <chrono>
#include <condition_variable>
#include <deque>
#include <mutex>
#include <thread>
#ifdef _WIN32
#include <windows.h>
#include <process.h>
#endif
#include "ps3emu/guest_call.h"

namespace {
struct AioDone {
    uint32_t opd;
    uint64_t aio, err, id, n;
    std::chrono::steady_clock::time_point due;
};
std::mutex g_mu;
std::condition_variable g_cv;
std::deque<AioDone> g_q;
bool g_started = false;
uint64_t g_done = 0;

long env_long(const char* name, long def)
{
    const char* e = getenv(name);
    return (e && *e) ? strtol(e, nullptr, 0) : def;
}

void worker_loop()
{
    for (;;) {
        AioDone d;
        {
            std::unique_lock<std::mutex> lk(g_mu);
            g_cv.wait(lk, [] { return !g_q.empty(); });
            d = g_q.front();
            g_q.pop_front();
        }
        std::this_thread::sleep_until(d.due);
        ps3_invoke_guest(d.opd, d.aio, d.err, d.id, d.n, 0, 0, 0, 0);
        const uint64_t k = ++g_done;
        if (k <= 8 || !(k & (k - 1)))
            fprintf(stderr, "[aio-defer] completion %llu: id=%lld aio=0x%08llX err=%lld size=%llu\n",
                    (unsigned long long)k, (long long)(int64_t)d.id, (unsigned long long)d.aio,
                    (long long)(int64_t)d.err, (unsigned long long)d.n);
    }
}

#ifdef _WIN32
unsigned __stdcall worker_entry(void*) { worker_loop(); return 0; }
#endif

void start_worker()
{
#ifdef _WIN32
    /* Lifted guest code runs on the host stack: give the worker a guest-thread-sized one. */
    uintptr_t h = _beginthreadex(nullptr, 64u * 1024u * 1024u, worker_entry, nullptr,
                                 STACK_SIZE_PARAM_IS_A_RESERVATION, nullptr);
    if (h) CloseHandle((HANDLE)h);
    else std::thread(worker_loop).detach();
#else
    std::thread(worker_loop).detach();
#endif
}
}  // namespace

extern "C" void bl_aio_complete(uint32_t cb_opd, uint64_t aio, uint64_t err, uint64_t id, uint64_t n)
{
    static const int sync = (int)env_long("BLACKLIST_AIO_SYNC", 0);
    static const long delay_us = env_long("BLACKLIST_AIO_DELAY_US", 2000);
    if (sync) {
        ps3_invoke_guest(cb_opd, aio, err, id, n, 0, 0, 0, 0);
        return;
    }
    std::lock_guard<std::mutex> lk(g_mu);
    if (!g_started) {
        g_started = true;
        fprintf(stderr, "[aio-defer] AIO completion callbacks deferred %ld us on a worker thread "
                        "(BLACKLIST_AIO_SYNC=1 = inline)\n", delay_us);
        start_worker();
    }
    g_q.push_back({cb_opd, aio, err, id, n,
                   std::chrono::steady_clock::now() + std::chrono::microseconds(delay_us)});
    g_cv.notify_one();
}
