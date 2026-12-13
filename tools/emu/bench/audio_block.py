#!/usr/bin/env python3
"""Banc portable du bloc audio complet, par etape : OS 1.13 d'origine contre une image Supermodel.

Les deux .syx sont demarres a froid par leur propre code (portable.Booted). Chaque bloc de 32 trames execute ce que
l'interruption audio 0x40058c5e appelle a 0x40059382 avec son bloc de contexte (11 mots longs, comme fp-44 dans
l'IRQ) : 0x4005979e dans l'OS d'origine, la chaine d'enveloppes de l'image (0x467a02e6 en 3.08) qui finit par
0x4005979e. Le reste de l'IRQ (sequenceur, evenements UI, USB, DMA, regulateur gb_irq_end) n'est pas execute.

Etapes : les sept marqueurs materiels de l'auteur (tools/audio_profile_assets.py, notes/217), memes adresses dans les
deux images (le corps de 0x4005979e est identique, seules les cibles des jsr changent) :

  S  0x4005979e..0x400597ba + 0x400597cc..0x4005980a  lissage des parametres 0x40058474, velocite 0x40056e24, drapeaux
  L  0x400597ba..0x400597cc                           LFO 0x40091ab2
  V  0x4005980a..0x40059824                           boucle des voix 0x400a7d4a
  F  0x40059824..0x40059858                           volume 0x40056d9c, copie des niveaux, 0x40056f58
  X  0x40059858..0x40059878                           0x40056ea8, mixeur 0x400567ba (envois, delay 0x40057488,
                                                      reverb 0x400579c4, retours, sortie)
  R* avant 0x4005979e et apres 0x40059878             partie mesurable de R : enveloppes de l'image et retour ;
                                                      le R materiel couvre aussi tout le reste de l'IRQ

Par etape et par bloc : instructions, part executee en SRAM 0x8000xxxx ou en DDR 0x4xxxxxxx, lignes de 16 octets
distinctes touchees par le code (toutes, et en DDR seulement : celles qui passent par le cache d'instructions).

Scenarios :
  six      : celui de voice_parity.py (six machines natives, note 60, PUNCH, Decay 110), envois a 0, trig au bloc 0 ;
  four     : KICK SNARE METAL CHORD sur les pistes 1-4, envois delay et reverb a 64, PUNCH, trig au bloc 0 ;
             pistes 5-6 (PERC, TONE) jamais declenchees ;
  retrig   : four, redeclenche toutes les 24 blocs (16 ms) alors que les notes sonnent encore ; --retrig-blocks.
  (d) FX par piste, HALL, sidechain de la 3.08 : pas de scenario, voir skipped dans le JSON et README.md.

Pour chaque scenario : PCM des voix (0x80001858 au marqueur F) et sortie du mixeur (0x4a3ed080 + 256 * tampon)
compares stock contre image ; une piste qui differe et dont la machine a un detour connu (voice_parity.DETOURS) est
rejouee avec ce detour remis a l'origine ; si la sortie mixee differe encore, l'image est rejouee avec aussi son chemin
mixeur/FX (MIXFX) remis a l'origine. Controle du banc : sur l'OS d'origine, l'etape V donne le meme PCM et exactement
7 instructions de plus par bloc que voice_parity (boucle seule, memes parametres, memes blocs de chauffe).

    .venv/bin/python tools/emu/bench/audio_block.py \\
        --image docs/flasher/Supermodel_Full_3.08_6786ab1d8e7b.syx --stock firmware/model-cycles_OS1.13.syx \\
        --output build/bench/audio-block-308.json

Instructions Unicorn, pas des cycles ColdFire ni un pourcentage du budget de 90112 ticks : README.md.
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
import voice_parity as VP                   # noqa: E402
import mcengine as E                        # noqa: E402
from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_READ  # noqa: E402
from unicorn import m68k_const as C         # noqa: E402

IRQ = (0x40058c5e, 0x400594ee)               # interruption audio (rte) ; vecteur 0x400002fc
IRQ_CALL = 0x40059382                        # jsr de l'IRQ vers la fonction audio (ou l'enveloppe de l'image)
AUDIO_FN = 0x4005979e
MARKERS = {0x4005979e: "S", 0x400597ba: "L", 0x400597cc: "S", 0x4005980a: "V", 0x40059824: "F", 0x40059858: "X",
           0x40059878: "R"}
STAGES = ("V", "F", "X", "L", "S", "R")
# jsr du corps de 0x4005979e : (adresse du jsr, etape, role)
CALLS = ((0x400597a8, "S", "lissage des parametres"), (0x400597b4, "S", "velocite -> destination"),
         (0x400597c6, "L", "LFO"), (0x4005981e, "V", "boucle des voix"), (0x4005982a, "F", "volume par piste"),
         (0x40059840, "F", "copie des niveaux"), (0x40059852, "F", "0x40056f58 par piste"),
         (0x4005985c, "X", "0x40056ea8"), (0x40059872, "X", "mixeur, envois, delay, reverb, sortie"))
SETTINGS = 0x400449ce                        # defauts des reglages globaux 0x404e9b10 (0x404e9b54 : sortie)
RAW = 0x800015a0                             # ctx[0] : parametres bruts (l'IRQ passe cette adresse)
RAW_SIZE = 524                               # 238 mots lisses + 6 destinations + 6 profondeurs (u32)
SMOOTH = 0x40058474                          # lisse RAW -> 0x8000100c
SMOOTHED = 0x8000100c
LEVEL_NOW, LEVEL_PREV, VELOCITY = 0x40fe4cd0, 0x40fe4c90, 0x40fe4cdc
OUT = 0x4a3ed080                             # sortie du mixeur : OUT + 256 * ctx[40]
CTX = P.SCRATCH + 0x2000
FX_PREP = 0x4005802e                         # preparation des FX (pointeurs du delay, modulation de la reverb) :
#                                              le stock l'appelle du mixeur (0x400567d8, etape X) ; la 3.08 l'appelle
#                                              de l'enveloppe de V 0x401b72c8 ou du delay 0x401b7372 (une fois par bloc)
MIXFX = (0x40056610, 0x40058474)             # du premier helper du mixeur a SMOOTH : etapes F et X, delay, reverb, FX_PREP
EARLY_PREP = (0x401b72ce, bytes.fromhex("4aba001c6612"), bytes.fromhex("6012"))  # 3.08 : tst ; bne -> bra
DMA_BUSY = 0xfc0453de                        # registre lu en boucle par le mixeur avant le delay
DELAY_SEND, REVERB_SEND, PAN = 40, 42, 44    # octets dans le bloc d'une piste (14 + 66 t) : mixeur 0x400568c4/f8
LEVEL = 16384                                # niveau de piste 64 : la somme des six voix ne sature pas la sortie
NAMES = ["KICK", "SNARE", "METAL", "PERC", "TONE", "CHORD"]
FAIL = []


def check(ok, msg):
    print(("  ok    " if ok else "  ECHEC ") + msg, flush=True)
    if not ok:
        FAIL.append(msg)


def region(pc):
    top = pc >> 24
    return "sram" if top == 0x80 else "ddr" if 0x40 <= top <= 0x4f else "other"


class Staged(P.Booted):
    """Booted + attribution de chaque instruction a l'etape du dernier marqueur franchi."""
    stage = None
    prep_ret = None

    def __init__(self, path, label, patches=()):
        super().__init__(path, label, patches)
        self.voices = None
        self.uc.hook_add(UC_HOOK_CODE, self._snap, begin=0x40059824, end=0x40059824)
        # Le mixeur attend la fin du DMA (0x4005697e : bit 4 de 0xfc0453de, ecrit par le code qui lance le transfert) :
        # transfert termine immediatement, comme tools/emu/measure_playback_stages.py.
        self.uc.hook_add(UC_HOOK_MEM_READ, self._dma_done, begin=DMA_BUSY, end=DMA_BUSY + 1)

    @staticmethod
    def _dma_done(uc, access, addr, size, value, ud):
        uc.mem_write(addr, bytes(size))

    def _snap(self, uc, pc, size, ud):
        self.voices = bytes(uc.mem_read(E.TRACK_BASE, 6 * 0x80))

    def _step(self, uc, pc, size, ud):
        st = self.stage
        if st is not None:
            st = MARKERS.get(pc, st)
            self.stage = st
            a = self.acc[st]
            a["n"] += 1
            if pc == self.prep_ret:
                self.prep_ret = None
            elif pc == FX_PREP and self.prep_ret is None:
                self.prep_ret = struct.unpack(">I", bytes(uc.mem_read(uc.reg_read(C.UC_M68K_REG_A7), 4)))[0]
            if self.prep_ret is not None:
                a["fx_prep"] += 1
            a[region(pc)] += 1
            line = pc >> 4
            a["lines"].add(line)
            if (pc + size - 1) >> 4 != line:
                a["lines"].add(line + 1)
        P.Booted._step(self, uc, pc, size, ud)

    def target(self, site):
        raw = bytes(self.uc.mem_read(site, 6))
        assert raw[:2] == b"\x4e\xb9", (self.label, hex(site), raw.hex())
        return struct.unpack(">I", raw[2:])[0]

    def audio_block(self, ctx):
        """Un bloc : la cible du jsr 0x40059382 (ctx) ; rend (etapes, PCM voix 6x32, sortie 64 mots)."""
        self.acc = {s: dict(n=0, sram=0, ddr=0, other=0, fx_prep=0, lines=set()) for s in STAGES}
        self.uc.mem_write(CTX, struct.pack(">11I", *[v & 0xffffffff for v in ctx]))
        sp = P.STACK - 0x400
        self.uc.mem_write(sp, struct.pack(">II", P.STOP, CTX))
        self.uc.reg_write(C.UC_M68K_REG_A7, sp)
        self.uc.reg_write(C.UC_M68K_REG_SR, 0x2700)
        self.emac.macsr = 0x20                      # comme l'IRQ 0x40058ca0 ; accumulateurs vides (movclr 0x40058c8c)
        for i in range(4):
            self.emac.put_physical(i, 0)
        self.voices = None
        self.stage = "R"
        try:
            self.uc.emu_start(self.target(IRQ_CALL), P.STOP, count=40_000_000)
        finally:
            self.stage = None
        pc = self.uc.reg_read(C.UC_M68K_REG_PC)
        assert pc == P.STOP, (self.label, hex(pc))
        assert self.voices is not None, (self.label, "marqueur F jamais atteint")
        out = bytes(self.uc.mem_read(OUT + 256 * ctx[10], 256))
        stages = {}
        for s, a in self.acc.items():
            ddr_lines = sum(1 for ln in a["lines"] if region(ln << 4) == "ddr")
            stages[s] = dict(n=a["n"], sram=a["sram"], ddr=a["ddr"], fx_prep=a["fx_prep"], lines=len(a["lines"]),
                             ddr_lines=ddr_lines)
        union = set().union(*(a["lines"] for a in self.acc.values()))
        stages["all"] = dict(n=sum(a["n"] for a in self.acc.values()), sram=sum(a["sram"] for a in self.acc.values()),
                             ddr=sum(a["ddr"] for a in self.acc.values()),
                             fx_prep=sum(a["fx_prep"] for a in self.acc.values()), lines=len(union),
                             ddr_lines=sum(1 for ln in union if region(ln << 4) == "ddr"))
        pcm = np.frombuffer(self.voices, dtype=">i4").reshape(6, 32).astype(np.int64)
        mix = np.frombuffer(out, dtype=">i4").astype(np.int64)
        return stages, pcm, mix


# --- scenarios ---
def raw_params(spec):
    """Bloc brut RAW (524 octets) : valeurs de voice_parity pour les voix, de measure_playback_stages.py (auteur) pour
    le mixeur ; profondeur de velocite neutre (16384) et destination 0."""
    raw = bytearray(RAW_SIZE)
    for t in range(6):
        struct.pack_into(">H", raw, 2 * t, LEVEL)                        # niveau de piste (mixeur, 6 mots en tete)
        p = 14 + 66 * t
        tr = dict(machine=spec["machines"][t], pitch=64, note=60, color=64, shape=64, sweep=64, contour=64,
                  punch=1, gate=0, finetune=64, decay=110)
        for k, slot in E.SLOT.items():
            struct.pack_into(">h", raw, p + 2 * slot, int(round(tr[k] * 256)))
        struct.pack_into(">3H", raw, p + 46, 0, 32512, 0)                # Attack/Filtre/Resonance (voice_parity)
        struct.pack_into(">H", raw, p + 38, 16384)                       # VOL+DIST 64 : plein volume, sans distorsion
        sends = spec["sends"] if t in spec["tracks"] else (0, 0)
        struct.pack_into(">3H", raw, p + DELAY_SEND, sends[0] * 256, sends[1] * 256, 64 * 256)
        struct.pack_into(">H", raw, p + 56, 16384)                       # auteur
        struct.pack_into(">I", raw, 476 + 4 * t, 0)
        struct.pack_into(">I", raw, 500 + 4 * t, 16384)
    struct.pack_into(">4H", raw, 428, 11000, 0, 10752, 16384)             # delay +428, reverb +432 (auteur)
    return bytes(raw)


SCENARIOS = {
    "six": dict(machines=[0, 1, 2, 3, 4, 5], tracks=[0, 1, 2, 3, 4, 5], sends=(0, 0), retrig=0,
                what="voice_parity : six machines natives, note 60, PUNCH, Decay 110, envois 0, trig bloc 0"),
    "four": dict(machines=[0, 1, 2, 5, 3, 4], tracks=[0, 1, 2, 3], sends=(64, 64), retrig=0,
                 what="KICK SNARE METAL CHORD pistes 1-4, envois delay 64 et reverb 64, PUNCH, Decay 110, trig bloc 0"),
    "retrig": dict(machines=[0, 1, 2, 5, 3, 4], tracks=[0, 1, 2, 3], sends=(64, 64), retrig=24,
                   what="four, redeclenche toutes les 24 blocs (16 ms) alors que les notes sonnent encore"),
}


def setup(b, spec, warm_smooth, warm_blocks):
    b.call(SETTINGS)                                 # reglages globaux par defaut de l'OS (routage de sortie, volumes)
    raw = raw_params(spec)
    b.uc.mem_write(RAW, raw)
    for t in range(6):
        b.uc.mem_write(E.PMOD + 4 * t, struct.pack(">i", 60 << 16))
        on = t in spec["tracks"]
        b.uc.mem_write(LEVEL_NOW + 2 * t, struct.pack(">H", 127 if on else 0))
        b.uc.mem_write(LEVEL_PREV + 2 * t, struct.pack(">H", 127 if on else 0))
        b.uc.mem_write(VELOCITY + 2 * t, struct.pack(">H", 127 << 8))
    for _ in range(warm_smooth):
        b.emac.macsr = 0x20                          # mode fractionnaire pose par l'IRQ avant la fonction audio
        b.call(SMOOTH, RAW)
    got = np.frombuffer(bytes(b.uc.mem_read(SMOOTHED, 476)), dtype=">i2").astype(int)
    want = np.frombuffer(raw[:476], dtype=">i2").astype(int)
    b.smooth_error = int(np.max(np.abs(got - want)))
    for k in range(warm_blocks):
        b.audio_block(ctx_for(0, k))
    assert not b.unmapped, (b.label, [(hex(a), hex(c)) for a, c in b.unmapped[:4]])


def ctx_for(trig, k):
    # fp-44 de l'IRQ : RAW, masque LFO, masque evenement, a2, trig, release, d3, d0, SND_KILL, arret, tampon de sortie
    return [RAW, trig, trig, 0, trig, 0, 0, 0, 0, 0, k & 1]


def trig_blocks(spec, blocks):
    if spec["retrig"]:
        return list(range(0, blocks, spec["retrig"]))
    return [0]


def run(path, label, spec, blocks, warm, patches=()):
    b = Staged(path, label, patches)
    setup(b, spec, *warm)
    mask = sum(1 << t for t in spec["tracks"])
    trigs = set(trig_blocks(spec, blocks))
    rows, pcm, mix = [], [], []
    for k in range(blocks):
        st, v, m = b.audio_block(ctx_for(mask if k in trigs else 0, k))
        rows.append(st)
        pcm.append(v)
        mix.append(m)
    assert not b.unmapped, (label, [(hex(a), hex(c)) for a, c in b.unmapped[:4]])
    return b, rows, np.stack(pcm), np.stack(mix)


def fx_path_patches(sb, ib):
    """Contrefactuel du chemin mixeur/FX : chaque octet de MIXFX qui differe entre les deux images demarrees est remis
    a l'origine, et l'appel anticipe de FX_PREP par l'enveloppe de V de la 3.08 est saute (sinon il tourne deux fois)."""
    lo, hi = MIXFX
    s_raw, i_raw = bytes(sb.uc.mem_read(lo, hi - lo)), bytes(ib.uc.mem_read(lo, hi - lo))
    out, k = [], 0
    while k < len(s_raw):
        if s_raw[k] != i_raw[k]:
            j = k
            while j < len(s_raw) and s_raw[j] != i_raw[j]:
                j += 1
            out.append((lo + k, s_raw[k:j]))
            k = j
        else:
            k += 1
    va, here, skip = EARLY_PREP
    if bytes(ib.uc.mem_read(va, len(here))) == here:
        out.append((va + len(here) - 2, skip))
    return out


def summarize(rows, trigs, blocks):
    """Par etape : bloc(s) de trig et regime (hors trig et bloc suivant)."""
    tset = set(trigs)
    steady = [k for k in range(blocks) if k not in tset and k - 1 not in tset]
    out = {}
    for s in STAGES + ("all",):
        def mean(ks, key):
            return round(float(np.mean([rows[k][s][key] for k in ks])), 1)
        n_tr, n_st = mean(trigs, "n"), mean(steady, "n")
        out[s] = dict(trig_mean=n_tr, trig_max=int(max(rows[k][s]["n"] for k in trigs)), steady_mean=n_st,
                      steady_max=int(max(rows[k][s]["n"] for k in steady)),
                      sram_share_steady=round(mean(steady, "sram") / n_st, 3) if n_st else None,
                      sram_share_trig=round(mean(trigs, "sram") / n_tr, 3) if n_tr else None,
                      fx_prep_trig=mean(trigs, "fx_prep"), fx_prep_steady=mean(steady, "fx_prep"),
                      lines_trig=mean(trigs, "lines"), lines_steady=mean(steady, "lines"),
                      ddr_lines_trig=mean(trigs, "ddr_lines"), ddr_lines_steady=mean(steady, "ddr_lines"))
    for s in STAGES:
        out[s]["share_trig"] = round(out[s]["trig_mean"] / out["all"]["trig_mean"], 3)
        out[s]["share_steady"] = round(out[s]["steady_mean"] / out["all"]["steady_mean"], 3)
    out["steady_blocks"] = len(steady)
    return out


def reference_voice_only(stock_path, spec, blocks, warm_blocks):
    """Boucle des voix seule (portable.Booted.block) sur les memes parametres que le bloc lisse,
    apres les memes blocs de chauffe sans trig que le bloc complet."""
    b = P.Booted(stock_path, "stock-voix-seule")
    raw = raw_params(spec)
    b.uc.mem_write(P.PARAMS, raw[:476])
    for t in range(6):
        b.uc.mem_write(VELOCITY + 2 * t, struct.pack(">H", 127 << 8))
    mask = sum(1 << t for t in spec["tracks"])
    trigs = set(trig_blocks(spec, blocks))
    outs, counts = [], []
    for k in range(-warm_blocks, blocks):
        sp = P.STACK - 0x100
        b.uc.mem_write(sp, struct.pack(">IIIII", P.STOP, E.TRACK_BASE, P.PARAMS, mask if k in trigs else 0, 0))
        for t in range(6):
            b.uc.mem_write(E.PMOD + 4 * t, struct.pack(">i", 60 << 16))
        b.uc.reg_write(C.UC_M68K_REG_A7, sp)
        b.uc.reg_write(C.UC_M68K_REG_SR, 0x2700)
        before = b.count
        b.uc.emu_start(E.VOICE_LOOP, P.STOP, count=20_000_000)
        assert b.uc.reg_read(C.UC_M68K_REG_PC) == P.STOP
        if k < 0:
            continue
        counts.append(b.count - before)
        outs.append(np.frombuffer(bytes(b.uc.mem_read(E.TRACK_BASE, 0x300)), dtype=">i4").reshape(6, 32).astype(np.int64))
    return np.stack(outs), counts


def scenario(name, spec, a, stock_path, image_path):
    print(f"\n== {name} : {spec['what']}", flush=True)
    warm = (a.warm_smooth, a.warm_blocks)
    sb, s_rows, s_pcm, s_mix = run(stock_path, "stock", spec, a.blocks_of(name), warm)
    ib, i_rows, i_pcm, i_mix = run(image_path, "image", spec, a.blocks_of(name), warm)
    blocks = a.blocks_of(name)
    trigs = trig_blocks(spec, blocks)
    check(sb.smooth_error == 0 and ib.smooth_error == 0,
          f"parametres lisses = bruts apres {a.warm_smooth} appels de 0x40058474 (ecart stock {sb.smooth_error}, "
          f"image {ib.smooth_error})")
    res = dict(what=spec["what"], machines=[NAMES[m] for m in spec["machines"]], tracks=[t + 1 for t in spec["tracks"]],
               sends_delay_reverb=list(spec["sends"]), blocks=blocks, trig_blocks=trigs,
               smoothing_error=dict(stock=sb.smooth_error, image=ib.smooth_error))

    # PCM des voix et sortie du mixeur
    vdiff = np.max(np.abs(s_pcm - i_pcm), axis=2)                 # blocs x pistes
    mdiff = np.max(np.abs(s_mix - i_mix), axis=1)                 # blocs
    on = spec["tracks"]
    s_peak = [int(x) for x in np.max(np.abs(s_pcm), axis=(0, 2))]
    i_peak = [int(x) for x in np.max(np.abs(i_pcm), axis=(0, 2))]
    check(all(s_peak[t] > 100000 and i_peak[t] > 100000 for t in on),
          f"voix declenchees audibles : cretes stock {[s_peak[t] for t in on]}, image {[i_peak[t] for t in on]}")
    check(int(np.max(np.abs(s_mix))) > 100000 and int(np.max(np.abs(i_mix))) > 100000,
          f"sortie du mixeur audible : crete stock {int(np.max(np.abs(s_mix)))}, image {int(np.max(np.abs(i_mix)))}")
    differing = [t for t in range(6) if vdiff[:, t].any()]
    mix_first = next((k for k in range(blocks) if mdiff[k]), None)
    print(f"  voix qui different : {[NAMES[spec['machines'][t]] for t in differing] or 'aucune'} ; "
          f"sortie mixee : ecart max {int(mdiff.max())} (premier bloc {mix_first})", flush=True)
    diagnostics, detours = [], []
    for t in differing:
        machine = spec["machines"][t]
        for va, n, why in VP.DETOURS.get(machine, []):
            orig = sb.image[va - P.BASE:va - P.BASE + n]
            here = bytes(ib.uc.mem_read(va, n))
            if here == orig:
                continue
            _, _, c_pcm, c_mix = run(image_path, f"contrefactuel-{t}", spec, blocks, warm, patches=[(va, orig)])
            c_v = int(np.max(np.abs(s_pcm[:, t] - c_pcm[:, t])))
            c_m = int(np.max(np.abs(s_mix - c_mix)))
            detours.append((va, orig))
            diagnostics.append(dict(track=t + 1, machine=NAMES[machine], detour=hex(va), why=why,
                                    voice_max_difference_reverted=c_v, mix_max_difference_reverted=c_m,
                                    voice_identical_with_detour_reverted=c_v == 0))
            check(c_v == 0, f"piste {t + 1} {NAMES[machine]} : detour {va:#x} remis -> voix identique au stock "
                            f"(sortie mixee : ecart {c_m})")
    unexplained = [t + 1 for t in differing if not any(d["track"] == t + 1 and d["voice_identical_with_detour_reverted"]
                                                         for d in diagnostics)]
    check(not unexplained, f"aucune voix ne differe sans explication ({unexplained or 'aucune'})")

    # Sortie mixee : d'abord les detours de voix seuls, puis aussi le chemin mixeur/FX de l'image remis a l'origine.
    mix = dict(max_difference=int(mdiff.max()), first_block=mix_first, cause="aucun ecart")
    if mdiff.any():
        _, _, _, d_mix = run(image_path, "contrefactuel-voix", spec, blocks, warm, patches=detours) if detours \
            else (None, None, None, i_mix)
        d_m = int(np.max(np.abs(s_mix - d_mix)))
        mix["max_difference_voice_detours_reverted"] = d_m
        if d_m == 0:
            mix["cause"] = "detours de voix"
        else:
            fx = fx_path_patches(sb, ib)
            _, _, _, f_mix = run(image_path, "contrefactuel-fx", spec, blocks, warm, patches=detours + fx)
            f_m = int(np.max(np.abs(s_mix - f_mix)))
            mix.update(max_difference_fx_path_reverted=f_m, fx_path_sites=[hex(va) for va, _ in fx])
            mix["cause"] = "chemin mixeur/FX de l'image" if f_m == 0 else "inexplique"
        print(f"  sortie mixee : ecart {mix['max_difference']} ; detours de voix remis {d_m}"
              + (f" ; + chemin mixeur/FX remis ({len(mix['fx_path_sites'])} sites) "
                 f"{mix['max_difference_fx_path_reverted']}" if "fx_path_sites" in mix else ""), flush=True)
    check(mix["cause"] != "inexplique", f"sortie mixee : cause de l'ecart = {mix['cause']}")
    res["pcm"] = dict(voice_max_difference=[int(x) for x in vdiff.max(axis=0)],
                      differing_tracks=[t + 1 for t in differing], peaks_stock=s_peak, peaks_image=i_peak,
                      mix=mix,
                      mix_peak_stock=int(np.max(np.abs(s_mix))), mix_peak_image=int(np.max(np.abs(i_mix))),
                      diagnostics=diagnostics)

    # controle du banc : V = boucle seule + 7, meme PCM (OS d'origine)
    if not a.no_reference:
        r_pcm, r_n = reference_voice_only(stock_path, spec, blocks, a.warm_blocks)
        v_n = [r["V"]["n"] for r in s_rows]
        deltas = sorted(set(v - r for v, r in zip(v_n, r_n)))
        same = bool(np.array_equal(r_pcm, s_pcm))
        check(same and deltas == [7], f"controle du banc : etape V stock = boucle des voix seule (PCM identique : {same}, "
                                      f"ecart d'instructions {deltas}, attendu [7])")
        res["harness_check"] = dict(voice_only_pcm_identical=same, v_minus_voice_only=deltas)

    s_sum, i_sum = summarize(s_rows, trigs, blocks), summarize(i_rows, trigs, blocks)
    res["stages"] = dict(stock=s_sum, image=i_sum)
    res["blocks_detail"] = [dict(block=k, trig=k in trigs, stock={s: s_rows[k][s]["n"] for s in STAGES + ("all",)},
                                 image={s: i_rows[k][s]["n"] for s in STAGES + ("all",)},
                                 voice_max_difference=[int(x) for x in vdiff[k]], mix_max_difference=int(mdiff[k]))
                            for k in range(blocks)]
    print_table(s_sum, i_sum)
    return res


def pct(x, y):
    return f"{100 * (x / y - 1):+.1f}%" if y else "  n/a"


def print_table(s, i):
    print("  etape |  trig stock  trig 3.08    d   | regime stock regime 3.08   d   | part regime  | SRAM regime | "
          "lignes DDR regime (trig) | 0x4005802e regime", flush=True)
    for st in STAGES + ("all",):
        a, b = s[st], i[st]
        share = f"{100 * a['share_steady']:4.1f}/{100 * b['share_steady']:4.1f}" if st != "all" else "    100    "
        sram = (f"{100 * (a['sram_share_steady'] or 0):3.0f}/{100 * (b['sram_share_steady'] or 0):3.0f}%")
        print(f"  {st if st != 'R' else 'R*':5s} | {a['trig_mean']:10.0f} {b['trig_mean']:10.0f} {pct(b['trig_mean'], a['trig_mean']):>6s}"
              f" | {a['steady_mean']:10.0f} {b['steady_mean']:10.0f} {pct(b['steady_mean'], a['steady_mean']):>6s}"
              f" | {share:11s} | {sram:11s} | {a['ddr_lines_steady']:5.0f}/{b['ddr_lines_steady']:5.0f}"
              f" ({a['ddr_lines_trig']:.0f}/{b['ddr_lines_trig']:.0f})"
              f" | {a['fx_prep_steady']:5.0f}/{b['fx_prep_steady']:5.0f}", flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--image", type=pathlib.Path, required=True, help="image a mesurer (.syx Supermodel)")
    ap.add_argument("--stock", type=pathlib.Path, required=True, help="model-cycles_OS1.13.syx officiel")
    ap.add_argument("--output", type=pathlib.Path, required=True, help="resultat JSON")
    ap.add_argument("--scenarios", default="six,four,retrig", help="liste parmi " + ",".join(SCENARIOS))
    ap.add_argument("--blocks", type=int, default=40, help="blocs par scenario a un seul trig")
    ap.add_argument("--retrig-blocks", type=int, default=96, help="blocs du scenario retrig")
    ap.add_argument("--warm-smooth", type=int, default=800, help="appels de 0x40058474 avant la mesure")
    ap.add_argument("--warm-blocks", type=int, default=4, help="blocs complets sans trig avant la mesure")
    ap.add_argument("--no-reference", action="store_true", help="sauter le controle contre la boucle seule")
    a = ap.parse_args()
    a.blocks_of = lambda n: a.retrig_blocks if SCENARIOS[n]["retrig"] else a.blocks
    t0 = time.time()
    device = json.loads((ROOT / "tweaks/model-cycles_OS1.13/device.json").read_text(encoding="utf-8"))

    print("Demarrage a froid natif des deux images", flush=True)
    stock, img = Staged(a.stock, "stock"), Staged(a.image, "image")
    check(stock.main_os_sha256 == device["section_sha256"], f"OS d'origine : section 3 {stock.main_os_sha256[:12]}… = device.json")
    if FAIL:
        sys.exit("refus : ce n'est pas le MAIN OS 1.13 officiel")
    body = slice(AUDIO_FN, 0x40059882)
    diff_sites = [hex(x) for x in range(body.start, body.stop, 2)
                  if bytes(stock.uc.mem_read(x, 2)) != bytes(img.uc.mem_read(x, 2))]
    calls = [dict(site=hex(s), stage=st, role=role, stock=hex(stock.target(s)), image=hex(img.target(s)))
             for s, st, role in CALLS]
    only_targets = all(any(int(c["site"], 16) + 2 <= int(d, 16) < int(c["site"], 16) + 6 for c in calls)
                       for d in diff_sites)
    check(only_targets, "corps de 0x4005979e identique dans les deux images hors cibles des jsr : marqueurs valables")
    irq_target = dict(stock=hex(stock.target(IRQ_CALL)), image=hex(img.target(IRQ_CALL)))
    print(f"  IRQ 0x40059382 -> stock {irq_target['stock']}, image {irq_target['image']}", flush=True)
    for c in calls:
        print(f"  {c['site']} {c['stage']} {c['role']:40s} stock {c['stock']}  image {c['image']}", flush=True)
    del stock, img

    results = {}
    for name in a.scenarios.split(","):
        results[name] = scenario(name, SCENARIOS[name], a, a.stock, a.image)

    result = dict(
        bench="tools/emu/bench/audio_block.py",
        scope="cible du jsr 0x40059382 de l'IRQ audio (fonction audio 0x4005979e et enveloppes de l'image), par etape "
              "des marqueurs de l'auteur ; instructions Unicorn, pas des cycles ColdFire ni une part du budget de "
              "90112 ticks ; le reste de l'IRQ (sequenceur, USB, DMA, regulateur) n'est pas execute",
        hardware_tested=False,
        stages={"S": "0x4005979e..0x400597ba + 0x400597cc..0x4005980a", "L": "0x400597ba..0x400597cc",
                "V": "0x4005980a..0x40059824", "F": "0x40059824..0x40059858", "X": "0x40059858..0x40059878",
                "R*": "entree de la cible du jsr 0x40059382 .. 0x4005979e, puis 0x40059878 .. retour"},
        irq=dict(handler=hex(IRQ[0]), rte=hex(IRQ[1]), call_site=hex(IRQ_CALL), call_target=irq_target),
        audio_function_calls=calls,
        stubs=dict(peripherals="lus a 0 (minuteurs DMA 0xfc07000c, attente DMA 0xfc0453de)", sr=hex(0x2700),
                   movec="sautes au demarrage", page0="projetee",
                   ctx="RAW 0x800015a0, masques trig/LFO/evenement = trig, release 0, SND_KILL 0, arret 0, tampon k&1",
                   levels="0x40fe4cd0/0x40fe4c90 = 127 (pistes jouees), 0 sinon ; velocite 0x40fe4cdc = 127<<8",
                   raw_params="voix : voice_parity ; mixeur et FX : measure_playback_stages.py (auteur) ; "
                              "velocite -> destination neutre (16384, destination 0)",
                   settings="0x400449ce (defauts des reglages globaux de l'OS, sortie principale comprise)",
                   macsr="0x20 et accumulateurs a 0 avant chaque bloc et chaque appel de lissage (comme l'IRQ "
                         "0x40058ca0 ; le LFO 0x400918b0 bloque sinon)",
                   dma="0xfc0453de lu a 0 : transfert termine immediatement",
                   track_level=f"mot de niveau du mixeur = {LEVEL} (64) : la somme des voix ne sature pas",
                   warmup=dict(smoothing_calls=a.warm_smooth, full_blocks_without_trig=a.warm_blocks)),
        fx_prep=dict(address=hex(FX_PREP), note="le stock l'appelle du mixeur (etape X) ; la 3.08 l'appelle une fois "
                     "par bloc depuis l'enveloppe de V 0x401b72c8 ou depuis le delay 0x401b7372 : colonne fx_prep"),
        skipped={"d": "FX par piste, HALL et sidechain de la 3.08 : leur etat (mode, actif, pret, gain) vit dans le BSS "
                      "des modules, sans table de symboles dans le depot (BUILD.json ne donne que des drapeaux) ; "
                      "sidechain et HALL sont des crochets de build plus un etat d'interface, pas des parametres du "
                      "bloc RAW : on ne peut pas les allumer par la memoire sans deviner des adresses"},
        inputs=dict(stock=a.stock.name, image=a.image.name),
        scenarios=results,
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
