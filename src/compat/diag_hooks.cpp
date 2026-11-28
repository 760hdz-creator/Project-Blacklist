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

extern "C" void ppu_register_function(uint64_t addr, void (*fn)(ppu_context*));

static void hex(const char* tag, uint32_t ea, uint32_t n)
{
    fprintf(stderr, "  %s @0x%08X:", tag, ea);
    for (uint32_t i = 0; i < n; i++) fprintf(stderr, " %02X", vm_base[ea + i]);
    fprintf(stderr, "\n");
}

static void zlib_uncompress_wrap(ppu_context* c)
{
    static int n = 0;
    const int show = n++ < 24;
    const uint32_t src = (uint32_t)c->gpr[4], slen = (uint32_t)c->gpr[5];
    const uint32_t dst = (uint32_t)c->gpr[6], dlen = (uint32_t)c->gpr[7];
    if (show) {
        fprintf(stderr, "[diag-zlib] #%d this=0x%08X src=0x%08X slen=0x%X dst=0x%08X dlen=0x%X alt=%u\n",
                n, (uint32_t)c->gpr[3], src, slen, dst, dlen, vm_base[0x01FF75A8]);
        hex("src", src, 16);
    }
    func_001906FC(c);
    if (show) {
        fprintf(stderr, "[diag-zlib] #%d -> r3=0x%X\n", n, (uint32_t)c->gpr[3]);
        hex("dst", dst, 32);
        fflush(stderr);
    }
}

static void diag_start(const char*)
{
    if (getenv("BLACKLIST_DIAG_ZLIB")) ppu_register_function(0x001906FC, zlib_uncompress_wrap);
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
