#!/usr/bin/env python3
"""Symbolize out/hostprof.txt (BLACKLIST_HOSTPROF, src/compat/host_prof.cpp) with an lld-link /MAP file.

    python scripts/hostprof_sym.py out/hostprof.txt build/d3d12/ProjectBlacklist.map [--top 25]

Every "exe+0x..." sample line becomes the enclosing symbol from the map; per thread the samples are summed
per function and the top functions printed. The map needs BL_PERF_PROFILE=ON (CMakeLists adds /MAP).
"""
import argparse
import bisect
import collections
import re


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
            if loc.startswith("exe+0x"):
                per[thread][name(int(loc[6:], 16))] += n
            else:
                per[thread][loc.split("+")[0]] += n
    for t, c in per.items():
        tot = sum(c.values())
        if tot < 50:
            continue
        print("\n" + t)
        for fn, n in c.most_common(a.top):
            print(f"  {n:8d} {100.0 * n / tot:5.1f}%  {fn}")


if __name__ == "__main__":
    main()
