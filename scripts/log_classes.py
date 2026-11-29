"""Shared byte-level normalization for runtime log classes."""
import re

NUMBER = re.compile(
    rb"\b(?:0x[0-9a-f]+|func_[0-9a-f]{8}|[0-9a-f]{8,16})(?![\w.])"
    rb"|(?<![\w.])[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:e[+-]?\d+)?(?!\w|\.\d)"
    rb"|\b\d+(?=x\d+\b)|(?<=x)\d+\b",
    re.I,
)

# CELL error codes (0x8001xxxx sysutil, 0x8002xxxx gcm/spurs, ...) name the failure, not a
# moving value: keep them, so a new error code is a new class instead of colliding as "#".
CELL_ERROR = re.compile(rb"(?:0x)?80[0-9a-f]{6}", re.I)


def _mask(match: re.Match) -> bytes:
    token = match.group(0)
    return token if CELL_ERROR.fullmatch(token) else b"#"


# Full-line fast paths for the high-volume runtime records. Variant lines use
# the generic normalizer so suffixes and unrecognized fields remain visible.
WAIT = re.compile(
    rb"\[WAIT\] event_queue_receive\(q=\d+ timeout=\d+\) tid=\d+ "
    rb"cia=0x[0-9a-fA-F]+ lr=0x[0-9a-fA-F]+"
)
SPURS = re.compile(
    rb"\[spurs-job\] dispatch HIT fp=0x[0-9a-fA-F]+ image=-?\d+ job=0x[0-9a-fA-F]+"
)


def class_key(line: bytes) -> bytes:
    """Fold numeric fields and whitespace while retaining message text."""
    line = line.rstrip(b"\r\n")
    if line.startswith(b"[WAIT] ") and WAIT.fullmatch(line):
        return b"[WAIT] event_queue_receive(q=# timeout=#) tid=# cia=# lr=#"
    if line.startswith(b"[spurs-job] ") and SPURS.fullmatch(line):
        return b"[spurs-job] dispatch HIT fp=# image=# job=#"
    return b" ".join(NUMBER.sub(_mask, line).split())
