#!/usr/bin/env python3
"""frame_inspect.py - offline RSX frame inspector for live-draw captures.

Reads the artifacts a run already writes and needs no game launch and no rebuild:
  RSX_DRAW_CSV=<file>       per-draw rows + #clear/#blit/#resolve markers (required)
  LD_DRAW_DUMP=<dir>        draw_fFFFFFF_iIIII_SSSSSSSS[_mrtN].ppm, target read back
                            BEFORE draw I (frame-relative index) of the first gated frame
  LD_SURF_DUMP=<dir>        fFFFFFF_surf_NN_OOOOOOOO_WxH.ppm, every live surface
  LD_HLSL_DUMP=<dir>        hlsl_<pso_key>.vs.txt / .ps.txt

For one frame it rebuilds: passes (runs of draws with the same render targets and
depth buffer), which draw last wrote each surface before every texture read
(producer -> consumer links), and these automatic findings:
  FMT   a texture samples a render target with a format of another class than the
        format the target was rendered with (e.g. RGBA8 target read as Y16_X16_FLOAT).
        Same bytes/pixel = reinterpretation the backend must convert; different = layout bug.
  STALE a texture reads a render-target address no draw/clear/blit wrote earlier in
        this frame (previous-frame data, or a missed producer).
  LOOP  a draw samples a surface it is rendering into (feedback loop).
  ZFMT  a depth buffer is sampled with a colour format (e.g. D24S8 read as A8R8G8B8 to
        get the raw depth bits: legal on RSX, the backend must hand over the raw bytes).
  MASK  color targets bound but color write mask 0 and no depth test/write.

Output: a text report on stdout and, with --html, a self-contained HTML page
(thumbnails embedded as PNG). Usage:
  python scripts/frame_inspect.py out/m5/fb_run54.csv --frame 15501 \
      --draw-dump out/m5/dd_fb_run54 --hlsl out/m5/hlsl_fb_run55 --html out/m5/inspect_54.html
  python scripts/frame_inspect.py out/m5/fb_run54.csv --list-frames
Generic for any ps3recomp live-draw (D3D12/Vulkan) capture; nothing game-specific.
"""
from __future__ import annotations

import argparse
import base64
import csv
import html
import os
import re
import struct
import sys
import zlib
from collections import defaultdict
from dataclasses import dataclass, field

# ---------------------------------------------------------------------------
# RSX format tables (CELL_GCM_* values)

SURFACE_FMT = {  # NV4097_SET_SURFACE_FORMAT color field -> (name, bytes/pixel, class)
    0x1: ("X1R5G5B5_Z1R5G5B5", 2, "x1r5g5b5"),
    0x2: ("X1R5G5B5_O1R5G5B5", 2, "x1r5g5b5"),
    0x3: ("R5G6B5", 2, "r5g6b5"),
    0x4: ("X8R8G8B8_Z8R8G8B8", 4, "argb8"),
    0x5: ("X8R8G8B8_O8R8G8B8", 4, "argb8"),
    0x8: ("A8R8G8B8", 4, "argb8"),
    0x9: ("B8", 1, "r8"),
    0xA: ("G8B8", 2, "rg8"),
    0xB: ("F_W16Z16Y16X16", 8, "rgba16f"),
    0xC: ("F_W32Z32Y32X32", 16, "rgba32f"),
    0xD: ("F_X32", 4, "r32f"),
    0xE: ("X8B8G8R8_Z8B8G8R8", 4, "abgr8"),
    0xF: ("X8B8G8R8_O8B8G8R8", 4, "abgr8"),
    0x10: ("A8B8G8R8", 4, "abgr8"),
}

TEX_FMT = {  # texture format & ~(LN|UN) -> (name, bytes/pixel, class)
    0x81: ("B8", 1, "r8"),
    0x82: ("A1R5G5B5", 2, "x1r5g5b5"),
    0x83: ("A4R4G4B4", 2, "rgba4"),
    0x84: ("R5G6B5", 2, "r5g6b5"),
    0x85: ("A8R8G8B8", 4, "argb8"),
    0x86: ("DXT1", 0, "bc"),
    0x87: ("DXT23", 0, "bc"),
    0x88: ("DXT45", 0, "bc"),
    0x8B: ("G8B8", 2, "rg8"),
    0x8C: ("HILO8", 2, "hilo8"),
    0x8D: ("HILO_S8", 2, "hilo8s"),
    0x8F: ("R6G5B5", 2, "r6g5b5"),
    0x90: ("DEPTH24_D8", 4, "depth24"),
    0x91: ("DEPTH24_D8_FLOAT", 4, "depth24f"),
    0x92: ("DEPTH16", 2, "depth16"),
    0x93: ("DEPTH16_FLOAT", 2, "depth16f"),
    0x94: ("X16", 2, "r16"),
    0x95: ("Y16_X16", 4, "rg16"),
    0x97: ("R5G5B5A1", 2, "r5g5b5a1"),
    0x98: ("COMPRESSED_HILO8", 1, "hilo8c"),
    0x99: ("COMPRESSED_HILO_S8", 1, "hilo8cs"),
    0x9A: ("W16_Z16_Y16_X16_FLOAT", 8, "rgba16f"),
    0x9B: ("W32_Z32_Y32_X32_FLOAT", 16, "rgba32f"),
    0x9C: ("X32_FLOAT", 4, "r32f"),
    0x9D: ("D1R5G5B5", 2, "x1r5g5b5"),
    0x9E: ("D8R8G8B8", 4, "argb8"),
    0x9F: ("Y16_X16_FLOAT", 4, "rg16f"),
}
TEX_LN, TEX_UN = 0x20, 0x40

# Depth-format reads of a depth buffer are normal; of a color target they are
# reinterpretation (a known PS3 trick, still something the backend must handle).
DEPTH_CLASSES = {"depth24", "depth24f", "depth16", "depth16f"}

# CELL_GCM_SURFACE_TARGET_* -> which of A..D receive color
TARGET_PLANES = {0x0: "", 0x1: "A", 0x2: "B", 0x13: "AB", 0x17: "ABC", 0x1F: "ABCD"}


def tex_fmt_info(fmt: int):
    base = fmt & ~(TEX_LN | TEX_UN) & 0xFF
    name, bpp, cls = TEX_FMT.get(base, (f"fmt_{base:02X}", 0, f"unknown_{base:02X}"))
    flags = []
    if fmt & TEX_LN:
        flags.append("LN")
    if fmt & TEX_UN:
        flags.append("UN")
    return name + ("|" + "|".join(flags) if flags else ""), bpp, cls


def surf_fmt_info(fmt: int):
    return SURFACE_FMT.get(fmt, (f"surf_{fmt:X}", 0, f"unknown_s{fmt:X}"))


# ---------------------------------------------------------------------------
# CSV parsing

@dataclass
class Tex:
    unit: int
    loc: int
    off: int
    fmt: int
    w: int
    h: int


@dataclass
class Draw:
    gid: int          # global draw id (CSV 'draw')
    frame: int
    local: int = 0    # frame-relative index (LD_DRAW_DUMP numbering)
    row: dict = field(default_factory=dict)
    texs: list = field(default_factory=list)
    planes: dict = field(default_factory=dict)  # 'A'..'D' -> (loc, off)
    pitch_a: int = 0
    sfmt: int = 0
    ct: int = 0
    extra: dict = field(default_factory=dict)

    @property
    def written(self):
        """[(plane, loc, off)] colour planes this draw actually writes."""
        if int(self.row.get("cmask", "0"), 16) == 0:
            return []
        out = []
        for p in TARGET_PLANES.get(self.ct, "A"):
            if p in self.planes:
                out.append((p, *self.planes[p]))
        return out

    @property
    def zeta(self):
        try:
            return int(self.row.get("zeta_loc", "0")), int(self.row.get("zeta_off", "0"), 16)
        except ValueError:
            return None


@dataclass
class Marker:
    kind: str
    frame: int
    seq: int          # position among all rows (orders markers between draws)
    fields: list


TEX_RE = re.compile(r"^(\d+):(\d+):([0-9A-Fa-f]+):([0-9A-Fa-f]{2}):(\d+)x(\d+)$")
KV_RE = re.compile(r"(\w+)=(\S+)")


def parse_tail(text: str, d: Draw):
    toks = text.split()
    i = 0
    while i < len(toks):
        t = toks[i]
        m = TEX_RE.match(t)
        if m:
            u, loc, off, fmt, w, h = m.groups()
            d.texs.append(Tex(int(u), int(loc), int(off, 16), int(fmt, 16), int(w), int(h)))
        elif t.startswith("A=") and "/" in t:
            loc, rest = t[2:].split(":", 1)
            off, pitch = rest.split("/")
            d.planes["A"] = (int(loc), int(off, 16))
            d.pitch_a = int(pitch)
        elif t[:2] in ("B=", "C=", "D=") and ":" in t:
            loc, off = t[2:].split(":", 1)
            d.planes[t[0]] = (int(loc), int(off, 16))
        elif t.startswith("fmt="):
            d.sfmt = int(t[4:])
        elif t.startswith("ct="):
            d.ct = int(t[3:], 16)
        else:
            m = KV_RE.match(t)
            if m:
                d.extra[m.group(1)] = m.group(2)
        i += 1


def load_csv(path: str):
    draws: list[Draw] = []
    markers: list[Marker] = []
    header = None
    seq = 0
    with open(path, newline="", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.rstrip("\r\n")
            if not line:
                continue
            seq += 1
            if line.startswith("draw,"):
                header = line.split(",")
                continue
            if line.startswith("#"):
                parts = line[1:].split(",")
                try:
                    markers.append(Marker(parts[0], int(parts[1]), seq, parts[2:]))
                except (IndexError, ValueError):
                    pass
                continue
            if header is None:
                continue
            cols = next(csv.reader([line]))
            if len(cols) < len(header):
                continue
            row = dict(zip(header[:-1], cols[: len(header) - 1]))
            row["tex"] = ",".join(cols[len(header) - 1:])
            try:
                d = Draw(int(row["draw"]), int(row["frame"]), row=row)
            except ValueError:
                continue
            d.extra["_seq"] = seq
            parse_tail(row["tex"], d)
            draws.append(d)
    return draws, markers


# ---------------------------------------------------------------------------
# Analysis

@dataclass
class Write:
    seq: int
    kind: str        # draw / clear / blit / resolve / prev
    who: str         # "d307" etc.
    loc: int
    off: int
    sfmt: int | None
    pitch: int
    span: int = 0    # bytes covered (pitch * clip height) when known
    wbytes: int = 0  # bytes per row actually belonging to the surface (clip width * bpp)


@dataclass
class Finding:
    kind: str
    draw: int
    text: str


STENCIL_KEEP = 0x1E00


def depth_writes(d: Draw) -> bool:
    # rsx_live_draw only writes depth when the test is enabled too
    return d.row.get("dtest") == "1" and d.row.get("dwrite") == "1"


def stencil_writes(d: Draw) -> bool:
    st = d.extra.get("st")          # func/func_mask/write_mask/fail/zfail/zpass
    if not st:
        return False
    try:
        _, _, wmask, *ops = (int(x, 16) for x in st.split("/"))
    except ValueError:
        return False
    return wmask != 0 and any(op != STENCIL_KEEP for op in ops)


def zeta_written(d: Draw) -> bool:
    z = d.zeta
    return bool(z and z[1]) and (depth_writes(d) or stencil_writes(d))


def analyse(draws: list[Draw], markers: list[Marker], frame: int):
    fd = [d for d in draws if d.frame == frame]
    fd.sort(key=lambda d: d.gid)
    for i, d in enumerate(fd):
        d.local = i
    fm = [m for m in markers if m.frame == frame]

    # What earlier frames left at each address (never later frames): colour
    # format/pitch/span for render targets, and the set of known depth buffers.
    prior_rt: dict[tuple, tuple] = {}
    prior_zeta: set = set()
    for d in draws:
        if d.frame >= frame or d.row.get("outcome") != "execute":
            continue
        for p, loc, off in d.written:
            if p == "A":
                prior_rt[(loc, off)] = (d.sfmt, d.pitch_a, d.pitch_a * int(d.row.get("cliph") or 0),
                                        int(d.row.get("clipw") or 0) * surf_fmt_info(d.sfmt)[1])
            else:
                prior_rt.setdefault((loc, off), (d.sfmt, 0, 0, 0))
        if zeta_written(d):
            prior_zeta.add(d.zeta)

    events = [(d.extra["_seq"], "draw", d) for d in fd] + [(m.seq, m.kind, m) for m in fm]
    events.sort(key=lambda e: e[0])

    last_write: dict[tuple, Write] = {}
    reads = []        # (draw, tex, producer Write|None, match kind)
    findings: list[Finding] = []
    surf_writers = defaultdict(list)
    surf_readers = defaultdict(list)

    def find_producer(loc, off):
        """Newest write whose extent covers (loc, off); exact start or inside."""
        best, how = None, ""
        for (l2, o2), w2 in last_write.items():
            if l2 != loc:
                continue
            if o2 == off:
                hit = "exact"
            elif (w2.span and w2.wbytes and o2 < off < o2 + w2.span
                  and (off - o2) % w2.pitch < w2.wbytes):
                hit = "inside"   # same row band and within the surface's own columns
            else:
                continue
            if best is None or w2.seq > best.seq:
                best, how = w2, hit
        return best, how

    for seq, kind, obj in events:
        if kind == "draw":
            d: Draw = obj
            if d.row.get("outcome") != "execute":
                continue            # dropped draws neither read nor write
            writes_now = {(loc, off) for _, loc, off in d.written}
            if zeta_written(d):
                writes_now.add(d.zeta)
            for t in d.texs:
                prod, how = find_producer(t.loc, t.off)
                reads.append((d, t, prod, how))
                surf_readers[(t.loc, t.off)].append(d.gid)
                tname, tbpp, tcls = tex_fmt_info(t.fmt)
                if (t.loc, t.off) in writes_now:
                    findings.append(Finding("LOOP", d.gid, f"unit {t.unit} samples 0x{t.off:08X}, which this draw writes"))
                if prod is None:
                    if (t.loc, t.off) in prior_rt:
                        sf = prior_rt[(t.loc, t.off)][0]
                        findings.append(Finding("STALE", d.gid,
                            f"unit {t.unit} reads RT 0x{t.off:08X} ({surf_fmt_info(sf)[0]} earlier) before any write in frame {frame}"))
                    elif (t.loc, t.off) in prior_zeta:
                        findings.append(Finding("STALE", d.gid,
                            f"unit {t.unit} reads depth buffer 0x{t.off:08X} before any write in frame {frame}"))
                    continue
                if prod.kind == "zeta":
                    if tcls not in DEPTH_CLASSES:
                        findings.append(Finding("ZFMT", d.gid,
                            f"unit {t.unit} samples depth buffer 0x{t.off:08X} (by {prod.who}) as {tname}"))
                    continue
                if prod.sfmt is None:
                    continue
                sname, sbpp, scls = surf_fmt_info(prod.sfmt)
                if tcls != scls:
                    if {tcls, scls} == {"argb8", "abgr8"}:
                        sev = "channel order (check texture remap)"
                    elif sbpp == tbpp:
                        sev = "reinterpret (same bpp)"
                    else:
                        sev = f"LAYOUT ({sbpp} vs {tbpp} B/px)"
                    findings.append(Finding("FMT", d.gid,
                        f"unit {t.unit} samples 0x{t.off:08X} as {tname} (0x{t.fmt:02X}) but {prod.who} rendered it as "
                        f"{sname}: {sev}{'' if how == 'exact' else ', inside a wider surface'}"))
            if (d.ct and int(d.row.get("cmask", "0"), 16) == 0 and not depth_writes(d)
                    and d.row.get("dtest") != "1" and not stencil_writes(d)):
                findings.append(Finding("MASK", d.gid, "color targets bound, color mask 0, no depth/stencil work"))
            h = int(d.row.get("cliph") or 0)
            wb = int(d.row.get("clipw") or 0) * surf_fmt_info(d.sfmt)[1]
            for p, loc, off in d.written:
                if p == "A":
                    pitch = d.pitch_a
                else:               # B..D pitch is not logged: only trust an earlier A-plane record
                    pitch = prior_rt.get((loc, off), (0, 0, 0, 0))[1]
                last_write[(loc, off)] = Write(seq, "draw", f"d{d.gid}", loc, off, d.sfmt, pitch, pitch * h, wb if pitch else 0)
                surf_writers[(loc, off)].append(d.gid)
            if zeta_written(d):
                z = d.zeta
                zp = int(d.row.get("zeta_pitch", "0") or 0)
                last_write[z] = Write(seq, "zeta", f"d{d.gid}", z[0], z[1], None, zp, zp * h,
                                      int(d.row.get("clipw") or 0) * 4 if zp else 0)
                surf_writers[z].append(d.gid)
        elif kind == "clear":
            m: Marker = obj
            try:
                off = int(m.fields[0], 16)
                mask = int(m.fields[1].split("=")[1], 16)
            except (IndexError, ValueError):
                continue
            if not mask & 0xF0:     # depth/stencil-only clear: the marker names the colour RT
                continue
            # The marker has no location or format: take them from the current
            # write at that offset, else from earlier frames, else unknown.
            cur = [w for (l2, o2), w in last_write.items() if o2 == off and w.kind != "zeta"]
            if len(cur) == 1:
                w0 = cur[0]
                last_write[(w0.loc, off)] = Write(seq, "clear", "clear", w0.loc, off, w0.sfmt, w0.pitch, w0.span, w0.wbytes)
            else:
                cands = [k for k in prior_rt if k[1] == off]
                if len(cands) == 1:
                    sf, pitch, span, wb0 = prior_rt[cands[0]]
                    last_write[cands[0]] = Write(seq, "clear", "clear", cands[0][0], off, sf, pitch, span, wb0)
                else:
                    last_write[(0, off)] = Write(seq, "clear", "clear", 0, off, None, 0, 0)
        elif kind in ("blit", "resolve"):
            m = obj
            # #blit,frame,src_loc:0xOFF/pitch,dst_loc:0xOFF/pitch,WxH,gpu=N
            # #resolve,frame,src_loc:0xOFF,dst_loc:0xOFF,...
            try:
                loc_s, rest = m.fields[1].split(":", 1)
                off_s, _, pitch_s = rest.partition("/")
                loc, off = int(loc_s), int(off_s, 16)
            except (IndexError, ValueError):
                continue
            sfmt = None
            ok = True
            if kind == "blit":
                gpu = next((f.split("=")[1] for f in m.fields if f.startswith("gpu=")), "")
                ok = gpu == "1"     # <0: GPU copy failed / skipped, contents unknown
            if ok:
                try:
                    sl, srest = m.fields[0].split(":", 1)
                    sw = last_write.get((int(sl), int(srest.split("/")[0], 16)))
                    sfmt = sw.sfmt if sw else None
                except (IndexError, ValueError):
                    pass
            pitch = int(pitch_s or 0)
            last_write[(loc, off)] = Write(seq, kind if ok else kind + "-fail", kind if ok else kind + "?",
                                           loc, off, sfmt, pitch, 0)
    return fd, fm, reads, findings, surf_writers, surf_readers


def passes(fd: list[Draw]):
    out = []
    for d in fd:
        key = (tuple(sorted(d.written)), d.zeta if d.row.get("dtest") == "1" or d.row.get("dwrite") == "1" else None)
        if out and out[-1][0] == key:
            out[-1][1].append(d)
        else:
            out.append((key, [d]))
    return out


# ---------------------------------------------------------------------------
# Images

def read_ppm(path: str):
    with open(path, "rb") as fh:
        data = fh.read()
    toks, pos = [], 0
    while len(toks) < 4:
        while data[pos:pos + 1].isspace():
            pos += 1
        if data[pos:pos + 1] == b"#":
            pos = data.index(b"\n", pos) + 1
            continue
        start = pos
        while not data[pos:pos + 1].isspace():
            pos += 1
        toks.append(data[start:pos])
    pos += 1
    if toks[0] != b"P6":
        raise ValueError("not P6")
    w, h, mx = int(toks[1]), int(toks[2]), int(toks[3])
    return w, h, data[pos:pos + w * h * 3]


def thumb_png(path: str, max_w: int = 240) -> tuple[str, float]:
    w, h, px = read_ppm(path)
    step = max(1, (w + max_w - 1) // max_w)
    tw, th = (w + step - 1) // step, (h + step - 1) // step
    rows = []
    total = 0
    for y in range(0, h, step):
        r = bytearray(b"\x00")
        base = y * w * 3
        for x in range(0, w, step):
            p = px[base + x * 3: base + x * 3 + 3]
            r += p
            total += sum(p)
        rows.append(bytes(r))
    raw = b"".join(rows)

    def chunk(t, d):
        c = struct.pack(">I", len(d)) + t + d
        return c + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", tw, th, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))
    mean = total / max(1, tw * th * 3)
    return "data:image/png;base64," + base64.b64encode(png).decode(), mean


DD_RE = re.compile(r"draw_f(\d{6})_i(\d{4})_([0-9A-F]{8})(?:_mrt(\d))?\.ppm$")
SD_RE = re.compile(r"f(\d{6})_surf_(\d+)_([0-9A-F]{8})_(\d+)x(\d+)\.ppm$")


def scan_draw_dumps(dirpath: str | None, frame: int):
    res = defaultdict(list)  # local idx -> [(mrt, path)]
    if not dirpath or not os.path.isdir(dirpath):
        return res
    for n in os.listdir(dirpath):
        m = DD_RE.match(n)
        if m and int(m.group(1)) == frame:
            res[int(m.group(2))].append((m.group(4) or "", os.path.join(dirpath, n)))
    return res


def scan_surf_dumps(dirpath: str | None):
    res = {}
    if not dirpath or not os.path.isdir(dirpath):
        return res
    for n in os.listdir(dirpath):
        m = SD_RE.match(n)
        if m:
            res.setdefault(int(m.group(3), 16), []).append((int(m.group(1)), os.path.join(dirpath, n), f"{m.group(4)}x{m.group(5)}"))
    return res


# ---------------------------------------------------------------------------
# Reports

def describe_written(d: Draw):
    sname = surf_fmt_info(d.sfmt)[0]
    return " ".join(f"{p}=0x{off:08X}" for p, _, off in d.written) + (f" [{sname}]" if d.written else "")


def text_report(frame, fd, fm, reads, findings, surf_writers, surf_readers, out=sys.stdout):
    pr = lambda *a: print(*a, file=out)
    pr(f"frame {frame}: {len(fd)} draws (global {fd[0].gid}-{fd[-1].gid}), "
       f"{sum(1 for m in fm if m.kind == 'clear')} clears, {sum(1 for m in fm if m.kind == 'blit')} blits, "
       f"{sum(1 for m in fm if m.kind == 'resolve')} resolves")
    pr("")
    pr("FINDINGS")
    by_kind = defaultdict(list)
    for f in findings:
        by_kind[f.kind].append(f)
    for k in ("FMT", "ZFMT", "LOOP", "STALE", "MASK"):
        fs = by_kind.get(k, [])
        pr(f"  {k}: {len(fs)}")
        seen = {}
        for f in fs:
            seen.setdefault(f.text, []).append(f.draw)
        for t, ds in list(seen.items())[:40]:
            rng = f"d{ds[0]}" if len(ds) == 1 else f"d{ds[0]}..d{ds[-1]} ({len(ds)}x)"
            pr(f"    {rng}: {t}")
    pr("")
    pr("PASSES")
    for key, ds in passes(fd):
        d0 = ds[0]
        z = d0.zeta
        ztxt = f" z=0x{z[1]:08X}" if key[1] else ""
        tx = sorted({f"0x{t.off:08X}" for d in ds for t in d.texs if t.off in {o for (_, o) in surf_writers} or True})
        rt = describe_written(d0) or "(no color)"
        pr(f"  d{ds[0].gid}-d{ds[-1].gid} ({len(ds)}): {rt}{ztxt}  tex: {len(tx)} distinct")
    pr("")
    pr("RENDER-TARGET READS (producer -> consumer)")
    for d, t, prod, how in reads:
        if prod is None:
            continue
        tname = tex_fmt_info(t.fmt)[0]
        pr(f"  {prod.who:>7} -> d{d.gid} u{t.unit}: 0x{t.off:08X} {t.w}x{t.h} as {tname} ({how}, {prod.kind})")


def html_report(path, title, frame, fd, fm, reads, findings, surf_writers, surf_readers, dd, sd, hlsl_dir):
    esc = html.escape
    fin_by_draw = defaultdict(list)
    for f in findings:
        fin_by_draw[f.draw].append(f)
    prod_by_draw = defaultdict(list)
    for d, t, prod, how in reads:
        prod_by_draw[d.gid].append((t, prod, how))
    consumers = defaultdict(list)
    for d, t, prod, how in reads:
        if prod and prod.who.startswith("d"):
            consumers[prod.who].append(f"d{d.gid}")

    css = """
:root{--bg:#f7f7f5;--fg:#1d1d1b;--mut:#6b6b66;--line:#ddd9d0;--card:#fff;--bad:#b3261e;--warn:#9a6700;--ok:#1a7f37;--acc:#2f5fa7}
@media (prefers-color-scheme:dark){:root:not([data-theme=light]){--bg:#161615;--fg:#e8e6e1;--mut:#9a978f;--line:#34332f;--card:#1f1f1d;--bad:#ff8a80;--warn:#e3b341;--ok:#56d364;--acc:#79a6ff}}
:root[data-theme=dark]{--bg:#161615;--fg:#e8e6e1;--mut:#9a978f;--line:#34332f;--card:#1f1f1d;--bad:#ff8a80;--warn:#e3b341;--ok:#56d364;--acc:#79a6ff}
body{background:var(--bg);color:var(--fg);font:14px/1.45 system-ui,sans-serif;margin:0;padding:16px}
h1{font-size:20px;margin:0 0 4px}h2{font-size:16px;margin:24px 0 8px}
.mut{color:var(--mut)}code,.mono{font-family:ui-monospace,Consolas,monospace;font-size:12.5px}
.card{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px;margin:8px 0;overflow-x:auto}
table{border-collapse:collapse;width:100%}td,th{border-bottom:1px solid var(--line);padding:4px 6px;text-align:left;vertical-align:top}
th{position:sticky;top:0;background:var(--card)}
.FMT{color:var(--bad);font-weight:600}.LOOP{color:var(--bad)}.STALE{color:var(--warn)}.ZFMT{color:var(--warn)}.MASK{color:var(--warn)}
tr.flag{background:color-mix(in srgb,var(--bad) 8%,transparent)}
a{color:var(--acc)}img{image-rendering:pixelated;border:1px solid var(--line);max-width:240px}
.pill{display:inline-block;padding:0 6px;border-radius:9px;border:1px solid var(--line);margin:1px 2px}
details summary{cursor:pointer}
input{font:inherit;padding:4px 8px;border:1px solid var(--line);border-radius:6px;background:var(--card);color:var(--fg);width:min(420px,100%)}
"""
    parts = [f"<!doctype html><html><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
             f"<title>Frame Inspector</title><style>{css}</style></head><body>"]
    parts.append(f"<h1>{esc(title)} &middot; frame {frame}</h1>")
    parts.append(f"<div class=mut>{len(fd)} draws (global d{fd[0].gid}&ndash;d{fd[-1].gid}), "
                 f"{sum(1 for m in fm if m.kind == 'clear')} clears, {sum(1 for m in fm if m.kind == 'blit')} blits. "
                 f"Draw-dump images show the target <b>before</b> the draw.</div>")

    parts.append("<h2>Findings</h2><div class=card>")
    if not findings:
        parts.append("<div class=mut>none</div>")
    seen = {}
    for f in findings:
        seen.setdefault((f.kind, f.text), []).append(f.draw)
    order = {"FMT": 0, "ZFMT": 1, "LOOP": 2, "STALE": 3, "MASK": 4}
    for (k, t), ds in sorted(seen.items(), key=lambda x: (order.get(x[0][0], 9), x[1][0])):
        links = " ".join(f"<a href='#d{x}'>d{x}</a>" for x in ds[:12]) + (f" &hellip; ({len(ds)}x)" if len(ds) > 12 else "")
        parts.append(f"<div><span class={k}>{k}</span> {esc(t)} <span class=mono>{links}</span></div>")
    parts.append("</div>")

    parts.append("<h2>Passes</h2><div class=card><table><tr><th>draws</th><th>color targets</th><th>depth</th><th>reads RTs from</th></tr>")
    for key, ds in passes(fd):
        d0 = ds[0]
        srcs = sorted({p.who for d in ds for (_, p, _) in prod_by_draw[d.gid] if p}, key=lambda s: (len(s), s))
        z = d0.zeta
        parts.append(f"<tr><td class=mono><a href='#d{ds[0].gid}'>d{ds[0].gid}</a>&ndash;d{ds[-1].gid} ({len(ds)})</td>"
                     f"<td class=mono>{esc(describe_written(d0) or '(none)')}</td>"
                     f"<td class=mono>{f'0x{z[1]:08X}' if key[1] else ''}</td><td class=mono>{esc(' '.join(srcs[:10]))}</td></tr>")
    parts.append("</table></div>")

    parts.append("<h2>Draws</h2><input id=q placeholder='filter: d307, 0CFB2400, FMT, 0xBF ...' oninput='flt()'>")
    parts.append("<div class=card><table id=dt><tr><th>draw</th><th>state</th><th>targets</th><th>textures</th><th>before</th></tr>")
    for d in fd:
        r = d.row
        flags = fin_by_draw.get(d.gid, [])
        tex_html = []
        for t, prod, how in prod_by_draw[d.gid]:
            tname = tex_fmt_info(t.fmt)[0]
            src = ""
            if prod:
                tgt = f"<a href='#{prod.who}'>{prod.who}</a>" if prod.who.startswith("d") else prod.who
                sf = f" {surf_fmt_info(prod.sfmt)[0]}" if prod.sfmt is not None else (" depth" if prod.kind == "zeta" else "")
                src = f" &larr; {tgt}{esc(sf)}"
            tex_html.append(f"<div class=mono>u{t.unit} 0x{t.off:08X} {t.w}x{t.h} {esc(tname)} <span class=mut>(0x{t.fmt:02X})</span>{src}</div>")
        for f in flags:
            tex_html.append(f"<div class={f.kind}>{f.kind}: {esc(f.text)}</div>")
        imgs = []
        for mrt, p in sorted(dd.get(d.local, [])):
            try:
                uri, mean = thumb_png(p)
                imgs.append(f"<div><img src='{uri}' loading=lazy alt='target before d{d.gid}'><div class=mut>{'MRT' + mrt if mrt else 'A'} mean {mean:.1f}</div></div>")
            except (OSError, ValueError):
                pass
        pso = r.get("pso_key", "")
        hl = ""
        if hlsl_dir:
            for kind in ("vs", "ps"):
                fp = os.path.join(hlsl_dir, f"hlsl_{pso}.{kind}.txt")
                if os.path.exists(fp):
                    with open(fp, encoding="utf-8", errors="replace") as fh:
                        hl += f"<details><summary>{kind.upper()} HLSL</summary><pre class=mono>{esc(fh.read())}</pre></details>"
        cons = consumers.get(f"d{d.gid}", [])
        state = (f"<div class=mono>{esc(r.get('outcome',''))} prim {r.get('prim')} v{r.get('verts')}</div>"
                 f"<div class=mono>blend {r.get('blend')} z {r.get('dtest')}/{r.get('dwrite')} f{r.get('dfunc')} cmask {r.get('cmask')}</div>"
                 f"<div class='mono mut'>pso {esc(pso)}</div>{hl}")
        tg = esc(describe_written(d) or "(no color)")
        z = d.zeta
        if z and z[1]:
            tg += f"<div class='mono mut'>z 0x{z[1]:08X}</div>"
        if cons:
            tg += "<div class=mut>read by " + " ".join(f"<a href='#{c}'>{c}</a>" for c in sorted(set(cons), key=lambda s: int(s[1:]))[:8]) + "</div>"
        parts.append(f"<tr id=d{d.gid} class='{'flag' if any(f.kind == 'FMT' for f in flags) else ''}'>"
                     f"<td class=mono>d{d.gid}<div class=mut>#{d.local}</div></td><td>{state}</td><td class=mono>{tg}</td>"
                     f"<td>{''.join(tex_html)}</td><td>{''.join(imgs)}</td></tr>")
    parts.append("</table></div>")

    if sd:
        parts.append("<h2>Surface dumps</h2><div class=card style='display:flex;flex-wrap:wrap;gap:8px'>")
        touched = {off for (_, off) in surf_writers} | {off for (_, off) in surf_readers}
        for off in sorted(sd):
            if off not in touched:
                continue
            for fr, p, wh in sd[off][:1]:
                try:
                    uri, mean = thumb_png(p)
                except (OSError, ValueError):
                    continue
                parts.append(f"<div><img src='{uri}' loading=lazy alt='surface 0x{off:08X}'><div class=mono>0x{off:08X} {wh} f{fr} mean {mean:.1f}</div></div>")
        parts.append("</div>")

    parts.append("""<script>
function flt(){const q=document.getElementById('q').value.toLowerCase().trim();
for(const tr of document.querySelectorAll('#dt tr[id]')){tr.style.display=!q||tr.textContent.toLowerCase().includes(q)?'':'none'}}
</script></body></html>""")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("".join(parts))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("csv")
    ap.add_argument("--frame", type=int, help="frame to inspect (default: first frame with draws)")
    ap.add_argument("--list-frames", action="store_true")
    ap.add_argument("--draw-dump", help="LD_DRAW_DUMP directory")
    ap.add_argument("--surf-dump", help="LD_SURF_DUMP directory")
    ap.add_argument("--hlsl", help="LD_HLSL_DUMP directory")
    ap.add_argument("--html", help="write an HTML report here")
    ap.add_argument("--findings-only", action="store_true", help="text: print only findings")
    a = ap.parse_args()

    draws, markers = load_csv(a.csv)
    if not draws:
        sys.exit("no draw rows in " + a.csv)
    frames = sorted({d.frame for d in draws})
    if a.list_frames:
        cnt = defaultdict(int)
        for d in draws:
            cnt[d.frame] += 1
        for f in frames:
            print(f, cnt[f])
        return
    frame = a.frame if a.frame is not None else frames[0]
    if frame not in frames:
        sys.exit(f"frame {frame} not in capture ({frames[0]}..{frames[-1]})")
    fd, fm, reads, findings, sw, sr = analyse(draws, markers, frame)
    if a.findings_only:
        for f in findings:
            print(f"{f.kind} d{f.draw}: {f.text}")
    else:
        text_report(frame, fd, fm, reads, findings, sw, sr)
    if a.html:
        dd = scan_draw_dumps(a.draw_dump, frame)
        sd = scan_surf_dumps(a.surf_dump)
        html_report(a.html, os.path.basename(a.csv), frame, fd, fm, reads, findings, sw, sr, dd, sd, a.hlsl)
        print(f"\nHTML: {a.html}", file=sys.stderr)


if __name__ == "__main__":
    main()
