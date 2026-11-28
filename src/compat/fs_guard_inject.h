/*
 * Force-included (CMake /FI) into two upstream files only: runtime/ppu/ppu_fs.cpp
 * and runtime/syscalls/sys_fs.c. Upstream source stays unedited.
 *
 * - ps3_hle_register_ctx -> bl_fs_register_ctx: src/compat/fs_guard.cpp sees every
 *   cellFs handler ppu_fs registers and puts a read-only guard in front of the
 *   disc mounts (sys_fs.c registers none, so this is a no-op there).
 * - edat_resolve -> bl_edat_resolve: upstream caches a decrypted EDAT/SDATA as
 *   "<file>.dec" beside the source, which writes into the user's dump.
 *   src/compat/edat_cache.cpp keeps that cache under <userdata>/dev_hdd1/edat_cache.
 */
#pragma once
#include <stddef.h>
#include <stdint.h>

struct ppu_context;
#ifdef __cplusplus
extern "C" {
#endif
void bl_fs_register_ctx(uint32_t nid, const char* name, void (*fn)(struct ppu_context*));
const char* bl_edat_resolve(const char* host_path, char* buf, size_t cap);
#ifdef __cplusplus
}
#endif

#define ps3_hle_register_ctx bl_fs_register_ctx
#define edat_resolve bl_edat_resolve
