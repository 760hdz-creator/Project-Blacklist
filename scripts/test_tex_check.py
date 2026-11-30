# scripts/test_tex_check.py
"""Synthetic regression tests for tex_check. Run with python -I."""

import csv
from pathlib import Path
import random
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory

TOOL_DIR = Path(__file__).resolve().parents[1] / "tools" / "tex_check"
sys.path.insert(0, str(TOOL_DIR))
import tex_check as tc


def bc1(first, second, selectors):
    bits = sum(selector << (2 * i) for i, selector in enumerate(selectors))
    return struct.pack("<HHI", first, second, bits)


def test_decoding():
    selectors = [0, 1, 2, 3] * 4
    red, blue = 0xF800, 0x001F
    high_first = bc1(red, blue, selectors)
    low_first = bc1(blue, red, selectors)
    assert tc.decode_block(high_first, 0x86) == [
        (255, 0, 0, 255), (0, 0, 255, 255), (170, 0, 85, 255), (85, 0, 170, 255)
    ] * 4
    assert tc.decode_block(low_first, 0x86) == [
        (0, 0, 255, 255), (255, 0, 0, 255), (127, 0, 127, 255), (0, 0, 0, 0)
    ] * 4
    assert tc.rgb565(0x0841) == (8, 8, 8)
    assert tc.rgb565(0x8410) == (132, 130, 132)

    explicit = sum(i << (4 * i) for i in range(16)).to_bytes(8, "little")
    bc2 = tc.decode_block(explicit + low_first, 0x87)
    assert [pixel[3] for pixel in bc2] == [i * 17 for i in range(16)]
    assert bc2[3] == (170, 0, 85, 51)

    indices = sum((i % 8) << (3 * i) for i in range(16)).to_bytes(6, "little")
    for endpoints, expected in (
            ((200, 60), [200, 60, 180, 160, 140, 120, 100, 80]),
            ((20, 120), [20, 120, 40, 60, 80, 100, 0, 255])):
        bc3 = tc.decode_block(bytes(endpoints) + indices + low_first, 0x88)
        assert [pixel[3] for pixel in bc3] == expected * 2
        assert bc3[3][:3] == (170, 0, 85)


def test_remap_and_morton():
    pixel = (10, 20, 30, 40)
    assert tc.apply_remap(pixel, 0xAAE4) == pixel
    assert tc.apply_remap(pixel, 0xAA22) == (40, 20, 40, 20)
    assert tc.apply_remap(pixel, 0xAAFF) == (30, 30, 30, 30)
    assert tc.apply_remap(pixel, 0xA4E4) == (255, 20, 30, 0)
    assert tc.apply_remap(pixel, 0xFFE4) == pixel
    assert tc.remap_words(0xAA22) == "A<-G R<-A G<-G B<-A"
    assert tc.remap_words(0xA4E4) == "A<-0 R<-1 G<-G B<-B"

    assert [tc.morton_index(x, 2, 4, 4) for x in range(4)] == [8, 9, 12, 13]
    assert tc.morton_index(5, 6, 8, 8) == 57
    assert tc.morton_index(5, 2, 8, 4) == 25
    assert tc.morton_index(1, 6, 4, 8) == 25
    raw = tc.Texture(0x85, 8, 4, bytes((40, 10, 20, 30)) * 32)
    assert tc.decode(raw)[:4] == bytes(pixel)
    assert tc.decode(raw, morton=True) == tc.decode(raw)

    swizzled = bytearray(64)
    for y in range(8):
        for x in range(8):
            swizzled[tc.morton_index(x, y, 8, 8)] = 10 + x * 8
    raw = tc.Texture(0x81, 8, 8, bytes(swizzled))
    assert tc.decode(raw, morton=True)[:8] == bytes((10,)) * 4 + bytes((18,)) * 4
    assert "smoother=swizzled" in tc.scan_texture(raw, 0xAAFF)[0]


def gradient():
    blocks = []
    for y in range(8):
        for x in range(8):
            low = 2 * (x + y)
            selectors = [[1, 3, 2, 0][round((i % 4 + i // 4) / 2)]
                         for i in range(16)]
            blocks.append(bc1((low + 4) << 5, low << 5, selectors))
    return b"".join(blocks)


def test_scoring():
    data = gradient()
    clean = tc.Texture(0x86, 32, 32, data)
    swapped = tc.Texture(0x86, 32, 32, tc.swap_words(data, 2))
    baseline = tc.seam(tc.decode(clean), 32, 32)
    bad_score = tc.seam(tc.decode(swapped), 32, 32)
    assert baseline < 1.6 and bad_score > 1.6 and baseline < 0.75 * bad_score, (
        baseline, bad_score)
    ranked, accepted, rgba = tc.rank_hypotheses(swapped)
    assert ranked[0] == accepted and accepted.name == "swap 16-bit words", ranked
    assert rgba == tc.decode(clean)
    assert tc.coherence(rgba, 32, 32) < 0.5
    assert tc.coherence(bytes(32 * 32 * 4), 32, 32) is None
    by_name = {result.name: result for result in ranked}
    half = by_name["half-width block grid"]
    double = by_name["double-width block grid"]
    padded = by_name["row padding +1 block"]
    assert (half.width, half.height, half.blocks) == (16, 64, 64)
    assert (double.width, double.height, double.blocks) == (64, 16, 64)
    assert (padded.width, padded.height, padded.blocks) == (32, 32, 57)
    assert not any(name.startswith("shift") for name in by_name)
    padded_pixels = tc.decode(clean, row_padding=1)
    next_row = 4 * clean.width * 4
    assert padded_pixels[next_row:next_row + 4] == rgba[next_row + 16:next_row + 20]

    block_gradient = b"".join(bc1(i << 5, i << 5, [0] * 16) for i in range(64))
    block_image = tc.Texture(0x86, 32, 32, block_gradient)
    assert "seam=inf" in tc.scan_texture(block_image, None)[0]
    assert "verdict=OK" in tc.scan_texture(block_image, None)[0]

    random_data = random.Random(500).randbytes(8 * 64 * 64)
    noise = tc.Texture(0x86, 256, 256, random_data)
    noise_line, _ = tc.scan_texture(noise, None)
    assert "verdict=NOISY" in noise_line, noise_line
    assert tc.seam(tc.decode(noise), 256, 256) < 1.6
    assert tc.coherence(tc.decode(noise), 256, 256) >= tc.COHERENCE_LIMIT
    zeros = tc.Texture(0x86, 32, 32, bytes(len(data)))
    partial = tc.Texture(0x86, 32, 32, bytes(len(data) // 2) + data[len(data) // 2:])
    assert "verdict=ZERO" in tc.scan_texture(zeros, None)[0]
    assert "verdict=PARTIAL zero_head%=50.00 zero_tail%=0.00 nonzero_rows=4-7" in tc.scan_texture(partial, None)[0]
    assert tc.compare(zeros, partial) == (
        "differing_blk%=50.00 rows=4-7 zero_to_nonzero=32 nonzero_to_zero=0 pattern=band")


def write_dds(path, data, width=32, height=32):
    header = bytearray(128)
    header[:4] = b"DDS "
    struct.pack_into("<7I", header, 4, 124, 0x81007, height, width, len(data), 0, 1)
    struct.pack_into("<II4s", header, 76, 32, 4, b"DXT1")
    struct.pack_into("<I", header, 108, 0x1000)
    path.write_bytes(header + data)


def invoke(*args, error=False, cwd=None):
    result = subprocess.run(
        [sys.executable, "-I", str(TOOL_DIR / "tex_check.py"), *map(str, args)],
        capture_output=True, text=True, cwd=cwd)
    if error:
        assert result.returncode != 0, result.stdout
        assert result.stderr.startswith("error: ") and len(result.stderr.splitlines()) == 1
    else:
        assert result.returncode == 0, result.stderr
        assert not result.stderr, result.stderr
    return result.stdout


def test_cli(root):
    dumps = root / "dumps"
    dumps.mkdir()
    clean = gradient()
    first = dumps / "0994CD00_f10_0.dds"
    second = dumps / "0994CD00_f11_1.dds"
    swapped = root / "swapped.dds"
    raw = dumps / "097A2180_f11_2.bin"
    raw.write_bytes(bytes(range(64)))
    write_dds(first, bytes(len(clean)))
    write_dds(second, bytes(len(clean) // 2) + clean[len(clean) // 2:])
    write_dds(swapped, tc.swap_words(clean, 2))

    log = root / "run.log"
    log.write_text(
        "ignore this\n"
        "[tex-watch] hash=abcd remap=0xAA22 frame=11 32x32 0:0x0994CD00\n"
        "[tex-watch] 8x8 fmt=0x81 0:0x097A2180 remap=0xAAFF\n",
        encoding="utf-8")

    output = root / "images"
    scan = invoke("scan", dumps, "--log", log, "--out", output)
    assert "fmt=0x81 8x8 remap=0xAAFF" in scan
    assert "frame=11 seq=1 fmt=0x86 32x32 remap=0xAA22" in scan
    assert "verdict=ZERO" in scan and "verdict=PARTIAL zero_head%=50.00 zero_tail%=0.00 nonzero_rows=4-7" in scan
    rgb_header = b"P6\n32 32\n255\n"
    alpha_header = b"P5\n32 32\n255\n"
    ppm = (output / (second.stem + ".ppm")).read_bytes()
    pgm = (output / (second.stem + "_a.pgm")).read_bytes()
    assert ppm.startswith(rgb_header) and len(ppm) == len(rgb_header) + 32 * 32 * 3
    assert pgm == alpha_header + bytes((255,)) * (32 * 32)
    summary = scan.splitlines()[-1]
    assert summary == (
        "summary ZERO=1 PARTIAL=1 FLAT=0 NOISY=0 GRAINY=1 OK=0"
        " ZERO_offsets=0x0994CD00 PARTIAL_offsets=0x0994CD00 NOISY_offsets=-"
    ), summary
    assert "coh=flat" in scan
    assert invoke("scan", dumps, "--log", log, "--out", output) == scan

    best = root / "best.ppm"
    hypo = invoke("hypo", swapped, "--out", best)
    assert "winner=swap 16-bit words" in hypo
    assert all(" coh=" in line for line in hypo.splitlines() if ": seam=" in line)
    assert "row padding +1 block:" in hypo
    pixels = tc.decode(tc.Texture(0x86, 32, 32, clean))
    assert best.read_bytes() == rgb_header + bytes(
        component for index, component in enumerate(pixels) if index % 4 != 3)
    wrong_width = root / "wrong-width.dds"
    write_dds(wrong_width, clean, width=16, height=64)
    assert "winner=double-width block grid" in invoke("hypo", wrong_width, "--out", best)
    assert best.read_bytes().startswith(rgb_header)
    short = root / "short.dds"
    write_dds(short, clean[:len(clean) // 2])
    assert "as stored: seam=" in invoke("hypo", short)
    assert "read as DXT3:" in invoke("hypo", short)
    assert "swizzled:" in invoke("hypo", raw, "--fmt", "0x81", "--size", "8x8")
    assert "pattern=band" in invoke("diff", first, second)
    assert "pattern=unchanged" in invoke("diff", raw, raw, "--log", log)

    draw = root / "draw.csv"
    bindings = (
        "0:0:994CD00:86:32x32 rm0=AA22 12:0:97A2180:81:8x8 rm12=AAFF "
        "13:0:994CD0:88:32x32 at=0/0x207/0x0 sc=... A=0:CFB2400/49152 fmt=8 rt=1")
    with draw.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["draw", "frame", "pso_key", "verts", "surf", "tex", "trailing"])
        writer.writerow([7, 10, "deadbeef", 48, "wall", bindings])
        writer.writerow([8, 10, "deadbeef", 48, "wall", bindings])
        writer.writerow([9, 11, "deadbabe", 48, "wall", bindings])
        writer.writerow([10, 12, "deadfeed", 48])
    rows = invoke("draw", draw, "--pso", "dead", "--verts", 48, "--dumps", dumps)
    assert "draw=7 " in rows and "draw=8 " not in rows and "draw=9 " in rows
    assert "unit=0 offset=0x0994CD00 fmt=DXT1 32x32 A<-G R<-A G<-G B<-A" in rows
    assert "unit=12 offset=0x097A2180 fmt=B8 8x8 A<-B R<-B G<-B B<-B" in rows
    assert rows.count("frame=10 seq=0") == rows.count("frame=11 seq=1") == 2
    assert rows.count("no dump") == 2
    assert "draw=10 " in invoke("draw", draw, "--draw", 10)
    invoke("hypo", root / "missing.dds", error=True)
    invoke("draw", draw, error=True)


def test_bound_dumps(root):
    """BLACKLIST_TEX_DUMP_AT names: bound_<OFFSET>_<FMT>.dds / .bin (B8 = w*h bytes, no size)."""
    bound = root / "bound"
    bound.mkdir()
    write_dds(bound / "bound_0994CD00_86.dds", gradient())
    (bound / "bound_097A2180_81.bin").write_bytes(bytes(64))
    (bound / "bound_097A2180_85.bin").write_bytes(bytes(range(256)))  # same offset, other format
    scan = invoke("scan", bound, "--out", root / "bound_images")
    assert "offset=0x0994CD00 bound fmt=0x86 32x32" in scan, scan
    assert "offset=0x097A2180 bound fmt=0x81 8x8" in scan, scan  # square size assumed
    assert "offset=0x097A2180 bound fmt=0x85 8x8" in scan, scan
    draw = root / "bound_draw.csv"
    with draw.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["draw", "frame", "pso_key", "verts", "tex"])
        writer.writerow([429, 14400, "0e41bae1", 3348,
                         "0:0:994CD00:86:32x32 rm0=AAE4 12:0:97A2180:81:8x8 rm12=AAFF"])
    rows = invoke("draw", draw, "--draw", 429, "--dumps", bound)
    assert rows.count(" bound fmt=") == 2, rows  # the 0x85 alias at 097A2180 is not this unit's
    assert "bound fmt=0x81 8x8 remap=0xAAFF" in rows and "no dump" not in rows, rows


def test_swizzled_mask():
    """fb_run93 unit 12: a Morton-stored B8 road mask, mostly zero, must not be called PARTIAL."""
    size = 32
    stored = bytearray(size * size)
    for y in range(size):
        for x in range(size):
            if abs(x - (8 + y // 2)) <= 2:  # a diagonal road through every quadrant
                stored[tc.morton_index(x, y, size, size)] = 200
    line, _ = tc.scan_texture(tc.Texture(0x81, size, size, bytes(stored)), 0xAAFF)
    assert "smoother=swizzled" in line and "verdict=PARTIAL" not in line, line
    assert "verdict=OK" in line, line
    streamed = tc.Texture(0x86, 32, 32, bytes(len(gradient()) // 4) + gradient()[len(gradient()) // 4:])
    assert "verdict=PARTIAL zero_head%=25.00" in tc.scan_texture(streamed, None)[0]
    # near-flat texture (fb_run93 0x078C1500): no layout may "win" on quantisation noise
    flat = b"".join(bc1((30 + (i % 3)) << 5, 30 << 5, [i % 4] * 16) for i in range(64))
    swapped = tc.Texture(0x86, 32, 32, tc.swap_words(flat, 2))
    ranked, accepted, _ = tc.rank_hypotheses(swapped)
    assert accepted.name == "as stored", (accepted, ranked)


if __name__ == "__main__":
    test_swizzled_mask()
    test_decoding()
    test_remap_and_morton()
    test_scoring()
    with TemporaryDirectory() as directory:
        test_cli(Path(directory))
    with TemporaryDirectory() as directory:
        test_bound_dumps(Path(directory))
    print("tex_check tests passed")