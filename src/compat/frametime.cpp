/*
 * BLACKLIST_FRAMETIME="<from_s>,<to_s>": frame pacing for the stutter work.
 * Between from_s and to_s (seconds after start) a host thread polls the live-draw
 * present counter (rsx_live_draw_get_frames) every ~0.5 ms with a high-resolution
 * waitable timer and records the QPC time of each counter change. At to_s it prints:
 *   - frame-interval histogram (ms buckets matching 60 Hz vblank multiples),
 *   - p50/p90/p99/max interval, average fps,
 *   - "multi" = polls that saw the counter jump by more than one (frames shorter
 *     than the poll period, i.e. presents that did not wait for a vblank),
 *   - the 24 longest hitches with their time, so they can be matched to log lines.
 * A smooth vsync'd run shows one dominant bucket (16.7 or 33.3 ms); alternating
 * 16.7/33.3 ms buckets mean judder (rate between 30 and 60 fps on a 60 Hz beat).
 */
#include "port_extension.h"

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <windows.h>

#include <algorithm>
#include <vector>

extern "C" uint32_t rsx_live_draw_get_frames(void); /* rsx_live_draw.c */

static int s_from, s_to;

static DWORD WINAPI ft_thread(LPVOID)
{
    Sleep((DWORD)s_from * 1000u);
    LARGE_INTEGER fq, t0, now;
    QueryPerformanceFrequency(&fq);
    QueryPerformanceCounter(&t0);
    const double to_ms = 1000.0 / (double)fq.QuadPart;
    HANDLE timer = CreateWaitableTimerExW(NULL, NULL, CREATE_WAITABLE_TIMER_HIGH_RESOLUTION, TIMER_ALL_ACCESS);
    if (!timer) timer = CreateWaitableTimerW(NULL, FALSE, NULL);

    std::vector<double> iv;       /* frame intervals, ms */
    std::vector<double> at;       /* end time of each interval, s since start */
    iv.reserve(1 << 16);
    at.reserve(1 << 16);
    uint32_t last = rsx_live_draw_get_frames(), first = last;
    LONGLONG last_t = t0.QuadPart;
    uint64_t polls = 0, multi = 0;
    const LONGLONG end = t0.QuadPart + (LONGLONG)(s_to - s_from) * fq.QuadPart;
    for (;;) {
        LARGE_INTEGER due; due.QuadPart = -5000;   /* 0.5 ms, relative, 100 ns units */
        SetWaitableTimer(timer, &due, 0, NULL, NULL, FALSE);
        WaitForSingleObject(timer, 5);
        QueryPerformanceCounter(&now);
        polls++;
        const uint32_t f = rsx_live_draw_get_frames();
        if (f != last) {
            const uint32_t d = f - last;
            if (d > 1) multi++;
            const double ms = (double)(now.QuadPart - last_t) * to_ms / (double)d;
            for (uint32_t k = 0; k < d && k < 64; k++) {
                iv.push_back(ms);
                at.push_back((double)s_from + (double)(now.QuadPart - t0.QuadPart) * to_ms / 1000.0);
            }
            last = f;
            last_t = now.QuadPart;
        }
        if (now.QuadPart >= end) break;
    }
    if (timer) CloseHandle(timer);

    const double span_ms = (double)(now.QuadPart - t0.QuadPart) * to_ms;
    fprintf(stderr, "[FRAMETIME] %d-%d s: %zu frames (counter %u..%u), %.1f fps avg, %llu polls, multi=%llu\n",
            s_from, s_to, iv.size(), first, last, iv.empty() ? 0.0 : 1000.0 * (double)iv.size() / span_ms,
            (unsigned long long)polls, (unsigned long long)multi);
    if (iv.empty()) { fflush(stderr); return 0; }

    static const double edges[] = { 8, 12, 20, 29, 38, 46, 55, 72, 105, 250, 1e30 };
    static const char* names[] = { "<8", "8-12", "12-20 (1 vbl)", "20-29", "29-38 (2 vbl)", "38-46",
                                   "46-55 (3 vbl)", "55-72 (4 vbl)", "72-105", "105-250", ">=250" };
    size_t hist[11] = {};
    for (double v : iv) { int b = 0; while (v >= edges[b]) b++; hist[b]++; }
    for (int b = 0; b < 11; b++)
        if (hist[b])
            fprintf(stderr, "[FRAMETIME]   %-14s %7zu  %5.1f%%\n", names[b], hist[b], 100.0 * (double)hist[b] / (double)iv.size());

    /* 1->2 vblank flips: how often consecutive intervals change bucket (judder rate). */
    size_t changes = 0;
    for (size_t i = 1; i < iv.size(); i++) {
        int a = 0, b = 0;
        while (iv[i - 1] >= edges[a]) a++;
        while (iv[i] >= edges[b]) b++;
        changes += a != b;
    }
    std::vector<double> s = iv;
    std::sort(s.begin(), s.end());
    auto pct = [&](double p) { return s[(size_t)(p * (double)(s.size() - 1))]; };
    fprintf(stderr, "[FRAMETIME]   p50 %.2f  p90 %.2f  p99 %.2f  max %.2f ms; bucket changes %.1f%% of frames\n",
            pct(0.5), pct(0.9), pct(0.99), s.back(), 100.0 * (double)changes / (double)iv.size());

    std::vector<size_t> idx(iv.size());
    for (size_t i = 0; i < idx.size(); i++) idx[i] = i;
    const size_t top = std::min<size_t>(24, idx.size());
    std::partial_sort(idx.begin(), idx.begin() + top, idx.end(), [&](size_t a, size_t b) { return iv[a] > iv[b]; });
    std::sort(idx.begin(), idx.begin() + top, [&](size_t a, size_t b) { return at[a] < at[b]; });
    for (size_t k = 0; k < top; k++)
        fprintf(stderr, "[FRAMETIME]   hitch t=%.3f s  %.1f ms  (frame %u)\n", at[idx[k]], iv[idx[k]],
                first + (uint32_t)idx[k] + 1u);
    fflush(stderr);
    return 0;
}

static void ft_start(const char*)
{
    const char* e = getenv("BLACKLIST_FRAMETIME");
    if (!e || sscanf(e, "%d,%d", &s_from, &s_to) != 2 || s_to <= s_from || s_from < 0) return;
    fprintf(stderr, "[FRAMETIME] sampling %d-%d s\n", s_from, s_to);
    CreateThread(NULL, 0, ft_thread, NULL, 0, NULL);
}

namespace {
struct Register {
    Register()
    {
        static const PortExtensionCallbacks cb = { nullptr, ft_start, nullptr, nullptr };
        port_extension_register(&cb);
    }
} s_register;
}
