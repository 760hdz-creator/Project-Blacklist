#!/usr/bin/env python3
"""fpref.py - independent reference interpreter for RSX (NV40) fragment programs.

Part of tools/fp_check: run the backend's decompiled HLSL (fp_harness.exe, D3D12
WARP) and this interpreter on the same programs and inputs, and diff the results.
Semantics come from RPCS3 (RSXFragmentProgram.h, FragmentProgramDecompiler.cpp,
GLSLCommon.cpp; summarised in tools/fp_check/RSX_FP_SPEC.md), NOT from
external/ps3recomp/libs/video/rsx_fp_decompiler.c, so the two can disagree.

Commands:
  synth   --out DIR              write synthetic single-op test programs + inputs (job.bin)
  corpus  --out DIR [--list F]   write corpus programs (out/shaders/fp/*.ucode) as a job
  check   DIR                    compare DIR/result.bin (from fp_harness) with the interpreter
  decode  FILE.ucode             print the decoded program
  validate [DIR]                 decode every .ucode in out/shaders/fp and check END/opcodes

Pure Python (no numpy): f32/f16 rounding through struct.
"""
from __future__ import annotations

import argparse
import math
import os
import random
import struct
import sys

# --------------------------------------------------------------------------
# numeric helpers

def fminnum(a, b):
    """MIN with IEEE-754 minNum NaN rule: one NaN operand yields the other operand.
    Python's min() is order-dependent with NaN (min(nan, x) = nan, min(x, nan) = x);
    HLSL min/max on D3D12 follow minNum/maxNum, and so does the GPU under test."""
    if math.isnan(a):
        return b
    if math.isnan(b):
        return a
    return min(a, b)


def fmaxnum(a, b):
    """MAX with IEEE-754 maxNum NaN rule (see fminnum)."""
    if math.isnan(a):
        return b
    if math.isnan(b):
        return a
    return max(a, b)


def f32(x: float) -> float:
    try:
        return struct.unpack("<f", struct.pack("<f", x))[0]
    except (OverflowError, struct.error):
        return math.copysign(math.inf, x) if not math.isnan(x) else math.nan


def bits32(x: float) -> int:
    return struct.unpack("<I", struct.pack("<f", f32(x)))[0]


def from_bits32(u: int) -> float:
    return struct.unpack("<f", struct.pack("<I", u & 0xFFFFFFFF))[0]


def f16(x: float) -> float:
    """Round to fp16 (RTNE, overflow -> inf)."""
    try:
        return struct.unpack("<e", struct.pack("<e", x))[0]
    except (OverflowError, struct.error):
        return math.copysign(math.inf, x) if not math.isnan(x) else math.nan


def f16_trunc(x: float) -> float:
    """RPCS3 _builtin_f16_trunc: keep 10 mantissa bits (truncate), then half cast."""
    if math.isnan(x) or math.isinf(x):
        return x
    return f16(from_bits32(bits32(x) & 0xFFFFE000))


def f16_bits(x: float) -> int:
    try:
        return struct.unpack("<H", struct.pack("<e", x))[0]
    except (OverflowError, struct.error):
        return 0x7C00 if x > 0 else 0xFC00


def from_f16_bits(u: int) -> float:
    return struct.unpack("<e", struct.pack("<H", u & 0xFFFF))[0]


def flush(x: float) -> float:
    """precision_clamp's flush: NaN, -0 and f32 denormals -> +0."""
    if math.isnan(x) or x == 0.0 or (abs(x) < 1.1754943508222875e-38):
        return 0.0
    return x


def pclamp(x: float, lo: float, hi: float) -> float:
    x = flush(x)
    return min(max(x, lo), hi)


# --------------------------------------------------------------------------
# decoding (RSX_FP_SPEC.md section A)

OPNAMES = {
    0x00: "NOP", 0x01: "MOV", 0x02: "MUL", 0x03: "ADD", 0x04: "MAD", 0x05: "DP3", 0x06: "DP4", 0x07: "DST",
    0x08: "MIN", 0x09: "MAX", 0x0A: "SLT", 0x0B: "SGE", 0x0C: "SLE", 0x0D: "SGT", 0x0E: "SNE", 0x0F: "SEQ",
    0x10: "FRC", 0x11: "FLR", 0x12: "KIL", 0x13: "PK4", 0x14: "UP4", 0x15: "DDX", 0x16: "DDY", 0x17: "TEX",
    0x18: "TXP", 0x19: "TXD", 0x1A: "RCP", 0x1B: "RSQ", 0x1C: "EX2", 0x1D: "LG2", 0x1E: "LIT", 0x1F: "LRP",
    0x20: "STR", 0x21: "SFL", 0x22: "COS", 0x23: "SIN", 0x24: "PK2", 0x25: "UP2", 0x26: "POW", 0x27: "PKB",
    0x28: "UPB", 0x29: "PK16", 0x2A: "UP16", 0x2B: "BEM", 0x2C: "PKG", 0x2D: "UPG", 0x2E: "DP2A", 0x2F: "TXL",
    0x31: "TXB", 0x33: "TEXBEM", 0x34: "TXPBEM", 0x35: "BEMLUM", 0x36: "REFL", 0x37: "TIMESWTEX", 0x38: "DP2",
    0x39: "NRM", 0x3A: "DIV", 0x3B: "DIVSQ", 0x3C: "LIF", 0x3D: "FENCT", 0x3E: "FENCB", 0x40: "BRK", 0x41: "CAL",
    0x42: "IFE", 0x43: "LOOP", 0x44: "REP", 0x45: "RET",
}
FLOW = {0x40, 0x41, 0x42, 0x43, 0x44, 0x45}
TEXOPS = {0x17, 0x18, 0x19, 0x2F, 0x31, 0x33, 0x34}
TRANSC = {"RCP", "RSQ", "EX2", "LG2", "SIN", "COS", "DIV", "DIVSQ", "NRM", "LIT", "POW", "REFL"}


def read_word(b: bytes, off: int) -> int:
    """Guest ucode word: big-endian 32-bit with the two 16-bit halves swapped."""
    be = int.from_bytes(b[off:off + 4], "big")
    return ((be << 16) | (be >> 16)) & 0xFFFFFFFF


def write_word(w: int) -> bytes:
    sw = ((w << 16) | (w >> 16)) & 0xFFFFFFFF
    return sw.to_bytes(4, "big")


def bf(w, lo, n):
    return (w >> lo) & ((1 << n) - 1)


class Src:
    __slots__ = ("type", "idx", "fp16", "swz", "neg", "abs", "prec")

    def __init__(self, w, abs_bit, prec):
        self.type = bf(w, 0, 2)
        self.idx = bf(w, 2, 6)
        self.fp16 = bf(w, 8, 1)
        self.swz = [bf(w, 9, 2), bf(w, 11, 2), bf(w, 13, 2), bf(w, 15, 2)]
        self.neg = bf(w, 17, 1)
        self.abs = abs_bit
        self.prec = prec


class Insn:
    def __init__(self, w, const):
        w0, w1, w2, w3 = w
        self.w = w
        self.end = bf(w0, 0, 1)
        self.dreg = bf(w0, 1, 6)
        self.dfp16 = bf(w0, 7, 1)
        self.set_cond = bf(w0, 8, 1)
        self.mask = [bf(w0, 9, 1), bf(w0, 10, 1), bf(w0, 11, 1), bf(w0, 12, 1)]
        self.attr = bf(w0, 13, 4)
        self.tex = bf(w0, 17, 4)
        self.exp_tex = bf(w0, 21, 1)
        self.dprec = bf(w0, 22, 2)
        self.op = bf(w0, 24, 6) | (bf(w2, 31, 1) << 6)
        self.no_dest = bf(w0, 30, 1)
        self.sat = bf(w0, 31, 1)
        self.exec_lt, self.exec_eq, self.exec_gr = bf(w1, 18, 1), bf(w1, 19, 1), bf(w1, 20, 1)
        self.cond_swz = [bf(w1, 21, 2), bf(w1, 23, 2), bf(w1, 25, 2), bf(w1, 27, 2)]
        self.cond_mod_reg = bf(w1, 30, 1)
        self.cond_reg = bf(w1, 31, 1)
        self.scale = bf(w2, 28, 3)
        self.src = [Src(w1, bf(w1, 29, 1), bf(w2, 19, 3)),
                    Src(w2, bf(w2, 18, 1), bf(w2, 22, 3)),
                    Src(w3, bf(w3, 18, 1), bf(w2, 25, 3))]
        self.use_index = bf(w3, 30, 1)
        self.addr_reg = bf(w3, 19, 11)
        self.persp = bf(w3, 31, 1)
        self.const = const

    @property
    def name(self):
        return OPNAMES.get(self.op, f"OP{self.op:02X}")

    def input_index(self):
        return (self.addr_reg + 4) if self.use_index else self.attr


def has_const(w):
    # A flow instruction overlays the source fields with control data.
    return not bf(w[2], 31, 1) and any(bf(x, 0, 2) == 2 for x in w[1:])


def decode(b: bytes):
    out, off = [], 0
    while off + 16 <= len(b):
        w = [read_word(b, off + 4 * i) for i in range(4)]
        const = None
        n = 16
        if has_const(w):
            if off + 32 > len(b):
                raise ValueError("truncated inline constant")
            const = [from_bits32(read_word(b, off + 16 + 4 * i)) for i in range(4)]
            n = 32
        ins = Insn(w, const)
        out.append(ins)
        off += n
        if ins.end:
            return out, off
    raise ValueError("no END instruction")


# --------------------------------------------------------------------------
# interpreter (RSX_FP_SPEC.md sections C, D)

INPUT_NAMES = ["WPOS", "COL0", "COL1", "FOGC"] + [f"TEX{i}" for i in range(10)] + ["SSA"]


class Unsupported(Exception):
    pass


class Killed(Exception):
    pass


def swz(v, s):
    return [v[s[0]], v[s[1]], v[s[2]], v[s[3]]]


def clamp_prec(v, prec):
    if prec == 1:
        return [f16(x) if abs(x) <= 65504 else math.copysign(65504.0, x) if not math.isnan(x) else 0.0 for x in v]
    if prec == 2:
        return [pclamp(x, -2.0, 2.0) for x in v]
    if prec == 3:
        return [pclamp(x, -1.0, 1.0) for x in v]
    if prec == 4:
        return [pclamp(x, 0.0, 1.0) for x in v]
    return v


ALIAS = True


class Machine:
    def __init__(self, inputs, textures, *, alias=None):
        """inputs: dict name -> float4; textures: list of 16 textures, each [h][w] -> float4."""
        # One register file, as on NV40 (RPCS3 FPOpcodes get_register_file_range):
        # r(n) = 4 x 32-bit words; h(2n)/h(2n+1) are their 16-bit halves:
        # r(n).x = h(2n).x | h(2n).y << 16, r(n).y = h(2n).zw, r(n).z = h(2n+1).xy, r(n).w = h(2n+1).zw.
        # ALIAS=False keeps separate r/h arrays (the backend's model) for comparison.
        self.words = [[0] * 4 for _ in range(64)]
        self.Hsep = [[0.0] * 4 for _ in range(128)]
        self.CC = [[0.0] * 4, [0.0] * 4]
        self.alias = ALIAS if alias is None else alias
        self.inputs = inputs
        self.tex = textures
        self.ops_used = set()

    def get(self, fp16, idx):
        if not fp16:
            return [from_bits32(w) for w in self.words[idx]]
        if not self.alias:
            return list(self.Hsep[idx])
        w = self.words[idx >> 1]
        base = (idx & 1) * 2
        out = []
        for c in range(4):
            word = w[base + (c >> 1)]
            out.append(from_f16_bits(word & 0xFFFF if (c & 1) == 0 else word >> 16))
        return out

    def set(self, fp16, idx, c, val):
        if not fp16:
            self.words[idx][c] = bits32(val)
            return
        if not self.alias:
            self.Hsep[idx][c] = val
            return
        w = self.words[idx >> 1]
        k = (idx & 1) * 2 + (c >> 1)
        hb = f16_bits(val)
        w[k] = (w[k] & 0xFFFF0000) | hb if (c & 1) == 0 else (w[k] & 0x0000FFFF) | (hb << 16)

    @property
    def R(self):
        return [self.get(0, i) for i in range(64)]

    @property
    def H(self):
        return [self.get(1, i) for i in range(96)]

    def read_src(self, ins, s: Src, loops, *, read_register=None):
        if s.type == 0:
            register = self.get if read_register is None else read_register
            v = register(s.fp16, s.idx)
            prec = s.prec
            if s.fp16 and prec == 1:
                prec = 0
        elif s.type == 1:
            i = ins.input_index()
            if ins.use_index and loops:
                if len(loops) != 1 or loops[-1] is None:
                    raise Unsupported("ambiguous loop counter for indexed input")
                if ins.persp:
                    raise Unsupported("perspective-correct indexed loop input")
                i += loops[-1]
            if ins.use_index and loops and i >= 14:
                v = [0.0, 0.0, 0.0, 1.0]
            elif i >= len(INPUT_NAMES) or INPUT_NAMES[i] not in self.inputs:
                raise Unsupported(f"input {i}")
            else:
                v = list(self.inputs[INPUT_NAMES[i]])
            prec = s.prec
            if i in (1, 2):           # COL0/COL1: saturated on read, precision forced REAL
                v = [min(max(x, 0.0), 1.0) for x in v]
                prec = 0
            elif i == 14 and not ins.use_index:
                prec = 0
        elif s.type == 2:
            v = list(ins.const)
            prec = s.prec
        else:
            raise Unsupported("reg type 3")
        v = swz(v, s.swz)
        if prec == 4:
            v = [pclamp(x, 0.0, 1.0) for x in v]
        if s.abs:
            v = [abs(x) for x in v]
        if prec != 4:
            v = clamp_prec(v, prec)
        if s.neg:
            v = [-x for x in v]
        return [f32(x) for x in v]

    def cond(self, ins):
        lt, eq, gr = ins.exec_lt, ins.exec_eq, ins.exec_gr
        if lt and eq and gr:
            return [True] * 4
        if not (lt or eq or gr):
            return [False] * 4
        c = swz(self.CC[ins.cond_reg], ins.cond_swz)
        out = []
        for x in c:
            r = (lt and x < 0) or (eq and x == 0) or (gr and x > 0)
            out.append(bool(r))
        return out

    def sample(self, unit, u, v):
        t = self.tex[unit]
        h, w = len(t), len(t[0])
        if math.isnan(u) or math.isnan(v):
            u = v = 0.0
        u = min(max(u, -4.0), 4.0)    # clamp addressing: anything outside [0,1] hits the edge texel
        v = min(max(v, -4.0), 4.0)
        x = min(max(int(math.floor(u * w)), 0), w - 1)
        y = min(max(int(math.floor(v * h)), 0), h - 1)
        return list(t[y][x])

    def step(self, ins, loops=()):
        name = ins.name
        self.ops_used.add(name)
        op = ins.op
        if op in FLOW or name in ("DDX", "DDY", "POW", "BEMLUM", "TIMESWTEX") or op not in OPNAMES:
            raise Unsupported(name)
        if op in (0x00, 0x3D, 0x3E):   # NOP, FENCT, FENCB (texture fences: no data effect)
            return
        s = [None, None, None]

        def S(i):
            if s[i] is None:
                s[i] = self.read_src(ins, ins.src[i], loops)
            return s[i]

        if op == 0x12:                 # KIL
            if any(self.cond(ins)):
                raise Killed()
            return
        if op == 0x01: r = S(0)
        elif op == 0x02: r = [a * b for a, b in zip(S(0), S(1))]
        elif op == 0x03: r = [a + b for a, b in zip(S(0), S(1))]
        elif op == 0x04: r = [a * b + c for a, b, c in zip(S(0), S(1), S(2))]
        elif op == 0x05: d = sum(S(0)[i] * S(1)[i] for i in range(3)); r = [d] * 4
        elif op == 0x06: d = sum(S(0)[i] * S(1)[i] for i in range(4)); r = [d] * 4
        elif op == 0x38: d = S(0)[0] * S(1)[0] + S(0)[1] * S(1)[1]; r = [d] * 4
        elif op == 0x2E: d = S(0)[0] * S(1)[0] + S(0)[1] * S(1)[1] + S(2)[0]; r = [d] * 4
        elif op == 0x07: a, b = S(0), S(1); r = [1.0, a[1] * b[1], a[2], b[3]]
        elif op == 0x08: r = [fminnum(a, b) for a, b in zip(S(0), S(1))]
        elif op == 0x09: r = [fmaxnum(a, b) for a, b in zip(S(0), S(1))]
        elif op in (0x0A, 0x0B, 0x0C, 0x0D, 0x0E, 0x0F):
            f = {0x0A: lambda a, b: a < b, 0x0B: lambda a, b: a >= b, 0x0C: lambda a, b: a <= b,
                 0x0D: lambda a, b: a > b, 0x0E: lambda a, b: a != b, 0x0F: lambda a, b: a == b}[op]
            r = [1.0 if f(a, b) else 0.0 for a, b in zip(S(0), S(1))]
        elif op == 0x21: r = [0.0] * 4
        elif op == 0x20: r = [1.0] * 4
        elif op == 0x10: r = [a - math.floor(a) if math.isfinite(a) else math.nan for a in S(0)]
        elif op == 0x11: r = [math.floor(a) if math.isfinite(a) else a for a in S(0)]
        elif op == 0x1A:
            x = S(0)[0]; r = [(1.0 / x) if x != 0 else math.copysign(math.inf, x)] * 4
        elif op == 0x1B:
            x = abs(S(0)[0]); r = [(1.0 / math.sqrt(x)) if x != 0 else math.inf] * 4
        elif op == 0x1C:
            x = S(0)[0]
            try: e = 2.0 ** x
            except OverflowError: e = math.inf
            r = [e] * 4
        elif op == 0x1D:
            x = S(0)[0]
            r = [math.log2(x) if x > 0 else (-math.inf if x == 0 else math.nan)] * 4
        elif op == 0x22: r = [math.cos(S(0)[0])] * 4
        elif op == 0x23: r = [math.sin(S(0)[0])] * 4
        elif op == 0x3A:
            a, d = S(0), S(1)[0]
            r = [(x / d) if d != 0 else (math.copysign(math.inf, x) if x != 0 else math.nan) for x in a]
        elif op == 0x3B:
            a, d = S(0), math.sqrt(abs(S(1)[0]))
            r = [(x / d if d != 0 else math.copysign(math.inf, x)) if abs(x) > 0 else x for x in a]
        elif op == 0x1F:               # LRP: mix(src2, src1, src0)
            a, b, c = S(0), S(1), S(2)
            r = [c[i] * (1.0 - a[i]) + b[i] * a[i] for i in range(4)]
        elif op == 0x36:               # REFL reflect(I=src0, N=src1)
            i_, n = S(0), S(1)
            d = sum(n[k] * i_[k] for k in range(4))
            r = [i_[k] - 2.0 * d * n[k] for k in range(4)]
        elif op == 0x39:               # NRM: normalize xyz, .xyzz; zero length -> input
            a = S(0); l = math.sqrt(a[0] ** 2 + a[1] ** 2 + a[2] ** 2)
            n = [a[0] / l, a[1] / l, a[2] / l] if l > 0 else a[:3]
            r = [n[0], n[1], n[2], n[2]]
        elif op == 0x1E or op == 0x3C:
            raise Unsupported(name)    # LIT/LIF bodies not in the fetched spec
        elif op == 0x24:               # PK2: packHalf2x16(clamp16(xy)), x in low bits
            a = S(0)
            src_is_h = ins.src[0].type == 0 and ins.src[0].fp16
            xy = a[:2] if src_is_h else [f16_trunc(x) for x in a[:2]]   # clamp16 = half(f16_trunc)
            u = f16_bits(xy[0]) | (f16_bits(xy[1]) << 16)
            r = [from_bits32(u)] * 4
        elif op == 0x25:               # UP2: unpackHalf2x16(bits(x)).xyxy
            u = bits32(S(0)[0]); lo, hi = from_f16_bits(u & 0xFFFF), from_f16_bits(u >> 16)
            r = [lo, hi, lo, hi]
        elif op == 0x27:               # PKB: packUnorm4x8
            a = S(0); u = 0
            for k in range(4):
                c = min(max(a[k] if not math.isnan(a[k]) else 0.0, 0.0), 1.0)
                u |= int(round(c * 255.0)) << (8 * k)
            r = [from_bits32(u)] * 4
        elif op == 0x28:               # UPB: unpackUnorm4x8
            u = bits32(S(0)[0]); r = [((u >> (8 * k)) & 0xFF) / 255.0 for k in range(4)]
        elif op == 0x13:               # PK4: packSnorm4x8
            a = S(0); u = 0
            for k in range(4):
                c = min(max(a[k] if not math.isnan(a[k]) else 0.0, -1.0), 1.0)
                u |= (int(round(c * 127.0)) & 0xFF) << (8 * k)
            r = [from_bits32(u)] * 4
        elif op == 0x14:               # UP4: unpackSnorm4x8
            u = bits32(S(0)[0]); r = []
            for k in range(4):
                b = (u >> (8 * k)) & 0xFF
                b = b - 256 if b >= 128 else b
                r.append(max(b / 127.0, -1.0))
        elif op == 0x29:               # PK16: packUnorm2x16
            a = S(0); u = 0
            for k in range(2):
                c = min(max(a[k] if not math.isnan(a[k]) else 0.0, 0.0), 1.0)
                u |= int(round(c * 65535.0)) << (16 * k)
            r = [from_bits32(u)] * 4
        elif op == 0x2A:               # UP16: unpackUnorm2x16 .xyxy
            u = bits32(S(0)[0]); lo, hi = (u & 0xFFFF) / 65535.0, (u >> 16) / 65535.0
            r = [lo, hi, lo, hi]
        elif op == 0x2B:               # BEM
            a, b, c = S(0), S(1), S(2)
            r = [a[0] + b[0] * c[0] + b[1] * c[1], a[1] + b[0] * c[2] + b[1] * c[3],
                 a[0] + b[0] * c[0] + b[1] * c[1], a[1] + b[0] * c[2] + b[1] * c[3]]
        elif op in (0x2C, 0x2D):
            raise Unsupported(name)    # sRGB helpers not in the fetched spec
        elif op in TEXOPS:
            if op in (0x33, 0x34):
                raise Unsupported(name)
            a = S(0)
            u, v = a[0], a[1]
            if op == 0x18:             # TXP
                w = a[3]
                u, v = (u / w, v / w) if w != 0 else (math.inf, math.inf)
            r = self.sample(ins.tex, u, v)
            if ins.exp_tex:
                r = [2.0 * x - 1.0 for x in r]
        else:
            raise Unsupported(name)

        r = [f32(x) for x in r]
        self.write(ins, r)

    def write(self, ins, r):
        c = self.cond(ins)
        if not any(c):
            return
        sc = {0: 1.0, 1: 2.0, 2: 4.0, 3: 8.0, 5: 0.5, 6: 0.25, 7: 0.125}.get(ins.scale)
        if sc is None:
            raise Unsupported("bad scale 4")
        if sc != 1.0:
            r = [x * sc for x in r]
        if not ins.no_dest:
            if ins.sat:
                r = [pclamp(x, 0.0, 1.0) for x in r]
            elif ins.dprec or ins.dfp16:
                prec = ins.dprec if ins.dprec else (1 if ins.dfp16 else 0)
                exempt = ins.name in ("NRM", "MAX", "MIN", "COS", "SIN", "REFL", "FRC", "LIT", "LIF", "LG2") \
                    or (ins.name == "MOV" and ins.dfp16 and ins.src[0].fp16 and ins.src[0].type == 0) \
                    or (ins.name == "UP2" and prec == 1)
                if not exempt:
                    if prec == 1 and not ins.dfp16:
                        r = [0.0 if (x != 0 and abs(x) < 1.1754943508222875e-38) else
                             (math.copysign(math.inf, x) if abs(x) >= 65536.0 else x) for x in r]
                    elif prec == 1:
                        pass           # fp16 dest: rounding below
                    else:
                        r = clamp_prec(r, prec)
            if ins.dfp16:
                r = [f16_trunc(x) for x in r]
            for k in range(4):
                if ins.mask[k] and c[k]:
                    self.set(ins.dfp16, ins.dreg, k, r[k])
            if ins.set_cond:
                reg = self.get(ins.dfp16, ins.dreg)
                cc = self.CC[ins.cond_mod_reg]
                for k in range(4):
                    if ins.mask[k] and c[k]:
                        cc[k] = reg[k]
        elif ins.set_cond:
            cc = self.CC[ins.cond_mod_reg]
            for k in range(4):
                if ins.mask[k] and c[k]:
                    cc[k] = r[k]


class BreakLoop(Exception):
    pass


def run_flow(m, prog, execute=None):
    """Execute structured regions using instruction indices mapped from word offsets.

    An optional execute(pc, ins, loops) handles data instructions in place of
    m.step and observes flow instructions before their register-neutral transfer.
    """
    if execute is None:
        def execute(pc, ins, loops):
            if ins.op not in FLOW:
                m.step(ins, loops)

    offsets = {}
    word = 0
    for pc, ins in enumerate(prog):
        offsets[word] = pc
        word += 8 if ins.const is not None else 4
    offsets[word] = len(prog)
    steps_left = 1_000_000

    def target(word, first, limit):
        pc = offsets.get(word)
        if pc is None or not first <= pc <= limit:
            raise Unsupported(f"invalid or non-structured flow target at word {word}")
        return pc

    def region(pc, limit, loops=(), depth=0):
        nonlocal steps_left
        if depth > 64:
            raise Unsupported("flow nesting exceeds reference limit")
        while pc < limit:
            steps_left -= 1
            if steps_left < 0:
                raise Unsupported("flow execution exceeds reference step limit")
            ins = prog[pc]
            execute(pc, ins, loops)
            pc += 1
            if ins.op not in FLOW:
                if ins.end:
                    return True
                continue

            m.ops_used.add(ins.name)
            if ins.name == "CAL":
                raise Unsupported("CAL")
            if ins.end:
                return True
            # RPCS3 uses notEqual for LT|GT (including unordered NaN).
            if ins.exec_lt and ins.exec_gr and not ins.exec_eq:
                taken = any(m.CC[ins.cond_reg][lane] != 0 for lane in ins.cond_swz)
            else:
                taken = any(m.cond(ins))
            if ins.name == "RET":
                if taken:
                    return True
            elif ins.name == "BRK":
                if taken and loops:
                    raise BreakLoop
            else:
                stop = target(ins.w[3], pc, limit)
                if ins.name == "IFE":
                    other = target(bf(ins.w[2], 0, 31), pc, stop)
                    first, last = (pc, other) if taken else (other, stop)
                    if region(first, last, loops, depth + 1):
                        return True
                elif taken and pc < stop:
                    end = bf(ins.w[2], 2, 8)
                    start = bf(ins.w[2], 10, 8)
                    step = max(bf(ins.w[2], 19, 8), 1)
                    try:
                        for counter in range(start, end, step):
                            index = counter if start == 0 and step == 1 else None
                            if region(pc, stop, loops + (index,), depth + 1):
                                return True
                    except BreakLoop:
                        pass
                pc = stop
        return False

    region(0, len(prog))


def run_program(prog, ctrl, inputs, textures, *, alias=None):
    """Returns (color float4 or None if killed, depth or None, ops_used)."""
    m = Machine(inputs, textures, alias=alias)
    try:
        if any(ins.op in FLOW for ins in prog):
            run_flow(m, prog)
        else:
            for ins in prog:
                m.step(ins)
    except Killed:
        return None, None, m.ops_used
    color = m.get(0, 0) if (ctrl & 0x40) else m.get(1, 0)
    depth = m.get(0, 1)[2] if (ctrl & 0x0E) else None
    return list(color), depth, m.ops_used


# --------------------------------------------------------------------------
# job files (shared with fp_harness.cpp)
#
# job.bin:   "FPJ1" u32 nprog u32 ncase
#            textures: 16 units x 4x4 texels x float4                       (16*16*4 f32)
#            inputs:   ncase x 11 float4 (col0 col1 fog tc0..tc7 wposz/w unused)  (ncase*11*4 f32)
#            per program: u32 ctrl, u32 nbytes, bytes[nbytes]
# result.bin "FPR1" u32 nprog u32 ncase, per program: i32 status, ncase x float4 color, ncase x f32 depth
#            status: 0 ok, -1 decompile failed, -2 HLSL compile failed, -3 PSO failed
#            killed pixels keep the clear value (SENTINEL in all four channels)

SENTINEL = -12345.0
TEX_W = TEX_H = 4
NIN = 11


def make_textures(rng):
    tex = []
    for u in range(16):
        t = [[[f32(rng.uniform(-2.0, 2.0)) for _ in range(4)] for _ in range(TEX_W)] for _ in range(TEX_H)]
        tex.append(t)
    return tex


def make_inputs(rng, ncase):
    cases = []
    for c in range(ncase):
        v = []
        for k in range(NIN):
            if k <= 1:     # colours: mostly in range, some out of range to test the read clamp
                v.append([f32(rng.uniform(-0.25, 1.25)) for _ in range(4)])
            elif k == 2:   # fog
                v.append([f32(rng.uniform(-2, 2)) for _ in range(4)])
            elif k < 11:   # tc0..tc7 (k = 3..10): in (0,1) away from texel edges, w near 1 for TXP
                tcv = [f32((rng.randrange(4) + rng.uniform(0.2, 0.8)) / 4.0) for _ in range(2)]
                tcv += [f32(rng.uniform(-3, 3)), f32(rng.uniform(0.9, 1.1))]
                v.append(tcv)
            else:
                v.append([0.0, 0.0, 0.0, 0.0])
        cases.append(v)
    return cases


def case_inputs(case, idx):
    d = {"COL0": case[0], "COL1": case[1], "FOGC": case[2]}
    for t in range(8):
        d[f"TEX{t}"] = case[3 + t]
    d["TEX8"] = d["TEX9"] = [0.0, 0.0, 0.0, 0.0]   # harness VS outputs zero for TEXCOORD8/9
    d["WPOS"] = [idx + 0.5, 0.5, 0.5, 1.0]
    return d


def write_job(path, progs, textures, cases):
    with open(path, "wb") as fh:
        fh.write(b"FPJ1" + struct.pack("<II", len(progs), len(cases)))
        for t in textures:
            for row in t:
                for texel in row:
                    fh.write(struct.pack("<4f", *texel))
        for c in cases:
            for v in c:
                fh.write(struct.pack("<4f", *v))
        for p in progs:
            fh.write(struct.pack("<II", p["ctrl"], len(p["ucode"])) + p["ucode"])


def read_job(path):
    b = open(path, "rb").read()
    assert b[:4] == b"FPJ1"
    nprog, ncase = struct.unpack_from("<II", b, 4)
    off = 12
    textures = []
    for u in range(16):
        t = []
        for y in range(TEX_H):
            row = []
            for x in range(TEX_W):
                row.append(list(struct.unpack_from("<4f", b, off))); off += 16
            t.append(row)
        textures.append(t)
    cases = []
    for c in range(ncase):
        v = []
        for k in range(NIN):
            v.append(list(struct.unpack_from("<4f", b, off))); off += 16
        cases.append(v)
    progs = []
    for p in range(nprog):
        ctrl, n = struct.unpack_from("<II", b, off); off += 8
        progs.append({"ctrl": ctrl, "ucode": b[off:off + n]}); off += n
    return progs, textures, cases


def read_result(path, nprog, ncase):
    b = open(path, "rb").read()
    assert b[:4] == b"FPR1"
    off = 12
    res = []
    for p in range(nprog):
        st, = struct.unpack_from("<i", b, off); off += 4
        cols = [list(struct.unpack_from("<4f", b, off + 16 * i)) for i in range(ncase)]; off += 16 * ncase
        deps = list(struct.unpack_from(f"<{ncase}f", b, off)); off += 4 * ncase
        res.append((st, cols, deps))
    return res


# --------------------------------------------------------------------------
# synthetic programs (stage 1)

def enc_src(rtype, idx=0, fp16=0, swz=(0, 1, 2, 3), neg=0):
    return rtype | (idx << 2) | (fp16 << 8) | (swz[0] << 9) | (swz[1] << 11) | (swz[2] << 13) | (swz[3] << 15) | (neg << 17)


def enc_insn(op, dreg=0, dfp16=0, mask=0xF, attr=0, tex=0, sat=0, dprec=0, end=0, no_dest=0, set_cond=0,
             s0=None, s1=None, s2=None, abs0=0, abs1=0, abs2=0, prec=(0, 0, 0), scale=0,
             exec_bits=0x7, cond_swz=(0, 1, 2, 3), cond_reg=0, cond_mod_reg=0, exp_tex=0, const=None):
    s0 = s0 if s0 is not None else enc_src(0)
    s1 = s1 if s1 is not None else enc_src(0)
    s2 = s2 if s2 is not None else enc_src(0)
    w0 = end | (dreg << 1) | (dfp16 << 7) | (set_cond << 8) | (mask << 9) | (attr << 13) | (tex << 17) \
        | (exp_tex << 21) | (dprec << 22) | ((op & 0x3F) << 24) | (no_dest << 30) | (sat << 31)
    w1 = s0 | (exec_bits << 18) | (cond_swz[0] << 21) | (cond_swz[1] << 23) | (cond_swz[2] << 25) \
        | (cond_swz[3] << 27) | (abs0 << 29) | (cond_mod_reg << 30) | (cond_reg << 31)
    w2 = s1 | (abs1 << 18) | (prec[0] << 19) | (prec[1] << 22) | (prec[2] << 25) | (scale << 28) | (((op >> 6) & 1) << 31)
    w3 = s2 | (abs2 << 18)
    b = b"".join(write_word(x & 0xFFFFFFFF) for x in (w0, w1, w2, w3))
    if has_const((w0, w1, w2, w3)):
        k = const or [0.0, 0.0, 0.0, 0.0]
        b += b"".join(write_word(bits32(x)) for x in k)
    return b


def enc_flow(op, *, else_word=0, end_word=0, start=0, stop=0, step=1, **kwargs):
    """Encode structured flow targets as absolute 32-bit word offsets."""
    src1 = else_word if op == 0x42 else 0
    if op in (0x43, 0x44):
        src1 = (stop << 2) | (start << 10) | (step << 19)
    return enc_insn(op, s1=src1, s2=end_word, **kwargs)


def synth_programs(rng):
    """One-op programs over modifiers. Each loads operands from inputs/constants into
    temps, applies the op, then moves the result to the colour output."""
    progs = []

    def prog(body, desc, ctrl=0x40, outreg_h=False):
        # out: MOV r0 (or h0) <- r5 ; mark END
        mov = enc_insn(0x01, dreg=0, dfp16=1 if outreg_h else 0, s0=enc_src(0, 5), end=1)
        progs.append({"ctrl": ctrl if not outreg_h else (ctrl & ~0x40), "ucode": body + mov, "desc": desc})

    def ld(reg, attr, swz_=(0, 1, 2, 3)):
        return enc_insn(0x01, dreg=reg, attr=attr, s0=enc_src(1, 0, swz=swz_))

    LOADS = ld(1, 4) + ld(2, 5) + ld(3, 6)      # r1=tc0 r2=tc1 r3=tc2
    alu = ["MOV", "MUL", "ADD", "MAD", "DP3", "DP4", "DP2", "DP2A", "DST", "MIN", "MAX", "SLT", "SGE", "SLE",
           "SGT", "SNE", "SEQ", "FRC", "FLR", "RCP", "RSQ", "EX2", "LG2", "COS", "SIN", "LRP", "SFL", "STR",
           "DIV", "DIVSQ", "NRM", "REFL", "PK2", "UP2", "PKB", "UPB", "PK4", "UP4", "PK16", "UP16", "BEM"]
    code = {v: k for k, v in OPNAMES.items()}
    for name in alu:
        op = code[name]
        base = dict(dreg=5, s0=enc_src(0, 1), s1=enc_src(0, 2), s2=enc_src(0, 3))
        prog(LOADS + enc_insn(op, **base), f"{name}")
        prog(LOADS + enc_insn(op, **dict(base, sat=1)), f"{name} sat")
        prog(LOADS + enc_insn(op, **dict(base, s0=enc_src(0, 1, neg=1, swz=(3, 2, 1, 0)), abs1=1)),
             f"{name} neg+swz src0, abs src1")
        prog(LOADS + enc_insn(op, **dict(base, mask=0b0101)), f"{name} mask xz")
        prog(LOADS + enc_insn(op, **dict(base, scale=1)), f"{name} x2")
        prog(LOADS + enc_insn(op, **dict(base, scale=6)), f"{name} /4")
        prog(LOADS + enc_insn(op, **dict(base, prec=(3, 2, 4))), f"{name} src prec fx9/fx12/sat")
        prog(LOADS + enc_insn(op, **dict(base, s1=enc_src(2), const=[f32(rng.uniform(-3, 3)) for _ in range(4)])),
             f"{name} inline const src1")
        prog(LOADS + enc_insn(op, **dict(base, dreg=5, dprec=2)), f"{name} dst prec fx12")
    # fp16 destination + h output
    for name in ("MUL", "ADD", "MAD", "RCP", "EX2"):
        op = code[name]
        prog(LOADS + enc_insn(op, dreg=5, dfp16=1, s0=enc_src(0, 1), s1=enc_src(0, 2), s2=enc_src(0, 3))
             + enc_insn(0x01, dreg=5, s0=enc_src(0, 5, fp16=1)), f"{name} fp16 dest")
    # colour input read clamp
    prog(enc_insn(0x01, dreg=5, attr=1, s0=enc_src(1)), "MOV col0 (read clamp)")
    prog(enc_insn(0x01, dreg=5, attr=2, s0=enc_src(1, swz=(2, 0, 3, 1))), "MOV col1 swz")
    prog(enc_insn(0x01, dreg=5, attr=3, s0=enc_src(1)), "MOV fog")
    # condition codes: SET_CC from tc0 - 0.5, then conditional MOVs
    for eb, nm in ((0b001, "lt"), (0b010, "eq"), (0b100, "gt"), (0b011, "le"), (0b110, "ge"), (0b101, "ne")):
        body = LOADS + enc_insn(0x03, dreg=4, set_cond=1, s0=enc_src(0, 1), s1=enc_src(2), const=[-0.5, -0.5, -0.5, -0.5]) \
            + enc_insn(0x01, dreg=5, s0=enc_src(0, 2)) \
            + enc_insn(0x01, dreg=5, s0=enc_src(0, 3), exec_bits=eb, cond_swz=(1, 0, 3, 2))
        prog(body, f"exec_if {nm} (cc from ADD set_cond, cond swz yxwz)")
    # texture ops
    for unit in (0, 3):
        prog(enc_insn(0x17, dreg=5, attr=4, tex=unit, s0=enc_src(1)), f"TEX unit {unit}")
        prog(enc_insn(0x17, dreg=5, attr=5, tex=unit, s0=enc_src(1), exp_tex=1), f"TEX unit {unit} bx2")
        prog(enc_insn(0x18, dreg=5, attr=6, tex=unit, s0=enc_src(1)), f"TXP unit {unit}")
        prog(enc_insn(0x2F, dreg=5, attr=4, tex=unit, s0=enc_src(1), s1=enc_src(2)), f"TXL unit {unit}")
    # KIL
    prog(LOADS + enc_insn(0x03, dreg=4, set_cond=1, no_dest=0, s0=enc_src(0, 1), s1=enc_src(2), const=[-0.5] * 4)
         + enc_insn(0x12, exec_bits=0b001, cond_swz=(0, 0, 0, 0)) + enc_insn(0x01, dreg=5, s0=enc_src(0, 2)),
         "KIL if cc.x < 0")
    # Each flow fixture writes r5. Offsets include inline literal slots.
    one = enc_insn(0x20, dreg=5)
    zero = enc_insn(0x21, dreg=5)
    add = enc_insn(0x03, dreg=5, s0=enc_src(0, 5), s1=enc_src(2), const=[2.0] * 4)
    for pred, side in ((2, "then"), (4, "else")):
        prog(enc_flow(0x42, else_word=8, end_word=12, exec_bits=pred) + one + zero,
             f"IFE {side} path")
    prog(enc_flow(0x42, else_word=16, end_word=20)
         + enc_flow(0x42, else_word=12, end_word=16, exec_bits=0)
         + zero + one + zero, "IFE nested")
    for op in (0x43, 0x44):
        prog(zero + enc_flow(op, end_word=16, stop=3) + add, f"{OPNAMES[op]} three iterations")
    indexed_add = enc_insn(0x03, dreg=5, s0=enc_src(0, 5), s1=enc_src(1), s2=1 << 30)
    prog(zero + enc_flow(0x43, end_word=12, stop=3) + indexed_add, "LOOP indexed TEX inputs")
    prog(zero + enc_flow(0x43, end_word=28, stop=3) + add
         + enc_flow(0x40) + add, "LOOP with BRK")
    return progs


# --------------------------------------------------------------------------
# compare

def close(a, b, tol_abs, tol_rel):
    if math.isnan(a) and math.isnan(b):
        return True
    if math.isinf(a) or math.isinf(b):
        return a == b
    return abs(a - b) <= tol_abs + tol_rel * abs(b)


def check(dirpath, verbose=False, limit=40, *, passing=None, alias=None, emit=print):
    progs, textures, cases = read_job(os.path.join(dirpath, "job.bin"))
    res = read_result(os.path.join(dirpath, "result.bin"), len(progs), len(cases))
    meta = {}
    mp = os.path.join(dirpath, "meta.txt")
    if os.path.exists(mp):
        for line in open(mp, encoding="utf-8"):
            i, _, d = line.rstrip("\n").partition("\t")
            meta[int(i)] = d
    stats = {"pass": 0, "fail": 0, "unsupported": 0, "harness_error": 0, "nan_only": 0}
    unsup_ops = {}
    fails = []
    for pi, (p, (st, cols, deps)) in enumerate(zip(progs, res)):
        desc = meta.get(pi, f"prog {pi}")
        if st != 0:
            stats["harness_error"] += 1
            fails.append((pi, desc, f"harness status {st}"))
            continue
        try:
            prog, _ = decode(p["ucode"])
        except ValueError as e:
            stats["unsupported"] += 1
            unsup_ops[f"decode: {e}"] = unsup_ops.get(f"decode: {e}", 0) + 1
            continue
        transc = any(i.name in TRANSC for i in prog)
        half = any(i.dfp16 or i.dprec == 1 or any(s.fp16 for s in i.src) for i in prog) or not (p["ctrl"] & 0x40)
        tol_abs, tol_rel = (2e-3 if (transc or half) else 1e-5), (2e-3 if (transc or half) else 1e-5)
        bad, nan_only, unsupported = [], True, None
        for ci, case in enumerate(cases):
            try:
                exp, edepth, _ = run_program(prog, p["ctrl"], case_inputs(case, ci), textures, alias=alias)
            except Unsupported as e:
                unsupported = str(e)
                break
            got = cols[ci]
            if exp is None:
                if not all(g == SENTINEL for g in got):
                    bad.append((ci, "expected KILL", got)); nan_only = False
                continue
            if all(g == SENTINEL for g in got):
                bad.append((ci, f"killed, expected {exp}", got)); nan_only = False
                continue
            for k in range(4):
                if not close(got[k], exp[k], tol_abs, tol_rel):
                    if not (math.isnan(exp[k]) or math.isinf(exp[k])):
                        nan_only = False
                    bad.append((ci, f"comp {'xyzw'[k]} exp {exp[k]!r}", got))
                    break
        if unsupported:
            stats["unsupported"] += 1
            unsup_ops[unsupported] = unsup_ops.get(unsupported, 0) + 1
        elif bad:
            if nan_only:
                stats["nan_only"] += 1
            else:
                stats["fail"] += 1
            fails.append((pi, desc + (" [NaN/Inf only]" if nan_only else ""),
                          f"{len(bad)}/{len(cases)} cases, first: case {bad[0][0]} {bad[0][1]} got {bad[0][2]}"))
        else:
            stats["pass"] += 1
            if passing is not None:
                passing.append(pi)
    emit(f"{dirpath}: {len(progs)} programs x {len(cases)} cases: " + ", ".join(f"{k} {v}" for k, v in stats.items()))
    if unsup_ops:
        emit("unsupported by the reference: " + ", ".join(f"{k} {v}" for k, v in sorted(unsup_ops.items(), key=lambda x: -x[1])))
    for pi, desc, why in fails[:limit]:
        emit(f"  FAIL #{pi} {desc}: {why}")
    if len(fails) > limit:
        emit(f"  ... {len(fails) - limit} more")
    return stats


# --------------------------------------------------------------------------

def split_insns(b: bytes):
    """Raw byte slices of each instruction (with its inline constant)."""
    out, off = [], 0
    while off + 16 <= len(b):
        w = [read_word(b, off + 4 * i) for i in range(4)]
        n = 32 if has_const(w) else 16
        out.append(b[off:off + n])
        off += n
        if w[0] & 1:
            break
    return out


def randomise_constants(ucode: bytes, rng) -> bytes:
    """Replace every inline constant with random values. Shipped ucode carries zero
    placeholders (the game patches buffered constants at run time), which makes most
    programs degenerate (RSQ(0) * 0 ...). Both sides read constants from the ucode."""
    out = bytearray()
    for raw in split_insns(ucode):
        if len(raw) == 32:
            k = [f32(rng.choice((rng.uniform(-2, 2), rng.uniform(0.05, 1.5), float(rng.randint(-2, 3)))))
                 for _ in range(4)]
            raw = raw[:16] + b"".join(write_word(bits32(x)) for x in k)
        out += raw
    return bytes(out)


def truncations(ucode: bytes):
    """For each instruction k: program = insns[0..k] (END cleared) + MOV r0 <- dest(k), END."""
    raws = split_insns(ucode)
    prog, _ = decode(ucode)
    out = []
    for k, ins in enumerate(prog):
        body = b""
        for j in range(k + 1):
            r = bytearray(raws[j])
            w0 = read_word(bytes(r), 0) & ~1
            r[0:4] = write_word(w0)
            body += bytes(r)
        unpack = {"PK2": 0x25, "PKB": 0x28, "PK4": 0x14, "PK16": 0x2A}.get(ins.name)
        if ins.no_dest or ins.name in ("KIL", "NOP", "FENCT", "FENCB"):
            mov = enc_insn(0x01, dreg=0, s0=enc_src(0, 0), end=1)          # just r0 as it is
        elif unpack:
            # a packed word can be a float denormal / NaN pattern: compare it unpacked,
            # so lost bits show up at the PK step instead of at a later consumer
            mov = enc_insn(unpack, dreg=0, s0=enc_src(0, ins.dreg, fp16=ins.dfp16), end=1)
        else:
            mov = enc_insn(0x01, dreg=0, s0=enc_src(0, ins.dreg, fp16=ins.dfp16), end=1)
        out.append(body + mov)
    return out


def cmd_validate(d):
    n = ok = 0
    bad = []
    for f in sorted(os.listdir(d)):
        if not f.endswith(".ucode"):
            continue
        n += 1
        b = open(os.path.join(d, f), "rb").read()
        try:
            prog, size = decode(b)
            unknown = [i.op for i in prog if i.op not in OPNAMES]
            if unknown:
                bad.append(f"{f}: unknown opcodes {unknown}")
            else:
                ok += 1
        except ValueError as e:
            bad.append(f"{f}: {e}")
    print(f"{ok}/{n} programs decode with END and known opcodes")
    for x in bad[:20]:
        print("  " + x)


def disassemble(ins):
    return (f"{ins.name:<6} d={'h' if ins.dfp16 else 'r'}{ins.dreg} mask={''.join('xyzw'[k] for k in range(4) if ins.mask[k])}"
            f" srcT={[x.type for x in ins.src]} attr={ins.attr} tex={ins.tex} sat={ins.sat} scale={ins.scale}"
            + (f" const={ins.const}" if ins.const else ""))


def main():
    global ALIAS
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("synth"); s.add_argument("--out", required=True); s.add_argument("--cases", type=int, default=32)
    s.add_argument("--seed", type=int, default=1)
    c = sub.add_parser("corpus"); c.add_argument("--out", required=True); c.add_argument("--dir", default="out/shaders/fp")
    c.add_argument("--list", help="file with ucode basenames to include, one per line")
    c.add_argument("--cases", type=int, default=32); c.add_argument("--seed", type=int, default=1)
    c.add_argument("--zero-constants", action="store_true", help="keep the shipped (zero) inline constants")
    k = sub.add_parser("check"); k.add_argument("dir"); k.add_argument("--limit", type=int, default=40)
    k.add_argument("--no-alias", action="store_true", help="model r/h as separate files (the backend's model)")
    dcd = sub.add_parser("decode"); dcd.add_argument("file")
    v = sub.add_parser("validate"); v.add_argument("dir", nargs="?", default="out/shaders/fp")
    tb = sub.add_parser("triage-build", help="prefix job for every failing program of a checked dir")
    tb.add_argument("dir"); tb.add_argument("--out", required=True); tb.add_argument("--no-alias", action="store_true")
    tr = sub.add_parser("triage-report", help="group failing programs by their first diverging instruction")
    tr.add_argument("dir"); tr.add_argument("--no-alias", action="store_true")
    bs = sub.add_parser("bisect", help="job of every prefix of one program (localise a mismatch)")
    bs.add_argument("ucode"); bs.add_argument("--out", required=True)
    bs.add_argument("--cases", type=int, default=32); bs.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()

    if a.cmd == "synth":
        rng = random.Random(a.seed)
        os.makedirs(a.out, exist_ok=True)
        progs = synth_programs(rng)
        write_job(os.path.join(a.out, "job.bin"), progs, make_textures(rng), make_inputs(rng, a.cases))
        with open(os.path.join(a.out, "meta.txt"), "w", encoding="utf-8") as fh:
            for i, p in enumerate(progs):
                fh.write(f"{i}\t{p['desc']}\n")
        print(f"{len(progs)} synthetic programs -> {a.out}/job.bin")
    elif a.cmd == "corpus":
        rng = random.Random(a.seed)
        os.makedirs(a.out, exist_ok=True)
        names = [l.strip() for l in open(a.list)] if a.list else sorted(f[:-6] for f in os.listdir(a.dir) if f.endswith(".ucode"))
        progs = []
        for n in names:
            b = open(os.path.join(a.dir, n + ".ucode"), "rb").read()
            # SHADER_CONTROL low byte from the CGB record (+0x1B): 0x40 32-bit exports
            # (never set in Blacklist's corpus), 0x0E depth export, 0x80 pixel kill.
            # Without a .cgb fall back to: r0 export unless the program only writes h0.
            cgb = os.path.join(a.dir, n + ".cgb")
            if os.path.exists(cgb) and os.path.getsize(cgb) > 0x1B:
                # the runtime / bl_shader_precompile (140/140 byte-identical) use only the
                # depth-export bits from the record; 0x40 is never set in this corpus
                ctrl = open(cgb, "rb").read()[0x1B] & 0x4E
            else:
                prog, _ = decode(b)
                w_r0 = any(not i.no_dest and not i.dfp16 and i.dreg == 0 for i in prog)
                w_h0 = any(not i.no_dest and i.dfp16 and i.dreg == 0 for i in prog)
                ctrl = 0x00 if (w_h0 and not w_r0) else 0x40
            if not a.zero_constants:
                b = randomise_constants(b, rng)
            progs.append({"ctrl": ctrl, "ucode": b, "desc": n})
        write_job(os.path.join(a.out, "job.bin"), progs, make_textures(rng), make_inputs(rng, a.cases))
        with open(os.path.join(a.out, "meta.txt"), "w", encoding="utf-8") as fh:
            for i, p in enumerate(progs):
                fh.write(f"{i}\t{p['desc']}\n")
        print(f"{len(progs)} corpus programs -> {a.out}/job.bin")
    elif a.cmd == "check":
        ALIAS = not a.no_alias
        st = check(a.dir, limit=a.limit)
        sys.exit(1 if st["fail"] or st["harness_error"] else 0)
    elif a.cmd == "decode":
        prog, size = decode(open(a.file, "rb").read())
        for i, ins in enumerate(prog):
            print(f"{i:3} {disassemble(ins)}")
    elif a.cmd in ("triage-build", "triage-report"):
        ALIAS = not a.no_alias
        if a.cmd == "triage-build":
            triage_build(a.dir, a.out)
        else:
            triage_report(a.dir)
    elif a.cmd == "bisect":
        rng = random.Random(a.seed)
        os.makedirs(a.out, exist_ok=True)
        ucode = open(a.ucode, "rb").read()
        prog, _ = decode(ucode)
        progs = [{"ctrl": 0x40, "ucode": t} for t in truncations(ucode)]
        write_job(os.path.join(a.out, "job.bin"), progs, make_textures(rng), make_inputs(rng, a.cases))
        with open(os.path.join(a.out, "meta.txt"), "w", encoding="utf-8") as fh:
            for k, ins in enumerate(prog):
                fh.write(f"{k}\tafter insn {k}: {ins.name} -> {'h' if ins.dfp16 else 'r'}{ins.dreg}"
                         f".{''.join('xyzw'[i] for i in range(4) if ins.mask[i])}"
                         f"{' sat' if ins.sat else ''}{' dprec=%d' % ins.dprec if ins.dprec else ''}"
                         f"{' scale=%d' % ins.scale if ins.scale else ''}\n")
        print(f"{len(progs)} prefixes of {a.ucode} -> {a.out}/job.bin (run fp_harness, then check; first FAIL = culprit)")
    elif a.cmd == "validate":
        cmd_validate(a.dir)



# --------------------------------------------------------------------------
# triage: localise every failing program of a checked job in one batch

def failing_programs(dirpath):
    """Indices of programs that FAIL (not NaN-only, not unsupported) in dirpath."""
    progs, textures, cases = read_job(os.path.join(dirpath, "job.bin"))
    res = read_result(os.path.join(dirpath, "result.bin"), len(progs), len(cases))
    bad = []
    for pi, (p, (st, cols, _)) in enumerate(zip(progs, res)):
        if st != 0:
            continue
        try:
            prog, _ = decode(p["ucode"])
        except ValueError:
            continue
        transc = any(i.name in TRANSC for i in prog)
        half = any(i.dfp16 or i.dprec == 1 or any(s.fp16 for s in i.src) for i in prog) or not (p["ctrl"] & 0x40)
        ta = 2e-3 if (transc or half) else 1e-5
        real = False
        try:
            for ci, case in enumerate(cases):
                exp, _, _ = run_program(prog, p["ctrl"], case_inputs(case, ci), textures)
                got = cols[ci]
                if exp is None:
                    if not all(g == SENTINEL for g in got):
                        real = True
                    continue
                if all(g == SENTINEL for g in got):
                    real = True
                    continue
                for k in range(4):
                    if not close(got[k], exp[k], ta, ta) and not (math.isnan(exp[k]) or math.isinf(exp[k])):
                        real = True
            if real:
                bad.append(pi)
        except Unsupported:
            pass
    return bad, progs, textures, cases


def triage_build(src_dir, out_dir):
    bad, progs, textures, cases = failing_programs(src_dir)
    names = {}
    mp = os.path.join(src_dir, "meta.txt")
    if os.path.exists(mp):
        for line in open(mp, encoding="utf-8"):
            i, _, d = line.rstrip("\n").partition("\t")
            names[int(i)] = d
    os.makedirs(out_dir, exist_ok=True)
    jobs, meta = [], []
    for pi in bad:
        ucode = progs[pi]["ucode"]
        prog, _ = decode(ucode)
        for k, t in enumerate(truncations(ucode)):
            jobs.append({"ctrl": 0x40, "ucode": t})
            ins = prog[k]
            meta.append(f"{pi}:{k}\t{names.get(pi, pi)} insn {k} {ins.name}"
                        f" {'h' if ins.dfp16 else 'r'}{ins.dreg}"
                        f"{' sat' if ins.sat else ''}{' dprec=%d' % ins.dprec if ins.dprec else ''}"
                        f"{' srcH' if any(s.fp16 and s.type == 0 for s in ins.src) else ''}"
                        f"{' prec=' + ''.join(str(s.prec) for s in ins.src) if any(s.prec for s in ins.src) else ''}")
    write_job(os.path.join(out_dir, "job.bin"), jobs, textures, cases)
    with open(os.path.join(out_dir, "meta.txt"), "w", encoding="utf-8") as fh:
        for i, m in enumerate(meta):
            fh.write(f"{i}\t{m}\n")
    print(f"{len(bad)} failing programs -> {len(jobs)} prefixes in {out_dir}/job.bin; run fp_harness on it, then `fpref.py triage-report {out_dir}`")


def triage_report(dirpath, limit=30):
    progs, textures, cases = read_job(os.path.join(dirpath, "job.bin"))
    res = read_result(os.path.join(dirpath, "result.bin"), len(progs), len(cases))
    meta = [line.rstrip("\n").split("\t", 2) for line in open(os.path.join(dirpath, "meta.txt"), encoding="utf-8")]
    first = {}
    for (idx, key, desc), p, (st, cols, _) in zip(meta, progs, res):
        prog_id, k = key.split(":")
        if prog_id in first:
            continue
        prog, _ = decode(p["ucode"])
        ta = 2e-3
        bad = False
        try:
            for ci, case in enumerate(cases):
                exp, _, _ = run_program(prog, 0x40, case_inputs(case, ci), textures)
                got = cols[ci]
                if exp is None or all(g == SENTINEL for g in got):
                    bad = bad or ((exp is None) != all(g == SENTINEL for g in got))
                    continue
                if any(not close(got[c], exp[c], ta, ta) and not (math.isnan(exp[c]) or math.isinf(exp[c])) for c in range(4)):
                    bad = True
                    break
        except Unsupported:
            continue
        if bad:
            first[prog_id] = desc
    groups = {}
    for pid, desc in first.items():
        sig = desc.split(" insn ", 1)[1].split(" ", 1)[1]          # op + dest kind + modifiers
        sig = " ".join(x for x in sig.split() if not (x[:1] in "rh" and x[1:].isdigit()))
        groups.setdefault(sig, []).append(desc)
    print(f"{len(first)} programs localised; first diverging instruction, grouped:")
    for sig, ds in sorted(groups.items(), key=lambda x: -len(x[1]))[:limit]:
        print(f"  {len(ds):4}  {sig or '(plain)'}   e.g. {ds[0]}")


if __name__ == "__main__":
    main()
