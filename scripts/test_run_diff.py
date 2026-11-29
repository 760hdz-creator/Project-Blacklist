#!/usr/bin/env python3
"""Test run_diff.py with synthetic logs (no game data)."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))  # works under python -I

from run_diff import normalize

SCRIPT = Path(__file__).with_name("run_diff.py")
MENU = "[cellFs] menu.umd\n"
PAD = "[cellPad] GetData polling begins\n"
FRAME = "[live-draw] frame 100 submitted\n"
MARK = "[WATCHDOG] ---- 10 s ----\n"
MISS = "[spurs-job] dispatch MISS fp=0x000000000000FDA1 size=64 job=0x12345678 (#1)\n"


class RunDiffTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.a, self.b, self.out = (root / name for name in ("a.log", "b.log", "diff.json"))

    def run_diff(self, a, b, *args):
        self.a.write_text(a, encoding="utf-8")
        self.b.write_text(b, encoding="utf-8")
        return subprocess.run(
            [sys.executable, str(SCRIPT), str(self.a), str(self.b),
             "--json", str(self.out), *args], text=True, capture_output=True,
        )

    def report(self):
        return json.loads(self.out.read_text(encoding="utf-8"))

    def test_normalization(self):
        self.assertEqual(
            normalize(b"[ppu] bctr to NULL from func_00AB1234+0xC tid=7 lr=000000000000123A"),
            normalize(b"[ppu] bctr to NULL from func_00CD5678+0x20 tid=42 lr=00000000000012BF"),
        )
        # A new CELL error code is a new class (cross-review finding: it used to collapse to "#").
        self.assertNotEqual(
            normalize(b"[cellGame] error: GetParamString -> 0x8002CB24 (tid=3)"),
            normalize(b"[cellGame] error: GetParamString -> 0x8002CB22 (tid=3)"),
        )
        self.assertEqual(
            normalize(b"[cellGame] error: GetParamString -> 0x8002CB24 (tid=3 buf=0x10001234)"),
            normalize(b"[cellGame] error: GetParamString -> 0x8002CB24 (tid=9 buf=0xD0005678)"),
        )
        result = self.run_diff(MENU + MISS, MENU + MISS.replace("size=64", "size=9") * 2)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([row["delta"] for row in self.report()["errors"]], [1])

    def test_milestone_order_and_watchdog(self):
        result = self.run_diff(MENU + PAD + FRAME + MARK,
                               MARK + PAD + MENU + FRAME + "[WATCHDOG] ---- 20 s ----\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = self.report()
        self.assertEqual(report["progress"], "equal")
        self.assertEqual(report["b"]["milestones"]["pad polling began"],
                         {"line": 2, "second": 10, "frame": None})
        self.assertEqual(report["b"]["watchdog"][-1]["fps"], 10)
        self.assertEqual(report["divergence"]["reason"], "milestone pad polling began")

    def test_new_error_and_context(self):
        result = self.run_diff(MENU, MENU + MARK + MISS + PAD + FRAME, "--max", "0")
        self.assertEqual(result.returncode, 1, result.stderr)
        report = self.report()
        self.assertEqual(report["progress"], "B")
        self.assertEqual(report["errors"][0]["a"], 0)
        self.assertEqual(report["divergence"]["line"], 3)
        self.assertEqual(report["divergence"]["context"],
                         [line.rstrip() for line in (MENU + MARK + MISS + PAD + FRAME).splitlines()])

    def test_new_cell_error_fails_gate(self):
        error = "[cellGame] error: GetParamString -> 0x8002CB24 (tid=3)\n"
        result = self.run_diff(MENU + error, MENU + error.replace("CB24", "CB22"))
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("0x8002CB22", self.report()["divergence"]["reason"])

    def test_new_unresolved_nid_fails_gate(self):
        error = "[hle] UNRESOLVED NID 0x9638F766 -> faking CELL_OK (unregistered import)\n"
        result = self.run_diff(MENU + error, MENU + error + error.replace("9638F766", "1234ABCD"))
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("0x1234ABCD", self.report()["divergence"]["reason"])

    def test_lost_progress(self):
        for a, b in ((MENU + PAD, MENU), (MENU + FRAME, MENU + FRAME.replace("100", "90"))):
            with self.subTest(a=a, b=b):
                result = self.run_diff(a, b)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(self.report()["progress"], "A")

    def test_named_calls(self):
        call = "[HLE] _sys_spu_image_import(img=0x12345678 src=0x789ABCDE r5=0x0 r6=0x0)\n"
        snapshot = "[WATCHDOG]   guest-tid 1   in HLE _sys_spu_image_import\n"
        result = self.run_diff(MENU + call, MENU + call * 2 + snapshot)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.report()["calls"],
                         [{"name": "_sys_spu_image_import", "a": 1, "b": 2, "delta": 1}])

    def test_bad_input(self):
        for b, options in (("", ()), (MENU, ("--max", "-1")),
                           (MENU, ("--symbols", str(self.out)))):
            with self.subTest(b=b, options=options):
                self.assertEqual(self.run_diff(MENU, b, *options).returncode, 2)


if __name__ == "__main__":
    unittest.main()