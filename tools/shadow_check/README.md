# shadow_check

Offline checker for depth buffers and shadow / light-volume passes in live-draw captures. Python with numpy and
Pillow (the system python; the repo `.venv` has no Pillow). Reuses `scripts/frame_inspect.py` for the CSV.

## Capture

```sh
BLACKLIST_ZETA_DUMP_AT=14400 RSX_DRAW_CSV=out/m5/X/draw.csv RSX_DRAW_CSV_FROM=14400 <standard gameplay run>
```

`BLACKLIST_ZETA_DUMP_AT` (src/compat/live_draw/bl_zeta_dump.inc) reads back every host depth buffer at the first
flip at or after that frame: `scratch/zetadump/z_<loc>_<offset>_<w>x<h>.f32` (float32 depth, row-major) and a
`[zeta-dump]` log line each (draw counters, written texels, min/max/mean). That is the END-of-frame content: a
buffer reused by several passes in one frame shows only the last one.

## Commands

```sh
python tools/shadow_check/shadow_check.py passes out/m5/X/draw.csv --frame 14400
python tools/shadow_check/shadow_check.py dumps scratch/zetadump --csv out/m5/X/draw.csv --frame 14400 --png out/m5/X/zpng
```

- `passes`: every depth buffer of the frame with its writers (depth-only = colour mask 0 + depth write), testers,
  and readers (depth formats, or zeta-as-colour 0x85/0xA5). Findings: `READ-NO-WRITE`, `WRITE-NO-READ`,
  `SELF-READ`.
- `dumps`: per buffer `CLEARED` (all 1.0) / `ZERO` / `FLAT` / `NAN` / `OK`, written coverage and depth range,
  joined with the frame's writers/readers; `--png` writes normalised images.

## Blacklist frame layout (fb_run93, frame 14400)

- 0x05B05D00 512x256 and 0x05C05D00 256x256: depth-only passes, then max-depth downsample chains (sampled
  zeta-as-colour 0xA5) down to 1x1 (draws 0-51).
- 0x0CB50000 880x880: cleared 4 times per frame, 304 depth-only draws (viewports 880/505/568), then bound as the
  zeta of the light draws into 0x0CFB8800. Never sampled as a texture, so it acts as a depth/stencil buffer
  for light volumes, not a sampled shadow map.
- 0x0EDB0000: scene depth (G-buffer and light passes), read once zeta-as-colour.
