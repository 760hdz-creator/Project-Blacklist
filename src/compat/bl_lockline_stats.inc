/* Project Blacklist: lock-line lock statistics (included into a patched copy of
 * external/ps3recomp/runtime/spu/spu_coherency.c, MSVC/clang-cl branch).
 *
 * BLACKLIST_LOCKLINE_STATS=<seconds> prints, every <seconds>, one line per call
 * site of spu_lockline_lock (its return address; symbolize with the /MAP file):
 * acquires, contended acquires, spin rounds, Sleep(1) calls, total wait and total
 * hold time. Counters reset after each print, so each block covers one interval.
 * Also prints s_coh_n (registered reservation holders, walked by every notify
 * under this lock) and the live-holder skip count. Off: upstream's lock plus one
 * predictable branch per acquire and release; the spu_channels.c call sites test
 * bl_lls_active / bl_putllc_backoff_n before calling in (no call, no memcmp).
 * Hold times include the instrumentation itself (site lookup, PUTLLC notes, rdtsc):
 * read them as an upper bound.
 *
 * The lock loop is upstream's (test-and-test-and-set, SwitchToThread for the
 * first six rounds of 4096 pauses, then Sleep(1)), with counting added. The
 * counters and tables are written by the lock holder only; the settings
 * (s_lls_on, the TSC rate, the backoff count) are set once, racily but
 * idempotently, on the first acquire, through relaxed atomics.
 * clang-cl only (__builtin_* in the _MSC_VER branch). */
#include <intrin.h>

static unsigned s_coh_n;                       /* tentative: defined further down */
extern unsigned long g_spu_coh_live_skips;
extern IMAGE_DOS_HEADER __ImageBase;           /* linker-defined: prints image-relative call sites */

#define BL_LLS_SITES 512u
typedef struct {
    void* ra;
    unsigned long long acq, cont, rounds, sleeps, wait_cyc, hold_cyc;
} bl_lls_site;
static bl_lls_site s_lls[BL_LLS_SITES];
static bl_lls_site s_lls_snap[BL_LLS_SITES];
static int s_lls_on = -1;                      /* -1 unknown, 0 off, else seconds */
static unsigned long long s_lls_t0;            /* holder's acquire tsc */
static bl_lls_site* s_lls_cur;                 /* holder's site */
static unsigned long long s_lls_next_ms;
static unsigned long long s_lls_lost;          /* sites that did not fit */
static unsigned long long s_lls_snap_lost;
static volatile long s_lls_snap_ready;
static double s_lls_tsc_per_us;
static unsigned long long s_llsl_lost;         /* PUTLLC lines that did not fit */
int bl_lls_active;          /* read by the spu_channels.c patch: stats on */
int bl_putllc_backoff_n;    /* read by the spu_channels.c patch: BLACKLIST_PUTLLC_BACKOFF pauses */

static int bl_lls_enabled(void)
{
    int on = __atomic_load_n(&s_lls_on, __ATOMIC_RELAXED);
    if (__builtin_expect(on >= 0, 1)) return on;
    {   const char* b = getenv("BLACKLIST_PUTLLC_BACKOFF");
        int n = b ? atoi(b) : 0;
        __atomic_store_n(&bl_putllc_backoff_n, n > 0 ? n : 0, __ATOMIC_RELAXED); }
    const char* e = getenv("BLACKLIST_LOCKLINE_STATS");
    on = e ? atoi(e) : 0;
    if (on < 0) on = 0;
    if (on) {
        LARGE_INTEGER f, a, b;
        QueryPerformanceFrequency(&f);
        QueryPerformanceCounter(&a);
        unsigned long long t0 = __rdtsc();
        Sleep(20);
        QueryPerformanceCounter(&b);
        unsigned long long t1 = __rdtsc();
        double us = (double)(b.QuadPart - a.QuadPart) * 1e6 / (double)f.QuadPart;
        s_lls_tsc_per_us = (double)(t1 - t0) / us;
        s_lls_next_ms = GetTickCount64() + (unsigned long long)on * 1000u;
        fprintf(stderr, "[lockline] stats every %d s (tsc %.0f MHz)\n", on, s_lls_tsc_per_us);
        fflush(stderr);
    }
    __atomic_store_n(&bl_lls_active, on > 0, __ATOMIC_RELAXED);
    __atomic_store_n(&s_lls_on, on, __ATOMIC_RELAXED);
    return on;
}

/* Under the lock. */
static bl_lls_site* bl_lls_site_for(void* ra)
{
    unsigned h = (unsigned)(((uintptr_t)ra >> 2) * 2654435761u) & (BL_LLS_SITES - 1u);
    for (unsigned k = 0; k < BL_LLS_SITES; k++) {
        bl_lls_site* s = &s_lls[(h + k) & (BL_LLS_SITES - 1u)];
        if (s->ra == ra) return s;
        if (!s->ra) { s->ra = ra; return s; }
    }
    s_lls_lost++;
    return NULL;
}

/* PUTLLC per line (spu_channels.c patch, called with the lock held, only while
 * bl_lls_active): which lines the attempts go to, how many arrive with the
 * reservation already gone, and how many valid ones would write identical data. */
#define BL_LLS_LINES 256u
typedef struct { uint32_t line, pc; int img; unsigned long long n, lost, same; } bl_lls_line;
static bl_lls_line s_llsl[BL_LLS_LINES], s_llsl_snap[BL_LLS_LINES];
void bl_lls_note_putllc(uint32_t ea, int resv_ok, const uint8_t* mem, const uint8_t* ls, uint32_t pc, int img)
{
    if (s_lls_on <= 0) return;
    /* mem is read only with a valid reservation, as upstream's own compare does. */
    const int same = resv_ok && memcmp(mem, ls, 128) == 0;
    uint32_t line = ea & ~127u;
    unsigned h = ((line >> 7) * 2654435761u) & (BL_LLS_LINES - 1u);
    for (unsigned k = 0; k < 16; k++) {
        bl_lls_line* l = &s_llsl[(h + k) & (BL_LLS_LINES - 1u)];
        if (l->n && l->line != line) continue;
        if (!l->n) { l->line = line; l->pc = pc; l->img = img; }
        l->n++;
        l->lost += !resv_ok;
        l->same += same;   /* would commit identical data */
        return;
    }
    s_llsl_lost++;
}

static void bl_lls_print(void)
{
    double us = s_lls_tsc_per_us > 0 ? s_lls_tsc_per_us : 1.0;
    unsigned long long tacq = 0, tcont = 0, tsl = 0; double twait = 0, thold = 0;
    for (unsigned i = 0; i < BL_LLS_SITES; i++) {
        const bl_lls_site* s = &s_lls_snap[i];
        if (!s->ra || !s->acq) continue;
        tacq += s->acq; tcont += s->cont; tsl += s->sleeps;
        twait += s->wait_cyc / us; thold += s->hold_cyc / us;
    }
    fprintf(stderr, "[lockline] interval: acq %llu cont %llu sleeps %llu wait %.1f ms hold %.1f ms"
                    " | holders s_coh_n %u live_skips %lu lost sites %llu lines %llu\n",
            tacq, tcont, tsl, twait / 1000.0, thold / 1000.0, s_coh_n,
            g_spu_coh_live_skips, s_lls_snap_lost, s_llsl_lost);
    for (unsigned i = 0; i < BL_LLS_SITES; i++) {
        const bl_lls_site* s = &s_lls_snap[i];
        if (!s->ra || !s->acq) continue;
        double w = s->wait_cyc / us, hd = s->hold_cyc / us;
        if (w < 1000.0 && hd < 1000.0 && s->acq < 10000) continue;   /* quiet site (< 1 ms wait and hold, < 10000 acquires): skip */
        fprintf(stderr, "[lockline]   rva 0x%llx acq %llu cont %llu rounds %llu sleeps %llu"
                        " wait %.2f ms hold %.2f ms (%.2f us/hold)\n",
                (unsigned long long)((uintptr_t)s->ra - (uintptr_t)&__ImageBase), s->acq, s->cont, s->rounds, s->sleeps, w / 1000.0, hd / 1000.0,
                hd / (double)s->acq);
    }
    for (unsigned i = 0; i < BL_LLS_LINES; i++) {
        const bl_lls_line* l = &s_llsl_snap[i];
        if (l->n < 10000) continue;
        fprintf(stderr, "[lockline]   putllc line 0x%08X n %llu resv_lost %llu unchanged %llu (first img %d pc 0x%05X)\n",
                l->line, l->n, l->lost, l->same, l->img, l->pc & 0x3FFFFu);
    }
    fflush(stderr);
}

__declspec(noinline) void spu_lockline_lock(void)   /* noinline: the return address names the call site */
{
    if (__builtin_expect(bl_lls_enabled() == 0, 1)) {
        bl_lockline_lock_upstream();
        return;
    }
    void* ra = __builtin_return_address(0);
    unsigned long long w0 = __rdtsc();
    static int s_sleep = -1;
    unsigned spins = 0, rounds = 0, sleeps = 0, cont = 0;
    while (_InterlockedExchange(&g_lockline, 1)) {
        cont = 1;
        if (s_sleep < 0) { const char* e = getenv("SPU_LOCKLINE_SLEEP"); s_sleep = !(e && e[0] == '0'); }
        do {
            _mm_pause();
            if (++spins >= 4096) {
                spins = 0;
                if (rounds++ < 6 || !s_sleep) SwitchToThread(); else { Sleep(1); sleeps++; }
            }
        } while (g_lockline);
    }
    unsigned long long now = __rdtsc();
    bl_lls_site* s = bl_lls_site_for(ra);
    if (s) {
        s->acq++;
        s->cont += cont;
        s->rounds += rounds;
        s->sleeps += sleeps;
        s->wait_cyc += now - w0;
    }
    s_lls_cur = s;
    s_lls_t0 = now;
}

void spu_lockline_unlock(void)
{
    int print = 0;
    if (s_lls_on > 0) {
        bl_lls_site* s = s_lls_cur;
        if (s) s->hold_cyc += __rdtsc() - s_lls_t0;
        s_lls_cur = NULL;
        unsigned long long ms = GetTickCount64();
        if (ms >= s_lls_next_ms && !s_lls_snap_ready) {
            s_lls_next_ms = ms + (unsigned long long)s_lls_on * 1000u;
            memcpy(s_lls_snap, s_lls, sizeof s_lls);
            memset(s_lls, 0, sizeof s_lls);
            memcpy(s_llsl_snap, s_llsl, sizeof s_llsl);
            memset(s_llsl, 0, sizeof s_llsl);
            s_lls_snap_lost = s_lls_lost;
            s_lls_lost = 0;
            s_lls_snap_ready = 1;
            print = 1;
        }
    }
    _InterlockedExchange(&g_lockline, 0);
    if (print) {
        bl_lls_print();
        _InterlockedExchange(&s_lls_snap_ready, 0);
    }
}

/* Under the lock, PUTLLC attempt with a valid reservation (any line), only while
 * bl_lls_active: every 2^18th one prints the 32-bit words the commit would change
 * (big-endian guest values). */
void bl_lls_diff_putllc(uint32_t ea, const uint8_t* mem, const uint8_t* ls, uint32_t pc, int img)
{
    static unsigned long long n;
    if (s_lls_on <= 0 || (++n & 0x3FFFFu) != 1) return;
    char buf[1024]; int p = snprintf(buf, sizeof buf, "[lockline] diff line 0x%08X img %d pc 0x%05X:",
                                     ea & ~127u, img, pc & 0x3FFFFu);
    for (unsigned o = 0; o < 128 && p < (int)sizeof buf - 40; o += 4) {
        uint32_t a = ((uint32_t)mem[o] << 24) | ((uint32_t)mem[o+1] << 16) | ((uint32_t)mem[o+2] << 8) | mem[o+3];
        uint32_t b = ((uint32_t)ls[o] << 24) | ((uint32_t)ls[o+1] << 16) | ((uint32_t)ls[o+2] << 8) | ls[o+3];
        if (a != b) p += snprintf(buf + p, sizeof buf - p, " +%02X %08X->%08X", o, a, b);
    }
    fprintf(stderr, "%s\n", buf);
}

/* BLACKLIST_PUTLLC_BACKOFF=<pauses>: after a failed PUTLLC (lock released), spin that
 * many pauses before the SPU retries. The JQ policy modules poll a spinlock bit in the
 * JobQueue header (word +0x64, 0x8000) about a million times a second; 7 of them
 * failing on each other keep the lock-line lock busy up to ~27% of the time (upper bound). A/B only (default 0). */
void bl_putllc_backoff(void)   /* called only when bl_putllc_backoff_n > 0 */
{
    const int n = __atomic_load_n(&bl_putllc_backoff_n, __ATOMIC_RELAXED);
    for (int i = 0; i < n; i++) _mm_pause();
}
