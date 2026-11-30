/* Project Blacklist: HAL worker-thread stop race. #included into sys_event.c (CMakeLists bl_patch_upstream).
 *
 * Boots b9 (FATAL "stuck calling 0x01BD06A0") and b10 (stall in WAIT_SIGNAL) of the 2026-11-29 boots_lin run
 * died the same way at frame ~2272: a HAL_Thread (entry 0x01F6DB80, object 0x113AE030) called its object's
 * vtable+0x18 (OnExit, 0x00197424) after the object was freed. r9/r10 held ASCII, so the memory was reused.
 *
 * Shutdown protocol (EBOOT, dis_ppu.py):
 *   owner 0x00196B24: obj+0xA7 = 1 (quit); port_send(obj+0xBC) wakes the thread's queue obj+0xB8;
 *                     event_queue_receive(obj+0xAC, timeout 0) waits for "done" (the rc is NOT checked);
 *                     then vtable+0x08 (teardown, frees the object).
 *   thread 0x00197400: sees quit; if obj+0xA4: vtable+0x18 (OnExit); port_send(obj+0xB0) = "done" into
 *                     obj+0xAC; sys_ppu_thread_exit.
 * So the object can only be freed under the thread if the owner's receive returns before "done" was sent.
 *
 * This records each "done" send (sender == the thread id at obj+8, port == obj+0xB0, quit set) and, when the
 * owner's stop-wait returns without that thread's "done", waits for it (3 s at most) and logs
 * "[hal-stop] EARLY ...", with the receive rc. BLACKLIST_HAL_JOIN=0 = log only, no wait.
 * Guest-specific: matched by the object layout above, not by address (the lifted sc does not set cia). */

#ifdef _WIN32
#include <intrin.h>
#endif

static uint32_t bl_hal_rd32(uint32_t a) { const uint8_t* p = (const uint8_t*)vm_to_host(a);
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | p[3]; }
static uint8_t bl_hal_rd8(uint32_t a) { return *(const uint8_t*)vm_to_host(a); }
static uint64_t bl_hal_rd64(uint32_t a) { return ((uint64_t)bl_hal_rd32(a) << 32) | bl_hal_rd32(a + 4); }
static int bl_hal_obj_ok(uint32_t o) { return o >= 0x10000000u && o < 0x2FFFFF00u; }

#define BL_HAL_DONE_SLOTS 64u
static volatile long bl_hal_done_next;
static struct { volatile uint32_t obj; volatile uint32_t tid; } bl_hal_done[BL_HAL_DONE_SLOTS];

static int bl_hal_join_on(void)
{
    static int on = -1;
    if (on < 0) { const char* e = getenv("BLACKLIST_HAL_JOIN"); on = (e && e[0] == '0') ? 0 : 1;
                  fprintf(stderr, "[hal-stop] wait for the worker's done event %s (BLACKLIST_HAL_JOIN)\n", on ? "on" : "off"); }
    return on;
}

static int bl_hal_done_seen(uint32_t obj, uint32_t tid)
{
    for (uint32_t i = 0; i < BL_HAL_DONE_SLOTS; i++)
        if (bl_hal_done[i].obj == obj && bl_hal_done[i].tid == tid) return 1;
    return 0;
}

/* sys_event_port_send: the worker's "done" send. */
static void bl_hal_note_send(ppu_context* ctx, uint32_t port_id)
{
    const uint32_t o = (uint32_t)ctx->gpr[30];
    if (!bl_hal_obj_ok(o) || bl_hal_rd8(o + 0xA7) != 1 || bl_hal_rd32(o + 0xB0) != port_id) return;
    if (bl_hal_rd64(o + 8) != (uint64_t)ctx->thread_id) return;
    const uint32_t i = (uint32_t)_InterlockedIncrement(&bl_hal_done_next) % BL_HAL_DONE_SLOTS;
    bl_hal_done[i].tid = (uint32_t)ctx->thread_id;
    _ReadWriteBarrier();
    bl_hal_done[i].obj = o;
}

/* sys_event_queue_receive, before the wait: the owner's stop-wait? Returns the object, else 0. */
static uint32_t bl_hal_stop_enter(ppu_context* ctx, uint32_t queue_id, uint64_t timeout_us, uint32_t* worker_tid)
{
    if (timeout_us != 0) return 0;
    const uint32_t o = (uint32_t)ctx->gpr[30];
    if (!bl_hal_obj_ok(o) || bl_hal_rd32(o + 0xAC) != queue_id || bl_hal_rd8(o + 0xA7) != 1 ||
        bl_hal_rd32(o + 0x10) != 0) return 0;
    const uint64_t tid = bl_hal_rd64(o + 8);
    if (!tid || tid > 0xFFFFFFFFull || tid == (uint64_t)ctx->thread_id) return 0;
    *worker_tid = (uint32_t)tid;
    return o;
}

/* After the wait: the worker must have sent "done". */
static void bl_hal_stop_leave(ppu_context* ctx, uint32_t o, uint32_t worker_tid, int64_t rc)
{
    static volatile long n_stop, n_early;
    const long n = _InterlockedIncrement(&n_stop);
    if (bl_hal_done_seen(o, worker_tid)) {
        if (n <= 4) fprintf(stderr, "[hal-stop] ok #%ld obj=0x%08X worker tid=%u rc=0x%llX\n", n, o, worker_tid,
                            (unsigned long long)rc);
        return;
    }
    const long e = _InterlockedIncrement(&n_early);
    DWORD waited = 0;
    if (bl_hal_join_on())
        while (!bl_hal_done_seen(o, worker_tid) && waited < 3000) { Sleep(1); waited++; }
    fprintf(stderr, "[hal-stop] EARLY #%ld (stop #%ld) obj=0x%08X owner tid=%llu worker tid=%u rc=0x%llX -> %s after %lu ms\n",
            e, n, o, (unsigned long long)ctx->thread_id, worker_tid, (unsigned long long)rc,
            bl_hal_done_seen(o, worker_tid) ? "done seen" : "NO done", (unsigned long)waited);
}
