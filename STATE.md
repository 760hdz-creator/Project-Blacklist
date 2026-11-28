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
- test_window.cpp: BLACKLIST_WINDOW=hide (null default)|secondary|normal.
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
- NEXT: build -Rsx d3d12 (out/build_d3d12_1.log), boot it with CELLMARK_DUMP, check the SetFlipHandler re-arming.

## Known gaps (provisional: generated NID table vs imports, 261/380)
Not in gen table: cellFiber (7), cellSpursJq (9), cellSpurs trace/join2, sys_net (26), cellHttp (11),
cellSysutilAvconfExt (8), _cellGcmInitBody, _cellGcmFunc15. sysPrxForUser/cellFs are partly registered by the
scaffold instead, so confirm with boot logs.

## Decisions
- 2026-11-27: bring-up on D3D12 (only Windows backend that runs games upstream); Vulkan stays the target after boot.
