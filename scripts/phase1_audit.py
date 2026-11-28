"""Phase 1 audit: run ps3recomp's loader, import and SPU-image tools on the decrypted
EBOOT.elf and write a short Markdown report.

    .venv/Scripts/python scripts/phase1_audit.py game/PS3_GAME/USRDIR/EBOOT.elf

Output goes to out/phase1/ (ignored by git). ps3recomp is the submodule at external/ps3recomp.
"""
import collections
import json
import os
import struct
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "external", "ps3recomp", "tools")
OUT = os.path.join(ROOT, "out", "phase1")

# Modules the engine needs for real (HLE must work, not just return CELL_OK).
CORE = {"cellGcmSys", "cellSpurs", "cellFs", "cellPad", "cellAudio", "cellVdec", "cellAdec",
        "cellAtrac", "sysPrxForUser", "cellSysutil", "cellSysmodule", "cellResc", "cellVideoOut",
        "cellSync", "cellSync2", "cellGame", "cellSaveData", "cellRtc", "cellPamf", "cellDmux",
        "cellSpursJq", "cellFiber", "libmixer", "cellL10n", "cellFont", "cellFontFT",
        "sys_fs", "sys_io"}   # sys_fs = cellFs*, sys_io = cellPad*
# Online / PSN / Uplay plumbing: clean offline answers so boot never waits on them.
ONLINE_PREFIX = ("sceNp", "cellNetCtl", "cellHttp", "cellSsl", "sys_net", "cellNetAoi",
                 "cellVoice", "cellSysutilAvc", "sceNpTrophy", "cellRudp")


def run(*args, ok_fail=False):
    print("+", " ".join(args))
    r = subprocess.run([sys.executable, *args], cwd=TOOLS, capture_output=True, text=True)
    if r.returncode and not ok_fail:
        print(r.stdout[-3000:], r.stderr[-3000:])
        sys.exit(f"failed: {args[0]}")
    return r.stdout


def name_db():
    sys.path.insert(0, TOOLS)
    from nid_database import get_default_db
    return get_default_db()


def main():
    elf = os.path.abspath(sys.argv[1])
    with open(elf, "rb") as f:
        head = f.read(64)
    if head[:4] != b"\x7fELF":
        sys.exit("not an ELF: decrypt EBOOT.BIN first (still SCE/SELF)")
    if head[4] != 2 or head[5] != 2 or struct.unpack(">H", head[18:20])[0] != 21:
        sys.exit("expected ELF64 big-endian PowerPC64 (EM_PPC64=21)")
    os.makedirs(OUT, exist_ok=True)
    name = os.path.splitext(os.path.basename(elf))[0]

    run("ppu_loader.py", elf, "-o", OUT)
    run("gen_imports.py", elf, "-o", os.path.join(OUT, name + ".hle_imports.json"))
    spu_dir = os.path.join(OUT, "spu_images")
    spu_log = run("extract_spu_images.py", elf, "-o", spu_dir, ok_fail=True)   # exits 1 when it finds none

    loader = json.load(open(os.path.join(OUT, name + ".loader.json")))
    image = json.load(open(os.path.join(OUT, name + ".image.json")))
    imports = json.load(open(os.path.join(OUT, name + ".imports.json")))
    db = name_db()

    by_lib = collections.defaultdict(list)
    for i in imports:
        by_lib[i["library"]].append(int(i["nid"], 16))

    def group(lib):
        if lib.startswith(ONLINE_PREFIX):
            return "online"
        return "core" if lib in CORE else "other"

    implemented = 0
    lines = ["# Phase 1 audit: " + name, ""]
    lines += ["## Loader", "", "| field | value |", "|---|---|"]
    for k in ("entry_opd", "entry_code", "entry_toc", "module_toc", "opd_base", "opd_size",
              "opd_count", "function_count", "load_segments"):
        lines.append(f"| {k} | {loader.get(k)} |")
    lines += ["", "## PT_LOAD segments", "", "| vaddr | filesz | memsz | flags | offset |", "|---|---|---|---|---|"]
    for s in image:
        lines.append(f"| {s['vaddr']} | {s['filesz']} | {s['memsz']} | {s['flags']} | {s['file_offset']} |")

    for title, key in (("Core engine modules", "core"), ("Online / PSN modules (offline stubs)", "online"),
                       ("Other modules", "other")):
        libs = sorted(l for l in by_lib if group(l) == key)
        lines += ["", f"## {title}", "", "| module | imports | named | functions |", "|---|---|---|---|"]
        for lib in libs:
            names = []
            known = 0
            for nid in sorted(set(by_lib[lib])):
                hit = db.lookup_nid(nid)
                if hit:
                    known += 1
                names.append(hit[1] if hit else hex(nid))
            implemented += known
            lines.append(f"| {lib} | {len(set(by_lib[lib]))} | {known} | {', '.join(names)} |")

    spus = sorted(os.listdir(spu_dir)) if os.path.isdir(spu_dir) else []
    lines += ["", "## Embedded SPU images", "", f"{len(spus)} SPU ELF image(s) in the EBOOT "
              "(a floor: SPURS jobs can also come from data files).", ""]
    lines += [f"- {s} ({os.path.getsize(os.path.join(spu_dir, s))} bytes)" for s in spus]
    lines += ["", "```", spu_log.strip()[-2000:], "```"]
    lines.insert(2, f"Imports: {len(imports)} stubs, {len({i['nid'] for i in imports})} unique NIDs, "
                    f"{len(by_lib)} modules, {implemented} named by the NID database.\n")

    report = os.path.join(OUT, "phase1_audit.md")
    with open(report, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("report:", report)


if __name__ == "__main__":
    main()
