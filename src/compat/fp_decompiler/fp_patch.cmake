# Project Blacklist (session C): RSX fragment-program decompiler fixes
# (src/compat/fp_decompiler/bl_fp_fix.inc; findings 1-4 of session E's checker,
# tools/fp_check). Included by the root CMakeLists.txt (bl_patch_upstream) and by
# the host tools that compile the decompiler (tools/fp_check,
# tools/bl_shader_precompile), so every one of them translates the same way.
#
# BL_FP_REPLACE: ANCHOR/REPLACEMENT pairs for libs/video/rsx_fp_decompiler.c, the
# same literal-replacement rules as bl_patch_upstream (each anchor exactly once,
# ";" written as @SEMI@). BL_FP_DEPENDS: files whose change re-runs configure.
set(BL_FP_DIR "${CMAKE_CURRENT_LIST_DIR}")
set(BL_FP_REPLACE
    "static int rsx_fp_decompile_internal("
    "#include \"${BL_FP_DIR}/bl_fp_fix.inc\"
#include \"${BL_FP_DIR}/bl_fp_trace.inc\"
static int rsx_fp_decompile_internal("
    "    if (out_constant_count)
        *out_constant_count = buffered_constant_count@SEMI@"
    "    const int bl_trace = bl_fp_trace_enabled(ucode, max_bytes)@SEMI@
    if (out_constant_count)
        *out_constant_count = buffered_constant_count@SEMI@"
    # Static scan + u[] declaration, right after the register files are declared.
    "    /* RSX_FP_DEBUG=<structural hash hex>:<n>:<reg[.swz]>: in the program"
    "    BlFpProg bl_fp@SEMI@
    bl_fp_prescan(ucode, max_bytes, ctrl, &bl_fp)@SEMI@
    bl_fp_body_init(&o, &bl_fp)@SEMI@
    /* RSX_FP_DEBUG=<structural hash hex>:<n>:<reg[.swz]>: in the program"
    # Record the insertion point after the register files, and the raw ucode
    # offset before the emitter consumes the instruction and any literal.
    "    bl_fp_body_init(&o, &bl_fp)@SEMI@"
    "    bl_fp_body_init(&o, &bl_fp)@SEMI@
    const size_t bl_trace_init_at = o.len@SEMI@
    BlFpTraceCursor bl_trace_cursor = {0, 0}@SEMI@"
    "        off += 16@SEMI@
        count++@SEMI@"
    "        const u32 bl_trace_offset = off@SEMI@
        const u32 bl_trace_pc = bl_trace ? bl_fp_trace_index(&bl_trace_cursor, ucode, off) : 0u@SEMI@
        if (bl_trace) bl_fp_trace_marker(&o, bl_trace_pc, bl_trace_offset, 1)@SEMI@
        off += 16@SEMI@
        count++@SEMI@"
    # Flow ops and KIL have no register write. Record before the transfer so
    # the step is present even when the transfer leaves the current block.
    "        if (is_branch) {
            char cond[64], line[160]@SEMI@"
    "        if (is_branch) {
            if (bl_trace) bl_fp_trace_marker(&o, bl_trace_pc, bl_trace_offset, 0)@SEMI@
            char cond[64], line[160]@SEMI@"
    "            if (is_never) {
                rhs[0] = '\\0'@SEMI@"
    "            if (bl_trace) {
                bl_fp_trace_marker(&o, bl_trace_pc, bl_trace_offset, 0)@SEMI@
                bl_fp_trace_kill(&o, is_uncond, is_never, cc_read, cswz, cmp_op)@SEMI@
            } else if (is_never) {
                rhs[0] = '\\0'@SEMI@"
    "        if (w0 & FP_END) break@SEMI@
    }
    /* A block whose end address"
    "        if (bl_trace && opcode != OP_KIL)
            bl_fp_trace_marker(&o, bl_trace_pc, bl_trace_offset, 0)@SEMI@
        if (w0 & FP_END) break@SEMI@
    }
    /* A block whose end address"
    # Snapshot the pre-filter colors and the actual SV_Depth before returning.
    "    if (targets == 1 && !depth_export) {
        char tail[96]@SEMI@"
    "    if (bl_trace && targets == 1 && !depth_export) {
        char line[64]@SEMI@
        snprintf(line, sizeof line, \"    float4 _o = %s[0]@SEMI@\\n\", export_file)@SEMI@
        out_puts(&o, line)@SEMI@
        bl_fp_trace_export(&o, targets, depth_export)@SEMI@
        out_puts(&o, \"    return (_o == _o) ? _o : (float4)0@SEMI@\\n}\\n\")@SEMI@
    } else if (targets == 1 && !depth_export) {
        char tail[96]@SEMI@"
    "        out_puts(&o, \"    return _out@SEMI@\\n}\\n\")@SEMI@"
    "        if (bl_trace) bl_fp_trace_export(&o, targets, depth_export)@SEMI@
        out_puts(&o, \"    return _out@SEMI@\\n}\\n\")@SEMI@"
    # Alpha and depth-bounds patches can add a discard after decompilation.
    "        \"    const float _rsx_alpha_ref = %.9g@SEMI@\\n\"
        \"    if (!(%s)) discard@SEMI@\\n\"
        \"    return _rsx_out@SEMI@\\n}\\n\",
        mrt ? \"PSOutput\" : \"float4\", output, (double)ref, pass)@SEMI@"
    "        \"    const float _rsx_alpha_ref = %.9g@SEMI@\\n\"
        \"    if (!(%s))%s\\n\"
        \"    return _rsx_out@SEMI@\\n}\\n\",
        mrt ? \"PSOutput\" : \"float4\", output, (double)ref, pass,
        strstr(hlsl, \"RWByteAddressBuffer _bl_trace\") ? \" { \" BL_FP_TRACE_DISCARD \" }\" : \" discard@SEMI@\")@SEMI@"
    "        \"    const float _rsx_alpha_ref = fp_alpha.x@SEMI@\\n\"
        \"    if (!(%s)) discard@SEMI@\\n\"
        \"    return _rsx_out@SEMI@\\n}\\n\",
        mrt ? \"PSOutput\" : \"float4\", output, pass)@SEMI@"
    "        \"    const float _rsx_alpha_ref = fp_alpha.x@SEMI@\\n\"
        \"    if (!(%s))%s\\n\"
        \"    return _rsx_out@SEMI@\\n}\\n\",
        mrt ? \"PSOutput\" : \"float4\", output, pass,
        strstr(hlsl, \"RWByteAddressBuffer _bl_trace\") ? \" { \" BL_FP_TRACE_DISCARD \" }\" : \" discard@SEMI@\")@SEMI@"
    "    body += 2@SEMI@
    char test[256]@SEMI@"
    "    body += 2@SEMI@
    char* trace_body = strstr(body, \"    // BL_TRACE_BODY\\n\")@SEMI@
    if (trace_body) body = trace_body + sizeof(\"    // BL_TRACE_BODY\\n\") - 1@SEMI@
    char test[512]@SEMI@"
    "        \"      if (_rsx_zs < fp_dbounds.x || _rsx_zs > fp_dbounds.y) discard@SEMI@ }\\n\", name)@SEMI@"
    "        \"      if (_rsx_zs < fp_dbounds.x || _rsx_zs > fp_dbounds.y)%s }\\n\", name,
        trace_body ? \" { \" BL_FP_TRACE_DISCARD \" }\" : \" discard@SEMI@\")@SEMI@"
    # Destination write: precision, fp16 rounding, aliasing, raw packed words.
    "        if (handled && (has_dest || set_cond)) {"
    "        if (!bl_fp_emit_write(&o, &bl_fp, handled, has_dest, set_cond, w0, w2, opcode, rhs, &s0,
                              is_uncond, is_never, cc_read, cc_write, cswz, cmp_op, wrote) &&
            handled && (has_dest || set_cond)) {"
    # SRC2 abs (w3 bit 18, RPCS3 SRC2.abs): upstream decoded SRC2 with abs off, so
    # MAD h0, h0, c.xyxx, |c.x| added c.x itself (corpus 0309, a constant term off by 2).
    "        decode_src(w3, 0,                &s2)@SEMI@"
    "        decode_src(w3, w3 & (1u << 18),  &s2)@SEMI@  /* Project Blacklist: SRC2 abs */"
    # Flow-control condition on any cond-swizzled CC lane (bl_fp_branch_cond, mask bit 8).
    "                snprintf(cond, sizeof cond, \"cc%u.%c %s 0.0\", cc_read, cswz[0], cmp_op)@SEMI@"
    "                bl_fp_branch_cond(cond, sizeof cond, cc_read, cswz, cmp_op)@SEMI@"
    # Helper functions the new body calls.
    "    if (uses_pack) out_puts(&p,"
    "    bl_fp_preamble(&p, o.p)@SEMI@
    if (bl_trace) bl_fp_trace_preamble(&p)@SEMI@
    if (uses_pack) out_puts(&p,"
    "    if (o.len + p.len + 1 > out_size) return -1@SEMI@"
    "    if (bl_trace && o.ok) {
        char init[4096]@SEMI@
        Out t = {init, sizeof init, 0, 1}@SEMI@
        bl_fp_trace_init(&t, buffered_constant_count, strstr(o.p, \"input._rsx_front\") != NULL)@SEMI@
        if (!t.ok || o.len + t.len + 1 > out_size) return -1@SEMI@
        memmove(out + bl_trace_init_at + t.len, out + bl_trace_init_at, o.len - bl_trace_init_at + 1)@SEMI@
        memcpy(out + bl_trace_init_at, init, t.len)@SEMI@
        o.len += t.len@SEMI@
    }
    if (o.len + p.len + 1 > out_size) return -1@SEMI@"
    # Preserve raw SV_Position in the capture when the renderer applies a
    # WPOS sample-grid transformation to the input variable in main.
    "    if (!body) return -1@SEMI@
    char line[128]@SEMI@
    const int n = snprintf(line, sizeof line,
        \"    input.position.xy = floor("
    "    if (!body) return -1@SEMI@
    char* trace_body = strstr(body, \"    // BL_TRACE_BODY\\n\")@SEMI@
    if (trace_body) body = trace_body + sizeof(\"    // BL_TRACE_BODY\\n\") - 1@SEMI@
    char line[128]@SEMI@
    const int n = snprintf(line, sizeof line,
        \"    input.position.xy = floor("
)
set(BL_FP_DEPENDS "${BL_FP_DIR}/bl_fp_fix.inc" "${BL_FP_DIR}/bl_fp_trace.inc" "${BL_FP_DIR}/fp_patch.cmake")

# For the host tools: write the patched copy of the decompiler to
# <outdir>/rsx_fp_decompiler.c and return its path in <out_var>. With
# BL_FP_UNPATCHED=ON the upstream file is returned instead (A/B baseline).
option(BL_FP_UNPATCHED "Build the host tool against the unpatched upstream fragment decompiler" OFF)
function(bl_fp_patched_copy out_var ps3recomp outdir)
    set(up "${ps3recomp}/libs/video/rsx_fp_decompiler.c")
    if(BL_FP_UNPATCHED)
        set(${out_var} "${up}" PARENT_SCOPE)
        return()
    endif()
    file(READ "${up}" txt)
    list(LENGTH BL_FP_REPLACE n)
    math(EXPR last "${n} - 1")
    foreach(i RANGE 0 ${last} 2)
        math(EXPR j "${i} + 1")
        list(GET BL_FP_REPLACE ${i} anchor)
        list(GET BL_FP_REPLACE ${j} repl)
        string(REPLACE "@SEMI@" ";" anchor "${anchor}")
        string(REPLACE "@SEMI@" ";" repl "${repl}")
        string(FIND "${txt}" "${anchor}" first)
        string(FIND "${txt}" "${anchor}" lastpos REVERSE)
        if(first LESS 0 OR NOT first EQUAL lastpos)
            message(FATAL_ERROR "rsx_fp_decompiler.c patch: anchor not found exactly once (upstream changed?): ${anchor}")
        endif()
        string(REPLACE "${anchor}" "${repl}" txt "${txt}")
    endforeach()
    set(out "${outdir}/rsx_fp_decompiler.c")
    file(WRITE "${out}.tmp" "${txt}")
    file(COPY_FILE "${out}.tmp" "${out}" ONLY_IF_DIFFERENT)
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${up}" ${BL_FP_DEPENDS})
    set(${out_var} "${out}" PARENT_SCOPE)
endfunction()
