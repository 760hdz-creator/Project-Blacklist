# Symbol recovery (scripts/symbolize.py)

Debug output (watchdog `[GSTACK]`, `BLACKLIST_PROF` `[PROF]`, crash logs) prints raw guest addresses.
`scripts/symbolize.py` recovers names from the EBOOT and the lifted tables, and rewrites logs.

```
.venv/Scripts/python -I scripts/symbolize.py build              # ~6 s,  writes out/symbols/symbols.json
.venv/Scripts/python -I scripts/symbolize.py out/m5/run.log      # rewritten log on stdout
.venv/Scripts/python -I scripts/symbolize.py --keep-addr LOG     # name+0xNN[XXXXXXXX]
.venv/Scripts/python -I scripts/symbolize.py --coverage LOG...   # hot-address coverage on stderr
```

`out/symbols/symbols.json` is game-derived. It is under the ignored `out/` and must never be committed.
Inputs: `game/PS3_GAME/USRDIR/EBOOT.elf`, `src/gen/ppu/ppu_recomp_table.cpp` (function starts),
`src/gen/ppu/ppu_hle_nids.cpp` (NID names), the `ps3_hle_call` stubs in `src/gen/ppu`,
`out/lift/EBOOT.imports.json` (fallback `library:0xNID`) and the syscall numbers in
`external/ps3recomp/runtime/syscalls/lv2_syscall_table.h`.

## Rewriting rules
- `func_XXXXXXXX+0xNN` becomes `name+0xNN` (the offset is kept as printed).
- `lr=`/`lr `/`< ` (PROF chain links) are return addresses: the function is looked up at `addr-4`
  so a `bl` in the last slot of a function does not resolve to the next one.
- `addr`, `cia=`, `pc` are looked up at the address itself. `0x00000000` and addresses outside the
  EBOOT code (for example LLE libspurs_jq at 0x481xxxxx) stay unchanged.
- Duplicate names get a `~N` suffix so each name maps to one function.

## Name sources and confidence
Every entry in `symbols.json` has `name`, `confidence`, `source` and `evidence`.
A weaker source never replaces a stronger one.

| confidence | source | rule |
|---|---|---|
| strong | `import` | lifted import stub (`ps3_hle_call(nid)`), NID name |
| strong | `pattern` | compiler `_savegpr0_N`/`_restgpr0_N`/`_savefpr_N`... helpers (excluded from call-graph rules) |
| strong | `native_table` | `{char* name, OPD*, 0}` member-pointer tables: `intUObjectexecX` -> `UObject::execX` |
| strong | `rtti` | typeinfo name -> typeinfo -> vtable `{typeinfo, 0, slots...}` (SNC layout); `Class::vfN`; functions in >12 vtables (pure virtual) skipped |
| strong | `syscall` | function of at most 32 instructions with one `sc`, `r11` known: `lv2:sys_xxx` |
| medium | `string_funcname` | unique string with `Class::Method(` text |
| medium | `string_file` | references a source-file path: `<file>:<hint>` (hint = unique identifier-like string, else the address) |
| medium | `string_unique` | references a text string no other function references: `s:<text>` |
| weak | `syscall_body` | larger function with inline `sc` (SDK inline syscalls): `uses_lv2:sys_a+sys_b`, applied after strings |
| weak | `string_shared` | rarest text string shared by at most 4 functions |
| weak | `propagated` | `_wrapper` (<=24 instructions, one callee), `_caller` (one named callee of <=3), `_callee` (sole caller is named), `_fnptr` (no direct callers, descriptor address taken in one named function), `uses:` (only calls a few imports); 3 rounds |

Address constants are tracked per function through `lis`/`addis`/`addi`/`addic`/`ori`, TOC-relative
`lwz`/`ld` from r2, and `mr`. The game uses `lis` + `addic` for many string addresses.

## Coverage (2026-11-28, build of EBOOT v01.00)
- 31,401 of 108,319 functions named (29.0%): strong 2,814, medium 11,532, weak 17,055.
- out/m5/cc_run2.log: 309/970 hot functions named (31.9%; strong 36, medium 115, weak 158, none 661).
  `[PROF]` leaf lr functions 32/51 named (4 strong/medium). 97.9% of non-HLE `[PROF]` sample weight is
  named, but 92.8% of it is weak: idle-thread lv2 wait loops (`uses_lv2:...`).
- out/m5/fb_run49.log: 357/1049 hot functions named (34.0%; strong 42, medium 126, weak 189, none 692);
  leaf lr functions 27/39 (5 strong/medium).
- Spot checks: func_00BDE8B8 = `lv2:sys_timer_usleep~9` (30 instructions, `li r11,141; sc`, a usleep
  back-off spin); func_00BDE7E0 = `uses_lv2:sys_timer_usleep~136` (the ldarx wait loop from STATE uses
  syscall 141, sys_timer_usleep); func_00192A08 = `s:MemArcAlloc~3` (weak); func_001906FC unnamed.
- "Hot functions" = functions of `[PROF]` lr and chain addresses plus every `[GSTACK]` frame.
  `HLE ...` samples (about 9% of `[PROF]` weight) and addresses outside the EBOOT (LLE PRX, 0.2%)
  are reported separately and are not in the denominator.

## Known gaps
- Most unnamed hot functions are mid-stack frames with no strings and with callers that are unnamed too.
- UE3 classes have no C++ RTTI; their vtables are only reached through `_fnptr`/`_callee` propagation.
- LLE libspurs_jq (0x48100000) and SPU code are not covered.
- Names from strings are hints, not proofs. Check `evidence` before relying on a medium/weak name.
