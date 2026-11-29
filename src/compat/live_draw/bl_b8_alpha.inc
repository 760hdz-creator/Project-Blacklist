/* Project Blacklist: #included into decode_texel (rsx_live_draw.c, CMakeLists bl_patch_upstream) in place of
 * upstream's B8 case. B8 is one channel; upstream decodes it as A=255, RGB=value (see the upstream comment
 * above: broadcasting to alpha was reverted for a USM movie title whose planes were still empty).
 *
 * Blacklist's G-buffer shaders (hlsl_04b96f1ca5666c2b.ps.txt) sample a 32x32 B8 dither mask on unit 7 and
 * discard when  h6.w - tex7.w * h6.w < c1.x : with alpha forced to 255 (or the white fallback when the decode
 * fails) tex7.w = 1, the left side is 0, and EVERY pixel of those draws is discarded -- the dithered near
 * geometry (railings, fence, terrain) runs its draws but writes nothing. RPCS3 maps B8 to all four channels.
 * LD_B8_ALPHA=1 broadcasts the value to alpha too (A/B test; becomes the default once fb_run58 confirms). */
    case TEX_FMT_B8: {
        static int bl_b8a = -1;
        if (bl_b8a < 0) { const char* e = getenv("LD_B8_ALPHA"); bl_b8a = (e && e[0] == '1') ? 1 : 0;
                          fprintf(stderr, "[b8] alpha %s (LD_B8_ALPHA)\n", bl_b8a ? "= value" : "= 255"); }
        s[0] = bl_b8a ? p[0] : 255; s[1] = s[2] = s[3] = p[0]; break;
    }
