/*
 * Test-run window placement (Windows).
 *
 * BLACKLIST_WINDOW=hide       hide the window (default for the null backend: headless runs)
 * BLACKLIST_WINDOW=secondary  move it to the first non-primary monitor, without focus
 * BLACKLIST_WINDOW=normal     leave it where the backend put it (default otherwise)
 *
 * Runs from the frame-clock poll, so a window is handled on the first pass after
 * the backend creates it. Prefer scripts/run_secondary.py: it creates the window on
 * the second monitor in the first place.
 */
#include "port_extension.h"

#ifdef _WIN32
#include <windows.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>


static BOOL CALLBACK find_secondary(HMONITOR mon, HDC, LPRECT, LPARAM out)
{
    MONITORINFO mi = { sizeof mi };
    if (GetMonitorInfoA(mon, &mi) && !(mi.dwFlags & MONITORINFOF_PRIMARY)) {
        *(RECT*)out = mi.rcWork;
        return FALSE;
    }
    return TRUE;
}

struct WinList { HWND w[16]; int n; };

static BOOL CALLBACK collect_own(HWND hwnd, LPARAM lp)
{
    DWORD pid = 0;
    GetWindowThreadProcessId(hwnd, &pid);
    WinList* l = (WinList*)lp;
    if (pid == GetCurrentProcessId() && GetWindow(hwnd, GW_OWNER) == nullptr && l->n < 16)
        l->w[l->n++] = hwnd;
    return TRUE;
}

/* Every top-level window of this process, whatever backend made it (the null
 * backend exports its HWND; D3D12 and Vulkan do not, which left their windows on
 * the primary monitor). Each window is handled once. scripts/run_secondary.py
 * also sets STARTUPINFO's position, so the first window is created on the
 * second monitor and this only catches the rest. */
static void place_window(void)
{
    static HWND handled[16];
    static int n_handled = 0;
    WinList l = {};
    EnumWindows(collect_own, (LPARAM)&l);
    const char* mode = getenv("BLACKLIST_WINDOW");
    for (int i = 0; i < l.n; i++) {
        HWND hwnd = l.w[i];
        bool seen = false;
        for (int k = 0; k < n_handled; k++) seen |= handled[k] == hwnd;
        if (seen || n_handled >= 16) continue;
        handled[n_handled++] = hwnd;
        const char* m = mode;
#if defined(BLACKLIST_RSX_NULL)
        if (!m || !*m) m = "hide";
#else
        if (!m || !*m) m = "normal";
#endif
        if (strcmp(m, "hide") == 0) {
            ShowWindow(hwnd, SW_HIDE);
            printf("[window] hidden (BLACKLIST_WINDOW=hide)\n");
        } else if (strcmp(m, "secondary") == 0) {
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
