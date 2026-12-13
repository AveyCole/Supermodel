#!/usr/bin/env python3
"""Banc portable de la boucle des voix : PCM et instructions par bloc, OS 1.13 d'origine contre une image Supermodel.

Les deux .syx sont demarres a froid par leur propre code (portable.Booted), puis la vraie boucle des voix tourne bloc
par bloc (32 trames) dans le scenario de tools/emu/test_stock_machine_parity.py : pistes 1-6 sur les machines natives
0..5 (KICK SNARE METAL PERC TONE CHORD), note 60, PUNCH, Decay 110, autres parametres a 64, Attack/Filtre/Resonance a
0/32512/0, trig des six pistes au bloc 0, 40 blocs. Mesures :

  - PCM : ecart maximal par piste et par bloc (stock - image), crete par piste (> 100000 exige) ;
  - instructions executees par bloc dans 0x400a7d4a (detours de l'image compris), stock et image, comme
    tools/emu/measure_stock_voice_cost.py ; et, pour l'image, par la cible reelle de l'appel de la fonction audio
    (jsr a 0x4005981e : 0x400a7d4a d'origine, une enveloppe dans les images Supermodel) ;
  - controle du banc : l'OS d'origine demarre ici et le moteur historique mcengine (test_model_tg.engine) donnent le
    meme PCM et le meme nombre d'instructions a chaque bloc ;
  - cout par piste : trig d'une seule piste (les autres voix au repos), --track-blocks blocs ;
  - diagnostic : une piste qui differe et dont la machine a un detour connu (DETOURS) est rejouee avec ce detour
    remis aux octets d'origine ; si elle redevient identique, l'ecart vient de ce code et non du banc.

    .venv/bin/python tools/emu/bench/voice_parity.py \\
        --image docs/flasher/Supermodel_Full_3.08_6786ab1d8e7b.syx --stock firmware/model-cycles_OS1.13.syx \\
        --output build/bench/stock-parity-308.json

Environ 2 minutes sur un Mac Apple Silicon. Sortie non nulle si une verification echoue (crete, controle du banc,
ecart PCM non explique ; tout ecart avec --strict). Ce sont des instructions Unicorn, pas des cycles : README.md.
"""
import argparse
import json
import pathlib
import struct
import sys
import time

import numpy as np

HERE = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent), str(HERE.parent.parent)]
ROOT = HERE.parents[2]

import portable as P                        # noqa: E402
import mcengine as E                        # noqa: E402
from unicorn import m68k_const as C         # noqa: E402

NAMES = ["KICK", "SNARE", "METAL", "PERC", "TONE", "CHORD"]
# Detours connus d'une machine native : (va, longueur, explication). Le contrefactuel y remet les octets d'origine.
DETOURS = {
    5: [(0x400a8906, 6, "CHORD : oscillateur chord_fast (tools/machines/chord_cpu/oscillator.S) compile avec "
                        "CHORD_ECO_LOOKUP, lecture de table d'onde sans interpolation lineaire entre deux echantillons "
                        "(tools/quality311.py, tools/sram_audio337.py) ; le chemin d'origine 0x400a890c interpole")],
}
FAIL = []


def check(ok, msg):
    print(("  ok    " if ok else "  ECHEC ") + msg, flush=True)
    if not ok:
        FAIL.append(msg)


def scenario(eng, uc, params_base):
    """Scenario de test_stock_machine_parity.py, plus les gains de mixeur de test_model_tg.engine."""
    for t in range(6):
        eng.set(t, machine=t, note=60, pitch=64, finetune=64, color=64, shape=64, sweep=64, contour=64, decay=110,
                punch=1, gate=0)
        uc.mem_write(params_base + 14 + 66 * t + 46, struct.pack(">3H", 0, 32512, 0))
        uc.mem_write(P.TRACK_LEVEL + 2 * t, struct.pack(">H", 127 << 8))
        uc.mem_write(P.MIX_GAIN + 4 * t, struct.pack(">I", 0x20000000))


def booted(path, label, patches=()):
    b = P.Booted(path, label, patches)
    scenario(b, b.uc, P.PARAMS)
    return b


def call_target(b):
    raw = bytes(b.uc.mem_read(P.VOICE_CALL, 6))
    assert raw[:2] == b"\x4e\xb9", raw.hex()
    return struct.unpack(">I", raw[2:])[0]


def run(b, blocks, trig, entry=E.VOICE_LOOP):
    outs, counts = [], []
    for k in range(blocks):
        pcm, n = b.block(trig if k == 0 else 0, entry=entry)
        outs.append(pcm)
        counts.append(n)
    assert not b.unmapped, (b.label, [(hex(a), hex(c)) for a, c in b.unmapped[:4]])
    return np.stack(outs), counts


def stats(counts, first_steady=2):
    steady = counts[first_steady:]
    return dict(attack_block0=counts[0], block1=counts[1], steady_blocks=f"{first_steady}..{len(counts) - 1}",
                steady_mean=round(float(np.mean(steady)), 1), steady_min=int(min(steady)), steady_max=int(max(steady)),
                total=int(sum(counts)))


def peaks(pcm):
    return [int(x) for x in np.max(np.abs(pcm), axis=(0, 2))]


def reference(stock_main, blocks, trig):
    """Moteur historique (mcengine via test_model_tg.engine, EMAC etendue comme test_wizard_playback)."""
    import emac
    import emac_state
    import test_model_tg as TG
    saved = emac.EMAC
    emac.EMAC = emac_state.ExtendedEMAC
    try:
        ref = TG.engine(stock_main)
    finally:
        emac.EMAC = saved
    ref.count_instructions()
    scenario(ref, ref.uc, E.PARAMS)
    outs, counts = [], []
    for k in range(blocks):
        ref.instructions = 0
        ref.uc.reg_write(C.UC_M68K_REG_SR, 0x2700)
        outs.append(ref.block(trig if k == 0 else 0))
        counts.append(ref.instructions)
    return np.stack(outs), counts


def known_hashes(image_path):
    """Hash attendu du MAIN OS de l'image, si docs/flasher/BUILD.json la decrit (sinon None)."""
    try:
        meta = json.loads((ROOT / "docs/flasher/BUILD.json").read_text(encoding="utf-8"))
    except OSError:
        return None
    if pathlib.Path(image_path).name in (meta.get("fixed_image"), meta.get("approved_source")):
        return meta.get("main_os_sha256")
    return None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--image", type=pathlib.Path, required=True, help="image a mesurer (.syx Supermodel)")
    ap.add_argument("--stock", type=pathlib.Path, required=True, help="model-cycles_OS1.13.syx officiel")
    ap.add_argument("--output", type=pathlib.Path, required=True, help="resultat JSON")
    ap.add_argument("--blocks", type=int, default=40)
    ap.add_argument("--track-blocks", type=int, default=12, help="blocs par piste seule (0 : pas de mesure par piste)")
    ap.add_argument("--no-reference", action="store_true", help="sauter le controle contre mcengine")
    ap.add_argument("--strict", action="store_true", help="tout ecart PCM est un echec, meme explique")
    a = ap.parse_args()
    t0 = time.time()
    trig = 0x3f
    device = json.loads((ROOT / "tweaks/model-cycles_OS1.13/device.json").read_text(encoding="utf-8"))

    print("Demarrage a froid natif (0x4000052c -> 0x40000542) et init audio 0x4005974c", flush=True)
    stock = booted(a.stock, "stock")
    check(stock.main_os_sha256 == device["section_sha256"],
          f"OS d'origine : section 3 SHA-256 {stock.main_os_sha256[:12]}… = device.json")
    if FAIL:
        sys.exit("refus : ce n'est pas le MAIN OS 1.13 officiel")
    check(stock.layout is None, "OS d'origine : pas de SMCLEAN1")
    img = booted(a.image, "image")
    expect = known_hashes(a.image)
    if expect:
        check(img.main_os_sha256 == expect, f"image : MAIN OS SHA-256 {img.main_os_sha256[:12]}… = docs/flasher/BUILD.json")
    if img.layout:
        sc = img.span_check
        check(sc["words_different"] == 0,
              f"image : {sc['spans']} segments SMCLEAN1 ({sc['raw']} bruts, {sc['delta16']} delta-16, {sc['bytes']} octets)"
              " poses par son chargeur, identiques au decodage Python")
    entry = call_target(img)
    check(call_target(stock) == E.VOICE_LOOP, "OS d'origine : la fonction audio appelle 0x400a7d4a")
    print(f"  image : la fonction audio appelle {entry:#x} ; 0x400a7d4a commence par {bytes(img.uc.mem_read(E.VOICE_LOOP, 6)).hex()}",
          flush=True)

    print(f"Parite : {a.blocks} blocs, trig des six pistes au bloc 0", flush=True)
    s_pcm, s_n = run(stock, a.blocks, trig)
    i_pcm, i_n = run(img, a.blocks, trig)
    wrap = None
    if entry != E.VOICE_LOOP:
        w = booted(a.image, "image-appel")
        w_pcm, w_n = run(w, a.blocks, trig, entry=entry)
        wrap = dict(entry=hex(entry), pcm_identical_to_voice_loop=bool(np.array_equal(w_pcm, i_pcm)),
                    instructions=w_n, summary=stats(w_n))
        check(np.array_equal(w_pcm, i_pcm), f"image : meme PCM par {entry:#x} que par 0x400a7d4a")
    diff = np.max(np.abs(s_pcm - i_pcm), axis=2)            # blocs x pistes
    s_peak, i_peak = peaks(s_pcm), peaks(i_pcm)
    check(all(p > 100000 for p in s_peak) and all(p > 100000 for p in i_peak),
          f"cretes > 100000 : stock {s_peak}, image {i_peak}")
    differing = [t for t in range(6) if diff[:, t].any()]
    for t in range(6):
        print(f"  piste {t + 1} {NAMES[t]:5s} ecart max {int(diff[:, t].max()):>10d}  crete stock {s_peak[t]:>10d} "
              f"image {i_peak[t]:>10d}", flush=True)

    ref_check = None
    if not a.no_reference:
        r_pcm, r_n = reference(stock.image, a.blocks, trig)
        same = bool(np.array_equal(r_pcm, s_pcm)) and r_n == s_n
        ref_check = dict(engine="mcengine via test_model_tg.engine (image statique, EMAC desassemblee a l'avance)",
                         pcm_identical=bool(np.array_equal(r_pcm, s_pcm)), instructions_identical=r_n == s_n,
                         instructions=r_n)
        check(same, "controle du banc : OS d'origine demarre ici = mcengine historique (PCM et instructions, chaque bloc)")

    diagnostics = []
    for t in differing:
        for va, n, why in DETOURS.get(t, []):
            here = bytes(img.uc.mem_read(va, n))
            orig = stock.image[va - P.BASE:va - P.BASE + n]
            if here == orig:
                continue
            cf = booted(a.image, f"contrefactuel-{t}", patches=[(va, orig)])
            c_pcm, c_n = run(cf, a.blocks, trig)
            c_diff = np.max(np.abs(s_pcm - c_pcm), axis=(0, 2))
            explained = not c_diff.any()
            diagnostics.append(dict(track=t + 1, machine=NAMES[t], detour=hex(va), image_bytes=here.hex(),
                                    stock_bytes=orig.hex(), why=why,
                                    max_difference_with_detour_reverted=[int(x) for x in c_diff],
                                    all_tracks_identical_with_detour_reverted=explained,
                                    instructions_with_detour_reverted=c_n, summary=stats(c_n)))
            check(explained, f"piste {t + 1} {NAMES[t]} : detour {va:#x} remis a l'origine -> six pistes identiques "
                             "au stock (l'ecart vient de ce code, pas du banc)")
    unexplained = [t + 1 for t in differing
                   if not any(d["track"] == t + 1 and d["all_tracks_identical_with_detour_reverted"] for d in diagnostics)]
    check(not unexplained, f"aucun ecart PCM inexplique (pistes qui different : {[t + 1 for t in differing]})")
    if a.strict:
        check(not differing, "--strict : PCM identique sur les six pistes")

    per_track = []
    if a.track_blocks:
        print(f"Cout par piste seule : {a.track_blocks} blocs", flush=True)
        for t in range(6):
            sp_, sn = run(booted(a.stock, f"stock-{t}"), a.track_blocks, 1 << t)
            ip_, in_ = run(booted(a.image, f"image-{t}"), a.track_blocks, 1 << t)
            d = int(np.max(np.abs(sp_ - ip_)))
            per_track.append(dict(track=t + 1, machine=NAMES[t], trig_mask=1 << t, pcm_max_difference=d,
                                  peak_stock=int(np.max(np.abs(sp_[:, t]))), peak_image=int(np.max(np.abs(ip_[:, t]))),
                                  stock=sn, image=in_, stock_summary=stats(sn), image_summary=stats(in_)))
            print(f"  piste {t + 1} {NAMES[t]:5s} stock {sn[0]:>6d} / {np.mean(sn[2:]):8.1f}   image {in_[0]:>6d} / "
                  f"{np.mean(in_[2:]):8.1f}   (bloc 0 / regime)  ecart PCM {d}", flush=True)

    ss, si = stats(s_n), stats(i_n)
    print(f"Instructions par bloc, six pistes : bloc 0 stock {ss['attack_block0']} image {si['attack_block0']} ; "
          f"regime moyen stock {ss['steady_mean']} image {si['steady_mean']} "
          f"({100 * (si['steady_mean'] / ss['steady_mean'] - 1):+.1f} %)", flush=True)
    rows = [dict(block=k, trig_mask=trig if k == 0 else 0, stock_instructions=s_n[k], image_instructions=i_n[k],
                 image_call_site_instructions=(wrap["instructions"][k] if wrap else i_n[k]),
                 pcm_max_difference=[int(x) for x in diff[k]],
                 stock_peak=[int(x) for x in np.max(np.abs(s_pcm[k]), axis=1)],
                 image_peak=[int(x) for x in np.max(np.abs(i_pcm[k]), axis=1)]) for k in range(a.blocks)]
    result = dict(
        bench="tools/emu/bench/voice_parity.py",
        scope="vraie boucle des six voix 0x400a7d4a (detours compris), instructions Unicorn ; pas les cycles ColdFire, "
              "ni le cache, ni les attentes bus, ni l'interruption audio complete (mixeur, effets, USB)",
        hardware_tested=False,
        inputs=dict(
            stock=dict(file=a.stock.name, sha256=stock.sha256, main_os_sha256=stock.main_os_sha256),
            image=dict(file=a.image.name, sha256=img.sha256, main_os_sha256=img.main_os_sha256,
                       main_os_sha256_expected=expect, smclean=img.span_check,
                       audio_function_voice_call=hex(entry),
                       voice_loop_entry_bytes=bytes(img.uc.mem_read(E.VOICE_LOOP, 6)).hex())),
        scenario=dict(machines=NAMES, note=60, pitch=64, finetune=64, color=64, shape=64, sweep=64, contour=64,
                      decay=110, punch=1, gate=0, attack_filter_resonance=[0, 32512, 0],
                      track_level_0x40fe4cdc=127 << 8, mix_gain_0x40a78c08=hex(0x20000000), trig_mask_block0=trig,
                      blocks=a.blocks, samples_per_block=32, sample_rate=48000, sr_before_block=hex(0x2700),
                      dma_timers="lus a 0"),
        boot=dict(stock_audio_init_instructions=stock.init_instructions,
                  image_audio_init_instructions=img.init_instructions,
                  emac_sites_decoded=dict(stock=stock.emac_sites, image=img.emac_sites)),
        harness_check=ref_check,
        pcm=dict(max_difference=[int(x) for x in diff.max(axis=0)], identical_tracks=[t + 1 for t in range(6) if t not in differing],
                 differing_tracks=[t + 1 for t in differing], peaks_stock=s_peak, peaks_image=i_peak,
                 peaks_over_100000=all(p > 100000 for p in s_peak + i_peak)),
        instructions=dict(stock=ss, image=si,
                          image_over_stock_steady=round(si["steady_mean"] / ss["steady_mean"], 4),
                          image_over_stock_block0=round(si["attack_block0"] / ss["attack_block0"], 4),
                          image_call_site=wrap),
        diagnostics=diagnostics,
        per_track_alone=per_track,
        blocks=rows,
        failures=FAIL,
        seconds=round(time.time() - t0, 1),
    )
    a.output.parent.mkdir(parents=True, exist_ok=True)
    a.output.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    print(f"Ecrit {a.output} ({result['seconds']} s)", flush=True)
    if FAIL:
        sys.exit(1)


if __name__ == "__main__":
    main()
