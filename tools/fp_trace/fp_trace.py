#!/usr/bin/env python3
"""Inspect BLFT v2 fragment-program traces with the fp_check reference."""
import argparse
from dataclasses import dataclass
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile

spec = importlib.util.spec_from_file_location(
    "fpref", Path(__file__).resolve().parents[1] / "fp_check" / "fpref.py")
fpref = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fpref)

MAGIC = 0x54464C42
HEADER = struct.Struct("<9I28x")
INV_HEADER = struct.Struct("<4I")
STEP_HEADER = struct.Struct("<4I")
VEC = struct.Struct("<4f")
WORDS = struct.Struct("<4I")
REGISTERS = tuple(f"{bank}{i}" for bank in "rh" for i in range(48)) + ("cc0", "cc1")
STEP_BYTES = STEP_HEADER.size + len(REGISTERS) * VEC.size
OUTCOME = struct.Struct("<3If")
COLORS_AT = INV_HEADER.size + OUTCOME.size
INPUTS_AT = COLORS_AT + 4 * VEC.size
CONSTANTS_AT = INPUTS_AT + 12 * VEC.size
INV_BYTES = CONSTANTS_AT + 256 * VEC.size
EXPORT_REGS = ((0, 2, 3, 4), (0, 4, 6, 8))
INPUTS = fpref.INPUT_NAMES[:12]
LANES = "xyzw"
NO_WRITE = fpref.FLOW | {0x00, 0x12, 0x3D, 0x3E}
TEXTURES = fpref.TEXOPS | {0x37}
MARKER = re.compile(r"(?m)^[ \t]*BL_TRACE\((\d+),\s*(\d+)\);?[ \t]*$")
BEGIN = re.compile(r"(?m)^[ \t]*// BL_TRACE_BEGIN\((\d+),\s*(\d+)\)[ \t]*$")


@dataclass
class Step:
    index: int
    offset: int
    data: bytes

    def value(self, register):
        return VEC.unpack_from(self.data, VEC.size * register)


@dataclass
class Outcome:
    exported: int
    killed: bool
    colors: tuple
    depth: float | None


@dataclass
class Trace:
    pixel: tuple
    invocations: int
    front: int
    overflow: bool
    inputs: tuple
    constants: tuple
    steps: list
    outcome: Outcome


def read_trace(data, invocation=0):
    if len(data) < HEADER.size:
        raise ValueError("truncated BLFT header")
    magic, version, x, y, count, max_inv, max_steps, step_bytes, stride = HEADER.unpack_from(data)
    if magic != MAGIC or version != 2:
        raise ValueError("expected BLFT version 2")
    total = HEADER.size + max_inv * stride
    if (not max_inv or step_bytes != STEP_BYTES or stride != INV_BYTES + max_steps * STEP_BYTES
            or total > 2**32):
        raise ValueError("invalid BLFT buffer dimensions")
    if len(data) != total:
        raise ValueError(f"BLFT buffer has {len(data)} bytes, expected {total}")
    if invocation is None:
        return [read_trace(data, i) for i in range(min(count, max_inv))]
    if not 0 <= invocation < min(count, max_inv):
        raise ValueError(f"invocation {invocation} absent ({count} attempted, {max_inv} slots)")
    base = HEADER.size + invocation * stride
    n, front, overflow, nconst = INV_HEADER.unpack_from(data, base)
    if (n > max_steps or front not in (0, 1, 0xFFFFFFFF) or overflow not in (0, 1)
            or (overflow and n != max_steps) or nconst > 256):
        raise ValueError("invalid BLFT invocation header")
    exported, killed, has_depth, depth = OUTCOME.unpack_from(data, base + INV_HEADER.size)
    if exported > 15 or killed > 1 or has_depth > 1 or (killed and (exported or has_depth)):
        raise ValueError("invalid BLFT invocation outcome")
    colors = tuple(VEC.unpack_from(data, base + COLORS_AT + 16 * i) for i in range(4))
    outcome = Outcome(exported, bool(killed), colors, depth if has_depth else None)
    inputs = tuple(VEC.unpack_from(data, base + INPUTS_AT + 16 * i) for i in range(12))
    constants = tuple(WORDS.unpack_from(data, base + CONSTANTS_AT + 16 * i) for i in range(nconst))
    steps = []
    for i in range(n):
        at = base + INV_BYTES + i * STEP_BYTES
        index, offset, pad0, pad1 = STEP_HEADER.unpack_from(data, at)
        if pad0 or pad1 or offset % 16:
            raise ValueError(f"invalid BLFT step header at step {i}")
        steps.append(Step(index, offset, data[at + STEP_HEADER.size:at + STEP_BYTES]))
    return Trace((x, y), count, front, bool(overflow), inputs, constants, steps, outcome)


def decode(ucode):
    prog, _ = fpref.decode(ucode)
    offsets = []
    offset = 0
    for ins in prog:
        offsets.append(offset)
        offset += 16 if ins.const is None else 32
    return prog, offsets


def inputs_for(vectors, front):
    inputs = dict(zip(INPUTS, vectors))
    inputs["TEX8"] = inputs["TEX9"] = (0.0,) * 4
    if front != 0xFFFFFFFF:
        inputs["SSA"] = (1.0 if front else -1.0,) * 4
    return inputs


def written_registers(ins):
    if ins.op in NO_WRITE or ins.op not in fpref.OPNAMES:
        return ()
    registers = () if ins.no_dest or ins.dreg >= 48 else (ins.dreg + 48 * ins.dfp16,)
    if ins.set_cond:
        registers += (96 + ins.cond_mod_reg,)
    return registers


def state(machine):
    return [machine.get(0, i) for i in range(48)] + [
        machine.get(1, i) for i in range(48)] + [list(cc) for cc in machine.CC]


def load_fetch(machine, ins, gpu):
    """Import the post-write texture result, leaving masked/predicated lanes alone."""
    machine.ops_used.add(ins.name)
    dest = ins.dreg + 48 * ins.dfp16
    cc = 96 + ins.cond_mod_reg
    if not ins.no_dest and ins.dreg >= 48:
        raise fpref.Unsupported(f"texture destination outside trace: {ins.dreg}")
    for lane, enabled in enumerate(machine.cond(ins)):
        if not enabled or not ins.mask[lane]:
            continue
        if not ins.no_dest:
            machine.set(ins.dfp16, ins.dreg, lane, gpu.value(dest)[lane])
        if ins.set_cond:
            machine.CC[ins.cond_mod_reg][lane] = (
                gpu.value(cc)[lane] if ins.no_dest else machine.get(ins.dfp16, ins.dreg)[lane])


def close(ref, gpu, half=False):
    if ref == gpu:
        return True
    if math.isnan(ref) or math.isnan(gpu):
        return math.isnan(ref) and math.isnan(gpu)
    if not math.isfinite(ref) or not math.isfinite(gpu):
        return False
    if not half:
        return math.isclose(ref, gpu, rel_tol=1e-5, abs_tol=1e-6)

    def ordered(value):
        bits = fpref.f16_bits(value)
        return -(bits & 0x7FFF) if bits & 0x8000 else bits

    return abs(ordered(ref) - ordered(gpu)) <= 1


def export_half(prog, ctrl):
    if ctrl != 0xFFFFFFFF:
        return not (ctrl & 0x40)
    banks = {ins.dfp16 for ins in prog if ins.dreg == 0 and not ins.no_dest and ins.op not in NO_WRITE
             and (ins.exec_lt or ins.exec_eq or ins.exec_gr)}
    return banks == {1}


def reference_outcome(prog, machine, ctrl, killed):
    half = export_half(prog, ctrl)
    regs = EXPORT_REGS[half]
    destinations = {ins.dreg for ins in prog if ins.dfp16 == half and not ins.no_dest
                    and ins.op not in NO_WRITE and (ins.exec_lt or ins.exec_eq or ins.exec_gr)}
    count = 0 if killed else max((t + 1 for t, r in enumerate(regs) if r in destinations), default=1)
    colors = tuple(tuple(machine.get(half, r)) if t < count else (0.0,) * 4
                   for t, r in enumerate(regs))
    depth = fpref.pclamp(machine.get(0, 1)[2], 0, 1) if not killed and ctrl != 0xFFFFFFFF and ctrl & 0x0E else None
    return Outcome((1 << count) - 1, killed, colors, depth)


def compare_outcomes(ref, gpu, half, word_close=None):
    """word_close(target, lane) -> True/False/None compares an fp16 export lane
    through the fp32 word it aliases when that word was written in the r view."""
    if (ref.exported, ref.killed) != (gpu.exported, gpu.killed):
        return f"reference exports=0x{ref.exported:x} killed={ref.killed}, GPU exports=0x{gpu.exported:x} killed={gpu.killed}"

    def lane_close(target, lane, a, b):
        if word_close is not None and (verdict := word_close(target, lane)) is not None:
            return verdict
        return close(a, b, half)

    for i in range(4):
        if ref.exported & (1 << i) and not all(
            lane_close(i, lane, a, b) for lane, (a, b) in enumerate(zip(ref.colors[i], gpu.colors[i]))
        ):
            return f"target {i} reference {ref.colors[i]}, GPU {gpu.colors[i]}"
    if ((ref.depth is None) != (gpu.depth is None)
            or (ref.depth is not None and not close(ref.depth, gpu.depth))):
        return f"depth reference {ref.depth}, GPU {gpu.depth}"
    return None


def show_outcome(i, trace, emit=print):
    out = trace.outcome
    colors = " ".join(f"out[{t}]={rgba}" for t, rgba in enumerate(out.colors))
    emit(f"Invocation {i}: steps={len(trace.steps)} overflow={int(trace.overflow)} "
         f"exported=0x{out.exported:x} killed={int(out.killed)} depth={out.depth} {colors}".rstrip())


def rgba(values):
    parts = values.split(",") if isinstance(values, str) else values
    if not isinstance(parts, (list, tuple)) or len(parts) != 4:
        raise ValueError("expected four RGBA components")
    try:
        return tuple(float(v) for v in parts)
    except (ValueError, TypeError) as exc:
        raise ValueError("expected numeric RGBA components") from exc


def rt_pixels(path, manual):
    meta = path.with_suffix(".meta")
    pixels = {}
    if meta.is_file():
        doc = json.loads(meta.read_text(encoding="utf-8"))
        if not isinstance(doc, dict) or not isinstance(items := doc.get("rt", []), list):
            raise ValueError("expected a .meta object with an rt array")
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get("format"), str):
                raise ValueError("expected a format in each .meta rt entry")
            target = item.get("target")
            if type(target) is not int or not 0 <= target < 4 or target in pixels:
                raise ValueError("invalid or duplicate RT target")
            pixels[target] = item["format"], rgba(item.get("rgba"))
    if manual is not None:
        pixels[0] = pixels.get(0, ("R32G32B32A32_FLOAT", None))[0], rgba(manual)
    return pixels


def format_value(value, bits, kind):
    if kind == "FLOAT":
        if bits == 32:
            return fpref.f32(value)
        if bits == 16:
            return fpref.f16(value)
        # R11G11B10_FLOAT uses unsigned floats with a 5-bit exponent.
        if bits not in (10, 11):
            raise ValueError(f"unsupported {bits}-bit RT float")
        if value <= 0 or not math.isfinite(value):
            return 0.0 if value <= 0 else value
        mantissa = bits - 5
        unit = math.ldexp(1.0, max(-14, math.frexp(value)[1] - 1) - mantissa)
        rounded = round(value / unit) * unit
        return rounded if rounded < 65536 else math.inf
    if math.isnan(value):
        return 0
    if kind == "UNORM":
        return round(min(max(value, 0), 1) * ((1 << bits) - 1))
    if kind == "SNORM":
        return round(min(max(value, -1), 1) * ((1 << (bits - 1)) - 1))
    low = -(1 << (bits - 1)) if kind == "SINT" else 0
    high = (1 << (bits - (kind == "SINT"))) - 1
    return int(min(max(value, low), high))


def matches_rt(outcome, pixels):
    if not pixels or any(not (outcome.exported & (1 << t)) for t in pixels):
        return False
    for target, (format_name, observed) in pixels.items():
        fmt = re.fullmatch(r"((?:[RGBAX]\d+)+)_(FLOAT|UNORM|SNORM|UINT|SINT)(_SRGB)?",
                           format_name.upper().removeprefix("DXGI_FORMAT_"))
        if not fmt:
            raise ValueError(f"unsupported RT format {format_name}")
        for channel, bits in re.findall(r"([RGBA])(\d+)", fmt[1]):
            c = "RGBA".index(channel)
            actual = outcome.colors[target][c]
            actual = 0.0 if math.isnan(actual) else actual
            if fmt[3] and channel != "A":
                actual = 12.92 * actual if actual <= 0.0031308 else 1.055 * actual**(1 / 2.4) - 0.055
            if format_value(actual, int(bits), fmt[2]) != format_value(observed[c], int(bits), fmt[2]):
                return False
    return True


def select_invocation(traces, manual, pixels, emit=print):
    if not traces:
        raise ValueError("no recorded invocations")
    if manual is not None:
        if not 0 <= manual < len(traces):
            raise ValueError(f"invocation {manual} absent")
        index, reason = manual, "--inv"
    else:
        match = next((i for i, t in enumerate(traces) if matches_rt(t.outcome, pixels)), None)
        if match is None:
            index, reason = 0, "fallback, no RT match" if pixels else "fallback, no RT pixel"
        else:
            index, reason = match, "first RT match at target format precision"
    emit(f"Selected invocation {index} ({reason})")
    return traces[index]


def half_slots(reg, lane):
    """The (r word, word lane, 16-bit half) slots behind one register lane.

    In the aliased model h<2k+i> lane c is half (c & 1) of r<k> lane 2i + (c >> 1)."""
    if reg < 48:
        return ((reg, lane, 0), (reg, lane, 1))
    idx = reg - 48
    return (((idx >> 1), (idx & 1) * 2 + (lane >> 1), lane & 1),)


def note_writes(views, ins):
    """Record which view (r = fp32, h = fp16) last wrote each 16-bit half."""
    for reg in written_registers(ins):
        if reg >= 96:
            continue
        for lane, enabled in enumerate(ins.mask):
            if enabled:
                for slot in half_slots(reg, lane):
                    views[slot] = "r" if reg < 48 else "h"


def alias_skips(views):
    """Lanes whose value is the other view's reinterpretation of the same bits.

    A 1-ulp fp32 difference reads as a large fp16 difference in the aliased
    half (and the reverse), so each half is only compared in the view that
    wrote it. Halves never written are zero in both views and stay checked."""
    skip = set()
    for reg in range(96):
        for lane in range(4):
            written = {views.get(slot) for slot in half_slots(reg, lane)} - {None}
            if written and written != {"r" if reg < 48 else "h"}:
                skip.add(4 * reg + lane)
    return skip


def alias_consistent(values, reg, lane):
    """True when the GPU's r and h views of these bits agree.

    Each 16-bit half may differ by one fp16 ulp: the shader packs halves with
    f32tof16, which rounds toward zero on D3D, while an h register that kept
    an unrounded fp32 value (BL_FP_FIX without fp16 rounding) converts here
    to nearest. A desync from a real backend bug is far larger."""
    def r_bits(k, j):
        return fpref.bits32(values[k][j])

    def half_close(half_bits, h_value):
        if math.isnan(h_value):
            return math.isnan(fpref.from_f16_bits(half_bits))
        return close(fpref.from_f16_bits(half_bits), h_value, half=True)

    def denormal_flush(k, j, idx, pair):
        word = fpref.f16_bits(values[48 + idx][pair]) | fpref.f16_bits(values[48 + idx][pair + 1]) << 16
        return word & 0x7F800000 == 0 and r_bits(k, j) & 0x7FFFFFFF == 0

    if reg < 48:
        if reg >= 24:
            return True
        idx, pair = 2 * reg + (lane >> 1), (lane & 1) * 2
        # D3D flushes fp32 denormals: halves that pair into a denormal word
        # read back as a signed zero in the r view.
        if denormal_flush(reg, lane, idx, pair):
            return True
        bits = r_bits(reg, lane)
        return all(half_close((bits >> (16 * i)) & 0xFFFF, values[48 + idx][pair + i]) for i in (0, 1))
    idx = reg - 48
    k, j = idx >> 1, (idx & 1) * 2 + (lane >> 1)
    if denormal_flush(k, j, idx, 2 * (lane >> 1)):
        return True
    return half_close((r_bits(k, j) >> (16 * (lane & 1))) & 0xFFFF, values[reg][lane])


def difference(ins, reference, gpu, skip=frozenset()):
    dest = written_registers(ins)
    priority = {4 * reg + lane for reg in dest for lane, mask in enumerate(ins.mask) if mask}
    remaining = set(range(4 * len(REGISTERS))) - priority
    values = [gpu.value(i) for i in range(len(REGISTERS))]
    for component in sorted(priority) + sorted(remaining):
        reg, lane = divmod(component, 4)
        if component in skip:
            # Compared in the writing view instead; here the GPU's own two
            # views must agree bit for bit (catches a broken r/h alias).
            if not alias_consistent(values, reg, lane):
                return reg, lane
            continue
        if not close(reference[reg][lane], values[reg][lane], 48 <= reg < 96):
            return reg, lane
    return None


def source_values(machine, ins, loops):
    if ins.op in NO_WRITE or ins.name in {"STR", "SFL"}:
        return []
    if ins.name in {"MAD", "DP2A", "LRP", "BEM", "TXD", "TEXBEM", "TXPBEM"}:
        count = 3
    elif ins.name in {"MUL", "ADD", "DP3", "DP4", "DST", "MIN", "MAX", "SLT", "SGE",
                      "SLE", "SGT", "SNE", "SEQ", "POW", "TXL", "TXB", "REFL", "DP2",
                      "DIV", "DIVSQ"}:
        count = 2
    else:
        count = 1
    values = []
    for src in ins.src[:count]:
        try:
            values.append(machine.read_src(ins, src, loops))
        except fpref.Unsupported as exc:
            values.append(f"unavailable ({exc})")
    return values


def texture_coordinates(machine, ins, loops, previous):
    src = ins.src[0]
    register = src.idx + 48 * src.fp16
    if src.type == 0 and src.idx >= 48:
        return "UV unavailable (texture source outside trace)"
    ref = machine.read_src(ins, src, loops)
    raw = (previous.value(register) if previous else (0.0,) * 4) if src.type == 0 else None
    gpu = machine.read_src(ins, src, loops, read_register=lambda *_: raw) if raw is not None else ref

    def uv(v):
        if ins.name in {"TXP", "TXPBEM"}:
            if v[3] == 0:
                return tuple(math.nan if x == 0 else math.copysign(math.inf, x * math.copysign(1, v[3]))
                             for x in v[:2])
            return tuple(fpref.f32(x / v[3]) for x in v[:2])
        return tuple(v[:2])

    ref_uv, gpu_uv = uv(ref), uv(gpu)
    same = all(close(a, b) for a, b in zip(ref_uv, gpu_uv))
    observed = f"{REGISTERS[register]}={raw}" if raw is not None else "captured input or inline constant"
    return f"UV reference {ref_uv}, GPU source {observed}, UV from GPU source {gpu_uv}" + (
        "" if same else " (UV DIFFERS)")


def hlsl_block(text, step, previous):
    key = (str(step.index), str(step.offset))
    marks = {m.groups(): m for m in MARKER.finditer(text)}
    end = marks.get(key)
    if end is None:
        return None
    start = marks.get((str(previous.index), str(previous.offset))) if previous else None
    if start is not None and start.end() < end.start():
        return text[start.end():end.start()].strip()
    begin = next((m for m in BEGIN.finditer(text) if m.groups() == key), None)
    return text[begin.end() if begin else 0:end.start()].strip()


def write_mask(ins, cc):
    always = ins.exec_lt and ins.exec_eq and ins.exec_gr
    unordered = ins.exec_lt and ins.exec_gr and not ins.exec_eq
    mask = ins.mask if any(ins.mask) else (True,) * 4
    selected = cc[ins.cond_reg]
    return tuple(written and (always or (ins.exec_lt and value < 0)
                              or (ins.exec_eq and value == 0) or (ins.exec_gr and value > 0)
                              or (unordered and math.isnan(value)))
                 for written, value in zip(mask, (selected[lane] for lane in ins.cond_swz)))


def first_nonfinite(trace, prog, offsets):
    cc = [(0.0,) * 4] * 2
    for number, step in enumerate(trace.steps):
        if step.index < len(prog) and step.offset == offsets[step.index]:
            ins = prog[step.index]
            mask = write_mask(ins, cc)
            for reg in written_registers(ins):
                for lane, value in enumerate(step.value(reg)):
                    if mask[lane] and not math.isfinite(value):
                        return number, reg, lane, value
        cc = [step.value(96), step.value(97)]
    return None

class EndOfTrace(Exception):
    pass


def replay(trace, ucode, *, ctrl=0, pixels=None, hlsl=None, alias=True, emit=print):
    prog, offsets = decode(ucode)
    inline = [(i, tuple(fpref.read_word(ucode, offsets[i] + 16 + 4 * lane)
                        for lane in range(4))) for i, ins in enumerate(prog) if ins.const is not None]
    if len(trace.constants) != min(256, len(inline)):
        emit(f"Constant count differs (recorded {len(trace.constants)}, inline {len(inline)})")
    if len(inline) > 256:
        emit(f"Capture stores at most 256 of {len(inline)} inline constants")
    for slot, recorded in enumerate(trace.constants):
        if slot >= len(inline):
            emit(f"Constant {slot} has no inline entry, GPU {tuple(hex(x) for x in recorded)}")
        elif recorded != inline[slot][1]:
            i, expected = inline[slot]
            emit(f"Constant {slot} differs at instruction {i}, inline "
                 f"{tuple(hex(x) for x in expected)}, GPU {tuple(hex(x) for x in recorded)}")
    machine = fpref.Machine(inputs_for(trace.inputs, trace.front), None, alias=alias)
    views = {}
    first_bad = None
    path_error = None
    nonfinite = first_nonfinite(trace, prog, offsets)
    nonfinite_ref = None
    fetched = 0
    consumed = 0
    unsupported = None
    stopped = killed = False
    last_cc = None

    def execute(pc, ins, loops):
        nonlocal first_bad, path_error, fetched, consumed, nonfinite_ref, last_cc
        if consumed == len(trace.steps):
            if not trace.overflow:
                path_error = f"GPU ended before reference instruction {pc} at 0x{offsets[pc]:x}"
            raise EndOfTrace
        gpu = trace.steps[consumed]
        if (gpu.index, gpu.offset) != (pc, offsets[pc]):
            path_error = (f"reference instruction {pc} at 0x{offsets[pc]:x}, "
                          f"GPU instruction {gpu.index} at 0x{gpu.offset:x}")
            raise EndOfTrace
        sources = source_values(machine, ins, loops) if first_bad is None else []
        killed = False
        previous = trace.steps[consumed - 1] if consumed else None
        gpu_cc = [previous.value(i) if previous else (0.0,) * 4 for i in (96, 97)]
        writes_cc = (ins.set_cond and 96 + ins.cond_mod_reg in written_registers(ins)
                     and (any(write_mask(ins, machine.CC)) or any(write_mask(ins, gpu_cc))))
        if ins.op in TEXTURES:
            try:
                uv = texture_coordinates(machine, ins, loops, previous)
            except fpref.Unsupported as exc:
                uv = f"UV unavailable ({exc})"
            load_fetch(machine, ins, gpu)
            emit(f"Step {consumed}, instruction {pc} {ins.name} fetched, {uv}")
            fetched += 1
        elif ins.op not in fpref.FLOW:
            try:
                machine.step(ins, loops)
            except fpref.Killed:
                killed = True
        reference = state(machine)
        if alias:
            note_writes(views, ins)
        if writes_cc:
            cc = 96 + ins.cond_mod_reg
            last_cc = (consumed, gpu, REGISTERS[cc], tuple(reference[cc]), gpu.value(cc))
        skip = alias_skips(views) if alias else frozenset()
        if first_bad is None and (diff := difference(ins, reference, gpu, skip)) is not None:
            first_bad = (consumed, diff, sources, reference)
        if nonfinite and consumed == nonfinite[0]:
            nonfinite_ref = reference[nonfinite[1]][nonfinite[2]]
        consumed += 1
        if killed:
            raise fpref.Killed

    try:
        fpref.run_flow(machine, prog, execute)
    except EndOfTrace:
        stopped = True
    except fpref.Killed:
        killed = True
    except fpref.Unsupported as exc:
        unsupported = exc
    if unsupported is None and path_error is None and consumed < len(trace.steps):
        extra = trace.steps[consumed]
        path_error = f"GPU continued at instruction {extra.index} at 0x{extra.offset:x} after the reference ended"
    emit(f"Executed path length {len(trace.steps)} GPU steps, {consumed} matched instruction locations, {fetched} fetched")
    if trace.overflow:
        emit("Trace overflowed. Verdict covers the captured prefix.")
    if first_bad:
        number, (reg, lane), sources, reference = first_bad
        step = trace.steps[number]
        ins = prog[step.index]
        emit(f"First divergence at instruction {step.index}, byte offset 0x{step.offset:x}, step {number}")
        emit(fpref.disassemble(ins))
        for i, source in enumerate(sources):
            emit(f"  src{i} = {source}")
        for dest in dict.fromkeys((*written_registers(ins), reg)):
            for c in range(4):
                marker = " <--" if (dest, c) == (reg, lane) else ""
                emit(f"  {REGISTERS[dest]}.{LANES[c]}  reference {reference[dest][c]!r}"
                     f"  GPU {step.value(dest)[c]!r}{marker}")
        if hlsl is not None:
            block = hlsl_block(hlsl, step, trace.steps[number - 1] if number else None)
            if block:
                emit("HLSL block\n" + block)
    if path_error is not None:
        emit(f"Path difference at step {consumed}, {path_error}")
        if last_cc:
            n, step, name, ref_cc, gpu_cc = last_cc
            emit(f"Last shared CC write at step {n}, instruction {step.index} at 0x{step.offset:x}, "
                 f"{fpref.disassemble(prog[step.index])}, {name} reference {ref_cc}, GPU {gpu_cc}")
        else:
            emit("No shared instruction wrote a condition register")
    if unsupported is not None:
        emit(f"Reference stopped at step {consumed}, {unsupported}")
    if nonfinite:
        number, reg, lane, value = nonfinite
        step = trace.steps[number]
        same = ("unavailable after reference stopped" if nonfinite_ref is None else
                "fetched from GPU" if prog[step.index].op in TEXTURES else
                "yes" if close(nonfinite_ref, value) else "no")
        emit(f"First GPU NaN/Inf at instruction {step.index}, byte offset 0x{step.offset:x}, "
             f"{REGISTERS[reg]}.{LANES[lane]} = {value!r}, reference also produces it = {same}")
    else:
        emit("First GPU NaN/Inf: none")

    export_difference = None
    parity = False
    if not stopped and not trace.overflow and path_error is None and unsupported is None:
        expected = reference_outcome(prog, machine, ctrl, killed)
        half = export_half(prog, ctrl)

        def word_close(target, lane):
            # An fp16 export of halves last written as fp32 exports raw
            # mantissa bits: a 1-ulp fp32 difference can move it a lot.
            if not (alias and half and trace.steps):
                return None
            k, j, _ = half_slots(48 + EXPORT_REGS[1][target], lane)[0]
            if views.get((k, j, 0)) != "r" and views.get((k, j, 1)) != "r":
                return None
            return close(machine.get(0, k)[j], trace.steps[-1].value(k)[j])

        export_difference = compare_outcomes(expected, trace.outcome, half, word_close)
        if export_difference:
            emit(f"Final export differs, {export_difference}")
        elif expected.exported and pixels and not matches_rt(expected, pixels):
            parity = True
            emit("TRACED SHADER DIFFERS FROM UNTRACED")
    if path_error is not None:
        verdict = ("PATH DIFFERS", consumed)
    elif first_bad:
        verdict = ("DIVERGES", trace.steps[first_bad[0]].index)
    elif unsupported is not None:
        raise unsupported
    elif export_difference:
        verdict = ("DIVERGES", trace.steps[-1].index if trace.steps else 0)
    elif trace.overflow:
        # Only the captured prefix was compared: never call it a full MATCH.
        verdict = ("PREFIX MATCH (trace overflowed)", None)
    else:
        verdict = ("TRACED SHADER DIFFERS FROM UNTRACED" if parity else "MATCH", None)
    if not parity or verdict[1] is not None:
        emit(verdict[0] if verdict[1] is None else f"{verdict[0]} at {verdict[1]}")
    return verdict


def job_program(path):
    job = path.with_name("job.bin")
    index = re.fullmatch(r"trace_(\d+)\.bin", path.name)
    if index and job.is_file():
        programs, _, _ = fpref.read_job(job)
        i = int(index[1])
        if i < len(programs):
            return programs[i]
    return {}


def dump_ucode(path):
    sidecar = path.with_suffix(".ucode")
    return sidecar.read_bytes() if sidecar.is_file() else job_program(path).get("ucode")


def control_word(path):
    sidecar = path.with_suffix(".ctrl")
    return int(sidecar.read_text(encoding="utf-8").strip(), 0) if sidecar.is_file() else job_program(path).get("ctrl", 0)


def dump(trace, registers, ucode=None, emit=print):
    emit(f"Pixel {trace.pixel}, {trace.invocations} invocation(s), {len(trace.steps)} steps, overflow={trace.overflow}")
    prog, offsets = decode(ucode) if ucode is not None else ([], [])
    previous = bytes(STEP_BYTES - STEP_HEADER.size)
    cc = [(0.0,) * 4] * 2
    for n, step in enumerate(trace.steps):
        indices = registers
        if indices is None:
            changed = [i for i in range(len(REGISTERS))
                       if step.data[16 * i:16 * (i + 1)] != previous[16 * i:16 * (i + 1)]]
            if step.index < len(prog) and step.offset == offsets[step.index]:
                ins = prog[step.index]
                encoded = written_registers(ins) if any(write_mask(ins, cc)) else ()
                indices = sorted(set(changed).union(encoded))
            else:
                indices = changed
        values = " ".join(f"{REGISTERS[i]}={step.value(i)}" for i in indices)
        emit(f"{n:4}  instruction {step.index} @ 0x{step.offset:04x}  {values}".rstrip())
        previous = step.data
        cc = [step.value(96), step.value(97)]

def synth(ucode, *, ctrl=0, max_steps=1024, inputs=None, fetch=(0.25, 0.5, 0.75, 1.0)):
    """Build one invocation in the wire format, using a solid texture for every unit."""
    prog, offsets = decode(ucode)
    inputs = inputs or ((0.5, 0.5, 0.5, 1.0),) + ((0.0,) * 4,) * 11
    stride = INV_BYTES + max_steps * STEP_BYTES
    if not 0 <= max_steps or HEADER.size + stride > 2**32:
        raise ValueError("invalid max_steps")
    data = bytearray(HEADER.size + stride)
    HEADER.pack_into(data, 0, MAGIC, 2, int(inputs[0][0]), int(inputs[0][1]), 1,
                     1, max_steps, STEP_BYTES, stride)
    if len(inputs) != len(INPUTS):
        raise ValueError("expected 12 input vectors")
    for i, vec in enumerate(inputs):
        VEC.pack_into(data, HEADER.size + INPUTS_AT + 16 * i, *vec)
    inputs = tuple(VEC.unpack_from(data, HEADER.size + INPUTS_AT + 16 * i) for i in range(12))
    constants = [ucode[offset + 16:offset + 32] for ins, offset in zip(prog, offsets) if ins.const is not None]
    constants = constants[:256]
    for slot, raw in enumerate(constants):
        WORDS.pack_into(data, HEADER.size + CONSTANTS_AT + 16 * slot,
                        *(fpref.read_word(raw, lane * 4) for lane in range(4)))
    machine = fpref.Machine(inputs_for(inputs, 0xFFFFFFFF), [[[fetch]]] * 16, alias=True)
    count, overflow, killed = 0, False, False

    def execute(pc, ins, loops):
        nonlocal count, overflow, killed
        if ins.op not in fpref.FLOW:
            try:
                machine.step(ins, loops)
            except fpref.Killed:
                killed = True
        if count == max_steps:
            overflow = True
        else:
            at = HEADER.size + INV_BYTES + count * STEP_BYTES
            STEP_HEADER.pack_into(data, at, pc, offsets[pc], 0, 0)
            for i, vec in enumerate(state(machine)):
                VEC.pack_into(data, at + STEP_HEADER.size + 16 * i, *vec)
            count += 1
        if killed:
            raise fpref.Killed

    try:
        fpref.run_flow(machine, prog, execute)
    except fpref.Killed:
        pass
    out = reference_outcome(prog, machine, ctrl, killed)
    INV_HEADER.pack_into(data, HEADER.size, count, 0xFFFFFFFF, overflow, len(constants))
    OUTCOME.pack_into(data, HEADER.size + INV_HEADER.size, out.exported, out.killed,
                      out.depth is not None, 0.0 if out.depth is None else out.depth)
    for i, color in enumerate(out.colors):
        VEC.pack_into(data, HEADER.size + COLORS_AT + 16 * i, *color)
    return data


def gpu_check(harness, jobdir, count, case, alias):
    """Run the output checker first, then compare clean and mutated trace jobs."""
    progs, textures, cases = fpref.read_job(jobdir / "job.bin")
    if count <= 0 or not 0 <= case < len(cases):
        raise ValueError("positive --count and a valid job --case required")
    env = dict(os.environ, BL_FP_FIX="15")
    harness = str(harness.resolve())

    def run(directory, *options):
        result = subprocess.run([harness, str(directory), *options], env=env,
                                capture_output=True, text=True)
        if result.returncode:
            raise ValueError(f"harness exited {result.returncode} "
                             f"{result.stdout.strip()} {result.stderr.strip()}")

    with tempfile.TemporaryDirectory(prefix="bl-fp-trace-") as scratch:
        root = Path(scratch)
        baseline = root / "baseline"
        baseline.mkdir()
        fpref.write_job(baseline / "job.bin", progs, textures, cases)
        run(baseline)
        untraced = fpref.read_result(baseline / "result.bin", len(progs), len(cases))
        passing = []
        fpref.check(baseline, passing=passing, alias=alias, emit=lambda *_: None)
        chosen = passing[:count]
        if not chosen:
            print(f"GPU self-check: 0/{count} eligible, 0 clean MATCH, 0 mutation detections")
            return 1

        variants = [root / name for name in ("clean", "mutated")]
        for directory in variants:
            directory.mkdir()
            fpref.write_job(directory / "job.bin", [progs[i] for i in chosen], textures, cases)
            opts = ("--mutate",) if directory == variants[1] else ()
            run(directory, "--trace", f"{case},0", "--hlsl-dir", str(directory), *opts)

        clean_ok, mutate_ok, inactive, errors = 0, 0, 0, 0
        for i, original in enumerate(chosen):
            try:
                clean, changed = [read_trace((d / f"trace_{i}.bin").read_bytes()) for d in variants]
                normal, mutated = [(d / f"{i}.hlsl").read_text(encoding="utf-8") for d in variants]
                expected = mutation_index(normal, mutated)
                program = progs[original]
                args = {"ctrl": program["ctrl"], "alias": alias, "emit": lambda *_: None}
                rt = {0: ("R32G32B32A32_FLOAT", untraced[original][1][case])}
                clean_result = replay(clean, program["ucode"], pixels=rt, **args)
                mutant_result = replay(changed, program["ucode"], **args)
                clean_ok += clean_result == ("MATCH", None) and not clean.overflow and bool(clean.steps)
                mutate_ok += (expected is not None and mutant_result == ("DIVERGES", expected)
                              and not changed.overflow)
                inactive += expected is None or mutant_result == ("MATCH", None)
                if clean_result != ("MATCH", None) or clean.overflow or not clean.steps:
                    print(f"GPU self-check program {original} clean: {clean_result}, "
                          f"{len(clean.steps)} steps, overflow={clean.overflow}", file=sys.stderr)
                if expected is None or mutant_result != ("DIVERGES", expected) or changed.overflow:
                    print(f"GPU self-check program {original} mutated: {mutant_result}, "
                          f"expected divergence at {expected}, overflow={changed.overflow}", file=sys.stderr)
            except (OSError, ValueError, fpref.Unsupported) as exc:
                print(f"GPU self-check program {original}: {exc}", file=sys.stderr)
                errors += 1
        print(f"GPU self-check: {len(chosen)}/{count} eligible, {clean_ok} clean MATCH, "
              f"{mutate_ok} divergences at mutation, {inactive} inactive mutations, {errors} errors")
        return int(clean_ok != count or mutate_ok != count)


def mutation_index(normal, mutated):
    if normal == mutated:
        return None
    position = next((i for i, (a, b) in enumerate(zip(normal, mutated)) if a != b), None)
    if position is None:
        return None
    current = None
    for begin in BEGIN.finditer(normal, 0, position):
        current = begin
    return int(current[1]) if current else None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    play = commands.add_parser("replay")
    play.add_argument("trace", type=Path)
    play.add_argument("ucode", type=Path)
    play.add_argument("--ctrl", type=lambda x: int(x, 0), help="override the recorded job or .ctrl control word")
    play.add_argument("--rt", help="override the target 0 pixel with r,g,b,a")
    play.add_argument("--hlsl", type=Path)
    play.add_argument("--inv", type=int)
    play.add_argument("--no-alias", action="store_true", help="compare separate r/h register files")
    view = commands.add_parser("dump")
    view.add_argument("trace", type=Path)
    view.add_argument("--inv", type=int, default=0)
    view.add_argument("--regs", help="comma-separated register names, for example h0,r3,cc0")
    make = commands.add_parser("synth")
    make.add_argument("ucode", type=Path)
    make.add_argument("trace", type=Path)
    make.add_argument("--max-steps", type=int, default=1024)
    make.add_argument("--ctrl", type=lambda x: int(x, 0), default=0)
    verify = commands.add_parser("gpu-check", help="run WARP on output-checker passes and their mutations")
    verify.add_argument("harness", type=Path)
    verify.add_argument("jobdir", type=Path)
    verify.add_argument("--count", type=int, default=10)
    verify.add_argument("--case", type=int, default=0)
    verify.add_argument("--no-alias", action="store_true")
    args = parser.parse_args()

    try:
        if args.command == "gpu-check":
            return gpu_check(args.harness, args.jobdir, args.count, args.case, not args.no_alias)
        if args.command == "synth":
            args.trace.write_bytes(synth(args.ucode.read_bytes(), ctrl=args.ctrl, max_steps=args.max_steps))
        else:
            traces = read_trace(args.trace.read_bytes(), invocation=None)
            for i, trace in enumerate(traces):
                show_outcome(i, trace)
            if args.command == "dump":
                regs = [REGISTERS.index(r.strip()) for r in args.regs.split(",")] if args.regs else None
                dump(select_invocation(traces, args.inv, {}),
                     regs, ucode=dump_ucode(args.trace) if regs is None else None)
            else:
                pixels = rt_pixels(args.trace, args.rt)
                trace = select_invocation(traces, args.inv, pixels)
                ctrl = control_word(args.trace) if args.ctrl is None else args.ctrl
                hlsl = args.hlsl.read_text(encoding="utf-8") if args.hlsl else None
                verdict, _ = replay(trace, args.ucode.read_bytes(), ctrl=ctrl, pixels=pixels,
                                    hlsl=hlsl, alias=not args.no_alias)
                return int(verdict != "MATCH")
    except (OSError, ValueError, fpref.Unsupported) as exc:
        print(f"fp_trace: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
