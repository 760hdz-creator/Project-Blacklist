/*
 * Project Blacklist: live-draw runtime part of the FP pixel tracer (tools/fp_trace/README.md).
 * Included into the patched rsx_live_draw.c right before build_pso (CMakeLists.txt).
 *
 * BLACKLIST_FP_TRACE=<legacy PSO key hex>:<from frame>:<x>:<y>
 *   The first draw at or after <from frame> whose draw-CSV key (live_legacy_pso_key) is <key> is drawn
 *   once with a traced pixel shader: the same fragment program re-translated with BL_FP_TRACE forced
 *   on (g_bl_fp_trace_force, this thread only), compiled on a 256 MB-stack worker (fxc overflowed 1 MB
 *   on traced shaders; a traced compile takes minutes) while the game keeps drawing with the normal PSO.
 *   The traced PSO uses a copy of rootsig_x plus a pixel-visible root UAV at u7 (parameter 5). The
 *   trace is read back synchronously after that one draw and written to
 *   out/fp_trace/f<frame>_<key>_<x>_<y>.bin with .ucode / .ctrl / .hlsl beside it, for
 *   `fp_trace.py replay <bin> <ucode>` (the .ctrl sidecar is read automatically).
 * <x>,<y> are D3D raster coordinates of the draw's target (input.position.xy), i.e. on the scaled
 * sample grid, not guest pixels; the [fp-trace] log line prints the target size and AA scale.
 * Selecting by key + frame, not by draw index: draw order and camera differ between runs. A draw that
 * does not cover <x>,<y> (0 invocations) re-arms the trace for the next draw with the key (64 max).
 * Unset (default): no effect, the PSO cache and every draw are untouched.
 */

extern __declspec(thread) int g_bl_fp_trace_force;   /* bl_fp_trace.inc (fragment decompiler) */
static int g_bl_trace_mode;                          /* get_pso/build_pso: building the traced PSO */
static ID3D12PipelineState* get_pso(const rsx_vertex_layout_plan* masked_layout, int packed_payload);

enum { BL_FPTR_IDLE, BL_FPTR_COMPILING, BL_FPTR_READY, BL_FPTR_FAILED };
enum { BL_FPTR_INVOCATIONS = 4, BL_FPTR_STEPS = 1024, BL_FPTR_STEP_BYTES = 1584,
       BL_FPTR_INV_BYTES = 4384 + BL_FPTR_STEPS * BL_FPTR_STEP_BYTES, BL_FPTR_MAX_MISSES = 64 };

static struct {
    int parsed, armed, done, active;
    u64 key; u32 from, x, y;
    volatile LONG state;
    char* hlsl; u32 hlsl_len;        /* traced PS HLSL handed to the worker */
    ID3DBlob* blob;                  /* worker result */
    char err[1024];
    ID3D12RootSignature* rootsig;
    ID3D12PipelineState* pso;        /* traced PSO, built once the blob is ready */
    ID3D12Resource *gpu, *up, *rb;
    u32 bytes, misses;
    u8* ucode; u32 ucode_size; u32 ctrl;
} g_bl_fptr;

static int bl_fptr_armed(void)
{
    if (!g_bl_fptr.parsed) {
        g_bl_fptr.parsed = 1;
        const char* e = getenv("BLACKLIST_FP_TRACE");
        unsigned long long k = 0; unsigned f = 0, x = 0, y = 0;
        if (e && sscanf(e, "%llx:%u:%u:%u", &k, &f, &x, &y) == 4 && k) {
            g_bl_fptr.armed = 1;
            g_bl_fptr.key = k; g_bl_fptr.from = f; g_bl_fptr.x = x; g_bl_fptr.y = y;
            fprintf(stderr, "[fp-trace] armed: key %016llx from frame %u pixel %u,%u\n", k, f, x, y);
        } else if (e) {
            fprintf(stderr, "[fp-trace] BLACKLIST_FP_TRACE=%s ignored (want <key hex>:<frame>:<x>:<y>)\n", e);
        }
    }
    return g_bl_fptr.armed && !g_bl_fptr.done;
}

static DWORD WINAPI bl_fptr_worker(LPVOID unused)
{
    (void)unused;
    const DWORD t0 = GetTickCount();
    ID3DBlob* err = NULL;
    /* Same flags as the live compile (0), so the traced codegen stays close to the untraced shader. */
    HRESULT hr = D3DCompile(g_bl_fptr.hlsl, g_bl_fptr.hlsl_len, "xps_trace", NULL, NULL, "main",
                            "ps_5_0", 0, 0, &g_bl_fptr.blob, &err);
    if (err) {
        snprintf(g_bl_fptr.err, sizeof g_bl_fptr.err, "%.1000s", (const char*)err->lpVtbl->GetBufferPointer(err));
        err->lpVtbl->Release(err);
    }
    fprintf(stderr, "[fp-trace] traced PS compile %s in %lu ms%s%s\n", SUCCEEDED(hr) ? "done" : "FAILED",
            (unsigned long)(GetTickCount() - t0), FAILED(hr) ? ": " : "", FAILED(hr) ? g_bl_fptr.err : "");
    InterlockedExchange(&g_bl_fptr.state, SUCCEEDED(hr) ? BL_FPTR_READY : BL_FPTR_FAILED);
    return 0;
}

/* build_pso's pixel D3DCompile. Outside trace mode it is the original call. In trace mode it starts
 * the worker on first use and fails (E_PENDING) until the blob is ready, so the caller keeps the
 * normal PSO for that draw. */
static HRESULT bl_fptr_compile_ps(const char* hlsl, u32 len, ID3DBlob** ps, ID3DBlob** err)
{
    if (!g_bl_trace_mode)
        return D3DCompile(hlsl, len, "xps", NULL, NULL, "main", "ps_5_0", 0, 0, ps, err);
    switch (g_bl_fptr.state) {
    case BL_FPTR_IDLE: {
        if (!strstr(hlsl, "RWByteAddressBuffer _bl_trace")) {
            fprintf(stderr, "[fp-trace] the re-translated PS has no trace buffer (translation failed?)\n");
            g_bl_fptr.state = BL_FPTR_FAILED;
            return E_FAIL;
        }
        free(g_bl_fptr.hlsl);
        g_bl_fptr.hlsl = (char*)malloc(len + 1u);
        if (!g_bl_fptr.hlsl) { g_bl_fptr.state = BL_FPTR_FAILED; return E_OUTOFMEMORY; }
        memcpy(g_bl_fptr.hlsl, hlsl, len); g_bl_fptr.hlsl[len] = 0; g_bl_fptr.hlsl_len = len;
        g_bl_fptr.state = BL_FPTR_COMPILING;
        HANDLE t = CreateThread(NULL, 256u << 20, bl_fptr_worker, NULL, STACK_SIZE_PARAM_IS_A_RESERVATION, NULL);
        if (!t) { g_bl_fptr.state = BL_FPTR_FAILED; return E_FAIL; }
        CloseHandle(t);
        fprintf(stderr, "[fp-trace] frame %u: traced PS (%u bytes HLSL) compiling on a worker; normal PSO "
                        "until it is ready\n", g_ld_frames, len);
        return E_PENDING;
    }
    case BL_FPTR_READY:
        if (len == g_bl_fptr.hlsl_len && !memcmp(hlsl, g_bl_fptr.hlsl, len)) {
            g_bl_fptr.blob->lpVtbl->AddRef(g_bl_fptr.blob);
            *ps = g_bl_fptr.blob;
            return S_OK;
        }
        fprintf(stderr, "[fp-trace] the re-translated PS changed since the compile started (constants "
                        "inlined?): giving up\n");
        g_bl_fptr.state = BL_FPTR_FAILED;
        return E_FAIL;
    default:
        return E_PENDING;
    }
}

static ID3D12RootSignature* bl_fptr_rootsig(void)
{
    if (g_bl_fptr.rootsig) return g_bl_fptr.rootsig;
    /* make_root_signature's five parameters, unchanged, plus parameter 5 = root UAV u7 (space 0). */
    D3D12_DESCRIPTOR_RANGE xrange = {0};
    xrange.RangeType = D3D12_DESCRIPTOR_RANGE_TYPE_SRV;
    xrange.NumDescriptors = SRV_TABLE_SIZE;
    D3D12_DESCRIPTOR_RANGE srange = {0};
    srange.RangeType = D3D12_DESCRIPTOR_RANGE_TYPE_SAMPLER;
    srange.NumDescriptors = SMP_TABLE_SIZE;
    D3D12_DESCRIPTOR_RANGE vrange = {0};
    vrange.RangeType = D3D12_DESCRIPTOR_RANGE_TYPE_SRV;
    vrange.NumDescriptors = RSX_DSP_NUM_VERTEX_TEXTURES;
    vrange.BaseShaderRegister = 16;
    D3D12_ROOT_PARAMETER xp[6] = {0};
    xp[0].ParameterType = D3D12_ROOT_PARAMETER_TYPE_CBV;
    xp[0].Descriptor.ShaderRegister = 0;
    xp[0].ShaderVisibility = D3D12_SHADER_VISIBILITY_VERTEX;
    xp[1].ParameterType = D3D12_ROOT_PARAMETER_TYPE_DESCRIPTOR_TABLE;
    xp[1].DescriptorTable.NumDescriptorRanges = 1;
    xp[1].DescriptorTable.pDescriptorRanges = &xrange;
    xp[1].ShaderVisibility = D3D12_SHADER_VISIBILITY_PIXEL;
    xp[2].ParameterType = D3D12_ROOT_PARAMETER_TYPE_DESCRIPTOR_TABLE;
    xp[2].DescriptorTable.NumDescriptorRanges = 1;
    xp[2].DescriptorTable.pDescriptorRanges = &srange;
    xp[2].ShaderVisibility = D3D12_SHADER_VISIBILITY_PIXEL;
    xp[3].ParameterType = D3D12_ROOT_PARAMETER_TYPE_DESCRIPTOR_TABLE;
    xp[3].DescriptorTable.NumDescriptorRanges = 1;
    xp[3].DescriptorTable.pDescriptorRanges = &vrange;
    xp[3].ShaderVisibility = D3D12_SHADER_VISIBILITY_VERTEX;
    xp[4].ParameterType = D3D12_ROOT_PARAMETER_TYPE_CBV;
    xp[4].Descriptor.ShaderRegister = 1;
    xp[4].ShaderVisibility = D3D12_SHADER_VISIBILITY_PIXEL;
    xp[5].ParameterType = D3D12_ROOT_PARAMETER_TYPE_UAV;
    xp[5].Descriptor.ShaderRegister = 7;
    xp[5].ShaderVisibility = D3D12_SHADER_VISIBILITY_PIXEL;
    D3D12_STATIC_SAMPLER_DESC vsmp[RSX_DSP_NUM_VERTEX_TEXTURES] = {0};
    for (u32 i = 0; i < RSX_DSP_NUM_VERTEX_TEXTURES; i++) {
        vsmp[i].Filter = D3D12_FILTER_MIN_MAG_MIP_POINT;
        vsmp[i].AddressU = D3D12_TEXTURE_ADDRESS_MODE_CLAMP;
        vsmp[i].AddressV = D3D12_TEXTURE_ADDRESS_MODE_CLAMP;
        vsmp[i].AddressW = D3D12_TEXTURE_ADDRESS_MODE_CLAMP;
        vsmp[i].MaxLOD = D3D12_FLOAT32_MAX;
        vsmp[i].ShaderRegister = i;
        vsmp[i].ShaderVisibility = D3D12_SHADER_VISIBILITY_VERTEX;
    }
    D3D12_ROOT_SIGNATURE_DESC rsd = {0};
    rsd.NumParameters = 6; rsd.pParameters = xp;
    rsd.NumStaticSamplers = RSX_DSP_NUM_VERTEX_TEXTURES;
    rsd.pStaticSamplers = vsmp;
    rsd.Flags = D3D12_ROOT_SIGNATURE_FLAG_ALLOW_INPUT_ASSEMBLER_INPUT_LAYOUT;
    ID3DBlob* sig = NULL; ID3DBlob* err = NULL;
    if (FAILED(D3D12SerializeRootSignature(&rsd, D3D_ROOT_SIGNATURE_VERSION_1, &sig, &err))) {
        fprintf(stderr, "[fp-trace] root signature: %s\n",
                err ? (const char*)err->lpVtbl->GetBufferPointer(err) : "serialize failed");
        if (err) err->lpVtbl->Release(err);
        return NULL;
    }
    if (FAILED(g.dev->lpVtbl->CreateRootSignature(g.dev, 0, sig->lpVtbl->GetBufferPointer(sig),
            sig->lpVtbl->GetBufferSize(sig), &IID_ID3D12RootSignature, (void**)&g_bl_fptr.rootsig)))
        g_bl_fptr.rootsig = NULL;
    sig->lpVtbl->Release(sig);
    return g_bl_fptr.rootsig;
}

static ID3D12Resource* bl_fptr_buffer(D3D12_HEAP_TYPE type, D3D12_RESOURCE_STATES state, D3D12_RESOURCE_FLAGS flags)
{
    D3D12_HEAP_PROPERTIES hp = {0}; hp.Type = type;
    D3D12_RESOURCE_DESC bd = {0};
    bd.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER; bd.Width = g_bl_fptr.bytes;
    bd.Height = 1; bd.DepthOrArraySize = 1; bd.MipLevels = 1;
    bd.Format = DXGI_FORMAT_UNKNOWN; bd.SampleDesc.Count = 1;
    bd.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR; bd.Flags = flags;
    ID3D12Resource* r = NULL;
    if (FAILED(g.dev->lpVtbl->CreateCommittedResource(g.dev, &hp, D3D12_HEAP_FLAG_NONE, &bd, state, NULL,
            &IID_ID3D12Resource, (void**)&r)))
        return NULL;
    return r;
}

/* After the normal get_pso succeeded: the traced PSO when this draw is the target and it is ready,
 * else NULL (the draw keeps the normal PSO). */
static ID3D12PipelineState* bl_fptr_select(const rsx_vertex_layout_plan* masked_layout, int packed_payload)
{
    g_bl_fptr.active = 0;
    if (!bl_fptr_armed() || g_ld_frames < g_bl_fptr.from) return NULL;
    if (g_bl_fptr.state == BL_FPTR_FAILED) { g_bl_fptr.done = 1; return NULL; }
    if (g_bl_fptr.state == BL_FPTR_COMPILING) return NULL;
    if (live_legacy_pso_key() != g_bl_fptr.key) {
        /* Or the FP's own bytes: fnv1a64 of the fragment program ucode (fp_trace.py ucode-key). The
         * legacy key also hashes the whole render_state_t, which env switches and patches change. */
        u32 loc = 0;
        const u32 off = rsx_dsp_fragment_program(&g.rsx, &loc);
        const u8* uc = guest_ptr(loc, off, 16);
        const u32 size = uc ? rsx_fp_program_size(uc, 0x10000) : 0;
        uc = size ? guest_ptr(loc, off, size) : NULL;
        /* ... or its structural hash (rsx_fp_structural_hash: opcodes without the inline constants,
         * which the game rewrites between frames, so the byte hash only matches some frames). */
        if (!uc || (fnv1a(uc, size, 1469598103934665603ull) != g_bl_fptr.key &&
                    rsx_fp_structural_hash(uc, size, 1469598103934665603ull) != g_bl_fptr.key))
            return NULL;
    }
    { static int seen; if (!seen++) fprintf(stderr, "[fp-trace] key first seen at frame %u\n", g_ld_frames); }
    if (!g_bl_fptr.pso) {
        if (!bl_fptr_rootsig()) { g_bl_fptr.done = 1; return NULL; }
        g_bl_trace_mode = 1; g_bl_fp_trace_force = 1;
        ID3D12PipelineState* tp = get_pso(masked_layout, packed_payload);
        g_bl_trace_mode = 0; g_bl_fp_trace_force = 0;
        (void)get_pso(masked_layout, packed_payload);   /* cache hit: restore the normal draw's PSO globals */
        if (!tp) {
            if (g_bl_fptr.state == BL_FPTR_READY) {
                fprintf(stderr, "[fp-trace] traced PSO creation failed: giving up\n");
                g_bl_fptr.done = 1;
            }
            return NULL;
        }
        g_bl_fptr.pso = tp;
        /* The program this PSO translates, for the replay sidecars. */
        u32 loc = 0;
        const u32 off = rsx_dsp_fragment_program(&g.rsx, &loc);
        const u8* uc = guest_ptr(loc, off, 16);
        const u32 size = uc ? rsx_fp_program_size(uc, 0x10000) : 0;
        uc = size ? guest_ptr(loc, off, size) : NULL;
        if (uc && (g_bl_fptr.ucode = (u8*)malloc(size)) != NULL) {
            memcpy(g_bl_fptr.ucode, uc, size); g_bl_fptr.ucode_size = size;
        }
        g_bl_fptr.ctrl = rsx_dsp_shader_control(&g.rsx);
    }
    g_bl_fptr.bytes = 64u + BL_FPTR_INVOCATIONS * BL_FPTR_INV_BYTES;
    if (!g_bl_fptr.gpu) {
        g_bl_fptr.gpu = bl_fptr_buffer(D3D12_HEAP_TYPE_DEFAULT, D3D12_RESOURCE_STATE_COPY_DEST,
                                       D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS);
        g_bl_fptr.up = bl_fptr_buffer(D3D12_HEAP_TYPE_UPLOAD, D3D12_RESOURCE_STATE_GENERIC_READ,
                                      D3D12_RESOURCE_FLAG_NONE);
        g_bl_fptr.rb = bl_fptr_buffer(D3D12_HEAP_TYPE_READBACK, D3D12_RESOURCE_STATE_COPY_DEST,
                                      D3D12_RESOURCE_FLAG_NONE);
    }
    if (!g_bl_fptr.gpu || !g_bl_fptr.up || !g_bl_fptr.rb) {
        fprintf(stderr, "[fp-trace] trace buffers unavailable: giving up\n");
        g_bl_fptr.done = 1;
        return NULL;
    }
    g_bl_fptr.active = 1;
    return g_bl_fptr.pso;
}

/* Replaces the draw's SetGraphicsRootSignature(rootsig_x): the trace root signature, a zeroed trace
 * buffer with the BLFT v2 header (same words as fp_harness), bound at parameter 5. */
static void bl_fptr_bind_root(void)
{
    if (!g_bl_fptr.active) {
        g.list->lpVtbl->SetGraphicsRootSignature(g.list, g.rootsig_x);
        return;
    }
    const u32 header[16] = {0x54464C42u, 2u, g_bl_fptr.x, g_bl_fptr.y, 0u, BL_FPTR_INVOCATIONS,
                            BL_FPTR_STEPS, BL_FPTR_STEP_BYTES, BL_FPTR_INV_BYTES};
    void* mp = NULL; D3D12_RANGE none = {0, 0};
    if (FAILED(g_bl_fptr.up->lpVtbl->Map(g_bl_fptr.up, 0, &none, &mp))) {
        fprintf(stderr, "[fp-trace] upload map failed: the trace header will be garbage\n");
        mp = NULL;
    }
    if (mp) {
        memset(mp, 0, g_bl_fptr.bytes);
        memcpy(mp, header, sizeof header);
        g_bl_fptr.up->lpVtbl->Unmap(g_bl_fptr.up, 0, NULL);
    }
    g.list->lpVtbl->CopyBufferRegion(g.list, g_bl_fptr.gpu, 0, g_bl_fptr.up, 0, g_bl_fptr.bytes);
    D3D12_RESOURCE_BARRIER b = {0};
    b.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
    b.Transition.pResource = g_bl_fptr.gpu;
    b.Transition.Subresource = D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES;
    b.Transition.StateBefore = D3D12_RESOURCE_STATE_COPY_DEST;
    b.Transition.StateAfter = D3D12_RESOURCE_STATE_UNORDERED_ACCESS;
    g.list->lpVtbl->ResourceBarrier(g.list, 1, &b);
    g.list->lpVtbl->SetGraphicsRootSignature(g.list, g_bl_fptr.rootsig);
    g.list->lpVtbl->SetGraphicsRootUnorderedAccessView(g.list, 5,
        g_bl_fptr.gpu->lpVtbl->GetGPUVirtualAddress(g_bl_fptr.gpu));
}

static void bl_fptr_write(const char* stem, const char* ext, const void* data, size_t n, int text)
{
    char fn[MAX_PATH];
    snprintf(fn, sizeof fn, "%s%s", stem, ext);
    FILE* f = fopen(fn, text ? "w" : "wb");
    if (f) { fwrite(data, 1, n, f); fclose(f); }
}

/* After the traced draw: copy the buffer back (one synchronous flush, once per run) and write files. */
static void bl_fptr_after_draw(u32 target)
{
    if (!g_bl_fptr.active) return;
    g_bl_fptr.active = 0;
    g_bl_fptr.done = 1;
    D3D12_RESOURCE_BARRIER b[2] = {0};
    b[0].Type = D3D12_RESOURCE_BARRIER_TYPE_UAV;
    b[0].UAV.pResource = g_bl_fptr.gpu;
    b[1].Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
    b[1].Transition.pResource = g_bl_fptr.gpu;
    b[1].Transition.Subresource = D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES;
    b[1].Transition.StateBefore = D3D12_RESOURCE_STATE_UNORDERED_ACCESS;
    b[1].Transition.StateAfter = D3D12_RESOURCE_STATE_COPY_SOURCE;
    g.list->lpVtbl->ResourceBarrier(g.list, 2, b);
    g.list->lpVtbl->CopyBufferRegion(g.list, g_bl_fptr.rb, 0, g_bl_fptr.gpu, 0, g_bl_fptr.bytes);
    ld_flush(LD_FLUSH_READBACK);

    /* Several draws share one key (terrain pieces), and the first one at <from frame> often does not
     * cover the pixel. A miss re-arms the trace for the next draw with the key, up to
     * BL_FPTR_MAX_MISSES, and writes no files; the run log names the frame of each miss. */
    {
        void* mp0 = NULL; D3D12_RANGE r0 = {0, 64}, none0 = {0, 0};
        u32 inv0 = 1;
        if (SUCCEEDED(g_bl_fptr.rb->lpVtbl->Map(g_bl_fptr.rb, 0, &r0, &mp0))) {
            inv0 = ((const u32*)mp0)[4];
            g_bl_fptr.rb->lpVtbl->Unmap(g_bl_fptr.rb, 0, &none0);
        }
        if (!inv0 && ++g_bl_fptr.misses < BL_FPTR_MAX_MISSES) {
            g_bl_fptr.done = 0;
            if (g_bl_fptr.misses <= 4 || (g_bl_fptr.misses % 16) == 0)
                fprintf(stderr, "[fp-trace] frame %u: draw missed pixel %u,%u (miss %u), re-armed for the next "
                                "draw with the key\n", g_ld_frames, g_bl_fptr.x, g_bl_fptr.y, g_bl_fptr.misses);
            return;
        }
    }

    CreateDirectoryA("out", NULL);
    CreateDirectoryA("out/fp_trace", NULL);
    char stem[MAX_PATH];
    snprintf(stem, sizeof stem, "out/fp_trace/f%u_%016llx_%u_%u", g_ld_frames,
             (unsigned long long)g_bl_fptr.key, g_bl_fptr.x, g_bl_fptr.y);
    void* mp = NULL; D3D12_RANGE all = {0, g_bl_fptr.bytes}, none = {0, 0};
    u32 inv = 0, steps = 0, exported = 0;
    if (SUCCEEDED(g_bl_fptr.rb->lpVtbl->Map(g_bl_fptr.rb, 0, &all, &mp))) {
        const u32* w = (const u32*)mp;
        inv = w[4];
        steps = w[16];          /* invocation 0: steps written */
        exported = w[20];       /* invocation 0 outcome: exports mask */
        bl_fptr_write(stem, ".bin", mp, g_bl_fptr.bytes, 0);
        g_bl_fptr.rb->lpVtbl->Unmap(g_bl_fptr.rb, 0, &none);
    }
    if (g_bl_fptr.ucode) bl_fptr_write(stem, ".ucode", g_bl_fptr.ucode, g_bl_fptr.ucode_size, 0);
    { char c[32]; const int n = snprintf(c, sizeof c, "0x%X\n", g_bl_fptr.ctrl); bl_fptr_write(stem, ".ctrl", c, (size_t)n, 1); }
    if (g_bl_fptr.hlsl) bl_fptr_write(stem, ".hlsl", g_bl_fptr.hlsl, g_bl_fptr.hlsl_len, 1);
    /* Ground truth for the same frame and draw: the target right after the traced draw (RGB8 PPM;
     * fp16 targets go through ld_dump_texel_rgb). Pick black pixels to trace from this image. */
    if (target < g.n_surfaces) {
        char ppm[MAX_PATH];
        snprintf(ppm, sizeof ppm, "%s.after.ppm", stem);
        ld_dump_surface_ppm(ppm, &g.surfaces[target]);
    }
    rsx_dsp_surface sf;
    rsx_dsp_get_surface(&g.rsx, &sf);
    const u32 tw = target < g.n_surfaces ? g.surfaces[target].w : 0;
    const u32 th = target < g.n_surfaces ? g.surfaces[target].h : 0;
    fprintf(stderr, "[fp-trace] frame %u key %016llx pixel %u,%u: %u invocation(s), inv0 %u steps, exports 0x%X; "
                    "target %ux%u (guest clip %ux%u, AA scale %ux%u, colour off 0x%X, guest fmt %u, DXGI %d) -> %s.bin\n",
            g_ld_frames, (unsigned long long)g_bl_fptr.key, g_bl_fptr.x, g_bl_fptr.y, inv, steps, exported,
            tw, th, sf.clip_w, sf.clip_h, (unsigned)sf.aa_sx, (unsigned)sf.aa_sy, sf.color_offset[0], sf.color_format,
            target < g.n_surfaces ? (int)g.surfaces[target].fmt : -1, stem);
    if (!inv)
        fprintf(stderr, "[fp-trace] no invocation hit pixel %u,%u: pick a pixel inside the draw "
                        "(re-arm with another frame/pixel)\n", g_bl_fptr.x, g_bl_fptr.y);
}

/* get_pso in trace mode, right before build_pso: say once which translation stage failed (the traced
 * variant runs the same post-patches as the live one: constant count, alpha test, unnorm scale). */
static void bl_fptr_note_translation(int vi, int fi, u32 constants, const u8* fp_uc, u32 fp_size,
                                     u32 fp_ctrl, u32 cube_mask, int alpha, u32 unnorm_mask,
                                     const char* ps_hlsl)
{
    /* Keep the traced HLSL for the .hlsl sidecar even when the blob comes from a shader cache. */
    if (fi > 0 && !g_bl_fptr.hlsl) {
        const size_t n = strlen(ps_hlsl);
        if ((g_bl_fptr.hlsl = (char*)malloc(n + 1u)) != NULL) {
            memcpy(g_bl_fptr.hlsl, ps_hlsl, n + 1u); g_bl_fptr.hlsl_len = (u32)n;
        }
    }
    static int said;
    if (said++) return;
    int raw = -2; u32 raw_constants = 0;
    char* tmp = (char*)malloc(512u * 1024u);
    if (tmp) {
        raw = ld_fp_constants_buffered()
            ? rsx_fp_decompile_buffered_ex(fp_uc, fp_size, fp_ctrl, cube_mask, tmp, 512u * 1024u, &raw_constants)
            : rsx_fp_decompile_ex(fp_uc, fp_size, fp_ctrl, cube_mask, tmp, 512u * 1024u);
        fprintf(stderr, "[fp-trace] traced translation: vi %d fi %d (raw %d, %u bytes, trace buffer %s), "
                        "constants %u raw %u live %u, mode %s, alpha test %d, unnorm 0x%X, ctrl 0x%X\n",
                vi, fi, raw, raw > 0 ? (u32)strlen(tmp) : 0u,
                raw > 0 && strstr(tmp, "RWByteAddressBuffer _bl_trace") ? "yes" : "no",
                constants, raw_constants, g.fp_constants.count, ld_fp_constant_mode_name(), alpha,
                unnorm_mask, fp_ctrl);
        free(tmp);
    }
}
