/* Project Blacklist: after a JOB ran in jc_execute() (patched cellSpurs.c copy,
 * see jc_jts_step.inc). Locals in scope: slot, cmd, pc.
 *
 * A JTS ring wraps: after the NEXT the walker is back on slot 0, so a consumed
 * slot must hold JTS again by then or the old job runs twice. In Blacklist the
 * JOB ITSELF puts JTS back: out/m3/jts5.log shows every slot already reading
 * 0x0000000800000012 when its job returns, while PPU_WWATCH on slot 0
 * (out/m3/ww2.log) saw no PPU store of JTS there, only 5 JOB pushes.
 *
 * Kept as a check: if a slot still holds the job we ran when the job returns,
 * the next identical JOB word at that slot is logged as a possible re-run.
 * BLACKLIST_JTS_RESTORE=1 makes the walker swap JTS back itself in that case
 * (for a chain whose jobs do not reset their slot). */
{
    enum { JTS_SLOTS = 2048 };
    static u64 s_last[MAX_JOBCHAINS][JTS_SLOTS];
    static int s_restore = -1;
    if (s_restore < 0) { const char* e = getenv("BLACKLIST_JTS_RESTORE"); s_restore = (e && *e == '1') ? 1 : 0; }
    const u32 off = (pc - s_jobchains[slot].entry_ea) >> 3;
    const int tracked = pc >= s_jobchains[slot].entry_ea && off < JTS_SLOTS;
    if (tracked && s_last[slot][off] == cmd) {
        static int s_rerun = 0;
        if (PS3_LOG_FIRST(s_rerun, 8))
            printf("[cellSpurs] chain 0x%08X: slot %u re-runs JOB 0x%016llX (not reset to JTS)\n",
                   s_jobchains[slot].jc_ea, off, (unsigned long long)cmd);
    }
    u64 now = vm_read64(pc);
    if (now == cmd && s_restore) {
        u64 be_want = _byteswap_uint64(cmd), be_jts = _byteswap_uint64(0x0000000800000012ull);
        if (_InterlockedCompareExchange64((volatile long long*)(vm_base + pc),
                                          (long long)be_jts, (long long)be_want) == (long long)be_want)
            now = 0x0000000800000012ull;
    }
    /* BLACKLIST_DIAG_JOBDESC=1: print descriptors whose work area holds a
     * command-buffer EA (IO 0..2 MB = EA 0x11000000..0x11200000) or IO offset,
     * and the word there after the job: does a job own a self-JUMP hole? */
    { static int s_dd = -1;
      if (s_dd < 0) { const char* e = getenv("BLACKLIST_DIAG_JOBDESC"); s_dd = (e && *e == '1'); }
      if (s_dd) {
          const u32 d = (u32)(cmd & ~7ull);
          static int s_n = 0;
          for (u32 o = 0x30; o < 0x100 && s_n < 400; o += 4) {
              const u32 v = vm_read32(d + o);
              if (v >= 0x11000000u && v < 0x11200000u) {
                  s_n++;
                  printf("[jobdesc] job 0x%08X +0x%02X = 0x%08X -> word after job 0x%08X\n",
                         d, o, v, vm_read32(v & ~3u));
              }
          }
      } }
    /* Remember the job only while the slot still holds it: a slot that went back
     * to JTS gets new work, even if it is the same JOB word. */
    if (tracked) s_last[slot][off] = (now == cmd) ? cmd : 0;
}
