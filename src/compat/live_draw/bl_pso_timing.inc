/* Project Blacklist: time D3D12 CreateGraphicsPipelineState in the live renderer (stutter work).
 * #included before zdepth_get; the call site in the PSO builder evaluates bl_pso_t_begin() as
 * part of its first argument and calls bl_pso_t_end() right after the call returns.
 * Prints "[pso-time]" for every creation >= 20 ms (first 64, then powers of two) and a running
 * total every 64 creations, so hitch frames can be matched with PSO builds. */
static LONGLONG bl_pso_t0;
static u32 bl_pso_t_n, bl_pso_t_slow, bl_pso_t_logged;
static double bl_pso_t_total_ms, bl_pso_t_max_ms;

static void bl_pso_t_begin(void)
{
    LARGE_INTEGER t;
    QueryPerformanceCounter(&t);
    bl_pso_t0 = t.QuadPart;
}

static void bl_pso_t_end(void)
{
    LARGE_INTEGER t, f;
    QueryPerformanceCounter(&t);
    QueryPerformanceFrequency(&f);
    const double ms = (double)(t.QuadPart - bl_pso_t0) * 1000.0 / (double)f.QuadPart;
    bl_pso_t_n++;
    bl_pso_t_total_ms += ms;
    if (ms > bl_pso_t_max_ms) bl_pso_t_max_ms = ms;
    if (ms >= 20.0) {
        bl_pso_t_slow++;
        if (++bl_pso_t_logged <= 64u || !(bl_pso_t_logged & (bl_pso_t_logged - 1u)))
            fprintf(stderr, "[pso-time] frame %u create %.1f ms (#%u, slow %u)\n",
                    g_ld_frames, ms, bl_pso_t_n, bl_pso_t_slow);
    }
    if (!(bl_pso_t_n & 63u))
        fprintf(stderr, "[pso-time] %u creates, total %.0f ms, avg %.1f ms, max %.1f ms, >=20 ms: %u\n",
                bl_pso_t_n, bl_pso_t_total_ms, bl_pso_t_total_ms / (double)bl_pso_t_n,
                bl_pso_t_max_ms, bl_pso_t_slow);
}
