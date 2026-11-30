/* Project Blacklist: #included into decode_guest_texture's 2D DXT path (CMakeLists bl_patch_upstream), right
 * before `return create_texture_mipped(dxgi, levels, n)`.
 *
 * The game's streamed terrain textures (0x0991xxxx-0x0AA1xxxx in gameplay, ~25 of 83 bound textures >= 512) hold
 * a valid base level and ALL-ZERO lower mip levels in guest memory (fb_run107/109 bound_*.dds.span), while their
 * sampler asks for the full chain (control0 max_lod 12, trilinear). Every minified draw then samples zeros: the
 * gameplay walls go black (fb_run103/108 traces: G-buffer plane D floor -> ambient 3e-8). Why the guest never
 * fills those levels is still open (not BLACKLIST_STREAM_BUDGET: fb_run109 without it is the same).
 *
 * Fix: cut the uploaded chain at the first level that is all zero while the base is not, so the sampler clamps
 * to the last real level. The cache's refresh hash covers the whole span (texture_source_span), so if the guest
 * fills the mips later the texture is re-decoded with its full chain. BLACKLIST_MIP_CLAMP=0 = off.
 * "[mip-clamp]" logs the first 16 clamps. */
{
    static int bl_mc_on = -1;
    if (bl_mc_on < 0) { const char* e = getenv("BLACKLIST_MIP_CLAMP"); bl_mc_on = !(e && e[0] == '0'); }
    if (bl_mc_on && n > 1) {
        /* base level: any non-zero byte (stop at the first) */
        const u8* b0 = levels[0].data;
        const size_t s0 = (size_t)levels[0].row_bytes * levels[0].rows;
        int base_has = 0;
        for (size_t i = 0; i < s0; i++) if (b0[i]) { base_has = 1; break; }
        if (base_has) {
            u32 keep = n;
            for (u32 m = 1; m < n; m++) {
                const u8* bm = levels[m].data;
                const size_t sm = (size_t)levels[m].row_bytes * levels[m].rows;
                int any = 0;
                for (size_t i = 0; i < sm; i++) if (bm[i]) { any = 1; break; }
                if (!any) { keep = m; break; }
            }
            if (keep < n) {
                static u32 bl_mc_n;
                if (++bl_mc_n <= 16 || (bl_mc_n & 255u) == 0)
                    fprintf(stderr, "[mip-clamp] n=%u frame=%u 0x%08X fmt=0x%02X %ux%u: levels %u..%u all zero, "
                                    "uploading %u of %u\n", bl_mc_n, g_ld_frames, t->offset, t->format, w, h,
                            keep, n - 1, keep, n);
                n = keep;
            }
        }
    }
}
