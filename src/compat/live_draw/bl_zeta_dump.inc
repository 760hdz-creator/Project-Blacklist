/* Project Blacklist diag: BLACKLIST_ZETA_DUMP_AT=<frame>. At the first flip at or after that frame, every live
 * host depth buffer (g.zdepths: shadow maps, scene depth, small post zetas) is read back and written raw as
 * scratch/zetadump/z_<loc>_<offset>_<w>x<h>.f32 (little-endian float32 depth, row-major, w*h values) plus one
 * "[zeta-dump]" line with draw counters, cleared/had_write flags and the depth min/max/mean of the written texels.
 * Input for tools/shadow_check. It runs where LD_FRAME_DUMP reads the frame (between frames, nothing being
 * recorded), so the content is each buffer's state at the END of the frame: a zeta reused by several passes in
 * one frame (cascades) shows only its last pass. Depth plane only (stencil not dumped). */

static void bl_zeta_dump_one(u32 i, const char* dir)
{
    zdepth_t* z = &g.zdepths[i];
    /* Read the engine's R32F depth snapshot (zdepth_snapshot: compute copy with its own barriers), never the
     * depth resource itself: a raw copy assumed DEPTH_WRITE and crashed fb_run95 at the dump frame. */
    if (!z->tex || !zdepth_snapshot(i + 1u) || !z->snapshot || !z->snapshot_w || !z->snapshot_h) {
        fprintf(stderr, "[zeta-dump] skip %u:0x%08X (no valid snapshot: had_write=%d snap=%d)\n",
                z->location, z->offset, z->had_write, z->snapshot_valid);
        return;
    }
    const u32 w = z->snapshot_w, h = z->snapshot_h;
    const u32 pitch = (w * 4u + 255u) & ~255u;
    const UINT64 size = (UINT64)pitch * h;
    D3D12_HEAP_PROPERTIES hp = {0}; hp.Type = D3D12_HEAP_TYPE_READBACK;
    D3D12_RESOURCE_DESC bd = {0};
    bd.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER; bd.Width = size; bd.Height = 1; bd.DepthOrArraySize = 1;
    bd.MipLevels = 1; bd.Format = DXGI_FORMAT_UNKNOWN; bd.SampleDesc.Count = 1;
    bd.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
    ID3D12Resource* rb = NULL;
    if (FAILED(g.dev->lpVtbl->CreateCommittedResource(g.dev, &hp, D3D12_HEAP_FLAG_NONE, &bd,
            D3D12_RESOURCE_STATE_COPY_DEST, NULL, &IID_ID3D12Resource, (void**)&rb)))
        return;
    D3D12_RESOURCE_BARRIER b = {0};
    b.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
    b.Transition.pResource = z->snapshot;
    b.Transition.Subresource = D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES;
    b.Transition.StateBefore = z->snapshot_state;
    b.Transition.StateAfter = D3D12_RESOURCE_STATE_COPY_SOURCE;
    g.list->lpVtbl->ResourceBarrier(g.list, 1, &b);
    D3D12_TEXTURE_COPY_LOCATION src = {0}, dst = {0};
    src.pResource = z->snapshot; src.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX; src.SubresourceIndex = 0;
    dst.pResource = rb; dst.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
    dst.PlacedFootprint.Footprint.Format = DXGI_FORMAT_R32_FLOAT;
    dst.PlacedFootprint.Footprint.Width = w; dst.PlacedFootprint.Footprint.Height = h;
    dst.PlacedFootprint.Footprint.Depth = 1; dst.PlacedFootprint.Footprint.RowPitch = pitch;
    g.list->lpVtbl->CopyTextureRegion(g.list, &dst, 0, 0, 0, &src, NULL);
    b.Transition.StateBefore = D3D12_RESOURCE_STATE_COPY_SOURCE;
    b.Transition.StateAfter = z->snapshot_state;
    g.list->lpVtbl->ResourceBarrier(g.list, 1, &b);
    ld_flush(LD_FLUSH_READBACK);
    u8* px = NULL; D3D12_RANGE rr = {0, (SIZE_T)size};
    if (SUCCEEDED(rb->lpVtbl->Map(rb, 0, &rr, (void**)&px))) {
        char fn[MAX_PATH];
        snprintf(fn, sizeof fn, "%s/z_%u_%08X_%ux%u.f32", dir, z->location, z->offset, w, h);
        FILE* f = fopen(fn, "wb");
        float mn = 1e30f, mx = -1e30f; double sum = 0; u64 n_lt1 = 0;
        for (u32 y = 0; y < h; y++) {
            const float* row = (const float*)(px + (SIZE_T)y * pitch);
            if (f) fwrite(row, 4, w, f);
            for (u32 x = 0; x < w; x++) {
                const float v = row[x];
                if (v < 1.0f) { n_lt1++; sum += v; if (v < mn) mn = v; if (v > mx) mx = v; }
            }
        }
        if (f) fclose(f);
        fprintf(stderr, "[zeta-dump] %s draws=%llu dtest=%llu dwrite=%llu cleared=%d had_write=%d snap=%d "
                        "written(<1.0)=%llu/%u min=%.6f max=%.6f mean=%.6f\n",
                fn, (unsigned long long)z->draws, (unsigned long long)z->depth_test_draws,
                (unsigned long long)z->depth_write_draws, z->cleared, z->had_write, z->snapshot_valid,
                (unsigned long long)n_lt1, w * h, n_lt1 ? mn : 0.0f, n_lt1 ? mx : 0.0f,
                n_lt1 ? sum / (double)n_lt1 : 0.0);
        D3D12_RANGE wr = {0, 0};
        rb->lpVtbl->Unmap(rb, 0, &wr);
    }
    rb->lpVtbl->Release(rb);
}

static void bl_zeta_dump_frame(void)
{
    static int at = -2, done = 0;
    if (at == -2) { const char* e = getenv("BLACKLIST_ZETA_DUMP_AT"); at = e ? atoi(e) : -1; }
    if (at < 0 || done || (int)g_ld_frames < at) return;
    done = 1;
    CreateDirectoryA("scratch", NULL); CreateDirectoryA("scratch/zetadump", NULL);
    fprintf(stderr, "[zeta-dump] frame %u: %u depth buffers\n", g_ld_frames, g.n_zdepths);
    for (u32 i = 0; i < g.n_zdepths; i++) bl_zeta_dump_one(i, "scratch/zetadump");
    fflush(stderr);
}
