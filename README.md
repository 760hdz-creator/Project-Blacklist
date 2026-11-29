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

This is the first recompilation of Splinter Cell: Blacklist. Along the way we built some tools and fixes that, as far
as we know, no other public PS3 recomp has yet. Other PS3 projects are free to reuse them.

**Tools for finding bugs**

- **Shader checker** ([`tools/fp_check`](tools/fp_check/README.md)): shaders are the small programs that decide what
  colour each pixel is. This tool runs the game's shaders on your graphics card and also works out the right answer
  a second, separate way. If the two don't match, it tells you the exact line that is wrong.
- **Frame inspector and frame diff** ([`scripts/frame_inspect.py`](scripts/frame_inspect.py),
  [`scripts/frame_diff.py`](scripts/frame_diff.py)): a single frame of the game is drawn in many steps. The inspector
  replays those steps from a log and points out the usual mistakes, like an image read in the wrong format or read
  before anything was drawn into it. The diff puts the same frame from two runs side by side, for example with a fix
  turned on and off, so you can see what changed.
- **Wait graph** ([`scripts/waitgraph.py`](scripts/waitgraph.py)): when the game freezes, it's usually because one
  part is waiting for another that never answers. This tool reads the log of a freeze and shows who is waiting on
  whom, and which waits will never end.
- **Stub audit** ([`scripts/stub_audit.py`](scripts/stub_audit.py)): the game asks the PS3 system for a lot of
  things. Some of our replacements for those are placeholders that just say "done" without doing anything. This tool
  lists every one of them, so we know what still needs real work.
- **Symbolizer** ([`docs/SYMBOLS.md`](docs/SYMBOLS.md)): the game has about 108,000 functions, and without help they
  only show up as numbers. This tool recovers real names for about 59% of them from data the game's engine (Unreal
  Engine 3) leaves behind, so logs and crash reports are readable.

**How the recomp works**

- The PS3 has extra helper processors (SPUs) that the game hands small jobs to. The code that manages those jobs is
  converted straight from Sony's own system files instead of being rewritten by hand, so it behaves the same.
- Some of those helper jobs are only loaded while the game is running. We catch them as they load and convert them
  too.
- The game's loading code uses a PS3 feature for juggling many tasks on one thread. We map it to the same feature in
  Windows, and that is what got the game's loading working.
- Shaders are prepared ahead of time instead of while you play, and they come out exactly the same as the ones the
  game would build on the fly ([`docs/AOT_SHADERS_PRECOMPILE.md`](docs/AOT_SHADERS_PRECOMPILE.md)).

**Bugs we found and fixed**

The shared PS3 recomp toolkit we build on is never edited directly. Every fix lives in this repo, with a note on what
broke, how we found it and how we fixed it, so other projects can copy the fix:

- When two parts of the game added a job to the same queue at the same moment, one job could quietly get lost. Part
  of the game then waited for it forever, and the game froze early on.
- When the queue was full and the game tried again, it looked in the wrong place in memory.
- Some effects need to read the depth image (how far away each pixel is). They were getting an empty copy instead of
  the real thing ([`docs/ZETA_AS_COLOR.md`](docs/ZETA_AS_COLOR.md)).
- An image saved in one format and read back in another made the whole scene come out too dark.
- The shader checker found several places where our shader conversion did the maths slightly differently from a
  real PS3: a missing limit on some results, two kinds of numbers that should share the same storage but didn't, and
  values that got wiped to zero.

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
