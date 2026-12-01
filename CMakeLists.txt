# Project Blacklist: Splinter Cell: Blacklist (PS3, BLUS31025) static recompilation.
#
# Toolchain: clang-cl + Ninja only (MSVC headers/libs from VS 2022 Build Tools; no
# Visual Studio project files). Configure through scripts/build.ps1, which loads
# the MSVC environment and passes the right compilers.
#
# Layout:
#   external/ps3recomp  upstream toolkit, pinned submodule, never edited
#   src/gen/ppu         lifter output (scripts/lift.py), never edited, not in git
#   src/compat          everything game-specific: runner, HLE overrides, NID shims, hooks
cmake_minimum_required(VERSION 3.20)
project(ProjectBlacklist VERSION 0.1.0 LANGUAGES C CXX
        DESCRIPTION "Splinter Cell: Blacklist (PS3) native PC port")

set(CMAKE_C_STANDARD 17)
set(CMAKE_C_STANDARD_REQUIRED ON)
set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

if(NOT CMAKE_GENERATOR MATCHES "Ninja")
    message(FATAL_ERROR "Use -G Ninja (scripts/build.ps1 does). Generator: ${CMAKE_GENERATOR}")
endif()
if(NOT CMAKE_C_COMPILER_ID MATCHES "Clang" OR NOT CMAKE_CXX_COMPILER_ID MATCHES "Clang")
    message(FATAL_ERROR "Clang only (clang-cl on Windows). Got ${CMAKE_CXX_COMPILER_ID}")
endif()
if(NOT CMAKE_BUILD_TYPE)
    set(CMAKE_BUILD_TYPE Release CACHE STRING "" FORCE)
endif()

set(PS3RECOMP_DIR "${CMAKE_CURRENT_SOURCE_DIR}/external/ps3recomp" CACHE PATH "ps3recomp toolkit")
set(RECOMP_DIR "${CMAKE_CURRENT_SOURCE_DIR}/src/gen/ppu" CACHE PATH "Lifted PPU output")
set(COMPAT_DIR "${CMAKE_CURRENT_SOURCE_DIR}/src/compat")

# Renderer: d3d12 (Windows default, bring-up), null (headless, Milestone 2), vulkan (target).
set(BLACKLIST_RSX "d3d12" CACHE STRING "RSX backend: d3d12, null or vulkan")
set_property(CACHE BLACKLIST_RSX PROPERTY STRINGS d3d12 null vulkan)
if(BLACKLIST_RSX STREQUAL "vulkan")
    set(PS3RECOMP_RSX_VULKAN ON CACHE BOOL "" FORCE)
endif()

if(NOT EXISTS "${PS3RECOMP_DIR}/CMakeLists.txt")
    message(FATAL_ERROR "external/ps3recomp is empty: git submodule update --init")
endif()
if(NOT EXISTS "${RECOMP_DIR}/ppu_recomp.h")
    message(FATAL_ERROR "No lift in ${RECOMP_DIR}: run .venv/Scripts/python scripts/lift.py")
endif()
file(GLOB RECOMP_SOURCES CONFIGURE_DEPENDS "${RECOMP_DIR}/*.c" "${RECOMP_DIR}/*.cpp")
list(LENGTH RECOMP_SOURCES RECOMP_SOURCE_COUNT)
message(STATUS "Blacklist: ${RECOMP_SOURCE_COUNT} lifted source file(s), RSX=${BLACKLIST_RSX}")

# The runtime as a subdirectory, so its link requirements come with the target.
add_subdirectory("${PS3RECOMP_DIR}" "${CMAKE_BINARY_DIR}/ps3recomp_sdk" EXCLUDE_FROM_ALL)

# Game fixes inside upstream runtime files whose code or state is static, so a
# hook from a compat file cannot reach them. bl_patch_upstream builds a patched
# COPY: each ANCHOR/REPLACEMENT pair is a literal string replacement (the anchor
# must occur exactly once, else the configure stops: upstream changed), the
# copy's "../../" includes are made absolute, and the copy replaces the upstream
# file in ps3recomp_runtime. Upstream is never edited. Copies land in
# build/<rsx>/patched/. DEPENDS: extra files whose change must re-run configure.
# CMake splits arguments on semicolons: write each ";" in an anchor as @SEMI@.
function(bl_patch_upstream rel)
    cmake_parse_arguments(P "" "" "REPLACE;DEPENDS" ${ARGN})
    set(up "${PS3RECOMP_DIR}/${rel}")
    get_filename_component(base "${rel}" NAME)
    set(out "${CMAKE_BINARY_DIR}/patched/${base}")
    file(READ "${up}" txt)
    list(LENGTH P_REPLACE n)
    math(EXPR last "${n} - 1")
    foreach(i RANGE 0 ${last} 2)
        math(EXPR j "${i} + 1")
        list(GET P_REPLACE ${i} anchor)
        list(GET P_REPLACE ${j} repl)
        string(REPLACE "@SEMI@" ";" anchor "${anchor}")
        string(REPLACE "@SEMI@" ";" repl "${repl}")
        string(FIND "${txt}" "${anchor}" first)
        string(FIND "${txt}" "${anchor}" lastpos REVERSE)
        if(first LESS 0 OR NOT first EQUAL lastpos)
            message(FATAL_ERROR "${rel} patch: anchor not found exactly once (upstream changed?): ${anchor}")
        endif()
        string(REPLACE "${anchor}" "${repl}" txt "${txt}")
    endforeach()
    string(REPLACE "\"../../" "\"${PS3RECOMP_DIR}/" txt "${txt}")
    file(WRITE "${out}.tmp" "${txt}")
    file(COPY_FILE "${out}.tmp" "${out}" ONLY_IF_DIFFERENT)
    # Quoted includes of files next to the original ("sys_memory.h") must still resolve.
    get_filename_component(updir "${up}" DIRECTORY)
    set_property(SOURCE "${out}" DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}" "${PS3RECOMP_DIR}"
                 APPEND PROPERTY INCLUDE_DIRECTORIES "${updir}")
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${up}" ${P_DEPENDS})
    get_target_property(src ps3recomp_runtime SOURCES)
    get_target_property(dir ps3recomp_runtime SOURCE_DIR)
    set(new "")
    set(swapped 0)
    foreach(s IN LISTS src)
        get_filename_component(abs "${s}" ABSOLUTE BASE_DIR "${dir}")
        if(abs STREQUAL up)
            list(APPEND new "${out}")
            set(swapped 1)
        else()
            list(APPEND new "${s}")
        endif()
    endforeach()
    if(NOT swapped AND "${up}" IN_LIST PS3RECOMP_SCAFFOLD)
        # Scaffold files are compiled into the game target, not the runtime library.
        list(TRANSFORM PS3RECOMP_SCAFFOLD REPLACE "^${up}$" "${out}")
        set(PS3RECOMP_SCAFFOLD "${PS3RECOMP_SCAFFOLD}" PARENT_SCOPE)
        message(STATUS "Blacklist: ${rel} (scaffold) built from a patched copy")
        return()
    endif()
    if(NOT swapped)
        message(FATAL_ERROR "${rel} patch: not in ps3recomp_runtime SOURCES")
    endif()
    set_property(TARGET ps3recomp_runtime PROPERTY SOURCES "${new}")
    message(STATUS "Blacklist: ${rel} built from a patched copy")
endfunction()

# SPURS JTS (jump-to-self) in the job chain walker: src/compat/spurs_jts/*.inc
# are #included inside jc_execute's command loop.
set(JTS_DIR "${CMAKE_CURRENT_SOURCE_DIR}/src/compat/spurs_jts")
set(_jts_a1 "        if (cmd != 0 && op == 0) {                    /* JOB */")
set(_jts_a2 "            jc_run_one_job((u32)(cmd & ~7ull), idx, size_desc)@SEMI@")
bl_patch_upstream(libs/spurs/cellSpurs.c
    REPLACE
        "${_jts_a1}" "#include \"${JTS_DIR}/jc_jts_step.inc\"\n${_jts_a1}"
        "${_jts_a2}" "${_jts_a2}\n#include \"${JTS_DIR}/jc_jts_after_job.inc\""
        # Log volume: per-signal / per-task prints only with PS3_VERBOSE (see ps3_log.h).
        "printf(\"[cellSpurs] _SendSignal(taskset="
        "if (ps3_log_verbose()) printf(\"[cellSpurs] _SendSignal(taskset="
        "printf(\"[cellSpurs] CreateTask(id=%u, entry=%p"
        "if (ps3_log_verbose()) printf(\"[cellSpurs] CreateTask(id=%u, entry=%p"
    DEPENDS "${JTS_DIR}/jc_jts_step.inc" "${JTS_DIR}/jc_jts_after_job.inc")

# NV4097_GET_REPORT with CELL_GCM_CONTEXT_DMA_REPORT_LOCATION_MAIN (0xBAD68000):
# the report offset is relative to IO 0x0E000000 (RPCS3 does the same), and the
# game maps exactly that window (MapEaIoAddress ea=0x10000000 io=0x0E000000
# size=0x100000). Upstream used the offset as a plain IO offset, so Blacklist's
# reports at 0x27110/0x27120 were stamped over live command-buffer words (EA
# 0x11027110): "FIFO resync (unmapped-JUMP)" on 16-byte {timestamp, value, 0}
# records, and the draws between were dropped.
bl_patch_upstream(libs/video/cellGcmSys.c
    REPLACE
        "const u32 rea = gcm_io2ea(off)@SEMI@"
        "const u32 rea = gcm_io2ea(0x0E000000u + off)@SEMI@  /* Project Blacklist: MAIN reports live at IO 0x0E000000 + offset */"
        # Terminal A: occlusion queries (src/compat/gcm_reports/bl_report_main.inc). MAIN-location
        # report reads come from the guest record; ZPASS reports carry a rising counter.
        "static u32 gcm_io2ea(u32 io)"
        "#include \"${CMAKE_CURRENT_SOURCE_DIR}/src/compat/gcm_reports/bl_report_main.inc\"\nstatic u32 gcm_io2ea(u32 io)"
        "if (m == 0x1A8) s_report_dma = v@SEMI@"
        "if (m == 0x17C8u) bl_zpass_clear(v)@SEMI@  /* Project Blacklist: CLEAR_REPORT_VALUE */\n    if (m == 0x1A8) s_report_dma = v@SEMI@"
        "const u32 val = (v >> 24) == 1u ? 0xFFFFu : 0u@SEMI@"
        "const u32 val = (v >> 24) == 1u ? bl_zpass_value() : 0u@SEMI@  /* Project Blacklist: rising ZPASS count */"
        "u32 cellGcmGetReportDataLocation(u32 index, u32 location)"
        "static u32 bl_up_GetReportDataLocation(u32 index, u32 location)@SEMI@
u32 cellGcmGetReportDataLocation(u32 index, u32 location)
{   /* Project Blacklist: CELL_GCM_LOCATION_MAIN (1) reads the guest report record */
    const u32 ea = location == 1u ? bl_main_report_ea(index) : 0u@SEMI@
    if (ea) { const u32 v = vm_read32(ea + 8u)@SEMI@ bl_main_report_log(\"GetReportDataLocation\", index, ea, v)@SEMI@ return v@SEMI@ }
    return bl_up_GetReportDataLocation(index, location)@SEMI@
}
static u32 bl_up_GetReportDataLocation(u32 index, u32 location)"
        "u64 cellGcmGetTimeStampLocation(u32 index, u32 location)"
        "static u64 bl_up_GetTimeStampLocation(u32 index, u32 location)@SEMI@
u64 cellGcmGetTimeStampLocation(u32 index, u32 location)
{   /* Project Blacklist: CELL_GCM_LOCATION_MAIN (1) reads the guest report record's timer, opt-in
     * (BLACKLIST_REPORT_TS=1): fb_run77 aborted in the menu with it on (cause not proven) */
    const u32 ea = location == 1u && bl_report_ts_on() ? bl_main_report_ea(index) : 0u@SEMI@
    if (ea) return ((u64)vm_read32(ea) << 32) | vm_read32(ea + 4u)@SEMI@
    return bl_up_GetTimeStampLocation(index, location)@SEMI@
}
static u64 bl_up_GetTimeStampLocation(u32 index, u32 location)"
        # NV0039 memory-to-memory copies (src/compat/gcm_2d/bl_nv0039.inc): Blacklist binds NV0039 to
        # subchannel 1 (fb_run113: OFFSET_IN/OUT, PITCH, LINE_LENGTH, LINE_COUNT, FORMAT 0x101, BUFFER_NOTIFY).
        # Upstream read subchannel 1 as 3D state unless GCM_SUBCH1_2D=1, so every copy was dropped (streamed
        # textures kept zero mips / stale contents). Default now 2D; GCM_SUBCH1_2D=0 restores the old routing.
        "s1_2d = e ? atoi(e) : 0@SEMI@"
        "s1_2d = e ? atoi(e) : 1@SEMI@"
        "    if (subch == 2 || subch == 3) {         /* NV3062 context surface 2D */"
        "#include \"${CMAKE_CURRENT_SOURCE_DIR}/src/compat/gcm_2d/bl_nv0039.inc\"
    if (subch == 2 || subch == 3) {         /* NV3062 context surface 2D */"
    DEPENDS "${CMAKE_CURRENT_SOURCE_DIR}/src/compat/gcm_reports/bl_report_main.inc"
            "${CMAKE_CURRENT_SOURCE_DIR}/src/compat/gcm_2d/bl_nv0039.inc")

# Live draw engine: render-target table. Slots are never freed, and Blacklist burns them
# on several bloom/luminance downsample chains (512x256 .. 512x1). By gameplay the table
# is full ("[surfsz] surface table full (64); dropping ..."), so every draw into a target
# created later is dropped (drop{surface} = 447K of 1.3M groups in fb_run47): the world
# and Sam stay black below the horizon. The game renders 1-row reduction chains and
# 64x64/128x128 targets into a VRAM ring at new offsets every frame (980 distinct keys
# by fb_run49), so no size holds: 1024 slots plus LRU reuse of a slot idle >= 2 frames.
set(LD_COMPAT_DIR "${CMAKE_CURRENT_SOURCE_DIR}/src/compat/live_draw")
bl_patch_upstream(libs/video/rsx_live_draw.c
    REPLACE
        # Texture mutation hash (fb_run125: 4.3% of the render thread, which is ~90% on the frame's critical
        # path per fb_run132): 4 independent FNV lanes instead of one multiply chain. Only compared with
        # its own earlier values (entry->content_hash), so the values may change.
        "    u64 hash = 1469598103934665603ull@SEMI@
    u32 i = 0@SEMI@
    for (@SEMI@ i + 8 <= span@SEMI@ i += 8) {"
        "    u64 hash = 1469598103934665603ull@SEMI@
    u32 i = 0@SEMI@
    {   /* Project Blacklist: 4 FNV lanes, mixed at the end */
        u64 h0 = hash, h1 = hash ^ 0x9E3779B97F4A7C15ull, h2 = hash ^ 0xC2B2AE3D27D4EB4Full, h3 = hash ^ 0x165667B19E3779F9ull@SEMI@
        for (@SEMI@ i + 32 <= span@SEMI@ i += 32) {
            u64 w0, w1, w2, w3@SEMI@
            memcpy(&w0, src + i, 8)@SEMI@ memcpy(&w1, src + i + 8, 8)@SEMI@
            memcpy(&w2, src + i + 16, 8)@SEMI@ memcpy(&w3, src + i + 24, 8)@SEMI@
            h0 = (h0 ^ w0) * 1099511628211ull@SEMI@ h1 = (h1 ^ w1) * 1099511628211ull@SEMI@
            h2 = (h2 ^ w2) * 1099511628211ull@SEMI@ h3 = (h3 ^ w3) * 1099511628211ull@SEMI@
        }
        hash = ((((h0 * 1099511628211ull) ^ h1) * 1099511628211ull ^ h2) * 1099511628211ull ^ h3) * 1099511628211ull@SEMI@
    }
    for (@SEMI@ i + 8 <= span@SEMI@ i += 8) {"
        # Terminal B: which primitives rsx_vertex_topology_plan rejects (it takes only TRIANGLES/STRIP/FAN/
        # QUADS; ~3.6 draws/frame drop in gameplay, 0 in menus). Per-prim count, first 4 of each logged.
        "        g_ld_stats.group_drop_primitive++@SEMI@"
        "        g_ld_stats.group_drop_primitive++@SEMI@
        {   static unsigned bl_pdrop[16]@SEMI@ const unsigned p = (unsigned)prim & 15u@SEMI@
            if (++bl_pdrop[p] <= 4u || !(bl_pdrop[p] & (bl_pdrop[p] - 1u)))
                fprintf(stderr, \"[prim-drop] prim %u verts %u frame %u (count for this prim %u)\\n\",
                        (unsigned)prim, (unsigned)dc.n_verts, (unsigned)g_ld_frames, bl_pdrop[p])@SEMI@
            }"
        # Terminal B: POINTS draws + guest writeback of the GPU visibility words (BLACKLIST_POINTS=1,
        # src/compat/live_draw/bl_points_vis.inc, docs/SECTOR_STREAMING.md sections 12-13).
        "    if (!rsx_vertex_topology_plan(prim, dc.refs_remapped, &indexed)) {"
        "    g_bl_points_draw = (prim == 1u && bl_points_enabled())@SEMI@
    if (g_bl_points_draw) indexed = dc.refs_remapped != 0@SEMI@
    else if (!rsx_vertex_topology_plan(prim, dc.refs_remapped, &indexed)) {"
        "        : dc.n_source_refs - dc.n_source_refs % 3@SEMI@"
        "        : (g_bl_points_draw ? dc.n_source_refs : dc.n_source_refs - dc.n_source_refs % 3)@SEMI@"
        "    case PRIM_QUADS:
        return (dc.n_source_refs / 4) * 6@SEMI@"
        "    case 1u:   /* Project Blacklist: POINTS, one index per reference */
        return dc.n_source_refs@SEMI@
    case PRIM_QUADS:
        return (dc.n_source_refs / 4) * 6@SEMI@"
        "static void write_topology_indices(u32 prim, u32* indices)
{
    u32 write = 0@SEMI@
    const u32 segment_count = dc.n_cuts + 1@SEMI@
    switch (prim) {"
        "static void write_topology_indices(u32 prim, u32* indices)
{
    u32 write = 0@SEMI@
    const u32 segment_count = dc.n_cuts + 1@SEMI@
    switch (prim) {
    case 1u:   /* Project Blacklist: POINTS */
        for (u32 occurrence = 0@SEMI@ occurrence < dc.n_source_refs@SEMI@ occurrence++)
            indices[write++] = topology_vertex_index(occurrence)@SEMI@
        break@SEMI@"
        "    u32 bs_func, bs_fail, bs_zfail, bs_zpass@SEMI@
} render_state_t@SEMI@"
        "    u32 bs_func, bs_fail, bs_zfail, bs_zpass@SEMI@
    u32 bl_points@SEMI@   /* Project Blacklist: POINTLIST PSO (topology type is PSO state) */
} render_state_t@SEMI@
static u32 g_bl_points_draw@SEMI@"
        "    rs->rt_count = ld_rt_count(alpha_surface.color_target)@SEMI@"
        "    rs->rt_count = ld_rt_count(alpha_surface.color_target)@SEMI@
    rs->bl_points = g_bl_points_draw@SEMI@"
        "    LD_HASH_RENDER_FIELD(rt_count)@SEMI@"
        "    LD_HASH_RENDER_FIELD(rt_count)@SEMI@
    LD_HASH_RENDER_FIELD(bl_points)@SEMI@"
        "    pd.PrimitiveTopologyType = D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE@SEMI@
    pd.NumRenderTargets = rs->rt_count ? rs->rt_count : 1@SEMI@"
        "    pd.PrimitiveTopologyType = rs->bl_points ? D3D12_PRIMITIVE_TOPOLOGY_TYPE_POINT
                                             : D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE@SEMI@
    pd.NumRenderTargets = rs->rt_count ? rs->rt_count : 1@SEMI@"
        "        g.list->lpVtbl->IASetVertexBuffers(g.list, 0, 1, &vbv)@SEMI@
    g.list->lpVtbl->IASetPrimitiveTopology(g.list, D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST)@SEMI@"
        "        g.list->lpVtbl->IASetVertexBuffers(g.list, 0, 1, &vbv)@SEMI@
    g.list->lpVtbl->IASetPrimitiveTopology(g.list, g_bl_points_draw ? D3D_PRIMITIVE_TOPOLOGY_POINTLIST
                                                                    : D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST)@SEMI@"
        "    ld_surface_note_write(target, LD_SURFACE_WRITE_DRAW)@SEMI@"
        "    ld_surface_note_write(target, LD_SURFACE_WRITE_DRAW)@SEMI@
    if (g_bl_points_draw) bl_points_writeback(target)@SEMI@"
        "static void sink_end_impl(void* user, const rsx_dispatch* r)"
        "#include \"${LD_COMPAT_DIR}/bl_points_vis.inc\"
static void sink_end_impl(void* user, const rsx_dispatch* r)"
        "#define MAX_SURFACES     64"
        "#define MAX_SURFACES     1024  /* Project Blacklist: was 64, table filled before gameplay (256 too) */"
        "      if (PS3_LOG_FIRST(new_logs, 24))"
        "      if (PS3_LOG_FIRST(new_logs, 64))   /* Project Blacklist: was 24 */"
        "static u32 surface_get(u32 location, u32 offset, u32 want_w, u32 want_h,"
        "/* Project Blacklist: frame each render-target slot was last bound, for LRU reuse
 * when the table is full (see the eviction in surface_get). */
static u32 bl_surf_last_use[MAX_SURFACES]@SEMI@
static u32 bl_surf_evictions@SEMI@
static u32 surface_get(u32 location, u32 offset, u32 want_w, u32 want_h,"
        "g.surfaces[i].fmt == want_fmt)"
        "g.surfaces[i].fmt == want_fmt && (bl_surf_last_use[i] = g_ld_frames, 1))"
        "(unsigned)MAX_SURFACES, location, offset, want_w, want_h)@SEMI@"
        "(unsigned)MAX_SURFACES, location, offset, want_w, want_h)@SEMI@
        /* Project Blacklist: reuse the least recently bound slot that no draw of this
         * or the previous frame used (its resource is retired after the fence, as in
         * the redeclare path below), like the texture cache, instead of dropping every
         * draw into a new target. Slots 0-2 are the display buffers. */
        {   u32 v = 3u@SEMI@
            for (u32 i = 4u@SEMI@ i < g.n_surfaces@SEMI@ i++)
                if (bl_surf_last_use[i] < bl_surf_last_use[v]) v = i@SEMI@
            if (v < g.n_surfaces && g_ld_frames - bl_surf_last_use[v] >= 2u) {
                if (++bl_surf_evictions <= 16u || !(bl_surf_evictions & (bl_surf_evictions - 1u)))
                    fprintf(stderr, \"[surfsz] evict slot %u (%u:0x%X %ux%u, idle %u frames) for %u:0x%X %ux%u, eviction %u\\n\",
                            v, g.surfaces[v].location, g.surfaces[v].offset, g.surfaces[v].w, g.surfaces[v].h,
                            g_ld_frames - bl_surf_last_use[v], location, offset, want_w, want_h, bl_surf_evictions)@SEMI@
                slot = v@SEMI@
                goto bl_surf_have_slot@SEMI@
            }
        }"
        "slot = g.n_surfaces@SEMI@"
        "slot = g.n_surfaces@SEMI@
bl_surf_have_slot:
    bl_surf_last_use[slot] = g_ld_frames@SEMI@"
        # Format-reinterpreting aliases (src/compat/live_draw/bl_alias_reinterp.inc): the lighting
        # pass samples the A8R8G8B8 G-buffer plane as Y16_X16_FLOAT (depth); upstream bound raw RGBA8.
        "#define SRV_CPU_HEAP_SLOTS (SRV_SURF_WIN_BASE + MAX_SURFACES * LD_SWIN_PER)"
        "#define SRV_CPU_HEAP_SLOTS (SRV_SURF_WIN_BASE + MAX_SURFACES * LD_SWIN_PER + 32u + 17u + 24u)  /* Project Blacklist: + BL_REINTERP_SLOTS + BL_VOL_SLOTS + white volume + 3 * BL_ZC_SLOTS */"
        "static u32 ld_surface_texel_bytes(DXGI_FORMAT format)"
        "#include \"${LD_COMPAT_DIR}/bl_alias_reinterp.inc\"
#include \"${LD_COMPAT_DIR}/bl_volume_tex.inc\"
#include \"${LD_COMPAT_DIR}/bl_zeta_color.inc\"
static u32 ld_surface_texel_bytes(DXGI_FORMAT format)"
        "{   /* a smaller texture reads the surface's top-left samples, texel for sample */"
        "{   /* Project Blacklist: same-size alias with another texel format -> converted copy */
                const int ri = bl_alias_reinterp((u32)sampled, &t)@SEMI@
                if (ri >= 0) { slots[u] = (u32)ri@SEMI@ g_ld_bind_surf++@SEMI@ continue@SEMI@ }
            }
            {   /* a smaller texture reads the surface's top-left samples, texel for sample */"
        # LD_DRAW_DUMP also dumps MRT planes B..D (src/compat/live_draw/bl_draw_dump_mrt.inc).
        "          ld_dump_surface_ppm(path, &g.surfaces[target])@SEMI@
      }
      idx++@SEMI@ }"
        "          ld_dump_surface_ppm(path, &g.surfaces[target])@SEMI@
#include \"${LD_COMPAT_DIR}/bl_draw_dump_mrt.inc\"
      }
      idx++@SEMI@ }"
        # Zeta (depth) table reuse past BLACKLIST_ZETA_CAP entries (src/compat/live_draw/bl_zeta_reuse.inc):
        # the game binds depth at a new VRAM offset every few frames; upstream allocated ~11 MB per key
        # (1024 keys, ~11 GB, hitch clusters) and then fell back to the shared depth.
        "static u32 zdepth_get(u32 location, u32 offset, u32 rt_w, u32 rt_h)"
        "#include \"${LD_COMPAT_DIR}/bl_zeta_reuse.inc\"
#include \"${LD_COMPAT_DIR}/bl_pso_timing.inc\"
static u32 zdepth_get(u32 location, u32 offset, u32 rt_w, u32 rt_h)"
        "if (z->location == location && z->offset == offset) {"
        "if (z->location == location && z->offset == offset) { bl_z_last_use[i] = g_ld_frames@SEMI@"
        "if (g.n_zdepths >= MAX_SURFACES) {"
        "{ const u32 bl_zr = bl_zeta_reuse(location, offset, want_w, want_h, rt_w, rt_h)@SEMI@ if (bl_zr) return bl_zr@SEMI@ }
        bl_z_last_use[g.n_zdepths < MAX_SURFACES ? g.n_zdepths : 0u] = g_ld_frames@SEMI@
        if (g.n_zdepths >= MAX_SURFACES) {"
        "fprintf(stderr, \"[zetatrack] live cache full@SEMI@ shared fallback\\n\")@SEMI@"
        "{ static u32 bl_zfull@SEMI@ if (++bl_zfull <= 4u || !(bl_zfull & (bl_zfull - 1u))) fprintf(stderr, \"[zetatrack] live cache full@SEMI@ shared fallback (x%u)\\n\", bl_zfull)@SEMI@ }"
        # PSO manifest capture (src/compat/live_draw/bl_pso_manifest.inc): one JSON line per PSO cache
        # miss when BLACKLIST_PSO_MANIFEST=<path> is set; no effect otherwise.
        "    g.psos[g.n_psos].key = key@SEMI@"
        "#include \"${LD_COMPAT_DIR}/bl_pso_manifest.inc\"
    g.psos[g.n_psos].key = key@SEMI@"
        # PSO creation timing (src/compat/live_draw/bl_pso_timing.inc, "[pso-time]" lines): the
        # first argument evaluates bl_pso_t_begin() before the call, bl_pso_t_end() follows it.
        "        g.dev, &pd, &IID_ID3D12PipelineState, (void**)&pso)@SEMI@"
        "        (bl_pso_t_begin(), g.dev), &pd, &IID_ID3D12PipelineState, (void**)&pso)@SEMI@ bl_pso_t_end()@SEMI@"
        # Texture cache: the gameplay working set exceeds 1024 descriptors, so a full cache
        # thrashes (LRU evict + re-decode + upload, ~200 misses per 32 frames) and failed decodes
        # are retried on every bind; those spikes match the late hitch frames (ft_run4). The SRV
        # heap layout derives from MAX_TEXTURES.
        "#define MAX_TEXTURES     1024"
        "#define MAX_TEXTURES     4096  /* Project Blacklist: was 1024, gameplay working set thrashed it */"
        # B8 alpha (src/compat/live_draw/bl_b8_alpha.inc, LD_B8_ALPHA=1): the G-buffer dither mask (unit 7,
        # B8 32x32) is read in .w; alpha forced to 255 discards every pixel of the dithered near geometry.
        "    case TEX_FMT_B8: s[0] = 255@SEMI@ s[1] = s[2] = s[3] = p[0]@SEMI@ break@SEMI@"
        "#include \"${LD_COMPAT_DIR}/bl_b8_alpha.inc\""
        # Decode failures also print dimension/depth/mips/cubemap and the linear bit (B8 32x32 fails ~34K x/run).
        "fmt=0x%02X %ux%u pitch=%u\\n\",
                    (unsigned long long)g_ld_texture_decode_fail,
                    t->location, t->offset, t->format, t->width, t->height,
                    t->pitch)@SEMI@"
        "fmt=0x%02X %ux%u pitch=%u dim=%u depth=%u mips=%u cube=%u\\n\",
                    (unsigned long long)g_ld_texture_decode_fail,
                    t->location, t->offset, t->format, t->width, t->height,
                    t->pitch, t->dimension, t->depth, t->mipmaps, t->cubemap)@SEMI@"
        # 3D textures (src/compat/live_draw/bl_volume_tex.inc, LD_VOLUME_TEX=0 = off): the G-buffer dither
        # mask is a B8 32x32x32 volume; upstream bound white to a Texture2D and every dithered pixel was discarded.
        "    key = fnv1a(&cube_mask, sizeof(cube_mask), key)@SEMI@"
        "    key = fnv1a(&cube_mask, sizeof(cube_mask), key)@SEMI@
    { const u32 bl_vm = bl_vol_mask_now()@SEMI@ key = fnv1a(&bl_vm, sizeof(bl_vm), key)@SEMI@ }"
        "        fi = rsx_fp_decompile_buffered_ex(
            fp_uc, fp_size, fp_ctrl, cube_mask, ps_hlsl,
            sizeof(ps_hlsl), &decompiled_constant_count)@SEMI@"
        "        fi = rsx_fp_decompile_buffered_shadow_color_expand_vol_ex(
            fp_uc, fp_size, fp_ctrl, cube_mask, bl_vol_mask_now(), NULL, NULL, NULL, ps_hlsl,
            sizeof(ps_hlsl), &decompiled_constant_count)@SEMI@"
        "                ps_hlsl, sizeof(ps_hlsl), unnorm_mask, unnorm_dim, cube_mask, 0u)@SEMI@"
        "                ps_hlsl, sizeof(ps_hlsl), unnorm_mask, unnorm_dim, cube_mask, bl_vol_mask_now())@SEMI@"
        "                slots[u] = texture_srv_slot(&t)@SEMI@"
        "                slots[u] = (bl_vol_on() && t.dimension == 3u && !t.cubemap) ? bl_vol_srv(&t) : texture_srv_slot(&t)@SEMI@"
        # Zeta-as-colour (src/compat/live_draw/bl_zeta_color.inc, docs/ZETA_AS_COLOR.md, LD_ZETA_COLOR=0 = off):
        # an A8R8G8B8 read of a live host zeta gets the packed D24S8 bytes instead of a colour alias / stale VRAM.
        "        int sampled = -1@SEMI@
        /* An address can be both a colour target and a zeta"
        "        { const int bl_zc_slot = bl_zeta_color(&t, current_zslot)@SEMI@
          if (bl_zc_slot >= 0) { slots[u] = (u32)bl_zc_slot@SEMI@ g_ld_bind_surf++@SEMI@ continue@SEMI@ } }
        int sampled = -1@SEMI@
        /* An address can be both a colour target and a zeta"
        # RSX_DRAW_CSV: texture remap per unit as a separate "rmN=XXXX" key=value token (frame_inspect.py's
        # TEX_RE is anchored, so the u:loc:off:fmt:WxH token itself stays unchanged).
        "            fprintf(file, \"%u:%u:%X:%02X:%ux%u \", u, t.location, t.offset,
                    t.format & 0xFF, t.width, t.height)@SEMI@"
        "            fprintf(file, \"%u:%u:%X:%02X:%ux%u rm%u=%04X \", u, t.location, t.offset,
                    t.format & 0xFF, t.width, t.height, u, t.remap & 0xFFFFu)@SEMI@"
        # Float colour surfaces (src/compat/live_draw/bl_float_rt.inc, both default off): BLACKLIST_FP32_RT=1 keeps
        # the FP32 exposure chain (SURFACE_FORMAT 0xC) as FP16 instead of RGBA8; BLACKLIST_ALPHA_REF_FIX=1 decodes
        # the alpha reference of FP16/FP32 targets as a float (upstream checks formats 14-16 instead of 11-13).
        "static void decode_render_state(render_state_t* rs)
{"
        "#include \"${LD_COMPAT_DIR}/bl_float_rt.inc\"
#include \"${LD_COMPAT_DIR}/bl_hlsl_alias.inc\"
static void decode_render_state(render_state_t* rs)
{"
        "    rs->alpha_ref_format = alpha_surface.color_format@SEMI@
    rs->rt_fp16 = alpha_surface.color_format == RSX_SURFACE_FMT_F_W16Z16Y16X16@SEMI@"
        "    rs->alpha_ref_format = bl_alpha_ref_fmt(alpha_surface.color_format)@SEMI@
    rs->rt_fp16 = (u32)bl_color_fmt_fp16(alpha_surface.color_format)@SEMI@"
        "                                 sf.clip_w, sf.clip_h,
                                 sf.color_format == RSX_SURFACE_FMT_F_W16Z16Y16X16"
        "                                 sf.clip_w, sf.clip_h,
                                 bl_color_fmt_fp16(sf.color_format)"
        "                                      msf.clip_w, msf.clip_h,
                                      msf.color_format == RSX_SURFACE_FMT_F_W16Z16Y16X16"
        "                                      msf.clip_w, msf.clip_h,
                                      bl_color_fmt_fp16(msf.color_format)"
        # BLACKLIST_ZETA_DUMP_AT=<frame> (src/compat/live_draw/bl_zeta_dump.inc): every host depth buffer read back
        # raw at that frame's flip, for tools/shadow_check.
        "static u64 ld_dump_surface_ppm(const char* path, const surface_t* surface)
{"
        "#include \"${LD_COMPAT_DIR}/bl_zeta_dump.inc\"
#include \"${LD_COMPAT_DIR}/bl_present_pace.inc\"
static u64 ld_dump_surface_ppm(const char* path, const surface_t* surface)
{"
        # BLACKLIST_PRESENT_PACE=1 (src/compat/live_draw/bl_present_pace.inc): spread bursts of presents to the
        # game's own cadence (the intro video judders: presents land 7 ms / 28 ms apart on the 143 Hz display).
        # LD_HLSL_DUMP also writes the FP ucode as the GPU sees it (inline constants folded) and the SHADER_CONTROL
        # value next to the HLSL, for tools/fp_check on gameplay programs (requested by session F).
        "        f = fopen(fn, \"wb\")@SEMI@ if (f) { fputs(fi > 0 ? ps_hlsl : \"<fp fail>\", f)@SEMI@ fclose(f)@SEMI@ }"
        "        f = fopen(fn, \"wb\")@SEMI@ if (f) { fputs(fi > 0 ? ps_hlsl : \"<fp fail>\", f)@SEMI@ fclose(f)@SEMI@ }
        snprintf(fn, sizeof fn, \"%s/hlsl_%016llx.fp.bin\", hd, (unsigned long long)live_legacy_pso_key())@SEMI@
        f = fopen(fn, \"wb\")@SEMI@ if (f) { fwrite(fp_uc, 1, fp_size, f)@SEMI@ fclose(f)@SEMI@ }
        snprintf(fn, sizeof fn, \"%s/hlsl_%016llx.fp.ctrl\", hd, (unsigned long long)live_legacy_pso_key())@SEMI@
        f = fopen(fn, \"wb\")@SEMI@ if (f) { fprintf(f, \"fp_ctrl=0x%08X shader_control=0x%08X fp_size=%u\\n\", fp_ctrl, rsx_dsp_shader_control(&g.rsx), fp_size)@SEMI@ fclose(f)@SEMI@ }"
        "    ld_flush(LD_FLUSH_PRESENT)@SEMI@
    {
        const HRESULT present_hr = g.swap->lpVtbl->Present(g.swap, 1, 0)@SEMI@"
        "    ld_flush(LD_FLUSH_PRESENT)@SEMI@
    bl_present_pace()@SEMI@
    {
        const HRESULT present_hr = g.swap->lpVtbl->Present(g.swap, 1, 0)@SEMI@"
        # LD_FP_DUMP=<dir> (bl_hlsl_alias.inc): each new CSV key's fragment program bytes at the PSO lookup.
        "    for (u32 i = 0@SEMI@ i < g.n_psos@SEMI@ i++) {
#if defined(YZ_PERF_PROFILE)
        g_ld_profile.total.pso_probes++@SEMI@"
        "    bl_fp_dump_key(fp_uc, fp_size, fp_ctrl)@SEMI@
    for (u32 i = 0@SEMI@ i < g.n_psos@SEMI@ i++) {
#if defined(YZ_PERF_PROFILE)
        g_ld_profile.total.pso_probes++@SEMI@"
        "    /* LD_RECORD=<out.mp4> (boot_main's --record): every presented frame, as"
        "    bl_zeta_dump_frame()@SEMI@
    /* LD_RECORD=<out.mp4> (boot_main's --record): every presented frame, as"
        # LD_HLSL_DUMP for every legacy PSO key, not only the creating one (src/compat/live_draw/bl_hlsl_alias.inc).
        "    g.psos[g.n_psos].pso = pso@SEMI@"
        "    g.psos[g.n_psos].pso = pso@SEMI@
    bl_hlsl_alias_note_create(g.n_psos)@SEMI@"
        "            return g.psos[i].pso@SEMI@
        }
    }
#if defined(YZ_PERF_PROFILE)
    g_ld_profile.total.pso_misses++@SEMI@"
        "            if (!bl_hlsl_alias_hit(i)) break@SEMI@
            return g.psos[i].pso@SEMI@
        }
    }
#if defined(YZ_PERF_PROFILE)
    g_ld_profile.total.pso_misses++@SEMI@"
        # Float data textures (src/compat/live_draw/bl_float_tex.inc, BLACKLIST_FLOAT_TEX=1, default off): 0x9A/0x9B
        # uploaded raw as FP16/FP32 (upstream: 0x9A clamped through RGBA8, 0x9B white); SRV maps the remap.
        "static ID3D12Resource* decode_guest_texture(const rsx_dsp_texture* t, u32 remap)
{"
        "#include \"${LD_COMPAT_DIR}/bl_float_tex.inc\"
#include \"${LD_COMPAT_DIR}/bl_tex_watch.inc\"
static ID3D12Resource* decode_guest_texture(const rsx_dsp_texture* t, u32 remap)
{
    bl_tex_watch(t)@SEMI@
    if (bl_float_tex_dxgi(t) != DXGI_FORMAT_UNKNOWN) return bl_float_tex_decode(t)@SEMI@"
        "    } else {
        srv_write(SRV_TEXTURE_BASE + index, entry->tex)@SEMI@
    }
}"
        "    } else if (!bl_float_tex_srv(index, entry)) {
        srv_write(SRV_TEXTURE_BASE + index, entry->tex)@SEMI@
    }
}"
        # BLACKLIST_TEX_DUMP_AT=<frame> (bl_tex_watch.inc): dump every texture bound in that frame.
        "        if (!t.enabled) continue@SEMI@
        texture_mask |= 1u << u@SEMI@"
        "        if (!t.enabled) continue@SEMI@
        bl_tex_dump_bound(&t)@SEMI@
        texture_mask |= 1u << u@SEMI@"
        # texture_source_span: W32 float is 16 B/texel (upstream returned 0, so its content hash never refreshed).
        "    case RSX_TEX_FMT_W16Z16Y16X16_FLOAT: texel_size = 8@SEMI@ break@SEMI@
    case TEX_FMT_A8R8G8B8:
    case TEX_FMT_DEPTH24_D8: texel_size = 4@SEMI@ break@SEMI@
    default: return 0@SEMI@"
        "    case RSX_TEX_FMT_W16Z16Y16X16_FLOAT: texel_size = 8@SEMI@ break@SEMI@
    case RSX_TEX_FMT_W32Z32Y32X32_FLOAT: texel_size = 16@SEMI@ break@SEMI@
    case TEX_FMT_A8R8G8B8:
    case TEX_FMT_DEPTH24_D8: texel_size = 4@SEMI@ break@SEMI@
    default: return 0@SEMI@"
        # Texture cache lookup hint (src/compat/live_draw/bl_tex_hint.inc): texture_srv_slot scanned all
        # ~2800 entries per unit per draw (11% of the render thread, fb_run125). Hinted index first, then
        # the old scan; entries are still compared field by field. BLACKLIST_TEX_HINT=0 = old scan only.
        "static u32 texture_srv_slot(const rsx_dsp_texture* t)
{"
        "#include \"${LD_COMPAT_DIR}/bl_tex_hint.inc\"
static u32 texture_srv_slot(const rsx_dsp_texture* t)
{"
        "    for (u32 i = 0@SEMI@ i < g.n_textures@SEMI@ i++) {"
        "    const u32 bl_th0 = bl_tex_hint_first(t, remap)@SEMI@
    for (u32 bl_k = 0@SEMI@ bl_k < g.n_textures@SEMI@ bl_k++) {
        const u32 i = bl_k == 0 ? bl_th0 : (bl_k <= bl_th0 ? bl_k - 1u : bl_k)@SEMI@"
        "        entry->last_use_serial = ++g_ld_texture_use_serial@SEMI@"
        "        bl_tex_hint_store(t, remap, i)@SEMI@
        entry->last_use_serial = ++g_ld_texture_use_serial@SEMI@"
        "    return replacement.tex ? SRV_TEXTURE_BASE + index : SRV_WHITE@SEMI@"
        "    bl_tex_hint_store(t, remap, index)@SEMI@
    return replacement.tex ? SRV_TEXTURE_BASE + index : SRV_WHITE@SEMI@"
        # Streamed DXT textures with an all-zero mip tail (src/compat/live_draw/bl_mip_clamp.inc):
        # upload only the levels that hold data. BLACKLIST_MIP_CLAMP=0 = off.
        "        return create_texture_mipped(dxgi, levels, n)@SEMI@"
        "#include \"${LD_COMPAT_DIR}/bl_mip_clamp.inc\"
        return create_texture_mipped(dxgi, levels, n)@SEMI@"
        # DXT texture unit resolved to a stale render surface at the same address
        # (src/compat/live_draw/bl_dxt_surf_alias.inc): skip the surface, decode the guest texture.
        # BLACKLIST_DXT_SURF=0 = upstream bind, log only.
        "        if (sampled < 0 && LD_DIAG_ENABLED(\"LD_ALIAS_DBG\")) {"
        "#include \"${LD_COMPAT_DIR}/bl_dxt_surf_alias.inc\"
        if (sampled < 0 && LD_DIAG_ENABLED(\"LD_ALIAS_DBG\")) {"
        # FP pixel tracer, live-draw runtime part (src/compat/live_draw/bl_fp_trace_rt.inc,
        # tools/fp_trace/README.md): BLACKLIST_FP_TRACE=<key>:<frame>:<x>:<y>; unset = no effect.
        "static ID3D12PipelineState* build_pso("
        "#include \"${LD_COMPAT_DIR}/bl_fp_trace_rt.inc\"
static ID3D12PipelineState* build_pso("
        "        if (g.psos[i].key == key) {"
        "        if (g.psos[i].key == key && !g_bl_trace_mode) {"
        "            ps_hr = D3DCompile(
                ps_hlsl, ps_length, \"xps\", NULL, NULL, \"main\",
                \"ps_5_0\", 0, 0, &ps, &err)@SEMI@"
        "            ps_hr = bl_fptr_compile_ps(ps_hlsl, ps_length, &ps, &err)@SEMI@"
        "    pd.pRootSignature = g.rootsig_x@SEMI@"
        "    pd.pRootSignature = g_bl_trace_mode ? bl_fptr_rootsig() : g.rootsig_x@SEMI@"
        "            vs_hlsl, ps_hlsl, &rs, masked_layout, packed_payload)@SEMI@"
        "            vs_hlsl, ps_hlsl, &rs, masked_layout, packed_payload)@SEMI@
    if (g_bl_trace_mode) return pso@SEMI@   /* the traced PSO is never cached */"
        "      if (hd) {"
        "      if (hd && !g_bl_trace_mode) {"
        "    if (vi > 0 && fi > 0)
        pso = build_pso("
        "    if (g_bl_trace_mode)
        bl_fptr_note_translation(vi, fi, decompiled_constant_count, fp_uc, fp_size, fp_ctrl, cube_mask,
                                 rs.alpha_test_enable, unnorm_mask, ps_hlsl)@SEMI@
    if (vi > 0 && fi > 0)
        pso = build_pso("
        "        ld_vertex_compact_payload())@SEMI@
    if (!pso) {"
        "        ld_vertex_compact_payload())@SEMI@
    {   ID3D12PipelineState* bl_tp = pso ? bl_fptr_select(
            ld_vertex_mask_signature() ? &used_layout : NULL, ld_vertex_compact_payload()) : NULL@SEMI@
        if (bl_tp) pso = bl_tp@SEMI@ }
    if (!pso) {"
        "    g.list->lpVtbl->SetGraphicsRootSignature(g.list, g.rootsig_x)@SEMI@"
        "    bl_fptr_bind_root()@SEMI@"
        "    if (g_bl_points_draw) bl_points_writeback(target)@SEMI@"
        "    if (g_bl_points_draw) bl_points_writeback(target)@SEMI@
    bl_fptr_after_draw(target)@SEMI@"
        # Render-thread costs (fb_run160 line profile, BL_LINE_PROFILE): 68% of sink_end_impl was the
        # per-texture-unit linear scan of up to 1024 colour surfaces for one at the texture's address; most
        # textures are not render targets. A 65,536-bit bloom of every (location, offset) a surface was ever
        # created at skips the scan when the bit is clear (a surface only gets its address at the one place
        # below; stale bits just cost a scan). 76% of get_pso was the byte-wise FNV of render_state_t: a
        # one-entry memo of (key in, rs bytes) -> key out returns the same value without rehashing.
        "static u64 fnv1a(const void* data, u32 n, u64 h)@SEMI@"
        "static u64 fnv1a(const void* data, u32 n, u64 h)@SEMI@
static u64 bl_surf_bloom[1024]@SEMI@   /* Project Blacklist: (location, offset) of every created surface */
static u32 bl_surf_bit(u32 location, u32 offset)
{ u64 k = ((u64)location << 32 | offset) * 0x9E3779B97F4A7C15ull@SEMI@ return (u32)(k >> 48)@SEMI@ }
static int bl_surf_maybe(u32 location, u32 offset)
{ static int off = -1@SEMI@ if (off < 0) off = getenv(\"BLACKLIST_SURF_BLOOM\") && getenv(\"BLACKLIST_SURF_BLOOM\")[0] == '0'@SEMI@
  const u32 b = bl_surf_bit(location, offset)@SEMI@ return off || (bl_surf_bloom[b >> 6] >> (b & 63) & 1)@SEMI@ }"
        "    s->location = location@SEMI@ s->offset = offset@SEMI@ s->w = want_w@SEMI@ s->h = want_h@SEMI@"
        "    s->location = location@SEMI@ s->offset = offset@SEMI@ s->w = want_w@SEMI@ s->h = want_h@SEMI@
    { const u32 bl_b = bl_surf_bit(location, offset)@SEMI@ bl_surf_bloom[bl_b >> 6] |= 1ull << (bl_b & 63)@SEMI@ } /* Project Blacklist */"
        "        if (!zeta_pref && !current_feedback) { u32 best_gen = 0@SEMI@"
        "        if (!zeta_pref && !current_feedback && bl_surf_maybe(t.location, t.offset)) { u32 best_gen = 0@SEMI@ /* Project Blacklist: bloom */"
        "        key = fnv1a(&rs, sizeof(rs), key)@SEMI@"
        "        { /* Project Blacklist: one-entry memo, same value as fnv1a(&rs, sizeof(rs), key) */
          static render_state_t bl_rs_last@SEMI@ static u64 bl_rs_in, bl_rs_out@SEMI@ static int bl_rs_ok@SEMI@
          if (bl_rs_ok && key == bl_rs_in && memcmp(&rs, &bl_rs_last, sizeof(rs)) == 0) key = bl_rs_out@SEMI@
          else { bl_rs_in = key@SEMI@ bl_rs_last = rs@SEMI@ key = fnv1a(&rs, sizeof(rs), key)@SEMI@ bl_rs_out = key@SEMI@ bl_rs_ok = 1@SEMI@ } }"
    DEPENDS "${LD_COMPAT_DIR}/bl_float_rt.inc" "${LD_COMPAT_DIR}/bl_float_tex.inc" "${LD_COMPAT_DIR}/bl_tex_watch.inc" "${LD_COMPAT_DIR}/bl_hlsl_alias.inc" "${LD_COMPAT_DIR}/bl_zeta_dump.inc" "${LD_COMPAT_DIR}/bl_present_pace.inc" "${LD_COMPAT_DIR}/bl_volume_tex.inc" "${LD_COMPAT_DIR}/bl_b8_alpha.inc" "${LD_COMPAT_DIR}/bl_zeta_color.inc" "${LD_COMPAT_DIR}/bl_alias_reinterp.inc" "${LD_COMPAT_DIR}/bl_draw_dump_mrt.inc"
            "${LD_COMPAT_DIR}/bl_zeta_reuse.inc" "${LD_COMPAT_DIR}/bl_pso_manifest.inc"
            "${LD_COMPAT_DIR}/bl_pso_timing.inc" "${LD_COMPAT_DIR}/bl_fp_trace_rt.inc"
            "${LD_COMPAT_DIR}/bl_dxt_surf_alias.inc" "${LD_COMPAT_DIR}/bl_mip_clamp.inc"
            "${LD_COMPAT_DIR}/bl_tex_hint.inc")

# Vertex de-duplication (fb_run160: rsx_vertex_remap_build 9.9% of the render thread): the probe mask
# was the table's whole capacity, which only grows (largest draw ever seen), so every small draw scattered
# its keys over a huge, cold table. Slots are validated by generation, so masking to the size this draw
# needs (>= 2 x count) is exact.
bl_patch_upstream(libs/video/rsx_vertex_compact.c
    REPLACE
        "    const u32 mask = remap->slot_capacity - 1u@SEMI@"
        "    const u32 mask = slot_capacity - 1u@SEMI@   /* Project Blacklist: this draw's size, not the high-water capacity */")

# RSX fragment-program decompiler (src/compat/fp_decompiler, session C): destination
# precision, fp16 rounding, h/r register aliasing, raw packed words, SRC2 abs. Found
# and verified with tools/fp_check (session E); the same patch list builds the host
# tools (fp_check, bl_shader_precompile). BL_FP_FIX=0 = upstream translation.
include("${CMAKE_CURRENT_SOURCE_DIR}/src/compat/fp_decompiler/fp_patch.cmake")
bl_patch_upstream(libs/video/rsx_fp_decompiler.c
    REPLACE ${BL_FP_REPLACE}
    DEPENDS ${BL_FP_DEPENDS})

# sys_memory_get_page_attribute: upstream reports access_right 0x8 (PPU thread only).
# User memory on lv2 is also reachable by SPU threads (0x2), and libspurs_jq's
# _cellSpursCreateJobQueueWithJobDescriptorPool rejects a queue without that bit
# (CELL_SPURS_JOB_ERROR_INVAL). Report PPU | handler | SPU thread | raw SPU (0xF).
bl_patch_upstream(runtime/syscalls/sys_memory.c
    REPLACE
        "write_be32(attr_out + 0x0C, 0x00000008)@SEMI@"
        "write_be32(attr_out + 0x0C, 0x0000000F)@SEMI@ /* Project Blacklist: SPU access too */")

# SpursKernelContext.wklCurrentAddr (LS 0x1D0, u64) is the running policy module's
# main-memory EA (RPCS3: ctxt->wklCurrentAddr = wkl.addr), not its LS base. The
# JobQueue policy module (libspurs_jq) DMAs the rest of its image from
# wklCurrentAddr + 0x4000; with 0xA00 there it read EA 0x4A00 and never ran a job.
bl_patch_upstream(runtime/spu/spurs_policy.c
    REPLACE
        "KBE32(0x1D4, 0xA00)@SEMI@                /* wklCurrentAddr lo32 = PM load base */"
        "{ extern uint8_t* vm_base@SEMI@ KBE32(0x1D4, (uint32_t)(pm_host - vm_base))@SEMI@ } /* Project Blacklist: wklCurrentAddr = PM EA */")

# SPU -> PPU event flag (interrupt mailbox codes 128/192, flag id in the outbound
# mailbox): spu_deliver_user_event dropped every code >= 128 from SPU code under
# SPURS (no lv2 group), so the JobQueue policy module's sys_event_flag_set_bit
# never reached the PPU and the first level load waited on flag 1 forever.
bl_patch_upstream(runtime/syscalls/lv2_register.c
    REPLACE
        "if (!spu->spu_group_id && (code >= 128 || !spurs_port_queue(code & 63))) {"
        "if (!spu->spu_group_id && ((code >= 128 && code != 128 && code != 192) || (code < 128 && !spurs_port_queue(code & 63)))) { /* Project Blacklist: event flags from SPURS */")

# Diagnostics: the first blocking event-flag waits also print the waiter's guest stack.
bl_patch_upstream(runtime/syscalls/sys_event.c
    REPLACE
        "fprintf(stderr,\"[evt] flag_wait flag=%u ACTIVE, pattern=0x%llX awaiting bits=0x%llX -> BLOCK\\n\", flag_id,(unsigned long long)f->pattern,(unsigned long long)bitpat)@SEMI@"
        "fprintf(stderr,\"[evt] flag_wait flag=%u ACTIVE, pattern=0x%llX awaiting bits=0x%llX -> BLOCK\\n\", flag_id,(unsigned long long)f->pattern,(unsigned long long)bitpat)@SEMI@ { extern void ppu_dump_guest_stack(ppu_context*, const char*)@SEMI@ ppu_dump_guest_stack(ctx, \"flagwait\")@SEMI@ }"
        "SleepConditionVariableCS(&f->cv, &f->lock, INFINITE)@SEMI@"
        "/* Project Blacklist: an untimed wait longer than 20 s prints its waiter (16 at most) */
            if (!SleepConditionVariableCS(&f->cv, &f->lock, 20000)) { static volatile long _lw@SEMI@
                if (_InterlockedIncrement(&_lw) <= 16) { fprintf(stderr, \"[evt] LONG flag_wait flag=%u pattern=0x%llX bits=0x%llX mode=%u\\n\", flag_id, (unsigned long long)f->pattern, (unsigned long long)bitpat, mode)@SEMI@
                    extern void ppu_dump_guest_stack(ppu_context*, const char*)@SEMI@ ppu_dump_guest_stack(ctx, \"longwait\")@SEMI@ fflush(stderr)@SEMI@ } }"
        # Log volume: a full queue is routine in gameplay (~530K lines per 1200 s run).
        "fprintf(stderr, \"[evt] port_send(port=%u): queue %d FULL -> EBUSY%c\","
        "if (ps3_log_verbose()) fprintf(stderr, \"[evt] port_send(port=%u): queue %d FULL -> EBUSY%c\","
        # HAL worker stop race (src/compat/bl_hal_stop.inc, boots b9/b10 2026-11-29): the owner's stop-wait must not
        # return before the worker's "done" send, else the object is freed under the worker's OnExit call.
        "int64_t sys_event_queue_receive(ppu_context* ctx)
{"
        "#include \"${CMAKE_CURRENT_SOURCE_DIR}/src/compat/bl_hal_stop.inc\"
int64_t sys_event_queue_receive(ppu_context* ctx)
{"
        "    const int64_t rc = event_queue_receive_pinned(ctx, q, queue_id, event_addr, timeout_us)@SEMI@
    event_queue_end(queue_id)@SEMI@
    return rc@SEMI@"
        "    uint32_t bl_hal_tid = 0@SEMI@
    const uint32_t bl_hal_obj = bl_hal_stop_enter(ctx, queue_id, timeout_us, &bl_hal_tid)@SEMI@
    const int64_t rc = event_queue_receive_pinned(ctx, q, queue_id, event_addr, timeout_us)@SEMI@
    event_queue_end(queue_id)@SEMI@
    if (bl_hal_obj) bl_hal_stop_leave(ctx, bl_hal_obj, bl_hal_tid, rc)@SEMI@
    return rc@SEMI@"
        "    uint64_t data3   = LV2_ARG_U64(ctx, 3)@SEMI@
    static int s_send_stack"
        "    uint64_t data3   = LV2_ARG_U64(ctx, 3)@SEMI@
    bl_hal_note_send(ctx, port_id)@SEMI@
    static int s_send_stack"
    DEPENDS "${CMAKE_CURRENT_SOURCE_DIR}/src/compat/bl_hal_stop.inc")

# Log volume: the per-task SPU workload prints (~470K lines per 1200 s run) only with
# PS3_VERBOSE. All guest threads print through one FILE lock (see ps3_log.h).
bl_patch_upstream(runtime/spu/spu_workload.c
    REPLACE
        "fprintf(stderr, \"[taskset] built SpursTasksetContext image=%d \""
        "if (ps3_log_verbose()) fprintf(stderr, \"[taskset] built SpursTasksetContext image=%d \""
        "fprintf(stderr, \"[spu_workload] async image=%d RETURNED rc=%d \""
        "if (ps3_log_verbose()) fprintf(stderr, \"[spu_workload] async image=%d RETURNED rc=%d \""
        # (the fprintf spans a CRLF line break, so gate the format string instead)
        "\"[spu_workload] dispatch HIT (async) fp="
        "ps3_log_verbose() ? \"[spu_workload] dispatch HIT (async) fp="
        "-> spawning thread\\n\","
        "-> spawning thread\\n\" : \"\",")

# SPURS kernel services from INTERPRETED policy-module code: the JobQueue module runs its
# second half (DMA'd to LS 0x4A00) in the SPU interpreter, and its bisl to selectWorkload
# (0x9D0) executed empty LS instead of the kernel service, so every run ended in a
# branch-to-0 at 0x9D4 and the module never ran a job.
bl_patch_upstream(runtime/spu/spu_interp.c
    REPLACE
        "#include \"spu_interp_tables.inc\""
        "#include \"spu_interp_tables.inc\"
_Thread_local int bl_svc_from_interp@SEMI@ /* Project Blacklist: kernel service reached from interpreted code */"
        "if (ctx->pc == 0xA70u) {"
        "/* Project Blacklist: SPURS kernel services (exitToKernel 0x9C0, selectWorkload 0x9D0) are
         * intercepted by the resolver only@SEMI@ hand them back instead of interpreting empty LS. */
        if (ctx->policy_mode && (ctx->pc == 0x9C0u || ctx->pc == 0x9D0u)) {
            bl_svc_from_interp = 1@SEMI@
            g_spu_interp_steps = steps@SEMI@ g_spu_interp_last_pc = ctx->pc@SEMI@ return ctx->pc@SEMI@
        }
        if (ctx->pc == 0xA70u) {")
# A selectWorkload call from INTERPRETED code (bl_svc_from_interp, set above) must
# resume interpreting at its return address: the interpreter has already returned,
# so the plain "pc = link" ended the whole policy-module run there (pc 0x5F54) and
# the next run restarted at 0xA00 -- the JobQueue module spun poll -> fetch -> poll
# and never fetched a job.
bl_patch_upstream(runtime/spu/spu_channels.c
    REPLACE
        # BLACKLIST_PUTLLC_BACKOFF (src/compat/bl_lockline_stats.inc), A/B only.
        "        spu_lockline_unlock()@SEMI@
        if (ctx->atomic_stat == 0) {
            spu_taskset_line_committed(ea & ~127u)@SEMI@"
        "        spu_lockline_unlock()@SEMI@
        { extern int bl_putllc_backoff_n@SEMI@ if (ctx->atomic_stat != 0 && __builtin_expect(bl_putllc_backoff_n, 0)) { extern void bl_putllc_backoff(void)@SEMI@ bl_putllc_backoff()@SEMI@ } } /* Project Blacklist */
        if (ctx->atomic_stat == 0) {
            spu_taskset_line_committed(ea & ~127u)@SEMI@"
        # BLACKLIST_LOCKLINE_STATS: PUTLLC commits per line (src/compat/bl_lockline_stats.inc).
        "        spu_lockline_lock()@SEMI@
        if (ctx->resv_valid && ctx->resv_ea == ea &&"
        "        spu_lockline_lock()@SEMI@
        { extern int bl_lls_active@SEMI@ /* Project Blacklist: BLACKLIST_LOCKLINE_STATS only */
          if (__builtin_expect(bl_lls_active, 0)) {
              extern void bl_lls_note_putllc(uint32_t, int, const uint8_t*, const uint8_t*, uint32_t, int)@SEMI@
              extern void bl_lls_diff_putllc(uint32_t, const uint8_t*, const uint8_t*, uint32_t, int)@SEMI@
              const int bl_ok = ctx->resv_valid && ctx->resv_ea == ea@SEMI@
              bl_lls_note_putllc(ea, bl_ok, (const uint8_t*)mem, (const uint8_t*)ls, (uint32_t)ctx->pc, ctx->image_id)@SEMI@
              if (bl_ok) bl_lls_diff_putllc(ea, (const uint8_t*)mem, (const uint8_t*)ls, (uint32_t)ctx->pc, ctx->image_id)@SEMI@
          } }
        if (ctx->resv_valid && ctx->resv_ea == ea &&"
        "        extern SPU_THREAD_LOCAL volatile unsigned g_spurs_pm_polls, g_spurs_pm_exited@SEMI@"
        "        extern SPU_THREAD_LOCAL volatile unsigned g_spurs_pm_polls, g_spurs_pm_exited@SEMI@
        extern _Thread_local int bl_svc_from_interp@SEMI@ const int bl_fi = bl_svc_from_interp@SEMI@ bl_svc_from_interp = 0@SEMI@ /* Project Blacklist */"
        "              if (sp) memcpy(ctx->ls + 0x100, vm_base + sp, 0x80)@SEMI@ }"
        "              if (sp) memcpy(ctx->ls + 0x100, vm_base + sp, 0x80)@SEMI@ }
            { extern void bl_pm_lsdump(const spu_context*, unsigned)@SEMI@ bl_pm_lsdump(ctx, n)@SEMI@ } /* Project Blacklist diag */
            ctx->pc = ctx->gpr[0]._u32[0] & SPU_LS_MASK@SEMI@ /* Project Blacklist: resume the interpreter */
            if (bl_fi && !spu_lifted_lookup(ctx, ctx->pc) && spu_smc_microstep(ctx)) return@SEMI@"
        "            spu_lifted_lookup(ctx, ctx->pc)) {"
        "            (spu_lifted_lookup(ctx, ctx->pc) || (ctx->policy_mode &&
             ((ctx->pc & SPU_LS_MASK) == SPURS_PM_EXIT_TO_KERNEL_LS ||
              (ctx->pc & SPU_LS_MASK) == SPURS_PM_SELECT_WORKLOAD_LS)))) { /* Project Blacklist */"
        # FIFO-PUT diag (src/compat/bl_fifoput_diag.inc): BLACKLIST_DIAG_FIFOPUT=1 counts draw methods the SPU PUTs into the FIFO.
        "void spu_mfc_release(spu_context* ctx)"
        "#include \"${CMAKE_CURRENT_SOURCE_DIR}/src/compat/bl_fifoput_diag.inc\"
void spu_mfc_release(spu_context* ctx)"
        "        mfc_channel_write(mfc_for(ctx), ctx, channel, v)@SEMI@"
        "        if (channel == MFC_Cmd) bl_fifoput_note(ctx, v)@SEMI@ /* Project Blacklist diag */
        mfc_channel_write(mfc_for(ctx), ctx, channel, v)@SEMI@"
        # Verified overlay matched by content signature (scripts/lift_spujob.py OVERLAY_FILES):
        # task code streamed from a heap buffer whose EA changes between runs (the MultiStream
        # MP3 decoder of task image 380561317 GETs into LS 0x9E00).
        "void spu_overlay_register_sig(const uint8_t sig[16], int image_id)"
        "/* Project Blacklist: spu_overlay_register_verified_region keyed by the first 16 bytes
 * of a >= 512-byte GET into load_lsa instead of by source EA. */
int spu_overlay_register_verified_sig(const uint8_t sig[16], uint32_t load_lsa,
    uint32_t span, int image_id, const spu_overlay_code_segment* code, unsigned count)
{
    if (!spu_overlay_register_verified_region(0u, load_lsa, span, image_id, code, count)) return 0@SEMI@
    spu_ovl_src* o = &s_ovl_src[s_ovl_src_count - 1]@SEMI@
    memcpy(o->sig, sig, 16)@SEMI@
    o->has_sig = 1@SEMI@
    atomic_store_explicit(&s_ovl_has_sig, 1, memory_order_release)@SEMI@
    return 1@SEMI@
}
void spu_overlay_register_sig(const uint8_t sig[16], int image_id)"
    DEPENDS "${CMAKE_CURRENT_SOURCE_DIR}/src/compat/bl_fifoput_diag.inc")

# Diagnostics: BLACKLIST_LOCKLINE_STATS=<s> prints spu_lockline_lock contention and hold
# time per call site every <s> seconds (src/compat/bl_lockline_stats.inc). Off = upstream lock.
bl_patch_upstream(runtime/spu/spu_coherency.c
    REPLACE
        "void spu_lockline_lock(void)
{
    static int s_sleep = -1@SEMI@"
        "static void bl_lockline_lock_upstream(void)   /* Project Blacklist: wrapped below */
{
    static int s_sleep = -1@SEMI@"
        "void spu_lockline_unlock(void) { _InterlockedExchange(&g_lockline, 0)@SEMI@ }"
        "#include <string.h>
#include \"${CMAKE_CURRENT_SOURCE_DIR}/src/compat/bl_lockline_stats.inc\""
    DEPENDS "${CMAKE_CURRENT_SOURCE_DIR}/src/compat/bl_lockline_stats.inc")

# Diagnostics: BLACKLIST_DIAG_JOBSIZE=<bytes> dumps a job's LS layout + descriptor (src/compat/job_diag.c).
bl_patch_upstream(runtime/spu/spurs_job.c
    REPLACE
        "    if (!entry || !job_ea) return -1@SEMI@"
        "    if (!entry || !job_ea) return -1@SEMI@
    { extern void bl_job_prof_mark(int)@SEMI@ bl_job_prof_mark(0)@SEMI@ } /* Project Blacklist: BLACKLIST_JOBPROF */"
        "    spu_run_with_halt(entry, &ctx)@SEMI@"
        "    { extern void bl_job_prof_mark(int)@SEMI@ bl_job_prof_mark(1)@SEMI@ } /* Project Blacklist */
    spu_run_with_halt(entry, &ctx)@SEMI@
    { extern void bl_job_prof_mark(int)@SEMI@ bl_job_prof_mark(2)@SEMI@ } /* Project Blacklist */"
        "    uint32_t size_out = g32(job_ea + JH_SIZE_OUT)@SEMI@"
        "    uint32_t size_out = g32(job_ea + JH_SIZE_OUT)@SEMI@
    /* Project Blacklist: CELL_SPURS_JOB_TYPE_MEMORY_CHECK (jobType byte 0x02). The JOBCRT
     * (Ver14) subtracts 16 from sizeInOrInOut and sizeOut in its LS copy of the descriptor
     * (constant {0,-16,-16,0} at LS 0x36C0 of JobExtrudeAndCull) and writes a DEADBEEF guard
     * at buffer + size. So the job manager hands it sizes +16 and room for the guard. Without
     * that the guard landed on the last 16 bytes of the inputs (Edge assert line 480, no
     * completion word, render thread stuck after the prologue cinematic). */
    const uint32_t bl_memchk = (g32(job_ea + JH_JOB_TYPE) >> 24) & 2u@SEMI@
    if (bl_memchk) { if (size_io) size_io += 16u@SEMI@ if (size_out) size_out += 16u@SEMI@ }"
        "    memcpy(ls + desc_ls, vm_base + job_ea, dsz)@SEMI@"
        "    memcpy(ls + desc_ls, vm_base + job_ea, dsz)@SEMI@
    if (bl_memchk) { ls32(ls, desc_ls + JH_SIZE_IN_OR_INOUT, size_io)@SEMI@ ls32(ls, desc_ls + JH_SIZE_OUT, size_out)@SEMI@ } /* Project Blacklist */"
        "    /* SPURS_JOB_DESCDUMP=1: hexdump the guest job descriptor."
        "    { extern void bl_job_diag(uint32_t, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t)@SEMI@
      bl_job_diag(job_ea, size_bin, dsz, io_ls, out_ls, s_ls, stack_top, n_dma, n_cache)@SEMI@ } /* Project Blacklist */
    /* SPURS_JOB_DESCDUMP=1: hexdump the guest job descriptor."
        "    memcpy(s_job_ls, ctx.ls, SPU_LS_SIZE)@SEMI@   /* keep the store readable */"
        "    /* Project Blacklist: the copy is only read by the SPU printf service (lv2_register.c,
     * spurs_job_ls_for_handle), which follows a pointer the job posted to its outbound
     * mailbox. 256 KB per job at ~6,300 jobs/s, so copy only when a mailbox was posted
     * (BLACKLIST_JOB_LS_COPY=1: always, the old behaviour). */
    { static int bl_lsc = -1@SEMI@ if (bl_lsc < 0) bl_lsc = ps3_env_once(\"BLACKLIST_JOB_LS_COPY\") ? 1 : 0@SEMI@
      if (bl_lsc || spu_channel_has_data(&ctx.ch_out_mbox) || spu_channel_has_data(&ctx.ch_out_intr_mbox))
    memcpy(s_job_ls, ctx.ls, SPU_LS_SIZE)@SEMI@ }  /* keep the store readable */
    { extern void bl_job_post(const spu_context*, uint32_t)@SEMI@ bl_job_post(&ctx, size_bin)@SEMI@ } /* Project Blacklist */"
        "    uint8_t* ls = (uint8_t*)calloc(1, SPU_LS_SIZE)@SEMI@"
        "    /* Project Blacklist: one reusable SPU context per host thread. The job's local store
     * is built straight into it. Was: calloc 256 KB + zeroed stack context + 256 KB copy +
     * free, per job (~6,300 jobs/s on the jc 0 chain, fb_run152/156). A nested job on the
     * same thread (never seen) gets its own heap context. */
    static _Thread_local spu_context* bl_tctx@SEMI@ static _Thread_local int bl_depth@SEMI@
    spu_context* bl_cp = bl_depth ? (spu_context*)malloc(sizeof(spu_context))
                                  : (bl_tctx ? bl_tctx : (bl_tctx = (spu_context*)malloc(sizeof(spu_context))))@SEMI@
    if (!bl_cp) return -1@SEMI@
    bl_depth++@SEMI@
    spu_context_init(bl_cp, 0)@SEMI@
    uint8_t* ls = bl_cp->ls@SEMI@"
        "    spu_context ctx@SEMI@
    spu_context_init(&ctx, 0)@SEMI@"
        "#define ctx (*bl_cp)   /* Project Blacklist: the per-thread context above */"
        "    memcpy(ctx.ls, ls, SPU_LS_SIZE)@SEMI@"
        "    /* Project Blacklist: ls already is ctx.ls */"
        "    free(ls)@SEMI@
    return 0@SEMI@
}"
        "    bl_depth--@SEMI@ if (bl_cp != bl_tctx) free(bl_cp)@SEMI@  /* Project Blacklist */
    return 0@SEMI@
}
#undef ctx"
        "    ctx.gpr[1]._u32[1] = (sp > stk_base) ? (sp - stk_base) : 0u@SEMI@"
        "    /* Project Blacklist: the JOBCRT writes DEADBEEF stack guards in the 32 bytes BELOW
     * sp - word1. With word1 = sp - stk_base they overwrote the end of the buffer under
     * the stack (JobExtrudeAndCull's input list -> Edge assert line 480 -> no completion
     * -> render thread stalls). Keep 64 bytes of the stack region for them. */
    ctx.gpr[1]._u32[1] = (sp > stk_base + 64u) ? (sp - stk_base - 64u) : 0u@SEMI@")

# SPU programs lifted by scripts/lift_spu.py into src/gen/spu (upstream
# build_spu_workloads.py; sources.cmake lists the registered images and the
# fingerprint table, which self-registers from a constructor).
set(SPU_SOURCES "")
set(SPU_GEN_LIST "${CMAKE_CURRENT_SOURCE_DIR}/src/gen/spu/sources.cmake")
if(EXISTS "${SPU_GEN_LIST}")
    include("${SPU_GEN_LIST}")
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${SPU_GEN_LIST}")
    list(APPEND SPU_SOURCES ${SPU_GENERATED_SOURCES} "${PS3RECOMP_DIR}/runtime/spu/spu_dispatch_mt.c")
    list(LENGTH SPU_GENERATED_SOURCES SPU_N)
    message(STATUS "Blacklist: ${SPU_N} SPU source(s) from src/gen/spu")
endif()

# Raw SPURS job binaries lifted by scripts/lift_spujob.py into src/gen/spujob.
set(SPUJOB_GEN_LIST "${CMAKE_CURRENT_SOURCE_DIR}/src/gen/spujob/sources.cmake")
if(EXISTS "${SPUJOB_GEN_LIST}")
    include("${SPUJOB_GEN_LIST}")
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${SPUJOB_GEN_LIST}")
    list(APPEND SPU_SOURCES ${SPUJOB_GENERATED_SOURCES})
    list(LENGTH SPUJOB_GENERATED_SOURCES SPUJOB_N)
    message(STATUS "Blacklist: ${SPUJOB_N} SPU job source(s) from src/gen/spujob")
endif()

set(PS3RECOMP_SCAFFOLD
    "${PS3RECOMP_DIR}/runtime/ppu/ppu_loader.cpp"
    "${PS3RECOMP_DIR}/runtime/ppu/ppu_hle.cpp"
    "${PS3RECOMP_DIR}/runtime/ppu/ppu_fs.cpp"
    "${PS3RECOMP_DIR}/runtime/ppu/ppu_sysprx.cpp")

# Real-PRX (LLE) imports: upstream's REENTRY_ISO runs the PRX function 0x1000 below
# the caller's r1 and assumes every argument is in a register. Functions with more
# than 8 arguments read the rest from the caller's parameter save area (r1+0x70..),
# so they got stale stack: _cellSpursCreateJobQueueWithJobDescriptorPool read its
# 9th argument as 0x001C0660 and failed with CELL_SPURS_JOB_ERROR_ALIGN, no job
# queue was ever created, and the first level load hung on "LOADING DATA".
# Copy the parameter save area (0x30..0x200) into the shifted frame.
bl_patch_upstream(runtime/ppu/ppu_hle.cpp
    REPLACE
        "ctx->gpr[1]=(ctx->gpr[1]-0x1000)&~0xFull@SEMI@"
        "ctx->gpr[1]=(ctx->gpr[1]-0x1000)&~0xFull@SEMI@ { extern uint8_t* vm_base@SEMI@ __builtin_memcpy(vm_base + (uint32_t)ctx->gpr[1] + 0x30, vm_base + (uint32_t)_sr1 + 0x30, 0x1D0)@SEMI@ } /* Project Blacklist: stack args */")

# Sampling profiler (src/compat/profiler.cpp, BLACKLIST_PROF): read access to the
# registered guest thread contexts.
bl_patch_upstream(runtime/ppu/ppu_loader.cpp
    REPLACE
        "extern \"C\" void ppu_report_guest_lrs(void)"
        "extern \"C\" long bl_ppu_contexts(ppu_context*** out)   /* Project Blacklist: profiler */
{
    *out = g_resv_ctxs@SEMI@
    return __atomic_load_n(&g_resv_ctx_n, __ATOMIC_ACQUIRE)@SEMI@
}
extern \"C\" void ppu_report_guest_lrs(void)")

# Diagnostics for the early lwmutex deadlock (fb_run45): a thread that blocks in
# sys_lwmutex_lock records the lwmutex in bl_lwm_wait[tid] (src/compat/watchdog.cpp)
# while it waits, so BLACKLIST_WATCHDOG can print the guest owner and recursion count.
bl_patch_upstream(runtime/ppu/ppu_sysprx.cpp
    REPLACE
        "static void sys_lwmutex_lock(ppu_context* ctx)"
        "extern \"C\" volatile uint32_t bl_lwm_wait[64]@SEMI@  /* Project Blacklist: watchdog diag */
static int bl_lwm_acquire(struct LwmSlot* sl, uint64_t timeout_us, uint64_t tid, uint32_t lwm)
{
    bl_lwm_wait[tid & 63] = lwm@SEMI@
    const int r = lwm_acquire(sl, timeout_us)@SEMI@
    bl_lwm_wait[tid & 63] = 0@SEMI@
    return r@SEMI@
}
static void sys_lwmutex_lock(ppu_context* ctx)"
        "if (!lwm_acquire(sl0, timeout_us))"
        "if (!bl_lwm_acquire(sl0, timeout_us, ctx->thread_id, lwm))")

# cellFsAio completion (src/compat/aio_defer.cpp): upstream fires the completion callback inside
# cellFsAioRead, before the caller arms its done-event; Blacklist's streamer (Gear::AsynchDevice) then
# overwrote "done" with 0 and no streamed level sector ever arrived. Callbacks now run on a worker thread
# after the submit returns (BLACKLIST_AIO_SYNC=1 = upstream behaviour).
bl_patch_upstream(runtime/ppu/ppu_fs.cpp
    REPLACE
        "static void fs_aio_submit(ppu_context* ctx, bool write)"
        "extern \"C\" void bl_aio_complete(uint32_t cb_opd, uint64_t aio, uint64_t err, uint64_t id, uint64_t n)@SEMI@  /* Project Blacklist */
static void fs_aio_submit(ppu_context* ctx, bool write)"
        "    if (cb_opd) ps3_invoke_guest(cb_opd, aio, (uint64_t)(int64_t)err,
                                 (uint64_t)(int64_t)id, (uint64_t)n, 0, 0, 0, 0)@SEMI@"
        "    if (cb_opd) bl_aio_complete(cb_opd, aio, (uint64_t)(int64_t)err,
                                 (uint64_t)(int64_t)id, (uint64_t)n)@SEMI@  /* Project Blacklist: deferred */"
    DEPENDS "${COMPAT_DIR}/aio_defer.cpp")

file(GLOB COMPAT_SOURCES CONFIGURE_DEPENDS "${COMPAT_DIR}/*.cpp" "${COMPAT_DIR}/*.c")

# Read-only disc mounts and the EDAT cache location (src/compat/fs_guard.cpp,
# edat_cache.cpp): force-include a renaming header into the two upstream files
# that need it, without editing upstream.
set(FS_INJECT_SOURCES
    "${PS3RECOMP_DIR}/runtime/ppu/ppu_fs.cpp"
    "${PS3RECOMP_DIR}/runtime/syscalls/sys_fs.c")
if(MSVC)
    set(FS_INJECT_FLAG "/FI${COMPAT_DIR}/fs_guard_inject.h")
else()
    set(FS_INJECT_FLAG "-include;${COMPAT_DIR}/fs_guard_inject.h")
endif()
set_source_files_properties("${PS3RECOMP_DIR}/runtime/ppu/ppu_fs.cpp" PROPERTIES
    COMPILE_OPTIONS "${FS_INJECT_FLAG}")
# ppu_fs.cpp is built from a patched copy (aio_defer above): it needs the same force-include.
set_source_files_properties("${CMAKE_BINARY_DIR}/patched/ppu_fs.cpp" PROPERTIES
    COMPILE_OPTIONS "${FS_INJECT_FLAG}")
# sys_fs.c is built inside the runtime library's directory scope.
set_source_files_properties("${PS3RECOMP_DIR}/runtime/syscalls/sys_fs.c"
    TARGET_DIRECTORY ps3recomp_runtime PROPERTIES COMPILE_OPTIONS "${FS_INJECT_FLAG}")
# BL_PERF_PROFILE=ON: build the live-draw renderer with YZ_PERF_PROFILE, which prints a "[rsx-perf]" line every
# 64th frame and on slow frames (time split: decompile / shader compile / PSO / flush / fence / draw CPU, flush
# reasons, texture uploads). For the fps work; default OFF.
option(BL_PERF_PROFILE "live-draw [rsx-perf] profiling (YZ_PERF_PROFILE)" OFF)
if(BL_PERF_PROFILE)
    set_source_files_properties("${CMAKE_BINARY_DIR}/patched/rsx_live_draw.c"
        TARGET_DIRECTORY ps3recomp_runtime PROPERTIES COMPILE_DEFINITIONS "YZ_PERF_PROFILE=1")
    set(BL_PERF_STUBS "${CMAKE_CURRENT_SOURCE_DIR}/src/compat/live_draw/bl_perf_stubs.c")
else()
    set(BL_PERF_STUBS "")
endif()

# Firmware modules lifted by scripts/lift_prx.py (src/gen/prx/<name>/): each folder's
# lifted TUs include their own <name>_recomp.h, so the include path is per source.
set(PRX_SOURCES "")
set(PRX_DEFINES "")
file(GLOB PRX_MODULE_DIRS LIST_DIRECTORIES true "${CMAKE_CURRENT_SOURCE_DIR}/src/gen/prx/*")
foreach(dir IN LISTS PRX_MODULE_DIRS)
    if(IS_DIRECTORY "${dir}")
        get_filename_component(mod "${dir}" NAME)
        file(GLOB mod_src CONFIGURE_DEPENDS "${dir}/*.cpp")
        set_source_files_properties(${mod_src} PROPERTIES INCLUDE_DIRECTORIES "${dir};${PS3RECOMP_DIR}/runtime")
        list(APPEND PRX_SOURCES ${mod_src})
        string(TOUPPER "${mod}" MOD_UPPER)
        list(APPEND PRX_DEFINES "BLACKLIST_PRX_${MOD_UPPER}")
        message(STATUS "Blacklist: firmware module ${mod} (LLE)")
    endif()
endforeach()

add_executable(ProjectBlacklist
    ${COMPAT_SOURCES}
    ${BL_PERF_STUBS}
    ${PS3RECOMP_SCAFFOLD}
    ${RECOMP_SOURCES}
    ${PRX_SOURCES}
    ${SPU_SOURCES})
target_compile_definitions(ProjectBlacklist PRIVATE ${PRX_DEFINES})

target_include_directories(ProjectBlacklist PRIVATE
    "${RECOMP_DIR}"
    "${COMPAT_DIR}"
    "${PS3RECOMP_DIR}/include"
    "${PS3RECOMP_DIR}/runtime/ppu"
    "${PS3RECOMP_DIR}/runtime/spu"
    "${PS3RECOMP_DIR}/runtime/memory"
    "${PS3RECOMP_DIR}/runtime/syscalls"
    "${PS3RECOMP_DIR}/runtime/platform"
    "${PS3RECOMP_DIR}/libs/video")
target_link_libraries(ProjectBlacklist PRIVATE ps3recomp_runtime)
set_target_properties(ProjectBlacklist PROPERTIES LINKER_LANGUAGE CXX)
if(WIN32)
    target_link_libraries(ProjectBlacklist PRIVATE dbghelp user32 gdi32 winmm psapi)
    # BL_PERF_PROFILE: a linker map for scripts/hostprof_sym.py (BLACKLIST_HOSTPROF samples -> functions).
    if(BL_PERF_PROFILE)
        target_link_options(ProjectBlacklist PRIVATE "/MAP:${CMAKE_BINARY_DIR}/ProjectBlacklist.map")
    endif()
    # BL_LINE_PROFILE (default OFF): CodeView line info for the patched live-draw renderer + a PDB, so
    # `scripts/hostprof_sym.py --lines` can turn BLACKLIST_HOSTPROF samples into source lines.
    option(BL_LINE_PROFILE "line info for rsx_live_draw.c + PDB (host profiler line view)" OFF)
    if(BL_LINE_PROFILE)
        set_property(SOURCE "${CMAKE_BINARY_DIR}/patched/rsx_live_draw.c"
                     DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}" "${PS3RECOMP_DIR}"
                     APPEND PROPERTY COMPILE_OPTIONS "/Z7")
        target_link_options(ProjectBlacklist PRIVATE "/DEBUG:FULL" "/OPT:REF" "/OPT:ICF")
    endif()
endif()

if(BLACKLIST_RSX STREQUAL "null")
    target_compile_definitions(ProjectBlacklist PRIVATE BLACKLIST_RSX_NULL)
elseif(BLACKLIST_RSX STREQUAL "vulkan")
    target_compile_definitions(ProjectBlacklist PRIVATE BLACKLIST_RSX_VULKAN)
endif()
target_compile_definitions(ProjectBlacklist PRIVATE _CRT_SECURE_NO_WARNINGS)

# clang-cl spells GCC-style flags as /clang:<flag>.
if(MSVC)
    set(CL "/clang:")
else()
    set(CL "")
endif()

# Whole target: PPC arithmetic is written as signed C arithmetic and must wrap;
# guest memory is accessed through differently typed pointers.
target_compile_options(ProjectBlacklist PRIVATE
    ${CL}-fwrapv ${CL}-fno-strict-aliasing ${CL}-ffp-contract=off)

# CPU baseline for the game and the runtime. Upstream already adds -msse4.1
# (PUBLIC on ps3recomp_runtime). The SPU helpers (spu_helpers.h) also have AVX2
# paths: SPU single-precision add/mul/fma done as one f64x4 step instead of two
# f64x2 halves, and wider shufb/compare forms. The Edge geometry SPU job is
# float-heavy and is most of the "spurs jc 0" thread.
# AVX2_SPU (default): AVX2 for the lifted SPU sources and ps3recomp_runtime only.
#   fb_run168/169: 16.7 / 16.6 fps vs 14.8-15.1 (SSE4.1), p50 51.5 vs ~58 ms.
# AVX2: also the PPU code and src/compat. fb_run165/166: 16.0 / 16.2, no better.
# The SPU float helpers are bit-identical under AVX2 (upstream test_spu_float_exact
# and _vector_scalar built with -mavx2: 0 mismatches). Needs Intel Haswell (2013) /
# AMD Excavator (2015) or newer. -ffp-contract=off keeps FMA out of float maths.
# NONE = upstream's SSE4.1 only.
set(BL_CPU_ARCH "AVX2_SPU" CACHE STRING "CPU baseline: AVX2_SPU, AVX2, SSE4.2 or NONE")
if(BL_CPU_ARCH STREQUAL "AVX2_SPU")
    target_compile_options(ps3recomp_runtime PRIVATE ${CL}-mavx2)
    set(BL_SPU_ARCH_FLAG "${CL}-mavx2")
elseif(BL_CPU_ARCH STREQUAL "AVX2")
    target_compile_options(ProjectBlacklist PRIVATE ${CL}-mavx2)
    target_compile_options(ps3recomp_runtime PRIVATE ${CL}-mavx2)
elseif(BL_CPU_ARCH STREQUAL "SSE4.2")
    target_compile_options(ProjectBlacklist PRIVATE ${CL}-msse4.2)
    target_compile_options(ps3recomp_runtime PRIVATE ${CL}-msse4.2)
endif()
if(MSVC)
    target_compile_options(ProjectBlacklist PRIVATE /W3 /Zc:__cplusplus)
endif()

# src/gen: O2 for speed, line tables only (small objects, quick links, usable
# stack traces), warnings off (generated), /bigobj (65k-section limit).
set(GEN_FLAGS "${CL}-O2;${CL}-gline-tables-only")
if(MSVC)
    list(APPEND GEN_FLAGS /w /bigobj)
else()
    list(APPEND GEN_FLAGS -w)
endif()
set_source_files_properties(${RECOMP_SOURCES} ${PRX_SOURCES} PROPERTIES COMPILE_OPTIONS "${GEN_FLAGS}")
if(SPU_SOURCES)
    set_source_files_properties(${SPU_SOURCES} PROPERTIES
        INCLUDE_DIRECTORIES "${PS3RECOMP_DIR}/runtime/spu"
        COMPILE_DEFINITIONS SPU_USE_DISPATCH_MT
        COMPILE_OPTIONS "${CL}-O2;${BL_SPU_ARCH_FLAG}")
endif()

# Big lifted TUs need several GB each at O2: cap parallel compiles of them.
set(BLACKLIST_GEN_JOBS 12 CACHE STRING "Parallel compiles of lifted sources")
set_property(GLOBAL APPEND PROPERTY JOB_POOLS gen_pool=${BLACKLIST_GEN_JOBS})
set_source_files_properties(${RECOMP_SOURCES} PROPERTIES JOB_POOL_COMPILE gen_pool)

include("${CMAKE_CURRENT_SOURCE_DIR}/cmake/PortExtensions.cmake")
port_apply_extensions(ProjectBlacklist)

install(TARGETS ProjectBlacklist RUNTIME DESTINATION bin)
