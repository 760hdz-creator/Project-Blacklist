# Fragment-program tracer

Capture the RSX fragment program for one pixel of one draw. Every recorded GPU
step contains both temporary register files and both condition-code registers.
Replay runs the same instruction stream through the fp_check interpreter using
the captured inputs. It reports the first register or path mismatch and where
the GPU first wrote a NaN or infinity. The snapshots precede export, where the
HLSL replaces NaN color components with zero. Each invocation also records
its raw color exports, depth export, and discard status at shader exit.

The decompiler instruments a program when BL_FP_TRACE is either "all" or its
16-digit hexadecimal structural hash, computed with the seed
1469598103934665603. For all other programs the HLSL text is identical to the
ordinary translation. Register-neutral flow instructions are recorded at the
point of transfer. A loop opener appears once per entry to the loop, and its
body instructions appear on each executed iteration. Predicated data steps
show the state after their lane write enables have been applied. Replay checks
the instruction index and byte offset before comparing state at each step.
On a path mismatch it reports the last shared condition-register write.

BL_TRACE uses one braced macro definition with a [loop] over 48 registers.
It reads the caller's arrays directly, avoiding array arguments and potential
copies of all 96 vectors. The FXC compile-time comparison requires Windows.

## Harness and replay

Build from a Windows vcvars64 shell with the existing fp_check CMake project.

~~~text
cmake -S tools/fp_check -B build/fp_check -G Ninja -DCMAKE_C_COMPILER=clang-cl -DCMAKE_CXX_COMPILER=clang-cl -DCMAKE_BUILD_TYPE=Release
cmake --build build/fp_check
python -I tools/fp_check/fpref.py corpus --out out/fp_check/corpus
build/fp_check/fp_harness.exe out/fp_check/corpus --trace 0,0 --only 0 --hlsl-dir out/fp_check/corpus
~~~

The harness draws case C at pixel (C, 0), with center (C + 0.5, 0.5). Omit
--only to capture every program in the job at the specified pixel. Trace files
are written as trace_N.bin. The ordinary result.bin is also written. When
--only is used, the other programs have skipped status -4 in result.bin.

For replay, use the exact bytes from the job. The corpus command randomizes
inline constants by default. This example extracts the bytes and control word
for job entry 0 from the repository root.

~~~text
python -c "import sys; from pathlib import Path; sys.path.insert(0, 'tools/fp_check'); import fpref; d=Path('out/fp_check/corpus'); p=fpref.read_job(d/'job.bin')[0][0]; (d/'0.ucode').write_bytes(p['ucode']); print(hex(p['ctrl']))"
python -I tools/fp_trace/fp_trace.py replay out/fp_check/corpus/trace_0.bin out/fp_check/corpus/0.ucode --hlsl out/fp_check/corpus/0.hlsl
python -I tools/fp_trace/fp_trace.py dump out/fp_check/corpus/trace_0.bin --regs h0,r3,cc0
~~~

Both commands list every recorded invocation and its exports. Use --inv I
to select one explicitly. Replay otherwise selects the first invocation
whose exported colors match all supplied render-target pixels at their
format precision. With no match or pixel data, it selects invocation 0.
The output states which rule selected it. --rt r,g,b,a overrides target 0
and uses FP32 precision by default, or the format from its .meta entry.
With a negative first component, use --rt=-1,0,0,1.

Replay reads the control word from a same-stem .ctrl or the harness job.
Use --ctrl 0xNN to override it. The dump looks for a same-stem .ucode sidecar
or the harness job.bin next to trace_N.bin. With ucode it shows the written
registers and any changed aliases, including writes that leave values
unchanged. With only BLFT data it shows registers whose bits changed.
Replay uses the ucode's destination and mask and also checks the other
lanes and registers.

With a complete reference path, replay checks the final colors, depth,
and discard status. If the reference and trace exports agree and their color
differs from the RT pixel, it reports TRACED SHADER DIFFERS FROM UNTRACED.
This is a codegen parity signal when the pixel came from the ordinary draw
under equivalent output state. Depth or stencil rejection, blending, write
masks, and other output processing can also cause a mismatch.

Replay uses inline constants from the ucode and reports bit differences in the
recorded cbuffer constants. A texture step imports its GPU destination and
marks the step as fetched. Replay prints the reference 2D UV and the
pre-fetch GPU register or captured input that supplied it, with the
projective divide for TXP. Cube, volume, and shadow sampling may also use
the other coordinates. The captured result lets replay check subsequent
arithmetic. The default reference models NV40
register aliasing. Where the decompiler uses independent register arrays, the
trace can expose differences that the program never reads. Use --no-alias to
compare a shader with separate r/h register files against that reference model.

With aliasing on, r<k> lane j and the two lanes of h<2k + j/2> are the same
bits. Replay remembers which view (fp32 r or fp16 h) last wrote each 16-bit
half and compares that half only in that view, with that view's tolerance:
a 1-ulp fp32 difference reads as a large fp16 difference in the aliased half
(and the reverse). The other view is still checked, but for GPU self-consistency:
the GPU's r and h views must hold the same bits. One exception is allowed.
D3D flushes fp32 denormals, so a word made of two halves that pairs into a
denormal may read back as a signed zero in the r view. An fp16 export of halves
last written as fp32 is compared through that fp32 word for the same reason.

Version 2 records the raw raster position and TEX0–7. Replay supplies zero for
TEX8/9 as in the harness. A live draw with nonzero TEX8/9 or a WPOS window
origin, pixel-center bias, or sample-grid transform needs that additional
input state to reproduce the corresponding reads. The fp_check interpreter's
opcode limitations also apply, except to texture fetches seeded from the trace.

## Tests

~~~text
python -I scripts/test_fp_trace.py
python -I scripts/test_fp_trace.py --decompiler
~~~

The second command uses CMake and GCC to compile and exercise the patched and
unpatched C decompilers on synthetic programs. Set CMAKE or CC to select a
different executable, or set DXC to additionally compile the instrumented
HLSL in Shader Model 6.0 using the HLSL 2016 language rules.

Run the Windows WARP self-check from the repository root after building the
harness and creating the corpus job.

~~~text
python -I tools/fp_trace/fp_trace.py gpu-check build/fp_check/fp_harness.exe out/fp_check/corpus --count 10 --case 0
~~~

It uses BL_FP_FIX=15, selects the first ten programs that pass fp_check's
color comparison, and runs those programs again with --trace and with
--trace --mutate. It prints one tally line and exits successfully only when
all clean traces match, the clean reference agrees with the untraced
target 0 pixel, and each mutant first diverges at the changed swizzle. A final-color pass can still contain an
intermediate mismatch. The existing mutation can also be inactive at the
selected pixel, for example when its instruction is skipped, the two lanes
are equal, or the affected value is a replay-seeded texture fetch. The tally
shows these cases.

## BLFT v2 buffer

All fields are little-endian. The CPU supplies the 64-byte header and zeroes
the rest of the buffer for each capture. All sizes and offsets are in bytes.
The shader binds this UAV at u7, space 0. In ps_5_0, pixel UAVs and render
targets share eight output-merger slots. RSX uses up to four color targets,
leaving u7 available.

| Offset | Header field (u32) |
| --- | --- |
| 0 | 0x54464C42 ("BLFT") |
| 4 | Version, 2 |
| 8, 12 | Target x, y |
| 16 | Invocation counter, incremented atomically by the shader |
| 20, 24 | Maximum invocations, maximum steps |
| 28 | Step stride, 1584 |
| 32 | Invocation stride, 4384 + maximum steps × 1584 |
| 36–63 | Reserved |

Invocation I starts at 64 + I × invocation stride. The count can exceed
the allocated slots when more invocations hit the pixel.

| Relative offset | Invocation field |
| --- | --- |
| 0, 4, 8, 12 | Four u32 fields for steps written, front face, overflow flag, and constant count |
| 16, 20, 24 | u32 SV_Target export bitmask, killed flag, depth-present flag |
| 28 | SV_Depth as f32 after the shader's NaN guard and clamp, or zero |
| 32 | Four raw float4 colors, before the export NaN filter |
| 96 | 12 raw float4 inputs in order position, col0, col1, fog, tc0–tc7 |
| 288 | Space for the first 256 raw float4 cbuffer constants |
| 4384 | First step |

Front face is 0 or 1 when the shader already uses SV_IsFrontFace and
0xFFFFFFFF otherwise. A discarded invocation records killed=1 with no
exports. Unused color entries are zero. The captured constant count is
capped at 256 and literal-only translations record zero buffered constants.
Overflow means the step limit was exceeded. Replay's verdict then applies
to the recorded prefix: a clean prefix reports `PREFIX MATCH (trace overflowed)`
and exits 1, never a plain `MATCH`.

| Relative offset | Step field |
| --- | --- |
| 0, 4 | u32 instruction index and ucode byte offset |
| 8, 12 | Reserved u32 zeros |
| 16 | 48 raw float4 r registers |
| 784 | 48 raw float4 h registers |
| 1552, 1568 | Raw float4 cc0, cc1 |

Instruction indices are zero-based, excluding inline constant slots. The
shader writes floats as their u32 bit patterns. An invalid emitter walk that
lands within a constant can produce an instruction index of 0xFFFFFFFF.

## Runtime integration (live draw)

Built in src/compat/live_draw/bl_fp_trace_rt.inc (patched into rsx_live_draw.c by
CMakeLists.txt). Unset, it changes nothing.

    BLACKLIST_FP_TRACE=<legacy PSO key hex>:<from frame>:<x>:<y>

1. The target is the first draw at or after <from frame> whose draw-CSV key
   (live_legacy_pso_key) is <key>, or whose fragment program bytes hash to
   <key> (FNV-1a 64 of the ucode, as LD_FP_DUMP writes it). Prefer the ucode
   hash: the CSV key also hashes the whole render state, which changes with
   env switches and patches (on 2026-11-30 the ambient pass's CSV key
   d2b0b13e54f02a27 from earlier runs never matched; its ucode hash
   14215161ba86c565 did). The selection uses key and frame, not the draw
   index, because draw order and the camera path differ between runs.

       python -I -c "import sys; h=1469598103934665603
       for b in open(sys.argv[1],'rb').read(): h=((h^b)*1099511628211)%2**64
       print('%016x'%h)" <fp>.ucode
   <x>,<y> are D3D raster coordinates of the draw's target (the shader compares
   them with input.position.xy). They are on the scaled sample grid, not guest
   pixels: the result line prints the target size and the AA scale.
2. At the first sighting, get_pso runs again in trace mode. It skips the PSO
   cache, re-translates the program with g_bl_fp_trace_force (thread-local, so
   only this translation gets the u7 buffer) and starts fxc on a worker thread
   with a 256 MB stack. It uses the live compile flags, because fxc overflowed
   1 MB on traced shaders and a traced compile takes minutes. Until the worker
   is done, the draw keeps its normal PSO. The traced PSO uses rootsig_x's five
   parameters unchanged plus parameter 5, a pixel-visible root UAV at u7.
3. The next sighting after the compile draws once with the traced PSO. The
   buffer holds four invocations of 1024 steps, with the same header words as
   fp_harness. It is zeroed through an upload copy, then transitioned to
   unordered access and bound.
4. After that draw: a UAV barrier, a copy to readback and one synchronous flush.
   The files are written to out/fp_trace/f<frame>_<key>_<x>_<y>.bin, with .ucode
   (the draw's FP bytes), .ctrl (shader control word) and .hlsl (the traced
   shader) beside it. A `[fp-trace]` line reports invocations, steps and the
   export mask. Then run `fp_trace.py replay <stem>.bin <stem>.ucode --hlsl <stem>.hlsl`.
   The first runtime trace must replay as MATCH before a verdict on game
   values means anything.

Not built yet (optional): after the draw, read each target's pixel at (x,y) and record it in the
   same-stem .meta JSON file. For codegen parity, take the RT reading from
   the ordinary untraced draw with the same inputs and initial RT contents.
   A UAV-writing pixel shader without [earlydepthstencil] can be traced
   even when it later fails depth or stencil testing, or blending or write
   masking prevents its color from appearing unchanged in the RT.

~~~json
{"rt":[{"target":0,"format":"R8G8B8A8_UNORM","rgba":[0.5019607843,0,1,1]}]}
~~~

Use logical RGBA order, even for BGRA formats. Give floating-point values
enough decimal digits to round-trip. For UNORM and SNORM use normalized
values decoded from the target. For an sRGB view, record the encoded
normalized RGB values and linear alpha. List each additional target as
another entry. The .meta comparison applies the shader's NaN-to-zero export
rule and the target's storage precision.
