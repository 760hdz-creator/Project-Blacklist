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
| medium | `ue3_class` | UE3 `IMPLEMENT_CLASS`: a function that references `"UClassName"`/`"AClassName"` and takes the descriptor of a small function (InternalConstructor) that, directly or through its callee (the constructor), builds a vtable address: `C::GetPrivateStaticClass`, `C::InternalConstructor`, `C::C` |
| medium | `ue3_vtable` | slot of a UE3 class vtable: `C::vfN`. A function belongs to the smallest vtable that holds it; on equal sizes, to the class that is an ancestor of the others (parent = class whose constructor the derived constructor calls). Functions used at several slot indices (folded stubs) are skipped |
| weak | `syscall_body` | larger function with inline `sc` (SDK inline syscalls): `uses_lv2:sys_a+sys_b`, applied after strings |
| medium | `ue3_method` | method name for a UE3 vtable slot: a native `C::execFoo` that makes exactly one virtual call on `this` (r3 at entry), at slot k, names slot k `Foo` for C, its ancestors and descendants (`C::SetLocation`); slots two natives name differently are skipped (shared helpers such as CallFunction). A native with no virtual call and one specific direct callee names that callee `C::Foo` |
| medium | `ue3_method` | `ProcessEvent`: the slot (2) that the one-FName/one-virtual-call event thunks call on `this` |
| medium/weak | `ue3_method` | a slot body that only raises one script event X (inlined, or calls `eventX`) names the slot X for that class and its descendants; weak when only one implementation says so |
| medium | `ue3_event` | `eventX` script event thunks: load exactly one FName global and call ProcessEvent on `this` |
| medium | `fname` | `FName::FName`: the callee whose results, built from 1,491 identifier strings, are stored to globals (`ENGINE_X = FName("X")`); gives the FName global -> string map |
| weak | `ue3_vtable` | unresolved size tie: `Base+::vfN` (some class derived from Base, the common ancestor of the tied classes) or `C?::vfN` (no common ancestor known) |
| weak | `near` | translation-unit locality: the nearest keyed functions on both sides (same .cpp file or same class) agree: `<key>:sub_XXXXXXXX`. Leave-one-out precision on keyed functions: 97% |
| weak | `vtable` | slot of a table of descriptors whose address code builds (classes without RTTI or UE3 registration): `vt[<label>]::vfN`, label = .cpp file/class of the functions that build it, else one of their names |
| weak | `string_shared` | rarest text string shared by at most 4 functions |
| weak | `propagated` | `_wrapper` (<=24 instructions, one callee), `_caller` (one named callee of <=3), `_callee` (sole caller is named), `_fnptr` (no direct callers, descriptor address taken in one named function), `uses:` (only calls a few imports), `_caller` also for the most specific named callee (called from at most 50 functions); 3 rounds |

Vtables sit back to back in .rodata, so a table ends at the next address that code builds as a table start.

Address constants are tracked per function through `lis`/`addis`/`addi`/`addic`/`ori`, TOC-relative
`lwz`/`ld` from r2, and `mr`. The game uses `lis` + `addic` for many string addresses.

## Coverage (2026-11-28, build of EBOOT v01.00)
- 62,842 of 108,319 functions named (58.0%): strong 2,814, medium 28,885, weak 31,143.
  2,777 UE3 classes with vtables (1,913 parent links); 17,401 UE3 vtable slots (78 with method
  names), 25 event thunks, 3,775 other tables.
- out/m5/cc_run2.log: 578/970 hot functions named (59.6%; strong 36, medium 194, weak 348, none 392).
  `[PROF]` leaf lr functions 39/51 named (5 strong/medium). 99.8% of non-HLE `[PROF]` sample weight is
  named, but 94.7% of it is weak: idle-thread lv2 wait loops (`uses_lv2:...`).
- out/m5/fb_run49.log: 622/1049 hot functions named (59.3%; strong 42, medium 188, weak 392, none 427);
  leaf lr functions 32/39 (6 strong/medium).
- Before the UE3/locality/table passes (commit f11116c): 29.0% overall, 31.9% / 34.0% of hot functions.
- Spot checks: func_00BDE8B8 = `lv2:sys_timer_usleep~9` (30 instructions, `li r11,141; sc`, a usleep
  back-off spin); func_00BDE7E0 = `uses_lv2:sys_timer_usleep~123` (the ldarx wait loop from STATE uses
  syscall 141, sys_timer_usleep); func_00192A08 = `s:MemArcAlloc~3` (weak); func_001906FC unnamed.
- "Hot functions" = functions of `[PROF]` lr and chain addresses plus every `[GSTACK]` frame.
  `HLE ...` samples (about 9% of `[PROF]` weight) and addresses outside the EBOOT (LLE PRX, 0.2%)
  are reported separately and are not in the denominator.

## Known gaps
- About 40% of hot functions remain unnamed: string-less helpers with several unnamed callers.
- UObject itself (and some bases such as UEngine) is not matched by the registration pattern, so
  UObject-level virtuals show up as `UField+::vfN`.
- Slot -> method names come only from binary evidence: 22 slots from the named natives, ProcessEvent,
  and 14 event-wrapper slots (78 functions renamed). Only 325 natives carry names (UObject, AActor,
  UCanvas, APlayerController, ...); game-class natives are registered by index without names, so a
  fuller map would need the UnrealScript packages (function names + native indices) from the game data.
  Classes whose vtable has fewer than 20 slots are treated as mismatches and skipped.
- Weak names (`near`, `vtable`, `_caller`) give location context, not identity.
- LLE libspurs_jq (0x48100000) and SPU code are not covered.
- Names from strings are hints, not proofs. Check `evidence` before relying on a medium/weak name.
