#!/usr/bin/env python3
"""Stream PS3 static recompilation runtime logs to inspect filesystem activity.

Usage:
    python3 scripts/fs_trace.py files LOG [--sort bytes|reads|first] [--grep REGEX] [--json OUT]
    python3 scripts/fs_trace.py fails LOG [--json OUT]
    python3 scripts/fs_trace.py timeline LOG --path REGEX [--max N] [--json OUT]
    python3 scripts/fs_trace.py stalls LOG [--min-gap S] [--json OUT]

Subcommands:
    files     Summarize per-path open counts, open failures, read counts, bytes
              read, distinct offsets, first and last watchdog second and line,
              and whether the file remains open at end of log.
    fails     List distinct failed paths across open FAIL, stat ENOENT,
              SdataOpen FAIL, and opendir ENOENT with occurrence counts and
              the first line number where each failure appeared.
    timeline  Show ordered filesystem events for paths matching REGEX, with line
              numbers, watchdog seconds, and SEQ or JUMP +/-delta markers on reads.
    stalls    Find files that were opened and read, remain open, and had no
              filesystem event for at least S watchdog seconds, sorted by gap.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

WD_RE = re.compile(r"^\[WATCHDOG\]\s*-+\s*(\d+(?:\.\d+)?)\s*s\s*-+$")

OPEN_RE = re.compile(r"^\[fs\] open '([^']*)' -> fd (\d+)(?:\s+\(opened by ([^)]*)\))?$")
OPEN_FAIL_RE = re.compile(r"^\[fs\] open FAIL '([^']*)' -> '([^']*)' \(flags=0x([0-9A-Fa-f]+)\)$")
CLOSE_RE = re.compile(r"^\[fs\] close fd=(\d+)(?:\s+\(by ([^)]*)\))?$")
LSEEK_RE = re.compile(r"^\[fs\] lseek fd=(\d+) off=(-?\d+) whence=(\d+)(?:\s+\(by ([^)]*)\))?$")
READ_RE = re.compile(
    r"^\[fs\] read fd=(\d+) nbytes=(\d+) -> (\d+) \(magic=([0-9A-Fa-f]{8}), total=(\d+)\)(.*)$"
)
AT_IO_RE = re.compile(r"^\[fs\] (read@|write@) fd=(\d+) off=(\d+) size=(\d+) -> (\d+)$")
# PS3_FSLOG_READS=<fd>: every read on one descriptor, with the real file position.
FSREAD_RE = re.compile(r"^\[fsread\] fd=(\d+) want=(\d+) got=(\d+) pos=(-?\d+)$")
AIO_IO_RE = re.compile(r"^\[fs\] (aio read|aio write) id=(\d+) fd=(\d+) off=(\d+) size=(\d+) -> (\d+)$")
STAT_OK_RE = re.compile(r"^\[fs\] stat '([^']*)' -> OK \(size=(-?\d+)\)$")
STAT_ENOENT_RE = re.compile(r"^\[fs\] stat '([^']*)' -> ENOENT$")
SDATA_OPEN_RE = re.compile(r"^\[fs\] SdataOpen '([^']*)' -> fd (\d+)(?:\s+\(([^)]*)\))?$")
SDATA_FAIL_RE = re.compile(r"^\[fs\] SdataOpen FAIL '([^']*)' -> '([^']*)'$")
OPENDIR_RE = re.compile(r"^\[fs\] opendir '([^']*)' -> (OK|ENOENT)$")


class FsTraceError(ValueError):
    """Raised on invalid CLI arguments, missing files, or invalid regex patterns."""


@dataclass
class FsEvent:
    line_no: int
    wd_sec: float | None
    kind: str
    path: str
    fd: int | None = None
    offset: int | None = None
    size: int | None = None
    detail: str = ""
    motion: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "line": self.line_no,
            "watchdog_sec": self.wd_sec,
            "kind": self.kind,
            "path": self.path,
            "fd": self.fd,
            "offset": self.offset,
            "size": self.size,
            "motion": self.motion,
            "detail": self.detail,
        }


@dataclass
class PathStats:
    path: str
    opens: int = 0
    open_fails: int = 0
    reads: int = 0
    bytes_read: int = 0
    offsets: set[int] = field(default_factory=set)
    first_wd: float | None = None
    first_line: int | None = None
    last_wd: float | None = None
    last_line: int | None = None
    open_fds: set[int] = field(default_factory=set)
    ever_read: bool = False
    events: list[FsEvent] = field(default_factory=list)
    prev_read_end: int | None = None
    chunks: set[tuple[int, int]] = field(default_factory=set)  # distinct (offset, size) reads

    @property
    def unique_bytes(self) -> int:
        """Bytes in distinct (offset, size) reads: bytes_read / unique_bytes = re-read factor."""
        return sum(size for _, size in self.chunks)

    def touch(self, line_no: int, wd_sec: float | None) -> None:
        if self.first_line is None:
            self.first_line = line_no
            self.first_wd = wd_sec
        self.last_line = line_no
        self.last_wd = wd_sec

    @property
    def still_open(self) -> bool:
        return len(self.open_fds) > 0

    def to_dict(self) -> dict[str, object]:
        return {
            "path": self.path,
            "opens": self.opens,
            "open_fails": self.open_fails,
            "reads": self.reads,
            "bytes_read": self.bytes_read,
            "distinct_offsets": len(self.offsets),
            "unique_bytes": self.unique_bytes,
            "first_watchdog_sec": self.first_wd,
            "first_line": self.first_line,
            "last_watchdog_sec": self.last_wd,
            "last_line": self.last_line,
            "still_open": "yes" if self.still_open else "no",
        }


@dataclass
class FailRecord:
    path: str
    count: int = 0
    first_line: int = 0
    first_wd: float | None = None
    reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "path": self.path,
            "count": self.count,
            "first_line": self.first_line,
            "first_watchdog_sec": self.first_wd,
            "reasons": self.reasons,
        }


@dataclass
class TraceSummary:
    paths: dict[str, PathStats]
    fails: dict[str, FailRecord]
    max_wd_sec: float | None
    total_lines: int


def format_wd(wd_sec: float | None) -> str:
    if wd_sec is None:
        return "none"
    if wd_sec.is_integer():
        return f"{int(wd_sec)}s"
    return f"{wd_sec:g}s"


def _validate_log_path(log_path: str) -> Path:
    p = Path(log_path)
    if not p.exists() or not p.is_file():
        raise FsTraceError(f"Log file not found: {log_path}")
    return p


def _write_json_if_requested(json_out: str | None, payload: object) -> None:
    if not json_out:
        return
    out_path = Path(json_out)
    try:
        if out_path.parent and str(out_path.parent) not in ("", "."):
            out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        raise FsTraceError(f"Failed to write JSON output {json_out}: {exc}") from exc


def parse_trace(log_path: str) -> TraceSummary:
    """Stream `log_path` in binary mode and collect per-path stats, failures, and events."""
    path = _validate_log_path(log_path)

    fd_to_path: dict[int, str] = {}
    fd_cursor: dict[int, int] = {}
    last_fsread: dict[int, tuple[int, int]] = {}  # fd -> (line, got) of the last [fsread]
    paths: dict[str, PathStats] = {}
    fails: dict[str, FailRecord] = {}
    current_wd: float | None = None
    total_lines = 0

    def get_path_stats(target_path: str) -> PathStats:
        st = paths.get(target_path)
        if st is None:
            st = PathStats(path=target_path)
            paths[target_path] = st
        return st

    def record_fail(target_path: str, line_no: int, wd_sec: float | None, reason: str) -> None:
        rec = fails.get(target_path)
        if rec is None:
            rec = FailRecord(path=target_path, count=1, first_line=line_no, first_wd=wd_sec)
            fails[target_path] = rec
        else:
            rec.count += 1
        if reason not in rec.reasons:
            rec.reasons.append(reason)

    def classify_read_motion(st: PathStats, offset: int, size: int) -> str:
        if st.prev_read_end is None:
            motion = "SEQ" if offset == 0 else f"JUMP +{offset}"
        elif offset == st.prev_read_end:
            motion = "SEQ"
        else:
            delta = offset - st.prev_read_end
            motion = f"JUMP {delta:+d}"
        st.prev_read_end = offset + size
        return motion

    try:
        fp = path.open("rb")
    except OSError as exc:
        raise FsTraceError(f"Failed to open log file {log_path}: {exc}") from exc

    with fp:
        for line_no, raw_line in enumerate(fp, 1):
            total_lines = line_no
            if raw_line.startswith(b"[WATCHDOG]"):
                line_str = raw_line.rstrip(b"\r\n").decode("utf-8", errors="replace")
                m_wd = WD_RE.match(line_str)
                if m_wd:
                    current_wd = float(m_wd.group(1))
                continue

            # Cheap prefix check before any regex; ignore [fs-guard] and non-fs lines.
            if not raw_line.startswith((b"[fs] ", b"[fsread] ")):
                continue

            line = raw_line.rstrip(b"\r\n").decode("utf-8", errors="replace")

            m = OPEN_RE.match(line)
            if m:
                fpath, fd_s, caller = m.group(1), int(m.group(2)), m.group(3)
                fd_to_path[fd_s] = fpath
                fd_cursor[fd_s] = 0
                st = get_path_stats(fpath)
                st.opens += 1
                st.open_fds.add(fd_s)
                st.touch(line_no, current_wd)
                detail = f"fd={fd_s}" + (f" (opened by {caller})" if caller is not None else "")
                st.events.append(
                    FsEvent(
                        line_no=line_no,
                        wd_sec=current_wd,
                        kind="open",
                        path=fpath,
                        fd=fd_s,
                        detail=detail,
                    )
                )
                continue

            m = OPEN_FAIL_RE.match(line)
            if m:
                fpath, err_str, flags_hex = m.group(1), m.group(2), m.group(3)
                st = get_path_stats(fpath)
                st.open_fails += 1
                st.touch(line_no, current_wd)
                detail = f"FAIL -> '{err_str}' (flags=0x{flags_hex})"
                st.events.append(
                    FsEvent(
                        line_no=line_no,
                        wd_sec=current_wd,
                        kind="open_fail",
                        path=fpath,
                        detail=detail,
                    )
                )
                record_fail(fpath, line_no, current_wd, f"open FAIL ({err_str})")
                continue

            m = CLOSE_RE.match(line)
            if m:
                fd_s, caller = int(m.group(1)), m.group(2)
                fpath = fd_to_path.pop(fd_s, f"<fd {fd_s} unknown>")
                fd_cursor.pop(fd_s, None)
                st = get_path_stats(fpath)
                st.open_fds.discard(fd_s)
                st.touch(line_no, current_wd)
                detail = f"close fd={fd_s}" + (f" (by {caller})" if caller is not None else "")
                st.events.append(
                    FsEvent(
                        line_no=line_no,
                        wd_sec=current_wd,
                        kind="close",
                        path=fpath,
                        fd=fd_s,
                        detail=detail,
                    )
                )
                continue

            m = LSEEK_RE.match(line)
            if m:
                fd_s, off_v, whence_v, caller = int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4)
                fpath = fd_to_path.get(fd_s, f"<fd {fd_s} unknown>")
                st = get_path_stats(fpath)
                st.offsets.add(off_v)
                st.touch(line_no, current_wd)
                if whence_v == 0:
                    fd_cursor[fd_s] = off_v
                elif whence_v == 1:
                    fd_cursor[fd_s] = fd_cursor.get(fd_s, 0) + off_v
                detail = f"lseek fd={fd_s} off={off_v} whence={whence_v}" + (
                    f" (by {caller})" if caller is not None else ""
                )
                st.events.append(
                    FsEvent(
                        line_no=line_no,
                        wd_sec=current_wd,
                        kind="lseek",
                        path=fpath,
                        fd=fd_s,
                        offset=off_v,
                        detail=detail,
                    )
                )
                continue

            m = FSREAD_RE.match(line)
            if m:
                fd_s, want, got, pos = (int(g) for g in m.groups())
                fpath = fd_to_path.get(fd_s, f"<fd {fd_s} unknown>")
                st = get_path_stats(fpath)
                fd_cursor[fd_s] = pos + got
                last_fsread[fd_s] = (line_no, got)
                st.reads += 1
                st.bytes_read += got
                st.offsets.add(pos)
                st.chunks.add((pos, got))
                st.ever_read = True
                st.touch(line_no, current_wd)
                motion = classify_read_motion(st, pos, got)
                st.events.append(
                    FsEvent(
                        line_no=line_no,
                        wd_sec=current_wd,
                        kind="read",
                        path=fpath,
                        fd=fd_s,
                        offset=pos,
                        size=got,
                        detail=f"fsread fd={fd_s} pos={pos} want={want} -> {got}",
                        motion=motion,
                    )
                )
                continue

            m = READ_RE.match(line)
            if m:
                fd_s = int(m.group(1))
                nbytes_req = int(m.group(2))
                ret_bytes = int(m.group(3))
                # The runtime prints [fsread] (with the true position) right before the
                # [fs] read line of the same call: count that read once.
                if last_fsread.get(fd_s) == (line_no - 1, ret_bytes):
                    continue
                magic_hex = m.group(4)
                total_v = int(m.group(5))
                suffix = m.group(6)
                fpath = fd_to_path.get(fd_s, f"<fd {fd_s} unknown>")
                st = get_path_stats(fpath)
                off_v = fd_cursor.get(fd_s, 0)
                fd_cursor[fd_s] = off_v + ret_bytes
                st.reads += 1
                st.bytes_read += ret_bytes
                st.offsets.add(off_v)
                st.chunks.add((off_v, ret_bytes))
                st.ever_read = True
                st.touch(line_no, current_wd)
                motion = classify_read_motion(st, off_v, ret_bytes)
                detail = (
                    f"read fd={fd_s} off={off_v} nbytes={nbytes_req} -> {ret_bytes} "
                    f"(magic={magic_hex}, total={total_v}){suffix}"
                )
                st.events.append(
                    FsEvent(
                        line_no=line_no,
                        wd_sec=current_wd,
                        kind="read",
                        path=fpath,
                        fd=fd_s,
                        offset=off_v,
                        size=ret_bytes,
                        detail=detail,
                        motion=motion,
                    )
                )
                continue

            m = AT_IO_RE.match(line)
            if m:
                op_name, fd_s, off_v, req_size, ret_size = (
                    m.group(1),
                    int(m.group(2)),
                    int(m.group(3)),
                    int(m.group(4)),
                    int(m.group(5)),
                )
                fpath = fd_to_path.get(fd_s, f"<fd {fd_s} unknown>")
                st = get_path_stats(fpath)
                st.offsets.add(off_v)
                st.touch(line_no, current_wd)
                if op_name == "read@":
                    st.reads += 1
                    st.bytes_read += ret_size
                    st.chunks.add((off_v, ret_size))
                    st.ever_read = True
                    motion = classify_read_motion(st, off_v, ret_size)
                    st.events.append(
                        FsEvent(
                            line_no=line_no,
                            wd_sec=current_wd,
                            kind="read@",
                            path=fpath,
                            fd=fd_s,
                            offset=off_v,
                            size=ret_size,
                            detail=f"read@ fd={fd_s} off={off_v} size={req_size} -> {ret_size}",
                            motion=motion,
                        )
                    )
                else:
                    st.events.append(
                        FsEvent(
                            line_no=line_no,
                            wd_sec=current_wd,
                            kind="write@",
                            path=fpath,
                            fd=fd_s,
                            offset=off_v,
                            size=ret_size,
                            detail=f"write@ fd={fd_s} off={off_v} size={req_size} -> {ret_size}",
                        )
                    )
                continue

            m = AIO_IO_RE.match(line)
            if m:
                op_name, aio_id, fd_s, off_v, req_size, ret_size = (
                    m.group(1),
                    int(m.group(2)),
                    int(m.group(3)),
                    int(m.group(4)),
                    int(m.group(5)),
                    int(m.group(6)),
                )
                fpath = fd_to_path.get(fd_s, f"<fd {fd_s} unknown>")
                st = get_path_stats(fpath)
                st.offsets.add(off_v)
                st.touch(line_no, current_wd)
                if op_name == "aio read":
                    st.reads += 1
                    st.bytes_read += ret_size
                    st.chunks.add((off_v, ret_size))
                    st.ever_read = True
                    motion = classify_read_motion(st, off_v, ret_size)
                    st.events.append(
                        FsEvent(
                            line_no=line_no,
                            wd_sec=current_wd,
                            kind="aio read",
                            path=fpath,
                            fd=fd_s,
                            offset=off_v,
                            size=ret_size,
                            detail=f"aio read id={aio_id} fd={fd_s} off={off_v} size={req_size} -> {ret_size}",
                            motion=motion,
                        )
                    )
                else:
                    st.events.append(
                        FsEvent(
                            line_no=line_no,
                            wd_sec=current_wd,
                            kind="aio write",
                            path=fpath,
                            fd=fd_s,
                            offset=off_v,
                            size=ret_size,
                            detail=f"aio write id={aio_id} fd={fd_s} off={off_v} size={req_size} -> {ret_size}",
                        )
                    )
                continue

            m = STAT_OK_RE.match(line)
            if m:
                fpath, sz_v = m.group(1), int(m.group(2))
                st = get_path_stats(fpath)
                st.touch(line_no, current_wd)
                st.events.append(
                    FsEvent(
                        line_no=line_no,
                        wd_sec=current_wd,
                        kind="stat",
                        path=fpath,
                        size=sz_v,
                        detail=f"stat OK (size={sz_v})",
                    )
                )
                continue

            m = STAT_ENOENT_RE.match(line)
            if m:
                fpath = m.group(1)
                st = get_path_stats(fpath)
                st.touch(line_no, current_wd)
                st.events.append(
                    FsEvent(
                        line_no=line_no,
                        wd_sec=current_wd,
                        kind="stat",
                        path=fpath,
                        detail="stat ENOENT",
                    )
                )
                record_fail(fpath, line_no, current_wd, "stat ENOENT")
                continue

            m = SDATA_OPEN_RE.match(line)
            if m:
                fpath, fd_s, extra = m.group(1), int(m.group(2)), m.group(3)
                fd_to_path[fd_s] = fpath
                fd_cursor[fd_s] = 0
                st = get_path_stats(fpath)
                st.opens += 1
                st.open_fds.add(fd_s)
                st.touch(line_no, current_wd)
                detail = f"SdataOpen fd={fd_s}" + (f" ({extra})" if extra is not None else "")
                st.events.append(
                    FsEvent(
                        line_no=line_no,
                        wd_sec=current_wd,
                        kind="sdata_open",
                        path=fpath,
                        fd=fd_s,
                        detail=detail,
                    )
                )
                continue

            m = SDATA_FAIL_RE.match(line)
            if m:
                fpath, err_str = m.group(1), m.group(2)
                st = get_path_stats(fpath)
                st.open_fails += 1
                st.touch(line_no, current_wd)
                st.events.append(
                    FsEvent(
                        line_no=line_no,
                        wd_sec=current_wd,
                        kind="sdata_open_fail",
                        path=fpath,
                        detail=f"SdataOpen FAIL -> '{err_str}'",
                    )
                )
                record_fail(fpath, line_no, current_wd, f"SdataOpen FAIL ({err_str})")
                continue

            m = OPENDIR_RE.match(line)
            if m:
                fpath, status = m.group(1), m.group(2)
                st = get_path_stats(fpath)
                st.touch(line_no, current_wd)
                st.events.append(
                    FsEvent(
                        line_no=line_no,
                        wd_sec=current_wd,
                        kind="opendir",
                        path=fpath,
                        detail=f"opendir -> {status}",
                    )
                )
                if status == "ENOENT":
                    record_fail(fpath, line_no, current_wd, "opendir ENOENT")
                continue

    return TraceSummary(
        paths=paths,
        fails=fails,
        max_wd_sec=current_wd,
        total_lines=total_lines,
    )


def cmd_files(args: argparse.Namespace) -> int:
    grep_pat: re.Pattern[str] | None = None
    if args.grep is not None:
        try:
            grep_pat = re.compile(args.grep)
        except re.error as exc:
            raise FsTraceError(f"Invalid --grep regex: {exc}") from exc

    summary = parse_trace(args.log)
    items = list(summary.paths.values())
    if grep_pat is not None:
        items = [st for st in items if grep_pat.search(st.path)]

    if args.sort == "bytes":
        items.sort(key=lambda s: (-s.bytes_read, -s.reads, s.path))
    elif args.sort == "reads":
        items.sort(key=lambda s: (-s.reads, -s.bytes_read, s.path))
    elif args.sort == "first":
        items.sort(
            key=lambda s: (
                s.first_wd if s.first_wd is not None else float("inf"),
                s.first_line if s.first_line is not None else 10**18,
                s.path,
            )
        )

    for st in items:
        first_str = f"{format_wd(st.first_wd)}@L{st.first_line}" if st.first_line is not None else "none"
        last_str = f"{format_wd(st.last_wd)}@L{st.last_line}" if st.last_line is not None else "none"
        still_str = "yes" if st.still_open else "no"
        print(
            f"{st.path} | opens={st.opens} open_fails={st.open_fails} reads={st.reads} "
            f"bytes={st.bytes_read} unique={st.unique_bytes} offsets={len(st.offsets)} first={first_str} "
            f"last={last_str} still_open={still_str}"
        )

    _write_json_if_requested(args.json_out, [st.to_dict() for st in items])
    return 0


def cmd_fails(args: argparse.Namespace) -> int:
    summary = parse_trace(args.log)
    ordered = sorted(summary.fails.values(), key=lambda r: (-r.count, r.first_line, r.path))
    for rec in ordered:
        reasons_str = ", ".join(rec.reasons)
        print(
            f"{rec.path} | count={rec.count} first_line={rec.first_line} "
            f"wd={format_wd(rec.first_wd)} ({reasons_str})"
        )
    _write_json_if_requested(args.json_out, [r.to_dict() for r in ordered])
    return 0


def cmd_timeline(args: argparse.Namespace) -> int:
    if args.max is not None and args.max < 0:
        raise FsTraceError(f"--max must be >= 0, got {args.max}")
    try:
        path_pat = re.compile(args.path)
    except re.error as exc:
        raise FsTraceError(f"Invalid --path regex: {exc}") from exc

    summary = parse_trace(args.log)
    matched_events: list[FsEvent] = []
    for fpath, st in summary.paths.items():
        if path_pat.search(fpath):
            matched_events.extend(st.events)

    matched_events.sort(key=lambda ev: (ev.line_no, ev.path))
    if args.max is not None:
        matched_events = matched_events[: args.max]

    for ev in matched_events:
        motion_str = f" [{ev.motion}]" if ev.motion else ""
        print(
            f"L{ev.line_no} wd={format_wd(ev.wd_sec)} {ev.path}: "
            f"{ev.detail}{motion_str}"
        )

    _write_json_if_requested(args.json_out, [ev.to_dict() for ev in matched_events])
    return 0


def cmd_stalls(args: argparse.Namespace) -> int:
    if args.min_gap < 0:
        raise FsTraceError(f"--min-gap must be >= 0, got {args.min_gap}")

    summary = parse_trace(args.log)
    end_wd = summary.max_wd_sec if summary.max_wd_sec is not None else 0.0
    stalled_rows: list[dict[str, object]] = []

    for fpath, st in summary.paths.items():
        if not (st.opens > 0 and st.ever_read and st.still_open):
            continue
        last_wd = st.last_wd if st.last_wd is not None else 0.0
        gap = max(0.0, end_wd - last_wd)
        if gap >= args.min_gap:
            stalled_rows.append(
                {
                    "path": fpath,
                    "gap_sec": gap,
                    "last_watchdog_sec": st.last_wd,
                    "last_line": st.last_line,
                    "end_watchdog_sec": summary.max_wd_sec,
                    "bytes_read": st.bytes_read,
                    "reads": st.reads,
                }
            )

    stalled_rows.sort(key=lambda r: (-float(r["gap_sec"]), str(r["path"])))
    for row in stalled_rows:
        gap_val = float(row["gap_sec"])
        print(
            f"{row['path']} | gap={format_wd(gap_val)} "
            f"last_activity={format_wd(row['last_watchdog_sec'])}@L{row['last_line']} "
            f"end_wd={format_wd(row['end_watchdog_sec'])} bytes={row['bytes_read']}"
        )

    _write_json_if_requested(args.json_out, stalled_rows)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fs_trace.py",
        description="Analyze filesystem log lines in large PS3 static recompilation logs.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_files = sub.add_parser("files", help="Per-path filesystem summary.")
    p_files.add_argument("log", help="Path to runtime log file.")
    p_files.add_argument(
        "--sort",
        choices=("bytes", "reads", "first"),
        default="bytes",
        help="Sort order for output rows (default: bytes).",
    )
    p_files.add_argument("--grep", default=None, help="Filter paths by regular expression.")
    p_files.add_argument("--json", dest="json_out", default=None, help="Write JSON output to file.")
    p_files.set_defaults(func=cmd_files)

    p_fails = sub.add_parser("fails", help="List distinct failed paths and counts.")
    p_fails.add_argument("log", help="Path to runtime log file.")
    p_fails.add_argument("--json", dest="json_out", default=None, help="Write JSON output to file.")
    p_fails.set_defaults(func=cmd_fails)

    p_timeline = sub.add_parser("timeline", help="Show ordered events for matching paths.")
    p_timeline.add_argument("log", help="Path to runtime log file.")
    p_timeline.add_argument("--path", required=True, help="Regular expression matching target paths.")
    p_timeline.add_argument("--max", type=int, default=None, help="Maximum number of events to print.")
    p_timeline.add_argument("--json", dest="json_out", default=None, help="Write JSON output to file.")
    p_timeline.set_defaults(func=cmd_timeline)

    p_stalls = sub.add_parser("stalls", help="Report still-open read files with long watchdog gaps.")
    p_stalls.add_argument("log", help="Path to runtime log file.")
    p_stalls.add_argument(
        "--min-gap",
        type=float,
        default=10.0,
        help="Minimum idle gap in watchdog seconds (default: 10).",
    )
    p_stalls.add_argument("--json", dest="json_out", default=None, help="Write JSON output to file.")
    p_stalls.set_defaults(func=cmd_stalls)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except FsTraceError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())