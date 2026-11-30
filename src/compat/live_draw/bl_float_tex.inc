/* Project Blacklist: float textures from guest memory in live draw. #included into rsx_live_draw.c just
 * before decode_guest_texture (CMakeLists bl_patch_upstream).
 *
 * Upstream decodes W16Z16Y16X16_FLOAT (0x9A) through decode_texel into the RGBA8 cache: every value is
 * clamped to [0,1], negatives become 0 and the rest is quantised to 8 bits. W32Z32Y32X32_FLOAT (0x9B) is not
 * decoded at all (white). That is right only for render targets, which are sampled from the host surface
 * anyway; FP16 data textures the CPU/SPU write are not. Gameplay (fb_run79 draw CSV): every draw of the
 * 512x1 FP16 light pass (target 0x0CAC0000, 27K draws) samples the 512x1 FP16 texture at 0x0CA80000, which is
 * never a render target; a set of 16x16 FP16 textures at 0x0F2xxxxx / 0x0F6xxxxx (4K draws each) is the same.
 *
 * With BLACKLIST_FLOAT_TEX=1, 0x9A and 0x9B 2D textures (swizzled or linear, with mips) are uploaded raw as
 * R16G16B16A16_FLOAT / R32G32B32A32_FLOAT (big-endian components byte-swapped, X Y Z W = R G B A as in
 * decode_texel), and the SRV applies the texture remap as a component mapping, the same table upstream uses
 * for compressed textures (RSX A R G B -> memory component W X Y Z). Cubemaps and other formats keep the
 * upstream path. Default OFF until terminal C's FP bisect (fpab_*) is settled. */

static int bl_float_tex_on(void)
{
    static int on = -1;
    if (on < 0) { const char* e = getenv("BLACKLIST_FLOAT_TEX"); on = !(e && e[0] == '0');  /* default ON since 2026-11-30 (fb_run116) */
                  fprintf(stderr, "[float-tex] raw FP16/FP32 texture upload %s (BLACKLIST_FLOAT_TEX)\n", on ? "on" : "off"); }
    return on;
}

/* DXGI format of a texture this path handles, else DXGI_FORMAT_UNKNOWN. */
static DXGI_FORMAT bl_float_tex_dxgi(const rsx_dsp_texture* t)
{
    if (!bl_float_tex_on() || t->dimension != 2 || t->cubemap) return DXGI_FORMAT_UNKNOWN;
    switch (t->format & TEX_FMT_BASE_MASK & ~(u32)TEX_FMT_UNNORM) {
    case RSX_TEX_FMT_W16Z16Y16X16_FLOAT: return DXGI_FORMAT_R16G16B16A16_FLOAT;
    case RSX_TEX_FMT_W32Z32Y32X32_FLOAT: return DXGI_FORMAT_R32G32B32A32_FLOAT;
    default: return DXGI_FORMAT_UNKNOWN;
    }
}

static ID3D12Resource* bl_float_tex_decode(const rsx_dsp_texture* t)
{
    const DXGI_FORMAT dxgi = bl_float_tex_dxgi(t);
    if (dxgi == DXGI_FORMAT_UNKNOWN) return NULL;
    const u32 cb = dxgi == DXGI_FORMAT_R16G16B16A16_FLOAT ? 2u : 4u;   /* bytes per component */
    const u32 tb = cb * 4u;                                              /* bytes per texel */
    const int linear = (t->format & TEX_FMT_LINEAR) != 0;
    const u32 w = t->width, h = t->height;
    if (!w || !h || w > 4096 || h > 4096) return NULL;
    if (!linear && ((w & (w - 1)) || (h & (h - 1)))) return NULL;
    u32 n_mips = t->mipmaps ? t->mipmaps : 1;
    if (n_mips > 14) n_mips = 14;
    if (linear) n_mips = 1;                  /* LN textures carry no mip chain (see decode_guest_texture) */
    u64 span = 0;
    { u32 mw = w, mh = h;
      for (u32 m = 0; m < n_mips; m++) {
          span += (u64)((m == 0 && linear && t->pitch) ? t->pitch : mw * tb) * mh;
          if (mw == 1 && mh == 1) { n_mips = m + 1; break; }
          mw = mw > 1 ? mw >> 1 : 1; mh = mh > 1 ? mh >> 1 : 1;
      } }
    if (span > 0xFFFFFFFFull) return NULL;
    const u8* src = guest_ptr(t->location, t->offset, (u32)span);
    if (!src) return NULL;
    u8* lv_data[14] = {0};
    tex_level_t levels[14];
    u32 mw = w, mh = h, n = 0;
    u64 off = 0;
    for (u32 m = 0; m < n_mips; m++) {
        const u32 pitch = (m == 0 && linear && t->pitch) ? t->pitch : mw * tb;
        if (linear && pitch < mw * tb) break;
        u8* dst = (u8*)malloc((size_t)mw * mh * tb);
        if (!dst) break;
        const u32 lw = log2_u32(mw), lh = log2_u32(mh);
        const u8* level_src = src + off;
        for (u32 y = 0; y < mh; y++)
            for (u32 x = 0; x < mw; x++) {
                const u8* p = linear ? level_src + (size_t)y * pitch + (size_t)x * tb
                                     : level_src + (size_t)morton_index(x, y, lw, lh) * tb;
                u8* d = dst + ((size_t)y * mw + x) * tb;
                for (u32 c = 0; c < 4u; c++)
                    for (u32 b = 0; b < cb; b++)
                        d[c * cb + b] = p[c * cb + cb - 1u - b];
            }
        lv_data[n] = dst;
        levels[n].w = mw; levels[n].h = mh; levels[n].data = dst;
        levels[n].row_bytes = mw * tb; levels[n].rows = mh;
        n++;
        off += (u64)pitch * mh;
        mw = mw > 1 ? mw >> 1 : 1; mh = mh > 1 ? mh >> 1 : 1;
    }
    ID3D12Resource* tex = n == n_mips ? create_texture_mipped(dxgi, levels, n) : NULL;
    for (u32 m = 0; m < n; m++) free(lv_data[m]);
    { static u32 n_log;
      if (tex && n_log++ < 8)
          fprintf(stderr, "[float-tex] %u:0x%08X fmt=0x%02X %ux%u mips=%u remap=0x%04X\n", t->location, t->offset,
                  t->format, w, h, n, t->remap & 0xFFFFu); }
    return tex;
}

/* SRV for a cache entry this path decoded: resource format + remap as component mapping. 1 = written. */
static int bl_float_tex_srv(u32 index, const texcache_t* entry)
{
    rsx_dsp_texture d = {0};
    d.format = entry->format; d.dimension = 2; d.cubemap = entry->cubemap;
    const DXGI_FORMAT dxgi = bl_float_tex_dxgi(&d);
    if (dxgi == DXGI_FORMAT_UNKNOWN || !entry->tex) return 0;
    static const u32 sel2d3d[4] = { 3, 0, 1, 2 };
    static const u32 out2comp[4] = { 1, 2, 3, 0 };
    u32 mapping[4];
    for (u32 out = 0; out < 4; out++) {
        const u32 comp = out2comp[out];
        const u32 op = (entry->remap >> (8 + comp * 2)) & 3;
        const u32 sel = (entry->remap >> (comp * 2)) & 3;
        mapping[out] = op == 0 ? 4 : op == 1 ? 5 : sel2d3d[sel];
    }
    D3D12_SHADER_RESOURCE_VIEW_DESC desc = {0};
    desc.Format = dxgi;
    desc.ViewDimension = D3D12_SRV_DIMENSION_TEXTURE2D;
    desc.Shader4ComponentMapping = mapping[0] | (mapping[1] << 3) | (mapping[2] << 6) | (mapping[3] << 9) | (1u << 12);
    desc.Texture2D.MipLevels = (UINT)-1;
    g.dev->lpVtbl->CreateShaderResourceView(g.dev, entry->tex, &desc, srv_cpu(SRV_TEXTURE_BASE + index));
    return 1;
}
