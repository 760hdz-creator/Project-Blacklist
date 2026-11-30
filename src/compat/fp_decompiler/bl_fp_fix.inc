/* Project Blacklist (session C): RSX fragment-program decompiler fixes.
 *
 * #included into a patched copy of upstream libs/video/rsx_fp_decompiler.c
 * (src/compat/fp_decompiler/fp_patch.cmake), in front of
 * rsx_fp_decompile_internal. Upstream is never edited. Findings come from
 * session E's checker (tools/fp_check, RSX_FP_SPEC.md); the semantics follow
 * RPCS3 FragmentProgramDecompiler SetDst and RegisterDependencyPass.
 *
 *  1. Destination precision. OPDEST bits 22-23 name a precision for the
 *     result: HALF on an fp32 register sends |x| >= 65536 to +-inf (and
 *     denormals to 0), FIXED12 clamps to [-2, 2], FIXED9 to [-1, 1] (NaN,
 *     -0 and denormals become +0 first). An fp16 destination implies HALF.
 *     Saturate replaces the clamp. NRM MAX MIN COS SIN REFL FRC LIT LIF LG2,
 *     MOV h <- h and UP2 with HALF are exempt from the clamp.
 *  4. fp16 rounding. Every write to an h register keeps 10 mantissa bits
 *     (truncated) and converts to half (RPCS3 _builtin_f16_trunc), so later
 *     compares (SGE ...) and LG2 see the fp16 value the hardware holds.
 *  2. Register aliasing. On NV40 h(2n) and h(2n+1) are the fp16 halves of
 *     r(n): r(n).x = h(2n).x | h(2n).y << 16, r(n).y = h(2n).zw,
 *     r(n).z = h(2n+1).xy, r(n).w = h(2n+1).zw. A program that writes one view
 *     and reads the other (or exports through it) gets a uint4 u[48] bit image
 *     of the r file, and every write updates the other view from it.
 *  3. Packed words. A word whose upper 16 bits FXC can prove are zero is an
 *     fp32 denormal, and FXC folds asuint(asfloat(word)) to 0 at compile time
 *     (out/fp_check/bis_0682: PK2(h0.zw) with h0.w never written, then UPB).
 *     Packs therefore store their raw word in u[], MOV r <- r copies raw bits,
 *     and unpacks of an r register read u[] through uint helpers; the word
 *     never round-trips through a float.
 *
 * BL_FP_FIX=0 turns all of it off (upstream output, for A/B runs); any other
 * value is a mask of the parts kept: 1 = destination precision (1), 2 = fp16
 * rounding (4), 4 = aliasing and raw packed words (2, 3), 8 = flow-control
 * condition on any lane (below). Unset = 15 (all on). Bit 2 was off 2026-11-29..30 after the fpab bisect
 * (masks 3/7/15 left 81-90% of the left wall black); that black came from dropped NV0039 texture copies
 * (streamed textures with zero mips / stale data, fixed in src/compat/gcm_2d/bl_nv0039.inc). fb_run115
 * (BL_FP_FIX=15 + that fix) frame 14400 matches the mask-13 run (13.4% vs 14.7% black pixels). The SRC2
 * abs decode fix in fp_patch.cmake is a plain decode correction and stays on.
 */

typedef struct {
    int on;          /* fixes active */
    int need_bits;   /* program gets the u[] bit image (findings 2 and 3) */
} BlFpProg;

static int bl_fp_fix_enabled(void)
{
    const char* e = ps3_env_once("BL_FP_FIX");
    return (e && e[0]) ? (int)(strtoul(e, NULL, 0) & 15u) : 15;
}

static int bl_fp_is_pack(u32 op)
{
    return op == OP_PK4B || op == OP_PK4UB || op == OP_PK2US || op == OP_PK2H || op == OP_PKG;
}

static int bl_fp_is_unpack(u32 op)
{
    return op == OP_UP4B || op == OP_UP4UB || op == OP_UP2US || op == OP_UP2H || op == OP_UPG;
}

/* r-word lanes covered by the components of a swizzle / write mask on
 * register `idx` of file `half`: returns the word index in *word and a lane
 * mask (bit k = r(word) lane k). */
static u32 bl_fp_lanes(u32 idx, int half, u32 comp_mask, u32* word)
{
    if (!half) { *word = idx; return comp_mask & 15u; }
    *word = idx >> 1;
    u32 lanes = 0;
    for (u32 c = 0; c < 4; c++)
        if (comp_mask & (1u << c)) lanes |= 1u << ((idx & 1u) * 2u + (c >> 1));
    return lanes;
}

static u32 bl_fp_swz_mask(u32 w)
{
    u32 m = 0;
    for (int i = 0; i < 4; i++) m |= 1u << ((w >> (FP_SRC_SWZ_SHIFT + 2 * i)) & 3u);
    return m;
}

/* Static scan: which r words are written through one view and read through
 * the other, and whether an unpack reads an r register. Walks the program the
 * way the body loop does (an inline constant follows any CONST source). */
static void bl_fp_prescan(const u8* ucode, u32 max_bytes, u32 ctrl, BlFpProg* bp)
{
    memset(bp, 0, sizeof *bp);
    bp->on = bl_fp_fix_enabled();
    if (!bp->on || !ucode) return;
    u8 wr[64], wh[64], rr[64], rh[64];
    memset(wr, 0, sizeof wr); memset(wh, 0, sizeof wh);
    memset(rr, 0, sizeof rr); memset(rh, 0, sizeof rh);
    int up_r = 0;
    u32 off = 0;
    while (off + 16 <= max_bytes) {
        const u32 w0 = rsx_fp_read_word(ucode + off + 0);
        const u32 w1 = rsx_fp_read_word(ucode + off + 4);
        const u32 w2 = rsx_fp_read_word(ucode + off + 8);
        const u32 w3 = rsx_fp_read_word(ucode + off + 12);
        off += 16;
        const u32 sw[3] = { w1, w2, w3 };
        int has_k = 0;
        for (int i = 0; i < 3; i++)
            if (((sw[i] & FP_REG_TYPE_MASK) >> FP_REG_TYPE_SHIFT) == FP_REG_TYPE_CONST) has_k = 1;
        if (has_k && off + 16 <= max_bytes) off += 16;
        const u32 op = (w0 & FP_OPCODE_MASK) >> FP_OPCODE_SHIFT;
        if (!(w2 & FP_BRANCH)) {
            for (int i = 0; i < 3; i++) {
                if (((sw[i] & FP_REG_TYPE_MASK) >> FP_REG_TYPE_SHIFT) != FP_REG_TYPE_TEMP) continue;
                const u32 idx = (sw[i] & FP_SRC_REG_MASK) >> FP_SRC_REG_SHIFT;
                const int half = (sw[i] & FP_SRC_HALF) ? 1 : 0;
                u32 word;
                const u32 lanes = bl_fp_lanes(idx, half, bl_fp_swz_mask(sw[i]), &word);
                if (half) rh[word & 63u] |= (u8)lanes; else rr[word & 63u] |= (u8)lanes;
                if (i == 0 && !half && bl_fp_is_unpack(op)) up_r = 1;
            }
            if (!(w0 & FP_OUT_NONE) && op != OP_NOP && op != OP_KIL && op != OP_FENCT && op != OP_FENCB) {
                const u32 idx = (w0 & FP_OUT_REG_MASK) >> FP_OUT_REG_SHIFT;
                const int half = (w0 & FP_OUT_HALF) ? 1 : 0;
                u32 cm = (w0 >> FP_OUT_MASK_SHIFT) & 15u;
                if (!cm) cm = 15u;
                u32 word;
                const u32 lanes = bl_fp_lanes(idx, half, cm, &word);
                if (half) wh[word & 63u] |= (u8)lanes; else wr[word & 63u] |= (u8)lanes;
            }
        }
        if (w0 & FP_END) break;
    }
    if (ctrl != RSX_FP_CTRL_AUTO) {
        if (ctrl & FP_CTRL_32BIT_EXPORTS) { rr[0] |= 15u; rr[2] |= 15u; rr[3] |= 15u; rr[4] |= 15u; }
        else { rh[0] |= 3u; rh[2] |= 3u; rh[3] |= 3u; rh[4] |= 3u; }   /* h0 h4 h6 h8 */
        if (ctrl & 0xEu) rr[1] |= 4u;                                     /* depth = r1.z */
    }
    int alias = 0;
    for (int n = 0; n < 64; n++)
        if ((wh[n] & rr[n]) || (wr[n] & rh[n])) alias = 1;
    bp->need_bits = (bp->on & 4) && (alias || up_r);
}

static void bl_fp_body_init(Out* o, const BlFpProg* bp)
{
    if (bp->need_bits)
        out_puts(o, "    uint4 u[48]; [unroll] for (int _j = 0; _j < 48; _j++) u[_j] = (uint4)0;\n");
}

/* The raw 32-bit word an unpack reads from r source s0, or 0 when the
 * operand needs float semantics (a precision clamp). */
static int bl_fp_src_bits(const Src* s, char* buf, u32 n)
{
    if (s->type != FP_REG_TYPE_TEMP || s->half || s->prec || s->index >= 48u) return 0;
    const char* pre = s->negate ? "(" : "";
    char core[64];
    snprintf(core, sizeof core, s->abs ? "(u[%u].%c & 0x7FFFFFFFu)" : "u[%u].%c", s->index, s->swz[0]);
    snprintf(buf, n, "%s%s%s", pre, core, s->negate ? " ^ 0x80000000u)" : "");
    return 1;
}

/* Replaces upstream's destination write (the block under
 * "if (handled && (has_dest || set_cond))"). Returns 0 when the fixes are off
 * so upstream's own emission runs. */
static int bl_fp_emit_write(Out* o, const BlFpProg* bp, int handled, int has_dest, int set_cond,
                            u32 w0, u32 w2, u32 opcode, const char* rhs, const Src* s0,
                            int is_uncond, int is_never, u32 cc_read, u32 cc_write,
                            const char* cswz, const char* cmp_op,
                            int wrote[2][FP_MAX_COLOR_TARGETS])
{
    if (!bp->on) return 0;
    if (!(handled && (has_dest || set_cond))) return 1;
    if (is_never) return 1;   /* no exec_if bit: neither the register nor CC changes */

    const u32 dst_idx = (w0 & FP_OUT_REG_MASK) >> FP_OUT_REG_SHIFT;
    const int dst_half = (w0 & FP_OUT_HALF) ? 1 : 0;
    const char* reg = dst_half ? "h" : "r";
    char m[5];
    dest_mask(w0, m);
    const u32 res_scale = (w2 >> 28) & 0x7u;
    static const char* scale_txt[8] = { "", " * 2.0", " * 4.0", " * 8.0",
                                        "", " / 2.0", " / 4.0", " / 8.0" };

    /* Finding 1 and 4: saturate, else the destination precision clamp; then
     * fp16 rounding on an h destination. */
    char mods[160] = "";
    if (has_dest) {
        if (!(bp->on & 1)) {
            if (w0 & FP_OUT_SAT) strcat(mods, " _v = saturate(_v);");
        } else if (w0 & FP_OUT_SAT) {
            strcat(mods, " _v = saturate(_v);");
        } else {
            const u32 dprec = (w0 >> 22) & 3u;
            const u32 prec = dprec ? dprec : (dst_half ? 1u : 0u);
            const int exempt =
                opcode == OP_NRM || opcode == OP_MAX || opcode == OP_MIN || opcode == OP_COS ||
                opcode == OP_SIN || opcode == OP_RFL || opcode == OP_FRC || opcode == OP_LIT ||
                opcode == OP_LIF || opcode == OP_LG2 ||
                (opcode == OP_MOV && dst_half && s0->type == FP_REG_TYPE_TEMP && s0->half) ||
                (opcode == OP_UP2H && prec == 1u);
            if (!exempt) {
                if (prec == 1u && !dst_half) strcat(mods, " _v = _rsx_dp_half(_v);");
                else if (prec == 2u)         strcat(mods, " _v = _rsx_dp_clamp(_v, 2.0);");
                else if (prec == 3u)         strcat(mods, " _v = _rsx_dp_clamp(_v, 1.0);");
            }
        }
        if (dst_half && (bp->on & 2)) strcat(mods, " _v = _rsx_q16(_v);");
    }

    /* Finding 3: an unpack of an r register reads its raw word. */
    char rhs2[700];
    const char* body = rhs;
    char bits[96];
    if (bp->need_bits && bl_fp_is_unpack(opcode) && bl_fp_src_bits(s0, bits, sizeof bits)) {
        switch (opcode) {
        case OP_UP4UB: snprintf(rhs2, sizeof rhs2, "_rsx_up4ub_u(%s)", bits); break;
        case OP_UP4B:  snprintf(rhs2, sizeof rhs2, "_rsx_up4b_u(%s)", bits); break;
        case OP_UP2US: snprintf(rhs2, sizeof rhs2, "_rsx_up2us_u(%s)", bits); break;
        case OP_UP2H:  snprintf(rhs2, sizeof rhs2, "_rsx_up2h_u(%s)", bits); break;
        default:       snprintf(rhs2, sizeof rhs2, "_rsx_srgb2lin(_rsx_up4ub_u(%s))", bits); break;
        }
        body = rhs2;
    }

    char buf[1600];
    snprintf(buf, sizeof buf, "    { float4 _v = (float4)(%s)%s;%s\n", body, scale_txt[res_scale], mods);
    out_puts(o, buf);

    const int bits_on = bp->need_bits && has_dest && dst_idx < 48u;
    if (bits_on && !dst_half) {
        /* The word this write stores: a pack's raw result, a plain r -> r
         * move's source bits, else the bits of the float result. */
        const size_t rl = strlen(body);
        char src_bits[96];
        if (bl_fp_is_pack(opcode) && !mods[0] && !scale_txt[res_scale][0] &&
            !strncmp(body, "asfloat(", 8) && rl > 9 && body[rl - 1] == ')') {
            snprintf(buf, sizeof buf, "      uint4 _b = (uint4)(%.*s);\n", (int)(rl - 9), body + 8);
        } else if (opcode == OP_MOV && !mods[0] && !scale_txt[res_scale][0] &&
                   s0->type == FP_REG_TYPE_TEMP && !s0->half && !s0->abs && !s0->negate &&
                   !s0->prec && s0->index < 48u) {
            snprintf(buf, sizeof buf, "      uint4 _b = u[%u].%s;\n", s0->index, s0->swz);
        } else {
            snprintf(buf, sizeof buf, "      uint4 _b = asuint(_v);\n");
        }
        out_puts(o, buf);
    }

    if (!is_uncond)
        snprintf(buf, sizeof buf, "      float4 _p = (float4)((cc%u).%s %s (float4)0.0);\n",
                 cc_read, cswz, cmp_op), out_puts(o, buf);
    if (has_dest) {
        if (is_uncond)
            snprintf(buf, sizeof buf, "      %s[%u].%s = _v.%s;\n", reg, dst_idx, m, m);
        else
            snprintf(buf, sizeof buf, "      %s[%u].%s = (_p.%s != 0.0) ? _v.%s : %s[%u].%s;\n",
                     reg, dst_idx, m, m, m, reg, dst_idx, m);
        out_puts(o, buf);
        if (bits_on && !dst_half) {
            if (is_uncond)
                snprintf(buf, sizeof buf, "      u[%u].%s = _b.%s;\n", dst_idx, m, m);
            else
                snprintf(buf, sizeof buf, "      u[%u].%s = (_p.%s != 0.0) ? _b.%s : u[%u].%s;\n",
                         dst_idx, m, m, m, dst_idx, m);
            out_puts(o, buf);
            /* r(n) lane k -> h(2n + k/2) components 2(k&1), 2(k&1)+1 */
            for (const char* c = m; *c; c++) {
                const u32 k = (u32)(*c == 'w' ? 3 : *c - 'x');
                const u32 hi = dst_idx * 2u + (k >> 1);
                if (hi >= 48u) continue;
                snprintf(buf, sizeof buf,
                         "      h[%u].%s = float2(f16tof32(u[%u].%c & 0xFFFFu), f16tof32(u[%u].%c >> 16));\n",
                         hi, (k & 1u) ? "zw" : "xy", dst_idx, *c, dst_idx, *c);
                out_puts(o, buf);
            }
        } else if (bits_on) {
            /* h(i) component c -> r(i/2) lane (i&1)*2 + c/2, half c&1 */
            const u32 n = dst_idx >> 1;
            for (const char* c = m; *c; c++) {
                const u32 ci = (u32)(*c == 'w' ? 3 : *c - 'x');
                const char lane = "xyzw"[(dst_idx & 1u) * 2u + (ci >> 1)];
                snprintf(buf, sizeof buf,
                         "      u[%u].%c = (u[%u].%c & %s) | (f32tof16(h[%u].%c) << %u); r[%u].%c = asfloat(u[%u].%c);\n",
                         n, lane, n, lane, (ci & 1u) ? "0x0000FFFFu" : "0xFFFF0000u",
                         dst_idx, *c, (ci & 1u) ? 16u : 0u, n, lane, n, lane);
                out_puts(o, buf);
            }
        }
    }
    if (set_cond) {
        /* CC takes the written register value (the raw result without a
         * destination), only on the components that passed exec_if. */
        char val[32];
        if (has_dest) snprintf(val, sizeof val, "%s[%u].%s", reg, dst_idx, m);
        else          snprintf(val, sizeof val, "_v.%s", m);
        if (is_uncond)
            snprintf(buf, sizeof buf, "      cc%u.%s = %s;\n", cc_write, m, val);
        else
            snprintf(buf, sizeof buf, "      cc%u.%s = (_p.%s != 0.0) ? %s : cc%u.%s;\n",
                     cc_write, m, m, val, cc_write, m);
        out_puts(o, buf);
    }
    out_puts(o, "    }\n");

    if (has_dest) {
        const int target = fp_export_target(dst_idx, dst_half);
        if (target >= 0) wrote[dst_half][target] = 1;
    }
    return 1;
}

/* Helpers the body above calls, only where it calls them. */
static void bl_fp_preamble(Out* p, const char* body)
{
    const int q16 = strstr(body, "_rsx_q16(") != NULL;
    const int dph = strstr(body, "_rsx_dp_half(") != NULL;
    if (q16 || dph)
        out_puts(p, "#define _RSX_INF4(v) (((v) > 0.0) ? asfloat(0x7F800000u) : asfloat(0xFF800000u))\n");
    if (q16) out_puts(p,
        "float4 _rsx_q16(float4 v) { float4 t = asfloat(asuint(v) & 0xFFFFE000u);"
        " return (abs(t) >= 65536.0) ? _RSX_INF4(t) : f16tof32(f32tof16(t)); }\n");
    if (dph) out_puts(p,
        "float4 _rsx_dp_half(float4 v) { return (abs(v) >= 65536.0) ? _RSX_INF4(v) : v; }\n");
    if (strstr(body, "_rsx_dp_clamp(")) out_puts(p,
        "float4 _rsx_dp_clamp(float4 v, float m) { return clamp((v == v) ? v : (float4)0, -m, m); }\n");
    if (strstr(body, "_rsx_up4ub_u(")) out_puts(p,
        "float4 _rsx_up4ub_u(uint u) { return float4(u & 255u, (u >> 8) & 255u, (u >> 16) & 255u, (u >> 24) & 255u) / 255.0; }\n");
    if (strstr(body, "_rsx_up4b_u(")) out_puts(p,
        "float4 _rsx_up4b_u(uint u) { int4 b = int4(u & 255u, (u >> 8) & 255u, (u >> 16) & 255u, (u >> 24) & 255u); b = (b << 24) >> 24; return clamp((float4)b / 127.0, -1.0, 1.0); }\n");
    if (strstr(body, "_rsx_up2us_u(")) out_puts(p,
        "float4 _rsx_up2us_u(uint u) { return float4(u & 65535u, u >> 16, u & 65535u, u >> 16) / 65535.0; }\n");
    if (strstr(body, "_rsx_up2h_u(")) out_puts(p,
        "float4 _rsx_up2h_u(uint u) { return float4(f16tof32(u & 65535u), f16tof32(u >> 16), f16tof32(u & 65535u), f16tof32(u >> 16)); }\n");
}

/* Flow control (IFE/LOOP/REP/BRK): RPCS3 takes the branch when ANY of the four
 * cond-swizzled CC lanes passes the exec_if test (FragmentProgramDecompiler
 * GetRawCond/GetCond, GLSLInterpreter FragmentInterpreter.glsl check_cond, rev
 * 37ef9308; found by session E). Upstream tested lane 0 of the swizzle only, so an
 * IFE with a non-broadcast condition swizzle whose lanes disagree took the wrong
 * side. "!=" (LT|GT) stays true on NaN, as in RPCS3. Mask bit 8 of BL_FP_FIX. */
static void bl_fp_branch_cond(char* cond, size_t n, u32 cc_read, const char* cswz, const char* cmp_op)
{
    if (bl_fp_fix_enabled() & 8)
        snprintf(cond, n, "any(cc%u.%s %s (float4)0.0)", cc_read, cswz, cmp_op);
    else
        snprintf(cond, n, "cc%u.%c %s 0.0", cc_read, cswz[0], cmp_op);
}
