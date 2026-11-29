"""Annotated PPC disassembler for EBOOT.elf.
usage: dis_ppu.py ADDR [ADDR...]      disassemble whole function(s)
       dis_ppu.py -x ADDR             callers of ADDR (bl xrefs) + data refs (32-bit words == ADDR / OPD)
       dis_ppu.py -s TEXT             find string, print address + code refs (lis/addi pairs)
"""
import sys, json, struct, bisect, re
sys.path.insert(0, "scripts")
from symbolize import Elf
from capstone import Cs, CS_ARCH_PPC, CS_MODE_64, CS_MODE_BIG_ENDIAN

E = Elf("game/PS3_GAME/USRDIR/EBOOT.elf")
S = json.load(open("out/symbols/symbols.json"))
FUNCS = sorted(int(x, 16) for x in S["functions"])
NAMES = {int(k, 16): v["name"] for k, v in S["names"].items()}
TOC = int(S["toc"], 16)
CODE_END = int(S["code"][1], 16)
md = Cs(CS_ARCH_PPC, CS_MODE_64 | CS_MODE_BIG_ENDIAN)


def nm(a):
    i = bisect.bisect_right(FUNCS, a) - 1
    if i < 0:
        return hex(a)
    f = FUNCS[i]
    n = NAMES.get(f, "sub_%08X" % f)
    return n if a == f else "%s+0x%X" % (n, a - f)


def fend(f):
    i = bisect.bisect_right(FUNCS, f)
    return FUNCS[i] if i < len(FUNCS) else f + 0x400


def sx16(v):
    return v - 0x10000 if v & 0x8000 else v


def describe(v):
    s = E.cstr(v)
    if s:
        return '"%s"' % s[:70]
    if 0x10000 <= v < CODE_END and v in NAMES:
        return NAMES[v]
    w = E.u32(v)
    if w is not None and 0x10000 <= w < CODE_END and E.u32(v + 4) == TOC:
        return "OPD->" + nm(w)
    return None


def dis(f):
    end = fend(f)
    o = E.off(f)
    code = E.d[o:o + end - f]
    print("==== %08X %s (%d insns)" % (f, NAMES.get(f, ""), (end - f) // 4))
    hi = {}
    for i in range(0, len(code), 4):
        a = f + i
        w = struct.unpack_from(">I", code, i)[0]
        ins = list(md.disasm(code[i:i + 4], a))
        txt = ("%s %s" % (ins[0].mnemonic, ins[0].op_str)) if ins else ".word 0x%08X" % w
        op = w >> 26
        note = ""
        rt, ra, imm = (w >> 21) & 31, (w >> 16) & 31, w & 0xFFFF
        if op == 15:  # addis
            hi[rt] = ((hi.get(ra, 0) if ra else 0) + (imm << 16)) & 0xFFFFFFFF if ra == 0 else None
            if ra == 2:
                hi[rt] = (TOC + (sx16(imm) << 16)) & 0xFFFFFFFF
        elif op in (14, 12, 13) and ra in hi and hi[ra] is not None:  # addi/addic
            v = (hi[ra] + sx16(imm)) & 0xFFFFFFFF
            d = describe(v)
            note = "0x%X %s" % (v, d or "")
            hi[rt] = v
        elif op in (32, 58, 34, 40, 36, 38, 44, 48, 50, 54, 62) and ra in hi and hi[ra] is not None:
            v = (hi[ra] + sx16(imm & (0xFFFC if op in (58, 62) else 0xFFFF))) & 0xFFFFFFFF
            d = describe(v)
            note = "[0x%X] %s" % (v, d or "")
        elif op in (32, 58) and ra == 2:
            v = (TOC + sx16(imm & (0xFFFC if op == 58 else 0xFFFF))) & 0xFFFFFFFF
            p = E.u32(v + (4 if op == 58 else 0))
            if p is not None:
                note = "toc[0x%X]=0x%X %s" % (v, p, describe(p) or "")
        elif op == 18:
            t = w & 0x3FFFFFC
            if t & 0x2000000:
                t -= 0x4000000
            t = (t if w & 2 else a + t) & 0xFFFFFFFF
            note = nm(t)
        elif op == 16:
            t = sx16(w & 0xFFFC)
            note = "-> %08X" % ((a + t) & 0xFFFFFFFF)
        if op == 14 and ra == 0:
            hi[rt] = sx16(imm) & 0xFFFFFFFF
        elif op == 24 and rt in hi and hi[rt] is not None and ra == rt:  # ori
            hi[ra] = hi[rt] | imm
        print("  %08X: %-40s %s" % (a, txt, ("; " + note) if note else ""))


def xrefs(t):
    lo, hi_ = int(S["code"][0], 16), CODE_END
    d = E.d
    o0 = E.off(lo)
    for i in range(0, hi_ - lo, 4):
        w = struct.unpack_from(">I", d, o0 + i)[0]
        if w >> 26 == 18 and (w & 1):
            tt = w & 0x3FFFFFC
            if tt & 0x2000000:
                tt -= 0x4000000
            if ((lo + i + tt) & 0xFFFFFFFF) == t:
                print("  bl  from %08X %s" % (lo + i, nm(lo + i)))
    pat = struct.pack(">I", t)
    for m in re.finditer(re.escape(pat), d):
        if m.start() % 4:
            continue
        # file offset -> va
        for va, off, fsz, _ in E.segs:
            if off <= m.start() < off + fsz:
                print("  word at %08X" % (va + m.start() - off))


def findstr(s):
    for m in re.finditer(re.escape(s.encode()), E.d):
        for va, off, fsz, _ in E.segs:
            if off <= m.start() < off + fsz:
                a = va + m.start() - off
                st = a
                while E.d[m.start() - (a - st) - 1] != 0:
                    st -= 1
                print("string at %08X (starts %08X): %s" % (a, st, E.cstr(st)))


def strrefs(t):
    """lis rX,ha ; ... addi/addic/ori rY,rX,lo (within 24 insns) producing t."""
    lo = int(S["code"][0], 16)
    o0 = E.off(lo)
    d = E.d
    n = (CODE_END - lo) // 4
    ws = struct.unpack_from(">%dI" % n, d, o0)
    for i, w in enumerate(ws):
        if w >> 26 == 15 and ((w >> 16) & 31) == 0:
            rt = (w >> 21) & 31
            hiv = (w & 0xFFFF) << 16
            for j in range(i + 1, min(n, i + 24)):
                w2 = ws[j]
                op = w2 >> 26
                if op in (12, 13, 14, 32, 34, 36, 38, 40, 44, 48, 50, 58) and ((w2 >> 16) & 31) == rt:
                    if ((hiv + sx16(w2 & 0xFFFF)) & 0xFFFFFFFF) == t:
                        a = lo + j * 4
                        print("  ref %08X %s" % (a, nm(a)))


if __name__ == "__main__":
    a = sys.argv[1:]
    if a[0] == "-x":
        for x in a[1:]:
            print("xrefs %s:" % x); xrefs(int(x, 16))
    elif a[0] == "-r":
        for x in a[1:]:
            print("refs %s:" % x); strrefs(int(x, 16))
    elif a[0] == "-s":
        findstr(a[1])
    else:
        for x in a:
            dis(int(x, 16))

