<div align="center">

<img src="docs/banner.jpg" alt="Project Blacklist" width="100%">

# Project Blacklist

**Tom Clancy's Splinter Cell: Blacklist (PS3) rebuilt as a native PC game.**

[![Status](https://img.shields.io/badge/status-in--game,_slow-orange)](#status)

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

**In-game, but not playable yet.** (Updated 2026-12-01.)

What works today:

- The game boots, plays the intro video, reaches the menus and accepts controller input.
- The first mission loads. Sam walks around a world that is drawn correctly, including the textures that are
  streamed in while you play.
- A 15-minute test run finishes with no crash or freeze.

What doesn't work yet:

- Speed. In gameplay it runs at about **16 frames per second** (it was about 10 on 2026-11-30). The
  target is a steady 30.
- Some graphics effects still need checking, and nothing past the first mission has been tested.

### What it looks like

The first mission, as drawn by this recomp. Both pictures are frames the game itself saved during a test run
(not screen captures), at the same spot in the level.

**Before the fixes (2026-11-30, morning):**

![First mission before the texture fixes](docs/screens/first_map_before.jpg)

**Now (2026-12-01):**

![First mission now](docs/screens/first_map_now.jpg)

What changed between the two:

- **The hillside on the right, the grass and the trees.** Before, they were almost completely black. The game
  streams textures in while you play, and part of that streaming is done by the PS3's graphics chip copying
  data from one place in memory to another. Our renderer didn't know that copy command, so it skipped every
  copy. Textures were left with only their sharpest version filled in, and the smaller versions used for
  anything not right in front of the camera stayed empty, which shows up as black. Now the copy command is
  handled, so the hillside, the grass, the palm leaves and the guardrail at the top are textured and lit.
- **Garbage textures.** The blue and white blotches at the top right and the striped shapes in the middle
  were memory that still held old data (parts of other textures) because the copy that should have replaced
  it never happened. Same fix.
- **Sam and the soldier ahead.** Sam's head, hair and vest details and the soldier further up the path now
  show their real textures.
- **Safety net.** If a texture's smaller versions are ever still empty, the renderer now uses the sharpest
  version instead of drawing black.

### Recent progress

- **Black walls fixed.** Large parts of the level were pitch black. The tracer below followed one black pixel
  back to its cause: textures that the game streams in had only their sharpest version filled in. The smaller
  versions the graphics card uses for things far away were empty. Two fixes: we now run a PS3 memory-copy
  command that was being skipped (that is what fills those smaller versions), and as a safety net the renderer
  ignores any smaller version that is still empty.
- **Faster frames (about 10 to 16 fps).** The gain came from these changes:
  1. The renderer looked up every texture with a long list search. It now remembers where it found the texture
     last time, which cut its drawing work by about 40%.
  2. The game often stops and waits for the graphics side to reach a marker. Our renderer used to notice only
     every few milliseconds. Now the game wakes the renderer the moment it starts waiting (about +10%), and the
     renderer checks for new work every 1 ms instead of every 4 ms (about +5%).
  3. Gameplay frames are no longer held back by the pacing that keeps videos smooth.
  4. Four of the helper-processor (SPU) programs had slipped through our converter and were being run the slow
     way, one instruction at a time. They are now converted like the rest. One game thread used to spend half
     its time waiting on them; now it almost never waits. On its own this did not change fps.
  5. One SPU job runs about 6,300 times a second. Each time, our job loader cleared, copied and freed about 1 MB
     of memory. It now reuses the same memory and skips the copy unless the job prints a debug message. This
     took gameplay from about 13.4 to about 15 fps.
  6. The converted SPU programs are now built for newer CPUs (AVX2), so their maths runs in fewer, wider
     steps. The results are checked to be bit-for-bit the same as before. About 15 to 16 fps.
- **Smooth intro video.** Frames are now shown at an even pace in videos and menus, which fixed the judder.
- **Function names for 87% of the hot code.** See "AI names" under the tools below.

## Plan

Done:

1. Decrypt and analyze `EBOOT.BIN` (SELF to ELF), map PPU functions and imports.
2. PPU recompiler: PowerPC 64 + VMX/AltiVec to C.
3. HLE for the PS3 system modules the game imports (cellSysutil, cellFs, cellGcm, ...).
4. SPU jobs: recompiled ahead of time, plus the ones the game loads while it runs.
5. RSX/GCM command stream to a native D3D12 renderer.

Next (speed, to reach a steady 30 fps):

1. Let the graphics card draw one frame while the PC side already prepares the next. Today each waits for the
   other, so they never work at the same time.
2. Find what one game thread waits on for 41% of its time (a counter in the game's graphics-memory ring buffer).
3. Make the busiest SPU job cheaper.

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

**New tools (added since the last update)**

Every command runs from the repo folder. "A run" means starting the game with `scripts/run_secondary.py`, which
opens the game window on your second monitor so it never covers your work.

- **AI names** ([`scripts/ai_name.py`](scripts/ai_name.py), [`docs/SYMBOLS.md`](docs/SYMBOLS.md) "AI names"):
  the symbolizer can't name small helper functions that have no text in them. For those, an AI reads a short
  description of one function (its machine code with notes, and who calls it) and suggests a name. A second AI
  checks that guess against the same description without being told the answer. A name is kept only if the
  checker agrees. We tested this on 50 functions whose real names we already knew but hid: none of the names it
  kept were wrong. Result: 3,834 of the 4,417 functions that show up most while the game runs now have a name
  (86.8%, up from 59.6%). AI names always show up as `ai:<name>`, so you can tell them apart from proven names.
  ```
  .venv/Scripts/python -I scripts/ai_name.py rank out/m5/<run>.log        # pick the busiest unnamed functions
  .venv/Scripts/python -I scripts/ai_name.py packets --top 300            # write one description per function
  .venv/Scripts/python -I scripts/ai_name.py apply out/symbols/ai/<run>_verdicts.json   # add the kept names
  .venv/Scripts/python -I scripts/symbolize.py --coverage out/m5/<run>.log             # how much is named now
  ```
- **Pixel tracer** ([`tools/fp_trace`](tools/fp_trace/README.md)): picks one pixel on screen and records every
  step of the shader that coloured it, straight from the graphics card. Then it replays the same steps with the
  shader checker's separate maths and tells you the first step where the two disagree, or where a value turned
  into "not a number" (which ends up as a black pixel). This is how the black walls were tracked down. You set
  `BLACKLIST_FP_TRACE=<shader id>:<frame>:<x>:<y>` before a run, then
  `python -I tools/fp_trace/fp_trace.py replay <file>.bin <file>.ucode --hlsl <file>.hlsl` on what it wrote.
- **Texture, light and shadow checkers** ([`tools/tex_check`](tools/tex_check/README.md),
  [`tools/light_check`](tools/light_check/README.md), [`tools/shadow_check`](tools/shadow_check/README.md)): the
  game can save its textures, lighting steps and depth images during a run. These tools read those files
  afterwards and point out what looks wrong: a texture that is empty or in the wrong layout, a light step that adds
  nothing to an area, a depth image that is read but never drawn into. Each README lists the exact run setting and
  command.
- **Video checker** ([`scripts/video_check.py`](scripts/video_check.py)): reads the log of a run that played a
  video and reports frames that were shown twice, skipped or torn, which is how the judder was measured.
- **Speed tools** (on in a run only when you set them):
  - `BLACKLIST_FRAMETIME=700,880`: between 700 and 880 seconds into the run, measure every frame and print the
    average fps and how long the slow frames took.
  - `BLACKLIST_PROF=<from>,<to>`: shows where the game's own threads spend their time and what they are waiting on.
  - `BLACKLIST_HOSTPROF=<from>,<to>`: the same for our PC-side code (renderer, SPU helpers). Turn the result into
    readable names with `python scripts/hostprof_sym.py out/hostprof.txt build/d3d12/ProjectBlacklist.map`
    (needs a build with `-DBL_PERF_PROFILE=ON`).
  - Line view: add `--lines <function name>` to the same command to see which source lines inside that function
    take the time. Needs a build with `-DBL_LINE_PROFILE=ON` too (works for the renderer file).
  - `BLACKLIST_LOCKLINE_STATS=<seconds>`: counts how often the helper processors fight over the same piece of
    memory, and where. It showed that all of the fighting is over one job-queue lock, and that the lock is not
    what slows the frame down.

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

Windows 10/11 x64 with a CPU that has AVX2 (Intel Haswell from 2013, AMD Ryzen, or newer; set
`-DBL_CPU_ARCH=NONE` for older CPUs). You need Python 3.10+, CMake 3.20+, Ninja, LLVM (clang-cl), the VS 2022 Build Tools C++ x64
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

This is an unofficial fan project. It isn't made, approved or supported by Ubisoft or Sony. *Splinter Cell*,
*Splinter Cell: Blacklist*, Sam Fisher and everything related belong to Ubisoft Entertainment. PlayStation and
PlayStation 3 are trademarks of Sony Interactive Entertainment.

- **No game files are included.** This repository only has original source code, build scripts and settings (like
  where functions are in the game's program). It contains no game program, recompiled game code, graphics, sound,
  video or text. The lifted code (`src/gen/`) is made on your own PC and is never published.
- **You need to own the game.** Building only works with the program and data from your own PS3 copy of
  *Splinter Cell: Blacklist*. Please don't ask for or share game files, disc images, EBOOTs or keys here. Those
  issues will be closed.
- **No piracy.** This project doesn't help anyone get the game, and it contains no keys or decryption tools.
- **Screenshots** in `docs/screens/` were taken with this project running the author's own copy of the game. They're
  only here to show progress.
- **Third-party code** keeps its own license: `external/ps3recomp` is an unmodified upstream submodule.
- **Rights holders:** if you have a concern, please open an issue or contact the maintainer, and it will be handled
  quickly.
