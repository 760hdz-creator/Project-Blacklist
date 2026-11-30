/* Project Blacklist: float colour surfaces in live draw. #included into rsx_live_draw.c just before
 * decode_render_state (CMakeLists bl_patch_upstream).
 *
 * 1. FP32 targets (BLACKLIST_FP32_RT=1). The exposure chain renders into SURFACE_FORMAT 0xC
 *    (F_W32Z32Y32X32): a 256x128 -> 128x64 -> ... -> 2x1 downsample, then a 1x1 ping-pong pair at
 *    0x0CB20000 / 0x0CB30000 (adapted luminance), ~87K draws per run (fb_run54 [rsx-target]). Upstream live
 *    draw knows only 0xB (FP16) and creates every other target as R8G8B8A8_UNORM, so the luminance is clamped
 *    to [0,1] and quantised to 8 bits wherever it is rendered, and the tonemap reads that.
 *    The fragment programs never export 32-bit colour (control bit 0x40 is never set in the 2139-program
 *    corpus, tools/fp_check/fpref.py), so the RSX writes fp16-precision values into these targets anyway:
 *    an R16G16B16A16_FLOAT surface loses nothing and reuses the FP16 paths (RTV/PSO format via rt_fp16,
 *    frame dumps, feedback copies). Sampling is by address: a 0x9B/0xBB read of the target finds the surface.
 *    X32 (0xD) is not used by the game and stays as it was.
 *
 * 2. Alpha reference on float targets (BLACKLIST_ALPHA_REF_FIX=1). rsx_fp_alpha_ref (upstream
 *    rsx_fp_decompiler.c) treats surface formats 14/15/16 as W16/W32/X32, but those are the X8B8G8R8 /
 *    A8B8G8R8 formats; the float formats are 11/12/13 (0xB/0xC/0xD, rsx_dispatch.h). An alpha test on an FP16
 *    target therefore compared against (raw & 0xFF) / 255 instead of the fp16 value in the low half (RPCS3
 *    alpha_ref16), and an A8B8G8R8 target read the raw word as a float. This maps the real format to the code
 *    that function expects: 11 -> 14 (half), 12/13 -> 15 (float), 14/15/16 -> 8 (unorm byte).
 *
 * Both default OFF until terminal C's FP bisect (fpab_*) is settled: they change every frame of the A/B. */

static int bl_fp32_rt_on(void)
{
    static int on = -1;
    if (on < 0) { const char* e = getenv("BLACKLIST_FP32_RT"); on = !(e && e[0] == '0');  /* default ON since 2026-11-30 (fb_run116) */
                  fprintf(stderr, "[float-rt] FP32 targets as FP16 %s (BLACKLIST_FP32_RT)\n", on ? "on" : "off"); }
    return on;
}

static int bl_alpha_ref_fix_on(void)
{
    static int on = -1;
    if (on < 0) { const char* e = getenv("BLACKLIST_ALPHA_REF_FIX"); on = !(e && e[0] == '0');  /* default ON since 2026-11-30 (fb_run116) */
                  fprintf(stderr, "[float-rt] alpha ref format fix %s (BLACKLIST_ALPHA_REF_FIX)\n", on ? "on" : "off"); }
    return on;
}

/* Colour surface format -> live draw keeps it as an FP16 surface. */
static int bl_color_fmt_fp16(u32 color_format)
{
    if (color_format == RSX_SURFACE_FMT_F_W16Z16Y16X16) return 1;
    if (color_format == 0xCu && bl_fp32_rt_on()) {
        static u32 n_log;
        if (n_log++ == 0) fprintf(stderr, "[float-rt] first FP32 target -> R16G16B16A16_FLOAT\n");
        return 1;
    }
    return 0;
}

/* Real surface format -> the format code rsx_fp_alpha_ref decodes correctly. */
static u32 bl_alpha_ref_fmt(u32 color_format)
{
    if (!bl_alpha_ref_fix_on()) return color_format;
    switch (color_format) {
    case 0xBu: return 14u;                   /* W16Z16Y16X16: fp16 in the low half */
    case 0xCu: case 0xDu: return 15u;        /* W32Z32Y32X32 / X32: f32 */
    case 14u: case 15u: case 16u: return 8u; /* X8B8G8R8 / A8B8G8R8: unorm byte */
    default: return color_format;
    }
}
