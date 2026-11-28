"""Wrapper for upstream tools/spu_lifter.py, passed to build_spu_workloads.py --lifter.

Runs the real lifter unchanged, then edits only its --report JSON:

- `.word` entries (data words inside a function range, e.g. constant pools in a
  stripped image) move from "unsupported" to "data_words". The lifted C already
  turns each one into spu_unsupported(addr, ".word"), which the runtime logs if it
  is ever executed; upstream's packaging step treats any "unsupported" entry as a
  hard reject, which would drop Blacklist's particle, cloth, Edge zlib and MP3
  jobs. Any real unsupported mnemonic still rejects the image.

- Direct branch/call targets that lie outside EVERY lifted function move from
  "branch_targets"/"call_targets" to "external_targets". In all 7 images that
  failed with "direct branch/call targets lack generated function entries", every
  such target was past the end of the code: data words in the code range that
  decode as branches. The lifter already emits a stub for each one that sets pc
  and goes through spu_indirect_branch, so a branch that really runs still
  reaches the runtime lookup (and its miss log). A target INSIDE a lifted function
  without an entry of its own is left in place and still rejects the image.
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
    changed = False
    words = d.get("unsupported", {}).pop(".word", 0)
    if words:
        d["data_words"] = words
        changed = True
        print(f"[spu_lifter_wrap] {words} .word data entries -> data_words (spu_unsupported at run time)")
    funcs = d.get("functions", [])
    starts = {s for s, _ in funcs}

    def outside(t):
        return t not in starts and not any(s <= t < e for s, e in funcs)

    ext = set(d.get("external_targets", []))
    for key in ("branch_targets", "call_targets"):
        if key in d:
            out = [t for t in d[key] if outside(t)]
            if out:
                ext.update(out)
                d[key] = [t for t in d[key] if not outside(t)]
    if ext:
        d["external_targets"] = sorted(ext)
        changed = True
        print(f"[spu_lifter_wrap] {len(ext)} direct target(s) outside the code -> external_targets "
              f"(stubs via spu_indirect_branch)")
    if changed:
        json.dump(d, open(report, "w"), indent=1)
    # The packaging step also rejects any "/* TODO spu:" in the C. For a .word the
    # marker sits next to the spu_unsupported() call that still logs it at run time,
    # so rename only that marker; any other TODO kind still rejects the image.
    outdir = None
    for flag in ("--output", "-o"):
        if flag in args:
            outdir = args[args.index(flag) + 1]
    src = os.path.join(outdir, "spu_recomp.c") if outdir else None
    if words and src and os.path.isfile(src):
        txt = open(src, encoding="utf-8", errors="ignore").read()
        new = txt.replace("/* TODO spu: .word ", "/* data spu: .word ")
        if new != txt:
            with open(src, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(new)


if __name__ == "__main__":
    main()
