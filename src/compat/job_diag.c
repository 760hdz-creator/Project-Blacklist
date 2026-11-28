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

void bl_job_post(const spu_context* c, uint32_t size_bin)
{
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

