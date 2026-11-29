/* Project Blacklist: 3D (volume) textures in live draw. #included into rsx_live_draw.c after
 * bl_alias_reinterp.inc (CMakeLists bl_patch_upstream).
 *
 * Upstream live draw decodes 2D and cube textures only (decode_guest_texture: dimension != 2 -> NULL ->
 * white) and always calls the fragment translator without a volume mask, so every unit is a Texture2D
 * sampled with .xy. The translator already supports Texture3D (rsx_fp_decompile_buffered_shadow_color_
 * expand_vol_ex, tex_vol_mask); nothing passed it.
 *
 * Blacklist's G-buffer shaders (hlsl_04b96f1ca5666c2b.ps.txt) sample a B8 32x32x32 volume (6 mips) on unit 7
 * as a dither mask and discard when  h6.w - tex7.w * h6.w < c1.x . With the white fallback tex7.w = 1 and
 * every pixel of the dithered (near) geometry is discarded: railings, fence and terrain draws run but write
 * nothing to the G-buffer ("decode failed ... fmt=0x81 32x32 dim=3 depth=32 mips=6", ~34K per run).
 *
 * This adds: bl_vol_mask_now() (units bound to a 3D texture, hashed into the PSO key and passed to the
 * translator and to rsx_fp_apply_unnorm_scale), and bl_vol_srv() = decode the base level of a swizzled or
 * linear 3D texture (RSX 3D swizzle: x, y, z address bits interleaved from the lowest) through decode_texel
 * (format + remap, same as 2D) into an R8G8B8A8 Texture3D with a TEXTURE3D SRV, cached by descriptor.
 * A unit declared Texture3D must never get a 2D SRV, so failures bind a 1x1x1 white volume.
 * LD_VOLUME_TEX=0 = upstream behaviour. */

#define BL_VOL_SLOTS 16u
#define SRV_BL_VOL_BASE (SRV_BL_REINTERP_BASE + BL_REINTERP_SLOTS)
#define SRV_BL_VOL_WHITE (SRV_BL_VOL_BASE + BL_VOL_SLOTS)

typedef struct {
    ID3D12Resource* tex;
    u32 location, offset, format, w, h, d, pitch, remap, used;
} bl_vol_t;
static struct { bl_vol_t e[BL_VOL_SLOTS]; ID3D12Resource* white; u64 decodes, fails; } bl_vol;

static int bl_vol_on(void)
{
    static int on = -1;
    if (on < 0) { const char* e = getenv("LD_VOLUME_TEX"); on = (e && e[0] == '0') ? 0 : 1;
                  fprintf(stderr, "[vol-tex] %s (LD_VOLUME_TEX)\n", on ? "on" : "off"); }
    return on;
}

static u32 bl_vol_mask_now(void)
{
    if (!bl_vol_on()) return 0;
    u32 m = 0;
    for (u32 unit = 0; unit < RSX_DSP_NUM_TEXTURES && unit < 16u; unit++) {
        rsx_dsp_texture t;
        rsx_dsp_get_texture(&g.rsx, unit, &t);
        if (t.enabled && t.dimension == 3u && !t.cubemap) m |= 1u << unit;
    }
    return m;
}

static void bl_vol_srv_write(u32 slot, ID3D12Resource* tex)
{
    D3D12_SHADER_RESOURCE_VIEW_DESC sd = {0};
    sd.Format = DXGI_FORMAT_R8G8B8A8_UNORM;
    sd.ViewDimension = D3D12_SRV_DIMENSION_TEXTURE3D;
    sd.Shader4ComponentMapping = D3D12_DEFAULT_SHADER_4_COMPONENT_MAPPING;
    sd.Texture3D.MipLevels = 1;
    g.dev->lpVtbl->CreateShaderResourceView(g.dev, tex, &sd, srv_cpu(slot));
}

/* Upload w*h*d RGBA8 texels into a new Texture3D through the shared upload ring. NULL if it does not fit. */
static ID3D12Resource* bl_vol_create(const u8* rgba, u32 w, u32 h, u32 d)
{
    const u32 row = w * 4u, pitch = (row + 255u) & ~255u;
    const u64 slice = (u64)pitch * h, total = slice * d;
    const u32 start = (g.upload_used + 511u) & ~511u;
    if ((u64)start + total > UPLOAD_SIZE) return NULL;
    D3D12_HEAP_PROPERTIES hp = {0}; hp.Type = D3D12_HEAP_TYPE_DEFAULT;
    D3D12_RESOURCE_DESC rd = {0};
    rd.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE3D;
    rd.Width = w; rd.Height = h; rd.DepthOrArraySize = (u16)d; rd.MipLevels = 1;
    rd.Format = DXGI_FORMAT_R8G8B8A8_UNORM; rd.SampleDesc.Count = 1;
    ID3D12Resource* tex = NULL;
    if (FAILED(g.dev->lpVtbl->CreateCommittedResource(g.dev, &hp, D3D12_HEAP_FLAG_NONE, &rd,
            D3D12_RESOURCE_STATE_COPY_DEST, NULL, &IID_ID3D12Resource, (void**)&tex)))
        return NULL;
    for (u32 z = 0; z < d; z++)
        for (u32 y = 0; y < h; y++)
            memcpy(g.upload_mapped + start + z * slice + (size_t)y * pitch,
                   rgba + ((size_t)z * h + y) * row, row);
    D3D12_TEXTURE_COPY_LOCATION src = {0}, dst = {0};
    src.pResource = g.upload; src.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
    src.PlacedFootprint.Offset = start;
    src.PlacedFootprint.Footprint.Format = DXGI_FORMAT_R8G8B8A8_UNORM;
    src.PlacedFootprint.Footprint.Width = w;
    src.PlacedFootprint.Footprint.Height = h;
    src.PlacedFootprint.Footprint.Depth = d;
    src.PlacedFootprint.Footprint.RowPitch = pitch;
    dst.pResource = tex; dst.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
    dst.SubresourceIndex = 0;
    g.list->lpVtbl->CopyTextureRegion(g.list, &dst, 0, 0, 0, &src, NULL);
    g.upload_used = (u32)(start + total);
    D3D12_RESOURCE_BARRIER b = {0};
    b.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION; b.Transition.pResource = tex;
    b.Transition.Subresource = D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES;
    b.Transition.StateBefore = D3D12_RESOURCE_STATE_COPY_DEST;
    b.Transition.StateAfter = D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE;
    g.list->lpVtbl->ResourceBarrier(g.list, 1, &b);
    return tex;
}

static u32 bl_vol_white(void)
{
    if (!bl_vol.white) {
        static const u8 px[4] = {255, 255, 255, 255};
        bl_vol.white = bl_vol_create(px, 1, 1, 1);
        if (!bl_vol.white) return SRV_WHITE;   /* should not happen; at worst the old behaviour */
        bl_vol_srv_write(SRV_BL_VOL_WHITE, bl_vol.white);
    }
    return SRV_BL_VOL_WHITE;
}

/* RSX swizzled 3D: address bits interleave x, y, z (lowest first), each axis until its log2 size runs out. */
static u32 bl_morton3(u32 x, u32 y, u32 z, u32 lw, u32 lh, u32 ld)
{
    u32 idx = 0, shift = 0;
    while (lw || lh || ld) {
        if (lw) { idx |= (x & 1u) << shift; x >>= 1; shift++; lw--; }
        if (lh) { idx |= (y & 1u) << shift; y >>= 1; shift++; lh--; }
        if (ld) { idx |= (z & 1u) << shift; z >>= 1; shift++; ld--; }
    }
    return idx;
}

static u32 bl_vol_srv(const rsx_dsp_texture* t)
{
    const u32 remap = t->remap & 0xFFFF;
    const u32 w = t->width, h = t->height, d = t->depth ? t->depth : 1u;
    static u32 use_clock;
    for (u32 k = 0; k < BL_VOL_SLOTS; k++) {
        bl_vol_t* e = &bl_vol.e[k];
        if (e->tex && e->location == t->location && e->offset == t->offset && e->format == t->format &&
            e->w == w && e->h == h && e->d == d && e->pitch == t->pitch && e->remap == remap) {
            e->used = ++use_clock;
            return SRV_BL_VOL_BASE + k;
        }
    }
    const u32 base_fmt = t->format & TEX_FMT_BASE_MASK & ~(u32)TEX_FMT_UNNORM;
    const int linear = (t->format & TEX_FMT_LINEAR) != 0;
    u32 tb = 0;
    switch (base_fmt) {
    case TEX_FMT_B8: tb = 1; break;
    case TEX_FMT_A4R4G4B4: case TEX_FMT_A1R5G5B5: case TEX_FMT_R5G6B5: case TEX_FMT_G8B8: tb = 2; break;
    case TEX_FMT_A8R8G8B8: tb = 4; break;
    default: break;
    }
    const int pow2 = !(w & (w - 1)) && !(h & (h - 1)) && !(d & (d - 1));
    u8* rgba = NULL;
    const u8* src = NULL;
    const u32 row_bytes = linear && t->pitch ? t->pitch : w * tb;
    if (tb && w && h && w <= 256 && h <= 256 && d <= 256 && (linear || pow2))
        src = guest_ptr(t->location, t->offset, row_bytes * h * d);
    if (src) rgba = (u8*)malloc((size_t)w * h * d * 4u);
    if (!src || !rgba) {
        free(rgba);
        if (bl_vol.fails++ < 16)
            fprintf(stderr, "[vol-tex] unsupported %u:0x%08X fmt=0x%02X %ux%ux%u pitch=%u -> white volume\n",
                    t->location, t->offset, t->format, w, h, d, t->pitch);
        return bl_vol_white();
    }
    u32 lw = 0, lh = 0, ld = 0;
    while ((1u << lw) < w) lw++;
    while ((1u << lh) < h) lh++;
    while ((1u << ld) < d) ld++;
    for (u32 z = 0; z < d; z++)
        for (u32 y = 0; y < h; y++)
            for (u32 x = 0; x < w; x++) {
                const size_t off = linear ? ((size_t)z * h + y) * row_bytes + (size_t)x * tb
                                          : (size_t)bl_morton3(x, y, z, lw, lh, ld) * tb;
                decode_texel(base_fmt, src + off, remap, rgba + (((size_t)z * h + y) * w + x) * 4u);
            }
    ID3D12Resource* tex = bl_vol_create(rgba, w, h, d);
    free(rgba);
    if (!tex) return bl_vol_white();   /* upload ring full this time; retried on the next bind */
    u32 k = 0;
    for (u32 j = 1; j < BL_VOL_SLOTS; j++)
        if (!bl_vol.e[j].tex || (bl_vol.e[k].tex && bl_vol.e[j].used < bl_vol.e[k].used)) k = j;
    if (bl_vol.e[k].tex) retire_texture(bl_vol.e[k].tex);
    bl_vol_t* e = &bl_vol.e[k];
    e->tex = tex; e->location = t->location; e->offset = t->offset; e->format = t->format;
    e->w = w; e->h = h; e->d = d; e->pitch = t->pitch; e->remap = remap; e->used = ++use_clock;
    bl_vol_srv_write(SRV_BL_VOL_BASE + k, tex);
    if (bl_vol.decodes++ < 16)
        fprintf(stderr, "[vol-tex] %u:0x%08X fmt=0x%02X %ux%ux%u %s remap=0x%04X -> Texture3D (slot %u)\n",
                t->location, t->offset, t->format, w, h, d, linear ? "linear" : "swizzled", remap, k);
    return SRV_BL_VOL_BASE + k;
}
