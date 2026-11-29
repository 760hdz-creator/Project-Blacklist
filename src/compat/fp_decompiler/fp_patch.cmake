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
static int rsx_fp_decompile_internal("
    # Static scan + u[] declaration, right after the register files are declared.
    "    /* RSX_FP_DEBUG=<structural hash hex>:<n>:<reg[.swz]>: in the program"
    "    BlFpProg bl_fp@SEMI@
    bl_fp_prescan(ucode, max_bytes, ctrl, &bl_fp)@SEMI@
    bl_fp_body_init(&o, &bl_fp)@SEMI@
    /* RSX_FP_DEBUG=<structural hash hex>:<n>:<reg[.swz]>: in the program"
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
    if (uses_pack) out_puts(&p,"
)
set(BL_FP_DEPENDS "${BL_FP_DIR}/bl_fp_fix.inc" "${BL_FP_DIR}/fp_patch.cmake")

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
