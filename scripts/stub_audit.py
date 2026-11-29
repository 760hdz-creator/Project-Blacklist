#!/usr/bin/env python3
"""stub_audit.py - which HLE functions the game imports are stubs that fake success.

A recompiled title calls its PRX imports through HLE handlers. When a handler
is a stub (returns CELL_OK and does nothing) the game carries on as if the work
happened: lost jobs, objects that never fill in, callbacks that never fire.
Several Blacklist hangs had exactly this shape (cellSpursJoinTask2,
cellFiberPpuContext*, TryJoinTask2). This tool lists every import, finds the
handler that will run, reads its body and classifies it:

  REAL        does work (calls, loops, memory writes beyond the return value)
  STUB-OK     only returns 0 / CELL_OK (maybe after logging) -> fakes success
  STUB-ERR    only returns an error constant
  STUB-NOTE   body says stub / TODO / not implemented, even if it does a little
  UNRESOLVED  no handler registered: the runtime fakes CELL_OK at run time
  NOT-FOUND   registered, but the body was not found in the scanned sources
  LLE         library runs lifted firmware code (e.g. libspurs_jq), not an HLE handler

Rows are ranked by static call sites of the import stub in the lifted code
(src/gen/ppu), so the stubs the game leans on come first.

Inputs (defaults are this repo's layout):
  --imports out/lift/EBOOT.imports.json   [{library, nid, stub}]
  --names   out/symbols/nid_found.json    {nid: name}
  --src     external/ps3recomp src/compat (scanned for definitions and registrations)
  --gen     src/gen/ppu                   (call-site counts)
Usage:
  python scripts/stub_audit.py [--only stub] [--csv out/stub_audit.csv]
Generic for any ps3recomp title with the same lift outputs.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import sys
from collections import Counter

DEF_RE = re.compile(r"^[A-Za-z_][\w \t\*]*?\b([A-Za-z_]\w*)\s*\(([^;{}]*)\)\s*\{", re.M)
REG_CTX_RE = re.compile(r'ps3_hle_register(?:_ctx)?\s*\(\s*(?:0x([0-9A-Fa-f]+)u?|ps3_compute_nid\("\w+"\)|\w+)\s*,\s*"(\w+)"\s*,\s*(?:\(void\*\))?\s*&?(\w+)\s*\)')
TABLE_RE = re.compile(r'\{\s*"(\w+)"\s*,\s*&?(\w+)\s*\}')     # { "name", handler } registration tables
NOTE_RE = re.compile(r"\b(stub|todo|not implemented|unimplemented|fake|placeholder|no-?op)\b", re.I)
RET_RE = re.compile(r"\breturn\b([^;]*);")
COMMENT_RE = re.compile(r"/\*.*?\*/|//[^\n]*", re.S)
LOG_CALL_RE = re.compile(r"\b(printf|fprintf|puts|PS3_LOG\w*|LOG_\w+|log_\w+|SYS_LOG\w*|TRACE\w*|UNUSED|\(void\))\b")
ERROR_RE = re.compile(r"0x8\w{7}|CELL_\w*E[A-Z]+\w*|ERROR", re.I)


def scan_sources(roots):
    defs = {}        # name -> (path, line, body)
    regs = {}        # export name -> handler function name
    reg_nids = {}    # literal NID in a registration -> export name
    for root in roots:
        for dp, dn, fn in os.walk(root):
            parts = dp.replace("\\", "/").split("/")
            if "tests" in parts or "gen" in parts:
                continue
            for f in fn:
                if not f.endswith((".c", ".cpp", ".cc", ".inc", ".h")):
                    continue
                p = os.path.join(dp, f)
                try:
                    s = open(p, encoding="utf-8", errors="replace").read()
                except OSError:
                    continue
                for m in REG_CTX_RE.finditer(s):
                    regs[m.group(2)] = m.group(3)
                    if m.group(1):
                        reg_nids[int(m.group(1), 16)] = m.group(2)
                if "register" in s:
                    for m in TABLE_RE.finditer(s):
                        regs.setdefault(m.group(1), m.group(2))
                for m in DEF_RE.finditer(s):
                    name = m.group(1)
                    if name in ("if", "for", "while", "switch", "return", "sizeof"):
                        continue
                    i, depth = m.end(), 1
                    while i < len(s) and depth:
                        c = s[i]
                        if c == "{":
                            depth += 1
                        elif c == "}":
                            depth -= 1
                        i += 1
                    body = s[m.end():i - 1]
                    prev = defs.get(name)
                    # prefer the longer body (a real definition over a weak fallback)
                    if prev is None or len(body) > len(prev[2]):
                        defs[name] = (p, s[:m.start()].count("\n") + 1, body)
    return defs, regs, reg_nids


def classify(body: str) -> str:
    raw = body
    code = COMMENT_RE.sub("", body)
    stmts = [x.strip() for x in code.replace("\n", " ").split(";") if x.strip()]
    note = bool(NOTE_RE.search(raw))
    rets = RET_RE.findall(code + ";")
    other = [x for x in stmts if not x.startswith("return") and not LOG_CALL_RE.search(x)
             and not re.match(r"^\(void\)\s*\w+$", x)]
    # ctx-style handlers set gpr[3] instead of returning
    gpr3 = re.findall(r"gpr\[3\]\s*=\s*([^;]+)", code)
    other = [x for x in other if not re.search(r"gpr\[3\]\s*=", x) and not re.match(r"^\w+\s*=\s*\w+->gpr\[\d+\]", x)
             and not re.match(r"^(u?int\d+_t|s32|u32|u64|s64|int|unsigned|auto|const)\b[^=]*=\s*[^()]*$", x)]
    if not other:
        vals = [r.strip() for r in rets] + [g.strip() for g in gpr3]
        if vals and all(ERROR_RE.search(v) for v in vals if v):
            return "STUB-ERR"
        if all(v in ("", "0", "CELL_OK", "0u", "(uint64_t)0", "0ULL", "true") or v.endswith("CELL_OK") for v in vals):
            return "STUB-OK" if vals or not stmts else "STUB-OK"
    return "STUB-NOTE" if note and len(other) <= 3 else "REAL"


NID_SUFFIX = bytes.fromhex("6759659904250490566427499489741A")


def nid_of(name: str) -> str:
    return "0x%08x" % int.from_bytes(hashlib.sha1(name.encode() + NID_SUFFIX).digest()[:4], "little")


def call_sites(gen_dir, stubs):
    """Count references to each import stub (func_XXXXXXXX) in the lifted code."""
    counts = Counter()
    if not os.path.isdir(gen_dir) or not stubs:
        return counts, False
    want = {f"func_{int(s, 16):08X}".encode() for s in stubs}
    prefixes = sorted({w[:9] for w in want})          # e.g. b"func_019D"
    pat = re.compile(rb"(?:" + b"|".join(re.escape(x) for x in prefixes) + rb")[0-9A-F]{4}")
    for f in os.listdir(gen_dir):
        if not f.endswith(".cpp"):
            continue
        with open(os.path.join(gen_dir, f), "rb") as fh:
            data = fh.read()
        for m in pat.finditer(data):
            tok = m.group(0)
            if tok in want:
                counts[tok.decode()] += 1
    return counts, True


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--imports", default="out/lift/EBOOT.imports.json")
    ap.add_argument("--names", default="out/symbols/nid_found.json")
    ap.add_argument("--src", nargs="*", default=["external/ps3recomp/libs", "external/ps3recomp/runtime", "src/compat"])
    ap.add_argument("--gen", default="src/gen/ppu")
    ap.add_argument("--lle", nargs="*", default=["cellSpursJq=src/gen/prx/libspurs_jq"],
                    help="LIB=DIR: imports of LIB run lifted firmware code (class LLE) when DIR exists")
    ap.add_argument("--only", choices=["stub", "real", "all"], default="all")
    ap.add_argument("--csv")
    a = ap.parse_args()

    imports = json.load(open(a.imports, encoding="utf-8"))
    defs, regs, reg_nids = scan_sources(a.src)
    # NID -> name: generated HLE table, then hashes of every known identifier, then nid_found.json
    names = dict(reg_nids)
    table = os.path.join(a.gen, "ppu_hle_nids.cpp")
    if os.path.exists(table):
        for m in re.finditer(r'ps3_hle_register\(0x([0-9A-Fa-f]+)u?, "(\w+)"', open(table, encoding="utf-8").read()):
            names[int(m.group(1), 16)] = m.group(2)
    for n in list(defs) + list(regs):
        names.setdefault(int(nid_of(n), 16), n)
    if os.path.exists(a.names):
        for k, v in json.load(open(a.names, encoding="utf-8")).items():
            names.setdefault(int(k, 16), v)
    counts, have_counts = call_sites(a.gen, [i["stub"] for i in imports])

    rows = []
    for imp in imports:
        nid = int(imp["nid"], 16)
        name = names.get(nid, "")
        stub_fn = f"func_{int(imp['stub'], 16):08X}"
        calls = max(0, counts.get(stub_fn, 0) - 2) if have_counts else -1   # minus its own decl + def
        handler = regs.get(name) or (name if name in defs else "")
        lle = dict(x.split("=", 1) for x in a.lle)
        if imp["library"] in lle and os.path.isdir(lle[imp["library"]]):
            cls, where = "LLE", f"lifted firmware ({lle[imp['library']]})"
        elif not name:
            cls, where = "UNRESOLVED", "no name for NID"
        elif not handler:
            cls, where = "UNRESOLVED", "no handler (runtime fakes CELL_OK)"
        elif handler not in defs:
            cls, where = "NOT-FOUND", handler
        else:
            p, ln, body = defs[handler]
            cls, where = classify(body), f"{os.path.relpath(p).replace(os.sep, '/')}:{ln}" + (f" ({handler})" if handler != name else "")
        rows.append({"class": cls, "calls": calls, "library": imp["library"], "nid": imp["nid"], "name": name or "?", "where": where})

    order = {"UNRESOLVED": 0, "STUB-OK": 1, "STUB-NOTE": 2, "NOT-FOUND": 3, "STUB-ERR": 4, "LLE": 5, "REAL": 6}
    rows.sort(key=lambda r: (order[r["class"]], -r["calls"], r["name"]))
    if a.only == "stub":
        rows = [r for r in rows if r["class"] not in ("REAL", "LLE")]
    elif a.only == "real":
        rows = [r for r in rows if r["class"] == "REAL"]

    tally = Counter(r["class"] for r in rows)
    print(f"{len(imports)} imports: " + ", ".join(f"{k} {tally[k]}" for k in order if tally[k])
          + ("" if have_counts else "  (no call counts: --gen not found)"))
    cur = None
    for r in rows:
        if r["class"] != cur:
            cur = r["class"]
            print(f"\n{cur}")
        print(f"  {r['calls']:>5}  {r['library']:<16} {r['name']:<40} {r['where']}")
    if a.csv:
        with open(a.csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()) if rows else ["class"])
            w.writeheader()
            w.writerows(rows)
        print(f"\nCSV: {a.csv}", file=sys.stderr)


if __name__ == "__main__":
    main()
