/*
 * Read-only disc mounts.
 *
 * On a PS3, /dev_bdvd (the disc) and /app_home are read-only: creating, writing,
 * truncating, deleting or changing anything there fails with CELL_EROFS. The
 * runtime maps them onto the user's dump folder and would let those writes
 * through, so the game could change the dump (it probes /dev_bdvd/.../tst.tmp at
 * boot). This guard sits in front of upstream's cellFs handlers and answers
 * CELL_EROFS for every write-type call on those mounts. Everything else passes
 * through unchanged.
 *
 * Hook: fs_guard_inject.h renames ppu_fs.cpp's ps3_hle_register_ctx to
 * bl_fs_register_ctx below. Guarded handlers are wrapped, others are registered
 * as they are. The start hook fails the run if the guard did not install.
 *
 * Not covered: cellFsRename is served by the generic HLE table (libs/filesystem),
 * not ppu_fs, so it is not wrapped here.
 */
#include "ppu_recomp.h"
#include "port_extension.h"
#include "ps3emu/error_codes.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <initializer_list>

extern "C" uint8_t* vm_base;
extern "C" void ps3_hle_register_ctx(uint32_t nid, const char* name, void (*fn)(ppu_context*));

typedef void (*ctx_fn)(ppu_context*);

#define CELL_FS_O_ACCMODE 0x3
#define CELL_FS_O_CREAT   0x40
#define CELL_FS_O_TRUNC   0x200
#define CELL_FS_O_APPEND  0x400

/* Write-type handlers taking the guest path in r3. Open is special-cased on its flags. */
static const char* const kGuarded[] = {
    "cellFsOpen", "cellFsMkdir", "cellFsRmdir", "cellFsUnlink", "cellFsChmod", "cellFsUtime",
};
enum { kGuardedCount = sizeof kGuarded / sizeof kGuarded[0] };

static ctx_fn s_orig[kGuardedCount];
static int s_installed = 0;
static unsigned s_rejects = 0;

static bool on_disc_mount(uint32_t ea)
{
    if (!ea || !vm_base) return false;
    char p[16] = {};
    for (int i = 0; i < 15; i++) { p[i] = (char)vm_base[ea + i]; if (!p[i]) break; }
    for (const char* m : { "/dev_bdvd", "/app_home" }) {
        size_t n = strlen(m);
        if (strncmp(p, m, n) == 0 && (p[n] == '\0' || p[n] == '/')) return true;
    }
    return false;
}

template <int I> static void guarded(ppu_context* ctx)
{
    const uint32_t path = (uint32_t)ctx->gpr[3];
    bool write = true;
    if (I == 0) {   /* cellFsOpen(path, flags, fd*, arg, size) */
        const uint32_t flags = (uint32_t)ctx->gpr[4];
        write = (flags & CELL_FS_O_ACCMODE) != 0 ||
                (flags & (CELL_FS_O_CREAT | CELL_FS_O_TRUNC | CELL_FS_O_APPEND)) != 0;
    }
    if (write && on_disc_mount(path)) {
        if (s_rejects++ < 32)
            printf("[fs-guard] %s('%s') -> CELL_EROFS (read-only disc mount)\n",
                   kGuarded[I], (const char*)(vm_base + path));
        ctx->gpr[3] = (uint64_t)(int64_t)(int32_t)CELL_EROFS;
        return;
    }
    s_orig[I](ctx);
}

static const ctx_fn kWrappers[kGuardedCount] = {
    guarded<0>, guarded<1>, guarded<2>, guarded<3>, guarded<4>, guarded<5>,
};

extern "C" void bl_fs_register_ctx(uint32_t nid, const char* name, ctx_fn fn)
{
    for (int i = 0; i < kGuardedCount; i++) {
        if (name && strcmp(name, kGuarded[i]) == 0) {
            s_orig[i] = fn;
            s_installed++;
            ps3_hle_register_ctx(nid, name, kWrappers[i]);
            return;
        }
    }
    ps3_hle_register_ctx(nid, name, fn);
}

static void fs_guard_start(const char*)
{
    if (s_installed != kGuardedCount) {
        fprintf(stderr, "[fs-guard] ERROR: %d of %d cellFs handlers wrapped; upstream ppu_fs "
                        "registration changed. Refusing to run with a writable disc mount.\n",
                s_installed, kGuardedCount);
        exit(3);
    }
    printf("[fs-guard] /dev_bdvd and /app_home are read-only (%d handlers wrapped)\n", s_installed);
}

namespace {
struct Register {
    Register()
    {
        static const PortExtensionCallbacks cb = { nullptr, fs_guard_start, nullptr, nullptr };
        port_extension_register(&cb);
    }
} s_register;
}
