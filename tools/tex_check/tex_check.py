# tools/tex_check/tex_check.py
"""Inspect base-level RSX texture dumps offline."""

import argparse
import csv
import math
from dataclasses import dataclass
from pathlib import Path
import re
import struct
import sys


FORMATS = {0x81: "B8", 0x85: "A8R8G8B8", 0x86: "DXT1",
           0x87: "DXT3", 0x88: "DXT5"}
FOURCC = {name.encode(): fmt for fmt, name in FORMATS.items() if name.startswith("DXT")}
CHUNK_BYTES = {0x81: 1, 0x85: 4, 0x86: 8, 0x87: 16, 0x88: 16}
IDENTITY = 0xAAE4
SEAM_LIMIT = 1.6
COHERENCE_LIMIT = 0.90
VERDICTS = ("ZERO", "PARTIAL", "FLAT", "NOISY", "GRAINY", "OK")
# NOISY vs GRAINY: both have no block-to-block structure (coh >= 0.90). Real fine-grain textures
# (rock detail, dither/noise maps) keep seam near 1 (0.99-1.15 in fb_run93); garbage read as
# DXT shows its block edges (random DXT1 1.55, DXT5 2.05). Raw formats have no blocks, so random
# raw bytes also land in GRAINY.
GRAIN_SEAM = 1.3
# hypo: below this max-min RGB range the seam score is quantisation noise (fb_run93 0x078C1500,
# a flat 123-132 normal map, "won" a 16-bit swap).
FLAT_RANGE = 24


def channel_range(rgba):
    return max(max(rgba[c::4]) - min(rgba[c::4]) for c in range(3)) if rgba else 0
DUMP_NAME = re.compile(r"([0-9a-f]{8})_f(\d+)_(\d+)\.(dds|bin)", re.I)
# BLACKLIST_TEX_DUMP_AT=<frame>: every texture bound in that frame, once per offset+format.
BOUND_NAME = re.compile(r"bound_([0-9a-f]{8})_([0-9a-f]{2})\.(dds|bin)", re.I)
BOUND_FRAME = -1
SIZE = re.compile(r"(\d+)[xX](\d+)")
BINDING = re.compile(r"(\d+):(\d+):([\da-f]+):([\da-f]+):(\d+)[xX](\d+)", re.I)
BINDING_REMAP = re.compile(r"rm(\d+)=([\da-f]+)", re.I)


@dataclass(frozen=True)
class Texture:
    fmt: int
    width: int
    height: int
    data: bytes

    @property
    def block_grid(self):
        return (self.width + 3) // 4, (self.height + 3) // 4

    @property
    def chunk_size(self):
        return CHUNK_BYTES[self.fmt]

    @property
    def expected_bytes(self):
        columns, rows = self.block_grid if self.fmt in FOURCC.values() else (
            self.width, self.height)
        return columns * rows * self.chunk_size


# Decoding and remap

def rgb565(value):
    r, g, b = value >> 11, (value >> 5) & 63, value & 31
    return (r << 3 | r >> 2, g << 2 | g >> 4, b << 3 | b >> 2)


def decode_block(block, fmt):
    """Return the 16 RGBA texels of one BC block in row-major order."""
    color_offset = 0 if fmt == 0x86 else 8
    c0, c1, indices = struct.unpack_from("<HHI", block, color_offset)
    first, second = rgb565(c0), rgb565(c1)
    colors = [first + (255,), second + (255,)]
    if fmt == 0x86 and c0 <= c1:
        colors.extend((tuple((a + b) // 2 for a, b in zip(first, second)) + (255,),
                       (0, 0, 0, 0)))
    else:
        colors.extend(tuple((weight * a + (3 - weight) * b) // 3
                            for a, b in zip(first, second)) + (255,)
                      for weight in (2, 1))
    texels = [colors[(indices >> (2 * i)) & 3] for i in range(16)]
    if fmt == 0x86:
        return texels
    if fmt == 0x87:
        bits = int.from_bytes(block[:8], "little")
        alphas = [((bits >> (4 * i)) & 15) * 17 for i in range(16)]
    else:
        a0, a1 = block[:2]
        divisor = 7 if a0 > a1 else 5
        palette = [a0, a1] + [
            ((divisor - i) * a0 + i * a1) // divisor for i in range(1, divisor)]
        if divisor == 5:
            palette.extend((0, 255))
        bits = int.from_bytes(block[2:8], "little")
        alphas = [palette[(bits >> (3 * i)) & 7] for i in range(16)]
    return [pixel[:3] + (alpha,) for pixel, alpha in zip(texels, alphas)]


def remap_fields(remap):
    return [((remap >> (2 * i)) & 3, (remap >> (8 + 2 * i)) & 3)
            for i in range(4)]


def apply_remap(rgba, remap):
    argb = rgba[3:] + rgba[:3]
    a, r, g, b = [0 if op == 0 else 255 if op == 1 else argb[source]
                  for source, op in remap_fields(remap)]
    return r, g, b, a


def remap_words(remap):
    channels = "ARGB"
    return " ".join(f"{out}<-{('0', '1', channels[source], channels[source])[op]}"
                    for out, (source, op) in zip(channels, remap_fields(remap)))


def power_of_two(n):
    return n > 0 and n & (n - 1) == 0


def morton_index(x, y, width, height):
    shared = min(width, height).bit_length() - 1
    index = 0
    for bit in range(shared):
        index |= ((x >> bit) & 1) << (2 * bit)
        index |= ((y >> bit) & 1) << (2 * bit + 1)
    major = x if width > height else y
    return index | ((major >> shared) << (2 * shared))


def available_blocks(texture, row_padding):
    columns, rows = texture.block_grid
    complete, tail = divmod(len(texture.data) // texture.chunk_size, columns + row_padding)
    return min(columns * rows, complete * columns + min(tail, columns))


def decode(texture, *, morton=False, row_padding=0):
    """Return packed RGBA, padding missing trailing BC blocks with black."""
    w, h, data = texture.width, texture.height, texture.data
    rgba = bytearray(w * h * 4)
    if texture.fmt not in FOURCC.values():
        step = texture.chunk_size
        if morton and not all(map(power_of_two, (w, h))):
            raise ValueError("swizzled dimensions must be powers of two")
        for y in range(h):
            for x in range(w):
                dest = y * w + x
                src = (morton_index(x, y, w, h) if morton else dest) * step
                if step == 1:
                    pixel = bytes((data[src],)) * 4
                else:
                    pixel = data[src + 1:src + 4] + data[src:src + 1]
                rgba[dest * 4:dest * 4 + 4] = pixel
        return rgba

    columns, rows = texture.block_grid
    if morton and not all(map(power_of_two, (columns, rows))):
        raise ValueError("Morton block grid dimensions must be powers of two")
    step = texture.chunk_size
    available = available_blocks(texture, row_padding)
    for index in range(available):
        by, bx = divmod(index, columns)
        src = (morton_index(bx, by, columns, rows) if morton else
               by * (columns + row_padding) + bx)
        pixels = decode_block(data[src * step:(src + 1) * step], texture.fmt)
        x, y = bx * 4, by * 4
        span = min(4, w - x)
        for row in range(min(4, h - y)):
            dest = ((y + row) * w + x) * 4
            rgba[dest:dest + span * 4] = bytes(
                component for pixel in pixels[row * 4:row * 4 + span]
                for component in pixel)
    return rgba


# Scoring and image output

def pixel_luma(rgba):
    return [77 * r + 150 * g + 29 * b for r, g, b in
            zip(rgba[0::4], rgba[1::4], rgba[2::4])]


def seam(rgba, width, height, valid_blocks=None):
    """Return border mean / interior mean, or None when no ratio is measurable."""
    return seam_from_luma(pixel_luma(rgba), width, height, valid_blocks)


def seam_from_luma(luma, width, height, valid_blocks=None):
    border = inside = border_count = inside_count = 0
    columns = (width + 3) // 4
    for y in range(height):
        start = y * width
        for x in range(width):
            block = (y // 4) * columns + x // 4
            if valid_blocks is not None and block >= valid_blocks:
                break
            pos = start + x
            value = luma[pos]
            if x:
                delta = abs(value - luma[pos - 1])
                if x % 4:
                    inside += delta
                    inside_count += 1
                else:
                    border += delta
                    border_count += 1
            if y:
                delta = abs(value - luma[pos - width])
                if y % 4:
                    inside += delta
                    inside_count += 1
                else:
                    border += delta
                    border_count += 1
    if not inside:
        return float("inf") if border else None
    if not border_count:
        return None
    return (border * inside_count) / (inside * border_count)


def coherence(rgba, w, h):
    """Return nearby block contrast divided by deterministic far-pair contrast."""
    return coherence_from_luma(pixel_luma(rgba), w, h)


def coherence_from_luma(luma, w, h, valid_blocks=None):
    columns = (w + 3) // 4
    count = columns * ((h + 3) // 4) if valid_blocks is None else valid_blocks
    means = []
    for index in range(count):
        by, bx = divmod(index, columns)
        y, x = by * 4, bx * 4
        rows, span = min(4, h - y), min(4, w - x)
        total = 0
        for row in range(y, y + rows):
            start = row * w + x
            total += sum(luma[start:start + span])
        means.append(total / (rows * span))

    half = count // 2
    far = sum(abs(value - means[(i * 7919 + half) % count])
              for i, value in enumerate(means))
    if not far:
        return None

    near = near_count = 0
    for i, value in enumerate(means):
        if i + 1 < count and (i + 1) % columns:
            near += abs(value - means[i + 1])
            near_count += 1
        if i + columns < count:
            near += abs(value - means[i + columns])
            near_count += 1
    return near / near_count / (far / count) if near_count else None


def score_text(score):
    return "flat" if score is None else f"{score:.3f}"


def swap_words(data, word_size):
    swapped = bytearray(data)
    end = len(data) // word_size * word_size
    for i in range(word_size):
        swapped[i:end:word_size] = data[word_size - i - 1:end:word_size]
    return bytes(swapped)


@dataclass(frozen=True)
class Hypothesis:
    name: str
    score: float | None
    blocks: int
    coh: float | None
    width: int
    height: int


def score_key(result):
    return float("inf") if result.score is None else result.score


def rank_hypotheses(texture):
    """Return ranked candidates, accepted candidate, and its packed RGBA."""
    w, h, data = texture.width, texture.height, texture.data
    columns, rows = texture.block_grid
    count = columns * rows
    compressed = texture.fmt in FOURCC.values()
    candidates = [("as stored" if compressed else "linear", texture, False, 0)]
    if compressed:
        for word in (2, 4):
            candidates.append((f"swap {word * 8}-bit words",
                               Texture(texture.fmt, w, h, swap_words(data, word)), False, 0))
        for fmt in FOURCC.values():
            if fmt != texture.fmt and len(data) >= CHUNK_BYTES[fmt]:
                candidates.append((f"read as {FORMATS[fmt]}",
                                   Texture(fmt, w, h, data), False, 0))
        for label, width, height, expected_columns, even in (
                ("half-width block grid", w // 2, h * 2, columns // 2,
                 w % 2 == 0 and columns % 2 == 0),
                ("double-width block grid", w * 2, h // 2, columns * 2, h % 2 == 0)):
            if even and min(width, height) > 0:
                candidate = Texture(texture.fmt, width, height, data)
                grid_width, grid_height = candidate.block_grid
                if (grid_width == expected_columns and grid_width * grid_height == count and
                        len(data) >= candidate.expected_bytes):
                    candidates.append((label, candidate, False, 0))
        if rows > 1 and len(data) // texture.chunk_size > columns + 1:
            candidates.append(("row padding +1 block", texture, False, 1))
        grid = columns, rows
    else:
        grid = w, h
    if len(data) >= texture.expected_bytes and all(map(power_of_two, grid)):
        candidates.append(("Morton blocks" if compressed else "swizzled",
                           texture, True, 0))

    ranked = []
    for name, candidate, morton, row_padding in candidates:
        blocks = available_blocks(candidate, row_padding) if compressed else count
        rgba = decode(candidate, morton=morton, row_padding=row_padding)
        luma = pixel_luma(rgba)
        width, height = candidate.width, candidate.height
        valid = blocks if blocks < count else None
        score = seam_from_luma(luma, width, height, valid)
        coh = coherence_from_luma(luma, width, height, valid)
        result = Hypothesis(name, score, blocks, coh, width, height)
        if not ranked:
            baseline = accepted = result
            accepted_pixels = rgba
            too_flat = channel_range(rgba) < FLAT_RANGE
        elif (not too_flat and score is not None and baseline.score is not None and
              score < SEAM_LIMIT and score <= 0.75 * baseline.score and
              score < score_key(accepted)):
            accepted, accepted_pixels = result, rgba
        ranked.append(result)
    return sorted(ranked, key=score_key), accepted, accepted_pixels


def write_images(path, rgba, width, height, alpha=False):
    rgb = bytearray(width * height * 3)
    for channel in range(3):
        rgb[channel::3] = rgba[channel::4]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(f"P6\n{width} {height}\n255\n".encode() + rgb)
    if alpha:
        path.with_name(path.stem + "_a.pgm").write_bytes(
            f"P5\n{width} {height}\n255\n".encode() + rgba[3::4])


def compressed_blocks(texture):
    step = texture.chunk_size
    return [texture.data[i:i + step] for i in range(0, len(texture.data), step)]


def spatial_blocks(texture, rgba):
    w, h = texture.width, texture.height
    step = texture.chunk_size
    for y in range(0, h, 4):
        for x in range(0, w, 4):
            offsets = [j * w + i for j in range(y, min(y + 4, h))
                       for i in range(x, min(x + 4, w))]
            yield (b"".join(texture.data[i * step:(i + 1) * step] for i in offsets),
                   [rgba[i * 4:i * 4 + 4] for i in offsets])


def scan_texture(texture, remap):
    line, rgba, _ = scan_statistics(texture, remap)
    return line, rgba


def storage_zero_flags(texture):
    """All-zero flag per stored chunk in memory order (a BC block, or 16 raw texels)."""
    step = texture.chunk_size * (1 if texture.fmt in FOURCC.values() else 16)
    data = texture.data
    zero = bytes(step)
    return [data[i:i + step] == zero[:len(data) - i] for i in range(0, len(data), step)]


def scan_statistics(texture, remap):
    rgba = decode(texture)
    w, h = texture.width, texture.height
    compressed = texture.fmt in FOURCC.values()
    columns, rows = texture.block_grid
    if compressed:
        blocks = ((block, decode_block(block, texture.fmt))
                  for block in compressed_blocks(texture))
    else:
        blocks = spatial_blocks(texture, rgba)
    zero_count = constant_count = 0
    first = last = None
    zero_bytes = bytes(texture.chunk_size if compressed else texture.chunk_size * 16)
    for i, (block, pixels) in enumerate(blocks):
        if block == zero_bytes[:len(block)]:
            zero_count += 1
        else:
            last = i // columns
            if first is None:
                first = last
        constant_count += all(pixel == pixels[0] for pixel in pixels)
    count = columns * rows
    zero = zero_count / count
    luma = pixel_luma(rgba)
    score = seam_from_luma(luma, w, h)
    details = ""
    if not compressed:
        if all(map(power_of_two, (w, h))):
            swizzled_rgba = decode(texture, morton=True)
            swizzled_luma = pixel_luma(swizzled_rgba)
            swizzled = seam_from_luma(swizzled_luma, w, h)
            linear_key = 0 if score is None else score
            swizzled_key = 0 if swizzled is None else swizzled
            smoother = ("swizzled" if swizzled_key < linear_key else
                        "linear" if linear_key < swizzled_key else "tie")
            details += f" swizzled_seam={score_text(swizzled)} smoother={smoother}"
            if smoother == "swizzled":
                # Judge (and write) the texture in the layout that explains it: a Morton-stored
                # mask read linearly looks like scattered zero rows and noise (fb_run93 unit 12).
                rgba, luma = swizzled_rgba, swizzled_luma
        else:
            details += " smoother=linear (swizzled unavailable)"
    coh = coherence_from_luma(luma, w, h)
    # Data that has not been streamed in yet is a zero run at the start or end of the buffer.
    # Zero blocks elsewhere are usually real black (DXT) or empty mask areas, so they only show
    # up in zero_blk%, not in the verdict.
    flags = storage_zero_flags(texture)
    head = next((i for i, z in enumerate(flags) if not z), len(flags))
    tail = next((i for i, z in enumerate(reversed(flags)) if not z), len(flags))
    edge = max(head, tail) / max(len(flags), 1)
    if zero >= 0.95:
        verdict = "ZERO"
    elif edge >= 0.05:
        verdict = "PARTIAL"
        details += (f" zero_head%={100 * head / len(flags):.2f}"
                    f" zero_tail%={100 * tail / len(flags):.2f}")
        if compressed:
            details += f" nonzero_rows={first}-{last}"
    elif coh is None:
        verdict = "FLAT"
    elif channel_range(rgba) < FLAT_RANGE:
        verdict = "FLAT"  # near-constant: coherence and seam measure quantisation noise
    elif coh >= COHERENCE_LIMIT:
        verdict = "GRAINY" if score is not None and score < GRAIN_SEAM else "NOISY"
    else:
        verdict = "OK"

    actual_remap = IDENTITY if remap is None else remap
    sources = (3, 0, 1, 2)
    channels = []
    for source, op in remap_fields(actual_remap):
        if op < 2:
            channels.append(bytes((op * 255,)) * (w * h))
        else:
            channels.append(rgba[sources[source]::4])
    alpha, red, green, blue = channels
    dark = sum(r < 8 and g < 8 and b < 8 for r, g, b in zip(red, green, blue))
    size = w * h
    stats = " ".join(
        f"{channel}={min(values)}/{sum(values) / size:.2f}/{max(values)}"
        f"/{values.count(0) / size:.4f}"
        for channel, values in zip("RGBA", (red, green, blue, alpha)))
    line = (f"zero_blk%={100 * zero:.2f} const_blk%={100 * constant_count / count:.2f}"
            f" dark%={100 * dark / size:.2f} alpha0%={100 * alpha.count(0) / size:.2f}"
            f" seam={score_text(score)} coh={score_text(coh)}"
            f" verdict={verdict}{details} {stats}")
    return line, rgba, verdict


def compare(texture_a, texture_b):
    if (texture_a.fmt, texture_a.width, texture_a.height) != (
            texture_b.fmt, texture_b.width, texture_b.height):
        raise ValueError("dump formats and dimensions must match")
    if len(texture_a.data) != len(texture_b.data):
        raise ValueError("dump data lengths must match")
    if texture_a.fmt in FOURCC.values():
        a, b = map(compressed_blocks, (texture_a, texture_b))
    else:
        a, b = ([block for block, _ in spatial_blocks(texture, decode(texture))]
                for texture in (texture_a, texture_b))
    changed = [i for i, (old, new) in enumerate(zip(a, b)) if old != new]
    up = down = 0
    for i in changed:
        old_zero, new_zero = not any(a[i]), not any(b[i])
        up += old_zero and not new_zero
        down += new_zero and not old_zero
    columns, _ = texture_a.block_grid
    rows = (f"{changed[0] // columns}-{changed[-1] // columns}" if changed else "-")
    pattern = "unchanged"
    if changed:
        pattern = "band" if changed[-1] - changed[0] + 1 == len(changed) else "scattered"
    return (f"differing_blk%={100 * len(changed) / len(a):.2f} rows={rows}"
            f" zero_to_nonzero={up} nonzero_to_zero={down} pattern={pattern}")


# Dump, log, and draw input

def dimensions(value):
    match = SIZE.fullmatch(value)
    if not match or min(map(int, match.groups())) < 1:
        raise ValueError(f"invalid dimensions {value!r}")
    return tuple(map(int, match.groups()))


def read_log(path):
    by_frame = {}
    if path is None:
        return by_frame
    with path.open(encoding="utf-8", errors="replace") as lines:
        for line in lines:
            if "[tex-watch]" not in line:
                continue
            line = line.split("[tex-watch]", 1)[1]
            address = re.search(r"(?i)\b\d+:0x([\da-f]+)\b", line)
            if not address:
                continue
            fields = dict(re.findall(r"\b(\w+)=([^\s]+)", line))
            size = re.search(r"(?<![\w=])\d+[xX]\d+(?!\w)", line)
            if size:
                fields["size"] = size[0]
            frame = fields.get("frame", "")
            key = int(address[1], 16), int(frame) if frame.isdecimal() else None
            by_frame.setdefault(key, {}).update(fields)
    return by_frame


def dump_id(path):
    """(offset, frame, seq); bound_<OFF>_<FMT> dumps get frame BOUND_FRAME and seq = format."""
    match = DUMP_NAME.fullmatch(path.name)
    if match:
        return int(match[1], 16), int(match[2]), int(match[3])
    match = BOUND_NAME.fullmatch(path.name)
    if match:
        return int(match[1], 16), BOUND_FRAME, int(match[2], 16)
    return None


def bound_format(path):
    match = BOUND_NAME.fullmatch(path.name)
    return int(match[2], 16) if match else None


def dumps(directory):
    return sorted((path for path in directory.iterdir() if path.is_file() and dump_id(path)),
                  key=lambda path: (dump_id(path), path.name))


def dump_metadata(path, log):
    offset, frame, _ = dump_id(path) or (None, None, None)
    metadata = log.get((offset, None), {}) | log.get((offset, frame), {})
    fmt = bound_format(path)
    if fmt is not None:
        metadata = metadata | {"fmt": f"{fmt:X}"}
    return metadata


def read_texture(path, metadata=None, fmt=None, size=None, *, allow_bc_mismatch=False):
    data = path.read_bytes()
    if path.suffix.lower() == ".dds":
        if (len(data) < 128 or data[:4] != b"DDS " or
                struct.unpack_from("<I", data, 4)[0] != 124 or data[84:88] not in FOURCC):
            raise ValueError(f"{path.name}: invalid or unsupported DDS header")
        height, width = struct.unpack_from("<II", data, 12)
        texture = Texture(FOURCC[data[84:88]], width, height, data[128:])
    elif path.suffix.lower() == ".bin":
        metadata = metadata or {}
        fmt = fmt if fmt is not None else int(metadata.get("fmt", "0"), 16)
        size = size if size is not None else metadata.get("size")
        if size is None and fmt in CHUNK_BYTES and bound_format(path) is not None:
            side = math.isqrt(len(data) // CHUNK_BYTES[fmt])
            if side * side * CHUNK_BYTES[fmt] == len(data):
                size = f"{side}x{side}"  # bound dumps carry no size: assume square
        if fmt not in (0x81, 0x85) or size is None:
            raise ValueError(f"{path.name}: raw dump needs B8 or A8R8G8B8 format and size")
        texture = Texture(fmt, *dimensions(size), data)
    else:
        raise ValueError(f"{path.name}: expected a .dds or .bin file")
    length_ok = len(texture.data) == texture.expected_bytes
    if allow_bc_mismatch and texture.fmt in FOURCC.values():
        length_ok = len(texture.data) >= texture.chunk_size
    if min(texture.width, texture.height) < 1 or not length_ok:
        raise ValueError(f"{path.name}: expected {texture.expected_bytes} base-level bytes,"
                         f" got {len(texture.data)}")
    return texture


def scan_dump(path, metadata, out=None):
    offset, frame, seq = dump_id(path)
    remap = int(metadata["remap"], 16) if "remap" in metadata else None
    texture = read_texture(path, metadata)
    line, rgba, verdict = scan_statistics(texture, remap)
    if out is not None:
        write_images(out / (path.stem + ".ppm"), rgba, texture.width, texture.height, alpha=True)
    remap_label = f"0x{remap:04X}" if remap is not None else "unknown"
    where = "bound" if frame == BOUND_FRAME else f"frame={frame} seq={seq}"
    return (f"offset=0x{offset:08X} {where} fmt=0x{texture.fmt:02X}"
            f" {texture.width}x{texture.height} remap={remap_label} {line}"), verdict


def parse_bindings(value):
    units = {}
    remaps = {}
    for token in (value or "").split():
        binding = BINDING.fullmatch(token)
        if binding:
            unit, _, offset, fmt, w, h = binding.groups()
            units[int(unit)] = (int(offset, 16), int(fmt, 16), int(w), int(h))
        remap = BINDING_REMAP.fullmatch(token)
        if remap:
            remaps[int(remap[1])] = int(remap[2], 16)
    return [(unit, *units[unit], remaps.get(unit)) for unit in sorted(units)]


def draw_rows(path, draw, pso, verts):
    frames = set()
    with path.open(newline="", encoding="utf-8-sig") as stream:
        for row in csv.DictReader(stream):
            if draw is not None:
                if (row.get("draw") or "").strip() == str(draw):
                    yield row
                continue
            frame = row.get("frame") or ""
            if (frame not in frames and (row.get("pso_key") or "").lower().startswith(pso.lower())
                    and (verts is None or (row.get("verts") or "").strip() == str(verts))):
                frames.add(frame)
                yield row


# Command line

def command_scan(args):
    log = read_log(args.log)
    status = 0
    counts = dict.fromkeys(VERDICTS, 0)
    offsets = {verdict: set() for verdict in ("ZERO", "PARTIAL", "NOISY")}
    for path in dumps(args.directory):
        try:
            line, verdict = scan_dump(path, dump_metadata(path, log), args.out)
        except (ValueError, OSError) as error:
            print(error_message(error), file=sys.stderr)
            status = 2
            continue
        print(line)
        counts[verdict] += 1
        if verdict in offsets:
            offsets[verdict].add(dump_id(path)[0])
    totals = " ".join(f"{verdict}={count}" for verdict, count in counts.items())
    flagged = " ".join(
        f"{verdict}_offsets=" + (",".join(f"0x{offset:08X}" for offset in sorted(values)) or "-")
        for verdict, values in offsets.items())
    print(f"summary {totals} {flagged}")
    return status


def command_hypo(args):
    texture = read_texture(args.file, fmt=args.fmt, size=args.size, allow_bc_mismatch=True)
    ranked, accepted, rgba = rank_hypotheses(texture)
    baseline = next(result for result in ranked if result.name in ("as stored", "linear"))
    for result in ranked:
        print(f"{result.name}: seam={score_text(result.score)} coh={score_text(result.coh)}"
              f" blocks={result.blocks} {result.width}x{result.height}")
    best = ranked[0]
    print(f"as-stored seam={score_text(baseline.score)}"
          f" best={best.name} seam={score_text(best.score)}")
    spread = channel_range(decode(texture))
    if spread < FLAT_RANGE:
        print(f"too flat to judge layout (RGB range {spread} < {FLAT_RANGE})")
    elif accepted == baseline:
        print("as-stored is the best explanation")
    else:
        print(f"winner={accepted.name}")
    if args.out is not None:
        write_images(args.out, rgba, accepted.width, accepted.height, alpha=True)


def command_diff(args):
    left, right = dump_id(args.file_a), dump_id(args.file_b)
    if left and right and left[0] != right[0]:
        raise ValueError("dump offsets must match")
    log = read_log(args.log)
    a, b = [read_texture(path, dump_metadata(path, log), args.fmt, args.size)
            for path in (args.file_a, args.file_b)]
    print(compare(a, b))


def command_draw(args):
    if args.draw is not None and args.verts is not None:
        raise ValueError("--verts requires --pso")
    log = read_log(args.log)
    by_offset = {}
    if args.dumps is not None:
        for path in dumps(args.dumps):
            by_offset.setdefault(dump_id(path)[0], []).append(path)
    cache = {}
    for row in draw_rows(args.csv, args.draw, args.pso, args.verts):
        print(f"draw={row.get('draw') or '?'} frame={row.get('frame') or '?'}"
              f" pso={row.get('pso_key') or '?'} verts={row.get('verts') or '?'}"
              f" surf={row.get('surf') or '?'}")
        for unit, offset, fmt, w, h, remap in parse_bindings(row.get("tex")):
            fmt_label = FORMATS.get(fmt, f"0x{fmt:02X}")
            mapping = remap_words(remap) if remap is not None else "remap=unknown"
            print(f"unit={unit} offset=0x{offset:08X} fmt={fmt_label} {w}x{h} {mapping}")
            paths = [path for path in by_offset.get(offset, ())
                     if bound_format(path) in (None, fmt)]
            if not paths:
                print("  no dump")
            for path in paths:
                metadata = {"fmt": f"{fmt:X}", "size": f"{w}x{h}"}
                if remap is not None:
                    metadata["remap"] = f"{remap:X}"
                metadata.update(dump_metadata(path, log))
                key = path, tuple(sorted(metadata.items()))
                if key not in cache:
                    cache[key], _ = scan_dump(path, metadata)
                print(f"  {cache[key]}")


def error_message(error):
    return "error: " + " ".join(str(error).splitlines())


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, f"error: {message}\n")


def add_raw_options(parser):
    parser.add_argument("--fmt", type=lambda value: int(value, 16))
    parser.add_argument("--size", metavar="WxH")


def main(argv=None):
    parser = Parser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    scan = commands.add_parser("scan")
    scan.add_argument("directory", type=Path)
    scan.add_argument("--log", type=Path)
    scan.add_argument("--out", type=Path, default=Path("tex_check_out"))
    hypo = commands.add_parser("hypo")
    hypo.add_argument("file", type=Path)
    hypo.add_argument("--out", type=Path)
    add_raw_options(hypo)
    diff = commands.add_parser("diff")
    diff.add_argument("file_a", type=Path)
    diff.add_argument("file_b", type=Path)
    diff.add_argument("--log", type=Path)
    add_raw_options(diff)
    draw = commands.add_parser("draw")
    draw.add_argument("csv", type=Path)
    selection = draw.add_mutually_exclusive_group(required=True)
    selection.add_argument("--draw", type=int)
    selection.add_argument("--pso")
    draw.add_argument("--verts", type=int)
    draw.add_argument("--dumps", type=Path)
    draw.add_argument("--log", type=Path)
    args = parser.parse_args(argv)
    try:
        return {"scan": command_scan, "hypo": command_hypo,
                "diff": command_diff, "draw": command_draw}[args.command](args) or 0
    except (ValueError, OSError, csv.Error) as error:
        parser.exit(2, error_message(error) + "\n")


if __name__ == "__main__":
    sys.exit(main())