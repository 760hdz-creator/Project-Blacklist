# Project Blacklist - STATE

Splinter Cell: Blacklist (PS3, BLUS31025 v01.00, FW 4.46) static recomp with ps3recomp. Repo started 2026-11-27.

## Layout
- `game` -> junction to the dump folder holding PS3_GAME (ignored). Decrypted `game/PS3_GAME/USRDIR/EBOOT.elf`
  (RPCS3 `--decrypt`, portable RPCS3 in `tools/rpcs3`, ignored).
- `external/ps3recomp` = upstream submodule pinned to v0.20.0 (d81c393). Never edit it.
- `src/gen/ppu` = `scripts/lift.py` output (97 chunks + table, 859 MiB, 108,319 functions, ignored).
  Lift: code_end 0x19d7198, --chunks 96, --hle-stubs EBOOT.imports.json, gen_hle_nids --all.
- `src/compat` = template runner (main.cpp copied from upstream template, plus BLACKLIST_RSX_NULL/VULKAN switch),
  stubs.cpp, port_extension.*, guest_arena.h, blacklist_paths.cpp (VFS env mapping, see below).
- `scripts/build.ps1 -Rsx d3d12|null|vulkan` = vcvars64 + clang-cl + lld-link + Ninja -> build/<rsx>/.
  Lifted TUs: -O2 -gline-tables-only /bigobj, job pool of 12. Full build about 40 min on 32 threads.
- `scripts/phase1_audit.py` = Phase 1 report generator. `.venv` = Python 3.15 venv with ps3recomp tool deps.

## Compat hooks (all in src/compat, upstream untouched)
- fs_guard.cpp + fs_guard_inject.h (/FI into ppu_fs.cpp, sys_fs.c): CELL_EROFS for writes on /dev_bdvd, /app_home;
  exit(3) if not all 6 handlers wrapped. cellFsRename (generic table) is not covered.
- edat_cache.cpp: SDATA/EDAT decrypt cache in <userdata>/dev_hdd1/edat_cache (upstream wrote <file>.dec in the dump).
- blacklist_paths.cpp start hook: cellGame_init_from_paramsfo (else title id BLES00000).
- test_window.cpp: BLACKLIST_WINDOW=hide (null default)|secondary|normal, applied to every top-level window
  of the process (it used to see only the null backend's HWND, so D3D12 windows stayed on the primary).
  ALWAYS launch windowed runs with scripts/run_secondary.py [--timeout S] [--log F] -- <exe> <args>:
  it sets STARTUPINFO position so the window is created on the second monitor (user rule).
- The game needs the HDD install (_hdd.layout, 1,659 files, 8.7 GB) at /dev_hdd0/game/BLUS31025/USRDIR, else
  "LocID_CONF_Disc_Read_Error". scripts/install_hdd.py copies it (never links).

## Path mapping (src/compat/blacklist_paths.cpp, port extension prepare)
PS3_VFS_ROOT=<game> (/dev_bdvd, /app_home), PS3_HDD0_ROOT=<userdata>/dev_hdd0, PS3_GAMEDATA_ROOT=<userdata>
(saves in dev_hdd0/home/00000001/savedata), PS3_HDD1_ROOT=<userdata>/dev_hdd1, PS3_DEV_FLASH=<userdata>/dev_flash.
<userdata> = exe dir/userdata or $BLACKLIST_USERDATA. Env vars that are already set win.

## Toolchain (verified 2026-11-27)
clang-cl 23.1.4, VS 2022 Build Tools VC x64, Windows SDK 10.0.26100, CMake 4.4.4, Ninja 1.13.2,
Vulkan SDK 1.4.363.0. No FFmpeg needed (game uses Bink + MultiStream, no cellVdec/cellAtrac).

## Phases
- Phase 1 DONE: docs/PHASE1_AUDIT.md.
- Phase 2 (approved 2026-11-27): layout, lift, CMake, path mapping, docs/AOT_SHADERS.md design.
- Milestone 2 (approved 2026-11-27) DONE: headless boot, no crash in 120 s, engine init runs to the
  asset index (Blacklist.ass), audio, savedata autoload; offline NetCtl/sceNp/Trophy fine; dump never written.
  Run: scripts/install_hdd.py once, then
  BLACKLIST_USERDATA="G:/Project Blacklist/userdata" build/null/ProjectBlacklist.exe game/PS3_GAME/USRDIR/EBOOT.elf
- Stall work (2026-11-27, user chose "fix the stall first"):
  - Firmware 4.93 (Sony official PUP) in tools/firmware, installed by tools/rpcs3 --installfw. Decrypted PRX in
    tools/prx (libspurs_jq, libfiber, libsre). Decrypt with rpcs3 --decrypt "G:/.../x.sprx" (forward slashes;
    files inside dev_flash fail, copy to tools/prx first). Nothing firmware-derived is committed.
  - scripts/lift_prx.py: LLE libspurs_jq at 0x48100000 -> src/gen/prx/libspurs_jq (191 funcs, 66 exports),
    loaded from src/compat/stubs.cpp ps3_load_prx_modules; runtime routes game JQ imports to it.
  - src/compat/hle_shims.cpp: _cellSyncLFQueuePush/PopBody, cellFiberPpuContextSelf/cellFiberPpuSelf (NULL),
    ContextInitialize/Run/Switch logged + CELL_FIBER_ERROR_AGAIN (real fiber contexts still TODO).
  - scripts/lift_spu.py (+ spu_lifter_wrap.py: .word data no longer rejects an image): 9/20 SPU programs
    registered in src/gen/spu (incl. 0004 taskset task, now dispatched). Not yet: 7 JOBCRT job images
    (particles 0000/0001, cloth 0002, Edge zlib 0003, 0005, 0006, MP3 0012) fail "direct branch/call targets
    lack generated function entries" (try --return-entries/--extra-funcs); 4 multi-PT_LOAD images 0008-0011.
  - The game installs itself to /dev_hdd0 (progress dialog, copies _hdd.layout files, writes _hdd.layout last).
    It writes EngineVersion.txt = 0x7FFFFFFF first ("incomplete") and should rewrite it at the end, but never
    does; the next boot then shows LocID_CONF_Disc_Read_Error. scripts/install_hdd.py is NOT the fix: delete
    userdata/dev_hdd0/game/BLUS31025/USRDIR/EngineVersion.txt to let the game reinstall.
    RESOLVED by the zlib fix below: the install now completes and writes the real version.
  - (RESOLVED, see "Stall FIXED") Root suspect: NULL object. func_00BDE7E0 spins on ldarx at (r30+r31+0x66F0)=0x66F0 (lwarx wait loop with
    syscall 100), and tid 6 (first HAL_Thread, entry 0x01F63EF0) does "bctr to NULL" through OPDs in heap
    (0x14C1CBCC, 0x5C). Job chains still "malformed" (commands 0x0000000800000012 = LWSYNC placeholders?).
    cellHttpInitCookie (0x9638F766) still unresolved (harmless offline).
- Stall FIXED (2026-11-27): root cause was EPCK (.umd) zlib. The codec's Uncompress (0x001906FC) pushes an
  Edge zlib job through cellSpursJq when the static byte 0x01FF75A8 is 1 (shipped value); that job image (0003)
  is not lifted, so it "completes" without output. Garbage block table -> flag bit 1 -> NULL codec slot
  (archive +0x4C) -> HAL_Thread NULL bctr in func_00192A08. src/compat/game_patches.cpp clears the byte at start
  (PPU inflate, game code); BLACKLIST_ZLIB_SPU=1 keeps it. BLACKLIST_DIAG_ZLIB=1 (diag_hooks.cpp) logs
  Uncompress calls. With the fix: 0 NULL calls/reads, the HDD install reaches 100% and writes EngineVersion.txt
  (the old "never rewrites it" bug was the same cause), trophies validate, intro Bink videos open
  (SC6_Logo_Finish.bik is absent from the dump: open FAIL, check), RSX FIFO runs.
  Tools that found it: PPU_WWATCH=<ea> PPU_WWATCH_LEN PPU_WWATCH_MAX=0, PS3_FSLOG=1, ppu_register_function
  to wrap an indirect-call target. guest-fn=0x481000xx in [ww] lines is a profiler alias, not a real call.
  Only func_001906FC reads 0x01FF75A8 (all lifted code checked).
  Correction: the job never reached the SPU dispatcher (no "[spurs-job] dispatch" or MISS line in any boot).
  The SPU branch pushes through cellSpursJq and then calls cellSpursJobQueuePort2Sync (NID 0xFACB3CED, LLE
  libspurs_jq 0xFDCC), which returns at once. So job-queue jobs do not run at all (the JQ SPU kernel inside
  libspurs_jq is probably not lifted/scheduled), not only image 0003. SPU_DUMP_MISS=<dir> dumps missed images.
  Resolved by this fix (old leads, absent from boot20): the 0x66F0 ldarx spin in func_00BDE7E0, the NULL bctr
  through OPDs 0x14C1CBCC/0x5C, the EngineVersion.txt 0x7FFFFFFF problem.
  Still open: "chain ...: 4096 commands with no job run -- malformed?" (2 job chains) and write_spu_mb
  "thread not found" for the same 2 chain EAs; SetFlipHandler/SetFlipMode/SetVBlankHandler are called again
  about 2300 times during the install and 23-46 times after (re-armed display init? check on D3D12).
- Milestone 3 (approved 2026-11-27): title frame (intro video or press-start screen) on D3D12, window on the
  2nd monitor (BLACKLIST_WINDOW=secondary), verified by CELLMARK_DUMP frame dumps, never screen capture.
  Job-queue work (JQ kernel, Edge zlib 0003, 6 other job images) comes after M3.
- M3 progress (2026-11-27): build/d3d12 builds (out/build_d3d12_1.log) and the device comes up (RTX, 1280x720,
  2 display buffers). No frame is presented and CELLMARK_DUMP writes nothing. The game does flip:
  _cellGcmSetFlipCommand (0x21397818, ctx 0x0F800000) is called, so flip markers get queued in the FIFO
  (io 0 = EA 0x11000000). But the drain never reaches them: get parks on a self-JUMP (e.g. io 0x17C0,
  w=0x200017C0; the offset moves between runs) that nothing patches, even with GCM_PARK_GRACE_MS=20000. After
  the grace, cellGcmSys resyncs to put and drops everything in between (draws and flip markers, only
  fences/labels are rescued). Upstream comment: Edge geometry SPU jobs fill command-buffer holes that are
  reserved as self-JUMPs. So the frame needs SPU jobs that do not run:
  - both SPURS job chains (RunJobChain once each, entry 0x112EA4A0 / 0x112EC4A0) hold only
    0x0000000800000012 words (op 2 = LWSYNC, high word 8); the cellSpurs.c jc_execute walker gives up after
    4096 idle commands ("malformed?") and is never re-run. Find the real meaning of that word (maybe the job
    kernel waits on it until the PPU replaces it with a JOB) and when the game writes jobs into the chain.
  - cellSpursJq jobs never reach the SPU dispatcher (see above).
  Who writes the park word: not found with PPU_WWATCH (timing moves the park). Next try: watch the whole
  chain array (PPU_WWATCH on 0x113C3280, LEN 0x1000) to see jobs being appended; SPU_DUMP_MISS=<dir>.
- JTS FIXED (2026-11-27): 0x0000000800000012 is CELL_SPURS_JOB_COMMAND_JTS (jump-to-self = LWSYNC | 8<<32),
  not LWSYNC. func_00197934 allocates one 0x2680 buffer, fills 0x4D0 JTS words, and writes
  NEXT->buf at buf+0x1FE0 (chain 1 = ring of 1020 slots) and NEXT->buf+0x2000 at buf+0x2600 (chain 2 =
  ring of 192 slots at buf+0x2000). Each chain is Run once. Producer: func_00BED1D8 -> func_00BF52E0
  (lock-free slot + 0x100 descriptor alloc) -> func_00BF5468 stdcx.-swaps `JOB desc` into the slot.
  The walker now stays on a JTS slot and polls it (src/compat/spurs_jts/jc_jts_step.inc). cellSpurs.c is
  built from a patched COPY (CMakeLists.txt inserts 2 #includes at anchors, build/<rsx>/patched/cellSpurs.c);
  configure fails if an anchor is missing. jc_jts_after_job.inc logs "slot N re-runs JOB" if a consumed
  slot is not reset to JTS before the ring wraps; BLACKLIST_JTS_RESTORE=1 writes JTS back after each job
  (not needed so far: no re-run seen yet, but wrap not reached in 150 s either).
- scripts/lift_spujob.py: raw JOBCRT job binaries (not ELF) by EBOOT EA -> src/gen/spujob (wrap at LS 0,
  lift, register by FNV of the raw bytes). First image: 0x01E6A880, 21216 B, fp 0x103A738E23E89EB5
  (chain 1 job, 212 funcs). Add more in its JOBS list.
- Result (out/m3/jts2.log): chain 1 jobs run (~4600 in 150 s, rc=0), the GCM park is gone, CELLMARK_DUMP
  writes 60 frames (out/m3/frames2) but ALL BLACK. 3 "FIFO resync (unmapped-JUMP)" (e.g. io 0x27110 w=0x00035A41
  = JUMP 0x35A40, words 0xFEED0000 around it). Two SPU TASK images now dispatch and miss:
  fp 0xC1759183E2FF7448 95636 B (inventory spu_e33837bb.., "branch targets lack entries") and
  fp 0x646B84FA37C37BB6 121252 B (spu_ed3d4786.., multi PT_LOAD), dumped in out/m3/miss2.
- SPU: 20/20 programs lifted (spu_lifter_wrap.py: out-of-code direct targets -> external_targets, .word
  TODO marker renamed; lift_spujob.py: 4 two-exec-PT_LOAD ELFs flattened). No dispatch misses. JTS ring
  slots are reset to JTS by the job itself (seen when the job returns), walker restore is opt-in.
- GET_REPORT FIX: with report DMA MAIN (0xBAD68000) the offset is relative to IO 0x0E000000 (game maps
  ea 0x10000000 -> io 0x0E000000, 1 MB). Upstream wrote reports at io 0x27110/0x27120 = live command
  buffer -> "unmapped-JUMP" resyncs on {timestamp,value,0} records. Patched via bl_patch_upstream()
  (CMakeLists.txt: generic anchor-replace patched copies of upstream files; ';' as @SEMI@).
  After it (out/m3/rep1.log): no unmapped-JUMP resyncs, but "FIFO resync (jump-park)" at io
  0xCF010/0xE2710/0xF6790/0x10A660/0x11E4C0 (0x14000 apart), and still NO draw_arrays/draw_indexed reach
  the backend: the 60 dumped frames hold only clears (clears count as draws for CELLMARK_DUMP_MINDRAWS).
- Intermittent stall (about 1 run in 3) before menu.umd: task 0 of taskset 0x0232C000 parks in
  WAIT_SIGNAL. Treat a run without "menu.umd" in the log as void.
- Chain 2 (0x113AE300, 192-slot ring) never gets a job.
- BLACK FRAMES SOLVED (2026-11-27): Blacklist draws IMMEDIATE MODE only: BEGIN_END (0x1808) around
  NV4097_INLINE_ARRAY (0x1818), zero DRAW_ARRAYS/DRAW_INDEX_ARRAY (RSX_LIVE_FEED_DBG=1, GCM_METHOD_HIST=20).
  rsx_d3d12_backend drops inline arrays; only the live-draw engine (D3D12) and the register-file draw engine
  (Vulkan + guest programs) take them. Upstream never initialises the live engine outside
  runtime/ppu/tests/boot_main.cpp, so src/compat/main.cpp now wires it the same way (bl_rsx_init/present/pump,
  opt-in RSX_LIVE_DRAW=1: null-backend window + rsx_live_draw_init + present of the current display buffer).
- M3 REACHED (out/m3/ld2, LD_FRAME_DUMP): copyright/legal screen renders correctly (frame 180), then the
  PRESS_START_BG.bik backdrop (SMI grid + logo) from ~frame 5000 on. "PRESS START" text not seen yet.
  Run: BLACKLIST_USERDATA=... RSX_LIVE_DRAW=1 LD_FRAME_DUMP=out/m3/ldN LD_FRAME_DUMP_EVERY=30
  .venv/Scripts/python scripts/run_secondary.py --timeout 180 --log out/m3/x.log -- build/d3d12/ProjectBlacklist.exe
  game/PS3_GAME/USRDIR/EBOOT.elf   (CELLMARK_DUMP reads the legacy backbuffer: always black with the live engine.)
- Job descriptors: +0x78 holds the job's command-buffer EA (BLACKLIST_DIAG_JOBDESC=1 prints them).
- M4 progress (2026-11-27): PRESS START SCREEN RENDERS (out/m4/ld4 frames ~1260-1620: logo, "PRESS START",
  autosave notice). Root cause of the frozen backdrop: OUR shim cellFiberPpuContextSelf (0x34A81091) took r3 as
  an out-pointer and stored 0 through it; the function takes no argument and returns the context. func_0018E260
  calls it with the new "MyLevel" object in r3, so the store zeroed its vtable -> NULL calls on tid 6 every frame,
  no menu, no pad polling. Found by PPU_WWATCH on the heap band 0x11CB0000+0x20000 (object EA moves per run).
  Also added HLE cellSpursJoinTask2 (0xA7A94892, waits on the enabled bit, exit code from +0x1980) and
  cellSpursDestroyTaskset2 (0x1EBCF459); both were faked CELL_OK before. NID names: hash the strings in
  tools/rpcs3/*.exe (433 cellSpurs/cellFiber/... names).
- userdata/dev_flash/sys/external/flashMP3.pic must exist (copy from tools/rpcs3/dev_flash, firmware-derived,
  not committed), else "cellMSMP3Decoder: Error loading MP3 codec".
- Pad input: PAD_SCRIPT="<sec>:<mask>,..." times count from the FIRST cellPadGetData poll; START=0x0008,
  CROSS=0x4000 (DIGITAL1 low byte, DIGITAL2 in bits 8-15). PAD_FILE=<path> for closed loop. "[cellPad] GetData
  polling begins" marks the first poll (it never printed while MyLevel was broken).
- M4 NEXT (2026-11-27, out/m4/pad5.log): START is accepted (PAD_SCRIPT t=8s). Right after it the screen goes
  mostly black with a small element every ~6 s (frames 1470-2850 in out/m4/ld5; a loading/saving icon?), and
  tid 6 calls through a garbage object: r3=0x000297D8 (an EBOOT code address) at lr 0x00F8F040/0x00F8F020 in
  func_00F8EF9C, chain func_00FFEF00+0x98 <- func_01005A60 <- func_010030A0 <- func_002A5F10 <- func_003B1F18
  <- func_003CCB48 <- func_003CD1A8 (same menu-level object code as before). func_00FFEF00 walks a list at
  [r4] calling func_00F92460 and reading +0x2C; find where the 0x297D8 "object" comes from (check our other
  shims and faked CELL_OK imports first: the last bug was a shim writing through r3). CROSS presses at 28/36 s
  never logged: check whether polling stops after START.
  Test: BLACKLIST_USERDATA=... RSX_LIVE_DRAW=1 LD_FRAME_DUMP=out/m4/ldN LD_FRAME_DUMP_EVERY=30
  PAD_SCRIPT="8:0x0008,14:0x0008,20:0x0008,28:0x4000,36:0x4000" .venv/Scripts/python scripts/run_secondary.py
  --timeout 240 --log out/m4/padN.log -- build/d3d12/ProjectBlacklist.exe game/PS3_GAME/USRDIR/EBOOT.elf
  Frames are PPM; convert with the inline ppm2png snippet (no PIL in .venv).
- M4 REACHED (2026-11-27, out/m4/pad7.log + ld7): START -> "Please wait / Saving" -> SELECT DIFFICULTY menu ->
  CROSS picks NORMAL -> prologue cinematics play (frames ~3000-9700). Root cause of the post-START black screen
  and the r3=0x000297D8 NULL bctrs: cellFiber PPU CONTEXTS were faked (AGAIN). The game's loader coroutines
  (wrapper func_00196A58: Run from thread, Switch between contexts, ReturnToThread(0), sentinel 0x87654321 =
  "the thread") never ran. src/compat/fiber_context.cpp implements Initialize/Finalize/Run/Switch/
  ReturnToThread/Self/_AttributeInitialize on Win32 fibers (16 MB host stack reserve, own ppu_context each,
  g_trampoline_fn cleared across switches, warning if a context changes host thread: never seen so far).
  All 8 cellFiber import NIDs are now known (0x31252EC3 = _cellFiberPpuContextAttributeInitialize).
  LD_FRAME_DUMP needs its directory to exist (no frames otherwise, silently).
- Milestone 5 (approved 2026-11-27): first level playable: past the cinematics, the mission loads, Sam
  renders and the pad moves him. Verify with LD_FRAME_DUMP + PAD_SCRIPT.
- M5 run1 (out/m5/run1.log, ld1, 600 s): intro cinematics play to the end (01_Intro.bik), level S_AFB_Global
  streams during the video (last open: AnimationsBundle/.../Camera/CamAnims.bundle, line 715825), Havok starts
  ("hkSpuUtil Helper" thread), then at line 716437: flag_wait on id 0x83F045E1 (garbage) -> ESRCH, NULL reads
  at 0x7F64/0x0 from LLE libspurs_jq, and "SDK INTERNAL ASSERTION FAILURE: libspurs_jq ... job_queue_semaphore.cpp
  line 164 _cellSpursJobQueueSemaphoreAcquire" + "Aborted.". Screen then stays on "LOADING DATA" forever.
  Lead: the job queues (cellSpursJq) still never run jobs; make the JQ work (JQ SPU kernel or host HLE runner).
- JQ FIXES (2026-11-27, BLACKLIST_DIAG_JQ=1 in diag_hooks.cpp logs the LLE JQ entry points):
  1. _cellSpursCreateJobQueueWithJobDescriptorPool returned 0x80410A10 (ALIGN): upstream ppu_hle.cpp REENTRY_ISO
     runs LLE exports 0x1000 below the caller's r1, so stack args (9th+) were garbage. CMakeLists patches a copy
     of ppu_hle.cpp (scaffold) to copy the param save area 0x30..0x200. bl_patch_upstream now also handles
     scaffold files and adds the original dir as include path.
  2. Then 0x80410A02 (INVAL): sys_memory_get_page_attribute reported access_right 0x8; patched to 0xF (SPU bit).
  3. Queue created, AddWorkload pm=0x48107200 (16 KB). PM lifted by scripts/lift_spujob.py (new PMS list,
     bytes from tools/prx/libspurs_jq.prx +0x7200, LS 0xA00) -> src/gen/spujob/spupm_176499270D9C012A.
  4. PM DMA'd its second half from EA 0x4A00: SpursKernelContext.wklCurrentAddr (LS 0x1D0) held 0xA00, not the
     PM EA. Patched spurs_policy.c copy -> real EA (PM loads 0x3B00 from 0x4810B200). Self-modifying bits run
     through the SPU interpreter ([spu-smc] lines).
  Result (out/m5/run4.log, ld4): no assert any more, loading passes CamAnims and Havok setup, but stays on
  "LOADING DATA": a thread blocks in "flag_wait flag=1 ... awaiting bits=0x2" (flag 1 created at SPU init,
  type 0x200) forever. NEXT: who waits (lr), who should set bit 0x2 (JQ PM event? SPURS handler?), and
  whether the JQ PM ever fetches a job (spurs-pm DMA trace closes after 96 lines; g_barrier_sync_watch reopens).
- More JQ fixes (2026-11-28, all CMakeLists bl_patch_upstream copies):
  5. lv2_register.c spu_deliver_user_event dropped SPU->PPU event-flag codes 128/192 under SPURS: now delivered.
  6. The PM's second half (LS 0x4A00..0x8500) runs in the SPU interpreter; its bisl to selectWorkload (0x9D0)
     executed empty LS -> branch-to-0 at 0x9D4 on every run. spu_interp.c now returns at 0x9C0/0x9D0 in
     policy mode and spu_channels.c rejoins the resolver there (kernel-service intercept).
  7. sys_event.c: the first blocking flag waits print the waiter's guest stack ([GSTACK:flagwait]).
  Result (out/m5/run8.log): no branch-to-0; the waiter on flag 1 bit 0x2 is tid 6 in LLE libspurs_jq
  (lr 0x481030D8, jq 0x11390A00; chain func_0004A44C <- func_00FFFA10 <- func_001991CC <- func_00199258).
  Right after, the JQ PM runs and issues "[mfc-list] ISSUE img=832307498 cmd=0x46 dest_lsa=0x3AB80 list
  0x3EC30 size=0x0 (0 elems)": a GETL with an EMPTY list, so no job descriptor/binary arrives and nothing
  sets flag 1. NEXT: why the list size is 0 (what the PM read from the queue at jq+0x000/0x910; compare with
  what Port2PushJobListBody wrote), using the spudis.py-style decoder on the PM (LS = PRX 0x7200 + x - 0xA00).
  run9 (SPU_INTERP_STATS=20 SPURS_PM_TRACE=1): during the wait the JQ PM SPINS in the interpreter, 28M steps/s,
  pages 0x8400/0x8000 (entries 0x4C6C x697k, 0x5F54 x348k, 0x83B4 x348k per 20 s). 0x83B4.. is a DMA issue
  (wrch 16-21: LSA/EAH/EAL/Size/Tag/Cmd, sizes 0x400/0x100, then tag-update + rdch 24 wait); 0x5F54 is the
  return from selectWorkload (poll -> "continue"). So it loops poll -> fetch -> nothing -> poll. Suspects:
  (a) our selectWorkload answer (r3=0 "continue", and it copies the instance's first line to LS 0x100) is not
  what the JQ PM expects; (b) the queue state it fetches (jq+0x000 0x70 B, jq+0x910 0x10 B) says empty because
  the push side (LLE Port2PushJobListBody) wrote somewhere else or used an atomic the PM never sees.
  Also: lifting the 2nd half (0x4A00-0x8500, PRX 0xB200) as a verified overlay would stop interpreting it. Open items: Run
  cause on exit is a guess (0); the 1-in-3 WAIT_SIGNAL stall; chain 2 never gets jobs; Vulkan target.
- JQ JOBS RUN (2026-11-28, commit 55a370e):
  8. The poll -> fetch spin was not the queue: selectWorkload called from INTERPRETED code set pc = link
     (0x5F54) but the interpreter had already returned, so every PM run ended there and restarted at 0xA00.
     spu_interp.c copy sets bl_svc_from_interp; the spu_channels.c select intercept then resumes the
     interpreter (spu_smc_microstep). The PM now stays resident on SPUs 0-4 and polls (~440K polls/s/lane).
  9. The lane that fetched a job (desc 0x100 B GETF, binary EA 0x1E7AE00 0x7E40 B to LS 0x7C00, empty input
     list = sizeDmaList 0, fine) hung: lifted func 0x49C8 ended at the 16 KB image end (0x4A00) and returned
     with stale pc -> drain re-entered 0x49C8 forever ("drain-resume ... lifted entry 0x049C8").
     lift_spujob.py PMS now lifts LS 0xA00..0x6600 (5th field lift size; fp still over 16 KB). LS 0x8000..0x8490
     (init code, under the job load area 0x7C00..) stays interpreted. NOTE: PRX file offset = vaddr + 0x100.
  Result (out/m5/run14.log): flag 1 waits are satisfied repeatedly, the load continues, the prologue Bink
  cinematic plays (ld14 frames to ~12360), then near-black frames until the 420 s timeout. New: null-call
  near lr 0x00197428 (tid 43, func_000DC398 bctr to NULL, r12 opd 0x3) and unresolved indirect calls to
  0x1C2/0x3C from the same lr: check. Job binary 0x1E7AE00 runs interpreted (lift it at base 0x7C00 later).
  BLACKLIST_PM_LSDUMP=<dir>: src/compat/pm_lsdump.c snapshots every PM context's LS+regs every 30 s.
  PM disassembly: scratchpad-style script over tools/prx/libspurs_jq.prx, LS x = file 0x7300 + x - 0xA00.
- M5 STALL AFTER THE CINEMATIC (2026-11-28, runs 15-21, 840-900 s each; frames stop at ~11500-12960, the
  last ones near-black, game threads keep running). Fixed so far:
  - job fp 0x343F840C4887F4E4 (70688 B, chain 1, NOT in the EBOOT, streamed from data) was dropped -> FIFO
    jump-park resyncs. lift_spujob.py JOB_FILES lifts SPU_DUMP_MISS captures from tools/spujobs/ (ignored,
    game-derived; recapture with SPU_DUMP_MISS=<dir> if missing). Now ~650 hits/run, no late resyncs.
  - job fp 0xA525A4C0774FE89D (14656 B) = Edge "JobExtrudeAndCull" (shadow extrusion), lifted the same way.
  Open (not reproducible every run, timing-dependent):
  a) run20: A525 job runs once and hits "EDGE ASSERTION FAILURE" line 462 of JobExtrudeAndCull.cpp
     (assert fn LS 0x630, prints string 0x3480, stop 0x3FFF -> "[spu] img=... synthesised stop 0x3FFF at LS
     0x00668"). Check at 0x21B4: (r88 + *(r81)) & 15 != 0; fn 0x2038(r3,r4): r88 = word at r4+0x54 (param
     struct, likely in the ioBuffer). Then the PPU spins forever in func_0127ECE0 (lwarx loop on obj+0x1D0,
     obj 0x1184C510 in run20) waiting for the job's completion. Suspect our spurs_job.c LS layout (ioBuffer
     packing: each DMA element is rounded to 16 B; hardware may keep the EA's low 4 bits, or a field is
     read differently). Diag ready: BLACKLIST_DIAG_JOBSIZE=14656 (src/compat/job_diag.c, patched spurs_job.c)
     dumps layout + descriptor for the first 3 such jobs. run21 never dispatched it (timing), retry.
  b) run21: main loop iterates a list with NULL entries: HOTREAD on NULL+0x10/0xC in func_013E2134
     (lr 0x013E2200), entries at [obj+0x30]+i -> +0x44 = 0. Probably data an SPU job should have built.
  c) taskset 0x11379C00 runs out of ids ("no free task id (all 128 enabled)"): tasks of images 317482287
     (spuelf_2ec652f9) / 293873639 (18427e7f) wait forever in a counting-semaphore loop (lifted fn 0x4664:
     GETLLAR/PUTLLC decrement, waits at 0x46F4 while 0) on line 0x16C5CE00 (run19). Find the producer.
  d) harmless so far: worker-thread exit callback through a destroyed object (null-call lr 0x00197428).
  Tools added: BLACKLIST_PM_LSDUMP=<dir>, PPU_HOTMAP=1 (upstream), the "[evt] LONG flag_wait" print (20 s).
  Test command (900 s; the stall shows at ~frame 12000):
  BLACKLIST_USERDATA=... RSX_LIVE_DRAW=1 LD_FRAME_DUMP=out/m5/ldN LD_FRAME_DUMP_EVERY=240
  PAD_SCRIPT="8:0x0008,14:0x0008,20:0x0008,28:0x4000,36:0x4000" SPU_DUMP_MISS=out/m5/missN
  .venv/Scripts/python scripts/run_secondary.py --timeout 900 --log out/m5/runN.log -- build/d3d12/ProjectBlacklist.exe
  game/PS3_GAME/USRDIR/EBOOT.elf     (mkdir the ld/miss dirs first; frames are PPM, mean brightness check).
- 2026-11-28 runs 22-24:
  - (a) A525 descriptor (run22/23): 3 input DMA elements (0x60, 0x60, 0x330/0x340), all EAs 16-aligned, inout
    0x3F0, stack 0x2000. So the loader packing is NOT the cause. Check at 0x2194: r88 = desc+0x54 (0xD0),
    r81 = LS pointer #2 of the input-buffer pointer array built by 0x2060 (= in2), *(in2) + 0xD0 must be
    16-aligned. in2 = list of object EAs (0x80/0x200-aligned) -> run20's assert means a bad/stale list entry
    (race with the PPU producer). No assert in runs 22/23. job_diag.c now also dumps the input elements.
  - (c) run22: 589 task contexts; taskset 0x11379C00 gets a burst of ~213 tasks (entries 0x1EF8380 = image
    317482287, 0x1F1D180 = 293873639) right after an UNRESOLVED (faked CELL_OK) cellSpursTryJoinTask2
    (NID 0x838FA4F0, ts 0x11379C00 id 0, lr 0x00199400). Now a real shim (BUSY while enabled bit set).
    Also shimmed cellSpursSendWorkloadSignal (0x1D2BCA4B, from LLE JQ, wid 0). Remaining faked NIDs:
    cellHttpInitCookie, sceNpBasicSetPresenceDetails2 (harmless). The semaphore wait (fn 0x4664 in
    src/gen/spujob/spuelf_2ec652f9b6f3) is a GETLLAR/PUTLLC decrement of a u16 count, waits on the
    lock-line-lost event while 0. NID resolver: scratch nid2.py idea = hash every identifier in tools/rpcs3/*.exe.
  - run25 (TryJoinTask2 -> AGAIN): "no free task id" GONE. Frames still stop after the plane cinematic
    (ld25 frame 12000 = cinematic, 12240+ black, live-draw frames stop at 12576, SetFlipHandler re-armed 9372x).
    Log tail = taskset 0x12246A80 task 0 signal ping-pong (normal worker, spam). src/compat/watchdog.cpp:
    BLACKLIST_WATCHDOG="300,450,..." dumps HLE-inflight + guest lr/stack per thread (run26).
  - ROOT OF THE POST-CINEMATIC STALL (run26 watchdog): render thread tid 11 spins in func_0127ECE0 (wait
    while word obj+0x1D0 == 0, obj 0x1184C100, called from func_0127ECF8 lr 0x0127ED64), so flips stop
    (frames end between 300 and 450 s). The producer is the A525 JobExtrudeAndCull job: it runs ONCE per run,
    right then, and ends at the Edge assert EVERY run ("[spu] img=... exit: synthesised stop 0x3FFF at LS
    0x00668"; the EDGE text is not always printed). Fix the assert -> the job writes obj+0x1D0 -> rendering
    continues. BLACKLIST_DIAG_JOBSTOP=14656 (job_diag.c bl_job_post, patched spurs_job.c) dumps GPRs + LS at the stop.
  - A525 ASSERT ROOT CAUSE (runs 27-30): it is the line-480 check (prefetch of list[i+1] at 0x2254), not 462.
    At i=199 list[200] (LS 0x3FE0) read DEADBEEF: the JOBCRT (fn 0x3230) writes DEADBEEF stack guards in the
    32 B BELOW sp - r1.word1, and upstream spurs_job.c set word1 = sp - stk_base, so the guards hit the last
    32 B of the ioBuffer (io 0x3C00 + 0x3F0 ends at 0x3FF0, stack base 0x4000). Fix (CMakeLists patch of
    spurs_job.c): word1 = sp - stk_base - 64. Affects every job whose buffer ends right under the stack.
    The in-place flag pass over in2 (byte i at in2+i, trailing the reads) is by design.
  - run31 (with the -64 fix, partial: killed by Claude Code for low system memory at ~frame 12064): A525
    STILL asserts. Now only 0x3FF0..0x3FFF is DEADBEEF = the CRT's guard right AFTER the ioBuffer
    (fn 0x317C: table 0x3870, entry = ioBuffer + align16(desc+0x14 sizeInOrInOut); guards after each buffer
    are by design). At the stop r83 = 0xCB, r80 = 0x3FF0: the loop prefetched list[204], one past a
    0x330-byte (204-entry) list. Count is desc+0x50 (r90; 0xC9 in run27). Suspect a descriptor whose count
    and list size disagree (torn/reused descriptor: the PPU reuses them per frame and our jobs run late).
    NEXT: rerun with BLACKLIST_DIAG_JOBSIZE=14656 BLACKLIST_DIAG_JOBSTOP=14656 and compare desc+0x50 with
    in2 size/4 for the failing instance.
  - run32 CONFIRMED TORN DESCRIPTOR: LS copy sizeInOrInOut 0x3F0, guest 0x400 (list 0x60+0x60+0x340,
    count 0xCD). The game publishes the JOB command before its last descriptor store; jm2 on hardware
    DMAs the descriptor ~1 us later, our walker reads at once. No job guards used. Fix: bl_job_settle
    (job_diag.c, first thing in patched spu_run_spurs_job): wait <= 2 ms until an in-out job's
    sizeInOrInOut >= sum of its input DMA sizes. "[job-settle]" lines log waits. Testing in run33.
  - run33: early hang at frame 1824 (event-queue FULL spin, NULL writes, 57 GB log; deleted). Treated as the
    known intermittent early stall; runs now get a 5 GB log-size kill guard. run34: too slow, timeout
    before A525. run35 (1200 s): A525 asserted again with a CONSISTENT-at-settle but torn LS copy
    (sizeIn 0x3E0 vs list 0x3F0; guest 0x3F0). Producer func_01281FFC writes +0x14, then +0x44/+0x40,
    +0x50, then publishes (func_00BF5468): the copy saw new in2 + old sizeIn, so the descriptor was being
    re-armed IN PLACE while our late walker staged it. bl_job_settle now also requires two identical
    0x100-byte snapshots 2 us apart. Testing in run36. If it still tears: snapshot once and stage from the
    snapshot (spurs_job.c reads the guest twice: g16/g32 at the top, memcpy later).
  - CORRECTION (run37): NOT a torn descriptor. In every run the LS sizeInOrInOut is exactly guest - 16:
    the JOBCRT Ver14 itself subtracts 16 (constant {0,-16,-16,0} at LS 0x36C0, applied to
    useInOut/sizeIn/sizeOut/stack in fn 0x3090) when jobType (+0x2C byte) has 0x02 =
    CELL_SPURS_JOB_TYPE_MEMORY_CHECK, then writes DEADBEEF at buffer + size. The job manager must
    hand such jobs sizeIn/sizeOut + 16. Fix (CMakeLists spurs_job.c patch, bl_memchk): +16 to
    size_io/size_out for layout and in the LS descriptor copy. bl_job_settle/snapshot removed (wrong
    theory). Stack-guard -64 fix stays (run27 had BOTH guards: 0x3FE0 memcheck + 0x3FF0 stack).
    Testing in run38.
  - POST-CINEMATIC STALL FIXED (run39, commit ebcd1dc): A525 ran 42x, 0 asserts, frames to 19808 in
    1200 s (900 s ~ frame 16992). In-engine scene renders after the cinematic (ld39 frame 12480+: night
    sky, horizon, waypoint marker, lens flares), nearly static to 19680 -> likely waiting for input.
    Runs now need --timeout 1200 (the cinematic ends ~600-900 s, varies by run). run40: PAD_STICK
    "128,0,128,128,800,1180" (left stick forward 800-1180 s) + CROSS at 760/780 s to test movement.
    Log floods (>5 GB) happened in 2 of ~7 runs (run33 early, run38 at frame 11648): unexplained, the
    5 GB kill guard in the run command handles them.
  - run40 (2026-11-28): much faster (cinematic done by ~7 min), in-game night scene at frame 13320, then
    frames STOP. Watchdog: render thread tid 11 in func_00BDE8B8 (from func_012900F8+0x30): usleep(100) loop
    while *(0x20000FC0) < 0x1D947 = RSX label 252 (cellGcmGetLabelAddress(byte obj+0x6710)), a GPU fence.
    Cause: "FIFO resync (jump-park) 0x940C0 -> put 0xA9E10, rescued 2 fences, 0 labels" right before:
    the 50 ms GCM_PARK_GRACE_MS ran out before the Edge job filled the self-JUMP hole, the span with the
    label release was dropped. Test: run42 with GCM_PARK_GRACE_MS=10000 (if the park then resolves, the
    job is just late; if it still resyncs, the job never comes).
  - run41 (16:41, frames to 15600 then stop ~630 s): another stall form, also right after a jump-park
    resync (0x20F9F0, line 9986473): render tid 11 waits in LLE libspurs_jq (lr 0x481030D8, jq 0x11390A00)
    on flag 1 bits 0x4 ("LONG flag_wait" from line 9992444).
  - TWO SESSIONS on this repo (2026-11-28): session B drives the game and owns job performance
    (spurs_job.c, job_diag.c, BLACKLIST_JOBPROF; runs out/m5/fb_runN). The other session owns the FIFO
    park/resync stall (cellGcmSys.c patch copy, run_secondary.py; runs out/m5/cc_runN). One game
    instance at a time. Pending test: run40 command + GCM_PARK_GRACE_MS=10000.
  - [session B] run41 pad script: START+CROSS at 200/203 s and 300/303 s seems to skip cinematic parts
    (frame 15200 by 600 s). BLACKLIST_JOBPROF=1 (job_diag.c + 3 marks patched into spurs_job.c) prints per
    job-binary size: count, stage/run/post us, busy %, job-thread count, every 10 s. run42 (menus only,
    window closed externally at ~70 s): ~50 us per job (stage ~14 + run ~20 + post ~7), 2 job threads.
    So the gameplay ~1 fps of run41 is probably NOT job cost (my 2.4 ms/job estimate was wrong).
    fb_run43 (17:29-17:50): GCM_PARK_GRACE_MS=10000 + JOBPROF + run41 pad script, 1200 s.
  - [session B] fb_run43 RESULT: with GCM_PARK_GRACE_MS=10000 there are 0 jump-park resyncs and frames
    keep coming (21664 @600 s, 32352 @900 s, 42336 @1180 s, ~36 fps late). The Edge job that fills the
    self-JUMP hole is late, not missing. Jobs: 21216 B ~2430/s 25 us, 70688 B (0x343F) ~1970/s 83 us,
    ~22% of one thread, 2 job threads. BUT the dark-sky scene of run41/fb_run43 is the PAUSE screen
    (HUD "PAUSED" bottom right, frame 42960): START at 300 s paused the game. Use only the 200/203 s
    START+CROSS. fb_run44 (17:55-18:16) tests that + stick 500-1180 s.
  - PARK GRACE DEFAULT (2026-11-28, after fb_run43): blacklist_paths.cpp prepare now sets
    GCM_PARK_GRACE_MS=10000 unless the environment sets it. Not built yet (exe locked by fb_run44).
    Side effect: a park the title really abandons now freezes the FIFO once for 10 s. Fallback if that
    bites: make the resync rescue walk (cellGcmSys.c ~1954) step past CALLs instead of stopping there,
    so label releases after a CALL are not lost. (Built into build/d3d12 by session B; fb_run45 tests it.)
  - fb_run44 "static scene" = LIVE GAMEPLAY tutorial: full-res crop of ld_fb_run44/frame_018960.ppm shows
    "X CLIMB" + "PRESS L3 TO CROUCH / REDUCING YOUR VISIBILITY AND SOUND". The tutorial likely gates
    movement on L3 (PAD_SCRIPT 0x0002). 320x180 PNGs are too small for HUD text: crop the PPM.
    session B's fb_run46 taps L3 every 5 s from the prompt, then CROSS, then stick forward.
  - LOG VOLUME (2026-11-28, fps/stutter lane): fb_run44 printed 10M lines in 1200 s. Upstream PS3_VERBOSE
    (runtime/ps3_log.h) gates most of them, but unset + redirected stderr = verbose ON, i.e. every
    run_secondary run. All guest threads share one stderr FILE lock (ps3_log.h: can starve threads for
    seconds). CMakeLists now also gates cellSpurs _SendSignal/CreateTask, sys_event "queue FULL -> EBUSY"
    and spu_workload async dispatch/RETURNED/"[taskset] built". PS3_VERBOSE=0 = quiet; PAD_SCRIPT,
    [cellPad], [live-draw] frame N, watchdog and LONG flag_wait lines stay. NEXT: fps with PS3_VERBOSE=0
    vs fb_run44 (~8 fps); the user's stutter report came from a redirected (verbose) run.
  - EARLY STALL (fb_run45, frames stop at 1760 near press-start, ~15-20 s after the first pad poll; the
    20 s PAD_SCRIPT press never fired): render tid 11 is blocked in HLE sys_lwmutex_lock on lwmutex
    0x1AC72F58, taken in func_013FE114 (+0x40 -> func_001C0FE4) after a lookup (func_013AF0B0). tid 6
    (the thread that runs the cellFiber loader contexts) has func_013FE114+0x128 lower in its stack,
    but its thread ppu_context only shows a parked frame (func_0131998C -> func_0004A510 wait). Theory:
    a FIBER context holds the lwmutex (owner = tid 6, fibers share the thread id) and is suspended, or
    it waits for tid 11. Diag added (uncommitted, not built): patched ppu_sysprx.cpp copy records the
    lwmutex each blocked thread waits on (bl_lwm_wait), BLACKLIST_WATCHDOG now prints "blocked on
    lwmutex X: owner tid N, recursion R" and every fiber-ctx (state, lr, sp, guest stack "fiberctx").
    The upstream [LWM-BLOCK] line also shows the owner, but it is capped at the first 40 blocks.
    Built + committed 4c1696a; smoke run out/m5/cc_run1.log prints 4 suspended fiber contexts (tid 6).
    tid 6's parked frame func_0004A510 -> func_00049D30 is a lock wrapper (calls stubs func_019D5818 =
    sys_lwmutex_lock, 019D5C78 = trylock, 019D5850 = unlock). g_hle_inflight[6] is shared by the thread
    and its fiber contexts, so "not in HLE" for tid 6 proves nothing. Likely AB-BA: tid 11 holds lock A
    and waits on 0x1AC72F58, tid 6 (or one of its fibers) holds 0x1AC72F58 and waits on A.
  - GAMEPLAY FPS (~8): NOT logging (fb_run46 with PS3_VERBOSE=0: 12.9 MB log, same ~8 fps). Jobs are
    ~22% of one thread (session B). New: BLACKLIST_PROF="<from>,<to>" (src/compat/profiler.cpp +
    patched ppu_loader.cpp accessor bl_ppu_contexts) samples every guest thread ~1/ms and prints per
    thread the share of "HLE <name>" vs "lr <addr>".
    cc_run2 (620-740 s gameplay, out/m5/cc_run2.log [PROF]): render tid 11 is 85% idle (lr 0x001973C8 =
    indirect call = event_queue_receive wait) + 7.6% label-252 wait -> NOT the limit. Main thread tid 6:
    75% inside cellFiberPpuContextRun (lr 0x001988B8, stub func_019D2788 = NID 0xABA1C563), 7.6% LLE
    libspurs_jq (0x481030D8), 6.6% ContextSwitch, 2% cellSpursJoinTask2. Busy: tid 16 (0x0014FA38 ->
    func_0014A904 + sys_time_get_system_time, timer/spin?), tid 19 (0x00EAEE4C), tid 22 (0x00F63808,
    8% _cellSpursSendSignal). A constant "lr X 100%" = blocked in a syscall (only HLE imports show as HLE).
    profiler.cpp now samples the RUNNING fiber ctx (bl_fiber_running_ctx in fiber_context.cpp) and keys
    on lr + 2 saved return addresses. NEXT: rerun the profile and find what the fibers spend time on.
    tid 16's hot loop (func_0014F9B0): poll func_0014F88C(r27) until != 0xFFFF, with a timeout from
    func_0014A904 (clock) -> a busy-poll that burns one host core, probably not the frame limit.
    fb_run49 fiber profile (BLACKLIST_PROF=650,750): tid 6 time is spread over fiber code
    (0x00198A40/0x001989BC < 0x0022286C < 0x00E43B80), LLE libspurs_jq waits (0x481030D8 / 0x481046A4,
    ~20%) and ContextSwitch (~9%): the main thread mostly WAITS for JobQueue jobs.
  - JQ JOB OVERLAY (2026-11-28): the JobQueue PM loads job binaries itself at LS 0x7C00, outside its
    lifted image, so they ran INTERPRETED. lift_spujob.py OVERLAYS lifts them at the load LSA and
    registers spu_overlay_register_verified_region(src EA, 0x7C00, size, img 0x32xxxxxx, bytes): a GET
    from the source EA makes it resident, the first dispatch byte-compares it once (mismatch ->
    interpreter, safe). First: 0x01E7AE00 (0x7E40 B, fp 0xEA6CB0CF5B05F21A, 515 funcs, 0 unsupported).
    Test cc_run3 (SPU_INTERP_STATS=120 + PROF 620-740) vs fb_run49. Other JQ job binaries: find with
    SPU_INTERP_STATS / BLACKLIST_DIAG_JQ and add to OVERLAYS.
    cc_run3 (overlay 0x1E7AE00 only): no gain (5-6 fps late). SPU_INTERP_STATS: still 11-24M steps/s,
    hot pages of the PM image 0x319C012A at LS 0x8000/0xD800/0x14C00-0x16000 (OTHER job binaries) and
    interpreter entries PM 0x502C (66803 calls / 120 s, missed by --auto-functions) + overlay
    0xA7A0/0xA918/0x9A5C/0xA9FC. Now: EXTRA_LIFT_ARGS (--return-entries + those entries) and ALL 6 "bin2"
    JOBCRT Ver14 binaries of the EBOOT as overlays (bin2 at +0x20, sizeBinary at +0x40): 0x1E4F780
    0x178F0, 0x1E67200 0x34D0, 0x1E6FC80 0xB040, 0x1E7AE00 0x7E40, 0x1E9CF80 0x1FC0, 0x1E9F080 0x146C0;
    ~4000 functions, 0 unsupported. BLACKLIST_JQ_OVERLAY=0 = A/B off. lift_spujob.py now generates into
    src/gen/spujob.new and swaps (session B's fb_run50 build linked a half-regenerated tree; that run died
    at 47 s: "stuck calling 0x72B73162" from tid 6 lr 0x012F1CC4; fb_run51 on the same exe did not).
    fb_run52 (6 overlays + PM split at 0x502C + --return-entries): interpreter load ~0 (was 11-24M
    steps/s) BUT "[spu-depth] img=832307498 pc=0x0D198 host_depth=2000 -- lifted call recursion, halting
    the SPU" (log line 40142; loop 0x5000 -> 0x231C -> 0x5A50 -> job 0x1B6D4 -> 0xB044 -> 0x8468) and
    the game stalled at frame 11968. RULE: no function splits in images whose code loops across the
    split (fall-through to a split becomes a nested host call). EXTRA_LIFT_ARGS is empty again; the
    6 overlays stay. NEXT: cc_run4 (overlays on, no splits): recursion? fps? Then BLACKLIST_JQ_OVERLAY=0 A/B.
  - GAMEPLAY FPS FIXED (cc_run4, 2026-11-28, build 8:41 PM = 3191f22 tree): with the 6 JQ job overlays
    lifted (no splits) gameplay runs 37.7-40.7 fps (watchdog 600 s frame 23296, 880 s frame 33856; dump
    times 39.4 fps late) vs 8.7 fps with BLACKLIST_JQ_OVERLAY=0 (session B's fb_run53, same build) =
    ~4.5x. No "[spu-depth]" recursion, no FATAL. SPU interpreter 4-5M steps/s left. Render tid 11 now
    waits ~37% on RSX label 252 (lr 0x00BDE8D8): the GPU side (FIFO drain / live-draw) is the next limit.
    The world below the horizon now shows faintly (out/m5/cc_ld4/frame_034560: runway, structures)
    instead of pure black; still far too dark (lighting composite, see session B's fb_run53 note).
  - TOOLS (2026-11-28): scripts/run_report.py <log> [--frames DIR] = one-page run summary (fps per
    watchdog mark, stalls, resyncs, lwmutex/fiber state, pad, busy [PROF] threads, live-draw drops,
    render-target sizes, last-frame brightness whole/lower half). scripts/shader_extract.py = AOT
    shaders step 1: splits the decrypted .sdat archives (CGB records: +8 u16 ucode size, +0xA type,
    ucode at +0x20) into out/shaders (677 VP + 2148 FP, 2139 unique FP).
  - [session B] fb_run46 (PS3_VERBOSE=0, L3 every 20 s from 500 s + CROSS 10 s after each, stick fwd
    500-1180 s): log 12.9 MB (was ~600 MB); frames 14400 @600, 16768 @900, 19040 @1180 (~8 fps late,
    same as verbose fb_run44, so logging is not the gameplay fps limit). L3 WORKS: the "PRESS L3 TO
    CROUCH" prompt is gone, only "X CLIMB" stays. From frame ~13920 the view moves (horizon drifts down
    = camera pitches up, waypoint marker 956,16 -> 900,224) but the waypoint distance stays "5 M": Sam
    does not walk. Pad layout is right (cellPad.h: RX/RY at 4/5, LX/LY at 6/7; press mode copies digital
    to pressure). Suspects: repeated L3 toggles crouch back, CROSS taps interrupt, or Sam faces the
    climbable obstacle. NEXT fb_run47: one L3 at 580 s, no CROSS, stick fwd 600-1180 s; check "5 M".
  - [session B] fb_run47 PAD MOVES SAM: waypoint "7 M" (cyan) at frames 13920/14640 -> "5 M" (yellow)
    from 15840 after the stick push at 600 s (motion in frames 14880-15120), then he stops at the
    climbable spot and "PRESS L3 TO CROUCH" + "X CLIMB" appear THERE (my L3 at 580 s came too early).
    Tutorial order: walk -> prompt -> L3 -> CROSS climb. REMAINING M5 GAP: the lower half of the frame
    (ground, Sam) is pure black even at 5x gain (ld_fb_run47/frame_015840: lower-half mean 2.7); only
    sky, clouds, horizon silhouettes, HUD and prompts draw. Next lead: what draws the world geometry
    (live-draw stats show drop{prim=8 surface=105}, textures decodefail=3; RSX_LIVE_FEED_DBG /
    GCM_METHOD_HIST on a gameplay frame).
  - [session B] RENDER-TARGET TABLE (fb_run47-51): live-draw MAX_SURFACES 64 never frees slots and filled
    before gameplay ("[surfsz] surface table full (64)", drop{surface} 447K of 1.3M groups). 256 and 1024
    filled too: the game renders into a VRAM ring at new offsets each frame (980 distinct keys by fb_run49:
    211x 64x64, 117x 1376x1, 115x 256x1, 83x 128x128, ...; w/h are the real SURFACE_CLIP values, 1-row
    targets are reduction chains). Fix (CMakeLists rsx_live_draw.c block): 1024 slots + LRU reuse of a slot
    idle >= 2 frames (slots 0-2 = display buffers kept), "[surfsz] evict slot ..." logs. fb_run51:
    drop{surface}=0, BUT the lower half is still black (~2.5): the world draws now run, their output does
    not reach the screen. fb_run52: LD_SURF_DUMP=out/m5/surf_fb_run52 at frame 15500 (every live surface
    + non-black count) to see which target holds the world and where it is lost.
    fb_run50 aborted at 47 s ("FATAL: stuck calling 0x72B73162", tid 6): a build linked while
    src/gen/spujob was being regenerated (mixed tree); lift_spujob.py now swaps a finished .new dir in.
  - [session B] fb_run53 (BLACKLIST_JQ_OVERLAY=0, LD_SURF_DUMP=out/m5/surf_fb_run53 at frame 15500,
    1024 PPMs + "[surf-dump] slot=N loc:off WxH nonblack= draw_gen= clear_gen=" lines): THE WORLD IS
    DRAWN. 1137x640 targets at 0x0CFB0000 / 0CFB2400 / 0CFB3800 / 0CFB4C00 / 0CFB7400 / 0CFB8800
    (slots 28, 26, 27, 43, 149, 150; offsets 0x1400 = one 1280x4 B row apart, i.e. MRT planes / overlapping
    views of one buffer). Slot 150 = G-buffer-like (structure, railings, vehicle shapes in white/black),
    slot 26 = cyan fill + horizon objects, slot 28/43 = lit scene: sky fine, below the horizon ~black.
    So the LIGHTING/COMPOSITE pass does not see the G-buffer. MRT is supported in live draw (B..D via
    ld_rt_count, line ~7476). Texture decodefail (7538) are small LUTs (fmt 0x81 32x32, 0x95 128x1, 0xBB
    3x3), not the G-buffer. NEXT: which textures the lighting draws into slot 28 sample and how they resolve
    (texture offset 0x0CFBxxxx at 1137x640 vs the surfaces keyed per offset+size; "surface window"/alias
    logic, LD_TEXSRC_DBG / LD_ALIAS_DBG / RSX_DRAW_CSV with RSX_DRAW_CSV_FROM=<frame>). Also depth: the
    lighting may sample the zeta (self_zeta_read / zdepth snapshot) -- check zeta for these passes.
    Overlapping keys (same memory, offsets 0x1400 apart) are a red flag: a texture read at one offset will
    not see pixels written through a surface keyed at another offset.
  - USER REPORT 2026-11-28: the cutscene STUTTERS (seen live on the 2nd monitor). Suspects: log spam
    (~1.6M stderr lines/run), PPM dumps, interpreted SPU code. Check with a clean run (no diag env) after the stall.
  - [session D] SYMBOLS (commit e46a493): scripts/symbolize.py, docs/SYMBOLS.md. `symbolize.py build` (~6 s)
    writes out/symbols/symbols.json (game-derived, ignored); `symbolize.py LOG` rewrites func_X+0xNN, lr=/addr/cia
    and PROF "< 0x" links to name+off (lr looked up at addr-4); --keep-addr, --coverage. Sources: imports,
    save/restore helpers, UE3 native tables (UObject::execX), SNC RTTI vtables (Class::vfN), lv2 sc wrappers
    (strong); unique/file strings, UE3 IMPLEMENT_CLASS chain -> 2,779 class vtables (C::vfN, C::C,
    C::InternalConstructor) (medium); shared strings, TU locality (<key>:sub_X, 97% leave-one-out), other
    code-built vtables (vt[label]::vfN), wrapper/caller/callee/fnptr propagation, inline-sc bodies (weak).
    62,799/108,319 named (58.0%: strong 2,814, medium 28,859, weak 31,126). Hot coverage: cc_run2 575/970
    (59.3%: strong 36, medium 195, weak 344), PROF leaf lr 39/51; fb_run49 620/1049 (59.1%), leaf 32/39.
    The code builds string addresses with lis+addic. func_00BDE7E0/00BDE8B8 spin with sc 141 =
    sys_timer_usleep (not 100). Slot -> UE3 method names (ue3_method): natives C::execFoo with one
    this-vcall (22 slots, e.g. AActor SetLocation=82 SetRotation=83 SetBase=80), ProcessEvent = slot 2
    (event thunks), FName map (FName::FName 001C6270, 1,491 globals) -> 25 eventX thunks + 14 event-wrapper
    slots; 78 functions. Game natives have no names in the EBOOT (index-registered): a fuller slot map
    needs the UnrealScript packages. Gaps: ~40% of hot frames (string-less helpers), UObject not matched
    (shows as UField+::vfN), LLE jq.
- Milestone 4 (approved 2026-11-27): press-start text/UI overlay visible, then controller input reaches
  the main menu. Verify with LD_FRAME_DUMP frames. Vulkan target later (draw engine needs guest programs
  + glslang).
  Run M3 test: BLACKLIST_USERDATA=... BLACKLIST_WINDOW=secondary CELLMARK_DUMP=60 CELLMARK_DUMP_MINDRAWS=1
  CELLMARK_DUMP_DIR=out/m3/frames build/d3d12/ProjectBlacklist.exe game/PS3_GAME/USRDIR/EBOOT.elf
  Tools: PS3_HLE_ARGS=<nid hex> logs one import's args; NIDs = sha1(name+6759659904250490566427499489741A)[:4] LE.
- [session C] AOT shaders step 2 (2026-11-28): tools/bl_shader_precompile (own CMakeLists, build/tools, links
  upstream rsx_vp/fp_decompiler.c as-is, D3DCompile -> rsx_live_draw disk-cache v2 format). Doc:
  docs/AOT_SHADERS_PRECOMPILE.md. Result: 677/677 VP + 2139/2139 FP translate and compile (0 failures);
  117/138 files of scratch/rsx_shader_cache_v2 reproduced byte-identical (HLSL + DXBC): offline == runtime.
  State the microcode lacks, found by sweep: FP cube_mask is bound state (unit 9 cube, 0x200, under programs
  that never sample it), VP branch bits (417/677 VPs, e.g. 0x1FEB), vtex unit 0 bound without TXL; CGB FP
  +0x1B&0x0E = depth export (59/59), 32-bit export clear in every hit (0x40 seen on 2 unmatched fills). Unmatched 21: 13 PS = archive program but the
  running game's microcode differs (empty cc if-blocks and some inline constants gone: runtime patching of
  static branches?), 6 PS + 2 VS have no archive program. Next: a dev dump of FP microcode on cache miss to
  model the patch; PSO manifest to pick variants. Run: build/tools/bl_shader_precompile.exe (out/shader_precompile).

## Known gaps (provisional: generated NID table vs imports, 261/380)
Not in gen table: cellFiber (7), cellSpursJq (9), cellSpurs trace/join2, sys_net (26), cellHttp (11),
cellSysutilAvconfExt (8), _cellGcmInitBody, _cellGcmFunc15. sysPrxForUser/cellFs are partly registered by the
scaffold instead, so confirm with boot logs.

## Decisions
- 2026-11-27: bring-up on D3D12 (only Windows backend that runs games upstream); Vulkan stays the target after boot.
