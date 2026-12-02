/* Supermodel 3.08 bugfix bundle:
 *  - #125: Eco Delay / Ping Pong tail noise floor (symmetric downshift,
 *          zero-decaying 1-pole LP, sub-LSB energy gate + wet-tail sleep).
 *  - #127: Sample Wizard SETTINGS + MACHINES tap opens playback mode menu,
 *          while hold SETTINGS + MACHINES + turn SWEEP still opens Filter menu.
 *  - #128: Trig Select TRACK + PAGE gated to Grid Record mode only,
 *          restoring stock Fill Latch when Grid Record is off.
 */

typedef unsigned int u32;
typedef int s32;
typedef short s16;
typedef unsigned short u16;

/* ---- #125: Eco Delay / Ping Pong ---- */
extern s16 ed_line[2][65536];
extern volatile u32 ed_panic, ed_native_active, ed_crstate[];
extern volatile u32 ed_pots_active, ed_pots_gain, ed_pots_prior;
extern void ed_native(s32 *, const s32 *, const s16 *);
extern void ed_sidechain(s32 *, u32);
extern void ed_pots_reset(void);

static const s32 silence[64];
static const s16 no_feedback[2];
static struct {
    u32 epoch, ready, w, n, d8, quiet, level, mode, target, tempo, time;
    s32 lp[2], previous[2];
} st;

static s32 sat16(s32 x) {
    return x > 32767 ? 32767 : x < -32768 ? -32768 : x;
}

static void eco_empty(void) {
    st.w = st.n = 0;
    st.lp[0] = st.lp[1] = 0;
    st.previous[0] = st.previous[1] = 0;
}

void fix_eco_leave(void) {
    st.ready = st.level = st.quiet = 0;
    eco_empty();
}

void fix_eco_delay(s32 *out, const s32 *in, const s16 *params, u32 mode) {
    ed_crstate[4] = 0;
    ed_native_active = 0;
    if (st.epoch != ed_panic || st.mode != mode) {
        st.epoch = ed_panic;
        st.ready = st.level = st.quiet = 0;
        st.mode = mode;
        eco_empty();
    }

    /* Sub-LSB noise gate: ignore residuals below -96 dBFS (1/4 of a 16-bit LSB at 12 kHz). */
    u32 energy = 0;
    for (u32 i = 0; i < 64; i++) {
        s32 v = in[i];
        if (v >= 0x10000 || v <= -0x10000) {
            energy = 1;
            break;
        }
    }
    if (!energy && !st.n) {
        for (u32 i = 0; i < 64; i++) out[i] = 0;
        return;
    }

    u32 tempo = *(volatile u32 *)0x40149310;
    u32 time = params[0] < 0 ? 0 : (u32)params[0];
    if (time > 32512) time = 32512;
    if (!tempo) {
        for (u32 i = 0; i < 64; i++) out[i] = 0;
        return;
    }

    if (!st.ready || st.tempo != tempo || st.time != time) {
        u32 d = (((time + 256) * 48000) >> 10) * 900 / tempo;
        d = d > 261120 ? 261120 : d < 32 ? 32 : d;
        st.target = ((d + 2) / 4) << 8;
        st.tempo = tempo;
        st.time = time;
    }
    if (!st.ready) {
        st.ready = 1;
        st.d8 = st.target;
        ed_crstate[4] = 0;
        ed_native_active = 0;
        ed_pots_active = 0;
        ed_pots_gain = ed_pots_prior = 256;
        ed_pots_reset();
        ed_native(out, silence, no_feedback);
    }

    ed_crstate[4] = 0;
    s32 change = ((s32)st.target - (s32)st.d8) / 64;
    if (!change && st.target != st.d8) change = st.target > st.d8 ? 1 : -1;
    st.d8 = (u32)((s32)st.d8 + change);
    u32 delay = st.d8 >> 8;
    u32 fraction = st.d8 & 255;

    u32 feedback = params[1] < 0 ? 0 : (u32)params[1];
    if (feedback > 32512) feedback = 32512;
    feedback = feedback * 30000 / 32512;

    u32 wet_energy = 0;
    for (u32 i = 0; i < 32; i += 4) {
        s32 input[2] = {0, 0}, wet[2];
        /* Symmetric truncation toward zero prevents -1 LSB from becoming -1 (-90 dBFS). */
        for (u32 j = 0; j < 4; j++) {
            s32 x0 = in[2 * (i + j)];
            s32 x1 = in[2 * (i + j) + 1];
            input[0] += (x0 + (x0 < 0 ? 0x3ffff : 0)) >> 18;
            input[1] += (x1 + (x1 < 0 ? 0x3ffff : 0)) >> 18;
        }
        for (u32 c = 0; c < 2; c++) {
            /* (lp + input) / 2 decays cleanly to exact 0 without +/-1 limit cycle. */
            st.lp[c] = (st.lp[c] + input[c]) / 2;
            s32 a = st.n < delay ? 0 : ed_line[c][(st.w - delay) & 65535];
            s32 b = st.n < delay + 1 ? 0 : ed_line[c][(st.w - delay - 1) & 65535];
            wet[c] = a + (b - a) * (s32)fraction / 256;
            wet_energy |= (u32)wet[c];
        }
        if (mode == 5) {
            s32 mono = (st.lp[0] + st.lp[1]) / 2;
            ed_line[0][st.w] = (s16)sat16(mono + wet[1] * (s32)feedback / 32768);
            ed_line[1][st.w] = (s16)sat16(wet[0] * (s32)feedback / 32768);
        } else {
            for (u32 c = 0; c < 2; c++) {
                ed_line[c][st.w] = (s16)sat16(st.lp[c] + wet[c] * (s32)feedback / 32768);
            }
        }
        for (u32 c = 0; c < 2; c++) {
            s32 sample = st.previous[c] * 65536;
            s32 step = (wet[c] - st.previous[c]) * 16384;
            for (u32 j = 0; j < 4; j++) {
                sample += step;
                out[2 * (i + j) + c] = sample;
            }
            st.previous[c] = wet[c];
        }
        st.w = (st.w + 1) & 65535;
        if (st.n < 65535) st.n++;
    }

    /* Sleep cleanly once input, LP state, and one full delay revolution are exact zero. */
    if (energy || wet_energy || st.lp[0] || st.lp[1] || st.previous[0] || st.previous[1]) {
        st.quiet = 0;
    } else if (st.quiet < 400000) {
        st.quiet += 32;
    }
    if (st.quiet > delay * 4 + 4096) {
        eco_empty();
        st.quiet = 0;
    }

    ed_sidechain(out, 1);
}

/* ---- #127: Sample Wizard SETTINGS + MACHINES tap vs Filter selector ---- */
#define OS_HELD(k)   (((u32 (*)(u32))0x4007faf4)(k))
#define FC_KEY_ORIG  ((u32 (*)(const u32 *))0x468d1000)
#define FC_TURN_ORIG ((u32 (*)(const u32 *))0x468d1116)
#define SX_TRACK     ((u32 (*)(void))0x467c9130)
#define FC_PARAMS    ((const u16 *(*)(u32))0x4678ea20)
#define FC_OWNED     (*(volatile u32 *)0x468d8018)
#define FC_OPEN      (*(volatile u32 *)0x468d8030)
#define FC_MENU      (*(volatile u32 *)0x467afff0)

static u32 wiz_pending;
static u32 wiz_filter_used;
static u32 wiz_passing;
static u32 wiz_pass_ptr;
static u32 wiz_pass_ts;

u32 fix_fc_turn(const u32 *e) {
    u32 r = FC_TURN_ORIG(e);
    if (r && wiz_pending) wiz_filter_used = 1;
    return r;
}

u32 fix_fc_key(u32 *e) {
    if (e && e[0] == 0x400fc20c) {
        if (wiz_passing) {
            if ((u32)e == wiz_pass_ptr && e[2] == wiz_pass_ts) {
                return 0;
            }
            wiz_passing = 0;
        }
        u32 code = e[3], flags = e[4];
        if (wiz_pending) {
            if (code == 5 && !(flags & 1)) {
                /* MACHINES released on Sample Wizard. */
                u32 used = wiz_filter_used || FC_OPEN;
                wiz_pending = 0;
                wiz_filter_used = 0;
                FC_OWNED = 0;
                if (!used && OS_HELD(13)) {
                    /* Tap without turning SWEEP: deliver fresh MACHINES press
                     * while SETTINGS is held, and let repeated getCode(e) calls
                     * on this same KeyEvent pass through to Sample Wizard. */
                    wiz_passing = 1;
                    wiz_pass_ptr = (u32)e;
                    wiz_pass_ts = e[2];
                    e[3] = 5;
                    e[4] = 1;
                    return 0;
                }
                return 1;
            }
        } else if (code == 5 && (flags & 0x29) == 1 && !FC_OWNED && !FC_MENU) {
            if (OS_HELD(13) && !OS_HELD(1) && !OS_HELD(2) && !OS_HELD(8)) {
                u32 t = SX_TRACK();
                if (t < 6) {
                    const u16 *p = FC_PARAMS(t);
                    if (p && (p[9] >> 8) == 6) {
                        wiz_pending = 1;
                        wiz_filter_used = 0;
                    }
                }
            }
        }
    }
    return FC_KEY_ORIG(e);
}

/* ---- #128: Trig Select TRACK + PAGE gated to Grid Record mode only ---- */
u32 fix_ts_enter_gate(u32 key) {
    if (!OS_HELD(key)) return 0;
    u32 state = ((u32 (*)(void))0x400cf9a8)();
    if (!state) return 0;
    u32 grid = ((u32 (*)(u32))0x4006b978)(state) & 255u;
    u32 live = ((u32 (*)(u32))0x4006bb18)(state) & 255u;
    return grid && !live;
}

/* ---- Reverb noise floor: sub-LSB (< -96 dBFS) input gate for HALL, ROOM, RING MOD ---- */
#define ORIG_HALL ((void (*)(s32 *, const s32 *, const s16 *))0x46832966)
#define ORIG_ROOM ((void (*)(s32 *, const s32 *, const s16 *))0x468069fa)
#define ORIG_RING ((void (*)(s32 *, const s32 *))0x468308ee)

static void sanitize_in(s32 *dst, const s32 *src) {
    for (u32 i = 0; i < 64; i++) {
        s32 x = src[i];
        dst[i] = (x > -0x10000 && x < 0x10000) ? 0 : x;
    }
}

void fix_hall_wrap(s32 *out, const s32 *in, const s16 *params) {
    s32 clean[64];
    sanitize_in(clean, in);
    ORIG_HALL(out, clean, params);
}

void fix_room_wrap(s32 *out, const s32 *in, const s16 *params) {
    s32 clean[64];
    sanitize_in(clean, in);
    ORIG_ROOM(out, clean, params);
}

void fix_ring_wrap(s32 *out, const s32 *in) {
    s32 clean[64];
    sanitize_in(clean, in);
    ORIG_RING(out, clean);
}

/* ---- Sequencer Directions: cycling Track direction preserves Pattern direction ---- */
typedef unsigned char u8;
u32 fix_cycle_direction(u32 track_mode, u32 lane) {
    volatile u8 *track_dirs = (volatile u8 *)0x469387ae;
    volatile u8 *pat_req    = (volatile u8 *)0x469387ad;
    u32 mode = track_mode ? track_dirs[lane] : (*pat_req & 3u);
    if (++mode == 3) mode = 0;
    if (track_mode) {
        track_dirs[lane] = (u8)mode;
    } else {
        *pat_req = (u8)((lane << 2) | mode);
    }
    return mode;
}
