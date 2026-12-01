/*
 * BLACKLIST_HOSTPROF="<from_s>,<to_s>": host CPU sampling profiler (the fps work, 2026-11-30).
 * Between from_s and to_s (seconds after start) a host thread samples every thread of the process about every
 * millisecond: SuspendThread + GetThreadContext(RIP) + ResumeThread. At to_s it writes out/hostprof.txt:
 *   - per thread: samples, share, description (SetThreadDescription name when the thread has one), and
 *   - per thread, its RIPs (all of them for threads running >= 2% of the samples, else the top 20) as offsets into ProjectBlacklist.exe ("exe+0x...") or other modules.
 * Symbolize offline with the linker map: build with -DBL_PERF_PROFILE=ON (adds /MAP) and run
 *   python scripts/hostprof_sym.py out/hostprof.txt build/d3d12/ProjectBlacklist.map
 * Sampling an interrupted thread costs a few microseconds per thread per ms; only use it for profiling runs.
 */
#include "port_extension.h"

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <windows.h>
#include <tlhelp32.h>
#include <psapi.h>

#include <algorithm>
#include <map>
#include <string>
#include <unordered_map>
#include <vector>

static int s_from, s_to;

struct ThreadStat {
    HANDLE h = nullptr;
    uint64_t samples = 0;
    std::unordered_map<uint64_t, uint32_t> rips;
    std::string name;
};

static std::string thread_name(HANDLE h)
{
    typedef HRESULT(WINAPI * GetDesc)(HANDLE, PWSTR*);
    static GetDesc fn = (GetDesc)GetProcAddress(GetModuleHandleW(L"kernel32.dll"), "GetThreadDescription");
    if (!fn) return std::string();
    PWSTR w = nullptr;
    std::string out;
    if (SUCCEEDED(fn(h, &w)) && w) {
        char buf[256];
        WideCharToMultiByte(CP_UTF8, 0, w, -1, buf, sizeof buf, nullptr, nullptr);
        out = buf;
        LocalFree(w);
    }
    return out;
}

static DWORD WINAPI hp_thread(LPVOID)
{
    Sleep((DWORD)s_from * 1000u);
    const DWORD self = GetCurrentThreadId(), pid = GetCurrentProcessId();
    std::map<DWORD, ThreadStat> threads;
    const ULONGLONG t_end = GetTickCount64() + (ULONGLONG)(s_to - s_from) * 1000ull;
    ULONGLONG next_enum = 0;
    uint64_t rounds = 0;
    timeBeginPeriod(1);
    while (GetTickCount64() < t_end) {
        if (GetTickCount64() >= next_enum) {               /* new threads appear; refresh the list each second */
            next_enum = GetTickCount64() + 1000;
            HANDLE snap = CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0);
            THREADENTRY32 te; te.dwSize = sizeof te;
            if (snap != INVALID_HANDLE_VALUE && Thread32First(snap, &te)) {
                do {
                    if (te.th32OwnerProcessID != pid || te.th32ThreadID == self) continue;
                    ThreadStat& st = threads[te.th32ThreadID];
                    if (!st.h) {
                        st.h = OpenThread(THREAD_SUSPEND_RESUME | THREAD_GET_CONTEXT | THREAD_QUERY_LIMITED_INFORMATION,
                                          FALSE, te.th32ThreadID);
                        if (st.h) st.name = thread_name(st.h);
                    }
                } while (Thread32Next(snap, &te));
            }
            if (snap != INVALID_HANDLE_VALUE) CloseHandle(snap);
        }
        for (auto& kv : threads) {
            ThreadStat& st = kv.second;
            if (!st.h) continue;
            if (SuspendThread(st.h) == (DWORD)-1) { CloseHandle(st.h); st.h = nullptr; continue; }
            CONTEXT c; c.ContextFlags = CONTEXT_CONTROL;
            if (GetThreadContext(st.h, &c)) { st.samples++; st.rips[c.Rip]++; }
            ResumeThread(st.h);
        }
        rounds++;
        Sleep(1);
    }
    timeEndPeriod(1);

    /* module table for exe/dll-relative offsets */
    HMODULE mods[512]; DWORD need = 0;
    struct Mod { uint64_t base, size; std::string name; };
    std::vector<Mod> mtab;
    if (EnumProcessModules(GetCurrentProcess(), mods, sizeof mods, &need)) {
        for (DWORD i = 0; i < need / sizeof(HMODULE) && i < 512; i++) {
            MODULEINFO mi; char nm[MAX_PATH];
            if (GetModuleInformation(GetCurrentProcess(), mods[i], &mi, sizeof mi) &&
                GetModuleBaseNameA(GetCurrentProcess(), mods[i], nm, sizeof nm))
                mtab.push_back({ (uint64_t)mi.lpBaseOfDll, (uint64_t)mi.SizeOfImage, i == 0 ? "exe" : nm });
        }
    }
    auto where = [&](uint64_t rip) {
        char b[160];
        for (const Mod& m : mtab)
            if (rip >= m.base && rip < m.base + m.size) {
                snprintf(b, sizeof b, "%s+0x%llX", m.name.c_str(), (unsigned long long)(rip - m.base));
                return std::string(b);
            }
        snprintf(b, sizeof b, "0x%llX", (unsigned long long)rip);
        return std::string(b);
    };

    CreateDirectoryA("out", nullptr);
    FILE* f = fopen("out/hostprof.txt", "w");
    if (!f) return 0;
    uint64_t total = 0;
    for (auto& kv : threads) total += kv.second.samples;
    fprintf(f, "hostprof %d-%d s: %llu rounds, %zu threads, %llu samples\n", s_from, s_to,
            (unsigned long long)rounds, threads.size(), (unsigned long long)total);
    std::vector<std::pair<DWORD, ThreadStat*>> order;
    for (auto& kv : threads) order.push_back({ kv.first, &kv.second });
    std::sort(order.begin(), order.end(), [](auto& a, auto& b) { return a.second->samples > b.second->samples; });
    for (auto& o : order) {
        ThreadStat& st = *o.second;
        if (!st.samples) continue;
        /* split waits (RIP in ntdll / win32u / kernelbase) from running code */
        uint64_t wait = 0;
        std::vector<std::pair<uint64_t, uint32_t>> v(st.rips.begin(), st.rips.end());
        for (auto& r : v) {
            const std::string w = where(r.first);
            if (w.rfind("ntdll", 0) == 0 || w.rfind("win32u", 0) == 0 || w.rfind("KERNELBASE", 0) == 0) wait += r.second;
        }
        fprintf(f, "\nthread %lu \"%s\": %llu samples, %llu in ntdll/win32u/kernelbase (waits), %llu running\n",
                (unsigned long)o.first, st.name.c_str(), (unsigned long long)st.samples, (unsigned long long)wait,
                (unsigned long long)(st.samples - wait));
        std::sort(v.begin(), v.end(), [](auto& a, auto& b) { return a.second > b.second; });
        /* busy threads get their whole RIP list (hostprof_sym.py sums it per function); idle ones the top 20 */
        /* busy = running >= 2% of THIS thread's samples (was: of all threads' samples, so every thread got only 20 RIPs) */
        const size_t cap = (st.samples - wait) * 50 >= st.samples ? v.size() : 20;
        for (size_t i = 0; i < v.size() && i < cap; i++)
            fprintf(f, "  %8u  %5.1f%%  %s\n", v[i].second, 100.0 * v[i].second / (double)st.samples,
                    where(v[i].first).c_str());
    }
    fclose(f);
    fprintf(stderr, "[hostprof] wrote out/hostprof.txt (%llu samples, %zu threads)\n", (unsigned long long)total,
            threads.size());
    return 0;
}

static void hp_start(const char*)
{
    const char* e = getenv("BLACKLIST_HOSTPROF");
    if (!e || sscanf(e, "%d,%d", &s_from, &s_to) != 2 || s_to <= s_from || s_from < 0) return;
    fprintf(stderr, "[hostprof] sampling %d-%d s\n", s_from, s_to);
    CreateThread(NULL, 0, hp_thread, NULL, 0, NULL);
}

namespace {
struct Register {
    Register()
    {
        static const PortExtensionCallbacks cb = { nullptr, hp_start, nullptr, nullptr };
        port_extension_register(&cb);
    }
} s_register;
}
