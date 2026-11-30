# tex_check

Built for the blocky or black sandbag walls in gameplay (STATE.md): the wall's albedo is already black in the
G-buffer, so the question is whether the textures it samples hold real data, are laid out the way the renderer
reads them, or are remapped to zero. Written by Codex, reviewed by Gemini, checked by Claude on real dumps.

Inspect RSX texture dumps offline with Python 3.10 or newer. The tool checks
whether a texture has data, whether neighbouring blocks resemble each other,
whether another layout reduces seams, and whether remapping gives the shader
black RGB or zero alpha.

Run from the repository root.

```sh
python -I tools/tex_check/tex_check.py scan scratch/texwatch --log run.log --out images
python -I tools/tex_check/tex_check.py hypo scratch/texwatch/0994CD00_f14400_0.dds --out best.ppm
python -I tools/tex_check/tex_check.py hypo texture.bin --fmt 0x81 --size 512x512
python -I tools/tex_check/tex_check.py diff old.dds new.dds
python -I tools/tex_check/tex_check.py draw draw.csv --draw 123 --dumps scratch/texwatch --log run.log
python -I tools/tex_check/tex_check.py draw draw.csv --pso 1234abcd --verts 48
python -I scripts/test_tex_check.py
```

`scan` writes the as-stored RGB and alpha as binary PPM and PGM files. Its default
output directory is `tex_check_out`. DDS headers supply the format and size.
Raw dumps need format and size from the log. `draw` can also take them from
the selected binding. For raw `diff`, pass `--log` or `--fmt` and `--size`.
B8 is assumed to supply the same byte to R, G, B and A before remapping.
Dumps named `bound_<OFFSET>_<FMT>.dds|.bin` (BLACKLIST_TEX_DUMP_AT=<frame>: every texture bound in
that frame) print `bound` instead of frame/seq and take the format from the name; a raw one with no
size from the log or draw.csv is assumed square. `draw` matches them by offset AND format.

- `zero_blk%` counts all-zero stored blocks. `const_blk%` counts blocks whose
  decoded texels are identical. Raw textures use 4×4 groups of texels.
- `dark%` counts texels whose remapped RGB channels are all below 8.
  `alpha0%` counts texels with exactly zero remapped alpha.
  Each RGBA field gives minimum, mean, maximum and exact-zero fraction (0–1).
  The statistics use identity remapping when the remap is unknown.
- `seam` compares mean luma differences across 4×4 boundaries with mean
  differences inside blocks. `flat` means there is no measurable ratio.
  `inf` means the interiors are flat and some boundaries have a luma jump.
  Raw scans also compare the linear and swizzled seam scores.
- `coh` compares differences between adjacent block-average lumas with
  differences between deterministically chosen pairs across the image.
  Lower values mean nearby blocks are more alike. `coh=flat` means the
  chosen far pairs have zero mean difference.
- Raw B8/A8R8G8B8 textures are judged in whichever layout (linear or Morton-swizzled) has the
  lower seam; `smoother=` says which, and the written PPM uses that layout.
- `ZERO` means at least 95% zero blocks. `PARTIAL` means a run of zero blocks at the start or
  end of the buffer covers at least 5% of it (`zero_head%`, `zero_tail%`): the pattern of data
  that has not been streamed in yet. Zero blocks elsewhere (real black areas, empty parts of a
  mask) only show in `zero_blk%`.
  After those checks, `FLAT` means the texture is near-constant (RGB range below 24) or
  coherence is undefined. If coherence is at least 0.90, nearby blocks are no more alike than
  far ones: `GRAINY` when seam stays below 1.3 (real fine-grain or noise textures; random raw
  bytes too), `NOISY` when the block edges show (garbage read as DXT). `OK` covers the rest.
  The summary counts dumps by verdict and lists unique offsets for
  `ZERO`, `PARTIAL`, and `NOISY`. An offset can appear in multiple lists
  if separate dumps at that offset receive different verdicts.
- `hypo` ranks by seam and shows coherence for each candidate. It tries half
  and double block-grid widths at the same block count, and a row stride
  with one extra block. A candidate wins if its seam improves by at least
  25% and falls below 1.6. A near-flat texture (RGB range below 24) never gets a winner:
  "too flat to judge layout". It scores all available blocks. The chosen PPM
  uses the candidate's dimensions and pads any missing trailing blocks
  with black.
- `diff` reports the changed block percentage, the first and last changed
  block rows, and the counts that became nonzero or zero. A `band` is one
  uninterrupted run in row-major block order. `scattered` means there are gaps.
- `draw` lists the remap for each unit and looks up all dump sequences at its
  exact offset. A PSO prefix returns the first matching row in each frame.

## Observed scores

Across 200 verified textures, coherence ran from 0.090 to 0.821. The
median was 0.348, the 90th percentile was 0.711, and the 99th percentile
was 0.815. Random DXT1 and DXT5 bytes scored 1.003 and 0.994 respectively.
The 0.90 cutoff is based on those measurements.

Seam ran from 0.996 to 1.775 on the verified textures, with a median of
1.178 and a 90th percentile of 1.361. Random DXT1 and DXT5 bytes scored
about 1.55 and 2.05. Sixteen verified textures exceeded 1.6. On the same
textures, a seam around 1.18 rose to 1.6–2.7 after swapping 16-bit words
and to 2.0–2.6 in Morton order. The tool uses seam to compare layouts.

## How it was checked

- The BC1/BC2/BC3 decoder matches Pillow's DDS decoder bit for bit on 200 real dumps (fb_run89 load screen).
- `scan` calls all 200 of those textures `OK` (no false alarms).
- `hypo` was given real textures broken on purpose. It named the right fix for all 6: 16-bit word swap,
  Morton block order and one padding block per row. On 20 clean textures it answered
  "as-stored is the best explanation" every time.
- Speed: `scan` takes about 0.5 s per texture (90 s for 200, 512x128 to 1024x1024).
- fb_run93, every texture bound in frame 14400 (289): the wall draw's 13 units all come out valid.
  The first version called its B8 road mask (Morton-stored, mostly empty) `PARTIAL`, a fine-grain
  rock texture `NOISY`, and gave a flat normal map a fake 16-bit-swap "fix". That led to the
  swizzled-layout, edge-run `PARTIAL`, `GRAINY` and flat rules above. What is left: ZERO 3,
  FLAT 15, GRAINY 4, NOISY 4 (DXT1 128-256 px with stripes that no layout fixes), OK 263.
