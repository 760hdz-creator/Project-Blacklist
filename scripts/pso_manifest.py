#!/usr/bin/env python3
"""PSO manifest tool (AOT shaders step 3, docs/AOT_SHADERS.md; capture format in
docs/AOT_SHADER_STATE.md "PSO manifest").

A run with BLACKLIST_PSO_MANIFEST=<path> appends one JSON line per PSO cache miss
(src/compat/live_draw/bl_pso_manifest.inc). This tool reads those files:

  pso_manifest.py dump      FILE...            counts and a few example lines
  pso_manifest.py merge     -o OUT FILE...     merge runs, drop duplicates (ignores "frame")
  pso_manifest.py programs  FILE...            per-program variant counts (VP bits, FP state)
  pso_manifest.py variants  -o OUT FILE...     unique shader variants, one JSON line each,
                                               {"stage":"vs"|"ps", ...}: the input for
                                               bl_shader_precompile --manifest
  pso_manifest.py check     --cache DIR FILE... which vs_cache/ps_cache names exist in a
                                               runtime shader cache directory

Manifests are game-derived: keep them under out/ or userdata/ (ignored), never commit them.
Python stdlib only. Run with .venv/Scripts/python -I.
"""
import argparse
import collections
import json
import os
import sys

# fields that identify a shader variant (everything the generated HLSL depends on)
VS_FIELDS = ("vp", "vp_n", "vp_slot", "bits", "bits_used", "vtex", "in", "stride", "packed", "vmode", "vs_cache")
PS_FIELDS = ("fp_struct", "fp_size", "ctrl", "cube", "alpha", "unnorm", "unnorm_dim", "fpc", "ps_cache")


def read(paths):
    """Yield (path, line number, record) for every valid JSON line; report bad lines."""
    for p in paths:
        with open(p, encoding="utf-8", errors="replace") as f:
            for n, line in enumerate(f, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    yield p, n, json.loads(line)
                except json.JSONDecodeError as e:
                    print(f"{p}:{n}: bad line ({e.msg}), skipped", file=sys.stderr)


def identity(rec):
    return json.dumps({k: v for k, v in rec.items() if k != "frame"}, sort_keys=True)


def unique(paths):
    seen = {}
    for _, _, r in read(paths):
        k = identity(r)
        if k not in seen or r.get("frame", 1 << 62) < seen[k].get("frame", 1 << 62):
            seen[k] = r
    return list(seen.values())


def variant(rec, fields):
    return tuple((k, json.dumps(rec.get(k), sort_keys=True)) for k in fields)


def cmd_dump(a):
    recs = unique(a.files)
    vs = {variant(r, VS_FIELDS) for r in recs}
    ps = {variant(r, PS_FIELDS) for r in recs}
    print(f"PSO records: {len(recs)} unique ({sum(1 for r in recs if not r.get('pso_ok'))} with pso_ok=0)")
    print(f"programs: VP {len({r['vp'] for r in recs})}, FP {len({r.get('fp_struct') or r['fp'] for r in recs})} "
          f"(raw FP bytes {len({r['fp'] for r in recs})}; fp_struct ignores per-material inline constants)")
    print(f"shader variants: VS {len(vs)}, PS {len(ps)}")
    print(f"PSO keys: {len({r['key'] for r in recs})}, csv keys: {len({r.get('csv_key') for r in recs})}")
    for k in ("fpc", "vmode", "rt", "alpha"):
        c = collections.Counter(json.dumps(r.get(k)) for r in recs)
        print(f"  {k}: " + ", ".join(f"{v} x{n}" for v, n in c.most_common(8)))
    for r in recs[:a.examples]:
        print(json.dumps(r, sort_keys=True))


def cmd_merge(a):
    recs = sorted(unique(a.files), key=lambda r: (r.get("frame", 0), r.get("key", "")))
    with open(a.out, "w", encoding="utf-8") as f:
        for r in recs:
            f.write(json.dumps(r, sort_keys=True) + "\n")
    print(f"wrote {len(recs)} unique records to {a.out}", file=sys.stderr)


def cmd_programs(a):
    recs = unique(a.files)
    vp = collections.defaultdict(set)
    fp = collections.defaultdict(set)
    for r in recs:
        vp[r["vp"]].add((r.get("bits"), r.get("vtex"), r.get("in"), r.get("stride")))
        fp[r.get("fp_struct") or r["fp"]].add((r.get("ctrl"), r.get("cube"), r.get("alpha"), r.get("unnorm")))
    print(f"VP programs {len(vp)}; variants per program: " +
          ", ".join(f"{k}:{v}" for k, v in sorted(collections.Counter(len(s) for s in vp.values()).items())))
    for h, s in sorted(vp.items(), key=lambda x: -len(x[1]))[:a.top]:
        bits = sorted({b for b, *_ in s})
        print(f"  vp {h}: {len(s)} variants, branch bits {', '.join(bits[:12])}{' ...' if len(bits) > 12 else ''}")
    print(f"FP programs (folded microcode, by fp_struct when present) {len(fp)}; variants per program: " +
          ", ".join(f"{k}:{v}" for k, v in sorted(collections.Counter(len(s) for s in fp.values()).items())))
    for h, s in sorted(fp.items(), key=lambda x: -len(x[1]))[:a.top]:
        print(f"  fp {h}: {len(s)} variants (ctrl, cube, alpha, unnorm) {sorted(s)[:4]}")


def cmd_variants(a):
    recs = unique(a.files)
    out = {}
    for r in recs:
        for stage, fields in (("vs", VS_FIELDS), ("ps", PS_FIELDS)):
            v = {"stage": stage}
            v.update({k: r.get(k) for k in fields})
            k = json.dumps(v, sort_keys=True)
            if k not in out:
                v["first_frame"] = r.get("frame")
                v["psos"] = 0
                out[k] = v
            out[k]["psos"] += 1
    with open(a.out, "w", encoding="utf-8") as f:
        for v in sorted(out.values(), key=lambda v: (v["stage"], v.get("vp") or v.get("fp"))):
            f.write(json.dumps(v, sort_keys=True) + "\n")
    n = collections.Counter(v["stage"] for v in out.values())
    print(f"wrote {n['vs']} VS and {n['ps']} PS variants to {a.out}", file=sys.stderr)


def cmd_check(a):
    have = {os.path.splitext(f)[0] for f in os.listdir(a.cache)} if os.path.isdir(a.cache) else set()
    recs = unique(a.files)
    for stage in ("vs_cache", "ps_cache"):
        names = {r.get(stage) for r in recs if r.get(stage)}
        hit = names & have
        print(f"{stage}: {len(hit)}/{len(names)} present in {a.cache}")
        for n in sorted(names - have)[:a.top]:
            print(f"  missing {n}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("dump"); p.add_argument("files", nargs="+"); p.add_argument("--examples", type=int, default=2)
    p.set_defaults(fn=cmd_dump)
    p = sub.add_parser("merge"); p.add_argument("-o", "--out", required=True); p.add_argument("files", nargs="+")
    p.set_defaults(fn=cmd_merge)
    p = sub.add_parser("programs"); p.add_argument("files", nargs="+"); p.add_argument("--top", type=int, default=10)
    p.set_defaults(fn=cmd_programs)
    p = sub.add_parser("variants"); p.add_argument("-o", "--out", required=True); p.add_argument("files", nargs="+")
    p.set_defaults(fn=cmd_variants)
    p = sub.add_parser("check"); p.add_argument("--cache", required=True); p.add_argument("files", nargs="+")
    p.add_argument("--top", type=int, default=10)
    p.set_defaults(fn=cmd_check)
    a = ap.parse_args()
    try:
        a.fn(a)
    except BrokenPipeError:
        pass


if __name__ == "__main__":
    main()
