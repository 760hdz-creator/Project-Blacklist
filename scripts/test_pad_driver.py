#!/usr/bin/env python3
"""Unit tests for scripts/pad_driver.py using Python standard library unittest only."""

from __future__ import annotations

import io
import re
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import pad_driver


def _append_line(path: Path, text: str) -> None:
    """Append a single line safely across concurrent readers/writers."""
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + 2.0
    while True:
        try:
            with path.open("a", encoding="utf-8") as fp:
                fp.write(text)
                fp.flush()
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.01)


class TestPadDriver(unittest.TestCase):
    def test_encode_and_decode(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out):
            rc = pad_driver.main(["encode", "8:START,14:start,28:CROSS,30:DOWN+CROSS"])
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue().strip(), "8:0x0008,14:0x0008,28:0x4000,30:0x4040")

        out_dec = io.StringIO()
        with redirect_stdout(out_dec):
            rc_dec = pad_driver.main(["encode", "--decode", "8:0x0008,28:0x4000"])
        self.assertEqual(rc_dec, 0)
        self.assertEqual(out_dec.getvalue().strip(), "8:START,28:CROSS")

        err = io.StringIO()
        with redirect_stderr(err):
            rc_bad = pad_driver.main(["encode", "20:START,10:CROSS"])
        self.assertEqual(rc_bad, 2)
        self.assertIn("sorted", err.getvalue().lower())

    def test_plan_parsing_errors_include_line_numbers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_path = Path(tmp) / "bad.plan"
            plan_path.write_text(
                "# header comment\n"
                "sleep 0.1\n"
                "press BOGUS_BTN\n",
                encoding="utf-8",
            )
            err = io.StringIO()
            with redirect_stderr(err):
                rc = pad_driver.main(
                    [
                        "run",
                        "--log",
                        str(Path(tmp) / "game.log"),
                        "--pad-file",
                        str(Path(tmp) / "pad.txt"),
                        "--plan",
                        str(plan_path),
                        "--dry-run",
                    ]
                )
            self.assertEqual(rc, 2)
            self.assertIn("Line 3", err.getvalue())

    def test_wait_only_matches_new_lines_and_press_admission(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = Path(tmp)
            log_path = tmpdir / "game.log"
            pad_path = tmpdir / "pad.txt"
            plan_path = tmpdir / "ok.plan"

            log_path.write_text("[boot] READY_BANNER stale\n", encoding="utf-8")
            plan_path.write_text(
                "wait /READY_BANNER/ timeout 1.5\n"
                "press CROSS hold 10\n",
                encoding="utf-8",
            )

            seen_pads: list[str] = []
            stop_evt = threading.Event()

            def sim_runtime() -> None:
                time.sleep(0.06)
                _append_line(log_path, "[spurs-job] warm up\n")
                time.sleep(0.06)
                _append_line(log_path, "[ui] READY_BANNER live\n")

                while not stop_evt.is_set():
                    try:
                        if pad_path.exists():
                            content = pad_path.read_text(encoding="utf-8").strip()
                            if content:
                                seen_pads.append(content)
                                pad_path.write_text("", encoding="utf-8")
                                break
                    except PermissionError:
                        pass
                    time.sleep(0.02)

            t = threading.Thread(target=sim_runtime, daemon=True)
            t.start()
            try:
                out = io.StringIO()
                with redirect_stdout(out):
                    rc = pad_driver.main(
                        [
                            "run",
                            "--log",
                            str(log_path),
                            "--pad-file",
                            str(pad_path),
                            "--plan",
                            str(plan_path),
                            "--poll-ms",
                            "20",
                        ]
                    )
            finally:
                stop_evt.set()
                t.join(timeout=1.5)

            self.assertEqual(rc, 0)
            self.assertEqual(seen_pads, ["0x4000 10"])
            self.assertIn("[ui] READY_BANNER live", out.getvalue())

    def test_expect_failure_exit_1_with_last_lines(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = Path(tmp)
            log_path = tmpdir / "game.log"
            pad_path = tmpdir / "pad.txt"
            plan_path = tmpdir / "fail_expect.plan"

            log_path.write_text("[boot] init\n", encoding="utf-8")
            plan_path.write_text("expect /NEVER_HAPPENS/ within 0.15\n", encoding="utf-8")

            err = io.StringIO()
            with redirect_stderr(err):
                rc = pad_driver.main(
                    [
                        "run",
                        "--log",
                        str(log_path),
                        "--pad-file",
                        str(pad_path),
                        "--plan",
                        str(plan_path),
                        "--poll-ms",
                        "20",
                    ]
                )
            self.assertEqual(rc, 1)
            self.assertIn("line 1", err.getvalue())

    def test_goto_branching_and_late_log_creation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = Path(tmp)
            log_path = tmpdir / "late_game.log"
            pad_path = tmpdir / "pad.txt"
            plan_path = tmpdir / "branch.plan"

            plan_path.write_text(
                "goto SKIP_FLOW if /FAST_BOOT/ seen within 0.2\n"
                "wait /NORMAL_BOOT/ timeout 1.0\n"
                "label SKIP_FLOW\n"
                "wait /TITLE_READY/ timeout 1.0\n",
                encoding="utf-8",
            )

            def writer() -> None:
                time.sleep(0.05)
                _append_line(log_path, "[boot] NORMAL_BOOT started\n")
                time.sleep(0.22)
                _append_line(log_path, "[ui] TITLE_READY now\n")

            t = threading.Thread(target=writer, daemon=True)
            t.start()
            try:
                out = io.StringIO()
                with redirect_stdout(out):
                    rc = pad_driver.main(
                        [
                            "run",
                            "--log",
                            str(log_path),
                            "--pad-file",
                            str(pad_path),
                            "--plan",
                            str(plan_path),
                            "--poll-ms",
                            "20",
                        ]
                    )
            finally:
                t.join(timeout=1.5)

            self.assertEqual(rc, 0)
            text = out.getvalue()
            self.assertIn("[boot] NORMAL_BOOT started", text)
            self.assertIn("[ui] TITLE_READY now", text)

    def test_burst_keeps_lines_after_match_for_next_step(self) -> None:
        # Two triggers arriving in one read: the second wait must still see its line.
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = Path(tmp)
            log_path = tmpdir / "burst.log"
            plan_path = tmpdir / "burst.plan"
            log_path.write_text("old line STAGE_TWO before start\n", encoding="utf-8")
            plan_path.write_text("wait /STAGE_ONE/ timeout 1.0\nwait /STAGE_TWO/ timeout 1.0\n", encoding="utf-8")

            def writer() -> None:
                time.sleep(0.1)
                _append_line(log_path, "[x] STAGE_ONE\n[x] STAGE_TWO\n")

            t = threading.Thread(target=writer, daemon=True)
            t.start()
            try:
                out = io.StringIO()
                with redirect_stdout(out):
                    rc = pad_driver.main(["run", "--log", str(log_path), "--pad-file",
                                          str(tmpdir / "pad.txt"), "--plan", str(plan_path),
                                          "--poll-ms", "200"])
            finally:
                t.join(timeout=1.5)
            self.assertEqual(rc, 0, out.getvalue())
            self.assertIn("[x] STAGE_TWO", out.getvalue())
            self.assertNotIn("before start", out.getvalue())


    def test_tail_baseline_partial_rewrite_and_recreation(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "log"
            log.write_bytes(b"old partial")
            tail = pad_driver.LogTailer(str(log))
            _append_line(log, " suffix\r\nnew\r\nTAIL")
            self.assertEqual(tail.poll_new_lines(), ["new"])
            _append_line(log, " done\n")
            self.assertEqual(tail.poll_new_lines(), ["TAIL done"])
            log.write_bytes(b"rewritten same file, with enough bytes to reach the old offset\n")
            self.assertEqual(tail.poll_new_lines(), ["rewritten same file, with enough bytes to reach the old offset"])
            _append_line(log, "abandoned partial")
            self.assertEqual(tail.poll_new_lines(), [])
            other = log.with_name("next")
            other.write_bytes(b"recreated\n")
            other.replace(log)
            self.assertEqual(tail.poll_new_lines(), ["recreated"])

    def test_goto_exact_if_token_and_successful_lookahead(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan = Path(tmp) / "plan"
            plan.write_text("goto shift if /GO/ seen within 0\nlabel shift\n", encoding="utf-8")
            steps, labels = pad_driver.parse_plan(str(plan))
            self.assertEqual(labels, {"shift": 1})
            log = Path(tmp) / "log"
            tail = pad_driver.LogTailer(str(log))
            log.write_bytes(b"before\nGO\nafter\n")
            self.assertEqual(pad_driver.wait_for_regex(tail, steps[0].pattern, time.monotonic(),
                                                       0, lookahead=True), "GO")
            self.assertEqual(tail.poll_new_lines(), ["before", "after"])
            plan.write_text("press CROSS hold 2147483648\n", encoding="utf-8")
            with self.assertRaisesRegex(pad_driver.PadDriverError, "signed int"):
                pad_driver.parse_plan(str(plan))

    def test_sharing_retry_ack_and_admission_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            pad = Path(tmp) / "pad"
            log = Path(tmp) / "log"
            real_replace = pad_driver.os.replace

            def sharing_then_replace(source, dest):
                if replace.call_count == 1:
                    raise PermissionError("sharing")
                real_replace(source, dest)

            with patch.object(pad_driver.os, "replace", side_effect=sharing_then_replace) as replace:
                pad_driver.write_pad_file_atomic(pad, 0x4000, 2)
            self.assertEqual(pad.read_bytes(), b"0x4000 2\n")
            pad.unlink()
            self.assertFalse(pad_driver.is_pad_file_empty(pad))

            def admission(path, mask, hold, deadline):
                pad.write_bytes(b"")
                log.write_text("menu ready\n", encoding="utf-8")

            steps = [pad_driver.PressStep(1, "press CROSS", 0x4000, "CROSS", 2, 1, 0),
                     pad_driver.ExpectStep(2, "expect", re.compile("ready"), "ready", 0)]
            with patch.object(pad_driver, "write_pad_file_atomic", side_effect=admission):
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(pad_driver.execute_plan(steps, {}, str(log), str(pad), 1, 1), 0)
            pad.write_bytes(b"0x0008 40\n")
            with redirect_stderr(io.StringIO()):
                self.assertEqual(pad_driver.execute_plan(steps, {}, str(log), str(pad), 1, 1), 1)
            self.assertEqual(pad.read_bytes(), b"0x0008 40\n")


if __name__ == "__main__":
    unittest.main()
