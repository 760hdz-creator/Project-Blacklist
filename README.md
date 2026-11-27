<div align="center">

# Project Blacklist

**Tom Clancy's Splinter Cell: Blacklist (PS3) rebuilt as a native PC game.**

[![Status](https://img.shields.io/badge/status-early_research-lightgrey)](#status)

This project is free, and it stays free. I work on it in my free time. If you'd like to support that, you can leave a tip on Ko-fi. Donations are completely optional and don't unlock anything.

[![Support me on Ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/8gram_labs)

A static recompilation by 8gram Labs: the original PS3 PPU (Cell, PowerPC 64) game code is translated to C and
compiled natively for 64-bit Windows, with its own renderer in place of the RSX.

</div>

> No game code or data ships with this project. You need your own copy of
> Splinter Cell: Blacklist for the PS3.

## Status

Early research. Nothing is playable yet.

## Plan

1. Decrypt and analyze `EBOOT.BIN` (SELF to ELF), map PPU functions and imports.
2. PPU recompiler: PowerPC 64 + VMX/AltiVec to C.
3. HLE for the PS3 system modules the game imports (cellSysutil, cellFs, cellGcm, ...).
4. SPU jobs: recompile or HLE.
5. RSX/GCM command stream to a native renderer.

## Legal

Splinter Cell and Splinter Cell: Blacklist are trademarks of Ubisoft. This project is not affiliated with or endorsed
by Ubisoft or Sony. It contains no copyrighted game code or data.
