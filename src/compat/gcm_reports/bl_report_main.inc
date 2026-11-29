/* Project Blacklist (terminal A): main-memory GCM reports, #included into the patched copy of
 * upstream libs/video/cellGcmSys.c (CMakeLists.txt bl_patch_upstream), right before gcm_io2ea.
 *
 * Why: Blacklist culls props with occlusion queries. 0129020C (render context R+0x54E8, called
 * from 01235108 inside vt[D3DRenderer_DepthMaterialProps]::vf29) waits on an RSX label, then reads
 * each query through 00BE6194: value = cellGcmGetReportDataLocation(end, MAIN) minus
 * cellGcmGetReportDataLocation(begin, MAIN) when the query has a begin index. A zero result sets
 * bit 0x02 in prop+0x2C (occluded), so the prop never reaches the frame's visible list.
 * Upstream got this wrong twice:
 *  1. cellGcmGetReportDataLocation ignores `location` and returns the LOCAL table
 *     (s_report_data), but the game's reports use DMA MAIN (0xBAD68000), which upstream (with
 *     our GET_REPORT patch) writes to guest memory at IO 0x0E000000 + offset. The query read 0.
 *  2. Every ZPASS report is the constant 0xFFFF, so a begin/end pair subtracts to 0.
 * Result: every queried prop was marked occluded in gameplay; only ~24 far props survived
 * (fb_run75 [diag-props]); the in-engine cinematics do not run vf29 and drew the near world.
 *
 * Fix: MAIN reads come from the guest record (value at +8, timestamp at +0); ZPASS reports
 * carry a rising counter (step 0x100, never 0) so end - begin > 0 and end-only reads are
 * non-zero, i.e. "visible" as upstream intended. BLACKLIST_ZPASS=0 restores upstream. */
static u32 gcm_io2ea(u32 io);

static int bl_zpass_on(void)
{
    static int on = -1;
    if (on < 0) { const char* e = getenv("BLACKLIST_ZPASS"); on = !(e && e[0] == '0'); }
    return on;
}

/* MAIN timestamps (cellGcmGetTimeStampLocation) are opt-in: BLACKLIST_REPORT_TS=1. */
static int bl_report_ts_on(void)
{
    static int on = -1;
    if (on < 0) { const char* e = getenv("BLACKLIST_REPORT_TS"); on = e && e[0] == '1'; }
    return on;
}

static u32 bl_zpass_value(void)
{
    static u32 n = 0x10000u;
    if (!bl_zpass_on()) return 0xFFFFu;
    n += 0x100u;
    if (n < 0x10000u) n = 0x10000u; /* after a wrap: stay non-zero and above the old fixed value */
    return n;
}

/* EA of main-memory report record `index` (16 bytes: u64 timer, u32 value, u32 pad), or 0. */
static u32 bl_main_report_ea(u32 index)
{
    if (!bl_zpass_on() || index >= 0x100000u / 16u) return 0;
    return gcm_io2ea(0x0E000000u + index * 16u);
}

static void bl_main_report_log(const char* what, u32 index, u32 ea, u32 v)
{
    static int n = 0;
    if (n < 8) { n++; printf("[gcm-report] %s(idx %u, MAIN) ea=0x%08X -> 0x%X\n", what, index, ea, v); }
}
