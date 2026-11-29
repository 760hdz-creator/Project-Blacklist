#!/usr/bin/env python3
"""Stream large PS3 static recompilation runtime logs in a single pass.

Usage:
    python3 scripts/log_slice.py census LOG [--top N]
    python3 scripts/log_slice.py window LOG --from S [--to S] [--grep REGEX]... [--tag TAG]... [--tid N] [--collapse] [--max-lines N]
    python3 scripts/log_slice.py around LOG --grep REGEX [--nth K] [-B N] [-A N] [--collapse]

Subcommands:
    census  Summarize per-tag line counts, byte totals, and percentage of the
            log (sorted by bytes), plus the top N normalised line classes by count.
    window  Stream lines between watchdog marks from S to S2 (first mark with
            seconds >= S up to first mark > S2), filtering by regexes, tags,
            and whole-number thread IDs, with optional run collapsing and line cap.
    around  Locate the K-th regex match (1-based, or -1 for last) with N lines
            of before/after context in one pass, reporting its watchdog time.
"""

from __future__ import annotations

import argparse
import heapq
import math
import re
import sys
from collections import Counter, deque
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from log_classes import class_key

WATCHDOG_MARK_RE = re.compile(r"^\[WATCHDOG\]\s*-+\s*(\d+(?:\.\d+)?)\s*s\s*-+$")


class LogSliceError(ValueError):
    """Raised on invalid arguments, missing files, or malformed patterns."""


def parse_watchdog_seconds(line: str) -> float | None:
    """Return watchdog seconds if `line` is a watchdog mark, else None."""
    if not line.startswith("[WATCHDOG]"):
        return None
    m = WATCHDOG_MARK_RE.match(line.rstrip("\r\n"))
    if not m:
        return None
    return float(m.group(1))


def format_seconds(val: float) -> str:
    """Format numeric seconds cleanly without trailing .0 for integers."""
    if val.is_integer():
        return str(int(val))
    return f"{val:g}"


def extract_tag(line: str) -> str:
    """Extract text inside the first [...] pair, or '(untagged)' if none."""
    open_idx = line.find("[")
    if open_idx == -1:
        return "(untagged)"
    close_idx = line.find("]", open_idx + 1)
    if close_idx == -1:
        return "(untagged)"
    return line[open_idx + 1 : close_idx]


def format_tag_label(tag: str) -> str:
    """Format a tag name for census display."""
    if tag == "(untagged)":
        return "(untagged)"
    return f"[{tag}]"


def normalize_line(line: str) -> str:
    """Return the same class key used by census and run_diff."""
    return class_key(line.encode("utf-8")).decode("utf-8")


def build_tid_pattern(tid: int) -> re.Pattern[str]:
    """Match `tid=N` or `guest-tid N` as a whole number."""
    return re.compile(
        rf"(?<![\w-])(?:tid=|guest-tid\s+)0*{tid}(?!\w|\.\d)"
    )


def open_log_stream(log_path: str):
    """Validate and open a log file for single-pass streaming."""
    path = Path(log_path)
    if not path.exists():
        raise LogSliceError(f"Log file not found: {path}")
    if not path.is_file():
        raise LogSliceError(f"Not a regular file: {path}")
    try:
        return path.open("rb")
    except OSError as exc:
        raise LogSliceError(f"Failed to open {path}: {exc}") from exc


def cmd_census(args: argparse.Namespace) -> int:
    if args.top < 0:
        raise LogSliceError(f"--top must be >= 0, got {args.top}")

    tag_counts: Counter[bytes] = Counter()
    tag_bytes: Counter[bytes] = Counter()
    class_counts: Counter[bytes] = Counter()
    total_bytes = 0

    with open_log_stream(args.log) as fp:
        for raw_line in fp:
            line_bytes = len(raw_line)
            total_bytes += line_bytes
            # Preserve replacement semantics for malformed UTF-8 while keeping
            # the usual ASCII path entirely in bytes.
            line = raw_line if raw_line.isascii() else raw_line.decode("utf-8", "replace").encode()
            start = line.find(b"[")
            end = line.find(b"]", start + 1) if start >= 0 else -1
            tag = line[start + 1:end] if end >= 0 else b"(untagged)"
            tag_counts[tag] += 1
            tag_bytes[tag] += line_bytes
            if args.top:
                class_counts[class_key(line)] += 1

    print(f"Total bytes: {total_bytes}")
    print("Tags (sorted by bytes):")
    for tag, b_count in sorted(tag_bytes.items(), key=lambda item: (-item[1], item[0])):
        pct = (b_count / total_bytes * 100.0) if total_bytes > 0 else 0.0
        label = format_tag_label(tag.decode())
        print(f"  {label}: lines={tag_counts[tag]} bytes={b_count} ({pct:.2f}%)")

    print(f"\nTop {args.top} normalised line classes:")
    for cls_text, c_count in heapq.nsmallest(args.top, class_counts.items(), key=lambda item: (-item[1], item[0])):
        print(f"  {c_count}x  {cls_text.decode()}")

    return 0


class Collapser:
    """Fold consecutive lines sharing a normalised class into first line + count note."""

    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled
        self.run_count = 0
        self.pending_line: str | None = None
        self.pending_cls: str | None = None

    def flush(self, emit) -> bool:
        """Emit any buffered collapsed run. Returns False if `emit` requests stop."""
        if not self.enabled or self.pending_line is None:
            return True
        if not emit(self.pending_line):
            self.pending_line = None
            self.pending_cls = None
            self.run_count = 0
            return False
        if self.run_count > 1:
            if not emit(f"  ... x{self.run_count} similar"):
                self.pending_line = None
                self.pending_cls = None
                self.run_count = 0
                return False
        self.pending_line = None
        self.pending_cls = None
        self.run_count = 0
        return True

    def push(self, line: str, emit) -> bool:
        """Feed a content line. Returns False if `emit` requests stop."""
        if not self.enabled:
            return emit(line)
        cls = normalize_line(line)
        if self.pending_cls is None:
            self.pending_line = line
            self.pending_cls = cls
            self.run_count = 1
            return True
        if cls == self.pending_cls:
            self.run_count += 1
            return True
        if not self.flush(emit):
            return False
        self.pending_line = line
        self.pending_cls = cls
        self.run_count = 1
        return True


def cmd_window(args: argparse.Namespace) -> int:
    if not math.isfinite(args.from_sec) or args.from_sec < 0:
        raise LogSliceError(f"--from must be >= 0, got {args.from_sec}")
    if args.to_sec is not None and (not math.isfinite(args.to_sec) or args.to_sec < args.from_sec):
        raise LogSliceError(f"--to ({args.to_sec}) cannot be less than --from ({args.from_sec})")
    if args.max_lines is not None and args.max_lines < 1:
        raise LogSliceError(f"--max-lines must be >= 1, got {args.max_lines}")

    try:
        grep_patterns = [re.compile(pat) for pat in (args.grep or [])]
    except re.error as exc:
        raise LogSliceError(f"Invalid --grep regex: {exc}") from exc

    allowed_tags: set[str] | None = None
    if args.tag:
        allowed_tags = set()
        for t in args.tag:
            cleaned = t[1:-1] if (t.startswith("[") and t.endswith("]") and len(t) > 1) else t
            allowed_tags.add(cleaned)

    if args.tid is not None and args.tid < 0:
        raise LogSliceError("--tid must be >= 0")
    tid_pattern = build_tid_pattern(args.tid) if args.tid is not None else None

    printed = 0
    stop_requested = False

    def emit(out_line: str) -> bool:
        nonlocal printed, stop_requested
        if args.max_lines is not None and printed >= args.max_lines:
            stop_requested = True
            return False
        print(out_line)
        printed += 1
        if args.max_lines is not None and printed >= args.max_lines:
            stop_requested = True
            return False
        return True

    collapser = Collapser(enabled=args.collapse)
    # Lines before the first watchdog mark count as second 0.
    current_sec = 0.0
    active = args.from_sec <= current_sec

    with open_log_stream(args.log) as fp:
        for raw_line in fp:
            line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
            wd_sec = parse_watchdog_seconds(line)

            if wd_sec is not None:
                if args.to_sec is not None and wd_sec > args.to_sec:
                    collapser.flush(emit)
                    stop_requested = True
                    break
                current_sec = wd_sec
                if wd_sec >= args.from_sec:
                    if not collapser.flush(emit):
                        break
                    active = True
                    if not emit(line):
                        break
                continue

            if not active:
                continue

            if allowed_tags is not None and extract_tag(line) not in allowed_tags:
                continue
            if tid_pattern is not None and not tid_pattern.search(line):
                continue
            if grep_patterns and not all(p.search(line) for p in grep_patterns):
                continue

            if not collapser.push(line, emit):
                break

    if not stop_requested:
        collapser.flush(emit)

    return 0


@dataclass
class MatchContext:
    watchdog_sec: float
    before: list[str]
    match_line: str
    after: list[str] = field(default_factory=list)


def cmd_around(args: argparse.Namespace) -> int:
    if args.nth == 0 or args.nth < -1:
        raise LogSliceError(f"--nth must be a positive integer or -1, got {args.nth}")
    if args.before < 0:
        raise LogSliceError(f"-B/--before must be >= 0, got {args.before}")
    if args.after < 0:
        raise LogSliceError(f"-A/--after must be >= 0, got {args.after}")

    try:
        pattern = re.compile(args.grep)
    except re.error as exc:
        raise LogSliceError(f"Invalid --grep regex: {exc}") from exc

    before_ring: deque[str] = deque(maxlen=args.before)
    current_wd: float = 0.0
    match_index = 0
    selected: MatchContext | None = None

    with open_log_stream(args.log) as fp:
        for raw_line in fp:
            line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
            wd_sec = parse_watchdog_seconds(line)
            if wd_sec is not None:
                current_wd = wd_sec

            if selected is not None and len(selected.after) < args.after:
                selected.after.append(line)
                if args.nth > 0 and len(selected.after) >= args.after:
                    break

            is_match = bool(pattern.search(line))
            if is_match:
                match_index += 1
                if args.nth > 0:
                    if match_index == args.nth:
                        selected = MatchContext(
                            watchdog_sec=current_wd,
                            before=list(before_ring),
                            match_line=line,
                        )
                        if args.after == 0:
                            break
                else:
                    # --nth -1: keep updating candidate to the latest match
                    selected = MatchContext(
                        watchdog_sec=current_wd,
                        before=list(before_ring),
                        match_line=line,
                    )

            if args.before > 0:
                before_ring.append(line)

    if selected is None:
        raise LogSliceError(f"No match found for --nth={args.nth} with pattern {args.grep!r}")

    print(f"Watchdog window: {format_seconds(selected.watchdog_sec)} s")

    collapser = Collapser(enabled=args.collapse)
    for b_line in selected.before:
        collapser.push(b_line, lambda s: (print(s), True)[1])
    collapser.flush(lambda s: (print(s), True)[1])

    print(f">>> {selected.match_line}")

    after_collapser = Collapser(enabled=args.collapse)
    for a_line in selected.after:
        after_collapser.push(a_line, lambda s: (print(s), True)[1])
    after_collapser.flush(lambda s: (print(s), True)[1])

    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="log_slice.py",
        description="Stream and slice large PS3 static recompilation runtime logs.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_census = sub.add_parser("census", help="Summarize tags and normalised line classes.")
    p_census.add_argument("log", help="Path to runtime log file.")
    p_census.add_argument("--top", type=int, default=15, help="Number of top normalised classes (default: 15).")
    p_census.set_defaults(func=cmd_census)

    p_window = sub.add_parser("window", help="Filter lines between watchdog time marks.")
    p_window.add_argument("log", help="Path to runtime log file.")
    p_window.add_argument("--from", dest="from_sec", type=float, required=True, help="Start seconds (inclusive mark).")
    p_window.add_argument("--to", dest="to_sec", type=float, default=None, help="End seconds (exclusive mark > to).")
    p_window.add_argument("--grep", action="append", default=[], help="Regex filter (all must match; repeatable).")
    p_window.add_argument("--tag", action="append", default=[], help="Bracket tag filter (any matches; repeatable).")
    p_window.add_argument("--tid", type=int, default=None, help="Thread ID filter (matches tid=N or guest-tid N).")
    p_window.add_argument("--collapse", action="store_true", help="Collapse consecutive identical normalised lines.")
    p_window.add_argument("--max-lines", type=int, default=None, help="Stop after printing N output lines.")
    p_window.set_defaults(func=cmd_window)

    p_around = sub.add_parser("around", help="Show context around the K-th matching line.")
    p_around.add_argument("log", help="Path to runtime log file.")
    p_around.add_argument("--grep", required=True, help="Regex to search for.")
    p_around.add_argument("--nth", type=int, default=1, help="Match index (1-based, or -1 for last; default: 1).")
    p_around.add_argument("-B", "--before", type=int, default=5, help="Context lines before match (default: 5).")
    p_around.add_argument("-A", "--after", type=int, default=5, help="Context lines after match (default: 5).")
    p_around.add_argument("--collapse", action="store_true", help="Collapse consecutive identical normalised lines.")
    p_around.set_defaults(func=cmd_around)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
        return args.func(args)
    except LogSliceError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())