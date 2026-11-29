# AOT shaders, step 2: bl_shader_precompile

Step 2 of `docs/AOT_SHADERS.md`. It turns the corpus from `scripts/shader_extract.py`
into D3D12 shader disk-cache files that the unmodified runtime loads.

## Build and run

```
cmake -S tools/bl_shader_precompile -B build/tools -G Ninja -DCMAKE_BUILD_TYPE=Release ^
      -DCMAKE_C_COMPILER=clang-cl -DCMAKE_CXX_COMPILER=clang-cl -DCMAKE_LINKER=lld-link
cmake --build build/tools
build\tools\bl_shader_precompile.exe [--corpus out/shaders] [--out out/shader_precompile]
                                     [--ref scratch/rsx_shader_cache_v2] [--threads N] [--no-compile]
                                     [--elf game/PS3_GAME/USRDIR/EBOOT.elf]
```

Run cmake from a vcvars64 environment. The tool has its own CMakeLists, so the root
CMakeLists.txt is untouched. It links upstream's `rsx_vp_decompiler.c` and
`rsx_fp_decompiler.c` straight from `external/ps3recomp`, without copying or editing
them. A full run takes about 200 s: decompiling and sweeping (with the FP branch
fold) takes about 175 s on one thread, and D3DCompile of 2,896 shaders takes about
25 s on 24 threads.

Output, all under `out/` (ignored, game-derived):
- `out/shader_precompile/cache/*.bin`: cache files for the guessed base variant of
  every program, plus every swept variant whose name is in `--ref`. To use them,
  copy them into `scratch\rsx_shader_cache_v2\` or point `RSX_SHADER_CACHE_DIR` at
  the folder.
- `out/shader_precompile/hlsl/{vp,fp}/<id>.hlsl`: the base variant's text.
- `out/shader_precompile/report.txt`, `report.json`: counts, failure categories,
  matched variants and the details for each program.

The tool refuses to write into `--ref`, the cache directory of a live run.

## What the runtime does (and the tool copies)

D3D12 has no draw-engine backend, so every guest draw goes through `get_pso()` /
`build_pso()` in `rsx_live_draw.c`. That is the only path with a disk cache. It runs
under the defaults: `RSX_VERTEX_MODE=C` (compact) and `RSX_FP_CONSTANT_MODE=buffered`.
- VS: `rsx_vp_set_branch_base(start slot)`, `rsx_vp_set_branch_bits(reg 0x1FF8 if
  the program uses BRB/CLB)`, then `rsx_vp_decompile_compact_ex(vtex_mask,
  input_mask)`. `input_mask` comes from `rsx_vp_analyze_inputs` on the microcode
  alone (`ld_current_vertex_layout`), so it needs no register state.
- PS: `rsx_fp_decompile_buffered_ex(ctrl = SHADER_CONTROL, cube_mask)`, then
  `rsx_fp_apply_alpha_test_buffered(alpha_func)` if alpha test is on, then
  `rsx_fp_apply_unnorm_scale`.
- `D3DCompile(src, len, "xvs"/"xps", NULL, NULL, "main", "vs_5_0"/"ps_5_0", 0, 0)`.
- File `<V|P>_<fnv1a64(HLSL)>_<len>.bin`: a 32-byte header (`YZSC`, version 2, stage,
  source length, blob length, 0, hash), then the HLSL, then the DXBC. The runtime
  loads a file only when the embedded HLSL equals its own text byte for byte.

Word order: the CGB records store VP microcode as big-endian words, and the VP
decompiler reads little-endian words (the runtime's transform-program registers), so
the tool swaps every VP word. FP microcode is passed as stored: it is the guest-memory
layout, which `rsx_fp_read_word` swaps itself.

## Register state the microcode does not carry (sweeps and guesses)

A name match means byte-identical HLSL, so the tool does not guess state up front.
It decompiles each program under a sweep and looks every variant up in `--ref`.

| State | Sweep | Base variant (GUESS) | Evidence: variant hits in report.txt (59 VS, 59 PS; one PS file matched by two programs) |
|---|---|---|---|
| SHADER_CONTROL 0x40 (32-bit exports) | 0, 0x40 | clear | clear in all 59 PS hits; two unmatched constant fills (P_01605, P_17ABA) return r0, so the game does use 0x40 |
| SHADER_CONTROL 0x0E (depth export) | 0, 0x0E | CGB `+0x1B & 0x0E` | 59/59 FP hits agree with the CGB byte |
| cube_mask | {0, 0x200} x each sampled unit | 0 | 41 of 59 PS hits need 0x200: unit 9 stays bound as a cube map under programs that never sample it |
| alpha test | off, func 0x200..0x206 | off | no hit had an alpha test (one near miss: GEQUAL) |
| unnorm sizes | not swept (sizes are baked into the text) | none | none needed |
| vtex_mask | 0, 0x1, TXL units | 0 | 2 VS hits need unit 0 bound, at least one under a VP with no TXL |
| VP branch bits | every combination of the bits that change the text (k <= 12) | 0 | 417/677 VPs use BRB/CLB; 32 of 59 VS hits need specific bit sets (e.g. 0x1FEB) |
| VP load slot | not swept, slot 0 | 0 | 10 VPs have absolute branches; no hit needed a nonzero slot |
| FP static branches (IFE) | fold each IFE true/false/keep: every combination for k <= 5 IFEs, else each alone plus all-true and all-false | no fold | 18 PS hits need a fold (e.g. `fold FTTF`); see below |

The table counts are from the first milestone run. The fold row is from the second
run, which had 77 PS variant hits on 76 files (59 without a fold, 18 with one).

### FP static-branch fold

466 of 2,139 FPs contain IFE (if/else) instructions, 1,582 in all. The running game
does not run all of them: it folds branches whose condition it knows at load time
(probably bool uniforms), so the microcode the RSX gets lacks the IFE and the arm
not taken. The tool copies that by rewriting the microcode before decompiling:
- An instruction is 16 bytes, plus a 16-byte inline constant slot when any source
  is a constant (bits 0..1 of word 1, 2 or 3 == 2). END is bit 0 of word 0.
- IFE is a flow instruction (word 2 bit 31) with opcode `(w0 >> 24) & 0x3F == 0x02`.
  Its else address is `w2 & 0x7FFFFFFF` and its end address is `w3 & 0x7FFFFFFF`,
  both in 4-byte units from the start of the program.
- Fold "true" deletes the IFE and the else arm; fold "false" deletes the IFE and the
  if arm. The tool then relocates the addresses of the IFE, LOOP and REP
  instructions that remain. END is never deleted.
- Words are re-encoded with the inverse of `rsx_fp_read_word`, so the upstream
  decompiler reads the folded program as it reads guest memory.

The fold variants are labelled `fold <code>` with one letter per IFE in program
order: `k` keep, `T` true, `F` false. All 18 fold hits use ctrl 0x00 and cube 0x200,
and one of them also has an alpha test (GEQUAL, func 0x206).

Coverage gap (GUESS): the full enumeration stops at k = 5 to keep the run near
200 s. IFE counts per FP are 1 (165), 2 (174), 3 (8), 4 (24), 8 (37), 9 (2),
10 (24), 11 (19), 12 (6), 14 (3) and 18 (4). The 95 FPs with more than 5 IFEs get
only single folds plus all-true and all-false. No ref hit needed more, but the
sample is only 140 files.

CGB FP header (record +0x00..+0x1F), as far as the evidence goes:
- `+0x08` u16: microcode size.
- `+0x0A`: type.
- `+0x1B`: depth-replace bits 0x0E (confirmed above).
- `+0x1C`: register count (the SHADER_CONTROL bits 24..31, which the decompiler does
  not read).
- `+0x0E` bit 0x40 is NOT the export-width bit. It was the first guess, and it would
  have made 17 of the first 24 hits wrong.
- `+0x10`/`+0x12` look like texture/texcoord masks. They are unconfirmed and unused.

VP header `+0x0C` u16 looks like the input mask, and `+0x10` the output mask. The tool
uses neither: it gets both from the microcode.

## First milestone result (2026-11-28)

- Translation and compile: all 677 unique VPs and all 2,139 unique FPs decompile, and
  the base variant of each compiles with D3DCompile. There are 0 failures.
- 117 of the 138 cache files written by real runs are reproduced exactly: VS 59/61,
  PS 58/77. Every one of the 117 is byte-identical to the runtime's file, including
  the DXBC blob, so the offline output equals the runtime output.
- The 21 unmatched files fall into three groups:
  1. 13 PS: the same program as an archive FP, but the running game's microcode
     differs. Empty `if (ccN > 0.0) { }` blocks are gone, and there are fewer inline
     constants (for example 31 against 25). The game seems to patch its FP microcode
     after load, probably folding static (bool) branches. The archive bytes therefore
     are not the bytes the RSX runs. One of these also has an alpha test (GEQUAL).
  2. 6 PS: no close archive program. Two are short constant-colour fills with 32-bit
     export (r0). The other four are nearest to archive programs that differ a lot:
     0225 reads WPOS (`_rsx_inv_w`) but the refs do not, and 1869 shares less than
     half its lines with the refs. They are probably built or patched at run time, or
     come from somewhere other than the two `.sdat` archives.
  3. 2 VS: no exact archive program; the nearest differs in its instructions
     (`vp_c[467]`). Same probable causes as group 2.
- Group 1 was the open question for full coverage. The second run below solves it.

## Second result: static-branch fold (2026-11-28)

By then `scratch/rsx_shader_cache_v2` held 140 files. With the fold:
- 136 of 140 are reproduced: VS 60/62, PS 76/78. All 136 are byte-identical whole
  files (header, HLSL and DXBC), checked by file hash against the runtime's files.
- Group 1 (13 PS) is fully explained by the fold, and so are 4 of the 6 PS in group 2:
  their "different" archive programs were the same programs with branches folded.
  The game's branch choices differ per program (e.g. `T`, `FF`, `FTTF`, `FFFk`).
- The 4 still unmatched files:
  - `P_01605E492B986C1D`, `P_17ABA29CBEB683F9`: one-instruction constant fills
    (`r0 = fp_constants[0]`, 32-bit export, SHADER_CONTROL 0x40). No archive FP is
    this program.
  - `V_8BB0C7FC5819D8B2`, `V_CA8EBEF1AE629F8E`: no archive VP.
  - All four are in the ELF; see the third result.
- Run time grew from 90 s to 200 s, for 2,896 cache files.

## Third result: ELF shaders, 140/140 (2026-11-28)

The 4 files above come from shaders built into `EBOOT.elf`, not the `.sdat`
archives. The tool now scans the ELF (`--elf`, default
`game/PS3_GAME/USRDIR/EBOOT.elf`; `--elf ""` skips it) for two record kinds:
- Bare CGB records (`CGB\0`, the same 0x20-byte header as the archives): one FP at
  file offset 0x1AB17EC (MOV r0 = constant 1.0 swizzled `.xxxx`): `P_17ABA29CBEB683F9`.
- Cg binaries (`CgBinaryProgram`: profile 7003 `sce_vp_rsx` or 7004 `sce_fp_rsx`,
  revision 6, ucode size at +0x18, ucode offset at +0x1C from the header): three
  programs near 0x1AB1D08. The FP at 0x1AB1FB0 is a clear shader (uniform
  `vClearColor`, `.xyzw`): `P_01605E492B986C1D`. The 2-instruction VP at 0x1AB1D08
  gives both missing VS: `V_8BB0C7FC5819D8B2` (vtex 0) and `V_CA8EBEF1AE629F8E`
  (vtex 0x1). The third (FP at 0x1AB1E7C) has no ref hit yet.

Microcode that equals a corpus program is skipped. The ELF programs get ids
`elf_<file offset>` and a zero CGB header, so their base guess is ctrl 0x00. Both
ELF FP hits need ctrl 0x40 (32-bit export), which the sweep covers.

Result: 140 of 140 ref files are reproduced (VS 62/62, PS 78/78), and all 140 are
byte-identical whole files, checked by file hash. 678 VPs and 2,142 FPs decompile and
compile with 0 failures. Every shader the game has run so far can now be built offline.

## Ship policies without a manifest (2026-11-28)

`report.txt` ends with a "ship policies" table. Each policy is a rule on the program
and the variant label only. It never looks at `--ref`, so its ref hit count shows
how much of real play it would cover. The size column is the file count times the
mean ref file size of the stage (VS 54.3 KB, PS 7.3 KB, DXBC included), so it is a
rough estimate.

| Policy | VS files | PS files | ~MB | Ref hits |
|---|---|---|---|---|
| S0 base variants only | 678 | 2,129 | 51 | 44/140 (VS 26, PS 18) |
| S1 FP cube {0,0x200} at ctrl guess, alpha off; VP vtex {0,0x1} | 1,356 | 4,258 | 102 | 87/140 (VS 29, PS 58) |
| S2 S1 + every VP branch-bit variant | 10,319 | 4,258 | 577 | 120/140 (VS 62, PS 58) |
| S3 S2 + FP fold variants (cube {0,0x200}, alpha off) | 10,319 | 28,604 | 750 | 137/140 (VS 62, PS 75) |
| S4 S3 + FP ctrl guess\|0x40, no fold | 10,319 | 32,862 | 781 | 139/140 (VS 62, PS 77) |
| S5 every swept variant | 10,319 | 983,956 | 7,551 | 140/140 |

What the table says:
- VP branch bits cost the most: 8,963 extra VS files, about 475 MB, because VS files
  are large. All 33 VS hits that S1 misses need them.
- The FP fold (bool rule, every assignment for up to 8 bools) adds 24,346 small files for 17 hits. The 0x40 export width adds 4,258
  for 2 more (the clear shaders).
- The one file S4 misses is the fold hit with an alpha test (GEQUAL). Alpha
  functions times cube masks are what makes S5 explode.
- S4 is the best rule-only default.
- Branch-bit meaning (docs/AOT_SHADER_STATE.md, from session D): 0x1FF8 is the game's
  D3D9-style SetVertexShaderConstantB. Only b0..b12 are ever set: b2 is skinning,
  b5..b12 are one bit per light slot, and the slots need not be contiguous (0x1E6B
  skips b7 and b8). So every combination of a program's relevant bits stays the
  honest offline set. The sweep already finds those bits, and none is above b12.
  Cutting the VS set needs per-mesh facts (skinned or not, light slots used), so it
  needs a PSO manifest (step 3 of `AOT_SHADERS.md`).
- FP fold rule (docs/AOT_SHADER_STATE.md 1b, from session D): every static IFE is
  controlled by one Cg bool parameter. Its condition is set from an inline constant
  that the CGB parameter table lists as a bool. The tool folds only those IFEs, to T
  or F (2^k), and keeps the 8 dynamic ones. The game picks bool values at draw time.
- ShaderDefinitions.sdat (AOT_SHADER_STATE.md section 3) is a technique table that
  references every program. It holds no bool or branch-bit values, so it does not
  narrow the set.
- Cross-link (medium confidence): lit FPs have 8 light bools (bOmni0..3, bSpot0..2,
  bDir0) from the same light list as VP bits b5..b12. One light-mask enumeration
  can therefore drive both stages, once a manifest gives the real light masks.

## Building a ship set: `--ship`, `--manifest`

- `--ship N` writes exactly the cache files of policy SN from the table above. Run
  it with few threads (e.g. `--threads 4`). The first S4 attempt used every core and
  about 12 GB and squeezed the game runs of the other sessions. Since then the tool
  frees each variant's text as soon as the variant is named, unless the variant will
  be compiled.
- `--manifest F` replaces the sweep with the (program, state) pairs of a PSO
  manifest. The capture is `src/compat/live_draw/bl_pso_manifest.inc`, enabled with
  `BLACKLIST_PSO_MANIFEST=<path>` on any game run; `scripts/pso_manifest.py` merges
  runs. Both are by session D, and the format is in docs/AOT_SHADER_STATE.md
  section 4. The tool reads one JSON line per PSO (`vp`, `vp_slot`, `bits`,
  `vtex`, `in`, `fp`, `ctrl`, `cube`, `alpha`, `unnorm`, `vs_cache`, `ps_cache`).
  It finds the VP by the fnv1a of its decompiler input. It finds the FP by hashing
  the archive program and every bool fold of it (up to 2^18 per program), because
  the runtime hashes the folded guest bytes. The report counts how many of the
  manifest's own `vs_cache`/`ps_cache` names the tool reproduces. Entries with a
  nonzero `unnorm` mask are skipped for now: the texture sizes in `unnorm_dim` are
  not wired in yet.
- `--emit-manifest F` writes a manifest line for every ref hit. Feeding that back
  with `--manifest` is the round-trip test: 141 lines, VS 62/62 and PS 79/79 names
  reproduced, 140/140 ref files (2026-11-28).
- The fold now uses session D's bool rule (static IFEs only, 2^k, every assignment
  for k <= 8). The tool's simpler test (the condition setter reads an inline
  constant, without checking the CGB bool list) marks 1,581 of 1,582 IFEs static.
  D's exact rule marks 1,574. The 7 extra are folded needlessly, which costs files
  but no hits. The sweep run dropped from about 180 s to 91 s, and 140/140 still
  match.

First real manifest: `out/pso_manifest/ft_run3.jsonl`, from session A's ft_run3
(boot to about 690 s of gameplay and cinematic, 350 PSOs, 0 unnorm entries).
- VS: all 350 VP lines found, and every runtime cache name the tool rebuilt matches
  (70/70 lines with a name; 42 unique VS).
- FP: only 58 of 350 found. The game patches uniform values into the
  inline-constant slots, so the raw-byte `fp` hash changes per material and cannot
  match the archive. Session D added `fp_struct` (`rsx_fp_structural_hash`, code
  only, the same hash as the runtime's buffered-mode PSO key) to the capture. The
  tool indexes every candidate under both hashes and prefers `fp_struct`. That needs
  a run built after A's next relink.
- Session A found that ft_run3's hitch clusters (130-390 ms) line up with PSO miss
  bursts in this manifest (for example 90 misses at frames 12600-12700), while the
  shader disk cache mostly hits. So the remaining cost is likely
  CreateGraphicsPipelineState itself. That is step 4 of `AOT_SHADERS.md`: create the
  manifest's PSOs up front, or use an ID3D12PipelineLibrary.

## Not done yet

- Vulkan (SPIR-V) output.
- `unnorm_dim` in `--manifest` (texture sizes baked into the text).
