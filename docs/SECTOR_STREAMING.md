# Level stream (.asstrm) chain: static map (terminal A, 2026-11-29)

Offline analysis of EBOOT.elf (BLUS31025 v01.00). Addresses are guest EAs. The helper is
`scripts/dis_ppu.py` (run from the repo root with .venv; capstone + out/symbols/symbols.json): `dis_ppu.py ADDR` disassembles one
function with string, TOC and call notes, `-x ADDR` lists bl callers and data words, `-r ADDR` lists code
refs (lis + addi), and `-s TEXT` finds strings.

## 1. Which channel the stream reads use (correction)

The TexStreamThread body reads the .asstrm through an FArchive (archive vf21 Seek, then vf3 Serialize).
The archive is a CompMemArc over a GFileManager reader. The open-time header read was a plain
`cellFsRead`, so the reads most likely stay plain `cellFsLseek` + `cellFsRead`. Not proven: the reader under
the CompMemArc could still be backed by AsynchDevice, and the .ass files from the same GFileManager went
entirely through AIO. What the logs do show:
- AIO reads are logged without a cap, and the .asstrm fds have 0 of them.
- Plain reads after the first one are not logged.

Upstream `ppu_fs.cpp` (~583) prints a plain read only in these cases:
- one of the first 50 reads,
- the first read on an fd,
- `FS_READ_ALL=1` is set.

So the later reads on the .asstrm fd are **invisible** in every log so far (fb_run62, fb_run63). The
statement "the .asstrm gets only its 57 KB header" is **unproven**.

The fb_run63 attribution of AIO reads to paths (fd reuse tracked by open order) gives:
- Blacklist.asstrm, menu.asstrm and S_AFB_Global_00_strm_m.asstrm each show 1 plain read (57344 B, magic
  "EPCK") and 0 AIO reads.
- The earlier note "fd 13 Blacklist.asstrm: 808 AIO reads" was fd reuse by the animation bundles.

The decisive check needs no rebuild: `PS3_FSLOG_READS=<fd of S_AFB_Global_00_strm_m.asstrm>` (fd 14 in
fb_run62 and fb_run63). It prints one `[fsread] fd= want= got= pos=` line per plain read on that fd.

fd numbers depend on open order, which changes with AIO deferral. Fallbacks:
- `FS_READ_ALL=1 FS_READ_PATH=1` labels every plain read with its path. Volume is unknown: `PS3_LOG_FIRST`
  stops counting at 50, so the missing `read summary` line says nothing about how many reads happened.
- Keep `PS3_FSLOG=1`, so the AIO channel stays covered.

## 2. Path and reader

- `001E67B8` builds `UMDs\PS3\<level>[_m].ass` (via `001E6644`: `UMDs\` + name + `_m` + `.ass`), then the
  same path + `trm` (string 0x19FD948) = `.asstrm`.
  - The .ass path goes to GFileManager (TOC 0x1FF6194) vf5 = CreateFileReader, wrapped in CompMemArc, and
    is loaded by `001E59C0` into the stream database.
  - The .asstrm path goes to `00BBACC8`, which copies it to db+0x242 (char[128]).
  - The stream database singleton is at [0x2002FA8] (`00BBB114`). Its ctor is `00BB7FD8` (vtable
    0x1DC7948; tables "AmbientStreamInfo / StreamInfo / GeometryInfo / GeomUsage / MeshInfo / TextureInfo
    / TextureMipsAtlas / EdgeCullInfo").
- The stream IO callback table is installed by `001E86E8` -> `00BF1838` -> `00BCBA60` into
  [0x20030C0..0x20030D0]:
  - +0 seek = `001E7F58` (archive vf21),
  - +4 read = `001E7F88` (archive vf3 = Serialize),
  - +8 close = `001E7D28`,
  - +0xC = `001EC328`,
  - +0x10 = `001E7FB8`.
- The open callback `001E7E50` calls CreateFileReader(path, 0x11040 or 0x411040). When `0019202C` sees a
  compressed (EPCK) file, it wraps the reader in a 0x5C-byte CompMemArc (`0019200C`). That is the 57344-B
  header read seen at open time.

## 3. Request pipeline (LEAD::Stream, obj = r24/r27; created by `00BC8A90`)

- Init (`00BC8A90`):
  - obj+0x9C = 0x2800000 (40 MB in-flight byte budget), +0xA8 = 1 (enabled), +0xA9 = 0 (not paused).
  - [0x21EA228] = 1000 / timebase_freq (ms per tick). Runtime mftb and sys_time_get_timebase_frequency
    both use 79.8 MHz, so they agree.
  - Once ([0x20030D4] == 0): cellSyncLFQueueInitialize(q = [0x21EA7C0], buf = 0x21EA2B7 & ~0x7F, size 16,
    depth 64, dir 3).
  - Then a HAL_Thread "TexStreamThread" (`00BAB6D0` + `00BD10A0`, prio 0x4E2, stack 256 KB), body `00BCBAA0`,
    object stored at [0x20030D4].
  - In fb_run63 the `[cellSync] LFQueueInitialize(size=16, depth=64, dir=3)` line comes right after the
    S_AFB .asstrm open.
- Frame tick `00BCB550` (from `00BD6254`, render frame):
  `00BCB358` (completions) -> `00BCAEB0` -> `00BC8E0C` -> `00BC8F70` -> **if byte obj+0xA9 == 0**:
  pusher `00BCAAC8` -> `00BCA880`.
- Pusher `00BCAAC8`, for each request in obj+0x2C[0..obj+0x30), within a 1.5 ms mftb budget per call.
  A request is skipped when any of these holds:
  - item+0x1C != 0 (already in flight),
  - item+0x30 != 0 (cancelled),
  - obj+0x98 + desc+0x28 > obj+0x9C (budget full),
  - obj+0x50 == 0 (no free done-slot).

  For a request that passes:
  - Allocate or look up the destination buffer and store it at item+0x28 (`00BB3DCC`, [0x20033EC] lwmutex
    path). If this yields 0, the request is not pushed.
  - Take a done-slot -> item+0x1C, slot+4 = 0. obj+0x98 += size, item+0x33 = 1.
  - **Non-blocking** `_cellSyncLFQueuePushBody(q, &item, 0)` at `00BCAD6C` (return value ignored,
    lr 0x00BCAD70).
  - After at least one push: state [0x21EA7C4] = 1, then [0x20030D4]->vf4 = wake.
- Wake (HAL_Thread vf4 `00BD12F0`): sys_event_queue_drain(obj+0xAC "done" queue), then
  sys_event_port_send(obj+0xA4).
  - HAL loop `00BD357C`: receive(obj+0xA0, size-1 queue) -> body -> send(obj+0xB0).
  - Exit flag obj+0xB4.
- Body `00BCBAA0`, a loop:
  - If state [0x21EA7C4] is 0 or 2, return.
  - sys_timer_usleep(1).
  - **Non-blocking** `_cellSyncLFQueuePopBody(q, sp+0x70, 0)` (lr 0x00BCBAF4). If it fails, set state = 0
    and return.
  - If item+0x31 == 0, item+0x30 == 0 and the item+0x28 destination is not 0:
    - seek(item+0x20 archive, desc+0x24),
    - read(archive, item+0x28 dest, desc+0x28),
    - *(item+0x1C)+4 = 1 (done),
    - item+0x33 = 0.
- Pause: `UGameEngine::LoadMap` (vf155 `003CD1A8`) sets +0xA9 = 1 at `003CD984` and clears it at
  `003CF0AC`. The only exit between the two is `003CDE10` (package load failed, return 0), which leaves
  streaming paused. S_AFB loads, so this path is not the bug.
- Shutdown/flush `00BC92EC`: state 1 -> 2, then wait for 0.

## 4. Static verdicts

- LFQueue: the shim (`src/compat/hle_shims.cpp`) maps both non-blocking calls onto upstream TryPush/TryPop
  with BUSY retried. AGAIN is returned only for FULL or EMPTY. Element 16 B, depth 64. Both ends go through
  the shim. No static bug found.
- Timing budget and timebase are consistent. The wake/receive event plumbing is consistent. The pause flag
  is cleared on the success path.
- Latent race (also present on hardware): the body sets state = 0 **unconditionally** after an empty pop
  (`00BCBB94`). A push that lands between that TryPop and the store has its state = 1 overwritten. The
  queued wake then runs the body, which sees state 0 and returns without popping. Those items stay queued,
  marked in flight, and hold budget (+0x98) until a later push sets state = 1 again. Without new pushes
  (budget full, or no new requests), streaming stops for good. It cannot block the very first batch: state
  starts at 0 and the thread is idle. If a run shows a few reads that then stop, suspect this race.

Closed static checks:
- HAL_Thread vtable stored after thread create (`00BC8D9C` after `00BC8D8C`): the base vtable 0x1DC7DF8
  and the derived 0x1DC7CF4 differ only at vf0/vf1 (dtor). vf9 (+0x24, first call in the loop) and vf10
  (+0x28) are identical, so this race is harmless.
- Enable bit +0xA8: the second writer `001EEB14` (toggle) is only the `l3d-streaming` console command
  (`001EE898`). The normal path writes 1 (`001EE7D8` forcestream(1,0)).
- The tick object (render client+0x40 ->+0xC) and the setters' object ([0x20030BC]->+0xC, the l3d engine
  singleton, created once at `00BC1200`, ctor `00BC0FB0` builds LEAD::Stream) are very likely the same.
  Not proven. When LoadMap runs before the engine exists, the pause store goes to guest 0xA9 and is
  harmless.

## 5. Run recipe for terminal B (no rebuild; exe relinked with BLACKLIST_DIAG_LFQ)

fb_run65 env = fb_run64 env (keeps `PS3_FSLOG=1`) + `BLACKLIST_DIAG_LFQ=1 PS3_FSLOG_READS=14`. Check in the log that fd 14 is
`S_AFB_Global_00_strm_m.asstrm`.

The TexStream queue is the `[lfq-diag]` line with push lr 0x00BCAD70 / pop lr 0x00BCBAF4.

| push ok | pop ok | `[fsread] fd=14` | meaning / next |
|---|---|---|---|
| 0 | 0 | none | no requests reach the pusher: request build (`00BC8F70`, StreamNode `00BCA254`, desc table from the .ass), or obj+0xA9 stuck at 1 / budget full. Next: dump obj+0x30/+0x50/+0x98/+0xA9 per tick. |
| >0 | 0 | none | the thread never pops: wake / HAL event (vf4 `00BD12F0`, queue at obj+0xA0) or state [0x21EA7C4]. |
| >0 | >0 | none | the body skips items (+0x31/+0x30/+0x28) or the archive at item+0x20 is not fd 14. |
| >0 | >0 | many | streaming works. The missing near world is downstream (decode of the streamed data, Edge submit). |
| few, then flat | few | few | state-clobber race in section 4. |
| >0 | >0 | none, but `[fs] aio read` lines on the .asstrm fd | the reads go through AsynchDevice. Re-check the AIO completion path (aio_defer) for this fd. |

## 6. Thrash analysis (after fb_run66: 38,475 reads, 3.3 GB, only 30.2 MB unique)

Object: stream = [[0x20030BC]+0xC]. [0x20030BC] is the l3d engine singleton (`00BC1200`).

**Skip and requeue fields.**
- The pusher skips a request when item+0x1C != 0 (it holds a done-slot: in flight or loaded) or
  item+0x30 != 0 (evicted or cancelled).
- The thread marks completion with *(item+0x1C)+4 = 1 (`00BCBB84`) and item+0x33 = 0.
- Tick `00BC9950` releases a request:
  - sets item+0x1C = 0 (`00BC9AE0`),
  - returns the slot to obj+0x4C,
  - subtracts its size from obj+0x98 (`00BC9B6C`/`00BC9BE8`).
  - After that, the pusher can push the request again.
- Evictor `00BCA910` (called from the pusher when obj+0x98 + pending > obj+0x9C) sets item+0x30 = 1
  (`00BCAA54`) on lower-priority items (float item+0x18).
  - Owners with byte +0x6A set (per-tick "wanted" mark, `00BCB4E0` in `00BCB358`) are protected unless
    they lose on priority.
  - The state field item+0x10 in `00BC9950` is not fully traced.

**Budget obj+0x9C is recomputed every tick by `00BCAEB0`. It is not a fixed pool.**
- free = gmm+0x14 - 7 MB + obj+0xA4.
  - gmm = [0x20033EC] = GraphicsMemoryMan, built at `00BDCC18` from cellGcmGetConfiguration (localSize - 0x10000).
  - +0x14 = free RSX-local bytes as the game counts them. Alloc `00BE59D0` and free `00BE5934` adjust it
    at once; it is not gated by an RSX label.
- threshold = 12 MB + 18 MB * f.
  - f = clamp((7 MB - v) / 7 MB, 0, 1), from `00BD92F8`.
  - v = [[0x21F1D24]+0x14] - [0x21F1D08] (gmm allocator 0x21F1BFC).
- If free < threshold: obj+0x9C = max(0, obj+0x98 - deficit), then evict (`00BCADC8`).
- If surplus > 1 MB: obj+0x9C = min(obj+0x98 + surplus, [0x1ABE270] = 40 MB).
- The runtime reports the retail localSize 0x0F900000 (cellGcmSys.c:596), so the budget only collapses
  when the game's own RSX-local accounting runs low. That points to a leak or a large allocation, e.g.
  session A's ZETA TABLE leak.

**fb_run67 measurements:**
- Per second: obj+0x98, obj+0x9C, gmm+0x14, [0x21F1D08], [[0x21F1D24]+0x14].
- A write watch on gmm+0x14 (with lr) to see who allocates.

## 7. Patch points and the gmm allocator (for fb_run72+)

**Budget data constants.** Each is read only by the function named (all code refs checked):
- 0x00BCAEA8 f32 18874368.0 (18 MB pressure term),
- 0x00BCAEAC f32 12582912.0 (12 MB base),
- 0x01ABE270 u32 0x02800000 (40 MB cap), all in `00BCAEB0`,
- 0x00BD92EC f32 7340032.0 / 0x00BD92F0 f32 0.0 / 0x00BD92F4 f32 1/7 MB, in `00BD92F8`.

The 7 MB in `00BE5BA0` is an immediate (`lis r5,0x70`).

Terminal B's `BLACKLIST_STREAM_BUDGET=1` (game_patches.cpp) zeroes the 12 MB and 18 MB constants. Then
budget = min(used + free, cap). `BLACKLIST_STREAM_CAP` raises the cap. `00BCAEB0` (from tick `00BCB56C`)
and the evictor `00BCA910` (from pusher `00BCAB90`) are both direct bl calls.

**gmm (SDK sample allocator).** Partial map:
- Two allocators, stride 0xFC: A0 = 0x21F1BFC, A1 = 0x21F1CF8.
- A+0x10 = linear bump pointer (A1: 0x21F1D08).
- A1+0x2C = 0x21F1D24 = top/tile block list (its +0x14 = lowest tile address).
- A1+0x34 = 0x21F1D2C = free-list head (next pointer at +0x24).
- 0x21F1E04 = fence label EA; 0x21F1E08 = last seen label value; byte 0x20032AE = fence-wait enable.
- Block layout:
  - +0 flags (0x40 = freed), +1 bit 0x40 = tile,
  - +2 bits 5-6 = allocator index,
  - +4 = size<<5 | flags,
  - +0xC = fence,
  - +0x14 address, +0x18 prev, +0x1C next, +0x24 next-free.
- Free `00BD8FE0` is synchronous: it spins with usleep(100) until the label reaches the block's fence.
  Freed blocks below the bump pointer do not lower it.

## 8. After fb_run72: budget ruled out; sector post-load pipeline is the next suspect

With `BLACKLIST_STREAM_BUDGET=1` fb_run72 stops the thrash (460 reads, 34.3 MB unique, x1.1), but the
near world is still black. The texture stream is not the visible bug.

**Post-load state machine.** `ProcessPostAsyncLevelLoading` (`014D3BD0`):
- Time-sliced, 13 states, state word [0x023F56F0].
- States 1-6: `003B47A8`, `003B4B20`, `003B4D64`, `00346298`, `003B4FB8`, `003B5218`.
- State 7 (`014D4060`): Run or Switch into the LoadingFiber context [0x02003DB0]. It advances only when
  [0x02321EDC] != 0.
- State 8: `003B5430`.
- State 9: waits on [0x021379C4] | [0x021379C8] (`001E5800`/`001E58E0`, usleep 33 ms).
- States 10-12: `003B56B8`, `003B5ADC`, `003B5C10`. After 12 the state goes back to idle (`014D4294`).
- The inline path creates its own fiber (entry OPD 0x01F817D0 = `003EBF50`) only when [0x01FFAE9C] == 0.

**LoadingFiber.** fb_run72 context 0x11408E50:
- entry OPD 0x01FC4FA8 = `00C003E8`, arg 0x02321ED0, created by `SublevelSequencerLoadingFiber` (`00BFDAC8`).
- Sub-state [0x02321EF0] (0..3); struct 0x02321ED0 holds +0x08 / +0x0C (done) / +0x10 (level byte) / +0x14.

**Log blind spot.** `fiber_context.cpp` prints Run only for the first 24 calls and "exited" only for
the first 16. Context 0x16560010 (entry 0x01F6DB88) used all 24 Run lines, so no log shows whether
0x11408E50 runs or exits.

**Next measurement** (needs B's sampler rebuilt): once per second, log [0x023F56F0], [0x02321EDC],
[0x02321EF0], [0x02003DB0], or add per-context Run/exit counters.
- Stuck at state 7 with done = 0: the LoadingFiber never finishes and the sublevels are never finalized.
- The state reaches 12 and returns to idle: move to the per-mesh visibility path (ZoneVisibility
  `0125B760` / CellVisibility `0125ADDC`, `VisibilityPass` `01288150`).

## 9. After fb_run73: post-load completes; visibility path started (resume point)

fb_run73 `[diag-postload]` result: the state machine returns to idle with fiber_done = 1 (state 4 seen
once, 1 Hz sampling), so the sublevels are attached. The live-draw prim drops are POINTS (particles)
only. Both leads are closed.

**Visibility path, first pass:**
- `CellVisibility` (`0125ADDC`) and `ZoneVisibility` (`0125B760`) are only class-registration stubs
  ("Visibility" / "Object" type names). The logic lives elsewhere.
- Profiler strings: `VisibilityPass.OccluderProps / DepthProps / OverlayProps` (0x1BAF2A8..),
  `LightingPass.DrawGeomNode` (0x1BA0DA5), `ShadowPass.DrawGeomNodesSpu`.
- l3d debug properties exist, registered through reflection schemas, storage not yet resolved:
  - `screen_cull_scale` ("Value to scale the screen cull precentage by"), field +0x204 of a schema
    built in `00BF0FB0`;
  - "Viewmode inv screen cull scale";
  - `lod_size_1/2` ("Screen-size threshold for LOD 1/2");
  - `lod_props` (`00BF3444`), `lod_sections` (`00BF35A0`);
  - `cull_info` / `_cullinfo`.

Lead: the Edge census (fb_run62) had no mesh nearer than about 45 m. That points to a per-mesh
screen-size or LOD test with a wrong input, rather than to portals. Screen-size culling normally drops
small far objects. Near objects vanishing means the projected size comes out wrong: a near-plane or
distance sign problem, or an overflow.

**Next for terminal A:**
1. Resolve where `screen_cull_scale` lives (the schema object at `00BF0FB0`, field +0x204) and give B an
   EA to force 0 (cull off) as a one-run test.
2. Find the per-mesh test: follow the `VisibilityPass.DepthProps` section (`01288150`, called from
   `01233BF8`) and its callees to the projected-size compare.

## 10. Cull/LOD settings and the per-frame prop list (terminal A, 2026-11-29)

**Settings object.** The reflection schema `00BED854` registers l3d render settings by field offset
(`013B8454` = float, `013B73E8` = bool, `013B748C` = int). The object is 0x510 bytes, built by
`00BF1210` (heap, factories `016FC2BC` / `016FC540`). Defaults:
- +0x204 `screen_cull_scale` = 1.0
- +0x2AC `lod_size_1` = 0.18, +0x2B0 `lod_size_2` = 0.045 (screen-size thresholds)
- +0x2A9 bool (gates the LOD fade below), +0x3DE `spu_edge_processing`, +0x3DC bool, +0x3EC `tone`
No PPU code reads +0x204 through the settings pointer (only the ctor writes it). It is probably copied
into an SPU job parameter block, or read by code that caches the pointer elsewhere. Open.
(`01272F24` reads a +0x204 float of a DIFFERENT object, [view+0x2D0]: post-process constants.)

**Frame path.** `vt[D3DRenderer_DepthMaterialProps]::vf29` (`01235D08`, r3 = renderer R) runs per
frame and calls `0128ED7C` (r3 = R+0x54E8, r4 = prop list) for the main list L = [R+0x44] and for the
sublists [L+0x1A0+4i] (count [L+0x198]). `0128ED7C`:
1. recomputes each entry's 64-bit sort key (`012945C0` with [X+0x20C8]+0x50) and sorts (`0128ED50`);
2. skips every prop whose fade byte +0x14A is 0;
3. unless byte [[X+0x14]+4] is set, runs the LOD fade `012455C8`: distance from prop +0xD0 to the
   camera (X+0x2454, or [X+0x20C8]+0x150 when byte X+0x24A4 is set), thresholds lod_size_1/2 from
   [X+0xC], writes fade bytes +0x14C / +0x14A (0xFF = opaque) and the LOD index +0x14D.
X = [R+0x54E8] = the render context. L entries: 0x18 bytes, +0 prop pointer, +8 sort key. The list is
filled before this point, so it is the visibility result.

**Runtime check (needs a relink, for B).** `BLACKLIST_DIAG_PROPS=1` (diag_hooks.cpp) wraps vf29 and
prints `[diag-props] pre|post` once per second: R, X, settings values, the cull camera, the list size,
a distance histogram (units: <500, <1000, <2000, <4500, <10000, more), the fade-byte census, and the 6
nearest props (distance, position, fade bytes, LOD info).
Decision:
- Near props (< 4500) are MISSING from the list: the visibility pass drops them, upstream of
  `0128ED7C` (SPU or PPU visibility; next follow `012336C0` -> `01233BF8` -> `01288150`).
- Near props are present with fade 0, or cam differs from the Edge census camera (-19465, -1841, -235):
  a bad camera or LOD input. Then try `BLACKLIST_LOD_SIZE=0` / `BLACKLIST_CULL_SCALE=0` (overrides
  written into the settings on every vf29 call; any one run, also usable without the census).

## 11. ROOT CAUSE CANDIDATE: occlusion queries always read 0 (terminal A, 2026-11-29)

fb_run75 `[diag-props]`: the cull camera is right (cam = view150 = (-19466, -1832, -239), matches the
Edge census), but the visible list holds only 24 props (1 under 1000 units, 0 under 500). The list is
empty before vf29 and filled inside it, by `01235108` on the render context R+0x54E8:
- `0129020C` waits for the frame's RSX label (`00BDE8B8`), then reads each prop's occlusion query
  through `00BA388C` -> `00BE6194`: value = cellGcmGetReportDataLocation(end, MAIN) minus
  cellGcmGetReportDataLocation(begin, MAIN) when the query has a begin index (+8 begin, +0xC end).
- value 0 sets bit 0x02 in prop+0x2C (occluded); otherwise the count goes to prop+0x3FC.
- `01290348` clears bit 0x02 for the next round.

Upstream breaks this twice:
1. `cellGcmGetReportDataLocation(index, location)` ignores `location` and returns the LOCAL table
   (s_report_data). The game's reports use DMA MAIN (0xBAD68000), which upstream (with our GET_REPORT
   patch) writes to guest memory at IO 0x0E000000 + offset, never to s_report_data. So it reads 0.
2. Every ZPASS report is the constant 0xFFFF, so a begin/end pair subtracts to 0 anyway.

So every queried prop is marked occluded in gameplay. The in-engine cinematics never call vf29
(no `[diag-props]` lines there), which is why they draw the near world.

Fix: `src/compat/gcm_reports/bl_report_main.inc`, applied via the cellGcmSys.c `bl_patch_upstream`
block. MAIN-location `cellGcmGetReportDataLocation` / `cellGcmGetTimeStampLocation` read the guest
record (value at +8, timer at +0). ZPASS reports carry a rising counter (step 0x100, never 0).
`BLACKLIST_ZPASS=0` restores upstream (A/B). `[gcm-report]` logs the first 8 MAIN reads.
Side effects to watch: frame timing (`00BE1404`, 3-report ring) and the GPU profiler sections now see
real timestamps and non-zero counts. Zcull reports (types 2/3) are unchanged (value 0).

**ZPASS relative to CLEAR (f04947e; terminal B A/B, out/m5/zp_rel vs zp_0).** With the absolute counter, an
end-only read (flares/coronas) was huge, so four big white star sprites filled the sky. ZPASS now
returns the counter minus its value at the last CLEAR_REPORT_VALUE(1) (NV4097 0x17C8), which the game
does issue (counter 0x4D2D00, 0x4D2E00, ...). Frame 15120: default = sky sprites gone, small flares on
street lamps; BLACKLIST_ZPASS=0 = no flares at all; both draw the full scene. BLACKLIST_ZPASS=abs keeps
the old counter. Real sample counts need D3D12 occlusion queries (renderer lane).

**fb_run77 menu abort (not caused by the report patch).** "abort() is called from 012d61fc" is
`__cxa_pure_virtual`: OPD 0x01FEF638 -> `012D3F48` (terminate handler, then abort) fills 2338 vtable
slots. The stack: LoadingFiber body `00C00598` -> `00BFA374` -> USEQInterface `0031AEE4` / vf34
`0031AD88` -> XMLParser.inl `00320A48` -> `012F3CBC` -> `012F1B24`, which calls vtable slot 3 at
`012F1CC0` (a plain bctrl: capstone prints `bdnzctrl`, but the word 0x4E9E0421 has BO=20) on
r23 = [elem+0xF0], where elem = [obj+0xC] + 4*[[obj+0xC]+0x150]. The callback object is abstract:
destroyed or not yet constructed, so this is a race. fb_run50 died at the same lr 0x012F1CC4 ("stuck
calling 0x72B73162"). It is intermittent and predates the patch. MAIN timestamps were made opt-in
(BLACKLIST_REPORT_TS=1) anyway, since they are not needed for the occlusion fix.

## 12. GPU-rendered visibility is never read back (terminal A, 2026-11-29)

fb_run79 rules out prop occlusion: the occlusion-query group holds only 12-16 far objects, and none of
them are occluded. The report fix (section 11) still matters, because flares and coronas now appear.

**Candidate chain.** vf29 -> `01235108` -> `0128E5E4` -> `0128E468` (Q = R+0x54E8 = VisibilityPass,
[X+0x2344] == Q, [Q] == X):
1. Wait for the frame's RSX label (`00BDE8B8`).
2. Map the result buffer: `00BE94FC`(J = [[Q+0x38] + 4*[[X+0x14]+0]], 0, &out, 0, 0x1010) ->
   `00BE9138`(B = [J+0x50]). B is a gmm render-target object: +0x58 pitch, +0x34 format index
   (bytes-per-pixel table 0x20033FC), +0x18 offset, +0x24 block. It returns out = {pitch, address}.
3. For object i < [Q+0x98]: word = buf[[Q+0x94] + i]. If (word & 7) != 0, the candidate
   {[[X+0x10]+0xFC][i], low byte} is appended to [Q+0x64] (8-byte entries; count [Q+0x68], capped
   by [Q+0x6C] = 0x7D00).
4. `0128D588` filters the candidates into L: prop+0xFC != 0, bit 36 of u64 prop+0x38 clear,
   `013B5178`(prop+0x108, view+0x2D0) == -1, byte prop+0x2D & [X+0x233C] != 0, then flag paths.

So per-object visibility is RENDERED by the GPU, one u32 per object, and read back by the CPU.
Our side breaks it twice:
- live-draw drops POINTS (fb_run73 [prim-drop]: prim 1, ~650 vertices, a few per frame in gameplay
  only), which is almost certainly this pass;
- live-draw never writes render targets back to guest memory.
The CPU reads stale words, so only a few objects stay visible.

**Test (renderer lane):** for a POINTS draw, fill the bound colour target's guest memory with
0xFFFFFFFF (all visible) and log its location/offset/pitch/clip/format. Expect L >> 24.
**Proper fix:** POINTS support plus a readback of that RT to guest memory before the label release.
Census: `[diag-props]   cand` (commit 1135cfc) prints [Q+0x68] and the nearest candidates.

**Correction after fb_run80 (candidate census).** The candidate array holds 245 entries, including 14
under 500 units, and they pass the simple filters. The gate is in `0128D588`: a candidate is appended
to L+0x34 (`0128E314`..`0128E41C`, 0x18-byte entries, sort key at +8) only when its flag byte has bits
0 and 1 both set ([sp+0xE0], `0128D6C8`..`0128D6F4`) and prop+0x2C == 0 (`0128E094`). Other
candidates go to the +0x2140 / +0x2160 lists of X, likely shadow views. In fb_run80 the near
candidates have fl = 0x0C, 0x02, 0x2C, 0x8C, 0x09, 0x06; only one (fl 0x0F) has both bits. The flag
byte is the low byte of the GPU visibility word, so the main-view bits 0-1 never arrive, which is
consistent with the dropped POINTS pass plus the missing readback. Note: X = [Q] = R+0x30, so
L = [R+0x44] = [X+0x14].

**Pass identified (terminal E, Claude + Codex + Gemini cross-checked, scratch/ai/d588_answer.md).**
- Branches to the skip label `0128E440`: D724 (+0xFC == 0), D73C (bit 36), D760 (`013B5178` != -1),
  D8E0 (2D & mask == 0), E09C ((+0x2C & ~0x10) != 0), E1F4 (fl & 3 != 3). Nothing else gates L.
- Writer of the words: VisibilityPass `01289F88` (and `0128AB78`). It binds RT J =
  [[Q+0x38] + 4*frame] at `0128A3BC`/`A3CC` (the RT that `0128E468` maps), optionally Clear(0xF),
  sets POINTSIZE 1.0, SetTexture(0, [Q+0x10]) (likely occluder depth), ZENABLE 0, VS id 0x46, PS id 0xD9.
  Then `01289730` -> `00BDFCB0`(dev, POINTLIST, 0, [Q+0x90]) with streams [Q+0x30] (stride 0x10) and
  [Q+0x34] (stride 0x30), then byte Q+0xD0 = 1. No blend or logic-op state is set: each word is the PS
  output. State ids follow Xbox 360 D3DRS numbering.
- Fix (live-draw): POINTS as D3D12 POINTLIST with 1-px points, plus a copy-back of the RT to guest
  memory before the label `0128E468` waits on.

**Visibility shaders (terminal E, scratch/ai/vis_shader.md).** VS 0x46 = VP 585 (6CB7E156D37C269C),
PS 0xD9 = FP 1872 (F0A70144CA9DAD4A); the ids index ShaderDefinitions.sdat (221 definitions). CGB
parameters: sHOM, bNormalVis, _depth_factor_precise.
- VP: each point lands on its own pixel (gViewportOffset + pos). It outputs the object's bbox in HOM
  UV, its min-corner depth, and the cull terms.
- FP: about 14 taps of sHOM ([Q+0x10], depth stored as RGB8 = R/256 + G/65536), take the max Hmax;
  visible = objZmin <= Hmax.
- Output byte: bit0 = in view (clip planes, screen cull, cull group), bit1 = not occluded
  (with bNormalVis), bit2 = (bit0 && camera near) || W, bit3 = W (camera inside radius), bit4 = size
  class, bits 5-7 = always 1.
Proof of the missing readback: a real word always has low byte >= 0xE0, and none of fb_run80's near
fl values do. Post-fix check: fl & 0xE0 == 0xE0 for every candidate. `0128AB78` is a different
pass (light, VP 587 / FP 1874, 4 MRT).

## 14. Pure-virtual abort on the LoadingFiber: lin reader lifetime (terminal A, 2026-11-29)
The fb_run50/fb_run77 abort (section 11) calls vtable slot 3 of the current "lin" reader. The
reader object belongs to the UE3 linear-load stack object L (strings "directlin", "lindebug"),
managed by `012F2E68` (r3 = L, r4 = name: push if non-NULL, pop if NULL; r5 = cache flag,
r6 = reader). L layout (8 slots): +0x2C[d] file, +0x50[d] u64 time, +0x90[d] name,
+0xF0[d] reader, +0x110[d] position, +0x130[d] refcount, +0x150 depth, +0x154/+0x158 cached
file/reader, +0x15C in-flight IO count (`012F3A18`, atomic inc/dec). Readers: archive vf5
`012F3CBC` and `012F3B0C` (both `012F1B24`). Vtable at 0x01BBEA54 (near "SparseFile").
The pop with refcount 1 and [file+0x44] == 0 deletes the reader (vt slot 1, `012F2FC8`) and
closes the file, and only then spins on +0x15C. The cache is never cleared. Candidates:
(a) the deleted reader is still cached and the next cached push (`012F3188`/`31AC`) reinstalls
it; (b) IO in flight on another thread; (c) a cached push shares one reader between slots d and
d+1, so popping d+1 deletes the reader slot d reads next.
`src/compat/lin_guard.cpp` (default on, BLACKLIST_LIN_GUARD=0 = off) wraps all three vtable
targets: bounded 1500 ms wait on +0x15C before a deleting pop, clears a stale cache after it,
logs `shared-slot` and `READ THROUGH DELETED READER` with every slot. BLACKLIST_LIN_LOG=1 traces
push/pop. Needs about 10 boots to see which candidate fires.
