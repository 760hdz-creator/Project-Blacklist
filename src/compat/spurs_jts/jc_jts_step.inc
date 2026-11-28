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
    for (;;) {
        if (!s_jobchains[slot].running) {          /* ShutdownJobChain */
            jc_stop(slot, pc, ret_pc, 0, 0);
            return;
        }
        if (vm_read64(pc) != 0x0000000800000012ull) break;
        if (++polls < 4000) SwitchToThread();
        else Sleep(1);
    }
    idle = 0;
    continue;                                      /* re-read this pc */
}
