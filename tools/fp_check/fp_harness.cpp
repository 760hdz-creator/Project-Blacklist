// fp_harness: run the backend's decompiled fragment programs on D3D12 WARP.
//
// Reads a job written by fpref.py (job.bin: textures, per-case inputs, programs),
// decompiles each program with upstream rsx_fp_decompile_buffered_ex exactly as
// the live renderer and bl_shader_precompile do, fills the PSConstants cbuffer
// from rsx_fp_collect_constants, and draws one point per test case into an
// R32G32B32A32_FLOAT row (plus D32 depth). Writes result.bin for `fpref.py check`.
//
//   fp_harness <dir> [--hlsl-dir D] [--mutate] [--hw] [--trace X,Y [--only N]]
//     --hlsl-dir  save every emitted HLSL as D/<index>.hlsl
//     --mutate    deliberately break each shader (first ".xyzw" in main -> ".yxzw") to prove
//                 the checker detects differences
//     --hw        use the default hardware adapter instead of WARP
//     --trace     write trace_<index>.bin; case C is pixel (C,0)
//     --only      run a single job index in trace mode
//
// The build compiles a patched copy of the upstream decompiler.
#include <d3d12.h>
#include <d3dcompiler.h>
#include <dxgi1_4.h>
#include <windows.h>
#include <wrl/client.h>

#include <algorithm>
#include <cstdint>
#include <cstdlib>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <string>
#include <vector>

#include "rsx_fp_decompiler.h"

using Microsoft::WRL::ComPtr;

static const int kTexW = 4, kTexH = 4, kNin = 11;
static const float kSentinel = -12345.0f;

#define CHECK(x) do { HRESULT _h = (x); if (FAILED(_h)) { fprintf(stderr, "%s failed 0x%08lX (line %d)\n", #x, (unsigned long)_h, __LINE__); exit(2); } } while (0)

struct Program { uint32_t ctrl; std::vector<uint8_t> ucode; };

static std::vector<uint8_t> read_file(const std::string& p) {
    std::ifstream f(p, std::ios::binary);
    return std::vector<uint8_t>((std::istreambuf_iterator<char>(f)), std::istreambuf_iterator<char>());
}

static const char* kVS = R"(
struct VSIn {
    float4 pos : POSITION; float4 col0 : COLOR0; float4 col1 : COLOR1; float4 fog : FOG;
    float4 tc0 : TEXCOORD0; float4 tc1 : TEXCOORD1; float4 tc2 : TEXCOORD2; float4 tc3 : TEXCOORD3;
    float4 tc4 : TEXCOORD4; float4 tc5 : TEXCOORD5; float4 tc6 : TEXCOORD6; float4 tc7 : TEXCOORD7;
};
struct VSOut {
    float4 position : SV_POSITION; float4 col0 : COLOR0; float4 col1 : COLOR1;
    float4 fog : FOG;
    float4 tc0:TEXCOORD0; float4 tc1:TEXCOORD1; float4 tc2:TEXCOORD2; float4 tc3:TEXCOORD3;
    float4 tc4:TEXCOORD4; float4 tc5:TEXCOORD5; float4 tc6:TEXCOORD6; float4 tc7:TEXCOORD7;
    float4 tc8:TEXCOORD8; float4 tc9:TEXCOORD9;
};
VSOut main(VSIn i) {
    VSOut o;
    o.tc8 = (float4)0; o.tc9 = (float4)0;   // TEX8/9: zero on both sides (fpref case_inputs)
    o.position = i.pos; o.col0 = i.col0; o.col1 = i.col1; o.fog = i.fog;
    o.tc0 = i.tc0; o.tc1 = i.tc1; o.tc2 = i.tc2; o.tc3 = i.tc3;
    o.tc4 = i.tc4; o.tc5 = i.tc5; o.tc6 = i.tc6; o.tc7 = i.tc7;
    return o;
}
)";

static UINT g_compile_flags = D3DCOMPILE_OPTIMIZATION_LEVEL3;   // --ieee adds IEEE_STRICTNESS
static ComPtr<ID3DBlob> compile(const std::string& src, const char* target, std::string* err) {
    ComPtr<ID3DBlob> code, errors;
    HRESULT h = D3DCompile(src.data(), src.size(), "fp", nullptr, nullptr, "main", target,
                           g_compile_flags, 0, &code, &errors);
    if (FAILED(h)) {
        if (err) *err = errors ? std::string((const char*)errors->GetBufferPointer(), errors->GetBufferSize()) : "compile failed";
        return nullptr;
    }
    return code;
}

struct Gpu {
    ComPtr<ID3D12Device> dev;
    ComPtr<ID3D12CommandQueue> q;
    ComPtr<ID3D12CommandAllocator> alloc;
    ComPtr<ID3D12GraphicsCommandList> cl;
    ComPtr<ID3D12Fence> fence;
    HANDLE ev = nullptr;
    uint64_t fv = 0;
    void wait() {
        CHECK(q->Signal(fence.Get(), ++fv));
        if (fence->GetCompletedValue() < fv) { fence->SetEventOnCompletion(fv, ev); WaitForSingleObject(ev, INFINITE); }
    }
    void submit() {
        CHECK(cl->Close());
        ID3D12CommandList* l[] = {cl.Get()};
        q->ExecuteCommandLists(1, l);
        wait();
        CHECK(alloc->Reset());
        CHECK(cl->Reset(alloc.Get(), nullptr));
    }
};

static ComPtr<ID3D12Resource> buffer(Gpu& g, uint64_t size, D3D12_HEAP_TYPE heap, D3D12_RESOURCE_STATES st,
                                       D3D12_RESOURCE_FLAGS flags = D3D12_RESOURCE_FLAG_NONE) {
    D3D12_HEAP_PROPERTIES hp = {heap};
    D3D12_RESOURCE_DESC d = {};
    d.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER; d.Width = size; d.Height = 1; d.DepthOrArraySize = 1;
    d.MipLevels = 1; d.SampleDesc.Count = 1; d.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR; d.Flags = flags;
    ComPtr<ID3D12Resource> r;
    CHECK(g.dev->CreateCommittedResource(&hp, D3D12_HEAP_FLAG_NONE, &d, st, nullptr, IID_PPV_ARGS(&r)));
    return r;
}

static void barrier(Gpu& g, ID3D12Resource* r, D3D12_RESOURCE_STATES a, D3D12_RESOURCE_STATES b) {
    D3D12_RESOURCE_BARRIER br = {};
    br.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION; br.Transition.pResource = r;
    br.Transition.StateBefore = a; br.Transition.StateAfter = b;
    br.Transition.Subresource = D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES;
    g.cl->ResourceBarrier(1, &br);
}

static constexpr uint32_t kTraceInvocations = 4, kTraceSteps = 1024, kTraceStepBytes = 1584;
static constexpr uint32_t kTraceInvocationBytes = 4384 + kTraceSteps * kTraceStepBytes;

int main(int argc, char** argv) {
    if (argc < 2) { fprintf(stderr, "usage: fp_harness <dir> [--hlsl-dir D] [--mutate] [--hw] [--trace X,Y [--only N]]\n"); return 1; }
    std::string dir = argv[1], hlsl_dir;
    bool mutate = false, hw = false, trace = false;
    unsigned trace_x = 0, trace_y = 0, only = UINT32_MAX;
    for (int i = 2; i < argc; i++) {
        if (!strcmp(argv[i], "--hlsl-dir") && i + 1 < argc) hlsl_dir = argv[++i];
        else if (!strcmp(argv[i], "--mutate")) mutate = true;
        else if (!strcmp(argv[i], "--hw")) hw = true;
        else if (!strcmp(argv[i], "--ieee")) g_compile_flags |= D3DCOMPILE_IEEE_STRICTNESS;
        else if (!strcmp(argv[i], "--trace")) {
            char extra;
            if (++i == argc || sscanf(argv[i], "%u,%u%c", &trace_x, &trace_y, &extra) != 2) {
                fprintf(stderr, "--trace requires X,Y (case C is pixel C,0)\n");
                return 1;
            }
            trace = true;
        } else if (!strcmp(argv[i], "--only")) {
            char extra;
            if (++i == argc || sscanf(argv[i], "%u%c", &only, &extra) != 1 || only == UINT32_MAX) {
                fprintf(stderr, "--only requires a program index\n");
                return 1;
            }
        }
    }

    // ---- job
    std::vector<uint8_t> job = read_file(dir + "/job.bin");
    if (job.size() < 12 || memcmp(job.data(), "FPJ1", 4)) { fprintf(stderr, "bad job.bin\n"); return 1; }
    uint32_t nprog, ncase;
    memcpy(&nprog, &job[4], 4); memcpy(&ncase, &job[8], 4);
    if ((trace && (trace_x >= ncase || trace_y != 0)) ||
        (only != UINT32_MAX && (!trace || only >= nprog))) {
        fprintf(stderr, "trace pixel or program index is outside this job\n");
        return 1;
    }
    if (_putenv_s("BL_FP_TRACE", trace ? "all" : "") != 0) {
        fprintf(stderr, "could not set BL_FP_TRACE\n");
        return 1;
    }
    size_t off = 12;
    std::vector<float> tex(16 * kTexW * kTexH * 4);
    memcpy(tex.data(), &job[off], tex.size() * 4); off += tex.size() * 4;
    std::vector<float> inputs((size_t)ncase * kNin * 4);
    memcpy(inputs.data(), &job[off], inputs.size() * 4); off += inputs.size() * 4;
    std::vector<Program> progs(nprog);
    for (auto& p : progs) {
        uint32_t n; memcpy(&p.ctrl, &job[off], 4); memcpy(&n, &job[off + 4], 4); off += 8;
        p.ucode.assign(job.begin() + off, job.begin() + off + n); off += n;
    }

    // ---- device (debug layer: a failed PSO then comes with the runtime's reason)
    Gpu g;
    { ComPtr<ID3D12Debug> dbg; if (SUCCEEDED(D3D12GetDebugInterface(IID_PPV_ARGS(&dbg)))) dbg->EnableDebugLayer(); }
    ComPtr<IDXGIFactory4> fac;
    CHECK(CreateDXGIFactory1(IID_PPV_ARGS(&fac)));
    if (hw) {
        CHECK(D3D12CreateDevice(nullptr, D3D_FEATURE_LEVEL_11_0, IID_PPV_ARGS(&g.dev)));
    } else {
        ComPtr<IDXGIAdapter> warp;
        CHECK(fac->EnumWarpAdapter(IID_PPV_ARGS(&warp)));
        CHECK(D3D12CreateDevice(warp.Get(), D3D_FEATURE_LEVEL_11_0, IID_PPV_ARGS(&g.dev)));
    }
    D3D12_COMMAND_QUEUE_DESC qd = {D3D12_COMMAND_LIST_TYPE_DIRECT};
    CHECK(g.dev->CreateCommandQueue(&qd, IID_PPV_ARGS(&g.q)));
    CHECK(g.dev->CreateCommandAllocator(D3D12_COMMAND_LIST_TYPE_DIRECT, IID_PPV_ARGS(&g.alloc)));
    CHECK(g.dev->CreateCommandList(0, D3D12_COMMAND_LIST_TYPE_DIRECT, g.alloc.Get(), nullptr, IID_PPV_ARGS(&g.cl)));
    CHECK(g.dev->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&g.fence)));
    g.ev = CreateEvent(nullptr, FALSE, FALSE, nullptr);
    ComPtr<ID3D12InfoQueue> iq;
    g.dev.As(&iq);

    // ---- root signature: b1 root CBV, t0..t15 table, s0..s15 static point/clamp
    D3D12_DESCRIPTOR_RANGE range = {D3D12_DESCRIPTOR_RANGE_TYPE_SRV, 16, 0, 0, 0};
    D3D12_ROOT_PARAMETER rp[3] = {};
    rp[0].ParameterType = D3D12_ROOT_PARAMETER_TYPE_CBV; rp[0].Descriptor.ShaderRegister = 1;
    rp[0].ShaderVisibility = D3D12_SHADER_VISIBILITY_PIXEL;
    rp[1].ParameterType = D3D12_ROOT_PARAMETER_TYPE_DESCRIPTOR_TABLE;
    rp[1].DescriptorTable.NumDescriptorRanges = 1; rp[1].DescriptorTable.pDescriptorRanges = &range;
    rp[1].ShaderVisibility = D3D12_SHADER_VISIBILITY_PIXEL;
    if (trace) {
        rp[2].ParameterType = D3D12_ROOT_PARAMETER_TYPE_UAV;
        rp[2].Descriptor = {7, 0};
        rp[2].ShaderVisibility = D3D12_SHADER_VISIBILITY_PIXEL;
    }
    D3D12_STATIC_SAMPLER_DESC ss[16] = {};
    for (int i = 0; i < 16; i++) {
        ss[i].Filter = D3D12_FILTER_MIN_MAG_MIP_POINT;
        ss[i].AddressU = ss[i].AddressV = ss[i].AddressW = D3D12_TEXTURE_ADDRESS_MODE_CLAMP;
        ss[i].MaxLOD = D3D12_FLOAT32_MAX; ss[i].ShaderRegister = i;
        ss[i].ShaderVisibility = D3D12_SHADER_VISIBILITY_PIXEL;
    }
    D3D12_ROOT_SIGNATURE_DESC rsd = {trace ? 3u : 2u, rp, 16, ss, D3D12_ROOT_SIGNATURE_FLAG_ALLOW_INPUT_ASSEMBLER_INPUT_LAYOUT};
    ComPtr<ID3DBlob> rsb, rse;
    CHECK(D3D12SerializeRootSignature(&rsd, D3D_ROOT_SIGNATURE_VERSION_1, &rsb, &rse));
    ComPtr<ID3D12RootSignature> root;
    CHECK(g.dev->CreateRootSignature(0, rsb->GetBufferPointer(), rsb->GetBufferSize(), IID_PPV_ARGS(&root)));

    // ---- textures: 16 x (4x4 RGBA32F), one mip
    D3D12_DESCRIPTOR_HEAP_DESC hd = {D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV, 16, D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE};
    ComPtr<ID3D12DescriptorHeap> srvh;
    CHECK(g.dev->CreateDescriptorHeap(&hd, IID_PPV_ARGS(&srvh)));
    UINT srv_inc = g.dev->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV);
    std::vector<ComPtr<ID3D12Resource>> texres(16);
    const UINT row_pitch = 256;                       // D3D12_TEXTURE_DATA_PITCH_ALIGNMENT
    ComPtr<ID3D12Resource> tup = buffer(g, (uint64_t)row_pitch * kTexH * 16, D3D12_HEAP_TYPE_UPLOAD, D3D12_RESOURCE_STATE_GENERIC_READ);
    uint8_t* tp; CHECK(tup->Map(0, nullptr, (void**)&tp));
    for (int u = 0; u < 16; u++) {
        D3D12_HEAP_PROPERTIES hp = {D3D12_HEAP_TYPE_DEFAULT};
        D3D12_RESOURCE_DESC d = {};
        d.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D; d.Width = kTexW; d.Height = kTexH; d.DepthOrArraySize = 1;
        d.MipLevels = 1; d.Format = DXGI_FORMAT_R32G32B32A32_FLOAT; d.SampleDesc.Count = 1;
        CHECK(g.dev->CreateCommittedResource(&hp, D3D12_HEAP_FLAG_NONE, &d, D3D12_RESOURCE_STATE_COPY_DEST, nullptr, IID_PPV_ARGS(&texres[u])));
        for (int y = 0; y < kTexH; y++)
            memcpy(tp + (size_t)row_pitch * (u * kTexH + y), &tex[((size_t)u * kTexH + y) * kTexW * 4], kTexW * 16);
        D3D12_TEXTURE_COPY_LOCATION dst = {texres[u].Get(), D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX};
        D3D12_TEXTURE_COPY_LOCATION src = {tup.Get(), D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT};
        src.PlacedFootprint.Offset = (uint64_t)row_pitch * kTexH * u;
        src.PlacedFootprint.Footprint = {DXGI_FORMAT_R32G32B32A32_FLOAT, (UINT)kTexW, (UINT)kTexH, 1, row_pitch};
        g.cl->CopyTextureRegion(&dst, 0, 0, 0, &src, nullptr);
        barrier(g, texres[u].Get(), D3D12_RESOURCE_STATE_COPY_DEST, D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE);
        D3D12_SHADER_RESOURCE_VIEW_DESC sv = {};
        sv.Format = DXGI_FORMAT_R32G32B32A32_FLOAT; sv.ViewDimension = D3D12_SRV_DIMENSION_TEXTURE2D;
        sv.Shader4ComponentMapping = D3D12_DEFAULT_SHADER_4_COMPONENT_MAPPING; sv.Texture2D.MipLevels = 1;
        D3D12_CPU_DESCRIPTOR_HANDLE h = srvh->GetCPUDescriptorHandleForHeapStart(); h.ptr += (SIZE_T)srv_inc * u;
        g.dev->CreateShaderResourceView(texres[u].Get(), &sv, h);
    }
    g.submit();

    // ---- vertex buffer: one point per case at its pixel centre
    const UINT stride = (1 + kNin) * 16;
    std::vector<float> vb((size_t)ncase * (1 + kNin) * 4);
    for (uint32_t c = 0; c < ncase; c++) {
        float* v = &vb[(size_t)c * (1 + kNin) * 4];
        v[0] = 2.0f * (c + 0.5f) / ncase - 1.0f; v[1] = 0.0f; v[2] = 0.5f; v[3] = 1.0f;
        memcpy(v + 4, &inputs[(size_t)c * kNin * 4], kNin * 16);
    }
    ComPtr<ID3D12Resource> vbr = buffer(g, vb.size() * 4, D3D12_HEAP_TYPE_UPLOAD, D3D12_RESOURCE_STATE_GENERIC_READ);
    { void* p; CHECK(vbr->Map(0, nullptr, &p)); memcpy(p, vb.data(), vb.size() * 4); vbr->Unmap(0, nullptr); }
    D3D12_VERTEX_BUFFER_VIEW vbv = {vbr->GetGPUVirtualAddress(), (UINT)(vb.size() * 4), stride};
    static const char* sem[] = {"POSITION", "COLOR", "COLOR", "FOG", "TEXCOORD", "TEXCOORD", "TEXCOORD", "TEXCOORD",
                                "TEXCOORD", "TEXCOORD", "TEXCOORD", "TEXCOORD"};
    static const UINT semi[] = {0, 0, 1, 0, 0, 1, 2, 3, 4, 5, 6, 7};
    D3D12_INPUT_ELEMENT_DESC il[12];
    for (int i = 0; i < 12; i++)
        il[i] = {sem[i], semi[i], DXGI_FORMAT_R32G32B32A32_FLOAT, 0, (UINT)(16 * i), D3D12_INPUT_CLASSIFICATION_PER_VERTEX_DATA, 0};

    // ---- targets
    D3D12_HEAP_PROPERTIES dhp = {D3D12_HEAP_TYPE_DEFAULT};
    D3D12_RESOURCE_DESC rtd = {};
    rtd.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D; rtd.Width = ncase; rtd.Height = 1; rtd.DepthOrArraySize = 1;
    rtd.MipLevels = 1; rtd.Format = DXGI_FORMAT_R32G32B32A32_FLOAT; rtd.SampleDesc.Count = 1;
    rtd.Flags = D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET;
    D3D12_CLEAR_VALUE cv = {DXGI_FORMAT_R32G32B32A32_FLOAT, {kSentinel, kSentinel, kSentinel, kSentinel}};
    // 4 colour targets: MRT programs write SV_TARGET1..3 (only target 0 is read back)
    ComPtr<ID3D12Resource> rts[4], ds;
    for (auto& r : rts)
        CHECK(g.dev->CreateCommittedResource(&dhp, D3D12_HEAP_FLAG_NONE, &rtd, D3D12_RESOURCE_STATE_RENDER_TARGET, &cv, IID_PPV_ARGS(&r)));
    ComPtr<ID3D12Resource>& rt = rts[0];
    D3D12_RESOURCE_DESC dsd = rtd; dsd.Format = DXGI_FORMAT_D32_FLOAT; dsd.Flags = D3D12_RESOURCE_FLAG_ALLOW_DEPTH_STENCIL;
    D3D12_CLEAR_VALUE dcv = {}; dcv.Format = DXGI_FORMAT_D32_FLOAT; dcv.DepthStencil.Depth = 1.0f;
    CHECK(g.dev->CreateCommittedResource(&dhp, D3D12_HEAP_FLAG_NONE, &dsd, D3D12_RESOURCE_STATE_DEPTH_WRITE, &dcv, IID_PPV_ARGS(&ds)));
    D3D12_DESCRIPTOR_HEAP_DESC rh = {D3D12_DESCRIPTOR_HEAP_TYPE_RTV, 4}, dh = {D3D12_DESCRIPTOR_HEAP_TYPE_DSV, 1};
    ComPtr<ID3D12DescriptorHeap> rtvh, dsvh;
    CHECK(g.dev->CreateDescriptorHeap(&rh, IID_PPV_ARGS(&rtvh)));
    CHECK(g.dev->CreateDescriptorHeap(&dh, IID_PPV_ARGS(&dsvh)));
    UINT rtv_inc = g.dev->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_RTV);
    for (int i = 0; i < 4; i++) {
        D3D12_CPU_DESCRIPTOR_HANDLE h = rtvh->GetCPUDescriptorHandleForHeapStart(); h.ptr += (SIZE_T)rtv_inc * i;
        g.dev->CreateRenderTargetView(rts[i].Get(), nullptr, h);
    }
    g.dev->CreateDepthStencilView(ds.Get(), nullptr, dsvh->GetCPUDescriptorHandleForHeapStart());
    const UINT rb_pitch = ((ncase * 16 + 255) / 256) * 256, db_pitch = ((ncase * 4 + 255) / 256) * 256;
    ComPtr<ID3D12Resource> rtrb = buffer(g, rb_pitch, D3D12_HEAP_TYPE_READBACK, D3D12_RESOURCE_STATE_COPY_DEST);
    ComPtr<ID3D12Resource> dsrb = buffer(g, db_pitch, D3D12_HEAP_TYPE_READBACK, D3D12_RESOURCE_STATE_COPY_DEST);
    ComPtr<ID3D12Resource> cb = buffer(g, 64 * 1024, D3D12_HEAP_TYPE_UPLOAD, D3D12_RESOURCE_STATE_GENERIC_READ);
    uint8_t* cbp; CHECK(cb->Map(0, nullptr, (void**)&cbp));

    ComPtr<ID3D12Resource> trace_gpu, trace_upload, trace_readback;
    size_t trace_bytes = 0;
    if (trace) {
        const uint32_t header[16] = {0x54464C42, 2, trace_x, trace_y, 0, kTraceInvocations,
                                    kTraceSteps, kTraceStepBytes, kTraceInvocationBytes};
        trace_bytes = sizeof header + size_t(header[5]) * header[8];
        trace_gpu = buffer(g, trace_bytes, D3D12_HEAP_TYPE_DEFAULT, D3D12_RESOURCE_STATE_UNORDERED_ACCESS,
                           D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS);
        trace_upload = buffer(g, trace_bytes, D3D12_HEAP_TYPE_UPLOAD, D3D12_RESOURCE_STATE_GENERIC_READ);
        trace_readback = buffer(g, trace_bytes, D3D12_HEAP_TYPE_READBACK, D3D12_RESOURCE_STATE_COPY_DEST);
        void* mp;
        D3D12_RANGE empty = {0, 0};
        CHECK(trace_upload->Map(0, &empty, &mp));
        memset(mp, 0, trace_bytes);
        memcpy(mp, header, sizeof header);
        trace_upload->Unmap(0, nullptr);
    }

    std::string err;
    ComPtr<ID3DBlob> vs = compile(kVS, "vs_5_0", &err);
    if (!vs) { fprintf(stderr, "VS: %s\n", err.c_str()); return 2; }

    FILE* out = fopen((dir + "/result.bin").c_str(), "wb");
    fwrite("FPR1", 1, 4, out); fwrite(&nprog, 4, 1, out); fwrite(&ncase, 4, 1, out);
    FILE* errlog = fopen((dir + "/harness_errors.txt").c_str(), "w");
    std::vector<char> hlsl(1 << 20);
    std::vector<float> col((size_t)ncase * 4), dep(ncase);
    int n_ok = 0, n_bad = 0;
    for (uint32_t pi = 0; pi < nprog; pi++) {
        Program& p = progs[pi];
        int32_t status = 0;
        std::fill(col.begin(), col.end(), kSentinel);
        std::fill(dep.begin(), dep.end(), 1.0f);
        if (only != UINT32_MAX && pi != only) {
            const int32_t skipped = -4;
            fwrite(&skipped, 4, 1, out);
            fwrite(col.data(), 16, ncase, out);
            fwrite(dep.data(), 4, ncase, out);
            continue;
        }
        uint32_t nconst = 0;
        int rc = rsx_fp_decompile_buffered_ex(p.ucode.data(), (uint32_t)p.ucode.size(), p.ctrl, 0,
                                              hlsl.data(), (uint32_t)hlsl.size(), &nconst);
        std::string text = rc > 0 ? std::string(hlsl.data()) : std::string();
        if (trace && rc > 0 && text.find("RWByteAddressBuffer _bl_trace") == std::string::npos)
            rc = -1;
        if (rc <= 0) { status = -1; fprintf(errlog, "#%u decompile rc=%d\n", pi, rc); }
        if (!status && mutate) {
            // swap x/y of the first full swizzle in main(): every program reads a
            // source as ".xyzw" at least once, so every program gets a real change
            size_t m = text.find(" main(");
            size_t sw = m == std::string::npos ? m : text.find(").xyzw)", m);
            if (sw != std::string::npos) { text[sw + 2] = 'y'; text[sw + 3] = 'x'; }
        }
        if (!hlsl_dir.empty() && !text.empty()) {
            std::ofstream(hlsl_dir + "/" + std::to_string(pi) + ".hlsl") << text;
        }
        ComPtr<ID3D12PipelineState> pso;
        if (!status) {
            ComPtr<ID3DBlob> ps = compile(text, "ps_5_0", &err);
            if (!ps) ps = compile(text, "ps_5_1", &err);
            if (!ps) { status = -2; fprintf(errlog, "#%u HLSL: %s\n", pi, err.substr(0, 600).c_str()); }
            else {
                D3D12_GRAPHICS_PIPELINE_STATE_DESC d = {};
                d.pRootSignature = root.Get();
                d.VS = {vs->GetBufferPointer(), vs->GetBufferSize()};
                d.PS = {ps->GetBufferPointer(), ps->GetBufferSize()};
                for (int i = 0; i < 4; i++) d.BlendState.RenderTarget[i].RenderTargetWriteMask = D3D12_COLOR_WRITE_ENABLE_ALL;
                d.SampleMask = 0xFFFFFFFF;
                d.RasterizerState.FillMode = D3D12_FILL_MODE_SOLID; d.RasterizerState.CullMode = D3D12_CULL_MODE_NONE;
                d.RasterizerState.DepthClipEnable = TRUE;
                d.DepthStencilState.DepthEnable = TRUE; d.DepthStencilState.DepthWriteMask = D3D12_DEPTH_WRITE_MASK_ALL;
                d.DepthStencilState.DepthFunc = D3D12_COMPARISON_FUNC_ALWAYS;
                d.InputLayout = {il, 12};
                d.PrimitiveTopologyType = D3D12_PRIMITIVE_TOPOLOGY_TYPE_POINT;
                d.NumRenderTargets = 4;
                for (int i = 0; i < 4; i++) d.RTVFormats[i] = DXGI_FORMAT_R32G32B32A32_FLOAT;
                d.DSVFormat = DXGI_FORMAT_D32_FLOAT; d.SampleDesc.Count = 1;
                if (iq) iq->ClearStoredMessages();
                if (FAILED(g.dev->CreateGraphicsPipelineState(&d, IID_PPV_ARGS(&pso)))) {
                    status = -3; fprintf(errlog, "#%u PSO creation failed", pi);
                    if (iq && iq->GetNumStoredMessages()) {
                        SIZE_T len = 0; iq->GetMessage(0, nullptr, &len);
                        std::vector<char> mb(len);
                        D3D12_MESSAGE* msg = (D3D12_MESSAGE*)mb.data();
                        if (SUCCEEDED(iq->GetMessage(0, msg, &len))) fprintf(errlog, ": %.400s", msg->pDescription);
                    }
                    fprintf(errlog, "\n");
                }
            }
        }
        if (!status) {
            // PSConstants: fp_constants[nconst] then fp_alpha (zero: no WPOS flip/bias)
            rsx_fp_constant_block blk = {};
            int nc = rsx_fp_collect_constants(p.ucode.data(), (uint32_t)p.ucode.size(), &blk);
            // The shader caps the trace's constant count at 256. The live
            // cbuffer keeps the full array and the original fp_alpha offset.
            memset(cbp, 0, trace ? (std::max(nconst, 1u) + 1) * 16 : 4096);
            if (nc > 0) memcpy(cbp, blk.values, (size_t)nc * 16);
            D3D12_CPU_DESCRIPTOR_HANDLE rtv = rtvh->GetCPUDescriptorHandleForHeapStart();
            D3D12_CPU_DESCRIPTOR_HANDLE dsv = dsvh->GetCPUDescriptorHandleForHeapStart();
            for (int i = 0; i < 4; i++) {
                D3D12_CPU_DESCRIPTOR_HANDLE h = rtv; h.ptr += (SIZE_T)rtv_inc * i;
                g.cl->ClearRenderTargetView(h, cv.Color, 0, nullptr);
            }
            g.cl->ClearDepthStencilView(dsv, D3D12_CLEAR_FLAG_DEPTH, 1.0f, 0, 0, nullptr);
            g.cl->SetGraphicsRootSignature(root.Get());
            ID3D12DescriptorHeap* heaps[] = {srvh.Get()};
            g.cl->SetDescriptorHeaps(1, heaps);
            g.cl->SetGraphicsRootConstantBufferView(0, cb->GetGPUVirtualAddress());
            g.cl->SetGraphicsRootDescriptorTable(1, srvh->GetGPUDescriptorHandleForHeapStart());
            if (trace) {
                barrier(g, trace_gpu.Get(), D3D12_RESOURCE_STATE_UNORDERED_ACCESS, D3D12_RESOURCE_STATE_COPY_DEST);
                g.cl->CopyBufferRegion(trace_gpu.Get(), 0, trace_upload.Get(), 0, trace_bytes);
                barrier(g, trace_gpu.Get(), D3D12_RESOURCE_STATE_COPY_DEST, D3D12_RESOURCE_STATE_UNORDERED_ACCESS);
                g.cl->SetGraphicsRootUnorderedAccessView(2, trace_gpu->GetGPUVirtualAddress());
            }
            g.cl->SetPipelineState(pso.Get());
            D3D12_VIEWPORT vp = {0, 0, (float)ncase, 1, 0, 1};
            D3D12_RECT sc = {0, 0, (LONG)ncase, 1};
            g.cl->RSSetViewports(1, &vp); g.cl->RSSetScissorRects(1, &sc);
            g.cl->OMSetRenderTargets(4, &rtv, TRUE, &dsv);
            g.cl->IASetPrimitiveTopology(D3D_PRIMITIVE_TOPOLOGY_POINTLIST);
            g.cl->IASetVertexBuffers(0, 1, &vbv);
            g.cl->DrawInstanced(ncase, 1, 0, 0);
            if (trace) {
                D3D12_RESOURCE_BARRIER uav = {};
                uav.Type = D3D12_RESOURCE_BARRIER_TYPE_UAV;
                uav.UAV.pResource = trace_gpu.Get();
                g.cl->ResourceBarrier(1, &uav);
                barrier(g, trace_gpu.Get(), D3D12_RESOURCE_STATE_UNORDERED_ACCESS, D3D12_RESOURCE_STATE_COPY_SOURCE);
                g.cl->CopyBufferRegion(trace_readback.Get(), 0, trace_gpu.Get(), 0, trace_bytes);
                barrier(g, trace_gpu.Get(), D3D12_RESOURCE_STATE_COPY_SOURCE, D3D12_RESOURCE_STATE_UNORDERED_ACCESS);
            }
            barrier(g, rt.Get(), D3D12_RESOURCE_STATE_RENDER_TARGET, D3D12_RESOURCE_STATE_COPY_SOURCE);
            barrier(g, ds.Get(), D3D12_RESOURCE_STATE_DEPTH_WRITE, D3D12_RESOURCE_STATE_COPY_SOURCE);
            D3D12_TEXTURE_COPY_LOCATION s1 = {rt.Get(), D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX};
            D3D12_TEXTURE_COPY_LOCATION d1 = {rtrb.Get(), D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT};
            d1.PlacedFootprint.Footprint = {DXGI_FORMAT_R32G32B32A32_FLOAT, ncase, 1, 1, rb_pitch};
            g.cl->CopyTextureRegion(&d1, 0, 0, 0, &s1, nullptr);
            D3D12_TEXTURE_COPY_LOCATION s2 = {ds.Get(), D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX};
            D3D12_TEXTURE_COPY_LOCATION d2 = {dsrb.Get(), D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT};
            d2.PlacedFootprint.Footprint = {DXGI_FORMAT_R32_FLOAT, ncase, 1, 1, db_pitch};
            g.cl->CopyTextureRegion(&d2, 0, 0, 0, &s2, nullptr);
            barrier(g, rt.Get(), D3D12_RESOURCE_STATE_COPY_SOURCE, D3D12_RESOURCE_STATE_RENDER_TARGET);
            barrier(g, ds.Get(), D3D12_RESOURCE_STATE_COPY_SOURCE, D3D12_RESOURCE_STATE_DEPTH_WRITE);
            g.submit();
            void* mp;
            CHECK(rtrb->Map(0, nullptr, &mp)); memcpy(col.data(), mp, (size_t)ncase * 16); rtrb->Unmap(0, nullptr);
            CHECK(dsrb->Map(0, nullptr, &mp)); memcpy(dep.data(), mp, (size_t)ncase * 4); dsrb->Unmap(0, nullptr);
            if (trace) {
                const std::string path = dir + "/trace_" + std::to_string(pi) + ".bin";
                std::ofstream file(path, std::ios::binary);
                D3D12_RANGE range = {0, trace_bytes}, empty = {0, 0};
                CHECK(trace_readback->Map(0, &range, &mp));
                file.write(static_cast<const char*>(mp), trace_bytes);
                trace_readback->Unmap(0, &empty);
                file.close();
                if (!file) {
                    fprintf(errlog, "#%u could not write %s\n", pi, path.c_str());
                    status = -5;
                }
            }
            if (!status) n_ok++;
            else n_bad++;
        } else {
            n_bad++;
        }
        fwrite(&status, 4, 1, out);
        fwrite(col.data(), 16, ncase, out);
        fwrite(dep.data(), 4, ncase, out);
    }
    fclose(out); fclose(errlog);
    printf("%u programs: %d ran, %d failed to build (see harness_errors.txt)%s\n", nprog, n_ok, n_bad, mutate ? " [MUTATED]" : "");
    return 0;
}
