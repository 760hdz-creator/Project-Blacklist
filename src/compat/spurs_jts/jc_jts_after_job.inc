/* Project Blacklist: after a JOB ran in jc_execute() (patched cellSpurs.c copy,
 * see jc_jts_step.inc). Locals in scope: slot, cmd, pc.
 *
 * A JTS ring wraps: after the NEXT the walker is back on slot 0. If nothing has
 * written JTS back into a consumed slot by then, the walker runs the old job
 * again. Who restores JTS on hardware (the PPU producer or the job manager) is
 * not confirmed yet, so:
 *   - log the first re-runs of an identical JOB word at the same slot;
 *   - BLACKLIST_JTS_RESTORE=1 swaps JTS back into the slot after the job runs
 *     (only if the slot still holds the job we ran). */
{
    enum { JTS_SLOTS = 2048 };
    static u64 s_last[MAX_JOBCHAINS][JTS_SLOTS];
    static int s_restore = -1;
    if (s_restore < 0) { const char* e = getenv("BLACKLIST_JTS_RESTORE"); s_restore = (e && *e == '1') ? 1 : 0; }
    const u32 off = (pc - s_jobchains[slot].entry_ea) >> 3;
    if (pc >= s_jobchains[slot].entry_ea && off < JTS_SLOTS) {
        if (s_last[slot][off] == cmd) {
            static int s_rerun = 0;
            if (PS3_LOG_FIRST(s_rerun, 8))
                printf("[cellSpurs] chain 0x%08X: slot %u re-runs JOB 0x%016llX (not reset to JTS)\n",
                       s_jobchains[slot].jc_ea, off, (unsigned long long)cmd);
        }
        s_last[slot][off] = cmd;
    }
    if (s_restore) {
        u64 want = cmd, jts = 0x0000000800000012ull;
        u64 be_want = _byteswap_uint64(want), be_jts = _byteswap_uint64(jts);
        _InterlockedCompareExchange64((volatile long long*)(vm_base + pc),
                                      (long long)be_jts, (long long)be_want);
    }
}
