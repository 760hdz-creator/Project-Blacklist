/*
 * Test-run window placement (Windows).
 *
 * BLACKLIST_WINDOW=hide       hide the window (default for the null backend: headless runs)
 * BLACKLIST_WINDOW=secondary  move it to the first non-primary monitor, without focus
 * BLACKLIST_WINDOW=normal     leave it where the backend put it (default otherwise)
 *
 * Runs from the frame-clock poll, so the window is handled on the first pass after
 * the backend creates it.
 */
#include "port_extension.h"

#ifdef _WIN32
#include <windows.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

extern "C" void* rsx_null_backend_get_hwnd(void);

static BOOL CALLBACK find_secondary(HMONITOR mon, HDC, LPRECT, LPARAM out)
{
    MONITORINFO mi = { sizeof mi };
    if (GetMonitorInfoA(mon, &mi) && !(mi.dwFlags & MONITORINFOF_PRIMARY)) {
        *(RECT*)out = mi.rcWork;
        return FALSE;
    }
    return TRUE;
}

static void place_window(void)
{
    static bool done = false;
    if (done) return;
    HWND hwnd = nullptr;
#if defined(BLACKLIST_RSX_NULL)
    hwnd = (HWND)rsx_null_backend_get_hwnd();
#endif
    if (!hwnd) return;
    done = true;

    const char* mode = getenv("BLACKLIST_WINDOW");
#if defined(BLACKLIST_RSX_NULL)
    if (!mode || !*mode) mode = "hide";
#else
    if (!mode || !*mode) mode = "normal";
#endif
    if (strcmp(mode, "hide") == 0) {
        ShowWindow(hwnd, SW_HIDE);
        printf("[window] hidden (BLACKLIST_WINDOW=hide)\n");
    } else if (strcmp(mode, "secondary") == 0) {
        RECT work = {};
        EnumDisplayMonitors(nullptr, nullptr, find_secondary, (LPARAM)&work);
        if (work.right > work.left) {
            SetWindowPos(hwnd, nullptr, work.left + 40, work.top + 40, 0, 0,
                         SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE);
            printf("[window] moved to secondary monitor\n");
        } else {
            ShowWindow(hwnd, SW_SHOWMINNOACTIVE);
            printf("[window] no secondary monitor: minimized\n");
        }
    }
}

namespace {
struct Register {
    Register()
    {
        static const PortExtensionCallbacks cb = { nullptr, nullptr, place_window, nullptr };
        port_extension_register(&cb);
    }
} s_register;
}
#endif
