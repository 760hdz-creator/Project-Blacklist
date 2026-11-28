/*
 * Project Blacklist: PS3 virtual paths -> host directories.
 *
 * Runs from the port extension `prepare` slot, before the runtime reads any of
 * these variables (ppu_fs, cellGame, cellSaveData and sys_fs each read them once,
 * on first use). A variable the user already set wins, so every path can be
 * overridden from the environment.
 *
 *   /dev_bdvd/..., /app_home/...  -> <game>/ (the folder holding PS3_GAME), via
 *                                    PS3_VFS_ROOT. The disc tree is never written:
 *                                    every writable mount below points elsewhere.
 *   /dev_hdd0/...                 -> <userdata>/dev_hdd0/ (PS3_HDD0_ROOT), so
 *                                    /dev_hdd0/game/BLUS31025 is writable game data.
 *   saves (cellSaveData)          -> <userdata>/dev_hdd0/home/00000001/savedata
 *                                    (PS3_GAMEDATA_ROOT = <userdata>)
 *   /dev_hdd1/... (cache)         -> <userdata>/dev_hdd1/ (PS3_HDD1_ROOT)
 *   /dev_flash/...                -> <userdata>/dev_flash/ (PS3_DEV_FLASH); empty
 *                                    unless firmware files are put there. Without
 *                                    this the runtime falls back to a fixed path
 *                                    from upstream's own machine.
 *
 * <game>     = three levels above the ELF (<game>/PS3_GAME/USRDIR/EBOOT.elf).
 * <userdata> = "userdata" next to the executable, or $BLACKLIST_USERDATA.
 */
#include "port_extension.h"

#include <filesystem>
#include <stdio.h>
#include <stdlib.h>
#include <string>

#ifdef _WIN32
#include <windows.h>
#endif

namespace fs = std::filesystem;

static const char* kTitleId = "BLUS31025";
static std::string s_sfo;   /* <game>/PS3_GAME/PARAM.SFO, for the start hook */

extern "C" void cellGame_init_from_paramsfo(const char* sfo_path);

static fs::path exe_dir()
{
#ifdef _WIN32
    wchar_t buf[MAX_PATH];
    DWORD n = GetModuleFileNameW(nullptr, buf, MAX_PATH);
    if (n && n < MAX_PATH) return fs::path(buf).parent_path();
#endif
    return fs::current_path();
}

static void set_default(const char* name, const fs::path& value)
{
    const char* cur = getenv(name);
    if (cur && *cur) {
        printf("[paths] %s=%s (from environment)\n", name, cur);
        return;
    }
    std::string v = value.generic_string();   /* forward slashes, as the runtime joins with '/' */
#ifdef _WIN32
    _putenv_s(name, v.c_str());
#else
    setenv(name, v.c_str(), 0);
#endif
    printf("[paths] %s=%s\n", name, v.c_str());
}

static void blacklist_prepare(const char* elf)
{
    std::error_code ec;
    fs::path game = fs::absolute(fs::path(elf), ec).parent_path().parent_path().parent_path();
    if (!fs::exists(game / "PS3_GAME" / "PARAM.SFO", ec))
        fprintf(stderr, "[paths] WARNING: %s has no PS3_GAME/PARAM.SFO; pass "
                        "<game>/PS3_GAME/USRDIR/EBOOT.elf or set PS3_VFS_ROOT\n",
                game.generic_string().c_str());

    const char* ud = getenv("BLACKLIST_USERDATA");
    fs::path user = (ud && *ud) ? fs::path(ud) : exe_dir() / "userdata";

    /* Not game/<id>: the title creates it through cellGameCreateGameData when it
     * installs, and a pre-made one would read as "already installed". */
    fs::create_directories(user / "dev_hdd0" / "game", ec);
    fs::create_directories(user / "dev_hdd0" / "home" / "00000001" / "savedata", ec);
    fs::create_directories(user / "dev_hdd1", ec);
    fs::create_directories(user / "dev_flash", ec);
    if (ec) fprintf(stderr, "[paths] could not create %s: %s\n",
                    user.generic_string().c_str(), ec.message().c_str());

    s_sfo = (game / "PS3_GAME" / "PARAM.SFO").generic_string();
    set_default("PS3_VFS_ROOT", game);
    set_default("PS3_HDD0_ROOT", user / "dev_hdd0");
    set_default("PS3_GAMEDATA_ROOT", user);
    set_default("PS3_HDD1_ROOT", user / "dev_hdd1");
    set_default("PS3_DEV_FLASH", user / "dev_flash");

    /* Edge geometry SPU jobs fill self-JUMP holes in the command buffer, and
     * ours often land later than the runtime's 50 ms park grace. The resync
     * then drops the span, with the label release the render thread waits on
     * (run40: label 252 never reached, frames stop). With 10 s: no jump-park
     * resync in 1200 s and frames keep coming (fb_run43). */
    set_default("GCM_PARK_GRACE_MS", "10000");
}

/* The template runner never reads PARAM.SFO, so cellGame keeps its placeholder
 * title id (BLES00000) and every /dev_hdd0/game/<id> path is wrong. */
static void blacklist_start(const char*)
{
    if (!s_sfo.empty()) cellGame_init_from_paramsfo(s_sfo.c_str());
}

namespace {
struct Register {
    Register()
    {
        static const PortExtensionCallbacks cb = { blacklist_prepare, blacklist_start, nullptr, nullptr };
        port_extension_register(&cb);
    }
} s_register;
}
