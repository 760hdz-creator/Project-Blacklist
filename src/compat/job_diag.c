/*
 * BLACKLIST_DIAG_JOBSIZE=<bytes>: for the first 3 jobchain jobs whose binary has
 * that size, print the LS layout spurs_job.c built, the whole guest descriptor and
 * its input DMA list (called from a patched copy of spurs_job.c, CMakeLists.txt).
 * Used for JobExtrudeAndCull (14656 B), which fails an Edge alignment assert.
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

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
