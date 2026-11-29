"""Shared byte-level normalization for runtime log classes."""
import re

NUMBER = re.compile(
    rb"\b(?:0x[0-9a-f]+|func_[0-9a-f]{8}|[0-9a-f]{8,16})(?![\w.])"
    rb"|(?<![\w.])[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:e[+-]?\d+)?(?!\w|\.\d)"
    rb"|\b\d+(?=x\d+\b)|(?<=x)\d+\b",
    re.I,
)

# Keep the NID of the unresolved import while masking numbers in the rest
# of the line. Compile this separately for the uncommon diagnostic records.
UNRESOLVED_NUMBER = re.compile(
    rb"(?P<unresolved>\bUNRESOLVED[ \t]+NID[ \t]+0x[0-9a-f]{8}\b)|" + NUMBER.pattern,
    re.I,
)

# CELL error codes (0x8001xxxx sysutil, 0x8002xxxx gcm/spurs, ...) name the failure, not a
# moving value: keep them, so a new error code is a new class instead of colliding as "#".
CELL_ERROR = re.compile(rb"(?:0x)?80[0-9a-f]{6}", re.I)


def _mask(match: re.Match) -> bytes:
    token = match.group(0)
    return token if match.lastgroup == "unresolved" or CELL_ERROR.fullmatch(token) else b"#"


# Full-line fast paths for the high-volume runtime records. Variant lines use
# the generic normalizer so suffixes and unrecognized fields remain visible.
WAIT = re.compile(
    rb"\[WAIT\] event_queue_receive\(q=\d+ timeout=\d+\) tid=\d+ "
    rb"cia=0x[0-9a-fA-F]+ lr=0x[0-9a-fA-F]+"
)
SPURS = re.compile(
    rb"\[spurs-job\] dispatch HIT fp=0x[0-9a-fA-F]+ image=-?\d+ job=0x[0-9a-fA-F]+"
)


# Match whole records so interleaved writes and extra fields take the generic
# path. The guards below keep CELL-shaped values in these additional formats.
COMMON = re.compile(
    rb"(?P<semaphore>\[WAIT\] semaphore_wait\(sem=\d+ timeout=\d+\))"
    rb"|(?P<returned>\[spurs-job\] job (?:0x[0-9A-Fa-f]+|\d+) RETURNED rc=-?\d+)"
    rb"|(?P<viewport>\[RSX null\] set_viewport\(-?\d+,-?\d+ \d+x\d+\))"
    rb"|(?P<target>\[RSX null\] set_render_target\(format=\d+, \d+x\d+\))"
    rb"|(?P<send>\[evt\] port_send\(port=\d+ data=0x[0-9A-Fa-f]+/0x[0-9A-Fa-f]+/0x[0-9A-Fa-f]+\))"
    rb"|(?P<full>\[evt\] port_send\(port=\d+\): queue \d+ FULL -> EBUSY)"
)
COMMON_KEYS = {
    "semaphore": b"[WAIT] semaphore_wait(sem=# timeout=#)",
    "returned": b"[spurs-job] job # RETURNED rc=#",
    "viewport": b"[RSX null] set_viewport(#,# #x#)",
    "target": b"[RSX null] set_render_target(format=#, #x#)",
    "send": b"[evt] port_send(port=# data=#/#/#)",
    "full": b"[evt] port_send(port=#): queue # FULL -> EBUSY",
}


def class_key(line: bytes) -> bytes:
    """Fold numeric fields and whitespace while retaining message text."""
    line = line.rstrip(b"\r\n")
    if line.startswith(b"[WAIT] ") and WAIT.fullmatch(line):
        return b"[WAIT] event_queue_receive(q=# timeout=#) tid=# cia=# lr=#"
    if line.startswith(b"[spurs-job] ") and SPURS.fullmatch(line):
        return b"[spurs-job] dispatch HIT fp=# image=# job=#"
    match = COMMON.fullmatch(line)
    may_have_cell_error = b"80" in line
    if match and (not may_have_cell_error or not CELL_ERROR.search(line)):
        return COMMON_KEYS[match.lastgroup]
    if b"nid" in line.lower():
        return b" ".join(UNRESOLVED_NUMBER.sub(_mask, line).split())
    replacement = _mask if may_have_cell_error else b"#"
    return b" ".join(NUMBER.sub(replacement, line).split())
