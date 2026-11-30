/* Project Blacklist: NV0039 (memory-to-memory format, "M2MF") buffer copy on FIFO subchannel 1.
 * #included at the top of cellGcmSys.c's gcm_2d_method (CMakeLists bl_patch_upstream), after the trace block.
 *
 * Upstream routes subchannel 1 to the 3D engine unless GCM_SUBCH1_2D=1, and gcm_2d_method had no NV0039 object,
 * so every buffer copy the game queued (cellGcmSetTransferData / libgcm's local-to-local moves) was either read as
 * 3D state or dropped. Streamed textures then kept zero mip levels or the old contents of their new address
 * (STATE.md 2026-11-30: terrain mips all zero, sandbag texture memory holding a face and noise).
 *
 * Registers (NV0039): 0x0184 DMA in, 0x0188 DMA out, 0x030C offset in, 0x0310 offset out, 0x0314 pitch in,
 * 0x0318 pitch out, 0x031C line length (bytes), 0x0320 line count, 0x0324 format (in bytes per element in bits
 * 0-7, out in bits 8-15; only 1/1 is a plain copy), 0x0328 buffer notify = execute. DMA handle 0xFEED0001 = main
 * memory, anything else local (the convention the NV3062/NV3089 code above uses).
 * Rows are copied through gcm_row_copy (reservation bookkeeping); overlapping moves copy back to front.
 * "[nv0039]" logs the first 16 copies and every 4096th. */
if (subch == 1) {
    static struct { u32 dma_in, dma_out, off_in, off_out, pitch_in, pitch_out, len, count, fmt; } m2mf;
    static unsigned long long bl_m2mf_n, bl_m2mf_bytes;
    switch (method) {
    case 0x0184: m2mf.dma_in = data; return;
    case 0x0188: m2mf.dma_out = data; return;
    case 0x030C: m2mf.off_in = data; return;
    case 0x0310: m2mf.off_out = data; return;
    case 0x0314: m2mf.pitch_in = data; return;
    case 0x0318: m2mf.pitch_out = data; return;
    case 0x031C: m2mf.len = data; return;
    case 0x0320: m2mf.count = data; return;
    case 0x0324: m2mf.fmt = data; return;
    case 0x0328: {
        const int in_local = m2mf.dma_in != 0xFEED0001u, out_local = m2mf.dma_out != 0xFEED0001u;
        const u32 len = m2mf.len, cnt = m2mf.count ? m2mf.count : 1u;
        const u32 pin = m2mf.pitch_in ? m2mf.pitch_in : len, pout = m2mf.pitch_out ? m2mf.pitch_out : len;
        const u32 in_step = m2mf.fmt & 0xFFu, out_step = (m2mf.fmt >> 8) & 0xFFu;
        bl_m2mf_n++;
        if (bl_m2mf_n <= 16 || (bl_m2mf_n & 4095u) == 0)
            fprintf(stderr, "[nv0039] n=%llu %s:0x%08X (pitch %u) -> %s:0x%08X (pitch %u) len=%u count=%u fmt=0x%X "
                            "total=%llu MB\n", bl_m2mf_n, in_local ? "local" : "main", m2mf.off_in, pin,
                    out_local ? "local" : "main", m2mf.off_out, pout, len, cnt, m2mf.fmt,
                    (bl_m2mf_bytes + (unsigned long long)len * cnt) >> 20);
        if (!len || (in_step && in_step != 1) || (out_step && out_step != 1)) {
            static int warned;
            if (warned++ < 8)
                fprintf(stderr, "[nv0039] unsupported copy len=%u fmt=0x%X: skipped\n", len, m2mf.fmt);
            return;
        }
        if (in_local)  rsx_draw_engine_guest_read(RSX_LOCATION_LOCAL, m2mf.off_in, pin, len / 4u, cnt);
        const u32 src = cellGcmResolveLocated(in_local, m2mf.off_in);
        const u32 dst = cellGcmResolveLocated(out_local, m2mf.off_out);
        if (!src || !dst) return;
        const int backward = dst > src && dst < src + (u64)pin * (cnt - 1) + len;
        for (u32 i = 0; i < cnt; i++) {
            const u32 r = backward ? cnt - 1 - i : i;
            const u64 sa = (u64)src + (u64)r * pin, da = (u64)dst + (u64)r * pout;
            if (sa + len > 0x100000000ull || da + len > 0x100000000ull) continue;
            gcm_row_copy((u32)da, (u32)sa, len);
        }
        bl_m2mf_bytes += (unsigned long long)len * cnt;
        if (out_local) rsx_draw_engine_guest_wrote(RSX_LOCATION_LOCAL, m2mf.off_out, pout, len / 4u, cnt);
        return;
    }
    default: return;
    }
}
