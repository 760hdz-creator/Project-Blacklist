# Project Blacklist - STATE

Splinter Cell: Blacklist (PS3, BLUS31025 v01.00, FW 4.46) static recomp with ps3recomp. Repo started 2026-11-27.

## PAUSED 2026-12-01 ~5:45 PM (user decision: work on the Xbox 360 version first, come back to PS3 later)
Where it stands: boots, intro video, menus, first mission drawn correctly, 15-min runs stable (0 FATAL),
~16 fps (AVX2_SPU build, b81b7de: lit fb_run185 15.9 vs lit baselines 14.8-15.1 = +6%; dark runs 16.6/16.7). Files kept as is.
TO RESUME, in this order (user's preferred pace: breadth first, park small visual bugs):
1. Load every mission, list crashes / blockers (nothing past mission 1 has been tested).
2. fps: one frame in flight in rsx_live_draw (ld_flush waits for GPU idle every flush; expected +20-30%),
   then the Edge geometry SPU job (spujob_343F840C, image 36; tid 11 waits only on its run time).
3. Parked: first-mission fire-light race (some runs never light the orange fire light; same light data,
   pixels rejected, see "LIGHTING RACE" below).
Run recipe: scratch/run166.sh (FRAMETIME 700-880 s); tag every fps run lit/dark (hillside red mean > 45 at
x950-1250 y150-350 of a frame >= 18000). build/d3d12: BL_PERF_PROFILE=ON, BL_LINE_PROFILE=ON, BL_CPU_ARCH=AVX2_SPU,
BLACKLIST_GEN_JOBS=6 (12 ran the PC out of memory).

## FP PIXEL TRACER (committed effe7e6, 2026-11-30 ~9 AM ET)
Goal: find why the sandbag wall turns black (and the ambient pass leaves 81% of composite 0x0CFB0000 at 0).
The wall (0e41bae1 = corpus 1103) and ambient (d2b0b13e = corpus 0174) FPs pass fp_check on synthetic
inputs, so the black comes from the REAL inputs. Every HLSL export is `(_o == _o) ? _o : 0`: a NaN becomes black.
Tracer is on main now (tools/fp_trace/README.md): BL_FP_TRACE=<structural hash>|all, fp_harness --trace,
fp_trace.py replay/dump/synth/gpu-check, scripts/test_fp_trace.py (20 pass). Fixed today: harness 256 MB stack
(fxc 0xC00000FD on long traced shaders, a live compile needs a big-stack thread too), alias-aware r/h compare
(false fp16 divergences from 1-ulp fp32 differences), overflow = PREFIX MATCH. gpu-check corpus_f --count 10:
10/10 clean MATCH, 7/7 active mutations caught, 3 inert at pixel (0,0) (exit 1 by design, inert = check by hand).
Real wall/ambient/fill traces MATCH (first Inf wall instr 37 h3.w, ambient instr 42 r2.z = -inf, same in the reference).
NEXT: runtime part in live draw (README "Runtime integration"): BLACKLIST_FP_TRACE=<frame>:<draw>:<x>:<y>,
recompile that draw's PS with BL_FP_TRACE=<hash> on a big-stack thread, root UAV u7, read back, write
out/fp_trace/*.bin + .ucode/.ctrl/.hlsl/.meta; then trace a black wall pixel and run fp_trace.py replay.
Worktree G:\pb-tracer is obsolete (scratch notes in its _resume/).
LIVE TRACER WORKS (2026-11-30 ~11:30 AM, commits 8389f76 / 04e93c5 + this one): BLACKLIST_FP_TRACE=<key>:<frame>:<x>:<y>,
<key> = FP STRUCTURAL hash (fpstruct.py in G:\pb-tracer\_resume; the CSV key and the ucode byte hash change per
frame/build). Ambient pass struct 571c31795a1de1fb (= CSV d2b0b13e in old runs). Files: out/fp_trace/f<frame>_<key>_<x>_<y>
.bin/.ucode/.ctrl/.hlsl/.after.ppm (target right after the traced draw). fptr6 (BL_FP_FIX=15, frame 14300, pixel 568,320):
replay MATCH, 55 steps, no NaN/Inf; out[0] = (0.0023, 0.0013, 0.0012, 1) = PPM (1,0,0); composite 85.2% zero after
this draw. The ambient shader is CORRECT on real inputs: dark = albedo tex2 (0.4,0.25,0.19)^2 x ambient factor 0.142
(step 26 DP3) x sky constant ~(0.10,0.15,0.23). Exactly-0 pixels = values < 1/510 in an 8-bit view. Open: the composite's
guest format: fptr7 = guest fmt 11 (W16Z16Y16X16 FP16), DXGI 10 (R16G16B16A16_FLOAT). No quantization: the "81-85%
exactly 0" was the 8-bit PPM view of real, tiny HDR values. VERDICT: the ambient pass is not the bug. NEXT: trace the
passes after it at a black-wall pixel (light accumulation into 0x0CFB0000, then the exposure / tonemap chain: fmt 0xC
targets are RGBA8 by default, which clamps the exposure values; BLACKLIST_FP32_RT=1 made the walls black, fb_run87).
Find the tonemap FP (last draws of the frame, LD_FP_DUMP + fpstruct.py), take a black pixel from a frame dump, and
trace it with BL_FP_FIX=15 and with FP32_RT=1.
[2026-11-30 noon] Post-composite chain (fb_run99 frame 14401, light_check pipeline): 1198-1208 exposure downsample
(fmt 12), 1209-1220 light points 0xCAC0000 + adapted lum 1x1 0xCB30000; 1221 bright-pass (PSO 4889d2546418cc4f,
FP struct 6f11e7f6508c03e3) reads composite + 0xCB30000; 1222-1224 bloom; 1225 TONEMAP -> 0x0CFB4C00 RGBA8
(PSO f4b30f2c167ae6bd, FP struct 3ae1a8ca668e22a9) reads composite, bloom 0xDEB3800, LUT 0x58C5E80, 0xCB30000;
1226/1227 post to 0x0F530000. Struct hash via fpstruct.shash over out/m5/fb_run99/fp/fp_<pso>.bin.
fb_run100 (scratch/run100.sh) = FP32_RT=1 + draw CSV + LD_DRAW_DUMP at 14400: find the draw that blackens the wall.
  fb_run100 wrote NO draw dumps: LD_DRAW_DUMP needs an existing dir (mkdir it first). fb_run101 = same + dir.
  fb_run101 (FP32_RT=1) results, black left wall at target pixel 90,380 (rect 70,360,110,400):
  - tonemap trace (out/fp_trace/f14405_3ae1a8ca668e22a9_90_380.bin): composite sample = exactly 0.0, no NaN in; the
    tonemap's negative black offset (c10.y, -0.00075) -> saturate 0 -> log2 -inf -> exp2 0. Tonemap correct.
  - composite 0x0CFB0000 rect stays 0 through all 349 dumps (no light/ambient ever adds anything there).
  - G-buffer: wall = draw 427 (PSO 0e41bae12ba6a4eb terrain layer blend, 3348 verts, ct=0x1F, cmask all on)
    writes plane A 0x0CFB2400 and plane B 0x0CFB4C00 there, but plane C 0x0CFB7400 STAYS 0 in the rect
    (rest of plane C ~40 mean). Plane C 0 -> nothing lit. Suspect the wall FP's export to plane C is NaN and the
    (_o==_o)?_o:0 guard zeroes it (synthetic trace had first Inf at instr 37 h3.w).
  - wall FP struct hash f0d5c507c1e5d6d3. fb_run102 (scratch/run102.sh) = live trace of it at 90,380.
  - fb_run102: 0 invocations (first draw with the key at that frame was another terrain piece). Tracer now
    RE-ARMS on a miss (bl_fp_trace_rt.inc, up to 64 misses, no files written for a miss).
  - fb_run103 wall trace (out/fp_trace/f14400_f0d5c507c1e5d6d3_90_380.*): hit on the 3rd draw, 110 steps, exports
    0xF, no NaN/Inf. Reference gives the SAME out[2] = 0 (plane C), so the wall FP is not the cause. Side
    finding: instr 32 MUL h0.w * tc3 with the perspective flag -> HLSL multiplies by 1/w (rsx_fp_decompiler.c:404,
    from RPCS3 semantics); tc3 is a unit vector here, so the GPU value is ~385x smaller than fpref's (fpref has
    no 1/w). Only a small target-1 difference results. Who is right on the 1/w is still open.
  - Plane C 0x0CFB7400 is NOT read by the light/ambient draws (they read 0xCFB2400 BF, 0xCFB4C00 A5, 0xCFB3800),
    so the plane-C-zero lead is a red herring. NEXT = fb_run104: ambient FP 571c31795a1de1fb traced at 90,380.
  - fb_run104 ambient trace at the wall (out/fp_trace/f14400_571c31795a1de1fb_90_380.*): out[0] = 3.4e-8 (black),
    no NaN, matches the reference (fp16-level diff at instr 30). Chain: instr 19 samples G-buffer plane D
    (0x0CFB8800) = (6,6,6,1)/255, instr 20 h7 = rgb*a = 9.2e-5, instr 37 h3 = h7^2 = 8.5e-9, out = h3*c16 + ...
  - Plane D comes from the wall FP's out[3] = h8: .w = c33.x = 1/255 (constant, material id?), .xyz =
    saturate(r4/(1/255)) with r4 = max(h1, c29.x = 1e-4) (instr 91). h1 = 0 because the layer weight h3.w = 0
    (instr 72-75: h7.z = h2.w*h7.z + h6.y; instr 67: h7.z = h6.w - h6.y), and h6 = 0 because TEX unit 5
    (DXT5 1024x1024, 0x09E6D180 in fb_run101) returns R,G = 0 at BOTH UVs (instr 33 r3.xy, instr 36 r0.zw), and
    unit 0 (DXT1 albedo 0x0986CF80) returns R,G = 0 at instr 20. UVs are (-0.14, 3.13) / (-0.12, 2.61) (wrap).
    => Real cause candidate: the wall's textures hold zero/stale data when sampled (decoded once, never refreshed?).
  - fb_run105 (scratch/run105.sh): TEX_DUMP_AT=14400 (guest memory now) + TEX_WATCH=all (dump at decode time) + CSV,
    compare the wall draw's unit 0/5 decode-time dump with the frame-14400 guest data.
  - fb_run105: the wall's textures are NOT stale (decode-time hash == frame-14400 guest hash, mip 0 valid).
  - fb_run103 per-unit samples at the wall: unit 1 (DXT5 512x512) returns data, units 0/2/3/4/5 (all DXT 1024x1024)
    return 0. fb_run107 (bound_*.dds.span = full mip chain from guest memory): every streamed terrain texture in
    0x0991xxxx-0x0AA1xxxx has a VALID BASE LEVEL AND ALL-ZERO MIP LEVELS (512x512 down to 4x4: 0% non-zero);
    textures elsewhere have full chains. fb_run108 [fp-trace-unit]: the wall draw binds units 0-5 via the texture
    cache (no surface alias), filter min=6 (trilinear), control0 0x80060020 = max_lod 12, min_lod 0. The distant
    wall samples the zero mips -> G-buffer plane D floor -> ambient 3e-8 -> black. ROOT CAUSE = guest mip levels of
    streamed textures never filled. NEXT: fb_run109 = same without BLACKLIST_STREAM_BUDGET (it zeroes LEAD::Stream's
    budget floats; docs/SECTOR_STREAMING.md mentions a TextureMipsAtlas) -> are the mips filled then?
  - fb_run109 (no BLACKLIST_STREAM_BUDGET): same zero mips (25 of 83 bound textures >= 512) -> not the budget.
  - FIX (2026-11-30 ~2:30 PM, default ON, src/compat/live_draw/bl_mip_clamp.inc, BLACKLIST_MIP_CLAMP=0 = off):
    decode_guest_texture's 2D DXT path uploads only the levels before the first all-zero level (base non-zero).
    fb_run110 (DEFAULT config): wall trace units 0-5 now sample real data, plane D (0.54,0.80,0.67) instead of
    0.0255; frame 14400 right hillside/grass/guardrail textured and lit (was black), left bank still dim.
    Remaining visible: rainbow-striped poles/tree trunks (top of frame) = next texture issue. Why the guest mip
    levels stay zero is still unknown (game-side streaming path not emulated?); the clamp re-decodes the full
    chain if they ever fill (refresh hash covers the span).
  - fb_run111 (frame 14401): the blocky multicolour SANDBAGS = draw 420 (PSO 03c23fa5, 168 verts) binding
    0x0AC49880 (512x512 DXT1, guest data = part of a CHARACTER FACE, line-interleaved) and 0x0ABB4200 (256x256 DXT1,
    pure rainbow noise): the texture's memory still holds OLD assets. Same family as the zero mips: streamed texture
    data does not fully land in RSX memory. Hypothesis (advisor): a dropped GPU memory-to-memory copy (NV0039 M2MF:
    mips copied from the old allocation / defrag relocation). gcm_2d_method (cellGcmSys.c) silently returns on
    unknown methods of subchannels 2-7, so a dropped M2MF never logs. fb_run112 = GCM2D_TRACE=1: look for methods
    0x0320/0x0324/0x0328 (LINE_COUNT/FORMAT/BUFFER_NOTIFY). If present: implement NV0039 (OFFSET_IN/OUT, PITCH_IN/OUT,
    LINE_LENGTH_IN, LINE_COUNT, FORMAT, fire on BUFFER_NOTIFY, memmove order, engine_wrote), verify with span dumps,
    then BLACKLIST_MIP_CLAMP=0. If absent: log fs/AIO read destinations in local memory, SPU DMA puts, zlib output.
  - ROOT CAUSE FOUND AND FIXED (2026-11-30 ~3:50 PM): Blacklist sends NV0039 M2MF copies on FIFO SUBCHANNEL 1
    (fb_run113: 0x0184/0x0188 DMA, 0x030C/0x0310 offsets, 0x0314/0x0318 pitch, 0x031C len, 0x0320 count, 0x0324
    fmt 0x101, 0x0328 notify). Upstream cellGcmSys.c read subchannel 1 as 3D state (GCM_SUBCH1_2D default 0) and
    had no NV0039 object, so every GPU copy was dropped: streamed textures kept zero mips or old contents (face/
    noise on sandbags, rainbow poles). Fix: src/compat/gcm_2d/bl_nv0039.inc + GCM_SUBCH1_2D default 1 (CMakeLists
    cellGcmSys.c patch). fb_run114 (default config): 65536+ copies / 154 MB by frame ~14000, 0 [mip-clamp] hits,
    all 82 bound textures >= 512 have filled mips, frame 14400 clean (no rainbow poles, no blocky sandbags).
    bl_mip_clamp.inc stays as a safety net (no longer fires). Possible fps cost: copies out of render targets call
    rsx_draw_engine_guest_read (surface writeback) - compare frames/900 s with fb_run110 (16160).
  - DONE 2026-11-30 afternoon: BL_FP_FIX default 15 (fcf6e8d, fb_run115 clean), float RT/tex/alpha-ref default ON
    (d0c5d97, fb_run116 clean, 0 aborts). BL_PERF_PROFILE=ON cmake option -> [rsx-perf] lines (build/d3d12 is
    currently CONFIGURED WITH IT ON; reconfigure -DBL_PERF_PROFILE=OFF for normal builds).
  - FPS BASELINE fb_run117 (new defaults): gameplay 700-880 s = 7.9 presents/s, p50 138 ms, bimodal: 30% ~40 ms
    frames have 0 draws (repeat presents), drawn frames ~250 ms with 1707 draws: renderer draw_cpu 62.7 ms
    (37 us/draw), fetch_pack 10.3, flush 9.8, fence 9.3 -> ~92 ms renderer, ~160 ms game side (PPU waiting on
    SPU JobQueue jobs that partly run INTERPRETED, see JQ JOB OVERLAY notes). fb_run118 = SPU_INTERP_STATS=120 +
    BLACKLIST_PROF=700,880 to split the game-side time.
  - fb_run118 (SPU_INTERP_STATS): 17-33M interpreted SPU steps/s in gameplay, hot = JQ job binaries in PM image
    0x319C012A LS 0x8000-0x1B400 (the 6 lifted JQ overlays were OFF: the run recipe had BLACKLIST_JQ_OVERLAY=0).
  - fb_run119 = fb_run117 WITHOUT BLACKLIST_JQ_OVERLAY=0 (overlays on, the code default): 10.3 presents/s (was 7.9),
    p50 127 ms, frame 17984 in 900 s, 0 FATAL/stuck/pure-virtual/spu-depth, image correct. RECIPE CHANGE: drop
    BLACKLIST_JQ_OVERLAY=0 from every run from now on (it was a session-B A/B baseline that got copied around).
    Drawn frame ~128 ms = draw_cpu 48 ms (~1250 draws, ~38 us/draw) + fetch_pack 8 + flush/fence 6-12 + ~60 ms game;
    plus ~40% of presents are EMPTY (0 draws, ~40 ms) between drawn frames: check bl_present_pace (A/B
    BLACKLIST_PRESENT_PACE=0) and whether the guest flips twice per update.
  - PACER (0c57037 + 963bf57): bl_present_pace.inc paces only light frames (1..128 packets) and empty presents
    after a light frame. Gameplay fb_run124 11.9 presents/s (was 10.3); video fb_run123 <8 ms 0.0% (smooth).
  - HOSTPROF (963bf57): BLACKLIST_HOSTPROF=<from>,<to> -> out/hostprof.txt; python scripts/hostprof_sym.py
    out/hostprof.txt build/d3d12/ProjectBlacklist.map (needs -DBL_PERF_PROFILE=ON build, which adds /MAP).
    fb_run125 (720-780 s gameplay): render/FIFO thread (unnamed) RUNS only 36% (rest waits); of its samples:
    texture_srv_slot 11.3% (linear scan of ~2800 cache entries per unit per draw), sink_end_impl 4.7%,
    texture_content_hash 4.3% (per-frame full-span rehash of every used texture), get_pso 2.9%. SPU "spurs pm"
    threads ~50% running each, 16% of samples in spu_lockline_lock (atomic reservation contention), spu_wrch 8%;
    "spurs jc 0" 72% running, VCRUNTIME (memcpy) 22%. PPU threads mostly waiting.
  - fb_run126 (cb8a442, bl_tex_hint.inc): draw_cpu 53.5 -> 32.0 ms per drawn frame, 12.8 presents/s (was 11.9),
    p50 120 ms, 0 problems.
  - RESUME HERE (2026-12-01 ~12:05 AM, single terminal): read the "fb_run149" / "fb_run150" entries below
    (search "fb_run150"). The 4 non-"bin2" JQ job overlays (0x1E25080 = tid 11's job) are lifted and committed;
    tid 11's JQ wait is gone (5355 -> 1 ms / 10 s). NEXT: scratch/run151.sh x2 (true-default fps vs
    fb_run147/148 13.6-14.0) then scratch/run152.sh (PROF + HOSTPROF): find the new limit, starting with tid 11's
    0x00BF52A4 counter wait (func_00BF529C, obj [0x02003D70]). src/gen/spujob is generated (ignored): rerun
    .venv/Scripts/python scripts/lift_spujob.py game/PS3_GAME/USRDIR/EBOOT.elf on a fresh checkout.
  - RESUME HERE (2026-12-01 ~9 AM, single terminal; AI naming finished + README updated, 38c7102):
    fps with the 4 lifted JQ overlays, TRUE DEFAULTS: fb_run151 12.8 fps (p50 69.9, drawn >=55 ms 1238), fb_run153
    13.9 (p50 63.2, drawn 1351), 0 FATAL both -> mean 13.35 = same as fb_run147/148 (13.6/14.0): the overlay fix
    removed tid 11's JQ wait but gave NO fps. fb_run152 (PROF 760-820 + HOSTPROF 720-780, 12.7 fps): tid 11 =
    40.3% 0x00BF52A4 (was 20.5%) + 48% RSX label waits (0xBDE8D8 via 01290128 28.2%, 0129023C 17.7%, 0128E98C 2.2%);
    main tid 6 = 50.5% worker event wait (idle) + 33.1% label wait 0xBDE8D8 via 0x00BE62BC (was 11%). Host: render
    thread (unnamed) runs 29% (sink_end_impl 5.3%, get_pso 3.8%, vertex_remap_build 1.9%, tex hash 1.5%);
    "spurs jc 0" runs 61% (memcpy 15%, spu__x4_fa_fix 5%, jobs spujob_343F840C4887F4E4_*); "spurs jc 1" 8%;
    3 "spurs pm" ~44% each (spu_lockline_lock 13%, spu_wrch 9%). => game waits on RSX AND on SPU, render
    thread idle 71%.
    0x00BF52A4 = func_00BF529C(obj): while (*(u32*)[obj+4] != 0) usleep(1) (lwarx read). Called from
    func_00BEC3E4 (single caller 0x00BE13CC) for obj = [0x02003D70] then [0x02003D74]; the lr says the first.
    Both are stored by func_00BEC00C (s:DecalHash) next to s:SPURingBuffer setup (0x21F2xxx statics) -> tid 11
    waits for an SPU ring buffer to DRAIN. Lead: cellSpurs.c jc_thread runs a job chain's jobs SERIALLY on one
    host thread ("one virtual SPU", SYNC = no-op); the PS3 runs them on up to 5-6 SPUs. If the ring consumer is
    jc 0's chain, running independent jobs between SYNCs in parallel would cut this wait.
    fb_run154 (scratch/run154.sh, 420 s, PS3_WAIT_OBJ=BF52A4): obj + counter address. Then
    PS3RECOMP_SPU_PUT_WATCH=<counter ea> to see which SPU job writes it.
    fb_run154: obj 0x114611F0, counter EA [obj+4] = 0x114DFA50 (36 pending). Heap address: NOT stable between
    runs (fb_run156: obj 0x1141F680, counter 0x1142DC30). fb_run155 (PUT_WATCH + PPU_WWATCH at 0x114DFA50) saw
    only boot-time PPU writes (other data at that address that run). Both jc chains (0x112C6700, 0x113AE300) are
    created with maxContention=1, so the PS3 also runs their jobs serially: parallelising the chain is wrong.
    fb_run156 SPU_JOBPROF=20: per 20 s, image 36 = spujob_343F840C4887F4E4 125,800 jobs, 15.25 s (0.12 ms/job,
    ~76% of one core), image 53 51,500 jobs 2.1 s, image 29 145 jobs 0.08 s. => image 36 throughput is the
    SPU-side limit.
    FIX TRY (CMakeLists spurs_job.c patch, built 9:06 AM): spu_run_spurs_job did per job calloc(256 KB) +
    spu_context_init of a stack context (memset 256 KB) + memcpy ls->ctx.ls 256 KB + memcpy ctx.ls->s_job_ls
    256 KB + free. Now: one _Thread_local spu_context per host thread (nested job -> own malloc), LS built
    directly in ctx.ls (`#define ctx (*bl_cp)` for the rest of the function, #undef after), s_job_ls copy only
    when the job posted an outbound (intr) mailbox (the SPU printf service is its only reader);
    BLACKLIST_JOB_LS_COPY=1 = always copy. fb_run157/158 (scratch/run157.sh, run158.sh) = fps A/B vs fb_run151/153.
    RESULT: fb_run157 15.0 fps (p50 57.7, drawn >=55 ms 1382), fb_run158 15.1 (p50 55.7, drawn 1363), 0 FATAL /
    stuck / pure-virtual; vs fb_run151/153 12.8/13.9 (p50 69.9/63.2, drawn 1238/1351) = +13% fps. Frame 21840
    identical in content to fb_run153 (same scene, no artefacts). DEFAULT ON (committed). NEXT: re-PROF (as
    run152) to see whether tid 11's 0x00BF52A4 drain wait shrank and what limits now; then image 36 itself
    (0.12 ms/job: memcpy staging of io/cache lists, spu__x4_fa_fix 5% = slow path of spu_fa when a lane is
    denormal/large-gap).
    fb_run159 (PROF+HOSTPROF after ff003dd, 14.7 fps with profilers): tid 11 still 41.3% 0xBF52A4 + 45% label
    waits; main 33% label. Render thread now runs 46% (sink_end_impl 11.2%, get_pso 5.4%, vertex_remap_build
    5.3%, tex hash 1.8%) -> the renderer is the main limit. jc 0's remaining "running" is mostly ntdll (chain
    polling), jobs themselves are small now.
    HOSTPROF BUG fixed (src/compat/host_prof.cpp): the "busy thread gets every RIP" test compared with ALL
    threads' samples, so every thread printed only its top 20 RIPs; per-function numbers of fb_run125-159 are
    top-20-only. Now: running >= 2% of the thread's own samples.
    NEW: -DBL_LINE_PROFILE=ON (CMakeLists): /Z7 on the patched rsx_live_draw.c + /DEBUG:FULL /OPT:REF /OPT:ICF
    -> build/d3d12/ProjectBlacklist.pdb (447 MB); `hostprof_sym.py ... --lines sink_end_impl [--thread X]`
    prints samples per source line (llvm-symbolizer). build/d3d12 is configured with it ON now.
    fb_run160 (scratch/run160.sh) = HOSTPROF only on that build -> line view of sink_end_impl / get_pso.
    fb_run160 (14.2 fps, HOSTPROF): render thread runs 62% with full RIP lists: rsx_vertex_remap_build 9.9%,
    sink_end_impl 8.8% (line 7701 = 68%: per texture unit linear scan of up to 1024 surfaces), get_pso 6.9%
    (line 4986 = 76%: byte FNV of render_state_t), vertex decode/fetch ~13%, nvwgf2umx 3.5%, gcm walker ~5%.
    FIXES (CMakeLists patches): surface bloom (65,536 bits of created (location, offset); scan skipped when clear;
    BLACKLIST_SURF_BLOOM=0 = off), one-entry render_state memo in get_pso (same key value), and
    rsx_vertex_compact.c remap probe mask = this draw's table size, not the high-water capacity.
    fb_run161/162 (bloom + memo): 14.8 / 15.0 fps vs 15.0 / 15.1 -> NO fps change (drawn +1%), image OK.
    => render-thread CPU is not the frame limit now. [rsx-perf] per drawn frame (~110-124 ms): draw_cpu 26-39,
    fetch_pack 9, flush 7-19 + fence 7-19, readback=3 (bl_points_vis.inc: one synchronous flush per POINTS
    draw). ld_flush is FULLY SYNCHRONOUS (Close, Execute, Signal, wait for idle): CPU recording and GPU execution
    never overlap, the present waits the whole GPU frame. BIG LEAD: keep 1 frame in flight (wait the previous
    frame's fence at present; needs double command allocators and ring/retire/readback/guest-writeback paths
    that today assume idle after every flush). Deferring the 3 points readbacks alone saves only submit
    overhead because nothing overlaps anyway.
    fb_run163 (+ vertex remap patch): 14.8 fps, p50 59.9, drawn 1402, 0 FATAL, image OK. All three renderer CPU
    patches are fps-NEUTRAL (kept: exact, cheaper). Avg draw_cpu per [rsx-perf] line 16-17 ms either way.
    RESUME HERE (2026-12-01 ~3:10 PM): tid 11 drain wait SOLVED as a question: the obj at [0x02003D70] is the
    game's Lead job-chain wrapper (ctor core.h func_00BF5174, called from Main.cpp LeadSpursJobChain 00BF1858);
    obj+0x30 = CellSpursJobChain, [obj+4] -> u64 {hi32 pending jobs, lo32 pushes} (func_00BF5084 adds, jobs take
    off); func_00BF529C spins (sys_timer_usleep(1) = QPC spin + SwitchToThread, no sleep latency) until hi32 == 0.
    Probe BLACKLIST_JTS_PENDING=<s> (src/compat/spurs_jts/jc_jts_step.inc, off by default), fb_run165: while the
    walker idles on a JTS the pending count is 0 (0-1 ms per 20 s window; jc 0x112C6700 idle 4.6 s / 20 s, jc
    0x113AE300 idle 17.3 s / 20 s). => tid 11 waits only while the Edge geometry job (image 36, spujob_343F840C)
    RUNS: its speed is the limit (fb_run164 HOSTPROF: jc 0 66% busy, hottest loop spu_func_000072DC 11.5% = 23
    shufb + 16 fma per pass).
    AVX2 (CMakeLists BL_CPU_ARCH; upstream already adds -msse4.1 PUBLIC). DEFAULT NOW AVX2_SPU (AVX2 on the lifted
    SPU sources + ps3recomp_runtime only): fb_run168/169 16.7 / 16.6 fps, p50 51.5 ms (vs 14.8-15.1, p50 ~58),
    0 FATAL. Full AVX2 (game too) fb_run165/166 16.0 / 16.2: no better, not used. SPU float helpers are
    bit-identical under AVX2 (test_spu_float_exact 1.2e9 lanes + vector_scalar 16.7e6 lanes, clang-cl -mavx2: 0
    mismatches).
    LIGHTING RACE (pre-existing, NOT caused by AVX2): at gameplay start (~frame 62*240) the first-mission scene
    switches from the dark cutscene look (Sam a black silhouette, hillside moonlit grey) to the orange fire-lit
    look. In some runs the switch never happens and the whole run stays dark. Scan of fb_run120-169 at frame
    ~18000 (hillside red mean > 45 = lit): dark in 131 134 138 141 144 151 152 159 166 168 169 (151 = true
    defaults), lit in the rest. Faster builds may hit it more (3 of 5 AVX2 runs) - small sample.
    fb_run170/171 (scratch/run170.sh, 171.sh) = draw CSV + per-draw dumps at frame 17280 to diff a lit run vs
    a dark one (tools/light_check pipeline / lights): find which light / exposure draw differs, then why.
    fb_run170 (lit) vs fb_run172 (dark), draw CSV + per-draw dumps at frame 17281: same pass structure; composite
    0x0CFB0000 ends at mean 4.2 (lit) vs 2.5 (dark). ONE LIGHT is the gap: lit draw 906 (39-vert light volume,
    decoded_hash 48eb685e40e38383, dfunc 0x206 cullface 0x405 blend 1, 8x8 textures at slots 6/8-12) adds +1.77;
    its partner in the dark run, draw 935 (same geometry/state/texture layout), adds 0.00. => the light IS drawn
    in the dark run but contributes nothing: its constants (folded into the FP as inline constants) or its 8x8
    textures differ. pso_key / frame_diff alignment is useless across runs (keys include surface addresses).
    fb_run175-178 (scratch/hunt_fp.sh) = CSV + LD_FP_DUMP until one lit + one dark run: compare that draw's FP
    inline constants (light colour/intensity).
    fb_run175 (lit) vs fb_run179 (dark) LD_FP_DUMP: the light's FP (lit key 680afc2ceca2f1ec, dark 633cf1f351907aad)
    is identical except the camera position constant (instr 7-10) and unused junk lanes (instr 42 z/w): same
    light colour (instr 68: 3.24, 2.30, 0.30 = orange fire light), same light pos/radius (instr 34:
    -19266.8, -2172.9, -164, r=1900). fb_run183 (lit) vs fb_run184 (dark) BLACKLIST_TEX_DUMP_AT=17283: the 8x8
    textures at slots 6/8-12 are byte-identical (white / zero / ff000000). => same light, same data: its pixels
    must be rejected by the stencil/depth mask (the light is a pair of draws: first adds 0, marks stencil? then
    the shading draw dfunc 0x206 GEQUAL). Next if resumed: compare per-pixel zeta/stencil around draws 853/906
    (fb_run170) vs 876/935 (fb_run172), or the VP constants (const_hash differs; light volume transform).
    PARKED 2026-12-01 ~5:25 PM (user wants faster breadth-first progress).
    FPS CAVEAT (advisor): fb_run168/169 (16.6/16.7) were DARK runs, baselines 157/158/163 LIT. Dark vs dark:
    166 16.2 vs 168/169 16.6/16.7. Tag every fps run L/d (hillside red mean > 45 at x950-1250 y150-350) and get a
    lit AVX2_SPU FRAMETIME run before quoting 16.5.
    RESUME HERE (2026-12-01 ~11:15 AM): baseline now ~15 fps (fb_run157/158/161/162/163: 15.0 15.1 14.8 15.0
    14.8). NEXT candidates: (1) 1 frame in flight in rsx_live_draw (see BIG LEAD above; large, needs care);
    (2) tid 11's SPURingBuffer drain wait 0x00BF52A4 (41%): find the decrementer (address changes per run:
    resolve [[0x02003D70]+4] at runtime in a compat diag, then arm a watch); (3) image 36 job cost.
    build/d3d12 is configured BL_PERF_PROFILE=ON + BL_LINE_PROFILE=ON.
  - (older) RESUME HERE (2026-11-30 ~8:30 PM, single terminal). World renders correctly (NV0039 fix), stable 900 s runs.
    Gameplay ~12.8 presents/s (~7-8 drawn frames/s). Run recipe: the standard one WITHOUT BLACKLIST_JQ_OVERLAY=0
    (scratch/run124.sh is the template; add BLACKLIST_FRAMETIME=700,880 for fps, BLACKLIST_HOSTPROF=720,780 for
    the sampler). build/d3d12 is configured with -DBL_PERF_PROFILE=ON ([rsx-perf] lines + /MAP); fine for dev.
    fps queue, in order:
    1. DONE / CLOSED 2026-11-30 ~6:40 PM (lock instrumentation, src/compat/bl_lockline_stats.inc):
       BLACKLIST_LOCKLINE_STATS=<s> prints per call site (rva; symbolize with build/d3d12/ProjectBlacklist.map,
       VA = 0x140000000 + rva) acquires/contended/wait/hold, plus PUTLLC per line (resv lost, unchanged data)
       and every 2^18th commit's changed words. Costs ~5% fps when on (fb_run127 12.2 vs fb_run126 12.8).
       Finding (fb_run127-130): 3-4M acquires/s all run; 85% = PUTLLC (spu_wrch+0x1268), ~13% PUTLLUC
       (+0x1075); GETLLAR slow path and PPU coherent stores are negligible. ALL PUTLLCs hit ONE line,
       0x11390A00 = the JobQueue header: 7 JQ policy modules (img 832307498) take/release a spinlock bit
       (word +0x64, 0x00010800 <-> 0x00018800; take pc 0x1A50, release pc 0x2F20) ~1M times/s, 68% of
       PUTLLCs fail (reservation lost), unchanged-data commits = 0. Lock held <= ~27% of wall time (UPPER BOUND: the hold includes the
       instrumentation, review estimate >= 30% inflated), 50% of
       acquires contended, s_coh_n 7 (no leak). SHARDING IS USELESS (one line).
       A/B fb_run131 BLACKLIST_PUTLLC_BACKOFF=1000 (pauses after a failed PUTLLC, default 0): lock wait
       7.1 s -> 0.75 s per 10 s, PUTLLC fails 68% -> 13%, fps 12.2 -> 12.6, p50 124 -> 120 ms. Small: the
       lock is NOT the frame's critical path. Backoff left OFF (gain within ~noise; not stability-tested).
    CRITICAL PATH (fb_run132, 2026-11-30 ~6:55 PM): BLACKLIST_RENDER_DELAY_MS=20 (bl_present_pace.inc, busy-wait
       before presenting a frame with > 128 packets; A/B only) vs fb_run126: drawn-frame p50 120.4 -> 138.1 ms
       (+17.7 of 20), drawn frames 1407 -> 1247 in 700-880 s. The present is ~90% on the critical path:
       render-side savings count ~1:1 only until another path becomes critical (slack unmeasured); restoring
       game/render overlap would be worth more. Caveats: the delay busy-waits (burns a core; a Sleep variant
       would rule out CPU stealing), and "> 128 packets" counts all packets_seen (queued + movie + qfull).
       Review 2026-11-30 ~7:45 PM (Fable, independent): PUTLLC stats note ran a memcmp + 2 calls on the
       DEFAULT path (fixed: gated by bl_lls_active / bl_putllc_backoff_n); BLACKLIST_LIN_GUARD=0 now also
       skips installing the wraps; 4-lane hash correct (3.6x in a standalone bench) but its in-game gain is
       unmeasured (fb_run134 confounded with lin_guard returning).
       fb_run135 smoke (stats on, 200 s): clean, same PUTLLC picture. fb_run136 (ALL gates off incl.
       BLACKLIST_LIN_GUARD=0, review fixes): 0 FATAL/hang, same gameplay reached, but 12.0 fps p50 127.2 vs
       fb_run126 12.8 / 120.4 (frame counter at 700 s 16884 vs 17140). Unexplained -6%: fb_run137 = exact
       repeat for run-to-run noise; if still ~12.0, bisect (hash lanes, lock wrapper) before the RSX label work.
       fb_run137 repeat: 12.1 fps, p50 126.1, 0 FATAL. fb_run138 = OLD code (cb8a442) rebuilt now, same recipe.
       fb_run138 (cb8a442 = fb_run126's code, rebuilt, same recipe): 11.5 fps, p50 125.9, 0 FATAL.
       VERDICT: NO REGRESSION. fb_run126's 12.8 was an outlier; noise ~+-0.5 fps (~4%) between identical runs.
       Current code (flags off) 12.0 / 12.1. Use >= 2 runs per config for any fps claim < ~8%.
       (Tree was temporarily at cb8a442 for this; restored ~8:25 PM and checked against the backup patch.)
       Note: the "empty presents" are < 8 ms (37.6% of presents), not ~40 ms as written above.
       EXTENSION CAP BUG (fixed e00840a, ~7:10 PM): port_extension.cpp took 8 registrants, silently. Link order
       paths, diag, fiber, frametime, fs_guard, patches, shims, host_prof filled it once host_prof landed
       (963bf57, 4:52 PM): LIN_GUARD WAS OFF in fb_run125..133, and BLACKLIST_PROF / BLACKLIST_WATCHDOG never
       started (fb_run133 has no [PROF]). Cap 32 + "[port-ext] registry full" warning. fps numbers of
       fb_run125-133 are without lin_guard (fb_run124 and older had it).
       Texture hash: 4 FNV lanes (CMakeLists rsx_live_draw.c patch), first in fb_run134.
       fb_run134 (cap fix + 4-lane hash, PROF 760-820): 12.1 fps, p50 124.4 (vs 126: 12.8 / 120.4, but 126 had
       NO lin_guard, so not a clean A/B of the hash; 0 FATAL). PROF now works. Main tid 6: 66.5% lr 0x00197050
       (inside func_00197048, fiber scheduler body; fiber samples print separately), 16.4% lr 0x00BDE8D8;
       guest render tid 11: 46% lr 0x00BDE8D8, 21.8% 0x00BF52A4, 18.7% JQ wait 0x481030D8.
       0x00BDE8D8 = func_00BDE8B8(obj, target): label = cellGcmGetLabelAddress([obj+0x6710] & 0xFF), then
       while (label < target) sys_timer_usleep(100) (syscall 0x8D; Windows path = precise QPC spin, no
       oversleep). => the game WAITS ON AN RSX LABEL ~16% (main) / 46% (tid 11): that is the serialization.
       NEXT: which label index and target value, and WHEN live draw writes it (at FIFO parse time, or only after
       a D3D12 fence / sync flush?). PS3_WAIT_OBJ=BDE90C... (lr of the usleep is inside, use PS3_POLLTOP=10
       to confirm the site), then the label write path in rsx_live_draw / cellGcmSys.
       fb_run139 (PS3_WAIT_OBJ=BDE8D8): the wait is LABEL 252 (0x20000FC0 = label base + 252*0x10), value 0x209,
       target 0x20C (= sequence counter at [0x11849CDC+8]): the game runs ~3 releases ahead of the RSX and then
       blocks. Labels are written by the FIFO walker (cellGcmSys.c gcm_3d_method -> rsx_process_method 0x1D70)
       when it REACHES the release, i.e. after executing every draw before it on the render thread. => the frame
       limit is render-thread throughput (draw_cpu + fetch_pack + flush/fence waits inside the walk). Callers of
       func_00BDE8B8: 0x00BE62BC (main), 0x01290128 / 0x0129023C / 0x0128E98C (tid 11).
       NEXT: fresh BLACKLIST_HOSTPROF of the render thread (fb_run140), then cut its top costs; check whether
       the walker blocks on D3D12 fences mid-frame (sync flushes) - each such wait delays label 252 directly.
       fb_run140 HOSTPROF (720-780): render thread (unnamed, tid 35904) RUNS ONLY 24% (sink_end_impl 5.8%,
       get_pso 3.2%, texture_content_hash 0.9% - was 4.3%, the 4-lane hash works); "spurs jc 0" 69% running
       (24% memcpy); PPU threads mostly wait. So the render thread is IDLE while the game waits on label 252.
       Why: the walker (main.cpp frame_clock) sleeps in cellGcm_fifo_kick_wait(4) between drains, and nothing
       kicks it when the game flushes put - lifted code stores put with the INLINE vm_write32 (ppu_memory.h:199,
       no hook; PS3RECOMP_GCM_PPU_PUT_KICK only sees out-of-line stores). GCM_SEMA_ACQUIRE is off (acquires do
       not block the walker). timeBeginPeriod(1) is set (the 4 ms is real).
       TEST: src/compat/label_kick.cpp, BLACKLIST_LABEL_KICK=1 replaces the cellGcmGetLabelAddress HLE (NID
       0xF80196C1, same return value) with one that SetEvent()s the walker's kick event (the wait function
       func_00BDE8B8 calls it first; it is a direct bl, so a registry wrapper would not run). Prints call
       counts every 10 s. fb_run141 = A/B vs fb_run136/137.
       fb_run141 (LABEL_KICK=1): 13.1 fps (vs 12.0/12.1), p50 84.4 (vs 126-127), presents 2358 vs 2183, drawn
       frames (>= 55 ms buckets) ~1401 vs ~1355 (+3-4%), frame counter at 700 s 18585 vs 16884/17033 (+9%:
       boot/loading faster too), multi=51, 0 FATAL. ~300 GetLabelAddress calls/s (~40 label waits per drawn
       frame). fb_run142 repeat: 13.4 fps, p50 88.3, counter at 700 s 18558, 0 FATAL. CONFIRMED (+~10% vs
       12.0/12.1, 2 runs each). NOW DEFAULT ON (BLACKLIST_LABEL_KICK=0 = off); fb_run143 60 s no-env smoke:
       "[label-kick] on", 0 FATAL.
       (was RESUME HERE 2026-11-30 ~9:25 PM; all of this is COMMITTED now, 2026-12-01 ~12:05 AM): CMakeLists.txt
       (4-lane hash, gated PUTLLC note/backoff), bl_lockline_stats.inc, lin_guard.cpp (=0 skips install),
       port_extension.h, label_kick.cpp (new), STATE.md. NEW FPS BASELINE fb_run144 (TRUE DEFAULTS, lin_guard
       on + kick on): 13.2 fps, p50 86.8, counter at 700 s 18511, 0 FATAL (lin_guard costs nothing visible).
       (lin_guard printed nothing when on; "[lin-guard] on" line added ~9:50 PM to prove install from fb_run146.)
       BLACKLIST_FIFO_IDLE_MS=<ms> (main.cpp walker idle wait, default 4, A/B): fb_run145 =1: 13.9 fps, p50 83.6,
       counter at 700 s 19437 (+5%), drawn frames ~same (1403 vs 1387), 0 FATAL. Edge of noise: fb_run146 repeat.
       fb_run146 (=1, "[lin-guard] on" confirmed): 13.8 fps, p50 69.7, counter 19462, drawn ~1455, 0 FATAL.
       CONFIRMED +~5%: DEFAULT NOW 1 ms (BLACKLIST_FIFO_IDLE_MS=4 = old).
       fb_run147 NEW TRUE DEFAULTS, no env: 13.6 fps, p50 82.0, counter at 700 s 19415, 0 FATAL, kick + lin-guard on.
       fb_run148 (new defaults + PROF + HOSTPROF): 14.0 fps, p50 85.3, 0 FATAL. Guest: main tid 6 label wait
       0xBDE8D8 11.1% (was 16.4%); render-submit tid 11: label waits 39.6% (was 46%), JQ WAIT 0x481030D8 24.4%
       (was 18.7%), 0xBF52A4 20.5%. Host: render thread (unnamed) runs ~21%; "spurs jc 0" 75% running; 5 "spurs
       pm" ~50% each (JQ header spin, see item 1). => next limit shifts to the JobQueue: tid 11 waits for JQ
       jobs. NEXT: which JQ jobs tid 11 waits on and how long each takes (BLACKLIST_DIAG_JQ / SPU_INTERP_STATS
       for still-interpreted job binaries -> add to lift_spujob.py OVERLAYS); what "spurs jc 0" runs (24%
       memcpy) and whether the frame waits on it.
       fb_run149 (2026-11-30 ~11:25 PM, BLACKLIST_DIAG_JQ=2 per-port stats [new, diag_hooks.cpp] +
       SPU_INTERP_STATS=60; ~12 fps = diag overhead, not a baseline): tid 11's JQ wait = func_01249A6C ->
       cellSpursJobQueuePort2Sync(port 0x113F3700); in gameplay that port runs ONLY job binary 0x01E25080,
       276 jobs / 10 s, sync wait 5355 ms / 10 s (~53% of tid 11), max 90 ms. Other ports (tid 6): 0x021F1A00
       (0x01E4F780 lists), 0x167D2700 (0x01E7AE00), 0x12E27800 (0x01E6FC80), 6 ports of 0x01E9F080/0x01E9CF80/
       0x01E67200 (~80k syncs/10 s each, ~50 ms wait) - all small. Interp: 24M steps/s, pages credited to PM
       image 0x319C012A LS 0x9000-0x1B400 (= no resident overlay). ROOT CAUSE: 0x01E25080 is a JOBCRT Ver14 job
       WITHOUT the "bin2" tag at +0x20 (a5 padding instead); the OVERLAYS scan required "bin2" and missed 4
       binaries: 0x1E25080 0x15080, 0x1E3A880 0x3720, 0x1E3E200 0x111C0, 0x1E6A880 0x50B0 -> all interpreted.
       Added to lift_spujob.py OVERLAYS (LSA 0x7C00 assumed; verified region = safe if wrong: check [spu-ovl]).
       tid 11's other wait 0x00BF52A4 (20.5%) = func_00BF529C(obj): while ([obj+4] != 0) usleep(1); obj =
       [0x02003D70] (set by func_00BEC00C, "DecalHash"?): a completion counter, maybe a JQ job: re-PROF after.
       (FNV note: lift_spujob.fnv1a64 uses basis 1469598103934665603, NOT the standard 0xCBF29CE484222325;
       compute fingerprints with the script's own function.) Lifted: 982 / 132 / 689 / 159 functions.
       fb_run150 (same diag env + the 4 overlays): interp 20-24M -> 1-3M steps/s; tid 11's port (0x11435B80
       this run, still only 0x01E25080) Port2Sync wait 5355 -> 1 ms / 10 s, max 90 -> 0.01 ms. 0 FATAL.
       13.8 fps WITH diag on (fb_run149 ~12), p50 62.7; drawn frames (>= 55 ms) ~1409 vs fb_run147 ~1438:
       the frame limit moved elsewhere. fb_run151 = true defaults fps, fb_run152 = PROF + HOSTPROF (as 148).
       fb_run151 STOPPED by the user mid-run (~12:00 AM 2026-12-01); fb_run151/152 results invalid / not run.
       NEXT when resumed: scratch/run151.sh (fps, 2 runs) and scratch/run152.sh (PROF) as planned.
       Session total today: 12.0-12.1 -> 13.8-13.9 fps (+~15%); counter at 700 s 16884-17033 -> ~19450. Next fps ideas: (a) the walker still idles
       4 ms when no label wait kicks it: also kick on the game's put flush (find libgcm's inline flush site, or
       poll put every ~0.5 ms); (b) drawn frames only +4%: render thread busy time (sink_end_impl, get_pso);
       (c) "spurs jc 0" 69% busy (24% memcpy) - check if the frame waits on its job chain.
       NEXT (old): what the guest waits on while the render thread works (BLACKLIST_PROF 700,880: main tid 6 waits on
       RSX label / flip / JQ?), then texture hash (2) and draw_cpu.
    1-old. spu_lockline_lock = ONE global spinlock (external/ps3recomp/runtime/spu/spu_coherency.c:50) for every SPU
       GETLLAR/PUTLLC and every coherent PPU store; ~16% of each "spurs pm" thread's samples. Idea: shard by
       1 KiB block (a bitmap byte covers 8 lines = 1 KiB, so one shard per byte keeps the bitmap RMW safe);
       the SPU-context table written under the lock needs its own lock. Patch via src/compat, upstream
       untouched; verify with stability runs (lin_guard/pure-virtual counts) before fps.
    2. texture_content_hash (4.3%): full-span rehash of every used texture every frame -> hash only when the
       guest wrote the range (write tracking) or sample-hash big textures.
    3. sink_end_impl 4.7%, get_pso 2.9% (render thread).
    4. Who is the critical path: render thread runs only ~36%, PPU threads mostly wait (JQ jobs / RSX labels):
       re-run BLACKLIST_HOSTPROF after 1-2 and compare.
    Then: level transition test, write-up of reusable PS3 findings (memory: ps3-recomp-reference-goal).
  - NEXT (old): re-test BL_FP_FIX bit 2 (_rsx_q16) with the mip clamp (its "black wall" was likely this bug), then
    rainbow poles, then fps (3 sync flushes/frame).
  - Side fix (fb_run107, default ON, src/compat/live_draw/bl_dxt_surf_alias.inc, BLACKLIST_DXT_SURF=0 = off): DXT
    texture units were bound to stale gen=0 render surfaces at the same address (4096+ hits by frame 12483, e.g.
    0x08215700 128x128 -> 640x1 RT). Not the wall's cause; visual effect not checked yet.
  - CAUTION: kill the previous game before launching the next (fb_run104 was still running when fb_run105 first
    started at 12:50 PM; both killed, fb_run105 restarted alone).

## SINGLE-TERMINAL RESUME (2026-11-29 ~6 PM; lanes A-E folded back into one session)
One terminal now does everything (static analysis, builds, runs). The lane rules below are history.
Read the "E handoff", "B handoff" and "C HANDOFF" blocks for detail. Order of work (user plan: playable
first, 60 fps last):
1. WAIT for the detached driver (scratch/handoff_driver.sh, exe = 739c591): no game run or relink until
   out/m5/handoff_driver.log says "all done" (~8:20 PM).
   [2026-11-29 5:50 PM] A leftover boots_lin.sh 10 loop (5:17 PM) ran alongside the driver until killed at
   ~5:47 PM: b2-b5 had two games at once writing the same log -> INVALID, dropped (user: not used). Verdict =
   b1 + b6-b10. The summary's 'waited' column is a false hit on the '[quit] ... waited 0 ms' line; count
   real lin-guard waits with grep '^\[lin-guard\].*waited'.
   Float fixes written, NOT built yet (default off): src/compat/live_draw/bl_float_rt.inc (BLACKLIST_FP32_RT=1:
   fmt 0xC exposure chain as FP16, was RGBA8; BLACKLIST_ALPHA_REF_FIX=1: upstream rsx_fp_alpha_ref checks
   formats 14-16 instead of 11-13) and bl_float_tex.inc (BLACKLIST_FLOAT_TEX=1: raw FP16/FP32 data textures,
   e.g. 512x1 0x0CA80000 read by the light pass; was clamped RGBA8). CMakeLists pairs dry-run clean (44/44).
   [2026-11-29 7:45 PM] DRIVER RESULTS. Boots b6/b7/b8 clean (gameplay, 0 aborts, 0 [lin-guard]); b9 FATAL
   'stuck calling 0x01BD06A0' at frame ~2272, b10 stalled (WAIT_SIGNAL loop) after the same event: HAL worker stop
   race, NOT the lin_guard cause. Owner stop 0x00196B24 sets quit (obj+0xA7), wakes the worker (port obj+0xBC),
   waits on queue obj+0xAC for the worker's done (port obj+0xB0, sent at 0x00197438 after OnExit vtable+0x18)
   without checking the rc, then tears the object down (vtable+0x08). The queue can hold a STALE event, so the
   wait returns at once and the object is freed under the worker's OnExit (r9/r10 = ASCII of reused memory).
   Fix: src/compat/bl_hal_stop.inc (sys_event.c patch): records each worker done-send, and an owner stop-wait that
   returns without it waits for it (3 s max), '[hal-stop] EARLY ... done seen after N ms'. BLACKLIST_HAL_JOIN=0 =
   log only. fb_run84 confirmed: EARLY on obj 0x16A96CB0 rc=0, done 1 ms later.
   fb_run84 (defaults: mask 13, HAL wait) 900 s, frame 16640, 0 aborts, 9 EARLY stops caught, wall not black but
   blocky multicolour sandbag texture (mask 1 shows the same blocks: a texture issue, not FP). fb_run85 = + FP32_RT +
   ALPHA_REF_FIX + FLOAT_TEX: 0 aborts, image ~17% darker (exposure no longer clamped), blocky texture gone, BUT the
   left wall is black again (87.6% at frame 14400). Same symptom as _rsx_q16: a value that clamping hid (>1 or
   fp16-range) likely turns into NaN/inf on that wall. Float fixes stay default OFF. NEXT: bisect the three float
   switches (one 900 s run each), then find the NaN source (LD_DRAW_DUMP from 14400, composite 0x0CFB0000).
   INPUT WORKS (input_run1, 2026-11-30 ~3:45 AM): PAD_STICK="128,0,200,128,560,800" (left stick forward + slight
   right turn, seconds) moves Sam and the camera in gameplay: frame dumps (LD_FRAME_DUMP_FROM=12900, every 120)
   show him crouched with goggles on, in new positions through grass and along the water. Run reached frame
   18208 in 900 s (run99: 15072), 0 aborts, present pacer on (waits on 59% of gameplay frames, avg 17 ms, at
   its 50 ms clamp: it does pace gameplay; no fps loss seen). Shader work: session F found the wall
   (0e41bae1 = corpus 1103) and ambient (d2b0b13e = corpus 0174) FPs translate correctly on synthetic inputs
   (fp_check); the dark/black comes from real inputs -> FP pixel tracer (session F + Codex/Gemini building it,
   runtime part BLACKLIST_FP_TRACE goes to the game terminal). FP bytes per CSV key: LD_FP_DUMP=<dir>.
   INTRO VIDEO GLITCH = PRESENT JUDDER (2026-11-30 ~2:30 AM). scripts/video_check.py (Codex wrote it, Gemini
   reviewed, 11 tests) on vid_run1 (BLACKLIST_VIDEO_LOG=1 LD_TEX_RACE=1 BLACKLIST_FRAMETIME SPU_INTERP_STATS):
   Bink decode 29.6 fps, 2% held, 0 Y/chroma mismatch, 0.012% torn, SPU interpreter IDLE in the video (no
   [spu-interp] block frames 3000-12424, so not the MP3 overlay); presents: 22% < 8 ms apart, bucket changes
   80.6% = judder. Fix: src/compat/live_draw/bl_present_pace.inc (default ON, BLACKLIST_PRESENT_PACE=0 off)
   waits before Present to the mean arrival cadence (Gemini-reviewed: mean not median, high-res waitable timer,
   no paced-interval feedback). vid_run3: <8 ms 0%, bucket changes 31.9%, p99 44.7 ms, verdict CLEAN.
   Gameplay effect of the pacer not measured yet. Real hitches 0.5-1.1 s start at frame ~12674 (level load).
   DARK LIGHTING lead: the fullscreen ambient/sun pass (2nd draw into composite 0x0CFB0000, reads G-buffer
   0x0CFB2400 as Y16X16F + planes B/C/D + 0x0CFB3800) leaves 81% of the frame exactly 0 (fb_run97 draw 808).
   Its HLSL is not dumped even with LD_HLSL_FORCE=all (151/331 keys): run with LD_HLSL_DUMP and read the
   new [pso-map] lines to find which file holds it.
   LIGHT/SHADOW TOOLS (2026-11-30 ~12:30 AM): tools/light_check (pipeline / region / lights from draw.csv +
   LD_DRAW_DUMP) and tools/shadow_check (passes / dumps), READMEs in each. New diags: BLACKLIST_ZETA_DUMP_AT=<frame>
   (bl_zeta_dump.inc, reads each zeta's R32F snapshot at the flip -> scratch/zetadump/*.f32; a raw depth-resource
   copy crashed fb_run95, the snapshot version ran fb_run96 to frame 15616 clean) and bl_hlsl_alias.inc
   (LD_HLSL_DUMP copies the creating key's HLSL to every legacy key that hits the PSO; still only 170/338 keys of
   a frame, some draws reuse the current PSO without a lookup). Findings: shadow maps are the 512x256 depth-only
   passes 0x08D70500/0x08E70500 (fb_run96 addresses; 0x05B05D00/0x05C05D00 in run93), 33-74% written, read as
   zeta-as-colour by max-depth chains; 0x0CB50000 is a half-res camera depth for the light volumes (light buffer
   0x0CFB8800 568x320), not a shadow map. The camera path differs per run (terrain PSO 0e41bae1 absent in run94).
   WALL TEXTURES CHECKED (fb_run89-93, src/compat/live_draw/bl_tex_watch.inc + tools/tex_check from session
   F): BLACKLIST_TEX_DUMP_AT=<frame> dumps every texture bound in the first frame >= <frame> to
   scratch/texwatch/bound_<OFF>_<FMT>.dds/.bin (BLACKLIST_TEX_WATCH=all|<offsets> logs/dumps decodes; the counter can
   skip frames, load timing differs per run). fb_run93 frame 14400: the terrain layer-blend draws (PSO
   0e41bae12ba6a4eb, = fpab_cap draw 429 that writes the 'wall' region) bind 13 units, ALL valid: DXT1 albedo layers
   (units 0/2/4), DXT5 normals remap AA22 (1/3), DXT5 (5), 8x8 constants, DXT5 128x128 (9), B8 512x512 swizzled road
   mask (12, clean image). The DXT path decodes correctly (200 load dumps match Pillow), textures are decoded once and
   never change. So the blocky/black wall is NOT texture data: next suspects are the FP translation of this PSO
   (layer blend math, unit 12 B8 remap AAFF) or vertex attributes/UVs. Next: dump this PSO's HLSL (LD_HLSL_DUMP) and
   run its FP ucode through tools/fp_check with the real constants.
   tex_check 170b36f full scan of fb_run93 frame 14400 (289 bound): OK 263, FLAT 15, GRAINY 4, ZERO 3 (DXT5 256x256
   0x0ADA2300 / 0x0AE22400, ARGB 8x8 0x058E5880), NOISY 4 = DXT1 with striped garbage no layout fixes: 0x089F6180
   128x128 (draw 504, PSO aee6dfdd, unit 2), 0x0775E780 128x128 (draw 417, PSO 08fbd997, unit 2), 0x074C2300 256x256,
   0x08BC7700 128x128. Not the wall; candidates for stale/mis-streamed textures elsewhere in the frame.
   FLOAT SWITCH BISECT (fb_run86-88, one switch each, 900 s, 0 aborts each; wall black% at 13200/14400/15600):
   baseline run84 14/16/16, FLOAT_TEX run86 8/43/44 (walls visible, orange stripes), FP32_RT run87 78/83/81 (walls
   BLACK = the culprit of run85), ALPHA_REF_FIX run88 29/38/37 (walls visible, noisy). Camera differs per run, so
   only run87 is clear-cut. All three stay default off. The wall itself is broken in every variant (blocky
   multicolour / stripes): its G-buffer draw is frame-draw 429 of fpab_cap (PSO 0e41bae12ba6a4eb, 3348 verts,
   DXT1/DXT45 1024x1024 at 0x0994CD00/0x0984CC80/0x09B4CE00/0x0A0A2480/0x099F7800/0x09F4CF00). Looks like DXT
   decoded from stale or not-yet-streamed VRAM: NEXT check those textures (LD_TEXRGBA_DUMP=86/88, tex-refresh).
   FP BISECT (fpab_N frame 14400 left wall): mask 0 stripes 53% black, mask 1 textured 20%, mask 3 81%, 7 86%,
   15 90% -> bit 2 (fp16 rounding _rsx_q16) blacks the wall. Default BL_FP_FIX now 13. fpab_cap: G-buffer wall is
   fine; composite 0x0CFB0000 goes black from its first draw (PSO 78e8b1103a73d7c8 / d2b0b13e54f02a27 fullscreen
   lighting reading the G-buffer, tex0 0x0CFB2400 as Y16X16F). Root cause in _rsx_q16 still open (needs a mask-1
   capture to diff, and the HLSL of d2b0b13e was not dumped).
2. Stability verdict: out/m5/boots_lin/summary.txt (10 boots; b1 = gameplay, 0 aborts, 0 [lin-guard]).
   Any "READ THROUGH DELETED" / "shared-slot" / "cleared stale" / "waited" line says which cause of the
   pure-virtual abort fired (docs/SECTOR_STREAMING.md section 14, src/compat/lin_guard.cpp). 0 aborts in
   10 = stability stage done; that also covers the untested early-stall LFQueue fixes (61a2c7a/b2d9130).
3. Visual blocker: C's FP fixes turn the gameplay sandbag walls black; the fpab_* bisect frames
   (out/m5/fpab_N) from the driver decide which fix (C HANDOFF block).
4. Renderer queue (B handoff): float textures in decode_guest_texture (0x9B/0xBB RGBA32F 1x1/3x3 fails,
   likely the exposure target; FP16 clamped through RGBA8), deferred visibility readback (7-10 fps from 3
   sync flushes/frame), real D3D12 occlusion queries (ZPASS is a fake counter relative to CLEAR, f04947e).
5. Input/gameplay check with PAD_SCRIPT/PAD_STICK (keyboard fallback has no right stick).
   Saves already work (SC6_SAVE.SAV load+save), log floods are gone (PS3_VERBOSE gating).
6. Then level transition, then 60 fps (~1 ms per draw renderer cost).

## Commit & push protocol (all terminals share ONE working tree; set 2026-11-29 on the user's request)
- Commit your own files as soon as a step is verified (builds, or run-tested if it changes runtime behaviour).
  Stage by path (`git add <files>`), never `git add -A` / `git add .` (game-derived files and other
  sessions' half-done work sit in the same tree). Identity 8gram Labs <dev@8gramlabs.com>; message says
  which session owns the change. Never the user's name anywhere.
- Shared files: CMakeLists.txt (the bl_patch_upstream blocks) and STATE.md hold several sessions' edits.
  Whoever commits them takes the whole file and lists every owner's entries in the message. Before such a
  commit, message the other sessions "hold commits"; they answer before committing again.
- Push: `git push origin main && git push forge main && git push github main` (GitLab, forge, GitHub),
  never force. Push after each commit batch that builds, so the three remotes never trail by more than a
  few commits. A push failure on one remote is reported, not retried with force.
- Game-derived or scratch output stays untracked: /scratch/, /out/, /tools/ (except the source tools that are
  force-added), /userdata/, *.bin dumps such as recomp_spu_ls.bin.
- Non-Claude terminals (E: GPT/Gemini) commit their own files the same way; the user relays their notes.

## Terminal lanes (set 2026-11-29 on the user's request; each terminal names itself by letter)
- Terminal A: offline static analysis of the S_AFB sector-streaming chain (LoadingFiber -> TexStreamThread ->
  .asstrm reads), symbolize.py + lifted code. Never launches the game, never runs a full build.
- Terminal B: the ONLY terminal that launches the game (one run at a time) and owns build/d3d12 relinks.
  Live-draw renderer + runtime runs (fb_runN). Other terminals ask B for a run slot.
- Terminal C: RSX fragment-program decompiler fixes from session E's FP checker findings (src/compat patches,
  upstream untouched), verified with tools/fp_check. No full build; B relinks.
- Terminal D: spare. Old session D work (symbols) is done.
- Terminal E: Codex/GPT/Gemini terminal (tools, reviews); the user relays its notes.

## E handoff (2026-11-29, terminal E wrap-up)
- Done and pushed (all three remotes): tools/fp_check (fpref reference FP interpreter + checker, incl. 934dab7
  flow control, 8c4f02c NaN min/max), LFQueue shim fixes (61a2c7a, b2d9130), the scripts/ tools with tests,
  and the 0128D588/visibility analysis folded into docs/SECTOR_STREAMING.md (5053b68). B's fix 01c32f6
  (POINTS + guest writeback) came from that analysis.
- Untracked answers (game-derived, keep local): scratch/ai/d588_answer.md (L gate = (fl&3)==3 and
  (p+0x2C & ~0x10)==0; the words come from the VisibilityPass POINTLIST draw), scratch/ai/vis_shader.md
  (VS 0x46 = VP 585, PS 0xD9 = FP 1872; fpref truth table: bit0 A, bit1 V (HOM), bit2 (A&&X)||W, bit3 W,
  bit4 Y, bits 5-7 always 1).
- Open: runtime check that every visibility word has `fl & 0xE0 == 0xE0` after 01c32f6 (B's lane). A blend
  state left over on the POINTS draw is not excluded statically (check its RSX_DRAW_CSV row). FP 1874 (light
  pass, 4 RTs) not decoded. Gemini/Codex disagree on the FP 1872 tap count (14 vs 16), not material.
- Codex/Gemini workflow (Chrome extension, the user's signed-in tabs): write the prompt to a file,
  `Set-Clipboard` it, paste. Gemini: ctrl+v into "Enter a prompt for Gemini", Enter; get the answer by
  clicking the response's "Copy" button, then `Get-Clipboard` (page-text JS is blocked). Codex: "New chat",
  click the input, ctrl+v (big pastes become an attachment), type the instruction, send; copy via the
  response's "Copy" ref. Give both models the same numbered claims (C1..Cn) plus the raw disassembly and ask
  for CONFIRMED/REFUTED per claim. Claude then settles disagreements on real data (fpref, dis_ppu.py, run
  logs). Expect some wrong "refuted" verdicts from truncated context or naming quibbles; always check.

## B handoff (2026-11-29, terminal B wrap-up, ~5:30 PM)
- Done and pushed: 01c32f6 near world renders (live-draw POINTS + synchronous guest writeback of the GPU
  visibility target, src/compat/live_draw/bl_points_vis.inc, default ON, BLACKLIST_POINTS=0 off,
  BLACKLIST_POINTS_LOG=1 logs [points-wb]); 14f066d BLACKLIST_STREAM_BUDGET=1 (.asstrm thrash off, use it in
  every run); 108c60c / bfed8fc diag_hooks (BLACKLIST_DIAG_STREAM, DIAG_ZLIB_FROM, [diag-postload]) and the
  [prim-drop] log. Verified at runtime: visibility words come back with fl & 0xE0 == 0xE0 (E0/EF/F0).
- RUNNING DETACHED (survives /clear): scratch/handoff_driver.sh (pid of bash 38120), exe = HEAD 739c591 build.
  1. boots b2..b10 for terminal A's lin_guard (scratch/boots_lin.sh 10 2, 660 s each, default env), per-boot
     line in out/m5/boots_lin/summary.txt (rc, last frame, abort, [lin-guard], READ THROUGH DELETED, waited,
     cleared stale, shared-slot, WAIT_SIGNAL count); logs out/m5/boots_lin/bN.log. b1 (stopped by hand at frame
     15008, gameplay reached): 0 aborts, 0 [lin-guard] lines. ETA ~7:15 PM.
  2. then terminal C's FP bisect: fpab_7, fpab_3, fpab_cap (BL_FP_FIX unset, out/m5/fpab_cap/{draw.csv,hlsl,draw}
     from frame 14400), fpab_1; frame dumps in out/m5/fpab_N. ETA ~8:20 PM. Progress: out/m5/handoff_driver.log.
  Do NOT launch another game run or relink build/d3d12 until out/m5/handoff_driver.log says "all done"
  (the exe is locked and runs would contend). To stop it: Stop-Process the bash pid and ProjectBlacklist.exe.
- Open (renderer lane, in priority order): (1) FP decompiler black sandbag walls with fixes ON (terminal C
  bisect above; OFF = stripes); (2) FP32 render targets + float texture decode (fmt 0xBB 1x1/3x3 exposure
  targets, FP16 decoded via RGBA8 clamps > 1.0; see RENDERER QUEUE below); (3) deferred visibility readback:
  copy at the label wait (00BDE8B8) instead of one GPU flush per POINTS draw (~20% of gameplay fps: 9-10 -> 7.5);
  (4) real D3D12 occlusion queries for ZPASS (0x1D84 / 0x17C8 / GET_REPORT type 1; terminal A's relative counter
  f04947e is the interim, sky sprites gone); (5) FP16 512x1 LOCAL POINTS light pass is drawn but not written
  back; (6) general renderer cost ~1 ms/draw (gameplay ~10 fps).
- Standard gameplay run (fb_run83 recipe, 15-20 min):
  BLACKLIST_USERDATA="G:/Project Blacklist/userdata" BLACKLIST_WINDOW=secondary RSX_LIVE_DRAW=1 PS3_VERBOSE=0
  BLACKLIST_JQ_OVERLAY=0 BLACKLIST_STREAM_BUDGET=1 LD_FRAME_DUMP=out/m5/ld_X LD_FRAME_DUMP_EVERY=240
  PAD_SCRIPT="8:0x0008,14:0x0008,20:0x0008,28:0x4000,36:0x4000,200:0x0008,203:0x4000"
  .venv/Scripts/python scripts/run_secondary.py --timeout 900 --log out/m5/X.log -- build/d3d12/ProjectBlacklist.exe
  game/PS3_GAME/USRDIR/EBOOT.elf   (mkdir the dump dir first; gameplay starts ~frame 12000-13000).
  Review: scripts/run_report.py LOG --frames DIR; scripts/ppm_sheet.py sheet DIR -o x.png --first 12960.

## Layout
- `game` -> junction to the dump folder holding PS3_GAME (ignored). Decrypted `game/PS3_GAME/USRDIR/EBOOT.elf`
  (RPCS3 `--decrypt`, portable RPCS3 in `tools/rpcs3`, ignored).
- `external/ps3recomp` = upstream submodule pinned to v0.20.0 (d81c393). Never edit it.
- `src/gen/ppu` = `scripts/lift.py` output (97 chunks + table, 859 MiB, 108,319 functions, ignored).
  Lift: code_end 0x19d7198, --chunks 96, --hle-stubs EBOOT.imports.json, gen_hle_nids --all.
- `src/compat` = template runner (main.cpp copied from upstream template, plus BLACKLIST_RSX_NULL/VULKAN switch),
  stubs.cpp, port_extension.*, guest_arena.h, blacklist_paths.cpp (VFS env mapping, see below).
- `scripts/build.ps1 -Rsx d3d12|null|vulkan` = vcvars64 + clang-cl + lld-link + Ninja -> build/<rsx>/.
  Lifted TUs: -O2 -gline-tables-only /bigobj, job pool of 12. Full build about 40 min on 32 threads.
- `scripts/phase1_audit.py` = Phase 1 report generator. `.venv` = Python 3.15 venv with ps3recomp tool deps.

## Compat hooks (all in src/compat, upstream untouched)
- fs_guard.cpp + fs_guard_inject.h (/FI into ppu_fs.cpp, sys_fs.c): CELL_EROFS for writes on /dev_bdvd, /app_home;
  exit(3) if not all 6 handlers wrapped. cellFsRename (generic table) is not covered.
- edat_cache.cpp: SDATA/EDAT decrypt cache in <userdata>/dev_hdd1/edat_cache (upstream wrote <file>.dec in the dump).
- blacklist_paths.cpp start hook: cellGame_init_from_paramsfo (else title id BLES00000).
- test_window.cpp: BLACKLIST_WINDOW=hide (null default)|secondary|normal, applied to every top-level window
  of the process (it used to see only the null backend's HWND, so D3D12 windows stayed on the primary).
  ALWAYS launch windowed runs with scripts/run_secondary.py [--timeout S] [--log F] -- <exe> <args>:
  it sets STARTUPINFO position so the window is created on the second monitor (user rule).
- The game needs the HDD install (_hdd.layout, 1,659 files, 8.7 GB) at /dev_hdd0/game/BLUS31025/USRDIR, else
  "LocID_CONF_Disc_Read_Error". scripts/install_hdd.py copies it (never links).

## Path mapping (src/compat/blacklist_paths.cpp, port extension prepare)
PS3_VFS_ROOT=<game> (/dev_bdvd, /app_home), PS3_HDD0_ROOT=<userdata>/dev_hdd0, PS3_GAMEDATA_ROOT=<userdata>
(saves in dev_hdd0/home/00000001/savedata), PS3_HDD1_ROOT=<userdata>/dev_hdd1, PS3_DEV_FLASH=<userdata>/dev_flash.
<userdata> = exe dir/userdata or $BLACKLIST_USERDATA. Env vars that are already set win.

## Toolchain (verified 2026-11-27)
clang-cl 23.1.4, VS 2022 Build Tools VC x64, Windows SDK 10.0.26100, CMake 4.4.4, Ninja 1.13.2,
Vulkan SDK 1.4.363.0. No FFmpeg needed (game uses Bink + MultiStream, no cellVdec/cellAtrac).

## Phases
- Phase 1 DONE: docs/PHASE1_AUDIT.md.
- Phase 2 (approved 2026-11-27): layout, lift, CMake, path mapping, docs/AOT_SHADERS.md design.
- Milestone 2 (approved 2026-11-27) DONE: headless boot, no crash in 120 s, engine init runs to the
  asset index (Blacklist.ass), audio, savedata autoload; offline NetCtl/sceNp/Trophy fine; dump never written.
  Run: scripts/install_hdd.py once, then
  BLACKLIST_USERDATA="G:/Project Blacklist/userdata" build/null/ProjectBlacklist.exe game/PS3_GAME/USRDIR/EBOOT.elf
- Stall work (2026-11-27, user chose "fix the stall first"):
  - Firmware 4.93 (Sony official PUP) in tools/firmware, installed by tools/rpcs3 --installfw. Decrypted PRX in
    tools/prx (libspurs_jq, libfiber, libsre). Decrypt with rpcs3 --decrypt "G:/.../x.sprx" (forward slashes;
    files inside dev_flash fail, copy to tools/prx first). Nothing firmware-derived is committed.
  - scripts/lift_prx.py: LLE libspurs_jq at 0x48100000 -> src/gen/prx/libspurs_jq (191 funcs, 66 exports),
    loaded from src/compat/stubs.cpp ps3_load_prx_modules; runtime routes game JQ imports to it.
  - src/compat/hle_shims.cpp: _cellSyncLFQueuePush/PopBody, cellFiberPpuContextSelf/cellFiberPpuSelf (NULL),
    ContextInitialize/Run/Switch logged + CELL_FIBER_ERROR_AGAIN (real fiber contexts still TODO).
  - scripts/lift_spu.py (+ spu_lifter_wrap.py: .word data no longer rejects an image): 9/20 SPU programs
    registered in src/gen/spu (incl. 0004 taskset task, now dispatched). Not yet: 7 JOBCRT job images
    (particles 0000/0001, cloth 0002, Edge zlib 0003, 0005, 0006, MP3 0012) fail "direct branch/call targets
    lack generated function entries" (try --return-entries/--extra-funcs); 4 multi-PT_LOAD images 0008-0011.
  - The game installs itself to /dev_hdd0 (progress dialog, copies _hdd.layout files, writes _hdd.layout last).
    It writes EngineVersion.txt = 0x7FFFFFFF first ("incomplete") and should rewrite it at the end, but never
    does; the next boot then shows LocID_CONF_Disc_Read_Error. scripts/install_hdd.py is NOT the fix: delete
    userdata/dev_hdd0/game/BLUS31025/USRDIR/EngineVersion.txt to let the game reinstall.
    RESOLVED by the zlib fix below: the install now completes and writes the real version.
  - (RESOLVED, see "Stall FIXED") Root suspect: NULL object. func_00BDE7E0 spins on ldarx at (r30+r31+0x66F0)=0x66F0 (lwarx wait loop with
    syscall 100), and tid 6 (first HAL_Thread, entry 0x01F63EF0) does "bctr to NULL" through OPDs in heap
    (0x14C1CBCC, 0x5C). Job chains still "malformed" (commands 0x0000000800000012 = LWSYNC placeholders?).
    cellHttpInitCookie (0x9638F766) still unresolved (harmless offline).
- Stall FIXED (2026-11-27): root cause was EPCK (.umd) zlib. The codec's Uncompress (0x001906FC) pushes an
  Edge zlib job through cellSpursJq when the static byte 0x01FF75A8 is 1 (shipped value); that job image (0003)
  is not lifted, so it "completes" without output. Garbage block table -> flag bit 1 -> NULL codec slot
  (archive +0x4C) -> HAL_Thread NULL bctr in func_00192A08. src/compat/game_patches.cpp clears the byte at start
  (PPU inflate, game code); BLACKLIST_ZLIB_SPU=1 keeps it. BLACKLIST_DIAG_ZLIB=1 (diag_hooks.cpp) logs
  Uncompress calls. With the fix: 0 NULL calls/reads, the HDD install reaches 100% and writes EngineVersion.txt
  (the old "never rewrites it" bug was the same cause), trophies validate, intro Bink videos open
  (SC6_Logo_Finish.bik is absent from the dump: open FAIL, check), RSX FIFO runs.
  Tools that found it: PPU_WWATCH=<ea> PPU_WWATCH_LEN PPU_WWATCH_MAX=0, PS3_FSLOG=1, ppu_register_function
  to wrap an indirect-call target. guest-fn=0x481000xx in [ww] lines is a profiler alias, not a real call.
  Only func_001906FC reads 0x01FF75A8 (all lifted code checked).
  Correction: the job never reached the SPU dispatcher (no "[spurs-job] dispatch" or MISS line in any boot).
  The SPU branch pushes through cellSpursJq and then calls cellSpursJobQueuePort2Sync (NID 0xFACB3CED, LLE
  libspurs_jq 0xFDCC), which returns at once. So job-queue jobs do not run at all (the JQ SPU kernel inside
  libspurs_jq is probably not lifted/scheduled), not only image 0003. SPU_DUMP_MISS=<dir> dumps missed images.
  Resolved by this fix (old leads, absent from boot20): the 0x66F0 ldarx spin in func_00BDE7E0, the NULL bctr
  through OPDs 0x14C1CBCC/0x5C, the EngineVersion.txt 0x7FFFFFFF problem.
  Still open: "chain ...: 4096 commands with no job run -- malformed?" (2 job chains) and write_spu_mb
  "thread not found" for the same 2 chain EAs; SetFlipHandler/SetFlipMode/SetVBlankHandler are called again
  about 2300 times during the install and 23-46 times after (re-armed display init? check on D3D12).
- Milestone 3 (approved 2026-11-27): title frame (intro video or press-start screen) on D3D12, window on the
  2nd monitor (BLACKLIST_WINDOW=secondary), verified by CELLMARK_DUMP frame dumps, never screen capture.
  Job-queue work (JQ kernel, Edge zlib 0003, 6 other job images) comes after M3.
- M3 progress (2026-11-27): build/d3d12 builds (out/build_d3d12_1.log) and the device comes up (RTX, 1280x720,
  2 display buffers). No frame is presented and CELLMARK_DUMP writes nothing. The game does flip:
  _cellGcmSetFlipCommand (0x21397818, ctx 0x0F800000) is called, so flip markers get queued in the FIFO
  (io 0 = EA 0x11000000). But the drain never reaches them: get parks on a self-JUMP (e.g. io 0x17C0,
  w=0x200017C0; the offset moves between runs) that nothing patches, even with GCM_PARK_GRACE_MS=20000. After
  the grace, cellGcmSys resyncs to put and drops everything in between (draws and flip markers, only
  fences/labels are rescued). Upstream comment: Edge geometry SPU jobs fill command-buffer holes that are
  reserved as self-JUMPs. So the frame needs SPU jobs that do not run:
  - both SPURS job chains (RunJobChain once each, entry 0x112EA4A0 / 0x112EC4A0) hold only
    0x0000000800000012 words (op 2 = LWSYNC, high word 8); the cellSpurs.c jc_execute walker gives up after
    4096 idle commands ("malformed?") and is never re-run. Find the real meaning of that word (maybe the job
    kernel waits on it until the PPU replaces it with a JOB) and when the game writes jobs into the chain.
  - cellSpursJq jobs never reach the SPU dispatcher (see above).
  Who writes the park word: not found with PPU_WWATCH (timing moves the park). Next try: watch the whole
  chain array (PPU_WWATCH on 0x113C3280, LEN 0x1000) to see jobs being appended; SPU_DUMP_MISS=<dir>.
- JTS FIXED (2026-11-27): 0x0000000800000012 is CELL_SPURS_JOB_COMMAND_JTS (jump-to-self = LWSYNC | 8<<32),
  not LWSYNC. func_00197934 allocates one 0x2680 buffer, fills 0x4D0 JTS words, and writes
  NEXT->buf at buf+0x1FE0 (chain 1 = ring of 1020 slots) and NEXT->buf+0x2000 at buf+0x2600 (chain 2 =
  ring of 192 slots at buf+0x2000). Each chain is Run once. Producer: func_00BED1D8 -> func_00BF52E0
  (lock-free slot + 0x100 descriptor alloc) -> func_00BF5468 stdcx.-swaps `JOB desc` into the slot.
  The walker now stays on a JTS slot and polls it (src/compat/spurs_jts/jc_jts_step.inc). cellSpurs.c is
  built from a patched COPY (CMakeLists.txt inserts 2 #includes at anchors, build/<rsx>/patched/cellSpurs.c);
  configure fails if an anchor is missing. jc_jts_after_job.inc logs "slot N re-runs JOB" if a consumed
  slot is not reset to JTS before the ring wraps; BLACKLIST_JTS_RESTORE=1 writes JTS back after each job
  (not needed so far: no re-run seen yet, but wrap not reached in 150 s either).
- scripts/lift_spujob.py: raw JOBCRT job binaries (not ELF) by EBOOT EA -> src/gen/spujob (wrap at LS 0,
  lift, register by FNV of the raw bytes). First image: 0x01E6A880, 21216 B, fp 0x103A738E23E89EB5
  (chain 1 job, 212 funcs). Add more in its JOBS list.
- Result (out/m3/jts2.log): chain 1 jobs run (~4600 in 150 s, rc=0), the GCM park is gone, CELLMARK_DUMP
  writes 60 frames (out/m3/frames2) but ALL BLACK. 3 "FIFO resync (unmapped-JUMP)" (e.g. io 0x27110 w=0x00035A41
  = JUMP 0x35A40, words 0xFEED0000 around it). Two SPU TASK images now dispatch and miss:
  fp 0xC1759183E2FF7448 95636 B (inventory spu_e33837bb.., "branch targets lack entries") and
  fp 0x646B84FA37C37BB6 121252 B (spu_ed3d4786.., multi PT_LOAD), dumped in out/m3/miss2.
- SPU: 20/20 programs lifted (spu_lifter_wrap.py: out-of-code direct targets -> external_targets, .word
  TODO marker renamed; lift_spujob.py: 4 two-exec-PT_LOAD ELFs flattened). No dispatch misses. JTS ring
  slots are reset to JTS by the job itself (seen when the job returns), walker restore is opt-in.
- GET_REPORT FIX: with report DMA MAIN (0xBAD68000) the offset is relative to IO 0x0E000000 (game maps
  ea 0x10000000 -> io 0x0E000000, 1 MB). Upstream wrote reports at io 0x27110/0x27120 = live command
  buffer -> "unmapped-JUMP" resyncs on {timestamp,value,0} records. Patched via bl_patch_upstream()
  (CMakeLists.txt: generic anchor-replace patched copies of upstream files; ';' as @SEMI@).
  After it (out/m3/rep1.log): no unmapped-JUMP resyncs, but "FIFO resync (jump-park)" at io
  0xCF010/0xE2710/0xF6790/0x10A660/0x11E4C0 (0x14000 apart), and still NO draw_arrays/draw_indexed reach
  the backend: the 60 dumped frames hold only clears (clears count as draws for CELLMARK_DUMP_MINDRAWS).
- Intermittent stall (about 1 run in 3) before menu.umd: task 0 of taskset 0x0232C000 parks in
  WAIT_SIGNAL. Treat a run without "menu.umd" in the log as void.
- Chain 2 (0x113AE300, 192-slot ring) never gets a job.
- BLACK FRAMES SOLVED (2026-11-27): Blacklist draws IMMEDIATE MODE only: BEGIN_END (0x1808) around
  NV4097_INLINE_ARRAY (0x1818), zero DRAW_ARRAYS/DRAW_INDEX_ARRAY (RSX_LIVE_FEED_DBG=1, GCM_METHOD_HIST=20).
  rsx_d3d12_backend drops inline arrays; only the live-draw engine (D3D12) and the register-file draw engine
  (Vulkan + guest programs) take them. Upstream never initialises the live engine outside
  runtime/ppu/tests/boot_main.cpp, so src/compat/main.cpp now wires it the same way (bl_rsx_init/present/pump,
  opt-in RSX_LIVE_DRAW=1: null-backend window + rsx_live_draw_init + present of the current display buffer).
- M3 REACHED (out/m3/ld2, LD_FRAME_DUMP): copyright/legal screen renders correctly (frame 180), then the
  PRESS_START_BG.bik backdrop (SMI grid + logo) from ~frame 5000 on. "PRESS START" text not seen yet.
  Run: BLACKLIST_USERDATA=... RSX_LIVE_DRAW=1 LD_FRAME_DUMP=out/m3/ldN LD_FRAME_DUMP_EVERY=30
  .venv/Scripts/python scripts/run_secondary.py --timeout 180 --log out/m3/x.log -- build/d3d12/ProjectBlacklist.exe
  game/PS3_GAME/USRDIR/EBOOT.elf   (CELLMARK_DUMP reads the legacy backbuffer: always black with the live engine.)
- Job descriptors: +0x78 holds the job's command-buffer EA (BLACKLIST_DIAG_JOBDESC=1 prints them).
- M4 progress (2026-11-27): PRESS START SCREEN RENDERS (out/m4/ld4 frames ~1260-1620: logo, "PRESS START",
  autosave notice). Root cause of the frozen backdrop: OUR shim cellFiberPpuContextSelf (0x34A81091) took r3 as
  an out-pointer and stored 0 through it; the function takes no argument and returns the context. func_0018E260
  calls it with the new "MyLevel" object in r3, so the store zeroed its vtable -> NULL calls on tid 6 every frame,
  no menu, no pad polling. Found by PPU_WWATCH on the heap band 0x11CB0000+0x20000 (object EA moves per run).
  Also added HLE cellSpursJoinTask2 (0xA7A94892, waits on the enabled bit, exit code from +0x1980) and
  cellSpursDestroyTaskset2 (0x1EBCF459); both were faked CELL_OK before. NID names: hash the strings in
  tools/rpcs3/*.exe (433 cellSpurs/cellFiber/... names).
- userdata/dev_flash/sys/external/flashMP3.pic must exist (copy from tools/rpcs3/dev_flash, firmware-derived,
  not committed), else "cellMSMP3Decoder: Error loading MP3 codec".
- Pad input: PAD_SCRIPT="<sec>:<mask>,..." times count from the FIRST cellPadGetData poll; START=0x0008,
  CROSS=0x4000 (DIGITAL1 low byte, DIGITAL2 in bits 8-15). PAD_FILE=<path> for closed loop. "[cellPad] GetData
  polling begins" marks the first poll (it never printed while MyLevel was broken).
- M4 NEXT (2026-11-27, out/m4/pad5.log): START is accepted (PAD_SCRIPT t=8s). Right after it the screen goes
  mostly black with a small element every ~6 s (frames 1470-2850 in out/m4/ld5; a loading/saving icon?), and
  tid 6 calls through a garbage object: r3=0x000297D8 (an EBOOT code address) at lr 0x00F8F040/0x00F8F020 in
  func_00F8EF9C, chain func_00FFEF00+0x98 <- func_01005A60 <- func_010030A0 <- func_002A5F10 <- func_003B1F18
  <- func_003CCB48 <- func_003CD1A8 (same menu-level object code as before). func_00FFEF00 walks a list at
  [r4] calling func_00F92460 and reading +0x2C; find where the 0x297D8 "object" comes from (check our other
  shims and faked CELL_OK imports first: the last bug was a shim writing through r3). CROSS presses at 28/36 s
  never logged: check whether polling stops after START.
  Test: BLACKLIST_USERDATA=... RSX_LIVE_DRAW=1 LD_FRAME_DUMP=out/m4/ldN LD_FRAME_DUMP_EVERY=30
  PAD_SCRIPT="8:0x0008,14:0x0008,20:0x0008,28:0x4000,36:0x4000" .venv/Scripts/python scripts/run_secondary.py
  --timeout 240 --log out/m4/padN.log -- build/d3d12/ProjectBlacklist.exe game/PS3_GAME/USRDIR/EBOOT.elf
  Frames are PPM; convert with the inline ppm2png snippet (no PIL in .venv).
- M4 REACHED (2026-11-27, out/m4/pad7.log + ld7): START -> "Please wait / Saving" -> SELECT DIFFICULTY menu ->
  CROSS picks NORMAL -> prologue cinematics play (frames ~3000-9700). Root cause of the post-START black screen
  and the r3=0x000297D8 NULL bctrs: cellFiber PPU CONTEXTS were faked (AGAIN). The game's loader coroutines
  (wrapper func_00196A58: Run from thread, Switch between contexts, ReturnToThread(0), sentinel 0x87654321 =
  "the thread") never ran. src/compat/fiber_context.cpp implements Initialize/Finalize/Run/Switch/
  ReturnToThread/Self/_AttributeInitialize on Win32 fibers (16 MB host stack reserve, own ppu_context each,
  g_trampoline_fn cleared across switches, warning if a context changes host thread: never seen so far).
  All 8 cellFiber import NIDs are now known (0x31252EC3 = _cellFiberPpuContextAttributeInitialize).
  LD_FRAME_DUMP needs its directory to exist (no frames otherwise, silently).
- Milestone 5 (approved 2026-11-27): first level playable: past the cinematics, the mission loads, Sam
  renders and the pad moves him. Verify with LD_FRAME_DUMP + PAD_SCRIPT.
- M5 run1 (out/m5/run1.log, ld1, 600 s): intro cinematics play to the end (01_Intro.bik), level S_AFB_Global
  streams during the video (last open: AnimationsBundle/.../Camera/CamAnims.bundle, line 715825), Havok starts
  ("hkSpuUtil Helper" thread), then at line 716437: flag_wait on id 0x83F045E1 (garbage) -> ESRCH, NULL reads
  at 0x7F64/0x0 from LLE libspurs_jq, and "SDK INTERNAL ASSERTION FAILURE: libspurs_jq ... job_queue_semaphore.cpp
  line 164 _cellSpursJobQueueSemaphoreAcquire" + "Aborted.". Screen then stays on "LOADING DATA" forever.
  Lead: the job queues (cellSpursJq) still never run jobs; make the JQ work (JQ SPU kernel or host HLE runner).
- JQ FIXES (2026-11-27, BLACKLIST_DIAG_JQ=1 in diag_hooks.cpp logs the LLE JQ entry points):
  1. _cellSpursCreateJobQueueWithJobDescriptorPool returned 0x80410A10 (ALIGN): upstream ppu_hle.cpp REENTRY_ISO
     runs LLE exports 0x1000 below the caller's r1, so stack args (9th+) were garbage. CMakeLists patches a copy
     of ppu_hle.cpp (scaffold) to copy the param save area 0x30..0x200. bl_patch_upstream now also handles
     scaffold files and adds the original dir as include path.
  2. Then 0x80410A02 (INVAL): sys_memory_get_page_attribute reported access_right 0x8; patched to 0xF (SPU bit).
  3. Queue created, AddWorkload pm=0x48107200 (16 KB). PM lifted by scripts/lift_spujob.py (new PMS list,
     bytes from tools/prx/libspurs_jq.prx +0x7200, LS 0xA00) -> src/gen/spujob/spupm_176499270D9C012A.
  4. PM DMA'd its second half from EA 0x4A00: SpursKernelContext.wklCurrentAddr (LS 0x1D0) held 0xA00, not the
     PM EA. Patched spurs_policy.c copy -> real EA (PM loads 0x3B00 from 0x4810B200). Self-modifying bits run
     through the SPU interpreter ([spu-smc] lines).
  Result (out/m5/run4.log, ld4): no assert any more, loading passes CamAnims and Havok setup, but stays on
  "LOADING DATA": a thread blocks in "flag_wait flag=1 ... awaiting bits=0x2" (flag 1 created at SPU init,
  type 0x200) forever. NEXT: who waits (lr), who should set bit 0x2 (JQ PM event? SPURS handler?), and
  whether the JQ PM ever fetches a job (spurs-pm DMA trace closes after 96 lines; g_barrier_sync_watch reopens).
- More JQ fixes (2026-11-28, all CMakeLists bl_patch_upstream copies):
  5. lv2_register.c spu_deliver_user_event dropped SPU->PPU event-flag codes 128/192 under SPURS: now delivered.
  6. The PM's second half (LS 0x4A00..0x8500) runs in the SPU interpreter; its bisl to selectWorkload (0x9D0)
     executed empty LS -> branch-to-0 at 0x9D4 on every run. spu_interp.c now returns at 0x9C0/0x9D0 in
     policy mode and spu_channels.c rejoins the resolver there (kernel-service intercept).
  7. sys_event.c: the first blocking flag waits print the waiter's guest stack ([GSTACK:flagwait]).
  Result (out/m5/run8.log): no branch-to-0; the waiter on flag 1 bit 0x2 is tid 6 in LLE libspurs_jq
  (lr 0x481030D8, jq 0x11390A00; chain func_0004A44C <- func_00FFFA10 <- func_001991CC <- func_00199258).
  Right after, the JQ PM runs and issues "[mfc-list] ISSUE img=832307498 cmd=0x46 dest_lsa=0x3AB80 list
  0x3EC30 size=0x0 (0 elems)": a GETL with an EMPTY list, so no job descriptor/binary arrives and nothing
  sets flag 1. NEXT: why the list size is 0 (what the PM read from the queue at jq+0x000/0x910; compare with
  what Port2PushJobListBody wrote), using the spudis.py-style decoder on the PM (LS = PRX 0x7200 + x - 0xA00).
  run9 (SPU_INTERP_STATS=20 SPURS_PM_TRACE=1): during the wait the JQ PM SPINS in the interpreter, 28M steps/s,
  pages 0x8400/0x8000 (entries 0x4C6C x697k, 0x5F54 x348k, 0x83B4 x348k per 20 s). 0x83B4.. is a DMA issue
  (wrch 16-21: LSA/EAH/EAL/Size/Tag/Cmd, sizes 0x400/0x100, then tag-update + rdch 24 wait); 0x5F54 is the
  return from selectWorkload (poll -> "continue"). So it loops poll -> fetch -> nothing -> poll. Suspects:
  (a) our selectWorkload answer (r3=0 "continue", and it copies the instance's first line to LS 0x100) is not
  what the JQ PM expects; (b) the queue state it fetches (jq+0x000 0x70 B, jq+0x910 0x10 B) says empty because
  the push side (LLE Port2PushJobListBody) wrote somewhere else or used an atomic the PM never sees.
  Also: lifting the 2nd half (0x4A00-0x8500, PRX 0xB200) as a verified overlay would stop interpreting it. Open items: Run
  cause on exit is a guess (0); the 1-in-3 WAIT_SIGNAL stall; chain 2 never gets jobs; Vulkan target.
- JQ JOBS RUN (2026-11-28, commit 55a370e):
  8. The poll -> fetch spin was not the queue: selectWorkload called from INTERPRETED code set pc = link
     (0x5F54) but the interpreter had already returned, so every PM run ended there and restarted at 0xA00.
     spu_interp.c copy sets bl_svc_from_interp; the spu_channels.c select intercept then resumes the
     interpreter (spu_smc_microstep). The PM now stays resident on SPUs 0-4 and polls (~440K polls/s/lane).
  9. The lane that fetched a job (desc 0x100 B GETF, binary EA 0x1E7AE00 0x7E40 B to LS 0x7C00, empty input
     list = sizeDmaList 0, fine) hung: lifted func 0x49C8 ended at the 16 KB image end (0x4A00) and returned
     with stale pc -> drain re-entered 0x49C8 forever ("drain-resume ... lifted entry 0x049C8").
     lift_spujob.py PMS now lifts LS 0xA00..0x6600 (5th field lift size; fp still over 16 KB). LS 0x8000..0x8490
     (init code, under the job load area 0x7C00..) stays interpreted. NOTE: PRX file offset = vaddr + 0x100.
  Result (out/m5/run14.log): flag 1 waits are satisfied repeatedly, the load continues, the prologue Bink
  cinematic plays (ld14 frames to ~12360), then near-black frames until the 420 s timeout. New: null-call
  near lr 0x00197428 (tid 43, func_000DC398 bctr to NULL, r12 opd 0x3) and unresolved indirect calls to
  0x1C2/0x3C from the same lr: check. Job binary 0x1E7AE00 runs interpreted (lift it at base 0x7C00 later).
  BLACKLIST_PM_LSDUMP=<dir>: src/compat/pm_lsdump.c snapshots every PM context's LS+regs every 30 s.
  PM disassembly: scratchpad-style script over tools/prx/libspurs_jq.prx, LS x = file 0x7300 + x - 0xA00.
- M5 STALL AFTER THE CINEMATIC (2026-11-28, runs 15-21, 840-900 s each; frames stop at ~11500-12960, the
  last ones near-black, game threads keep running). Fixed so far:
  - job fp 0x343F840C4887F4E4 (70688 B, chain 1, NOT in the EBOOT, streamed from data) was dropped -> FIFO
    jump-park resyncs. lift_spujob.py JOB_FILES lifts SPU_DUMP_MISS captures from tools/spujobs/ (ignored,
    game-derived; recapture with SPU_DUMP_MISS=<dir> if missing). Now ~650 hits/run, no late resyncs.
  - job fp 0xA525A4C0774FE89D (14656 B) = Edge "JobExtrudeAndCull" (shadow extrusion), lifted the same way.
  Open (not reproducible every run, timing-dependent):
  a) run20: A525 job runs once and hits "EDGE ASSERTION FAILURE" line 462 of JobExtrudeAndCull.cpp
     (assert fn LS 0x630, prints string 0x3480, stop 0x3FFF -> "[spu] img=... synthesised stop 0x3FFF at LS
     0x00668"). Check at 0x21B4: (r88 + *(r81)) & 15 != 0; fn 0x2038(r3,r4): r88 = word at r4+0x54 (param
     struct, likely in the ioBuffer). Then the PPU spins forever in func_0127ECE0 (lwarx loop on obj+0x1D0,
     obj 0x1184C510 in run20) waiting for the job's completion. Suspect our spurs_job.c LS layout (ioBuffer
     packing: each DMA element is rounded to 16 B; hardware may keep the EA's low 4 bits, or a field is
     read differently). Diag ready: BLACKLIST_DIAG_JOBSIZE=14656 (src/compat/job_diag.c, patched spurs_job.c)
     dumps layout + descriptor for the first 3 such jobs. run21 never dispatched it (timing), retry.
  b) run21: main loop iterates a list with NULL entries: HOTREAD on NULL+0x10/0xC in func_013E2134
     (lr 0x013E2200), entries at [obj+0x30]+i -> +0x44 = 0. Probably data an SPU job should have built.
  c) taskset 0x11379C00 runs out of ids ("no free task id (all 128 enabled)"): tasks of images 317482287
     (spuelf_2ec652f9) / 293873639 (18427e7f) wait forever in a counting-semaphore loop (lifted fn 0x4664:
     GETLLAR/PUTLLC decrement, waits at 0x46F4 while 0) on line 0x16C5CE00 (run19). Find the producer.
  d) harmless so far: worker-thread exit callback through a destroyed object (null-call lr 0x00197428).
  Tools added: BLACKLIST_PM_LSDUMP=<dir>, PPU_HOTMAP=1 (upstream), the "[evt] LONG flag_wait" print (20 s).
  Test command (900 s; the stall shows at ~frame 12000):
  BLACKLIST_USERDATA=... RSX_LIVE_DRAW=1 LD_FRAME_DUMP=out/m5/ldN LD_FRAME_DUMP_EVERY=240
  PAD_SCRIPT="8:0x0008,14:0x0008,20:0x0008,28:0x4000,36:0x4000" SPU_DUMP_MISS=out/m5/missN
  .venv/Scripts/python scripts/run_secondary.py --timeout 900 --log out/m5/runN.log -- build/d3d12/ProjectBlacklist.exe
  game/PS3_GAME/USRDIR/EBOOT.elf     (mkdir the ld/miss dirs first; frames are PPM, mean brightness check).
- 2026-11-28 runs 22-24:
  - (a) A525 descriptor (run22/23): 3 input DMA elements (0x60, 0x60, 0x330/0x340), all EAs 16-aligned, inout
    0x3F0, stack 0x2000. So the loader packing is NOT the cause. Check at 0x2194: r88 = desc+0x54 (0xD0),
    r81 = LS pointer #2 of the input-buffer pointer array built by 0x2060 (= in2), *(in2) + 0xD0 must be
    16-aligned. in2 = list of object EAs (0x80/0x200-aligned) -> run20's assert means a bad/stale list entry
    (race with the PPU producer). No assert in runs 22/23. job_diag.c now also dumps the input elements.
  - (c) run22: 589 task contexts; taskset 0x11379C00 gets a burst of ~213 tasks (entries 0x1EF8380 = image
    317482287, 0x1F1D180 = 293873639) right after an UNRESOLVED (faked CELL_OK) cellSpursTryJoinTask2
    (NID 0x838FA4F0, ts 0x11379C00 id 0, lr 0x00199400). Now a real shim (BUSY while enabled bit set).
    Also shimmed cellSpursSendWorkloadSignal (0x1D2BCA4B, from LLE JQ, wid 0). Remaining faked NIDs:
    cellHttpInitCookie, sceNpBasicSetPresenceDetails2 (harmless). The semaphore wait (fn 0x4664 in
    src/gen/spujob/spuelf_2ec652f9b6f3) is a GETLLAR/PUTLLC decrement of a u16 count, waits on the
    lock-line-lost event while 0. NID resolver: scratch nid2.py idea = hash every identifier in tools/rpcs3/*.exe.
  - run25 (TryJoinTask2 -> AGAIN): "no free task id" GONE. Frames still stop after the plane cinematic
    (ld25 frame 12000 = cinematic, 12240+ black, live-draw frames stop at 12576, SetFlipHandler re-armed 9372x).
    Log tail = taskset 0x12246A80 task 0 signal ping-pong (normal worker, spam). src/compat/watchdog.cpp:
    BLACKLIST_WATCHDOG="300,450,..." dumps HLE-inflight + guest lr/stack per thread (run26).
  - ROOT OF THE POST-CINEMATIC STALL (run26 watchdog): render thread tid 11 spins in func_0127ECE0 (wait
    while word obj+0x1D0 == 0, obj 0x1184C100, called from func_0127ECF8 lr 0x0127ED64), so flips stop
    (frames end between 300 and 450 s). The producer is the A525 JobExtrudeAndCull job: it runs ONCE per run,
    right then, and ends at the Edge assert EVERY run ("[spu] img=... exit: synthesised stop 0x3FFF at LS
    0x00668"; the EDGE text is not always printed). Fix the assert -> the job writes obj+0x1D0 -> rendering
    continues. BLACKLIST_DIAG_JOBSTOP=14656 (job_diag.c bl_job_post, patched spurs_job.c) dumps GPRs + LS at the stop.
  - A525 ASSERT ROOT CAUSE (runs 27-30): it is the line-480 check (prefetch of list[i+1] at 0x2254), not 462.
    At i=199 list[200] (LS 0x3FE0) read DEADBEEF: the JOBCRT (fn 0x3230) writes DEADBEEF stack guards in the
    32 B BELOW sp - r1.word1, and upstream spurs_job.c set word1 = sp - stk_base, so the guards hit the last
    32 B of the ioBuffer (io 0x3C00 + 0x3F0 ends at 0x3FF0, stack base 0x4000). Fix (CMakeLists patch of
    spurs_job.c): word1 = sp - stk_base - 64. Affects every job whose buffer ends right under the stack.
    The in-place flag pass over in2 (byte i at in2+i, trailing the reads) is by design.
  - run31 (with the -64 fix, partial: killed by Claude Code for low system memory at ~frame 12064): A525
    STILL asserts. Now only 0x3FF0..0x3FFF is DEADBEEF = the CRT's guard right AFTER the ioBuffer
    (fn 0x317C: table 0x3870, entry = ioBuffer + align16(desc+0x14 sizeInOrInOut); guards after each buffer
    are by design). At the stop r83 = 0xCB, r80 = 0x3FF0: the loop prefetched list[204], one past a
    0x330-byte (204-entry) list. Count is desc+0x50 (r90; 0xC9 in run27). Suspect a descriptor whose count
    and list size disagree (torn/reused descriptor: the PPU reuses them per frame and our jobs run late).
    NEXT: rerun with BLACKLIST_DIAG_JOBSIZE=14656 BLACKLIST_DIAG_JOBSTOP=14656 and compare desc+0x50 with
    in2 size/4 for the failing instance.
  - run32 CONFIRMED TORN DESCRIPTOR: LS copy sizeInOrInOut 0x3F0, guest 0x400 (list 0x60+0x60+0x340,
    count 0xCD). The game publishes the JOB command before its last descriptor store; jm2 on hardware
    DMAs the descriptor ~1 us later, our walker reads at once. No job guards used. Fix: bl_job_settle
    (job_diag.c, first thing in patched spu_run_spurs_job): wait <= 2 ms until an in-out job's
    sizeInOrInOut >= sum of its input DMA sizes. "[job-settle]" lines log waits. Testing in run33.
  - run33: early hang at frame 1824 (event-queue FULL spin, NULL writes, 57 GB log; deleted). Treated as the
    known intermittent early stall; runs now get a 5 GB log-size kill guard. run34: too slow, timeout
    before A525. run35 (1200 s): A525 asserted again with a CONSISTENT-at-settle but torn LS copy
    (sizeIn 0x3E0 vs list 0x3F0; guest 0x3F0). Producer func_01281FFC writes +0x14, then +0x44/+0x40,
    +0x50, then publishes (func_00BF5468): the copy saw new in2 + old sizeIn, so the descriptor was being
    re-armed IN PLACE while our late walker staged it. bl_job_settle now also requires two identical
    0x100-byte snapshots 2 us apart. Testing in run36. If it still tears: snapshot once and stage from the
    snapshot (spurs_job.c reads the guest twice: g16/g32 at the top, memcpy later).
  - CORRECTION (run37): NOT a torn descriptor. In every run the LS sizeInOrInOut is exactly guest - 16:
    the JOBCRT Ver14 itself subtracts 16 (constant {0,-16,-16,0} at LS 0x36C0, applied to
    useInOut/sizeIn/sizeOut/stack in fn 0x3090) when jobType (+0x2C byte) has 0x02 =
    CELL_SPURS_JOB_TYPE_MEMORY_CHECK, then writes DEADBEEF at buffer + size. The job manager must
    hand such jobs sizeIn/sizeOut + 16. Fix (CMakeLists spurs_job.c patch, bl_memchk): +16 to
    size_io/size_out for layout and in the LS descriptor copy. bl_job_settle/snapshot removed (wrong
    theory). Stack-guard -64 fix stays (run27 had BOTH guards: 0x3FE0 memcheck + 0x3FF0 stack).
    Testing in run38.
  - POST-CINEMATIC STALL FIXED (run39, commit ebcd1dc): A525 ran 42x, 0 asserts, frames to 19808 in
    1200 s (900 s ~ frame 16992). In-engine scene renders after the cinematic (ld39 frame 12480+: night
    sky, horizon, waypoint marker, lens flares), nearly static to 19680 -> likely waiting for input.
    Runs now need --timeout 1200 (the cinematic ends ~600-900 s, varies by run). run40: PAD_STICK
    "128,0,128,128,800,1180" (left stick forward 800-1180 s) + CROSS at 760/780 s to test movement.
    Log floods (>5 GB) happened in 2 of ~7 runs (run33 early, run38 at frame 11648): unexplained, the
    5 GB kill guard in the run command handles them.
  - run40 (2026-11-28): much faster (cinematic done by ~7 min), in-game night scene at frame 13320, then
    frames STOP. Watchdog: render thread tid 11 in func_00BDE8B8 (from func_012900F8+0x30): usleep(100) loop
    while *(0x20000FC0) < 0x1D947 = RSX label 252 (cellGcmGetLabelAddress(byte obj+0x6710)), a GPU fence.
    Cause: "FIFO resync (jump-park) 0x940C0 -> put 0xA9E10, rescued 2 fences, 0 labels" right before:
    the 50 ms GCM_PARK_GRACE_MS ran out before the Edge job filled the self-JUMP hole, the span with the
    label release was dropped. Test: run42 with GCM_PARK_GRACE_MS=10000 (if the park then resolves, the
    job is just late; if it still resyncs, the job never comes).
  - run41 (16:41, frames to 15600 then stop ~630 s): another stall form, also right after a jump-park
    resync (0x20F9F0, line 9986473): render tid 11 waits in LLE libspurs_jq (lr 0x481030D8, jq 0x11390A00)
    on flag 1 bits 0x4 ("LONG flag_wait" from line 9992444).
  - TWO SESSIONS on this repo (2026-11-28): session B drives the game and owns job performance
    (spurs_job.c, job_diag.c, BLACKLIST_JOBPROF; runs out/m5/fb_runN). The other session owns the FIFO
    park/resync stall (cellGcmSys.c patch copy, run_secondary.py; runs out/m5/cc_runN). One game
    instance at a time. Pending test: run40 command + GCM_PARK_GRACE_MS=10000.
  - [session B] run41 pad script: START+CROSS at 200/203 s and 300/303 s seems to skip cinematic parts
    (frame 15200 by 600 s). BLACKLIST_JOBPROF=1 (job_diag.c + 3 marks patched into spurs_job.c) prints per
    job-binary size: count, stage/run/post us, busy %, job-thread count, every 10 s. run42 (menus only,
    window closed externally at ~70 s): ~50 us per job (stage ~14 + run ~20 + post ~7), 2 job threads.
    So the gameplay ~1 fps of run41 is probably NOT job cost (my 2.4 ms/job estimate was wrong).
    fb_run43 (17:29-17:50): GCM_PARK_GRACE_MS=10000 + JOBPROF + run41 pad script, 1200 s.
  - [session B] fb_run43 RESULT: with GCM_PARK_GRACE_MS=10000 there are 0 jump-park resyncs and frames
    keep coming (21664 @600 s, 32352 @900 s, 42336 @1180 s, ~36 fps late). The Edge job that fills the
    self-JUMP hole is late, not missing. Jobs: 21216 B ~2430/s 25 us, 70688 B (0x343F) ~1970/s 83 us,
    ~22% of one thread, 2 job threads. BUT the dark-sky scene of run41/fb_run43 is the PAUSE screen
    (HUD "PAUSED" bottom right, frame 42960): START at 300 s paused the game. Use only the 200/203 s
    START+CROSS. fb_run44 (17:55-18:16) tests that + stick 500-1180 s.
  - PARK GRACE DEFAULT (2026-11-28, after fb_run43): blacklist_paths.cpp prepare now sets
    GCM_PARK_GRACE_MS=10000 unless the environment sets it. Not built yet (exe locked by fb_run44).
    Side effect: a park the title really abandons now freezes the FIFO once for 10 s. Fallback if that
    bites: make the resync rescue walk (cellGcmSys.c ~1954) step past CALLs instead of stopping there,
    so label releases after a CALL are not lost. (Built into build/d3d12 by session B; fb_run45 tests it.)
  - fb_run44 "static scene" = LIVE GAMEPLAY tutorial: full-res crop of ld_fb_run44/frame_018960.ppm shows
    "X CLIMB" + "PRESS L3 TO CROUCH / REDUCING YOUR VISIBILITY AND SOUND". The tutorial likely gates
    movement on L3 (PAD_SCRIPT 0x0002). 320x180 PNGs are too small for HUD text: crop the PPM.
    session B's fb_run46 taps L3 every 5 s from the prompt, then CROSS, then stick forward.
  - LOG VOLUME (2026-11-28, fps/stutter lane): fb_run44 printed 10M lines in 1200 s. Upstream PS3_VERBOSE
    (runtime/ps3_log.h) gates most of them, but unset + redirected stderr = verbose ON, i.e. every
    run_secondary run. All guest threads share one stderr FILE lock (ps3_log.h: can starve threads for
    seconds). CMakeLists now also gates cellSpurs _SendSignal/CreateTask, sys_event "queue FULL -> EBUSY"
    and spu_workload async dispatch/RETURNED/"[taskset] built". PS3_VERBOSE=0 = quiet; PAD_SCRIPT,
    [cellPad], [live-draw] frame N, watchdog and LONG flag_wait lines stay. NEXT: fps with PS3_VERBOSE=0
    vs fb_run44 (~8 fps); the user's stutter report came from a redirected (verbose) run.
  - EARLY STALL (fb_run45, frames stop at 1760 near press-start, ~15-20 s after the first pad poll; the
    20 s PAD_SCRIPT press never fired): render tid 11 is blocked in HLE sys_lwmutex_lock on lwmutex
    0x1AC72F58, taken in func_013FE114 (+0x40 -> func_001C0FE4) after a lookup (func_013AF0B0). tid 6
    (the thread that runs the cellFiber loader contexts) has func_013FE114+0x128 lower in its stack,
    but its thread ppu_context only shows a parked frame (func_0131998C -> func_0004A510 wait). Theory:
    a FIBER context holds the lwmutex (owner = tid 6, fibers share the thread id) and is suspended, or
    it waits for tid 11. Diag added (uncommitted, not built): patched ppu_sysprx.cpp copy records the
    lwmutex each blocked thread waits on (bl_lwm_wait), BLACKLIST_WATCHDOG now prints "blocked on
    lwmutex X: owner tid N, recursion R" and every fiber-ctx (state, lr, sp, guest stack "fiberctx").
    The upstream [LWM-BLOCK] line also shows the owner, but it is capped at the first 40 blocks.
    Built + committed 4c1696a; smoke run out/m5/cc_run1.log prints 4 suspended fiber contexts (tid 6).
    tid 6's parked frame func_0004A510 -> func_00049D30 is a lock wrapper (calls stubs func_019D5818 =
    sys_lwmutex_lock, 019D5C78 = trylock, 019D5850 = unlock). g_hle_inflight[6] is shared by the thread
    and its fiber contexts, so "not in HLE" for tid 6 proves nothing. Likely AB-BA: tid 11 holds lock A
    and waits on 0x1AC72F58, tid 6 (or one of its fibers) holds 0x1AC72F58 and waits on A.
    [session E] CORRECTION (Codex review of fb_run45 + scripts/waitgraph.py): AB-BA is NOT supported. tid 6 is
    blocked in event_queue_receive(q=52, timeout 0) since log line 499466 (lr 0x00C5EC14, syscall 130 at
    ppu_recomp_030.cpp ~69532; watchdog r3=0x34 r5=0). It holds the 0x1AC72F58 critical section while doing so
    (func_013FE114 locks the lookup mutex around its callbacks, ppu_recomp_059.cpp ~90601-90705), so tid 11 waits
    on tid 6, and tid 6 waits on queue 52 = port 51 (created at log ~488893, its FIRST wait), which nothing ever
    sends to. The 0131998C -> 0004A510 frames were stale stack words, not the live wait. Our fiber/lwmutex code
    already keeps the thread id across contexts and recurses for the same thread (fiber_context.cpp:112,
    ppu_sysprx.cpp:262/306/329), so it is not a fiber-ownership bug. NEXT: find the producer of port 51 (who
    creates/connects it, what should send: SPU thread, SPURS, sysutil, timer?) with EVT_PUSHLOG=<q> and the
    watchdog. Separate semantic gaps (not causal here): lwmutex recursion ignores SYS_SYNC_RECURSIVE (should be
    EDEADLK when not recursive), unlock does not check the owner (ppu_sysprx.cpp:344-354); JoinTask2 shim
    returns OK after 30 s even if still enabled (hle_shims.cpp:95-110).
    ROOT CAUSE FOUND (Codex, from code + log; commit 61a2c7a): port 51's producer is func_017267C0, the job of
    Blacklist::TaskWorkerThread (tid 8). func_00C5B574 builds a 0x28 completion object (+0x1C queue, +0x20 port;
    ports 50-62 / queues 51-63 in one burst) and submits a job via func_00197584 -> _cellSyncLFQueuePushBody with
    r5=0 (non-blocking), IGNORING the result (ppu_recomp_003.cpp ~133761); the job ends with syscall 138 on the
    port (ppu_recomp_067.cpp ~87893). All ports 50-62 send except 51. Upstream cellSyncLFQueueTryPush/TryPop return
    BUSY when their single host-lock CAS fails even with room/data (cellSync.c ~659/~717); our shim mapped BUSY to
    AGAIN, so a push racing a worker pop was silently dropped. FIX (src/compat/hle_shims.cpp lfq_retry_busy): retry
    while BUSY (lock held for one memcpy), AGAIN only for FULL/EMPTY. TU compiles; NOT run-tested yet: verify with
    ~10 early boots to the menu (the stall was intermittent) and waitgraph.py on any hang. Upstream bug to record.
    b2d9130 (ChatGPT review): upstream blocking cellSyncLFQueuePush/Pop (cellSync.c 630/688) retry by calling
    themselves with pointers already through GUEST_PTR; GUEST_PTR = vm_base + (u32)p and vm_base is only 64 KiB
    aligned (VirtualAlloc, main.cpp ~410), so the retry hit a wrong address when two consumers raced for the last
    element. The shim's blocking mode now loops over TryPush/TryPop instead (no other caller of the upstream
    blocking functions; a scan found no other GUEST_PTR self-recursion). "[lfq] non-blocking push on FULL queue"
    logs a real overflow (the game would drop that job). Compiles; not run-tested.
    Same-class audit (session E): the game's only cellSync imports are _cellSyncLFQueuePushBody/PopBody (fixed).
    Upstream cellSyncMutexTryLock (cellSync.c ~163) also returns BUSY when its CAS loses to an UNLOCK (lock free
    again); hardware retries the reservation. Not imported by this game, record for the upstream list.
    sys_spinlock_trylock / sys_lwmutex_trylock fail only when really held (single-word CAS): fine. Hardware rule
    (Gemini, consistent with the LL/SC design): lwarx/stwcx and getllar/putllc contention is retried inside the
    library and never surfaces as a Try* error, so any host-side "lost the CAS -> BUSY" is a bug.
    STUB AUDIT (session E, ee5735a): .venv/Scripts/python scripts/stub_audit.py [--only stub] [--csv F] classifies
    all 380 imports by the handler that runs: REAL 283, LLE 14 (libspurs_jq), STUB-OK 27, STUB-ERR 3, UNRESOLVED 53.
    No high-risk fake left: cellFsAio Init/Finish/Cancel are correct (AIO completes synchronously at submit);
    cellFsRmdir/cellFsUtime fake OK (matters only if saves delete folders); the rest of the unresolved/stubs are
    audio device registration, SPURS trace, spu_printf, exitspawn, and online-only sys_net/cellHttp/sceNp.
    TOOL: .venv/Scripts/python scripts/waitgraph.py <run.log> [--at SECONDS] prints every blocked thread at the
    last watchdog snapshot (HLE call, lwmutex + owner, queue + ports + sends since the wait, stack chain) and
    findings NO-PRODUCER (first wait, never sent to), LWM-CYCLE/SELF/OWNER-WAITS, UNLOGGED-PRODUCER, idle workers.
    fb_run45 -> tid 6 q52 port 51 in 0.6 s; healthy fb_run46/47 -> no findings. Needs PS3_VERBOSE=1 for port_send.
  - GAMEPLAY FPS (~8): NOT logging (fb_run46 with PS3_VERBOSE=0: 12.9 MB log, same ~8 fps). Jobs are
    ~22% of one thread (session B). New: BLACKLIST_PROF="<from>,<to>" (src/compat/profiler.cpp +
    patched ppu_loader.cpp accessor bl_ppu_contexts) samples every guest thread ~1/ms and prints per
    thread the share of "HLE <name>" vs "lr <addr>".
    cc_run2 (620-740 s gameplay, out/m5/cc_run2.log [PROF]): render tid 11 is 85% idle (lr 0x001973C8 =
    indirect call = event_queue_receive wait) + 7.6% label-252 wait -> NOT the limit. Main thread tid 6:
    75% inside cellFiberPpuContextRun (lr 0x001988B8, stub func_019D2788 = NID 0xABA1C563), 7.6% LLE
    libspurs_jq (0x481030D8), 6.6% ContextSwitch, 2% cellSpursJoinTask2. Busy: tid 16 (0x0014FA38 ->
    func_0014A904 + sys_time_get_system_time, timer/spin?), tid 19 (0x00EAEE4C), tid 22 (0x00F63808,
    8% _cellSpursSendSignal). A constant "lr X 100%" = blocked in a syscall (only HLE imports show as HLE).
    profiler.cpp now samples the RUNNING fiber ctx (bl_fiber_running_ctx in fiber_context.cpp) and keys
    on lr + 2 saved return addresses. NEXT: rerun the profile and find what the fibers spend time on.
    tid 16's hot loop (func_0014F9B0): poll func_0014F88C(r27) until != 0xFFFF, with a timeout from
    func_0014A904 (clock) -> a busy-poll that burns one host core, probably not the frame limit.
    fb_run49 fiber profile (BLACKLIST_PROF=650,750): tid 6 time is spread over fiber code
    (0x00198A40/0x001989BC < 0x0022286C < 0x00E43B80), LLE libspurs_jq waits (0x481030D8 / 0x481046A4,
    ~20%) and ContextSwitch (~9%): the main thread mostly WAITS for JobQueue jobs.
  - JQ JOB OVERLAY (2026-11-28): the JobQueue PM loads job binaries itself at LS 0x7C00, outside its
    lifted image, so they ran INTERPRETED. lift_spujob.py OVERLAYS lifts them at the load LSA and
    registers spu_overlay_register_verified_region(src EA, 0x7C00, size, img 0x32xxxxxx, bytes): a GET
    from the source EA makes it resident, the first dispatch byte-compares it once (mismatch ->
    interpreter, safe). First: 0x01E7AE00 (0x7E40 B, fp 0xEA6CB0CF5B05F21A, 515 funcs, 0 unsupported).
    Test cc_run3 (SPU_INTERP_STATS=120 + PROF 620-740) vs fb_run49. Other JQ job binaries: find with
    SPU_INTERP_STATS / BLACKLIST_DIAG_JQ and add to OVERLAYS.
    cc_run3 (overlay 0x1E7AE00 only): no gain (5-6 fps late). SPU_INTERP_STATS: still 11-24M steps/s,
    hot pages of the PM image 0x319C012A at LS 0x8000/0xD800/0x14C00-0x16000 (OTHER job binaries) and
    interpreter entries PM 0x502C (66803 calls / 120 s, missed by --auto-functions) + overlay
    0xA7A0/0xA918/0x9A5C/0xA9FC. Now: EXTRA_LIFT_ARGS (--return-entries + those entries) and ALL 6 "bin2"
    JOBCRT Ver14 binaries of the EBOOT as overlays (bin2 at +0x20, sizeBinary at +0x40): 0x1E4F780
    0x178F0, 0x1E67200 0x34D0, 0x1E6FC80 0xB040, 0x1E7AE00 0x7E40, 0x1E9CF80 0x1FC0, 0x1E9F080 0x146C0;
    ~4000 functions, 0 unsupported. BLACKLIST_JQ_OVERLAY=0 = A/B off. lift_spujob.py now generates into
    src/gen/spujob.new and swaps (session B's fb_run50 build linked a half-regenerated tree; that run died
    at 47 s: "stuck calling 0x72B73162" from tid 6 lr 0x012F1CC4; fb_run51 on the same exe did not).
    fb_run52 (6 overlays + PM split at 0x502C + --return-entries): interpreter load ~0 (was 11-24M
    steps/s) BUT "[spu-depth] img=832307498 pc=0x0D198 host_depth=2000 -- lifted call recursion, halting
    the SPU" (log line 40142; loop 0x5000 -> 0x231C -> 0x5A50 -> job 0x1B6D4 -> 0xB044 -> 0x8468) and
    the game stalled at frame 11968. RULE: no function splits in images whose code loops across the
    split (fall-through to a split becomes a nested host call). EXTRA_LIFT_ARGS is empty again; the
    6 overlays stay. NEXT: cc_run4 (overlays on, no splits): recursion? fps? Then BLACKLIST_JQ_OVERLAY=0 A/B.
  - GAMEPLAY FPS FIXED (cc_run4, 2026-11-28, build 8:41 PM = 3191f22 tree): with the 6 JQ job overlays
    lifted (no splits) gameplay runs 37.7-40.7 fps (watchdog 600 s frame 23296, 880 s frame 33856; dump
    times 39.4 fps late) vs 8.7 fps with BLACKLIST_JQ_OVERLAY=0 (session B's fb_run53, same build) =
    ~4.5x. No "[spu-depth]" recursion, no FATAL. SPU interpreter 4-5M steps/s left. Render tid 11 now
    waits ~37% on RSX label 252 (lr 0x00BDE8D8): the GPU side (FIFO drain / live-draw) is the next limit.
    The world below the horizon now shows faintly (out/m5/cc_ld4/frame_034560: runway, structures)
    instead of pure black; still far too dark (lighting composite, see session B's fb_run53 note).
  - TOOLS (2026-11-28): scripts/run_report.py <log> [--frames DIR] = one-page run summary (fps per
    watchdog mark, stalls, resyncs, lwmutex/fiber state, pad, busy [PROF] threads, live-draw drops,
    render-target sizes, last-frame brightness whole/lower half). scripts/shader_extract.py = AOT
    shaders step 1: splits the decrypted .sdat archives (CGB records: +8 u16 ucode size, +0xA type,
    ucode at +0x20) into out/shaders (677 VP + 2148 FP, 2139 unique FP).
  - [session B] fb_run46 (PS3_VERBOSE=0, L3 every 20 s from 500 s + CROSS 10 s after each, stick fwd
    500-1180 s): log 12.9 MB (was ~600 MB); frames 14400 @600, 16768 @900, 19040 @1180 (~8 fps late,
    same as verbose fb_run44, so logging is not the gameplay fps limit). L3 WORKS: the "PRESS L3 TO
    CROUCH" prompt is gone, only "X CLIMB" stays. From frame ~13920 the view moves (horizon drifts down
    = camera pitches up, waypoint marker 956,16 -> 900,224) but the waypoint distance stays "5 M": Sam
    does not walk. Pad layout is right (cellPad.h: RX/RY at 4/5, LX/LY at 6/7; press mode copies digital
    to pressure). Suspects: repeated L3 toggles crouch back, CROSS taps interrupt, or Sam faces the
    climbable obstacle. NEXT fb_run47: one L3 at 580 s, no CROSS, stick fwd 600-1180 s; check "5 M".
  - [session B] fb_run47 PAD MOVES SAM: waypoint "7 M" (cyan) at frames 13920/14640 -> "5 M" (yellow)
    from 15840 after the stick push at 600 s (motion in frames 14880-15120), then he stops at the
    climbable spot and "PRESS L3 TO CROUCH" + "X CLIMB" appear THERE (my L3 at 580 s came too early).
    Tutorial order: walk -> prompt -> L3 -> CROSS climb. REMAINING M5 GAP: the lower half of the frame
    (ground, Sam) is pure black even at 5x gain (ld_fb_run47/frame_015840: lower-half mean 2.7); only
    sky, clouds, horizon silhouettes, HUD and prompts draw. Next lead: what draws the world geometry
    (live-draw stats show drop{prim=8 surface=105}, textures decodefail=3; RSX_LIVE_FEED_DBG /
    GCM_METHOD_HIST on a gameplay frame).
  - [session B] RENDER-TARGET TABLE (fb_run47-51): live-draw MAX_SURFACES 64 never frees slots and filled
    before gameplay ("[surfsz] surface table full (64)", drop{surface} 447K of 1.3M groups). 256 and 1024
    filled too: the game renders into a VRAM ring at new offsets each frame (980 distinct keys by fb_run49:
    211x 64x64, 117x 1376x1, 115x 256x1, 83x 128x128, ...; w/h are the real SURFACE_CLIP values, 1-row
    targets are reduction chains). Fix (CMakeLists rsx_live_draw.c block): 1024 slots + LRU reuse of a slot
    idle >= 2 frames (slots 0-2 = display buffers kept), "[surfsz] evict slot ..." logs. fb_run51:
    drop{surface}=0, BUT the lower half is still black (~2.5): the world draws now run, their output does
    not reach the screen. fb_run52: LD_SURF_DUMP=out/m5/surf_fb_run52 at frame 15500 (every live surface
    + non-black count) to see which target holds the world and where it is lost.
    fb_run50 aborted at 47 s ("FATAL: stuck calling 0x72B73162", tid 6): a build linked while
    src/gen/spujob was being regenerated (mixed tree); lift_spujob.py now swaps a finished .new dir in.
  - [session B] fb_run53 (BLACKLIST_JQ_OVERLAY=0, LD_SURF_DUMP=out/m5/surf_fb_run53 at frame 15500,
    1024 PPMs + "[surf-dump] slot=N loc:off WxH nonblack= draw_gen= clear_gen=" lines): THE WORLD IS
    DRAWN. 1137x640 targets at 0x0CFB0000 / 0CFB2400 / 0CFB3800 / 0CFB4C00 / 0CFB7400 / 0CFB8800
    (slots 28, 26, 27, 43, 149, 150; offsets 0x1400 = one 1280x4 B row apart, i.e. MRT planes / overlapping
    views of one buffer). Slot 150 = G-buffer-like (structure, railings, vehicle shapes in white/black),
    slot 26 = cyan fill + horizon objects, slot 28/43 = lit scene: sky fine, below the horizon ~black.
    So the LIGHTING/COMPOSITE pass does not see the G-buffer. MRT is supported in live draw (B..D via
    ld_rt_count, line ~7476). Texture decodefail (7538) are small LUTs (fmt 0x81 32x32, 0x95 128x1, 0xBB
    3x3), not the G-buffer. NEXT: which textures the lighting draws into slot 28 sample and how they resolve
    (texture offset 0x0CFBxxxx at 1137x640 vs the surfaces keyed per offset+size; "surface window"/alias
    logic, LD_TEXSRC_DBG / LD_ALIAS_DBG / RSX_DRAW_CSV with RSX_DRAW_CSV_FROM=<frame>). Also depth: the
    lighting may sample the zeta (self_zeta_read / zdepth snapshot) -- check zeta for these passes.
    (Overlap worry CLEARED by fb_run54, see below.)
  - [session B] fb_run54 (RSX_DRAW_CSV from frame 15500 = out/m5/fb_run54.csv, RSX_TARGET_TRACE, LD_DRAW_DUMP
    every 4 draws in out/m5/dd_fb_run54; launcher scratch/fb_run54.sh):
    * The 0x0CFBxxxx targets are NOT aliases: all have pitch 49152 (0xC000) and sit side by side in one wide
      buffer (F16 1137 px = 9096 B < 0x2400; RGBA8 1137 px = 4548 B < 0x1400). Exact offset+size lookup is right.
    * Frame layout (~205 draws): depth prepass 297-306 (zeta 0xEDB0000 pitch 5120, cmask 0), G-buffer MRT pass
      307-335 (ct=0x1F: A=CFB2400 RGBA8, B=CFB4C00, C=CFB7400, D=CFB8800; A cleared to argb 0x00007BD0), lighting
      336/337 into CFB0000 (F16) sampling 0:CFB2400 fmt 0xBF, 1:CFB4C00, 2:CFB7400, 3:CFB8800, 15:CFB3800 (A5);
      later passes (356-392) sample CFB2400 as 0xBF too.
    * BUG: 0xBF = LINEAR | Y16_X16_FLOAT, but CFB2400 is an A8R8G8B8 target. Upstream's alias-hit path never
      compares formats and binds the RGBA8 SRV. The clear 0x7BD0 as fp16 = 64000.0 = far-plane view depth, so
      the lighting reconstructs positions from garbage depth: sky ok, black below the horizon.
      FIX (compiled as an object, not linked/tested yet): src/compat/live_draw/bl_alias_reinterp.inc, #included via
      the rsx_live_draw.c bl_patch_upstream block. Same-size alias with RGBA8 surface + tex Y16X16_FLOAT / X32_FLOAT
      -> a conversion pass (rebuild the BE word A<<24|R<<16|G<<8|B; X = LOW half, as PK2H and RPCS3's swapped R16G16 upload; if the
      lower half is still wrong, try the other order first) into an R16G16/R32 copy, cached
      per surface+mode, redone on swin_wgen change. LD_ALIAS_FMT=0 = off. Logs "[alias-fmt] tex ... -> ...".
      TEST: fb_run55 = fb_run54.sh renamed to 55; check "[alias-fmt]" lines and the lower half of frames >= 15500.
    * SECOND GAP: after the MRT pass MRT0 (CFB2400) holds only far horizon objects; the near world (railings,
      vehicles) is in MRT3 (slot 150). Either MRT0 writes are lost (FP packs colour0 PK2H-style and the
      translator writes the float into RGBA8 UNORM?) or D is stale. Next: read draw 310's FP HLSL; extend
      LD_DRAW_DUMP to dump mrt[1..3] too.
    * Guest-memory decode of Y16X16_FLOAT (texture_srv_slot path) falls to the raw-bytes default: also wrong, unused here.
  - [session B] fb_run55 (alias-fmt fix linked, LD_HLSL_DUMP=out/m5/hlsl_fb_run55): one pair, "[alias-fmt] tex
    0:0x0CFB2400 fmt=0xBF 1137x640 pitch=49152 on surface[26] RGBA8 -> R16G16_FLOAT X=low". Frame 15120 lower half
    4.1 -> 6.4: the grass now lights (magenta tint: check albedo/MRT1 decode), ground/structure still dark. Run was
    slower and ended at frame 15360 (no CSV, no surf dump). G-buffer FP (hlsl_04b96f1ca5666c2b.ps.txt) writes
    t0 = up4ub(pk2h(h3.zw)).zyxw -> host RGBA = (ylo, xhi, xlo, yhi) -> word A<<24|R<<16|G<<8|B = y<<16 | x, so
    X = LOW half is confirmed (keep the default; LD_ALIAS_FMT_SWAP stays only as an A/B switch).
    Open: why near geometry leaves MRT0 at the clear value. Added src/compat/live_draw/bl_draw_dump_mrt.inc
    (LD_DRAW_DUMP also writes ..._mrtN.ppm for planes B..D). Not built yet. NEXT fb_run56 (scratch/fb_run56.sh):
    build, then CSV from 15000, surf dump 15001, timeout 800; compare MRT0 vs MRT3 per draw 307-335.
    Watch for asfloat(pk2h) denormals: when y = 0 the packed word is a float denormal and may be flushed to 0
    by the GPU (D3D allows denorm flush) -> MRT0 = 0, not the clear value.
  - [session B] fb_run56 (bl_draw_dump_mrt.inc built): low system memory (3.1/31 GB free, Claude Code reaped the
    wrapper shell; game + runner survived), only frame 13861 in 800 s, so no CSV/dumps (FROM was 15000). Frame
    13440 (gameplay) shows lit fence, grass and rocks below the horizon: the alias-fmt fix works for those.
    Session A owns the zeta-table LRU (bl_zeta_reuse.inc; the table filled at frame ~19400 with ~7 GB of depth
    resources). NEXT fb_run57 (scratch/fb_run57.sh: CSV from 13500, surf dump 13501) after session A's ft_run3.
  - [session B] fb_run57 RESULT (zeta reuse on, 16800 frames in 820 s once session C's precompile stopped;
    out/m5/fb_run57.csv from 13500, dd_fb_run57 with _mrtN planes): the G-buffer pass has only 24 draws per frame
    (~17K verts, frames 13501/15001/16001), all of them run: distant props, grass, a rock. The near railings,
    fence and terrain are NEVER SUBMITTED in gameplay frames. MRT3 (0x0CFB8800) is identical before and after the
    G-buffer pass and is never cleared: its railings are stale pixels from an earlier scene, not this frame.
    So the renderer side is done for now (the alias-fmt fix lights everything that is drawn); the remaining
    black is MISSING DRAWS from the game side (visibility / SPU culling / Edge geometry not producing draws).
    Draws/frame over the run: median 181, max 244. NEXT lead (game side): find who builds the static-mesh draw
    list (UE3 scene rendering on PS3: SPU visibility/occlusion jobs, Edge geometry; check which job images
    run per frame vs the 7 unlifted ones and the "NULL list entries" note b) above).
  - [session B] 3D TEXTURES (2026-11-28 late): the G-buffer FP samples unit 7 as a dither mask and discards when
    h6.w - tex7.w*h6.w < c1.x. That texture is a B8 32x32x32 VOLUME ("fmt=0x81 dim=3 depth=32 mips=6", 6 of them),
    remap 0x02FF (B routed to alpha, RGB forced 0). Upstream decodes only 2D (white fallback, ~34K decode failures
    per run) and never passed a vol mask to the FP translator although it supports Texture3D.
    FIX src/compat/live_draw/bl_volume_tex.inc (LD_VOLUME_TEX=0 = off): vol mask in the PSO key + translator
    (rsx_fp_decompile_buffered_shadow_color_expand_vol_ex) + rsx_fp_apply_unnorm_scale, swizzled/linear 3D decode
    (x,y,z bits interleaved) through decode_texel into an R8G8B8A8 Texture3D, white 1x1x1 volume on failure.
    fb_run59: "[vol-tex] ... 32x32x32 swizzled remap=0x02FF -> Texture3D", textures decodefail 7409 -> 20, cache
    full 9935 -> 2155 (MAX_TEXTURES 4096, session A). G-buffer still 24 draws/frame: the volume fix does not
    bring back missing DRAWS (that gap stays game side, sessions A/D).
    LD_B8_ALPHA=1 (bl_b8_alpha.inc, default off) is NOT needed (the remap already routes B to alpha) and makes
    the lower half darker (fb_run58/59 ~3-4.8 vs fb_run57 ~7): leave it off.
    Lower-half brightness: fb_run57 ~7, fb_run59 ~4.7 (both with different camera positions; not an A/B).
    NEXT (session B): docs/ZETA_AS_COLOR.md (session E design): depth buffers sampled as A8R8G8B8 (d219/d355 max-depth
    downsample, d274 stencil lookup) read guest VRAM garbage; implement next to bl_alias_reinterp.inc, log t.remap
    in the RSX_DRAW_CSV tex token, A/B with scripts/frame_diff.py.
  - [session B] ZETA-AS-COLOUR written (2026-11-29 ~12:00 AM, compiles as an object, NOT run yet):
    src/compat/live_draw/bl_zeta_color.inc + 3 REPLACE pairs (hook before the colour-surface selection, include,
    SRV_CPU_HEAP_SLOTS +24). An A8R8G8B8/D8R8G8B8 read of a live host zeta (same location+offset, not this draw's
    DSV, cleared or drawn) runs a pass: depth plane (R32_FLOAT_X8X24_TYPELESS) + stencil plane
    (X32_TYPELESS_G8X24_UINT, plane 1) -> D24S8 bytes A,R,G,B = Zhi,Zmid,Zlo,S -> remap like remap_comp -> RGBA8
    copy bound with identity mapping; redone on every bind; "[zeta-color]" logs. LD_ZETA_COLOR=0 = off.
    RSX_DRAW_CSV now also writes "rmN=XXXX" (texture remap) after each u:loc:off:fmt:WxH token.
    TEST: scratch/fb_run60.sh (on) and fb_run61.sh (LD_ZETA_COLOR=0) after a relink; compare
    frame_inspect.py / frame_diff.py on the two CSVs and the lower-half brightness.
    Known limit: two zetas of the same size packed for ONE draw share an entry (the second overwrites the first).
  - [session B] fb_run60 (LD_ZETA_COLOR on) / fb_run61 (off), same env, CSV from 13500, both reached ~16320:
    VERIFIED. "[zeta-color]" packs ~65K per run, remap 0xAA93 on the depth downsamples (as docs/ZETA_AS_COLOR.md
    predicted), 0xAAE4 on the 71x40 stencil lookup (0x0D376000). Gameplay binds per frame: 0x0513D880 512x256 (9),
    0x053B4880 256x256 (16), scene zeta 0x0EDB0000 1137x640 (1). Downsample targets in frame 13500/13501
    (dd_fb_run60 vs dd_fb_run61, i0016/i0020/i0032/i0044): OFF = all one value (0, mean 0.0); ON = 6-36 distinct
    values, mean 2-32 = real depth reaches the max-depth chains. No D3D errors. Lower-half brightness ON ~8.7 vs
    OFF ~10.3 (frames 13440-16080; plausible: shadow/AO depth now real instead of 0; no reference to prove it).
    Both runs are much brighter than fb_run57 (~7) / fb_run59 (~4.7): volume textures on, LD_B8_ALPHA off.
    frame_diff.py of two runs is not a clean A/B (gameplay timing differs: 187 vs 204 draws in frame 15001).
  - [session B] HYPOTHESIS after session D's fb_run62 EDGECULL (camera solved at (-19465, -1841, -235), mesh
    origins z 0..16, nothing submitted nearer than ~45 m, Edge viewport 1137x640 correct): the CAMERA IS BELOW THE
    GROUND. Ground/fence seen from underneath (backface/Edge culled -> lower half black, sky fine) and the zone/cell
    visibility lookup for an out-of-zone camera submits only far meshes. Checks: camera z over time (census, free
    fall or constant?), ZoneVisibility 0125B760 cell for the camera, the player ground raycast (Havok phantom
    func_013E2134 with NULL list entries, note b). If confirmed, the remaining world gap is physics/collision,
    not the renderer.
    COUNTER-EVIDENCE (session B, same night): MRT0 view depth (X half, fp16) in fb_run57 frame 13500 at the bottom
    screen rows = grass at 134-220 units, rows 500-600 = 136-353. Bottom-screen rays point down, so the grass is
    BELOW the camera at ~1.3-2.2 m: the camera is above the ground at a normal eye height. Session D notes the Edge
    in14 translations are grid-snapped sector origins (z ~0), so camera z -235 proves nothing. Missing = the ground
    surface itself + near static meshes; next: is the terrain drawn by Edge at all or by a separate terrain path.
  - [session B] fb_run63 (aio_defer.cpp ON, PS3_FSLOG=1, commit 40b08d3): AIO completions now fire after the
    submit returns ("[aio-defer]", 16886 aio reads: fd 6 Blacklist.umd 12273, fd 10 menu.asstrm, fd 13 Blacklist.asstrm,
    animation bundles). BUT the level sector stream S_AFB_Global_00_strm_m.asstrm (fd 14) still gets ONE plain 57 KB
    read and ZERO aio reads: the race was real but is not what keeps the sectors out; the streamer never requests them.
    fb_run63 frames are DARKER (lower half 2.8-2.9 at 14400/15120 vs fb_run62 9.3) and the near grass is gone:
    timing difference or an aio_defer side effect -> A/B needed: same env with BLACKLIST_AIO_SYNC=1 (old behaviour).
    If AIO_SYNC=1 is brighter, flip aio_defer to opt-in (it is pushed with deferral ON by default).
  - [session B] PAUSED 2026-11-29 ~1:45 AM. RESUME HERE (session B lane = live-draw renderer):
    1. fb_run64 = fb_run63 env + BLACKLIST_AIO_SYNC=1 (old inline AIO callbacks). Lower-half brightness vs fb_run63
       (2.9) / fb_run62 (9.3) at frames 14400/15120: if clearly brighter, aio_defer causes the darkening -> make it
       opt-in (BLACKLIST_AIO_DEFER=1) until understood. Env (scratch/ is untracked): BLACKLIST_USERDATA, BLACKLIST_WINDOW=
       secondary, RSX_LIVE_DRAW=1, PS3_VERBOSE=0, BLACKLIST_JQ_OVERLAY=0, PS3_FSLOG=1, LD_FRAME_DUMP=out/m5/ld_fb_runN
       LD_FRAME_DUMP_EVERY=240, PAD_SCRIPT="8:0x0008,14:0x0008,20:0x0008,28:0x4000,36:0x4000,200:0x0008,203:0x4000,
       720:0x0002,760:0x4000", run_secondary.py --timeout 720.
    2. fb_run65 = same env without AIO_SYNC (defer on) + BLACKLIST_DIAG_LFQ=1 (session D's counters): where the
       parsed S_AFB sector requests stop between LoadingFiber and TexStreamThread (the .asstrm payload is never read).
    Slot order when paused: terminal E's early boots (with BLACKLIST_AIO_SYNC=1) -> session A relink + ft_run8 -> fb_run64/65.
    Renderer status: alias-fmt (G-buffer depth), volume textures, zeta-as-colour verified and pushed; remaining black
    = missing near geometry = level sector streaming (game side), not the renderer.
  - [terminal B] fb_run64 RESULT (2026-11-29, AIO_SYNC=1, frame 16064 in 720 s): lower half 5.8-6.0 at 13920-16080
    (fb_run62 9.3, fb_run63 2.8). Side by side (frame 14400): fb_run63 faces ANOTHER direction (camera timing),
    so its "darkening" is mostly view; fb_run64 = fb_run62's view (rock + grass present) but dimmer. fb_run62 ran an
    older exe with heavy diag (EDGECULL/FIFOPUT/draw dumps) -> not a clean A/B either. Brightness is too
    timing-dependent to blame aio_defer; deferral stays ON by default. Relinked 2026-11-29 with BLACKLIST_DIAG_LFQ.
  - [terminal B] fb_run65 RESULT (defer on + BLACKLIST_DIAG_LFQ=1, frame 16064): the TexStream queue q=0x021EA700
    (push lr 0x00BCAD70, pop lr 0x00BCBAF4) moves: push 14488/14488 ok, pop 17453 in / 14488 ok / 2965 AGAIN
    (empty), count 0 at the end -> requests are NOT stranded in the LFQueue; every pushed item is popped. Never-pushed
    queues 0x19502000/2380/2700 (adjacent, polled ~3790x) = Blacklist::DestructionThread (idle, not streaming).
    0x1159F480 8 pushes / 8328 polls (lr 001E58D0 / 013AEB00), 0x02139900 never pushed (pop lr 00198B90).
    fd 14 = S_AFB_Global_00_strm_m.asstrm again. fb_run66 = same + PS3_FSLOG_READS=14 (terminal A's ask).
  - [terminal B] fb_run66 RESULT: THE .ASSTRM IS READ, AND THRASHES. 38,475 plain reads on fd 14 ([fsread] lines,
    from log line 11786 to the end), 3,321.7 MB read, but only 30.2 MB unique (366 distinct chunks, 57-104 KB) of
    75.6 MB: every chunk is re-read ~100-680 times (top: pos 49021730 x677, 4283213 x659, 49079074 x618). So
    I/O works and the LFQueue works; the streamer loads chunks and does not keep/accept them, then re-requests.
    Suspects: (a) stream pool / memory budget too small (what the game thinks it has: sys_memory_get_user_memory_size,
    RSX local memory size, cellGcmGetConfiguration), so loaded chunks are evicted at once; (b) the post-read step
    rejects the data (decompress/validate, or a completion flag the consumer never sees, e.g. an RSX upload fence/
    label); (c) the request-done bookkeeping in TexStreamThread (00BCBAA0) is never marked, so the pusher 00BCAAC8
    re-queues the same requests every tick. Next: what happens to a chunk after its read (terminal A static; B
    can watch the destination buffer / done flag with PPU_WWATCH).
    Offline on fb_run66: reads always come with new pushes (~2.6 reads/push, 0 reads in push-free windows); a
    chunk is re-read after a median of 40 other chunks (p90 148), never back to back -> NOT a reject/retry loop.
  - [terminal B] fb_run67 (BLACKLIST_DIAG_ZLIB=1 tally, new BLACKLIST_DIAG_ZLIB_FROM=N): 42,496 Uncompress calls,
    all return r3 != 0 (none 0) -> no decompress failures. FIRST RUN WITH TERMINAL C's FP FIXES (42a63d3): lower
    half 13.5-13.9 vs 5.8-7.4 (fb_run66); fence/near structures now draw, but the big rock at frame 14400 is
    saturated BLUE (suspect fixes regression; fb_run69 BL_FP_FIX=0 vs fb_run70 ON with draw/HLSL dumps).
    The opaque white box at the HUD hexagon and the grey lower-right box are OLD (in fb_run62 too).
  - [terminal B] fb_run68 STREAM BUDGET COLLAPSE CONFIRMED (BLACKLIST_DIAG_STREAM=1, diag_hooks.cpp, per second;
    terminal A's rule 00BCAEB0, docs/SECTOR_STREAMING.md section 6): gmm+0x14 (game's free RSX-local) 0x079D1B80
    (122 MB) at t=41 -> 0x02E4DA00 (46 MB) at t=81 (level load), 26-38 MB in gameplay; allocator headroom v =
    hi 0xCC4B0000 - lo [0x21F1D08] only 0.5-4.4 MB (f ~ 1 -> threshold ~30 MB). Budget +0x9C pinned at used +0x98
    (12-24 MB, was 40 MB = 0x02800000 before gameplay) -> every new want evicts -> the thrash. Not a leak (flat in
    gameplay). Open: is ~200 MB RSX-local in use real (hardware would thrash too?) or inflated by us. Next: census
    of the gmm allocator by caller: PPU_WWATCH=0x021F1D08 (allocator lo, static EA) with lr; writer names from
    terminal A: alloc 00BE5604 (writes +0x14 at 00BE570C), free 00BE5934 (00BE59AC), resize 00BE59D0 (00BE5A48),
    tiled 00BE5804/00BE5908, display/RT 00BE442C/00BE44A0; callers UnMemAlloc 001C0B00, UnMemReAlloc 001C0C44,
    Geometry 00BAB7F8/00BAB950, VertexBuffer 00BDDD50, IndexBuffer 00BDE7B8, CubeTextureData 00BDEC00,
    TextureData 00BDF234, VolumeTexture 00BDF6E4, SectionConfigInfo 00BECCA8/00BECD5C, SPURingBuffer 00BED64C,
    AnimBundleData 013DB7C0, IndexChunkAllocator 016EE2BC. cellGcmGetTiledPitchSize upstream looks right.
  - [terminal B] fb_run69 (BL_FP_FIX=0) / fb_run70 (fixes ON): same camera, but frame_diff 14400 aligns only 141 of
    186/209 draws (different resident sectors per run) -> screenshot A/B of FP fixes is not possible while the
    resident set is random. Rock not on screen in either. Terminal C dropped that path (offline harness instead).
  - [terminal B] fb_run71 (PPU_WWATCH on allocator lo 0x21F1D08) VOID: lr always inside gmmAlloc.cpp (00BDBA90 /
    00BDA604), and the watch overhead changed timing -> NULL bctrs on tid 16 (func_013AA834 chain) and exit rc=3 at
    ~82 s. Do not store-watch the allocator. Terminal A's gmm layout (SDK sample gmm): allocators A0 0x21F1BFC,
    A1 0x21F1CF8 (stride 0xFC), A+0x10 linear bump ptr (A1: 0x21F1D08 = "lo"), A1+0x2C 0x21F1D24 tile/top list
    head ("hi" = [[0x21F1D24]+0x14]), A1+0x34 0x21F1D2C free-list head (next +0x24, size +4 >> 5), block +0xC
    fence, +0x14 address. Owner not stored: use lr at 00BE5604 entry.
  - [terminal B] fb_run72 BLACKLIST_STREAM_BUDGET=1 (game_patches.cpp: 0xBCAEA8 / 0xBCAEAC floats 18 MB / 12 MB -> 0,
    terminal A's constants; BLACKLIST_STREAM_CAP=<hex> raises the 40 MB cap at 0x1ABE270): THRASH GONE. fd 14:
    460 reads, 38.9 MB total, 34.3 MB unique (x1.1 vs x110). Budget stays 0x02800000 (40 MB), used 36 MB; game's
    free RSX-local falls to 13 MB (chunks come from GMM), no alloc failure, 2 null-calls (as usual), 720 s clean.
    BUT THE NEAR WORLD IS STILL BLACK (lower half 5.2-5.5, only grass at lower right; frame 14400 195 draws). So
    TexStreamThread = texture mip streaming; its thrash was real but is NOT the cause of the missing near world.
    Keep the patch opt-in (real hardware would thrash the same way only if its gmm count is also this low: open).
    Use BLACKLIST_STREAM_BUDGET=1 in later runs anyway: it removes ~3.3 GB of re-reads per run (timing noise).
  - [terminal B] fb_run73 (budget patch ON, [prim-drop] log in patched rsx_live_draw.c, [diag-postload] sampler):
    1. live-draw "drop prim" (~3.6/frame in gameplay, 0 in menus) are ALL POINTS (prim 1, ~650 verts, from frame
       1440): point-sprite particles (rain), not the ground. rsx_vertex_topology_plan takes only TRIANGLES/TRI_STRIP/
       TRI_FAN/QUADS -> points/lines/QUAD_STRIP/POLYGON are dropped (renderer gap, low priority).
    2. Sublevel post-load (terminal A: ProcessPostAsyncLevelLoading 014D3BD0, state [0x023F56F0], LoadingFiber done
       [0x02321EDC], sub-state [0x02321EF0], ctx [0x02003DB0]): 0/done 0 (6 s) -> 0/done 1 ctx 0x11408E50 (39 s) ->
       4/done 0/sub 1 (6 s) -> idle 0/done 1 for the rest. The machine completes; sublevels attach. Not the bug.
    Next lane (terminal A, static): per-mesh visibility (ZoneVisibility 0125B760 / CellVisibility 0125ADDC).
  - [terminal B] fb_run74 (no 200/203 s skip presses, 900 s): gameplay still starts ~frame 12960. KEY: the in-engine
    cinematics (e.g. frame 11520: rubble, fire, close terrain) draw the NEAR world correctly; it goes black only with
    the gameplay camera. fb_run75 (BLACKLIST_DIAG_PROPS=1, terminal A 24fbfde, wraps DepthMaterialProps vf29
    01235D08): vf29 never runs during cinematics; gameplay prop list n=24 (1 prop < 1000, 0 < 500), camera
    (-19466,-1832,-239) = Edge census camera, near props fade 255. fb_run76 (LOD_SIZE/CULL_SCALE=0) stopped early,
    void (superseded). fb_run77 (terminal A 3d116a8: MAIN report reads from the guest record + rising ZPASS count,
    occlusion queries used to read 0): menu abort() at frame 2592 = __cxa_pure_virtual race on the LoadingFiber
    (lr 0x012F1CC4, as fb_run50; terminal A doc section 11), intermittent. fb_run78 (identical rerun): reaches
    gameplay; LENS FLARES / CORONAS now appear (occlusion-driven light visibility works), lower half 10-12 (flares),
    but the prop list is still n=24 and the ground is still black.
  - [terminal B] fb_run79 (5006c9f, occlusion-query census): the query group holds only 12-16 FAR objects (all
    > 10000 units), occluded(bit2)=0, none near. MAIN report reads: 98,304, non-zcull 69,302 with 0 zeros (idx 6..23,
    rising ZPASS values), zcull idx 10001/10002 = 0 as designed. PROP OCCLUSION IS NOT THE CULLER; the 24-prop list
    is decided upstream (visibility / list builder inside vf29 01235D08, terminal A lane). Keep the report fix.
  - [terminal B + A] BLACK NEAR WORLD SOLVED (2026-11-29, fb_run80-83, terminal A's map in docs/SECTOR_STREAMING.md
    sections 12-13). The game decides per-object visibility ON THE GPU: VisibilityPass 01289F88 draws one POINT
    per object (VP 585 / FP 1872, samples the HOM) into a 256x128 A8R8G8B8 target in MAIN memory, one byte per
    object (bit0 in view, bit1 not occluded, bits 5-7 = 1); after the label the CPU reads it back (0128E468) and
    0128D588 keeps an object for the main view only when byte & 3 == 3. Upstream live-draw DROPPED all POINTS
    (rsx_vertex_topology_plan) and never writes surfaces back to guest memory, so the CPU read stale words
    (fb_run80: near candidate fl 0x0C/0x02/0x2C..., never the 0xE0 bits) and culled the near world. Cinematics
    skip that pass, so they drew fine.
    fb_run81/82 BLACKLIST_VIS_FILL=1 (fill the POINTS target with 0xFF, now removed): candidates 245 -> 678, near
    world drawn, but everything visible (~1950 draws/frame, 0.5-4 fps, white flare blobs) -> chain proven.
    FIX (fb_run83, default ON, BLACKLIST_POINTS=0 = upstream): src/compat/live_draw/bl_points_vis.inc + CMake
    anchors in the rsx_live_draw.c block: POINTS = D3D12 POINTLIST (render_state_t.bl_points -> POINT PSO
    topology type, keyed), points index path, and after a POINTS draw into an 8-bit MAIN target a synchronous
    readback into guest memory (BLACKLIST_POINTS_LOG=1 prints [points-wb]). Result: gameplay draws Sam, fire,
    debris, trees, terrain (out/m5/ld_fb_run83; lower half 20.7-21.6 vs 3); 3 visibility targets per frame
    (0x8F0080 916-1017 visible texels, words E0/EF/F0, 0x7B00080, 0x7B20100).
    OPEN: (1) four big white star/plane-shaped sprites in the gameplay sky (every frame; flare sprites?);
    (2) gameplay fps frames 13500-16000: fb_run72 9.3, fb_run74 10.1 (no fix), fb_run83 7.5 (fix) -> the readback
    costs ~20%, the rest is general renderer cost. One synchronous flush per POINTS draw (3/frame) -> defer the copy to the
    label wait the CPU blocks on (00BDE8B8), or batch at frame end; (3) the FP16 512x1 LOCAL POINTS pass (lights)
    now draws but is not written back (check flare visibility); (4) 1 ms/draw renderer cost (60 fps phase).
  - [terminal B] SKY SPRITES SOLVED (zp_rel / zp_0, 900 s each, terminal A f04947e): the four white shapes were lens
    flares fed by the absolute fake ZPASS counter. With ZPASS relative to the last CLEAR_REPORT_VALUE (default
    now) they are gone and small plausible flares sit on the street lamps (out/m5/zp_rel frame 15120);
    BLACKLIST_ZPASS=0 removes flares entirely. Gameplay frames now show Sam walking, an NPC, fires, fences, trees,
    rain. Real D3D12 occlusion query counts (0x1D84 / 0x17C8 / GET_REPORT type 1) stay on the renderer list.
    fpab_0 (BL_FP_FIX=0) hit the intermittent early WAIT_SIGNAL stall at frame 2400 (void); the FP A/B pair is
    rerun on f04947e (fpab_0 / fpab_15) for terminal C.
  - [terminal B] RENDERER QUEUE (2026-11-29, after the boots): (a) FP32 HDR targets: "[texture-cache] decode failed
    fmt=0xBB" (W32Z32Y32X32_FLOAT, 1x1 at 0x0CB30000, 3x3 at 0x04700500/0x046F7500, 11x per run; likely exposure /
    average luminance). live-draw creates RTs only as RGBA8 or FP16 (current_surface), so an FP32 target is
    clamped where it is rendered, and decode_guest_texture has no float formats (FP16 0x9A goes through RGBA8
    decode_texel, clamps > 1.0). Fix: FP32 RTV/RTs + raw float uploads for 0x9A/0x9B/0x9C/0x9F (swizzle like
    the vertex-texture path ~2684). Watch exposure after. (b) deferred visibility readback (perf). (c) real D3D12
    occlusion queries for ZPASS. (d) POINT size / FP16 light POINTS pass writeback check.
  - USER REPORT 2026-11-28: the cutscene STUTTERS (seen live on the 2nd monitor). Suspects: log spam
    (~1.6M stderr lines/run), PPM dumps, interpreted SPU code. Check with a clean run (no diag env) after the stall.
  - [session A] FRAME PACING (2026-11-28): src/compat/frametime.cpp, BLACKLIST_FRAMETIME="from,to" polls
    rsx_live_draw_get_frames every 0.5 ms (QPC) and prints an interval histogram (vblank-multiple buckets),
    p50/p90/p99/max, bucket-change rate and the 24 worst hitches with time + frame. ft_run1 (clean: PS3_VERBOSE=0,
    no dumps, 30-690 s): 40.0 fps avg, p50 26.6 / p90 40.1 / p99 64.7 ms; <8 ms 23%, 20-29 ms 26%, 29-38 ms 28%;
    interval changes bucket on 87% of frames. One 20 s dip (3-4 fps, frames 17877-17953, t=450-470 s) appeared
    only in ft_run1: CPU contention from session B's concurrent compile (gone in ft_run2).
    ft_run2 (+ PS3RECOMP_GCM_FLIP_PACING=adaptive, upstream, env only): 44.3 fps avg, p99 54.7 ms, max 0.4 s
    (was 1.4 s) -> keep adaptive in the clean-run recipe. The bucket split did NOT change (90%), so the 60 Hz
    beat is not the cause. The game window is on the 143 Hz display (x=-3400, driven by the AMD iGPU) while
    the D3D12 device is the RTX 4080: Present(1,0) waits for 143 Hz vsync (~7 ms steps), so the <8 ms bucket is
    one refresh, and the "(N vbl)" labels in frametime.cpp assume 60 Hz. Cross-adapter present still unmeasured.
    REAL STUTTER = hitch clusters (130-400 ms): 309.5 s, 312.9-314.3 s (9 hitches), 334.8-336.4 s, 357, 366 s.
  - [session A] ZETA TABLE (2026-11-28): NOT the hitch cause (see ft_run3), but a real leak. From frame 12544 (cinematic) the game
    binds depth at a new VRAM offset every few frames; upstream zdepth_get allocated a D32S8X24 + R32F snapshot
    (~11 MB at 1280x720) per key, 1024 keys by frame 19424 (~11 GB on the 16 GB card), then "live cache full;
    shared fallback" (381K log lines, wrong depth for every new key). Fix: src/compat/live_draw/bl_zeta_reuse.inc
    (CMakeLists rsx_live_draw.c block, 4 REPLACE pairs): past BLACKLIST_ZETA_CAP (default 64, 0 = off) a new key
    takes over the least recently bound entry idle >= 2 frames and large enough, keeping its D3D resource/DSV/SRV
    (no allocation), dropping had_write/snapshot_valid/cleared; entry #0 never reused; "[zetatrack] reuse" logs
    first 16 + powers of two; "cache full" print rate-limited. Built 10:30 PM.
    ft_run3 (ft_run2 env + BLACKLIST_PSO_MANIFEST=out/pso_manifest/ft_run3.jsonl): zeta 64 allocs, 23 reuses,
    0 "cache full", log 80K lines (was 462K); fps 44.2, p99 52.9 ms. BUT the hitch clusters are unchanged and
    land at the same times every run (309.8 s 389 ms, 313.3-314.7 s 8x ~145 ms, 354-367 s, 506 s, 657 s): they
    match PSO miss bursts in the manifest (90 misses at frames 12600-12700, 34 at 14850-14900, 36 at 15400).
    Shader disk cache mostly hits (vs 40/42, ps 65/73), so the suspect is CreateGraphicsPipelineState.
    src/compat/live_draw/bl_pso_timing.inc ("[pso-time]" per create >= 20 ms + totals every 64).
    ft_run4: PSO creation is NOT it: 320 creates, total 59 ms, max 2 ms (driver cache warm). Hitches persist
    (311.2 s 739 ms, then ~130-150 ms on every other frame in clusters: frames 12680-12696, 14934-14939,
    23348-23356, 24011-24018), times drift a few s between runs. During them tid 6 (main) is in blocking
    flag waits from the JobQueue sync path (lr 0x481030D8 libspurs_jq, func_001991CC/func_00199258 =
    cellSpursJq caller), i.e. waiting on SPU jobs. NEXT: BLACKLIST_PROF over a cluster window (309-317 s)
    + SPU_INTERP_STATS to see whether an interpreted (unlifted) JQ job image runs during the hitch.
    ft_run5 (BLACKLIST_PROF=306,318 SPU_INTERP_STATS=1, 420 s): hitches grew to 250-390 ms (only the interpreter
    got slower) = the hitches are SPU-interpreter bound. In the hitch seconds the interpreter runs 10-19M
    steps/s: img 0x16AEE7A5 (= spu_6aee7a56..., image_id 380561317, 12.5 KB ELF, code 0x3000-0x5BB0) runs code
    from its BSS at LS 0x8400-0xEC00 (loaded at run time, not lifted; tid 6 waits in cellSpursJoinTask2 under
    hkSpuJobThreadPool = Havok SPU jobs, likely), and the JQ PM image 0x319C012A at LS 0x9000-0x1B400 (inside the
    0x7C00-based overlay ranges). Interpreter ENTRIES are few and hot inside lifted overlays = function starts
    the lifter missed: 0x329DFF00 (overlay 0x01E4F780) 0x867C 0x9154 0x130BC 0x1344C; 0x32BD8E01 (0x01E67200)
    0x9680 0x9708; 0x32FA8C94 (0x01E9F080) 0xB048 0xB0C0; PM 0x502C. NEXT: add those as extra function
    entries in lift_spujob.py, relift, measure; then capture the 0x16AEE7A5 runtime code (GET logger on the
    MFC_Cmd hook, image 380561317, LSA >= 0x8000) for an overlay. Texture cache: MAX_TEXTURES 1024 -> 4096 pair
    in CMakeLists (uncommitted): late hitches (17959, 23348, 26623, 27577) match "full" spikes (+200 misses,
    +120 decodefail / 32 frames); measure with ft_run6 (ft_run3/4 env exactly) before committing.
    The missed overlay entries above all sit mid-function (preceded by straight-line code, not bi/br):
    splitting there is the fb_run52 recursion risk, so NOT added. fb_run58 (4096): full 45913 -> 9935;
    fb_run59 (+ session B's volume textures): decodefail 7409 -> 20, full 9935 -> 2155, no heap errors.
    GETLOG (session D, BLACKLIST_DIAG_GETLOG=380561317, in fb_run59): image 0x16AEE7A5 loads code ONCE from
    heap EA 0x1228ED80 into LS 0x9E00, 0xC380 bytes (4 GETs); all other GETs are data (LS 0x21E00+, 0x3FA40+).
    Heap EA = streamed from game data -> capture the bytes (session D adding BLACKLIST_DIAG_GETDUMP=<dir>),
    keep in tools/spujobs, lift at base 0x9E00 as a verified overlay (lift_spujob.py, like JOB_FILES).
    Interpreted pages 0x8400-0x9C00 lie below that load: still unexplained (LS-internal copy?).
    ft_run6 (ft_run3/4 env + LD_ZETA_COLOR=0 + GETLOG/GETDUMP, build with 4096 textures + volume textures):
    45.6 fps, p99 54.7 ms, ~24 hitches 130-413 ms at the same spots -> the texture fixes do NOT remove the
    hitches (cache still full: 4096/4096 full=13120); the SPU interpreter is the cause. GETDUMP captured the
    0xC380 code (EA now 0x1228A000: heap EA differs per run). It is the MultiStream MP3 DECODER ("Multistream
    MP3 : Intensity Stereo not supported!"). Saved as tools/spujobs/spuovl_BF5518AB824C7C96_50048.bin.
    scripts/lift_spujob.py OVERLAY_FILES (new list) lifts it at LS 0x9E00 (250 functions, 0 unsupported) and
    registers it with spu_overlay_register_verified_sig (new, CMakeLists patch of spu_channels.c: verified
    region keyed by the first 16 bytes of a >= 512-byte GET into load_lsa). Its 25 external call targets
    include LS 0x5E10-0x9DD0 = a SECOND runtime code load below 0x8000 (hidden by GETLOG's default min_lsa),
    which matches the interpreted pages 0x8400-0x9C00. NEXT ft_run7: relink, verify "[spu-ovl] ... sig match"
    / no REJECTED, hitches vs ft_run6, and capture the low chunk with BLACKLIST_DIAG_GETLOG=380561317:3000.
    ft_run7 (session B's 12:53 AM build, 0x9E00 overlay, GETLOG min 0x3000): hitches unchanged (43.7 fps,
    max 413 ms, same clusters). GETLOG shows the real load: ONE contiguous image at LS 0x5E00, 0x10380 bytes
    (GETs 0x4000 x 4 + 0x380 from 0x1220BF00; a 0x80 GET to 0x5E00 precedes it). The hot pages 0x8400-0x9C00
    are in the 0x5E00-0x9E00 part the first overlay missed; the 0x9E00 part is byte-identical across runs.
    OVERLAY_FILES now lifts tools/spujobs/spuovl_3AAF264145BDE663_66432.bin at LS 0x5E00 (453 functions,
    externals only in data: 0x1CFD0, 0x2B634, 0x3C630). Regenerated src/gen/spujob 1:2x AM, not linked yet.
    NEXT ft_run8: relink, same env as ft_run6 (no GETLOG), hitches? If unchanged, SPU_INTERP_STATS=1 run
    to see whether the overlay dispatches (verified overlays log nothing on success).
    Remaining clean-run log spam: SetFlipMode/Handler/VBlankHandler (63K,
    cellGcmSys printf), [taskset] start task (6K), GSTACK:flagwait dumps (1148, our sys_event.c patch).
    Slot rule with session B: say "taking it", wait for the ack, then launch (a crossed launch ran two games once).
  - [session D] MISSING NEAR GEOMETRY, offline pass (2026-11-28, for session B's fb_run57 lead). Ruled out:
    a) GET_REPORT type 2/3 at 0x27110/0x27120 = SDK zcull tuning: 00BE10B8 reads both via
       cellGcmGetReportDataLocation, stores a ratio at renderer+0x66C0/0x66C4 and calls the zcull-limit setter
       00E0B434. Cannot hide geometry.
    b) GET_REPORT type 1 (ZPASS) users are NOT world occlusion queries: 00BA43A8 = GPU profiler section begin
       (names "ComputeMixedTransparancyOverlap", "RenderTransparent", "LightingPass.DrawGeomNode"), plus frame
       timing (00BE1404, 3-report ring) and init (00BDCAC4). The query GetData 00BE6194 returns
       report(end) - report(begin); upstream writes 0xFFFF for every ZPASS report, so every section counts 0
       pixels. Consumer 012900F8 stores the count (obj+0x3FC / obj+0x38) or sets byte [obj+0xD2] = (count != 0).
       Side effect only (e.g. mixed-transparency overlap may be skipped). Cheap fix if wanted (cellGcmSys.c
       patch, session A's CMake): return a counter that rises by e.g. 0x1000 per type-1 report, so
       end - begin > 0.
    c) spurs_job.c input packing: every input element in the JobExtrudeAndCull dumps (run22-32) is 16-byte
       aligned with a 16-multiple size, so dropping the EA low 4 bits changes nothing there.
    d) note b) func_013E2134 = Havok phantom ray-cast (TtOptimizedPhantomRayCast), physics, not rendering.
    Map: world geometry = profiler section "LightingPass.DrawGeomNode" (01240DA8); visibility pass sections
    "VisibilityPass.OccluderProps/DepthProps/OverlayProps" (01288150, called from 01233BF8); l3d
    CellVisibility (0125ADDC) / ZoneVisibility (0125B760) objects from frame function 012336C0, set up in
    Main.cpp:LeadSpursJobChain (00BF1858). The 71x40 stencil-only pass is probably VisibilityPass.OccluderProps;
    no CPU readback of it found (and live-draw never writes surfaces back to guest memory).
    Best lead: the Edge geometry job (bin 70688 = streamed 343F840C, JobEdgeGeom) runs ~680/s (fb_run44
    jobprof), i.e. ~34 per frame at fb_run57's 20 fps, while the G-buffer pass has 20 draws. Edge jobs write
    their draws into reserved FIFO holes, so most Edge jobs may emit nothing (all triangles culled, or bad
    input). Runtime check for B: after each 70688 job, count draw methods (0x1808/0x1810/0x1814/0x181C) in
    the hole it filled, or in RSX_DRAW_CSV tag draws whose FIFO address lies in an SPU-written hole.
  - [session D] fd_run1 (session A's run, BLACKLIST_DIAG_FIFOPUT=1, 600 s, frame 26592, ~52 fps late):
    the default window 0x10000000+1MB was WRONG (that is the 1 MB report map; the GCM IO window is
    ioAddr=0x11000000 size 0xB700000 -> EA 0x11000000..0x1C700000), so no per-image lines; the
    "outside windows" pages show where SPU PUTs carry NV4097 draw headers (BEGIN_END(prim)/DRAW_*):
    all inside the real IO window. Late gameplay: ring 0x11000000/0x11100000 ~1476 headers/s (~28 per frame,
    ~14 draws/frame); cinematic part: 0x18900000-0x19000000 (separate command buffers, IO ~0x79xxxxx).
    So the SPU (Edge) jobs DO emit draws, but only ~14/frame vs ~122 live-draw groups/frame; whether near
    geometry is among them is still open. No unmapped-JUMP/CALL resyncs in the log. Next run (no rebuild):
    BLACKLIST_DIAG_FIFOPUT=11000000:B700000 for per-image PUT/draw counts (draws per Edge job), ideally
    with RSX_DRAW_CSV over the same frames. Side findings in the same log: texture cache full
    (cached=1024/1024, full=45913) and textures decodefail=34281.
  - [session D] fd_run2 (session A's run, FIFOPUT window = GCM IO window, RSX_DRAW_CSV from 13500, ~21 fps late):
    per-image SPU PUTs into the FIFO: img 948434148 = spujob_343F840C4887F4E4 = the Edge geometry job
    (JobEdgeGeom, 70688 B) writes ~1255 BEGIN_END(prim)/s in gameplay = ~60 draws/frame (cinematic part:
    img 468633686 inline arrays); img 870882997 (21216 B shader-decompress job) writes no draws. CSV: ~200
    draws/frame, all executed, 0 drops (G-buffer 0xCFB2400 ~40/frame in this run); 0 FIFO resyncs/parks in
    the log. So Edge draws are produced, reach the FIFO and are not skipped: the near world is not lost in
    transport. Remaining cut: (1) the near meshes are never submitted as Edge jobs (PPU visibility/LOD), or
    (2) Edge culls all their triangles (frustum/backface/zero-area with bad view inputs). Next measurement:
    BLACKLIST_JOBPROF=1 + BLACKLIST_DIAG_FIFOPUT=1 in one run -> Edge jobs/s vs Edge draws/s (draws per job;
    << 1 means whole-mesh culling inside the job).
  - [session D] fb_run60 (session B's run, BLACKLIST_JOBPROF=1 + FIFOPUT=1): Edge geometry job (bin 70688 =
    img 948434148) in gameplay (frames 12500-16220, ~8.5 fps): ~765 jobs/s (~90/frame), ~1 FIFO PUT per job,
    ~495 BEGIN_END(prim) draws/s (~58/frame) -> 0.65 draws per job, constant over 3700 frames (cinematic part
    before frame 12400: 0.06-0.11). So the PPU DOES submit the meshes; ~35% of Edge jobs (~32 meshes/frame)
    are culled whole inside the job and emit no draw. Prime suspect for the missing near world: Edge's
    per-job culling with wrong inputs (view/projection or viewport/scissor info, local-to-world matrix,
    cull flags). Next diag: for 70688 jobs, flag per job whether it PUT a draw (FIFOPUT hook, thread-local)
    and at job end (bl_job_post in src/compat/job_diag.c) dump the descriptor + input DMA list for the first
    N culled and N drawn jobs; diff the EdgeGeom config/matrix inputs between the two sets.
  - [session D] fb_run62 EDGECULL (8 culled + 8 drawing Edge jobs after 420 s): Edge input layout = in1 indexes,
    in7 vertices, in13 (0x80) EdgeGeomViewportInfo = scissor u16[4], depth range, 4x4 view-projection,
    viewport scales/offsets; in14 (0x30) 3x4 local-to-world. Two views: 0x117A3FE0 = main perspective
    (scissor 0,0,1137,640 = the G-buffer clip, scales 568.5/-320/1, offsets 569/320.5/0: CONSISTENT, viewport
    inputs are not the bug) and 0x117A4060 = orthographic shadow view. Camera (solved from the main VP):
    (-19465, -1841, -235). All 8 drawn meshes: main view, on screen, 45-143 m. Culled: 2 main view (one off
    screen x_ndc=-2.39 at 158 m, one 8-index sliver at 91 m), 6 shadow view, all far outside the ortho
    cascade (legit). So no wrong culling in the sample, but NO mesh nearer than ~45 m appears at all: the near
    world is most likely never submitted as Edge jobs (PPU visibility/LOD/streaming), not culled by Edge.
    Census added (commit cf65c58): "[edgecen]" line for each of 3000 Edge jobs (view, translation hex,
    sizes) to histogram distances and confirm the nearest submitted mesh. Camera z -235 vs mesh origins
    z 0..16: check whether the camera is under the level origin plane (would explain backface/underside).
    Caveat: Edge in14 translations are grid-snapped sector origins (x, y multiples of 16, z mostly 0); heights
    live in the vertex data, so camera z -235 vs 0 proves nothing yet. Session B's hypothesis: Sam/camera under
    the terrain (fell through collision) -> near ground/fence culled or seen from below, visibility cell
    outside the zone. Test added (commit after cf65c58): "[edgecam] <s> view=<ea> cam=x,y,z" once per second
    from the run start (needs BLACKLIST_DIAG_FIFOPUT=1 BLACKLIST_DIAG_EDGECULL=1): stable or falling z. The
    string-less embedded SPU ELFs (0x1E72C80, 0x1EA3780, 0x1EA6A00..0x1F33A80) are the Havok candidates.
  - [session D] NEAR WORLD = STREAMED SECTORS? (2026-11-29, fb_run62 log, offline). Session B's G-buffer depth
    puts the grass 1.3-2.2 m below the camera, so the camera is NOT under the ground. There is no heightfield
    terrain system (only USC5_terrain_material): the ground is static meshes, drawn like the fence/rocks.
    Level data: Blacklist/menu/S_AFB_Global_00_strm_m .ass (resident) + .asstrm (75 MB, streamed), plus
    sector manifests S_AFB_Global_0{1..4}_strm_{a,b}.umd whose content lives in the .asstrm. fb_run62 file
    activity: the 8 sector manifests are opened at the cinematic -> gameplay transition (log lines
    18693-19043), fd 14 = S_AFB_Global_00_strm_m.asstrm gets one plain 57344-B header read, and after that
    the plain cellFsRead total grows only by 12-byte manifest reads (26.5 MB for the whole run); three of the
    manifests (fd 16, 17, 19) never get a plain read. Streaming must then go through cellFsAioRead
    (ppu_fs.cpp fs_aio_submit, synchronous, callback via ps3_invoke_guest), which only logs with
    PS3_FSLOG=1. Hypothesis: the near/high-detail sector content never streams in (far LOD is resident),
    so its meshes are never submitted. Check: one run with PS3_FSLOG=1 through gameplay; count
    "[fs] aio read" lines per fd after the transition (fd of the .asstrm and the strm_a/b manifests).
    No AIO reads = streaming stalled before I/O (manifest parse / request queue); AIO reads that complete =
    look at the callback / consumer.
    STATIC PROOF of the AIO race (session B's suspect): the only cellFsAioRead caller is Gear::AsynchDevice
    vf26 (00034680). After cellFsAioRead returns it stores the RETURN VALUE (CELL_OK = 0) to aio+0x28, sets
    byte [dev+0x49C] = 1 and calls 0004B6B4(dev+0x254, r4 = 0). The completion callback (000347EC, OPD
    0x1F64BA8) does the same with r4 = the aio pointer (non-zero). 0004B6B4 = lwmutex lock, byte [ev+0x20] = r4,
    sys_lwcond_signal_all, unlock: the "done" event. Upstream fs_aio_submit runs the callback synchronously
    INSIDE cellFsAioRead, so every read signals done and the submit path then resets the event to 0 =
    not done. A waiter on that event never sees completion -> streamed sectors (near world + ground) never
    arrive. Fix: complete AIO asynchronously (callback after cellFsAioRead has returned, e.g. from a worker
    or the next scheduling point), in a src/compat hook (ppu_fs.cpp is upstream).
  - [session D] fb_run63 (AIO deferred, PS3_FSLOG=1) + static map of the sector streaming chain (2026-11-29):
    AIO now completes; the 8 sector manifests S_AFB_Global_0{1..4}_strm_{a,b}.umd (0.2-2 MB) and the resident
    S_AFB_Global_00_strm_m.ass (51 MB) are read IN FULL by AIO, but S_AFB_Global_00_strm_m.asstrm (75 MB,
    the streamed payload) gets only its 57 KB header. Chain: AESubLevelLoadUnloadVolume (vf319 0034A674,
    "_strm") -> LoadingFiber (014D34C0; 014D33BC/014D3958 build "UMDs\" + "_a.umd"/"_b.umd";
    ProcessPostAsyncLevelLoading 014D3BD0) pushes requests with _cellSyncLFQueuePushBody -> LEAD::Stream
    (00BC8A90, creates "TexStreamThread" as one of the 22 HAL_Threads via HAL_Thread 00BD0EBC, and a
    cellSyncLFQueue) -> reads the .asstrm. Streaming config is ON: UGameEngine::vf155 (003CD980) and
    skip_aux_textures (001E86E0) both call 001EE7D8(1, 0) -> stream object +0xA8 = 1, +0xAC = 0 unless the
    command line has "nostream" (string 0x19FF0BC) / "forcestream" (0x19FF0CC). Fibers do run
    ([fiber-ctx] 16 inits). So the break is between the manifests being parsed and TexStreamThread reading:
    the LFQueue hand-off (src/compat/hle_shims.cpp maps _cellSyncLFQueuePush/PopBody onto upstream
    cellSync; correct only if every producer/consumer of that queue goes through the shim) or the stream
    thread itself. Next diag: per-queue push/pop counters in the LFQueue shim (q address, pushes, pops,
    blocking waits, once per 5 s) + the stream object's +0xA8/+0xAC/+0xB0 bytes (00304A10() singleton).
  - [terminal A] .ASSTRM CHAIN, STATIC (2026-11-29, full map in docs/SECTOR_STREAMING.md, helper scripts/dis_ppu.py):
    CORRECTION: TexStreamThread (body 00BCBAA0) reads the .asstrm through an FArchive (archive vf21 Seek, then vf3
    Serialize; callbacks at [0x20030C0]) over a CompMemArc, most likely PLAIN cellFsLseek/cellFsRead (AIO on the
    .asstrm fd is logged uncapped and is 0). Upstream ppu_fs.cpp prints
    plain reads only for the first 50 and the first read per fd, so later .asstrm reads are invisible in every
    log so far: "only the 57 KB header" is UNPROVEN. fb_run63 per-path attribution: Blacklist/menu/S_AFB .asstrm
    each show 1 plain read + 0 AIO. The "fd 13 Blacklist.asstrm 808 AIO" figure was fd reuse by the animation
    bundles. Pipeline: frame tick 00BCB550 -> if byte stream+0xA9 == 0 (LoadMap vf155 sets 1 at 003CD984 and
    clears it at 003CF0AC on success) -> pusher 00BCAAC8 (1.5 ms budget, 40 MB in-flight cap) -> NON-blocking
    _cellSyncLFQueuePushBody (lr 0x00BCAD70) on q=[0x21EA7C0] (16 B x 64) -> state [0x21EA7C4]=1 -> HAL_Thread
    vf4 wake (event queue drain + port send) -> body: NON-blocking pop (lr 0x00BCBAF4); when empty, state=0
    and return. No static bug found in the shim, timebase, events or pause path. Latent race (also on
    hardware): the body stores state=0 unconditionally after an empty pop and can clobber a concurrent
    push's state=1, stranding items. This could explain reads that start and then stop, not zero reads.
    ASK B (no rebuild): fb_run65 = fb_run64 env + BLACKLIST_DIAG_LFQ=1 PS3_FSLOG_READS=14 (check that fd 14 is
    S_AFB_Global_00_strm_m.asstrm; fallback FS_READ_ALL=1 FS_READ_PATH=1). Decision table in docs/SECTOR_STREAMING.md
    section 5. Closed: HAL vtable-after-create race (vf9/vf10 identical), l3d-streaming console toggle.
  - [session D] SYMBOLS (latest commit 983f1c8): scripts/symbolize.py, docs/SYMBOLS.md. `symbolize.py build` (~6 s)
    writes out/symbols/symbols.json (game-derived, ignored); `symbolize.py LOG` rewrites func_X+0xNN, lr=/addr/cia
    and PROF "< 0x" links to name+off (lr looked up at addr-4); --keep-addr, --coverage. Sources: imports,
    save/restore helpers, UE3 native tables (UObject::execX), SNC RTTI vtables (Class::vfN), lv2 sc wrappers
    (strong); unique/file strings, UE3 IMPLEMENT_CLASS chain -> 2,779 class vtables (C::vfN, C::C,
    C::InternalConstructor) (medium); shared strings, TU locality (<key>:sub_X, 97% leave-one-out), other
    code-built vtables (vt[label]::vfN), wrapper/caller/callee/fnptr propagation, inline-sc bodies (weak).
    62,799/108,319 named (58.0%: strong 2,814, medium 28,859, weak 31,126). Hot coverage: cc_run2 575/970
    (59.3%: strong 36, medium 195, weak 344), PROF leaf lr 39/51; fb_run49 620/1049 (59.1%), leaf 32/39.
    The code builds string addresses with lis+addic. func_00BDE7E0/00BDE8B8 spin with sc 141 =
    sys_timer_usleep (not 100). Slot -> UE3 method names (ue3_method): natives C::execFoo with one
    this-vcall (22 slots, e.g. AActor SetLocation=82 SetRotation=83 SetBase=80), ProcessEvent = slot 2
    (event thunks), FName map (FName::FName 001C6270, 1,491 globals) -> 25 eventX thunks + 14 event-wrapper
    slots; 78 functions. Game natives have no names in the EBOOT (index-registered): a fuller slot map
    needs the UnrealScript packages. 983f1c8: LLE libspurs_jq named (62/63 export NIDs, stubs, SDK assert
    names); hot jq frame lr=0x481030D8 = eventflag_reserveBit+0xc0 (from JobQueueSemaphoreAcquire); 6,124 lifter
    fragments merged (now 60,888/102,383 = 59.5%; hot cc_run2 577/966, fb_run49 624/1045 = 59.7%). Gaps: ~40% of hot frames (string-less helpers). UObject now matched (ctor 001CCA54, vtable
    0x1bcf528, 013A0AB4 = UObject::InternalConstructor shared by abstract classes; 1,056 UField names were UObject's).
    Script packages: Blacklist.umd = EPCK (zlib) with 95 UE2 v102/lic116 packages, tables parse, object data
    not located; only ~1,100 script functions, low payoff (format notes in docs/SYMBOLS.md). Session D work is done.
  - [session N] AI NAMING (2026-11-30 night, commits fa97dc8 + this one): scripts/ai_name.py (rank / packets /
    holdout / collect / verdict / apply), scripts/ai_feed.py (127.0.0.1 reply receiver), tier "ai" in symbolize.py
    (out/symbols/ai_names.json, printed ai:<name>, fills none + replaces weak only, never strong/medium).
    Method, browser-loop lessons and accuracy: docs/SYMBOLS.md "AI names". Hold-out (50 hidden names): Codex
    41 right + 9 close, Gemini 30 + 12 + 8 wrong, pipeline 0 wrong. DONE: top 300 by rank (+00BDE8B8, 00BDE7E0):
    275 kept, 25 unsure; fb_run144 hot coverage 59.6% -> 62.5% named (none 1,783 -> 1,655, weak 1,550 -> 1,404,
    ai 274). 00BDE8B8 = WaitForGcmLabel/WaitForGpuFence (not merged: strong lv2:sys_timer_usleep~9 wins; that
    syscall rule should require no other call). Codex usage ran out (reset 2026-12-01 3:10 AM) and Gemini hit
    its limit, so 233 of the 271 cross-reviews were done by Claude review agents on the same prompts.
    RESUME: work files in out/symbols/ai/ (rank.json, packets/, prompts_b2/, b2_list.txt, bundle_b2_*.txt,
    replies/<run>_<model>/). Next batch "b2" = ranks 300-899: 54 Gemini proposals are in replies/b2_gemini; get
    the rest + Codex proposals into replies/b2_codex (browser loop or review agents), then
    `ai_name.py collect b2`, review prompts -> replies/b2_review_<model>, `verdict b2`, `apply`. Then ranks 900+
    (`packets --skip 900 --top N`). Also open: the 25 unsure of top300 (top300_verdicts.json).
    No game launch, no build, src/compat untouched.
    RANKS 300+ (2026-12-01 ~12:40 AM, user: "keep going until all 4,417 are named", agents on Opus, not Fable):
    proposer agent + independent reviewer agent per 60-function list. Instructions: out/symbols/ai/c/PROPOSE.md,
    REVIEW.md (hold-out variants PROPOSE_HO.md / REVIEW_HO.md). Lists c/list_01..51.txt (3,033 functions); outputs
    c/prop_NN.json + c/rev_NN.json. Agent prompt: "Read ...\c\PROPOSE.md (or REVIEW.md) and follow it exactly.
    Your NN is NN". Merge: `ai_name.py solo c` -> c_verdicts.json, then `ai_name.py apply out/symbols/ai/c_verdicts.json`
    (kept = reviewer A, or reviewer's corrected name sharing >= 2/3 of the method words = "agreed").
    Calibration (hold-out, blind): 42 kept, 0 wrong (34 right, 8 close/structural), 8 unsure.
    DONE 2026-12-01: all 52 lists proposed and reviewed (list_52 = 003B051C, the one prop_08 skipped; prop 01-10
    by Fable, everything else by Opus). `solo c` + `apply`: 3,033 proposals/reviews, kept 2,107 (agreed 161,
    confirmed 1,946), unsure 926; store agreed 331, confirmed 2,051, unsure 951. Coverage fb_run144:
    3,834/4,417 named = 86.8% (strong 197, medium 887, weak 369, ai 2,381, none 583). Last lists' acceptance:
    rev 43-52 = 51, 40, 49, 42, 25, 40, 44, 48, 22/33, 1/1 of 60. docs/SYMBOLS.md "Ranks 300+" has method,
    calibration (42 kept / 0 wrong / 8 unsure) and result.
    Rejected names stay out (user did not pick). OPEN USER DECISION: add the reviewer's corrected name
    (NAME line of a NEITHER verdict in rev_NN.json) as a lower-status `ai?:` entry for the 926 unsure?
    Also open: 25 unsure of top300 (top300_verdicts.json); 0000F6E8 has no ELF packet.
    Check helper: every c/prop_NN.json / rev_NN.json must load as JSON and hold every address of list_NN.txt.
- Milestone 4 (approved 2026-11-27): press-start text/UI overlay visible, then controller input reaches
  the main menu. Verify with LD_FRAME_DUMP frames. Vulkan target later (draw engine needs guest programs
  + glslang).
  Run M3 test: BLACKLIST_USERDATA=... BLACKLIST_WINDOW=secondary CELLMARK_DUMP=60 CELLMARK_DUMP_MINDRAWS=1
  CELLMARK_DUMP_DIR=out/m3/frames build/d3d12/ProjectBlacklist.exe game/PS3_GAME/USRDIR/EBOOT.elf
  Tools: PS3_HLE_ARGS=<nid hex> logs one import's args; NIDs = sha1(name+6759659904250490566427499489741A)[:4] LE.
- [session C] AOT shaders step 2 (2026-11-28): tools/bl_shader_precompile (own CMakeLists, build/tools, links
  upstream rsx_vp/fp_decompiler.c as-is, D3DCompile -> rsx_live_draw disk-cache v2 format). Doc:
  docs/AOT_SHADERS_PRECOMPILE.md. Result: 677/677 VP + 2139/2139 FP translate and compile (0 failures);
  117/138 files of scratch/rsx_shader_cache_v2 reproduced byte-identical (HLSL + DXBC): offline == runtime.
  State the microcode lacks, found by sweep: FP cube_mask is bound state (unit 9 cube, 0x200, under programs
  that never sample it), VP branch bits (417/677 VPs, e.g. 0x1FEB), vtex unit 0 bound without TXL; CGB FP
  +0x1B&0x0E = depth export (59/59), 32-bit export clear in every hit (0x40 seen on 2 unmatched fills).
  Second run: the game folds static FP branches (IFE: drops the IFE and the arm not taken). The tool models
  this (fold T/F/keep per IFE, relocates branch addresses) and reproduces 136/140 ref files byte-identical
  (VS 60/62, PS 76/78; 18 PS hits need a fold). Third run: the last 4 are shaders built into EBOOT.elf
  (a bare CGB record + Cg binaries, clear shaders near file offset 0x1AB1D08); the tool scans the ELF
  (--elf) and now reproduces 140/140 byte-identical (VS 62/62, PS 78/78). Commit 3bb44bb: FP fold uses session
  D's bool rule (docs/AOT_SHADER_STATE.md), --ship N (rule-only sets; S4 = 139/140, ~781 MB), --manifest F (PSO
  manifest from BLACKLIST_PSO_MANIFEST, capture by session D). ft_run3 manifest: VS 350/350 exact; FP needs the
  "fp_struct" field (game patches uniforms into FP inline constants), in after A's next relink. A: ft_run3 hitches
  line up with PSO miss bursts, so next is AOT step 4 (create manifest PSOs up front / ID3D12PipelineLibrary).
  Run: build/tools/bl_shader_precompile.exe [--manifest out/pso_manifest/<run>.jsonl] (--threads 4 max).

- [session E] FRAME INSPECTOR (2026-11-28, commit da7b599): scripts/frame_inspect.py, offline (no game run or
  rebuild). Input RSX_DRAW_CSV (+ optional LD_DRAW_DUMP / LD_SURF_DUMP / LD_HLSL_DUMP dirs). For one frame: passes,
  producer -> consumer per texture read (newest covering write; row band + clip width, so side-by-side targets in
  one wide buffer stay apart), and findings FMT (texture format class != format the RT was rendered with),
  ZFMT (depth sampled as colour), STALE (RT/depth read before any write this frame), LOOP (samples what it writes,
  incl. zeta), MASK. Skips non-execute rows, depth write needs dtest&&dwrite, counts stencil writes, trusts only
  gpu=1 blits. --html = self-contained page (thumbnails = target BEFORE the draw). ~1.5 s per frame.
  Self-test scripts/test_frame_inspect.py (synthetic rows). Reviewed by Codex + Gemini.
  On fb_run54 it finds the 0xBF-on-RGBA8 bug unaided (frame 15501 d337-d392) and shows d336 is NOT a G-buffer
  reader (fullscreen quad with stale units); lighting reads start at d337. Also: shadow/zeta passes read depth as
  A8R8G8B8 (ZFMT d219.., d355); d387 reads 0x0CB30000 (F32x4) before any write in the frame (STALE, likely
  temporal history such as eye adaptation, probably by design).
  ZETA-AS-COLOUR CONFIRMED in source (not yet A/B-tested); full design in docs/ZETA_AS_COLOR.md (commit 3d9a5e2):
  d219/d355 rebuild depth from RGB (weights 255/256, 255/65536, 255/2^24 from the shipped microcode), d274 reads
  stencil (.b); the backend gives them a colour alias or guest VRAM, never the zeta; the R32 snapshot has no stencil.
  Original lead: rsx_live_draw.c ~7741-7787 binds a host zeta snapshot only when the texture
  format is DEPTH24_D8 (0x90). Depth read with a colour format (0x85/0xA5 = A8R8G8B8, the usual RSX way to get raw
  D24S8 bits) falls through to texture_srv_slot = guest VRAM decode, where host-rendered depth never lands. So the
  shadow-map reads (zeta 0x05308980 / 0x0543DD80 / 0x0D376000 sampled as ARGB8, frame 15501 d219-d274) and the
  scene-depth read (0x0EDB0000 as ARGB8, d355) likely get garbage/clear data: fits "ground/structure still dark".
  Fix idea (same shape as bl_alias_reinterp.inc): zeta hit + ARGB8 format -> pass that packs D24S8 into
  ARGB8 bytes (check byte order against the shader's decode), cached per zeta + write generation.
  Run: .venv/Scripts/python scripts/frame_inspect.py out/m5/fb_run54.csv --frame 15501 [--findings-only]
  [--draw-dump DIR --surf-dump DIR --hlsl DIR --html out/m5/x.html]; --list-frames lists frames.
  scripts/frame_diff.py A.csv B.csv [--frame-a N --frame-b M]: A/B diff of one frame (fix on/off runs or two
  frames). Aligns draws by PSO+prim+targets+texture addresses (difflib), lists only-in-A/B draws, changed state/
  targets/textures/formats (const_hash only with --consts), and findings present on one side only. 15500 vs 15501:
  the STALE read alternates 0x0CB20000/0x0CB30000 = ping-pong history buffer, so that STALE is by design.
- [session E] FP CORRECTNESS CHECKER (2026-11-29, commit 5b39036, tools/fp_check/README.md): fpref.py = independent
  RSX fragment-program reference interpreter (semantics from RPCS3, tools/fp_check/RSX_FP_SPEC.md) + fp_harness.exe
  (build/fp_check) running the decompiled HLSL on D3D12 WARP/--hw, one point per test case; diff, bisect, triage.
  Stage 1 (392 synthetic one-op programs) + mutation check pass the harness test. Corpus (2139 programs, control byte
  = .cgb +0x1B & 0x4E: 0x80 = pixel kill, 0x0E depth, 0x40 never set -> every program exports h0). Shipped ucode
  has ZERO inline constants (runtime-patched), so corpus jobs now randomise them (both sides read them from the
  ucode). Latest run: backend's own r/h model 1254 match / 291 differ, NV40 aliasing model 1209 / 338, 465
  unchecked (IFE flow control), ~128 NaN-only. Batch triage of the 291 was running at pause:
  out/fp_check/triage_noalias.txt (fpref.py triage-report out/fp_check/triage --no-alias to regenerate).
  DARK-FRAME SHADERS PASS (both models): G-buffer FP 04b96f1ca5666c2b ~ corpus 0644/0648, depth downsample
  d219/d355 = 0196, stencil lookup d274 = 1274, lighting d336 ~ 0267. Their translated math is right, so the dark
  ground is NOT a shader-translation bug: look at bindings (docs/ZETA_AS_COLOR.md, MRT/alias resolution).
  Findings for the decompiler owner (session C / A, upstream rsx_fp_decompiler.c, do not edit upstream):
  1. DEST PRECISION ignored: dest prec FIXED12 (clamp [-2,2]) in 2,772 instructions / 678 programs, HALF on fp32
     dests (inf at >= 65536) in 2,131. RPCS3 SetDst applies both.
  2. NO h/r ALIASING: h(2n)/h(2n+1) are the fp16 halves of r(n) (RPCS3 RegisterDependencyPass inserts UP2/PK2
     barriers). 677 programs read an r reg only written through its h halves (static scan); output changes in the
     set difference of the two model runs.
  3. PACKED DENORMALS: a PK2 word whose upper half is COMPILE-TIME zero (never-written h component) is flushed to 0
     on WARP and RTX (minimal repro: h0.z = tc0.z; r2.x = PK2(h0.zw); UPB/UP2(r2.x) -> 0). A runtime zero keeps the
     bits. Hits 76 programs (e.g. 0682). Codex was asked where FXC kills the bits: scratch/ai/codex_upb.md.
     NOT the G-buffer shader (0644 passes).
  4. fp16 registers are never quantised (SGE thresholds flip; LG2 on fp16 sources amplifies it, 45 programs; LG2
     itself = log2(x), same as RPCS3).
  5. DP2A/DST/STR/REFL/BEM are emitted as "TODO: unhandled" (not used by Blacklist); NRM .w = 1 (RPCS3 .xyzz,
     w never read here). PK2 rounding matches (f32tof16 truncates like RPCS3 clamp16).
  Run: see tools/fp_check/README.md (synth/corpus/check/triage-build/triage-report/bisect).
- [terminal C] FP DECOMPILER FIXES (2026-11-29, 42a63d3 + 423d22c + a98436b): src/compat/fp_decompiler/bl_fp_fix.inc +
  fp_patch.cmake, applied by bl_patch_upstream in the root CMakeLists.txt AND by tools/fp_check +
  tools/bl_shader_precompile (same patch list, copy in <build>/patched/; -DBL_FP_UNPATCHED=ON = upstream baseline).
  BL_FP_FIX mask (unset = 15, 0 = upstream): 1 dest precision (sat, else HALF on fp32 -> inf at 65536, FIXED12/FIXED9
  clamps, RPCS3 exempt ops); 2 every h write = _rsx_q16 (10 mantissa bits truncated, then half); 4 h/r aliasing via
  uint4 u[48] bit image of r (only programs that cross views, exports/depth included) + raw packed words (FXC folds
  asuint(asfloat(w)) -> 0 when it proves w < 2^16: packs keep bits in u[], MOV r<-r copies u, unpacks read u);
  8 IFE/LOOP/REP/BRK branch on ANY cond-swizzled CC lane (RPCS3; upstream used lane 0). Always on: SRC2 abs (w3 bit 18).
  Corpus with session E fpref incl. flow control (934dab7): unpatched 1536 pass / 589 fail -> 2066 / 6 (WARP),
  RTX identical (BL_FP_FIX=7 on RTX: 2065 / 8). 0 decompile/compile failures, incl. the live entry point with
  shadow/gamma/expand/vol masks (max HLSL 190 KB < 256 KB). Dark-frame programs pass. Left 6: 1054/1061/1065/1070/1073
  (NaN from fp16 inf-inf reaching a DIV-sat lane), 1445 (TXP unit 14, pre-existing). Shader disk cache is keyed by
  HLSL hash + memcmp, so stale blobs cannot load.
  Game (B): fb_run67 fixes ON: lower half brighter; a blue/purple rock at frame 14400 (run62/64/66: grey noise) is the
  only regression candidate, unreproduced since (sector streaming makes resident meshes random per run; runs 69/70 show
  no rock). The HUD white box / lower-right grey box are pre-existing (fb_run62). If the rock returns: same camera with
  BL_FP_FIX=15 vs 7 vs 3 vs 1 + LD_HLSL_DUMP isolates the part. Per-draw 69-vs-70 A/B is useless (inputs differ).
- [terminal C] C HANDOFF (2026-11-29, wrap-up): all FP code is committed (42a63d3 / 423d22c / a98436b); nothing in flight.
  NEW REGRESSION (B's A/B on f04947e, out/m5/fpab_0 = BL_FP_FIX=0, out/m5/fpab_15 = unset; same street from frame
  13200, Sam a little offset): the sandbag/fence walls left + centre-right. Fixes OFF = orange horizontal STRIPES
  (wrong); fixes ON = BLACK (frame 14400 left wall y420-560 x60-300: 89.8% pixels exactly 0,0,0, mean RGB 0.6/0.4/0.2
  vs OFF 13.8/6.0/3.9). Both wrong, black is new. The checker misses it (2066/2139 pass on synthetic inputs), so it
  needs the real draw's inputs. Suspects: NaN -> 0 in _rsx_dp_clamp (FIXED9/12) or a sat lane (cf. corpus fails
  1054/1061/1065/1070/1073, fp16 inf-inf -> NaN -> DIV sat), fp16 rounding to inf, or u[] bits path reading 0.
  PENDING (queued by B after A's 10 boots, same build/recipe, 900 s each): out/m5/fpab_7, fpab_3, fpab_1 (frame dumps
  every 240) and out/m5/fpab_cap (unset; RSX_DRAW_CSV=out/m5/fpab_cap/draw.csv RSX_DRAW_CSV_FROM=14400
  LD_HLSL_DUMP=out/m5/fpab_cap/hlsl LD_DRAW_DUMP=out/m5/fpab_cap/draw LD_DRAW_DUMP_EVERY=1).
  RESUME: (1) wall stats per run (lowest mask still black = culprit bit; 1 precision, 2 fp16 rounding, 4 aliasing/bits,
  8 any-lane branch):
    python -c "from PIL import Image;import numpy as np;[print(d,np.asarray(Image.open(f'out/m5/{d}/frame_014400.ppm'))[420:560,60:300].reshape(-1,3).mean(0)) for d in ('fpab_0','fpab_1','fpab_3','fpab_7','fpab_15')]"
  (2) in fpab_cap/draw find the first draw image where the wall turns black, take its PSO key from draw.csv, open
  fpab_cap/hlsl/<key>, find the FP ucode (out/shaders/fp/*.ucode by structural hash), then
  python tools/fp_check/fpref.py bisect out/shaders/fp/NNNN_HASH.ucode --out out/fp_check/bis_NNNN, and replay with
  the draw's real constants (the harness uses synthetic inputs). (3) fix in bl_fp_fix.inc, rerun the corpus check,
  ask the renderer terminal to relink + rerun fpab_15. Never launch the game from the FP lane.

## Known gaps (provisional: generated NID table vs imports, 261/380)
Not in gen table: cellFiber (7), cellSpursJq (9), cellSpurs trace/join2, sys_net (26), cellHttp (11),
cellSysutilAvconfExt (8), _cellGcmInitBody, _cellGcmFunc15. sysPrxForUser/cellFs are partly registered by the
scaffold instead, so confirm with boot logs.
- [session D] 2026-11-28: all 380 imports now have names (symbolize.py hashes candidate names from rpcs3.exe +
  ps3recomp + src/compat; 119 were missing from ppu_hle_nids.cpp). Runtime "[hle] UNRESOLVED NID" in current logs
  (ft_run2, fb_run55): only 0x9638F766 cellHttpInitCookie and 0x5E849303 sceNpBasicSetPresenceDetails2 (offline,
  harmless). Older runs 21-23 also hit 0x1D2BCA4B cellSpursSendWorkloadSignal (now shimmed in hle_shims.cpp) and
  0x838FA4F0 cellSpursTryJoinTask2 (faked CELL_OK; not seen since).

## Decisions
- 2026-11-27: bring-up on D3D12 (only Windows backend that runs games upstream); Vulkan stays the target after boot.
