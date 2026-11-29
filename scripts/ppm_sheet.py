#!/usr/bin/env python3
"""CLI utility for inspecting and converting P6 PPM frame dumps from PS3 static recompilation.

Usage:
    python3 scripts/ppm_sheet.py png IN.ppm [-o OUT.png] [--scale N]
    python3 scripts/ppm_sheet.py sheet DIR -o OUT.png [--every K] [--first A] [--last B] [--cols C] [--thumb W] [--glob PATTERN]
    python3 scripts/ppm_sheet.py stats DIR [--glob PATTERN]
    python3 scripts/ppm_sheet.py motion DIR [--glob P] [--freeze-thr T] [--freeze-min N] [--cut-thr C] [--json OUT]

Subcommands:
    png     Convert a single P6 PPM image to a standard RGB PNG (filter type 0),
            with optional integer box-filter downscaling (--scale N).
    sheet   Stream matching PPM frames from a directory sorted by frame number
            (first integer following 'f' or 'frame_' in the filename), downscale
            via area averaging, render a contact sheet grid with 2px dark-grey
            gutters, and stamp each frame number beneath its thumbnail using a
            2x-scaled 3x5 bitmap font.
    stats   Analyze matching PPM frames (subsampling every 4th pixel of every 4th
            row), printing per-frame luma and black-pixel metrics followed by a
            summary of total frames, black frames, and first/last non-black frames.
    motion  Detect frozen non-black runs, black runs, resolution/size changes,
            and scene cuts across consecutive frames on the 1-in-4 sampling
            grid while keeping only two sampled frames in memory at a time.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import struct
import sys
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

# 3x5 bitmap glyphs for digits '0'-'9', stored as 5 rows of 3-bit integers.
FONT_3X5: dict[str, tuple[int, int, int, int, int]] = {
    "0": (0b111, 0b101, 0b101, 0b101, 0b111),
    "1": (0b010, 0b110, 0b010, 0b010, 0b111),
    "2": (0b111, 0b001, 0b111, 0b100, 0b111),
    "3": (0b111, 0b001, 0b111, 0b001, 0b111),
    "4": (0b101, 0b101, 0b111, 0b001, 0b001),
    "5": (0b111, 0b100, 0b111, 0b001, 0b111),
    "6": (0b111, 0b100, 0b111, 0b101, 0b111),
    "7": (0b111, 0b001, 0b001, 0b001, 0b001),
    "8": (0b111, 0b101, 0b111, 0b101, 0b111),
    "9": (0b111, 0b101, 0b111, 0b001, 0b111),
}

FRAME_RE = re.compile(r"(?:^|[_.-])(?:f|frame_)([0-9]+)(?=$|[_.-])", re.IGNORECASE)


class PPMError(ValueError):
    """Raised when a file is not a valid P6 PPM image with maxval 255."""


def extract_frame_number(path: Path) -> int:
    """Extract the first frame integer from filenames like f0001260.ppm or frame_000030.ppm."""
    match = FRAME_RE.search(path.name)
    if not match:
        raise PPMError(f"Filename does not contain a frame number: {path.name}")
    return int(match.group(1))


def _read_header_tokens(fp: BinaryIO, count: int) -> tuple[list[bytes], bytes]:
    """Read `count` whitespace-delimited tokens from a PPM header, skipping `#` comments."""
    tokens: list[bytes] = []
    current = bytearray()

    while len(tokens) < count:
        ch = fp.read(1)
        if not ch:
            raise PPMError("Unexpected EOF while parsing PPM header.")
        if ch == b"#":
            if current:
                tokens.append(bytes(current))
                current.clear()
            while True:
                c = fp.read(1)
                if not c or c in (b"\n", b"\r"):
                    break
            ch = c
        elif ch in (b" ", b"\t", b"\n", b"\r", b"\x0b", b"\x0c"):
            if current:
                tokens.append(bytes(current))
                current.clear()
        else:
            current.extend(ch)

    if not ch:
        raise PPMError("Missing raster separator after maxval.")
    return tokens, ch


def read_ppm(path: str | Path) -> tuple[int, int, bytes]:
    """Read a binary PPM (P6, maxval 255) file and return (width, height, rgb_bytes)."""
    path = Path(path)
    try:
        with path.open("rb") as fp:
            tokens, separator = _read_header_tokens(fp, 4)
            magic, w_tok, h_tok, maxval_tok = tokens
            if magic != b"P6":
                raise PPMError(f"{path}: Unsupported PPM magic {magic!r}; expected b'P6'.")
            try:
                if not all(token.isdigit() for token in (w_tok, h_tok, maxval_tok)):
                    raise ValueError
                width = int(w_tok)
                height = int(h_tok)
                maxval = int(maxval_tok)
            except ValueError as exc:
                raise PPMError(f"{path}: Invalid integer in PPM header.") from exc

            if width <= 0 or height <= 0:
                raise PPMError(f"{path}: Invalid image dimensions {width}x{height}.")
            if maxval != 255:
                raise PPMError(f"{path}: Unsupported maxval {maxval}; expected 255.")

            expected_bytes = width * height * 3
            remaining = os.fstat(fp.fileno()).st_size - fp.tell()
            # A lone CR is legal. Keep a leading LF pixel when the file
            # already has exactly one raster after that CR.
            if separator == b"\r" and remaining > expected_bytes and fp.peek(1)[:1] == b"\n":
                fp.read(1)
                remaining -= 1
            if remaining < expected_bytes:
                raise PPMError(f"{path}: Truncated pixel data ({remaining} of {expected_bytes} bytes).")
            payload = fp.read(expected_bytes)
            if len(payload) != expected_bytes:
                raise PPMError(
                    f"{path}: Truncated pixel data (got {len(payload)} bytes, expected {expected_bytes})."
                )
            return width, height, payload
    except OSError as exc:
        raise PPMError(f"Failed to read {path}: {exc}") from exc


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    """Pack a single PNG chunk with length, type, data, and CRC-32."""
    crc = zlib.crc32(chunk_type)
    crc = zlib.crc32(data, crc) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def encode_png_rgb(width: int, height: int, rgb: bytes | bytearray | memoryview) -> bytes:
    """Encode raw 8-bit RGB rows into a valid PNG byte stream using filter type 0."""
    if not (0 < width < 2**31 and 0 < height < 2**31):
        raise PPMError(f"Invalid PNG dimensions {width}x{height}.")
    row_stride = width * 3
    if len(rgb) != height * row_stride:
        raise ValueError(f"RGB buffer size {len(rgb)} does not match {width}x{height}x3.")

    view = memoryview(rgb)
    row = bytearray(1 + row_stride)
    compressor = zlib.compressobj(level=6)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    chunks = [b"\x89PNG\r\n\x1a\n", _png_chunk(b"IHDR", ihdr)]
    for offset in range(0, len(view), row_stride):
        row[1:] = view[offset:offset + row_stride]
        compressed = compressor.compress(row)
        if compressed:
            chunks.append(_png_chunk(b"IDAT", compressed))
    chunks.append(_png_chunk(b"IDAT", compressor.flush()))
    chunks.append(_png_chunk(b"IEND", b""))
    return b"".join(chunks)


def downscale_box_integer(width: int, height: int, rgb: bytes, scale: int) -> tuple[int, int, bytes]:
    """Downscale an RGB buffer by an integer factor `scale` via NxN block averaging."""
    if scale < 1:
        raise PPMError(f"--scale must be >= 1, got {scale}.")
    if scale == 1:
        return width, height, rgb

    out_w = (width + scale - 1) // scale
    out_h = (height + scale - 1) // scale

    out = bytearray(out_w * out_h * 3)
    in_stride = width * 3

    for oy in range(out_h):
        sy0 = oy * scale
        block_h = min(scale, height - sy0)
        out_row_off = oy * out_w * 3
        for ox in range(out_w):
            sx0 = ox * scale
            block_w = min(scale, width - sx0)
            block_area = block_w * block_h
            half_area = block_area // 2
            r_sum = 0
            g_sum = 0
            b_sum = 0
            for dy in range(block_h):
                row_off = (sy0 + dy) * in_stride + sx0 * 3
                for dx in range(block_w):
                    px_off = row_off + dx * 3
                    r_sum += rgb[px_off]
                    g_sum += rgb[px_off + 1]
                    b_sum += rgb[px_off + 2]
            dst = out_row_off + ox * 3
            out[dst] = (r_sum + half_area) // block_area
            out[dst + 1] = (g_sum + half_area) // block_area
            out[dst + 2] = (b_sum + half_area) // block_area

    return out_w, out_h, bytes(out)


def downscale_area(width: int, height: int, rgb: bytes, target_w: int,
                   max_h: int | None = None) -> tuple[int, int, bytes]:
    """Downscale (or copy) an RGB image to `target_w` preserving aspect ratio via area averaging."""
    if target_w <= 0:
        raise PPMError(f"--thumb must be > 0, got {target_w}.")
    target_h = max(1, round(height * (target_w / width)))
    if max_h is not None and target_h > max_h:
        target_w = max(1, max_h * width // height)
        target_h = min(max_h, max(1, round(height * (target_w / width))))
    if (target_w, target_h) == (width, height):
        return width, height, rgb
    if target_w >= width and target_h >= height:
        out = bytearray(target_w * target_h * 3)
        for oy in range(target_h):
            sy = min(height - 1, int(oy * height / target_h))
            for ox in range(target_w):
                sx = min(width - 1, int(ox * width / target_w))
                src = (sy * width + sx) * 3
                dst = (oy * target_w + ox) * 3
                out[dst : dst + 3] = rgb[src : src + 3]
        return target_w, target_h, bytes(out)

    if width % target_w == height % target_h == 0 and width // target_w == height // target_h:
        return downscale_box_integer(width, height, rgb, width // target_w)
    out = bytearray(target_w * target_h * 3)
    in_stride = width * 3

    x_spans: list[tuple[int, int, list[tuple[int, float]]]] = []
    scale_x = width / target_w
    for ox in range(target_w):
        x0 = ox * scale_x
        x1 = (ox + 1) * scale_x
        ix0 = int(math.floor(x0))
        ix1 = min(width, int(math.ceil(x1)))
        weights: list[tuple[int, float]] = []
        for ix in range(ix0, ix1):
            overlap = min(x1, ix + 1.0) - max(x0, float(ix))
            if overlap > 0.0:
                weights.append((ix * 3, overlap))
        x_spans.append((ix0, ix1, weights))

    scale_y = height / target_h
    for oy in range(target_h):
        y0 = oy * scale_y
        y1 = (oy + 1) * scale_y
        iy0 = int(math.floor(y0))
        iy1 = min(height, int(math.ceil(y1)))
        y_weights: list[tuple[int, float]] = []
        for iy in range(iy0, iy1):
            overlap = min(y1, iy + 1.0) - max(y0, float(iy))
            if overlap > 0.0:
                y_weights.append((iy * in_stride, overlap))

        out_row_off = oy * target_w * 3
        for ox, (_, _, x_weights) in enumerate(x_spans):
            r_acc = 0.0
            g_acc = 0.0
            b_acc = 0.0
            w_total = 0.0
            for row_off, wy in y_weights:
                for col_off, wx in x_weights:
                    w = wx * wy
                    px = row_off + col_off
                    r_acc += rgb[px] * w
                    g_acc += rgb[px + 1] * w
                    b_acc += rgb[px + 2] * w
                    w_total += w
            dst = out_row_off + ox * 3
            if w_total > 0.0:
                out[dst] = min(255, int(r_acc / w_total + 0.5))
                out[dst + 1] = min(255, int(g_acc / w_total + 0.5))
                out[dst + 2] = min(255, int(b_acc / w_total + 0.5))

    return target_w, target_h, bytes(out)


def draw_label_on_canvas(
    canvas: bytearray,
    canvas_w: int,
    canvas_h: int,
    x0: int,
    y0: int,
    strip_w: int,
    strip_h: int,
    text: str,
    scale: int = 2,
) -> None:
    """Fill a black strip at (x0, y0, strip_w, strip_h) and draw white 3x5 digits at `scale`."""
    for dy in range(strip_h):
        yy = y0 + dy
        if yy < 0 or yy >= canvas_h:
            continue
        row_start = (yy * canvas_w + x0) * 3
        row_end = row_start + strip_w * 3
        canvas[row_start:row_end] = b"\x00" * (strip_w * 3)

    glyph_w = 3 * scale
    glyph_h = 5 * scale
    spacing = 1 * scale
    pad_x = 2 * scale
    pad_y = max(0, (strip_h - glyph_h) // 2)

    cursor_x = x0 + pad_x
    for ch in text:
        glyph = FONT_3X5.get(ch)
        if glyph is None:
            continue
        if cursor_x + glyph_w > x0 + strip_w:
            break
        for gy, row_bits in enumerate(glyph):
            for gx in range(3):
                if row_bits & (1 << (2 - gx)):
                    for sy in range(scale):
                        py = y0 + pad_y + gy * scale + sy
                        if py < 0 or py >= canvas_h:
                            continue
                        for sx in range(scale):
                            px = cursor_x + gx * scale + sx
                            if px < 0 or px >= canvas_w:
                                continue
                            idx = (py * canvas_w + px) * 3
                            canvas[idx] = 255
                            canvas[idx + 1] = 255
                            canvas[idx + 2] = 255
        cursor_x += glyph_w + spacing


def collect_sorted_frames(directory: Path, pattern: str) -> list[tuple[int, Path]]:
    """Find matching PPM files in `directory` and sort them numerically by frame number."""
    if not directory.is_dir():
        raise PPMError(f"Directory does not exist: {directory}")

    matched: list[tuple[int, Path]] = []
    for path in directory.glob(pattern):
        if path.is_file():
            frame_num = extract_frame_number(path)
            matched.append((frame_num, path))

    matched.sort(key=lambda item: (item[0], item[1].name))
    return matched


def cmd_png(args: argparse.Namespace) -> int:
    in_path = Path(args.input)
    out_path = Path(args.output) if args.output else in_path.with_suffix(".png")

    width, height, rgb = read_ppm(in_path)
    width, height, rgb = downscale_box_integer(width, height, rgb, args.scale)
    png_bytes = encode_png_rgb(width, height, rgb)

    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(png_bytes)
    except OSError as exc:
        raise PPMError(f"Failed to write {out_path}: {exc}") from exc

    return 0


def cmd_sheet(args: argparse.Namespace) -> int:
    if args.every < 1:
        raise PPMError(f"--every must be >= 1, got {args.every}.")
    if args.cols < 1:
        raise PPMError(f"--cols must be >= 1, got {args.cols}.")
    if args.thumb < 1:
        raise PPMError(f"--thumb must be >= 1, got {args.thumb}.")
    if args.first is not None and args.last is not None and args.first > args.last:
        raise PPMError(f"--first ({args.first}) cannot be greater than --last ({args.last}).")

    frames = collect_sorted_frames(Path(args.dir), args.glob)
    if args.first is not None:
        frames = [(f, p) for f, p in frames if f >= args.first]
    if args.last is not None:
        frames = [(f, p) for f, p in frames if f <= args.last]
    frames = frames[:: args.every]

    if not frames:
        raise PPMError("No matching PPM frames found for contact sheet.")

    first = read_ppm(frames[0][1])
    first_w, first_h = first[:2]
    thumb_w = args.thumb
    thumb_h = max(1, round(first_h * (thumb_w / first_w)))

    font_scale = 2
    label_h = 5 * font_scale + 4
    gutter = 2
    gutter_rgb = bytes((32, 32, 32))

    total = len(frames)
    cols = min(args.cols, total)
    rows = math.ceil(total / cols)

    cell_w = thumb_w
    cell_h = thumb_h + label_h
    canvas_w = cols * cell_w + (cols - 1) * gutter
    canvas_h = rows * cell_h + (rows - 1) * gutter

    canvas = bytearray(gutter_rgb * (canvas_w * canvas_h))

    for idx, (frame_num, path) in enumerate(frames):
        w, h, rgb = first if idx == 0 else read_ppm(path)
        first = None
        tw, th, thumb_rgb = downscale_area(w, h, rgb, thumb_w, thumb_h)
        del rgb

        row = idx // cols
        col = idx % cols
        cell_x = col * (cell_w + gutter)
        cell_y = row * (cell_h + gutter)

        copy_w = min(tw, thumb_w)
        copy_h = min(th, thumb_h)
        for y in range(copy_h):
            src_off = y * tw * 3
            dst_off = ((cell_y + y) * canvas_w + cell_x) * 3
            canvas[dst_off : dst_off + copy_w * 3] = thumb_rgb[src_off : src_off + copy_w * 3]

        draw_label_on_canvas(
            canvas=canvas,
            canvas_w=canvas_w,
            canvas_h=canvas_h,
            x0=cell_x,
            y0=cell_y + thumb_h,
            strip_w=thumb_w,
            strip_h=label_h,
            text=str(frame_num),
            scale=font_scale,
        )

    png_bytes = encode_png_rgb(canvas_w, canvas_h, canvas)
    out_path = Path(args.output)
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(png_bytes)
    except OSError as exc:
        raise PPMError(f"Failed to write {out_path}: {exc}") from exc

    return 0


def analyze_frame_fast(width: int, height: int, rgb: bytes) -> tuple[float, float, bool]:
    """Sample every 4th pixel of every 4th row; return (mean_luma, black_fraction, is_black)."""
    luma_sum = 0.0
    black_count = 0
    sample_count = 0
    stride = width * 3

    for y in range(0, height, 4):
        row_off = y * stride
        for x in range(0, width, 4):
            px = row_off + x * 3
            r = rgb[px]
            g = rgb[px + 1]
            b = rgb[px + 2]
            luma_sum += 0.299 * r + 0.587 * g + 0.114 * b
            if r == 0 and g == 0 and b == 0:
                black_count += 1
            sample_count += 1

    mean_luma = luma_sum / sample_count if sample_count else 0.0
    black_frac = black_count / sample_count if sample_count else 1.0
    is_black = mean_luma < 2.0
    return mean_luma, black_frac, is_black


def cmd_stats(args: argparse.Namespace) -> int:
    frames = collect_sorted_frames(Path(args.dir), args.glob)
    if not frames:
        raise PPMError("No matching PPM frames found for stats.")

    black_frames = 0
    first_non_black: int | None = None
    last_non_black: int | None = None

    for frame_num, path in frames:
        w, h, rgb = read_ppm(path)
        mean_luma, black_frac, is_black = analyze_frame_fast(w, h, rgb)
        del rgb

        flag_str = " BLACK" if is_black else ""
        print(
            f"frame={frame_num} mean_luma={mean_luma:.2f} black_frac={black_frac:.4f}{flag_str}"
        )

        if is_black:
            black_frames += 1
        else:
            if first_non_black is None:
                first_non_black = frame_num
            last_non_black = frame_num

    first_nb_str = str(first_non_black) if first_non_black is not None else "none"
    last_nb_str = str(last_non_black) if last_non_black is not None else "none"
    print(
        f"summary: count={len(frames)} black={black_frames} "
        f"first_non_black={first_nb_str} last_non_black={last_nb_str}"
    )
    return 0


@dataclass
class SampledFrame:
    """Subsampled every-4th-pixel/every-4th-row RGB buffer plus luma metadata."""

    frame_num: int
    width: int
    height: int
    sub_w: int
    sub_h: int
    samples: bytes
    mean_luma: float
    is_black: bool


def extract_sampled_frame(frame_num: int, width: int, height: int, rgb: bytes) -> SampledFrame:
    """Extract every 4th pixel of every 4th row into a compact RGB buffer and compute luma."""
    stride = width * 3
    sub_w = (width + 3) // 4
    sub_h = (height + 3) // 4
    buf = bytearray(sub_w * sub_h * 3)
    luma_sum = 0.0
    sample_count = 0

    out_idx = 0
    for y in range(0, height, 4):
        row_off = y * stride
        for x in range(0, width, 4):
            px = row_off + x * 3
            r = rgb[px]
            g = rgb[px + 1]
            b = rgb[px + 2]
            buf[out_idx] = r
            buf[out_idx + 1] = g
            buf[out_idx + 2] = b
            out_idx += 3
            luma_sum += 0.299 * r + 0.587 * g + 0.114 * b
            sample_count += 1

    mean_luma = luma_sum / sample_count if sample_count else 0.0
    return SampledFrame(
        frame_num=frame_num,
        width=width,
        height=height,
        sub_w=sub_w,
        sub_h=sub_h,
        samples=bytes(buf),
        mean_luma=mean_luma,
        is_black=mean_luma < 2.0,
    )


def mean_abs_rgb_diff(a: SampledFrame, b: SampledFrame) -> float:
    """Mean absolute RGB difference across two equally dimensioned sampled frames."""
    buf_a = a.samples
    buf_b = b.samples
    n = len(buf_a)
    if buf_a == buf_b:
        return 0.0
    total = 0
    for i in range(n):
        d = buf_a[i] - buf_b[i]
        total += d if d >= 0 else -d
    return total / n


@dataclass
class RunEvent:
    start_frame: int
    end_frame: int
    pairs: int
    kind: str  # "frozen" or "black"


def cmd_motion(args: argparse.Namespace) -> int:
    if not math.isfinite(args.freeze_thr) or args.freeze_thr < 0:
        raise PPMError(f"--freeze-thr must be >= 0, got {args.freeze_thr}.")
    if args.freeze_min < 1:
        raise PPMError(f"--freeze-min must be >= 1, got {args.freeze_min}.")
    if not math.isfinite(args.cut_thr) or args.cut_thr < 0:
        raise PPMError(f"--cut-thr must be >= 0, got {args.cut_thr}.")

    frames = collect_sorted_frames(Path(args.dir), args.glob)
    if not frames:
        raise PPMError("No matching PPM frames found for motion analysis.")

    total_frames = len(frames)
    # Last 20% of frames by index (at least 1 frame when non-empty)
    tail_start_idx = total_frames * 4 // 5
    frozen_in_tail: list[RunEvent] = []

    size_changes: list[dict[str, object]] = []
    cuts: list[dict[str, object]] = []
    frozen_runs: list[RunEvent] = []
    black_runs: list[RunEvent] = []

    active_kind: str | None = None
    active_start: int | None = None
    active_end: int | None = None
    active_pairs = 0
    active_end_idx = -1

    def close_active_run() -> None:
        nonlocal active_kind, active_start, active_end, active_pairs
        if active_kind is not None and active_start is not None and active_end is not None:
            if active_pairs >= args.freeze_min:
                ev = RunEvent(
                    start_frame=active_start,
                    end_frame=active_end,
                    pairs=active_pairs,
                    kind=active_kind,
                )
                if active_kind == "frozen":
                    frozen_runs.append(ev)
                    if active_end_idx >= tail_start_idx:
                        frozen_in_tail.append(ev)
                elif active_kind == "black":
                    black_runs.append(ev)
        active_kind = None
        active_start = None
        active_end = None
        active_pairs = 0

    prev_sampled: SampledFrame | None = None

    for idx, (frame_num, path) in enumerate(frames):
        w, h, rgb = read_ppm(path)
        curr_sampled = extract_sampled_frame(frame_num, w, h, rgb)
        del rgb

        if prev_sampled is not None:
            if (prev_sampled.width, prev_sampled.height) != (curr_sampled.width, curr_sampled.height):
                close_active_run()
                size_changes.append(
                    {
                        "from_frame": prev_sampled.frame_num,
                        "to_frame": curr_sampled.frame_num,
                        "from_size": [prev_sampled.width, prev_sampled.height],
                        "to_size": [curr_sampled.width, curr_sampled.height],
                    }
                )
                cuts.append(
                    {
                        "from_frame": prev_sampled.frame_num,
                        "to_frame": curr_sampled.frame_num,
                        "reason": "size_change",
                    }
                )
            else:
                diff = mean_abs_rgb_diff(prev_sampled, curr_sampled)
                if diff > args.cut_thr:
                    cuts.append(
                        {
                            "from_frame": prev_sampled.frame_num,
                            "to_frame": curr_sampled.frame_num,
                            "diff": round(diff, 4),
                        }
                    )

                if (diff <= args.freeze_thr and diff <= args.cut_thr
                        and prev_sampled.is_black == curr_sampled.is_black):
                    pair_kind = "black" if curr_sampled.is_black else "frozen"
                    active_end_idx = idx
                    if active_kind == pair_kind:
                        active_end = curr_sampled.frame_num
                        active_pairs += 1
                    else:
                        close_active_run()
                        active_kind = pair_kind
                        active_start = prev_sampled.frame_num
                        active_end = curr_sampled.frame_num
                        active_pairs = 1
                else:
                    close_active_run()

        prev_sampled = curr_sampled

    close_active_run()

    if frozen_in_tail:
        earliest_frozen_frame = min(run.start_frame for run in frozen_in_tail)
        verdict = f"FROZEN since frame {earliest_frozen_frame}"
        exit_code = 1
    else:
        verdict = "LIVE"
        exit_code = 0

    print("Frozen runs (non-black):")
    if frozen_runs:
        for r in frozen_runs:
            print(f"  {r.start_frame}..{r.end_frame} (len={r.pairs})")
    else:
        print("  none")

    print("Black runs:")
    if black_runs:
        for r in black_runs:
            print(f"  {r.start_frame}..{r.end_frame} (len={r.pairs})")
    else:
        print("  none")

    print("Size changes:")
    if size_changes:
        for sc in size_changes:
            print(
                f"  SIZE {sc['from_frame']}->{sc['to_frame']}: "
                f"{sc['from_size'][0]}x{sc['from_size'][1]} -> {sc['to_size'][0]}x{sc['to_size'][1]}"
            )
    else:
        print("  none")

    print("Cuts:")
    if cuts:
        for c in cuts:
            if "diff" in c:
                print(f"  {c['from_frame']}->{c['to_frame']} (diff={c['diff']:.2f})")
            else:
                print(f"  {c['from_frame']}->{c['to_frame']} (SIZE)")
    else:
        print("  none")

    print(verdict)

    if args.json:
        report = {
            "verdict": verdict,
            "live": exit_code == 0,
            "frame_count": total_frames,
            "frozen_runs": [
                {"start": r.start_frame, "end": r.end_frame, "length": r.pairs}
                for r in frozen_runs
            ],
            "black_runs": [
                {"start": r.start_frame, "end": r.end_frame, "length": r.pairs}
                for r in black_runs
            ],
            "size_changes": size_changes,
            "cuts": cuts,
        }
        json_path = Path(args.json)
        try:
            json_path.parent.mkdir(parents=True, exist_ok=True)
            json_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        except OSError as exc:
            raise PPMError(f"Failed to write {json_path}: {exc}") from exc

    return exit_code


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ppm_sheet.py",
        description="Inspect and convert P6 PPM frame dumps from PS3 static recompilation.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    # 1. png subcommand
    p_png = subparsers.add_parser("png", help="Convert one PPM file to PNG.")
    p_png.add_argument("input", help="Input P6 PPM file path.")
    p_png.add_argument("-o", "--output", help="Output PNG file path (defaults to IN.png).")
    p_png.add_argument(
        "--scale",
        type=int,
        default=1,
        help="Integer box-filter downscale factor (default: 1).",
    )
    p_png.set_defaults(func=cmd_png)

    # 2. sheet subcommand
    p_sheet = subparsers.add_parser("sheet", help="Build a contact sheet PNG from a PPM directory.")
    p_sheet.add_argument("dir", help="Directory containing PPM frames.")
    p_sheet.add_argument("-o", "--output", required=True, help="Output contact sheet PNG path.")
    p_sheet.add_argument("--every", type=int, default=1, help="Keep every K-th frame (default: 1).")
    p_sheet.add_argument("--first", type=int, default=None, help="First frame number (inclusive).")
    p_sheet.add_argument("--last", type=int, default=None, help="Last frame number (inclusive).")
    p_sheet.add_argument("--cols", type=int, default=6, help="Number of grid columns (default: 6).")
    p_sheet.add_argument("--thumb", type=int, default=240, help="Thumbnail width in pixels (default: 240).")
    p_sheet.add_argument("--glob", default="*.ppm", help="Filename glob pattern (default: *.ppm).")
    p_sheet.set_defaults(func=cmd_sheet)

    # 3. stats subcommand
    p_stats = subparsers.add_parser("stats", help="Compute luma and black-frame stats for PPMs.")
    p_stats.add_argument("dir", help="Directory containing PPM frames.")
    p_stats.add_argument("--glob", default="*.ppm", help="Filename glob pattern (default: *.ppm).")
    p_stats.set_defaults(func=cmd_stats)

    # 4. motion subcommand
    p_motion = subparsers.add_parser("motion", help="Detect frozen runs, black runs, size changes, and cuts.")
    p_motion.add_argument("dir", help="Directory containing PPM frames.")
    p_motion.add_argument("--glob", default="*.ppm", help="Filename glob pattern (default: *.ppm).")
    p_motion.add_argument(
        "--freeze-thr",
        type=float,
        default=0.5,
        help="Max mean absolute RGB diff for frozen pair (default: 0.5).",
    )
    p_motion.add_argument(
        "--freeze-min",
        type=int,
        default=10,
        help="Minimum consecutive pairs to report a frozen/black run (default: 10).",
    )
    p_motion.add_argument(
        "--cut-thr",
        type=float,
        default=40.0,
        help="Min mean absolute RGB diff for a scene cut (default: 40.0).",
    )
    p_motion.add_argument("--json", default=None, help="Optional path to write JSON report.")
    p_motion.set_defaults(func=cmd_motion)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except PPMError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())