"""Do the PS3 HDD install: copy every file _hdd.layout lists from the disc USRDIR to
<userdata>/dev_hdd0/game/<TITLE_ID>/USRDIR, as the console's install does.

    .venv/Scripts/python scripts/install_hdd.py [game] [userdata]

Defaults: game = ./game (the folder holding PS3_GAME), userdata = ./userdata.
Copies, never links: the game writes to its HDD data, and a link would carry
those writes into the user's dump. Files already there with the right size are
skipped, so a rerun only finishes what is missing.
"""
import os
import shutil
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def sfo_title_id(path):
    import struct
    d = open(path, "rb").read()
    _, _, kt, dt, n = struct.unpack("<IIIII", d[:20])
    for i in range(n):
        ko, fmt, ln, _, do = struct.unpack("<HHIII", d[20 + i * 16:36 + i * 16])
        k = d[kt + ko:d.index(b"\0", kt + ko)]
        if k == b"TITLE_ID":
            return d[dt + do:dt + do + ln].rstrip(b"\0").decode()
    sys.exit("no TITLE_ID in " + path)


def main():
    game = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "game"))
    user = os.path.abspath(sys.argv[2] if len(sys.argv) > 2 else os.path.join(ROOT, "userdata"))
    usrdir = os.path.join(game, "PS3_GAME", "USRDIR")
    title = sfo_title_id(os.path.join(game, "PS3_GAME", "PARAM.SFO"))
    dest = os.path.join(user, "dev_hdd0", "game", title, "USRDIR")

    lines = open(os.path.join(usrdir, "_hdd.layout"), "rb").read().decode("latin-1").splitlines()
    head, entries = lines[0], [l.rsplit(",", 1) for l in lines[1:] if "," in l]
    total = sum(int(s) for _, s in entries)
    print(f"{title}: {len(entries)} files, {total / 2**30:.1f} GiB ({head}) -> {dest}")

    # The layout lists itself with size 0: it is the install-complete marker, copied last.
    marker = [e for e in entries if e[0] == "_hdd.layout"]
    entries = [e for e in entries if e[0] != "_hdd.layout"]
    done = copied = 0
    t0 = time.time()
    for rel, size in entries:
        rel = rel.replace("\\", "/")
        src, dst = os.path.join(usrdir, rel), os.path.join(dest, rel)
        size = int(size)
        if os.path.getsize(src) != size:
            sys.exit(f"size mismatch on disc: {rel} is {os.path.getsize(src)}, layout says {size}")
        if not (os.path.exists(dst) and os.path.getsize(dst) == size):
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copyfile(src, dst + ".part")
            os.replace(dst + ".part", dst)
            copied += size
        done += size
    if marker:
        shutil.copyfile(os.path.join(usrdir, "_hdd.layout"), os.path.join(dest, "_hdd.layout"))
    print(f"done: {copied / 2**30:.1f} GiB copied in {time.time() - t0:.0f}s, "
          f"{done / 2**30:.1f} GiB installed")


if __name__ == "__main__":
    main()
