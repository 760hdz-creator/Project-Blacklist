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

# SPU: lifted at configure time from the EBOOT's 20 embedded images (Milestone 4).
option(PORT_ENABLE_SPU "Lift and register the EBOOT's embedded SPU images" OFF)
set(PORT_SPU_INPUTS "" CACHE STRING "Decrypted ELFs to scan for SPU images (EBOOT.elf)")
set(SPU_SOURCES "")
if(PORT_ENABLE_SPU AND PORT_SPU_INPUTS)
    include("${PS3RECOMP_DIR}/cmake/PS3RecompSPU.cmake")
    ps3recomp_generate_spu("${CMAKE_CURRENT_BINARY_DIR}/generated_spu" ${PORT_SPU_INPUTS})
    list(APPEND SPU_SOURCES ${SPU_GENERATED_SOURCES} "${PS3RECOMP_DIR}/runtime/spu/spu_dispatch_mt.c")
endif()

set(PS3RECOMP_SCAFFOLD
    "${PS3RECOMP_DIR}/runtime/ppu/ppu_loader.cpp"
    "${PS3RECOMP_DIR}/runtime/ppu/ppu_hle.cpp"
    "${PS3RECOMP_DIR}/runtime/ppu/ppu_fs.cpp"
    "${PS3RECOMP_DIR}/runtime/ppu/ppu_sysprx.cpp")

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
# sys_fs.c is built inside the runtime library's directory scope.
set_source_files_properties("${PS3RECOMP_DIR}/runtime/syscalls/sys_fs.c"
    TARGET_DIRECTORY ps3recomp_runtime PROPERTIES COMPILE_OPTIONS "${FS_INJECT_FLAG}")

add_executable(ProjectBlacklist
    ${COMPAT_SOURCES}
    ${PS3RECOMP_SCAFFOLD}
    ${RECOMP_SOURCES}
    ${SPU_SOURCES})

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
    target_link_libraries(ProjectBlacklist PRIVATE dbghelp user32 gdi32 winmm)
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
set_source_files_properties(${RECOMP_SOURCES} PROPERTIES COMPILE_OPTIONS "${GEN_FLAGS}")
if(SPU_SOURCES)
    set_source_files_properties(${SPU_SOURCES} PROPERTIES
        INCLUDE_DIRECTORIES "${PS3RECOMP_DIR}/runtime/spu"
        COMPILE_DEFINITIONS SPU_USE_DISPATCH_MT
        COMPILE_OPTIONS "${CL}-O2")
endif()

# Big lifted TUs need several GB each at O2: cap parallel compiles of them.
set(BLACKLIST_GEN_JOBS 12 CACHE STRING "Parallel compiles of lifted sources")
set_property(GLOBAL APPEND PROPERTY JOB_POOLS gen_pool=${BLACKLIST_GEN_JOBS})
set_source_files_properties(${RECOMP_SOURCES} PROPERTIES JOB_POOL_COMPILE gen_pool)

include("${CMAKE_CURRENT_SOURCE_DIR}/cmake/PortExtensions.cmake")
port_apply_extensions(ProjectBlacklist)

install(TARGETS ProjectBlacklist RUNTIME DESTINATION bin)
