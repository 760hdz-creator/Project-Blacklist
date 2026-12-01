/*
 * Linear-load ("lin") reader guard (terminal A, docs/SECTOR_STREAMING.md section 14).
 *
 * The intermittent abort "abort() is called from 012d61fc" (fb_run50, fb_run77) is
 * __cxa_pure_virtual: the LoadingFiber's XML read goes 012F3CBC (archive vf5) -> 012F1B24
 * and calls vtable slot 3 of the current lin reader R = [L + 0xF0 + 4*depth] at 012F1CC0,
 * and R's vptr points at an abstract base (a destroyed object).
 *
 * L is the lin stack object (UE3 "directlin"/"lindebug" strings), managed by 012F2E68
 * (r3 = L, r4 = name: push when non-NULL, pop when NULL; r5 = "cache" flag, r6 = reader):
 *   8 slots: +0x2C[d] file, +0x50[d] u64 time, +0x90[d] name (12 bytes), +0xF0[d] reader,
 *   +0x110[d] saved position, +0x130[d] refcount; +0x150 depth,
 *   +0x154 / +0x158 cached file / reader (set on a push with r5 != 0, reused by the next
 *   such push at 012F3188 when both are non-zero), +0x15C in-flight IO count (012F3A18,
 *   lwarx/stwcx inc/dec).
 * The pop with refcount 1 and [file+0x44] == 0 calls R's deleting destructor (vt slot 1,
 * 012F2FC8) and closes/frees the file, and only THEN spins on +0x15C. It never clears the
 * cache at +0x154/+0x158. Three ways to end up calling into a deleted reader:
 *   a) the cached reader was the one just deleted: the next cached push installs the
 *      stale pointer at 012F31AC and the next read hits the pure-virtual slot;
 *   b) IO still in flight (+0x15C != 0) on another thread uses R while it is deleted;
 *   c) the cached push put the same reader into slot d+1 while slot d still holds it, so
 *      popping d+1 deletes the reader slot d reads next ("shared-slot" in the log).
 * The guard (default on, BLACKLIST_LIN_GUARD=0 = off) waits up to 1500 ms for +0x15C == 0
 * before such a pop (the original waits right after the delete/close; the wait is bounded in
 * case the delete or close is what drains the IO) and clears +0x154/+0x158 when they name
 * the deleted reader/file. Shared lower slots are logged only (the fix depends on the cause).
 * A read (012F3CBC or 012F3B0C) through a reader whose slot 3 is __cxa_pure_virtual is
 * logged with every slot (always, max 16). BLACKLIST_LIN_LOG=1 traces every push/pop.
 * All three targets are reached only through vtables (no direct bl), so
 * ppu_register_function puts the wrappers in front of the lifted bodies.
 */
#include "ppu_recomp.h"
#include "port_extension.h"

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#define WIN32_LEAN_AND_MEAN
#include <windows.h>

extern "C" void ppu_register_function(uint64_t addr, void (*fn)(ppu_context*));

static const uint32_t kPureVirtualOpd = 0x01FEF638u; /* __cxa_pure_virtual -> 012D3F48 */

static uint32_t lg_rd(uint32_t ea) { return ea >= 0x10000u ? vm_read32(ea) : 0u; }

static bool lg_on()
{
    static const bool on = !(getenv("BLACKLIST_LIN_GUARD") && getenv("BLACKLIST_LIN_GUARD")[0] == '0');
    return on;
}
static bool lg_log() { static const bool on = getenv("BLACKLIST_LIN_LOG") != nullptr; return on; }

static void lg_dump_slots(uint32_t L, uint32_t d)
{
    for (uint32_t i = 0; i <= d && i < 8; i++) {
        const uint32_t rd = lg_rd(L + 0xF0 + 4u * i);
        fprintf(stderr, "[lin-guard]   slot %u: reader=0x%08X vt=0x%08X file=0x%08X rc=%u\n", i, rd, rd ? lg_rd(rd) : 0u,
                lg_rd(L + 0x2C + 4u * i), lg_rd(L + 0x130 + 4u * i));
    }
}

static void lin_stack_wrap(ppu_context* c)
{
    const uint32_t L = (uint32_t)c->gpr[3];
    const uint32_t name = (uint32_t)c->gpr[4];
    const uint32_t d = lg_rd(L + 0x150);
    const uint32_t e = L + 4u * d;
    const uint32_t rd = lg_rd(e + 0xF0), fl = lg_rd(e + 0x2C), rc = lg_rd(e + 0x130);
    /* same test as 012F2F44..012F2FA8: pop, reader set, refcount drops to 0, plain file */
    const bool destroy = !name && rd && rc == 1 && fl && lg_rd(fl + 0x44) == 0;
    if (lg_log())
        fprintf(stderr, "[lin-guard] %s L=0x%08X d=%u reader=0x%08X file=0x%08X rc=%u cache=%u/0x%08X,0x%08X io=%u tid=%lu\n",
                name ? "push" : "pop ", L, d, rd, fl, rc, (unsigned)c->gpr[5], lg_rd(L + 0x154), lg_rd(L + 0x158),
                lg_rd(L + 0x15C), GetCurrentThreadId());
    if (destroy) {
        static int ns = 0;
        for (uint32_t i = 0; i < d && i < 8; i++)
            if ((lg_rd(L + 0xF0 + 4u * i) == rd || lg_rd(L + 0x2C + 4u * i) == fl) && ns < 16) {
                ns++;
                fprintf(stderr, "[lin-guard] shared-slot: pop of slot %u deletes reader 0x%08X / file 0x%08X still held by slot %u (L=0x%08X tid=%lu)\n",
                        d, rd, fl, i, L, GetCurrentThreadId());
                lg_dump_slots(L, d);
            }
    }
    if (destroy && lg_on() && lg_rd(L + 0x15C)) {
        static int nw = 0;
        const DWORD t0 = GetTickCount();
        while (lg_rd(L + 0x15C) && GetTickCount() - t0 < 1500) SwitchToThread();
        const uint32_t io = lg_rd(L + 0x15C);
        if (nw++ < 16)
            fprintf(stderr, "[lin-guard] pop of reader 0x%08X waited %lu ms for in-flight IO, io now %u%s (tid=%lu)\n", rd,
                    GetTickCount() - t0, io, io ? " (timed out, original order)" : "", GetCurrentThreadId());
    }
    func_012F2E68(c); /* body done; only the _restgpr tail may be left in g_trampoline_fn */
    if (destroy && lg_on() && (lg_rd(L + 0x158) == rd || lg_rd(L + 0x154) == fl)) {
        static int nc = 0;
        if (nc++ < 16)
            fprintf(stderr, "[lin-guard] cleared stale lin cache (reader 0x%08X, file 0x%08X deleted by pop, L=0x%08X)\n",
                    lg_rd(L + 0x158), lg_rd(L + 0x154), L);
        vm_write32(L + 0x154, 0);
        vm_write32(L + 0x158, 0);
    }
}

static void lg_check_read(ppu_context* c, const char* who)
{
    const uint32_t L = lg_rd((uint32_t)c->gpr[3] + 0xC);
    if (!L) return;
    const uint32_t d = lg_rd(L + 0x150);
    const uint32_t rd = lg_rd(L + 0xF0 + 4u * d);
    const uint32_t vt = lg_rd(rd);
    if (rd && lg_rd(vt + 0xC) == kPureVirtualOpd) {
        static int n = 0;
        if (n++ < 16) {
            fprintf(stderr, "[lin-guard] READ THROUGH DELETED READER (%s) 0x%08X (vt 0x%08X) L=0x%08X d=%u cache=0x%08X,0x%08X io=%u tid=%lu\n",
                    who, rd, vt, L, d, lg_rd(L + 0x154), lg_rd(L + 0x158), lg_rd(L + 0x15C), GetCurrentThreadId());
            lg_dump_slots(L, d);
            fflush(stderr);
        }
    }
}

static void lin_read_wrap(ppu_context* c) { lg_check_read(c, "012F3CBC"); func_012F3CBC(c); }
static void lin_read2_wrap(ppu_context* c) { lg_check_read(c, "012F3B0C"); func_012F3B0C(c); }

static void lin_guard_start(const char*)
{
    /* BLACKLIST_LIN_GUARD=0 also leaves the functions unwrapped, so on/off can be A/B'd. */
    if (!lg_on()) { fprintf(stderr, "[lin-guard] off (BLACKLIST_LIN_GUARD=0): not installed\n"); return; }
    ppu_register_function(0x012F2E68, lin_stack_wrap);
    ppu_register_function(0x012F3CBC, lin_read_wrap);
    ppu_register_function(0x012F3B0C, lin_read2_wrap);
    fprintf(stderr, "[lin-guard] on: 012F2E68 / 012F3CBC / 012F3B0C wrapped\n");
}

namespace {
struct Register {
    Register()
    {
        static const PortExtensionCallbacks cb = { nullptr, lin_guard_start, nullptr, nullptr };
        port_extension_register(&cb);
    }
} s_register;
}
