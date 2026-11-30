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

static void bl_hlsl_alias_copy(u32 index, u64 legacy);

/* LD_FP_DUMP=<dir>: at every PSO lookup, the first time a legacy (CSV) key is seen, write the fragment program
 * exactly as the GPU sees it (inline constants folded) to <dir>/fp_<csvkey>.bin and its control word to
 * <dir>/fp_<csvkey>.ctrl. Covers every key the draw CSV prints without recompiling anything (LD_HLSL_FORCE=all
 * filled the 8192-entry PSO cache in fb_run98: the legacy key changes with every folded constant). */
static void bl_fp_dump_key(const u8* fp_uc, u32 fp_size, u32 fp_ctrl)
{
    static const char* dir = (const char*)-1;
    if (dir == (const char*)-1) { dir = getenv("LD_FP_DUMP"); if (dir) CreateDirectoryA(dir, NULL); }
    if (!dir || !fp_uc || !fp_size) return;
    const u64 key = live_legacy_pso_key();
    static u64 seen[1u << 17]; static u32 n_seen;
    u32 h = (u32)(key ^ (key >> 29)) & ((1u << 17) - 1u);
    for (u32 n = 0; n < (1u << 17); n++, h = (h + 1u) & ((1u << 17) - 1u)) {
        if (seen[h] == key) return;
        if (!seen[h]) break;
    }
    if (n_seen >= (1u << 16)) return;                       /* keep the table at most half full */
    seen[h] = key; n_seen++;
    char fn[MAX_PATH]; FILE* f;
    snprintf(fn, sizeof fn, "%s/fp_%016llx.bin", dir, (unsigned long long)key);
    f = fopen(fn, "wb"); if (f) { fwrite(fp_uc, 1, fp_size, f); fclose(f); }
    snprintf(fn, sizeof fn, "%s/fp_%016llx.ctrl", dir, (unsigned long long)key);
    f = fopen(fn, "wb");
    if (f) { fprintf(f, "fp_ctrl=0x%08X shader_control=0x%08X fp_size=%u frame=%u\n", fp_ctrl,
                     rsx_dsp_shader_control(&g.rsx), fp_size, g_ld_frames); fclose(f); }
}

/* LD_HLSL_FORCE=<hex key>[,<hex key>...] (with LD_HLSL_DUMP): the first cache hit of each listed legacy key is
 * turned into a miss, so get_pso recompiles that draw's shaders and LD_HLSL_DUMP writes them under that key.
 * Returns 0 = treat as a miss. */
static int bl_hlsl_alias_hit(u32 index)
{
    const char* hd = bl_hlsl_dir();
    if (!hd || index >= MAX_PSOS) return 1;
    const u64 legacy = live_legacy_pso_key();
    { static u64 fk[8]; static int nfk = -1, done[8], all;
      if (nfk < 0) { nfk = 0; const char* e = getenv("LD_HLSL_FORCE");
          if (e && !strcmp(e, "all")) { all = 1; e = NULL; }   /* every new legacy key recompiles once */
          while (e && *e && nfk < 8) { char* end; fk[nfk++] = _strtoui64(e, &end, 16); e = (*end == ',') ? end + 1 : ""; } }
      for (int k = 0; k < nfk; k++)
          if (fk[k] == legacy && !done[k]) { done[k] = 1;
              fprintf(stderr, "[hlsl-force] recompiling key %016llx\n", (unsigned long long)legacy); return 0; }
      if (all && legacy != bl_hlsl_creator[index]) {
          static u64 forced[16384];
          u32 h = (u32)(legacy ^ (legacy >> 32)) & 16383u;
          for (u32 n = 0; n < 16384u; n++, h = (h + 1u) & 16383u) {
              if (forced[h] == legacy) break;                     /* already recompiled once */
              if (!forced[h]) { forced[h] = legacy; return 0; }
          } } }
    bl_hlsl_alias_copy(index, legacy);
    return 1;
}

static void bl_hlsl_alias_copy(u32 index, u64 legacy)
{
    const char* hd = bl_hlsl_dir();
    { static u64 mapped[16384];   /* "[pso-map]": which dumped file holds this legacy key's shaders */
      u32 h = (u32)(legacy ^ (legacy >> 32)) & 16383u;
      for (u32 n = 0; n < 16384u; n++, h = (h + 1u) & 16383u) {
          if (mapped[h] == legacy) break;
          if (!mapped[h]) { mapped[h] = legacy;
              fprintf(stderr, "[pso-map] legacy=%016llx file=%016llx\n", (unsigned long long)legacy,
                      (unsigned long long)bl_hlsl_creator[index]); break; }
      } }
    const u64 creator = bl_hlsl_creator[index];
    if (!legacy || legacy == creator) return;
    u32 h = (u32)(legacy ^ (legacy >> 32)) & 4095u;
    for (u32 n = 0; n < 4096u; n++, h = (h + 1u) & 4095u) {      /* open addressing; full table = stop */
        if (bl_hlsl_seen[h] == legacy) return;
        if (!bl_hlsl_seen[h]) { bl_hlsl_seen[h] = legacy; break; }
        if (n == 4095u) return;
    }
    static const char* ext[4] = { "vs.txt", "ps.txt", "fp.bin", "fp.ctrl" };
    for (int k = 0; k < 4; k++) {
        char from[MAX_PATH], to[MAX_PATH];
        snprintf(from, sizeof from, "%s/hlsl_%016llx.%s", hd, (unsigned long long)creator, ext[k]);
        snprintf(to, sizeof to, "%s/hlsl_%016llx.%s", hd, (unsigned long long)legacy, ext[k]);
        CopyFileA(from, to, TRUE);
    }
}
