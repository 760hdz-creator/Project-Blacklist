/* Project Blacklist: live-draw zeta (depth) table reuse. #included before zdepth_get
 * in rsx_live_draw.c (CMakeLists.txt, rsx_live_draw.c bl_patch_upstream block).
 *
 * From the intro cinematic on, the game binds depth at a new VRAM offset every few
 * frames (same ring pattern as its render targets). Upstream allocated a new
 * D32S8X24 depth resource + R32F snapshot (~11 MB at 1280x720) for every new key:
 * 1024 of them by frame ~19400 in ft_run2 (~11 GB on a 16 GB card, hitch clusters
 * from frame 12491 on), then every new key fell back to the shared depth (DSV 0).
 *
 * Past BLACKLIST_ZETA_CAP entries (default 64, 0 = upstream behaviour) a new key takes
 * over the least recently bound entry that is idle >= 2 frames and large enough. The
 * D3D resource, its DSV and its SRV/UAV slots are kept (no allocation, so no hitch);
 * the old key's contents are dropped: had_write = 0, snapshot_valid = 0, cleared = 0.
 * Draws recorded earlier still execute in order on the GPU, so they see the old
 * contents before the new key writes. Entry 0 (the first, full-screen zeta) is kept.
 */
static u32 bl_z_last_use[MAX_SURFACES];
static u32 bl_z_reuses;

static u32 bl_zeta_cap(void)
{
    static int cap = -1;
    if (cap < 0) {
        const char* e = getenv("BLACKLIST_ZETA_CAP");
        cap = e ? atoi(e) : 64;
        if (cap < 0) cap = 0;
        fprintf(stderr, "[zetatrack] reuse cap %d (BLACKLIST_ZETA_CAP, 0 = off)\n", cap);
    }
    return (u32)cap;
}

static void zdepth_grow_snapshot(u32 i, u32 rt_w, u32 rt_h);

/* Returns DSV slot 1+i of a reused entry, or 0 to let zdepth_get allocate. */
static u32 bl_zeta_reuse(u32 location, u32 offset, u32 want_w, u32 want_h, u32 rt_w, u32 rt_h)
{
    const u32 cap = bl_zeta_cap();
    if (!cap || g.n_zdepths < cap) return 0;
    u32 v = 0;
    for (u32 i = 1; i < g.n_zdepths; i++) {
        const zdepth_t* z = &g.zdepths[i];
        if (!z->tex || z->w < want_w || z->h < want_h) continue;
        if (g_ld_frames - bl_z_last_use[i] < 2u) continue;
        if (!v || bl_z_last_use[i] < bl_z_last_use[v]) v = i;
    }
    if (!v) return 0;
    zdepth_t* z = &g.zdepths[v];
    if (++bl_z_reuses <= 16u || !(bl_z_reuses & (bl_z_reuses - 1u)))
        fprintf(stderr, "[zetatrack] reuse #%u (%u:0x%X %ux%u, idle %u frames) for %u:0x%X, reuse %u\n",
                v, z->location, z->offset, z->w, z->h, g_ld_frames - bl_z_last_use[v],
                location, offset, bl_z_reuses);
    z->location = location;
    z->offset = offset;
    z->cleared = 0;
    z->had_write = 0;
    z->snapshot_valid = 0;
    z->draws = z->depth_test_draws = z->depth_write_draws = z->depth_both_draws = 0;
    z->reject_logged = 0;
    bl_z_last_use[v] = g_ld_frames;
    zdepth_grow_snapshot(v, rt_w, rt_h);
    return 1 + v;
}
