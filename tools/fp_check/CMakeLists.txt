# Fragment-program correctness checker (tools/fp_check/README.md). Built on its
# own so the root CMakeLists.txt is untouched:
#
#   cmake -S tools/fp_check -B build/fp_check -G Ninja \
#         -DCMAKE_C_COMPILER=clang-cl -DCMAKE_CXX_COMPILER=clang-cl -DCMAKE_BUILD_TYPE=Release
#   cmake --build build/fp_check
cmake_minimum_required(VERSION 3.20)
project(fp_check C CXX)

set(PS3RECOMP "${CMAKE_CURRENT_LIST_DIR}/../../external/ps3recomp")

# Upstream's fragment decompiler, compiled as-is (never edited, never copied).
add_executable(fp_harness
    fp_harness.cpp
    "${PS3RECOMP}/libs/video/rsx_fp_decompiler.c")
target_include_directories(fp_harness PRIVATE
    "${PS3RECOMP}/include" "${PS3RECOMP}/libs/video")
target_compile_features(fp_harness PRIVATE cxx_std_17)
target_compile_definitions(fp_harness PRIVATE _CRT_SECURE_NO_WARNINGS NOMINMAX)
target_link_libraries(fp_harness PRIVATE d3d12 dxgi d3dcompiler)
