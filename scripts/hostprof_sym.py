#!/usr/bin/env python3
"""Symbolize out/hostprof.txt (BLACKLIST_HOSTPROF, src/compat/host_prof.cpp) with an lld-link /MAP file.

    python scripts/hostprof_sym.py out/hostprof.txt build/d3d12/ProjectBlacklist.map [--top 25]

Every "exe+0x..." sample line becomes the enclosing symbol from the map; per thread the samples are summed
per function and the top functions printed. The map needs BL_PERF_PROFILE=ON (CMakeLists adds /MAP).

    python scripts/hostprof_sym.py out/hostprof.txt build/d3d12/ProjectBlacklist.map --lines sink_end_impl \
        [--thread NAME] [--exe build/d3d12/ProjectBlacklist.exe]

--lines FUNC: per source line inside FUNC (summed over every thread, or only threads whose name contains
--thread), via llvm-symbolizer and the PDB. Needs a build with -DBL_LINE_PROFILE=ON (line info only for the
patched rsx_live_draw.c).
"""
import argparse
import bisect
import collections
import os
import re
import shutil
import subprocess


def load_map(path):
    """lld-link /MAP (MSVC layout): ' 0001:1ae31760       texture_srv_slot   000000015ae32760   lib:obj'.
    Section 0001 = code; the VA column minus the preferred load address is the RVA. No sizes: a symbol
    extends to the next one."""
    syms = []
    image_base = 0x140000000
    pat = re.compile(r"^\s*0001:[0-9a-fA-F]{8}\s+(\S+)\s+([0-9a-fA-F]{16})\b")
    with open(path, errors="replace") as f:
        for line in f:
            if "Preferred load address is" in line:
                image_base = int(line.split()[-1], 16)
                continue
            m = pat.match(line)
            if m:
                syms.append((int(m.group(2), 16) - image_base, 0, m.group(1)))
    syms.sort()
    return syms


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("prof")
    ap.add_argument("map")
    ap.add_argument("--top", type=int, default=25)
    ap.add_argument("--lines", metavar="FUNC", help="per-source-line view of one function (needs BL_LINE_PROFILE)")
    ap.add_argument("--thread", default=None, help="with --lines: only threads whose header contains this")
    ap.add_argument("--exe", default="build/d3d12/ProjectBlacklist.exe")
    a = ap.parse_args()
    syms = load_map(a.map)
    starts = [s[0] for s in syms]

    def name(off):
        i = bisect.bisect_right(starts, off) - 1
        if i < 0:
            return "?"
        s, size, n = syms[i]
        return n if (size == 0 or off < s + size + 0x10000) else "?"

    thread = None
    rips = collections.Counter()
    per = collections.OrderedDict()
    head = {}
    with open(a.prof) as f:
        for line in f:
            if line.startswith("thread "):
                thread = line.strip()
                per[thread] = collections.Counter()
                continue
            m = re.match(r"\s+(\d+)\s+[\d.]+%\s+(\S+)", line)
            if not (m and thread):
                if line.startswith("hostprof"):
                    print(line.strip())
                continue
            n, loc = int(m.group(1)), m.group(2)
            if a.lines:
                if loc.startswith("exe+0x") and (a.thread is None or a.thread in thread):
                    off = int(loc[6:], 16)
                    if name(off) == a.lines:
                        rips[off] += n
                continue
            if loc.startswith("exe+0x"):
                per[thread][name(int(loc[6:], 16))] += n
            else:
                per[thread][loc.split("+")[0]] += n
    if a.lines:
        return show_lines(a, rips)
    for t, c in per.items():
        tot = sum(c.values())
        if tot < 50:
            continue
        print("\n" + t)
        for fn, n in c.most_common(a.top):
            print(f"  {n:8d} {100.0 * n / tot:5.1f}%  {fn}")



def show_lines(a, rips):
    tool = shutil.which("llvm-symbolizer") or r"C:\Program Files\LLVM\bin\llvm-symbolizer.exe"
    if not os.path.exists(tool):
        raise SystemExit("llvm-symbolizer not found")
    offs = sorted(rips)
    if not offs:
        raise SystemExit(f"no samples in {a.lines}")
    base = 0x140000000
    inp = "".join(f"0x{base + o:x}\n" for o in offs)
    out = subprocess.run([tool, f"--obj={a.exe}", "--no-inlines"], input=inp, capture_output=True,
                         text=True).stdout
    blocks = [b.strip().splitlines() for b in out.strip().split("\n\n")]
    per = collections.Counter()
    for o, b in zip(offs, blocks):
        m = re.match(r"(.*):(\d+):\d+$", b[1]) if len(b) > 1 else None
        per[f"{os.path.basename(m.group(1))}:{m.group(2)}" if m else "?"] += rips[o]
    tot = sum(rips.values())
    print(f"{a.lines}: {tot} samples in {len(offs)} addresses")
    for loc, n in per.most_common(a.top):
        print(f"  {n:8d} {100.0 * n / tot:5.1f}%  {loc}")


if __name__ == "__main__":
    main()
