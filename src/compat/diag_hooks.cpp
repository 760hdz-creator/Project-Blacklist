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
};

static void jq_call(int i, ppu_context* c)
{
    JqHook& h = s_jq[i];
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
    if (show) { fprintf(stderr, "[diag-jq] %s -> 0x%08X\n", h.name, (uint32_t)c->gpr[3]); fflush(stderr); }
}
#define JQW(i) static void jq_w##i(ppu_context* c) { jq_call(i, c); }
JQW(0) JQW(1) JQW(2) JQW(3) JQW(4) JQW(5)
static void (*const s_jqw[])(ppu_context*) = { jq_w0, jq_w1, jq_w2, jq_w3, jq_w4, jq_w5 };

static void diag_jq_install()
{
    for (int i = 0; i < 6; i++) {
        JqHook& h = s_jq[i];
        const uint8_t* p = vm_base + 0x48100000u + h.opd_off;
        h.code = ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | p[3];
        for (uint64_t k = 0; k < libspurs_jq_function_table_count; k++)
            if ((uint32_t)libspurs_jq_function_table[k].addr == h.code) h.orig = libspurs_jq_function_table[k].func;
        fprintf(stderr, "[diag-jq] %s code 0x%08X %s\n", h.name, h.code, h.orig ? "wrapped" : "NOT FOUND");
        if (h.orig) ppu_register_function(h.code, s_jqw[i]);
    }
}

static void diag_start(const char*)
{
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
