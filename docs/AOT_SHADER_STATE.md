# Shader variant state in EBOOT.elf (session D, 2026-11-28)

Static analysis of `game/PS3_GAME/USRDIR/EBOOT.elf` (lifted code in `src/gen/ppu`, names from
`scripts/symbolize.py`). Goal: tell `tools/bl_shader_precompile` (docs/AOT_SHADERS_PRECOMPILE.md)
which variant state the game can produce, without a game run. Addresses are EBOOT virtual
addresses. Confidence: **high** = read directly from the code; **medium** = consistent reading,
one step inferred; **low** = hypothesis.

## Key fact: the renderer is a D3D9 emulation layer

The game draws through a Direct3D 9 style layer on top of cellGcm (strings `d3d9.cpp`,
`DirectXQuery`; renderer object fields around `+0x3D00..+0x3FB4`). Shader "branch state" is D3D9
**boolean shader constants**:

| D3D9 call (emulated) | Function | Storage | Confidence |
|---|---|---|---|
| `SetVertexShaderConstantB(start, const BOOL*, count)` | `00BE8F58` | bitmask cache `renderer+0x3E70`, sent as NV4097 `SET_TRANSFORM_BRANCH_BITS` (0x1FF8) | high |
| `SetPixelShaderConstantB(start, const BOOL*, count)` | `00BE8BFC` | 32 BOOLs (4 bytes each) at `renderer+0x3E74..0x3EF3`; memcmp + copy, then `++renderer[0x3EF4]` (constants dirty counter) | high (layout), medium (name) |
| `SetPixelShaderConstantF(start, const float4*, count)` | `00BE8C88` | vec4s at `renderer+0x1EB0 + 16*start`, same dirty counter | medium |
| `SetVertexShaderConstantF(start, const float4*, count)` | `00BE87A4` | VS constant registers | medium |

## (2) VP branch bits (method 0x1FF8)

- `00E0AFF4` = inlined `cellGcmSetTransformBranchBits(ctx, bits)`: reserves 8 bytes (callback
  on overflow) and writes header `0x00041FF8` + `bits`. Callers: `00BE8F58` and `00BE4368`. **high**
- `00BE8F58(renderer, first, const u32* flags, count)`:
  `bits = cache & ~(((1 << count) - 1) << first)`, then for i < count:
  `bits |= (flags[i] != 0) << (first + i)`. Stores `renderer+0x3E70` and emits 0x1FF8 only if the
  value changed. **high**
- `00BE4368` (state reset; called from `d3d9.cpp:DirectXQuery` and the display-buffer setup)
  re-emits the cached `renderer+0x3E70`. **high**

Bit meaning, from the 13 call sites of `00BE8F58` (each one sets the bool and, if true, uploads
the uniforms the shader branch reads):

| VS bool | Set by | Value | Uniforms uploaded when true | Meaning (guess) | Confidence |
|---|---|---|---|---|---|
| b0 | `01244CCC` (callers incl. `LightingPass_DrawGeomNode`, `OpaqueAnisotropic` paths) | pointer arg != 0 | 7 VS regs at c17 from that pointer | extra transform block (7 vec4, e.g. instance/deform matrices) | high (rule), low (meaning) |
| b1 | `01244D80` | byte `[obj+0x20]` | PS c35 (1 vec4) and VS c12 (1 vec4) from obj | a per-object feature with one VS + one PS parameter (fog/tint?) | high (rule), low (meaning) |
| b2 | `01244F9C` | `[mesh+0x5C] != 0` (count) | `[mesh+0x5C]` VS regs at c25 from `[mesh+0x58]` | **skinning** (bone palette at c25+) | high (rule), medium (meaning) |
| b3 | `01962FE0` / `01964A30` (big draw functions) | bit 22 of `[obj+0x60]` | (none in that block) | material/object flag | high (rule), low (meaning) |
| b4 | same | bit 23 of `[obj+0x60]` | (none in that block) | material/object flag | high (rule), low (meaning) |
| b5..b12 | same (two sites each, one per draw function), `00BE8F58(first=5, count=8)` | one BOOL per entry of a light list (head `[x+0x64]`, next `+0x88`); each entry also gives a vec4 from `+0x130..0x13C` | 8 light vec4s through `00BE87A4` | **light slot i enabled** (up to 8 lights, slots need not be contiguous) | high (rule), medium (meaning) |

Checked against the values seen at run time: 0x1FEB = b0 b1 b3 + all 8 light slots; 0x1E6B =
b0 b1 b3 + slots 0,1,4..7; 0x163B = b0 b1 b3 b4 + slots 0,4,5,7; 0x0B = b0 b1 b3; 0x03 = b0 b1;
0x01 = b0. No bit above 12 is ever set by this code, so the ship set is
`{b0..b4} x {light-slot mask}`, and in practice the light masks seen in play.

## (1) FP static-branch fold: leads, no rule yet

- Pixel-shader bools exist as D3D9 state (`00BE8BFC`, 48 call sites in the draw code), so the
  natural model is "IFE n taken = PS bool k". **low** until the consumer is found.
- No PPU code in the EBOOT matches the IFE test on FP words: there is no `(w>>24)&0x3F`,
  `(w>>8)&0x3F`, `andi./andis. 0x3F00` anywhere in the code range, and the functions near the
  shader objects only copy microcode. So the fold is either done on bytes (`lbz` + `andi. 0x3F`,
  too common to search blindly), on the SPU, or the folded programs are prebuilt data. **medium**
- Pixel-shader creation: `00BE82CC` (strings `Shader_uCode`) allocates the RSX copy (64-byte
  aligned, size `(n+0x3F)&~0x3F`, fields: `+0x34` ucode address, `+0x38` size, `+0x5C` u16 size).
  With a flag clear it first runs `00BF4DD4`, a zero-run packer over 16-byte instructions (header
  byte, per-instruction non-zero byte masks), not a branch fold. **high** (what it does)
- **Not in the SPU jobs either** (second pass, 2026-11-28). Scanned every SPU image: the 20 SPU
  ELFs embedded in the EBOOT, the JOBCRT jobs/overlays at 0x01E4F780..0x01EB3740, the streamed jobs
  in tools/spujobs (343F840C, A525A4C0), out/m3/miss2 and the libspurs_jq policy module. No SPU code
  extracts a 6-bit opcode (`andi 0x3F`/`andbi 0x3F`: zero hits in ~1.6 MB) and no
  half-word-swap shuffle mask (`02 03 00 01 ...`) exists in any image. **medium-high**
- The FP microcode does go to the SPU, but only compressed: `dx9gcm/gcmshadercompression.cpp`.
  The PPU packer `00BF4DD4` (called from pixel-shader creation `00BE82CC` when its flag is clear)
  writes a gap list of all-zero 16-byte instructions (`0xFF` = +255) and then, per non-zero
  instruction, 4 byte masks + the non-zero bytes. The SPU unpacker (job 343F840C LS 0x1C0..0x7E0;
  also in the embedded SPU ELFs, strings at EBOOT file offsets 0x1E3C020 / 0x1E5D270; asserts
  `uncompressedSize % 16 == 0`, `compressedSize % 4 == 0`, `instWritten < decompSize`,
  `instWritten == decompSize`) restores exactly `decompSize` bytes. Its only masks are 255/15/3/508,
  and it has no opcode test. So the pack/unpack pair is lossless and does not fold. **high**
- Where the fold can still be: (a) prebuilt data: the game ships both copies (archive CGB and a
  folded copy elsewhere) and picks one; (b) byte-level PPU code the pattern scans cannot see; (c) the
  runtime cache or translator path in this port (worth ruling out: does the "folded" copy in
  scratch/rsx_shader_cache_v2 come from guest memory or from a host-side transform?).
- Next step (needs a run, so for session B/C): log `00BE8BFC` arguments (start, count, values) with
  the current FP id at draw time and compare with the fold codes in out/shader_precompile/report.txt.

## (1b) FP fold rule: the CGB parameter table (2026-11-28, third pass)

Every CGB FP record (out/shaders/fp/<id>.cgb, ucode size = u16 at +0x08, ucode at +0x20) ends
with a Cg parameter table at `0x20 + ucode_size`:

- `+0x10`: u16 ?, u16 **nparams**, u16 ?; then nparams 8-byte records `(u16 name, u16 parent,
  u16 res, u16 0)`. `name` = offset into the string pool (pool base = first byte before the
  strings); `parent` = index of the enclosing struct param or 0xFFFF; `res` = 0x0400 + n for uniforms
  (steps of 3), the texture unit for samplers, 0xFFFF for structs. The last record has no padding.
- Then **embedded-constant lists** starting in the last record's 4th field: `(u16 id, u16 n,
  n x u16 byte offset into the ucode)`. Each offset is the 16-byte inline constant after the
  instruction that reads it. Ids `>= 0x100` belong to the **bool parameters** (names `b*`), in
  parameter order (466/466 IFE programs: bool-param count == count of lists with id >= 0x100).
- Then the string pool (param names).

**Rule (high, 1574/1582 IFEs):** for an IFE at instruction k, take the last instruction j < k with
SET_COND (word0 bit 8). If j reads an inline constant (the constant is instruction j+1) and that
offset belongs to bool list i, the IFE is controlled by bool param i. No program has two IFEs on
the same bool. The other 8 IFEs (programs 0182, 0205, 1233, 1234) test a computed value: real
dynamic branches, always "keep".

So the fold is a **static bool specialisation**: the game knows each bool parameter's value
(material/pass state; the bool params are the D3D9 pixel-shader BOOL constants of the layer above)
and removes the arm not taken. A fold code is the vector of the program's bool values, evaluated
through each IFE's condition. Offline variant space: sum over programs of 2^(bools) = 1,194,176
instead of sum 3^(IFEs) = 1.57e9; 163 programs have 1 bool, 174 have 2, the largest have 14-18.

Checks against out/shader_precompile/report.txt fold hits (program: hit -> bools in IFE order):
1356 `FTTF` = bWaves F, bBloom T, bPost T, bNoise F, and `FFFk` = bPost F, so the bNoise IFE (nested
in bPost's if-arm, IFE 28..60 contains 31..51) disappears; 1242 `TTTF` = bUseSideFade T,
bUseDepthFade T, bUseVolumetricEffect T, bUseAlphaClipPlane F; 0184 `T` = bAlphaTest T.
All consistent; which constant value means T for a given IFE follows from the condition mask.

Still unknown (**not needed for the precompiler**): which PPU code performs the cut. It can read
these tables and cut by offset, with no opcode test, which explains the empty pattern scans.
Next lead for a real ship set: `Default/Shaders/ps3/ShaderDefinitions.sdat` (decrypted copies in
userdata/dev_hdd1/edat_cache, 88,948 bytes, header u32 0xDD = 221 definitions, records of
(u32 id, u32 offset, u16 flags 0x0020/0x0400 ...), no strings). It may list the (shader, bool set)
pairs the materials use.

## (3) ShaderDefinitions.sdat (2026-11-28)

`Default/Shaders/ps3/ShaderDefinitions.sdat`, decrypted copy in
`userdata/dev_hdd1/edat_cache/ShaderDefinitions.sdat.<hash>.dec` (88,948 bytes). All big-endian
u32; the parse consumes the file exactly (22,237 words). **high**

- Header: u32 number of definitions (0xDD = 221), u32 total entries (0x1BCD = 7,117).
- Per definition: `u32 state_mask, u32 key_mask, u32 stage (1 = VP, 2 = FP), u32 count`, then
  `count` entries `u32 state_flags, u32 key, u32 offset`. `offset` is the record offset of a CGB
  record in vertexshaders.sdat (stage 1) or pixelshaders.sdat (stage 2), i.e. `offset` in
  out/shaders/manifest.json. state_flags is a subset of state_mask (render/pass state bits such as
  0x400, 0x40000, 0x200000, 0x400000, 0x800000); key is a subset of key_mask (material option bits).
- 74 VP definitions and 147 FP definitions. Together they reference **every** program in both
  archives (677/677 VP, 2,148/2,148 FP).

So the file is a technique table, `(technique, state flags, material key) -> program`. It holds
**no bool values and no branch bits**, and it does not narrow the ship set: every archive program
is reachable. Bool values are draw-time state: light setup, pass and material flags. JSON for
tools: `out/shader_defs/shader_definitions.json` (game-derived, ignored), one object per
definition with stage, masks and entries (state, key, archive offset, manifest index, ucode hash).

Cross-link (**medium**): the lit FPs carry exactly 8 light bools in the order bOmni0..3,
bSpot0..2, bDir0 (4 omni + 3 spot + 1 directional), and the VP branch bits b5..b12 are 8 light-slot
enables (section 2). In one draw both come from the same light list, so a lit FP's light-bool fold
equals the VP light mask (bit b5+i = light bool i). One enumeration of light masks then covers
both stages.

## (4) PSO manifest capture (AOT step 3, 2026-11-28)

- **Hook:** `src/compat/live_draw/bl_pso_manifest.inc`, #included by the `bl_patch_upstream`
  block for `libs/video/rsx_live_draw.c` in CMakeLists.txt. That is a build-time patched copy in
  `build/<rsx>/patched/`; `external/` stays untouched. Anchor: `g.psos[g.n_psos].key = key;` in
  `get_pso()`, so it runs once per PSO cache **miss**, after the HLSL is final and `build_pso()`
  has run, not per draw.
- **Switch:** `BLACKLIST_PSO_MANIFEST=<path>` (opened for append). Unset = no effect. Startup prints
  `[pso-manifest] appending to <path>`.
- **Line format** (one JSON object per line, deduplicated in memory by the full record minus
  `frame`): `key` (PSO cache key), `csv_key` (`live_legacy_pso_key()`, joins with LD_HLSL_DUMP
  file names and the RSX_DRAW_CSV `pso_key` column), `vp` (fnv1a64 of `vp_instrs*16` microcode bytes
  as given to the decompiler), `vp_n`, `vp_slot`, `bits` (0x1FF8 value, 0 if the VP has no BRB/CLB),
  `bits_used`, `vtex`, `txl`, `in` (input mask), `stride`, `packed`, `fp` (fnv1a64 of the guest FP
  bytes, already folded), `fp_size`, `ctrl` (full SHADER_CONTROL), `cube`, `alpha` (alpha func or
  -1), `unnorm`, `unnorm_dim` (`"unit:WxH"`), `fpc` (B buffered / I inline FP constants), `vmode`,
  `vs_cache`/`ps_cache` (disk-cache stems `V_/P_<fnv1a64 of HLSL>_<length>`), `pso_ok`, `blend`
  (enable, sf/df rgb, sf/df a, eq rgb/a), `depth` (test, write, func), `cull` (enable, face, front),
  `cmask`, `rt` (fp16, count), `stencil` (enable, two-sided, func, func mask, write mask, fail,
  zfail, zpass, back func/fail/zfail/zpass), `topo`, `samples`, `frame` (first seen).
- **Tool:** `scripts/pso_manifest.py` `dump | merge -o | programs | variants -o | check --cache DIR`.
  `variants` writes the unique VS/PS shader variants (`{"stage":"vs"|"ps", ...}` with the fields
  above) for bl_shader_precompile `--manifest`. `check` cross-checks the cache names against a
  runtime cache directory (e.g. scratch/rsx_shader_cache_v2).
- Verified offline only: a standalone clang `-Wformat=2` build of the .inc with a stubbed get_pso()
  context writes valid JSON and dedupes. Not yet built into the runtime or run in game.

