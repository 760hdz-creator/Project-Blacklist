"""Launch a test run with its window opened directly on the second monitor.

    .venv/Scripts/python scripts/run_secondary.py [--timeout SECS] [--log FILE] -- <exe> [args...]

Every RSX backend creates its window at CW_USEDEFAULT. For the first window a
process creates at CW_USEDEFAULT, Windows uses the position in the process's
STARTUPINFO when STARTF_USEPOSITION is set, so the window is CREATED on the
second monitor and never appears on the primary one. SW_SHOWNOACTIVATE keeps
focus where it is. BLACKLIST_WINDOW=secondary is set too, so
src/compat/test_window.cpp moves any other window of the process there.
With no second monitor the run is refused instead of opening on the primary.
(subprocess.STARTUPINFO cannot carry dwX/dwY, hence CreateProcessW via ctypes.)
"""
import argparse
import ctypes
import ctypes.wintypes as wt
import msvcrt
import os
import subprocess
import sys

k32 = ctypes.windll.kernel32
user32 = ctypes.windll.user32


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT), ("dwFlags", wt.DWORD)]


class STARTUPINFOW(ctypes.Structure):
    _fields_ = [("cb", wt.DWORD), ("lpReserved", wt.LPWSTR), ("lpDesktop", wt.LPWSTR),
                ("lpTitle", wt.LPWSTR), ("dwX", wt.DWORD), ("dwY", wt.DWORD),
                ("dwXSize", wt.DWORD), ("dwYSize", wt.DWORD), ("dwXCountChars", wt.DWORD),
                ("dwYCountChars", wt.DWORD), ("dwFillAttribute", wt.DWORD), ("dwFlags", wt.DWORD),
                ("wShowWindow", wt.WORD), ("cbReserved2", wt.WORD), ("lpReserved2", ctypes.c_void_p),
                ("hStdInput", wt.HANDLE), ("hStdOutput", wt.HANDLE), ("hStdError", wt.HANDLE)]


class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [("hProcess", wt.HANDLE), ("hThread", wt.HANDLE),
                ("dwProcessId", wt.DWORD), ("dwThreadId", wt.DWORD)]


def secondary_work_area():
    found = []
    PROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HMONITOR, wt.HDC, ctypes.POINTER(wt.RECT), wt.LPARAM)

    def cb(mon, _hdc, _rc, _lp):
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(mi)
        if user32.GetMonitorInfoW(mon, ctypes.byref(mi)) and not (mi.dwFlags & 1):
            found.append((mi.rcWork.left, mi.rcWork.top))
            return False
        return True

    user32.EnumDisplayMonitors(None, None, PROC(cb), 0)
    return found[0] if found else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--timeout", type=float, default=None)
    ap.add_argument("--log", default=None)
    ap.add_argument("cmd", nargs=argparse.REMAINDER)
    a = ap.parse_args()
    cmd = a.cmd[1:] if a.cmd and a.cmd[0] == "--" else a.cmd
    if not cmd:
        sys.exit("run_secondary: no command")
    cmd[0] = os.path.abspath(cmd[0])          # CreateProcessW does not resolve "build/x.exe"
    pos = secondary_work_area()
    if not pos:
        sys.exit("run_secondary: no second monitor found; not launching on the primary")

    si = STARTUPINFOW()
    si.cb = ctypes.sizeof(si)
    si.dwFlags = 0x4 | 0x1                    # STARTF_USEPOSITION | STARTF_USESHOWWINDOW
    si.wShowWindow = 4                        # SW_SHOWNOACTIVATE
    x, y = pos[0] + 40, pos[1] + 40           # may be negative (monitor left of/above the primary)
    si.dwX, si.dwY = x & 0xFFFFFFFF, y & 0xFFFFFFFF
    log = None
    if a.log:
        log = open(a.log, "wb")
        h = msvcrt.get_osfhandle(log.fileno())
        k32.SetHandleInformation(wt.HANDLE(h), 1, 1)   # HANDLE_FLAG_INHERIT
        si.dwFlags |= 0x100                   # STARTF_USESTDHANDLES
        si.hStdInput = k32.GetStdHandle(wt.DWORD(-10 & 0xFFFFFFFF))
        si.hStdOutput = si.hStdError = h

    env = dict(os.environ, BLACKLIST_WINDOW="secondary")
    env_block = ctypes.create_unicode_buffer("".join(f"{k}={v}\0" for k, v in env.items()) + "\0")
    pi = PROCESS_INFORMATION()
    ok = k32.CreateProcessW(None, ctypes.create_unicode_buffer(subprocess.list2cmdline(cmd)),
                            None, None, bool(log), 0x400,   # CREATE_UNICODE_ENVIRONMENT
                            env_block, None, ctypes.byref(si), ctypes.byref(pi))
    if not ok:
        sys.exit(f"run_secondary: CreateProcessW failed ({k32.GetLastError()})")
    ms = 0xFFFFFFFF if a.timeout is None else int(a.timeout * 1000)
    if k32.WaitForSingleObject(pi.hProcess, ms) == 0x102:   # WAIT_TIMEOUT
        k32.TerminateProcess(pi.hProcess, 124)
        k32.WaitForSingleObject(pi.hProcess, 10000)
        rc = 124
    else:
        code = wt.DWORD()
        k32.GetExitCodeProcess(pi.hProcess, ctypes.byref(code))
        rc = code.value
    k32.CloseHandle(pi.hThread)
    k32.CloseHandle(pi.hProcess)
    print(f"run_secondary: rc={rc} (0x{rc:08X}) (window at {x},{y})")
    sys.exit(rc if rc < 256 else 1)


if __name__ == "__main__":
    main()
