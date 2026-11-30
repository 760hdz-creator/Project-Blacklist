/* Project Blacklist: #included into rsx_live_draw.c's per-unit texture bind loop (CMakeLists bl_patch_upstream),
 * right after the surface lookup that sets `sampled`, before the alias-hit branch.
 *
 * Upstream binds a texture unit to a host render surface whenever one sits at the same location and offset
 * (`sampled >= 0`), whatever the texture format. A DXT1/DXT3/DXT5 texture can never be a render target, so a
 * surface at its address is stale: the RT was released and the memory reused by the streamer for texture data.
 * fb_run103 (2026-11-30): the gameplay wall's terrain FP sampled 0 from all five 1024x1024 DXT units while their
 * guest data was valid (fb_run105 bound dumps) and the 512x512 unit sampled real data.
 *
 * "[dxt-surf]" logs each DXT unit resolved to a surface (first 32, then every 1024th).
 * BLACKLIST_DXT_SURF=0 keeps the upstream bind (log only); default: the DXT unit skips the surface and decodes
 * the guest texture. */
/* The traced draw (BLACKLIST_FP_TRACE, bl_fp_trace_rt.inc): every enabled unit's raw registers and the bind
 * path it is about to take, so a trace that samples 0 can be tied to its textures and sampler state. */
if (g_bl_fptr.active)
    fprintf(stderr, "[fp-trace-unit] frame=%u unit=%u tex %u:0x%08X fmt=0x%02X %ux%u mips=%u pitch=%u wrap=0x%08X "
                    "filter=0x%08X control0=0x%08X remap=0x%08X border=0x%08X -> %s%d zeta_pref=%d feedback=%d\n",
            g_ld_frames, u, t.location, t.offset, t.format, t.width, t.height, t.mipmaps, t.pitch, t.wrap,
            t.filter, t.control0, t.remap, t.border_color, sampled >= 0 ? "surface " : "texcache/depth ",
            sampled, zeta_pref, current_feedback);
if (sampled >= 0) {
    const u32 bl_bf = t.format & TEX_FMT_BASE_MASK & ~(u32)TEX_FMT_UNNORM;
    if (bl_bf == TEX_FMT_DXT1 || bl_bf == TEX_FMT_DXT23 || bl_bf == TEX_FMT_DXT45) {
        static int bl_ds_on = -1;
        static u32 bl_ds_n;
        if (bl_ds_on < 0) { const char* e = getenv("BLACKLIST_DXT_SURF"); bl_ds_on = !(e && e[0] == '0'); }
        bl_ds_n++;
        if (bl_ds_n <= 32 || (bl_ds_n & 1023u) == 0) {
            const surface_t* bl_s = &g.surfaces[sampled];
            fprintf(stderr, "[dxt-surf] n=%u frame=%u unit=%u tex %u:0x%08X fmt=0x%02X %ux%u mips=%u -> surface[%d] "
                            "%u:0x%08X %ux%u fmt=%d gen=%u%s\n",
                    bl_ds_n, g_ld_frames, u, t.location, t.offset, t.format, t.width, t.height, t.mipmaps,
                    sampled, bl_s->location, bl_s->offset, bl_s->w, bl_s->h, (int)bl_s->fmt,
                    (unsigned)bl_s->last_draw_generation, bl_ds_on ? " (skipped: guest texture)" : " (bound)");
        }
        if (bl_ds_on) sampled = -1;
    }
}
