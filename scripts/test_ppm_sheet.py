#!/usr/bin/env python3
"""Unit tests for scripts/ppm_sheet.py using Python standard library unittest only."""

from __future__ import annotations

import io
import struct
import sys
import tempfile
import unittest
import zlib
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

# Allow importing ppm_sheet whether invoked from repo root or scripts/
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

            # 4x2 image with distinct RGB pixels and header comments/whitespace
            pixels = bytes(
                [
                    10, 20, 30,    40, 50, 60,    100, 110, 120,   200, 210, 220,
                    50, 60, 70,    80, 90, 100,   140, 150, 160,   240, 250, 255,
                ]
            )
            write_ppm(ppm_path, 4, 2, pixels, header_comments=True)

            # 1:1 conversion
            rc = ppm_sheet.main(["png", str(ppm_path), "-o", str(png_path)])
            self.assertEqual(rc, 0)
            w, h, decoded = decode_png_rgb(png_path.read_bytes())
            self.assertEqual((w, h), (4, 2))
            self.assertEqual(decoded, pixels)

            # 2x2 integer box-filter downscale -> 2x1
            scaled_path = tmpdir / "scaled.png"
            rc = ppm_sheet.main(["png", str(ppm_path), "-o", str(scaled_path), "--scale", "2"])
            self.assertEqual(rc, 0)
            sw, sh, sdecoded = decode_png_rgb(scaled_path.read_bytes())
            self.assertEqual((sw, sh), (2, 1))
            # Left 2x2 block average: R=(10+40+50+80)/4=45, G=(20+50+60+90)/4=55, B=(30+60+70+100)/4=65
            # Right 2x2 block average: R=(100+200+140+240)/4=170, G=(110+210+150+250)/4=180, B=(120+220+160+255)/4=189
            self.assertEqual(sdecoded, bytes([45, 55, 65, 170, 180, 189]))

    def test_sheet_dimensions_for_7_frames_3_cols(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = Path(tmp)
            # Create 7 frames of size 16x8
            for i in range(7):
                px = bytes([(i * 30) % 256, 100, 150]) * (16 * 8)
                write_ppm(tmpdir / f"draw_f{i:04d}_1A2B3C4D.ppm", 16, 8, px)

            sheet_path = tmpdir / "sheet.png"
            rc = ppm_sheet.main(
                ["sheet", str(tmpdir), "-o", str(sheet_path), "--cols", "3", "--thumb", "8"]
            )
            self.assertEqual(rc, 0)

            w, h, _ = decode_png_rgb(sheet_path.read_bytes())
            # 7 frames in 3 columns -> 3 rows; thumb 8x4 + 14px label strip = 18px cell height; 2px gutters
            expected_w = 3 * 8 + 2 * 2   # 28
            expected_h = 3 * 18 + 2 * 2  # 58
            self.assertEqual((w, h), (expected_w, expected_h))

    def test_frame_ordering_by_number_not_string(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = Path(tmp)
            # Lexical order would be f100, f2, f20; numeric order must be 2, 20, 100
            names = [
                "draw_f100_i0001_AABBCCDD.ppm",
                "draw_f2_i0002_11223344.ppm",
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
            # Frame 10: all black (8x8)
            write_ppm(tmpdir / "f0000010.ppm", 8, 8, b"\x00\x00\x00" * (8 * 8))
            # Frame 11: bright white (8x8)
            write_ppm(tmpdir / "f0000011.ppm", 8, 8, b"\xff\xff\xff" * (8 * 8))
            # Frame 12: all black (8x8)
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