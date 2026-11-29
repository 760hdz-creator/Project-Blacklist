// AOT shaders, step 2 (docs/AOT_SHADERS.md, docs/AOT_SHADERS_PRECOMPILE.md).
//
//   bl_shader_precompile [--corpus out/shaders] [--out out/shader_precompile]
//                        [--ref scratch/rsx_shader_cache_v2] [--threads N] [--no-compile]
//                        [--elf game/PS3_GAME/USRDIR/EBOOT.elf]
//
// Reads the microcode corpus written by scripts/shader_extract.py (plus the
// shaders built into the executable, see --elf), translates
// every program to HLSL with upstream's own decompilers (linked as-is from
// external/ps3recomp/libs/video), and compiles it with D3DCompile into the
// D3D12 shader disk-cache format of rsx_live_draw.c (shader_disk_cache_*,
// SHADER_DISK_CACHE_VERSION 2). It replicates get_pso()/build_pso() of the
// legacy live-draw path under the runtime defaults (RSX_VERTEX_MODE C,
// RSX_FP_CONSTANT_MODE buffered), which is the only D3D12 path with a disk cache.
//
// The cache name is fnv1a64(HLSL text) + its length, so a name that matches a
// file a real run wrote means the offline HLSL is byte-identical to the
// runtime's. The register state the runtime keys on (SHADER_CONTROL, cube
// units, alpha test, vertex-texture units) is not in the microcode, so each
// program is decompiled under a sweep of plausible states and every variant
// is looked up in --ref. Output:
//   <out>/cache/      cache files: the guessed base variant of every program,
//                     plus every variant whose name exists in --ref
//   <out>/hlsl/       the base variant's HLSL, for diffing
//   <out>/report.txt  counts, failure categories, matched variants
//   <out>/report.json the same, per program
// The output is never written into --ref (a live run's cache directory).

#include <windows.h>
#include <d3dcompiler.h>

#include <algorithm>
#include <atomic>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <map>
#include <mutex>
#include <set>
#include <string>
#include <thread>
#include <unordered_map>
#include <unordered_set>
#include <vector>

#include "rsx_fp_decompiler.h"  // both headers carry their own extern "C"
#include "rsx_vp_decompiler.h"

namespace fs = std::filesystem;

namespace {

// rsx_live_draw.c constants (SHADER_DISK_CACHE_*). Checked against the files
// in --ref at startup: a header that does not match stops the tool.
constexpr uint32_t kCacheMagic = 0x43535A59u;  // "YZSC"
constexpr uint32_t kCacheVersion = 2u;
constexpr uint64_t kFnvSeed = 1469598103934665603ull;
constexpr size_t kHlslCap = 256u * 1024u;  // static vs_hlsl/ps_hlsl in get_pso

#pragma pack(push, 1)
struct CacheHeader {
    uint32_t magic, version, stage, source_length, blob_length, reserved;
    uint64_t source_hash;
};
#pragma pack(pop)
static_assert(sizeof(CacheHeader) == 32, "shader_disk_cache_header layout");

uint64_t fnv1a(const void* data, size_t n, uint64_t h = kFnvSeed) {
    const uint8_t* p = static_cast<const uint8_t*>(data);
    for (size_t i = 0; i < n; i++) { h ^= p[i]; h *= 1099511628211ull; }
    return h;
}

std::string cache_name(char stage, const std::string& hlsl) {
    char b[64];
    snprintf(b, sizeof b, "%c_%016llX_%08X", stage,
             (unsigned long long)fnv1a(hlsl.data(), hlsl.size()), (unsigned)hlsl.size());
    return b;
}

std::vector<uint8_t> read_file(const fs::path& p) {
    std::ifstream f(p, std::ios::binary);
    return std::vector<uint8_t>((std::istreambuf_iterator<char>(f)), {});
}

bool write_file(const fs::path& p, const void* d, size_t n) {
    std::ofstream f(p, std::ios::binary | std::ios::trunc);
    f.write(static_cast<const char*>(d), (std::streamsize)n);
    return (bool)f;
}

// One state combination for a program, and its HLSL.
struct Variant {
    std::string label;  // e.g. "ctrl=0x40 cube=0x0 alpha=off"
    std::string hlsl;
    std::string name;   // cache file name without .bin
    bool base = false;  // the guessed default state
};

struct Program {
    char stage;          // 'V' or 'P'
    std::string id;      // corpus file stem, <index>_<fnv of microcode>
    std::vector<uint8_t> ucode;  // as the decompiler wants it (VP word-swapped)
    std::vector<uint8_t> cgb;
    int instrs = -1;     // decompiler's own count (VP instructions, FP bytes/16)
    std::string decompile_error;
    // metadata
    uint32_t vp_input_mask = 0xFFFF; int vp_input_exact = 0;
    uint32_t vp_txl_mask = 0; int vp_branch_bits_used = 0; int vp_branch_base_sensitive = 0;
    int vp_branch_bits_relevant = 0;
    int fp_ife_count = 0;
    uint32_t fp_units = 0; uint32_t fp_ctrl_guess = 0; uint8_t fp_hdr[0x20] = {};
    std::vector<Variant> variants;
    // results
    std::string base_compile_error;  // empty = compiled
    std::vector<std::string> hits;   // variant labels found in --ref
};

uint32_t rd_be32(const uint8_t* p) { return (uint32_t)p[0] << 24 | p[1] << 16 | p[2] << 8 | p[3]; }

// vp_txl_unit_mask() of rsx_live_draw.c, on the decompiler's (LE word) layout.
uint32_t vp_txl_unit_mask(const uint8_t* ucode, uint32_t instrs) {
    uint32_t mask = 0;
    for (uint32_t i = 0; i < instrs; i++) {
        const uint8_t* p = ucode + i * 16;
        const uint32_t d1 = p[4] | p[5] << 8 | p[6] << 16 | (uint32_t)p[7] << 24;
        if (((d1 >> 22) & 0x1Fu) != 0x19u) continue;
        const uint32_t d2 = p[8] | p[9] << 8 | p[10] << 16 | (uint32_t)p[11] << 24;
        mask |= 1u << ((d2 >> 8) & 3u);
    }
    return mask;
}

std::string hex(uint32_t v) { char b[16]; snprintf(b, sizeof b, "0x%X", v); return b; }

// ---- vertex programs -------------------------------------------------------
// get_pso(): rsx_vp_set_branch_base(start slot); rsx_vp_set_branch_bits(reg
// 0x1FF8 if the program uses BRB/CLB, else 0); compact mode decompiles with
// rsx_vp_decompile_compact_ex(vtex_mask, input_mask) where input_mask comes
// from rsx_vp_analyze_inputs on the microcode alone (ld_current_vertex_layout).
std::string vp_decompile(const Program& p, uint32_t vtex, uint32_t base_slot, uint32_t bits,
                         int* rc) {
    static std::vector<char> buf(kHlslCap);
    rsx_vp_set_branch_base(base_slot);
    rsx_vp_set_branch_bits(bits);
    const uint32_t n = (uint32_t)p.instrs * 16u;
    *rc = rsx_vp_decompile_compact_ex(p.ucode.data(), n, vtex, p.vp_input_mask, buf.data(),
                                      (uint32_t)buf.size());
    rsx_vp_set_branch_base(0);
    rsx_vp_set_branch_bits(0);
    return *rc > 0 ? std::string(buf.data()) : std::string();
}

void build_vp(Program& p) {
    // CGB stores the VP microcode as big-endian words; the decompiler reads
    // little-endian words (the runtime's transform-program register file).
    p.ucode.resize(p.ucode.size() & ~size_t(3));
    for (size_t i = 0; i < p.ucode.size(); i += 4) std::swap(p.ucode[i], p.ucode[i + 3]),
                                                  std::swap(p.ucode[i + 1], p.ucode[i + 2]);
    const uint32_t n = rsx_vp_program_size_instrs(p.ucode.data(), (uint32_t)p.ucode.size());
    if (!n) { p.decompile_error = "no END bit"; return; }
    p.instrs = (int)n;
    rsx_vp_input_analysis a = {0xFFFFu, 0};
    if (rsx_vp_analyze_inputs(p.ucode.data(), n * 16, &a) != (int)n || !a.exact) a.input_mask = 0xFFFFu;
    p.vp_input_mask = a.input_mask;
    p.vp_input_exact = a.exact;
    p.vp_txl_mask = vp_txl_unit_mask(p.ucode.data(), n);
    p.vp_branch_bits_used = rsx_vp_uses_branch_bits(p.ucode.data(), n * 16);

    int rc = 0;
    Variant v;
    v.base = true;
    v.label = "vtex=0x0";
    v.hlsl = vp_decompile(p, 0, 0, 0, &rc);
    if (rc <= 0) { p.decompile_error = "rsx_vp_decompile_compact_ex returned " + std::to_string(rc); return; }
    // A program whose text changes with the load slot has absolute branch
    // targets; offline we assume slot 0 (GUESS, see the doc).
    int rc2 = 0;
    p.vp_branch_base_sensitive = vp_decompile(p, 0, 136, 0, &rc2) != v.hlsl;
    p.variants.push_back(v);
    // vtex_mask is the bound vertex-texture state (vertex_texture_mask()),
    // not the TXL units: the real cache has unit 0 declared under a program
    // with no TXL. Sweep unit 0 for every program plus the TXL units.
    std::set<uint32_t> vt = {p.vp_txl_mask, 0x1u, p.vp_txl_mask | 0x1u};
    for (uint32_t u = 0; u < 4; u++) if (p.vp_txl_mask >> u & 1) vt.insert(1u << u);
    vt.erase(0);
    for (uint32_t m : vt) {
        Variant w;
        w.label = "vtex=" + hex(m);
        w.hlsl = vp_decompile(p, m, 0, 0, &rc);
        if (rc > 0) p.variants.push_back(w);
    }
    if (p.vp_branch_bits_used) {
        // BRB/CLB test bit (D3 >> 23) & 31 of SET_TRANSFORM_BRANCH_BITS and the
        // outcome is baked into the text. Find the bits that change the text,
        // then enumerate every combination of them (all 2^k when k <= 12,
        // else singles and all-set).
        std::vector<uint32_t> rel;
        for (uint32_t b = 0; b < 32; b++)
            if (vp_decompile(p, 0, 0, 1u << b, &rc) != v.hlsl) rel.push_back(b);
        p.vp_branch_bits_relevant = (int)rel.size();
        std::set<uint32_t> combos;
        if (rel.size() <= 12) {
            for (uint32_t m = 1; m < (1u << rel.size()); m++) {
                uint32_t bits = 0;
                for (size_t i = 0; i < rel.size(); i++) if (m >> i & 1) bits |= 1u << rel[i];
                combos.insert(bits);
            }
        } else {
            uint32_t all = 0;
            for (uint32_t b : rel) combos.insert(1u << b), all |= 1u << b;
            combos.insert(all);
        }
        std::set<std::string> seen = {v.hlsl};
        for (uint32_t bits : combos) {
            Variant w;
            w.label = "branch_bits=" + hex(bits);
            w.hlsl = vp_decompile(p, 0, 0, bits, &rc);
            if (rc > 0 && seen.insert(w.hlsl).second) p.variants.push_back(std::move(w));
        }
    }
}

// ---- fragment programs -----------------------------------------------------
// get_pso() buffered mode: rsx_fp_decompile_buffered_ex(ucode as in guest
// memory, size, SHADER_CONTROL, cube_mask), then the alpha test
// (rsx_fp_apply_alpha_test_buffered, func 0x200..0x207) when enabled, then
// rsx_fp_apply_unnorm_scale (a no-op for mask 0; non-zero masks bake texture
// sizes into the text and are not swept).
std::string fp_decompile(const Program& p, uint32_t ctrl, uint32_t cube, int* rc) {
    static std::vector<char> buf(kHlslCap);
    uint32_t nconst = 0;
    *rc = rsx_fp_decompile_buffered_ex(p.ucode.data(), (uint32_t)p.instrs * 16u, ctrl, cube,
                                       buf.data(), (uint32_t)buf.size(), &nconst);
    return *rc > 0 ? std::string(buf.data()) : std::string();
}

// The two text patches get_pso() applies after decompiling, in its order.
std::string fp_patch(const std::string& text, uint32_t cube, int alpha_func, int* rc) {
    static std::vector<char> buf(kHlslCap);
    memcpy(buf.data(), text.c_str(), text.size() + 1);
    *rc = 1;
    if (alpha_func >= 0 &&
        rsx_fp_apply_alpha_test_buffered(buf.data(), (uint32_t)buf.size(), (uint32_t)alpha_func) < 0)
        *rc = -2;
    static const uint32_t zero_dim[16][3] = {};
    if (*rc > 0 && rsx_fp_apply_unnorm_scale(buf.data(), (uint32_t)buf.size(), 0, zero_dim, cube, 0) < 0)
        *rc = -3;
    return *rc > 0 ? std::string(buf.data()) : std::string();
}

void build_fp(Program& p) {
    const uint32_t size = rsx_fp_program_size(p.ucode.data(), (uint32_t)p.ucode.size());
    if (!size) { p.decompile_error = "no PROGRAM_END"; return; }
    p.instrs = (int)(size / 16);
    p.fp_units = rsx_fp_texture_units(p.ucode.data(), size);
    if (p.cgb.size() >= 0x20) memcpy(p.fp_hdr, p.cgb.data(), 0x20);
    // GUESS (checked against --ref, see the doc): CGB +0x1B bits 0x0E are the
    // depth-replace bits of SHADER_CONTROL. The 32-bit-export bit 0x40 is
    // taken as clear: the first run's hits were all 16-bit exports while
    // +0x0E bit 0x40 (the first guess) was set in 2054 of 2139 programs, so
    // +0x0E is not that bit. Register count at +0x1C (bits 24..31) is not
    // read by the decompiler.
    p.fp_ctrl_guess = p.fp_hdr[0x1B] & 0x0Eu;

    // cube_mask is every ENABLED cube texture unit (get_pso), whether or not
    // the program samples it: the real cache shows unit 9 left bound as a
    // cube map under programs that never read it. Sweep {0, 0x200} combined
    // with each unit the program samples.
    std::set<uint32_t> cubes = {0, 0x200};
    for (uint32_t u = 0; u < 16; u++)
        if (p.fp_units >> u & 1) cubes.insert(1u << u), cubes.insert(0x200 | 1u << u);
    if (__popcnt(p.fp_units) > 1) cubes.insert(p.fp_units), cubes.insert(p.fp_units | 0x200);
    const uint32_t ctrls[] = {0x00, 0x40, 0x0E, 0x4E};
    std::set<std::string> seen;
    for (uint32_t ctrl : ctrls) {
        for (uint32_t cube : cubes) {
            int rc = 0;
            const std::string text = fp_decompile(p, ctrl, cube, &rc);
            if (rc <= 0) {
                if (ctrl == p.fp_ctrl_guess && cube == 0)
                    p.decompile_error = "rsx_fp_decompile_buffered_ex returned " + std::to_string(rc);
                continue;
            }
            for (int af = -1; af <= 0x206; af = af < 0 ? 0x200 : af + 1) {
                Variant v;
                v.hlsl = fp_patch(text, cube, af, &rc);
                const bool base = ctrl == p.fp_ctrl_guess && cube == 0 && af < 0;
                if (rc <= 0) {
                    if (base) p.decompile_error = "text patch returned " + std::to_string(rc);
                    continue;
                }
                if (!seen.insert(v.hlsl).second && !base) continue;
                char b[96];
                snprintf(b, sizeof b, "ctrl=0x%02X cube=0x%X alpha=%s", ctrl, cube,
                         af < 0 ? "off" : hex((uint32_t)af).c_str());
                v.label = b;
                v.base = base;
                p.variants.push_back(std::move(v));
            }
        }
    }

    // STATIC-BRANCH FOLD (docs/AOT_SHADERS_PRECOMPILE.md, group 1). The
    // running game's FP microcode lacks IFE instructions the archive has: it
    // folds static branches. Model: for each IFE pick an outcome; "true"
    // deletes the IFE and its else arm, "false" deletes the IFE and its if arm
    // (an inline constant slot goes with its instruction). Branch addresses of
    // the remaining IFE/LOOP/REP (SRC1/SRC2 [0:30], byte offset / 4) are
    // relocated. Every combination is tried for k <= 5 IFEs, otherwise each
    // IFE alone plus all-true and all-false; at ctrl = guess, cube {0, 0x200},
    // alpha off and GEQUAL.
    struct Ins { uint32_t off, len, w[4]; };
    std::vector<Ins> ins;
    for (uint32_t off = 0; off + 16 <= size;) {
        Ins i = {off, 16, {}};
        for (int k = 0; k < 4; k++) i.w[k] = rsx_fp_read_word(&p.ucode[off + 4 * k]);
        if ((i.w[1] & 3) == 2 || (i.w[2] & 3) == 2 || (i.w[3] & 3) == 2) i.len = 32;
        ins.push_back(i);
        off += i.len;
        if (i.w[0] & 1) break;
    }
    auto is_flow = [](const Ins& i, uint32_t op) { return (i.w[2] >> 31) && ((i.w[0] >> 24) & 0x3F) == op; };
    std::vector<size_t> ifes;
    for (size_t n = 0; n < ins.size(); n++) if (is_flow(ins[n], 0x02)) ifes.push_back(n);
    p.fp_ife_count = (int)ifes.size();
    auto put = [](uint8_t* q, uint32_t w) {  // inverse of rsx_fp_read_word
        const uint32_t be = (w << 16) | (w >> 16);
        q[0] = (uint8_t)(be >> 24); q[1] = (uint8_t)(be >> 16); q[2] = (uint8_t)(be >> 8); q[3] = (uint8_t)be;
    };
    // outcome[j]: 0 keep, 1 true, 2 false for IFE j. Returns empty on failure.
    auto fold_ucode = [&](const std::vector<int>& outcome) -> std::vector<uint8_t> {
        std::vector<char> drop(ins.size(), 0);
        for (size_t j = 0; j < ifes.size(); j++) {
            if (!outcome[j] || drop[ifes[j]]) continue;
            const Ins& f = ins[ifes[j]];
            const uint32_t end_at = (f.w[3] & 0x7FFFFFFFu) << 2, e = (f.w[2] & 0x7FFFFFFFu) << 2;
            const uint32_t else_at = e && e < end_at ? e : end_at;
            if (end_at <= f.off) return {};
            drop[ifes[j]] = 1;
            for (size_t n = 0; n < ins.size(); n++) {
                const uint32_t o = ins[n].off;
                if (outcome[j] == 1 ? (o >= else_at && o < end_at) : (o > f.off && o < else_at)) drop[n] = 1;
            }
        }
        if (drop.back()) return {};  // never fold away the END instruction
        std::map<uint32_t, uint32_t> remap;  // old byte offset -> new
        uint32_t no = 0;
        for (size_t n = 0; n < ins.size(); n++) { remap[ins[n].off] = no; if (!drop[n]) no += ins[n].len; }
        remap[size] = no;
        auto rel = [&](uint32_t field) -> uint32_t {
            const uint32_t old = (field & 0x7FFFFFFFu) << 2;
            auto it = remap.lower_bound(old);
            const uint32_t nw = it == remap.end() ? no : it->second;
            return (field & 0x80000000u) | (nw >> 2);
        };
        std::vector<uint8_t> u;
        for (size_t n = 0; n < ins.size(); n++) {
            if (drop[n]) continue;
            Ins i = ins[n];
            if (is_flow(i, 0x02)) { i.w[2] = rel(i.w[2]); i.w[3] = rel(i.w[3]); }
            else if (is_flow(i, 0x03) || is_flow(i, 0x04)) i.w[3] = rel(i.w[3]);
            const size_t at = u.size();
            u.resize(at + i.len);
            for (int k = 0; k < 4; k++) put(&u[at + 4 * k], i.w[k]);
            if (i.len == 32) memcpy(&u[at + 16], &p.ucode[i.off + 16], 16);
        }
        return u;
    };
    if (!ifes.empty()) {
        std::vector<std::vector<int>> combos;
        const size_t k = ifes.size();
        if (k <= 5) {
            uint32_t total = 1; for (size_t j = 0; j < k; j++) total *= 3;
            for (uint32_t c = 1; c < total; c++) {
                std::vector<int> o(k);
                uint32_t x = c;
                for (size_t j = 0; j < k; j++) { o[j] = x % 3; x /= 3; }
                combos.push_back(o);
            }
        } else {
            for (size_t j = 0; j < k; j++)
                for (int v : {1, 2}) { std::vector<int> o(k, 0); o[j] = v; combos.push_back(o); }
            combos.push_back(std::vector<int>(k, 1));
            combos.push_back(std::vector<int>(k, 2));
        }
        std::set<std::vector<uint8_t>> useen;
        std::set<std::string> pseen;
        for (auto& o : combos) {
            Program q = p;
            q.variants.clear();
            q.ucode = fold_ucode(o);
            if (q.ucode.empty() || !useen.insert(q.ucode).second) continue;
            q.ucode.resize(q.ucode.size() + 16, 0);  // slack: size check reads ahead
            q.instrs = (int)((q.ucode.size() - 16) / 16);
            std::string code;
            for (size_t j = 0; j < k; j++) code += "kTF"[o[j]];
            for (uint32_t cube : {0u, 0x200u}) {
                int rc = 0;
                const std::string text = fp_decompile(q, p.fp_ctrl_guess, cube, &rc);
                if (rc <= 0) continue;
                for (int af : {-1, 0x206}) {
                    Variant v;
                    v.hlsl = fp_patch(text, cube, af, &rc);
                    if (rc <= 0 || !pseen.insert(v.hlsl).second) continue;
                    char b[160];
                    snprintf(b, sizeof b, "fold %s ctrl=0x%02X cube=0x%X alpha=%s", code.c_str(),
                             p.fp_ctrl_guess, cube, af < 0 ? "off" : "0x206");
                    v.label = b;
                    p.variants.push_back(std::move(v));
                }
            }
        }
    }
    if (p.variants.empty() && p.decompile_error.empty()) p.decompile_error = "no variant decompiled";
}

// ---- D3DCompile ------------------------------------------------------------
struct CompileJob {
    char stage;
    const std::string* hlsl;
    std::string name;
    std::string error;  // empty = ok
    bool want_file = false;
};

// build_pso(): D3DCompile(src, len, "xvs"/"xps", NULL, NULL, "main",
// "vs_5_0"/"ps_5_0", 0, 0, ...), then shader_disk_cache_store.
void compile_one(CompileJob& j, const fs::path& cache_dir) {
    ID3DBlob* blob = nullptr;
    ID3DBlob* err = nullptr;
    const bool vs = j.stage == 'V';
    HRESULT hr = D3DCompile(j.hlsl->data(), j.hlsl->size(), vs ? "xvs" : "xps", nullptr, nullptr,
                            "main", vs ? "vs_5_0" : "ps_5_0", 0, 0, &blob, &err);
    if (FAILED(hr)) {
        j.error = err ? std::string((const char*)err->GetBufferPointer(), err->GetBufferSize())
                      : "D3DCompile hr=" + hex((uint32_t)hr);
        while (!j.error.empty() && (j.error.back() == '\0' || j.error.back() == '\n')) j.error.pop_back();
        if (j.error.empty()) j.error = "D3DCompile failed, no diagnostic";
    } else if (j.want_file) {
        CacheHeader h = {};
        h.magic = kCacheMagic;
        h.version = kCacheVersion;
        h.stage = (uint32_t)j.stage;
        h.source_length = (uint32_t)j.hlsl->size();
        h.blob_length = (uint32_t)blob->GetBufferSize();
        h.source_hash = fnv1a(j.hlsl->data(), j.hlsl->size());
        std::string data((const char*)&h, sizeof h);
        data += *j.hlsl;
        data.append((const char*)blob->GetBufferPointer(), blob->GetBufferSize());
        write_file(cache_dir / (j.name + ".bin"), data.data(), data.size());
    }
    if (blob) blob->Release();
    if (err) err->Release();
}

// "xps(12,5-20): error X3004: undeclared identifier 'foo'" -> "error X3004: undeclared identifier"
std::string error_category(const std::string& e) {
    size_t pos = e.find("error X");
    std::string line = pos == std::string::npos ? e.substr(0, e.find('\n')) : e.substr(pos);
    line = line.substr(0, line.find('\n'));
    size_t q = line.find('\'');
    if (q != std::string::npos) line = line.substr(0, q);
    while (!line.empty() && (line.back() == ' ' || line.back() == ':')) line.pop_back();
    return line;
}

std::string json_escape(const std::string& s) {
    std::string o;
    for (char c : s) {
        if (c == '"' || c == '\\') { o += '\\'; o += c; }
        else if (c == '\n') o += "\\n";
        else if ((unsigned char)c < 0x20) { char b[8]; snprintf(b, sizeof b, "\\u%04x", c); o += b; }
        else o += c;
    }
    return o;
}

}  // namespace

int main(int argc, char** argv) {
    fs::path corpus = "out/shaders", out = "out/shader_precompile", ref = "scratch/rsx_shader_cache_v2";
    fs::path elf = "game/PS3_GAME/USRDIR/EBOOT.elf";  // --elf "" to skip
    unsigned threads = std::max(1u, std::thread::hardware_concurrency());
    bool compile = true;
    for (int i = 1; i < argc; i++) {
        std::string a = argv[i];
        auto next = [&]() -> std::string { return i + 1 < argc ? argv[++i] : ""; };
        if (a == "--corpus") corpus = next();
        else if (a == "--out") out = next();
        else if (a == "--ref") ref = next();
        else if (a == "--threads") threads = (unsigned)std::max(1, atoi(next().c_str()));
        else if (a == "--no-compile") compile = false;
        else if (a == "--elf") elf = next();
        else { fprintf(stderr, "usage: %s [--corpus D] [--out D] [--ref D] [--elf F] [--threads N] [--no-compile]\n", argv[0]); return 2; }
    }
    if (fs::exists(ref) && fs::exists(out) && fs::equivalent(ref, out)) {
        fprintf(stderr, "--out must not be the --ref cache directory\n");
        return 2;
    }

    // Reference names, with a self-check of the hash and header layout.
    std::map<std::string, std::string> ref_src;  // name -> embedded HLSL
    int ref_bad = 0;
    if (fs::exists(ref)) {
        for (auto& e : fs::directory_iterator(ref)) {
            if (e.path().extension() != ".bin") continue;
            auto d = read_file(e.path());
            CacheHeader h = {};
            if (d.size() < sizeof h) { ref_bad++; continue; }
            memcpy(&h, d.data(), sizeof h);
            if (h.magic != kCacheMagic || h.version != kCacheVersion || sizeof h + h.source_length > d.size()) {
                ref_bad++;
                continue;
            }
            std::string src((const char*)d.data() + sizeof h, h.source_length);
            if (cache_name((char)h.stage, src) != e.path().stem().string()) { ref_bad++; continue; }
            ref_src[e.path().stem().string()] = src;
        }
    }
    fprintf(stderr, "ref: %zu cache files in %s (%d rejected)\n", ref_src.size(), ref.string().c_str(), ref_bad);
    if (ref_bad) {
        fprintf(stderr, "ref files do not match the expected header/hash: format drift, stopping\n");
        return 1;
    }

    // Corpus: unique microcode only (shader_extract.py writes .ucode once per hash).
    std::vector<Program> progs;
    for (auto [kind, stage] : {std::pair<const char*, char>{"vp", 'V'}, {"fp", 'P'}}) {
        std::vector<fs::path> files;
        for (auto& e : fs::directory_iterator(corpus / kind))
            if (e.path().extension() == ".ucode") files.push_back(e.path());
        std::sort(files.begin(), files.end());
        for (auto& f : files) {
            Program p;
            p.stage = stage;
            p.id = f.stem().string();
            p.ucode = read_file(f);
            p.cgb = read_file(fs::path(f).replace_extension(".cgb"));
            progs.push_back(std::move(p));
        }
    }
    if (progs.empty()) { fprintf(stderr, "no .ucode files under %s\n", corpus.string().c_str()); return 1; }

    // Shaders built into the executable (docs/AOT_SHADERS_PRECOMPILE.md, "ELF
    // shaders"): bare CGB records, and Cg binaries (CgBinaryProgram: profile
    // 7003 sce_vp_rsx / 7004 sce_fp_rsx, revision 6, ucode size at +0x18 and
    // ucode offset at +0x1C from the header). Ids are elf_<file offset>.
    int elf_added = 0;
    if (!elf.empty() && fs::exists(elf)) {
        const auto d = read_file(elf);
        auto be32 = [&](size_t o) { return (uint32_t)d[o] << 24 | (uint32_t)d[o + 1] << 16 | (uint32_t)d[o + 2] << 8 | d[o + 3]; };
        std::set<std::vector<uint8_t>> known;
        for (auto& p : progs) known.insert(p.ucode);
        auto add = [&](char stage, size_t at, size_t uo, size_t us) {
            if (us == 0 || us % 16 || uo + us > d.size()) return;
            Program p;
            p.stage = stage;
            char id[32];
            snprintf(id, sizeof id, "elf_%08zX", at);
            p.id = id;
            p.ucode.assign(d.begin() + uo, d.begin() + uo + us);
            if (!known.insert(p.ucode).second) return;
            p.cgb.assign(0x20, 0);  // no CGB header: base guesses (ctrl 0) apply
            p.cgb[8] = (uint8_t)(us >> 8), p.cgb[9] = (uint8_t)us;
            p.cgb.insert(p.cgb.end(), p.ucode.begin(), p.ucode.end());
            progs.push_back(std::move(p));
            elf_added++;
        };
        for (size_t o = 0; o + 0x20 <= d.size(); o += 4) {
            if (!memcmp(&d[o], "CGB\0", 4)) {
                const uint32_t us = (uint32_t)d[o + 8] << 8 | d[o + 9];
                add(d[o + 0x0A] == 1 ? 'P' : 'V', o, o + 0x20, us);
            } else {
                const uint32_t prof = be32(o);
                if ((prof == 7003 || prof == 7004) && be32(o + 4) == 6) {
                    const uint32_t total = be32(o + 8), us = be32(o + 0x18), uo = be32(o + 0x1C);
                    if (total <= 0x10000 && uo + us <= total) add(prof == 7004 ? 'P' : 'V', o, o + uo, us);
                }
            }
        }
    }
    fprintf(stderr, "elf: %d extra programs from %s\n", elf_added, elf.empty() ? "(none)" : elf.string().c_str());

    // Decompile (single thread: branch base/bits are decompiler globals).
    for (auto& p : progs) (p.stage == 'V' ? build_vp : build_fp)(p);

    // Match every variant against --ref; pick the jobs to compile.
    fs::create_directories(out / "cache");
    fs::create_directories(out / "hlsl" / "vp");
    fs::create_directories(out / "hlsl" / "fp");
    std::unordered_map<std::string, CompileJob> jobs;  // by cache name (dedupe)
    std::map<std::string, std::vector<std::string>> ref_hit_by;  // ref name -> program/variant
    for (auto& p : progs) {
        for (auto& v : p.variants) {
            v.name = cache_name(p.stage, v.hlsl);
            const bool hit = ref_src.count(v.name) != 0;
            if (hit) {
                p.hits.push_back(v.label);
                ref_hit_by[v.name].push_back(p.id + " " + v.label);
            }
            if (v.base || hit) {
                auto& j = jobs[v.name];
                j.stage = p.stage;
                j.hlsl = &v.hlsl;
                j.name = v.name;
                j.want_file = true;
            }
            if (v.base)
                write_file(out / "hlsl" / (p.stage == 'V' ? "vp" : "fp") / (p.id + ".hlsl"), v.hlsl.data(), v.hlsl.size());
        }
    }

    std::vector<CompileJob*> list;
    for (auto& kv : jobs) list.push_back(&kv.second);
    if (compile) {
        std::atomic<size_t> next{0}, done{0};
        std::vector<std::thread> pool;
        const DWORD t0 = GetTickCount();
        for (unsigned t = 0; t < threads; t++)
            pool.emplace_back([&] {
                for (size_t i; (i = next++) < list.size();) {
                    compile_one(*list[i], out / "cache");
                    size_t d = ++done;
                    if (d % 250 == 0) fprintf(stderr, "compiled %zu/%zu\n", d, list.size());
                }
            });
        for (auto& t : pool) t.join();
        fprintf(stderr, "D3DCompile: %zu shaders in %.1f s on %u threads\n", list.size(),
                (GetTickCount() - t0) / 1000.0, threads);
    }
    for (auto& p : progs)
        for (auto& v : p.variants)
            if (v.base) {
                auto it = jobs.find(v.name);
                if (it != jobs.end()) p.base_compile_error = it->second.error;
            }

    // ---- report ----
    struct Count { int total = 0, decompile_fail = 0, compile_fail = 0, clean = 0, matched = 0; };
    Count c[2];
    std::map<std::string, int> fail_cats;
    std::map<std::string, std::string> fail_example;
    std::map<std::string, int> hit_labels;
    int vp_txl = 0, vp_bb = 0, vp_base_sens = 0, vp_inexact = 0;
    std::map<int, int> vp_relbits_hist;
    std::map<uint32_t, int> fp_ctrl_guess_hist;
    int fp_with_ife = 0, fp_ife_total = 0;
    int ctrl_guess_agree = 0, ctrl_guess_disagree = 0;
    std::vector<std::string> ctrl_disagree_examples;
    for (auto& p : progs) {
        Count& k = c[p.stage == 'P'];
        k.total++;
        if (!p.decompile_error.empty()) {
            k.decompile_fail++;
            fail_cats[std::string(p.stage == 'V' ? "VP" : "FP") + " decompile: " + p.decompile_error]++;
            continue;
        }
        bool has_base = std::any_of(p.variants.begin(), p.variants.end(), [](const Variant& v) { return v.base; });
        if (compile && has_base) {
            if (p.base_compile_error.empty()) k.clean++;
            else {
                k.compile_fail++;
                std::string cat = std::string(p.stage == 'V' ? "VP" : "FP") + " " + error_category(p.base_compile_error);
                fail_cats[cat]++;
                if (!fail_example.count(cat)) fail_example[cat] = p.id + ": " + p.base_compile_error.substr(0, 400);
            }
        }
        if (!p.hits.empty()) k.matched++;
        for (auto& h : p.hits) hit_labels[std::string(1, p.stage) + " " + h]++;
        if (p.stage == 'V') {
            vp_txl += p.vp_txl_mask != 0;
            vp_bb += p.vp_branch_bits_used;
            if (p.vp_branch_bits_used) vp_relbits_hist[p.vp_branch_bits_relevant]++;
            vp_base_sens += p.vp_branch_base_sensitive;
            vp_inexact += !p.vp_input_exact;
        } else {
            fp_ctrl_guess_hist[p.fp_ctrl_guess]++;
            fp_with_ife += p.fp_ife_count > 0;
            fp_ife_total += p.fp_ife_count;
            for (auto& h : p.hits) {
                unsigned ctrl = 0;
                sscanf(h.c_str(), "ctrl=0x%X", &ctrl);
                if (ctrl == p.fp_ctrl_guess) ctrl_guess_agree++;
                else {
                    ctrl_guess_disagree++;
                    if (ctrl_disagree_examples.size() < 10) {
                        char b[160];
                        snprintf(b, sizeof b, "%s guess=0x%02X hit=%s hdr+0x0C..0x1F=", p.id.c_str(), p.fp_ctrl_guess, h.c_str());
                        std::string s = b;
                        for (int i = 0x0C; i < 0x20; i++) { char x[4]; snprintf(x, sizeof x, "%02X", p.fp_hdr[i]); s += x; }
                        ctrl_disagree_examples.push_back(s);
                    }
                }
            }
        }
    }
    int ref_v = 0, ref_p = 0, ref_v_hit = 0, ref_p_hit = 0;
    std::vector<std::string> ref_unmatched;
    for (auto& kv : ref_src) {
        const bool v = kv.first[0] == 'V';
        (v ? ref_v : ref_p)++;
        if (ref_hit_by.count(kv.first)) (v ? ref_v_hit : ref_p_hit)++;
        else ref_unmatched.push_back(kv.first);
    }

    std::string r;
    auto line = [&](const char* fmt, auto... a) { char b[2048]; snprintf(b, sizeof b, fmt, a...); r += b; r += '\n'; };
    line("bl_shader_precompile report (SHADER_DISK_CACHE_VERSION %u, runtime defaults: vertex mode C, FP constants buffered)", kCacheVersion);
    line("corpus %s, ref %s", corpus.string().c_str(), ref.string().c_str());
    line("");
    for (int s = 0; s < 2; s++)
        line("%s: %d unique programs, %d decompile failures, %d base variant compile clean, %d compile failures, %d programs with a variant in ref",
             s ? "FP" : "VP", c[s].total, c[s].decompile_fail, c[s].clean, c[s].compile_fail, c[s].matched);
    line("");
    line("ref cache files matched by name (byte-identical HLSL): VS %d/%d, PS %d/%d, total %d/%zu",
         ref_v_hit, ref_v, ref_p_hit, ref_p, ref_v_hit + ref_p_hit, ref_src.size());
    line("");
    line("failure categories:");
    for (auto& kv : fail_cats) line("  %5d  %s", kv.second, kv.first.c_str());
    for (auto& kv : fail_example) line("  e.g. [%s] %s", kv.first.c_str(), kv.second.c_str());
    line("");
    line("matched variant labels (program count):");
    for (auto& kv : hit_labels) line("  %5d  %s", kv.second, kv.first.c_str());
    line("");
    line("FP SHADER_CONTROL guess from CGB header (+0x1B & 0x0E, 0x40 clear): agrees with %d ref hits, disagrees with %d",
         ctrl_guess_agree, ctrl_guess_disagree);
    for (auto& kv : fp_ctrl_guess_hist) line("  guess 0x%02X: %d programs", kv.first, kv.second);
    for (auto& s : ctrl_disagree_examples) line("  disagree: %s", s.c_str());
    line("");
    line("VP: %d use TXL (vertex textures), %d use BRB/CLB branch bits, %d change text with the load slot (absolute branches), %d inexact input analysis",
         vp_txl, vp_bb, vp_base_sens, vp_inexact);
    line("FP: %d programs contain IFE (%d IFE instructions); fold variants are labelled 'fold' (k keep, T true, F false per IFE)",
         fp_with_ife, fp_ife_total);
    for (auto& kv : vp_relbits_hist) line("  %d programs depend on %d branch bits", kv.second, kv.first);
    line("");
    line("ref files with no offline match (%zu):", ref_unmatched.size());
    for (auto& n : ref_unmatched) line("  %s", n.c_str());
    line("");
    line("ref files matched by more than one program/variant:");
    for (auto& kv : ref_hit_by)
        if (kv.second.size() > 1) {
            std::string s;
            for (auto& x : kv.second) s += (s.empty() ? "" : "; ") + x;
            line("  %s <- %s", kv.first.c_str(), s.c_str());
        }
    write_file(out / "report.txt", r.data(), r.size());
    fputs(r.c_str(), stdout);

    std::string j = "{\n \"programs\": [\n";
    for (size_t i = 0; i < progs.size(); i++) {
        auto& p = progs[i];
        std::string base_name;
        for (auto& v : p.variants) if (v.base) base_name = v.name;
        j += "  {\"stage\":\"" + std::string(1, p.stage) + "\",\"id\":\"" + p.id + "\",\"instrs\":" + std::to_string(p.instrs) +
             ",\"variants\":" + std::to_string(p.variants.size()) + ",\"base\":\"" + base_name + "\"";
        if (p.stage == 'V')
            j += ",\"input_mask\":\"" + hex(p.vp_input_mask) + "\",\"txl_mask\":\"" + hex(p.vp_txl_mask) +
                 "\",\"branch_bits_used\":" + std::to_string(p.vp_branch_bits_used) +
                 ",\"branch_base_sensitive\":" + std::to_string(p.vp_branch_base_sensitive);
        else
            j += ",\"units\":\"" + hex(p.fp_units) + "\",\"ctrl_guess\":\"" + hex(p.fp_ctrl_guess) + "\"";
        j += ",\"decompile_error\":\"" + json_escape(p.decompile_error) + "\",\"compile_error\":\"" +
             json_escape(p.base_compile_error) + "\",\"hits\":[";
        for (size_t h = 0; h < p.hits.size(); h++) j += (h ? ",\"" : "\"") + p.hits[h] + "\"";
        j += "]}";
        j += i + 1 < progs.size() ? ",\n" : "\n";
    }
    j += " ],\n \"ref_unmatched\": [";
    for (size_t i = 0; i < ref_unmatched.size(); i++) j += (i ? ",\"" : "\"") + ref_unmatched[i] + "\"";
    j += "]\n}\n";
    write_file(out / "report.json", j.data(), j.size());
    return 0;
}
