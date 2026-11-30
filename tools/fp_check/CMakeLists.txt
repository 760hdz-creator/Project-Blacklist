# Fragment-program correctness checker (tools/fp_check/README.md). Built on its
# own so the root CMakeLists.txt is untouched:
#
#   cmake -S tools/fp_check -B build/fp_check -G Ninja \
#         -DCMAKE_C_COMPILER=clang-cl -DCMAKE_CXX_COMPILER=clang-cl -DCMAKE_BUILD_TYPE=Release
#   cmake --build build/fp_check
cmake_minimum_required(VERSION 3.20)
project(fp_check C CXX)

set(PS3RECOMP "${CMAKE_CURRENT_LIST_DIR}/../../external/ps3recomp")

# Upstream's fragment decompiler with the game's fixes applied the same way the
# root build applies them (src/compat/fp_decompiler/fp_patch.cmake, a patched copy
# in build/fp_check/patched/; upstream is never edited). -DBL_FP_UNPATCHED=ON
# builds against upstream as-is (the A/B baseline); BL_FP_FIX=0 at run time also
# turns the fixes off.
include("${CMAKE_CURRENT_LIST_DIR}/../../src/compat/fp_decompiler/fp_patch.cmake")
bl_fp_patched_copy(FP_DECOMPILER_SRC "${PS3RECOMP}" "${CMAKE_BINARY_DIR}/patched")
add_executable(fp_harness
    fp_harness.cpp
    "${FP_DECOMPILER_SRC}")
target_include_directories(fp_harness PRIVATE
    "${PS3RECOMP}/include" "${PS3RECOMP}/libs/video")
target_compile_features(fp_harness PRIVATE cxx_std_17)
target_compile_definitions(fp_harness PRIVATE _CRT_SECURE_NO_WARNINGS NOMINMAX)
target_link_libraries(fp_harness PRIVATE d3d12 dxgi d3dcompiler)
# Traced shaders (BL_FP_TRACE) are long and fxc recurses deeply on them: the
# default 1 MB main-thread stack overflowed (0xC00000FD). 256 MB reserve.
if(MSVC)
    target_link_options(fp_harness PRIVATE "/STACK:268435456")
endif()
