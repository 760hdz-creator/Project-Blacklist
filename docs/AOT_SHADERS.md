# AOT shader pipeline (design, Phase 2)

Goal: no shader or pipeline compile on the render thread during gameplay. Every
NV40 (RSX) vertex/fragment program the game can bind is translated and compiled
before gameplay, and every pipeline state object (PSO) it needs is built during
boot or a loading screen.

## What upstream already does (ps3recomp v0.20.0)

- `libs/video/rsx_vp_decompiler.c` and `rsx_fp_decompiler.c` turn RSX vertex and
  fragment microcode into HLSL. Both renderers share this step.
- D3D12 compiles that HLSL with `D3DCompile` when a program is first drawn.
  `rsx_live_draw.c` keeps a bytecode disk cache in `scratch\rsx_shader_cache_v<N>\`
  (`RSX_SHADER_CACHE_DIR` overrides it). Files are `<stage>_<hash>_<len>.bin`.
- Vulkan translates HLSL to SPIR-V through glslang (`rsx_shader_spirv.cpp`)
  for each program at run time. It has no disk cache and no `VkPipelineCache`.
- Shadow-map sampling (`docs/SHADOW_COMPARISON.md`) specializes per texture
  unit from the `TEXTURE_ADDRESS` zfunc. The comparison state is part of the
  cache key, so one program can need several compiled variants.

The result is that a cold run compiles on the first draw of every program and
state combination: the stutter we want to remove.

## Where the game keeps its shaders

`USRDIR/Default/Shaders/ps3/`
- `vertexshaders.sdat` (0.99 MB), `pixelshaders.sdat` (5.3 MB): NPD SDATA files
  (magic `NPD\0`, version 4). They hold LEAD's compiled RSX microcode.
- `ShaderDefinitions.sdat` (89 KB): the permutation table, linking material and
  feature flags to vertex/fragment program pairs.

SDATA uses a fixed public key with no per-user license, and upstream decrypts it
in `runtime/ppu/sdata_decrypt.h`. All microcode is therefore available offline.

## Pipeline

```
 .sdat ──(1) bl_shader_extract──> microcode corpus (VP/FP blobs + permutation table)
                                        │
          (2) bl_shader_precompile ─────┤  same decompilers as the runtime
                                        ▼
            HLSL ──D3DCompile──> DXBC cache   (D3D12, bring-up)
            HLSL ──glslang─────> SPIR-V cache (Vulkan, target)
                                        │
 play (dev builds) ──(3) PSO key capture──> pso_manifest.bin (program hashes + render state)
                                        │
 boot/loading ──(4) warm-up workers ─────> ID3D12PipelineLibrary / VkPipelineCache
```

1. **Extract** (`tools/bl_shader_extract`, a host C++ tool in this repo). It
   decrypts the three `.sdat` files with upstream's `sdata_decrypt.h`, splits
   LEAD's archive into separate VP/FP microcode blobs, and decodes
   `ShaderDefinitions` into VP/FP pairs and their feature flags. The first job
   is reverse engineering the archive format: the EBOOT's shader-load path
   (`cellFsSdataOpen` callers) shows the header layout.
2. **Precompile** (`tools/bl_shader_precompile`). It links the runtime's own
   `rsx_vp_decompiler.c` and `rsx_fp_decompiler.c`, so the offline output is
   identical to what the runtime would produce. Each program is compiled for each
   state variant that changes the generated code:
   - `SHADER_CONTROL` bits 0x40 (colour export width) and 0x0E (depth export);
   - per-unit shadow comparison (zfunc 1..6, D24S8 or D16);
   - texture dimension and format class for each referenced unit.

   For D3D12, DXBC goes into the existing disk cache format and directory, so the
   unmodified runtime finds it on first use. For Vulkan, SPIR-V goes into a
   matching cache. Upstream has no Vulkan disk cache yet, so that needs a small
   hook (see "Upstream boundary").
3. **PSO key capture.** Program variants are not the whole PSO: blend, depth,
   stencil, raster, render-target formats and vertex layout are separate state.
   Dev builds record every PSO key the renderer creates in
   `<userdata>/pso_manifest.bin`. One full playthrough plus the menus and
   challenge maps gives a complete set, which is versioned in
   `data/pso_manifest.bin`.
4. **Warm-up.** At boot, and again when a level-load screen shows, worker
   threads build every manifest PSO into an `ID3D12PipelineLibrary` (D3D12) or
   `VkPipelineCache` (Vulkan), saved to `<userdata>/dev_hdd1/`. Later runs load
   that file and finish in milliseconds.

## Rules

- A cache miss during gameplay logs `[aot] miss vp=<hash> fp=<hash> key=<...>`,
  and dev builds add it to the manifest. The miss is compiled synchronously. A
  draw is never skipped: skipping would drop shadow or light passes, and a
  missing light pass is a gameplay bug in a stealth game.
- Cache keys include the runtime's cache version (`SHADER_DISK_CACHE_VERSION`),
  so an upstream bump invalidates old files and never loads stale bytecode.
- No game shader binaries are committed or shipped. The extractor runs on the
  user's own dump at install time, as the decrypt step does.

## Upstream boundary

`external/ps3recomp` stays unmodified. The D3D12 path needs no changes because it
already reads a disk cache. The Vulkan disk cache and pipeline cache are
sent upstream as a pull request. Vulkan is the later target, so it can wait for
that PR to land. If it doesn't, the submodule moves to a pinned 8gram Labs fork
branch that holds only that PR. The checkout is never patched in place.

## Shadow correctness checks (feeds Phase 3)

- D24S8 depth is sampled as `R32Float`. That holds a 24-bit depth exactly, and
  the depth-to-guest rounding fix (`docs/DEPTH24_ROUNDING.md`) is already
  upstream.
- NV40 hardware PCF compares four texel centres and then filters the results.
  Upstream does the same ("linear sampling compares four texel centers
  separately").
- The comparison order is `stored FUNC reference`, the reverse of ARB_shadow.
  Upstream settled this in #403. It is checked here against RPCS3 captures of
  the same frames.
- Verification: `RSX_ENGINE_PASS_DUMP` dumps the shadow pass zeta (PGM) and
  the lit result (PPM) for fixed camera spots. Each is diffed against an RPCS3
  capture of the same spot.
