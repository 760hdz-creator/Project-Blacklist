#!/usr/bin/env python3
"""Exercise the isolated video_check CLI with synthetic run logs."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).with_name("video_check.py")
Y = "1280x720"
CHROMA = "640x360"


def plane(frame: int, time: float, digest: int, size: str = Y, offset: int = 0x1000) -> str:
    return f"[video-plane] t={time:.3f} frame={frame} off=0x{offset:X} {size} hash={digest:016X}"


def race(size: str, torn: int, reads: int, offset: int = 0x1000) -> str:
    return (
        f"[tex-race] src=0:0x{offset:X} {size}  torn {torn}/{reads} reads "
        f"({100 * torn / reads:.1f}%)"
    )


def spu(rate: float, target: int, other: int) -> list[str]:
    return [
        f"[spu-interp] {rate}M steps/s over 5s",
        "  top pages (steps):",
        f"    img=0x16AEE7A5 ls=0x05C00  {target}",
        f"    img=0x319ABC12 ls=0x08000  {other}",
        "  top entries (calls):",
        "    img=0x319ABC12 ls=0x0D228  4567",
    ]


HANDOFF = (
    "[spu-smc] microstep img=380561317 pc=0x0D228 word 0x12345678 "
    "handing to the interpreter (steps=2)"
)


class VideoCheckTests(unittest.TestCase):
    def run_check(self, lines: list[str], *options: str, as_json: bool = True) -> str:
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "run.log"
            log.write_text("\n".join(lines) + "\n", encoding="utf-8")
            command = [sys.executable, "-I", str(SCRIPT), str(log), *options]
            if as_json:
                command.append("--json")
            result = subprocess.run(command, capture_output=True, text=True, timeout=10, check=True)
        self.assertEqual(result.stderr, "")
        return result.stdout

    def test_cadence_and_pairing(self) -> None:
        report = json.loads(self.run_check([
            plane(2999, 90, 1),
            plane(3000, 100, 1),
            plane(3001, 105, 9, CHROMA),
            plane(3002, 110, 2, offset=0x2000),
            plane(3003, 120, 2, offset=0x1000),
            plane(3003, 121, 10, CHROMA),
            plane(3003, 122, 11, CHROMA, 0x4000),
            plane(3005, 210, 3),
            plane(3007, 220, 12, CHROMA),
            plane(3008, 250, 4),
            plane(3009, 251, 13, CHROMA),
        ], "--to-frame", "3008"))
        self.assertEqual(report["verdict"], "CHOPPY+TORN")
        cadence = report["cadence"]
        self.assertEqual(cadence["video_frames"], 4)
        self.assertEqual(cadence["duplicate_decodes"], 1)
        self.assertEqual(cadence["held"], 1)
        self.assertEqual(cadence["held_pct"], 25)
        self.assertEqual(cadence["estimated_lost_frames"], 2)
        self.assertEqual(cadence["fast"], 1)
        self.assertAlmostEqual(cadence["achieved_fps"], 20)
        self.assertEqual(len(cadence["worst_gaps"]), 3)
        self.assertEqual(cadence["worst_gaps"][0], {"frame": 3005, "t_ms": 210, "gap_ms": 100})
        for key, value in {"p50": 40, "p90": 88, "p99": 98.8, "max": 100}.items():
            self.assertAlmostEqual(cadence["interval_ms"][key], value)
        pairing = report["pairing"]
        self.assertEqual(pairing["y_without_chroma"], 2)
        self.assertEqual(pairing["chroma_without_y"], 1)
        self.assertEqual(pairing["unpaired_pct"], 75)

    def test_log_order_and_cumulative_race_samples(self) -> None:
        report = json.loads(self.run_check([
            *spu(100, 1000, 0), HANDOFF, race(Y, 10, 100),
            plane(3000, 10, 1),
            race(Y, 3, 512),
            race(CHROMA, 4, 1000),
            race("32x32", 250, 1024),
            *spu(41.3, 100, 300),
            HANDOFF,
            race(Y, 5, 1000, 0x2000),
            *spu(18.7, 50, 50),
            plane(3001, 11, 2, CHROMA),
            plane(3002, 43.333, 2),
            plane(3002, 44, 3, CHROMA),
            race(Y, 500, 2048), HANDOFF, *spu(100, 1000, 0),
            plane(12501, 50, 3),
        ]))
        self.assertEqual(report["verdict"], "TORN")
        self.assertEqual(report["torn_reads"][Y], {
            "source": "0:0x2000", "torn": 5, "reads": 1000, "torn_pct": 0.5,
        })
        self.assertEqual(report["torn_reads"][CHROMA]["torn_pct"], 0.4)
        self.assertEqual(report["spu"], {
            "blocks": 2, "mean_steps_per_second": 30_000_000, "listed_page_steps": 500,
            "image_page_steps": 150, "image_step_pct": 30, "handoffs": 1,
        })
        self.assertEqual([trigger["metric"] for trigger in report["torn_triggers"]], ["torn_pct_1280x720"])

    def test_pacing_and_spu_hint_with_custom_image(self) -> None:
        lines = [
            "[FRAMETIME] 0-1 s: 80 frames (counter 100..180), 80.0 fps avg, 100 polls, multi=0",
            plane(3000, 100, 1), plane(3000, 101, 9, CHROMA),
            *spu(41.3, 100, 300),
            plane(3001, 125, 2), plane(3001, 126, 9, CHROMA),
            "[FRAMETIME] 30-690 s: 26400 frames (counter 3000..29400), 40.0 fps avg, 1300000 polls, multi=12",
            "[FRAMETIME]   12-20 (1 vbl)    6072   23.0%",
            "[FRAMETIME]   p50 26.60  p90 40.10  p99 64.70  max 1400.00 ms; bucket changes 87.0% of frames",
            "[FRAMETIME]   hitch t=309.512 s  100.0 ms  (frame 3001)",
            "[FRAMETIME]   hitch t=330.111 s  1400.0 ms  (frame 3002)",
        ]
        report = json.loads(self.run_check(
            lines, "--to-frame", "3001", "--fps", "40", "--img", "0x319ABC12",
        ))
        self.assertEqual(report["verdict"], "CHOPPY+JUDDER")
        self.assertEqual(report["cadence"]["achieved_fps"], 40)
        self.assertEqual(report["choppy_triggers"], [
            {"metric": "max_hitch_ms", "value": 100.0, "operator": ">=", "threshold": 100.0},
        ])
        self.assertEqual(report["spu"]["image_step_pct"], 75)
        self.assertIn("SPU-interpreter bound", report["cause_hints"][0])
        pacing = report["frame_pacing"]
        self.assertEqual(len(pacing["blocks"]), 1)
        self.assertEqual(pacing["blocks"][0]["fps_avg"], 40)
        self.assertEqual(pacing["blocks"][0]["buckets"][0]["label"], "12-20 (1 vbl)")
        self.assertEqual(pacing["blocks"][0]["interval_ms"]["max"], 1400)
        self.assertEqual(pacing["hitches"], [{"frame": 3001, "t_s": 309.512, "ms": 100}])

    def test_interpreter_block_header_determines_window_membership(self) -> None:
        block = spu(10, 20, 80)
        report = json.loads(self.run_check([
            *spu(99, 9000, 1000),
            plane(3000, 100, 1), plane(3000, 101, 9, CHROMA),
            *block[:3],
            plane(3001, 133.333, 2), plane(3001, 134, 9, CHROMA),
            *block[3:], HANDOFF,
        ]))
        self.assertEqual(report["verdict"], "CLEAN")
        self.assertEqual(report["spu"], {
            "blocks": 1, "mean_steps_per_second": 10_000_000, "listed_page_steps": 100,
            "image_page_steps": 20, "image_step_pct": 20, "handoffs": 0,
        })

    def test_chroma_without_any_y_is_torn(self) -> None:
        report = json.loads(self.run_check([plane(3000, 100, 1, CHROMA)]))
        self.assertEqual(report["verdict"], "TORN")
        self.assertEqual(report["pairing"], {
            "y_without_chroma": 0, "y_without_chroma_pct": 0.0,
            "chroma_without_y": 1, "chroma_without_y_pct": 100.0,
            "unpaired_pct": 100.0,
        })
        self.assertEqual(report["torn_triggers"], [
            {"metric": "unpaired_pct", "value": 100.0, "operator": ">=", "threshold": 5.0},
        ])

    def test_handoff_alone_supports_hint(self) -> None:
        report = json.loads(self.run_check([
            plane(3000, 100, 1), plane(3000, 101, 9, CHROMA),
            HANDOFF,
            plane(3005, 200, 2), plane(3005, 201, 9, CHROMA),
        ]))
        self.assertEqual(report["verdict"], "CHOPPY")
        self.assertEqual(report["spu"]["blocks"], 0)
        self.assertEqual(report["spu_handoffs"], 1)
        self.assertIn("SPU-interpreter bound", report["cause_hints"][0])

    def test_real_frame_pacing_block_reports_judder(self) -> None:
        block = [
            "[FRAMETIME] 20-430 s: 11917 frames (counter 1343..13260), 29.1 fps avg, 374680 polls, multi=0",
            "[FRAMETIME]   <8                2634   22.1%",
            "[FRAMETIME]   8-12               151    1.3%",
            "[FRAMETIME]   12-20 (1 vbl)      749    6.3%",
            "[FRAMETIME]   20-29             2248   18.9%",
            "[FRAMETIME]   29-38 (2 vbl)     4258   35.7%",
            "[FRAMETIME]   38-46              833    7.0%",
            "[FRAMETIME]   46-55 (3 vbl)      643    5.4%",
            "[FRAMETIME]   55-72 (4 vbl)       22    0.2%",
            "[FRAMETIME]   72-105              12    0.1%",
            "[FRAMETIME]   105-250            196    1.6%",
            "[FRAMETIME]   >=250              171    1.4%",
            "[FRAMETIME]   p50 29.32  p90 44.66  p99 427.40  max 1133.78 ms; bucket changes 80.6% of frames",
        ]
        report = json.loads(self.run_check(block))
        self.assertEqual(report["verdict"], "JUDDER")
        self.assertEqual(report["judder_triggers"], [
            {"metric": "under_8_ms_pct", "value": 22.1, "operator": ">=", "threshold": 10.0,
             "from_frame": 1343, "to_frame": 13260},
            {"metric": "bucket_changes_pct", "value": 80.6, "operator": ">=", "threshold": 50.0,
             "from_frame": 1343, "to_frame": 13260},
        ])
        text = self.run_check(block, as_json=False)
        for fragment in ("Verdict: JUDDER", "22.1", "80.6", "pace flips to the video's 33.3 ms cadence"):
            self.assertIn(fragment, text)
        outside = json.loads(self.run_check(block, "--from-frame", "13261", "--to-frame", "14000"))
        self.assertEqual(outside["verdict"], "CLEAN")
        self.assertEqual(outside["judder_triggers"], [])

    def test_judder_thresholds_are_inclusive_and_independent(self) -> None:
        for short, changes, expected in ((10, 49.9, "JUDDER"), (9.9, 50, "JUDDER"), (9.9, 49.9, "CLEAN")):
            with self.subTest(short=short, changes=changes):
                report = json.loads(self.run_check([
                    "[FRAMETIME] 20-430 s: 11917 frames (counter 1343..13260), 29.1 fps avg, 374680 polls, multi=0",
                    f"[FRAMETIME]   <8  1000  {short}%",
                    f"[FRAMETIME]   p50 29.32  p90 44.66  p99 427.40  max 1133.78 ms; bucket changes {changes}% of frames",
                ]))
                self.assertEqual(report["verdict"], expected)

    def test_video_window_without_interpreter_blocks_reports_note(self) -> None:
        lines = [
            *spu(99, 9000, 1000),
            plane(3000, 100, 1), plane(3000, 101, 9, CHROMA),
            plane(3001, 133.333, 2), plane(3001, 134, 9, CHROMA),
            *spu(99, 9000, 1000),
        ]
        report = json.loads(self.run_check(lines))
        self.assertEqual(report["spu"], {
            "blocks": 0,
            "note": "no interpreter activity in the window (stats print only after 64K steps)",
        })
        self.assertIn(report["spu"]["note"], self.run_check(lines, as_json=False))

    def test_empty_report_and_text_output(self) -> None:
        lines = ["unrelated", "[video-plane] t=123 frame=3000 malformed", HANDOFF, race(Y, 1, 100)]
        report = json.loads(self.run_check(lines))
        self.assertEqual(report["verdict"], "CLEAN")
        for key in ("cadence", "pairing", "frame_pacing", "spu"):
            self.assertIsNone(report[key])
        self.assertEqual(report["torn_reads"], {Y: None, CHROMA: None})
        self.assertIn("insufficient data", self.run_check(lines, as_json=False))
        self.assertIn("Verdict: TORN", self.run_check([plane(3000, 100, 1)], as_json=False))

    def test_unreadable_log_returns_zero(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(
                [sys.executable, "-I", str(SCRIPT), str(Path(directory) / "absent.log"), "--json"],
                capture_output=True, text=True, timeout=10, check=True,
            )
        self.assertIn("error", json.loads(result.stdout))


if __name__ == "__main__":
    unittest.main()