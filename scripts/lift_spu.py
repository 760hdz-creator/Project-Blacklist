"""Lift the EBOOT's embedded SPU programs into src/gen/spu (generated, not in git).

    .venv/Scripts/python scripts/lift_spu.py [EBOOT.elf]

Upstream tools/build_spu_workloads.py does the work (discovery, per-image lift,
fingerprint registration table with a startup constructor). Two differences from
the template's configure-time path:
  - --lifter scripts/spu_lifter_wrap.py: data words inside code ranges no longer
    reject an image (see that file);
  - --allow-partial: images upstream cannot lift yet (more than one executable
    PT_LOAD) are reported and skipped instead of failing the whole build.
The report is src/gen/spu/inventory.json.
"""
import json
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "external", "ps3recomp", "tools")
GEN = os.path.join(ROOT, "src", "gen", "spu")


def main():
    elf = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else
                          os.path.join(ROOT, "game", "PS3_GAME", "USRDIR", "EBOOT.elf"))
    if os.path.isdir(GEN):
        shutil.rmtree(GEN)
    os.makedirs(GEN)
    cmd = [sys.executable, os.path.join(TOOLS, "build_spu_workloads.py"),
           "--input", elf, "--lifted", GEN, "--out", os.path.join(GEN, "spu_workloads.c"),
           "--constructor", "--allow-partial", "--title", "Blacklist",
           "--lifter", os.path.join(ROOT, "scripts", "spu_lifter_wrap.py")]
    r = subprocess.run(cmd, cwd=TOOLS)
    inv = os.path.join(GEN, "inventory.json")
    if os.path.exists(inv):
        d = json.load(open(inv))
        for p in d.get("programs", []):
            print(f"  {p.get('status'):12} {p.get('size'):>7}  {p.get('sha256', '')[:12]}  {p.get('reason', '')}")
    sys.exit(r.returncode)


if __name__ == "__main__":
    main()
