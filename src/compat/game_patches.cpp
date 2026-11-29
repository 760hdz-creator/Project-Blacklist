/*
 * Data patches applied to the loaded guest image before the entry point runs.
 *
 * EPCK (.umd) zlib on the PPU, not the SPU.
 *   The .umd codec's Uncompress (guest 0x001906FC) has two branches, picked by a
 *   static .data byte at 0x01FF75A8 that ships as 1 and that nothing writes:
 *     1 -> push an Edge zlib job through cellSpursJq and wait for it;
 *     0 -> inflate on the PPU with the game's own zlib (func_00E03D4C).
 *   The Edge zlib job image is one of the SPU programs not lifted yet
 *   (STATE.md: JOBCRT 0003), so the job "completes" without writing a byte and
 *   Uncompress still returns the full size. The first casualty is the block
 *   table of dynamicflash.umd: it decodes as size 0x2E / flag 0xE2 from stale
 *   heap bytes, flag bit 1 sends the reader to a second codec slot that is never
 *   created (archive +0x4C), and HAL_Thread calls through a NULL vtable from
 *   func_00192A08 on every read after that.
 *   Clearing the byte makes every EPCK read take the PPU branch: game code, no
 *   HLE. BLACKLIST_ZLIB_SPU=1 keeps the shipped value, for when job 0003 runs.
 */
#include "ppu_recomp.h"
#include "port_extension.h"

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

static void patches_start(const char*)
{
    const uint32_t kZlibSpuFlag = 0x01FF75A8;
    if (!getenv("BLACKLIST_ZLIB_SPU")) {
        if (vm_base[kZlibSpuFlag] != 1)
            fprintf(stderr, "[patch] zlib SPU flag at 0x%08X is %u, expected 1 -- left alone\n",
                    kZlibSpuFlag, vm_base[kZlibSpuFlag]);
        else
            vm_base[kZlibSpuFlag] = 0;
    }

    /* BLACKLIST_STREAM_BUDGET=1 (terminal B, EXPERIMENT, constants from terminal A's static map in
     * docs/SECTOR_STREAMING.md section 6): LEAD::Stream's budget rule (00BCAEB0) shrinks the
     * stream budget to the bytes in use when the game's free RSX-local count is under
     * 12 MB + 18 MB * pressure, and then the evictor drops a chunk for every new one (fb_run66:
     * the .asstrm re-read ~110x). Zeroing both floats makes the surplus branch always run, so the
     * budget becomes min(used + free - 7 MB + slack, cap). BLACKLIST_STREAM_CAP=<hex bytes> also
     * raises the 40 MB cap at 0x01ABE270. Proves or disproves that the budget hides the near world. */
    if (getenv("BLACKLIST_STREAM_BUDGET")) {
        struct { uint32_t ea, expect; const char* what; } k[] = {
            { 0x00BCAEA8, 0x4B900000u, "18 MB pressure term" },
            { 0x00BCAEAC, 0x4B400000u, "12 MB base" },
        };
        for (auto& c : k) {
            if (vm_read32(c.ea) != c.expect)
                fprintf(stderr, "[patch] stream %s at 0x%08X is 0x%08X, expected 0x%08X -- left alone\n",
                        c.what, c.ea, vm_read32(c.ea), c.expect);
            else { vm_write32(c.ea, 0); fprintf(stderr, "[patch] stream %s at 0x%08X -> 0.0\n", c.what, c.ea); }
        }
        if (const char* e = getenv("BLACKLIST_STREAM_CAP")) {
            const uint32_t cap = (uint32_t)strtoul(e, nullptr, 16);
            if (vm_read32(0x01ABE270) == 0x02800000u && cap) {
                vm_write32(0x01ABE270, cap);
                fprintf(stderr, "[patch] stream cap 0x01ABE270 -> 0x%08X\n", cap);
            }
        }
    }
}

namespace {
struct Register {
    Register()
    {
        static const PortExtensionCallbacks cb = { nullptr, patches_start, nullptr, nullptr };
        port_extension_register(&cb);
    }
} s_register;
}
