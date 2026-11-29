/*
 * BLACKLIST_DIAG_JOBSIZE=<bytes>: for the first 3 jobchain jobs whose binary has
 * that size, print the LS layout spurs_job.c built, the whole guest descriptor and
 * its input DMA list (called from a patched copy of spurs_job.c, CMakeLists.txt).
 * Used for JobExtrudeAndCull (14656 B), which fails an Edge alignment assert.
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

extern uint8_t* vm_base;

static uint32_t be32(uint32_t ea)
{
    const uint8_t* p = vm_base + ea;
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | p[3];
}

void bl_job_diag(uint32_t job_ea, uint32_t size_bin, uint32_t dsz, uint32_t io_ls, uint32_t out_ls,
                 uint32_t s_ls, uint32_t stack_top, uint32_t n_dma, uint32_t n_cache)
{
    static long want = -1;
    static int shown = 0;
    if (want < 0) { const char* e = getenv("BLACKLIST_DIAG_JOBSIZE"); want = e ? atol(e) : 0; }
    if (!want || (long)size_bin != want || shown >= 3) return;
    shown++;
    fprintf(stderr, "[job-diag] job 0x%08X bin=%u desc=%u io=0x%05X out=0x%05X scratch=0x%05X "
            "stack_top=0x%05X dma=%u cache=%u\n", job_ea, size_bin, dsz, io_ls, out_ls, s_ls,
            stack_top, n_dma, n_cache);
    for (uint32_t o = 0; o < dsz; o += 32) {
        fprintf(stderr, "[job-diag]   +%03X:", o);
        for (uint32_t k = 0; k < 32; k += 4) fprintf(stderr, " %08X", be32(job_ea + o + k));
        fprintf(stderr, "\n");
    }
    /* Input DMA list (8 B entries at +0x30): dump each element's guest bytes. */
    for (uint32_t i = 0; i < n_dma && i < 8; i++) {
        uint32_t sz = be32(job_ea + 0x30 + i * 8) & 0x7FFF, ea = be32(job_ea + 0x34 + i * 8);
        fprintf(stderr, "[job-diag]  in%u ea=0x%08X size=0x%X\n", i, ea, sz);
        for (uint32_t o = 0; o < sz && o < 0x400; o += 32) {
            fprintf(stderr, "[job-diag]   in%u+%03X:", i, o);
            for (uint32_t k = 0; k < 32 && o + k < sz; k += 4) fprintf(stderr, " %08X", be32(ea + o + k));
            fprintf(stderr, "\n");
        }
    }
    fflush(stderr);
}

/*
 * BLACKLIST_DIAG_JOBSTOP=<bytes>: after the first 2 jobs whose binary has that size,
 * print every GPR's preferred word and the LS around the A525 alignment check
 * (r81 = input pointer, r88 = desc+0x54, r29 = their sum; see STATE.md).
 */
#include "spu_context.h"

static uint32_t lsw(const spu_context* c, uint32_t a)
{
    const uint8_t* p = c->ls + (a & 0x3FFFC);
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | p[3];
}

static void ls_dump(const spu_context* c, const char* tag, uint32_t a, uint32_t n)
{
    a &= 0x3FFF0;
    for (uint32_t o = 0; o < n; o += 32) {
        fprintf(stderr, "[job-stop]   %s %05X:", tag, a + o);
        for (uint32_t k = 0; k < 32; k += 4) fprintf(stderr, " %08X", lsw(c, a + o + k));
        fprintf(stderr, "\n");
    }
}

/*
 * BLACKLIST_DIAG_EDGECULL=<seconds> (with BLACKLIST_DIAG_FIFOPUT=1; "1" = 420 s, past the
 * prologue into gameplay): for Edge geometry jobs (binary 70688 B) that end after <seconds>,
 * dump the first 8 that PUT no draw into the FIFO ("culled") and the first 8 that did ("drew"):
 * the descriptor copy the job ran with, then the guest bytes of each input DMA and cache
 * element (EdgeGeomViewportInfo, matrices, ...; up to 0x200 bytes each). bl_job_drew is set by
 * the FIFOPUT scan (src/compat/bl_fifoput_diag.inc) when a draw header goes into the window.
 * Diff the two sets: near-camera meshes culled = wrong viewport/scissor/matrix inputs.
 * Also "[edgecen] d|c view=<in13 ea> t=<translation words> idx=.. vtx=.." for the next 3000
 * Edge jobs, for a distance census (decode with the view-projection from the dumps).
 */
#include <windows.h>

__declspec(thread) int bl_job_drew;

static void edgecull_post(const spu_context* c, uint32_t size_bin)
{
    static long secs = -2;
    static ULONGLONG t0;
    static volatile LONG n_cull, n_drew;
    const int drew = bl_job_drew;
    bl_job_drew = 0;
    if (secs == -2) {
        const char* e = getenv("BLACKLIST_DIAG_EDGECULL");
        secs = (e && *e && strcmp(e, "0")) ? (atol(e) == 1 ? 420 : atol(e)) : -1;
        t0 = GetTickCount64();
        if (secs >= 0) fprintf(stderr, "[edgecull] dumping Edge jobs (70688 B) after %ld s\n", secs);
    }
    if (secs < 0 || size_bin != 70688u) return;
    const uint32_t desc = 0x3FC00;              /* spurs_job.c: descriptor copy at LS_SIZE - 0x400 */
    {   /* camera track, from the start of the run, at most once per second: solve the point where
         * clip x, y and w are 0 (rows 0, 1, 3 of the in13 view-projection) for perspective views
         * (w row not (0,0,0,1)). "[edgecam] <s> view=<ea> cam=<x>,<y>,<z>" in world units (cm). */
        static volatile LONG64 last_ms;
        const ULONGLONG now = GetTickCount64() - t0;
        const LONG64 prev = last_ms;
        const uint32_t e13 = lsw(c, desc + 0x30 + 13 * 8 + 4);
        if (e13 && (LONG64)now - prev >= 1000 && InterlockedCompareExchange64(&last_ms, (LONG64)now, prev) == prev) {
            float m[16];
            for (int i = 0; i < 16; i++) { uint32_t w = be32(e13 + 16 + 4 * i); memcpy(&m[i], &w, 4); }
            if (!(m[12] == 0.0f && m[13] == 0.0f && m[14] == 0.0f)) {
                const double a[3][4] = { { m[0], m[1], m[2], -m[3] }, { m[4], m[5], m[6], -m[7] },
                                         { m[12], m[13], m[14], -m[15] } };
                const double det = a[0][0] * (a[1][1] * a[2][2] - a[1][2] * a[2][1])
                                 - a[0][1] * (a[1][0] * a[2][2] - a[1][2] * a[2][0])
                                 + a[0][2] * (a[1][0] * a[2][1] - a[1][1] * a[2][0]);
                if (det != 0.0) {
                    double x[3];
                    for (int k2 = 0; k2 < 3; k2++) {
                        double b[3][3];
                        for (int r = 0; r < 3; r++)
                            for (int q = 0; q < 3; q++) b[r][q] = q == k2 ? a[r][3] : a[r][q];
                        x[k2] = (b[0][0] * (b[1][1] * b[2][2] - b[1][2] * b[2][1])
                               - b[0][1] * (b[1][0] * b[2][2] - b[1][2] * b[2][0])
                               + b[0][2] * (b[1][0] * b[2][1] - b[1][1] * b[2][0])) / det;
                    }
                    fprintf(stderr, "[edgecam] %.1f view=%08X cam=%.1f,%.1f,%.1f\n", now / 1000.0, e13, x[0], x[1], x[2]);
                }
            }
        }
    }
    if (GetTickCount64() - t0 < (ULONGLONG)secs * 1000ull) return;
    {   /* census: one compact line for each of the next 3000 Edge jobs. Edge input layout seen in
         * fb_run62: in1 = indexes, in7 = vertices, in13 (0x80) = EdgeGeomViewportInfo (scissor,
         * depth range, 4x4 view-projection, viewport scale/offset), in14 (0x30) = 3x4
         * local-to-world (translation in words 3, 7, 11). Floats are printed as hex words. */
        static volatile LONG n_cen;
        if (InterlockedIncrement(&n_cen) <= 3000) {
            const uint32_t e13 = lsw(c, desc + 0x30 + 13 * 8 + 4), e14 = lsw(c, desc + 0x30 + 14 * 8 + 4);
            const uint32_t s14 = lsw(c, desc + 0x30 + 14 * 8) & 0x7FFFu;
            fprintf(stderr, "[edgecen] %c view=%08X t=%08X,%08X,%08X idx=%X vtx=%X\n", drew ? 'd' : 'c', e13,
                    s14 >= 0x30 && e14 ? be32(e14 + 12) : 0, s14 >= 0x30 && e14 ? be32(e14 + 28) : 0,
                    s14 >= 0x30 && e14 ? be32(e14 + 44) : 0,
                    lsw(c, desc + 0x30 + 1 * 8) & 0x7FFFu, lsw(c, desc + 0x30 + 7 * 8) & 0x7FFFu);
        }
    }
    volatile LONG* n = drew ? &n_drew : &n_cull;
    const LONG k = InterlockedIncrement(n);
    if (k > 8) return;
    fprintf(stderr, "[edgecull] %s #%ld guest desc 0x%08X\n", drew ? "drew" : "culled", (long)k,
            lsw(c, 0x3FBC0 + 0x2C));
    for (uint32_t o = 0; o < 0x100; o += 32) {
        fprintf(stderr, "[edgecull]   desc+%03X:", o);
        for (uint32_t q = 0; q < 32; q += 4) fprintf(stderr, " %08X", lsw(c, desc + o + q));
        fprintf(stderr, "\n");
    }
    const uint32_t n_dma = (lsw(c, desc + 0x08) & 0xFFFFu) / 8u;   /* sizeDmaList (be u16 at +0x0A) */
    const uint32_t n_cache = lsw(c, desc + 0x24) / 8u;
    for (uint32_t i = 0; i < n_dma + n_cache && i < 16; i++) {
        const uint32_t e = desc + 0x30 + i * 8u;
        const uint32_t sz = lsw(c, e) & 0x7FFFu, ea = lsw(c, e + 4);
        fprintf(stderr, "[edgecull]   %s%u ea=0x%08X size=0x%X\n", i < n_dma ? "in" : "cache",
                i < n_dma ? i : i - n_dma, ea, sz);
        if (!ea || !sz) continue;
        for (uint32_t o = 0; o < sz && o < 0x200; o += 32) {
            fprintf(stderr, "[edgecull]     +%03X:", o);
            for (uint32_t q = 0; q < 32 && o + q < sz; q += 4) fprintf(stderr, " %08X", be32(ea + o + q));
            fprintf(stderr, "\n");
        }
    }
    fflush(stderr);
}

void bl_job_post(const spu_context* c, uint32_t size_bin)
{
    { extern void bl_job_prof_done(uint32_t); bl_job_prof_done(size_bin); }
    edgecull_post(c, size_bin);
    static long want = -1;
    static int shown = 0;
    if (want < 0) { const char* e = getenv("BLACKLIST_DIAG_JOBSTOP"); want = e ? atol(e) : 0; }
    if (!want || (long)size_bin != want || shown >= 2) return;
    shown++;
    fprintf(stderr, "[job-stop] size=%u pc=0x%05X status=0x%X\n", size_bin, c->pc, (unsigned)c->status);
    for (int r = 0; r < 128; r += 8) {
        fprintf(stderr, "[job-stop]   r%-3d", r);
        for (int k = 0; k < 8; k++) fprintf(stderr, " %08X", c->gpr[r + k]._u32[0]);
        fprintf(stderr, "\n");
    }
    ls_dump(c, "r81", c->gpr[81]._u32[0], 0x40);
    ls_dump(c, "r33", c->gpr[33]._u32[0], 0x40);
    ls_dump(c, "ctx", 0x3FBC0, 0x40);
    ls_dump(c, "io ", 0x03C00, 0x400);
    ls_dump(c, "desc", 0x3FC00, 0x60);   /* the copy the job ran with */
    {   /* the live guest descriptor now: differs from the copy if the PPU reused it */
        uint32_t job = lsw(c, 0x3FBC0 + 0x2C);
        fprintf(stderr, "[job-stop]   guest desc 0x%08X now:", job);
        for (uint32_t k = 0; k < 0x60; k += 4) fprintf(stderr, " %08X", be32(job + k));
        fprintf(stderr, "\n");
    }
    fflush(stderr);
}


/*
 * BLACKLIST_JOBPROF=1: per job-binary size, count and average host time of staging
 * (entry -> spu_run_with_halt), running, and the post-run copy; plus how many host
 * threads ran jobs. Printed every 10 s. Gameplay ran ~410 jobs/s (~2.4 ms each, run41).
 */
#include <windows.h>

static __declspec(thread) LARGE_INTEGER s_pt[3];
static int s_prof = -1;
static LARGE_INTEGER s_pf, s_plast;
static struct { volatile LONG size; volatile LONG64 n, stage, run, post; } s_pr[16];
static volatile LONG s_ptid[64];

void bl_job_prof_mark(int i)
{
    if (s_prof < 0) { s_prof = getenv("BLACKLIST_JOBPROF") != NULL; QueryPerformanceFrequency(&s_pf); }
    if (s_prof) QueryPerformanceCounter(&s_pt[i]);
}

void bl_job_prof_done(uint32_t size_bin)
{
    if (s_prof <= 0) return;
    LARGE_INTEGER t3; QueryPerformanceCounter(&t3);
    int k;
    for (k = 0; k < 16; k++) {
        LONG cur = s_pr[k].size;
        if (cur == (LONG)size_bin) break;
        if (cur == 0 && InterlockedCompareExchange(&s_pr[k].size, (LONG)size_bin, 0) == 0) break;
        if (s_pr[k].size == (LONG)size_bin) break;
    }
    if (k < 16) {
        InterlockedIncrement64(&s_pr[k].n);
        InterlockedAdd64(&s_pr[k].stage, s_pt[1].QuadPart - s_pt[0].QuadPart);
        InterlockedAdd64(&s_pr[k].run,   s_pt[2].QuadPart - s_pt[1].QuadPart);
        InterlockedAdd64(&s_pr[k].post,  t3.QuadPart - s_pt[2].QuadPart);
    }
    LONG me = (LONG)GetCurrentThreadId();
    for (int i = 0; i < 64; i++) {
        if (s_ptid[i] == me) break;
        if (s_ptid[i] == 0 && InterlockedCompareExchange(&s_ptid[i], me, 0) == 0) break;
    }
    LONGLONG last = s_plast.QuadPart;
    if (!last) { InterlockedCompareExchange64(&s_plast.QuadPart, t3.QuadPart, 0); return; }
    if (t3.QuadPart - last < s_pf.QuadPart * 10) return;
    if (InterlockedCompareExchange64(&s_plast.QuadPart, t3.QuadPart, last) != last) return;
    int nt = 0; for (int i = 0; i < 64; i++) if (s_ptid[i]) nt++;
    double us = 1e6 / (double)s_pf.QuadPart, secs = (double)(t3.QuadPart - last) / (double)s_pf.QuadPart;
    fprintf(stderr, "[jobprof] %.1f s, %d job threads so far\n", secs, nt);
    for (k = 0; k < 16 && s_pr[k].size; k++) {
        LONG64 n = InterlockedExchange64(&s_pr[k].n, 0);
        LONG64 a = InterlockedExchange64(&s_pr[k].stage, 0), b = InterlockedExchange64(&s_pr[k].run, 0),
               c = InterlockedExchange64(&s_pr[k].post, 0);
        if (!n) continue;
        fprintf(stderr, "[jobprof]   bin %6ld: %7lld jobs (%6.0f/s)  stage %7.1f us  run %8.1f us  post %6.1f us  busy %5.1f%%\n",
                (long)s_pr[k].size, n, n / secs, a * us / n, b * us / n, c * us / n,
                100.0 * (double)(a + b + c) * us / 1e6 / secs);
    }
    fflush(stderr);
}
