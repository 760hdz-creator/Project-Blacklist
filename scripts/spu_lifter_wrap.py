"""Wrapper for upstream tools/spu_lifter.py, passed to build_spu_workloads.py --lifter.

Runs the real lifter unchanged, then edits only its --report JSON: `.word` entries
(data words inside a function range, e.g. constant pools in a stripped image) move
from "unsupported" to "data_words". The lifted C already turns each one into
spu_unsupported(addr, ".word"), which the runtime logs if it is ever executed;
upstream's packaging step treats any "unsupported" entry as a hard reject, which
would drop Blacklist's particle, cloth, Edge zlib and MP3 jobs. Any real unsupported
mnemonic still rejects the image.
"""
import json
import os
import subprocess
import sys

LIFTER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      "external", "ps3recomp", "tools", "spu_lifter.py")


def main():
    args = sys.argv[1:]
    rc = subprocess.run([sys.executable, LIFTER, *args]).returncode
    if rc or "--report" not in args:
        sys.exit(rc)
    report = args[args.index("--report") + 1]
    d = json.load(open(report))
    words = d.get("unsupported", {}).pop(".word", 0)
    if words:
        d["data_words"] = words
        json.dump(d, open(report, "w"), indent=1)
        print(f"[spu_lifter_wrap] {words} .word data entries -> data_words (spu_unsupported at run time)")


if __name__ == "__main__":
    main()
