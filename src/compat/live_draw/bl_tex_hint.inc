/* Project Blacklist: #included into rsx_live_draw.c before texture_srv_slot (CMakeLists bl_patch_upstream).
 *
 * texture_srv_slot found a descriptor's cache entry with a linear scan over g.textures (MAX_TEXTURES 4096,
 * ~2800 live in gameplay) for every enabled unit of every draw: fb_run125 BLACKLIST_HOSTPROF put 11.3% of the
 * render thread's samples in that loop (13 units x ~1250 draws x ~2800 entries per frame).
 *
 * A direct-mapped hint table maps a hash of the full lookup key to the entry index last found for it. The scan
 * starts at the hinted index; the entry is still compared field by field, so a stale hint (evicted or reused
 * slot) only costs the old full scan. BLACKLIST_TEX_HINT=0 = old behaviour. */
#define BL_TEX_HINT_SLOTS 16384u
static u32 bl_tex_hint[BL_TEX_HINT_SLOTS];   /* entry index + 1; 0 = empty */

static inline u32 bl_tex_hint_key(const rsx_dsp_texture* t, u32 remap)
{
    u64 h = 1469598103934665603ull;
    const u32 f[8] = { t->location, t->offset, t->format, t->width, t->height, t->pitch, remap, t->cubemap };
    for (int k = 0; k < 8; k++) { h ^= f[k]; h *= 1099511628211ull; }
    return (u32)(h ^ (h >> 32)) & (BL_TEX_HINT_SLOTS - 1u);
}

static inline int bl_tex_hint_on(void)
{
    static int on = -1;
    if (on < 0) { const char* e = getenv("BLACKLIST_TEX_HINT"); on = !(e && e[0] == '0'); }
    return on;
}

/* First index the scan visits: the hinted entry, else 0. */
static inline u32 bl_tex_hint_first(const rsx_dsp_texture* t, u32 remap)
{
    if (!bl_tex_hint_on()) return 0;
    const u32 v = bl_tex_hint[bl_tex_hint_key(t, remap)];
    return (v && v - 1u < g.n_textures) ? v - 1u : 0u;
}

static inline void bl_tex_hint_store(const rsx_dsp_texture* t, u32 remap, u32 index)
{
    bl_tex_hint[bl_tex_hint_key(t, remap)] = index + 1u;
}
