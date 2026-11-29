/* Project Blacklist: depth buffers sampled as colour (A8R8G8B8 / D8R8G8B8) -- "zeta-as-colour".
 * #included into rsx_live_draw.c after bl_volume_tex.inc (CMakeLists bl_patch_upstream). Design:
 * docs/ZETA_AS_COLOR.md (session E). LD_ZETA_COLOR=0 = upstream behaviour.
 *
 * The game reads its depth buffers through 0x85/0xA5 (A8R8G8B8) texture descriptors: the shadow zetas
 * 0x05308980/0x0543DD80 and the scene zeta 0x0EDB0000 in a max-depth downsample (4 taps, dot(T.rgb, W) with
 * W = 255/256, 255/65536, 255/16777216), and 0x0D376000 in a stencil lookup (T.b). Upstream matches zetas only
 * for DEPTH24_D8 texture formats, so these reads got an unrelated colour surface or stale guest VRAM (host
 * depth never reaches guest memory).
 *
 * Here a colour-format read of a live host zeta packs the host depth/stencil into the guest's D24S8 bytes:
 * guest word (Z24 << 8) | S8, big-endian bytes [Zhi, Zmid, Zlo, S] = decode_texel's s[] = A, R, G, B; then
 * the texture remap exactly like remap_comp (out R,G,B,A = comp 1,2,3,0; op 0 -> 0, op 1 -> 255, else s[sel]).
 * Depth plane: R32_FLOAT_X8X24_TYPELESS, stencil plane: X32_TYPELESS_G8X24_UINT (plane 1) of the zeta
 * resource itself (DEPTH_WRITE -> NON_PIXEL|PIXEL_SHADER_RESOURCE -> DEPTH_WRITE around the pass). The copy is
 * redone on every bind: these reads are a handful of small passes per frame and the zeta may change between
 * them (depth and stencil-only draws, clears, bl_zeta_reuse keeping the resource for a new address). */

#define BL_ZC_SLOTS 8u
#define SRV_BL_ZC_BASE (SRV_BL_VOL_WHITE + 1u)     /* 3 CPU slots per entry: packed copy, depth plane, stencil plane */

typedef struct { ID3D12Resource* tex; u32 w, h, used; } bl_zc_t;
static struct {
    bl_zc_t e[BL_ZC_SLOTS];
    ID3D12DescriptorHeap* rtv_heap;
    u32 rtv_step;
    ID3D12RootSignature* rootsig;
    ID3D12PipelineState* pso;
    int broken;
    u64 packs;
} bl_zc;

static int bl_zeta_color_on(void)
{
    static int on = -1;
    if (on < 0) { const char* e = getenv("LD_ZETA_COLOR"); on = (e && e[0] == '0') ? 0 : 1;
                  fprintf(stderr, "[zeta-color] %s (LD_ZETA_COLOR)\n", on ? "on" : "off"); }
    return on;
}

static int bl_zc_init(void)
{
    if (bl_zc.broken) return 0;
    if (bl_zc.pso) return 1;
    static const char src[] =
        "Texture2D<float> zd : register(t0);\n"
        "Texture2D<uint2> zs : register(t1);\n"
        "cbuffer c : register(b0) { uint remap; };\n"
        "float4 vs(uint id : SV_VertexID) : SV_Position {\n"
        "    float2 t = float2((id << 1) & 2, id & 2);\n"
        "    return float4(t * float2(2, -2) + float2(-1, 1), 0, 1);\n"
        "}\n"
        "uint rc(uint4 s, uint comp) {\n"
        "    uint op = (remap >> (8 + comp * 2)) & 3, sel = (remap >> (comp * 2)) & 3;\n"
        "    return op == 0 ? 0 : op == 1 ? 255 : s[sel];\n"
        "}\n"
        "float4 ps(float4 p : SV_Position) : SV_Target {\n"
        "    int3 q = int3(int2(p.xy), 0);\n"
        "    uint d = (uint)round(saturate(zd.Load(q)) * 16777215.0);\n"
        "    uint st = zs.Load(q).y & 255;\n"
        "    uint4 s = uint4(d >> 16, (d >> 8) & 255, d & 255, st);   /* A, R, G, B of the guest D24S8 word */\n"
        "    return float4(rc(s, 1), rc(s, 2), rc(s, 3), rc(s, 0)) / 255.0;\n"
        "}\n";
    ID3DBlob *vsb = NULL, *psb = NULL, *err = NULL;
    HRESULT hr = D3DCompile(src, sizeof(src) - 1u, "bl_zeta_color", NULL, NULL, "vs", "vs_5_0",
                            D3DCOMPILE_OPTIMIZATION_LEVEL3, 0, &vsb, &err);
    if (err) { err->lpVtbl->Release(err); err = NULL; }
    if (SUCCEEDED(hr))
        hr = D3DCompile(src, sizeof(src) - 1u, "bl_zeta_color", NULL, NULL, "ps", "ps_5_0",
                        D3DCOMPILE_OPTIMIZATION_LEVEL3, 0, &psb, &err);
    if (err) {
        if (FAILED(hr)) fprintf(stderr, "[zeta-color] shader: %s\n", (const char*)err->lpVtbl->GetBufferPointer(err));
        err->lpVtbl->Release(err); err = NULL;
    }
    if (SUCCEEDED(hr)) {
        D3D12_DESCRIPTOR_RANGE range = {0};
        range.RangeType = D3D12_DESCRIPTOR_RANGE_TYPE_SRV;
        range.NumDescriptors = 2;
        D3D12_ROOT_PARAMETER rp[2] = {0};
        rp[0].ParameterType = D3D12_ROOT_PARAMETER_TYPE_32BIT_CONSTANTS;
        rp[0].Constants.Num32BitValues = 1;
        rp[0].ShaderVisibility = D3D12_SHADER_VISIBILITY_PIXEL;
        rp[1].ParameterType = D3D12_ROOT_PARAMETER_TYPE_DESCRIPTOR_TABLE;
        rp[1].DescriptorTable.NumDescriptorRanges = 1;
        rp[1].DescriptorTable.pDescriptorRanges = &range;
        rp[1].ShaderVisibility = D3D12_SHADER_VISIBILITY_PIXEL;
        D3D12_ROOT_SIGNATURE_DESC rsd = {0};
        rsd.NumParameters = 2; rsd.pParameters = rp;
        ID3DBlob* sig = NULL;
        hr = D3D12SerializeRootSignature(&rsd, D3D_ROOT_SIGNATURE_VERSION_1, &sig, &err);
        if (err) { err->lpVtbl->Release(err); err = NULL; }
        if (SUCCEEDED(hr)) {
            hr = g.dev->lpVtbl->CreateRootSignature(g.dev, 0, sig->lpVtbl->GetBufferPointer(sig),
                    sig->lpVtbl->GetBufferSize(sig), &IID_ID3D12RootSignature, (void**)&bl_zc.rootsig);
            sig->lpVtbl->Release(sig);
        }
    }
    if (SUCCEEDED(hr)) {
        D3D12_GRAPHICS_PIPELINE_STATE_DESC pd = {0};
        pd.pRootSignature = bl_zc.rootsig;
        pd.VS.pShaderBytecode = vsb->lpVtbl->GetBufferPointer(vsb);
        pd.VS.BytecodeLength = vsb->lpVtbl->GetBufferSize(vsb);
        pd.PS.pShaderBytecode = psb->lpVtbl->GetBufferPointer(psb);
        pd.PS.BytecodeLength = psb->lpVtbl->GetBufferSize(psb);
        pd.BlendState.RenderTarget[0].RenderTargetWriteMask = D3D12_COLOR_WRITE_ENABLE_ALL;
        pd.SampleMask = 0xFFFFFFFFu;
        pd.RasterizerState.FillMode = D3D12_FILL_MODE_SOLID;
        pd.RasterizerState.CullMode = D3D12_CULL_MODE_NONE;
        pd.PrimitiveTopologyType = D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE;
        pd.NumRenderTargets = 1;
        pd.RTVFormats[0] = DXGI_FORMAT_R8G8B8A8_UNORM;
        pd.SampleDesc.Count = 1;
        hr = g.dev->lpVtbl->CreateGraphicsPipelineState(g.dev, &pd, &IID_ID3D12PipelineState, (void**)&bl_zc.pso);
    }
    if (SUCCEEDED(hr)) {
        D3D12_DESCRIPTOR_HEAP_DESC hd = {0};
        hd.Type = D3D12_DESCRIPTOR_HEAP_TYPE_RTV;
        hd.NumDescriptors = BL_ZC_SLOTS;
        hr = g.dev->lpVtbl->CreateDescriptorHeap(g.dev, &hd, &IID_ID3D12DescriptorHeap, (void**)&bl_zc.rtv_heap);
        bl_zc.rtv_step = g.dev->lpVtbl->GetDescriptorHandleIncrementSize(g.dev, D3D12_DESCRIPTOR_HEAP_TYPE_RTV);
    }
    if (vsb) vsb->lpVtbl->Release(vsb);
    if (psb) psb->lpVtbl->Release(psb);
    if (FAILED(hr) || !bl_zc.pso || !bl_zc.rtv_heap) {
        fprintf(stderr, "[zeta-color] pipeline setup failed hr=0x%08lX: zeta colour reads keep the old path\n",
                (unsigned long)hr);
        bl_zc.broken = 1;
        return 0;
    }
    return 1;
}

/* SRV slot of a packed D24S8 copy of the live zeta that texture t reads as A8R8G8B8, or -1 (old path). */
static int bl_zeta_color(const rsx_dsp_texture* t, u32 current_zslot)
{
    const u32 base = t->format & TEX_FMT_BASE_MASK & ~(u32)TEX_FMT_UNNORM;
    if (base != RSX_TEX_FMT_A8R8G8B8 && base != 0x9Eu /* D8R8G8B8 */) return -1;
    if (!bl_zeta_color_on() || t->dimension != 2u || t->cubemap || !t->width || !t->height) return -1;
    u32 zi = g.n_zdepths;
    for (u32 i = 0; i < g.n_zdepths; i++)
        if (g.zdepths[i].tex && g.zdepths[i].location == t->location && g.zdepths[i].offset == t->offset) {
            zi = i; break;
        }
    if (zi == g.n_zdepths) return -1;
    zdepth_t* z = &g.zdepths[zi];
    if (current_zslot == 1u + zi) return -1;          /* bound as this draw's depth target: leave it alone */
    if (!z->cleared && !z->had_write && !z->draws) return -1;   /* never initialised on the host */
    if (t->width > z->w || t->height > z->h) return -1;
    if (!bl_zc_init()) return -1;
    const u32 w = t->width, h = t->height, remap = t->remap & 0xFFFFu;

    static u32 use_clock;
    u32 k = BL_ZC_SLOTS;
    for (u32 j = 0; j < BL_ZC_SLOTS; j++)
        if (bl_zc.e[j].tex && bl_zc.e[j].w == w && bl_zc.e[j].h == h) { k = j; break; }
    /* An entry is reused by size; the open command list may still read its previous contents, so a
     * same-size entry is only taken if it was not used for another zeta in this draw (k found above is
     * rewritten in-order on the GPU, which is what the draw stream expects). */
    if (k == BL_ZC_SLOTS) {
        k = 0;
        for (u32 j = 1; j < BL_ZC_SLOTS; j++)
            if (!bl_zc.e[j].tex || (bl_zc.e[k].tex && bl_zc.e[j].used < bl_zc.e[k].used)) k = j;
        if (bl_zc.e[k].tex) retire_texture(bl_zc.e[k].tex);
        bl_zc.e[k].tex = NULL;
        D3D12_RESOURCE_DESC rd = {0};
        rd.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
        rd.Width = w; rd.Height = h; rd.DepthOrArraySize = 1; rd.MipLevels = 1;
        rd.Format = DXGI_FORMAT_R8G8B8A8_UNORM; rd.SampleDesc.Count = 1;
        rd.Flags = D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET;
        D3D12_HEAP_PROPERTIES hp = {0}; hp.Type = D3D12_HEAP_TYPE_DEFAULT;
        ID3D12Resource* nt = NULL;
        if (FAILED(g.dev->lpVtbl->CreateCommittedResource(g.dev, &hp, D3D12_HEAP_FLAG_NONE, &rd,
                D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE, NULL, &IID_ID3D12Resource, (void**)&nt)))
            return -1;
        bl_zc.e[k].tex = nt; bl_zc.e[k].w = w; bl_zc.e[k].h = h;
        D3D12_CPU_DESCRIPTOR_HANDLE rtv;
        bl_zc.rtv_heap->lpVtbl->GetCPUDescriptorHandleForHeapStart(bl_zc.rtv_heap, &rtv);
        rtv.ptr += (SIZE_T)k * bl_zc.rtv_step;
        g.dev->lpVtbl->CreateRenderTargetView(g.dev, nt, NULL, rtv);
        srv_write(SRV_BL_ZC_BASE + k * 3u, nt);
    }
    bl_zc_t* e = &bl_zc.e[k];
    e->used = ++use_clock;

    /* depth and stencil plane views of the zeta resource */
    {
        D3D12_SHADER_RESOURCE_VIEW_DESC sd = {0};
        sd.ViewDimension = D3D12_SRV_DIMENSION_TEXTURE2D;
        sd.Shader4ComponentMapping = D3D12_DEFAULT_SHADER_4_COMPONENT_MAPPING;
        sd.Texture2D.MipLevels = 1;
        sd.Format = DXGI_FORMAT_R32_FLOAT_X8X24_TYPELESS;
        sd.Texture2D.PlaneSlice = 0;
        g.dev->lpVtbl->CreateShaderResourceView(g.dev, z->tex, &sd, srv_cpu(SRV_BL_ZC_BASE + k * 3u + 1u));
        sd.Format = DXGI_FORMAT_X32_TYPELESS_G8X24_UINT;
        sd.Texture2D.PlaneSlice = 1;
        g.dev->lpVtbl->CreateShaderResourceView(g.dev, z->tex, &sd, srv_cpu(SRV_BL_ZC_BASE + k * 3u + 2u));
    }
    u32 slots[SRV_TABLE_SIZE];
    for (u32 i = 0; i < SRV_TABLE_SIZE; i++) slots[i] = SRV_WHITE;
    slots[0] = SRV_BL_ZC_BASE + k * 3u + 1u;
    slots[1] = SRV_BL_ZC_BASE + k * 3u + 2u;
    const D3D12_GPU_DESCRIPTOR_HANDLE table = srv_table(slots);
    if (!table.ptr) return -1;

    D3D12_RESOURCE_BARRIER b[2] = {0};
    b[0].Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
    b[0].Transition.pResource = z->tex;
    b[0].Transition.Subresource = D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES;
    b[0].Transition.StateBefore = D3D12_RESOURCE_STATE_DEPTH_WRITE;
    b[0].Transition.StateAfter = D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE;
    b[1].Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
    b[1].Transition.pResource = e->tex;
    b[1].Transition.Subresource = D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES;
    b[1].Transition.StateBefore = D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE;
    b[1].Transition.StateAfter = D3D12_RESOURCE_STATE_RENDER_TARGET;
    g.list->lpVtbl->ResourceBarrier(g.list, 2, b);
    D3D12_CPU_DESCRIPTOR_HANDLE rtv;
    bl_zc.rtv_heap->lpVtbl->GetCPUDescriptorHandleForHeapStart(bl_zc.rtv_heap, &rtv);
    rtv.ptr += (SIZE_T)k * bl_zc.rtv_step;
    g.list->lpVtbl->OMSetRenderTargets(g.list, 1, &rtv, FALSE, NULL);
    ID3D12DescriptorHeap* heaps[] = {g.srv_heap, g.smp_heap};
    g.list->lpVtbl->SetDescriptorHeaps(g.list, 2, heaps);
    g.list->lpVtbl->SetPipelineState(g.list, bl_zc.pso);
    g.list->lpVtbl->SetGraphicsRootSignature(g.list, bl_zc.rootsig);
    g.list->lpVtbl->SetGraphicsRoot32BitConstants(g.list, 0, 1, &remap, 0);
    g.list->lpVtbl->SetGraphicsRootDescriptorTable(g.list, 1, table);
    const D3D12_VIEWPORT vp = {0.0f, 0.0f, (float)w, (float)h, 0.0f, 1.0f};
    const D3D12_RECT sc = {0, 0, (LONG)w, (LONG)h};
    g.list->lpVtbl->RSSetViewports(g.list, 1, &vp);
    g.list->lpVtbl->RSSetScissorRects(g.list, 1, &sc);
    g.list->lpVtbl->IASetPrimitiveTopology(g.list, D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    g.list->lpVtbl->DrawInstanced(g.list, 3, 1, 0, 0);
    b[0].Transition.StateBefore = D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE;
    b[0].Transition.StateAfter = D3D12_RESOURCE_STATE_DEPTH_WRITE;
    b[1].Transition.StateBefore = D3D12_RESOURCE_STATE_RENDER_TARGET;
    b[1].Transition.StateAfter = D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE;
    g.list->lpVtbl->ResourceBarrier(g.list, 2, b);
    if (bl_zc.packs++ < 24 || !(bl_zc.packs & (bl_zc.packs - 1)))
        fprintf(stderr, "[zeta-color] tex %u:0x%08X fmt=0x%02X %ux%u remap=0x%04X <- zeta #%u (%ux%u cleared=%d "
                "had_write=%d draws=%llu) frame=%u packs=%llu\n", t->location, t->offset, t->format, w, h, remap,
                zi, z->w, z->h, z->cleared, z->had_write, (unsigned long long)z->draws, g_ld_frames,
                (unsigned long long)bl_zc.packs);
    return (int)(SRV_BL_ZC_BASE + k * 3u);
}
