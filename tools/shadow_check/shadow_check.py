"""shadow_check.py - offline shadow / depth-buffer checker for live-draw captures (Project Blacklist).

Inputs (all produced by a normal run, no relink needed beyond the diag switches):
  RSX_DRAW_CSV=<csv> RSX_DRAW_CSV_FROM=<frame>   per-draw rows (scripts/frame_inspect.py format)
  BLACKLIST_ZETA_DUMP_AT=<frame>                  scratch/zetadump/z_<loc>_<off>_<w>x<h>.f32 + "[zeta-dump]" log lines
                                                  (src/compat/live_draw/bl_zeta_dump.inc; end-of-frame content)

Commands:
  passes CSV --frame N             every depth buffer of the frame: who writes it (depth-only / shadow passes:
                                   colour mask 0 + depth write), who reads it as a texture (depth formats or
                                   zeta-as-colour 0x85/0xA5), and findings:
                                     READ-NO-WRITE  read in the frame, never written in it (stale / previous frame)
                                     WRITE-NO-READ  shadow-style pass whose depth nobody samples this frame
                                     SELF-READ      a draw samples the zeta it depth-tests against
  dumps DIR [--csv CSV --frame N] [--png OUTDIR]
                                   per dumped depth buffer: written coverage (texels < 1.0 = something rendered),
                                   min/max/mean, distinct values, verdict:
                                     CLEARED  every texel 1.0 (cleared, nothing drawn or the draws were lost)
                                     ZERO     every texel 0.0 (cleared to 0 / reversed depth / broken copy)
                                     FLAT     one value only
                                     NAN      non-finite texels
                                     OK
                                   With --csv, joins each dump to its writers/readers. --png writes a normalised
                                   greyscale image per buffer (written range stretched, 1.0 = white).
Run with a Python that has numpy and Pillow (the system python here; the .venv has no Pillow).
"""
import argparse
import math
import os
import re
import sys
from collections import defaultdict

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "scripts"))
import frame_inspect as fi  # noqa: E402

DEPTH_TEX = {0x90, 0x91, 0x92, 0x93}      # DEPTH24_D8, DEPTH24_D8_FLOAT, DEPTH16, DEPTH16_FLOAT (base fmt)
ZETA_AS_COLOUR = {0x85}                   # A8R8G8B8 read of a zeta = raw D24S8 bits (docs/ZETA_AS_COLOR.md)
TEX_LN, TEX_UN = 0x20, 0x40
ZD_RE = re.compile(r"z_(\d+)_([0-9A-F]{8})_(\d+)x(\d+)\.f32$")


def base_fmt(f):
    return f & ~(TEX_LN | TEX_UN) & 0xFF


def frame_draws(csv_path, frame):
    draws, _ = fi.load_csv(csv_path)
    fd = [d for d in draws if d.frame == frame]
    for i, d in enumerate(fd):
        d.local = i
    return fd


def zeta_map(fd):
    """(loc, off) -> {'writers': [...], 'testers': [...], 'readers': [(draw, tex)]}"""
    z = defaultdict(lambda: {"writers": [], "testers": [], "readers": []})
    for d in fd:
        zt = d.zeta
        if zt and zt[1]:
            if d.row.get("dwrite") == "1":
                z[zt]["writers"].append(d)
            elif d.row.get("dtest") == "1":
                z[zt]["testers"].append(d)
    for d in fd:
        for t in d.texs:
            key = (t.loc, t.off)
            if key in z or base_fmt(t.fmt) in DEPTH_TEX:
                z[key]["readers"].append((d, t))
    return z


def is_shadow_style(d):
    """depth written, no colour written"""
    return d.row.get("dwrite") == "1" and int(d.row.get("cmask", "0") or "0", 16) == 0


def cmd_passes(a):
    fd = frame_draws(a.csv, a.frame)
    if not fd:
        print(f"no draws for frame {a.frame} in {a.csv}")
        return 1
    z = zeta_map(fd)
    print(f"frame {a.frame}: {len(fd)} draws, {len(z)} depth buffers written/tested/read\n")
    findings = []
    for (loc, off), e in sorted(z.items(), key=lambda kv: kv[0][1]):
        w, t, r = e["writers"], e["testers"], e["readers"]
        shadow = [d for d in w if is_shadow_style(d)]
        vp = {(d.row.get("vpw"), d.row.get("vph")) for d in w + t}
        kind = "SHADOW-STYLE" if shadow and len(shadow) == len(w) else ("mixed" if shadow else "scene/colour")
        print(f"zeta {loc}:0x{off:08X}  writers={len(w)} (depth-only {len(shadow)}) testers={len(t)} readers={len(r)} "
              f"viewports={sorted(x for x in vp if x[0])[:4]} kind={kind}")
        if w:
            print(f"   write draws {w[0].local}..{w[-1].local}  PSOs {sorted({d.row.get('pso_key','')[:8] for d in w})[:6]}")
        for d, tx in r[:8]:
            fmt = base_fmt(tx.fmt)
            how = "depth" if fmt in DEPTH_TEX else ("zeta-as-colour" if fmt in ZETA_AS_COLOUR else f"fmt 0x{tx.fmt:02X}")
            order = "after last write" if not w or d.local > w[-1].local else "BEFORE/among writes"
            print(f"   read  draw {d.local:5d} unit {tx.unit} as {how} {tx.w}x{tx.h} pso {d.row.get('pso_key','')[:8]} ({order})")
        if len(r) > 8:
            print(f"   ... {len(r) - 8} more reads")
        if r and not w:
            findings.append(f"READ-NO-WRITE zeta 0x{off:08X}: {len(r)} reads, no depth write this frame (stale or previous frame)")
        if shadow and not r:
            findings.append(f"WRITE-NO-READ zeta 0x{off:08X}: {len(shadow)} depth-only draws, nobody samples it this frame")
        for d, tx in r:
            if d.zeta == (loc, off) and d.row.get("dtest") == "1":
                findings.append(f"SELF-READ draw {d.local}: samples zeta 0x{off:08X} while depth-testing it")
                break
    print("\nfindings:" if findings else "\nfindings: none")
    for f in findings:
        print("  " + f)
    return 0


def load_dump(path, w, h):
    import numpy as np
    a = np.fromfile(path, dtype="<f4")
    if a.size != w * h:
        return None
    return a.reshape(h, w)


def verdict(a):
    import numpy as np
    fin = np.isfinite(a)
    if not fin.all():
        return "NAN"
    if (a == 1.0).all():
        return "CLEARED"
    if (a == 0.0).all():
        return "ZERO"
    if a.min() == a.max():
        return "FLAT"
    return "OK"


def cmd_dumps(a):
    import numpy as np
    files = sorted(n for n in os.listdir(a.dir) if ZD_RE.match(n))
    if not files:
        print(f"no z_*.f32 dumps in {a.dir}")
        return 1
    z = zeta_map(frame_draws(a.csv, a.frame)) if a.csv else {}
    if a.png:
        os.makedirs(a.png, exist_ok=True)
    for n in files:
        loc, off, w, h = ZD_RE.match(n).groups()
        loc, off, w, h = int(loc), int(off, 16), int(w), int(h)
        arr = load_dump(os.path.join(a.dir, n), w, h)
        if arr is None:
            print(f"{n}: size mismatch")
            continue
        v = verdict(arr)
        fin = arr[np.isfinite(arr)]
        written = fin[fin < 1.0]
        cov = 100.0 * written.size / arr.size
        line = (f"{n:34s} {v:8s} written {cov:5.1f}%  ")
        if written.size:
            line += (f"min {written.min():.6f} max {written.max():.6f} mean {written.mean():.6f} "
                     f"distinct {len(np.unique(written[:: max(1, written.size // 200000)]))}")
        if z:
            e = z.get((loc, off))
            if e:
                line += f" | writers {len(e['writers'])} readers {len(e['readers'])}"
                if e["writers"] and v == "CLEARED":
                    line += "  <- written this frame but dump is clear (lost draws, or later clear)"
            else:
                line += " | not in this frame's CSV"
        print(line)
        if a.png:
            from PIL import Image
            img = np.ones_like(arr)
            if written.size:
                lo, hi = float(written.min()), float(written.max())
                rng = hi - lo if hi > lo else 1.0
                img = np.where(np.isfinite(arr) & (arr < 1.0), (arr - lo) / rng, 1.0)
            Image.fromarray((np.clip(img, 0, 1) * 255).astype("uint8")).save(
                os.path.join(a.png, n.replace(".f32", ".png")))
    return 0


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("passes")
    s.add_argument("csv")
    s.add_argument("--frame", type=int, required=True)
    s = sub.add_parser("dumps")
    s.add_argument("dir")
    s.add_argument("--csv")
    s.add_argument("--frame", type=int)
    s.add_argument("--png")
    a = p.parse_args()
    if a.cmd == "dumps" and a.csv and a.frame is None:
        p.error("--csv needs --frame")
    return cmd_passes(a) if a.cmd == "passes" else cmd_dumps(a)


if __name__ == "__main__":
    sys.exit(main())
