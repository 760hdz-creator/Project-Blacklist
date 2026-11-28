/*
 * BLACKLIST_PM_LSDUMP=<dir>: snapshot the policy-module contexts that call
 * selectWorkload. Each context is registered on its first poll (called from the
 * patched intercept in spu_channels.c, see CMakeLists.txt); a background thread
 * then writes, every 30 s, each context's local store (256 KB) followed by its
 * 128 registers (16 B each) to <dir>/pm_<spu>_<k>.bin and logs its pc. Used to
 * read the JobQueue module's state on the lane that fetched a job and then
 * stopped polling.
 */
#include "spu_context.h"

#include <stdio.h>
#include <stdlib.h>
#include <windows.h>

#define BL_MAX_CTX 16
static const spu_context* volatile s_ctx[BL_MAX_CTX];
static const char* s_dir;

static uint32_t be32(const uint8_t* p)
{
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | p[3];
}

static DWORD WINAPI dump_thread(LPVOID unused)
{
    (void)unused;
    for (unsigned k = 1;; k++) {
        Sleep(30000);
        for (int i = 0; i < BL_MAX_CTX; i++) {
            const spu_context* c = s_ctx[i];
            if (!c) continue;
            const uint32_t spu = be32(c->ls + 0x1C8);
            char path[512];
            snprintf(path, sizeof path, "%s/pm_%d_spu%u_%u.bin", s_dir, i, spu, k);
            FILE* f = fopen(path, "wb");
            if (!f) continue;
            fwrite(c->ls, 1, 0x40000, f);
            fwrite((const void*)c->gpr, 1, sizeof c->gpr, f);
            fclose(f);
            fprintf(stderr, "[pm-lsdump] %s pc=0x%05X lr=0x%05X status=0x%X\n", path,
                    (uint32_t)c->pc & 0x3FFFF, c->gpr[0]._u32[0] & 0x3FFFF, c->status);
        }
    }
    return 0;
}

void bl_pm_lsdump(const spu_context* ctx, unsigned polls)
{
    static int on = -1;
    if (on < 0) { s_dir = getenv("BLACKLIST_PM_LSDUMP"); on = s_dir ? 1 : 0; }
    if (!on || polls != 1) return;
    for (int i = 0; i < BL_MAX_CTX; i++) {
        if (s_ctx[i] == ctx) return;
        if (!s_ctx[i] && InterlockedCompareExchangePointer((PVOID volatile*)&s_ctx[i], (PVOID)ctx, NULL) == NULL) {
            if (i == 0) CreateThread(NULL, 0, dump_thread, NULL, 0, NULL);
            return;
        }
    }
}
