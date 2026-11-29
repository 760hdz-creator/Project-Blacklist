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

## What's new in this recomp

This is the first recompilation of Splinter Cell: Blacklist. Along the way it picked up tools and fixes that, as far
as we know, no other public PS3 recomp has yet. They are built to be reused by other PS3 projects.

**Tools for checking and debugging**

- **Shader correctness checker** ([`tools/fp_check`](tools/fp_check/README.md)): runs the game's translated
  fragment shaders on the GPU and compares every result with an independent reference interpreter built from
  RPCS3's documented behaviour. It points at the exact instruction that goes wrong, and it proves itself by catching
  shaders that were broken on purpose.
- **Frame inspector and frame diff** ([`scripts/frame_inspect.py`](scripts/frame_inspect.py),
  [`scripts/frame_diff.py`](scripts/frame_diff.py)): rebuild a frame's render passes from the draw log, offline, and
  flag textures read in the wrong format, depth buffers read as colour, and reads before any write. The diff compares
  one frame across two runs (a fix on and off).
- **Wait graph** ([`scripts/waitgraph.py`](scripts/waitgraph.py)): turns the log of a hang into a list of who waits
  on what, and points out waits nothing will ever wake.
- **Stub audit** ([`scripts/stub_audit.py`](scripts/stub_audit.py)): checks every system function the game imports
  and lists the ones that only pretend to work.
- **Symbolizer** ([`docs/SYMBOLS.md`](docs/SYMBOLS.md)): names about 59% of the game's 108,000 functions from
  Unreal Engine 3 class data, so logs and stacks read as code instead of addresses.

**Recomp techniques**

- The SPURS job queue library (libspurs_jq) is lifted from the real firmware instead of rewritten by hand.
- SPU jobs that the game streams in at run time are captured and lifted to C as well.
- PS3 fibers (cellFiber) run on Windows fibers, which is what got the game's loader running.
- Shaders are compiled ahead of time, byte for byte the same as the ones the renderer builds at run time
  ([`docs/AOT_SHADERS_PRECOMPILE.md`](docs/AOT_SHADERS_PRECOMPILE.md)).

**Problems found and documented**

The upstream toolkit is never edited. Each problem is fixed in this repo, with a note on what broke, how it was found
and how it was fixed, so other projects can apply the same fix:

- A non-blocking job-queue push could silently drop a job when another thread touched the queue at the same moment.
  That left a thread waiting forever and froze the game early on.
- The blocking queue path retried with an address that pointed at the wrong memory.
- Depth buffers that the game samples as colour never reached the GPU's real depth data
  ([`docs/ZETA_AS_COLOR.md`](docs/ZETA_AS_COLOR.md)).
- A render target read back in a different format produced the dark G-buffer.
- Shader translation gaps found by the checker: an ignored [-2, 2] result clamp, fp16 and fp32 registers not
  sharing storage as they do on the PS3, and packed values wiped to zero.

A full write-up per topic is planned once the game is playable.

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
