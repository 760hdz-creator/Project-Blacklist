# RSX (NV40) fragment program: semantics used by fpref.py

Sources: RPCS3 `rpcs3/Emu/RSX/Program/RSXFragmentProgram.h`, `FragmentProgramDecompiler.cpp`,
`GLSLCommon.cpp`, `Assembler/FPOpcodes.h/.cpp`, `Assembler/Passes/FP/RegisterAnnotationPass.cpp`,
`RegisterDependencyPass.cpp` (read 2026-11-29). Mesa nvfx_shader.h could not be fetched (bot
block). Bit positions follow RPCS3's bitfield declaration order; the decoder was validated
on all 2139 Blacklist programs (END on the last instruction, only known opcodes, inline
constants decode to the values the shaders use). This is a summary, not a copy.

## Encoding
- Instruction = 4 words; in guest memory each word is big-endian with its two 16-bit halves
  swapped. A CONST source (reg type 2) is followed by a 16-byte inline constant, same word order.
- OPDEST (w0): end 0, dest 1-6, fp16 7, set_cond 8, mask xyzw 9-12, input attr 13-16, tex unit
  17-20, exp_tex (bx2) 21, dest prec 22-23, opcode 24-29, no_dest 30, saturate 31.
- SRC0 (w1): type 0-1, reg 2-7, fp16 8, swizzle 9-16, neg 17, exec_if lt/eq/gr 18/19/20,
  cond swizzle 21-28, abs 29, cond_mod_reg 30, cond_reg 31.
- SRC1 (w2): type, reg, fp16, swizzle, neg 17, abs 18, precision of src0/src1/src2 in 19-21/22-24/25-27,
  dest scale 28-30 (1/2/3 = x2/x4/x8, 5/6/7 = /2,/4,/8), opcode bit 6 in 31.
- SRC2 (w3): type, reg, fp16, swizzle, neg 17, abs 18, index reg 19-29, use_index 30, perspective 31.
- Inputs: 0 WPOS, 1 COL0, 2 COL1, 3 FOGC, 4-13 TEX0-9, 14 SSA. COL0/COL1 are saturated on read.

## Operand pipeline
swizzle -> (precision SATURATE: clamp 0..1) -> abs -> other precision clamp (HALF: fp16 range,
FIXED12: [-2,2], FIXED9: [-1,1]; NaN/-0/denormals flush to +0 first) -> negate.
fp16 TEMP sources with HALF precision are left alone.

## MIN / MAX and NaN
MIN/MAX use the IEEE-754 minNum/maxNum rule: if exactly one operand is NaN the result is the other
operand; both NaN gives NaN. This is what HLSL min/max do on D3D12 (the backend under test) and what
the GPU returned for the fp16 inf - inf cases (programs 1054/1061/1065/1070/1073 in the alias-model
corpus). Python's min/max are order-dependent with NaN and must not be used directly.

## Destination
skip if no exec_if bit set; scale; saturate (flushes NaN) else dest precision clamp
(dest prec or fp16 dest; NRM/MAX/MIN/COS/SIN/REFL/FRC/LIT/LIF/LG2 exempt); fp16 dest rounds by
truncating the mantissa to 10 bits; masked, per-component predicated write.
set_cond copies the written value into CC[cond_mod_reg] (not a compare). exec_if compares the
swizzled CC against 0 (lt/eq/gr combinations).

## Register file (aliasing)
One 48 x 16-byte file. r(n) = four 32-bit lanes. h(2n) and h(2n+1) are the fp16 halves:
r(n).x = h(2n).x | h(2n).y << 16, r(n).y = h(2n).zw, r(n).z = h(2n+1).xy, r(n).w = h(2n+1).zw.
RPCS3 models this with a dataflow pass that inserts UP2/PK2 (and OR16 for half writes) where
a value written as one type is read as the other. Output: SHADER_CONTROL 0x40 set -> r0/r2/r3/r4,
else h0/h4/h6/h8 (through the same aliasing). Depth export (control 0x0E) = r1.z.

## Opcodes (selection)
MAD = fma; DP2/DP3/DP4 broadcast; DP2A = dot2 + src2.x; DST = (1, a.y*b.y, a.z, b.w);
LRP = mix(src2, src1, src0); RCP/RSQ on .x, RSQ uses |x|, RCP(0)/RSQ(0) = inf; DIV = a / b.x;
DIVSQ = a / sqrt(|b.x|), but a when a == 0; EX2/LG2/SIN/COS on .x (radians, no scaling);
NRM = normalize(xyz).xyzz, input returned when length 0 (an RPCS3 workaround);
REFL = reflect(a, b); SFL = 0, STR = 1; Sxx compares give 1.0/0.0;
PK2/UP2 = packHalf2x16 / unpackHalf2x16 (x in the low half; PK2 truncates non-fp16 inputs),
PKB/UPB = unorm4x8, PK4/UP4 = snorm4x8, PK16/UP16 = unorm2x16 (.xyxy);
TEX/TXP(divide by w)/TXL/TXB/TXD; exp_tex = 2x-1. FENCT/FENCB: no data effect.
