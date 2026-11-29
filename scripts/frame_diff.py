#!/usr/bin/env python3
"""frame_diff.py - compare one frame of two RSX_DRAW_CSV captures (A/B runs).

Typical use: the same scene captured with a fix on and off (LD_ALIAS_FMT=0/1,
BLACKLIST_ZETA_CAP=0/64, ...), or two frames of one capture. Draws are aligned
by their identity (PSO key, primitive, colour targets, texture addresses) with a
sequence matcher, so an inserted or dropped draw does not shift every later row.

Reports:
  - draws only in A / only in B (with their pass context)
  - matched draws whose outcome, vertex count, targets, textures/formats,
    blend/depth state or decoded vertex hash changed
  - frame_inspect findings present in only one side (FMT/ZFMT/STALE/LOOP/MASK)

Usage:
  python scripts/frame_diff.py A.csv B.csv [--frame-a N] [--frame-b M] [--max 60]
  python scripts/frame_diff.py run.csv run.csv --frame-a 15500 --frame-b 15501
Defaults: first frame of each capture. Offline, generic for ps3recomp live-draw captures.
"""
from __future__ import annotations

import argparse
import difflib
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import frame_inspect as fi  # noqa: E402

STATE_FIELDS = ["outcome", "verts", "blend", "dtest", "dwrite", "dfunc", "cull", "cmask", "vp_hash"]
DREF = re.compile(r"\bd\d+\b")


def identity(d: fi.Draw):
    """What makes two draws 'the same draw' across runs (stable across frames)."""
    return (d.row.get("pso_key"), d.row.get("prim"),
            tuple(off for _, _, off in d.written),
            tuple((t.unit, t.off) for t in d.texs))


def loose_identity(d: fi.Draw):
    return (d.row.get("pso_key"), d.row.get("prim"))


def describe(d: fi.Draw):
    tg = " ".join(f"{p}=0x{off:08X}" for p, _, off in d.written) or "(no color)"
    return f"d{d.gid} #{d.local} {d.row.get('outcome')} prim {d.row.get('prim')} v{d.row.get('verts')} {tg} pso {d.row.get('pso_key')}"


def tex_map(d: fi.Draw):
    return {t.unit: (t.off, t.fmt, t.w, t.h) for t in d.texs}


def draw_changes(a: fi.Draw, b: fi.Draw):
    out = []
    for k in STATE_FIELDS:
        if a.row.get(k) != b.row.get(k):
            out.append(f"{k} {a.row.get(k)} -> {b.row.get(k)}")
    wa = [(p, off) for p, _, off in a.written]
    wb = [(p, off) for p, _, off in b.written]
    if wa != wb:
        out.append(f"targets {wa} -> {wb}")
    if a.sfmt != b.sfmt:
        out.append(f"surface fmt {fi.surf_fmt_info(a.sfmt)[0]} -> {fi.surf_fmt_info(b.sfmt)[0]}")
    ta, tb = tex_map(a), tex_map(b)
    for u in sorted(set(ta) | set(tb)):
        if ta.get(u) != tb.get(u):
            fa = f"0x{ta[u][0]:08X} {fi.tex_fmt_info(ta[u][1])[0]} {ta[u][2]}x{ta[u][3]}" if u in ta else "-"
            fb = f"0x{tb[u][0]:08X} {fi.tex_fmt_info(tb[u][1])[0]} {tb[u][2]}x{tb[u][3]}" if u in tb else "-"
            out.append(f"u{u} {fa} -> {fb}")
    return out


def finding_keys(findings, fd):
    """Findings keyed position-independently: (kind, text, local draw index)."""
    local = {d.gid: d.local for d in fd}
    return {(f.kind, DREF.sub("d?", f.text), local.get(f.draw, -1)): f for f in findings}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("a")
    ap.add_argument("b")
    ap.add_argument("--frame-a", type=int)
    ap.add_argument("--frame-b", type=int)
    ap.add_argument("--max", type=int, default=60, help="max lines per section")
    ap.add_argument("--consts", action="store_true", help="also compare const_hash (changes with the camera every frame)")
    args = ap.parse_args()
    if args.consts:
        STATE_FIELDS.append("const_hash")

    da, ma = fi.load_csv(args.a)
    db, mb = (da, ma) if os.path.abspath(args.a) == os.path.abspath(args.b) else fi.load_csv(args.b)
    if not da or not db:
        sys.exit("no draw rows")
    fa = args.frame_a if args.frame_a is not None else min(d.frame for d in da)
    fb = args.frame_b if args.frame_b is not None else min(d.frame for d in db)
    A = fi.analyse(da, ma, fa)
    # analyse() renumbers .local in place; B may share Draw objects with A only
    # for different frames, so the two results do not interfere.
    B = fi.analyse(db, mb, fb)
    fda, fdb = A[0], B[0]
    if not fda or not fdb:
        sys.exit(f"frame missing: A {fa} has {len(fda)} draws, B {fb} has {len(fdb)}")

    print(f"A: {os.path.basename(args.a)} frame {fa}: {len(fda)} draws")
    print(f"B: {os.path.basename(args.b)} frame {fb}: {len(fdb)} draws")

    sm = difflib.SequenceMatcher(a=[identity(d) for d in fda], b=[identity(d) for d in fdb], autojunk=False)
    pairs, only_a, only_b = [], [], []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            pairs += list(zip(fda[i1:i2], fdb[j1:j2]))
            continue
        # inside a replaced block, pair draws that share PSO + primitive in order
        ra, rb = fda[i1:i2], fdb[j1:j2]
        sm2 = difflib.SequenceMatcher(a=[loose_identity(d) for d in ra], b=[loose_identity(d) for d in rb], autojunk=False)
        for t2, x1, x2, y1, y2 in sm2.get_opcodes():
            if t2 == "equal":
                pairs += list(zip(ra[x1:x2], rb[y1:y2]))
            else:
                only_a += ra[x1:x2]
                only_b += rb[y1:y2]

    changed = [(a, b, ch) for a, b in pairs for ch in [draw_changes(a, b)] if ch]
    print(f"aligned {len(pairs)}, changed {len(changed)}, only in A {len(only_a)}, only in B {len(only_b)}")

    def section(title, items):
        print(f"\n{title} ({len(items)})")
        for line in items[: args.max]:
            print("  " + line)
        if len(items) > args.max:
            print(f"  ... {len(items) - args.max} more (--max)")

    section("ONLY IN A", [describe(d) for d in only_a])
    section("ONLY IN B", [describe(d) for d in only_b])
    section("CHANGED", [f"d{a.gid} -> d{b.gid} (#{a.local}/#{b.local}, pso {a.row.get('pso_key')}): " + "; ".join(ch)
                        for a, b, ch in changed])

    ka, kb = finding_keys(A[3], fda), finding_keys(B[3], fdb)
    section("FINDINGS ONLY IN A", [f"{k[0]} #{k[2]} d{ka[k].draw}: {ka[k].text}" for k in sorted(set(ka) - set(kb), key=lambda k: k[2])])
    section("FINDINGS ONLY IN B", [f"{k[0]} #{k[2]} d{kb[k].draw}: {kb[k].text}" for k in sorted(set(kb) - set(ka), key=lambda k: k[2])])


if __name__ == "__main__":
    main()
