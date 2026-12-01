/*
 * Opt-in diagnostics that wrap guest functions reached through indirect calls.
 *
 * BLACKLIST_DIAG_ZLIB=1: log the EPCK codec's Uncompress (vtable slot 12 of the
 * zlib codec, guest 0x001906FC) -- its arguments, the first source and output
 * bytes, the SPU/PPU branch byte (alt) and the result -- for the first 24 calls.
 * This is how the unwritten Edge zlib output was found (game_patches.cpp).
 * Indirect calls look the target up in the function table, so re-registering
 * the address puts this wrapper in front of the lifted body.
 */
#include "ppu_recomp.h"
#include "port_extension.h"

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#define WIN32_LEAN_AND_MEAN
#include <windows.h>

extern "C" void ppu_register_function(uint64_t addr, void (*fn)(ppu_context*));

static void hex(const char* tag, uint32_t ea, uint32_t n)
{
    fprintf(stderr, "  %s @0x%08X:", tag, ea);
    for (uint32_t i = 0; i < n; i++) fprintf(stderr, " %02X", vm_base[ea + i]);
    fprintf(stderr, "\n");
}

static void zlib_uncompress_wrap(ppu_context* c)
{
    /* BLACKLIST_DIAG_ZLIB_FROM=N (terminal B): skip the first N calls (boot), then
     * log 24, to reach the level streaming (.asstrm) decompresses. Calls past the
     * window only update the per-result tally printed every 512 calls. */
    static int n = 0;
    static const int from = getenv("BLACKLIST_DIAG_ZLIB_FROM") ? atoi(getenv("BLACKLIST_DIAG_ZLIB_FROM")) : 0;
    static long ok = 0, bad = 0;
    const int show = n >= from && n < from + 24;
    n++;
    const uint32_t src = (uint32_t)c->gpr[4], slen = (uint32_t)c->gpr[5];
    const uint32_t dst = (uint32_t)c->gpr[6], dlen = (uint32_t)c->gpr[7];
    if (show) {
        fprintf(stderr, "[diag-zlib] #%d this=0x%08X src=0x%08X slen=0x%X dst=0x%08X dlen=0x%X alt=%u\n",
                n, (uint32_t)c->gpr[3], src, slen, dst, dlen, vm_base[0x01FF75A8]);
        hex("src", src, 16);
    }
    func_001906FC(c);
    if ((uint32_t)c->gpr[3] == 0) ok++; else bad++;
    if ((n & 511) == 0) fprintf(stderr, "[diag-zlib] calls %d r3==0 %ld r3!=0 %ld\n", n, ok, bad);
    if (show) {
        fprintf(stderr, "[diag-zlib] #%d -> r3=0x%X\n", n, (uint32_t)c->gpr[3]);
        hex("dst", dst, 32);
        fflush(stderr);
    }
}

/* BLACKLIST_DIAG_JQ=1: log the LLE libspurs_jq entry points the game imports
 * (args r3-r7 and the result) for the first 16 calls each. The export OPDs sit at
 * fixed offsets in the module (libspurs_jq_module.cpp k_exports); the wrapper
 * calls the lifted body found in the module's function table. */
struct prx_fn_entry { uint64_t addr; void (*func)(void*); const char* name; };
extern "C" const prx_fn_entry libspurs_jq_function_table[];
extern "C" const uint64_t libspurs_jq_function_table_count;

struct JqHook { uint32_t opd_off; const char* name; uint32_t code; void (*orig)(void*); unsigned n; };
static JqHook s_jq[] = {
    { 0xFC2C, "_cellSpursCreateJobQueueWithJobDescriptorPool" },
    { 0xFDD4, "cellSpursJobQueuePort2Create" },
    { 0xFE04, "_cellSpursJobQueuePort2PushJobBody" },
    { 0xFDC4, "_cellSpursJobQueuePort2PushJobListBody" },
    { 0xFDFC, "_cellSpursJobQueuePort2CopyPushJobBody" },
    { 0xFDCC, "cellSpursJobQueuePort2Sync" },
    { 0xFDF4, "_cellSpursJobQueuePort2PushAndReleaseJobBody" },
};

/* BLACKLIST_DIAG_JQ=2 adds per-port statistics, printed every 10 s: pushes, jobs
 * (a job list counts each job), Port2Sync calls with total/max wait, the syncing
 * guest tid, and the top job binaries (header eaBinary low word) per port. A slow
 * Sync then names the port and the binaries it waits for. */
static bool guest_ok(uint32_t ea, uint32_t n);
static int s_jq_mode;
struct JqPort {
    uint32_t port; unsigned pushes, jobs, syncs; double wait_ms, max_ms; uint64_t tids;
    uint32_t bin[12]; unsigned bin_n[12];
};
static JqPort s_jqp[24];
static CRITICAL_SECTION s_jq_cs;
static double s_qpc_ms;
static JqPort* jq_port(uint32_t port)
{
    for (JqPort& p : s_jqp) if (p.port == port) return &p;
    for (JqPort& p : s_jqp) if (!p.port) { p.port = port; return &p; }
    return nullptr;
}
static void jq_bin(JqPort* p, uint32_t hdr)
{
    if (!guest_ok(hdr, 8)) return;
    const uint32_t b = vm_read32(hdr + 4);
    p->jobs++;
    for (int k = 0; k < 12; k++) {
        if (p->bin[k] == b) { p->bin_n[k]++; return; }
        if (!p->bin_n[k]) { p->bin[k] = b; p->bin_n[k] = 1; return; }
    }
}
static void jq_stats_pre(int i, ppu_context* c, LARGE_INTEGER* t0)
{
    QueryPerformanceCounter(t0);
    if (i < 2) return;
    const uint32_t port = (uint32_t)c->gpr[3];
    EnterCriticalSection(&s_jq_cs);
    if (JqPort* p = jq_port(port)) {
        if (i == 5) { p->syncs++; p->tids |= 1ull << (c->thread_id & 63); }
        else {
            p->pushes++;
            const uint32_t a = (uint32_t)c->gpr[4];
            if (i == 3) {   /* job list: numJobs, sizeOfJob, eaJobList (u64) */
                if (guest_ok(a, 16)) {
                    const uint32_t n = vm_read32(a), sz = vm_read32(a + 4), ea = vm_read32(a + 12);
                    for (uint32_t k = 0; k < n && k < 64; k++) jq_bin(p, ea + k * sz);
                }
            } else jq_bin(p, a);
        }
    }
    LeaveCriticalSection(&s_jq_cs);
}
static void jq_stats_post(int i, ppu_context* c, uint32_t port, const LARGE_INTEGER& t0)
{
    if (i != 5) return;
    LARGE_INTEGER t1; QueryPerformanceCounter(&t1);
    const double ms = (double)(t1.QuadPart - t0.QuadPart) * s_qpc_ms;
    EnterCriticalSection(&s_jq_cs);
    if (JqPort* p = jq_port(port)) { p->wait_ms += ms; if (ms > p->max_ms) p->max_ms = ms; }
    LeaveCriticalSection(&s_jq_cs);
    (void)c;
}
static DWORD WINAPI jq_stats_thread(void*)
{
    for (unsigned t = 10;; t += 10) {
        Sleep(10000);
        EnterCriticalSection(&s_jq_cs);
        for (JqPort& p : s_jqp) {
            if (!p.port || (!p.pushes && !p.syncs)) continue;
            fprintf(stderr, "[diag-jq-stat] t=%us port 0x%08X pushes %u jobs %u syncs %u wait %.0f ms max %.2f tids 0x%llX bins",
                    t, p.port, p.pushes, p.jobs, p.syncs, p.wait_ms, p.max_ms, (unsigned long long)p.tids);
            for (int k = 0; k < 12 && p.bin_n[k]; k++) fprintf(stderr, " %08X:%u", p.bin[k], p.bin_n[k]);
            fprintf(stderr, "\n");
            const uint32_t keep = p.port; p = JqPort{}; p.port = keep;
        }
        fflush(stderr);
        LeaveCriticalSection(&s_jq_cs);
    }
}

static void jq_call(int i, ppu_context* c)
{
    JqHook& h = s_jq[i];
    LARGE_INTEGER t0{}; const uint32_t port = (uint32_t)c->gpr[3];
    if (s_jq_mode >= 2) jq_stats_pre(i, c, &t0);
    const bool show = h.n++ < 16;
    if (show)
        fprintf(stderr, "[diag-jq] %s(0x%08X, 0x%08X, 0x%08X, 0x%08X, 0x%08X) tid=%llu\n", h.name,
                (uint32_t)c->gpr[3], (uint32_t)c->gpr[4], (uint32_t)c->gpr[5], (uint32_t)c->gpr[6],
                (uint32_t)c->gpr[7], (unsigned long long)c->thread_id);
    if (show && i == 0) {
        const uint32_t sp = (uint32_t)c->gpr[1];
        auto rd = [](uint32_t a) { const uint8_t* p = vm_base + a;
            return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | p[3]; };
        fprintf(stderr, "[diag-jq]   r8=0x%08X r9=0x%08X r10=0x%08X stack 0x74=0x%08X 0x7C=0x%08X 0x84=0x%08X\n",
                (uint32_t)c->gpr[8], (uint32_t)c->gpr[9], (uint32_t)c->gpr[10], rd(sp + 0x74), rd(sp + 0x7C),
                rd(sp + 0x84));
        hex("arg r7", (uint32_t)c->gpr[7], 64);
    }
    h.orig(c);
    if (s_jq_mode >= 2) jq_stats_post(i, c, port, t0);
    if (show) { fprintf(stderr, "[diag-jq] %s -> 0x%08X\n", h.name, (uint32_t)c->gpr[3]); fflush(stderr); }
}
#define JQW(i) static void jq_w##i(ppu_context* c) { jq_call(i, c); }
JQW(0) JQW(1) JQW(2) JQW(3) JQW(4) JQW(5) JQW(6)
static void (*const s_jqw[])(ppu_context*) = { jq_w0, jq_w1, jq_w2, jq_w3, jq_w4, jq_w5, jq_w6 };

static void diag_jq_install()
{
    s_jq_mode = atoi(getenv("BLACKLIST_DIAG_JQ"));
    if (s_jq_mode >= 2) {
        InitializeCriticalSection(&s_jq_cs);
        LARGE_INTEGER f; QueryPerformanceFrequency(&f); s_qpc_ms = 1000.0 / (double)f.QuadPart;
        CreateThread(nullptr, 0, jq_stats_thread, nullptr, 0, nullptr);
    }
    for (int i = 0; i < 7; i++) {
        JqHook& h = s_jq[i];
        const uint8_t* p = vm_base + 0x48100000u + h.opd_off;
        h.code = ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | p[3];
        for (uint64_t k = 0; k < libspurs_jq_function_table_count; k++)
            if ((uint32_t)libspurs_jq_function_table[k].addr == h.code) h.orig = libspurs_jq_function_table[k].func;
        fprintf(stderr, "[diag-jq] %s code 0x%08X %s\n", h.name, h.code, h.orig ? "wrapped" : "NOT FOUND");
        if (h.orig) ppu_register_function(h.code, s_jqw[i]);
    }
}

/* BLACKLIST_DIAG_STREAM=1 (terminal B, from terminal A's static map, docs/SECTOR_STREAMING.md
 * section 6): once per second a host thread prints the LEAD::Stream budget inputs. Read-only.
 *   stream = [[0x20030BC]+0xC]: +0x98 bytes in use/in flight, +0x9C budget, +0xA4 slack term
 *   gmm = [0x20033EC] (GraphicsMemoryMan): +0x14 free RSX-local bytes as the game counts them
 *   v = [[0x21F1D24]+0x14] - [0x21F1D08] (gmm allocator 0x21F1BFC), drives the threshold
 * The budget rule (00BCAEB0): free = gmm+0x14 - 7 MB + stream+0xA4; threshold 12..30 MB. */
static bool guest_ok(uint32_t ea, uint32_t n)
{
    if (ea < 0x10000u || ea > 0xFFFFFFF0u - n) return false;
    MEMORY_BASIC_INFORMATION mi;
    if (!VirtualQuery(vm_base + ea, &mi, sizeof mi)) return false;
    return mi.State == MEM_COMMIT && !(mi.Protect & (PAGE_NOACCESS | PAGE_GUARD)) &&
           (uint8_t*)mi.BaseAddress + mi.RegionSize >= vm_base + ea + n;
}
static uint32_t rd32(uint32_t ea) { return guest_ok(ea, 4) ? vm_read32(ea) : 0xDEADDEADu; }

static DWORD WINAPI stream_diag_thread(void*)
{
    for (unsigned t = 0;; t++) {
        Sleep(1000);
        const uint32_t eng = rd32(0x020030BC);
        const uint32_t st = eng != 0xDEADDEADu && eng ? rd32(eng + 0xC) : 0;
        const uint32_t gmm = rd32(0x020033EC);
        const uint32_t alc = rd32(0x021F1D24);
        const uint32_t v_hi = alc && alc != 0xDEADDEADu ? rd32(alc + 0x14) : 0, v_lo = rd32(0x021F1D08);
        /* Terminal A: sublevel post-load state machine (ProcessPostAsyncLevelLoading 014D3BD0) state
         * [0x023F56F0] 0..12 (7 = waits for LoadingFiber done [0x02321EDC] != 0), fiber sub-state
         * [0x02321EF0] 0..3, LoadingFiber context [0x02003DB0]. */
        fprintf(stderr, "[diag-postload] t=%u state=%u fiber_done=0x%X fiber_sub=%u fiber_ctx=0x%08X\n", t,
                rd32(0x023F56F0), rd32(0x02321EDC), rd32(0x02321EF0), rd32(0x02003DB0));
        if (!st || st == 0xDEADDEADu) { if (t % 30 == 0) fprintf(stderr, "[diag-stream] t=%u no stream object yet\n", t); continue; }
        fprintf(stderr, "[diag-stream] t=%u used=0x%08X budget=0x%08X a4=0x%08X gmm_free=0x%08X v=0x%08X (hi 0x%08X lo 0x%08X)\n",
                t, rd32(st + 0x98), rd32(st + 0x9C), rd32(st + 0xA4),
                gmm && gmm != 0xDEADDEADu ? rd32(gmm + 0x14) : 0xDEADDEADu, v_hi - v_lo, v_hi, v_lo);
    }
    return 0;
}

/* BLACKLIST_DIAG_PROPS=1 (terminal A, static map in docs/SECTOR_STREAMING.md section 10): wraps
 * vt[D3DRenderer_DepthMaterialProps]::vf29 (01235D08, reached through the vtable) and, once per second,
 * prints the visible-prop list the frame is about to sort and LOD-fade (0128ED7C):
 *   R = r3 (renderer), X = [R+0x54E8] (render context: +0xC settings, +0x2454 camera position, or
 *   [X+0x20C8]+0x150 when byte X+0x24A4 is set), L = [R+0x44] (prop list: +0x34 entries of 0x18 B,
 *   +0x38 count; entry +0 = prop). Prop +0xD0 position, +0x14A / +0x14C fade bytes (0x14A == 0 = not
 *   drawn), +0xFC LOD info. Settings (reflection schema 00BED854, ctor 00BF1210): +0x204
 *   screen_cull_scale (1.0), +0x2AC lod_size_1 (0.18), +0x2B0 lod_size_2 (0.045), +0x2A9 LOD-fade enable.
 * Overrides, written into the settings on every call (one-run tests):
 *   BLACKLIST_CULL_SCALE=<float>  settings+0x204;  BLACKLIST_LOD_SIZE=<float>  +0x2AC and +0x2B0. */
static float rdf(uint32_t ea) { uint32_t u = rd32(ea); float f; memcpy(&f, &u, 4); return f; }
static void wrf(uint32_t ea, float f) { uint32_t u; memcpy(&u, &f, 4); if (guest_ok(ea, 4)) vm_write32(ea, u); }

static void props_census(uint32_t R, unsigned t, const char* ph)
{
    const uint32_t X = rd32(R + 0x54E8);
    if (!X || X == 0xDEADDEADu) { fprintf(stderr, "[diag-props] %s t=%u R=0x%08X no render context\n", ph, t, R); return; }
    const uint32_t S = rd32(X + 0xC);
    const uint32_t view = rd32(X + 0x20C8);
    const bool alt = guest_ok(X + 0x24A4, 1) && vm_base[X + 0x24A4];
    const uint32_t cam = alt ? view + 0x150 : X + 0x2454;
    const float cx = rdf(cam), cy = rdf(cam + 4), cz = rdf(cam + 8);
    fprintf(stderr, "[diag-props] %s t=%u R=0x%08X X=0x%08X S=0x%08X cull=%g lod1=%g lod2=%g fade_en=%u cam%s=(%.0f,%.0f,%.0f)"
                    " view150=(%.0f,%.0f,%.0f) lodskip=%u\n",
            ph, t, R, X, S, rdf(S + 0x204), rdf(S + 0x2AC), rdf(S + 0x2B0), guest_ok(S + 0x2A9, 1) ? vm_base[S + 0x2A9] : 0xFF,
            alt ? "(view)" : "", cx, cy, cz, rdf(view + 0x150), rdf(view + 0x154), rdf(view + 0x158),
            [&] { const uint32_t p = rd32(X + 0x14); return p && p != 0xDEADDEADu && guest_ok(p + 4, 1) ? vm_base[p + 4] : 0xFFu; }());
    /* Occlusion-query table read by 0129020C (Q = R+0x54E8): group [Q+0x70] + 16*[[X+0x14]+0]
     * (+0 first entry, +8 count); entries [Q+0x80] + 0x14*i: +0 prop, +4 type, +8 query, +0xC skip.
     * Query +8 begin / +0xC end report index (-1 = none); MAIN record value at IO 0x0E000000+16*idx+8
     * = EA 0x10000000+16*idx+8 (MapEaIoAddress ea 0x10000000 io 0x0E000000). */
    {
        const uint32_t Q = R + 0x54E8, tx = rd32(X + 0x14);
        const uint32_t gi = tx && tx != 0xDEADDEADu ? rd32(tx) : 0xDEADDEADu;
        const uint32_t grp = gi < 0x10000 ? rd32(Q + 0x70) + gi * 16 : 0;
        const uint32_t first = grp ? rd32(grp) : 0, cnt = grp ? rd32(grp + 8) : 0;
        const uint32_t ents = rd32(Q + 0x80);
        int occl = 0, qh[4] = {}, qocc_near = 0;
        for (uint32_t i = 0; grp && (int)cnt > 0 && cnt < 100000 && i < cnt; i++) {
            const uint32_t p = rd32(ents + (first + i) * 0x14);
            if (!p || !guest_ok(p, 0x400)) continue;
            const float dx = rdf(p + 0xD0) - cx, dy = rdf(p + 0xD4) - cy, dz = rdf(p + 0xD8) - cz;
            const float d = sqrtf(dx * dx + dy * dy + dz * dz);
            const int oc = (vm_base[p + 0x2C] & 2) != 0;
            occl += oc;
            qh[d < 1000 ? 0 : d < 4500 ? 1 : d < 10000 ? 2 : 3]++;
            if (oc && d < 4500) qocc_near++;
        }
        fprintf(stderr, "[diag-props]   queries group=%u first=%u count=%d occluded(bit2)=%d near<4500 occluded=%d"
                        " dist<1000:%d <4500:%d <10000:%d more:%d\n",
                gi, first, (int)cnt, occl, qocc_near, qh[0], qh[1], qh[2], qh[3]);
        for (uint32_t i = 0; grp && (int)cnt > 0 && cnt < 100000 && i < cnt && i < 4; i++) {
            const uint32_t e = ents + (first + i) * 0x14, p = rd32(e), q = rd32(e + 8);
            const uint32_t b = q ? rd32(q + 8) : 0xFFFFFFFFu, en = q ? rd32(q + 0xC) : 0xFFFFFFFFu;
            auto val = [](uint32_t idx) { return idx < 0x10000 ? rd32(0x10000000u + idx * 16 + 8) : 0xFFFFFFFFu; };
            const float dx = rdf(p + 0xD0) - cx, dy = rdf(p + 0xD4) - cy, dz = rdf(p + 0xD8) - cz;
            fprintf(stderr, "[diag-props]   query[%u] prop=0x%08X d=%.0f flags2C=0x%02X type=%u skip=%u q=0x%08X begin=%d(0x%X) end=%d(0x%X) cnt3FC=0x%X\n",
                    i, p, sqrtf(dx * dx + dy * dy + dz * dz), guest_ok(p + 0x2C, 1) ? vm_base[p + 0x2C] : 0xFF,
                    rd32(e + 4), guest_ok(e + 0xC, 1) ? vm_base[e + 0xC] : 0xFF, q, (int)b, val(b), (int)en, val(en),
                    rd32(p + 0x3FC));
        }
    }    /* Visibility candidates walked by 0128D588 (Q = R+0x54E8 = VisibilityPass, [X+0x2344] == Q):
     * [Q+0x64] entries of 8 B {+0 prop, +4 flags byte}, count [Q+0x68]. Per-prop filters there:
     * prop+0xFC (LOD info) != 0, bit 36 of u64 prop+0x38 clear, 013B5178(prop+0x108, view+0x2D0) == -1,
     * byte prop+0x2D & [X+0x233C] != 0 (layer mask), then flag-dependent paths. */
    {
        const uint32_t Q = R + 0x54E8, ca = rd32(Q + 0x64);
        const int cn = (int)rd32(Q + 0x68);
        const uint32_t mask = rd32(X + 0x233C), q2344 = rd32(X + 0x2344);
        if (cn >= 0 && cn <= 0x7D00 && guest_ok(ca, (uint32_t)cn * 8)) {
            int ch[5] = {}; struct C { float d; uint32_t p, fl; } cnr[8]; int cnn = 0;
            for (int i = 0; i < cn; i++) {
                const uint32_t p = rd32(ca + (uint32_t)i * 8);
                if (!p || !guest_ok(p, 0x200)) continue;
                const float dx = rdf(p + 0xD0) - cx, dy = rdf(p + 0xD4) - cy, dz = rdf(p + 0xD8) - cz;
                const float d = sqrtf(dx * dx + dy * dy + dz * dz);
                ch[d < 500 ? 0 : d < 1000 ? 1 : d < 4500 ? 2 : d < 10000 ? 3 : 4]++;
                int k;
                if (cnn < 8) k = cnn++; else if (d < cnr[7].d) k = 7; else continue;
                cnr[k] = { d, p, vm_base[ca + (uint32_t)i * 8 + 4] };
                for (; k > 0 && cnr[k].d < cnr[k - 1].d; k--) { C t2 = cnr[k]; cnr[k] = cnr[k - 1]; cnr[k - 1] = t2; }
            }
            fprintf(stderr, "[diag-props]   cand Q=0x%08X [X+0x2344]=0x%08X n=%d mask233C=0x%X dist<500:%d <1000:%d <4500:%d <10000:%d more:%d\n",
                    Q, q2344, cn, mask, ch[0], ch[1], ch[2], ch[3], ch[4]);
            for (int k = 0; k < cnn; k++) {
                const uint32_t p = cnr[k].p;
                const uint64_t w38 = ((uint64_t)rd32(p + 0x38) << 32) | rd32(p + 0x3C);
                fprintf(stderr, "[diag-props]   cand d=%.0f prop=0x%08X fl=0x%02X fc=0x%08X bit36=%u 2D=0x%02X&mask=%u 2C=0x%02X 14A=%u 108=0x%08X\n",
                        cnr[k].d, p, cnr[k].fl, rd32(p + 0xFC), (unsigned)((w38 >> 36) & 1), vm_base[p + 0x2D],
                        (vm_base[p + 0x2D] & mask) != 0, vm_base[p + 0x2C], vm_base[p + 0x14A], rd32(p + 0x108));
            }
        } else fprintf(stderr, "[diag-props]   cand Q=0x%08X bad n=%d arr=0x%08X\n", Q, cn, ca);
    }    const uint32_t L = rd32(R + 0x44);
    if (!L || L == 0xDEADDEADu) return;
    const uint32_t arr = rd32(L + 0x34);
    int n = (int)rd32(L + 0x38);
    if (n < 0 || n > 100000 || !guest_ok(arr, (uint32_t)n * 0x18)) { fprintf(stderr, "[diag-props]   list L=0x%08X bad n=%d\n", L, n); return; }
    static const float edge[] = { 500, 1000, 2000, 4500, 10000, 1e30f };
    int hist[6] = {}, fade0 = 0, fadefull = 0;
    struct Near { float d; uint32_t p; } nr[6]; int nn = 0;
    for (int i = 0; i < n; i++) {
        const uint32_t p = rd32(arr + (uint32_t)i * 0x18);
        if (!p || !guest_ok(p, 0x150)) continue;
        const float dx = rdf(p + 0xD0) - cx, dy = rdf(p + 0xD4) - cy, dz = rdf(p + 0xD8) - cz;
        const float d = sqrtf(dx * dx + dy * dy + dz * dz);
        int b = 0; while (d >= edge[b]) b++;
        hist[b]++;
        if (vm_base[p + 0x14A] == 0) fade0++; else if (vm_base[p + 0x14A] == 0xFF) fadefull++;
        int k;
        if (nn < 6) k = nn++;
        else if (d < nr[5].d) k = 5;
        else continue;
        nr[k] = { d, p };
        for (; k > 0 && nr[k].d < nr[k - 1].d; k--) { Near tmp = nr[k]; nr[k] = nr[k - 1]; nr[k - 1] = tmp; }
    }
    int subs = (int)rd32(L + 0x198);
    fprintf(stderr, "[diag-props]   list L=0x%08X n=%d sublists=%d dist<500:%d <1000:%d <2000:%d <4500:%d <10000:%d more:%d"
                    " fade14A=0:%d =255:%d\n", L, n, subs, hist[0], hist[1], hist[2], hist[3], hist[4], hist[5], fade0, fadefull);
    for (int k = 0; k < nn; k++) {
        const uint32_t p = nr[k].p;
        fprintf(stderr, "[diag-props]   near d=%.0f prop=0x%08X pos=(%.0f,%.0f,%.0f) fade=%u/%u lodinfo=0x%08X\n", nr[k].d, p,
                rdf(p + 0xD0), rdf(p + 0xD4), rdf(p + 0xD8), vm_base[p + 0x14A], vm_base[p + 0x14C], rd32(p + 0xFC));
    }
}

static void props_vf29_wrap(ppu_context* c)
{
    static const char* cs = getenv("BLACKLIST_CULL_SCALE");
    static const char* ls = getenv("BLACKLIST_LOD_SIZE");
    static const bool census = getenv("BLACKLIST_DIAG_PROPS") != nullptr;
    static DWORD last = 0;
    static unsigned t = 0;
    const uint32_t R = (uint32_t)c->gpr[3];
    if (cs || ls) {
        const uint32_t X = rd32(R + 0x54E8);
        const uint32_t S = X && X != 0xDEADDEADu ? rd32(X + 0xC) : 0;
        if (S && S != 0xDEADDEADu) {
            if (cs) wrf(S + 0x204, (float)atof(cs));
            if (ls) { wrf(S + 0x2AC, (float)atof(ls)); wrf(S + 0x2B0, (float)atof(ls)); }
        }
    }
    const DWORD now = GetTickCount();
    const bool show = census && now - last >= 1000;
    if (show) { last = now; props_census(R, t, "pre"); }
    func_01235D08(c); /* body done; only a tail branch (epilogue) may be left in g_trampoline_fn */
    if (show) { props_census(R, t++, "post"); fflush(stderr); }
}

static void diag_start(const char*)
{
    if (getenv("BLACKLIST_DIAG_PROPS") || getenv("BLACKLIST_CULL_SCALE") || getenv("BLACKLIST_LOD_SIZE"))
        ppu_register_function(0x01235D08, props_vf29_wrap);
    if (getenv("BLACKLIST_DIAG_STREAM")) CreateThread(nullptr, 0, stream_diag_thread, nullptr, 0, nullptr);
    if (getenv("BLACKLIST_DIAG_ZLIB")) ppu_register_function(0x001906FC, zlib_uncompress_wrap);
    if (getenv("BLACKLIST_DIAG_JQ")) diag_jq_install();
}

namespace {
struct Register {
    Register()
    {
        static const PortExtensionCallbacks cb = { nullptr, diag_start, nullptr, nullptr };
        port_extension_register(&cb);
    }
} s_register;
}
