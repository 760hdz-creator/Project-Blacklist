#!/usr/bin/env python3
"""Unit tests for scripts/log_slice.py using Python standard library unittest only."""

from __future__ import annotations

import argparse
import io
import random
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import log_slice
from log_classes import CELL_ERROR, NUMBER, SPURS, WAIT, class_key


SAMPLE_LOG = "\n".join(
    [
        "[evt] port_send(port=40 data=0x0/0x0/0x0)",
        "[WATCHDOG] ---- 100 s ----",
        "[WAIT] event_queue_receive(q=27 timeout=0) tid=36 cia=0x01FDB1A8 lr=0x00F988A0",
        "[WAIT] event_queue_receive(q=28 timeout=0) tid=36 cia=0x01FDB1B0 lr=0x00F988A0",
        "[WAIT] event_queue_receive(q=29 timeout=0) tid=36 cia=0x01FDB1C0 lr=0x00F988A0",
        "[WATCHDOG] ---- 200 s ----",
        "[spurs-job] dispatch HIT fp=0x103A738E23E89EB5 image=870882997 job=0x117E5680",
        "[WATCHDOG]   guest-tid 3   in HLE sys_lwcond_wait",
        "[WAIT] event_queue_receive(q=1 timeout=0) guest-tid 3 cia=0x01000004",
        "[WATCHDOG] ---- 300 s ----",
        "[evt] port_send(port=40): queue 41 FULL -> EBUSY",
    ]
) + "\n"


def make_benchmark_log(path: Path, size: int) -> None:
    """Write a deterministic runtime-like mix with varied values and no real data."""
    rows = (
        (390, "[WAIT] event_queue_receive(q={q} timeout=0) tid={tid} cia=0x{pc:08X} lr=0x{lr:08X}"),
        (38, "[WAIT] semaphore_wait(sem={q} timeout={timeout})"),
        (200, "[spurs-job] job 0x{pc:08X} RETURNED rc={rc}"),
        (200, "[spurs-job] dispatch HIT fp=0x{fp:016X} image={image} job=0x{pc:08X}"),
        (77, "[RSX null] set_viewport({x},{y} {w}x{h})"),
        (74, "[RSX null] set_render_target(format={fmt}, {w}x{h})"),
        (60, "[evt] port_send(port={q} data=0x{pc:X}/0x{lr:X}/0x{data:X})"),
        (60, "[evt] port_send(port={q}): queue {queue} FULL -> EBUSY"),
        (6, "[GSTACK:flagwait] tid={tid} lr=0x{lr:08X} " + " ".join(
            f"r{reg}={{{'fp' if reg % 2 else 'regs'}:016X}}" for reg in range(12)
        )),
        (3, "R[WAIT] event_queue_receive(q={q} timeout={timeout}) tid={tid} cia=0x{pc:08X} lr=0x{lr:08X}"),
        (3, "[RSX null] set_viewport(0,[WAIT] event_queue_receive(q={q} timeout=0) tid={tid} cia=0x{pc:08X} lr=0x{lr:08X}"),
        (20, "[live-draw] frame {i} submitted={q} drops={rc}"),
        (3, "[cellGame] error: GetParamString -> 0x{error:08X} (tid={tid})"),
    )
    schedule = [template for weight, template in rows for _ in range(weight)]
    random.Random(42).shuffle(schedule)
    with path.open("wb") as out:
        for i in range(size):  # The byte budget also bounds the record count.
            pc = 0x10000000 + (i * 53 & 0xFFFFFFF)
            lr = 0x120000 + (i * 17 & 0xFFFFF)
            line = schedule[i % len(schedule)].format(
                i=i, q=i % 120, tid=i % 83, pc=pc, lr=lr, fp=i * 443576591 + 0x12345678,
                regs=i * 41257, timeout=i % 12000, rc=i % 3 - 1, image=i * 1897 % 1000000,
                x=i % 37 - 6, y=i % 13 - 3, w=1280 if i % 7 else 640, h=720 if i % 7 else 360,
                fmt=i % 16, data=i % 10000, queue=i % 129, error=0x8002CB22 + i % 3,
            ).encode("ascii") + b"\n"
            out.write(line[:size])
            size -= len(line)
            if size <= 0:
                break


class TestLogSlice(unittest.TestCase):
    def test_normalization(self) -> None:
        norm = log_slice.normalize_line(
            "[spurs-job] dispatch HIT fp=0x103A738E23E89EB5 image=870882997 job=0x117E5680"
        )
        self.assertEqual(norm, "[spurs-job] dispatch HIT fp=# image=# job=#")

        norm_tid = log_slice.normalize_line(
            "[WAIT] event_queue_receive(q=27 timeout=0) tid=36 cia=0x01FDB1A8"
        )
        self.assertEqual(norm_tid, "[WAIT] event_queue_receive(q=# timeout=#) tid=# cia=#")

    def test_class_keys_match_before_optimization(self):
        def previous_key(line):
            line = line.rstrip(b"\r\n")
            if WAIT.fullmatch(line):
                return b"[WAIT] event_queue_receive(q=# timeout=#) tid=# cia=# lr=#"
            if SPURS.fullmatch(line):
                return b"[spurs-job] dispatch HIT fp=# image=# job=#"

            def mask(match):
                token = match[0]
                return token if CELL_ERROR.fullmatch(token) else b"#"

            return b" ".join(NUMBER.sub(mask, line).split())

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mix.log"
            make_benchmark_log(path, 200_003)
            self.assertEqual(path.stat().st_size, 200_003)
            rows = path.read_bytes().splitlines(keepends=True)

        rows.extend((
            b"[spurs-job] job 0x8002CB24 RETURNED rc=0\r\n",
            b"[spurs-job] job 99 RETURNED rc=80012345",
            b"[WAIT] semaphore_wait(sem=80012345 timeout=80012345)",
            b"[WAIT] event_queue_receive(q=0 timeout=0) tid=1 cia=0x8002CB24 lr=0xDEADBEEF",
            b"[evt] port_send(port=1 data=0x8002cb24/0x80/0x8002cb22)",
            b"[RSX null] set_viewport(0,0 1280x80012345)",
            b"[RSX null] set_render_target(format=12, 1280x720) tid=1",
            b"[GSTACK:flagwait] r0=00000000FFFFFFFF r1=8002CB24",
            b"\xff WARNING -> 0X8002CB24",
            b"   [x] note 1.25e4 \r\n",
        ))
        for row in rows:
            self.assertEqual(class_key(row), previous_key(row), row)

    def test_unresolved_nid_class_keys(self):
        for nid in (b"0x9638F766", b"0x1234ABCD"):
            line = b"[hle] UNRESOLVED NID " + nid + b" tid=51 lr=0x10002400 rc=0x8002CB24"
            self.assertEqual(class_key(line),
                             b"[hle] UNRESOLVED NID " + nid + b" tid=# lr=# rc=0x8002CB24")
        self.assertEqual(class_key(b"R[hle] unresolved nid\t0X1234ABCD, caller=99"),
                         b"R[hle] unresolved nid 0X1234ABCD, caller=#")
        self.assertEqual(class_key(b"[hle] resolved NID 0x1234ABCD"), b"[hle] resolved NID #")

    def test_census_ordering_and_counts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "runtime.log"
            log_path.write_text(SAMPLE_LOG, encoding="utf-8")

            out = io.StringIO()
            with redirect_stdout(out):
                rc = log_slice.main(["census", str(log_path), "--top", "2"])
            self.assertEqual(rc, 0)

            text = out.getvalue()
            wait_pos = text.index("[WAIT]:")
            evt_pos = text.index("[evt]:")
            spurs_pos = text.index("[spurs-job]:")
            self.assertLess(wait_pos, evt_pos)
            self.assertLess(evt_pos, spurs_pos)
            self.assertIn(
                "3x  [WAIT] event_queue_receive(q=# timeout=#) tid=# cia=# lr=#",
                text,
            )

    def test_window_boundaries_tid_whole_number_and_collapse(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "runtime.log"
            log_path.write_text(SAMPLE_LOG, encoding="utf-8")

            out_pre = io.StringIO()
            with redirect_stdout(out_pre):
                rc = log_slice.main(["window", str(log_path), "--from", "0", "--to", "100"])
            self.assertEqual(rc, 0)
            lines_pre = out_pre.getvalue().strip().splitlines()
            self.assertEqual(lines_pre[0], "[evt] port_send(port=40 data=0x0/0x0/0x0)")
            # --to 100 keeps the 100 s window itself (reading stops at the first mark > 100).
            self.assertIn("[WATCHDOG] ---- 100 s ----", lines_pre)
            self.assertIn("q=29", lines_pre[-1])
            self.assertNotIn("[WATCHDOG] ---- 200 s ----", lines_pre)

            out_tid36 = io.StringIO()
            with redirect_stdout(out_tid36):
                rc = log_slice.main(
                    ["window", str(log_path), "--from", "100", "--to", "200", "--tid", "36", "--collapse"]
                )
            self.assertEqual(rc, 0)
            lines_36 = out_tid36.getvalue().strip().splitlines()
            self.assertIn("[WATCHDOG] ---- 100 s ----", lines_36)
            self.assertIn("  ... x3 similar", lines_36)
            self.assertEqual(sum(1 for l in lines_36 if "event_queue_receive" in l), 1)

            out_tid3 = io.StringIO()
            with redirect_stdout(out_tid3):
                rc = log_slice.main(["window", str(log_path), "--from", "200", "--to", "300", "--tid", "3"])
            self.assertEqual(rc, 0)
            lines_3 = out_tid3.getvalue().strip().splitlines()
            self.assertTrue(any("guest-tid 3" in l for l in lines_3))
            self.assertFalse(any("tid=36" in l for l in lines_3))

    def test_crlf_and_early_stop_at_to(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "crlf.log"
            crlf_content = (
                "[evt] early line\r\n"
                "[WATCHDOG] ---- 50 s ----\r\n"
                "[evt] in window tid=3\r\n"
                "[WATCHDOG] ---- 150 s ----\r\n"
                "[evt] after window tid=3\r\n"
            )
            log_path.write_bytes(crlf_content.encode("utf-8"))

            out = io.StringIO()
            with redirect_stdout(out):
                rc = log_slice.main(["window", str(log_path), "--from", "0", "--to", "100"])
            self.assertEqual(rc, 0)
            lines = out.getvalue().strip().splitlines()
            self.assertEqual(
                lines,
                [
                    "[evt] early line",
                    "[WATCHDOG] ---- 50 s ----",
                    "[evt] in window tid=3",
                ],
            )

    def test_around_nth_last_and_context(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "runtime.log"
            log_path.write_text(SAMPLE_LOG, encoding="utf-8")

            out = io.StringIO()
            with redirect_stdout(out):
                rc = log_slice.main(
                    ["around", str(log_path), "--grep", "event_queue_receive", "--nth", "-1", "-B", "1", "-A", "1"]
                )
            self.assertEqual(rc, 0)
            lines = out.getvalue().strip().splitlines()
            self.assertEqual(lines[0], "Watchdog window: 200 s")
            self.assertEqual(lines[1], "[WATCHDOG]   guest-tid 3   in HLE sys_lwcond_wait")
            self.assertEqual(lines[2], ">>> [WAIT] event_queue_receive(q=1 timeout=0) guest-tid 3 cia=0x01000004")
            self.assertEqual(lines[3], "[WATCHDOG] ---- 300 s ----")

    def test_invalid_bytes_and_zero_top(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "log"
            data = b"[bad\xff] item=1.25\r\n[bad\xfe] item=2.50"
            path.write_bytes(data)
            for top in (0, 1):
                out = io.StringIO()
                with redirect_stdout(out):
                    self.assertEqual(log_slice.main(["census", str(path), "--top", str(top)]), 0)
                self.assertIn(f"[bad\ufffd]: lines=2 bytes={len(data)}", out.getvalue())
                self.assertEqual("2x  [bad\ufffd] item=#" in out.getvalue(), bool(top))

    def test_whole_tid_and_nonfinite_window(self):
        pattern = log_slice.build_tid_pattern(3)
        for line in ("tid=3", "tid=003", "guest-tid 003", "tid=3."):
            self.assertIsNotNone(pattern.search(line), line)
        for line in ("tid=3.5", "tid=30", "tid=3e2", "owner-tid=3"):
            self.assertIsNone(pattern.search(line), line)
        with redirect_stderr(io.StringIO()):
            for start, end in (("nan", "3"), ("0", "inf")):
                self.assertEqual(log_slice.main(["window", "unused", "--from", start, "--to", end]), 2)

    def test_last_adjacent_match_and_truncated_context(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "log"
            path.write_bytes(b"match 1\r\nmatch 2\r\nend \xff")
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(log_slice.main(["around", str(path), "--grep", "match",
                                                 "--nth", "-1", "-B", "1", "-A", "5", "--collapse"]), 0)
            self.assertEqual(out.getvalue().splitlines()[1:], ["match 1", ">>> match 2", "end \ufffd"])

    def test_missing_file_exits_2(self) -> None:
        err = io.StringIO()
        with redirect_stderr(err):
            rc = log_slice.main(["census", "/nonexistent/path/to/runtime.log"])
        self.assertEqual(rc, 2)
        self.assertIn("error:", err.getvalue())


if __name__ == "__main__":
    if sys.argv[1:2] == ["--bench-log"]:
        parser = argparse.ArgumentParser(description="Generate a synthetic census benchmark log.")
        parser.add_argument("--bench-log", type=Path, required=True)
        parser.add_argument("--bytes", type=int, default=500_000_000)
        args = parser.parse_args()
        if args.bytes < 1:
            parser.error("--bytes must be positive")
        make_benchmark_log(args.bench_log, args.bytes)
    else:
        unittest.main()
