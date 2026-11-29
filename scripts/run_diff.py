#!/usr/bin/env python3
"""Compare two ProjectBlacklist runtime stderr logs in one streaming pass each.

    python3 scripts/run_diff.py A.log B.log [--symbols out/symbols/symbols.json] [--json OUT] [--max N]

Progress uses boot markers and the last live-draw frame. Milestone times are
the latest watchdog second and frame seen at that line. The first divergence
is the earliest changed first-seen milestone position or new diagnostic in B.
Call counts reflect printed entries, which may be sampled or capped.

Exit 0 if B reaches every A milestone and at least its last frame, with no
new diagnostic classes. Exit 1 on regression, or 2 on invalid input.
Standard library only.
"""
import argparse
import json
import os
import re
from collections import Counter, deque

import sys

# Sibling imports must work under the project's "python -I" convention (no script dir on sys.path).
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from run_report import COUNTERS, MILESTONES, RE_FRAME, RE_WD
from symbolize import Symbols, rewrite
from waitgraph import RE as WAIT_RE

BOOT = {name: token for name, token in MILESTONES.items() if name != "Aborted"}
BOOT["SPU job dispatched"] = b"[spurs-job] dispatch HIT"
DIAGNOSTIC = re.compile(
    rb"\b(?:warning|error|unmapped|bctr to NULL|NULL bctr|UNRESOLVED NID)\b|Aborted\.",
    re.I,
)
# Match the entry line, excluding return lines and watchdog/profile snapshots.
HLE_ENTRY = re.compile(rb"^\[(?:HLE|hle-shim)\]\s+([A-Za-z_]\w*)\(")
WAIT_CALLS = {name: re.compile(WAIT_RE[key].pattern.encode("ascii"))
              for name, key in (("event_queue_receive", "q_recv"),
                                ("event_flag_wait", "flag_wait"))}
HLE_SHIM_RETURN = re.compile(rb"^\[hle-shim\].*\) ->")
NUMBER = re.compile(
    rb"func_[0-9a-f]{8}\b|\b0x[0-9a-f]+\b|\b[0-9a-f]{8,16}\b"
    rb"|(?<![\w.])[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:e[+-]?\d+)?(?![\w.])"
    rb"|\b\d+(?=x\d+\b)|(?<=x)\d+\b",
    re.I,
)
CONTEXT = 2


# CELL error codes (0x8001xxxx sysutil, 0x8002xxxx gcm/spurs, ...) name the failure, not a
# moving value: keep them so a new error code in B is a new class, not a "#" collision.
CELL_ERROR = re.compile(rb"(?:0x)?80[0-9a-f]{6}", re.I)


def _mask(match):
    token = match.group(0)
    return token if CELL_ERROR.fullmatch(token) else b"#"


def normalize(line):
    return b" ".join(NUMBER.sub(_mask, line).split()).decode("utf-8", "replace")


def scan(path, baseline=None):
    frame = None
    second = None
    previous_second = previous_frame = 0
    milestones = {}
    marks = []
    errors = Counter()
    calls = Counter()
    recent = deque(maxlen=CONTEXT)
    divergence = None
    expected = list(baseline["milestones"]) if baseline is not None else []
    n = 0

    with open(path, "rb") as log:
        for n, line in enumerate(log, 1):
            mark = RE_WD.match(line)
            draw = RE_FRAME.match(line)
            reached = []
            reason = None
            if mark:
                second = int(mark[1])
                current_frame = frame or 0
                elapsed = second - previous_second
                marks.append({
                    "second": second, "frame": current_frame,
                    "fps": (current_frame - previous_frame) / elapsed if elapsed > 0 else 0.0,
                })
                previous_second, previous_frame = second, current_frame
            if draw:
                if frame is None:
                    reached.append("first live-draw frame")
                frame = int(draw[1])
            if not (draw or mark):
                reached.extend(name for name, token in BOOT.items()
                               if name not in milestones and token in line)

            for name in reached:
                index = len(milestones)
                milestones[name] = {"line": n, "second": second, "frame": frame}
                if baseline is not None and (index >= len(expected) or name != expected[index]):
                    reason = reason or f"milestone {name}"

            if not mark and (DIAGNOSTIC.search(line) or
                             any(token in line for token in COUNTERS.values())):
                key = normalize(line)
                errors[key] += 1
                if baseline is not None and key not in baseline["errors"]:
                    reason = reason or f"new diagnostic {key}"

            call = HLE_ENTRY.match(line)
            if call and not HLE_SHIM_RETURN.match(line):
                calls[call[1].decode("ascii")] += 1
            elif line.startswith(b"[WAIT]"):
                for name, pattern in WAIT_CALLS.items():
                    if pattern.match(line):
                        calls[name] += 1

            if baseline is not None:
                if divergence is None:
                    if reason:
                        divergence = {
                            "line": n, "second": second, "frame": frame,
                            "reason": reason, "context": list(recent) + [line],
                        }
                    else:
                        recent.append(line)
                elif n <= divergence["line"] + CONTEXT:
                    divergence["context"].append(line)
    if not n:
        raise ValueError(f"empty log {path}")
    if baseline is not None and divergence is None and len(milestones) < len(expected):
        divergence = {
            "line": n + 1, "second": second, "frame": frame,
            "reason": f"end of B before milestone {expected[len(milestones)]}",
            "context": list(recent),
        }
    return {"path": path, "milestones": milestones, "watchdog": marks,
            "last_frame": frame, "errors": errors, "calls": calls,
            "divergence": divergence}


def differences(a, b):
    rows = [{"name": key, "a": a[key], "b": b[key], "delta": b[key] - a[key]}
            for key in a.keys() | b.keys()]
    return sorted(rows, key=lambda row: (-abs(row["delta"]), row["name"]))


def compare(a, b, symbols):
    missing = a["milestones"].keys() - b["milestones"].keys()
    added = b["milestones"].keys() - a["milestones"].keys()
    frame_a = a["last_frame"] if a["last_frame"] is not None else -1
    frame_b = b["last_frame"] if b["last_frame"] is not None else -1
    ahead_a = bool(missing) or frame_a > frame_b
    ahead_b = bool(added) or frame_b > frame_a
    progress = "mixed" if ahead_a and ahead_b else "A" if ahead_a else "B" if ahead_b else "equal"
    divergence = b.pop("divergence")
    a.pop("divergence")
    if divergence:
        context = [line.rstrip().decode("utf-8", "replace") for line in divergence["context"]]
        divergence["context"] = [rewrite(line, symbols, True) for line in context] if symbols else context
    errors = differences(a.pop("errors"), b.pop("errors"))
    calls = differences(a.pop("calls"), b.pop("calls"))
    return {
        "a": a, "b": b, "progress": progress, "errors": errors, "calls": calls,
        "divergence": divergence,
        "regressed": ahead_a or any(row["a"] == 0 for row in errors),
    }


def position(event):
    if event is None:
        return "—"
    second = "—" if event["second"] is None else f"{event['second']} s"
    frame = "—" if event["frame"] is None else event["frame"]
    return f"line {event['line']}, watchdog {second}, frame {frame}"


def print_report(report, limit):
    a, b = report["a"], report["b"]
    print(f"A  {a['path']}\nB  {b['path']}")
    print(f"Progress  {report['progress']}")
    for name in dict.fromkeys([*a["milestones"], *b["milestones"]]):
        print(f"  {name}  A {position(a['milestones'].get(name))}"
              f"  |  B {position(b['milestones'].get(name))}")
    for label, run in (("A", a), ("B", b)):
        print(f"{label} last live-draw frame  {run['last_frame']}")
        for mark in run["watchdog"]:
            print(f"  {mark['second']} s  frame {mark['frame']}  {mark['fps']:.1f} fps")
    for title, key in (("Diagnostics", "errors"), ("Printed HLE/import calls", "calls")):
        rows = report[key]
        print(f"{title} ({len(rows)} rows)")
        for row in rows[:limit]:
            only = " (B only)" if not row["a"] else " (A only)" if not row["b"] else ""
            print(f"  A {row['a']:>8}  B {row['b']:>8}  {row['delta']:+8}  {row['name']}{only}")
        if len(rows) > limit:
            print(f"  … {len(rows) - limit} more")
    event = report["divergence"]
    if event:
        print(f"First divergence in B  {position(event)}  {event['reason']}")
        for line in event["context"]:
            print(f"  {line}")
    else:
        print("First divergence in B  none among milestone and new diagnostic events")
    print("Gate  " + ("regressed" if report["regressed"] else "passed"))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("a")
    parser.add_argument("b")
    parser.add_argument("--symbols", help="symbolize addresses in the divergence context")
    parser.add_argument("--json", help="write the full comparison to this file")
    parser.add_argument("--max", type=int, default=20, help="rows per console count table")
    args = parser.parse_args(argv)
    if args.max < 0:
        parser.error("--max must be non-negative")

    try:
        if args.json and os.path.exists(args.json):
            for path in (args.a, args.b, args.symbols):
                if path and os.path.exists(path) and os.path.samefile(args.json, path):
                    raise ValueError("--json must not overwrite an input file")
        if args.symbols and not os.path.isfile(args.symbols):
            raise ValueError(f"cannot read symbols file {args.symbols}")
        symbols = Symbols(args.symbols) if args.symbols else None
        a = scan(args.a)
        report = compare(a, scan(args.b, a), symbols)
        if args.json:
            with open(args.json, "w", encoding="utf-8") as out:
                json.dump(report, out, indent=2)
                out.write("\n")
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
        parser.error(str(exc))
    print_report(report, args.max)
    return int(report["regressed"])


if __name__ == "__main__":
    raise SystemExit(main())