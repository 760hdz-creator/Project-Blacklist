#!/usr/bin/env python3
"""AOT shaders, step 1 (docs/AOT_SHADERS.md): split the game's shader archives into a
microcode corpus.

    .venv/Scripts/python -I scripts/shader_extract.py [--src DIR] [--out out/shaders]

Input: the decrypted SDATA archives the runtime writes on first boot
(<userdata>/dev_hdd1/edat_cache/{vertex,pixel}shaders.sdat.<hash>.dec; the decrypt
uses SDATA's public key, see runtime/ppu/sdata_decrypt.h). Nothing game-derived is
committed: the corpus goes under out/ (ignored).

Archive layout (reverse engineered from the files, 2026-11-28):
  a plain sequence of records, each starting with the magic "CGB\\0".
  record +0x00  "CGB\\0"
         +0x08  u16 BE  microcode size in bytes (16 bytes per instruction)
         +0x0A  u8      program type: 0x00 vertex, 0x01 fragment
         +0x20  microcode (NV40 VP: 128-bit instructions; FP: 128-bit,
                half-word swapped, with inline constants after the instruction
                that uses them)
         after the microcode: the parameter/attribute tables up to the next record.
The record split (by magic) and the size field are cross-checked: a record whose
microcode would run past its end is reported and skipped.

Output: out/shaders/{vp,fp}/<index>_<fnv1a64 of microcode>.ucode, the whole record
next to it as .cgb, and out/shaders/manifest.json with offsets, sizes and the
duplicate count (identical microcode in several records).
"""
import argparse
import glob
import json
import os
import struct
import sys

MAGIC = b"CGB\0"


def fnv1a64(b):
    h = 0xCBF29CE484222325
    for x in b:
        h = ((h ^ x) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return h


def find_input(src, stem):
    hits = sorted(glob.glob(os.path.join(src, f"{stem}.sdat.*.dec")), key=os.path.getmtime)
    return hits[-1] if hits else None


def split(data):
    offs = []
    i = data.find(MAGIC)
    while i >= 0:
        offs.append(i)
        i = data.find(MAGIC, i + 4)
    offs.append(len(data))
    for a, b in zip(offs, offs[1:]):
        yield a, data[a:b]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--src", default="userdata/dev_hdd1/edat_cache")
    ap.add_argument("--out", default="out/shaders")
    a = ap.parse_args()

    manifest = {"source": {}, "programs": []}
    stats = {}
    for stem, kind, want_type in (("vertexshaders", "vp", 0), ("pixelshaders", "fp", 1)):
        path = find_input(a.src, stem)
        if not path:
            print(f"{stem}: no decrypted archive in {a.src} (boot the game once first)", file=sys.stderr)
            return 1
        data = open(path, "rb").read()
        manifest["source"][kind] = os.path.basename(path)
        outdir = os.path.join(a.out, kind)
        os.makedirs(outdir, exist_ok=True)
        seen = {}
        bad = 0
        n = 0
        insts = 0
        for off, rec in split(data):
            if len(rec) < 0x20:
                bad += 1
                continue
            size = struct.unpack(">H", rec[8:10])[0]
            ptype = rec[10]
            if ptype != want_type or size == 0 or size % 16 or 0x20 + size > len(rec):
                print(f"  {kind} record @0x{off:X}: type {ptype} size 0x{size:X} len 0x{len(rec):X} -> skipped")
                bad += 1
                continue
            ucode = rec[0x20:0x20 + size]
            h = fnv1a64(ucode)
            dup_of = seen.get(h)
            name = f"{n:04d}_{h:016X}"
            if dup_of is None:
                seen[h] = name
                with open(os.path.join(outdir, name + ".ucode"), "wb") as f:
                    f.write(ucode)
                with open(os.path.join(outdir, name + ".cgb"), "wb") as f:
                    f.write(rec)
            manifest["programs"].append({
                "kind": kind, "index": n, "offset": off, "record_size": len(rec),
                "ucode_size": size, "instructions": size // 16, "hash": f"{h:016X}",
                "duplicate_of": dup_of,
            })
            insts += size // 16
            n += 1
        stats[kind] = (n, len(seen), bad, insts)

    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, "manifest.json"), "w") as f:
        json.dump(manifest, f, indent=1)
    for kind, (n, uniq, bad, insts) in stats.items():
        print(f"{kind}: {n} programs, {uniq} unique microcode, {bad} skipped, "
              f"{insts} instructions (avg {insts / max(1, n):.1f})")
    print(f"corpus -> {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
