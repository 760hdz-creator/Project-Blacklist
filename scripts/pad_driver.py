#!/usr/bin/env python3
"""Closed-loop menu driver for PS3 static recompilation runtime logs and PAD_FILE input hook.

Usage:
    python3 scripts/pad_driver.py encode "8:START,14:START,28:CROSS,30:DOWN+CROSS"
    python3 scripts/pad_driver.py encode --decode "8:0x0008,28:0x4000"
    python3 scripts/pad_driver.py run --log LOG --pad-file PAD --plan PLAN [--timeout S] [--poll-ms 100] [--dry-run]

Never starts or kills the game process; only tails LOG and atomically writes PAD.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import tempfile
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path

BUTTON_MASKS: dict[str, int] = {
    "SELECT": 0x0001,
    "L3": 0x0002,
    "R3": 0x0004,
    "START": 0x0008,
    "UP": 0x0010,
    "RIGHT": 0x0020,
    "DOWN": 0x0040,
    "LEFT": 0x0080,
    "L2": 0x0100,
    "R2": 0x0200,
    "L1": 0x0400,
    "R1": 0x0800,
    "TRIANGLE": 0x1000,
    "CIRCLE": 0x2000,
    "CROSS": 0x4000,
    "SQUARE": 0x8000,
}

MAX_SCRIPT_EVENTS = 256
ADMISSION_TIMEOUT_S = 10.0
WIN_SHARE_RETRY_S = 2.0


class PadDriverError(ValueError):
    """Raised on bad arguments, invalid button/script syntax, or malformed plan files."""


class PlanExecutionError(RuntimeError):
    """Raised when a plan step fails at runtime (timeout, failed expect, or admission timeout)."""

    def __init__(self, step_num: int, step_desc: str, message: str) -> None:
        super().__init__(message)
        self.step_num = step_num
        self.step_desc = step_desc
        self.message = message


def parse_buttons(expr: str) -> int:
    """Parse a '+' joined button expression (case insensitive) into a bitmask."""
    parts = [p.strip() for p in expr.split("+")]
    if not parts or any(not p for p in parts):
        raise PadDriverError(f"Invalid button expression: {expr!r}")
    mask = 0
    for part in parts:
        key = part.upper()
        if key not in BUTTON_MASKS:
            valid = ", ".join(BUTTON_MASKS.keys())
            raise PadDriverError(f"Unknown button name {part!r}; valid buttons: {valid}")
        mask |= BUTTON_MASKS[key]
    return mask


def format_buttons(mask: int) -> str:
    """Convert a bitmask into '+' joined canonical button names (or hex fallback)."""
    if mask == 0:
        return "NONE"
    names = [name for name, bit in BUTTON_MASKS.items() if (mask & bit) == bit]
    known_bits = 0
    for bit in BUTTON_MASKS.values():
        if (mask & bit) == bit:
            known_bits |= bit
    remainder = mask & ~known_bits
    if remainder:
        names.append(f"0x{remainder:04X}")
    return "+".join(names)


def parse_number_auto_base(token: str) -> int:
    """Parse decimal or 0x/0X hex integer token."""
    try:
        return int(token, 0)
    except ValueError as exc:
        raise PadDriverError(f"Invalid integer mask token: {token!r}") from exc


def format_time_token(val: float) -> str:
    """Format a timestamp token cleanly."""
    if val.is_integer():
        return str(int(val))
    return f"{val:g}"


def encode_script(spec: str) -> str:
    """Encode 'sec:BUTTONS,sec:BUTTONS,...' into PAD_SCRIPT format with hex masks."""
    raw = spec.strip()
    if not raw:
        raise PadDriverError("Empty PAD_SCRIPT specification.")
    items = [entry.strip() for entry in raw.split(",")]
    if any(not item for item in items):
        raise PadDriverError(f"Empty event entry in PAD_SCRIPT specification: {spec!r}")
    if len(items) > MAX_SCRIPT_EVENTS:
        raise PadDriverError(
            f"Too many events ({len(items)}); maximum allowed is {MAX_SCRIPT_EVENTS}."
        )

    encoded_events: list[str] = []
    prev_sec: float | None = None
    for item in items:
        if ":" not in item:
            raise PadDriverError(f"Expected '<sec>:<buttons>' in event {item!r}")
        sec_str, btn_str = item.split(":", 1)
        sec_str = sec_str.strip()
        try:
            sec = float(sec_str)
        except ValueError as exc:
            raise PadDriverError(f"Invalid time value {sec_str!r} in event {item!r}") from exc
        if sec != sec or sec in (float("inf"), float("-inf")) or sec < 0:
            raise PadDriverError(f"Time value must be finite and >= 0, got {sec_str!r}")
        if prev_sec is not None and sec < prev_sec:
            raise PadDriverError(
                f"Events must be sorted by time; {sec} appears after {prev_sec}"
            )
        prev_sec = sec
        mask = parse_buttons(btn_str)
        encoded_events.append(f"{format_time_token(sec)}:0x{mask:04X}")

    return ",".join(encoded_events)


def decode_script(script_str: str) -> str:
    """Decode 'sec:mask,sec:mask,...' (hex or decimal masks) into human readable button names."""
    raw = script_str.strip()
    if not raw:
        raise PadDriverError("Empty PAD_SCRIPT string to decode.")
    items = [entry.strip() for entry in raw.split(",")]
    if any(not item for item in items):
        raise PadDriverError(f"Empty event entry in PAD_SCRIPT string: {script_str!r}")
    if len(items) > MAX_SCRIPT_EVENTS:
        raise PadDriverError(
            f"Too many events ({len(items)}); maximum allowed is {MAX_SCRIPT_EVENTS}."
        )

    decoded: list[str] = []
    for item in items:
        if ":" not in item:
            raise PadDriverError(f"Expected '<sec>:<mask>' in event {item!r}")
        sec_str, mask_str = item.split(":", 1)
        sec_str = sec_str.strip()
        mask_str = mask_str.strip()
        try:
            sec = float(sec_str)
        except ValueError as exc:
            raise PadDriverError(f"Invalid time value {sec_str!r} in event {item!r}") from exc
        mask = parse_number_auto_base(mask_str)
        if mask < 0:
            raise PadDriverError(f"Mask cannot be negative: {mask_str!r}")
        decoded.append(f"{format_time_token(sec)}:{format_buttons(mask)}")

    return ",".join(decoded)


@dataclass
class WaitStep:
    line_no: int
    raw: str
    pattern: re.Pattern[str]
    regex_text: str
    timeout_s: float | None


@dataclass
class SleepStep:
    line_no: int
    raw: str
    seconds: float


@dataclass
class PressStep:
    line_no: int
    raw: str
    mask: int
    buttons_text: str
    hold: int
    times: int
    gap: float


@dataclass
class ExpectStep:
    line_no: int
    raw: str
    pattern: re.Pattern[str]
    regex_text: str
    within_s: float


@dataclass
class LabelStep:
    line_no: int
    raw: str
    name: str


@dataclass
class GotoIfStep:
    line_no: int
    raw: str
    target: str
    pattern: re.Pattern[str]
    regex_text: str
    within_s: float


PlanStep = WaitStep | SleepStep | PressStep | ExpectStep | LabelStep | GotoIfStep


def _extract_slash_regex(text: str, start_idx: int, line_no: int) -> tuple[str, re.Pattern[str], int]:
    """Parse `/REGEX/` starting at `start_idx` (which must be '/'), supporting escaped '\\/'."""
    if start_idx >= len(text) or text[start_idx] != "/":
        raise PadDriverError(f"Line {line_no}: expected '/' to start regex.")
    i = start_idx + 1
    chars: list[str] = []
    escaped = False
    while i < len(text):
        ch = text[i]
        if escaped:
            if ch == "/":
                chars.append("/")
            else:
                chars.append("\\" + ch)
            escaped = False
        elif ch == "\\":
            escaped = True
        elif ch == "/":
            regex_str = "".join(chars)
            try:
                compiled = re.compile(regex_str)
            except re.error as exc:
                raise PadDriverError(f"Line {line_no}: invalid regex /{regex_str}/: {exc}") from exc
            return regex_str, compiled, i + 1
        else:
            chars.append(ch)
        i += 1
    raise PadDriverError(f"Line {line_no}: unterminated '/' regex.")


def _parse_non_negative_float(token: str, field_name: str, line_no: int) -> float:
    try:
        val = float(token)
    except ValueError as exc:
        raise PadDriverError(f"Line {line_no}: invalid {field_name} {token!r}") from exc
    if val != val or val in (float("inf"), float("-inf")) or val < 0:
        raise PadDriverError(f"Line {line_no}: {field_name} must be finite and >= 0, got {token!r}")
    return val


def _parse_positive_int(token: str, field_name: str, line_no: int) -> int:
    try:
        val = int(token, 10)
    except ValueError as exc:
        raise PadDriverError(f"Line {line_no}: invalid {field_name} {token!r}") from exc
    if val < 1:
        raise PadDriverError(f"Line {line_no}: {field_name} must be >= 1, got {token!r}")
    return val


def parse_plan(plan_path: str) -> tuple[list[PlanStep], dict[str, int]]:
    """Parse a PLAN file into ordered steps and a label to index map."""
    path = Path(plan_path)
    if not path.exists() or not path.is_file():
        raise PadDriverError(f"Plan file not found: {plan_path}")
    try:
        content = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise PadDriverError(f"Failed to read plan file {plan_path}: {exc}") from exc

    steps: list[PlanStep] = []
    labels: dict[str, int] = {}

    for line_no, raw_line in enumerate(content.splitlines(), 1):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue

        parts = stripped.split(None, 1)
        cmd = parts[0]
        rest = parts[1].strip() if len(parts) > 1 else ""

        if cmd == "wait":
            if not rest.startswith("/"):
                raise PadDriverError(f"Line {line_no}: 'wait' requires /REGEX/.")
            reg_str, pat, end_idx = _extract_slash_regex(rest, 0, line_no)
            tail = rest[end_idx:].strip().split()
            timeout_s: float | None = None
            if tail:
                if len(tail) == 2 and tail[0] == "timeout":
                    timeout_s = _parse_non_negative_float(tail[1], "timeout", line_no)
                else:
                    raise PadDriverError(
                        f"Line {line_no}: unexpected trailing tokens in 'wait': {' '.join(tail)}"
                    )
            steps.append(WaitStep(line_no, stripped, pat, reg_str, timeout_s))

        elif cmd == "sleep":
            tokens = rest.split()
            if len(tokens) != 1:
                raise PadDriverError(f"Line {line_no}: 'sleep' expects <seconds>.")
            sec = _parse_non_negative_float(tokens[0], "sleep seconds", line_no)
            steps.append(SleepStep(line_no, stripped, sec))

        elif cmd == "press":
            tokens = rest.split()
            if not tokens:
                raise PadDriverError(f"Line {line_no}: 'press' requires BUTTONS.")
            buttons_text = tokens[0]
            try:
                mask = parse_buttons(buttons_text)
            except PadDriverError as exc:
                raise PadDriverError(f"Line {line_no}: {exc}") from exc
            hold = 40
            times = 1
            gap = 0.0
            idx = 1
            while idx < len(tokens):
                opt = tokens[idx]
                if opt == "hold":
                    if idx + 1 >= len(tokens):
                        raise PadDriverError(f"Line {line_no}: 'hold' requires a count.")
                    hold = _parse_positive_int(tokens[idx + 1], "hold", line_no)
                    idx += 2
                elif opt == "times":
                    if idx + 1 >= len(tokens):
                        raise PadDriverError(f"Line {line_no}: 'times' requires a count.")
                    times = _parse_positive_int(tokens[idx + 1], "times", line_no)
                    idx += 2
                elif opt == "gap":
                    if idx + 1 >= len(tokens):
                        raise PadDriverError(f"Line {line_no}: 'gap' requires seconds.")
                    gap = _parse_non_negative_float(tokens[idx + 1], "gap", line_no)
                    idx += 2
                else:
                    raise PadDriverError(f"Line {line_no}: unknown 'press' option {opt!r}")
            steps.append(PressStep(line_no, stripped, mask, buttons_text, hold, times, gap))

        elif cmd == "expect":
            if not rest.startswith("/"):
                raise PadDriverError(f"Line {line_no}: 'expect' requires /REGEX/ within S.")
            reg_str, pat, end_idx = _extract_slash_regex(rest, 0, line_no)
            tail = rest[end_idx:].strip().split()
            if len(tail) != 2 or tail[0] != "within":
                raise PadDriverError(f"Line {line_no}: 'expect' requires 'within S'.")
            within_s = _parse_non_negative_float(tail[1], "within", line_no)
            steps.append(ExpectStep(line_no, stripped, pat, reg_str, within_s))

        elif cmd == "label":
            tokens = rest.split()
            if len(tokens) != 1 or not re.match(r"^[A-Za-z_]\w*$", tokens[0]):
                raise PadDriverError(f"Line {line_no}: 'label' requires a valid identifier NAME.")
            name = tokens[0]
            if name in labels:
                raise PadDriverError(f"Line {line_no}: duplicate label {name!r}")
            labels[name] = len(steps)
            steps.append(LabelStep(line_no, stripped, name))

        elif cmd == "goto":
            tokens = rest.split()
            if len(tokens) < 5 or tokens[1] != "if":
                raise PadDriverError(
                    f"Line {line_no}: expected 'goto NAME if /REGEX/ seen within S'."
                )
            target = tokens[0]
            if not re.match(r"^[A-Za-z_]\w*$", target):
                raise PadDriverError(f"Line {line_no}: invalid goto target {target!r}")
            if_pos = rest.find("if")
            after_if = rest[if_pos + 2 :].lstrip()
            if not after_if.startswith("/"):
                raise PadDriverError(f"Line {line_no}: expected /REGEX/ after 'if'.")
            reg_str, pat, end_idx = _extract_slash_regex(after_if, 0, line_no)
            tail = after_if[end_idx:].strip().split()
            if len(tail) != 3 or tail[0] != "seen" or tail[1] != "within":
                raise PadDriverError(
                    f"Line {line_no}: expected 'seen within S' after /REGEX/ in goto."
                )
            within_s = _parse_non_negative_float(tail[2], "within", line_no)
            steps.append(GotoIfStep(line_no, stripped, target, pat, reg_str, within_s))

        else:
            raise PadDriverError(f"Line {line_no}: unknown plan command {cmd!r}")

    for step in steps:
        if isinstance(step, GotoIfStep) and step.target not in labels:
            raise PadDriverError(
                f"Line {step.line_no}: goto references undefined label {step.target!r}"
            )

    return steps, labels


def _open_with_win_retry(path: Path, mode: str, retry_s: float = WIN_SHARE_RETRY_S):
    """Open a file, briefly retrying PermissionError caused by concurrent Windows replace/open."""
    deadline = time.monotonic() + retry_s
    while True:
        try:
            return path.open(mode)
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.01)


class LogTailer:
    """Incrementally tails a growing log file, handling non existence, truncation, and recreation."""

    def __init__(self, log_path: str, recent_limit: int = 5) -> None:
        self.path = Path(log_path)
        self.fp = None
        self.inode: tuple[int, int] | None = None
        self.offset = 0
        self.partial = bytearray()
        self.recent_lines: deque[str] = deque(maxlen=recent_limit)
        self.initialized_baseline = False
        self.pending: list[str] = []  # lines handed back by unread(), returned first
        # Only lines already in the log when the driver starts are "old". A log the
        # game creates after we start is read from its first byte.
        self.skip_existing = self._safe_stat() is not None

    def _safe_stat(self):
        try:
            return self.path.stat()
        except (FileNotFoundError, PermissionError, OSError):
            return None

    def _try_open_and_seek_end(self) -> bool:
        st = self._safe_stat()
        if st is None:
            return False
        try:
            fp = _open_with_win_retry(self.path, "rb", retry_s=0.1)
        except OSError:
            return False
        if self.skip_existing:
            fp.seek(0, os.SEEK_END)
        self.fp = fp
        self.inode = (st.st_dev, st.st_ino)
        self.offset = fp.tell()
        self.partial.clear()
        self.initialized_baseline = True
        return True

    def _check_reopen_or_truncate(self) -> None:
        st = self._safe_stat()
        if st is None:
            return

        if self.fp is None:
            self._try_open_and_seek_end()
            return

        current_id = (st.st_dev, st.st_ino)
        if current_id != self.inode or st.st_size < self.offset:
            try:
                self.fp.close()
            except OSError:
                pass
            try:
                fp = _open_with_win_retry(self.path, "rb", retry_s=0.1)
            except OSError:
                self.fp = None
                self.inode = None
                self.offset = 0
                return
            self.fp = fp
            self.inode = current_id
            self.offset = 0
            self.partial.clear()

    def unread(self, lines: list[str]) -> None:
        """Hand lines back so the next poll_new_lines() returns them first, in order."""
        if lines:
            self.pending[:0] = lines

    def poll_new_lines(self) -> list[str]:
        """Lines handed back by unread(), then newly appended complete lines."""
        pending, self.pending = self.pending, []
        return pending + self._poll_file()

    def _poll_file(self) -> list[str]:
        """Read any newly appended complete lines since the last poll."""
        if not self.initialized_baseline:
            if not self._try_open_and_seek_end():
                return []
            return []

        self._check_reopen_or_truncate()
        if self.fp is None:
            return []

        try:
            chunk = self.fp.read()
        except PermissionError:
            # Reopen on Windows if the file was replaced concurrently
            try:
                self.fp.close()
            except OSError:
                pass
            self.fp = None
            self._check_reopen_or_truncate()
            if self.fp is None:
                return []
            try:
                chunk = self.fp.read()
            except OSError:
                return []
        except OSError:
            return []

        if not chunk:
            return []

        self.offset += len(chunk)
        self.partial.extend(chunk)
        new_lines: list[str] = []

        while True:
            nl = self.partial.find(b"\n")
            if nl == -1:
                break
            raw_line = bytes(self.partial[:nl])
            del self.partial[: nl + 1]
            decoded = raw_line.rstrip(b"\r").decode("utf-8", errors="replace")
            self.recent_lines.append(decoded)
            new_lines.append(decoded)

        return new_lines

    def close(self) -> None:
        if self.fp is not None:
            try:
                self.fp.close()
            except OSError:
                pass
            self.fp = None


def write_pad_file_atomic(pad_path: Path, mask: int, hold: int) -> None:
    """Atomically write '0xMASK N' to `pad_path` via a temp file in the same directory + os.replace."""
    pad_path.parent.mkdir(parents=True, exist_ok=True)
    payload = f"0x{mask:04X} {hold}\n".encode("ascii")
    fd, tmp_name = tempfile.mkstemp(prefix=".pad_tmp_", dir=str(pad_path.parent))
    try:
        with os.fdopen(fd, "wb") as tfp:
            tfp.write(payload)
            tfp.flush()
            os.fsync(tfp.fileno())
        deadline = time.monotonic() + WIN_SHARE_RETRY_S
        while True:
            try:
                os.replace(tmp_name, pad_path)
                break
            except PermissionError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.01)
    except Exception:
        try:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
        except OSError:
            pass
        raise


def is_pad_file_empty(pad_path: Path) -> bool:
    """Return True if `pad_path` does not exist or has no non whitespace bytes."""
    try:
        data = pad_path.read_bytes()
    except FileNotFoundError:
        return True
    except PermissionError:
        return False
    except OSError:
        return False
    return len(data.strip()) == 0


def wait_for_regex(
    tailer: LogTailer,
    pattern: re.Pattern[str],
    deadline: float | None,
    poll_s: float,
    lookahead: bool = False,
) -> str | None:
    """Poll new log lines until `pattern` matches or `deadline` is reached.

    Lines after the match in the same batch stay unread for the next step, so a
    burst of log output cannot swallow the next step's trigger. With lookahead
    (goto ... if /RE/ seen within S) the lines scanned without a match are also
    put back: the branch test must not hide them from the steps that follow.
    """
    scanned: list[str] = []
    while True:
        batch = tailer.poll_new_lines()
        for i, line in enumerate(batch):
            if pattern.search(line):
                rest = batch[i + 1:]
                tailer.unread(rest)
                return line
            if lookahead:
                scanned.append(line)
        now = time.monotonic()
        if deadline is not None and now >= deadline:
            if lookahead:
                tailer.unread(scanned)
            return None
        sleep_for = poll_s if deadline is None else min(poll_s, max(0.0, deadline - now))
        if sleep_for > 0:
            time.sleep(sleep_for)


def execute_plan(
    steps: list[PlanStep],
    labels: dict[str, int],
    log_path: str,
    pad_file: str,
    global_timeout_s: float | None,
    poll_ms: int,
) -> int:
    """Execute a parsed plan against a live log file and PAD_FILE."""
    start_time = time.monotonic()
    global_deadline = (start_time + global_timeout_s) if global_timeout_s is not None else None
    poll_s = poll_ms / 1000.0
    pad_path = Path(pad_file)

    tailer = LogTailer(log_path=log_path, recent_limit=5)
    tailer.poll_new_lines()

    def elapsed() -> float:
        return time.monotonic() - start_time

    def effective_deadline(step_timeout_s: float | None) -> float | None:
        now = time.monotonic()
        step_dl = (now + step_timeout_s) if step_timeout_s is not None else None
        if step_dl is not None and global_deadline is not None:
            return min(step_dl, global_deadline)
        return step_dl if step_dl is not None else global_deadline

    pc = 0
    try:
        while pc < len(steps):
            if global_deadline is not None and time.monotonic() >= global_deadline:
                step = steps[pc]
                raise PlanExecutionError(
                    step.line_no, step.raw, f"Global timeout ({global_timeout_s}s) exceeded."
                )

            step = steps[pc]

            if isinstance(step, LabelStep):
                print(f"[{elapsed():6.2f}s] label {step.name}")
                pc += 1

            elif isinstance(step, SleepStep):
                dl = effective_deadline(step.seconds)
                while True:
                    tailer.poll_new_lines()
                    now = time.monotonic()
                    if dl is not None and now >= dl:
                        break
                    rem = poll_s if dl is None else min(poll_s, max(0.0, dl - now))
                    if rem > 0:
                        time.sleep(rem)
                if global_deadline is not None and time.monotonic() >= global_deadline and step.seconds > 0:
                    raise PlanExecutionError(
                        step.line_no, step.raw, f"Global timeout ({global_timeout_s}s) exceeded during sleep."
                    )
                print(f"[{elapsed():6.2f}s] sleep {step.seconds:g}s")
                pc += 1

            elif isinstance(step, WaitStep):
                dl = effective_deadline(step.timeout_s)
                matched = wait_for_regex(tailer, step.pattern, dl, poll_s)
                if matched is None:
                    raise PlanExecutionError(
                        step.line_no, step.raw, f"Timed out waiting for /{step.regex_text}/"
                    )
                print(f"[{elapsed():6.2f}s] {matched}")
                pc += 1

            elif isinstance(step, ExpectStep):
                dl = effective_deadline(step.within_s)
                matched = wait_for_regex(tailer, step.pattern, dl, poll_s)
                if matched is None:
                    raise PlanExecutionError(
                        step.line_no,
                        step.raw,
                        f"Expected /{step.regex_text}/ within {step.within_s:g}s, did not appear",
                    )
                print(f"[{elapsed():6.2f}s] {matched}")
                pc += 1

            elif isinstance(step, GotoIfStep):
                dl = effective_deadline(step.within_s)
                matched = wait_for_regex(tailer, step.pattern, dl, poll_s, lookahead=True)
                if matched is not None:
                    print(f"[{elapsed():6.2f}s] goto {step.target} (matched: {matched})")
                    pc = labels[step.target]
                else:
                    print(
                        f"[{elapsed():6.2f}s] goto {step.target} skipped "
                        f"(/{step.regex_text}/ not seen within {step.within_s:g}s)"
                    )
                    pc += 1

            elif isinstance(step, PressStep):
                for rep in range(step.times):
                    if global_deadline is not None and time.monotonic() >= global_deadline:
                        raise PlanExecutionError(
                            step.line_no, step.raw, f"Global timeout ({global_timeout_s}s) exceeded."
                        )
                    write_pad_file_atomic(pad_path, step.mask, step.hold)
                    admit_deadline = effective_deadline(ADMISSION_TIMEOUT_S)
                    admitted = False
                    while True:
                        tailer.poll_new_lines()
                        if is_pad_file_empty(pad_path):
                            admitted = True
                            break
                        now = time.monotonic()
                        if admit_deadline is not None and now >= admit_deadline:
                            break
                        rem = poll_s if admit_deadline is None else min(poll_s, max(0.0, admit_deadline - now))
                        if rem > 0:
                            time.sleep(rem)
                    if not admitted:
                        raise PlanExecutionError(
                            step.line_no,
                            step.raw,
                            f"PAD file {pad_file} not admitted within {ADMISSION_TIMEOUT_S:g}s",
                        )
                    if rep + 1 < step.times and step.gap > 0:
                        gap_dl = effective_deadline(step.gap)
                        while True:
                            tailer.poll_new_lines()
                            now = time.monotonic()
                            if gap_dl is not None and now >= gap_dl:
                                break
                            rem = poll_s if gap_dl is None else min(poll_s, max(0.0, gap_dl - now))
                            if rem > 0:
                                time.sleep(rem)

                print(
                    f"[{elapsed():6.2f}s] press {step.buttons_text} (0x{step.mask:04X}) hold={step.hold} times={step.times}"
                )
                pc += 1

    except PlanExecutionError as exc:
        print(
            f"FAILED at step line {exc.step_num} ({exc.step_desc}): {exc.message}",
            file=sys.stderr,
        )
        print("Last log lines:", file=sys.stderr)
        recent = list(tailer.recent_lines)
        if recent:
            for rline in recent[-5:]:
                print(f"  {rline}", file=sys.stderr)
        else:
            print("  (none)", file=sys.stderr)
        return 1
    finally:
        tailer.close()

    return 0


def print_dry_run(steps: list[PlanStep]) -> None:
    """Print parsed plan steps without touching the log or pad file."""
    for idx, step in enumerate(steps, 1):
        if isinstance(step, LabelStep):
            print(f"{idx:2d} [line {step.line_no}] label {step.name}")
        elif isinstance(step, SleepStep):
            print(f"{idx:2d} [line {step.line_no}] sleep {step.seconds:g}s")
        elif isinstance(step, WaitStep):
            t_str = f" timeout {step.timeout_s:g}s" if step.timeout_s is not None else ""
            print(f"{idx:2d} [line {step.line_no}] wait /{step.regex_text}/{t_str}")
        elif isinstance(step, ExpectStep):
            print(f"{idx:2d} [line {step.line_no}] expect /{step.regex_text}/ within {step.within_s:g}s")
        elif isinstance(step, GotoIfStep):
            print(
                f"{idx:2d} [line {step.line_no}] goto {step.target} if /{step.regex_text}/ seen within {step.within_s:g}s"
            )
        elif isinstance(step, PressStep):
            print(
                f"{idx:2d} [line {step.line_no}] press {step.buttons_text} (0x{step.mask:04X}) "
                f"hold={step.hold} times={step.times} gap={step.gap:g}s"
            )


def cmd_encode(args: argparse.Namespace) -> int:
    if args.decode:
        print(decode_script(args.spec))
    else:
        print(encode_script(args.spec))
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    if args.timeout is not None and args.timeout < 0:
        raise PadDriverError(f"--timeout must be >= 0, got {args.timeout}")
    if args.poll_ms < 1:
        raise PadDriverError(f"--poll-ms must be >= 1, got {args.poll_ms}")

    steps, labels = parse_plan(args.plan)
    if args.dry_run:
        print_dry_run(steps)
        return 0

    return execute_plan(
        steps=steps,
        labels=labels,
        log_path=args.log,
        pad_file=args.pad_file,
        global_timeout_s=args.timeout,
        poll_ms=args.poll_ms,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pad_driver.py",
        description="Closed loop menu driver for PS3 static recompilation runtime logs and PAD_FILE.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_enc = sub.add_parser("encode", help="Encode or decode PAD_SCRIPT strings.")
    p_enc.add_argument("spec", help='Event list like "8:START,14:START,28:CROSS,30:DOWN+CROSS".')
    p_enc.add_argument(
        "--decode",
        action="store_true",
        help="Decode a PAD_SCRIPT string with hex/decimal masks into button names.",
    )
    p_enc.set_defaults(func=cmd_encode)

    p_run = sub.add_parser("run", help="Tail runtime log and execute a menu plan.")
    p_run.add_argument("--log", required=True, help="Path to growing runtime stderr log file.")
    p_run.add_argument("--pad-file", required=True, help="Path to PAD_FILE hook file.")
    p_run.add_argument("--plan", required=True, help="Path to plan script file.")
    p_run.add_argument("--timeout", type=float, default=None, help="Overall plan timeout in seconds.")
    p_run.add_argument("--poll-ms", type=int, default=100, help="Polling interval in milliseconds (default: 100).")
    p_run.add_argument("--dry-run", action="store_true", help="Parse and print plan steps without running.")
    p_run.set_defaults(func=cmd_run)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except PadDriverError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())