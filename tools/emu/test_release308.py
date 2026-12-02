"""Unicorn emulation proof for Supermodel 3.08 fixes (#125, #127, #128)."""
import json
import pathlib
import struct
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

from mtlib import aplib, container, syx
from unicorn import Uc, UC_ARCH_M68K, UC_MODE_BIG_ENDIAN
from unicorn.m68k_const import *


def load_308(syx_path):
    stream, _ = syx.unwrap(pathlib.Path(syx_path).read_bytes())
    c = container.parse(stream)
    s3 = [s for s in c["sections"] if s["id"] == 3][0]
    img, _ = aplib.depack(c["blob"][s3["off"] : s3["off"] + s3["size"]], bootstrap_gap=0x1FFC00)
    idx = img.find(b"SMCLEAN1")
    assert idx != -1
    pay_off = idx + 4096
    n = struct.unpack_from(">I", img, pay_off)[0]
    spans = [(0x40000400, img[:idx])]
    for i in range(n):
        a, raw_len, off = struct.unpack_from(">III", img, pay_off + 4 + 12 * i)
        if raw_len & 0x80000000:
            continue
        spans.append((a, img[pay_off + off : pay_off + off + raw_len]))
    return spans


def make_uc(spans):
    uc = Uc(UC_ARCH_M68K, UC_MODE_BIG_ENDIAN)
    uc.mem_map(0x40000000, 0x01000000)
    uc.mem_map(0x46700000, 0x00400000)
    uc.mem_map(0x80000000, 0x00020000)
    for a, d in spans:
        if (0x40000000 <= a < 0x41000000) or (0x46700000 <= a < 0x46B00000) or (0x80000000 <= a < 0x80020000):
            uc.mem_write(a, d)
    return uc


def test_125_delay(spans):
    uc = make_uc(spans)
    uc.mem_write(0x40149310, struct.pack(">I", 120 * 240))
    OUT_BUF, IN_BUF, PARAMS, STACK, RET_PC = 0x40F00000, 0x40F00200, 0x40F00400, 0x40F80000, 0x40F00FF0
    uc.mem_write(RET_PC, b"\x4e\x71\x4e\x71")
    uc.mem_write(PARAMS, struct.pack(">hh", 4096, 16384))  # ~200 blocks delay, 50% feedback

    def call_eco(in_samples, mode):
        uc.mem_write(IN_BUF, struct.pack(">64i", *in_samples))
        uc.mem_write(OUT_BUF, bytes(256))
        sp = STACK - 20
        uc.mem_write(sp, struct.pack(">IIIII", RET_PC, OUT_BUF, IN_BUF, PARAMS, mode))
        uc.reg_write(UC_M68K_REG_A7, sp)
        uc.emu_start(0x467A1440, RET_PC, count=300000)
        return struct.unpack(">64i", uc.mem_read(OUT_BUF, 256))

    for mode in (0, 5):  # DELAY and PING PONG
        # 1. Trigger impulse and verify echo appears
        call_eco([0x10000000 if i < 8 else 0 for i in range(64)], mode)
        peak_echo = 0
        for _ in range(300):
            out = call_eco([0] * 64, mode)
            peak_echo = max(peak_echo, max(abs(x) for x in out))
        assert peak_echo > 1000000, f"mode {mode}: expected audible echo, got {peak_echo}"

        # 2. Let tail decay with pure silence -> must reach exact 0!
        for _ in range(3500):
            out = call_eco([0] * 64, mode)
        assert max(abs(x) for x in out) == 0, f"mode {mode}: pure silence tail not zero: {max(abs(x) for x in out)}"

        # 3. Feed -1 LSB and -500 LSB residuals -> must stay exact 0!
        for val in (-1, -500, 500):
            for _ in range(300):
                out = call_eco([val] * 64, mode)
            assert max(abs(x) for x in out) == 0, f"mode {mode}: residual {val} leaked {max(abs(x) for x in out)}"

        # 4. Wake up again with a fresh impulse -> must produce echo!
        call_eco([0x10000000 if i < 8 else 0 for i in range(64)], mode)
        peak_wake = 0
        for _ in range(300):
            out = call_eco([0] * 64, mode)
            peak_wake = max(peak_wake, max(abs(x) for x in out))
        assert peak_wake > 1000000, f"mode {mode}: failed to wake after sleep: {peak_wake}"


def test_127_wizard_shortcut(spans, syms):
    uc = make_uc(spans)
    STACK, RET_PC = 0x40F80000, 0x40F00FF0
    uc.mem_write(RET_PC, b"\x4e\x71\x4e\x71")

    # Stub OS_HELD (0x4007faf4) to read bitmask at 0x40f10000
    HELD_MASK = 0x40F10000
    # move.l 4(sp),d0 ; move.l HELD_MASK,d1 ; btst d0,d1 ; sne d0 ; andi.l #1,d0 ; rts
    stub_held = bytes.fromhex("202f0004223940f10000010156c00280000000014e75")
    uc.mem_write(0x4007FAF4, stub_held)

    # Stub SX_TRACK (0x467c9130) -> return 0
    uc.mem_write(0x467C9130, bytes.fromhex("70004e75"))

    # Stub FC_PARAMS (0x4678ea20) -> return pointer to 0x40f10100
    PARAM_BUF = 0x40F10100
    uc.mem_write(0x4678EA20, b"\x20\x3c" + struct.pack(">I", PARAM_BUF) + b"\x4e\x75")

    # Stub redraw (0x40076bee) & encoder delta (0x4006f73a -> return 1)
    uc.mem_write(0x40076BEE, b"\x4e\x75")
    uc.mem_write(0x4006F73A, bytes.fromhex("70014e75"))

    # Ensure menu=0, owned=0, open=0
    uc.mem_write(0x467AFFF0, struct.pack(">I", 0))
    uc.mem_write(0x468D8018, struct.pack(">I", 0))
    uc.mem_write(0x468D8030, struct.pack(">I", 0))

    EV = 0x40F10200

    def set_held(*keys):
        m = 0
        for k in keys:
            m |= 1 << k
        uc.mem_write(HELD_MASK, struct.pack(">I", m))

    def set_machine(mid):
        buf = bytearray(32)
        struct.pack_into(">H", buf, 18, mid << 8)
        uc.mem_write(PARAM_BUF, bytes(buf))

    ev_ts = [1000]
    def call_key(code, flags):
        ev_ts[0] += 100
        uc.mem_write(EV, struct.pack(">6I", 0x400FC20C, 0, ev_ts[0], code, flags, 0))
        sp = STACK - 8
        uc.mem_write(sp, struct.pack(">II", RET_PC, EV))
        uc.reg_write(UC_M68K_REG_A7, sp)
        uc.emu_start(syms["fix_fc_key"], RET_PC, count=50000)
        r = uc.reg_read(UC_M68K_REG_D0)
        ev_out = struct.unpack(">6I", uc.mem_read(EV, 24))
        return r, ev_out[3], ev_out[4]

    def call_turn(enc):
        uc.mem_write(EV, struct.pack(">6I", 0x400FBEBC, 0, 0, enc, 0, 0))
        sp = STACK - 8
        uc.mem_write(sp, struct.pack(">II", RET_PC, EV))
        uc.reg_write(UC_M68K_REG_A7, sp)
        uc.emu_start(syms["fix_fc_turn"], RET_PC, count=50000)
        return uc.reg_read(UC_M68K_REG_D0)

    # Case A: Sample Wizard (machine 6), TAP SETTINGS + MACHINES (no SWEEP)
    set_machine(6)
    set_held(13, 5)
    r1, _, _ = call_key(5, 1)
    assert r1 == 1, f"Wizard press should be swallowed initially, got {r1}"
    set_held(13)  # MACHINES released, SETTINGS still held
    r2, c2, f2 = call_key(5, 0)
    assert r2 == 0 and c2 == 5 and f2 == 1, f"Wizard tap release should emit press (0,5,1), got {(r2,c2,f2)}"
    # Repeated getCode(e) calls on the SAME KeyEvent must NOT re-swallow!
    sp = STACK - 8
    uc.mem_write(sp, struct.pack(">II", RET_PC, EV))
    uc.reg_write(UC_M68K_REG_A7, sp)
    uc.emu_start(syms["fix_fc_key"], RET_PC, count=50000)
    assert uc.reg_read(UC_M68K_REG_D0) == 0, "Repeated getCode(e) re-swallowed emitted press!"

    # Case B: Sample Wizard (machine 6), HOLD SETTINGS + MACHINES + turn SWEEP
    uc.mem_write(0x468D8030, struct.pack(">I", 0))
    set_held(13, 5)
    r3, _, _ = call_key(5, 1)
    assert r3 == 1
    rt = call_turn(6)  # SWEEP encoder
    assert rt == 1, f"Wizard filter turn should return 1, got {rt}"
    set_held(13)
    r4, _, _ = call_key(5, 0)
    assert r4 == 1, f"Wizard release after SWEEP should stay swallowed (1), got {r4}"

    # Case C: Non-Wizard machine (machine 0 = Kick), TAP SETTINGS + MACHINES
    uc.mem_write(0x468D8030, struct.pack(">I", 0))
    set_machine(0)
    set_held(13, 5)
    assert call_key(5, 1)[0] == 1
    set_held(13)
    assert call_key(5, 0)[0] == 1


def test_128_trig_select_grid_gate(spans, syms):
    uc = make_uc(spans)
    STACK, RET_PC = 0x40F80000, 0x40F00FF0
    uc.mem_write(RET_PC, b"\x4e\x71\x4e\x71")

    HELD_MASK = 0x40F10000
    GRID_FLAG = 0x40F10004
    LIVE_FLAG = 0x40F10008
    # Stub OS_HELD (0x4007faf4)
    uc.mem_write(0x4007FAF4, bytes.fromhex("202f0004223940f10000010156c00280000000014e75"))
    # Stub UIStates (0x400cf9a8) -> return 0x40f10100
    uc.mem_write(0x400CF9A8, b"\x20\x3c" + struct.pack(">I", 0x40F10100) + b"\x4e\x75")
    # Stub isGridRec (0x4006b978) -> return *(u32*)GRID_FLAG
    uc.mem_write(0x4006B978, b"\x20\x39" + struct.pack(">I", GRID_FLAG) + b"\x4e\x75")
    # Stub isLiveRec (0x4006bb18) -> return *(u32*)LIVE_FLAG
    uc.mem_write(0x4006BB18, b"\x20\x39" + struct.pack(">I", LIVE_FLAG) + b"\x4e\x75")

    def call_gate(track_held, grid, live):
        uc.mem_write(HELD_MASK, struct.pack(">I", (1 << 2) if track_held else 0))
        uc.mem_write(GRID_FLAG, struct.pack(">I", grid))
        uc.mem_write(LIVE_FLAG, struct.pack(">I", live))
        sp = STACK - 8
        uc.mem_write(sp, struct.pack(">II", RET_PC, 2))
        uc.reg_write(UC_M68K_REG_A7, sp)
        uc.emu_start(syms["fix_ts_enter_gate"], RET_PC, count=20000)
        return uc.reg_read(UC_M68K_REG_D0)

    assert call_gate(True, 0, 0) == 0, "Grid Rec OFF: must NOT enter Trig Select (Fill Latch preserved)"
    assert call_gate(True, 1, 1) == 0, "Live Rec ON: must NOT enter Trig Select"
    assert call_gate(False, 1, 0) == 0, "TRACK not held: must NOT enter Trig Select"
    assert call_gate(True, 1, 0) == 1, "Grid Rec ON + TRACK held: MUST enter Trig Select"


def test_midi_thru_intact(spans):
    uc = make_uc(spans)
    for addr in (0x4000154A, 0x4000156A, 0x40001590):
        assert bytes(uc.mem_read(addr, 6)) == bytes.fromhex("4eb940192c14"), f"MIDI gate {addr:#x} altered"
    assert bytes(uc.mem_read(0x4003560A, 6)) == bytes.fromhex("4ef940192ba4"), "MIDI key hook altered"


def main():
    build_dir = ROOT / "build" / "release308"
    manifest = json.loads((build_dir / "manifest.json").read_text())
    for key, info in manifest.items():
        syx_path = build_dir / info["file"]
        spans = load_308(syx_path)
        syms = info["fix308"]["symbols"]
        test_125_delay(spans)
        test_127_wizard_shortcut(spans, syms)
        test_128_trig_select_grid_gate(spans, syms)
        test_midi_thru_intact(spans)
        print(f"PASS [{key}] {info['file']} (#125, #127, #128, MIDI OUT+THRU)", flush=True)


if __name__ == "__main__":
    main()
