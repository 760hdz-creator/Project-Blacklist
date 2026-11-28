<div align="center">

<img src="docs/banner.jpg" alt="Project Blacklist" width="100%">

# Project Blacklist

**Tom Clancy's Splinter Cell: Blacklist (PS3) rebuilt as a native PC game.**

[![Status](https://img.shields.io/badge/status-early_research-lightgrey)](#status)

This project is free, and it stays free. I work on it in my free time. If you'd like to support that, you can leave a tip on Ko-fi. Donations are completely optional and don't unlock anything.

[![Support me on Ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/8gram_labs)

A static recompilation by 8gram Labs: the original PS3 PPU (Cell, PowerPC 64) game code is translated to C and
compiled natively for 64-bit Windows, with its own renderer in place of the RSX.

</div>

> [!IMPORTANT]
> - Only download from the official [Forge](https://git.8gramlabs.com/8gramlabs/Project-Blacklist/releases),
>   [GitLab](https://gitlab.com/octagram-labs-group/Project-Blacklist/-/releases) or [GitHub](https://github.com/760hdz-creator/Project-Blacklist/releases) release pages,
>   or from recomp launcher sites like [RecompLauncher](https://recomplauncher.com) or [Quiver](https://github.com/tgeorgiadis/quiver). All of the source
>   code is right here, so you're always welcome to check what it does or build it yourself.

> No game code or data ships with this project. You need your own copy of
> Splinter Cell: Blacklist for the PS3.

## Status

Early research. Nothing is playable yet.

## Plan

1. Decrypt and analyze `EBOOT.BIN` (SELF to ELF), map PPU functions and imports.
2. PPU recompiler: PowerPC 64 + VMX/AltiVec to C.
3. HLE for the PS3 system modules the game imports (cellSysutil, cellFs, cellGcm, ...).
4. SPU jobs: recompile or HLE.
5. RSX/GCM command stream to a native renderer.

## Building

Windows 10/11 x64. You need Python 3.10+, CMake 3.20+, Ninja, LLVM (clang-cl), the VS 2022 Build Tools C++ x64
toolset (headers and libraries only, no IDE) and the Vulkan SDK. You also need your own decrypted `EBOOT.elf` of
BLUS31025.

```powershell
git clone --recurse-submodules <repo>
python -m venv .venv; .venv\Scripts\pip install -r external\ps3recomp\tools\requirements.txt
.venv\Scripts\python scripts\lift.py <dump>\PS3_GAME\USRDIR\EBOOT.elf   # writes src/gen/ppu
powershell -File scripts\build.ps1 -Rsx d3d12                          # or null / vulkan
```

| Path | What |
|---|---|
| `external/ps3recomp` | upstream toolkit, pinned submodule, never edited |
| `src/gen/` | lifted code from `scripts/lift.py`, generated, not in git |
| `src/compat/` | game-specific code: runner, path mapping, HLE overrides, NID shims, hooks |
| `scripts/` | lift, build and audit scripts |
| `docs/` | audit results and design notes |

## Legal

Splinter Cell and Splinter Cell: Blacklist are trademarks of Ubisoft. This project is not affiliated with or endorsed
by Ubisoft or Sony. It contains no copyrighted game code or data.
