"""light_check.py - offline lighting-pipeline checker for live-draw captures (Project Blacklist).

Inputs from a normal run:
  RSX_DRAW_CSV=<csv> RSX_DRAW_CSV_FROM=<frame>     per-draw rows (scripts/frame_inspect.py format)
  LD_DRAW_DUMP=<dir> LD_DRAW_DUMP_EVERY=1          draw_fFFFFFF_iIIII_<target>[_mrtN].ppm = target BEFORE draw I
                                                   (first gated frame only)

Blacklist's deferred pipeline (frame 14400 of fb_run93/fpab_cap): G-buffer MRT at 0x0CFB2400 (+ B/C/D planes
0x0CFB4C00 / 0x0CFB7400 / 0x0CFB8800, 1137x640), light accumulation into 0x0CFB8800 with zeta 0x0CB50000
(stencil light volumes), composite into 0x0CFB0000, then the exposure chain (downsamples to 1x1 FP32 targets
0x0F530000.., 0x0CB20000/0x0CB30000) and bloom.

Commands:
  pipeline CSV --frame N        the frame as passes: targets, draw ranges, what each pass samples (G-buffer planes,
                                light buffers, exposure), blend on/off. Marks the G-buffer pass (4 colour planes),
                                light passes (blend on, read G-buffer planes) and the exposure chain (1x1..256x128).
  region CSV DUMPDIR --frame N --target HEX --rect x0,y0,x1,y1
                                follow one screen rectangle (target pixels) through every draw into that target:
                                prints each draw that changes it, with mean RGB before/after, and flags
                                  BLACKENED  >= 50% of the rect goes from lit (sum > 24) to exactly black
                                  SATURATED  >= 50% goes to 255 in some channel
                                  DARKENS    mean drops by > 25% (a light draw should only add)
  lights CSV DUMPDIR --frame N [--target HEX]
                                every blended draw into the light / composite targets: changed-pixel %, mean
                                added light, and the same BLACKENED / DARKENS flags over the whole target.
Dumps are 8-bit (FP16 targets clamped by the dumper), so values above 1.0 show as 255.
Run with a Python that has numpy and Pillow (the system python here).
"""
import argparse
import os
import re
import sys
from collections import defaultdict

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "scripts"))
import frame_inspect as fi  # noqa: E402

DD_RE = re.compile(r"draw_f(\d{6})_i(\d{4})_([0-9A-F]{8})(?:_mrt(\d))?\.ppm$")


def frame_draws(csv_path, frame):
    draws, _ = fi.load_csv(csv_path)
    fd = [d for d in draws if d.frame == frame]
    for i, d in enumerate(fd):
        d.local = i
    return fd


def target_of(d):
    a = d.planes.get("A")
    return a[1] if a else None


def gbuffer_planes(fd):
    for d in fd:
        if d.ct == 0x1F and len(d.planes) == 4:
            return {p: d.planes[p][1] for p in "ABCD"}
    return {}


def classify(d, gb):
    reads = {t.off for t in d.texs}
    tgt = target_of(d)
    gb_set = set(gb.values())
    if d.ct == 0x1F:
        return "gbuffer"
    if reads & gb_set and d.row.get("blend") == "1":
        return "light"
    if reads & gb_set:
        return "gb-read"
    if d.row.get("clipw") and d.row.get("cliph") and int(d.row["clipw"]) * int(d.row["cliph"]) <= 256 * 128 \
            and d.sfmt in (11, 12):
        return "exposure"
    if d.row.get("cmask", "0") != "0x00000000" and d.row.get("dwrite") == "1" and tgt == d.zeta[1] if d.zeta else False:
        return "depth"
    return "other"


def cmd_pipeline(a):
    fd = frame_draws(a.csv, a.frame)
    if not fd:
        print(f"no draws for frame {a.frame}")
        return 1
    gb = gbuffer_planes(fd)
    print(f"frame {a.frame}: {len(fd)} draws; G-buffer planes: " +
          (" ".join(f"{p}=0x{o:08X}" for p, o in gb.items()) if gb else "not found"))
    runs = []
    for d in fd:
        key = (target_of(d), d.zeta[1] if d.zeta else 0, classify(d, gb), d.row.get("blend"), d.sfmt)
        if runs and runs[-1][0] == key:
            runs[-1][1].append(d)
        else:
            runs.append((key, [d]))
    for (tgt, z, kind, blend, sfmt), ds in runs:
        reads = defaultdict(int)
        for d in ds:
            for t in d.texs:
                if t.w >= 64 or t.off in gb.values():
                    reads[(t.off, t.fmt)] += 1
        rd = " ".join(f"0x{o:X}:{f:02X}" + ("(GB)" if o in gb.values() else "") for (o, f) in list(reads)[:6])
        print(f"draws {ds[0].local:5d}-{ds[-1].local:5d} ({len(ds):4d}) {kind:9s} -> 0x{tgt or 0:08X} fmt={sfmt:<2} "
              f"z=0x{z:08X} blend={blend} reads {rd}")
    return 0


def load_dumps(dirpath, frame, target):
    out = {}
    for n in os.listdir(dirpath):
        m = DD_RE.match(n)
        if m and int(m.group(1)) == frame and int(m.group(3), 16) == target and not m.group(4):
            out[int(m.group(2))] = os.path.join(dirpath, n)
    return out


def img(path):
    import numpy as np
    from PIL import Image
    return np.asarray(Image.open(path).convert("RGB")).astype(np.int32)


def flags(before, after):
    import numpy as np
    sb, sa = before.sum(2), after.sum(2)
    lit = sb > 24
    out = []
    if lit.any() and ((sa == 0) & lit).sum() >= 0.5 * lit.sum():
        out.append("BLACKENED")
    if ((after == 255).any(2) & ~(before == 255).any(2)).mean() >= 0.5:
        out.append("SATURATED")
    if sb.mean() > 8 and sa.mean() < 0.75 * sb.mean():
        out.append("DARKENS")
    return out


def walk(dumps, fd, rect=None, only_blend=False):
    """yield (draw, before, after) for consecutive dumps of one target"""
    idx = sorted(dumps)
    by_local = {d.local: d for d in fd}
    for i, j in zip(idx, idx[1:]):
        d = by_local.get(i)
        if d is None or (only_blend and d.row.get("blend") != "1"):
            continue
        b, c = img(dumps[i]), img(dumps[j])
        if rect:
            x0, y0, x1, y1 = rect
            b, c = b[y0:y1, x0:x1], c[y0:y1, x0:x1]
        yield d, b, c, j


def cmd_region(a):
    import numpy as np
    fd = frame_draws(a.csv, a.frame)
    tgt = int(a.target, 16)
    dumps = load_dumps(a.dumpdir, a.frame, tgt)
    if len(dumps) < 2:
        print(f"need >= 2 dumps of target 0x{tgt:08X} for frame {a.frame} in {a.dumpdir} (have {len(dumps)})")
        return 1
    rect = tuple(int(v) for v in a.rect.split(","))
    print(f"target 0x{tgt:08X} rect {rect}: {len(dumps)} dumps")
    for d, b, c, nxt in walk(dumps, fd, rect):
        ch = (np.abs(c - b).sum(2) > 0).mean() * 100
        if ch < a.min_change:
            continue
        print(f"draw {d.local:5d} (next dump {nxt}) pso {d.row.get('pso_key','')[:8]} blend={d.row.get('blend')} "
              f"changed {ch:5.1f}%  mean {b.reshape(-1,3).mean(0).round(1)} -> {c.reshape(-1,3).mean(0).round(1)} "
              f"{' '.join(flags(b, c))}")
    return 0


def cmd_lights(a):
    import numpy as np
    fd = frame_draws(a.csv, a.frame)
    gb = gbuffer_planes(fd)
    targets = [int(a.target, 16)] if a.target else sorted({target_of(d) for d in fd
                                                          if classify(d, gb) == "light" and target_of(d)})
    for tgt in targets:
        dumps = load_dumps(a.dumpdir, a.frame, tgt)
        print(f"== target 0x{tgt:08X}: {len(dumps)} dumps")
        n_flag = 0
        for d, b, c, nxt in walk(dumps, fd, None, only_blend=True):
            ch = (np.abs(c - b).sum(2) > 0).mean() * 100
            add = (c - b).reshape(-1, 3).mean(0).round(2)
            fl = flags(b, c)
            if fl or a.verbose:
                n_flag += bool(fl)
                print(f"   draw {d.local:5d} pso {d.row.get('pso_key','')[:8]} changed {ch:5.1f}% added {add} {' '.join(fl)}")
        print(f"   flagged draws: {n_flag}")
    return 0


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("pipeline"); s.add_argument("csv"); s.add_argument("--frame", type=int, required=True)
    s = sub.add_parser("region"); s.add_argument("csv"); s.add_argument("dumpdir")
    s.add_argument("--frame", type=int, required=True); s.add_argument("--target", required=True)
    s.add_argument("--rect", required=True); s.add_argument("--min-change", type=float, default=1.0)
    s = sub.add_parser("lights"); s.add_argument("csv"); s.add_argument("dumpdir")
    s.add_argument("--frame", type=int, required=True); s.add_argument("--target")
    s.add_argument("--verbose", action="store_true")
    a = p.parse_args()
    return {"pipeline": cmd_pipeline, "region": cmd_region, "lights": cmd_lights}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
