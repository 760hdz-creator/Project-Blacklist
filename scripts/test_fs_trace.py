#!/usr/bin/env python3
"""Unit tests for scripts/fs_trace.py using Python standard library unittest only."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import fs_trace


SYNTHETIC_LOG = "\n".join(
    [
        "[WATCHDOG] ---- 10 s ----",
        "[fs-guard] ignoring guard line fd=99",
        "[evt] port_send(port=40 data=0x0/0x0/0x0)",
        "[fs] open '/dev_hdd0/game/BLUS/USRDIR/stream.pak' -> fd 3",
        "[fs] read fd=3 nbytes=100 -> 100 (magic=50414B00, total=100)  <= FIRST READ ON THIS FD",
        "[fs] read fd=3 nbytes=100 -> 100 (magic=00000000, total=200)",
        "[fs] read@ fd=3 off=600 size=50 -> 50",
        "[fs] close fd=3  (by main)",
        # fd 3 is reused for a second file after close
        "[fs] open '/dev_hdd0/game/BLUS/USRDIR/audio.dat' -> fd 3  (opened by spu_io)",
        "[fs] read fd=3 nbytes=256 -> 256 (magic=41554449, total=256)  <= FIRST READ ON THIS FD",
        # Unknown fd read before any open line was seen
        "[fs] read fd=77 nbytes=64 -> 64 (magic=11223344, total=64)",
        # Failures
        "[fs] open FAIL '/dev_hdd0/game/BLUS/USRDIR/missing.bin' -> 'ENOENT' (flags=0x0)",
        "[fs] open FAIL '/dev_hdd0/game/BLUS/USRDIR/missing.bin' -> 'ENOENT' (flags=0x0)",
        "[fs] stat '/dev_hdd0/game/BLUS/USRDIR/no_such_dir' -> ENOENT",
        "[fs] SdataOpen FAIL '/dev_hdd0/game/BLUS/USRDIR/locked.sdat' -> 'EACCES'",
        "[fs] opendir '/dev_hdd0/game/BLUS/USRDIR/empty_dir' -> ENOENT",
        "[WATCHDOG] ---- 20 s ----",
        "[WATCHDOG] ---- 60 s ----",
        "[spurs-job] dispatch HIT fp=0x103A738E23E89EB5 image=870882997 job=0x117E5680",
    ]
) + "\n"


class TestFsTrace(unittest.TestCase):
    def test_fd_reuse_after_close_and_unknown_fd(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "trace.log"
            log_path.write_text(SYNTHETIC_LOG, encoding="utf-8")

            json_path = Path(tmp) / "files.json"
            out = io.StringIO()
            with redirect_stdout(out):
                rc = fs_trace.main(["files", str(log_path), "--json", str(json_path)])
            self.assertEqual(rc, 0)

            rows = json.loads(json_path.read_text(encoding="utf-8"))
            by_path = {r["path"]: r for r in rows}

            # stream.pak had 3 reads: 100 + 100 + 50 = 250 bytes, closed at line 8
            self.assertEqual(by_path["/dev_hdd0/game/BLUS/USRDIR/stream.pak"]["reads"], 3)
            self.assertEqual(by_path["/dev_hdd0/game/BLUS/USRDIR/stream.pak"]["bytes_read"], 250)
            self.assertEqual(by_path["/dev_hdd0/game/BLUS/USRDIR/stream.pak"]["still_open"], "no")

            # audio.dat reused fd 3 and remains open at end of log
            self.assertEqual(by_path["/dev_hdd0/game/BLUS/USRDIR/audio.dat"]["reads"], 1)
            self.assertEqual(by_path["/dev_hdd0/game/BLUS/USRDIR/audio.dat"]["bytes_read"], 256)
            self.assertEqual(by_path["/dev_hdd0/game/BLUS/USRDIR/audio.dat"]["still_open"], "yes")

            # fd 77 had no prior open mapped to <fd 77 unknown>
            self.assertIn("<fd 77 unknown>", by_path)
            self.assertEqual(by_path["<fd 77 unknown>"]["bytes_read"], 64)

            # [fs-guard] line must not appear as a path
            self.assertFalse(any("fs-guard" in p for p in by_path))

    def test_timeline_seq_and_jump_markers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "trace.log"
            log_path.write_text(SYNTHETIC_LOG, encoding="utf-8")

            json_path = Path(tmp) / "timeline.json"
            out = io.StringIO()
            with redirect_stdout(out):
                rc = fs_trace.main(
                    [
                        "timeline",
                        str(log_path),
                        "--path",
                        r"stream\.pak$",
                        "--json",
                        str(json_path),
                    ]
                )
            self.assertEqual(rc, 0)

            events = json.loads(json_path.read_text(encoding="utf-8"))
            read_events = [e for e in events if e["kind"] in ("read", "read@", "aio read")]
            self.assertEqual(len(read_events), 3)
            # Read 1 at off=0 (first read) -> SEQ
            self.assertEqual(read_events[0]["motion"], "SEQ")
            # Read 2 at off=100 (previous end 0 + 100 = 100) -> SEQ
            self.assertEqual(read_events[1]["motion"], "SEQ")
            # Read 3 at off=600 (previous end 100 + 100 = 200; jump +400) -> JUMP +400
            self.assertEqual(read_events[2]["motion"], "JUMP +400")

            text = out.getvalue()
            self.assertIn("[SEQ]", text)
            self.assertIn("[JUMP +400]", text)

    def test_fails_deduplication_and_counts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "trace.log"
            log_path.write_text(SYNTHETIC_LOG, encoding="utf-8")

            json_path = Path(tmp) / "fails.json"
            out = io.StringIO()
            with redirect_stdout(out):
                rc = fs_trace.main(["fails", str(log_path), "--json", str(json_path)])
            self.assertEqual(rc, 0)

            records = json.loads(json_path.read_text(encoding="utf-8"))
            by_path = {r["path"]: r for r in records}
            self.assertEqual(len(records), 4)
            self.assertEqual(by_path["/dev_hdd0/game/BLUS/USRDIR/missing.bin"]["count"], 2)
            self.assertEqual(by_path["/dev_hdd0/game/BLUS/USRDIR/missing.bin"]["first_line"], 12)
            self.assertEqual(by_path["/dev_hdd0/game/BLUS/USRDIR/no_such_dir"]["count"], 1)
            self.assertEqual(by_path["/dev_hdd0/game/BLUS/USRDIR/locked.sdat"]["count"], 1)
            self.assertEqual(by_path["/dev_hdd0/game/BLUS/USRDIR/empty_dir"]["count"], 1)

    def test_stalls_by_watchdog_gap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "trace.log"
            log_path.write_text(SYNTHETIC_LOG, encoding="utf-8")

            json_path = Path(tmp) / "stalls.json"
            out = io.StringIO()
            with redirect_stdout(out):
                rc = fs_trace.main(["stalls", str(log_path), "--min-gap", "30", "--json", str(json_path)])
            self.assertEqual(rc, 0)

            rows = json.loads(json_path.read_text(encoding="utf-8"))
            # Last read was between 10s and 20s, so the 60s mark proves at least 40s idle.
            # stream.pak was closed, so not stalled
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["path"], "/dev_hdd0/game/BLUS/USRDIR/audio.dat")
            self.assertEqual(rows[0]["gap_sec"], 40.0)

    def test_missing_file_exits_2(self) -> None:
        err = io.StringIO()
        with redirect_stderr(err):
            rc = fs_trace.main(["files", "/does/not/exist/runtime.log"])
        self.assertEqual(rc, 2)
        self.assertIn("error:", err.getvalue())


class TestFsreadLines(unittest.TestCase):
    def test_fsread_counts_once_and_tracks_unique_bytes(self) -> None:
        log = (
            "[fs] open '/dev_bdvd/a.asstrm' -> fd 14\n"
            "[fsread] fd=14 want=100 got=100 pos=0\n"
            "[fs] read fd=14 nbytes=100 -> 100 (magic=4550434B, total=100)  <= FIRST READ ON THIS FD\n"
            "[fsread] fd=14 want=50 got=50 pos=500\n"
            "[evt] unrelated\n"
            "[fsread] fd=14 want=100 got=100 pos=0\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "run.log"
            p.write_bytes(log.encode("utf-8"))
            out = io.StringIO()
            with redirect_stdout(out):
                rc = fs_trace.main(["files", str(p)])
        self.assertEqual(rc, 0)
        text = out.getvalue()
        self.assertIn("reads=3 bytes=250 unique=150", text)


    def test_fsdbg_pair_and_fd_generations(self):
        log = (
            "[fs] open 'old' -> fd 3\n"
            "[fsread] fd=3 want=100 got=50 pos=0\n"
            "[FSDBG] fd=3 raw_nbytes=0x64 clamped=0x64 buf=0x1234 fpos_before=0 n=50 eof=1 err=0\n"
            "[fs] read fd=3 nbytes=100 -> 50 (magic=00000000, total=50)\n"
            "[fsread] fd=3 want=99 got=50 pos=50\n"
            "[fs] read fd=3 nbytes=100 -> 50 (magic=00000000, total=150)\n"
            "[fs] open 'new' -> fd 3\n"
            "[fs] open 'new' -> fd 4\n"
            "[fs] read@ fd=3 off=0 size=20 -> 20\n"
            "[fs] read@ fd=4 off=0 size=20 -> 20\n"
            "[fs] lseek fd=3 off=-1 whence=2\n"
            "[fs] read fd=3 nbytes=1 -> 1 (magic=00000000, total=151)\n"
            "[fs] SdataOpen 'broken' NPD decrypt FAILED (unsupported EDAT/needs license); returning success without a handle\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "log"
            path.write_text(log, encoding="utf-8")
            events = []
            summary = fs_trace.parse_trace(str(path), events.append)
        self.assertEqual(summary.paths["old"].reads, 3)
        self.assertFalse(summary.paths["old"].still_open)
        self.assertEqual([e.motion for e in events if e.kind == "read@"], ["SEQ", "SEQ"])
        self.assertIsNone(events[-2].offset)
        self.assertIsNone(events[-2].motion)
        self.assertEqual(summary.fails["broken"].count, 1)

    def test_timeline_cap_and_stalls_use_live_descriptor(self):
        log = (
            "[WATCHDOG] ---- 10 s ----\n"
            "[fs] open 'a' -> fd 1\n"
            "[fs] read@ fd=1 off=0 size=1 -> 1\n"
            "[fs] close fd=1\n"
            "[fs] open 'a' -> fd 1\n"
            "[WATCHDOG] ---- 20 s ----\n"
            "[WATCHDOG] ---- 100 s ----\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "log"
            path.write_text(log, encoding="utf-8")
            dest = Path(tmp) / "report.json"
            with redirect_stdout(io.StringIO()):
                self.assertEqual(fs_trace.main(["timeline", str(path), "--path", "^a$",
                                                "--max", "1", "--json", str(dest)]), 0)
                self.assertEqual([e["line"] for e in json.loads(dest.read_text())], [2])
                self.assertEqual(fs_trace.main(["stalls", str(path), "--json", str(dest)]), 0)
                self.assertEqual(json.loads(dest.read_text()), [])


if __name__ == "__main__":
    unittest.main()
