# light_check

Offline checker for the deferred lighting pipeline in live-draw captures. Python with numpy and Pillow (the
system python). Reuses `scripts/frame_inspect.py` for the CSV.

## Capture

```sh
RSX_DRAW_CSV=out/m5/X/draw.csv RSX_DRAW_CSV_FROM=14400 LD_DRAW_DUMP=out/m5/X/draw LD_DRAW_DUMP_EVERY=1 <standard gameplay run>
```

`LD_DRAW_DUMP` writes the bound colour target BEFORE each draw of the first gated frame, so draw N's effect is
dump N+1 minus dump N. Dumps are 8-bit: FP16 values above 1.0 show as 255.

## Commands

```sh
python tools/light_check/light_check.py pipeline out/m5/X/draw.csv --frame 14400
python tools/light_check/light_check.py region out/m5/X/draw.csv out/m5/X/draw --frame 14400 --target CFB0000 --rect 0,373,250,515
python tools/light_check/light_check.py lights out/m5/X/draw.csv out/m5/X/draw --frame 14400 [--target CFB8800] [--verbose]
```

- `pipeline`: the frame as runs of draws (target, zeta, kind = gbuffer / light / gb-read / exposure / depth /
  other, blend, what they sample; `(GB)` marks G-buffer planes).
- `region`: follows one rectangle (target pixel coordinates) through every draw into that target; flags
  `BLACKENED` (>= 50% of lit pixels go to exactly 0), `SATURATED`, `DARKENS` (mean drops > 25%).
- `lights`: every blended draw into the light / composite targets with changed %, mean added light and the
  same flags over the whole target.

## Blacklist pipeline (fb_run93, frame 14400)

G-buffer MRT 0x0CFB2400 / 0x0CFB4C00 / 0x0CFB7400 / 0x0CFB8800 (1137x640, draws 253-516); light draws into
0x0CFB8800 with zeta 0x0CB50000 alternating with composite draws into 0x0CFB0000 (draws 824-1208); exposure
chain 0x0CFB3800 -> ... -> 1x1 at 0x0F558000, 0x0CAC0000 (512x1 FP16 light POINTS), 0x0CB20000 (1x1 adapted
luminance).
