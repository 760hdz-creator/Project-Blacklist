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
