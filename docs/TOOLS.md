# Tools

Every analysis and build helper in this repo, grouped by the question it answers. Run the Python
tools from the repo root with the project venv in isolated mode:

```
.venv/Scripts/python -I scripts/<tool>.py ...
```

They use the standard library only unless noted, never launch the game, and read only artifacts a run
already wrote. Game-derived input and output (logs, frame dumps, `out/symbols/symbols.json`, lifted code)
stays under ignored folders (`out/`, `scratch/`, `src/gen/`).

Tests: `.venv/Scripts/python -I scripts/run_tests.py` runs every `scripts/test_*.py` on synthetic data.

## Build and lift

| Tool | What it does |
|---|---|
| `scripts/build.ps1 -Rsx d3d12\|null\|vulkan` | vcvars64 + clang-cl + Ninja build into `build/<rsx>/` (about 40 min full). |
| `scripts/lift.py` | Lift the PPU EBOOT into `src/gen/ppu` (ps3recomp). |
| `scripts/lift_prx.py` | Lift firmware PRX modules used as LLE (libspurs_jq). |
| `scripts/lift_spu.py`, `scripts/spu_lifter_wrap.py` | Lift the SPU ELF programs embedded in the EBOOT. |
| `scripts/lift_spujob.py` | Lift raw JOBCRT SPU job images by EBOOT address. |
| `scripts/install_hdd.py` | Copy the game's HDD install set into `userdata/dev_hdd0`. |
| `scripts/shader_extract.py` | Split the decrypted shader archives into a microcode corpus (AOT shaders step 1). |
| `tools/bl_shader_precompile` | Offline shader precompile (docs/AOT_SHADERS_PRECOMPILE.md). |

## Running the game

| Tool | What it does |
|---|---|
| `scripts/run_secondary.py [--timeout S] [--log F] -- <exe> <args>` | Launch a windowed run on the second monitor. Only terminal B launches the game. |
| `scripts/pad_driver.py encode "8:START,28:CROSS,30:DOWN+CROSS"` | Build (or `--decode`) a PAD_SCRIPT string from button names. |
| `scripts/pad_driver.py run --log LOG --pad-file PAD --plan PLAN` | Drive menus closed-loop next to a running game (game started with PAD_FILE=PAD): plan steps `wait /RE/`, `press CROSS [hold N]`, `expect /RE/ within S`, `goto L if /RE/ seen within S`. Waits for each press to be admitted. Never starts or stops the game. |

## Run logs (stderr of ProjectBlacklist.exe, often 1-2 GB)

| Tool | Question it answers |
|---|---|
| `scripts/run_report.py LOG [--frames DIR]` | One page: how far did this run get, at what frame rate, what went wrong. |
| `scripts/run_diff.py A.log B.log [--json OUT]` | Did B regress against A, and where do they first diverge? Exit 0 pass, 1 regression, 2 bad input; use it as a gate after a change. Keeps CELL error codes (0x80xxxxxx) as distinct classes. |
| `scripts/log_slice.py census LOG` | Which tags fill the log (bytes and lines per `[tag]`, top line classes)? Shows what spam to silence. |
| `scripts/log_slice.py window LOG --from S --to S [--tid N] [--tag T] [--grep RE] [--collapse]` | What happened between two watchdog marks, for one thread or tag, with repeated lines folded. |
| `scripts/log_slice.py around LOG --grep RE [--nth K\|-1] [-B N] [-A N]` | Context around the K-th (or last) match, and its watchdog window. |
| `scripts/fs_trace.py files\|fails\|timeline\|stalls LOG` | Filesystem view of a run (PS3_FSLOG, PS3_FSLOG_READS=<fd> `[fsread]` lines): per-file opens/reads/bytes and unique bytes (re-read factor), missing files the game asked for, per-path read timeline with SEQ/JUMP, streams that went quiet while open. |
| `scripts/waitgraph.py LOG` | At the last watchdog snapshot: which thread waits on what, and who could wake it. |
| `scripts/symbolize.py build` / `symbolize.py LOG` | Recover function names (out/symbols/symbols.json) and rewrite addresses in logs. |
| `scripts/stub_audit.py` | Which imported HLE functions are stubs that fake success. |

## Frames and rendering

| Tool | Question it answers |
|---|---|
| `scripts/ppm_sheet.py sheet DIR -o OUT.png [--every K] [--cols C]` | What did the run show? Contact sheet of a frame-dump folder with frame numbers. |
| `scripts/ppm_sheet.py motion DIR` | Is the screen frozen (hung game thread, renderer still presenting)? Frozen and black runs, scene cuts; exit 0 LIVE, 1 FROZEN. |
| `scripts/ppm_sheet.py stats DIR` / `png IN.ppm` | Black-frame census; single PPM to PNG. No PIL needed. |
| `scripts/frame_inspect.py` | Per-draw inspection of one live-draw frame (RSX_DRAW_CSV, draw/surface dumps, HLSL). |
| `scripts/frame_diff.py` | Same frame of two RSX_DRAW_CSV captures, draws aligned by identity. |
| `scripts/pso_manifest.py` | PSO cache-miss manifests: dump, merge, per-program variants. |
| `tools/fp_check` | Differential checker for RSX fragment-program translation against a reference interpreter (see its README). |

## Static analysis of the EBOOT

| Tool | Question it answers |
|---|---|
| `scripts/dis_ppu.py ADDR` / `-x ADDR` / `-s TEXT` | Annotated disassembly, callers and data refs of an address, string references. Needs capstone and out/symbols. |
| `scripts/phase1_audit.py` | Phase 1 audit report of the EBOOT. |
| `external/ps3recomp/tools/` | Upstream tools: `nid_database.py` (NID names), `callgraph.py`, `show_func.py`, `ftrace_report.py` and more. Use them before writing a new one. |

## Adding a tool

- Standard library only where possible; stream large inputs, never read a whole log into memory.
- Make sibling imports work under `python -I` (`sys.path.insert(0, dirname(abspath(__file__)))`).
- Add `scripts/test_<tool>.py` on synthetic data and list the tool here.
- Check it on real artifacts under `out/` before committing; never commit game-derived data.
