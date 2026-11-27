# Project Blacklist - STATE

Splinter Cell: Blacklist (PS3, BLUS31025 v01.00, FW 4.46) static recomp with ps3recomp. Repo started 2026-11-27.

## Layout
- `game` -> junction to the dump folder holding PS3_GAME (ignored).
- `tools/ps3recomp` = upstream v0.20.0 clone, untouched (ignored). `tools/rpcs3` = portable RPCS3 for SELF decryption (ignored).
- `.venv` = Python 3.15 venv with tools/ps3recomp/tools/requirements.txt.
- `scripts/phase1_audit.py` runs ppu_loader + gen_imports + extract_spu_images, writes out/phase1/phase1_audit.md.

## Toolchain (verified 2026-11-27)
clang-cl 23.1.4 (C:\Program Files\LLVM\bin), VS 2022 Build Tools VC x64, Windows SDK 10.0.26100, CMake 4.4.4,
Ninja 1.13.2, Vulkan SDK 1.4.363.0. No FFmpeg yet (only cellVdec needs it; ATRAC is built in).

## Phase 1 status
- EBOOT.BIN and UplayBrowser.ppu.self are retail SELF (SCE, key rev 0x1c). Shaders are NPD .sdat. No game .sprx.
- BLOCKED: decrypt EBOOT.BIN with `tools\rpcs3\rpcs3.exe --decrypt <EBOOT.BIN>` (user runs it), then run the audit.

## Decisions
- 2026-11-27: bring-up on D3D12 (only Windows backend that runs games upstream); Vulkan stays the target after boot.
