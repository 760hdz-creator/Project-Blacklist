/* Project Blacklist diag: BLACKLIST_DIAG_FIFOPUT=1 counts NV4097 draw methods in SPU PUTs;
 * BLACKLIST_DIAG_GETLOG=<image>[:<min_lsa>] logs one image's GETs (see bl_gl_init below).
 *
 * Question it answers (STATE.md "[session D] MISSING NEAR GEOMETRY"): the Edge geometry jobs
 * write their draw commands into reserved FIFO holes with MFC PUT/PUTL. Do they PUT any draws?
 * Zero draws from the Edge image = the job culls everything (bad view/frustum inputs). Draws
 * PUT but missing from RSX_DRAW_CSV = the hole/JUMP stitching drops them.
 *
 * #included at file scope of the patched spu_channels.c (before spu_mfc_release); the call
 * bl_fifoput_note(ctx, v) runs before every MFC_Cmd reaches the DMA engine. The LS source bytes
 * do not change by executing the command, so scanning before execution is exact.
 *
 * BLACKLIST_DIAG_FIFOPUT=1                      on, window = the GCM IO window EA 0x11000000 +
 *                                               0xB700000 (_cellGcmInitBody ioAddr/ioSize)
 * BLACKLIST_DIAG_FIFOPUT=<ea>:<size>[,<ea>:<size>...]   other windows (hex)
 * Once per second: per SPU image id, PUTs and bytes into the windows and draw methods found
 * there (0x1808 BEGIN_END with a non-zero argument, 0x1810 DRAW_ARRAYS, 0x1814 DRAW_INDEX_ARRAY,
 * 0x1818 INLINE_ARRAY), plus the busiest 1 MB pages OUTSIDE the windows that contain draw-like
 * words (in case the command buffer lives elsewhere).
 */
#include <string.h>
#include <time.h>

#define BL_FP_IMAGES 24
#define BL_FP_PAGES  32
static int bl_fp_on = -1;
static uint32_t bl_fp_win_lo[8], bl_fp_win_hi[8];
static int bl_fp_nwin;
static struct { volatile int id; volatile long long puts, bytes, draws, be, da, di, ia; } bl_fp_img[BL_FP_IMAGES];
static struct { volatile uint32_t page; volatile long long draws; } bl_fp_page[BL_FP_PAGES];
static volatile long long bl_fp_last_ms;

static long long bl_fp_now_ms(void)
{
    struct timespec ts;
    timespec_get(&ts, TIME_UTC);
    return (long long)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static int bl_fp_slot(int id)
{
    for (int i = 0; i < BL_FP_IMAGES; i++) {
        int cur = bl_fp_img[i].id;
        if (cur == id + 1) return i;
        if (cur == 0 && __sync_bool_compare_and_swap(&bl_fp_img[i].id, 0, id + 1)) return i;
        if (bl_fp_img[i].id == id + 1) return i;
    }
    return BL_FP_IMAGES - 1;
}

static void bl_fp_init(void)
{
    const char* e = getenv("BLACKLIST_DIAG_FIFOPUT");
    bl_fp_on = 0;
    if (!e || !*e || !strcmp(e, "0")) return;
    if (strchr(e, ':')) {
        const char* p = e;
        while (*p && bl_fp_nwin < 8) {
            char* q;
            unsigned long lo = strtoul(p, &q, 16), sz;
            if (*q != ':') break;
            sz = strtoul(q + 1, &q, 16);
            bl_fp_win_lo[bl_fp_nwin] = (uint32_t)lo;
            bl_fp_win_hi[bl_fp_nwin] = (uint32_t)(lo + sz);
            bl_fp_nwin++;
            p = (*q == ',') ? q + 1 : q;
            if (!*q) break;
        }
    }
    /* default: the game's GCM IO window (_cellGcmInitBody ioAddr=0x11000000 ioSize=0xB700000);
     * 0x10000000 + 1 MB is only the report area (MapEaIoAddress), fd_run1 used it by mistake */
    if (!bl_fp_nwin) { bl_fp_win_lo[0] = 0x11000000u; bl_fp_win_hi[0] = 0x1C700000u; bl_fp_nwin = 1; }
    for (int i = 0; i < bl_fp_nwin; i++)
        fprintf(stderr, "[fifoput] window %d: EA 0x%08X..0x%08X\n", i, bl_fp_win_lo[i], bl_fp_win_hi[i]);
    bl_fp_last_ms = bl_fp_now_ms();
    bl_fp_on = 1;
}

static int bl_fp_in_win(uint32_t ea)
{
    for (int i = 0; i < bl_fp_nwin; i++)
        if (ea >= bl_fp_win_lo[i] && ea < bl_fp_win_hi[i]) return 1;
    return 0;
}

static uint32_t bl_fp_be32(const uint8_t* p)
{
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | p[3];
}

/* Count NV4097 draw methods in n bytes of big-endian LS data, walking it as a command stream:
 * a header (count << 18 | subchannel << 13 | method, bit 30 = non-increment) is followed by
 * `count` argument words, which are skipped so an argument equal to 0x1808 is not taken for a
 * method. JUMP (0x20000000 old form, low bits 01 new form), CALL (low bits 10) and RETURN
 * (0x00020000) are one word. A word that is none of these resyncs one word on. */
static void bl_fp_scan(const uint8_t* p, uint32_t n, long long c[4])
{
    uint32_t o = 0;
    while (o + 4 <= n) {
        const uint32_t w = bl_fp_be32(p + o);
        if ((w & 0xE0000003u) == 0x20000000u || (w & 3u) == 1u || (w & 3u) == 2u || w == 0x00020000u) {
            o += 4;                                         /* JUMP / CALL / RETURN */
            continue;
        }
        if ((w & 0xA0030003u) != 0) { o += 4; continue; }   /* not a method header: resync */
        const uint32_t count = (w >> 18) & 0x7FFu, method = w & 0x1FFCu;
        if (!count) { o += 4; continue; }                   /* NOP-like / padding */
        const uint32_t args = o + 4;
        if (method == 0x1808u) {
            /* BEGIN_END(primitive 1..10) starts a draw; BEGIN_END(0) ends it */
            if (args + 4 <= n) { const uint32_t a = bl_fp_be32(p + args); if (a && a <= 10u) c[0]++; }
        } else if (method == 0x1810u) c[1]++;
        else if (method == 0x1814u) c[2]++;
        else if (method == 0x1818u) c[3]++;
        o = args + count * 4u;
    }
}

static void bl_fp_report(long long elapsed_ms)
{
    fprintf(stderr, "[fifoput] %.1f s:\n", elapsed_ms / 1000.0);
    for (int i = 0; i < BL_FP_IMAGES; i++) {
        if (!bl_fp_img[i].id || !bl_fp_img[i].puts) continue;
        fprintf(stderr, "[fifoput]   img %d: %lld PUTs, %lld bytes into FIFO, draws %lld "
                        "(begin_end %lld, draw_arrays %lld, draw_index %lld, inline %lld)\n",
                bl_fp_img[i].id - 1, bl_fp_img[i].puts, bl_fp_img[i].bytes,
                bl_fp_img[i].be + bl_fp_img[i].da + bl_fp_img[i].di + bl_fp_img[i].ia,
                bl_fp_img[i].be, bl_fp_img[i].da, bl_fp_img[i].di, bl_fp_img[i].ia);
        bl_fp_img[i].puts = bl_fp_img[i].bytes = 0;
        bl_fp_img[i].be = bl_fp_img[i].da = bl_fp_img[i].di = bl_fp_img[i].ia = 0;
    }
    for (int i = 0; i < BL_FP_PAGES; i++) {
        if (!bl_fp_page[i].draws) continue;
        fprintf(stderr, "[fifoput]   outside windows: page 0x%08X has %lld draw-like words\n",
                bl_fp_page[i].page << 20, bl_fp_page[i].draws);
        bl_fp_page[i].draws = 0;
    }
}

extern __declspec(thread) int bl_job_drew;   /* src/compat/job_diag.c */

static void bl_fp_put(spu_context* ctx, uint32_t ea, uint32_t lsa, uint32_t size)
{
    if (!size || size > 0x4000u) return;
    long long c[4] = {0, 0, 0, 0};
    const uint32_t base = lsa & SPU_LS_MASK;
    if (base + size > SPU_LS_SIZE) return;
    bl_fp_scan(ctx->ls + base, size, c);
    if (bl_fp_in_win(ea)) {
        const int s = bl_fp_slot(ctx->image_id);
        if (c[0] + c[1] + c[2] + c[3]) bl_job_drew = 1;   /* BLACKLIST_DIAG_EDGECULL (job_diag.c) */
        __sync_fetch_and_add(&bl_fp_img[s].puts, 1);
        __sync_fetch_and_add(&bl_fp_img[s].bytes, (long long)size);
        __sync_fetch_and_add(&bl_fp_img[s].be, c[0]);
        __sync_fetch_and_add(&bl_fp_img[s].da, c[1]);
        __sync_fetch_and_add(&bl_fp_img[s].di, c[2]);
        __sync_fetch_and_add(&bl_fp_img[s].ia, c[3]);
    } else if (c[0] + c[1] + c[2] + c[3]) {
        const uint32_t pg = ea >> 20;
        for (int i = 0; i < BL_FP_PAGES; i++) {
            if (bl_fp_page[i].page == pg && bl_fp_page[i].draws) {
                __sync_fetch_and_add(&bl_fp_page[i].draws, c[0] + c[1] + c[2] + c[3]); break; }
            if (!bl_fp_page[i].draws) {
                bl_fp_page[i].page = pg;
                __sync_fetch_and_add(&bl_fp_page[i].draws, c[0] + c[1] + c[2] + c[3]); break; }
        }
    }
}

/* BLACKLIST_DIAG_GETLOG=<image_id>[:<min_lsa hex>] (session A's overlay work): print every GET
 * (GET/GETB/GETF, GETL/GETLB/GETLF list elements walked) of that SPU image into LS >= min_lsa
 * (default 0x8000), deduplicated by (ea, lsa, size):
 *   [getlog] img=<id> ea=0x.. lsa=0x.. size=0x.. fnv=<fnv1a64 of the guest bytes at ea>
 * Caps: 256 lines for lsa < 0x20000 (code), a separate 64 for lsa >= 0x20000 (data), so data
 * GETs cannot crowd out the code loads.
 * BLACKLIST_DIAG_GETDUMP=<dir>: also write the guest bytes of logged GETs with size >= 0x300 and
 * lsa < 0x20000 to <dir>/getdump_<img>_<ea>_<lsa>_<size>.bin, once per content (fnv). The dump is
 * game data: keep <dir> under out/ (ignored). */
extern uint8_t* vm_base;
static int bl_gl_on = -1, bl_gl_img;
static uint32_t bl_gl_min = 0x8000u;
static volatile int bl_gl_lines_code, bl_gl_lines_data;
static volatile uint64_t bl_gl_seen[4096];
static const char* bl_gl_dump_dir;
static volatile uint64_t bl_gl_dumped[256];

static void bl_gl_init(void)
{
    const char* e = getenv("BLACKLIST_DIAG_GETLOG");
    bl_gl_on = 0;
    if (!e || !*e || !strcmp(e, "0")) return;
    char* q;
    bl_gl_img = (int)strtol(e, &q, 10);
    if (*q == ':') bl_gl_min = (uint32_t)strtoul(q + 1, NULL, 16);
    bl_gl_dump_dir = getenv("BLACKLIST_DIAG_GETDUMP");
    if (bl_gl_dump_dir && !*bl_gl_dump_dir) bl_gl_dump_dir = NULL;
    fprintf(stderr, "[getlog] image %d, LS >= 0x%X, first 256 code (lsa < 0x20000) + 64 data GETs%s%s\n",
            bl_gl_img, bl_gl_min, bl_gl_dump_dir ? ", dumping code GETs >= 0x300 to " : "",
            bl_gl_dump_dir ? bl_gl_dump_dir : "");
    bl_gl_on = 1;
}

static void bl_gl_dump(int img, uint32_t ea, uint32_t lsa, uint32_t size, uint64_t f)
{
    for (int i = 0; i < 256; i++) {
        const uint64_t cur = bl_gl_dumped[i];
        if (cur == f) return;
        if (cur == 0) {
            if (!__sync_bool_compare_and_swap(&bl_gl_dumped[i], 0, f)) { i--; continue; }
            char path[512];
            snprintf(path, sizeof path, "%s/getdump_%d_%08X_%05X_%X.bin", bl_gl_dump_dir, img, ea, lsa, size);
            FILE* fp = fopen(path, "wb");
            if (fp) { fwrite(vm_base + ea, 1, size, fp); fclose(fp); }
            fprintf(stderr, "[getlog] %s %s\n", fp ? "dumped" : "cannot write", path);
            return;
        }
    }
}

static void bl_gl_get(spu_context* ctx, uint32_t ea, uint32_t lsa, uint32_t size)
{
    lsa &= SPU_LS_MASK;
    const int code = lsa < 0x20000u;
    if (!size || lsa < bl_gl_min) return;
    if (code ? bl_gl_lines_code >= 256 : bl_gl_lines_data >= 64) return;
    uint64_t key = 1469598103934665603ull;
    const uint32_t k3[3] = { ea, lsa, size };
    for (int i = 0; i < 12; i++) { key ^= ((const uint8_t*)k3)[i]; key *= 1099511628211ull; }
    if (!key) key = 1;
    for (uint32_t i = 0, h = (uint32_t)key & 4095u; i < 4096u; i++, h = (h + 1u) & 4095u) {
        const uint64_t cur = bl_gl_seen[h];
        if (cur == key) return;                                  /* already printed */
        if (cur == 0) {
            if (!__sync_bool_compare_and_swap(&bl_gl_seen[h], 0, key)) { i--; continue; }
            uint64_t f = 1469598103934665603ull;
            const uint8_t* m = vm_base + ea;
            for (uint32_t b = 0; b < size; b++) { f ^= m[b]; f *= 1099511628211ull; }
            if (__sync_add_and_fetch(code ? &bl_gl_lines_code : &bl_gl_lines_data, 1) <= (code ? 256 : 64))
                fprintf(stderr, "[getlog] img=%d ea=0x%08X lsa=0x%05X size=0x%X fnv=%016llX\n",
                        ctx->image_id, ea, lsa, size, (unsigned long long)f);
            if (bl_gl_dump_dir && code && size >= 0x300u)
                bl_gl_dump(ctx->image_id, ea, lsa, size, f ? f : 1);
            return;
        }
    }
}

static void bl_getlog_note(spu_context* ctx, uint32_t op)
{
    if (ctx->image_id != bl_gl_img) return;
    if (op == MFC_GET_CMD || op == MFC_GETB_CMD || op == MFC_GETF_CMD) {
        bl_gl_get(ctx, ctx->mfc_eal, ctx->mfc_lsa, ctx->mfc_size);
    } else if (op == MFC_GETL_CMD || op == MFC_GETLB_CMD || op == MFC_GETLF_CMD) {
        uint32_t lsa = ctx->mfc_lsa, list = ctx->mfc_eal & SPU_LS_MASK;
        for (uint32_t i = 0; i < ctx->mfc_size / 8u && i < 2048u; i++) {
            const uint8_t* e = ctx->ls + ((list + i * 8u) & SPU_LS_MASK);
            const uint32_t sz = (((uint32_t)e[2] << 8) | e[3]) & 0x7FFFu;
            const uint32_t eal = ((uint32_t)e[4] << 24) | ((uint32_t)e[5] << 16) | ((uint32_t)e[6] << 8) | e[7];
            bl_gl_get(ctx, eal, lsa, sz);
            lsa += sz;
            if (sz >= 16u) lsa = (lsa + 15u) & ~15u;
        }
    }
}

static void bl_fifoput_note(spu_context* ctx, uint32_t cmd)
{
    if (bl_gl_on < 0) bl_gl_init();
    if (bl_fp_on < 0) bl_fp_init();
    if (bl_gl_on) bl_getlog_note(ctx, cmd & 0xFFu);
    if (!bl_fp_on) return;
    const uint32_t op = cmd & 0xFFu;
    if (op == MFC_PUT_CMD || op == MFC_PUTB_CMD || op == MFC_PUTF_CMD) {
        bl_fp_put(ctx, ctx->mfc_eal, ctx->mfc_lsa, ctx->mfc_size);
    } else if (op == MFC_PUTL_CMD || op == MFC_PUTLB_CMD || op == MFC_PUTLF_CMD) {
        /* list at LS mfc_eal (8-byte elements: u32 stall|size, u32 EAL), data from mfc_lsa */
        uint32_t lsa = ctx->mfc_lsa, list = ctx->mfc_eal & SPU_LS_MASK;
        for (uint32_t i = 0; i < ctx->mfc_size / 8u && i < 2048u; i++) {
            const uint8_t* e = ctx->ls + ((list + i * 8u) & SPU_LS_MASK);
            const uint32_t sz = (((uint32_t)e[2] << 8) | e[3]) & 0x7FFFu;
            const uint32_t eal = ((uint32_t)e[4] << 24) | ((uint32_t)e[5] << 16) | ((uint32_t)e[6] << 8) | e[7];
            bl_fp_put(ctx, eal, lsa, sz);
            lsa += sz;
            if (sz >= 16u) lsa = (lsa + 15u) & ~15u;
        }
    } else {
        return;
    }
    const long long now = bl_fp_now_ms(), last = bl_fp_last_ms;
    if (now - last >= 1000 && __sync_bool_compare_and_swap(&bl_fp_last_ms, last, now))
        bl_fp_report(now - last);
}
