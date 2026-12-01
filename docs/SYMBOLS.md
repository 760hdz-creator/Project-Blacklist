# Symbol recovery (scripts/symbolize.py)

Debug output (watchdog `[GSTACK]`, `BLACKLIST_PROF` `[PROF]`, crash logs) prints raw guest addresses.
`scripts/symbolize.py` recovers names from the EBOOT and the lifted tables, and rewrites logs.

```
.venv/Scripts/python -I scripts/symbolize.py build              # ~12 s,  writes out/symbols/symbols.json
.venv/Scripts/python -I scripts/symbolize.py out/m5/run.log      # rewritten log on stdout
.venv/Scripts/python -I scripts/symbolize.py --keep-addr LOG     # name+0xNN[XXXXXXXX]
.venv/Scripts/python -I scripts/symbolize.py --coverage LOG...   # hot-address coverage on stderr
```

`out/symbols/symbols.json` is game-derived. It is under the ignored `out/` and must never be committed.
Inputs: `game/PS3_GAME/USRDIR/EBOOT.elf`, `src/gen/ppu/ppu_recomp_table.cpp` (function starts),
`src/gen/ppu/ppu_hle_nids.cpp` (NID names), the `ps3_hle_call` stubs in `src/gen/ppu`,
`out/lift/EBOOT.imports.json` (fallback `library:0xNID`) and the syscall numbers in
`external/ps3recomp/runtime/syscalls/lv2_syscall_table.h`. LLE PRX modules: `src/gen/prx/<mod>`
(function starts, import stubs, export table, TOC) plus the image `out/prx/<mod>/<mod>_image.bin`.

The lifter also starts a function at some internal branch targets. A start that no `bl` reaches,
no `{code, TOC}` descriptor points at, that is not a stub, and that the previous instruction falls
into (not `blr`/`bctr`/`b`) is merged into the function before it (6,124 in the EBOOT, 84 of 191 in
libspurs_jq). Bodies, call graphs and lookups use the merged functions.

## Rewriting rules
- `func_XXXXXXXX+0xNN` becomes `name+0xNN`. For a merged fragment the offset is from the real
  function start.
- `lr=`/`lr `/`< ` (PROF chain links) are return addresses: the function is looked up at `addr-4`
  so a `bl` in the last slot of a function does not resolve to the next one.
- `addr`, `cia=`, `pc` are looked up at the address itself. `0x00000000` and addresses outside the
  EBOOT code and the LLE PRX images stay unchanged. LLE libspurs_jq (0x48100000) is resolved.
- Duplicate names get a `~N` suffix so each name maps to one function.

## Name sources and confidence
Every entry in `symbols.json` has `name`, `confidence`, `source` and `evidence`.
A weaker source never replaces a stronger one.

| confidence | source | rule |
|---|---|---|
| strong | `import` | lifted import stub (`ps3_hle_call(nid)`), NID name from `ppu_hle_nids.cpp`, else by hash: NID = sha1(name + suffix)[:4] over every identifier in `tools/rpcs3/rpcs3.exe` (if present), the ps3recomp sources and `src/compat`. All 380 EBOOT imports are named (119 by hash, e.g. sys_net socket API, cellHttp, cellFiber, cellSysutilAvconfExt) |
| strong | `pattern` | compiler `_savegpr0_N`/`_restgpr0_N`/`_savefpr_N`... helpers (excluded from call-graph rules) |
| strong | `native_table` | `{char* name, OPD*, 0}` member-pointer tables: `intUObjectexecX` -> `UObject::execX` |
| strong | `rtti` | typeinfo name -> typeinfo -> vtable `{typeinfo, 0, slots...}` (SNC layout); `Class::vfN`; functions in >12 vtables (pure virtual) skipped |
| strong | `syscall` | function of at most 32 instructions with one `sc`, `r11` known: `lv2:sys_xxx` |
| medium | `string_funcname` | unique string with `Class::Method(` text |
| medium | `string_file` | references a source-file path: `<file>:<hint>` (hint = unique identifier-like string, else the address) |
| medium | `string_unique` | references a text string no other function references: `s:<text>` |
| medium | `ue3_class` | UE3 `IMPLEMENT_CLASS`: a function that references `"UClassName"`/`"AClassName"` and takes the descriptor of a small function (InternalConstructor) that, directly or through its callee (the constructor), builds a vtable address: `C::GetPrivateStaticClass`, `C::InternalConstructor`, `C::C`. A descriptor more than 2 registrations take is skipped as a constructor candidate. Superclass = the class whose registration function a small `Super::StaticClass` thunk among the descriptors calls (269 links); it overrides the ctor-call parent guess. Abstract classes inherit the base InternalConstructor: their vtable comes from the base ctor that a matched subclass ctor calls (UObject: ctor 001CCA54, 25-slot vtable 0x1bcf528, shared InternalConstructor 013A0AB4) |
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
| strong | `prx_export` | LLE PRX export: NID matched by hashing public `cellSpursJq` API names (62/63; the unknown one is `cellSpursJq:0xNID`), descriptor -> code |
| strong | `prx_import` | LLE PRX import stub, NID name |
| medium | `prx_assert` | PRX function whose SDK assertion `printf("... line %u, function \"%s\"")` names one function (TOC-loaded r8): `eventflag_reserveBit`, `tryToWait`; several names = inlined, weak `<file>:<a+b>` |
| weak | `prx_local` | other PRX functions: `<mod>:sub_XXXXXXXX` (PRX `_callee`/`_wrapper`/`uses:` rules give `propagated`) |
| weak | `propagated` | `_wrapper` (<=24 instructions, one callee), `_caller` (one named callee of <=3), `_callee` (sole caller is named), `_fnptr` (no direct callers, descriptor address taken in one named function), `uses:` (only calls a few imports), `_caller` also for the most specific named callee (called from at most 50 functions); 3 rounds |
| ai | `ai` | `out/symbols/ai_names.json`: name two models agreed on, or one confirmed by a reviewer (section "AI names"); fills unnamed and replaces weak only; printed as `ai:<name>` |

Vtables sit back to back in .rodata, so a table ends at the next address that code builds as a table start.

Address constants are tracked per function through `lis`/`addis`/`addi`/`addic`/`ori`, TOC-relative
`lwz`/`ld` from r2, and `mr`. The game uses `lis` + `addic` for many string addresses.

## Coverage (2026-11-28, build of EBOOT v01.00)
- 60,888 of 102,383 functions named (59.5%; 108,319 lifter starts minus 6,124 fragments): strong
  2,814, medium 28,918, weak 29,156. 2,778 UE3 classes with vtables (1,913 parent links); 17,441 UE3
  vtable slots (79 with method names), 25 event thunks, 3,776 other tables.
- LLE libspurs_jq: 107 functions, 83 strong (62 exports, 21 import stubs), 2 medium (assertions),
  22 weak. The hot GSTACK frame `lr=0x481030D8` (4,328 x in cc_run2, 7,487 x in fb_run49) is
  `eventflag_reserveBit+0xc0`, called from cellSpursJobQueueSemaphoreAcquire/TryAcquire.
- out/m5/cc_run2.log: 577/966 hot functions named (59.7%; strong 36, medium 195, weak 346, none 389).
  `[PROF]` leaf lr functions 39/51 named (5 strong/medium). 99.8% of non-HLE `[PROF]` sample weight is
  named, but 94.7% of it is weak: idle-thread lv2 wait loops (`uses_lv2:...`).
- out/m5/fb_run49.log: 624/1045 hot functions named (59.7%; strong 42, medium 190, weak 392, none 421);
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
- UObject is matched (before: its vtable was claimed by UField through the shared descriptor). Other
  abstract bases (UField, UEngine) still have no vtable of their own; `UObject+::vfN` = size tie
  below UObject.
- Slot -> method names come only from binary evidence: 22 slots from the named natives, ProcessEvent,
  and 14 event-wrapper slots (78 functions renamed). Only 325 natives carry names (UObject, AActor,
  UCanvas, APlayerController, ...); game-class natives are registered by index without names, so a
  fuller map would need the UnrealScript packages (function names + native indices) from the game data.
  Probe (2026-11-28): the script packages live in `Default/UMDs/Blacklist.umd` (EPCK: `EPCK`, u32
  version 0x20000, u32 total size, u32 17 = 128 KiB chunks, then back-to-back zlib streams from 0x1D;
  the first stream is an index of hashed names). Inside: 95 little-endian UE2 packages (magic
  `C1 83 2A 9E`, version 102, licensee 116). Name table at header NameOffset+4 (compact length, chars,
  u32 flags); imports right after it (16-byte records: u32 class name, i32 outer, u32 object name, u32;
  the last one 12 bytes); exports right after (compact class, compact super, i32 outer, u32 name =
  u16 index + u16 instance number, u32 flags, u32, compact size, compact offset). Header table offsets
  and export offsets do not match the bundle layout, so object data (iNative) is not located yet.
  Only ~1,100 script functions exist in total (most game logic is native C++), so the expected gain
  is a few dozen slot names. PEC-Main.ass holds only hashed names.
  Classes whose vtable has fewer than 20 slots are treated as mismatches and skipped.
- Weak names (`near`, `vtable`, `_caller`) give location context, not identity.
- SPU code is not covered. Only LLE PRX modules with an image in `out/prx/<mod>` are named.
- A real function reached only by a tail `b` right after a noreturn call would be merged as a fragment.
- Names from strings are hints, not proofs. Check `evidence` before relying on a medium/weak name.

## AI names (tier `ai`, scripts/ai_name.py, 2026-11-30)
Lowest tier. Two language models read one context packet per function and propose a name plus a
one-line reason. A name is kept only when the models agree on the meaning or a reviewer confirms one
model's reasoning against the packet. Kept names live in `out/symbols/ai_names.json` (game-derived,
ignored). `Symbols` merges them at load time: they fill unnamed functions and replace `weak` hints,
never a `strong` or `medium` name, and always print as `ai:<name>` (confidence `ai`, the old hint is
kept in the entry's `hint` field). `--coverage` has an `ai` row.

```
.venv/Scripts/python -I scripts/ai_name.py rank out/m5/fb_run144.log --prof out/m5/fb_run134.log
.venv/Scripts/python -I scripts/ai_name.py packets --top 300            # out/symbols/ai/packets/
.venv/Scripts/python -I scripts/ai_name.py holdout --n 50               # accuracy test set
.venv/Scripts/python -I scripts/ai_name.py collect RUN [--packets DIR]  # pair proposals, write review prompts
.venv/Scripts/python -I scripts/ai_name.py verdict RUN                  # RUN_verdicts.json
.venv/Scripts/python -I scripts/ai_name.py apply out/symbols/ai/RUN_verdicts.json
```

- Ranking: hot functions of the log (same set as `--coverage`), by `[PROF]` sample weight, then by the
  number of `[GSTACK]` frames. fb_run144 has no `[PROF]` lines, so 15 functions carry weight from
  older logs and the rest are ordered by frame count.
- Packet (mean 4 KB): annotated PowerPC disassembly (capstone; calls with name and tier, resolved
  strings, descriptors, vtables, globals, syscall names; bodies over 260 instructions keep the first
  200 and last 60), strings, callers and callees with tiers, vtable slots, lv2 syscalls, imports, the
  current hint. One function per packet. `guard()` refuses a packet that holds a host path, the user
  name or an e-mail address. Only single packets are sent out, never the binary or a source file.
- Prompt: `out/symbols/ai/prompt_head.txt` + packet; answer format `NAME / CONFIDENCE / REASON`.
- Disagreements: `collect` writes a review prompt with both proposals as analyst A/B (authorship
  hidden) plus the packet; answer `VERDICT: SAME|A|B|NEITHER`. `verdict`: `agreed` = same method words
  or the reviewer says SAME; `confirmed` = the reviewer checked the other model's reasoning and took
  its name; everything else is `unsure` and stays out of the symbol table.
- Browser loop (Codex cloud chat + Gemini web through the Chrome extension): a page script takes a
  bundle of prompts pasted into a scratch textarea, sends ONE packet per message, stores each answer
  in localStorage, and hands the batch to `scripts/ai_feed.py` (127.0.0.1 only) with a navigation to
  `/putmany?...&back=<chat URL>`. Lessons: the pages block fetch/img/form posts to localhost (CSP);
  the extension returns about 1 KB per script call; a tab left on 127.0.0.1 blocks the extension
  (the receiver answers 302 back to the chat); background tabs do not lay out text, so read
  `textContent`, not `innerText`; a Codex tab can lose its reply stream (reload, the answer is there);
  Codex turns a long paste into an attachment it does not read (paste in 1,500-character pieces);
  Gemini needs a new chat about every 25 packets.

### Accuracy (hold-out: 50 hot functions with strong/medium names, names hidden)
29 UnrealScript natives, 9 `GetPrivateStaticClass`, 6 UE3 methods, 3 lv2 "wrappers", 2 event thunks,
1 `Class::Method(` string. Scored by hand: right = same name or meaning, close = right behaviour with a
wrong detail (operand type, sibling method).

| who | right | close | wrong | kept |
|---|---|---|---|---|
| Codex alone | 41 | 9 | 0 | 50 |
| Gemini alone | 30 | 12 | 8 | 50 |
| pipeline, Gemini reviews | 33 | 8 | 0 | 41 (9 unsure) |
| pipeline, Claude reviews | 41 | 9 | 0 | 50 |

Caveats: the natives exist in public UE2 source, so this set is easier than game-specific helpers; the
9 `GetPrivateStaticClass` cases are trivial (class string in the body); the 2 event thunks leaked the
event name through a caller's derived name; the 3 "strong" lv2 wrapper names are themselves wrong
(a 30-instruction wait loop with one `sc` is not a wrapper), there the models were scored close. On
the 36 non-trivial cases Gemini alone is 78% right or close. Game-specific names are descriptions of
behaviour, not recovered symbols: read the reason before relying on one.

### Result (top 300 by rank + func_00BDE8B8 and func_00BDE7E0)
- Proposals: Gemini 301/301, Codex 283/301 (Codex usage ran out; Gemini's limit followed during the
  review). Reviews: 12 identical names, 38 by Gemini, 233 + 18 single-proposal ones by Claude review
  agents on the same prompts. Kept 275 (agreed 170, confirmed 105), unsure 25, 1 refused (strong).
- fb_run144 hot coverage: before 2,634/4,417 named (59.6%: strong 197, medium 887, weak 1,550, none
  1,783); after 2,762/4,417 (62.5%: weak 1,404, ai 274, none 1,655). 128 unnamed functions got a name
  and 146 weak hints got a descriptive one.
- Sanity check: func_00BDE8B8 = `WaitForGcmLabel` (Gemini) / `WaitForGpuFence` (Codex): gets the label
  address with `cellGcmGetLabelAddress`, wraparound guard, polls with `sys_timer_usleep(100)` until the
  label reaches the target. It matches the manual finding but is not merged: its `strong`
  `lv2:sys_timer_usleep~9` name wins. That `syscall` rule (<= 32 instructions, one `sc`) should also
  require no other call. func_00BDE7E0 = `ai:AcquireRecursiveExclusiveLock`.
- Open: 25 unsure (`top300_verdicts.json`).

### Ranks 300+ (all remaining hot none/weak functions, 2026-12-01)
Method: one proposer agent and one independent reviewer agent (Claude Opus; lists 01-10 proposed by
Fable) per list of 60 functions, no browser models. Instructions are files, so every agent gets the same
prompt: `out/symbols/ai/c/PROPOSE.md` and `REVIEW.md` (hold-out variants `PROPOSE_HO.md`,
`REVIEW_HO.md`). Lists `c/list_01..52.txt` (3,034 addresses; list_52 is the one function list 08's
proposer skipped), outputs `c/prop_NN.json` and `c/rev_NN.json` (address -> `NAME/CONFIDENCE/REASON`
and `VERDICT: A|NEITHER / NAME / REASON`). The reviewer works out the function from the disassembly
before it reads the proposal and answers NEITHER for any class or purpose taken from a `[weak]` hint
alone.

```
.venv/Scripts/python -I scripts/ai_name.py solo c          # c_verdicts.json
.venv/Scripts/python -I scripts/ai_name.py apply out/symbols/ai/c_verdicts.json
.venv/Scripts/python -I scripts/symbolize.py --coverage out/m5/fb_run144.log
```

`solo` keeps a name when the reviewer says A (`confirmed`), or when the reviewer's corrected name
shares at least 2/3 of the method words with the proposal (`agreed`); everything else is `unsure`.
Rejected names (NEITHER with a different meaning) stay out of the symbol table; the reviewer's
corrected name is kept only in `rev_NN.json`.

Calibration (blind hold-out of 50 functions with strong/medium names hidden, `_HO` prompts): 42 kept,
0 wrong (34 right, 8 close or structural), 8 unsure.

Result: 3,033 proposals, 3,033 reviews (0000F6E8 has no ELF packet). Kept 2,107 (agreed 161,
confirmed 1,946), unsure 926. Reviewer acceptance per list ranges from 15/60 (rev_35) to 56/60
(rev_31); spot checks of the high lists found easy code with solid evidence (zlib, cJSON, dlmalloc,
cellFs/cellHttp/cellSpurs imports). Store `out/symbols/ai_names.json`: agreed 331, confirmed 2,051,
unsure 951.

fb_run144 hot coverage: 2,762/4,417 (62.5%) after the top 300 -> 3,834/4,417 named (86.8%: strong
197, medium 887, weak 369, ai 2,381, none 583). Open: the 926 unsure (reviewer's corrected names in
`rev_NN.json` could be a lower-status entry if wanted) and 0000F6E8.
