#!/usr/bin/env python3
"""Self-test for frame_inspect.py on synthetic RSX_DRAW_CSV rows (no game data).

Run: python scripts/test_frame_inspect.py   (exit 0 = all pass)
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import frame_inspect as fi  # noqa: E402

HEADER = ("draw,frame,outcome,surf,prim,verts,source_verts,decoded_hash,pso_key,regs_hash,vp_hash,const_hash,"
          "blend,dtest,dwrite,dfunc,cull,cullface,frontface,cmask,vpx,vpy,vpw,vph,sclx,scly,sclz,trnx,trny,trnz,"
          "clipw,cliph,zeta_off,zeta_pitch,zeta_loc,seen_vtex,seen_vtxfmt,seen_freqdiv,"
          + ",".join(f"attr{i}_hash" for i in range(16)) + ",active_attr_mask,used_attr_mask,tex")


def row(gid, frame=100, outcome="execute", dtest=0, dwrite=0, cmask="0x01010101", clipw=1137, cliph=640,
        zeta=0x0EDB0000, zpitch=5120, tail=""):
    cols = [str(gid), str(frame), outcome, "0x0", "5", "4", "4", "0" * 16, "%016x" % (0xAB00 + gid), "0" * 16,
            "0" * 16, "0" * 16, "0", str(dtest), str(dwrite), "0x203", "0", "0x405", "0x901", cmask,
            "0", "0", "1280", "720", "1", "1", "1", "0", "0", "0", str(clipw), str(cliph),
            "0x%X" % zeta, str(zpitch), "0", "0", "0", "0"] + ["0" * 16] * 16 + ["0x0001", "0x0001", tail]
    return ",".join(cols)


def mrt(a, b, c, d, fmt=8, ct="0x1F", pitch=49152):
    return f"A=0:{a:X}/{pitch} fmt={fmt} rt=1 ct={ct} B=0:{b:X} C=0:{c:X} D=0:{d:X} "


def run(lines, frame=100):
    with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False) as fh:
        fh.write(HEADER + "\n" + "\n".join(lines) + "\n")
        path = fh.name
    try:
        draws, markers = fi.load_csv(path)
        return fi.analyse(draws, markers, frame)
    finally:
        os.unlink(path)


def kinds(findings, kind):
    return [f for f in findings if f.kind == kind]


FAILS = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        FAILS.append(name)


# 1. G-buffer RGBA8 MRT pass, then a lighting pass into a neighbouring F16 target
#    of the same wide buffer that samples plane A as Y16_X16_FLOAT (0xBF): one FMT,
#    and the F16 target must NOT be taken as the producer of its neighbours.
G = (0x0CFB2400, 0x0CFB4C00, 0x0CFB7400, 0x0CFB8800)
lines = [
    "#clear,100,0xCFB2400,mask=0xF0,scissor=0/0,cmask=0x01010101,argb=0x00007BD0",
    row(1, dtest=1, dwrite=1, tail=mrt(*G)),
    row(2, tail="0:0:CFB2400:BF:1137x640 1:0:CFB4C00:A5:1137x640 " + mrt(0x0CFB0000, 0x0CFB0000, 0x0CFB0000, 0x0CFB0000, fmt=11, ct="0x1")),
    row(3, tail="0:0:CFB4C00:A5:1137x640 " + mrt(0x0CFB0000, 0x0CFB0000, 0x0CFB0000, 0x0CFB0000, fmt=11, ct="0x1")),
]
fd, fm, reads, fnd, sw, sr = run(lines)
fmt = kinds(fnd, "FMT")
check("Y16X16_FLOAT read of RGBA8 plane flagged once", len(fmt) == 1 and fmt[0].draw == 2 and "Y16_X16_FLOAT" in fmt[0].text)
check("neighbour planes resolve to the MRT draw, not the F16 target",
      all(p is not None and p.who == "d1" for d, t, p, h in reads if t.off in G))

# 2. Depth feedback: a draw that tests+writes zeta and samples it as DEPTH24 -> LOOP.
fd, fm, reads, fnd, *_ = run([
    row(1, dtest=1, dwrite=1, cmask="0x0", tail=mrt(0x100000, 0x100000, 0x100000, 0x100000, ct="0x0")),
    row(2, dtest=1, dwrite=1, cmask="0x0", tail="0:0:EDB0000:90:1280x720 " + mrt(0x100000, 0x100000, 0x100000, 0x100000, ct="0x0")),
])
check("depth feedback is a LOOP", any(f.kind == "LOOP" and f.draw == 2 for f in fnd))
check("depth read as DEPTH24 is not ZFMT", not kinds(fnd, "ZFMT"))

# 3. dwrite without dtest writes nothing (backend rule), so no producer.
fd, fm, reads, fnd, *_ = run([
    row(1, dtest=0, dwrite=1, cmask="0x0", tail=mrt(0x100000, 0x100000, 0x100000, 0x100000, ct="0x0")),
    row(2, tail="0:0:EDB0000:A5:1280x720 " + mrt(0x200000, 0x200000, 0x200000, 0x200000, ct="0x1")),
])
check("dwrite=1 dtest=0 is not a depth producer", reads[0][2] is None)

# 4. Dropped draws are not producers; failed blits carry no format.
fd, fm, reads, fnd, *_ = run([
    row(1, outcome="drop_pso", tail=mrt(0x300000, 0x300000, 0x300000, 0x300000, fmt=11, ct="0x1", pitch=1024)),
    "#blit,100,0:0x300000/1024,0:0x400000/1024,128x128,gpu=-5",
    row(2, tail="0:0:300000:A5:128x128 1:0:400000:A5:128x128 " + mrt(0x500000, 0x500000, 0x500000, 0x500000, ct="0x1", pitch=1024)),
])
check("dropped draw is not a producer", reads[0][2] is None)
check("failed blit gives no FMT", not kinds(fnd, "FMT") and reads[1][2] is not None and reads[1][2].sfmt is None)

# 5. Format table: HILO8 is 0x8C, COMPRESSED_HILO8 0x98; LN/UN bits stripped.
check("HILO8 = 0x8C", fi.tex_fmt_info(0x8C)[0] == "HILO8" and fi.tex_fmt_info(0xAC)[0] == "HILO8|LN")
check("0xBF = Y16_X16_FLOAT|LN", fi.tex_fmt_info(0xBF)[0] == "Y16_X16_FLOAT|LN")

# 6. STALE: a target written only in an earlier frame and read before any write now.
fd, fm, reads, fnd, *_ = run([
    row(1, frame=99, tail=mrt(0x600000, 0x600000, 0x600000, 0x600000, ct="0x1", pitch=4096)),
    row(2, frame=100, tail="0:0:600000:85:1024x1 " + mrt(0x700000, 0x700000, 0x700000, 0x700000, ct="0x1", pitch=4096)),
])
check("previous-frame target read is STALE", len(kinds(fnd, "STALE")) == 1)

print(f"\n{len(FAILS)} failed" if FAILS else "\nall passed")
sys.exit(1 if FAILS else 0)
