/* Project Blacklist: host present pacing (default ON since vid_run3, BLACKLIST_PRESENT_PACE=0 = off).
 *
 * vid_run1 (cinematic, 2026-11-30): the Bink video decodes at 29.6 fps with 2% held frames, no Y/chroma
 * mismatch and 0.012% torn reads (scripts/video_check.py), yet it looks glitchy. BLACKLIST_FRAMETIME shows
 * why: present intervals are spread over every bucket (22% under 8 ms = two presents in one 143 Hz vblank,
 * 36% 29-38 ms, the rest scattered; the bucket changes on 80.6% of frames). The FIFO drain sometimes
 * reaches two flips back to back and presents both at once, so a 30 fps video frame stays on screen
 * 7 ms, the next 28 ms, ... (judder).
 *
 * The game's cadence is the MEAN of the intervals between frames ARRIVING here (before any wait): a burst
 * of 6.5 ms + 60 ms averages to the real 33 ms, where a median would collapse onto the burst value. Only
 * arrival intervals are recorded, never the paced ones, so the target cannot ratchet itself up. Before
 * Present the thread waits until 0.9 x that cadence (clamped 16.7..50 ms) has passed since the previous
 * present: a burst is spread out, a steady stream is not delayed. The wait uses a high-resolution waitable
 * timer (plain Sleep can oversleep a whole 15.6 ms tick) and spins the last millisecond. Times are taken
 * relative to the first call so the double keeps sub-microsecond precision on long uptimes.
 * Reviewed by Gemini 2026-11-30 (median collapse, Sleep oversleep, paced-interval feedback, QPC precision). */

#ifndef CREATE_WAITABLE_TIMER_HIGH_RESOLUTION
#define CREATE_WAITABLE_TIMER_HIGH_RESOLUTION 0x00000002
#endif

static double bl_pace_now_ms(void)
{
    static LARGE_INTEGER freq, t0;
    LARGE_INTEGER c; QueryPerformanceCounter(&c);
    if (!freq.QuadPart) { QueryPerformanceFrequency(&freq); t0 = c; }
    return (double)(c.QuadPart - t0.QuadPart) * 1000.0 / (double)freq.QuadPart;
}

static void bl_present_pace(void)
{
    static int on = -1;
    if (on < 0) { const char* e = getenv("BLACKLIST_PRESENT_PACE"); on = (e && e[0] == '0') ? 0 : 1;
                  fprintf(stderr, "[present-pace] %s (BLACKLIST_PRESENT_PACE)\n", on ? "on" : "off"); }
    /* BLACKLIST_RENDER_DELAY_MS=<ms> (A/B only, default 0): busy-wait that long before presenting a frame with
     * > 128 draw packets. Critical-path test: if drawn-frame time grows by the same amount, the render thread
     * is serially on the frame's path; if not, it has slack and render-side optimizations buy no fps. */
    {   static int delay_ms = -1; static unsigned long long dl_last;
        if (delay_ms < 0) { const char* e = getenv("BLACKLIST_RENDER_DELAY_MS"); delay_ms = e ? atoi(e) : 0;
                            if (delay_ms < 0) delay_ms = 0;
                            if (delay_ms) fprintf(stderr, "[render-delay] %d ms per heavy frame\n", delay_ms); }
        const unsigned long long p = g_ld_stats.packets_seen, d = p - dl_last;
        dl_last = p;
        if (delay_ms && d > 128) { const double until = bl_pace_now_ms() + delay_ms;
                                   while (bl_pace_now_ms() < until) YieldProcessor(); }
    }
    if (!on) return;
    /* Gameplay is not paced (fb_run120, 2026-11-30): the guest presents an EMPTY frame (0 draws) after most drawn
     * frames, and holding that one ~40 ms held the game: pacing off gave +20% drawn frames (7.4 vs 6.2/s). Only
     * light frames (1..128 draw packets: Bink video = 5, menus, loading screens), the case this pacer exists for,
     * are paced. An empty present inherits the class of the frame before it: the video's back-to-back flips
     * are empty presents after a light frame (fb_run122: 0-packet frames between 5-packet ones, judder when
     * they were not paced), gameplay's are empty presents after a heavy frame. */
    {   static unsigned long long last_packets;
        static int prev_heavy;
        const unsigned long long p = g_ld_stats.packets_seen, d = p - last_packets;
        last_packets = p;
        const int heavy = d > 128 || (d == 0 && prev_heavy);
        if (d) prev_heavy = d > 128;
        if (heavy) return;
    }
    static int have_last; static double last_arrival, last_present;
    static double iv[16]; static u32 n_iv;
    static unsigned long long waits, frames; static double waited_ms;
    static HANDLE timer;
    const double arrival = bl_pace_now_ms();
    double now = arrival;
    if (have_last) {
        const double d = arrival - last_arrival;
        if (d < 250.0) iv[(n_iv++) & 15u] = d;              /* loading stalls are not a cadence */
    }
    if (have_last && n_iv >= 4) {
        const u32 n = n_iv < 16u ? n_iv : 16u;
        double sum = 0.0;
        for (u32 i = 0; i < n; i++) sum += iv[i];
        double target = sum / (double)n;
        if (target < 16.7) target = 16.7;
        if (target > 50.0) target = 50.0;
        const double due = last_present + 0.9 * target;
        if (now < due) {
            if (due - now > 2.0) {
                if (!timer) timer = CreateWaitableTimerExW(NULL, NULL, CREATE_WAITABLE_TIMER_HIGH_RESOLUTION,
                                                           TIMER_ALL_ACCESS);
                if (timer) {
                    LARGE_INTEGER rel; rel.QuadPart = -(LONGLONG)((due - now - 1.0) * 10000.0);   /* 100 ns units */
                    if (SetWaitableTimer(timer, &rel, 0, NULL, NULL, FALSE)) WaitForSingleObject(timer, 100);
                }
            }
            while ((now = bl_pace_now_ms()) < due) YieldProcessor();
            waits++; waited_ms += now - arrival;
        }
        if ((++frames & 1023ull) == 1ull)
            fprintf(stderr, "[present-pace] frames=%llu waits=%llu avg wait %.2f ms cadence %.2f ms\n",
                    frames, waits, waits ? waited_ms / (double)waits : 0.0, target);
    }
    have_last = 1;
    last_arrival = arrival;
    last_present = now;
}
/* Measured (scripts/video_check.py + BLACKLIST_FRAMETIME 20-310 s, intro cinematic):
 *   vid_run1 off:        <8 ms 22.1%, bucket changes 80.6%, verdict JUDDER
 *   vid_run2 median v1:  <8 ms 0.0%,  bucket changes 40.9%, p99 47.6 ms, CLEAN
 *   vid_run3 mean v2:    <8 ms 0.0%,  bucket changes 31.9%, p99 44.7 ms, 70% of presents 20-29 ms, CLEAN
 * Video decode unchanged (29.6 fps). The game itself presents ~38 fps against a 30 fps video, so some
 * uneven hold remains. Gameplay (~10 fps) should arrive later than "due" and not be delayed (not measured yet). */
