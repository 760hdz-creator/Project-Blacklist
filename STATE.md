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
- Stall after init: HOTREAD spin on guest 0x66F0 in func_00BDE7E0. Suspects: unregistered cellSpursJq NIDs
  (0x983BE7FC, JobQueuePort2Sync 0xFACB3CED, attr setters) faked CELL_OK; cellFiber 0x34A81091; cellSync 0xE1BC7ADD;
  job chains rejected as malformed (commands 0x0000000800000012); 12x bctr to NULL on tid 6 (HAL_Thread).
- NEXT: JobQueue/fiber HLE + SPU job registration (pulled forward from Milestone 4), then Milestone 3.

## Known gaps (provisional: generated NID table vs imports, 261/380)
Not in gen table: cellFiber (7), cellSpursJq (9), cellSpurs trace/join2, sys_net (26), cellHttp (11),
cellSysutilAvconfExt (8), _cellGcmInitBody, _cellGcmFunc15. sysPrxForUser/cellFs are partly registered by the
scaffold instead, so confirm with boot logs.

## Decisions
- 2026-11-27: bring-up on D3D12 (only Windows backend that runs games upstream); Vulkan stays the target after boot.
