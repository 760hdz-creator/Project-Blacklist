/*
 * Project Blacklist (terminal B): POINTS draws + guest writeback of the GPU visibility words.
 * Included into the patched rsx_live_draw.c right before sink_end_impl (CMakeLists.txt).
 *
 * The game decides per object visibility on the GPU (docs/SECTOR_STREAMING.md sections 12-13):
 * VisibilityPass 01289F88 draws one POINT per object into a small A8R8G8B8 target in MAIN memory
 * (fb_run81: loc 1 off 0x7B30080 pitch 1024 256x128). The fragment program samples the HOM and writes
 * one byte per object (bit0 in view, bit1 not occluded, bits 5-7 always 1). After the label the CPU
 * reads the words back (0128E468) and keeps an object for the main view only when byte & 3 == 3.
 * Upstream live-draw dropped POINTS (rsx_vertex_topology_plan) and never writes surfaces back to guest
 * memory, so the CPU read stale words and the near world was culled.
 *
 * fb_run83 (2026-11-29): the near world draws in gameplay (Sam, fire, terrain; lower-half brightness 21 vs 3),
 * real words 0xE0/0xEF/0xF0 come back (3 visibility targets per frame). Cost: one synchronous flush per
 * POINTS draw (gameplay 7-10 fps); deferring the copy to the label wait is the next optimisation.
 *
 * Default ON; BLACKLIST_POINTS=0 restores upstream (POINTS dropped). Draw POINTS as a D3D12 POINTLIST (1-px points, PSO topology type POINT, keyed),
 * and after a POINTS draw into a MAIN-memory 8-bit colour target copy that target back into guest
 * memory synchronously (flush + readback), so the CPU reads the real words.
 * BLACKLIST_POINTS_LOG=1: log the first writebacks (target, raw host bytes of the first texels).
 */

/* g_bl_points_draw (declared after render_state_t by the CMake patch): the current draw is PRIM_POINTS
 * and the path is enabled; decode_render_state copies it into render_state_t.bl_points (PSO key). */

static int bl_points_enabled(void)
{
    static int en = -1;
    if (en < 0) { const char* e = getenv("BLACKLIST_POINTS"); en = !(e && e[0] == '0'); }   /* default ON */
    return en;
}

/* Copy live surface `slot` back to guest memory at the bound colour target A. Only 8-bit RGBA targets
 * (A8R8G8B8 family) in MAIN memory: the visibility target. Host texel bytes are R,G,B,A (UNORM); guest
 * A8R8G8B8 is the big-endian word A<<24|R<<16|G<<8|B, i.e. bytes A,R,G,B in memory. */
static void bl_points_writeback(u32 slot)
{
    if (slot == LD_INVALID_SURFACE || slot >= g.n_surfaces) return;
    const surface_t* surface = &g.surfaces[slot];
    ID3D12Resource* rt = surface->tex;
    if (!rt || surface->fmt != DXGI_FORMAT_R8G8B8A8_UNORM) return;

    rsx_dsp_surface sf;
    rsx_dsp_get_surface(&g.rsx, &sf);
    if (sf.color_location[0] != 1u) return;           /* MAIN only: the CPU-read visibility target */
    const u32 w = sf.clip_w < surface->w ? sf.clip_w : surface->w;
    const u32 h = sf.clip_h < surface->h ? sf.clip_h : surface->h;
    const u32 gpitch = sf.color_pitch[0] ? sf.color_pitch[0] : w * 4u;
    if (!w || !h || gpitch < w * 4u || (u64)gpitch * h > 0x400000u) return;
    u8* dst = (u8*)guest_ptr(sf.color_location[0], sf.color_offset[0], gpitch * h);
    if (!dst) return;

    const u32 pitch = (surface->w * 4u + 255u) & ~255u;
    const UINT64 rb_size = (UINT64)pitch * surface->h;
    static ID3D12Resource* rb;                         /* reused readback buffer, grown on demand */
    static UINT64 rb_cap;
    if (rb_cap < rb_size) {
        if (rb) { rb->lpVtbl->Release(rb); rb = NULL; rb_cap = 0; }
        D3D12_HEAP_PROPERTIES hp = {0}; hp.Type = D3D12_HEAP_TYPE_READBACK;
        D3D12_RESOURCE_DESC bd = {0};
        bd.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER; bd.Width = rb_size;
        bd.Height = 1; bd.DepthOrArraySize = 1; bd.MipLevels = 1;
        bd.Format = DXGI_FORMAT_UNKNOWN; bd.SampleDesc.Count = 1;
        bd.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
        if (FAILED(g.dev->lpVtbl->CreateCommittedResource(g.dev, &hp, D3D12_HEAP_FLAG_NONE, &bd,
                D3D12_RESOURCE_STATE_COPY_DEST, NULL, &IID_ID3D12Resource, (void**)&rb)))
            return;
        rb_cap = rb_size;
    }

    D3D12_RESOURCE_BARRIER b = {0};
    b.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
    b.Transition.pResource = rt;
    b.Transition.Subresource = D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES;
    b.Transition.StateBefore = D3D12_RESOURCE_STATE_RENDER_TARGET;
    b.Transition.StateAfter = D3D12_RESOURCE_STATE_COPY_SOURCE;
    g.list->lpVtbl->ResourceBarrier(g.list, 1, &b);
    D3D12_TEXTURE_COPY_LOCATION src = {0}, dl = {0};
    src.pResource = rt; src.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX; src.SubresourceIndex = 0;
    dl.pResource = rb; dl.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
    dl.PlacedFootprint.Footprint.Format = surface->fmt;
    dl.PlacedFootprint.Footprint.Width = surface->w;
    dl.PlacedFootprint.Footprint.Height = surface->h;
    dl.PlacedFootprint.Footprint.Depth = 1;
    dl.PlacedFootprint.Footprint.RowPitch = pitch;
    g.list->lpVtbl->CopyTextureRegion(g.list, &dl, 0, 0, 0, &src, NULL);
    b.Transition.StateBefore = D3D12_RESOURCE_STATE_COPY_SOURCE;
    b.Transition.StateAfter = D3D12_RESOURCE_STATE_RENDER_TARGET;
    g.list->lpVtbl->ResourceBarrier(g.list, 1, &b);
    ld_flush(LD_FLUSH_READBACK);

    u8* px = NULL; D3D12_RANGE rr = {0, (SIZE_T)rb_size};
    if (FAILED(rb->lpVtbl->Map(rb, 0, &rr, (void**)&px))) return;
    u32 hi = 0;                                        /* texels whose B byte has bits 5-7 set (sanity) */
    for (u32 y = 0; y < h; y++) {
        const u8* s = px + (SIZE_T)y * pitch;
        u8* d = dst + (SIZE_T)y * gpitch;
        for (u32 x = 0; x < w; x++, s += 4, d += 4) {
            d[0] = s[3]; d[1] = s[0]; d[2] = s[1]; d[3] = s[2];
            if ((s[2] & 0xE0u) == 0xE0u) hi++;
        }
    }
    static int log = -1;
    if (log < 0) { const char* e = getenv("BLACKLIST_POINTS_LOG"); log = e && e[0] != '0'; }
    static unsigned n;
    if (log && (++n <= 8u || !(n & (n - 1u)))) {
        fprintf(stderr, "[points-wb] #%u frame %u off 0x%X pitch %u %ux%u: B&0xE0 set in %u texels; first texels RGBA:",
                n, g_ld_frames, sf.color_offset[0], gpitch, w, h, hi);
        for (u32 i = 0; i < 4 && i < w; i++)
            fprintf(stderr, " %02X%02X%02X%02X", px[i * 4], px[i * 4 + 1], px[i * 4 + 2], px[i * 4 + 3]);
        fprintf(stderr, "\n");
    }
    D3D12_RANGE wr = {0, 0};
    rb->lpVtbl->Unmap(rb, 0, &wr);
}
