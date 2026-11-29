/* Project Blacklist: #included into rsx_live_draw.c (CMakeLists bl_patch_upstream), after surface_window.
 *
 * A texture that aliases a live render target with a DIFFERENT format of the same texel size reads the
 * target's bytes reinterpreted. Blacklist's deferred renderer writes its G-buffer plane 0 (0x0CFB2400,
 * 1137x640, pitch 49152) as an A8R8G8B8 colour target, then the lighting pass samples the same memory as
 * LINEAR | Y16_X16_FLOAT (tex fmt 0xBF): two half floats, view depth in X (cleared to 0x7BD0 = 64000.0, the
 * far plane). Upstream binds the RGBA8 SRV as-is (the alias-hit path compares offset and size, never the
 * format), so the lighting got four UNORM bytes instead of two halves and lit everything below the sky black.
 *
 * Fix: a small conversion pass. The host surface holds guest bytes per texel as R8G8B8A8_UNORM where guest
 * memory (big-endian ARGB word) is A,R,G,B. The shader rebuilds the 32-bit guest word from the four bytes
 * and writes the target format:
 *   Y16_X16_FLOAT: X = LOW half of the word (bytes 2-3), Y = high half, as the name says and as PK2H packs
 *                  (x | y << 16); the clear 0x00007BD0 then puts 64000.0 (far) in X. RPCS3 gets the same by
 *                  swapping the two components of its R16G16 upload. -> R16G16_FLOAT (R = X, G = Y).
 *   X32_FLOAT:     the word as an IEEE float -> R32_FLOAT.
 * Cached per (surface resource, mode), recopied only after the surface was written (swin_wgen, the same
 * write generation surface_window uses). LD_ALIAS_FMT=0 = old behaviour. "[alias-fmt]" logs each new pair. */

#define BL_REINTERP_SLOTS 32u
#define SRV_BL_REINTERP_BASE (SRV_SURF_WIN_BASE + MAX_SURFACES * LD_SWIN_PER)

/* BL_RI_Y16X16F_HI: X = high half instead (LD_ALIAS_FMT_SWAP=1), an A/B switch for the half order. */
enum { BL_RI_Y16X16F = 0, BL_RI_X32F = 1, BL_RI_Y16X16F_HI = 2, BL_RI_MODES = 3 };

typedef struct {
    ID3D12Resource* tex;      /* converted copy (PIXEL_SHADER_RESOURCE between uses) */
    ID3D12Resource* src;      /* surface resource it was made from */
    u32 mode, w, h, wgen, used;
} bl_reinterp_t;

static struct {
    bl_reinterp_t e[BL_REINTERP_SLOTS];
    ID3D12DescriptorHeap* rtv_heap;
    u32 rtv_step;
    ID3D12RootSignature* rootsig;
    ID3D12PipelineState* pso[BL_RI_MODES];
    int broken;
    u64 copies;
} bl_ri;

static int bl_alias_fmt_on(void)
{
    static int on = -1;
    if (on < 0) { const char* e = getenv("LD_ALIAS_FMT"); on = (e && e[0] == '0') ? 0 : 1;
                  fprintf(stderr, "[alias-fmt] %s (LD_ALIAS_FMT)\n", on ? "on" : "off"); }
    return on;
}

static DXGI_FORMAT bl_ri_dxgi(u32 mode) { return mode == BL_RI_X32F ? DXGI_FORMAT_R32_FLOAT : DXGI_FORMAT_R16G16_FLOAT; }
static int bl_alias_fmt_swap(void)
{
    static int on = -1;
    if (on < 0) { const char* e = getenv("LD_ALIAS_FMT_SWAP"); on = (e && e[0] == '1') ? 1 : 0; }
    return on;
}

static D3D12_CPU_DESCRIPTOR_HANDLE bl_ri_rtv(u32 k)
{
    D3D12_CPU_DESCRIPTOR_HANDLE h;
    bl_ri.rtv_heap->lpVtbl->GetCPUDescriptorHandleForHeapStart(bl_ri.rtv_heap, &h);
    h.ptr += (SIZE_T)k * bl_ri.rtv_step;
    return h;
}

static int bl_ri_init(void)
{
    if (bl_ri.broken) return 0;
    if (bl_ri.pso[0]) return 1;
    static const char src[] =
        "Texture2D<float4> s : register(t0);\n"
        "float4 vs(uint id : SV_VertexID) : SV_Position {\n"
        "    float2 t = float2((id << 1) & 2, id & 2);\n"
        "    return float4(t * float2(2, -2) + float2(-1, 1), 0, 1);\n"
        "}\n"
        /* host RGBA = guest bytes A,R,G,B -> big-endian word A<<24 | R<<16 | G<<8 | B */
        "uint word(float4 p) {\n"
        "    uint4 b = (uint4)round(saturate(s.Load(int3(int2(p.xy), 0))) * 255.0);\n"
        "    return (b.a << 24) | (b.r << 16) | (b.g << 8) | b.b;\n"
        "}\n"
        "float4 ps_y16x16f(float4 p : SV_Position) : SV_Target {\n"
        "    uint w = word(p);\n"
        "    return float4(f16tof32(w & 0xFFFF), f16tof32(w >> 16), 0, 1);\n"
        "}\n"
        "float4 ps_y16x16f_hi(float4 p : SV_Position) : SV_Target {\n"
        "    uint w = word(p);\n"
        "    return float4(f16tof32(w >> 16), f16tof32(w & 0xFFFF), 0, 1);\n"
        "}\n"
        "float4 ps_x32f(float4 p : SV_Position) : SV_Target {\n"
        "    return float4(asfloat(word(p)), 0, 0, 1);\n"
        "}\n";
    HRESULT hr = S_OK;
    ID3DBlob *vsb = NULL, *psb[BL_RI_MODES] = {NULL, NULL, NULL}, *err = NULL;
    static const char* const ps_entry[BL_RI_MODES] = {"ps_y16x16f", "ps_x32f", "ps_y16x16f_hi"};
    hr = D3DCompile(src, sizeof(src) - 1u, "bl_alias_reinterp", NULL, NULL, "vs", "vs_5_0",
                    D3DCOMPILE_OPTIMIZATION_LEVEL3, 0, &vsb, &err);
    for (u32 m = 0; SUCCEEDED(hr) && m < BL_RI_MODES; m++) {
        if (err) { err->lpVtbl->Release(err); err = NULL; }
        hr = D3DCompile(src, sizeof(src) - 1u, "bl_alias_reinterp", NULL, NULL, ps_entry[m], "ps_5_0",
                        D3DCOMPILE_OPTIMIZATION_LEVEL3, 0, &psb[m], &err);
    }
    if (err) {
        if (FAILED(hr)) fprintf(stderr, "[alias-fmt] shader: %s\n", (const char*)err->lpVtbl->GetBufferPointer(err));
        err->lpVtbl->Release(err); err = NULL;
    }
    if (SUCCEEDED(hr)) {
        D3D12_DESCRIPTOR_RANGE range = {0};
        range.RangeType = D3D12_DESCRIPTOR_RANGE_TYPE_SRV;
        range.NumDescriptors = 1;
        D3D12_ROOT_PARAMETER rp = {0};
        rp.ParameterType = D3D12_ROOT_PARAMETER_TYPE_DESCRIPTOR_TABLE;
        rp.DescriptorTable.NumDescriptorRanges = 1;
        rp.DescriptorTable.pDescriptorRanges = &range;
        rp.ShaderVisibility = D3D12_SHADER_VISIBILITY_PIXEL;
        D3D12_ROOT_SIGNATURE_DESC rsd = {0};
        rsd.NumParameters = 1; rsd.pParameters = &rp;
        ID3DBlob* sig = NULL;
        hr = D3D12SerializeRootSignature(&rsd, D3D_ROOT_SIGNATURE_VERSION_1, &sig, &err);
        if (err) { err->lpVtbl->Release(err); err = NULL; }
        if (SUCCEEDED(hr)) {
            hr = g.dev->lpVtbl->CreateRootSignature(g.dev, 0, sig->lpVtbl->GetBufferPointer(sig),
                    sig->lpVtbl->GetBufferSize(sig), &IID_ID3D12RootSignature, (void**)&bl_ri.rootsig);
            sig->lpVtbl->Release(sig);
        }
    }
    for (u32 m = 0; SUCCEEDED(hr) && m < BL_RI_MODES; m++) {
        D3D12_GRAPHICS_PIPELINE_STATE_DESC pd = {0};
        pd.pRootSignature = bl_ri.rootsig;
        pd.VS.pShaderBytecode = vsb->lpVtbl->GetBufferPointer(vsb);
        pd.VS.BytecodeLength = vsb->lpVtbl->GetBufferSize(vsb);
        pd.PS.pShaderBytecode = psb[m]->lpVtbl->GetBufferPointer(psb[m]);
        pd.PS.BytecodeLength = psb[m]->lpVtbl->GetBufferSize(psb[m]);
        pd.BlendState.RenderTarget[0].RenderTargetWriteMask = D3D12_COLOR_WRITE_ENABLE_ALL;
        pd.SampleMask = 0xFFFFFFFFu;
        pd.RasterizerState.FillMode = D3D12_FILL_MODE_SOLID;
        pd.RasterizerState.CullMode = D3D12_CULL_MODE_NONE;
        pd.PrimitiveTopologyType = D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE;
        pd.NumRenderTargets = 1;
        pd.RTVFormats[0] = bl_ri_dxgi(m);
        pd.SampleDesc.Count = 1;
        hr = g.dev->lpVtbl->CreateGraphicsPipelineState(g.dev, &pd, &IID_ID3D12PipelineState,
                                                        (void**)&bl_ri.pso[m]);
    }
    if (SUCCEEDED(hr)) {
        D3D12_DESCRIPTOR_HEAP_DESC hd = {0};
        hd.Type = D3D12_DESCRIPTOR_HEAP_TYPE_RTV;
        hd.NumDescriptors = BL_REINTERP_SLOTS;
        hr = g.dev->lpVtbl->CreateDescriptorHeap(g.dev, &hd, &IID_ID3D12DescriptorHeap, (void**)&bl_ri.rtv_heap);
        bl_ri.rtv_step = g.dev->lpVtbl->GetDescriptorHandleIncrementSize(g.dev, D3D12_DESCRIPTOR_HEAP_TYPE_RTV);
    }
    if (vsb) vsb->lpVtbl->Release(vsb);
    for (u32 m = 0; m < BL_RI_MODES; m++) if (psb[m]) psb[m]->lpVtbl->Release(psb[m]);
    if (FAILED(hr) || !bl_ri.pso[BL_RI_MODES - 1] || !bl_ri.rtv_heap) {
        fprintf(stderr, "[alias-fmt] pipeline setup failed hr=0x%08lX: format aliases bind the raw surface\n",
                (unsigned long)hr);
        bl_ri.broken = 1;
        return 0;
    }
    return 1;
}

/* SRV slot of the reinterpreted copy of surface si as texture t, or -1 (not a case this handles). */
static int bl_alias_reinterp(u32 si, const rsx_dsp_texture* t)
{
    surface_t* s = &g.surfaces[si];
    if (!s->tex || s->fmt != DXGI_FORMAT_R8G8B8A8_UNORM || !bl_alias_fmt_on()) return -1;
    u32 mode;
    switch (t->format & TEX_FMT_BASE_MASK) {
    case RSX_TEX_FMT_Y16X16_FLOAT: mode = bl_alias_fmt_swap() ? BL_RI_Y16X16F_HI : BL_RI_Y16X16F; break;
    case RSX_TEX_FMT_X32_FLOAT:    mode = BL_RI_X32F; break;
    default: return -1;
    }
    /* Same texel walk only: a 2D texture with the surface's size; pitch equal when both are known. */
    if (t->dimension != 2u || t->cubemap || t->width != s->w || t->height != s->h) return -1;
    if (t->pitch && s->pitch && t->pitch != s->pitch) return -1;
    if (!bl_ri_init()) return -1;

    static u32 use_clock;
    u32 k = BL_REINTERP_SLOTS;
    for (u32 j = 0; j < BL_REINTERP_SLOTS; j++)
        if (bl_ri.e[j].tex && bl_ri.e[j].src == s->tex && bl_ri.e[j].mode == mode &&
            bl_ri.e[j].w == s->w && bl_ri.e[j].h == s->h) { k = j; break; }
    if (k == BL_REINTERP_SLOTS) {
        k = 0;
        for (u32 j = 1; j < BL_REINTERP_SLOTS; j++)
            if (!bl_ri.e[j].tex || (bl_ri.e[k].tex && bl_ri.e[j].used < bl_ri.e[k].used)) k = j;
        bl_reinterp_t* e = &bl_ri.e[k];
        if (e->tex) retire_texture(e->tex);   /* the open command list may still read it */
        e->tex = NULL;
        D3D12_RESOURCE_DESC rd = {0};
        rd.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
        rd.Width = s->w; rd.Height = s->h; rd.DepthOrArraySize = 1; rd.MipLevels = 1;
        rd.Format = bl_ri_dxgi(mode);
        rd.SampleDesc.Count = 1;
        rd.Layout = D3D12_TEXTURE_LAYOUT_UNKNOWN;
        rd.Flags = D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET;
        D3D12_HEAP_PROPERTIES hp = {0};
        hp.Type = D3D12_HEAP_TYPE_DEFAULT;
        ID3D12Resource* nt = NULL;
        if (FAILED(g.dev->lpVtbl->CreateCommittedResource(g.dev, &hp, D3D12_HEAP_FLAG_NONE, &rd,
                D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE, NULL, &IID_ID3D12Resource, (void**)&nt))) {
            static u32 n_fail;
            if (n_fail++ < 8) fprintf(stderr, "[alias-fmt] create failed %ux%u mode %u\n", s->w, s->h, mode);
            return -1;
        }
        e->tex = nt; e->src = s->tex; e->mode = mode; e->w = s->w; e->h = s->h;
        e->wgen = s->swin_wgen - 1u;
        g.dev->lpVtbl->CreateRenderTargetView(g.dev, nt, NULL, bl_ri_rtv(k));
        srv_write(SRV_BL_REINTERP_BASE + k, nt);
        static u32 n_log;
        if (n_log++ < 32)
            fprintf(stderr, "[alias-fmt] tex %u:0x%08X fmt=0x%02X %ux%u pitch=%u on surface[%u] RGBA8 pitch=%u -> %s "
                    "(entry %u)\n", t->location, t->offset, t->format, t->width, t->height, t->pitch, si, s->pitch,
                    mode == BL_RI_X32F ? "R32_FLOAT" : mode == BL_RI_Y16X16F_HI ? "R16G16_FLOAT X=high" : "R16G16_FLOAT X=low", k);
    }
    bl_reinterp_t* e = &bl_ri.e[k];
    e->used = ++use_clock;
    if (e->wgen != s->swin_wgen) {
        u32 slots[SRV_TABLE_SIZE];
        for (u32 i = 0; i < SRV_TABLE_SIZE; i++) slots[i] = SRV_WHITE;
        slots[0] = SRV_SURFACE_BASE + si;
        const D3D12_GPU_DESCRIPTOR_HANDLE table = srv_table(slots);
        if (!table.ptr) return -1;
        D3D12_RESOURCE_BARRIER b[2] = {0};
        b[0].Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
        b[0].Transition.pResource = s->tex;
        b[0].Transition.Subresource = D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES;
        b[0].Transition.StateBefore = D3D12_RESOURCE_STATE_RENDER_TARGET;
        b[0].Transition.StateAfter = D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE;
        b[1].Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
        b[1].Transition.pResource = e->tex;
        b[1].Transition.Subresource = D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES;
        b[1].Transition.StateBefore = D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE;
        b[1].Transition.StateAfter = D3D12_RESOURCE_STATE_RENDER_TARGET;
        g.list->lpVtbl->ResourceBarrier(g.list, 2, b);
        const D3D12_CPU_DESCRIPTOR_HANDLE rtv = bl_ri_rtv(k);
        g.list->lpVtbl->OMSetRenderTargets(g.list, 1, &rtv, FALSE, NULL);
        ID3D12DescriptorHeap* heaps[] = {g.srv_heap, g.smp_heap};
        g.list->lpVtbl->SetDescriptorHeaps(g.list, 2, heaps);
        g.list->lpVtbl->SetPipelineState(g.list, bl_ri.pso[mode]);
        g.list->lpVtbl->SetGraphicsRootSignature(g.list, bl_ri.rootsig);
        g.list->lpVtbl->SetGraphicsRootDescriptorTable(g.list, 0, table);
        const D3D12_VIEWPORT vp = {0.0f, 0.0f, (float)s->w, (float)s->h, 0.0f, 1.0f};
        const D3D12_RECT sc = {0, 0, (LONG)s->w, (LONG)s->h};
        g.list->lpVtbl->RSSetViewports(g.list, 1, &vp);
        g.list->lpVtbl->RSSetScissorRects(g.list, 1, &sc);
        g.list->lpVtbl->IASetPrimitiveTopology(g.list, D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
        g.list->lpVtbl->DrawInstanced(g.list, 3, 1, 0, 0);
        b[0].Transition.StateBefore = D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE;
        b[0].Transition.StateAfter = D3D12_RESOURCE_STATE_RENDER_TARGET;
        b[1].Transition.StateBefore = D3D12_RESOURCE_STATE_RENDER_TARGET;
        b[1].Transition.StateAfter = D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE;
        g.list->lpVtbl->ResourceBarrier(g.list, 2, b);
        e->wgen = s->swin_wgen;
        if ((++bl_ri.copies & 0x3FFFu) == 1u)
            fprintf(stderr, "[alias-fmt] conversions=%llu frame=%u\n", (unsigned long long)bl_ri.copies, g_ld_frames);
    }
    return (int)(SRV_BL_REINTERP_BASE + k);
}
