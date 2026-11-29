# fp_check: RSX fragment-program correctness checker

Differential test of the backend's fragment-program translation
(`external/ps3recomp/libs/video/rsx_fp_decompiler.c` -> HLSL -> D3D12) against an
independent reference interpreter whose semantics come from RPCS3, not from the
decompiler.

- `fpref.py`: decoder, reference interpreter, synthetic test generator, job writer,
  comparer, localiser (bisect / triage). Pure Python.
- `fp_harness.cpp`: decompiles each program exactly as the live renderer does
  (`rsx_fp_decompile_buffered_ex`, constants from `rsx_fp_collect_constants`), draws one
  point per test case on D3D12 WARP (or `--hw`), reads back colour + depth.
- `RSX_FP_SPEC.md`: the semantics the reference implements, with sources.

Nothing game-derived is committed: corpus jobs and results live under `out/` (ignored).

## Build

```
cmake -S tools/fp_check -B build/fp_check -G Ninja -DCMAKE_C_COMPILER=clang-cl -DCMAKE_CXX_COMPILER=clang-cl -DCMAKE_BUILD_TYPE=Release
cmake --build build/fp_check
```
(from a vcvars64 environment; the root CMakeLists.txt is untouched)

## Use

```
py=.venv/Scripts/python
# stage 1: synthetic opcode and flow-control programs (acceptance suite)
$py tools/fp_check/fpref.py synth --out out/fp_check/synth
build/fp_check/fp_harness.exe out/fp_check/synth
$py tools/fp_check/fpref.py check out/fp_check/synth
# prove the checker sees differences: break every shader on purpose
build/fp_check/fp_harness.exe out/fp_check/synth --mutate   # passes must collapse
# stage 2: the game's fragment programs (out/shaders/fp/*.ucode + .cgb control byte)
$py tools/fp_check/fpref.py corpus --out out/fp_check/corpus
build/fp_check/fp_harness.exe out/fp_check/corpus
$py tools/fp_check/fpref.py check out/fp_check/corpus [--no-alias]
# localise every failure to its first diverging instruction, grouped
$py tools/fp_check/fpref.py triage-build out/fp_check/corpus --out out/fp_check/triage
build/fp_check/fp_harness.exe out/fp_check/triage
$py tools/fp_check/fpref.py triage-report out/fp_check/triage [--no-alias]
# one program: every prefix, first FAIL = culprit
$py tools/fp_check/fpref.py bisect out/shaders/fp/NNNN_HASH.ucode --out out/fp_check/bis
```

`--no-alias` judges with separate r/h register files (the backend's model);
the default models NV40 register aliasing (h(2n)/h(2n+1) are the fp16 halves of r(n)).

## Scope (v1)

Inputs: COL0/COL1/FOG/TEX0-7 random per case, TEX8/9 zero, WPOS = pixel centre.
Textures: 16 units of 4x4 RGBA32F, one mip, point sampling, clamp. Not modelled
(counted as unsupported): CAL, some indexed loop inputs (see the spec), DDX/DDY, LIT/LIF,
POW, PKG/UPG, TEXBEM/TXPBEM. Cube/3D/shadow/gamma/unnormalised textures are treated as 2D.
Tolerance: 1e-5, or 2e-3 when a program touches fp16 registers or transcendentals.
Results whose only differences are NaN/Inf are reported separately (the backend zeroes
NaN colour output). WPOS differences are a convention question, not necessarily a bug.
