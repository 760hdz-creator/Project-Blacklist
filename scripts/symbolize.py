#!/usr/bin/env python3
"""Recover function names for the lifted EBOOT and symbolize run logs.

Two modes:

  symbolize.py build [--elf PATH] [--gen DIR] [--out PATH]
      Analyse game/PS3_GAME/USRDIR/EBOOT.elf plus the lifted tables in
      src/gen/ppu and write out/symbols/symbols.json (game-derived, never
      commit it).

  symbolize.py [--symbols PATH] [--keep-addr] [--coverage] LOG [LOG...]
      Rewrite func_XXXXXXXX+0xNN, lr/addr/cia/pc 0xXXXXXXXX and the
      "< 0xXXXXXXXX" links of [PROF] chains into name+offset, to stdout.
      --coverage prints how many hot [PROF]/[GSTACK] addresses got a name
      to stderr instead of the rewritten log.

Name sources (strongest first, a weaker one never overrides a stronger one):
  strong  import stubs (NID name), lv2 syscall wrappers, UnrealScript native
          tables (name string + member pointer), C++ RTTI vtable slots
  medium  __PRETTY_FUNCTION__-style strings, source-file strings plus a hint,
          strings referenced by exactly one function
  weak    call-graph propagation: thin wrappers, sole-caller helpers,
          functions that only reach a few imports
  ai      out/symbols/ai_names.json (scripts/ai_name.py): model-proposed names for
          unnamed and weak functions, merged at load time, printed as ai:<name>

Python stdlib only. Run with .venv/Scripts/python -I.
"""
import argparse
import bisect
import collections
import hashlib
import json
import os
import re
import struct
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEF_ELF = os.path.join(ROOT, "game", "PS3_GAME", "USRDIR", "EBOOT.elf")
DEF_GEN = os.path.join(ROOT, "src", "gen", "ppu")
DEF_OUT = os.path.join(ROOT, "out", "symbols", "symbols.json")
DEF_GEN_PRX = os.path.join(ROOT, "src", "gen", "prx")
DEF_OUT_PRX = os.path.join(ROOT, "out", "prx")
DEF_IMPORTS = os.path.join(ROOT, "out", "lift", "EBOOT.imports.json")
SYSCALL_H = os.path.join(ROOT, "external", "ps3recomp", "runtime", "syscalls", "lv2_syscall_table.h")

RANK = {"strong": 3, "medium": 2, "weak": 1}


# --------------------------------------------------------------------------- ELF

class Elf:
    def __init__(self, path):
        d = self.d = open(path, "rb").read()
        if d[:4] != b"\x7fELF" or d[4] != 2 or d[5] != 2:
            raise SystemExit(f"{path}: not a big-endian ELF64")
        phoff, shoff = struct.unpack(">QQ", d[0x20:0x30])
        phnum, = struct.unpack(">H", d[0x38:0x3A])
        shnum, shstrndx = struct.unpack(">HH", d[0x3C:0x40])
        self.segs = []
        for i in range(phnum):
            p_type, p_flags, off, va, _pa, fsz, msz, _al = struct.unpack(
                ">IIQQQQQQ", d[phoff + i * 56:phoff + i * 56 + 56])
            if p_type == 1 and fsz:
                self.segs.append((va, off, fsz, p_flags))
        self.sections = []
        if shnum:
            raw = [struct.unpack(">IIQQQQIIQQ", d[shoff + i * 64:shoff + i * 64 + 64])
                   for i in range(shnum)]
            so = raw[shstrndx][4]
            for s in raw:
                name = d[so + s[0]:d.index(b"\0", so + s[0])].decode("latin-1")
                # name, type, flags, addr, offset, size
                self.sections.append((name, s[1], s[2], s[3], s[4], s[5]))

    def off(self, va, n=1):
        for sva, off, fsz, _f in self.segs:
            if sva <= va and va + n <= sva + fsz:
                return off + va - sva
        return None

    def u32(self, va):
        o = self.off(va, 4)
        return struct.unpack_from(">I", self.d, o)[0] if o is not None else None

    def cstr(self, va, maxlen=400):
        """Printable NUL-terminated string at va (va may point into a merged tail)."""
        o = self.off(va)
        if o is None:
            return None
        d = self.d
        end = d.find(b"\0", o, o + maxlen + 1)
        if end < 0 or end - o < 4:
            return None
        s = d[o:end]
        for b in s:
            if not (0x20 <= b < 0x7F or b in (9, 10, 13)):
                return None
        return s.decode("ascii")


# ---------------------------------------------------------------- generated code

def load_function_table(gen):
    path = os.path.join(gen, "ppu_recomp_table.cpp")
    starts = set()
    with open(path, encoding="latin-1") as f:
        for line in f:
            m = re.match(r"\s*\{ 0x([0-9A-Fa-f]+)ULL, func_", line)
            if m:
                starts.add(int(m.group(1), 16))
    return starts


def load_hle_nids(gen):
    names = {}
    pat = re.compile(r'ps3_hle_register\(0x([0-9A-Fa-f]+)u, "([^"]+)"')
    with open(os.path.join(gen, "ppu_hle_nids.cpp"), encoding="latin-1") as f:
        for line in f:
            m = pat.search(line)
            if m:
                names.setdefault(int(m.group(1), 16), m.group(2))
    return names


def load_stubs(gen):
    """func address -> NID for every lifted import stub (ps3_hle_call)."""
    stubs = {}
    cur = None
    fpat = re.compile(r"^void func_([0-9A-F]{8})\(ppu_context\* ctx\)")
    for fn in sorted(os.listdir(gen)):
        if not fn.startswith("ppu_recomp_") or not fn.endswith(".cpp"):
            continue
        path = os.path.join(gen, fn)
        # Only the last chunks hold stubs; check cheaply before line parsing.
        with open(path, "rb") as f:
            data = f.read()
        if b"ps3_hle_call(0x" not in data:
            continue
        for line in data.decode("latin-1").splitlines():
            m = fpat.match(line)
            if m:
                cur = int(m.group(1), 16)
                continue
            m = re.search(r"ps3_hle_call\(0x([0-9A-Fa-f]+)u, ctx\)", line)
            if m and cur is not None:
                stubs[cur] = int(m.group(1), 16)
    return stubs


def load_imports_json(path):
    out = {}
    if os.path.exists(path):
        for e in json.load(open(path)):
            out[int(e["stub"], 16)] = (e.get("library", "?"), int(e["nid"], 16))
    return out


def load_syscalls(path):
    names = {}
    if os.path.exists(path):
        for line in open(path, encoding="latin-1"):
            m = re.match(r"#define\s+SYS_(\w+)\s+(\d+)\b", line)
            if m:
                names.setdefault(int(m.group(2)), "sys_" + m.group(1).lower())
    return names


# ---------------------------------------------------------------- LLE PRX modules

NID_SUFFIX = bytes.fromhex("6759659904250490566427499489741A")


def nid_of(name):
    return struct.unpack("<I", hashlib.sha1(name.encode() + NID_SUFFIX).digest()[:4])[0]


_HASHED = None


def hashed_nid_names():
    """NID -> name for every identifier found in RPCS3's binary (tools/rpcs3/rpcs3.exe, if
    present), the ps3recomp sources and src/compat, plus the cellSpursJq API names. NIDs are
    sha1(name + suffix)[:4], so a hash match names an import the generated table lacks."""
    global _HASHED
    if _HASHED is not None:
        return _HASHED
    ident = re.compile(rb"[A-Za-z_][A-Za-z0-9_]{2,80}")
    cands = set(jq_candidate_names())
    exe = os.path.join(ROOT, "tools", "rpcs3", "rpcs3.exe")
    if os.path.exists(exe):
        cands.update(m.group().decode() for m in ident.finditer(open(exe, "rb").read()))
    for top in (os.path.join(ROOT, "external", "ps3recomp"), os.path.join(ROOT, "src", "compat")):
        for root, _, files in os.walk(top):
            for f in files:
                if f.endswith((".c", ".h", ".cpp", ".inc", ".json", ".md", ".py", ".txt")):
                    try:
                        cands.update(m.group().decode() for m in ident.finditer(open(os.path.join(root, f), "rb").read()))
                    except OSError:
                        pass
    _HASHED = {}
    for c in cands:
        _HASHED.setdefault(nid_of(c), c)
    return _HASHED


def jq_candidate_names():
    """Public cellSpursJq API names (SDK naming scheme). Export NIDs are matched by hashing."""
    objs = ("JobQueue", "JobQueuePort", "JobQueuePort2", "JobQueueAttribute", "JobQueueSemaphore")
    verbs = """Initialize Finalize Create Destroy Open Close Sync TrySync PushSync PushFlush GetJobQueue
        GetSpurs GetHandleCount GetError GetMaxSizeJobDescriptor GetSuspendedJobSize SetWaitingMode SendSignal
        Acquire TryAcquire SetMaxGrab SetSubmitWithEntryLock SetDoBusyWaiting SetIsHaltOnError
        SetIsJobTypeMemoryCheck SetMaxSizeJobDescriptor SetGrabParameters SetExceptionEventHandler
        SetExceptionEventHandler2 UnsetExceptionEventHandler AllocateJobDescriptor InitializeWithDescriptorBuffer
        PushJobListBody PushJobBody PushJobBody2 PushJob2Body PushAndReleaseJobBody PushBody CopyPushJobBody
        CopyPushJobBody2 CopyPushBody""".split()
    out = set()
    for o in objs:
        for v in verbs:
            out.add("cellSpurs" + o + v)
            out.add("_cellSpurs" + o + v)
    for x in ("CreateJobQueue", "CreateJobQueueWithJobDescriptorPool", "JoinJobQueue", "ShutdownJobQueue",
              "GetJobQueueId"):
        out.add("cellSpurs" + x)
        out.add("_cellSpurs" + x)
    return out


def build_prx(gen_prx, out_prx, hle_names):
    """Name the functions of LLE-lifted PRX modules (src/gen/prx/<mod>): exports by NID
    (strong), import stubs by NID (strong), the rest through the module's call graph (weak).
    Needs the module image in out/prx/<mod>/<mod>_image.bin."""
    mods = []
    if not os.path.isdir(gen_prx):
        return mods
    cand = {nid_of(n): n for n in jq_candidate_names()}
    for nid, n in hle_names.items():
        cand.setdefault(nid, n)
    for mod in sorted(os.listdir(gen_prx)):
        mdir = os.path.join(gen_prx, mod)
        mcpp = os.path.join(mdir, f"{mod}_module.cpp")
        img_path = os.path.join(out_prx, mod, f"{mod}_image.bin")
        if not (os.path.exists(mcpp) and os.path.exists(img_path)):
            continue
        src = open(mcpp, encoding="latin-1").read()
        m = re.search(r'prx_module m = \{ "[^"]+", 0x([0-9A-Fa-f]+)u', src)
        if not m:
            continue
        base = int(m.group(1), 16)
        img = open(img_path, "rb").read()

        def u32(a):
            o = a - base
            return struct.unpack_from(">I", img, o)[0] if 0 <= o <= len(img) - 4 else None

        exports = [(int(a, 16), int(b, 16), lib) for a, b, lib in
                   re.findall(r"\{ 0x([0-9A-Fa-f]+)u, 0x([0-9A-Fa-f]+)u \},\s*/\* (\S+) \*/", src)]
        starts, stubs, cur = set(), {}, None
        fpat = re.compile(r"^void " + re.escape(mod) + r"_func_([0-9A-F]{8})\(ppu_context\* ctx\)")
        for fn in sorted(os.listdir(mdir)):
            if not fn.endswith(".cpp") or fn == f"{mod}_module.cpp":
                continue
            for line in open(os.path.join(mdir, fn), encoding="latin-1"):
                mm = fpat.match(line)
                if mm:
                    cur = int(mm.group(1), 16)
                    starts.add(cur)
                    continue
                mm = re.search(r"ps3_hle_call\(0x([0-9A-Fa-f]+)u, ctx\)", line)
                if mm and cur is not None:
                    stubs[cur] = int(mm.group(1), 16)
        st = sorted(starts)
        if not st:
            continue
        end = base + len(img)
        mt = re.search(r"TOC 0x([0-9A-Fa-f]+)", src)
        toc = int(mt.group(1), 16) if mt else None
        # The lifter also starts a "function" at internal branch targets. Keep real entries
        # only: bl targets, {code, TOC} descriptor targets, import stubs, the first start.
        entries = {st[0]} | set(stubs)
        for o in range(0, len(img) - 7, 4):
            c, t = struct.unpack_from(">II", img, o)
            if c in starts and (toc is None or t == toc):
                entries.add(c)
            w = c
            if w >> 26 == 18 and w & 3 == 1:
                li = w & 0x03FFFFFC
                if li & 0x02000000:
                    li -= 0x04000000
                tgt = (base + o + li) & 0xFFFFFFFF
                if tgt in starts:
                    entries.add(tgt)
        starts = entries
        st = sorted(starts)
        names = {}

        def put(a, nm, conf, source, ev):
            if a in starts and (a not in names or RANK[conf] > RANK[names[a]["confidence"]]):
                names[a] = {"name": nm, "confidence": conf, "source": source, "evidence": ev}

        for nid, off, lib in exports:
            if lib.startswith("!"):
                continue
            desc = base + off
            code = u32(desc)
            if code is None:
                continue
            nm = cand.get(nid)
            if nm:
                put(code, nm, "strong", "prx_export",
                    f"{mod} export {lib} NID {nid:#010x} (descriptor {desc:08X}) = {nm}")
            else:
                put(code, f"{lib}:{nid:#010x}", "strong", "prx_export",
                    f"{mod} export {lib} NID {nid:#010x} (descriptor {desc:08X}), name unknown")
        for a, nid in stubs.items():
            nm = hle_names.get(nid) or hashed_nid_names().get(nid)
            put(a, nm or f"nid:{nid:#010x}", "strong", "prx_import",
                f"{mod} import stub, ps3_hle_call({nid:#010x})" + (f" = {nm}" if nm else ""))
        # call graph from bl inside the image
        calls, callers = {}, collections.defaultdict(set)
        for i, fa in enumerate(st):
            fe = st[i + 1] if i + 1 < len(st) else end
            cs = set()
            for a in range(fa, fe, 4):
                w = u32(a)
                if w is None:
                    break
                t = None
                if w >> 26 == 18 and not w & 2:  # bl, or b = tail call
                    li = w & 0x03FFFFFC
                    if li & 0x02000000:
                        li -= 0x04000000
                    t = (a + li) & 0xFFFFFFFF
                elif w >> 26 == 16 and not w & 2:  # bc(l) into another function = tail call
                    bd = w & 0xFFFC
                    if bd & 0x8000:
                        bd -= 0x10000
                    t = (a + bd) & 0xFFFFFFFF
                if t is not None and t in starts and t != fa:
                    cs.add(t)
            calls[fa] = cs
            for c in cs:
                callers[c].add(fa)

        # SDK assertions: printf("... file %s, line %u, function \"%s\"", ..., r6=file, r8=function)
        # with every argument loaded from the TOC. One distinct function string names the function.
        def cstr(a):
            o = (a or 0) - base
            if not 0 <= o < len(img):
                return None
            e = img.find(b"\0", o, o + 200)
            return img[o:e].decode("latin-1") if e > o else None

        printf = {a for a, nid in stubs.items() if hle_names.get(nid) in ("_sys_printf", "printf")}
        asserts = collections.defaultdict(set)
        for i, fa in enumerate(st):
            if toc is None or not printf:
                break
            fe = st[i + 1] if i + 1 < len(st) else end
            reg = {}
            for a in range(fa, fe, 4):
                w = u32(a)
                if w is None:
                    break
                op, rt, ra = w >> 26, (w >> 21) & 31, (w >> 16) & 31
                if op == 32 and ra == 2:  # lwz rt, d(r2)
                    d = w & 0xFFFF
                    reg[rt] = u32(toc + (d - 0x10000 if d & 0x8000 else d))
                elif op == 18 and w & 1:
                    li = w & 0x03FFFFFC
                    if li & 0x02000000:
                        li -= 0x04000000
                    if (a + li) & 0xFFFFFFFF in printf:
                        fmt = cstr(reg.get(3)) or ""
                        fn, fl = cstr(reg.get(8)), cstr(reg.get(6))
                        if "ASSERTION" in fmt and fn and IDENT.fullmatch(fn):
                            asserts[fa].add((fn, fl or "?"))
                    reg = {}
                elif op not in (36, 37, 38, 39, 44, 45, 52, 53, 54, 55, 62, 47, 10, 11, 16, 19):
                    reg.pop(rt, None)
        for fa, s in asserts.items():
            fns = {f for f, _ in s}
            if len(fns) == 1:
                (fn,) = fns
                fl = sorted({f for _, f in s})[0]
                put(fa, fn, "medium", "prx_assert",
                    f"SDK assertion names function \"{fn}\" in {fl}")
            else:
                fls = sorted({f for _, f in s})
                put(fa, f"{fls[0]}:{'+'.join(sorted(fns))[:60]}", "weak", "prx_assert",
                    f"SDK assertions name {len(fns)} functions (inlined): {', '.join(sorted(fns))}")

        def strip(n):
            return re.sub(r"(_callee\d*|_wrapper\d*)+$", "", n)

        for r in range(4):
            new = {}
            for fa in st:
                if fa in names:
                    continue
                cs = [c for c in callers.get(fa, ()) if c in names]
                if cs and len(cs) == len(callers[fa]):
                    nms = sorted({strip(names[c]["name"]) for c in cs})
                    if len(nms) == 1:
                        new[fa] = (nms[0] + "_callee",
                                   f"only called from {', '.join(f'{c:08X}' for c in sorted(cs))} ({nms[0]})")
                        continue
                named = [c for c in calls[fa] if c in names and names[c]["source"] != "prx_import"]
                if len(calls[fa]) == 1 and named:
                    nm = strip(names[named[0]]["name"])
                    new[fa] = (nm + "_wrapper", f"only callee is {named[0]:08X} ({nm})")
                    continue
                imps = [c for c in calls[fa] if c in names and names[c]["source"] == "prx_import"]
                if imps and len(imps) == len(calls[fa]) and len(imps) <= 3:
                    nms = sorted({names[c]["name"] for c in imps})
                    new[fa] = ("uses:" + "+".join(nms), f"only calls import stubs {', '.join(nms)}")
            for fa, (nm, ev) in new.items():
                put(fa, nm, "weak", "propagated", ev)
            if not new:
                break
        for fa in st:
            if fa not in names:
                users = sorted({strip(names[c]["name"]) for c in callers.get(fa, ()) if c in names})
                ev = "no name source" + (f"; called from {', '.join(users[:4])}" if users else "")
                put(fa, f"{mod}:sub_{fa:08X}", "weak", "prx_local", ev)
        seen = collections.Counter(v["name"] for v in names.values())
        idx = collections.Counter()
        for fa in sorted(names):
            v = names[fa]
            if seen[v["name"]] > 1:
                idx[v["name"]] += 1
                v["name"] = f"{v['name']}~{idx[v['name']]}"
        conf = collections.Counter(v["confidence"] for v in names.values())
        print(f"[sym] prx {mod} @ {base:08X}: {len(st)} functions, exports "
              f"{sum(1 for v in names.values() if v['source'] == 'prx_export')}, stubs {len(stubs)}, "
              + ", ".join(f"{k} {conf[k]}" for k in ("strong", "medium", "weak")), file=sys.stderr)
        mods.append({"module": mod, "base": f"{base:#x}", "end": f"{end:#x}",
                     "functions": [f"{a:08X}" for a in st],
                     "names": {f"{a:08X}": v for a, v in sorted(names.items())}})
    return mods


# ------------------------------------------------------------------ helpers

def demangle_ti(s):
    """'12hkBaseObject' / 'N5Storm4CoreE' -> 'hkBaseObject' / 'Storm::Core'."""
    nested = s.startswith("N") and s.endswith("E")
    if nested:
        s = s[1:-1]
    parts, i = [], 0
    while i < len(s):
        m = re.match(r"\d+", s[i:])
        if not m:
            return None
        n = int(m.group())
        i += len(m.group())
        if n == 0 or i + n > len(s):
            return None
        p = s[i:i + n]
        if not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", p):
            return None
        parts.append(p)
        i += n
    if not parts or (len(parts) > 1 and not nested):
        return None
    return "::".join(parts)


IDENT = re.compile(r"[A-Za-z_][A-Za-z_0-9]*(::[A-Za-z_~][A-Za-z_0-9]*)*")
SRCFILE = re.compile(r"[\w./\\:-]*\.(cpp|cc|c|h|hpp|inl)$", re.I)
PRETTY = re.compile(r"((?:[A-Za-z_][A-Za-z_0-9]*::)+~?[A-Za-z_][A-Za-z_0-9]*)\s*\(")


def wordy(s):
    """Reject printable byte runs that are not text (e.g. 'hjltzL')."""
    letters = [c for c in s if c.isalpha()]
    if len(letters) < 5:
        return False
    vowels = sum(c in "aeiouyAEIOUY" for c in letters)
    return vowels * 5 >= len(letters)


def snippet(s, n=40):
    s = re.sub(r"%[-+ #0-9.]*[a-zA-Z]", "", s)
    s = re.sub(r"[^A-Za-z0-9_:]+", "_", s).strip("_")
    return s[:n].rstrip("_") or None


def tu_key(v, headers=False):
    """Source file or class a named function belongs to (None if unknown/weak)."""
    if v["confidence"] == "weak":
        return None
    src, nm = v["source"], re.sub(r"~\d+$", "", v["name"])
    if src == "string_file":
        f = nm.split(":")[0]
        ok = r"\.(cpp|cc|c|h|hpp|inl)$" if headers else r"\.(cpp|cc|c)$"
        return f if re.search(ok, f, re.I) else None
    if src in ("rtti", "native_table", "string_funcname", "ue3_class", "ue3_vtable", "ue3_method") and "::" in nm:
        return nm.rsplit("::", 1)[0]
    return None


# ------------------------------------------------------------------ analysis

class Builder:
    def __init__(self, elf_path, gen, imports_path):
        print("[sym] reading ELF", file=sys.stderr)
        self.elf = Elf(elf_path)
        print("[sym] reading lifted tables", file=sys.stderr)
        self.table = load_function_table(gen)
        self.nid_names = load_hle_nids(gen)
        self.stubs = load_stubs(gen)
        self.imports = load_imports_json(imports_path)
        self.sysnames = load_syscalls(SYSCALL_H)
        starts = set(self.table) | set(self.stubs) | set(self.imports)
        self.starts = sorted(starts)
        self.start_set = starts
        self.find_code_and_opd()
        self.names = {}  # addr -> dict(name, confidence, source, evidence)
        self.stats = collections.Counter()

    # -- layout
    def find_code_and_opd(self):
        e = self.elf
        best = None
        for name, _t, flags, addr, off, size in e.sections:
            if size < 64 or size % 8 or addr == 0:
                continue
            c = collections.Counter()
            n = min(size // 8, 4096)
            for i in range(n):
                c[e.u32(addr + i * 8 + 4)] += 1
            toc, cnt = c.most_common(1)[0]
            if toc and cnt > n * 0.9 and (best is None or size > best[2]):
                best = (addr, toc, size)
        if not best:
            raise SystemExit("no .opd section found")
        self.opd_lo, self.toc, sz = best
        self.opd_hi = self.opd_lo + sz
        execs = [(a, a + s) for _n, _t, fl, a, _o, s in e.sections if fl & 4 and a]
        self.code_lo = min(a for a, _ in execs)
        self.code_hi = max(b for _, b in execs)
        print(f"[sym] code {self.code_lo:#x}-{self.code_hi:#x} opd {self.opd_lo:#x}-{self.opd_hi:#x}"
              f" toc {self.toc:#x}, {len(self.starts)} functions", file=sys.stderr)

    def merge_fragments(self):
        """The lifter also starts a function at some internal branch targets. A start that
        no bl reaches, no {code, TOC} descriptor points at, that is not a stub, and that the
        previous instruction falls into (not blr/bctr/b) is a fragment of the function before
        it. Drop those starts so bodies, call graphs and lookups use the real function."""
        e, d = self.elf, self.elf.d
        st = self.start_set
        desc = set()
        for o in range(0, len(d) - 7, 4):
            c, t = struct.unpack_from(">II", d, o)
            if t == self.toc and c in st:
                desc.add(c)
        frag = set()
        for a in self.starts:
            if a in self.callers or a in desc or a in self.stubs or a in self.imports:
                continue
            w = e.u32(a - 4)
            if w is None or w in (0x4E800020, 0x4E800420) or (w >> 26 == 18 and not w & 1):
                continue
            frag.add(a)
        self.fragments = frag
        self.starts = [a for a in self.starts if a not in frag]
        self.start_set = set(self.starts)
        print(f"[sym] fragments merged into the previous function: {len(frag)}", file=sys.stderr)

    def func_end(self, i):
        return self.starts[i + 1] if i + 1 < len(self.starts) else self.code_hi

    def containing(self, a):
        i = bisect.bisect_right(self.starts, a) - 1
        if i < 0 or a >= self.func_end(i) or a >= self.code_hi:
            return None
        return self.starts[i]

    def opd_target(self, p):
        # Any {code address, TOC} pair is a function descriptor; most live in
        # .opd but some sit in neighbouring sections.
        if p % 4 or not (0x10000 <= p < 0x80000000):
            return None
        if self.elf.u32(p + 4) != self.toc:
            return None
        t = self.elf.u32(p)
        if t is not None and self.code_lo <= t < self.code_hi:
            return t
        return None

    def put(self, addr, name, conf, source, evidence):
        cur = self.names.get(addr)
        if cur and RANK[cur["confidence"]] >= RANK[conf]:
            return False
        self.names[addr] = {"name": name, "confidence": conf, "source": source, "evidence": evidence}
        return True

    # -- pass 1: decode every function once
    def scan_code(self):
        print("[sym] decoding code", file=sys.stderr)
        e, d = self.elf, self.elf.d
        toc = self.toc
        self.calls = {}      # func -> set(callee starts)
        self.callers = collections.defaultdict(set)
        self.datarefs = {}   # func -> addresses loaded through a constant base
        self.callargs = []   # (caller, callee, r3, r4) when both are known constants
        self.consts = {}     # func -> set(constant addresses built in it)
        self.ninsn = {}
        self.syscalls = {}   # func -> list of syscall numbers
        u32 = e.u32
        unpack = struct.unpack_from
        starts = self.starts
        for i, fa in enumerate(starts):
            fe = self.func_end(i)
            o = e.off(fa, 4)
            if o is None:
                continue
            n = (fe - fa) // 4
            self.ninsn[fa] = n
            reg = {}
            consts = set()
            drefs = set()
            calls = set()
            scs = []
            for k in range(n):
                w = unpack(">I", d, o + 4 * k)[0]
                op = w >> 26
                rd_ = (w >> 21) & 31
                ra = (w >> 16) & 31
                if op in (12, 13, 14, 15):  # addic / addic. / addi / addis
                    imm = w & 0xFFFF
                    if imm & 0x8000:
                        imm -= 0x10000
                    if op == 15:
                        imm <<= 16
                    if ra == 0 and op >= 14:
                        v = imm & 0xFFFFFFFF
                    elif ra == 2:
                        v = (toc + imm) & 0xFFFFFFFF
                    elif ra in reg:
                        v = (reg[ra] + imm) & 0xFFFFFFFF
                    else:
                        reg.pop(rd_, None)
                        continue
                    reg[rd_] = v
                    if op != 15 or ra == 2:
                        consts.add(v)
                elif op == 24 or op == 25:  # ori / oris: rA = rS | uimm
                    if rd_ in reg:
                        v = reg[rd_] | ((w & 0xFFFF) << (16 if op == 25 else 0))
                        reg[ra] = v
                        consts.add(v)
                    else:
                        reg.pop(ra, None)
                elif op == 32 or op == 58:  # lwz / ld (ds form xo 0)
                    if op == 58 and (w & 3) != 0:
                        reg.pop(rd_, None)
                        continue
                    imm = w & (0xFFFF if op == 32 else 0xFFFC)
                    if imm & 0x8000:
                        imm -= 0x10000
                    base = toc if ra == 2 else reg.get(ra)
                    if base is not None:
                        ea = (base + imm) & 0xFFFFFFFF
                        if ra != 2:
                            drefs.add(ea)
                        v = u32(ea + (4 if op == 58 else 0))
                        if v is not None:
                            reg[rd_] = v
                            consts.add(v)
                            continue
                    reg.pop(rd_, None)
                elif op == 18:  # b / bl
                    li = w & 0x03FFFFFC
                    if li & 0x02000000:
                        li -= 0x04000000
                    t = (li if w & 2 else fa + 4 * k + li) & 0xFFFFFFFF
                    if w & 1 or not (fa <= t < fe):
                        c = t if t in self.start_set else self.containing(t)
                        if c is not None and c != fa:
                            calls.add(c)
                            if w & 1 and 3 in reg and 4 in reg:
                                self.callargs.append((fa, c, reg[3], reg[4]))
                    if w & 1:
                        for r in (0, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12):
                            reg.pop(r, None)
                elif w == 0x44000002:  # sc
                    scs.append(reg.get(11))
                elif op == 31:
                    xo = (w >> 1) & 0x3FF
                    rb = (w >> 11) & 31
                    if xo == 444 and rd_ == rb:  # mr rA, rS
                        if rd_ in reg:
                            reg[ra] = reg[rd_]
                        else:
                            reg.pop(ra, None)
                    elif xo in (151, 215, 149, 181, 150, 214, 663, 727, 759, 695, 983):
                        pass  # stores: no GPR written (update forms ignored)
                    else:
                        reg.pop(rd_, None)
                        reg.pop(ra, None)
                elif op in (36, 37, 38, 39, 44, 45, 52, 53, 54, 55, 62, 47, 16, 19, 10, 11):
                    pass  # stores, stfs, branches, cmp: no GPR result we track
                else:
                    reg.pop(rd_, None)
                    if op in (20, 21, 23, 26, 27, 28, 29, 30):
                        reg.pop(ra, None)
            self.consts[fa] = consts
            if drefs:
                self.datarefs[fa] = drefs
            self.calls[fa] = calls
            for c in calls:
                self.callers[c].add(fa)
            if scs:
                self.syscalls[fa] = scs

    # -- compiler register save/restore helpers (_savegpr0_N etc.)
    def name_helpers(self):
        e, d = self.elf, self.elf.d
        self.helpers = set()
        kinds = {62: "_savegpr", 58: "_restgpr", 54: "_savefpr", 50: "_restfpr"}
        for fa in self.starts:
            o = e.off(fa, 4)
            if o is None:
                continue
            first = None
            ok = False
            for k in range(64):
                w = struct.unpack_from(">I", d, o + 4 * k)[0]
                op, rt, ra = w >> 26, (w >> 21) & 31, (w >> 16) & 31
                if w == 0x4E800020:  # blr
                    ok = first is not None
                    break
                if op in kinds and ra in (1, 11, 12) and (op not in (58, 62) or (w & 3) == 0):
                    if first is None:
                        first = (op, rt, ra)
                    continue
                if w in (0x7C0803A6, 0x7C0802A6):  # mtlr r0 / mflr r0
                    continue
                if op == 14 and ra in (1, 11, 12) and rt in (0, 11, 12):  # addi rX,r11/r12,-N
                    continue
                if op == 31 and ((w >> 1) & 0x3FF) in (231, 103) and ((w >> 11) & 31) in (0, 11, 12):
                    if first is None:
                        first = (231 if ((w >> 1) & 0x3FF) == 231 else 103, rt, 0)
                    continue
                if op == 31 and ((w >> 1) & 0x3FF) == 444 and ra == 1:  # mr r1,r11
                    continue
                break
            if not ok:
                continue
            op, rt, ra = first
            if op in (231, 103):
                nm = ("_savevr_" if op == 231 else "_restvr_") + str(rt)
            else:
                nm = kinds[op] + ("1_" if ra == 12 else "0_") + str(rt)
            self.helpers.add(fa)
            self.put(fa, nm, "strong", "pattern", "register save/restore sequence ending in blr")
        self.stats["pattern"] = len(self.helpers)
        # functions whose descriptor (OPD) address is built in code: indirect edges
        self.fnptr_refs = collections.defaultdict(set)
        for fa, cs in self.consts.items():
            for v in cs:
                t = self.opd_target(v) if 0x10000 <= v < 0x80000000 else None
                if t is not None and t != fa:
                    self.fnptr_refs[t].add(fa)
        for fa in self.calls:
            self.calls[fa] = {c for c in self.calls[fa] if c not in self.helpers}
        for h in self.helpers:
            self.callers.pop(h, None)
        print(f"[sym] save/restore helpers {len(self.helpers)}", file=sys.stderr)

    # -- strong sources
    def name_imports(self):
        hashed = 0

        def nid_name(nid, lib):
            nonlocal hashed
            nm = self.nid_names.get(nid)
            if nm:
                return nm, ""
            nm = hashed_nid_names().get(nid)
            if nm:
                hashed += 1
                return nm, f"; name by hash match (not in ppu_hle_nids.cpp)"
            return f"{lib}:{nid:#010x}", ""

        for fa, nid in self.stubs.items():
            lib = self.imports.get(fa, ("?",))[0]
            nm, how = nid_name(nid, lib)
            self.put(fa, nm, "strong", "import", f"import stub, NID {nid:#010x}, library {lib}{how}")
            self.stats["import"] += 1
        for fa, (lib, nid) in self.imports.items():
            if fa not in self.stubs:
                nm, how = nid_name(nid, lib)
                if self.put(fa, nm, "strong", "import", f"EBOOT.imports.json stub, NID {nid:#010x}, library {lib}{how}"):
                    self.stats["import"] += 1
        print(f"[sym] imports named by NID hash (missing from the generated table): {hashed}", file=sys.stderr)

    def name_syscalls(self, small_only):
        for fa, scs in self.syscalls.items():
            known = sorted({s for s in scs if s is not None})
            if not known:
                continue
            labels = [self.sysnames.get(s, f"syscall_{s}") for s in known]
            if self.ninsn.get(fa, 999) <= 32 and len(known) == 1:
                self.put(fa, "lv2:" + labels[0], "strong", "syscall",
                         f"sc with r11={known[0]} in a {self.ninsn[fa]}-instruction function")
                self.stats["syscall"] += 1
            elif not small_only:
                self.put(fa, "uses_lv2:" + "+".join(labels[:3]), "weak", "syscall_body",
                         f"sc with r11={known} in a {self.ninsn.get(fa)}-instruction function")
                self.stats["syscall_body"] += 1

    def name_native_tables(self):
        """{char* name, OPD* fn, 0} member-pointer tables (UnrealScript natives etc.)."""
        e = self.elf
        found = 0
        hits = 0
        for sva, off, fsz, flags in e.segs:
            words = struct.unpack_from(f">{fsz // 4}I", e.d, off)
            for k in range(len(words) - 2):
                if self.code_lo <= sva + 4 * k < self.code_hi:
                    continue
                p, f = words[k], words[k + 1]
                if f & 3 or words[k + 2] != 0 or f < 0x10000:
                    continue
                s = e.cstr(p)
                if not s or not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]{3,}", s):
                    continue
                t = self.opd_target(f)
                if t is None:
                    continue
                found += 1
                if t in self.start_set:
                    hits += 1
                m = re.fullmatch(r"int([A-Z][A-Za-z0-9_]*?)(exec[A-Za-z0-9_]+)", s)
                nm = f"{m.group(1)}::{m.group(2)}" if m else s
                if self.put(t, nm, "strong", "native_table",
                            f"native table at {sva + 4 * k:#x}: name \"{s}\", OPD {f:#x}"):
                    self.stats["native_table"] += 1
        print(f"[sym] native table entries {found}, exact function starts {hits}", file=sys.stderr)

    def name_rtti(self):
        e = self.elf
        # typeinfo name strings
        tinames = {}
        for m in re.finditer(rb"(?<=\x00)N?\d+[A-Za-z_][A-Za-z_0-9]*E?(?=\x00)", e.d):
            s = m.group().decode()
            cls = demangle_ti(s)
            if cls:
                for sva, off, fsz, _f in e.segs:
                    if off <= m.start() < off + fsz:
                        tinames[sva + m.start() - off] = cls
        # index all aligned data words -> positions
        datawords = collections.defaultdict(list)
        for sva, off, fsz, flags in e.segs:
            words = struct.unpack_from(f">{fsz // 4}I", e.d, off)
            for k, w in enumerate(words):
                if self.code_lo <= sva + 4 * k < self.code_hi:
                    continue
                if w in tinames or w > 0x10000:
                    datawords[w].append(sva + 4 * k)
        self._datawords = datawords
        slots_of = collections.defaultdict(list)  # func -> [(class, slot, nslots)]
        vtables = 0
        for nva, cls in tinames.items():
            for ref in datawords.get(nva, ()):
                ti = ref - 4
                for vref in datawords.get(ti, ()):
                    slots = []
                    a = vref + 4
                    if e.u32(a) == 0:  # SNC layout: {typeinfo, 0, slot0, ...}
                        a += 4
                    while True:
                        w = e.u32(a)
                        t = self.opd_target(w) if w is not None else None
                        if t is None:
                            break
                        slots.append(t)
                        a += 4
                    if not slots:
                        continue
                    vtables += 1
                    for i, t in enumerate(slots):
                        slots_of[t].append((cls, i, len(slots)))
        named = 0
        for t, lst in slots_of.items():
            classes = {c for c, _, _ in lst}
            if len(classes) > 12:
                continue  # __cxa_pure_virtual or a shared stub
            cls, i, _n = min(lst, key=lambda x: (x[2], x[0]))
            ev = f"vtable slot {i} of {cls}"
            if len(classes) > 1:
                ev += f" (also in {len(classes) - 1} other vtables)"
            if self.put(t, f"{cls}::vf{i}", "strong", "rtti", ev):
                named += 1
        self.stats["rtti"] += named
        print(f"[sym] typeinfo names {len(tinames)}, vtables {vtables}, slots named {named}", file=sys.stderr)

    # -- medium: strings
    def name_strings(self):
        e = self.elf
        strs = {}  # func -> list of strings
        refcount = collections.Counter()
        for fa, cs in self.consts.items():
            lst = []
            for v in cs:
                if self.code_lo <= v < self.code_hi:
                    continue
                s = e.cstr(v)
                if not s:
                    continue
                o = e.off(v)
                # A pointer into the middle of a run must still look like text
                # (tail merging gives '.cpp' etc.); random byte runs do not.
                if (o and e.d[o - 1] != 0 or len(s) < 6) and not wordy(s) and not SRCFILE.fullmatch(s):
                    continue
                lst.append((v, s))
            if lst:
                strs[fa] = lst
                for v, _s in lst:
                    refcount[v] += 1
        self.func_strings = strs
        for fa, lst in strs.items():
            uniq = [(v, s) for v, s in lst if refcount[v] == 1]
            # 1. __PRETTY_FUNCTION__ / "Class::Method()" text
            best = None
            for v, s in uniq:
                m = PRETTY.search(s)
                if m and (best is None or len(m.group(1)) > len(best[1])):
                    best = (v, m.group(1), s)
            if best:
                self.put(fa, best[1], "medium", "string_funcname",
                         f"unique string at {best[0]:#x}: {best[2][:120]!r}")
                self.stats["string_funcname"] += 1
                continue
            # 2. source file + hint
            files = [(v, s) for v, s in lst if SRCFILE.fullmatch(s) and len(s) > 6]
            if files:
                files.sort(key=lambda x: (not x[1].lower().endswith((".cpp", ".c", ".cc")), x[1]))
                fv, fs = files[0]
                base = re.split(r"[/\\]", fs)[-1]
                hint, hv = None, None
                for v, s in sorted(uniq, key=lambda x: x[1]):
                    if SRCFILE.fullmatch(s):
                        continue
                    if IDENT.fullmatch(s) and ("::" in s or 4 <= len(s) <= 48):
                        hint, hv = s, v
                        break
                if hint is None:
                    for v, s in sorted(uniq, key=lambda x: len(x[1])):
                        if not SRCFILE.fullmatch(s) and snippet(s):
                            hint, hv = snippet(s, 32), v
                            break
                nm = f"{base}:{hint if hint else f'{fa:08X}'}"
                ev = f"source file string at {fv:#x}: {fs!r}"
                if hint:
                    ev += f"; hint string at {hv:#x}"
                self.put(fa, nm, "medium", "string_file", ev)
                self.stats["string_file"] += 1
                continue
            # 3. any string referenced only by this function
            cand = [(v, s) for v, s in uniq if snippet(s) and len(snippet(s)) >= 6 and wordy(s)]
            if cand:
                cand.sort(key=lambda x: (not IDENT.fullmatch(x[1]), -min(len(x[1]), 40)))
                v, s = cand[0]
                self.put(fa, "s:" + snippet(s, 40), "medium", "string_unique",
                         f"unique string at {v:#x}: {s[:120]!r}")
                self.stats["string_unique"] += 1
                continue
            # 4. a rare string shared by at most 4 functions (weak)
            cand = [(refcount[v], v, s) for v, s in lst
                    if refcount[v] <= 4 and snippet(s) and len(snippet(s)) >= 6 and wordy(s)]
            if cand:
                cand.sort(key=lambda x: (x[0], not IDENT.fullmatch(x[2]), -min(len(x[2]), 40)))
                n, v, s = cand[0]
                self.put(fa, "s:" + snippet(s, 40), "weak", "string_shared",
                         f"string at {v:#x} shared by {n} functions: {s[:120]!r}")

    # -- medium: UE3 classes without RTTI
    def vtable_starts(self):
        """Every address code builds that begins a run of descriptor pointers; used as
        boundaries, since vtables sit back to back in .rodata."""
        if getattr(self, "_vt_starts", None) is None:
            st = set()
            for cs in self.consts.values():
                for v in cs:
                    if v % 4 or not (0x10000 <= v < 0x80000000) or self.code_lo <= v < self.code_hi:
                        continue
                    w = self.elf.u32(v)
                    if w is not None and self.opd_target(w) is not None:
                        st.add(v)
            self._vt_starts = sorted(st)
        return self._vt_starts

    def vtable_len(self, a, cache={}):
        if a in cache:
            return cache[a]
        st = self.vtable_starts()
        i = bisect.bisect_right(st, a)
        limit = (st[i] - a) // 4 if i < len(st) else 4096
        n = 0
        while n < min(limit, 4096):
            w = self.elf.u32(a + 4 * n)
            if w is None or self.opd_target(w) is None:
                break
            n += 1
        cache[a] = n
        return n

    def vtables_in(self, fa):
        """Vtable addresses (>= 3 descriptor slots) whose address fa builds."""
        out = []
        for v in self.consts.get(fa, ()):
            if 0x10000 <= v < 0x80000000 and not (self.code_lo <= v < self.code_hi)                     and self.elf.u32(v + 4) == self.toc:
                continue  # a single descriptor, not a vtable
            if 0x10000 <= v < 0x80000000 and v % 4 == 0 and self.vtable_len(v) >= 3:
                out.append(v)
        return out

    def name_ue3_classes(self):
        """IMPLEMENT_CLASS: GetPrivateStaticClass<C> references "UClassName" and takes the
        descriptor of C::InternalConstructor, which (directly or through the inlined/called
        constructor) stores C's vtable address. Name the chain and the vtable slots."""
        e = self.elf
        clsre = re.compile(r"[AU][A-Z][A-Za-z0-9_]*[a-z][A-Za-z0-9_]*")
        weaker = {"string_unique", "string_shared", "syscall_body", "propagated", "near"}

        def put_over(fa, nm, conf, src, ev):
            cur = self.names.get(fa)
            if cur and cur["source"] in weaker and RANK[cur["confidence"]] <= RANK[conf]:
                ev += f" (was {cur['name']}: {cur['evidence'][:80]})"
                del self.names[fa]
            return self.put(fa, nm, conf, src, ev)

        classes = {}  # vtable -> class name
        ctor_class = {}  # function that stores the vtable -> class
        ctor_of = {}
        regs = {}     # registration function -> (class name, descriptor targets)
        for fa, cs in self.consts.items():
            names = []
            for v in cs:
                if self.code_lo <= v < self.code_hi:
                    continue
                o = e.off(v)
                if o is None or e.d[o - 1] != 0:
                    continue
                st = e.cstr(v)
                if st and clsre.fullmatch(st):
                    names.append(st)
            if len(names) != 1:
                continue
            tg = {self.opd_target(c) for c in cs if 0x10000 <= c < 0x80000000} - {None}
            regs[fa] = (names[0], tg)
        # A descriptor several registrations take (UClass construction, Super::StaticClass
        # thunks) is not any one class's InternalConstructor.
        shared = collections.Counter(t for _, tg in regs.values() for t in tg)
        reg_class = {fa: cn for fa, (cn, _) in regs.items()}
        for fa, (cname, tg) in regs.items():
            best = None
            for t in tg:
                if shared[t] > 2 or self.ninsn.get(t, 999) > 64:
                    continue
                cands = [(self.vtable_len(v), v, t) for v in self.vtables_in(t)]
                for c2 in self.calls.get(t, ()):
                    cands += [(self.vtable_len(v), v, c2) for v in self.vtables_in(c2)]
                for cand in cands:
                    if best is None or cand[0] > best[0][0]:
                        best = (cand, t)
            if best is None:
                continue
            (n, vt, ctor), ic = best
            if vt in classes or n < 20:  # UObject alone has 25+ virtuals; tiny tables are mismatches
                continue
            classes[vt] = cname
            ctor_class[ctor] = cname
            ctor_of[cname] = (ctor, ic)
            put_over(fa, f"{cname}::GetPrivateStaticClass", "medium", "ue3_class",
                     f"references class name \"{cname}\" and the descriptor of {ic:08X}")
            put_over(ic, f"{cname}::InternalConstructor", "medium", "ue3_class",
                     f"descriptor taken in {fa:08X} ({cname} registration); leads to vtable {vt:#x}")
            if ctor != ic:
                put_over(ctor, f"{cname}::{cname}", "medium", "ue3_class",
                         f"stores vtable {vt:#x} ({n} slots), called from {cname}::InternalConstructor")
        # registration superclass: a small descriptor target (Super::StaticClass thunk) that
        # calls another class's registration function
        reg_super = {}
        for fa, (cname, tg) in regs.items():
            sup = {reg_class[c] for t in tg if self.ninsn.get(t, 999) <= 24
                   for c in self.calls.get(t, ()) if c in reg_class and c != fa}
            sup.discard(cname)
            if len(sup) == 1:
                reg_super[cname] = next(iter(sup))
        # abstract classes (UObject, UField, ...) pass no constructor of their own: the
        # constructor of a matched subclass calls theirs, which stores their vtable.
        for _ in range(8):
            added = 0
            for cname, (ctor, ic) in list(ctor_of.items()):
                sup = reg_super.get(cname)
                if not sup or sup in ctor_of:
                    continue
                for f in (ctor, ic):
                    cands = []
                    for c2 in self.calls.get(f, ()):
                        if c2 in ctor_class:
                            continue
                        for v in self.vtables_in(c2):
                            if v not in classes and self.vtable_len(v) >= 20:
                                cands.append((self.vtable_len(v), v, c2))
                    if len(cands) == 1:
                        n, vt, c2 = cands[0]
                        classes[vt] = sup
                        ctor_class[c2] = sup
                        ctor_of[sup] = (c2, c2)
                        put_over(c2, f"{sup}::{sup}", "medium", "ue3_class",
                                 f"stores vtable {vt:#x} ({n} slots); called from the constructor of "
                                 f"{cname}, whose registration names superclass {sup}")
                        # abstract classes inherit the base InternalConstructor: a descriptor
                        # several registrations share, whose small target only calls this ctor
                        for t, k in shared.items():
                            if k > 2 and self.ninsn.get(t, 999) <= 24 and set(self.calls.get(t, ())) == {c2}:
                                put_over(t, f"{sup}::InternalConstructor", "medium", "ue3_class",
                                         f"descriptor taken by {k} class registrations (inherited by "
                                         f"abstract classes); only calls {sup}::{sup} ({c2:08X})")
                        added += 1
                        break
            if not added:
                break
        print(f"[sym] UE3 registrations {len(regs)}, superclass links {len(reg_super)}", file=sys.stderr)
        # parent class: the derived constructor calls the base constructor
        parent = {}
        for cname, (ctor, ic) in ctor_of.items():
            for f in (ctor, ic):
                for c2 in self.calls.get(f, ()):
                    pc = ctor_class.get(c2)
                    if pc and pc != cname:
                        parent.setdefault(cname, pc)
        for cname, sup in reg_super.items():
            if cname in ctor_of and sup in ctor_of:
                parent[cname] = sup

        def depth(c):
            d = 0
            while c in parent and d < 64:
                c = parent[c]
                d += 1
            return d
        self.ue3_parent = parent
        # vtable slots: a function belongs to the base-most class whose vtable holds it
        holders = collections.defaultdict(list)
        for vt, cname in classes.items():
            n = self.vtable_len(vt)
            for i in range(n):
                t = self.opd_target(e.u32(vt + 4 * i))
                holders[t].append((n, cname, i))
        named = 0
        for t, lst in holders.items():
            slots = {i for _, _, i in lst}
            if len(slots) > 1:
                continue  # identical-code-folded stub used at several slots
            lst.sort(key=lambda x: (x[0], depth(x[1])))
            n, cname, i = lst[0]
            same = [x for x in lst if x[0] == n]
            if len(same) > 1:
                # equal-size vtables: prefer the class that is an ancestor of the others
                anc = []
                for cand in same:
                    others = [o[1] for o in same if o is not cand]
                    def is_anc(a, b):
                        k = 0
                        while b in parent and k < 64:
                            b = parent[b]
                            k += 1
                            if b == a:
                                return True
                        return False
                    if all(is_anc(cand[1], o) for o in others):
                        anc.append(cand)
                if len(anc) == 1:
                    n, cname, i = anc[0]
                    same = [anc[0]]
            tie = len(same) > 1
            label = cname
            if tie:
                # common ancestor of the tied classes, if the parent map links them
                def chain(c):
                    out = [c]
                    while c in parent and len(out) < 64:
                        c = parent[c]
                        out.append(c)
                    return out
                common = None
                chains = [chain(x[1]) for x in same]
                for c in chains[0]:
                    if all(c in ch for ch in chains[1:]):
                        common = c
                        break
                label = f"{common}+" if common else f"{cname}?"
            ev = f"slot {i} of the {n}-slot vtable of {cname}"
            if len(lst) > 1:
                ev += f"; also in {len(lst) - 1} other vtables"
            if tie:
                ev += f"; tie with {', '.join(x[1] for x in same[1:4])}"
            if tie:
                ev += f"; named {label} = a class derived from {label[:-1]}" if label.endswith("+")                     else f"; named {label}: owner unknown among the tied classes"
            if put_over(t, f"{label}::vf{i}", "weak" if tie else "medium", "ue3_vtable", ev):
                named += 1
        self.stats["ue3_vtable"] = named
        self.ue3_classes = classes
        print(f"[sym] UE3 classes with vtables {len(classes)}, parents {len(parent)}, slots named {named}",
              file=sys.stderr)

    # -- UE3 method names for vtable slots, from exec natives
    def this_vcalls(self, fa):
        """Virtual calls made on `this` (r3 at entry): [(insn index, vtable byte offset)]
        for lwz vt,0(this); lwz desc,off(vt); lwz code,0(desc); mtctr; bcctrl."""
        e, d = self.elf, self.elf.d
        o = e.off(fa, 4)
        if o is None:
            return []
        tag = {3: ("this",)}
        ctr = None
        out = []
        volatile = (0, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12)
        for k in range(self.ninsn.get(fa, 0)):
            w = struct.unpack_from(">I", d, o + 4 * k)[0]
            op, rt, ra = w >> 26, (w >> 21) & 31, (w >> 16) & 31
            if op == 32:  # lwz
                dd = w & 0xFFFF
                if dd & 0x8000:
                    dd -= 0x10000
                t = tag.get(ra)
                if t == ("vt",):
                    tag[rt] = ("slot", dd)
                elif t and t[0] == "slot" and dd == 0:
                    tag[rt] = ("code", t[1])
                elif t == ("this",) and dd == 0:
                    tag[rt] = ("vt",)
                else:
                    tag.pop(rt, None)
            elif (w & 0xFC1FFFFF) == 0x7C0903A6:  # mtctr rS
                t = tag.get(rt)
                ctr = t[1] if t and t[0] == "code" else None
            elif (w & 0xFC0007FF) == 0x4C000421:  # bcctrl (any BO/BI)
                if ctr is not None:
                    out.append((k, ctr))
                for r in volatile:
                    tag.pop(r, None)
                ctr = None
            elif op == 18 and w & 1:  # bl
                li = w & 0x03FFFFFC
                if li & 0x02000000:
                    li -= 0x04000000
                if ((fa + 4 * k + li) & 0xFFFFFFFF) not in self.helpers:
                    for r in volatile:
                        tag.pop(r, None)
            elif op == 24 and (w & 0xFFFF) == 0:  # ori rA,rS,0 = mr
                if rt in tag:
                    tag[ra] = tag[rt]
                else:
                    tag.pop(ra, None)
            elif op == 31:
                xo = (w >> 1) & 0x3FF
                if xo == 444 and rt == (w >> 11) & 31:  # mr
                    if rt in tag:
                        tag[ra] = tag[rt]
                    else:
                        tag.pop(ra, None)
                elif xo not in (151, 215, 149, 181, 150, 214, 663, 727, 759, 695, 983, 467):
                    tag.pop(rt, None)
                    tag.pop(ra, None)
            elif op in (36, 37, 38, 39, 44, 45, 52, 53, 54, 55, 62, 47, 16, 19, 10, 11):
                pass
            else:
                tag.pop(rt, None)
                if op in (20, 21, 23, 25, 26, 27, 28, 29, 30):
                    tag.pop(ra, None)
        return out

    def apply_slot_name(self, cls, k, meth, ev, up=True, conf=None):
        """Rename slot k of cls, its ancestors (vtable long enough) and descendants from
        Owner::vfK to Owner::meth. Returns the number of functions renamed."""
        e = self.elf
        parent = self.ue3_parent
        if not hasattr(self, "_ue3_children"):
            self._ue3_children = collections.defaultdict(list)
            for c, pc in parent.items():
                self._ue3_children[pc].append(c)
            self._ue3_vt_of = {c: v for v, c in self.ue3_classes.items()}
        fam = []
        c = cls
        while c is not None and len(fam) < 64:
            fam.append(c)
            c = parent.get(c) if up else None
        stack = list(self._ue3_children.get(cls, ()))
        while stack:
            c = stack.pop()
            fam.append(c)
            stack.extend(self._ue3_children.get(c, ()))
        n = 0
        for c in fam:
            v = self._ue3_vt_of.get(c)
            if v is None or self.vtable_len(v) <= k:
                continue
            t = self.opd_target(e.u32(v + 4 * k))
            cur = self.names.get(t)
            if not cur or cur["source"] not in ("ue3_vtable", "ue3_method"):
                continue
            mm = re.fullmatch(r"(.+)::vf(\d+)", cur["name"])
            if not mm or int(mm.group(2)) != k:
                continue
            cur["name"] = f"{mm.group(1)}::{meth}"
            cur["source"] = "ue3_method"
            cur["evidence"] += f"; slot {k} = {meth}: {ev}"
            if conf and RANK[conf] < RANK[cur["confidence"]]:
                cur["confidence"] = conf
            n += 1
        return n

    def name_ue3_methods(self):
        """C::execFoo natives mostly unpack their parameters and call this->Foo(). One
        virtual call on `this` at vtable slot k gives slot k of C's family the name Foo.
        The name applies to the function at slot k of C, its ancestors (when their vtable
        is that long) and its descendants. Slots that two natives name differently (shared
        helpers such as CallFunction) are skipped. A native that makes no virtual call and
        has one specific direct callee names that callee C::Foo."""
        e = self.elf
        classes = getattr(self, "ue3_classes", {})
        if not classes:
            return
        vt_of = {c: v for v, c in classes.items()}
        parent = self.ue3_parent
        children = collections.defaultdict(list)
        for c, pc in parent.items():
            children[pc].append(c)
        votes = collections.defaultdict(collections.Counter)
        sources = collections.defaultdict(list)
        direct = 0
        replaceable = ("string_unique", "string_shared", "propagated", "near", "vtable", "syscall_body")
        for fa, info in list(self.names.items()):
            m = re.fullmatch(r"(\w+)::exec(\w+)", info["name"])
            if not m or info["source"] != "native_table":
                continue
            cls, meth = m.group(1), m.group(2)
            slots = sorted({off // 4 for _, off in self.this_vcalls(fa) if off >= 0 and off % 4 == 0})
            if len(slots) == 1 and cls in vt_of:
                votes[(cls, slots[0])][meth] += 1
                sources[(cls, slots[0])].append(fa)
            elif not slots:
                cands = [c for c in self.calls.get(fa, ())
                         if c not in self.helpers and len(self.callers.get(c, ())) <= 3
                         and self.names.get(c, {}).get("source") not in ("import", "native_table")]
                if len(cands) == 1:
                    c = cands[0]
                    cur = self.names.get(c)
                    if cur is None or cur["source"] in replaceable:
                        if cur:
                            del self.names[c]
                        self.put(c, f"{cls}::{meth}", "medium", "ue3_method",
                                 f"only specific direct callee of native {cls}::exec{meth} ({fa:08X})"
                                 + (f" (was {cur['name']})" if cur else ""))
                        direct += 1
        slot_names = {key: next(iter(cnt)) for key, cnt in votes.items() if len(cnt) == 1}
        renamed = 0
        for (cls, k), meth in slot_names.items():
            natives = ", ".join(f"{a:08X}" for a in sources[(cls, k)])
            renamed += self.apply_slot_name(cls, k, meth,
                                            f"native {cls}::exec{meth} ({natives}) calls this->vf{k}")
        self.stats["ue3_method"] = renamed + direct
        print(f"[sym] UE3 slot names {len(slot_names)} ({len(votes) - len(slot_names)} conflicting skipped), "
              f"functions renamed {renamed}, direct callees {direct}", file=sys.stderr)

    # -- UE FName globals, script event thunks, ProcessEvent slot
    def fname_stores(self, fa):
        """[(callee, string, global)] for 'bl callee' with r4 = identifier string, followed
        (before the next call) by a store of a word to a constant address."""
        e, d = self.elf, self.elf.d
        o = e.off(fa, 4)
        if o is None:
            return []
        reg = {}
        pending = None
        out = []
        for k in range(self.ninsn.get(fa, 0)):
            w = struct.unpack_from(">I", d, o + 4 * k)[0]
            op, rt, ra = w >> 26, (w >> 21) & 31, (w >> 16) & 31
            if op in (12, 13, 14, 15):
                imm = w & 0xFFFF
                if imm & 0x8000:
                    imm -= 0x10000
                if op == 15:
                    imm <<= 16
                if ra == 0 and op >= 14:
                    reg[rt] = imm & 0xFFFFFFFF
                elif ra in reg:
                    reg[rt] = (reg[ra] + imm) & 0xFFFFFFFF
                else:
                    reg.pop(rt, None)
            elif op == 36 and pending and ra in reg:  # stw rS, d(rA const)
                dd = w & 0xFFFF
                if dd & 0x8000:
                    dd -= 0x10000
                out.append((pending[0], pending[1], (reg[ra] + dd) & 0xFFFFFFFF))
                pending = None
            elif op == 18 and w & 1:
                li = w & 0x03FFFFFC
                if li & 0x02000000:
                    li -= 0x04000000
                t = (fa + 4 * k + li) & 0xFFFFFFFF
                s = e.cstr(reg[4]) if 4 in reg else None
                pending = (t, s) if s and IDENT.fullmatch(s) else None
                for r in (0, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12):
                    reg.pop(r, None)
            elif op in (36, 37, 38, 39, 44, 45, 52, 53, 54, 55, 62, 47, 16, 19, 10, 11):
                pass
            elif op == 31:
                reg.pop(rt, None)
                reg.pop(ra, None)
            else:
                reg.pop(rt, None)
                if op in (24, 25, 26, 27, 28, 29, 30, 20, 21, 23):
                    reg.pop(ra, None)
        return out

    def name_events(self):
        """FName registration: 'FName tmp("Touch"); ENGINE_Touch = tmp' for hundreds of
        names. A small function that loads exactly one such global and makes a virtual call
        on `this` is the generated script event thunk eventX (it calls ProcessEvent). The
        slot most thunks call is ProcessEvent. A UE3 vtable slot whose implementations only
        wrap one event thunk eventX gets the name X."""
        e = self.elf
        cand = [fa for fa, cs in self.consts.items()
                if sum(1 for v in cs if not (self.code_lo <= v < self.code_hi) and e.cstr(v)) >= 20]
        hits = collections.defaultdict(list)
        for fa in cand:
            for callee, s, g in self.fname_stores(fa):
                hits[callee].append((s, g, fa))
        if not hits:
            return
        ctor, lst = max(hits.items(), key=lambda x: len(x[1]))
        if len(lst) < 50:
            return
        gname = {}
        for s, g, fa in lst:
            gname.setdefault(g, s)
        self.put(ctor, "FName::FName", "medium", "fname",
                 f"called with {len(lst)} identifier strings whose result is stored to globals")
        # thunks
        slot_votes = collections.Counter()
        cands = {}
        for fa, refs in self.datarefs.items():
            gs = {r for r in refs if r in gname}
            if len(gs) != 1 or self.ninsn.get(fa, 999) > 120:
                continue
            slots = {off // 4 for _, off in self.this_vcalls(fa) if off >= 0 and off % 4 == 0}
            if len(slots) != 1:
                continue
            (g,) = gs
            (k,) = slots
            cands[fa] = (gname[g], k)
            slot_votes[k] += 1
        # ProcessEvent: the slot that the most one-FName/one-virtual-call functions use.
        # Others pass the FName to a different virtual (GotoState(NAME_X) etc.).
        pe = slot_votes.most_common(1)[0][0] if slot_votes else None
        thunks = {fa: ev for fa, (ev, k) in cands.items() if k == pe}
        named = 0
        pe_slot = pe
        slot_ev = collections.defaultdict(collections.Counter)
        slot_src = collections.defaultdict(list)
        for fa, ev in thunks.items():
            cur = self.names.get(fa)
            mm = re.fullmatch(r"(.+?)[+?]?::vf(\d+)", cur["name"]) if cur and cur["source"] == "ue3_vtable" else None
            if mm:
                slot_ev[(mm.group(1), int(mm.group(2)))][ev] += 1
                slot_src[(mm.group(1), int(mm.group(2)))].append(fa)
                continue
            if cur and cur["source"] not in ("string_unique", "string_shared", "propagated", "near",
                                              "vtable", "syscall_body"):
                continue
            if cur:
                del self.names[fa]
            if self.put(fa, f"event{ev}", "medium", "ue3_event",
                        f"loads FName global for \"{ev}\" and calls this->vf{pe_slot} (ProcessEvent)"):
                named += 1
        # ProcessEvent slot in the UE3 class vtables
        renamed = 0
        if pe_slot is not None and slot_votes[pe_slot] >= 20:
            for v, c in getattr(self, "ue3_classes", {}).items():
                if self.vtable_len(v) <= pe_slot:
                    continue
                t = self.opd_target(e.u32(v + 4 * pe_slot))
                cur = self.names.get(t)
                if cur and cur["source"] == "ue3_vtable":
                    mm = re.fullmatch(r"(.+)::vf(\d+)", cur["name"])
                    if mm and int(mm.group(2)) == pe_slot:
                        cur["name"] = f"{mm.group(1)}::ProcessEvent"
                        cur["source"] = "ue3_method"
                        cur["evidence"] += (f"; slot {pe_slot} = ProcessEvent: {slot_votes[pe_slot]} "
                                            f"event thunks call it on this")
                        renamed += 1
        # slot bodies (<= 40 instructions, <= 2 calls) that call exactly one event thunk
        thunk_set = set(thunks)
        for v, c in getattr(self, "ue3_classes", {}).items():
            for k in range(self.vtable_len(v)):
                t = self.opd_target(e.u32(v + 4 * k))
                cur = self.names.get(t)
                if not cur or cur["source"] != "ue3_vtable" or self.ninsn.get(t, 999) > 40:
                    continue
                calls = self.calls.get(t, ())
                evs = [thunks[x] for x in calls if x in thunk_set]
                mm = re.fullmatch(r"(.+?)[+?]?::vf(\d+)", cur["name"])
                if len(evs) == 1 and len(calls) <= 2 and mm and int(mm.group(2)) == k:
                    key = (mm.group(1), k)
                    if t not in slot_src[key]:
                        slot_ev[key][evs[0]] += 1
                        slot_src[key].append(t)
        # vtable slots implemented by a body that is one (inlined or called) event call
        ev_slots = 0
        for (c, k), cnt in slot_ev.items():
            if len(cnt) != 1 or c not in getattr(self, "_ue3_vt_of", {c: 1}) and \
                    c not in {cc for cc in self.ue3_classes.values()}:
                continue
            ev = next(iter(cnt))
            srcs = ", ".join(f"{a:08X}" for a in slot_src[(c, k)][:3])
            many = len(set(slot_src[(c, k)])) >= 2
            n = self.apply_slot_name(c, k, ev, f"implementation {srcs} only raises script event {ev}"
                                     + ("" if many else " (one implementation; event name taken as method name)"),
                                     up=False, conf=None if many else "weak")
            if n:
                ev_slots += 1
                renamed += n
        self.stats["ue3_event"] = named
        print(f"[sym] FName globals {len(gname)} (ctor {ctor:08X}), event thunks {named}, "
              f"ProcessEvent slot {pe_slot} ({slot_votes[pe_slot] if pe_slot is not None else 0} votes), "
              f"event slots {ev_slots}, functions renamed {renamed}", file=sys.stderr)

    # -- weak: vtables of classes without RTTI or UE3 registration
    def name_generic_vtables(self):
        """Descriptor tables whose address code builds (constructor/destructor stores).
        Label a table by the file/class of the functions that build it, else by the
        name of one of them; slots go to the smallest table holding them."""
        e = self.elf
        refby = collections.defaultdict(set)
        starts = set(self.vtable_starts())
        for fa, cs in self.consts.items():
            for v in cs:
                if v in starts:
                    refby[v].add(fa)
        holders = collections.defaultdict(list)
        labels = {}
        for v in starts:
            if v in getattr(self, "ue3_classes", {}):
                continue
            keys = collections.Counter()
            names = []
            for f in refby[v]:
                info = self.names.get(f)
                if not info or info["confidence"] == "weak":
                    continue
                k = tu_key(info)
                if k:
                    keys[k] += 1
                elif not (info["source"] == "string_file"):  # header asserts say nothing
                    names.append(re.sub(r"~\d+$", "", info["name"]))
            if keys:
                labels[v] = keys.most_common(1)[0][0]
            elif names:
                labels[v] = sorted(names, key=len)[0]
            else:
                continue
            n = self.vtable_len(v)
            for i in range(n):
                holders[self.opd_target(e.u32(v + 4 * i))].append((n, v, i))
        named = 0
        for t, lst in holders.items():
            if t in self.names or len({i for _, _, i in lst}) > 1:
                continue
            lst.sort()
            n, v, i = lst[0]
            refs = ", ".join(f"{f:08X}" for f in sorted(refby[v])[:3])
            if self.put(t, f"vt[{labels[v]}]::vf{i}", "weak", "vtable",
                        f"slot {i} of the {n}-slot table {v:#x} built in {refs}"
                        + (f"; in {len(lst) - 1} more tables" if len(lst) > 1 else "")):
                named += 1
        self.stats["vtable"] = named
        print(f"[sym] generic vtables labelled {len(labels)}, slots named {named}", file=sys.stderr)

    # -- weak: translation-unit locality
    def name_by_locality(self):
        """The linker keeps one object file's functions together. An unnamed function whose
        nearest keyed neighbours on both sides share a source file or class gets that key.
        Leave-one-out precision of this rule on the keyed functions was about 97%."""
        key = tu_key
        keyed = [(fa, key(self.names[fa])) for fa in self.starts if fa in self.names]
        keyed = [(fa, k) for fa, k in keyed if k]
        addrs = [fa for fa, _ in keyed]
        n = 0
        for fa in self.starts:
            if fa in self.names:
                continue
            i = bisect.bisect_left(addrs, fa)
            if 0 < i < len(addrs) and keyed[i - 1][1] == keyed[i][1]:
                k = keyed[i - 1][1]
                self.put(fa, f"{k}:sub_{fa:08X}", "weak", "near",
                         f"between {addrs[i - 1]:08X} ({self.names[addrs[i - 1]]['name']}) and "
                         f"{addrs[i]:08X} ({self.names[addrs[i]]['name']}), same file/class")
                n += 1
        self.stats["near"] = n
        print(f"[sym] locality names {n}", file=sys.stderr)

    # -- weak: call-graph propagation
    def propagate(self, rounds=3):
        base = lambda n: re.sub(r"(_wrapper\d*|_callee\d*|_caller|_fnptr)+$", "", re.sub(r"~\d+$", "", n))
        for r in range(rounds):
            new = {}
            for fa in self.starts:
                if fa in self.names:
                    continue
                calls = self.calls.get(fa, ())
                n = self.ninsn.get(fa, 0)
                named = [c for c in calls if c in self.names]
                # thin wrapper: small body, one callee
                if len(calls) == 1 and named and n <= 24:
                    c = named[0]
                    nm = self.names[c]["name"]
                    new[fa] = (base(nm) + ("_wrapper" if r == 0 else f"_wrapper{r + 1}"),
                               f"{n}-instruction wrapper around {c:08X} ({nm})")
                    continue
                # few imports only
                imps = [c for c in named if self.names[c]["source"] == "import"]
                if imps and len(imps) == len(calls) and len(imps) <= 3:
                    nms = sorted({self.names[c]["name"] for c in imps})
                    new[fa] = ("uses:" + "+".join(nms),
                               f"only calls import stubs {', '.join(nms)}")
                    continue
                # one named callee among a few
                strong_named = [c for c in named if self.names[c]["confidence"] != "weak"]
                if len(strong_named) == 1 and len(calls) <= 3 and n <= 64:
                    c = strong_named[0]
                    nm = self.names[c]["name"]
                    new[fa] = (base(nm) + "_caller",
                               f"{n}-instruction function whose only named callee of {len(calls)} is {c:08X} ({nm})")
                    continue
                # sole caller is named
                cs = self.callers.get(fa, ())
                if len(cs) == 1:
                    (c,) = cs
                    if c in self.names and self.names[c]["confidence"] != "weak":
                        nm = self.names[c]["name"]
                        new[fa] = (base(nm) + ("_callee" if r == 0 else f"_callee{r + 1}"),
                                   f"only caller is {c:08X} ({nm})")
                        continue
                # most specific named callee (called from at most 50 functions)
                spec = [(len(self.callers.get(c, ())), c) for c in named
                        if self.names[c]["confidence"] != "weak" and len(self.callers.get(c, ())) <= 50]
                if spec:
                    k, c = min(spec)
                    nm = self.names[c]["name"]
                    new[fa] = (base(nm) + "_caller",
                               f"calls {c:08X} ({nm}), which has only {k} callers")
                    continue
            for fa in self.starts:
                if fa in self.names or fa in new or self.callers.get(fa):
                    continue
                refs = self.fnptr_refs.get(fa, ())
                if len(refs) == 1:
                    (c,) = refs
                    if c in self.names and self.names[c]["confidence"] != "weak":
                        nm = self.names[c]["name"]
                        new[fa] = (base(nm) + "_fnptr",
                                   f"no direct callers; its descriptor address is only taken in {c:08X} ({nm})")
            for fa, (nm, ev) in new.items():
                self.put(fa, nm, "weak", "propagated", ev)
                self.stats["propagated"] += 1
            if not new:
                break

    def dedupe(self):
        seen = collections.Counter(v["name"] for v in self.names.values())
        idx = collections.Counter()
        for fa in sorted(self.names):
            v = self.names[fa]
            if seen[v["name"]] > 1 and v["source"] != "import":
                idx[v["name"]] += 1
                v["name"] = f"{v['name']}~{idx[v['name']]}"

    def build(self):
        self.scan_code()
        self.merge_fragments()
        self.scan_code()
        self.name_helpers()
        self.name_imports()
        self.name_native_tables()
        self.name_rtti()
        self.name_syscalls(small_only=True)
        self.name_strings()
        self.name_syscalls(small_only=False)
        self.name_ue3_classes()
        self.name_ue3_methods()
        self.name_events()
        self.name_by_locality()
        self.name_generic_vtables()
        self.propagate()
        self.dedupe()
        conf = collections.Counter(v["confidence"] for v in self.names.values())
        src = collections.Counter(v["source"] for v in self.names.values())
        total = len(self.starts)
        print(f"[sym] named {len(self.names)}/{total} functions "
              f"({100.0 * len(self.names) / total:.1f}%): " +
              ", ".join(f"{k} {conf[k]}" for k in ("strong", "medium", "weak")), file=sys.stderr)
        print("[sym] by source: " + ", ".join(f"{k} {v}" for k, v in src.most_common()), file=sys.stderr)
        return {
            "format": 1,
            "elf_size": len(self.elf.d),
            "toc": f"{self.toc:#x}",
            "code": [f"{self.code_lo:#x}", f"{self.code_hi:#x}"],
            "functions": [f"{a:08X}" for a in self.starts],
            "names": {f"{a:08X}": v for a, v in sorted(self.names.items())},
            "prx": build_prx(DEF_GEN_PRX, DEF_OUT_PRX, self.nid_names),
            "stats": {"total": total, "named": len(self.names), "by_confidence": dict(conf),
                      "by_source": dict(src)},
        }


# --------------------------------------------------------------- symbolizer

class Symbols:
    def __init__(self, path, ai=True):
        if not os.path.exists(path):
            raise SystemExit(f"{path} missing: run 'symbolize.py build' first")
        j = json.load(open(path))
        self.starts = [int(a, 16) for a in j["functions"]]
        self.starts.sort()
        self.code_hi = int(j["code"][1], 16)
        self.names = {int(a, 16): v for a, v in j["names"].items()}
        self.prx = []    # (base, end, sorted starts)
        for m in j.get("prx", ()):
            st = sorted(int(x, 16) for x in m["functions"])
            self.prx.append((int(m["base"], 16), int(m["end"], 16), st))
            self.names.update({int(x, 16): v for x, v in m["names"].items()})
        if ai:
            self.merge_ai(os.path.join(os.path.dirname(os.path.abspath(path)), "ai_names.json"))

    def merge_ai(self, path):
        """Lowest tier: names two language models agreed on (scripts/ai_name.py). They fill
        unnamed functions and replace weak hints only, and always print as ai:<name>."""
        if not os.path.exists(path):
            return
        seen = collections.Counter()
        for a, v in sorted(json.load(open(path, encoding="utf-8")).get("names", {}).items()):
            fa = int(a, 16)
            cur = self.names.get(fa)
            if v.get("status") not in ("agreed", "confirmed") or not v.get("name"):
                continue
            if cur and cur["confidence"] in ("strong", "medium"):
                continue
            seen[v["name"]] += 1
            nm = "ai:" + v["name"] + (f"~{seen[v['name']]}" if seen[v["name"]] > 1 else "")
            self.names[fa] = {"name": nm, "confidence": "ai", "source": "ai",
                              "evidence": v.get("reason", ""), "hint": cur["name"] if cur else None}

    def func_of(self, a):
        """Function start for an EBOOT address (None outside the EBOOT code)."""
        i = bisect.bisect_right(self.starts, a) - 1
        if i < 0 or a >= self.code_hi:
            return None
        return self.starts[i]

    def prx_func_of(self, a):
        """Function start for an address inside an LLE PRX module (None otherwise)."""
        for base, end, st in self.prx:
            if base <= a < end:
                i = bisect.bisect_right(st, a) - 1
                return st[i] if i >= 0 else None
        return None

    def any_func_of(self, a):
        fa = self.func_of(a)
        return fa if fa is not None else self.prx_func_of(a)

    def name_at(self, fa):
        v = self.names.get(fa)
        return v["name"] if v else None


TOKEN = re.compile(
    r"func_(?P<f>[0-9A-Fa-f]{8})(?P<o>\+0x[0-9A-Fa-f]+)?"
    r"|(?P<kw>\blr=|\blr |\baddr=|\baddr |\bcia=|\bpc=|\bpc |< )0x(?P<a>[0-9A-Fa-f]{8})\b")


def rewrite(line, sym, keep):
    def sub(m):
        if m.group("f"):
            fr = int(m.group("f"), 16)
            fa = sym.func_of(fr)          # a lifter fragment maps to its function
            if fa is None:
                fa = fr
            nm = sym.name_at(fa)
            if not nm:
                return m.group(0)
            off = fr - fa + (int(m.group("o")[1:], 16) if m.group("o") else 0)
            return nm + (f"+{off:#x}" if off or m.group("o") else "") + (f"[{fr:08X}]" if keep else "")
        a = int(m.group("a"), 16)
        kw = m.group("kw")
        if a == 0:
            return m.group(0)
        # lr and PROF chain links are return addresses: look up lr-4.
        ret = kw.startswith(("lr", "<"))
        fa = sym.any_func_of(a - 4 if ret else a)
        nm = sym.name_at(fa) if fa is not None else None
        if not nm:
            return m.group(0)
        return f"{kw}{nm}+{a - fa:#x}" + (f"[{a:08X}]" if keep else "")
    return TOKEN.sub(sub, line)


def coverage(paths, sym):
    """Unique hot addresses and sample-weighted share named, split by confidence."""
    pct_line = re.compile(r"\[PROF\]\s+([0-9.]+)%\s+(.*)")
    uniq = {}            # func addr -> weight
    hle_w = 0.0
    outside_w = 0.0
    prx_w = {}            # LLE PRX func -> weight
    total_w = 0.0
    for p in paths:
        for line in open(p, encoding="utf-8", errors="replace"):
            if "[PROF]" in line:
                m = pct_line.search(line)
                if not m:
                    continue
                w = float(m.group(1))
                body = m.group(2)
                total_w += w
                if body.startswith("HLE"):
                    hle_w += w
                    continue
                m2 = re.match(r"lr 0x([0-9A-Fa-f]{8})", body)
                if not m2:
                    continue
                a = int(m2.group(1), 16)
                fa = sym.func_of(a - 4)
                if fa is not None:
                    uniq[fa] = uniq.get(fa, 0.0) + w
                else:
                    outside_w += w
                    pf = sym.prx_func_of(a - 4)
                    if pf is not None:
                        prx_w[pf] = prx_w.get(pf, 0.0) + w
                for c in re.findall(r"< 0x([0-9A-Fa-f]{8})", body):
                    a = int(c, 16)
                    if a:
                        fa = sym.func_of(a - 4)
                        if fa is not None:
                            uniq.setdefault(fa, 0.0)
            elif "[GSTACK" in line:
                for f in re.findall(r"func_([0-9A-Fa-f]{8})", line):
                    fa = sym.func_of(int(f, 16))
                    uniq.setdefault(fa if fa is not None else int(f, 16), 0.0)
                m = re.search(r"\blr=0x([0-9A-Fa-f]{8})", line)
                if m and int(m.group(1), 16):
                    fa = sym.func_of(int(m.group(1), 16) - 4)
                    if fa is not None:
                        uniq.setdefault(fa, 0.0)
                    else:
                        pf = sym.prx_func_of(int(m.group(1), 16) - 4)
                        if pf is not None:
                            prx_w.setdefault(pf, 0.0)
    leaf = {fa for fa, w in uniq.items() if w > 0}
    lnamed = sum(1 for fa in leaf if fa in sym.names)
    lstrong = sum(1 for fa in leaf if sym.names.get(fa, {}).get("confidence") in ("strong", "medium"))
    by = collections.Counter()
    byw = collections.Counter()
    for fa, w in uniq.items():
        v = sym.names.get(fa)
        c = v["confidence"] if v else "none"
        by[c] += 1
        byw[c] += w
    n = len(uniq)
    wsum = sum(uniq.values())
    out = [f"hot functions: {n} unique (from [PROF] lr/chain and [GSTACK] frames)"]
    for c in ("strong", "medium", "weak", "ai", "none"):
        out.append(f"  {c:6s} {by[c]:5d} ({100.0 * by[c] / max(n, 1):5.1f}%)  "
                   f"sample weight {100.0 * byw[c] / max(wsum, 1e-9):5.1f}%")
    named = n - by["none"]
    out.append(f"  named: {named}/{n} unique ({100.0 * named / max(n, 1):.1f}%), "
               f"{100.0 * (wsum - byw['none']) / max(wsum, 1e-9):.1f}% of non-HLE PROF samples")
    out.append(f"  [PROF] leaf lr functions: {lnamed}/{len(leaf)} named "
               f"({lstrong} strong/medium)")
    out.append(f"  outside the EBOOT (LLE PRX etc., not in the denominator): "
               f"{100.0 * outside_w / max(total_w, 1e-9):.1f}% of PROF weight")
    if prx_w:
        pn = sum(1 for fa in prx_w if fa in sym.names and sym.names[fa]["source"] != "prx_local")
        ps = sum(1 for fa in prx_w if sym.names.get(fa, {}).get("confidence") == "strong")
        out.append(f"  LLE PRX functions hit: {pn}/{len(prx_w)} named beyond <mod>:sub_X ({ps} strong)")
    out.append(f"  HLE samples (not in the denominator): {100.0 * hle_w / max(total_w, 1e-9):.1f}% of PROF weight")
    return "\n".join(out)


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "build":
        ap = argparse.ArgumentParser(prog="symbolize.py build")
        ap.add_argument("--elf", default=DEF_ELF)
        ap.add_argument("--gen", default=DEF_GEN)
        ap.add_argument("--imports", default=DEF_IMPORTS)
        ap.add_argument("--out", default=DEF_OUT)
        a = ap.parse_args(sys.argv[2:])
        res = Builder(a.elf, a.gen, a.imports).build()
        os.makedirs(os.path.dirname(a.out), exist_ok=True)
        with open(a.out, "w") as f:
            json.dump(res, f, indent=0)
        print(f"[sym] wrote {os.path.relpath(a.out, ROOT)}", file=sys.stderr)
        return
    ap = argparse.ArgumentParser(prog="symbolize.py")
    ap.add_argument("logs", nargs="+")
    ap.add_argument("--symbols", default=DEF_OUT)
    ap.add_argument("--keep-addr", action="store_true", help="append [XXXXXXXX] after each name")
    ap.add_argument("--coverage", action="store_true", help="print hot-address coverage only")
    a = ap.parse_args()
    sym = Symbols(a.symbols)
    if a.coverage:
        print(coverage(a.logs, sym), file=sys.stderr)
        return
    out = sys.stdout
    try:
        for p in a.logs:
            with open(p, encoding="utf-8", errors="replace") as f:
                for line in f:
                    out.write(rewrite(line, sym, a.keep_addr))
        out.flush()
    except (BrokenPipeError, OSError):  # reader (head, less) closed the pipe
        try:
            sys.stdout = open(os.devnull, "w")
        except OSError:
            pass


if __name__ == "__main__":
    main()
