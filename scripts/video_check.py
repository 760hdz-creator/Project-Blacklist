#!/usr/bin/env python3
"""Report Bink video cadence, plane pairing, and presentation judder."""
from __future__ import annotations

import argparse
import json
import math
import re
import statistics
from dataclasses import dataclass, field
from pathlib import Path

Y = "1280x720"
CHROMA = "640x360"
VIDEO_SIZES = (Y, CHROMA)
DEFAULT_IMG = 0x16AEE7A5
NUMBER = r"[0-9]+(?:\.[0-9]+)?"
HEX = r"0x[0-9a-fA-F]+"
SIZE = r"[0-9]+x[0-9]+"

PLANE = re.compile(
    rf"\[video-plane\] t=({NUMBER}) frame=(\d+) off={HEX} ({SIZE}) "
    r"hash=([0-9a-fA-F]{16})"
)
RACE = re.compile(
    rf"\[tex-race\] src=(\d+:{HEX}) ({SIZE}) +torn (\d+)/(\d+) reads \(({NUMBER})%\)"
)
PACING_HEADER = re.compile(
    rf"\[FRAMETIME\] (\d+)-(\d+) s: (\d+) frames \(counter (\d+)\.\.(\d+)\), "
    rf"({NUMBER}) fps avg, (\d+) polls, multi=(\d+)"
)
PACING_BUCKET = re.compile(rf"\[FRAMETIME\] +(.+?) +(\d+) +({NUMBER})%")
PACING_STATS = re.compile(
    rf"\[FRAMETIME\] +p50 ({NUMBER}) +p90 ({NUMBER}) +p99 ({NUMBER}) "
    rf"+max ({NUMBER}) ms; bucket changes ({NUMBER})% of frames"
)
HITCH = re.compile(rf"\[FRAMETIME\] +hitch t=({NUMBER}) s +({NUMBER}) ms +\(frame (\d+)\)")
SPU_HEADER = re.compile(rf"\[spu-interp\] ({NUMBER})M steps/s over ({NUMBER})s")
SPU_PAGE = re.compile(rf" +img=({HEX}) ls={HEX} +(\d+)")
SPU_HANDOFF = re.compile(
    rf"\[spu-smc\] microstep img=(\d+) pc={HEX} word .+ handing to the interpreter \(steps=(\d+)\)"
)


@dataclass(frozen=True)
class VideoFrame:
    frame: int
    t_ms: float
    digest: str


@dataclass
class SpuTotals:
    blocks: int = 0
    steps_per_second_sum: float = 0.0
    page_steps: int = 0
    image_page_steps: int = 0
    handoffs: int = 0
    handoff_lines: int = 0

    def merge(self, other: SpuTotals) -> None:
        self.blocks += other.blocks
        self.steps_per_second_sum += other.steps_per_second_sum
        self.page_steps += other.page_steps
        self.image_page_steps += other.image_page_steps
        self.handoffs += other.handoffs
        self.handoff_lines += other.handoff_lines

    def report(self, anchored: bool) -> dict[str, object] | None:
        if not anchored:
            return None
        if not self.blocks:
            return {
                "blocks": 0,
                "note": "no interpreter activity in the window (stats print only after 64K steps)",
            }
        return {
            "blocks": self.blocks,
            "mean_steps_per_second": self.steps_per_second_sum / self.blocks,
            "listed_page_steps": self.page_steps,
            "image_page_steps": self.image_page_steps,
            "image_step_pct": percent(self.image_page_steps, self.page_steps),
            "handoffs": self.handoffs,
        }


@dataclass
class Evidence:
    video: list[VideoFrame] = field(default_factory=list)
    y_frames: set[int] = field(default_factory=set)
    chroma_frames: set[int] = field(default_factory=set)
    duplicates: int = 0
    race: dict[str, dict[str, object]] = field(default_factory=dict)
    pacing_blocks: list[dict[str, object]] = field(default_factory=list)
    hitches: list[dict[str, int | float]] = field(default_factory=list)
    spu: dict[str, object] | None = None
    spu_handoffs: int | None = None


def percent(count: int, total: int) -> float | None:
    return 100.0 * count / total if total else None


def read_log(path: Path, start: int, end: int, image: int) -> Evidence:
    evidence = Evidence()
    anchored = False
    pending_race: dict[str, dict[str, object]] = {}
    spu = SpuTotals()
    pending_spu = SpuTotals()
    active_spu: SpuTotals | None = None
    spu_section = ""
    pacing_block: dict[str, object] | None = None
    pacing_buckets: list[dict[str, object]] = []

    with path.open(encoding="utf-8", errors="replace") as log:
        for raw in log:
            if raw.startswith("[video-plane]"):
                match = PLANE.fullmatch(raw.rstrip("\n"))
                if not match:
                    continue
                time, frame_text, size, digest = match.groups()
                frame = int(frame_text)
                if not start <= frame <= end:
                    continue

                # A later in-window plane confirms the preceding log-order evidence.
                anchored = True
                evidence.race.update(pending_race)
                pending_race.clear()
                spu.merge(pending_spu)
                if active_spu is pending_spu:
                    active_spu = spu
                pending_spu = SpuTotals()

                if size == Y:
                    evidence.y_frames.add(frame)
                    digest = digest.upper()
                    if evidence.video and evidence.video[-1].digest == digest:
                        evidence.duplicates += 1
                    else:
                        evidence.video.append(VideoFrame(frame, float(time), digest))
                elif size == CHROMA:
                    evidence.chroma_frames.add(frame)

            elif raw.startswith("[FRAMETIME]"):
                line = raw.rstrip("\n")
                if match := PACING_HEADER.fullmatch(line):
                    s0, s1, count, f0, f1, fps, polls, multi = match.groups()
                    pacing_block = None
                    if int(f0) <= end and int(f1) >= start:
                        pacing_buckets = []
                        pacing_block = {
                            "from_s": int(s0), "to_s": int(s1), "frames": int(count),
                            "from_frame": int(f0), "to_frame": int(f1), "fps_avg": float(fps),
                            "polls": int(polls), "multi": int(multi), "buckets": pacing_buckets,
                            "interval_ms": None, "bucket_changes_pct": None,
                        }
                        evidence.pacing_blocks.append(pacing_block)
                elif match := HITCH.fullmatch(line):
                    time, ms, frame_text = match.groups()
                    frame = int(frame_text)
                    if start <= frame <= end:
                        evidence.hitches.append({"frame": frame, "t_s": float(time), "ms": float(ms)})
                elif pacing_block is not None:
                    if match := PACING_STATS.fullmatch(line):
                        p50, p90, p99, maximum, changes = map(float, match.groups())
                        pacing_block["interval_ms"] = {
                            "p50": p50, "p90": p90, "p99": p99, "max": maximum,
                        }
                        pacing_block["bucket_changes_pct"] = changes
                    elif match := PACING_BUCKET.fullmatch(line):
                        label, count, pct = match.groups()
                        pacing_buckets.append({"label": label, "count": int(count), "pct": float(pct)})

            elif raw.startswith("[spu-interp]"):
                spu_section = ""
                active_spu = None
                if anchored and (match := SPU_HEADER.fullmatch(raw.rstrip("\n"))):
                    active_spu = pending_spu
                    active_spu.blocks += 1
                    active_spu.steps_per_second_sum += float(match[1]) * 1_000_000
                    spu_section = "header"
            elif spu_section and raw.rstrip("\n") == "  top pages (steps):":
                spu_section = "pages"
            elif spu_section and raw.rstrip("\n") == "  top entries (calls):":
                spu_section = ""
            elif active_spu is not None and spu_section == "pages" and (match := SPU_PAGE.fullmatch(raw.rstrip("\n"))):
                steps = int(match[2])
                active_spu.page_steps += steps
                if int(match[1], 16) == image:
                    active_spu.image_page_steps += steps
            elif anchored and raw.startswith("[spu-smc] microstep"):
                match = SPU_HANDOFF.fullmatch(raw.rstrip("\n"))
                if match:
                    pending_spu.handoff_lines += 1
                    pending_spu.handoffs += int(match[1]) == image
            elif anchored and raw.startswith("[tex-race]"):
                match = RACE.fullmatch(raw.rstrip("\n"))
                if match and match[2] in VIDEO_SIZES:
                    source, size, torn_text, reads_text, _ = match.groups()
                    torn, reads = int(torn_text), int(reads_text)
                    # The counters are process-wide, so cumulative samples cannot be summed.
                    pending_race[size] = {
                        "source": source, "torn": torn, "reads": reads, "torn_pct": percent(torn, reads),
                    }
    evidence.spu = spu.report(anchored)
    if spu.handoff_lines:
        evidence.spu_handoffs = spu.handoffs
    return evidence


def cadence_report(evidence: Evidence, fps: float) -> dict[str, object]:
    video = evidence.video
    expected = 1000.0 / fps
    gaps = sorted(
        ((current.t_ms - previous.t_ms, index) for index, (previous, current)
         in enumerate(zip(video, video[1:]), 1)),
        reverse=True,
    )
    held = [ms for ms, _ in gaps if ms > 1.5 * expected]
    intervals = [ms for ms, _ in reversed(gaps)]
    # Linear interpolation gives defined percentiles even for a single gap.
    cutoffs = statistics.quantiles(intervals, n=100, method="inclusive") if len(intervals) > 1 else intervals * 99
    span = video[-1].t_ms - video[0].t_ms if len(video) > 1 else None
    return {
        "video_frames": len(video),
        "duplicate_decodes": evidence.duplicates,
        "intervals": len(gaps),
        "expected_interval_ms": expected,
        "span_ms": span,
        "achieved_fps": 1000.0 * len(gaps) / span if span is not None and span > 0 else None,
        "held": len(held),
        "held_pct": percent(len(held), len(video)),
        "estimated_lost_frames": sum(round(ms / expected) - 1 for ms in held),
        "fast": sum(ms < 0.5 * expected for ms, _ in gaps),
        "interval_ms": (
            dict(zip(("p50", "p90", "p99", "max"), (cutoffs[49], cutoffs[89], cutoffs[98], intervals[-1])))
            if gaps else None
        ),
        "worst_gaps": [
            {"frame": video[index].frame, "t_ms": video[index].t_ms, "gap_ms": ms}
            for ms, index in gaps[:10]
        ],
    }


def pairing_report(evidence: Evidence) -> dict[str, object] | None:
    if not (evidence.y_frames or evidence.chroma_frames):
        return None
    y, chroma = evidence.y_frames, evidence.chroma_frames
    new_y = {item.frame for item in evidence.video}
    y_missing = sum(frame not in chroma and frame + 1 not in chroma for frame in new_y)
    chroma_missing = sum(frame not in y and frame - 1 not in y for frame in chroma)
    total = len(evidence.video)
    # With no new Y frames, any unmatched decode makes that side fully unpaired.
    def pairing_pct(unmatched: int) -> float:
        return 100.0 * unmatched / total if total else (100.0 if unmatched else 0.0)

    return {
        "y_without_chroma": y_missing, "y_without_chroma_pct": pairing_pct(y_missing),
        "chroma_without_y": chroma_missing, "chroma_without_y_pct": pairing_pct(chroma_missing),
        "unpaired_pct": pairing_pct(y_missing + chroma_missing),
    }


def analyze(path: Path, start: int, end: int, fps: float, image: int) -> dict[str, object]:
    evidence = read_log(path, start, end, image)
    cadence = cadence_report(evidence, fps)
    pairing = pairing_report(evidence)
    choppy: list[dict[str, object]] = []
    torn: list[dict[str, object]] = []
    judder: list[dict[str, object]] = []
    rules = [
        (choppy, "held_pct", cadence["held_pct"], ">=", 5.0),
        (choppy, "achieved_fps", cadence["achieved_fps"], "<", 0.9 * fps),
        (choppy, "max_hitch_ms", max((hitch["ms"] for hitch in evidence.hitches), default=None), ">=", 100.0),
        (torn, "unpaired_pct", pairing["unpaired_pct"] if pairing else None, ">=", 5.0),
    ]
    rules.extend(
        (torn, f"torn_pct_{size}", sample["torn_pct"], ">=", 0.5)
        for size, sample in evidence.race.items()
    )
    for triggers, metric, value, operator, threshold in rules:
        if isinstance(value, (int, float)) and (value >= threshold if operator == ">=" else value < threshold):
            triggers.append({"metric": metric, "value": value, "operator": operator, "threshold": threshold})

    for block in evidence.pacing_blocks:
        buckets = block["buckets"]
        short_pct = next((bucket["pct"] for bucket in buckets if bucket["label"] == "<8"), None)
        for metric, value, threshold in (
            ("under_8_ms_pct", short_pct, 10.0),
            ("bucket_changes_pct", block["bucket_changes_pct"], 50.0),
        ):
            if isinstance(value, (int, float)) and value >= threshold:
                judder.append({
                    "metric": metric, "value": value, "operator": ">=", "threshold": threshold,
                    "from_frame": block["from_frame"], "to_frame": block["to_frame"],
                })

    hints = []
    if choppy and evidence.spu:
        share = evidence.spu.get("image_step_pct")
        if (isinstance(share, (int, float)) and share >= 20) or evidence.spu_handoffs:
            hints.append("SPU-interpreter bound (MP3/MultiStream decoder image interpreted)")
    if torn:
        hints.append("decode race: refresh all planes of a video frame together or re-hash after the Bink fence")
    if judder:
        hints.append(
            "uneven present pacing: video frames stay on screen for varying times "
            "(present intervals spread over several buckets); pace flips to the video's 33.3 ms cadence"
        )

    return {
        "window": {"from_frame": start, "to_frame": end, "fps": fps, "image": image},
        "verdict": "+".join(name for name, hits in (
            ("CHOPPY", choppy), ("TORN", torn), ("JUDDER", judder),
        ) if hits) or "CLEAN",
        "choppy_triggers": choppy,
        "torn_triggers": torn,
        "judder_triggers": judder,
        "cause_hints": hints,
        "cadence": cadence if evidence.video else None,
        "pairing": pairing,
        "torn_reads": {size: evidence.race.get(size) for size in VIDEO_SIZES},
        "frame_pacing": (
            {"blocks": evidence.pacing_blocks, "hitches": evidence.hitches}
            if evidence.pacing_blocks or evidence.hitches else None
        ),
        "spu": evidence.spu,
        **({"spu_handoffs": evidence.spu_handoffs} if evidence.spu_handoffs is not None
           and evidence.spu is not None and not evidence.spu["blocks"] else {}),
    }


def show_fields(
    data: object, indent: str = "  ",
) -> None:
    """Render each report field, including missing values, in plain text."""
    if data is None:
        print(f"{indent}insufficient data")
    elif isinstance(data, dict):
        for name, value in data.items():
            label = name.replace("_", " ")
            if isinstance(value, (dict, list)) and value:
                print(f"{indent}{label}")
                show_fields(value, indent + "  ")
            elif isinstance(value, list):
                print(f"{indent}{label}: none")
            else:
                display = "insufficient data" if value is None else value
                if isinstance(value, float):
                    display = f"{value:.6g}"
                print(f"{indent}{label}: {display}")
    elif isinstance(data, list):
        if not data:
            print(f"{indent}none")
        for value in data:
            if isinstance(value, dict):
                print(f"{indent}-")
                show_fields(value, indent + "  ")
            else:
                print(f"{indent}{value}")


def print_report(report: dict[str, object]) -> None:
    print(f"Verdict: {report['verdict']}")
    for label, key in (
        ("Window", "window"),
        ("CHOPPY triggers", "choppy_triggers"),
        ("TORN triggers", "torn_triggers"),
        ("JUDDER triggers", "judder_triggers"),
        ("Cause hints", "cause_hints"),
        ("Video cadence", "cadence"),
        ("Y and chroma pairing", "pairing"),
        ("Torn reads by size", "torn_reads"),
        ("Frame pacing", "frame_pacing"),
        ("SPU interpreter", "spu"),
    ):
        print(label)
        show_fields(report[key])
    if "spu_handoffs" in report:
        print(f"  handoffs: {report['spu_handoffs']}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path, metavar="LOG")
    parser.add_argument("--from-frame", type=int, default=3000)
    parser.add_argument("--to-frame", type=int, default=12500)
    parser.add_argument("--fps", type=float, default=30)
    parser.add_argument("--img", type=lambda value: int(value, 0), default=DEFAULT_IMG)
    parser.add_argument("--json", action="store_true")
    try:
        args = parser.parse_args()
    except SystemExit:
        return 0
    try:
        if not math.isfinite(args.fps) or args.fps <= 0 or not math.isfinite(1000.0 / args.fps):
            raise ValueError("--fps must be finite and positive with a representable interval")
        if args.from_frame > args.to_frame:
            raise ValueError("--from-frame must be at most --to-frame")
        report = analyze(args.log, args.from_frame, args.to_frame, args.fps, args.img)
    except (OSError, ValueError) as error:
        if args.json:
            print(json.dumps({"error": str(error)}))
        else:
            print(f"insufficient data: {error}")
        return 0
    if args.json:
        print(json.dumps(report))
    else:
        print_report(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())