# AOT shaders, step 2 (docs/AOT_SHADERS.md): host tool, built on its own so the
# root CMakeLists.txt is untouched.
#
#   cmake -S tools/bl_shader_precompile -B build/tools -G Ninja \
#         -DCMAKE_C_COMPILER=clang-cl -DCMAKE_CXX_COMPILER=clang-cl -DCMAKE_BUILD_TYPE=Release
#   cmake --build build/tools
#
# scripts/build.ps1 is not used: it always configures the game into build/<rsx>.
cmake_minimum_required(VERSION 3.20)
project(bl_shader_precompile C CXX)

set(PS3RECOMP "${CMAKE_CURRENT_LIST_DIR}/../../external/ps3recomp")

# Upstream's decompilers. The fragment one gets the game's fixes the same way the
# root build applies them (src/compat/fp_decompiler/fp_patch.cmake, patched copy in
# <build>/patched/), so AOT HLSL matches the runtime byte for byte.
include("${CMAKE_CURRENT_LIST_DIR}/../../src/compat/fp_decompiler/fp_patch.cmake")
bl_fp_patched_copy(FP_DECOMPILER_SRC "${PS3RECOMP}" "${CMAKE_BINARY_DIR}/patched")
add_executable(bl_shader_precompile
    main.cpp
    "${PS3RECOMP}/libs/video/rsx_vp_decompiler.c"
    "${FP_DECOMPILER_SRC}")
target_include_directories(bl_shader_precompile PRIVATE
    "${PS3RECOMP}/include" "${PS3RECOMP}/libs/video")
target_compile_features(bl_shader_precompile PRIVATE cxx_std_17)
target_compile_definitions(bl_shader_precompile PRIVATE _CRT_SECURE_NO_WARNINGS NOMINMAX)
target_link_libraries(bl_shader_precompile PRIVATE d3dcompiler)
