"""Lift SPU programs the upstream pipeline cannot take, into src/gen/spujob.

    .venv/Scripts/python scripts/lift_spujob.py [EBOOT.elf]

Two kinds, both registered with the runtime's workload registry:

1. Raw SPURS job binaries (JOBS). A job binary is not an SPU ELF, so the ELF scan
   in scripts/lift_spu.py never finds it. The runtime loads a job binary at LS 0,
   enters it at LS 0 (runtime/spu/spurs_job.c), and finds the lifted code by the
   FNV-1a-64 of the raw sizeBinary bytes (spu_workload_dispatch_job). Add one with
   the EA and size from a "[cellSpurs] job[n] ... eaBinary=... size=..." line, or
   from a SPU_DUMP_MISS file name (spujob_<fp>_<size>.bin).

2. SPURS policy modules inside firmware PRXs (PMS), e.g. the JobQueue module of
   libspurs_jq: loaded and entered at LS 0xA00, found by the FNV-1a-64 of the module.

3. Embedded SPU ELFs with more than one executable PT_LOAD (MULTI_PT_LOAD), which
   upstream rejects. Offset, size, fingerprint and image id come from
   src/gen/spu/inventory.json, so run scripts/lift_spu.py first. All PT_LOADs are
   laid out into one flat LS image (BSS and gaps zero), lifted at the lowest vaddr
   with the ELF entry, and registered under the ELF's own fingerprint.

Each image: wrap as a one-segment SPU ELF (upstream wrap_spu_elf), lift with
spu_lifter --auto-functions through scripts/spu_lifter_wrap.py.
Output (generated, not in git): src/gen/spujob/<name>/spu_recomp.{c,h},
src/gen/spujob/spujob_register.c, src/gen/spujob/sources.cmake.
"""
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "external", "ps3recomp", "tools")
GEN = os.path.join(ROOT, "src", "gen", "spujob")
# Generated into WORK, then swapped in whole: a build that runs meanwhile never sees a
# half-written tree (session B's fb_run50 build linked one, 2026-11-28).
WORK = GEN + ".new"
INVENTORY = os.path.join(ROOT, "src", "gen", "spu", "inventory.json")
LIFTER = os.path.join(ROOT, "scripts", "spu_lifter_wrap.py")
sys.path.insert(0, TOOLS)
from wrap_spu_elf import wrap  # noqa: E402

# (guest EA of the job binary, sizeBinary in bytes, fingerprint seen at run time)
JOBS = [
    (0x01E6A880, 21216, 0x103A738E23E89EB5),   # chain 0x112C6700 job (JOBCRT Ver14)
]

# Job binaries that are not in the EBOOT (streamed from game data at run time): captured
# with SPU_DUMP_MISS=<dir> (spujob_<fp>_<size>.bin) and kept in tools/spujobs/ (game-derived,
# ignored by git). (file name in tools/spujobs, fingerprint)
JOB_FILES = [
    ("spujob_343F840C4887F4E4_70688.bin", 0x343F840C4887F4E4),   # chain 1 job from gameplay start (not in EBOOT)
    ("spujob_A525A4C0774FE89D_14656.bin", 0xA525A4C0774FE89D),   # job 0x117E5D80 at gameplay start (not in EBOOT)
]

# SPURS policy modules carried inside firmware PRXs (tools/prx/<module>.prx, decrypted,
# not committed): (module, offset in the PRX's address space, size, fingerprint, lift size).
# The runtime loads a policy module at LS 0xA00 and enters it there
# (runtime/spu/spurs_policy.c), and finds it by the FNV-1a-64 of its `size` bytes.
# A module may DMA more of itself from wklCurrentAddr + size; `lift size` covers that
# too, so functions that run across the first part's end are lifted whole. (With only
# the first 16 KB lifted, the JobQueue function at LS 0x4994 ended at 0x4A00 without a
# successor, returned with a stale pc and the drain re-entered 0x49C8 forever on the
# lane that had just fetched a job.)
PMS = [
    # JobQueue policy module (AddWorkload pm=0x48107200). LS 0xA00..0x6600: both parts
    # (second part DMA'd from 0x4810B200 to LS 0x4A00). The init code at LS 0x8000..0x8490
    # stays interpreted: job binaries are loaded over it at LS 0x7C00.
    ("libspurs_jq", 0x7200, 16384, 0x176499270D9C012A, 0x5C00),
]
PM_LS = 0xA00

# Extra lifter options per generated image name. EMPTY on purpose: splitting functions
# (--extra-funcs, --return-entries) turns straight-line fall-through into a nested host
# call, and a loop that crosses a split nests once per pass. fb_run52 (PM split at 0x502C,
# --return-entries on PM and overlays) halted an SPU lane after 2000 levels ("[spu-depth]
# ... lifted call recursion", loop 0x5000 -> 0x231C -> 0x5A50 -> job -> 0x5000) and the
# job queue stalled the game at frame 11968. Interpreter fallbacks at a few entries are
# cheaper than that; only add a split for a target proven not to sit inside a loop.
EXTRA_LIFT_ARGS = {}

# 4. JobQueue job binaries (OVERLAYS). The JobQueue policy module loads each job's
# binary itself, by DMA to LS 0x7C00, and branches into it, so neither the job
# dispatcher (spurs_job.c, LS 0) nor the module's own image covers it: it ran in the
# SPU interpreter. Lifted at the load address and registered with
# spu_overlay_register_verified_region: a GET from the source EA into LS load_lsa
# makes it resident, and the first dispatch into it compares the bytes once.
# (guest EA, size, load LSA, fingerprint)
OVERLAYS = [
    # Every "bin2" JOBCRT Ver14 binary in the EBOOT (marker "bin2" at +0x20, "JOBCRT Ver14"
    # at +0x30, sizeBinary at +0x40); 0x01E7AE00 is the one fetched in run14.
    (0x01E4F780, 0x178F0, 0x7C00, 0x2CA33447559DFF00),
    (0x01E67200, 0x34D0, 0x7C00, 0x057798D61FBD8E01),
    (0x01E6FC80, 0xB040, 0x7C00, 0xC58E2F2C3CEEF9A1),
    (0x01E7AE00, 0x7E40, 0x7C00, 0xEA6CB0CF5B05F21A),
    (0x01E9CF80, 0x1FC0, 0x7C00, 0x8273A262B14CCDA4),
    (0x01E9F080, 0x146C0, 0x7C00, 0x55A53073E9FA8C94),
    # JOBCRT Ver14 binaries WITHOUT the "bin2" tag (a5 padding at +0x20, sizeBinary still at
    # +0x40); the first scan missed them. 0x01E25080 is the only job on render-submit tid 11's
    # Port2Sync port (fb_run149: ~53% of tid 11 waiting on it, interpreted).
    (0x01E25080, 0x15080, 0x7C00, 0xD633D2CE11297492),
    (0x01E3A880, 0x3720, 0x7C00, 0xDC946954D62BEBEE),
    (0x01E3E200, 0x111C0, 0x7C00, 0xFAD5965AD2279754),
    (0x01E6A880, 0x50B0, 0x7C00, 0x059A72B4D85B8285),
]

# 5. Task code overlays streamed from game data (OVERLAY_FILES). A SPURS task GETs code
# into its own BSS from a heap buffer whose EA changes from run to run, so residency is
# matched by the first 16 bytes of the transfer (spu_overlay_register_verified_sig, a
# CMakeLists patch of spu_channels.c) and the lifted bytes are compared once at the first
# dispatch, as for OVERLAYS. Captured with BLACKLIST_DIAG_GETLOG=<image id> +
# BLACKLIST_DIAG_GETDUMP=<dir> (the getdump_*.bin pieces concatenated in LSA order) and
# kept in tools/spujobs/ (game-derived, ignored by git).
# (file name in tools/spujobs, load LSA, fingerprint)
OVERLAY_FILES = [
    # MultiStream MP3 decoder of task image 380561317 (spu_6aee7a56...): 5 contiguous GETs
    # into LS 0x5E00 (0x4000 x 4 + 0x380, ft_run7 with GETLOG min_lsa 0x3000); ran
    # interpreted at up to 18.7M steps/s in the hitch seconds (ft_run5, hot pages
    # 0x8400-0x9C00 and 0xE800-0xEC00). The first try lifted only the 0x9E00.. part
    # (GETLOG's default min_lsa 0x8000 hid the 0x5E00 GET) and changed nothing (ft_run7).
    ("spuovl_3AAF264145BDE663_66432.bin", 0x5E00, 0x3AAF264145BDE663),
]

# sha256 prefixes of embedded SPU ELFs with 2 executable PT_LOADs (main text at
# 0x3000 plus a small one past the BSS). ed3d47861e41 (121252 B) is dispatched as
# a SPURS task once the job chains run.
MULTI_PT_LOAD = ["ed3d47861e41", "951e74634879", "2ec652f9b6f3", "18427e7f443c"]


def fnv1a64(b):
    h = 1469598103934665603
    for x in b:
        h = ((h ^ x) * 1099511628211) & 0xFFFFFFFFFFFFFFFF
    return h


def read_ea(elf, ea, size):
    phoff = struct.unpack(">Q", elf[0x20:0x28])[0]
    phnum = struct.unpack(">H", elf[0x38:0x3A])[0]
    for i in range(phnum):
        t, _f, off, va, _pa, fsz, _msz, _al = struct.unpack(
            ">IIQQQQQQ", elf[phoff + i * 56:phoff + (i + 1) * 56])
        if t == 1 and va <= ea and ea + size <= va + fsz:
            return elf[off + ea - va:off + ea - va + size]
    sys.exit(f"[lift_spujob] EA 0x{ea:08X}+{size} is not inside one PT_LOAD")


def flatten_spu_elf(b):
    """(flat LS bytes, base vaddr, entry) from every PT_LOAD of a 32-bit SPU ELF."""
    entry, phoff = struct.unpack(">II", b[0x18:0x20])
    phes, phn = struct.unpack(">HH", b[0x2A:0x2E])
    segs = []
    for i in range(phn):
        t, off, va, _pa, fsz, msz, _fl, _al = struct.unpack(">8I", b[phoff + i * phes:phoff + i * phes + 32])
        if t == 1:
            segs.append((va, b[off:off + fsz], msz))
    base = min(va for va, _, _ in segs)
    end = max(va + max(len(data), msz) for va, data, msz in segs)
    flat = bytearray(end - base)
    for va, data, _msz in segs:
        flat[va - base:va - base + len(data)] = data
    return bytes(flat), base, entry


def lift(name, code, base, entry):
    """Lift one flat image; return the path of its spu_recomp.c."""
    prefix = name + "_"
    out = os.path.join(WORK, name)
    os.makedirs(out)
    img = os.path.join(out, "image.elf")
    open(img, "wb").write(wrap(code, base=base, entry=entry))
    cmd = [sys.executable, LIFTER, img, "--auto-functions", img, "--base", hex(base),
           "--symbol-prefix", prefix, "-o", out, "--report", os.path.join(out, "lift.json")]
    cmd += EXTRA_LIFT_ARGS.get(name, [])
    print(f"[lift_spujob] LIFT {name} (base 0x{base:X}, entry 0x{entry:X}, {len(code)} bytes)")
    if subprocess.run(cmd, cwd=TOOLS).returncode:
        sys.exit(f"[lift_spujob] lift FAILED for {name}")
    for f in ("spu_recomp.h", "spu_recomp.c"):   # as build_spu_workloads debase_includes
        path = os.path.join(out, f)
        txt = open(path, encoding="utf-8", errors="ignore").read()
        txt = re.sub(r'#include "(?:\.\./)+runtime/spu/([^"]+)"', r'#include "\1"', txt)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(txt)
    sym = f"{prefix}spu_func_{entry:08X}"
    if sym not in open(os.path.join(out, "spu_recomp.h")).read():
        sys.exit(f"[lift_spujob] {name}: no entry function ({sym})")
    return os.path.join(out, "spu_recomp.c").replace("\\", "/")


def main():
    eboot = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else
                            os.path.join(ROOT, "game", "PS3_GAME", "USRDIR", "EBOOT.elf"))
    elf = open(eboot, "rb").read()
    if os.path.isdir(WORK):
        shutil.rmtree(WORK)
    os.makedirs(WORK)
    regs, srcs = [], []   # regs: (prefix, entry, image_id, [(fp, label)])

    for ea, size, want_fp in JOBS:
        code = read_ea(elf, ea, size)
        fp = fnv1a64(code)
        if fp != want_fp:
            sys.exit(f"[lift_spujob] 0x{ea:08X}: fingerprint 0x{fp:016X}, expected 0x{want_fp:016X}")
        name = f"spujob_{fp:016X}"
        srcs.append(lift(name, code, 0, 0))
        regs.append((name + "_", 0, 0x30000000 | (fp & 0x0FFFFFFF), [(fp, name)]))

    for fname, want_fp in JOB_FILES:
        path = os.path.join(ROOT, "tools", "spujobs", fname)
        if not os.path.isfile(path):
            print(f"[lift_spujob] SKIP {fname}: not in tools/spujobs (capture it with SPU_DUMP_MISS)")
            continue
        code = open(path, "rb").read()
        fp = fnv1a64(code)
        if fp != want_fp:
            sys.exit(f"[lift_spujob] {fname}: fingerprint 0x{fp:016X}, expected 0x{want_fp:016X}")
        name = f"spujob_{fp:016X}"
        srcs.append(lift(name, code, 0, 0))
        regs.append((name + "_", 0, 0x30000000 | (fp & 0x0FFFFFFF), [(fp, name)]))

    for module, off, size, want_fp, lift_size in PMS:
        prx = open(os.path.join(ROOT, "tools", "prx", module + ".prx"), "rb").read()
        code = read_ea(prx, off, lift_size)
        fp = fnv1a64(code[:size])
        if fp != want_fp:
            sys.exit(f"[lift_spujob] {module}+0x{off:X}: fingerprint 0x{fp:016X}, expected 0x{want_fp:016X}")
        name = f"spupm_{fp:016X}"
        srcs.append(lift(name, code, PM_LS, PM_LS))
        regs.append((name + "_", PM_LS, 0x31000000 | (fp & 0x00FFFFFF), [(fp, name)]))

    ovls = []   # (prefix, entry, image_id, ea, size, lsa, name, code)
    for ea, size, lsa, want_fp in OVERLAYS:
        code = read_ea(elf, ea, size)
        fp = fnv1a64(code)
        if want_fp is not None and fp != want_fp:
            sys.exit(f"[lift_spujob] overlay 0x{ea:08X}: fingerprint 0x{fp:016X}, expected 0x{want_fp:016X}")
        name = f"spuovl_{fp:016X}"
        srcs.append(lift(name, code, lsa, lsa))
        ovls.append((name + "_", lsa, 0x32000000 | (fp & 0x00FFFFFF), ea, size, lsa, name, code))

    for fname, lsa, want_fp in OVERLAY_FILES:
        path = os.path.join(ROOT, "tools", "spujobs", fname)
        if not os.path.isfile(path):
            print(f"[lift_spujob] SKIP {fname}: not in tools/spujobs (capture it with BLACKLIST_DIAG_GETDUMP)")
            continue
        code = open(path, "rb").read()
        fp = fnv1a64(code)
        if fp != want_fp:
            sys.exit(f"[lift_spujob] {fname}: fingerprint 0x{fp:016X}, expected 0x{want_fp:016X}")
        name = f"spuovl_{fp:016X}"
        srcs.append(lift(name, code, lsa, lsa))
        # ea None = matched by content signature (first 16 bytes), see OVERLAY_FILES.
        ovls.append((name + "_", lsa, 0x32000000 | (fp & 0x00FFFFFF), None, len(code), lsa, name, code))

    inv = {p["sha256"]: p for p in json.load(open(INVENTORY))["programs"]}
    for short in MULTI_PT_LOAD:
        hits = [p for sha, p in inv.items() if sha.startswith(short)]
        if len(hits) != 1:
            sys.exit(f"[lift_spujob] {short}: not exactly one inventory entry")
        p = hits[0]
        off = p["occurrences"][0]["offset"]
        b = elf[off:off + p["size"]]
        if hashlib.sha256(b).hexdigest() != p["sha256"]:
            sys.exit(f"[lift_spujob] {short}: sha256 mismatch at EBOOT offset 0x{off:X}")
        fp = int(p["fingerprint"], 16)
        if fnv1a64(b) != fp:
            sys.exit(f"[lift_spujob] {short}: fingerprint mismatch")
        code, base, entry = flatten_spu_elf(b)
        name = f"spuelf_{short}"
        srcs.append(lift(name, code, base, entry))
        regs.append((name + "_", entry, p["image_id"], [(fp, name)]))

    L = ["/* spujob_register.c -- GENERATED by scripts/lift_spujob.py. Do not edit. */",
         "#include <stdlib.h>", '#include "spu_workload.h"', '#include "spu_overlay_residency.h"', "",
         "extern void spu_begin_image(int image_id);",
         "extern int spu_overlay_register_verified_sig(const unsigned char sig[16], unsigned load_lsa,",
         "    unsigned span, int image_id, const spu_overlay_code_segment* code, unsigned count);"]
    for prefix, entry, _id, _fps in regs:
        L.append(f"extern void {prefix}spu_func_{entry:08X}(spu_context*);")
        L.append(f"extern void {prefix}spu_recomp_register(void);")
    for prefix, _entry, _id, _ea, _size, _lsa, name, code in ovls:
        L.append(f"extern void {prefix}spu_recomp_register(void);")
        # The exact bytes the overlay was lifted from (game code: generated, never committed).
        L.append(f"static const unsigned char {name}_bytes[{len(code)}] = {{")
        for i in range(0, len(code), 32):
            L.append("  " + ",".join(str(x) for x in code[i:i + 32]) + ",")
        L.append("};")
    L += ["", "__attribute__((constructor)) static void spujob_register_all(void)", "{",
          "    /* BLACKLIST_JQ_OVERLAY=0: leave JobQueue job binaries to the interpreter (A/B). */",
          '    const char* ovl_env = getenv("BLACKLIST_JQ_OVERLAY");',
          "    const int ovl_on = !(ovl_env && ovl_env[0] == '0');"]
    for prefix, _entry, image_id, ea, size, lsa, name, _code in ovls:
        L.append(f"    if (ovl_on) {{ spu_begin_image({image_id}); {prefix}spu_recomp_register();")
        L.append(f"    {{ const spu_overlay_code_segment seg = {{ 0x{lsa:X}u, {size}u, {name}_bytes }};")
        if ea is None:
            L.append(f"      spu_overlay_register_verified_sig({name}_bytes, 0x{lsa:X}u, {size}u, "
                     f"{image_id}, &seg, 1); }} }}")
        else:
            L.append(f"      spu_overlay_register_verified_region(0x{ea:08X}u, 0x{lsa:X}u, {size}u, "
                     f"{image_id}, &seg, 1); }} }}")
    for prefix, entry, image_id, fps in regs:
        L.append(f"    spu_begin_image({image_id}); {prefix}spu_recomp_register();")
        for fp, label in fps:
            L.append(f"    spu_workload_register_img(0x{fp:016X}ULL, {prefix}spu_func_{entry:08X}, "
                     f"{image_id}, \"{label}\");")
    L += ["    spu_begin_image(0);", "}", ""]
    open(os.path.join(WORK, "spujob_register.c"), "w").write("\n".join(L))
    srcs.append(os.path.join(WORK, "spujob_register.c").replace("\\", "/"))
    # sources.cmake names the final paths (the tree is moved from WORK to GEN below).
    work_fwd, gen_fwd = WORK.replace("\\", "/"), GEN.replace("\\", "/")
    srcs = [x.replace(work_fwd, gen_fwd, 1) for x in srcs]
    open(os.path.join(WORK, "sources.cmake"), "w").write(
        "set(SPUJOB_GENERATED_SOURCES\n" + "".join(f"  [==[{s}]==]\n" for s in srcs) + ")\n")
    if os.path.isdir(GEN):
        shutil.rmtree(GEN)
    os.replace(WORK, GEN)
    print(f"[lift_spujob] {len(regs)} image(s) + {len(ovls)} overlay(s) -> {GEN}")


if __name__ == "__main__":
    main()
