/* Project Blacklist diag: LD_HLSL_DUMP writes hlsl_<legacy key>.vs/.ps.txt only when a PSO is CREATED, but the
 * PSO cache is keyed by another hash: a later draw whose legacy key (the one the draw CSV prints) differs reuses
 * the PSO and never gets a file (fpab_cap: no HLSL for d2b0b13e54f02a27 or the terrain PSO 0e41bae12ba6a4eb).
 * With LD_HLSL_DUMP set, the first cache hit under a new legacy key copies the creating key's files to that
 * key's names, so every key in the CSV has its HLSL. #included before decode_render_state. */

static u64 bl_hlsl_creator[MAX_PSOS];
static u64 bl_hlsl_seen[4096];

static const char* bl_hlsl_dir(void)
{
    static const char* hd = (const char*)-1;
    if (hd == (const char*)-1) hd = getenv("LD_HLSL_DUMP");
    return hd;
}

static void bl_hlsl_alias_note_create(u32 index)
{
    if (index < MAX_PSOS) bl_hlsl_creator[index] = live_legacy_pso_key();
}

static void bl_hlsl_alias_hit(u32 index)
{
    const char* hd = bl_hlsl_dir();
    if (!hd || index >= MAX_PSOS) return;
    const u64 legacy = live_legacy_pso_key();
    const u64 creator = bl_hlsl_creator[index];
    if (!legacy || legacy == creator) return;
    u32 h = (u32)(legacy ^ (legacy >> 32)) & 4095u;
    for (u32 n = 0; n < 4096u; n++, h = (h + 1u) & 4095u) {      /* open addressing; full table = stop */
        if (bl_hlsl_seen[h] == legacy) return;
        if (!bl_hlsl_seen[h]) { bl_hlsl_seen[h] = legacy; break; }
        if (n == 4095u) return;
    }
    static const char* ext[2] = { "vs", "ps" };
    for (int k = 0; k < 2; k++) {
        char from[MAX_PATH], to[MAX_PATH];
        snprintf(from, sizeof from, "%s/hlsl_%016llx.%s.txt", hd, (unsigned long long)creator, ext[k]);
        snprintf(to, sizeof to, "%s/hlsl_%016llx.%s.txt", hd, (unsigned long long)legacy, ext[k]);
        CopyFileA(from, to, TRUE);
    }
}
