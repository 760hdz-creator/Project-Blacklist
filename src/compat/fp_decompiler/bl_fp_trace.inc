/* Emit the BLFT v2 GPU trace alongside the existing fragment translation. */

/* Live-draw runtime tracer (src/compat/live_draw/bl_fp_trace_rt.inc): set on the RSX thread only while
 * it re-translates the one traced draw, so no other program ever gets the u7 trace buffer. */
extern __declspec(thread) int g_bl_fp_trace_force;
__declspec(thread) int g_bl_fp_trace_force;

static int bl_fp_trace_enabled(const u8* ucode, u32 size)
{
    if (g_bl_fp_trace_force) return 1;
    const char* e = getenv("BL_FP_TRACE"); /* The draw tool can change it between programs. */
    if (!e || !*e) return 0;
    if (!strcmp(e, "all")) return 1;
    if (strlen(e) != 16 || strspn(e, "0123456789abcdefABCDEF") != 16) return 0;
    return strtoull(e, NULL, 16) == rsx_fp_structural_hash(ucode, size, 1469598103934665603ull);
}

/* Track the reference's decode ordinals independently of the emitter's walk.
 * A branch overlays its source words, which can fool the upstream emitter
 * into treating an instruction as a constant. Keep such path errors visible. */
typedef struct { u32 offset, index; } BlFpTraceCursor;

static u32 bl_fp_trace_index(BlFpTraceCursor* c, const u8* ucode, u32 offset)
{
    while (c->offset < offset) {
        const u8* ip = ucode + c->offset;
        const u32 w2 = rsx_fp_read_word(ip + 8);
        const int has_constant = !(w2 & FP_BRANCH) &&
            fp_instruction_has_constant(rsx_fp_read_word(ip + 4), w2, rsx_fp_read_word(ip + 12));
        c->offset += has_constant ? 32u : 16u;
        c->index++;
    }
    return c->offset == offset ? c->index : 0xFFFFFFFFu;
}

/* Keep register reads in the caller's scope. A braced expansion without
 * a trailing semicolon can also be used directly as an if/else body. */
static void bl_fp_trace_preamble(Out* p)
{
    out_puts(p,
        "RWByteAddressBuffer _bl_trace : register(u7);\n"
        "void _bl_finish(uint base, uint steps, uint exports, uint killed, uint has_depth, uint depth) {\n"
        "    if (killed != 0u) { [unroll] for (uint t = 0; t < 4u; ++t) _bl_trace.Store4(base + 32u + 16u * t, (uint4)0); }\n"
        "    _bl_trace.Store4(base + 16u, uint4(exports, killed, has_depth, depth));\n"
        "    _bl_trace.Store(base, steps);\n"
        "}\n"
        "#define BL_TRACE(index, byte_offset) { \\\n"
        "    if (_bl_on) { \\\n"
        "        if (_bl_step < _bl_limit) { \\\n"
        "            uint _bl_at = _bl_base + 4384u + _bl_step * 1584u; \\\n"
        "            _bl_trace.Store4(_bl_at, uint4(index, byte_offset, 0u, 0u)); \\\n"
        "            [loop] for (uint _bl_k = 0; _bl_k < 48u; ++_bl_k) { \\\n"
        "                _bl_trace.Store4(_bl_at + 16u + 16u * _bl_k, asuint(r[_bl_k])); \\\n"
        "                _bl_trace.Store4(_bl_at + 784u + 16u * _bl_k, asuint(h[_bl_k])); \\\n"
        "            } \\\n"
        "            _bl_trace.Store4(_bl_at + 1552u, asuint(cc0)); \\\n"
        "            _bl_trace.Store4(_bl_at + 1568u, asuint(cc1)); \\\n"
        "            ++_bl_step; \\\n"
        "        } else if (!_bl_overflow) { \\\n"
        "            _bl_trace.Store(_bl_base + 8u, 1u); \\\n"
        "            _bl_overflow = true; \\\n"
        "        } \\\n"
        "    } \\\n"
        "}\n");
}

/* Inserted at the start of main's body once the emitter knows whether
 * PSInput already has SV_IsFrontFace. */
static void bl_fp_trace_init(Out* p, u32 constants, int front)
{
    static const char* const inputs[] = {
        "position", "col0", "col1", "fog", "tc0", "tc1", "tc2", "tc3", "tc4", "tc5", "tc6", "tc7"
    };
    char line[256];
    if (constants > 256u) constants = 256u;
    out_puts(p,
        "    uint2 _bl_px = _bl_trace.Load2(8);\n"
        "    bool _bl_on = all((uint2)input.position.xy == _bl_px);\n"
        "    uint _bl_inv = 0xFFFFFFFFu, _bl_step = 0u, _bl_base = 0u, _bl_limit = 0u;\n"
        "    bool _bl_overflow = false;\n"
        "    if (_bl_on) {\n"
        "        _bl_trace.InterlockedAdd(16, 1u, _bl_inv);\n"
        "        if (_bl_inv >= _bl_trace.Load(20)) _bl_on = false;\n"
        "    }\n"
        "    if (_bl_on) {\n"
        "        _bl_base = 64u + _bl_inv * _bl_trace.Load(32);\n"
        "        _bl_limit = _bl_trace.Load(24);\n");
    snprintf(line, sizeof line, "        _bl_trace.Store4(_bl_base, uint4(0u, %s, 0u, %uu));\n",
             front ? "input._rsx_front ? 1u : 0u" : "0xFFFFFFFFu", constants);
    out_puts(p, line);
    for (u32 i = 0; i < sizeof inputs / sizeof inputs[0]; ++i) {
        snprintf(line, sizeof line, "        _bl_trace.Store4(_bl_base + %uu, asuint(input.%s));\n",
                 96u + 16u * i, inputs[i]);
        out_puts(p, line);
    }
    if (constants) {
        snprintf(line, sizeof line,
                 "        [loop] for (uint _bl_k = 0; _bl_k < %uu; ++_bl_k)\n"
                 "            _bl_trace.Store4(_bl_base + 288u + 16u * _bl_k, asuint(fp_constants[_bl_k]));\n",
                 constants);
        out_puts(p, line);
    }
    out_puts(p, "    }\n    // BL_TRACE_BODY\n");
}

static void bl_fp_trace_marker(Out* o, u32 index, u32 offset, int begin)
{
    char line[80];
    snprintf(line, sizeof line, "    %s(%u, %u)\n",
             begin ? "// BL_TRACE_BEGIN" : "BL_TRACE", index, offset);
    out_puts(o, line);
}

#define BL_FP_TRACE_DISCARD "if (_bl_on) { _bl_finish(_bl_base, _bl_step, 0u, 1u, 0u, 0u); } discard;"

static void bl_fp_trace_export(Out* o, u32 targets, int depth)
{
    char line[160];
    out_puts(o, "    if (_bl_on) {\n");
    for (u32 t = 0; t < targets; ++t) {
        if (targets == 1 && !depth)
            snprintf(line, sizeof line, "        _bl_trace.Store4(32u + _bl_base, asuint(_o));\n");
        else
            snprintf(line, sizeof line, "        _bl_trace.Store4(%uu + _bl_base, asuint(_o%u));\n",
                     32u + 16u * t, t);
        out_puts(o, line);
    }
    snprintf(line, sizeof line, "        _bl_finish(_bl_base, _bl_step, %uu, 0u, %du, %s);\n    }\n",
             (1u << targets) - 1u, depth, depth ? "asuint(_out.depth)" : "0u");
    out_puts(o, line);
}

static void bl_fp_trace_kill(Out* o, int uncond, int never, u32 cc, const char* swizzle, const char* cmp)
{
    if (never) return;
    if (!uncond) {
        char line[96];
        snprintf(line, sizeof line, "    if (any(cc%u.%s %s (float4)0)) {\n", cc, swizzle, cmp);
        out_puts(o, line);
    }
    out_puts(o, "    " BL_FP_TRACE_DISCARD "\n");
    if (!uncond) out_puts(o, "    }\n");
}
