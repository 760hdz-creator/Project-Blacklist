#!/usr/bin/env python3
"""waitgraph.py - who waits on what, and who could wake them, from a run log.

Offline: parses a log the runtime already writes (stderr of ProjectBlacklist.exe)
and builds, at the LAST watchdog snapshot (or end of log), a wait-for picture:

  thread -> blocked primitive -> owner / producer

Sources it understands (all existing prints, nothing new needed):
  [WATCHDOG] ---- N s ----                        snapshot boundaries
  [WATCHDOG]   guest-tid N in HLE <fn>             thread is inside that HLE call
  [WATCHDOG]   guest-tid N blocked on lwmutex X: owner tid M, recursion R
  [WATCHDOG]   guest-tid N lr=... r3=...  + [GSTACK:watchdog] chain: ...
  [LWM-BLOCK] tid=N lwm=X owner=M ... / [LWM-GOT] tid=N lwm=X
  [WAIT] event_queue_receive(q=Q timeout=T) tid=N cia=.. lr=..
  [evt] q=Q receive RETURNED to tid=N ...
  [evt] queue_create -> id=Q / port_create -> id=P / port_connect(port=P -> queue=Q)
  [evt] port_send(port=P) -> queue id=Q          (only with verbose logging)
  [WAIT] event_flag_wait(flag=F ...)

Findings:
  NO-PRODUCER  a thread's FIRST wait on an event queue, and no port_send to it since
               (the classic "nobody ever sends" hang); repeat waiters that were served
               are listed as idle workers, served-by-unlogged-producer as UNLOGGED-PRODUCER
  LWM-CYCLE    lwmutex owner chain loops back (true lock cycle)
  LWM-SELF     a thread blocks on an lwmutex it owns (fiber / recursion bug)
  LWM-OWNER-WAITS  the owner of a lock someone needs is itself blocked: shows the chain

Usage:
  python scripts/waitgraph.py out/m5/fb_run45.log [--symbols out/symbols/symbols.json]
  python scripts/waitgraph.py LOG --at 450     # use the watchdog snapshot nearest 450 s
Generic for ps3recomp runs; game-specific only through the optional symbol file.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field

RE = {
    "wd_snap": re.compile(r"^\[WATCHDOG\] ---- (\d+) s ----"),
    "wd_hle": re.compile(r"^\[WATCHDOG\]\s+guest-tid (\d+)\s+in HLE (\S+)"),
    "wd_lwm": re.compile(r"^\[WATCHDOG\]\s+guest-tid (\d+)\s+blocked on lwmutex 0x([0-9A-Fa-f]+): owner tid (\d+), recursion (\d+)"),
    "wd_thr": re.compile(r"^\[WATCHDOG\]\s+guest-tid (\d+)\s+lr=0x([0-9A-Fa-f]+)\s+r3=0x([0-9A-Fa-f]+)"),
    "wd_chain": re.compile(r"^\[GSTACK:watchdog\] chain: (.*)"),
    "lwm_block": re.compile(r"^\[LWM-BLOCK\] tid=(\d+) lwm=0x([0-9A-Fa-f]+) owner=(\d+) recur=(\d+)"),
    "lwm_got": re.compile(r"^\[LWM-GOT\] tid=(\d+) lwm=0x([0-9A-Fa-f]+)"),
    "q_recv": re.compile(r"^\[WAIT\] event_queue_receive\(q=(\d+) timeout=(\d+)\) tid=(\d+) cia=0x([0-9A-Fa-f]+) lr=0x([0-9A-Fa-f]+)"),
    "q_ret": re.compile(r"^\[evt\] q=(\d+) receive RETURNED to tid=(\d+)"),
    "q_create": re.compile(r"^\[evt\] queue_create(?:_direct)? -> id=(\d+)"),
    "p_create": re.compile(r"^\[evt\] port_create -> id=(\d+)"),
    "p_connect": re.compile(r"^\[evt\] port_connect(?:_local)?\(port=(\d+) -> (?:queue|q)=(\d+)\)"),
    "p_send": re.compile(r"^\[evt\] port_send\(port=(\d+)\) -> queue id=(-?\d+)"),
    "p_send_any": re.compile(r"^\[evt\] port_send\(port=(\d+)"),
    "q_cancel": re.compile(r"^\[evt\] queue (\d+) cancelled"),
    "flag_wait": re.compile(r"^\[WAIT\] event_flag_wait\(flag=(\d+)"),
}


@dataclass
class Snapshot:
    t: int
    line: int
    hle: dict = field(default_factory=dict)        # tid -> HLE fn
    lwm: dict = field(default_factory=dict)        # tid -> (lwm, owner, recur)
    thr: dict = field(default_factory=dict)        # tid -> (lr, r3)
    chain: dict = field(default_factory=dict)      # tid -> first chain text


@dataclass
class State:
    snaps: list = field(default_factory=list)
    lwm_waiting: dict = field(default_factory=dict)    # tid -> (lwm, owner, line)
    q_wait: dict = field(default_factory=dict)         # tid -> (q, timeout, lr, line)
    q_sends: dict = field(default_factory=lambda: defaultdict(list))  # q -> [lines]
    q_ports: dict = field(default_factory=lambda: defaultdict(set))   # q -> {ports}
    q_cancelled: set = field(default_factory=set)
    flag_wait_last: dict = field(default_factory=dict)  # flag -> line
    recv_count: dict = field(default_factory=lambda: defaultdict(int))  # (tid, q) -> receives issued
    verbose_sends: bool = False
    n_lines: int = 0


def parse(path: str, stop_line: int | None = None) -> State:
    st = State()
    cur: Snapshot | None = None
    last_tid = None
    with open(path, encoding="utf-8", errors="replace") as fh:
        for ln, line in enumerate(fh, 1):
            if stop_line and ln > stop_line:
                break
            st.n_lines = ln
            c = line[:2]
            if c == "[W" or c == "[G":
                m = RE["wd_snap"].match(line)
                if m:
                    cur = Snapshot(int(m.group(1)), ln)
                    st.snaps.append(cur)
                    continue
                if cur is not None:
                    m = RE["wd_lwm"].match(line)
                    if m:
                        cur.lwm[int(m.group(1))] = (int(m.group(2), 16), int(m.group(3)), int(m.group(4)))
                        continue
                    m = RE["wd_hle"].match(line)
                    if m:
                        cur.hle[int(m.group(1))] = m.group(2)
                        continue
                    m = RE["wd_thr"].match(line)
                    if m:
                        last_tid = int(m.group(1))
                        cur.thr[last_tid] = (int(m.group(2), 16), int(m.group(3), 16))
                        continue
                    m = RE["wd_chain"].match(line)
                    if m and last_tid is not None and last_tid not in cur.chain:
                        cur.chain[last_tid] = m.group(1).strip()
                        continue
                m = RE["q_recv"].match(line)
                if m:
                    q, tmo, tid = int(m.group(1)), int(m.group(2)), int(m.group(3))
                    st.q_wait[tid] = (q, tmo, int(m.group(5), 16), ln)
                    st.recv_count[(tid, q)] += 1
                    continue
                m = RE["flag_wait"].match(line)
                if m:
                    st.flag_wait_last[int(m.group(1))] = ln
                continue
            if c == "[L":
                m = RE["lwm_block"].match(line)
                if m:
                    st.lwm_waiting[int(m.group(1))] = (int(m.group(2), 16), int(m.group(3)), ln)
                    continue
                m = RE["lwm_got"].match(line)
                if m:
                    t = int(m.group(1))
                    if t in st.lwm_waiting and st.lwm_waiting[t][0] == int(m.group(2), 16):
                        del st.lwm_waiting[t]
                continue
            if line.startswith("[evt]"):
                m = RE["q_ret"].match(line)
                if m:
                    t = int(m.group(2))
                    if t in st.q_wait and st.q_wait[t][0] == int(m.group(1)):
                        del st.q_wait[t]
                    continue
                m = RE["p_send"].match(line)
                if m:
                    st.verbose_sends = True
                    st.q_sends[int(m.group(2))].append(ln)
                    continue
                m = RE["p_connect"].match(line)
                if m:
                    st.q_ports[int(m.group(2))].add(int(m.group(1)))
                    continue
                m = RE["q_cancel"].match(line)
                if m:
                    st.q_cancelled.add(int(m.group(1)))
    return st


def load_symbols(path: str | None):
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    # accept {"0x00123456": "name"} or {"functions": [{"addr":..,"name":..}]}
    table = {}
    if isinstance(data, dict) and "functions" in data:
        for f in data["functions"]:
            try:
                table[int(str(f["addr"]), 0)] = f["name"]
            except (KeyError, ValueError):
                pass
    elif isinstance(data, dict):
        for k, v in data.items():
            try:
                table[int(k, 0)] = v if isinstance(v, str) else v.get("name", "")
            except (ValueError, AttributeError):
                pass
    return table or None


def sym(addr: int, table):
    return f"0x{addr:08X}" if not table else f"0x{addr:08X} {table.get(addr, '')}".rstrip()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("log")
    ap.add_argument("--at", type=int, help="watchdog snapshot second to use (nearest); default last")
    ap.add_argument("--symbols", help="symbols.json from symbolize.py build (optional)")
    a = ap.parse_args()

    st = parse(a.log)
    snap = None
    if st.snaps:
        snap = min(st.snaps, key=lambda s: abs(s.t - a.at)) if a.at is not None else st.snaps[-1]
        if a.at is not None and snap is not st.snaps[-1]:
            st = parse(a.log, stop_line=snap.line + 4000)   # state as of that snapshot
            snap = [s for s in st.snaps if s.t == snap.t][-1]
    symt = load_symbols(a.symbols)

    print(f"{os.path.basename(a.log)}: {st.n_lines} lines, {len(st.snaps)} watchdog snapshots"
          + (f", using t={snap.t}s (line {snap.line})" if snap else ", no watchdog (end-of-log state)"))
    if not st.verbose_sends:
        print("note: no '[evt] port_send(...) -> queue' lines (PS3_VERBOSE=0?): NO-PRODUCER checks are weaker")

    # lwmutex waits: watchdog record wins, else unmatched LWM-BLOCK
    lwm = {}
    for t, (m, o, ln) in st.lwm_waiting.items():
        lwm[t] = (m, o, f"LWM-BLOCK line {ln}")
    if snap:
        for t, (m, o, r) in snap.lwm.items():
            lwm[t] = (m, o, f"watchdog t={snap.t}s recursion {r}")

    findings = []
    print("\nBLOCKED THREADS")
    # A live HLE call other than a queue receive means the last receive already
    # returned (RETURNED lines are not always printed): drop the stale queue wait.
    if snap:
        for t, fn in snap.hle.items():
            if t in st.q_wait and "event_queue_receive" not in fn:
                del st.q_wait[t]
            if fn == "sys_lwmutex_lock" and t not in lwm and t in snap.thr:
                lwm[t] = (snap.thr[t][1], -1, f"watchdog t={snap.t}s r3, owner not logged")
    tids = sorted(set(lwm) | set(st.q_wait) | (set(snap.hle) if snap else set()))
    idle = []
    for t in tids:
        parts = []
        if snap and t in snap.hle:
            parts.append(f"in HLE {snap.hle[t]}")
        if t in lwm:
            m, o, src = lwm[t]
            parts.append(f"lwmutex 0x{m:08X} owned by tid {o if o >= 0 else '?'} ({src})")
            if o == t:
                findings.append(("LWM-SELF", f"tid {t} blocks on lwmutex 0x{m:08X} it owns"))
        if t in st.q_wait:
            q, tmo, lr, ln = st.q_wait[t]
            sends_after = [x for x in st.q_sends.get(q, []) if x > ln]
            ports = sorted(st.q_ports.get(q, ()))
            parts.append(f"event_queue_receive q={q} timeout={tmo} lr={sym(lr, symt)} since line {ln}; "
                         f"ports {ports or 'none'}; sends after wait: {len(sends_after)}"
                         + (" (queue cancelled)" if q in st.q_cancelled else ""))
            n_recv = st.recv_count[(t, q)]
            n_send = len(st.q_sends.get(q, []))
            parts[-1] += f"; receives by this tid {n_recv}, sends ever {n_send}"
            if tmo == 0 and not sends_after and (st.verbose_sends or not ports):
                if n_recv > 1 and n_send == 0:
                    findings.append(("UNLOGGED-PRODUCER", f"tid {t} queue {q}: {n_recv} receives but no logged port_send "
                                     "(timer / SPU / sysutil push); stuck only if that producer stopped"))
                elif n_recv <= 1:
                    findings.append(("NO-PRODUCER", f"tid {t} waits forever on queue {q} (ports {ports or 'none'}), "
                                     f"{'first wait' if n_recv <= 1 else f'{n_recv} waits'}, {n_send} sends ever: "
                                     f"find who should send on port {ports or '?'}"))
                else:
                    idle.append(t)
        if snap and t in snap.thr:
            lr, r3 = snap.thr[t]
            parts.append(f"lr={sym(lr, symt)} r3=0x{r3:08X}")
        print(f"  tid {t}: " + "; ".join(parts))
        if snap and t in snap.chain:
            print(f"      chain: {snap.chain[t][:220]}")

    # lock chains / cycles
    if idle:
        print(f"\nidle workers (serviced before, nothing queued now): {', '.join(f'tid {x}' for x in idle)}")
    owner_of = {t: o for t, (m, o, _) in lwm.items() if o >= 0}
    for t, (m, o, _) in lwm.items():
        if o < 0:
            holders = [x for x in st.q_wait if snap and x in snap.chain]
            findings.append(("LWM-UNKNOWN-OWNER", f"tid {t} blocked on lwmutex 0x{m:08X}, owner not in this log "
                             "(rebuild with the watchdog lwmutex line / bl_lwm_wait to get it)"))
    for t in sorted(owner_of):
        seen, chain, cur = set(), [t], t
        while cur in owner_of and cur not in seen:
            seen.add(cur)
            cur = owner_of[cur]
            chain.append(cur)
        if len(chain) > 2 and chain[-1] == t:
            findings.append(("LWM-CYCLE", " -> ".join(f"tid {x}" for x in chain)))
        elif len(chain) >= 2 and chain[1] != t:
            o = chain[1]
            what = []
            if o in lwm:
                what.append(f"blocked on lwmutex 0x{lwm[o][0]:08X}")
            if o in st.q_wait:
                what.append(f"waiting on event queue {st.q_wait[o][0]}")
            if snap and o in snap.hle and not what:
                what.append(f"in HLE {snap.hle[o]}")
            if what:
                findings.append(("LWM-OWNER-WAITS", f"tid {t} needs lwmutex 0x{lwm[t][0]:08X} from tid {o}, which is "
                                 + " and ".join(what)))

    print("\nFINDINGS")
    if not findings:
        print("  none")
    seen = set()
    for k, txt in findings:
        if (k, txt) in seen:
            continue
        seen.add((k, txt))
        print(f"  {k}: {txt}")


if __name__ == "__main__":
    main()
