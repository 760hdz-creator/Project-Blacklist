"""Lift EBOOT.elf into src/gen/ppu (generated, never hand-edited, ignored by git).

    .venv/Scripts/python scripts/lift.py [game/PS3_GAME/USRDIR/EBOOT.elf]

Steps (all upstream ps3recomp tools, unmodified):
  1. ppu_loader.py   -> out/lift/EBOOT.{functions,image,loader,imports}.json
  2. ppu_lifter.py   -> src/gen/ppu/ppu_recomp.h + chunks; --hle-stubs routes every
                        firmware import trampoline to ps3_hle_call(nid)
  3. gen_hle_nids.py -> src/gen/ppu/ppu_hle_nids.cpp (NID -> HLE handler table)
"""
import json
import os
import shutil
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "external", "ps3recomp", "tools")
OUT = os.path.join(ROOT, "out", "lift")
GEN = os.path.join(ROOT, "src", "gen", "ppu")

# End of the last executable section of BLUS31025 v01.00 EBOOT.elf. Branch targets
# past it are .rodata, not code (stops data in the R-X segment becoming functions).
CODE_END = "0x19d7198"
# Fixed cut by guest code bytes: a relift that changes one function rewrites one file.
CHUNKS = "96"


def run(*args):
    t = time.time()
    print("+", " ".join(os.path.basename(a) if os.path.isabs(a) else a for a in args), flush=True)
    subprocess.run([sys.executable, *args], cwd=TOOLS, check=True)
    print(f"  done in {time.time() - t:.0f}s", flush=True)


def main():
    elf = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else
                          os.path.join(ROOT, "game", "PS3_GAME", "USRDIR", "EBOOT.elf"))
    with open(elf, "rb") as f:
        if f.read(4) != b"\x7fELF":
            sys.exit(f"{elf}: not a decrypted ELF")
    os.makedirs(OUT, exist_ok=True)
    if os.path.isdir(GEN):
        shutil.rmtree(GEN)   # generated tree: replaced as a unit
    os.makedirs(GEN)

    run("ppu_loader.py", elf, "-o", OUT)
    run("ppu_lifter.py", elf,
        "--functions", os.path.join(OUT, "EBOOT.functions.json"),
        "--hle-stubs", os.path.join(OUT, "EBOOT.imports.json"),
        "--code-end", CODE_END, "--chunks", CHUNKS,
        "--output", GEN)
    run("gen_hle_nids.py", "--all", "--out", os.path.join(GEN, "ppu_hle_nids.cpp"))

    files = os.listdir(GEN)
    size = sum(os.path.getsize(os.path.join(GEN, f)) for f in files)
    loader = json.load(open(os.path.join(OUT, "EBOOT.loader.json")))
    print(f"src/gen/ppu: {len(files)} files, {size / 2**20:.0f} MiB, "
          f"{loader['function_count']} functions, TOC {loader['module_toc']}")


if __name__ == "__main__":
    main()
