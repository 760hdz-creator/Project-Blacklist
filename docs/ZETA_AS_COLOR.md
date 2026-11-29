# Depth buffer sampled as A8R8G8B8 (zeta-as-colour)

Status: design, not implemented (2026-11-28). Found with `scripts/frame_inspect.py` (ZFMT findings),
analysed with Codex and Gemini, checked against the backend source. Owner of the fix: whoever owns
`rsx_live_draw` / the zeta table (sessions A/B). The upstream file is not edited; the hook goes in
through the CMakeLists `bl_patch_upstream` block, like `src/compat/live_draw/bl_alias_reinterp.inc`.

## What the game does

In frame 15501 of fb_run54 (gameplay):

| Draw | Texture unit 0 | Shader use |
|---|---|---|
| d219-d227, d233-d240, d246-d253 | shadow zetas 0x05308980 / 0x0543DD80 as fmt 0xA5 | 4 taps, `dot(T.rgb, W)`, max, write to colour and SV_Depth (max-depth downsample) |
| d355 | scene zeta 0x0EDB0000 as 0xA5 | same shader body as d219 |
| d274 | zeta 0x0D376000 as 0xA5 | reads only `T.b` (stencil), uses it as a lookup coordinate |

`W` is buffered at run time; the identical shipped shader `out/shaders/fp/0196_7169B412B216193B.ucode`
has the inline constants (255/256, 255/65536, 255/16777216) at offsets 0x70/0xB0/0xF0/0x140. With
sampled bytes (H, M, L) in R, G, B: `depth = (65536 H + 256 M + L) / 2^24`. So the shader needs
**R = depth[23:16], G = depth[15:8], B = depth[7:0]** after the texture remap; alpha is ignored.

A guest D24S8 word is `(Z24 << 8) | S8`, big-endian bytes `[Zhi, Zmid, Zlo, S]`. Read as ARGB8 that
is A=Zhi, R=Zmid, G=Zlo, B=S. With identity remap (0xAAE4) the RGBA output is (Zmid, Zlo, S, Zhi):
blue = stencil, which is what d274 wants. The depth downsample therefore must use a rotating remap
(0xAA93 gives (Zhi, Zmid, Zlo, S)). These remaps are calculated, not observed: RSX_DRAW_CSV does not
log `t.remap` yet (add it to the tex token when implementing).

## What the backend does today

`external/ps3recomp/libs/video/rsx_live_draw.c`:

1. `zeta_pref` (~7590) suppresses colour aliases only for `TEX_FMT_DEPTH24_D8`.
2. Colour-surface lookup by address (~7607) and binding (~7706) can catch the address first (shadow
   buffers are often bound as colour and zeta at the same address).
3. The zdepth lookup (~7741) again requires `TEX_FMT_DEPTH24_D8`.
4. Else `texture_srv_slot` (~7785) decodes guest VRAM. Host depth is never written back to guest
   VRAM (~7511, snapshot is GPU to GPU, ~3944).

The host zeta is `R32G8X24_TYPELESS` / DSV `D32_FLOAT_S8X24_UINT`; its snapshot (~8265) is `R32_FLOAT`,
depth only, SRV broadcasts depth to RGB with alpha 1 (~1589). No D24 packing and no stencil.

Result: these reads get stale/clear guest bytes or an unrelated colour surface. Expected effect:
wrong half-res max depth (everything that uses it: shadows, SSAO, fog, lighting reconstruction) and a
wrong stencil-driven lookup. Whether it explains the dark ground needs the A/B run below.

## Fix design

Hook before the colour-surface selection (next to `zeta_pref`): if the texture address/location
matches a live zeta and the format base is A8R8G8B8 (0x85, also 0x9E D8R8G8B8), resolve through a
packed conversion instead of the colour alias / guest path.

Conversion (pixel or compute) into an `R8G8B8A8_UNORM` copy, then bind it with identity SRV mapping
because the remap is applied during the pack:

```hlsl
Texture2D<float> depthSnapshot   : register(t0);   // existing R32_FLOAT snapshot
Texture2D<uint2> stencilPlane    : register(t1);   // X32_TYPELESS_G8X24_UINT view, .y = stencil
cbuffer PackConstants : register(b0) { uint remap; };

uint remapByte(uint4 argb, uint c) {
    uint op = (remap >> (8 + 2 * c)) & 3, sel = (remap >> (2 * c)) & 3;
    return op == 0 ? 0 : op == 1 ? 255 : argb[sel];
}
float4 packPS(float4 pos : SV_Position) : SV_Target {
    int3 p = int3(int2(pos.xy), 0);
    uint d = (uint)round(saturate(depthSnapshot.Load(p)) * 16777215.0);   // D24 UNORM quantisation
    uint s = stencilPlane.Load(p).y & 255;
    uint4 argb = uint4(d >> 16, (d >> 8) & 255, d & 255, s);              // A, R, G, B
    return float4(remapByte(argb, 1), remapByte(argb, 2), remapByte(argb, 3), remapByte(argb, 0)) / 255.0;
}
```

Check `remapByte`'s component order against the backend's own remap code (~1873, ~1952) before use.

Requirements:
- Stencil source: a second SRV on the stencil plane of the zeta resource (plane slice 1); the depth-only
  snapshot is not enough for d274.
- Track depth AND stencil generations (clears, stencil-only draws). Today `had_write` counts only
  `depth_test && depth_write` (~8013) and would miss d274's stencil producers.
- Cache key: zeta identity + allocation epoch (bl_zeta_reuse.inc keeps the resource and changes the
  guest address), region/size, remap, depth/stencil generations.
- Do not inherit the depth snapshot's "no depth write -> reject" policy: clear-only and stencil-only
  contents are valid inputs here.
- Point sampling only (the game's sampler state should already be point; linear would blend bytes).
- Transitions, descriptor lifetime and guest state restore as in bl_alias_reinterp.inc (~218).

## Verification

Same env for both runs, fix off (A) and on (B), CSV from a gameplay frame:

```
.venv/Scripts/python scripts/frame_inspect.py A.csv --frame F --findings-only
.venv/Scripts/python scripts/frame_diff.py A.csv B.csv --frame-a F --frame-b F
```

ZFMT findings stay (they describe the guest's usage, not backend correctness). Confirm with
LD_DRAW_DUMP / LD_SURF_DUMP that the downsample target after d219/d355 holds non-constant depth, that the
lower half of the frame brightens, and log the bound source + remap + generations for the three zetas.
