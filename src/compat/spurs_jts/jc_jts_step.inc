/* Project Blacklist: SPURS JTS (jump-to-self) for the job chain walker.
 *
 * Included INSIDE the command loop of jc_execute() in a patched copy of
 * external/ps3recomp/libs/spurs/cellSpurs.c (CMakeLists.txt builds the copy;
 * upstream is never edited). Locals in scope: slot, cmd, pc, ret_pc, idle, jobs.
 *
 * CELL_SPURS_JOB_COMMAND_JTS is 0x0000000800000012 (LWSYNC | 8 << 32). On
 * hardware the job manager stays on a JTS slot and reads it again until the PPU
 * overwrites it with real work. Blacklist builds two rings of JTS slots
 * (func_00197934: 1020 slots + NEXT, and 192 slots + NEXT), runs each chain
 * once, and later stdcx.-swaps JOB commands into slots 0, 1, 2, ...
 * (func_00BF5468). Upstream read JTS as LWSYNC and stepped past it, so the walk
 * lapped the ring, hit the 4096 idle limit ("malformed?") and stopped before the
 * first JOB was written: no job ever ran, and the RSX command-buffer holes the
 * jobs fill stayed parked.
 *
 * So: on JTS, stay on this pc and poll it. Leave only when Shutdown clears
 * `running`. Spin with a yield first (jobs arrive within a frame), then sleep. */
if (cmd == 0x0000000800000012ull) {
    static int s_jts_log = 0;
    if (PS3_LOG_FIRST(s_jts_log, 4))
        printf("[cellSpurs] chain 0x%08X: JTS at 0x%08X after %d job(s), polling\n",
               s_jobchains[slot].jc_ea, pc, jobs);
    unsigned polls = 0;
    /* BLACKLIST_JTS_PENDING=<s> (diag, off by default): every <s> seconds, per
     * chain, print how long the walker sat idle on a JTS and for how much of
     * that the game's own pending-job count for this chain was above zero.
     * The game's Lead job-chain objects live at [0x02003D70] / [0x02003D74]
     * (func_00BEC00C); obj+0x30 = the CellSpursJobChain, [obj+4] -> u32 pending
     * count (func_00BF5084 adds the jobs it queues, the jobs take them off).
     * PPU tid 11 spins in func_00BF529C until that count is 0. Idle with
     * pending > 0 = the game waits on work the walker has not been handed. */
    static int s_jp = -1;
    if (s_jp < 0) { const char* e = getenv("BLACKLIST_JTS_PENDING"); s_jp = e ? atoi(e) : 0; }
    LARGE_INTEGER jp_t0; u32 jp_cnt = 0;
    if (s_jp > 0) {
        QueryPerformanceCounter(&jp_t0);
        for (u32 k = 0; k < 2; k++) {
            const u32 o = vm_read32(0x02003D70u + 4u * k);
            if (o && vm_read32(o + 0x30) == s_jobchains[slot].jc_ea) { jp_cnt = vm_read32(o + 4); break; }
        }
    }
    unsigned jp_pend_polls = 0, jp_all_polls = 0;
    for (;;) {
        if (!s_jobchains[slot].running) {          /* ShutdownJobChain */
            jc_stop(slot, pc, ret_pc, 0, 0);
            return;
        }
        if (vm_read64(pc) != 0x0000000800000012ull) break;
        if (jp_cnt) { jp_all_polls++; if (vm_read32(jp_cnt)) jp_pend_polls++; }
        if (++polls < 4000) SwitchToThread();
        else Sleep(1);
    }
    if (s_jp > 0) {
        static volatile LONG64 jp_idle[MAX_JOBCHAINS], jp_pend[MAX_JOBCHAINS], jp_n[MAX_JOBCHAINS];
        static volatile LONG64 jp_win;
        static LARGE_INTEGER jp_freq;
        LARGE_INTEGER t1; QueryPerformanceCounter(&t1);
        if (!jp_freq.QuadPart) QueryPerformanceFrequency(&jp_freq);
        if (!jp_win) _InterlockedCompareExchange64(&jp_win, t1.QuadPart, 0);
        const LONG64 dt = t1.QuadPart - jp_t0.QuadPart;
        _InterlockedExchangeAdd64(&jp_idle[slot], dt);
        if (jp_all_polls)
            _InterlockedExchangeAdd64(&jp_pend[slot], (LONG64)((double)dt * jp_pend_polls / jp_all_polls));
        _InterlockedIncrement64(&jp_n[slot]);
        const LONG64 w0 = jp_win;
        if (t1.QuadPart - w0 >= (LONG64)s_jp * jp_freq.QuadPart &&
            _InterlockedCompareExchange64(&jp_win, t1.QuadPart, w0) == w0) {
            const double f = (double)jp_freq.QuadPart / 1000.0;
            for (int k = 0; k < MAX_JOBCHAINS; k++) {
                const LONG64 id = _InterlockedExchange64(&jp_idle[k], 0);
                const LONG64 pe = _InterlockedExchange64(&jp_pend[k], 0);
                const LONG64 nn = _InterlockedExchange64(&jp_n[k], 0);
                if (!nn) continue;
                extern unsigned long long ps3_ms_now(void);
                printf("[jts-pending] t_ms=%llu chain 0x%08X: window %.0f ms, idle on JTS %.0f ms (%lld waits), "
                       "game pending>0 during %.0f ms of it\n", ps3_ms_now(),
                       s_jobchains[k].jc_ea, (double)(t1.QuadPart - w0) / f, (double)id / f, (long long)nn,
                       (double)pe / f);
            }
        }
    }
    idle = 0;
    continue;                                      /* re-read this pc */
}
