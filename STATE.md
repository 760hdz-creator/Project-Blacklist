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
- NEXT: Milestone 2, headless null-RSX boot: build/null/ProjectBlacklist.exe game/PS3_GAME/USRDIR/EBOOT.elf

## Known gaps (provisional: generated NID table vs imports, 261/380)
Not in gen table: cellFiber (7), cellSpursJq (9), cellSpurs trace/join2, sys_net (26), cellHttp (11),
cellSysutilAvconfExt (8), _cellGcmInitBody, _cellGcmFunc15. sysPrxForUser/cellFs are partly registered by the
scaffold instead, so confirm with boot logs.

## Decisions
- 2026-11-27: bring-up on D3D12 (only Windows backend that runs games upstream); Vulkan stays the target after boot.
