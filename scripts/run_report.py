#!/usr/bin/env python3
"""One-page summary of a ProjectBlacklist run log (and optionally its frame dumps).

    .venv/Scripts/python -I scripts/run_report.py out/m5/fb_run49.log [--frames out/m5/ld_fb_run49]

A run log is millions of lines; this reads it once (streaming) and prints what every
run review asks first:
  - progress: last live-draw frame, the frame reached at each [WATCHDOG] mark and
    the frame rate between marks (the log has no timestamps; the watchdog marks and
    the frame-dump file times are the clocks)
  - stalls and faults: FIFO resyncs (jump-park / unmapped-JUMP), long event-flag
    waits, lwmutex blocks and owners, assertions, synthesised SPU stops
  - the state at the last watchdog mark: threads in HLE, blocked lwmutexes, fiber
    contexts
  - pad events (PAD_SCRIPT presses, PADSWEEP steps)
  - [PROF] profile: busy threads only (a thread that sits 100% on one entry is idle)
  - frame dumps: count, time span, frames/s, and mean brightness of the last frame,
    whole and lower half (the black-world check)

Standard library only.
"""
import argparse
import os
import re
import sys
from collections import Counter, OrderedDict

RE_FRAME = re.compile(rb"^\[live-draw\] frame (\d+) ")
RE_WD = re.compile(rb"^\[WATCHDOG\] ---- (\d+) s ----")
RE_PROF_TID = re.compile(rb"^\[PROF\] guest-tid (\d+): (\d+) samples")
RE_PROF_ROW = re.compile(rb"^\[PROF\]\s+([\d.]+)%\s+(.*)$")
RE_SURF = re.compile(rb"^\[surfsz\] new live surface (\d+):0x([0-9A-Fa-f]+) (\d+)x(\d+)")
RE_DROP = re.compile(rb"drop\{([^}]*)\}")
RE_DECODEFAIL = re.compile(rb"decodefail=(\d+)")

COUNTERS = OrderedDict([
    ("jump-park resync", rb"FIFO resync (jump-park)"),
    ("unmapped-JUMP resync", rb"FIFO resync (unmapped-JUMP)"),
    ("other FIFO resync", rb"[cellGcmSys] FIFO resync ("),
    ("LONG flag_wait (>20 s)", rb"[evt] LONG flag_wait"),
    ("lwmutex contention (first 40)", rb"[LWM-BLOCK]"),
    ("EDGE/SDK assertion", rb"ASSERTION FAILURE"),
    ("synthesised SPU stop", rb"synthesised stop"),
    ("null call", rb"null-call"),
    ("SPU dispatch MISS", rb"dispatch MISS"),
    ("event queue FULL", rb"FULL -> EBUSY"),
    ("fiber-ctx warning", rb"[fiber-ctx] WARNING"),
    ("surface table full", rb"surface table full"),
])
MILESTONES = OrderedDict([
    ("menu.umd opened", rb"menu.umd"),
    ("pad polling began", rb"GetData polling begins"),
    ("Aborted", rb"Aborted."),
])


def mean_brightness(path):
    """(whole, lower half) mean of a binary P6 PPM, or None."""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return None
    parts = data.split(b"\n", 3)
    if len(parts) < 4 or parts[0] != b"P6":
        return None
    w, h = map(int, parts[1].split())
    px = parts[3][: w * h * 3]
    if len(px) < w * h * 3:
        return None
    half = (h // 2) * w * 3
    whole = sum(px[::97]) / max(1, len(px[::97]))
    lower = px[half:]
    low = sum(lower[::97]) / max(1, len(lower[::97]))
    return whole, low


def frames_report(d):
    try:
        names = sorted(n for n in os.listdir(d) if n.endswith(".ppm"))
    except OSError as e:
        print(f"  frames: cannot read {d}: {e}")
        return
    if not names:
        print(f"  frames: none in {d}")
        return
    def num(n):
        m = re.search(r"(\d+)", n)
        return int(m.group(1)) if m else 0
    first, last = names[0], names[-1]
    t0 = os.path.getmtime(os.path.join(d, first))
    t1 = os.path.getmtime(os.path.join(d, last))
    n0, n1 = num(first), num(last)
    rate = (n1 - n0) / (t1 - t0) if t1 > t0 else 0.0
    print(f"  frame dumps: {len(names)} files, frames {n0}..{n1} over {t1 - t0:.0f} s "
          f"= {rate:.1f} frames/s (dump times)")
    # Frame rate over the last few dumps (the gameplay end of the run).
    tail = names[-6:]
    if len(tail) >= 2:
        ta = os.path.getmtime(os.path.join(d, tail[0]))
        tb = os.path.getmtime(os.path.join(d, tail[-1]))
        if tb > ta:
            print(f"  last {len(tail)} dumps: {(num(tail[-1]) - num(tail[0])) / (tb - ta):.1f} frames/s")
    b = mean_brightness(os.path.join(d, last))
    if b:
        print(f"  last frame {last}: mean brightness {b[0]:.1f}, lower half {b[1]:.1f} (0-255)")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("log")
    ap.add_argument("--frames", help="LD_FRAME_DUMP directory of the run")
    ap.add_argument("--prof-rows", type=int, default=4, help="rows per busy thread")
    a = ap.parse_args()

    counts = Counter()
    first_line = {}
    milestones = {}
    last_frame = 0
    marks = []                       # (seconds, frame at mark)
    pad = []
    last_wd_block = []
    in_wd = False
    prof = OrderedDict()             # tid -> [samples, rows]
    cur_tid = None
    nlines = 0
    last_frame_line = b""
    surfaces = set()                 # (location, offset, w, h)
    surf_sizes = Counter()
    surf_lines = 0

    with open(a.log, "rb") as f:
        for line in f:
            nlines += 1
            m = RE_FRAME.match(line)
            if m:
                last_frame = int(m.group(1))
                last_frame_line = line
                in_wd = False
                continue
            m = RE_SURF.match(line)
            if m:
                surf_lines += 1
                w, h = int(m.group(3)), int(m.group(4))
                surfaces.add((int(m.group(1)), int(m.group(2), 16), w, h))
                surf_sizes[f"{w}x{h}"] += 1
                continue
            m = RE_WD.match(line)
            if m:
                marks.append((int(m.group(1)), last_frame))
                last_wd_block = []
                in_wd = True
                continue
            if in_wd:
                if line.startswith(b"[WATCHDOG]   guest-tid") and (b"in HLE" in line or b"blocked on" in line):
                    last_wd_block.append(line.rstrip().decode("latin-1"))
                elif line.startswith(b"[WATCHDOG]   fiber-ctx"):
                    last_wd_block.append(line.rstrip().decode("latin-1"))
            if line.startswith(b"[cellPad] PAD_SCRIPT t=") or line.startswith(b"[PADSWEEP]"):
                pad.append(line.rstrip().decode("latin-1"))
            if line.startswith(b"[PROF]"):
                m = RE_PROF_TID.match(line)
                if m:
                    cur_tid = int(m.group(1))
                    prof[cur_tid] = [int(m.group(2)), []]
                else:
                    m = RE_PROF_ROW.match(line)
                    if m and cur_tid is not None:
                        prof[cur_tid][1].append((float(m.group(1)), m.group(2).decode("latin-1")))
                continue
            for name, pat in COUNTERS.items():
                if pat in line:
                    counts[name] += 1
                    first_line.setdefault(name, nlines)
            for name, pat in MILESTONES.items():
                if name not in milestones and pat in line:
                    milestones[name] = nlines

    print(f"== {a.log}: {nlines:,} lines, {os.path.getsize(a.log) / 1e6:.1f} MB")
    print(f"  last live-draw frame: {last_frame}")
    if marks:
        prev_s, prev_f = 0, 0
        for s, fr in marks:
            rate = (fr - prev_f) / (s - prev_s) if s > prev_s else 0.0
            print(f"  watchdog {s:>5} s: frame {fr:>6}  ({rate:5.1f} frames/s since previous mark)")
            prev_s, prev_f = s, fr
        if marks[-1][1] == (marks[-2][1] if len(marks) > 1 else -1):
            print("  !! no new frames between the last two watchdog marks: STALLED")
    for name, ln in milestones.items():
        print(f"  {name}: line {ln}")
    missing = [n for n in MILESTONES if n not in milestones and n != "Aborted"]
    if missing:
        print(f"  not reached: {', '.join(missing)}")

    print("-- events")
    any_ev = False
    for name in COUNTERS:
        if counts[name]:
            any_ev = True
            print(f"  {name:30s} {counts[name]:>8}  (first at line {first_line[name]})")
    if not any_ev:
        print("  none")

    if last_frame_line:
        print("-- live-draw (cumulative, last frame line)")
        m = RE_DROP.search(last_frame_line)
        if m:
            print(f"  drop: {m.group(1).decode('latin-1')}")
        m = RE_DECODEFAIL.search(last_frame_line)
        if m:
            print(f"  textures decodefail: {m.group(1).decode()}")
    if surf_lines:
        print(f"-- render targets: {surf_lines} 'new live surface' lines, {len(surfaces)} distinct "
              f"location:offset WxH keys (log may be capped by new_logs)")
        for size, n in surf_sizes.most_common(10):
            print(f"  {n:>6}  {size}")

    if last_wd_block:
        print("-- state at the last watchdog mark")
        for l in last_wd_block:
            print("  " + l.replace("[WATCHDOG]   ", ""))

    if pad:
        print(f"-- pad ({len(pad)} events)")
        for l in pad[:12]:
            print("  " + l)
        if len(pad) > 12:
            print(f"  ... {len(pad) - 12} more")

    if prof:
        print("-- profile (busy threads; a thread at >=97% on one entry is treated as idle)")
        idle = []
        for tid, (n, rows) in prof.items():
            if not rows or rows[0][0] >= 97.0:
                idle.append(tid)
                continue
            print(f"  guest-tid {tid} ({n} samples)")
            for pct, what in rows[: a.prof_rows]:
                print(f"    {pct:5.1f}%  {what}")
        if idle:
            print(f"  idle/blocked: {', '.join(str(t) for t in idle)}")

    if a.frames:
        print("-- frames")
        frames_report(a.frames)


if __name__ == "__main__":
    sys.exit(main())
