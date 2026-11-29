/* Project Blacklist: PSO manifest capture (AOT shaders step 3, docs/AOT_SHADERS.md and
 * docs/AOT_SHADER_STATE.md "PSO manifest").
 *
 * #included inside get_pso() of the patched rsx_live_draw.c, right before the new PSO is
 * stored (`g.psos[g.n_psos].key = key;`), so it runs once per PSO cache MISS, never per draw.
 * Off unless BLACKLIST_PSO_MANIFEST=<path> is set; the file is opened for append, one JSON
 * object per line, deduplicated in memory by the full record (the "frame" field is not part
 * of the identity). scripts/pso_manifest.py merges and summarises runs.
 *
 * "key" is this PSO cache key; "csv_key" is live_legacy_pso_key(), the key LD_HLSL_DUMP file
 * names and the RSX_DRAW_CSV pso_key column use, so lines join with those dumps.
 * Hashes use the runtime's own fnv1a (seed 1469598103934665603):
 *   vp  = vp_uc, vp_instrs * 16 bytes, exactly what the decompiler gets;
 *   fp  = fp_uc, fp_size bytes as in guest memory (already folded by the game);
 *   fp_struct = rsx_fp_structural_hash(fp_uc, fp_size, seed): code only, inline-constant
 *       values excluded (the game patches uniforms into them per material), the hash the
 *       buffered-constant PSO key uses;
 *   vs_cache / ps_cache = the disk-cache file stems (stage_HLSLHASH_LENGTH), i.e. the names
 *   in <cache dir>/ that this PSO's shaders load from or save to.
 * Uses only locals of get_pso(): start, vp_uc, vp_instrs, vp_branch_bits(_used), vtex_mask,
 * txl_mask, masked_layout, packed_payload, fp_uc, fp_size, fp_ctrl, cube_mask, unnorm_mask,
 * unnorm_dim, rs, vs_hlsl, ps_hlsl, vi, fi, pso, key. */
{
    static int bl_pm_on = -1;
    static FILE* bl_pm_file;
    static u64 bl_pm_seen[MAX_PSOS];
    static u32 bl_pm_n, bl_pm_dropped;
    if (bl_pm_on < 0) {
        const char* bl_pm_path = getenv("BLACKLIST_PSO_MANIFEST");
        bl_pm_on = 0;
        if (bl_pm_path && *bl_pm_path) {
            bl_pm_file = fopen(bl_pm_path, "ab");
            bl_pm_on = bl_pm_file != NULL;
            fprintf(stderr, "[pso-manifest] %s %s\n", bl_pm_on ? "appending to" : "cannot open", bl_pm_path);
        }
    }
    if (bl_pm_on) {
        char bl_pm_line[2048];
        char bl_pm_dims[16 * 24 + 4];
        char bl_pm_vs[40] = "", bl_pm_ps[40] = "";
        int bl_pm_len, bl_pm_d = 0;
        const u64 bl_pm_vp = fnv1a(vp_uc, vp_instrs * 16, 1469598103934665603ull);
        const u64 bl_pm_fp = fnv1a(fp_uc, fp_size, 1469598103934665603ull);
        bl_pm_dims[0] = 0;
        for (u32 bl_pm_u = 0; bl_pm_u < 16; bl_pm_u++)
            if ((unnorm_mask >> bl_pm_u) & 1u)
                bl_pm_d += snprintf(bl_pm_dims + bl_pm_d, sizeof(bl_pm_dims) - (size_t)bl_pm_d,
                                    "%s\"%u:%ux%u\"", bl_pm_d ? "," : "", bl_pm_u,
                                    unnorm_dim[bl_pm_u][0], unnorm_dim[bl_pm_u][1]);
        if (vi > 0) {
            const u32 bl_pm_l = (u32)strlen(vs_hlsl);
            snprintf(bl_pm_vs, sizeof bl_pm_vs, "V_%016llX_%08X",
                     (unsigned long long)fnv1a(vs_hlsl, bl_pm_l, 1469598103934665603ull), bl_pm_l);
        }
        if (fi > 0) {
            const u32 bl_pm_l = (u32)strlen(ps_hlsl);
            snprintf(bl_pm_ps, sizeof bl_pm_ps, "P_%016llX_%08X",
                     (unsigned long long)fnv1a(ps_hlsl, bl_pm_l, 1469598103934665603ull), bl_pm_l);
        }
        bl_pm_len = snprintf(bl_pm_line, sizeof bl_pm_line,
            "{\"key\":\"%016llX\",\"csv_key\":\"%016llX\","
            "\"vp\":\"%016llX\",\"vp_n\":%u,\"vp_slot\":%u,\"bits\":\"0x%X\",\"bits_used\":%d,"
            "\"vtex\":\"0x%X\",\"txl\":\"0x%X\",\"in\":\"0x%X\",\"stride\":%u,\"packed\":%d,"
            "\"fp\":\"%016llX\",\"fp_struct\":\"%016llX\",\"fp_size\":%u,\"ctrl\":\"0x%X\",\"cube\":\"0x%X\",\"alpha\":%d,"
            "\"unnorm\":\"0x%X\",\"unnorm_dim\":[%s],\"fpc\":\"%c\",\"vmode\":\"%c\","
            "\"vs_cache\":\"%s\",\"ps_cache\":\"%s\",\"pso_ok\":%d,"
            "\"blend\":[%u,\"0x%X\",\"0x%X\",\"0x%X\",\"0x%X\",\"0x%X\",\"0x%X\"],"
            "\"depth\":[%u,%u,\"0x%X\"],\"cull\":[%u,\"0x%X\",\"0x%X\"],\"cmask\":\"0x%X\","
            "\"rt\":[%u,%u],"
            "\"stencil\":[%u,%u,\"0x%X\",\"0x%X\",\"0x%X\",\"0x%X\",\"0x%X\",\"0x%X\","
            "\"0x%X\",\"0x%X\",\"0x%X\",\"0x%X\"],"
            "\"topo\":\"tri\",\"samples\":1",
            (unsigned long long)key, (unsigned long long)live_legacy_pso_key(),
            (unsigned long long)bl_pm_vp, vp_instrs, start, vp_branch_bits, vp_branch_bits_used,
            vtex_mask, txl_mask, masked_layout ? (u32)masked_layout->mask : 0xFFFFu,
            masked_layout && packed_payload ? (u32)masked_layout->stride : (u32)VERT_STRIDE,
            masked_layout && packed_payload ? 1 : 0,
            (unsigned long long)bl_pm_fp,
            (unsigned long long)rsx_fp_structural_hash(fp_uc, fp_size, 1469598103934665603ull), fp_size, fp_ctrl, cube_mask,
            rs.alpha_test_enable ? (int)rs.alpha_func : -1,
            unnorm_mask, bl_pm_dims, ld_fp_constants_buffered() ? 'B' : 'I',
            g.vertex_mode ? g.vertex_mode : '?',
            bl_pm_vs, bl_pm_ps, pso != NULL,
            rs.blend_enable, rs.sf_rgb, rs.df_rgb, rs.sf_a, rs.df_a, rs.eq_rgb, rs.eq_a,
            rs.depth_test, rs.depth_write, rs.depth_func,
            rs.cull_enable, rs.cull_face, rs.front_face, rs.color_mask,
            rs.rt_fp16, rs.rt_count,
            rs.stencil_enable, rs.stencil_two_sided, rs.s_func, rs.s_func_mask, rs.s_write_mask,
            rs.s_fail, rs.s_zfail, rs.s_zpass, rs.bs_func, rs.bs_fail, rs.bs_zfail, rs.bs_zpass);
        if (bl_pm_len > 0 && bl_pm_len < (int)sizeof(bl_pm_line) - 32) {
            const u64 bl_pm_id = fnv1a(bl_pm_line, (u32)bl_pm_len, 1469598103934665603ull);
            u32 bl_pm_i = 0;
            while (bl_pm_i < bl_pm_n && bl_pm_seen[bl_pm_i] != bl_pm_id) bl_pm_i++;
            if (bl_pm_i == bl_pm_n) {
                if (bl_pm_n < MAX_PSOS) bl_pm_seen[bl_pm_n++] = bl_pm_id;
                fprintf(bl_pm_file, "%s,\"frame\":%u}\n", bl_pm_line, (unsigned)g_ld_frames);
                fflush(bl_pm_file);
            }
        } else if (++bl_pm_dropped <= 4u) {
            fprintf(stderr, "[pso-manifest] record too long (%d), dropped\n", bl_pm_len);
        }
    }
}
