"""Build Supermodel 3.08 (fixes #125, #127, #128) from verified 3.07 images."""
from pathlib import Path
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from mtlib import aplib, container
from mtlib.syx import unwrap, wrap, BYTES_PER_MSG
import aplib_grow
from bootstrap205_assets import pack as boot_pack
from removal_assets300 import compact_zero_runs
import gen_boot_supermodel as G

BASE = 0x40000400
ORIGIN = 0x46947000
MAX_BYTES = 0x1000
TITLE_BODY = G.BODY  # 0x40053a6c

EDITIONS = [
    ("full",          False, "Supermodel_Full_3.07_a55aa1349299.syx",          "Supermodel_Full_3.08"),
    ("lite",          True,  "Supermodel_Lite_3.07_64b57d5a9f44.syx",          "Supermodel_Lite_3.08"),
    ("optional_full", False, "Supermodel_Optional_Full_3.07_e61d55997579.syx", "Supermodel_Optional_Full_3.08"),
    ("optional_lite", True,  "Supermodel_Optional_Lite_3.07_90180ad5985e.syx", "Supermodel_Optional_Lite_3.08"),
]


def find_cross():
    for cand in (
        r"D:\Supermodel-workspace\Redux-Windows-V941\toolchain\bin\m68k-elf-",
        r"D:\Supermodel-workspace\Redux-Windows-V940\toolchain\bin\m68k-elf-",
    ):
        if Path(cand + "gcc.exe").exists():
            return cand, ".exe"
    for cand in ("m68k-elf-", "m68k-linux-gnu-"):
        if shutil.which(cand + "gcc"):
            return cand, ""
    raise RuntimeError("No m68k cross-compiler found")


def compile_title(version, lite, out_dir, cross, ext):
    digits = {
        "1": ["00100", "01100", "00100", "00100", "00100", "00100", "01110"],
        "2": ["01110", "10001", "00001", "00010", "00100", "01000", "11111"],
        "3": ["11110", "00001", "00001", "01110", "00001", "00001", "11110"],
        "4": ["00010", "00110", "01010", "10010", "11111", "00010", "00010"],
        "5": ["11111", "10000", "10000", "11110", "00001", "00001", "11110"],
        "6": ["01110", "10000", "10000", "11110", "10001", "10001", "01110"],
        "7": ["11111", "00001", "00010", "00100", "01000", "01000", "01000"],
        "8": ["01110", "10001", "10001", "01110", "10001", "10001", "01110"],
        "-": ["00000", "00000", "00000", "11111", "00000", "00000", "00000"],
    }
    G.FONT.update(digits)
    edition = ("LITE " if lite else "") + version.upper()
    ec, ee = G.columns(edition, 1)
    consts = dict(
        NF=G.NF, TITLE_X=G.TITLE_X, TITLE_Y=G.TITLE_Y, TITLE_H=G.TITLE_H,
        TITLE_START=G.TITLE_START, TITLE_COUNT=len(G.TITLE), TITLE_WIDTH=len(G.TC),
        LINE_START=G.LINE_START, LINE_Y=G.LINE_Y, CREDIT_X=G.CREDIT_X,
        CREDIT_Y=G.CREDIT_Y, CREDIT_H=G.CREDIT_H, CREDIT_START=G.CREDIT_START,
        CREDIT_COUNT=len(G.CREDIT), EDITION_ENABLED=1, EDITION_X=(128 - len(ec)) // 2,
        EDITION_Y=54, EDITION_H=7, EDITION_START=56, EDITION_COUNT=len(edition),
    )
    assert len(ec) <= 118 and 56 + 2 * (len(edition) - 1) < G.NF
    (out_dir / "supermodel.inc").write_text("".join(f".equ {k},{v}\n" for k, v in consts.items()))
    data = ""
    for name, cols, ends in (("title", G.TC, G.TE), ("credit", G.CC, G.CE), ("edition", ec, ee)):
        data += name + "_ends: .byte " + ",".join(map(str, ends)) + "\n.balign 2\n" + name + "_cols: .word " + ",".join(map(str, cols)) + "\n"
    (out_dir / "supermodel_data.inc").write_text(data)
    obj = out_dir / "title308.o"
    elf = out_dir / "title308.elf"
    binary = out_dir / "title308.bin"
    subprocess.run([cross + "as" + ext, "-march=cfv4e", "-I", str(out_dir), str(ROOT / "tools/machines/boot_supermodel/boot_supermodel.S"), "-o", str(obj)], check=True)
    subprocess.run([cross + "ld" + ext, "-T", str(ROOT / "tools/machines/boot_anim/boot_anim.ld"), "--no-warn-rwx-segments", "-o", str(elf), str(obj)], check=True)
    subprocess.run([cross + "objcopy" + ext, "-O", "binary", "-j", ".anim", str(elf), str(binary)], check=True)
    code = binary.read_bytes()
    assert len(code) <= G.BODY_END - G.BODY, (len(code), G.BODY_END - G.BODY)
    return dict(
        name="Supermodel Lite" if lite else "Supermodel",
        version=version,
        edition=edition,
        code=G.BODY,
        code_bytes=len(code),
        sha256=hashlib.sha256(code).hexdigest(),
        native_os_protocol_version_unchanged=True,
        hardware_tested=False,
    ), code


def read_span_bytes(records, addr, size):
    for a, raw_len, data in records:
        if raw_len & 0x80000000:
            continue
        if a <= addr and addr + size <= a + len(data):
            off = addr - a
            return bytes(data[off : off + size])
    raise KeyError(f"Address {addr:#x}..{addr+size:#x} not found in spans")


def patch_span_bytes(records, addr, expected, replacement):
    assert len(expected) == len(replacement)
    for a, raw_len, data in records:
        if raw_len & 0x80000000:
            continue
        if a <= addr and addr + len(expected) <= a + len(data):
            off = addr - a
            got = bytes(data[off : off + len(expected)])
            assert got == expected, f"Mismatch at {addr:#x}: got {got.hex()}, expected {expected.hex()}"
            data[off : off + len(replacement)] = replacement
            return
    raise KeyError(f"Address {addr:#x} not found in spans")


def compile_fix308(syms, out_dir, cross, ext):
    ld = out_dir / "fix308.ld"
    obj = out_dir / "fix308.o"
    elf = out_dir / "fix308.elf"
    raw = out_dir / "fix308.bin"
    ld.write_text(
        "".join(f"{k} = {v:#x};\n" for k, v in syms.items())
        + f"SECTIONS {{ .fix308 {ORIGIN:#x} : {{ *(.text*) *(.rodata*) *(.data*) . = ALIGN(4); }} .bss (NOLOAD) : {{ *(.bss*) *(COMMON) . = ALIGN(4); fix308_end = .; }} }}\n"
    )
    subprocess.run(
        [
            cross + "gcc" + ext, "-mcpu=54418", "-O2", "-ffreestanding", "-fno-builtin",
            "-fno-pic", "-fno-stack-protector", "-fno-tree-loop-distribute-patterns",
            "-Wall", "-Wextra", "-Werror", "-c",
            str(ROOT / "tools/machines/fix308/fix308.c"), "-o", str(obj),
        ],
        check=True,
    )
    subprocess.run([cross + "ld" + ext, "-T", str(ld), "--no-warn-rwx-segments", "-o", str(elf), str(obj)], check=True)
    subprocess.run([cross + "objcopy" + ext, "-O", "binary", str(elf), str(raw)], check=True)
    nm_out = subprocess.check_output([cross + "nm" + ext, str(elf)], text=True)
    out_syms = {}
    for line in nm_out.splitlines():
        parts = line.split()
        if len(parts) == 3:
            out_syms[parts[2]] = int(parts[0], 16)
    blob = raw.read_bytes()
    blob += bytes((-len(blob)) & 3)
    end_addr = out_syms["fix308_end"]
    assert ORIGIN + len(blob) <= end_addr <= ORIGIN + MAX_BYTES, (hex(ORIGIN + len(blob)), hex(end_addr))
    return blob, out_syms


def jmp(addr):
    return b"\x4e\xf9" + struct.pack(">I", addr)


def jsr(addr):
    return b"\x4e\xb9" + struct.pack(">I", addr)


def build_edition(key, lite, in_name, out_prefix, out_root, cross, ext):
    in_path = ROOT / "docs/flasher" / in_name
    out_dir = out_root / key
    out_dir.mkdir(parents=True, exist_ok=True)

    stream, syx_meta = unwrap(in_path.read_bytes())
    c = container.parse(stream)
    s3 = [s for s in c["sections"] if s["id"] == 3][0]
    img, ops = aplib.depack(c["blob"][s3["off"] : s3["off"] + s3["size"]], bootstrap_gap=0x1FFC00)
    orig_img = bytes(img)
    img = bytearray(img)

    idx = img.find(b"SMCLEAN1")
    assert idx != -1
    hdr = list(struct.unpack_from(">10I", img, idx + 8))
    pay_off = idx + 4096
    n_spans = struct.unpack_from(">I", img, pay_off)[0]

    # Parse all existing SMCLEAN1 spans (preserving raw_len including delta-16 bit 31!)
    records = []
    for i in range(n_spans):
        a, raw_len, off = struct.unpack_from(">III", img, pay_off + 4 + 12 * i)
        byte_len = ((raw_len & 0x7FFFFFFF) // 2) if (raw_len & 0x80000000) else raw_len
        data = bytearray(img[pay_off + off : pay_off + off + byte_len])
        assert not (a < ORIGIN + MAX_BYTES and ORIGIN < a + (raw_len & 0x7FFFFFFF)), f"Overlap with {ORIGIN:#x}: {a:#x}"
        records.append((a, raw_len, data))

    # Extract per-edition sf_eco_delay external symbols
    def u32(addr):
        return struct.unpack(">I", read_span_bytes(records, addr, 4))[0]

    eco_syms = dict(
        ed_line=0x46980000,
        ed_crstate=u32(0x467A144A) - 16,
        ed_native_active=u32(0x467A1458),
        ed_panic=u32(0x467A1462),
        ed_pots_active=u32(0x467A1550),
        ed_pots_gain=u32(0x467A1556),
        ed_pots_prior=u32(0x467A156A),
        ed_pots_reset=u32(0x467A1582),
        ed_native=u32(0x467A1598),
        ed_sidechain=u32(0x467A1AA2),
    )
    assert eco_syms["ed_crstate"] == 0x467FE000
    assert eco_syms["ed_native_active"] == 0x4680C990
    assert eco_syms["ed_native"] == 0x467FC2C4
    assert eco_syms["ed_sidechain"] == 0x46835FF0

    blob, out_syms = compile_fix308(eco_syms, out_dir, cross, ext)

    # Patch #125: sf_eco_leave & sf_eco_delay
    patch_span_bytes(records, 0x467A1408, bytes.fromhex("42b9467a2034"), jmp(out_syms["fix_eco_leave"]))
    patch_span_bytes(records, 0x467A1440, bytes.fromhex("4fefff9c48d7"), jmp(out_syms["fix_eco_delay"]))

    # Patch #127: fc_turn_real & fc_key_real thunks + wrapper call
    patch_span_bytes(records, 0x468D0000, jmp(0x468D1116), jmp(out_syms["fix_fc_turn"]))
    patch_span_bytes(records, 0x468D0030, jmp(0x468D1000), jmp(out_syms["fix_fc_key"]))
    patch_span_bytes(records, 0x468D004C, jsr(0x468D1000), jsr(out_syms["fix_fc_key"]))

    # Patch #128: Trig Select TSK enter TRACK check -> Grid Record gate
    patch_span_bytes(records, 0x4692403C, jsr(0x4007FAF4), jsr(out_syms["fix_ts_enter_gate"]))

    # Patch HALL, ROOM, RING MOD trampolines for sub-LSB noise-floor gate
    patch_span_bytes(records, 0x46701094, jmp(0x46832966), jmp(out_syms["fix_hall_wrap"]))
    patch_span_bytes(records, 0x467010C2, jmp(0x46832966), jmp(out_syms["fix_hall_wrap"]))
    patch_span_bytes(records, 0x46701058, jmp(0x468069FA), jmp(out_syms["fix_room_wrap"]))
    patch_span_bytes(records, 0x46701086, jmp(0x468069FA), jmp(out_syms["fix_room_wrap"]))
    patch_span_bytes(records, 0x467010D0, jmp(0x468308EE), jmp(out_syms["fix_ring_wrap"]))
    patch_span_bytes(records, 0x467010FE, jmp(0x468308EE), jmp(out_syms["fix_ring_wrap"]))

    # Patch Sequencer Directions midi12_cycle_direction
    patch_span_bytes(records, 0x46938032, bytes.fromhex("2f02226f0008"), jmp(out_syms["fix_cycle_direction"]))

    # Append fix308 payload span (aligned to 4 bytes)
    records.append((ORIGIN, len(blob), bytearray(blob)))

    # Update startup title to 3.08 / LITE 3.08
    title_meta, title_code = compile_title("3.08", lite, out_dir, cross, ext)
    title_off = TITLE_BODY - BASE
    # Zero the full body region up to BODY_END? No, keep original trailing padding intact, overwrite len(title_code)
    # Wait: 3.07 title was 794 bytes (full) or 838 bytes (lite); 3.08 has exact same char count as 3.07!
    img[title_off : title_off + len(title_code)] = title_code

    # Rebuild SMCLEAN1 payload
    table_size = 4 + 12 * len(records)
    cursor = table_size
    new_table = bytearray(struct.pack(">I", len(records)))
    new_body = bytearray()
    for a, raw_len, data in records:
        assert a % 4 == 0 and len(data) % 4 == 0
        new_table += struct.pack(">III", a, raw_len, cursor)
        new_body += data
        cursor += len(data)
    new_payload = bytes(new_table + new_body)

    # Update SMCLEAN1 header (packed_len, payload_len, num_spans)
    hdr[6] = len(new_payload)
    hdr[7] = len(new_payload)
    hdr[8] = len(records)
    struct.pack_into(">10I", img, idx + 8, *hdr)

    new_img = bytes(img[:pay_off]) + new_payload
    main_sha = hashlib.sha256(new_img).hexdigest()

    # Recompress with aplib_grow: reuse 3.07 ops for native prefix [0..idx), recompress SMCLEAN1 tail [idx..)
    prefix_ops = []
    for kind, pos, off, n in ops:
        if pos >= idx:
            break
        if kind == aplib.LITERAL:
            prefix_ops.append((kind, pos, off, n))
        elif pos + n <= idx:
            prefix_ops.append((kind, pos, off, n))
        else:
            for k in range(pos, idx):
                prefix_ops.append((aplib.LITERAL, k, 0, 1))
            break
    dirty = bytearray(len(new_img))
    for i in range(idx):
        if orig_img[i] != new_img[i]:
            dirty[i] = 1
    for i in range(idx, len(new_img)):
        dirty[i] = 1
    stored = aplib_grow.repack_grow(
        new_img, prefix_ops, bytes(dirty), idx,
        tail_candidates=16, tail_history=True, tail_window=16777216, tail_minimum=3,
    )
    stored = compact_zero_runs(stored)
    stored, packing = boot_pack(stored, preserve_short=True)
    check_img, _ = aplib.depack(stored, bootstrap_gap=0x1FFC00)
    assert check_img == new_img, "aPLib round-trip mismatch!"

    # Recover HMAC key from container sections
    plains = []
    for sec in c["sections"]:
        try:
            plains.append(aplib.depack(c["blob"][sec["off"] : sec["off"] + sec["size"]], bootstrap_gap=0x1FFC00)[0])
        except Exception:
            try:
                plains.append(aplib.depack(c["blob"][sec["off"] : sec["off"] + sec["size"]])[0])
            except Exception:
                pass
    hmac_key = container.find_key(plains, c["blob"][:-32], c["blob"][-32:])
    assert hmac_key, "Failed to recover HMAC key!"

    rebuilt = container.rebuild(c, {3: stored}, hmac_key)
    assert len(rebuilt) <= 0x1C0000, (len(rebuilt), 0x1C0000)
    syx_bytes = wrap(container.build_stream(rebuilt, BYTES_PER_MSG), syx_meta["product"], syx_meta["start_seq"])
    syx_sha = hashlib.sha256(syx_bytes).hexdigest()
    out_name = f"{out_prefix}_{syx_sha[:12]}.syx"
    out_path = out_root / out_name
    out_path.write_bytes(syx_bytes)

    result = dict(
        edition=key,
        file=out_name,
        syx_bytes=len(syx_bytes),
        container_bytes=len(rebuilt),
        syxSha256=syx_sha,
        mainOsSha=main_sha,
        startup_title=title_meta,
        fix308=dict(
            origin=ORIGIN,
            code_bytes=len(blob),
            end=out_syms["fix308_end"],
            symbols={k: v for k, v in out_syms.items() if k.startswith("fix_") or k == "fix308_end"},
        ),
        packing=packing,
    )
    print(f"[{key}] {out_name}  syx={len(syx_bytes)}  container={len(rebuilt):#x}  mainSha={main_sha[:12]}  fix={len(blob)}B", flush=True)
    return result


def main():
    out_root = ROOT / "build" / "release308"
    out_root.mkdir(parents=True, exist_ok=True)
    cross, ext = find_cross()
    if ext:
        os.environ["PATH"] = str(Path(cross).parent) + os.pathsep + os.environ.get("PATH", "")
    print(f"Using toolchain: {cross}gcc{ext}", flush=True)
    results = {}
    for key, lite, in_name, out_prefix in EDITIONS:
        results[key] = build_edition(key, lite, in_name, out_prefix, out_root, cross, ext)
    (out_root / "manifest.json").write_text(json.dumps(results, indent=2) + "\n")
    print("Wrote", out_root / "manifest.json", flush=True)


if __name__ == "__main__":
    main()
