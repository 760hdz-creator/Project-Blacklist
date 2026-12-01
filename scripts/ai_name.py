#!/usr/bin/env python3
"""AI naming pass for scripts/symbolize.py (docs/SYMBOLS.md, section "AI names").

  ai_name.py rank LOG [--prof LOG...]
      Hot functions of LOG (the same set as `symbolize.py --coverage LOG`), ordered by
      [PROF] sample weight (from LOG and the --prof logs), then by the number of
      [GSTACK] frames. Writes out/symbols/ai/rank.json.

  ai_name.py packets [--top N] [--skip N] [--addr HEX...] [--all-tiers]
      One context packet per function in out/symbols/ai/packets/XXXXXXXX.txt:
      annotated disassembly, strings, callers/callees with tiers, vtable slots,
      lv2 syscalls, imports and the current hint name. Default: the none/weak
      functions of rank.json.

  ai_name.py holdout [--n 50] [--seed 1]
      Accuracy test set: N hot functions with a strong/medium semantic name, the
      name hidden (also in neighbours' derived names). Packets go to
      out/symbols/ai/holdout/, the answers to out/symbols/ai/holdout/key.json.

  ai_name.py collect RUN [--packets DIR]
      Pair replies/RUN_gemini with replies/RUN_codex (NAME/CONFIDENCE/REASON files).
      Names with the same method words are "agreed"; for the rest it writes a
      cross-review prompt (both proposals as analyst A/B plus the packet).
  ai_name.py verdict RUN
      Read replies/RUN_review_{gemini,codex,claude} and write RUN_verdicts.json:
      "confirmed" when a reviewer checked the other model's reasoning and took its
      name, "agreed" when the names mean the same, else "unsure" (left out).

  ai_name.py solo DIR [--model claude]
      Single-model run: DIR/prop_NN.json (proposer agent) and DIR/rev_NN.json
      (independent reviewer agent, VERDICT: A|NEITHER). Writes DIR_verdicts.json;
      a name is "confirmed" only when the reviewer answers A.

  ai_name.py apply FILE.json
      Merge reviewed verdicts into out/symbols/ai_names.json. FILE is a list of
      {"addr", "name", "reason", "status": "agreed"|"confirmed"|"unsure",
       "codex": {"name", "reason"}, "gemini": {"name", "reason"}}.
      Functions with a strong/medium name are refused.

Everything under out/ is game-derived and git-ignored. A packet holds one function
and no host paths. Run with .venv/Scripts/python -I (needs capstone).
"""
import argparse
import bisect
import collections
import json
import os
import random
import re
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import symbolize as S  # noqa: E402

AI_DIR = os.path.join(S.ROOT, "out", "symbols", "ai")
RANK = os.path.join(AI_DIR, "rank.json")
AI_NAMES = os.path.join(S.ROOT, "out", "symbols", "ai_names.json")
MAX_INSN = 260          # longer bodies keep the first 200 and the last 60 instructions
SEMANTIC = ("native_table", "ue3_method", "ue3_event", "string_funcname", "syscall", "fname",
            "ue3_class", "prx_assert")


# ------------------------------------------------------------------ hot set

def hot_functions(log, sym, prof_logs=()):
    """func -> [weight, frames]; the same set as symbolize.coverage() for `log`."""
    hot = {}
    pct = re.compile(r"\[PROF\]\s+([0-9.]+)%\s+lr 0x([0-9A-Fa-f]{8})(.*)")

    def prof(path, members):
        for line in open(path, encoding="utf-8", errors="replace"):
            if "[PROF]" not in line:
                continue
            m = pct.search(line)
            if not m:
                continue
            fa = sym.func_of(int(m.group(2), 16) - 4)
            if fa is not None and (members or fa in hot):
                hot.setdefault(fa, [0.0, 0])[0] += float(m.group(1))
            if members:
                for c in re.findall(r"< 0x([0-9A-Fa-f]{8})", m.group(3)):
                    fa = sym.func_of(int(c, 16) - 4) if int(c, 16) else None
                    if fa is not None:
                        hot.setdefault(fa, [0.0, 0])
    for line in open(log, encoding="utf-8", errors="replace"):
        if "[GSTACK" not in line:
            continue
        for f in re.findall(r"func_([0-9A-Fa-f]{8})", line):
            fa = sym.func_of(int(f, 16))
            hot.setdefault(fa if fa is not None else int(f, 16), [0.0, 0])[1] += 1
        m = re.search(r"\blr=0x([0-9A-Fa-f]{8})", line)
        if m and int(m.group(1), 16):
            fa = sym.func_of(int(m.group(1), 16) - 4)
            if fa is not None:
                hot.setdefault(fa, [0.0, 0])[1] += 1
    prof(log, True)
    for p in prof_logs:
        prof(p, False)
    return hot


def cmd_rank(a):
    sym = S.Symbols(S.DEF_OUT)
    hot = hot_functions(a.log, sym, a.prof)
    rows = []
    for fa, (w, n) in hot.items():
        v = sym.names.get(fa)
        rows.append({"addr": f"{fa:08X}", "weight": round(w, 3), "frames": n,
                     "tier": v["confidence"] if v else "none",
                     "name": v["name"] if v else None, "source": v["source"] if v else None})
    rows.sort(key=lambda r: (-r["weight"], -r["frames"], r["addr"]))
    os.makedirs(AI_DIR, exist_ok=True)
    json.dump({"log": os.path.basename(a.log), "prof": [os.path.basename(p) for p in a.prof],
               "functions": rows}, open(RANK, "w"), indent=0)
    by = collections.Counter(r["tier"] for r in rows)
    print(f"[ai] {len(rows)} hot functions: " + ", ".join(f"{k} {by[k]}" for k in
          ("strong", "medium", "weak", "none")) + f"; {sum(1 for r in rows if r['weight'])} with PROF weight")
    print(f"[ai] wrote {os.path.relpath(RANK, S.ROOT)}")


# ------------------------------------------------------------------ packets

class Ctx:
    """Builder state plus the lookups a packet needs."""

    def __init__(self):
        from capstone import Cs, CS_ARCH_PPC, CS_MODE_64, CS_MODE_BIG_ENDIAN
        self.md = Cs(CS_ARCH_PPC, CS_MODE_64 | CS_MODE_BIG_ENDIAN)
        b = self.b = S.Builder(S.DEF_ELF, S.DEF_GEN, S.DEF_IMPORTS)
        b.build()
        self.e = b.elf
        self.hidden = set()      # base names hidden in a hold-out packet
        # vtable slots: func -> [(label, slot, nslots)]
        self.vt_label = {}
        self.slots = collections.defaultdict(list)
        refby = collections.defaultdict(set)
        starts = set(b.vtable_starts())
        for fa, cs in b.consts.items():
            for v in cs:
                if v in starts:
                    refby[v].add(fa)
        self.vt_refby = refby
        for v in starts:
            n = b.vtable_len(v)
            if n < 3:
                continue
            self.vt_label[v] = self.label_of_vtable(v)
            for i in range(n):
                t = b.opd_target(self.e.u32(v + 4 * i))
                if t is not None:
                    self.slots[t].append((v, i, n))

    def label_of_vtable(self, v):
        b, e = self.b, self.e
        c = getattr(b, "ue3_classes", {}).get(v)
        if c:
            return c
        ti = e.u32(v - 8)        # SNC: {typeinfo, 0, slots...}
        if ti and e.u32(v - 4) == 0:
            p = e.u32(ti + 4)
            s = e.cstr(p) if p else None
            cls = S.demangle_ti(s) if s else None
            if cls:
                return cls
        return None

    def base(self, name):
        return re.sub(r"~\d+$", "", name)

    def nm(self, fa):
        """(display name, tier) with hold-out redaction."""
        v = self.b.names.get(fa)
        if v:
            base = self.base(v["name"])
            if not any(h in base for h in self.hidden):
                return v["name"], v["confidence"] if v["source"] != "import" else "import"
        return f"sub_{fa:08X}", "none"

    def tag(self, fa):
        n, t = self.nm(fa)
        return f"{n} [{t}]"

    def vt_text(self, v):
        lab = self.vt_label.get(v)
        return f"vtable {lab}" if lab else f"vtable_{v:08X}"

    def describe(self, v):
        b, e = self.b, self.e
        if not (0x10000 <= v < 0x80000000):
            return None
        if b.code_lo <= v < b.code_hi:
            return ("&" + self.tag(v)) if v in b.start_set else None
        t = b.opd_target(v)
        if t is not None:
            return "&" + self.tag(t)
        if v in self.vt_label:
            return f"{self.vt_text(v)} ({b.vtable_len(v)} slots)"
        s = e.cstr(v)
        if s and (S.wordy(s) or len(s) >= 6):
            if any(h in s for h in self.hidden):
                return None
            return json.dumps(s[:90])
        return None

    def disasm(self, fa):
        b, e = self.b, self.e
        i = bisect.bisect_left(b.starts, fa)
        fe = b.func_end(i)
        o = e.off(fa, 4)
        n = (fe - fa) // 4
        toc = b.toc
        reg = {}
        out = []
        for k in range(n):
            a = fa + 4 * k
            w = struct.unpack_from(">I", e.d, o + 4 * k)[0]
            ins = list(self.md.disasm(e.d[o + 4 * k:o + 4 * k + 4], a))
            txt = f"{ins[0].mnemonic} {ins[0].op_str}".strip() if ins else f".word 0x{w:08X}"
            note = ""
            op, rt, ra, imm = w >> 26, (w >> 21) & 31, (w >> 16) & 31, w & 0xFFFF
            simm = imm - 0x10000 if imm & 0x8000 else imm
            if op in (12, 13, 14, 15):
                if op == 15:
                    simm <<= 16
                if ra == 0 and op >= 14:
                    v = simm & 0xFFFFFFFF
                elif ra == 2:
                    v = (toc + simm) & 0xFFFFFFFF
                elif ra in reg:
                    v = (reg[ra] + simm) & 0xFFFFFFFF
                else:
                    v = None
                if v is None:
                    reg.pop(rt, None)
                else:
                    reg[rt] = v
                    if op != 15 and (ra in (2,) or ra != 0):
                        d = self.describe(v)
                        note = d or (f"0x{v:X}" if v >= 0x10000 else "")
            elif op in (24, 25):
                if rt in reg and (w & 0xFFFF or op == 25):
                    v = reg[rt] | ((w & 0xFFFF) << (16 if op == 25 else 0))
                    reg[ra] = v
                    note = self.describe(v) or (f"0x{v:X}" if v >= 0x10000 else "")
                elif rt in reg:
                    reg[ra] = reg[rt]
                else:
                    reg.pop(ra, None)
            elif op in (32, 58) and not (op == 58 and w & 3):
                d16 = w & (0xFFFF if op == 32 else 0xFFFC)
                if d16 & 0x8000:
                    d16 -= 0x10000
                base = toc if ra == 2 else reg.get(ra)
                reg.pop(rt, None)
                if base is not None:
                    ea = (base + d16) & 0xFFFFFFFF
                    v = e.u32(ea + (4 if op == 58 else 0))
                    if ra == 2 and v is not None:
                        reg[rt] = v
                        note = self.describe(v) or f"0x{v:X}"
                    elif ea >= 0x10000:
                        note = f"global [0x{ea:X}]"
            elif op in (34, 40, 42, 36, 37, 38, 44, 48, 50, 52, 54, 62) and ra in reg and ra != 2:
                ea = (reg[ra] + simm) & 0xFFFFFFFF
                if ea >= 0x10000:
                    note = f"global [0x{ea:X}]"
                if op in (34, 40, 42, 48, 50):
                    reg.pop(rt, None)
            elif op == 18:
                li = w & 0x03FFFFFC
                if li & 0x02000000:
                    li -= 0x04000000
                t = (li if w & 2 else a + li) & 0xFFFFFFFF
                if fa <= t < fe and not w & 1:
                    txt = f"b .+0x{t - fa:03X}"
                else:
                    c = t if t in b.start_set else b.containing(t)
                    txt = ("bl " if w & 1 else "b ") + (self.nm(c)[0] if c is not None else f"0x{t:X}")
                    if c is not None:
                        note = f"[{self.nm(c)[1]}]" + ("" if w & 1 else " tail call")
                if w & 1:
                    for r in (0, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12):
                        reg.pop(r, None)
            elif op == 16:
                bd = w & 0xFFFC
                if bd & 0x8000:
                    bd -= 0x10000
                t = (bd if w & 2 else a + bd) & 0xFFFFFFFF
                if fa <= t < fe:
                    txt = re.sub(r"0x[0-9a-fA-F]+$", f".+0x{t - fa:03X}", txt)
            elif w == 0x44000002:
                s = reg.get(11)
                note = f"lv2 syscall {s} {b.sysnames.get(s, '?')}" if s is not None else "lv2 syscall"
            elif op == 31:
                xo = (w >> 1) & 0x3FF
                rb = (w >> 11) & 31
                if xo == 444 and rt == rb:
                    if rt in reg:
                        reg[ra] = reg[rt]
                    else:
                        reg.pop(ra, None)
                elif xo not in (151, 215, 149, 181, 150, 214, 663, 727, 759, 695, 983, 0, 32):
                    reg.pop(rt, None)
                    reg.pop(ra, None)
            elif op in (19, 10, 11, 47, 59, 63):
                pass
            else:
                reg.pop(rt, None)
                if op in (20, 21, 23, 26, 27, 28, 29, 30):
                    reg.pop(ra, None)
            out.append(f"  +{4 * k:03X}  {txt}" + (f"    ; {note}" if note else ""))
        return out, n

    def packet(self, fa, hide=False):
        b = self.b
        self.hidden = set()
        v = b.names.get(fa)
        if hide and v:
            base = self.base(v["name"])
            self.hidden = {base}
            if "::" in base:                     # also hide exec thunk <-> method twins
                cls, meth = base.rsplit("::", 1)
                core = re.sub(r"^(exec|event)", "", meth)
                if len(core) >= 5 and core not in (cls, "InternalConstructor", "GetPrivateStaticClass"):
                    self.hidden.add(core)
        lines = []
        dis, n = self.disasm(fa)
        lines.append(f"FUNCTION sub_{fa:08X}  ({n} instructions, PowerPC64 big-endian, PS3 PPU, 32-bit pointers)")
        if v and not hide:
            lines.append(f"current hint name: {v['name']}  [{v['confidence']}, {v['source']}: {v['evidence']}]")
        else:
            lines.append("current hint name: none")
        sl = self.slots.get(fa, [])
        if sl:
            sl = sorted(sl, key=lambda x: (x[2], x[0]))
            txt = "; ".join(f"slot {i} of {self.vt_text(vt)} ({m} slots)" for vt, i, m in sl[:6])
            lines.append(f"vtable slots ({len(sl)} tables): {txt}" + (" ..." if len(sl) > 6 else ""))
        else:
            lines.append("vtable slots: none")
        scs = b.syscalls.get(fa)
        if scs:
            lines.append("lv2 syscalls: " + ", ".join(
                f"{s} {b.sysnames.get(s, '?')}" if s is not None else "?" for s in scs))
        callees = sorted(b.calls.get(fa, ()))
        imps = [c for c in callees if b.names.get(c, {}).get("source") == "import"]
        if imps:
            lines.append("imports called: " + ", ".join(b.names[c]["name"] for c in imps))
        strs = [s for _a, s in sorted(getattr(b, "func_strings", {}).get(fa, ()))
                if not any(h in s for h in self.hidden)]
        if strs:
            lines.append("strings referenced:")
            lines += [f"  {json.dumps(s[:120])}" for s in strs[:14]]
        fp = sorted(b.fnptr_refs.get(fa, ()))
        if fp:
            lines.append(f"address taken in ({len(fp)}): " + "; ".join(self.tag(c) for c in fp[:6]))
        order = {"strong": 0, "import": 0, "medium": 1, "weak": 2, "none": 3}
        for title, lst in (("callers", sorted(b.callers.get(fa, ()))),
                           ("callees", [c for c in callees if c not in imps])):
            lst = sorted(lst, key=lambda c: (order[self.nm(c)[1]], c))
            lines.append(f"{title} ({len(lst)}): " + ("; ".join(self.tag(c) for c in lst[:14]) or "none")
                         + (" ..." if len(lst) > 14 else ""))
        lines.append("disassembly (offsets from the function start; '; ' notes are resolved constants):")
        if n > MAX_INSN:
            dis = dis[:200] + [f"  ... {n - 260} instructions omitted ..."] + dis[-60:]
        lines += dis
        txt = "\n".join(lines) + "\n"
        guard(txt)
        return txt


def guard(txt):
    """A packet must not carry host paths or the user's identity."""
    bad = [os.environ.get("USERNAME", ""), os.environ.get("USERPROFILE", ""), os.path.expanduser("~"),
           S.ROOT, S.ROOT.replace("\\", "/")]
    low = txt.lower()
    for s in bad:
        if s and len(s) > 2 and s.lower() in low:
            raise SystemExit("packet holds a host path or user name; refusing to write it")
    if re.search(r"[\w.+-]+@[\w-]+\.(com|net|org)\b", txt):
        raise SystemExit("packet holds an e-mail address; refusing to write it")


def load_rank():
    if not os.path.exists(RANK):
        raise SystemExit("run 'ai_name.py rank LOG' first")
    return json.load(open(RANK))["functions"]


def cmd_packets(a):
    rows = load_rank()
    if a.addr:
        todo = [int(x, 16) for x in a.addr]
    else:
        todo = [int(r["addr"], 16) for r in rows if a.all_tiers or r["tier"] in ("none", "weak")]
        todo = todo[a.skip:a.skip + a.top] if a.top else todo[a.skip:]
    cx = Ctx()
    out = os.path.join(AI_DIR, "packets")
    os.makedirs(out, exist_ok=True)
    size = done = 0
    for fa in todo:
        if fa not in cx.b.start_set or cx.e.off(fa, 4) is None:
            print(f"[ai] {fa:08X} is not a function in the ELF image, skipped", file=sys.stderr)
            continue
        txt = cx.packet(fa)
        size += len(txt)
        done += 1
        open(os.path.join(out, f"{fa:08X}.txt"), "w", encoding="utf-8", newline="\n").write(txt)
    print(f"[ai] wrote {done} packets to {os.path.relpath(out, S.ROOT)} "
          f"(mean {size // max(done, 1)} bytes)")


def cmd_holdout(a):
    rows = load_rank()
    cx = Ctx()
    b = cx.b
    cand = collections.defaultdict(list)
    for r in rows:
        fa = int(r["addr"], 16)
        v = b.names.get(fa)
        if not v or v["confidence"] not in ("strong", "medium") or v["source"] not in SEMANTIC:
            continue
        base = cx.base(v["name"])
        if v["source"] == "ue3_class" and not base.endswith(("::InternalConstructor", "::GetPrivateStaticClass")) \
                and base.split("::")[0] != base.split("::")[-1]:
            continue
        if b.ninsn.get(fa, 0) < 6:
            continue
        cand[v["source"]].append(fa)
    rnd = random.Random(a.seed)
    cap = {"syscall": 6, "ue3_class": 12}
    pick = []
    for src in SEMANTIC:
        lst = cand.get(src, [])
        rnd.shuffle(lst)
        pick += [(fa, src) for fa in lst[:cap.get(src, a.n)]]
    rnd.shuffle(pick)
    # keep the capped sources, fill the rest in shuffled order
    pick = pick[:a.n]
    out = os.path.join(AI_DIR, "holdout")
    os.makedirs(out, exist_ok=True)
    key = {}
    for fa, src in pick:
        txt = cx.packet(fa, hide=True)
        open(os.path.join(out, f"{fa:08X}.txt"), "w", encoding="utf-8", newline="\n").write(txt)
        v = b.names[fa]
        key[f"{fa:08X}"] = {"name": v["name"], "confidence": v["confidence"], "source": src,
                            "evidence": v["evidence"]}
    json.dump(key, open(os.path.join(out, "key.json"), "w"), indent=1)
    by = collections.Counter(v["source"] for v in key.values())
    print(f"[ai] hold-out: {len(key)} functions ({', '.join(f'{k} {n}' for k, n in by.most_common())}); "
          f"candidates: {', '.join(f'{k} {len(v)}' for k, v in cand.items())}")


# ------------------------------------------------------------------ results

def clean_name(s):
    s = re.sub(r"^ai:", "", s.strip())
    s = re.sub(r"[^A-Za-z0-9_:~]+", "_", s).strip("_")
    return s[:80]


def cmd_apply(a):
    sym = S.Symbols(S.DEF_OUT, ai=False)
    store = json.load(open(AI_NAMES)) if os.path.exists(AI_NAMES) else {"format": 1, "names": {}}
    kept = unsure = refused = 0
    for it in json.load(open(a.file, encoding="utf-8")):
        fa = int(it["addr"], 16)
        cur = sym.names.get(fa)
        if cur and cur["confidence"] in ("strong", "medium"):
            refused += 1
            print(f"[ai] {fa:08X} has a {cur['confidence']} name ({cur['name']}): refused", file=sys.stderr)
            continue
        st = it["status"]
        if st not in ("agreed", "confirmed", "unsure"):
            raise SystemExit(f"{it['addr']}: bad status {st}")
        ent = {"status": st, "reason": it.get("reason", ""), "review": it.get("review")}
        for m in ("codex", "gemini", "claude"):
            if it.get(m):
                ent[m] = it[m]
        old = store["names"].get(f"{fa:08X}")
        if old and old.get("status") != "unsure" and st == "unsure":
            continue                      # never downgrade a kept name
        if st != "unsure":
            ent["name"] = clean_name(it["name"])
            if not ent["name"]:
                raise SystemExit(f"{it['addr']}: empty name")
            kept += 1
        else:
            unsure += 1
        store["names"][f"{fa:08X}"] = ent
    store["names"] = dict(sorted(store["names"].items()))
    json.dump(store, open(AI_NAMES, "w", encoding="utf-8"), indent=1)
    tot = collections.Counter(v["status"] for v in store["names"].values())
    print(f"[ai] applied: kept {kept}, unsure {unsure}, refused {refused}; store now "
          + ", ".join(f"{k} {v}" for k, v in sorted(tot.items())))


def parse_reply(path):
    if not os.path.exists(path):
        return None
    t = open(path, encoding="utf-8").read()
    i = t.rfind("VERDICT:")
    if i < 0:
        i = max(t.rfind("NAME:"), 0)
    t = t[i:]                                    # the last answer block
    out = {}
    for k in ("NAME", "CONFIDENCE", "REASON", "VERDICT"):
        m = re.search(rf"^{k}:[ \t]*(.+)$", t, re.M)
        out[k.lower()] = m.group(1).strip().strip("`") if m else ""
    return out


def tokens(name):
    name = re.sub(r"^[UAF](?=[A-Z][a-z])", "", name.split("::")[-1])
    name = re.sub(r"^exec", "", name)
    return {t.lower() for t in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", name)}


STOP = {"and", "the", "of", "to", "for", "a", "on", "by", "from", "with", "in", "at", "or"}


def same_name(a, b):
    """Cheap pre-filter only: identical method tokens. Everything else goes to cross-review."""
    ta, tb = tokens(a), tokens(b)
    return bool(ta) and ta == tb


REVIEW_HEAD = """Two analysts named the function in the packet below. Check both names and reasons against the packet.
Analyst A: {an} -- {ar}
Analyst B: {bn} -- {br}
Do not use tools, do not edit files. Reply in exactly this format and nothing else:
VERDICT: SAME (both names mean the same behaviour) | A (only A is supported by the packet) | B (only B is supported) | NEITHER
NAME: <the name to keep; your own better name only if the verdict is NEITHER>
REASON: <one line that cites the evidence>

"""


def cmd_collect(a):
    """Pair the two models' proposals; write cross-review prompts for the disagreements."""
    rd = os.path.join(AI_DIR, "replies")
    src = os.path.join(AI_DIR, a.packets)
    addrs = sorted(f[:-4] for f in os.listdir(os.path.join(rd, a.run + "_gemini")) if f.endswith(".txt"))
    rev = os.path.join(AI_DIR, "prompts_review_" + a.run)
    os.makedirs(rev, exist_ok=True)
    out = {}
    need = []
    for ad in addrs:
        g = parse_reply(os.path.join(rd, a.run + "_gemini", ad + ".txt"))
        c = parse_reply(os.path.join(rd, a.run + "_codex", ad + ".txt"))
        if not g or not c or not g["name"] or not c["name"]:
            continue
        ent = {"gemini": g, "codex": c, "same": same_name(g["name"], c["name"])}
        if not ent["same"]:
            flip = int(ad, 16) >> 2 & 1          # which model is "A" (hides the authorship)
            ent["a_is"] = "gemini" if flip else "codex"
            x, y = (g, c) if flip else (c, g)
            head = REVIEW_HEAD.format(an=x["name"], ar=x["reason"], bn=y["name"], br=y["reason"])
            pk = open(os.path.join(src, ad + ".txt"), encoding="utf-8").read()
            open(os.path.join(rev, ad + ".txt"), "w", encoding="utf-8", newline="\n").write(head + pk)
            need.append(ad)
        out[ad] = ent
    json.dump(out, open(os.path.join(AI_DIR, a.run + "_proposals.json"), "w", encoding="utf-8"), indent=1)
    open(os.path.join(AI_DIR, a.run + "_review_list.txt"), "w").write("\n".join(need) + "\n")
    print(f"[ai] {a.run}: {len(out)} paired, {len(out) - len(need)} identical, {len(need)} to cross-review "
          f"({os.path.relpath(rev, S.ROOT)})")


def cmd_verdict(a):
    """Apply the cross-review answers: keep a name only when the reviews converge on it."""
    rd = os.path.join(AI_DIR, "replies")
    props = json.load(open(os.path.join(AI_DIR, a.run + "_proposals.json"), encoding="utf-8"))
    rank = {"high": 2, "medium": 1}
    res = []
    for ad, e in props.items():
        g, c = e["gemini"], e["codex"]
        item = {"addr": ad, "gemini": {"name": g["name"], "reason": g["reason"]},
                "codex": {"name": c["name"], "reason": c["reason"]}}
        if e["same"]:
            best = c if rank.get(c["confidence"].lower(), 0) >= rank.get(g["confidence"].lower(), 0) else g
            item.update(status="agreed", name=best["name"], reason=best["reason"])
        else:
            v = {}
            for m in ("gemini", "codex", "claude"):
                r = parse_reply(os.path.join(rd, f"{a.run}_review_{m}", ad + ".txt"))
                w = (r or {}).get("verdict", "").split()[0].upper().strip(".,") if r and r.get("verdict") else ""
                if w in ("A", "B"):
                    w = e["a_is"] if w == "A" else ("codex" if e["a_is"] == "gemini" else "gemini")
                v[m] = w.lower()
            item["review"] = v
            pick = None
            if v["gemini"] == "same" and v["codex"] == "same":
                pick, st = (c if rank.get(c["confidence"].lower(), 0) >= rank.get(g["confidence"].lower(), 0) else g), "agreed"
            elif not v["codex"] and not v["gemini"] and v["claude"] in ("codex", "gemini", "same"):
                # Neither proposer could review (usage limits): a third model (Claude) checked
                # both reasons against the packet and confirmed one, or found them equivalent.
                pick = g if v["claude"] == "gemini" else c
                st = "agreed" if v["claude"] == "same" else "confirmed"
            elif not v["codex"] and v["gemini"] in ("codex", "same"):
                # Only Gemini reviewed (Codex quota): it checked Codex's reasoning and
                # confirmed it, or found both names equivalent. Codex's name is kept.
                pick, st = c, "confirmed" if v["gemini"] == "codex" else "agreed"
            elif v["gemini"] == "codex" and v["codex"] in ("codex", "same"):
                pick, st = c, "confirmed"       # Gemini checked Codex's reasoning and took its name
            elif v["codex"] == "gemini" and v["gemini"] in ("gemini", "same"):
                pick, st = g, "confirmed"       # Codex checked Gemini's reasoning and took its name
            if pick:
                item.update(status=st, name=pick["name"], reason=pick["reason"])
            else:
                item.update(status="unsure", name="", reason="models disagree")
        res.append(item)
    # functions only one model named: kept only if the reviewer confirms that name
    gdir = os.path.join(rd, a.run + "_gemini")
    for f in sorted(os.listdir(gdir)):
        ad = f[:-4]
        if ad in props or os.path.exists(os.path.join(rd, a.run + "_codex", f)):
            continue
        g = parse_reply(os.path.join(gdir, f))
        r = parse_reply(os.path.join(rd, a.run + "_review_claude", f))
        ok = bool(r and g and g["name"] and r.get("verdict", "").split()[:1] == ["A"])
        res.append({"addr": ad, "gemini": {"name": g["name"], "reason": g["reason"]}, "codex": None,
                    "review": {"claude": "gemini" if ok else "neither"},
                    "status": "confirmed" if ok else "unsure",
                    "name": g["name"] if ok else "", "reason": g["reason"] if ok else "single proposal, not confirmed"})
    path = os.path.join(AI_DIR, a.run + "_verdicts.json")
    json.dump(res, open(path, "w", encoding="utf-8"), indent=1)
    by = collections.Counter(r["status"] for r in res)
    print(f"[ai] {a.run}: " + ", ".join(f"{k} {v}" for k, v in sorted(by.items())) +
          f" -> {os.path.relpath(path, S.ROOT)}")


def parse_text(t):
    out = {}
    for k in ("NAME", "CONFIDENCE", "REASON", "VERDICT"):
        m = re.search(rf"^{k}:[ \t]*(.+)$", t, re.M)
        out[k.lower()] = m.group(1).strip().strip("`") if m else ""
    return out


def cmd_solo(a):
    """One proposer + one independent reviewer (both `--model`): DIR holds prop_NN.json
    (addr -> NAME/CONFIDENCE/REASON) and rev_NN.json (addr -> VERDICT: A|NEITHER/NAME/REASON).
    A name is kept ("confirmed") only when the reviewer answers A; else "unsure"."""
    d = os.path.join(AI_DIR, a.dir)
    props, revs = {}, {}
    for f in sorted(os.listdir(d)):
        if re.fullmatch(a.pattern, f):
            j = json.load(open(os.path.join(d, f), encoding="utf-8"))
            (props if f.startswith("prop") else revs).update(
                {k.upper(): v for k, v in j.items() if isinstance(v, str)})
    res = []
    for ad, t in sorted(props.items()):
        if not re.fullmatch(r"[0-9A-F]{8}", ad):
            continue
        pr = parse_text(t)
        rv = parse_text(revs.get(ad, ""))
        ok = bool(pr["name"]) and rv["verdict"].split()[:1] == ["A"]
        # The reviewer rejected the proposal but its own corrected name describes the same
        # behaviour (most rejections only drop a class prefix taken from a weak hint): both
        # models agree on the meaning, so keep the reviewer's stricter name.
        alt = rv["name"] if not ok else ""
        ta, tp = tokens(alt) - STOP, tokens(pr["name"]) - STOP
        same = bool(alt) and len(ta) >= 2 and len(ta & tp) >= max(2, (2 * len(ta) + 2) // 3)
        if same:
            res.append({"addr": ad, a.model: {"name": pr["name"], "reason": pr["reason"],
                                               "confidence": pr["confidence"]},
                        "review": {a.model: "corrected", "note": rv["reason"], "alt": alt},
                        "status": "agreed", "name": alt, "reason": rv["reason"]})
            continue
        res.append({"addr": ad, a.model: {"name": pr["name"], "reason": pr["reason"],
                                           "confidence": pr["confidence"]},
                    "review": {a.model: "confirmed" if ok else (rv["verdict"] or "missing").lower(),
                               "note": "" if ok else rv["reason"], "alt": "" if ok else rv["name"]},
                    "status": "confirmed" if ok else "unsure",
                    "name": pr["name"] if ok else "", "reason": pr["reason"] if ok else "not confirmed"})
    tag = "" if a.pattern == r"(prop|rev)_\d+\.json" else "_" + re.sub(r"\W+", "", a.pattern)[-12:]
    path = os.path.join(AI_DIR, a.dir + tag + "_verdicts.json")
    json.dump(res, open(path, "w", encoding="utf-8"), indent=1)
    by = collections.Counter(r["status"] for r in res)
    print(f"[ai] {a.dir}: {len(props)} proposals, {len(revs)} reviews: " +
          ", ".join(f"{k} {v}" for k, v in sorted(by.items())) + f" -> {os.path.relpath(path, S.ROOT)}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("rank")
    p.add_argument("log")
    p.add_argument("--prof", nargs="*", default=[])
    p = sub.add_parser("packets")
    p.add_argument("--top", type=int, default=0)
    p.add_argument("--skip", type=int, default=0)
    p.add_argument("--addr", nargs="*")
    p.add_argument("--all-tiers", action="store_true")
    p = sub.add_parser("holdout")
    p.add_argument("--n", type=int, default=50)
    p.add_argument("--seed", type=int, default=1)
    p = sub.add_parser("apply")
    p.add_argument("file")
    p = sub.add_parser("collect")
    p.add_argument("run")
    p.add_argument("--packets", default="packets")
    p = sub.add_parser("verdict")
    p.add_argument("run")
    p = sub.add_parser("solo")
    p.add_argument("dir")
    p.add_argument("--model", default="claude")
    p.add_argument("--pattern", default=r"(prop|rev)_\d+\.json", help="files in DIR to read")
    a = ap.parse_args()
    {"solo": cmd_solo, "collect": cmd_collect, "verdict": cmd_verdict, "rank": cmd_rank, "packets": cmd_packets, "holdout": cmd_holdout, "apply": cmd_apply}[a.cmd](a)


if __name__ == "__main__":
    main()
