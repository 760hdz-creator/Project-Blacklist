#!/usr/bin/env python3
"""Unit tests for scripts/ppm_sheet.py using Python standard library unittest only."""

from __future__ import annotations

import io
import json
import struct
import sys
import tempfile
import unittest
import zlib
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import ppm_sheet


def write_ppm(path: Path, width: int, height: int, pixels: bytes, header_comments: bool = False) -> None:
    """Helper to write a binary P6 PPM file."""
    if header_comments:
        header = (
            f"P6\n# synthetic test image\n{width}   {height} # dimensions\n"
            f"# maxval follows\n255\n"
        ).encode("ascii")
    else:
        header = f"P6\n{width} {height}\n255\n".encode("ascii")
    path.write_bytes(header + pixels)


def decode_png_rgb(png_bytes: bytes) -> tuple[int, int, bytes]:
    """Minimal PNG decoder verifying signature, chunk CRCs, IHDR, IDAT zlib, and filter type 0."""
    if not png_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        raise AssertionError("Missing PNG signature")

    pos = 8
    width = 0
    height = 0
    idat_chunks: list[bytes] = []
    saw_iend = False

    while pos < len(png_bytes):
        if pos + 12 > len(png_bytes):
            raise AssertionError("Truncated PNG chunk header")
        length = struct.unpack(">I", png_bytes[pos : pos + 4])[0]
        chunk_type = png_bytes[pos + 4 : pos + 8]
        chunk_end = pos + 8 + length
        if chunk_end + 4 > len(png_bytes):
            raise AssertionError("Truncated PNG chunk data/CRC")
        data = png_bytes[pos + 8 : chunk_end]
        expected_crc = struct.unpack(">I", png_bytes[chunk_end : chunk_end + 4])[0]
        actual_crc = zlib.crc32(data, zlib.crc32(chunk_type)) & 0xFFFFFFFF
        if actual_crc != expected_crc:
            raise AssertionError(f"CRC mismatch in chunk {chunk_type!r}: {actual_crc:#x} != {expected_crc:#x}")

        if chunk_type == b"IHDR":
            width, height, bit_depth, color_type, comp, filt, interlace = struct.unpack(">IIBBBBB", data)
            if (bit_depth, color_type, comp, filt, interlace) != (8, 2, 0, 0, 0):
                raise AssertionError(f"Unexpected IHDR fields: {(bit_depth, color_type, comp, filt, interlace)}")
        elif chunk_type == b"IDAT":
            idat_chunks.append(data)
        elif chunk_type == b"IEND":
            saw_iend = True
            break

        pos = chunk_end + 4

    if not saw_iend:
        raise AssertionError("Missing IEND chunk")

    raw = zlib.decompress(b"".join(idat_chunks))
    stride = width * 3
    expected_len = height * (1 + stride)
    if len(raw) != expected_len:
        raise AssertionError(f"Decompressed length {len(raw)} != expected {expected_len}")

    rgb = bytearray(height * stride)
    for y in range(height):
        src_off = y * (1 + stride)
        filter_type = raw[src_off]
        if filter_type != 0:
            raise AssertionError(f"Expected filter type 0 on row {y}, got {filter_type}")
        dst_off = y * stride
        rgb[dst_off : dst_off + stride] = raw[src_off + 1 : src_off + 1 + stride]

    return width, height, bytes(rgb)


class TestPPMSheet(unittest.TestCase):
    def test_png_roundtrip_with_comments_and_scale(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = Path(tmp)
            ppm_path = tmpdir / "f0000001.ppm"
            png_path = tmpdir / "out.png"

            pixels = bytes(
                [
                    10, 20, 30,    40, 50, 60,    100, 110, 120,   200, 210, 220,
                    50, 60, 70,    80, 90, 100,   140, 150, 160,   240, 250, 255,
                ]
            )
            write_ppm(ppm_path, 4, 2, pixels, header_comments=True)

            rc = ppm_sheet.main(["png", str(ppm_path), "-o", str(png_path)])
            self.assertEqual(rc, 0)
            w, h, decoded = decode_png_rgb(png_path.read_bytes())
            self.assertEqual((w, h), (4, 2))
            self.assertEqual(decoded, pixels)

            scaled_path = tmpdir / "scaled.png"
            rc = ppm_sheet.main(["png", str(ppm_path), "-o", str(scaled_path), "--scale", "2"])
            self.assertEqual(rc, 0)
            sw, sh, sdecoded = decode_png_rgb(scaled_path.read_bytes())
            self.assertEqual((sw, sh), (2, 1))
            self.assertEqual(sdecoded, bytes([45, 55, 65, 170, 180, 189]))

    def test_sheet_dimensions_for_7_frames_3_cols(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = Path(tmp)
            for i in range(7):
                px = bytes([(i * 30) % 256, 100, 150]) * (16 * 8)
                write_ppm(tmpdir / f"draw_f{i:04d}_1A2B3C4D.ppm", 16, 8, px)

            sheet_path = tmpdir / "sheet.png"
            rc = ppm_sheet.main(
                ["sheet", str(tmpdir), "-o", str(sheet_path), "--cols", "3", "--thumb", "8"]
            )
            self.assertEqual(rc, 0)

            w, h, _ = decode_png_rgb(sheet_path.read_bytes())
            expected_w = 3 * 8 + 2 * 2
            expected_h = 3 * 18 + 2 * 2
            self.assertEqual((w, h), (expected_w, expected_h))

    def test_frame_ordering_by_number_not_string(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = Path(tmp)
            names = [
                "draw_f100_i0001_AABBCCDD.ppm",
                "frame_000002.ppm",
                "draw_f20_i0003_55667788.ppm",
            ]
            for idx, name in enumerate(names):
                px = bytes([50 + idx * 40, 80, 120]) * (8 * 8)
                write_ppm(tmpdir / name, 8, 8, px)

            ordered = ppm_sheet.collect_sorted_frames(tmpdir, "*.ppm")
            self.assertEqual([num for num, _ in ordered], [2, 20, 100])

            stdout_buf = io.StringIO()
            with redirect_stdout(stdout_buf):
                rc = ppm_sheet.main(["stats", str(tmpdir)])
            self.assertEqual(rc, 0)
            lines = stdout_buf.getvalue().strip().splitlines()
            self.assertTrue(lines[0].startswith("frame=2 "))
            self.assertTrue(lines[1].startswith("frame=20 "))
            self.assertTrue(lines[2].startswith("frame=100 "))

    def test_stats_flags_black_frame(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = Path(tmp)
            write_ppm(tmpdir / "f0000010.ppm", 8, 8, b"\x00\x00\x00" * (8 * 8))
            write_ppm(tmpdir / "f0000011.ppm", 8, 8, b"\xff\xff\xff" * (8 * 8))
            write_ppm(tmpdir / "f0000012.ppm", 8, 8, b"\x00\x00\x00" * (8 * 8))

            stdout_buf = io.StringIO()
            with redirect_stdout(stdout_buf):
                rc = ppm_sheet.main(["stats", str(tmpdir)])
            self.assertEqual(rc, 0)

            lines = stdout_buf.getvalue().strip().splitlines()
            self.assertEqual(len(lines), 4)
            self.assertIn("frame=10", lines[0])
            self.assertIn("BLACK", lines[0])
            self.assertIn("frame=11", lines[1])
            self.assertNotIn("BLACK", lines[1])
            self.assertIn("frame=12", lines[2])
            self.assertIn("BLACK", lines[2])
            self.assertEqual(
                lines[3],
                "summary: count=3 black=2 first_non_black=11 last_non_black=11",
            )

    def test_invalid_ppm_exits_with_code_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = Path(tmp)
            bad_ppm = tmpdir / "f0000001.ppm"
            bad_ppm.write_bytes(b"P3\n2 2\n255\n0 0 0 0 0 0 0 0 0 0 0 0\n")

            stderr_buf = io.StringIO()
            with redirect_stderr(stderr_buf):
                rc = ppm_sheet.main(["png", str(bad_ppm)])
            self.assertEqual(rc, 2)
            self.assertIn("P6", stderr_buf.getvalue())

    def test_motion_frozen_black_cut_and_verdict_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = Path(tmp)
            # Build 16 frames (0..15):
            # - Frames 0..4: bright moving/cut sequence -> frame 4 jumps from dark/low to 200,200,200 (cut)
            # - Frames 4..7: identical non-black (120, 120, 120) -> 3 pairs (below freeze_min=5)
            # - Frames 8..13: identical non-black (80, 140, 200) -> 5 pairs (frozen run 8..13, in last 20% -> FROZEN exit 1)
            # - Frames 13..15: two black frames (0, 0, 0) -> black pair, not frozen
            for i in range(16):
                if i < 3:
                    px = bytes([10 + i * 5, 10, 10]) * (8 * 8)
                elif i == 3:
                    px = bytes([20, 20, 20]) * (8 * 8)
                elif i <= 7:
                    px = bytes([120, 120, 120]) * (8 * 8)
                elif i <= 13:
                    px = bytes([80, 140, 200]) * (8 * 8)
                else:
                    px = bytes([0, 0, 0]) * (8 * 8)
                write_ppm(tmpdir / f"frame_{i:06d}.ppm", 8, 8, px)

            json_out = tmpdir / "motion.json"
            stdout_buf = io.StringIO()
            with redirect_stdout(stdout_buf):
                rc = ppm_sheet.main(
                    [
                        "motion",
                        str(tmpdir),
                        "--freeze-min",
                        "5",
                        "--cut-thr",
                        "40",
                        "--json",
                        str(json_out),
                    ]
                )
            self.assertEqual(rc, 1)
            out_text = stdout_buf.getvalue()
            self.assertIn("8..13 (len=5)", out_text)
            self.assertIn("3->4", out_text)
            self.assertIn("FROZEN since frame 8", out_text)

            payload = json.loads(json_out.read_text(encoding="utf-8"))
            self.assertEqual(payload["verdict"], "FROZEN since frame 8")
            self.assertEqual(payload["frozen_runs"], [{"start": 8, "end": 13, "length": 5}])

        # Separate directory where frozen run is early (not in last 20%) and a black run is >= freeze_min -> LIVE exit 0
        with tempfile.TemporaryDirectory() as tmp2:
            tmpdir2 = Path(tmp2)
            for i in range(15):
                if i <= 5:
                    # 5 identical non-black pairs (0..5)
                    px = bytes([90, 90, 90]) * (8 * 8)
                elif i <= 11:
                    # black frames 6..11 = 5 identical pairs -> black run, not non-black frozen
                    px = bytes([0, 0, 0]) * (8 * 8)
                else:
                    # Last 20% of 15 frames is frames 12..14; make them distinct/changing so LIVE
                    px = bytes([(i - 11) * 70, 50, 200]) * (8 * 8)
                write_ppm(tmpdir2 / f"frame_{i:06d}.ppm", 8, 8, px)

            stdout_live = io.StringIO()
            with redirect_stdout(stdout_live):
                rc_live = ppm_sheet.main(
                    ["motion", str(tmpdir2), "--freeze-min", "5", "--cut-thr", "40"]
                )
            self.assertEqual(rc_live, 0)
            live_text = stdout_live.getvalue()
            self.assertIn("0..5 (len=5)", live_text)
            self.assertIn("6..11 (len=5)", live_text)  # black frames are 6..11
            self.assertIn("\nLIVE\n", live_text)

    def test_motion_size_change_event_and_cut(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = Path(tmp)
            write_ppm(tmpdir / "f000001.ppm", 8, 8, b"\x40\x40\x40" * (8 * 8))
            write_ppm(tmpdir / "f000002.ppm", 12, 8, b"\x40\x40\x40" * (12 * 8))
            write_ppm(tmpdir / "f000003.ppm", 12, 8, b"\x80\x80\x80" * (12 * 8))

            stdout_buf = io.StringIO()
            with redirect_stdout(stdout_buf):
                rc = ppm_sheet.main(["motion", str(tmpdir), "--cut-thr", "200"])
            self.assertEqual(rc, 0)
            text = stdout_buf.getvalue()
            self.assertIn("SIZE 1->2: 8x8 -> 12x8", text)
            self.assertIn("1->2 (SIZE)", text)


class TestFrameNames(unittest.TestCase):
    def test_dump_name_styles(self) -> None:
        cases = {
            "f0001260.ppm": 1260,
            "draw_f0001260_i0042_1A2B3C4D.ppm": 1260,
            "frame_000030.ppm": 30,
            "fFFF_surf_01.ppm": None,
        }
        for name, want in cases.items():
            if want is None:
                with self.assertRaises(ppm_sheet.PPMError):
                    ppm_sheet.extract_frame_number(Path(name))
            else:
                self.assertEqual(ppm_sheet.extract_frame_number(Path(name)), want, name)


if __name__ == "__main__":
    unittest.main()