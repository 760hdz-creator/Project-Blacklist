/* Project Blacklist: built only with BL_PERF_PROFILE=ON (CMakeLists). rsx_live_draw.c's YZ_PERF_PROFILE path calls
 * an SPU frame profiler that upstream ps3recomp does not ship; these no-ops let the [rsx-perf] renderer profile link. */
#include <stdint.h>
void spu_perf_window_begin(uint32_t guest_frame) { (void)guest_frame; }
void spu_perf_window_dump(uint32_t guest_frame) { (void)guest_frame; }
void spu_perf_frame_sample_record(uint32_t guest_frame) { (void)guest_frame; }
void spu_perf_frame_sample_dump(uint32_t guest_start, uint32_t guest_end) { (void)guest_start; (void)guest_end; }
