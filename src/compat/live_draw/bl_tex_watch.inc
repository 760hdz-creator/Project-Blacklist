/* Project Blacklist diag: BLACKLIST_TEX_WATCH=<hex offset>[,<hex offset>...] (location ignored). Every decode of a
 * watched texture (first decode and each content refresh go through decode_guest_texture) prints
 * "[tex-watch]" with frame, format, size and an FNV hash of the base level, and writes the base level as it
 * is in guest memory to scratch/texwatch/<offset>_f<frame>_<n>.dds (DXT1/3/5) or .bin (other formats), at most
 * 6 files per texture. BLACKLIST_TEX_WATCH=all: every DXT texture >= 512 wide, first 200 decodes dumped. Used for the blocky sandbag walls (fpab_cap frame-draw 429, DXT 1024x1024 at
 * 0x0994CD00...): is the texture decoded before its data was streamed in, and is it refreshed afterwards? */

static struct { int n; int all; u32 all_dumps; u32 off[16]; u32 dumps[16]; } bl_tw = { -1 };

static void bl_tex_watch_ex(const rsx_dsp_texture* t, int force);
/* BLACKLIST_VIDEO_LOG=1: every decode (first upload or content refresh) of a video plane = B8 LINEAR (fmt 0xA1)
 * >= 320 wide (Bink: Y 1280x720, chroma 640x360) prints
 *   [video-plane] t=<ms QPC> frame=<presented> off=0x<offset> <w>x<h> hash=<fnv of the plane>
 * Input for scripts/video_check.py (cadence, held/skipped video frames, Y-vs-chroma refresh mismatch). */
static void bl_video_plane_log(const rsx_dsp_texture* t)
{
    static int on = -1;
    if (on < 0) { const char* e = getenv("BLACKLIST_VIDEO_LOG"); on = (e && e[0] == '1') ? 1 : 0; }
    if (!on || (t->format & 0xFFu) != 0xA1u || t->width < 320) return;
    const u32 pitch = t->pitch ? t->pitch : t->width;
    const u8* p = guest_ptr(t->location, t->offset, pitch * t->height);
    u64 h = 1469598103934665603ull;
    if (p) for (u32 y = 0; y < t->height; y++) {
        const u8* row = p + (size_t)y * pitch;
        for (u32 x = 0; x < t->width; x += 4) h = (h ^ row[x]) * 1099511628211ull;   /* every 4th byte: cheap */
    }
    LARGE_INTEGER c, f; QueryPerformanceCounter(&c); QueryPerformanceFrequency(&f);
    fprintf(stderr, "[video-plane] t=%.3f frame=%u off=0x%08X %ux%u hash=%016llX\n",
            (double)c.QuadPart * 1000.0 / (double)f.QuadPart, g_ld_frames, t->offset, t->width, t->height,
            (unsigned long long)h);
}

static void bl_tex_watch(const rsx_dsp_texture* t) { bl_video_plane_log(t); bl_tex_watch_ex(t, 0); }

/* BLACKLIST_TEX_DUMP_AT=<frame>: every texture bound during that frame (fragment units, 2D), once per
 * offset+format, dumped to scratch/texwatch/bound_<offset>_<fmt>.dds/.bin with a "[tex-bound]" line. That is
 * exactly what the frame samples, independent of when the cache decoded it (load timing differs per run). */
static void bl_tex_dump_bound(const rsx_dsp_texture* t)
{
    static int at = -2;
    if (at == -2) { const char* e = getenv("BLACKLIST_TEX_DUMP_AT"); at = e ? atoi(e) : -1; }
    /* the frame counter can skip a value (fb_run92 went 14399 -> 14401): take the first frame >= at */
    static int hit = -1;
    if (at < 0 || (int)g_ld_frames < at || t->dimension != 2) return;
    if (hit < 0) { hit = (int)g_ld_frames; fprintf(stderr, "[tex-bound] dumping textures bound in frame %d\n", hit); }
    if ((int)g_ld_frames != hit) return;
    static u32 seen[1024][2]; static u32 n_seen;
    for (u32 i = 0; i < n_seen; i++) if (seen[i][0] == t->offset && seen[i][1] == t->format) return;
    if (n_seen >= 1024) return;
    seen[n_seen][0] = t->offset; seen[n_seen][1] = t->format; n_seen++;
    CreateDirectoryA("scratch", NULL); CreateDirectoryA("scratch/texwatch", NULL);
    bl_tex_watch_ex(t, 1);
}

static void bl_tex_watch_ex(const rsx_dsp_texture* t, int force)
{
    if (bl_tw.n < 0) {
        bl_tw.n = 0;
        const char* e = getenv("BLACKLIST_TEX_WATCH");
        if (e && !strcmp(e, "all")) { bl_tw.all = 1; e = NULL; CreateDirectoryA("scratch", NULL);
            CreateDirectoryA("scratch/texwatch", NULL); fprintf(stderr, "[tex-watch] all DXT >= 512 wide\n"); }
        while (e && *e && bl_tw.n < 16) {
            char* end = NULL;
            const unsigned long v = strtoul(e, &end, 16);
            if (end == e) break;
            bl_tw.off[bl_tw.n++] = (u32)v;
            e = (*end == ',') ? end + 1 : end;
        }
        if (bl_tw.n) { CreateDirectoryA("scratch", NULL); CreateDirectoryA("scratch/texwatch", NULL);
                       fprintf(stderr, "[tex-watch] watching %d textures\n", bl_tw.n); }
    }
    int k = -1;
    for (int i = 0; i < bl_tw.n; i++) if (bl_tw.off[i] == t->offset) { k = i; break; }
    const u32 base = t->format & TEX_FMT_BASE_MASK & ~(u32)TEX_FMT_UNNORM;
    const int dxt = base == TEX_FMT_DXT1 || base == TEX_FMT_DXT23 || base == TEX_FMT_DXT45;
    /* BLACKLIST_TEX_WATCH_FROM=<frame>: "all" mode starts there (the 200-dump cap filled by frame ~12250 on the
     * load screens, before the gameplay textures decode at ~13800). B8 >= 512 (layer blend masks) is watched too. */
    static int from = -1;
    if (from < 0) { const char* fe = getenv("BLACKLIST_TEX_WATCH_FROM"); from = fe ? atoi(fe) : 0; }
    if (!force && k < 0 && !(bl_tw.all && (dxt || base == TEX_FMT_B8) && t->width >= 512 && (int)g_ld_frames >= from)) return;
    const u32 w = t->width, h = t->height;
    const u32 bytes = dxt ? ((w + 3) / 4) * ((h + 3) / 4) * (base == TEX_FMT_DXT1 ? 8u : 16u)
                          : (t->pitch ? t->pitch : w * (base == TEX_FMT_B8 ? 1u : 4u)) * h;
    const u8* src = guest_ptr(t->location, t->offset, bytes);
    u64 hash = 1469598103934665603ull;
    u32 nonzero = 0;
    if (src) for (u32 i = 0; i < bytes; i++) { hash = (hash ^ src[i]) * 1099511628211ull; nonzero += src[i] != 0; }
    fprintf(stderr, "[tex-watch] frame=%u %u:0x%08X fmt=0x%02X %ux%u mips=%u pitch=%u remap=0x%04X hash=%016llX nonzero=%u/%u\n",
            g_ld_frames, t->location, t->offset, t->format, w, h, t->mipmaps, t->pitch, t->remap & 0xFFFFu,
            (unsigned long long)hash, nonzero, bytes);
    if (!src) return;
    u32 seq;
    if (force) seq = 0;
    else if (k >= 0) { if (bl_tw.dumps[k] >= 6) return; seq = bl_tw.dumps[k]++; }
    else { static int max = -1;   /* BLACKLIST_TEX_WATCH_MAX: "all" mode dump cap (default 200) */
           if (max < 0) { const char* me = getenv("BLACKLIST_TEX_WATCH_MAX"); max = me ? atoi(me) : 200; }
           if ((int)bl_tw.all_dumps >= max) return; seq = bl_tw.all_dumps++; }
    char fn[160];
    if (force) snprintf(fn, sizeof fn, "scratch/texwatch/bound_%08X_%02X.%s", t->offset, t->format & 0xFFu, dxt ? "dds" : "bin");
    else snprintf(fn, sizeof fn, "scratch/texwatch/%08X_f%06u_%u.%s", t->offset, g_ld_frames, seq, dxt ? "dds" : "bin");
    FILE* f = fopen(fn, "wb");
    if (!f) return;
    if (dxt) {
        u32 hd[32] = {0};                              /* DDS_HEADER after the magic, little-endian */
        hd[0] = 124; hd[1] = 0x1 | 0x2 | 0x4 | 0x1000 | 0x80000; hd[2] = h; hd[3] = w; hd[4] = bytes;
        hd[18] = 32; hd[19] = 0x4;                     /* DDS_PIXELFORMAT: size, DDPF_FOURCC */
        hd[20] = base == TEX_FMT_DXT1 ? 0x31545844u : base == TEX_FMT_DXT23 ? 0x33545844u : 0x35545844u;
        hd[26] = 0x1000;                               /* DDSCAPS_TEXTURE */
        fwrite("DDS ", 1, 4, f);
        fwrite(hd, 4, 31, f);
    }
    fwrite(src, 1, bytes, f);
    fclose(f);
    /* Bound dumps also write the whole source span (base level + every mip level the decoder uploads,
     * texture_source_span) as <name>.span: a minified draw samples the lower mips, which the base-level
     * dump above does not show (fb_run103: wall textures valid at mip 0, yet the shader sampled 0). */
    if (force) {
        const u32 span = texture_source_span(t);
        const u8* all = span > bytes ? guest_ptr(t->location, t->offset, span) : NULL;
        char sfn[180];
        snprintf(sfn, sizeof sfn, "%s.span", fn);
        if (all && (f = fopen(sfn, "wb")) != NULL) { fwrite(all, 1, span, f); fclose(f); }
    }
}
