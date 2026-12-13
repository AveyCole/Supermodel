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
  delay    : KICK SNARE METAL, envoi delay 64 seul, temps 1792 (6000 echantillons a 120 BPM) ; chaque image rejouee
             sans envoi, humide = difference ; premier bloc humide attendu vers 187,5 ; --delay-blocks.
  (d) FX par piste, HALL, sidechain de la 3.08 : pas de scenario, voir skipped dans le JSON et README.md.

eDMA emule (edma.py) : le delay et la reverb d'origine deplacent leurs prises et leurs lignes par les canaux 30 et 42.
Temps de delay lisse de l'OS d'origine (0x8000b980) pose a son point fixe, verifie par un appel natif de 0x4005802e.

Modele de cache (cache.py, sauf --no-cache) : lignes de code executees et acces aux donnees, caches I et D de 8 Ko
persistants d'un bloc a l'autre, bornes warm / perturb / flushed, configuration lue dans les images (CACR, ACR0..3) ;
defauts par etape, au trig et en regime, cout estime pour plusieurs penalites, pires plages de code et de donnees.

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
import array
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
import cache as K                           # noqa: E402
import edma                                 # noqa: E402
import reloc                                # noqa: E402
from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE, UC_MEM_WRITE  # noqa: E402
from unicorn import m68k_const as C         # noqa: E402

IRQ = (0x40058c5e, 0x400594ee)               # interruption audio (rte) ; vecteur 0x400002fc
IRQ_CALL = 0x40059382                        # jsr de l'IRQ vers la fonction audio (ou l'enveloppe de l'image)
AUDIO_FN = 0x4005979e
MARKERS = {0x4005979e: "S", 0x400597ba: "L", 0x400597cc: "S", 0x4005980a: "V", 0x40059824: "F", 0x40059858: "X",
           0x40059878: "R"}
STAGES = ("V", "F", "X", "L", "S", "R")
STAGE_INDEX = {s: i for i, s in enumerate(STAGES)}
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
DELAY_GLIDE = 0x8000b980                     # temps de delay lisse de l'OS d'origine (0x400581da..0x400581f6)
TEMPO = 0x40149310                           # tempo en 1/120 de BPM (notes/38) : 14400 = 120 BPM
PRE_MAIN = (0x40000542, 0x40000556)          # move.l/movec CACR et ACR0 entre la fin du demarrage et le main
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
    """Booted + attribution de chaque instruction a l'etape du dernier marqueur franchi, eDMA emule (edma.py) et,
    si cache est donne, trace des lignes de code et des acces aux donnees pour le modele de cache (cache.py)."""
    stage = None
    prep_ret = None
    trace = None
    cache_tag = None

    def __init__(self, path, label, patches=(), cache=None):
        super().__init__(path, label, patches)
        self.voices = None
        self.uc.hook_add(UC_HOOK_CODE, self._snap, begin=0x40059824, end=0x40059824)
        # Le mixeur attend la fin du DMA (0x4005697e) : l'eDMA emule copie tout au START et le CSR se relit a 0.
        self.dma = edma.EDMA(self.uc)
        self.cache = None
        self.keep = [] if cache and cache.get("keep") else None   # traces gardees pour --sram-model (rejeu)
        if cache:
            regs = {"ACR0": 0, "ACR1": 0, "ACR2": 0, "ACR3": 0}   # le bootloader efface ACR0/ACR1 (section 2, 0x4d2)
            for pc, code, value in self.boot_movec:
                regs[K.CREG.get(code, hex(code))] = value
            post = K.post_boot_movec(self.uc, *PRE_MAIN)
            for pc, reg, value in post:
                regs[reg] = value
            self.cache_regs = regs
            self.cache_evidence = dict(boot=[(hex(pc), K.CREG.get(c, hex(c)), hex(v)) for pc, c, v in self.boot_movec],
                                       before_main=[(hex(pc), r, hex(v)) for pc, r, v in post])
            cfg = K.Config(regs)
            self.cache = {b: K.Model(cfg, b, cache["policy"], cache["perturb"]) for b in cache["bounds"]}
            self.cache_cfg = cfg
            self.misses = {b: {} for b in cache["bounds"]}     # defauts des blocs de regime, pour les pires plages
            self.entries = set()                                # cibles de jsr/bsr/jmp vues : entrees de fonctions
            self.ops = {}
            self.si, self.iline, self.prev, self.next_pc = 5, -1, 0, 0
            self.uc.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, self._mem)
            ea = self.emac._ea                                  # MAC avec chargement : lu par Python, pas par Unicorn

            def traced_ea(spec):
                ad, post_fn = ea(spec)
                self._data(ad, 4, K.KIND_R)
                return ad, post_fn
            self.emac._ea = traced_ea

    def _snap(self, uc, pc, size, ud):
        self.voices = bytes(uc.mem_read(E.TRACK_BASE, 6 * 0x80))

    def _data(self, addr, size, kind):
        t = self.trace
        if t is not None:
            line = addr >> 4
            tag = self.si << 2 | kind
            t.append(line << 5 | tag)
            end = (addr + size - 1) >> 4
            if end != line:
                t.append(end << 5 | tag)

    def _mem(self, uc, access, addr, size, value, ud):
        if self.trace is not None:
            self._data(addr, size, K.KIND_W if access == UC_MEM_WRITE else K.KIND_R)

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
        t = self.trace
        if t is not None:
            self.si = STAGE_INDEX[st] if st is not None else 5
            if pc != self.next_pc:                              # saut : entree de fonction si jsr/bsr/jmp
                op = self.ops.get(self.prev)
                if op is None:
                    op = self.ops[self.prev] = struct.unpack(">H", bytes(uc.mem_read(self.prev, 2)))[0]
                if op & 0xff80 == 0x4e80 or op >> 8 == 0x61:
                    self.entries.add(pc)
            self.prev, self.next_pc = pc, pc + size
            line = pc >> 4
            tag = self.si << 2
            if line != self.iline:
                t.append(line << 5 | tag)
            end = (pc + size - 1) >> 4
            if end != line:
                t.append(end << 5 | tag)
            self.iline = end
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
        if self.cache:
            self.trace, self.iline, self.next_pc = [], -1, 0
        try:
            self.uc.emu_start(self.target(IRQ_CALL), P.STOP, count=40_000_000)
        finally:
            self.stage = None
            trace, self.trace = self.trace, None
        self.cache_rows = None
        if self.keep is not None:
            self.keep.append((self.cache_tag, array.array("q", trace)))
        if self.cache:
            steady = self.cache_tag == "steady"
            self.cache_rows = {b: m.run(trace, len(STAGES), self.misses[b] if steady else None)
                               for b, m in self.cache.items()}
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
    # delay +428 (11000 par defaut, auteur), reverb +432
    struct.pack_into(">4H", raw, 428, spec.get("delay_time", 11000), 0, 10752, 16384)
    return bytes(raw)


SCENARIOS = {
    "six": dict(machines=[0, 1, 2, 3, 4, 5], tracks=[0, 1, 2, 3, 4, 5], sends=(0, 0), retrig=0,
                what="voice_parity : six machines natives, note 60, PUNCH, Decay 110, envois 0, trig bloc 0"),
    "four": dict(machines=[0, 1, 2, 5, 3, 4], tracks=[0, 1, 2, 3], sends=(64, 64), retrig=0,
                 what="KICK SNARE METAL CHORD pistes 1-4, envois delay 64 et reverb 64, PUNCH, Decay 110, trig bloc 0"),
    "retrig": dict(machines=[0, 1, 2, 5, 3, 4], tracks=[0, 1, 2, 3], sends=(64, 64), retrig=24,
                   what="four, redeclenche toutes les 24 blocs (16 ms) alors que les notes sonnent encore"),
    # Echo du delay : pas de CHORD (ECO de la 3.08), envoi delay seul, temps 1792 = 1/16 de note a 120 BPM
    # (6000 echantillons, 187,5 blocs), mot params+430 a 0 comme ailleurs ; compare a la meme piste sans envoi (sec).
    "delay": dict(machines=[0, 1, 2, 5, 3, 4], tracks=[0, 1, 2], sends=(64, 0), retrig=0, delay_time=1792,
                  what="KICK SNARE METAL, envoi delay 64 seul, temps 1792 (1/16 a 120 BPM), trig au bloc 0"),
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
    # Temps de delay de l'OS d'origine : 0x4005802e calcule la cible t = ((p + 256) * 48000 >> 10) * 900 / tempo
    # (bornee a 384000 echantillons) puis la lisse dans DELAY_GLIDE (x <- (255 (x >> 1) + 32 (t >> 1)) >> 7), qui
    # vaut 0 apres un demarrage a froid : sans rien faire, le delay part d'un temps nul et glisse pendant des
    # centaines de blocs. Sur la machine qui tourne, il est arrive a son point fixe 64 (t >> 1) ; on l'y pose, puis un appel natif
    # de 0x4005802e doit le laisser inchange. La 3.08 rappelle le meme 0x4005802e ; son delay 0x46947038 prend t sans
    # lissage au premier bloc.
    p = struct.unpack_from(">h", raw, 428)[0]
    tempo = b.u32(TEMPO)
    target = min(((p + 256) * 48000 >> 10) * 900 // tempo, 384000)
    fixed = 64 * (target >> 1)
    b.uc.mem_write(DELAY_GLIDE, struct.pack(">I", fixed))
    b.call(FX_PREP, SMOOTHED)
    b.glide = dict(param=p, tempo=tempo, bpm=tempo / 120, target_samples=target, target_blocks=round(target / 32, 1),
                   seconds=round(target / 48000, 4), preset=fixed, after_native_call=b.u32(DELAY_GLIDE))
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


def steady_blocks(trigs, blocks):
    tset = set(trigs)
    return [k for k in range(blocks) if k not in tset and k - 1 not in tset]


def run(path, label, spec, blocks, warm, patches=(), cache=None):
    b = Staged(path, label, patches, cache)
    setup(b, spec, *warm)
    mask = sum(1 << t for t in spec["tracks"])
    trigs = set(trig_blocks(spec, blocks))
    steady = set(steady_blocks(trigs, blocks))
    rows, pcm, mix, crows = [], [], [], []
    for k in range(blocks):
        b.cache_tag = "steady" if k in steady else "trig" if k in trigs else "other"
        st, v, m = b.audio_block(ctx_for(mask if k in trigs else 0, k))
        rows.append(st)
        pcm.append(v)
        mix.append(m)
        crows.append(b.cache_rows)
    assert not b.unmapped, (label, [(hex(a), hex(c)) for a, c in b.unmapped[:4]])
    b.crows = crows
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


# --- modele de cache ---
def cache_summary(crows, trigs, blocks, rows, penalties):
    """Par borne et par etape : moyennes au(x) bloc(s) de trig et en regime de chaque compteur de cache.py, plus le
    cout estime (instructions + penalite x lignes + penalite/2 x acces isoles) pour chaque penalite."""
    steady = steady_blocks(trigs, blocks)
    out = {}
    for bound in crows[0]:
        per = {}
        for si, s in enumerate(STAGES + ("all",)):
            def val(k, c):
                return sum(st[c] for st in crows[k][bound]) if s == "all" else crows[k][bound][si][c]
            d = {}
            for when, ks in (("trig", trigs), ("steady", steady)):
                m = {c: round(float(np.mean([val(k, c) for k in ks])), 1) for c in K.COUNTERS}
                n = float(np.mean([rows[k][s]["n"] for k in ks]))
                m["d_miss"] = round(m["d_read_miss"] + m["d_write_miss"], 1)
                m["line_transfers"] = round(K.line_transfers(m), 1)
                m["single_transfers"] = round(K.single_transfers(m), 1)
                m["estimate"] = {str(pn): round(K.estimate(n, m, pn)) for pn in penalties}
                d[when] = m
            per[s] = d
        out[bound] = per
    return out


def region_name(b, addr):
    top = addr >> 24
    if top == 0x80:
        return "SRAM interne"
    if 0x48 <= top <= 0x4f:
        return "SDRAM, vue sans cache"
    end = P.BASE + len(b.image)
    if P.BASE <= addr < P.SMCLEAN:
        return "OS 1.13 (adresse d'origine)"
    if P.SMCLEAN <= addr < end:
        return "fin de l'image (ajout SMCLEAN1)"
    if 0x466f0000 <= addr < 0x46a00000:
        return "modules de l'image 0x466f0000..0x46a00000"
    if 0x43000000 <= addr < 0x466f0000:
        return "SDRAM 0x43000000..0x466f0000 (charge utile, tampons)"
    if 0x40 <= top <= 0x47:
        return "SDRAM, donnees/BSS de l'OS" if addr < 0x43000000 else "SDRAM (autre)"
    return "autre"


def offenders(b, bound, steady_count, top=10):
    if bound not in b.misses:
        return None
    misses = {(k, ln, STAGES[st]): n for (k, ln, st), n in b.misses[bound].items()}
    rn = lambda addr: region_name(b, addr)
    return dict(code=K.code_ranges(misses, b.entries, steady_count, rn, top),
                data=K.data_ranges(misses, steady_count, rn, top))


SYNTH = 0x47e00000                           # code et tampons synthetiques des controles (hors de toute zone utilisee)


def cache_sanity(path, opts):
    """Controles du modele par du vrai code execute : code de 4 Ko sans defaut une fois chaud, 16 Ko qui chasse tout ;
    memes tailles en donnees ; 5 lignes du meme ensemble (pas de 2 Ko) qui se chassent dans 4 voies, 4 qui tiennent."""
    b = Staged(path, "controle-cache", cache=dict(opts, bounds=("warm",)))
    m = b.cache["warm"]
    res = {}

    def traced(fn):
        b.trace, b.iline, b.next_pc = [], -1, 0
        b.call(fn)
        t, b.trace = b.trace, None
        r = m.run(t, len(STAGES))
        return {c: sum(st[c] for st in r) for c in K.COUNTERS}

    def nops(at, size):                       # size octets de nop, rts compris
        b.uc.mem_write(at, b"\x4e\x71" * (size // 2 - 1) + b"\x4e\x75")
        return at

    def reads(at, addrs, rounds):             # move.l #rounds,d0 ; boucle : move.l (abs).l,d1 ... ; subq ; bne.w ; rts
        code = bytearray(struct.pack(">HI", 0x203c, rounds))
        loop = len(code)
        for ad in addrs:
            code += struct.pack(">HI", 0x2239, ad)
        code += struct.pack(">H", 0x5380)
        code += struct.pack(">Hh", 0x6600, loop - (len(code) + 2))
        code += b"\x4e\x75"
        b.uc.mem_write(at, bytes(code))
        return at

    buf = SYNTH + 0x100000
    cases = (("code 4 Ko", nops(SYNTH, 4096), "i_miss", 1, lambda f, s2: f >= 256 and s2 == 0),
             ("code 16 Ko", nops(SYNTH + 0x10000, 16384), "i_miss", 1, lambda f, s2: s2 >= 1024),
             ("donnees 4 Ko", reads(SYNTH + 0x20000, [buf + 16 * i for i in range(256)], 1), "d_read_miss", 1,
              lambda f, s2: f == 256 and s2 == 0),
             ("donnees 16 Ko", reads(SYNTH + 0x30000, [buf + 0x10000 + 16 * i for i in range(1024)], 1),
              "d_read_miss", 1, lambda f, s2: f == 1024 and s2 == 1024),
             ("5 lignes du meme ensemble x 10", reads(SYNTH + 0x40000, [buf + 0x20000 + 2048 * i for i in range(5)],
                                                      10), "d_read_miss", 0, lambda f, s2: f == 50),
             ("4 lignes du meme ensemble x 10", reads(SYNTH + 0x41000, [buf + 0x30000 + 2048 * i for i in range(4)],
                                                      10), "d_read_miss", 0, lambda f, s2: f == 4))
    for name, fn, key, twice, want in cases:
        first = traced(fn)[key]
        second = traced(fn)[key] if twice else None
        res[name] = dict(first=first, second=second)
        check(want(first, second), f"cache ({opts['policy']}) : {name} : {first} defauts"
              + (f", puis {second} au second passage" if twice else ""))
    return res


def cache_configuration(a, stock, img):
    """Registres de cache des deux images (executes au demarrage puis avant le main), inventaire statique des movec,
    bootloader, decodage ; verifie que les deux images finissent avec la meme configuration."""
    out = {}
    for label, b, path in (("stock", stock, a.stock), ("image", img, a.image)):
        regions = [(P.BASE, b.image)]
        if b.layout:
            src, n = b.layout["loader"]
            regions.append((b.layout["run"], b.image[src - P.BASE:src - P.BASE + n]))
            regions += [(at, raw) for at, raw, _ in b.layout["spans"]]
        sites = [(hex(at), reg, hex(v) if v is not None else None) for at, reg, v in K.movec_sites(regions)
                 if reg in ("CACR", "ACR0", "ACR1", "ACR2", "ACR3", "RAMBAR0", "RAMBAR1")]
        out[label] = dict(final=dict((k, hex(v)) for k, v in b.cache_regs.items()), executed=b.cache_evidence,
                          static_sites=sites,
                          bootloader=[(hex(o), r, hex(v) if v is not None else None)
                                      for o, r, v in K.bootloader_movec(path)],
                          cacr=K.decode_cacr(b.cache_regs["CACR"]),
                          acr={k: K.decode_acr(b.cache_regs[k]) for k in ("ACR0", "ACR1", "ACR2", "ACR3")},
                          data_classes=b.cache_cfg.summary())
    same = out["stock"]["final"] == out["image"]["final"]
    check(same, f"configuration de cache identique dans les deux images : {out['stock']['final']}")
    c = out["stock"]["cacr"]
    print(f"  CACR {c['value']} : {' '.join(c['set'])} ; donnees hors ACR : {c['data_default']} ; instructions hors "
          f"ACR : {c['instruction_default']} ; bits non decodes {c['undecoded_bits']}", flush=True)
    for k, v in out["stock"]["acr"].items():
        if v["enabled"]:
            print(f"  {k} {v['value']} : {v['range'][0]}..{v['range'][1]} {v['mode']}", flush=True)
    extra = [x for x in out["image"]["static_sites"] if x not in out["stock"]["static_sites"]]
    print(f"  movec propres a l'image (inventaire statique) : {extra}", flush=True)
    return out


def print_cache_table(sc, ic, bound, penalties):
    s, i = sc[bound], ic[bound]
    print(f"  cache [{bound}] etape | I-defauts regime (trig) stock/3.08 | D-defauts lect+ecr regime (trig) | "
          f"reecritures | sans cache | donnees SRAM", flush=True)
    for st in STAGES + ("all",):
        a, b = s[st], i[st]
        print(f"    {st if st != 'R' else 'R*':5s} | {a['steady']['i_miss']:6.0f}/{b['steady']['i_miss']:6.0f} "
              f"({a['trig']['i_miss']:.0f}/{b['trig']['i_miss']:.0f}) | {a['steady']['d_miss']:5.0f}/"
              f"{b['steady']['d_miss']:5.0f} ({a['trig']['d_miss']:.0f}/{b['trig']['d_miss']:.0f}) | "
              f"{a['steady']['d_wb']:4.0f}/{b['steady']['d_wb']:4.0f} | {a['steady']['d_uncached']:3.0f}/"
              f"{b['steady']['d_uncached']:3.0f} | {a['steady']['d_sram']:6.0f}/{b['steady']['d_sram']:6.0f}",
              flush=True)
    est = " ; ".join(f"P={pn} : {s['all']['steady']['estimate'][str(pn)]}/{i['all']['steady']['estimate'][str(pn)]} "
                     f"({pct(i['all']['steady']['estimate'][str(pn)], s['all']['steady']['estimate'][str(pn)])})"
                     for pn in penalties)
    print(f"    estimation en regime (pas des cycles) stock/3.08 : {est}", flush=True)


def delay_check(a, stock_path, image_path):
    """Echo du delay : chaque image jouee avec l'envoi delay et sans (sec) ; humide = difference des sorties mixees."""
    spec = SCENARIOS["delay"]
    blocks = a.delay_blocks
    warm = (a.warm_smooth, a.warm_blocks)
    print(f"\n== delay : {spec['what']}", flush=True)
    wet, info = {}, {}
    for label, path in (("stock", stock_path), ("image", image_path)):
        b, _, _, m_wet = run(path, label, spec, blocks, warm)
        _, _, _, m_dry = run(path, label + "-sec", dict(spec, sends=(0, 0)), blocks, warm)
        w = m_wet - m_dry
        peaks = np.max(np.abs(w), axis=1)
        first = next((k for k in range(blocks) if peaks[k]), None)
        wet[label] = w
        info[label] = dict(glide=b.glide, first_wet_block=first, wet_peak=int(peaks.max()),
                           dry_peak=int(np.max(np.abs(m_dry))), dma_starts=b.dma.starts, dma_bytes=b.dma.bytes)
    expected = info["stock"]["glide"]["target_samples"] / 32
    for label in ("stock", "image"):
        f = info[label]["first_wet_block"]
        check(f is not None and abs(f - expected) <= 2,
              f"delay {label} : premier bloc humide {f} (attendu vers {expected:.1f} : "
              f"{info[label]['glide']['target_samples']} echantillons), crete humide {info[label]['wet_peak']}")
    ws, wi = wet["stock"].ravel().astype(float), wet["image"].ravel().astype(float)
    corr = float(np.corrcoef(ws, wi)[0, 1]) if ws.any() and wi.any() else None
    diff = int(np.max(np.abs(wet["stock"] - wet["image"])))
    info["comparison"] = dict(expected_block=round(expected, 1), wet_max_difference=diff,
                              wet_correlation=round(corr, 4) if corr is not None else None,
                              wet_energy_ratio_image_over_stock=round(float((wi ** 2).sum() / (ws ** 2).sum()), 4)
                              if ws.any() else None)
    print(f"  humide stock/3.08 : ecart max {diff}, correlation {info['comparison']['wet_correlation']}, "
          f"energie 3.08/stock {info['comparison']['wet_energy_ratio_image_over_stock']}", flush=True)
    return dict(what=spec["what"], blocks=blocks, **info)


# --- relocalisation modelisee en SRAM (--sram-model) ---
VOICE_AREA = (0x42300000, 0x42310000)        # structures des voix (0x42308828 + 0x31c * voix) et voisines


def parse_sram_model(text):
    """'greedy' et/ou 'nom=debut-fin[:code|data],...' separes par ';' -> (greedy ?, [(nom, dict(code, data))])."""
    greedy, sets = False, []
    for part in filter(None, (x.strip() for x in text.split(";"))):
        if part == "greedy":
            greedy = True
            continue
        name, _, body = part.partition("=")
        rl = dict(code=[], data=[])
        for item in filter(None, body.split(",")):
            rng, _, kind = item.partition(":")
            lo, hi = (int(x, 16) for x in rng.split("-"))
            rl[kind or "code"].append((lo, hi))
        sets.append((name, rl))
    return greedy, sets


def greedy_sets(b, n_steady, budget):
    """Ensembles cumulatifs, par defauts evites par octet (defauts de regime, borne warm, de l'image elle-meme).
    Code : top 1, 2, 4, 8, tous (pires plages par fonction de cache.code_ranges) et le meilleur sous le budget ;
    donnees : structures des voix, tables chaudes, tout ; et deux combinaisons."""
    rn = lambda addr: region_name(b, addr)
    misses = {(k, ln, STAGES[st]): n for (k, ln, st), n in b.misses["warm"].items()}
    code = K.code_ranges(misses, b.entries, n_steady, rn, top=10)
    data = K.data_ranges(misses, n_steady, rn, top=6)
    for r in code + data:
        r["lohi"] = (int(r["range"][0], 16), int(r["range"][1], 16))
        r["per_byte"] = r["misses_per_block"] / max(1, r["bytes"])
    code.sort(key=lambda r: -r["per_byte"])
    sets = []
    for n in sorted({n for n in (1, 2, 4, 8, len(code)) if n <= len(code)}):
        sets.append((f"code{n}", dict(code=[r["lohi"] for r in code[:n]], data=[]), code[:n], []))
    if budget:                                 # premier trou qui convient, plages arrondies a 16 o
        room, fit = list(budget), []
        for r in code:
            need = -(-r["bytes"] // 16) * 16
            k = next((k for k, left in enumerate(room) if left >= need), None)
            if k is not None:
                room[k] -= need
                fit.append(r)
        if fit:
            tag = "+".join(str(x) for x in budget)
            sets.append((f"code-budget{tag}", dict(code=[r["lohi"] for r in fit], data=[]), fit, []))
    voices = [r for r in data if VOICE_AREA[0] <= r["lohi"][0] < VOICE_AREA[1]]
    tables = [r for r in data if r not in voices]
    tables.sort(key=lambda r: -r["per_byte"])
    if voices:                                 # structures entieres : de la premiere a la derniere plage chaude
        env = (min(r["lohi"][0] for r in voices), max(r["lohi"][1] for r in voices))
        sets.append(("data-voix", dict(code=[], data=[env]), [], voices))
    if tables:
        sets.append(("data-tables", dict(code=[], data=[r["lohi"] for r in tables]), [], tables))
    if data:
        sets.append(("data-tout", dict(code=[], data=[r["lohi"] for r in data] + ([env] if voices else [])), [], data))
    if len(code) >= 4 and tables:
        sets.append(("code4+data-tables", dict(code=[r["lohi"] for r in code[:4]], data=[r["lohi"] for r in tables]),
                     code[:4], tables))
    sets.append(("code-tout+data-tout", dict(code=[r["lohi"] for r in code],
                                             data=[r["lohi"] for r in data] + ([env] if voices else [])),
                 code, data))
    return code, data, sets


def replay(b, rl, a):
    """Rejoue les traces gardees (chauffe comprise, dans l'ordre) dans un modele warm neuf avec la relocalisation rl.
    Rend par bloc : compteurs par etape et lignes de code DDR en cache distinctes."""
    m = K.Model(b.cache_cfg, "warm", a.cache["policy"], a.cache["perturb"], rl)
    icls, ireloc = b.cache_cfg.i_class, m.ireloc
    out = []
    for tag, trace in b.keep:
        rows = m.run(trace, len(STAGES))
        lines = {ev >> 5 for ev in trace if ev & 3 == K.KIND_I}
        ddr = sum(1 for ln in lines if icls[ln >> 20] == "cb" and ln not in ireloc)
        out.append((tag, rows, ddr))
    return out


def replay_summary(rep, rows, trigs, blocks, penalties):
    """Moyennes en regime et au trig par etape (comme cache_summary, borne warm seule)."""
    measured = [(t, r, d) for t, r, d in rep if t in ("steady", "trig", "other")]
    assert len(measured) == blocks, (len(measured), blocks)
    steady = steady_blocks(trigs, blocks)
    out = {}
    for si, s in enumerate(STAGES + ("all",)):
        d = {}
        for when, ks in (("trig", trigs), ("steady", steady)):
            def val(k, c):
                st = measured[k][1]
                return sum(x[c] for x in st) if s == "all" else st[si][c]
            mm = {c: round(float(np.mean([val(k, c) for k in ks])), 1) for c in K.COUNTERS}
            n = float(np.mean([rows[k][s]["n"] for k in ks]))
            mm["d_miss"] = round(mm["d_read_miss"] + mm["d_write_miss"], 1)
            mm["estimate"] = {str(pn): round(K.estimate(n, mm, pn)) for pn in penalties}
            if s == "all":
                mm["ddr_code_lines"] = round(float(np.mean([measured[k][2] for k in ks])), 1)
            d[when] = mm
        out[s] = d
    return out


_RELOC_INDEX = {}


def reloc_index(b):
    if b.label not in _RELOC_INDEX:
        regions = [(P.BASE, bytes(b.uc.mem_read(P.BASE, len(b.image))))]
        if b.layout:
            regions.append((0x466f0000, bytes(b.uc.mem_read(0x466f0000, 0x46a00000 - 0x466f0000))))
        _RELOC_INDEX[b.label] = reloc.Index(regions)
    return _RELOC_INDEX[b.label]


def sram_model(name, a, ib, i_rows, trigs, blocks, sc, ic):
    """Variantes de relocalisation sur les traces de l'image : defauts et cout estime contre la 3.08 et le stock."""
    n_steady = len(steady_blocks(trigs, blocks))
    greedy, explicit = parse_sram_model(a.sram_model)
    base = replay_summary(replay(ib, None, a), i_rows, trigs, blocks, a.penalties)
    same = all(base[s][w][c] == ic["warm"][s][w][c] for s in STAGES + ("all",) for w in ("steady", "trig")
               for c in ("i_miss", "d_miss", "d_wb"))
    check(same, f"{name} : rejeu des traces sans relocalisation = modele warm du bloc (I {base['all']['steady']['i_miss']}"
                f", D {base['all']['steady']['d_miss']})")
    sets = [(n, rl, [], []) for n, rl in explicit]
    cand = None
    if greedy:
        code, data, gsets = greedy_sets(ib, n_steady, a.sram_budget)
        sets = gsets + sets
        idx = reloc_index(ib)
        cand = dict(code=[], data=[dict(range=r["range"], bytes=r["bytes"], misses_per_block=r["misses_per_block"],
                                         per_byte=round(r["per_byte"], 4), region=r["region"],
                                         stages=r["stages"]) for r in data])
        for r in code:
            st = idx.analyse(*r["lohi"])
            diff, fix, ins = reloc.difficulty(st)
            cand["code"].append(dict(range=r["range"], bytes=r["bytes"], entry=r["entry"],
                                     misses_per_block=r["misses_per_block"], per_byte=round(r["per_byte"], 4),
                                     region=r["region"], stages=r["stages"], relocation=st, difficulty=diff,
                                     sites_to_fix=fix, incoming=ins))
    stock_all = sc["warm"]["all"]["steady"]
    out = dict(baseline=base["all"], candidates=cand, sets={})
    b_all = base["all"]["steady"]
    print(f"  relocalisation modelisee en SRAM ({name}, 3.08, borne warm, regime) : I-defauts, D-defauts, "
          f"reecritures, lignes de code DDR, cout estime P=" + "/".join(map(str, a.penalties))
          + " (contre 3.08 ; contre stock)", flush=True)
    print(f"    {'3.08 actuelle':24s} {0:6d} o code {0:6d} o donnees | I {b_all['i_miss']:6.0f} D {b_all['d_miss']:5.0f}"
          f" wb {b_all['d_wb']:4.0f} lignes {b_all['ddr_code_lines']:6.0f} | "
          + " ".join(f"{b_all['estimate'][str(pn)]:6d} ({pct(b_all['estimate'][str(pn)], stock_all['estimate'][str(pn)])})"
                     for pn in a.penalties), flush=True)
    for sname, rl, crs, drs in sets:
        code_b = sum(h - l for l, h in K.merge_ranges(rl["code"]))
        data_b = sum(h - l for l, h in K.merge_ranges(rl["data"]))
        r = replay_summary(replay(ib, rl, a), i_rows, trigs, blocks, a.penalties)
        al = r["all"]["steady"]
        saved = b_all["i_miss"] - al["i_miss"]
        own = sum(x["misses_per_block"] for x in crs)
        row = dict(code=[[hex(l), hex(h)] for l, h in rl["code"]], data=[[hex(l), hex(h)] for l, h in rl["data"]],
                   code_bytes=code_b, data_bytes=data_b, steady=al, trig=r["all"]["trig"],
                   stages={s: dict(i_miss=r[s]["steady"]["i_miss"], d_miss=r[s]["steady"]["d_miss"])
                           for s in STAGES},
                   i_miss_saved=round(saved, 1), own_baseline_misses_of_ranges=round(own, 1),
                   d_miss_saved=round(b_all["d_miss"] - al["d_miss"], 1),
                   vs_image={str(pn): pct(al["estimate"][str(pn)], b_all["estimate"][str(pn)]) for pn in a.penalties},
                   vs_stock={str(pn): pct(al["estimate"][str(pn)], stock_all["estimate"][str(pn)])
                             for pn in a.penalties})
        out["sets"][sname] = row
        print(f"    {sname:24s} {code_b:6d} o code {data_b:6d} o donnees | I {al['i_miss']:6.0f} D {al['d_miss']:5.0f}"
              f" wb {al['d_wb']:4.0f} lignes {al['ddr_code_lines']:6.0f} | "
              + " ".join(f"{al['estimate'][str(pn)]:6d} ({row['vs_image'][str(pn)]} ; {row['vs_stock'][str(pn)]})"
                         for pn in a.penalties)
              + (f" | I evites {saved:.0f} pour {own:.0f} propres" if crs else ""), flush=True)
    if cand:
        print("    candidats code (defauts/octet, difficulte : sites a reecrire, entrants, entrees, tables) :", flush=True)
        for c in cand["code"]:
            rr = c["relocation"]
            print(f"      {c['range'][0]}..{c['range'][1]} {c['bytes']:5d} o {c['misses_per_block']:5.1f} "
                  f"({c['per_byte']:.4f}/o) {c['difficulty']:9s} sortants rel. {rr['outgoing_pc_relative']}, "
                  f"internes abs. {rr['internal_absolute']}, tables {rr['pc_relative_jump_tables']}, entrants "
                  f"{rr['incoming_absolute']}+{rr['incoming_pc_relative']} (+{rr['data_pointers']} ptr), entrees "
                  f"{rr['entry_point_count']} {c['region']}", flush=True)
    return out


def scenario(name, spec, a, stock_path, image_path):
    print(f"\n== {name} : {spec['what']}", flush=True)
    warm = (a.warm_smooth, a.warm_blocks)
    sb, s_rows, s_pcm, s_mix = run(stock_path, "stock", spec, a.blocks_of(name), warm,
                                   cache=dict(a.cache, keep=False) if a.cache else None)
    ib, i_rows, i_pcm, i_mix = run(image_path, "image", spec, a.blocks_of(name), warm, cache=a.cache)
    blocks = a.blocks_of(name)
    trigs = trig_blocks(spec, blocks)
    check(sb.smooth_error == 0 and ib.smooth_error == 0,
          f"parametres lisses = bruts apres {a.warm_smooth} appels de 0x40058474 (ecart stock {sb.smooth_error}, "
          f"image {ib.smooth_error})")
    res = dict(what=spec["what"], machines=[NAMES[m] for m in spec["machines"]], tracks=[t + 1 for t in spec["tracks"]],
               sends_delay_reverb=list(spec["sends"]), blocks=blocks, trig_blocks=trigs,
               smoothing_error=dict(stock=sb.smooth_error, image=ib.smooth_error),
               delay_time=dict(stock=sb.glide, image=ib.glide),
               dma=dict(stock=dict(starts=sb.dma.starts, bytes=sb.dma.bytes),
                        image=dict(starts=ib.dma.starts, bytes=ib.dma.bytes)))
    check(sb.glide["after_native_call"] == sb.glide["preset"] and ib.glide["after_native_call"] == ib.glide["preset"],
          f"temps de delay lisse 0x8000b980 au point fixe {sb.glide['preset']} ({sb.glide['target_samples']} "
          f"echantillons a {sb.glide['bpm']:.0f} BPM) : inchange apres 0x4005802e natif")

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
    if a.cache:
        sc = cache_summary(sb.crows, trigs, blocks, s_rows, a.penalties)
        ic = cache_summary(ib.crows, trigs, blocks, i_rows, a.penalties)
        res["cache"] = dict(stock=sc, image=ic)
        n_steady = len(steady_blocks(trigs, blocks))
        res["cache_offenders"] = {who: {bound: offenders(bb, bound, n_steady) for bound in ("warm", "flushed")
                                        if bound in a.cache["bounds"]} for who, bb in (("image", ib), ("stock", sb))}
        for bound in a.cache["bounds"]:
            print_cache_table(sc, ic, bound, a.penalties)
        top = res["cache_offenders"]["image"].get("warm")
        if top:
            print("  3.08, pires plages de code (defauts I par bloc de regime, borne warm) :", flush=True)
            for r in top["code"]:
                print(f"    {r['range'][0]}..{r['range'][1]} ({r['bytes']} o, entree {r['entry']}) "
                      f"{r['misses_per_block']:6.1f} {r['stages']} {r['region']}", flush=True)
            print("  3.08, pires plages de donnees (defauts D par bloc de regime, borne warm) :", flush=True)
            for r in top["data"]:
                print(f"    {r['range'][0]}..{r['range'][1]} ({r['bytes']} o) {r['misses_per_block']:6.1f} "
                      f"(lect {r['read_misses_per_block']}, ecr {r['write_misses_per_block']}) {r['stages']} "
                      f"{r['region']}", flush=True)
        if a.sram_model:
            res["sram_model"] = sram_model(name, a, ib, i_rows, trigs, blocks, sc, ic)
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
    ap.add_argument("--scenarios", default="six,four,retrig,delay", help="liste parmi " + ",".join(SCENARIOS))
    ap.add_argument("--blocks", type=int, default=40, help="blocs par scenario a un seul trig")
    ap.add_argument("--retrig-blocks", type=int, default=96, help="blocs du scenario retrig")
    ap.add_argument("--warm-smooth", type=int, default=800, help="appels de 0x40058474 avant la mesure")
    ap.add_argument("--warm-blocks", type=int, default=4, help="blocs complets sans trig avant la mesure")
    ap.add_argument("--no-reference", action="store_true", help="sauter le controle contre la boucle seule")
    ap.add_argument("--delay-blocks", type=int, default=240, help="blocs du scenario delay")
    ap.add_argument("--no-cache", action="store_true", help="sans modele de cache (plus rapide)")
    ap.add_argument("--cache-policy", choices=("rr", "lru"), default="rr",
                    help="remplacement : pseudo round-robin par ensemble (defaut) ou LRU")
    ap.add_argument("--cache-perturb", type=int, default=256,
                    help="borne perturb : lignes etrangeres chargees dans chaque cache avant chaque bloc")
    ap.add_argument("--penalties", default="20,40,80", help="penalites (cycles par ligne de 16 o) du cout estime")
    ap.add_argument("--sram-model", default="",
                    help="relocalisation modelisee en SRAM (image seule, borne warm, par rejeu des traces) : 'greedy' "
                         "(ensembles cumulatifs par defauts evites par octet) et/ou 'nom=debut-fin[:code|data],...', "
                         "separes par ';' ; voir README.md")
    ap.add_argument("--sram-budget", default="",
                    help="trous de SRAM libre en octets, separes par des virgules (ex. 2816,2304), pour l'ensemble "
                         "code-budget de --sram-model greedy ; vide : pas d'ensemble")
    a = ap.parse_args()
    a.blocks_of = lambda n: a.retrig_blocks if SCENARIOS[n]["retrig"] else a.blocks
    a.penalties = [int(x) for x in a.penalties.split(",")]
    a.sram_budget = [int(x, 0) for x in a.sram_budget.split(",") if x.strip()]
    a.cache = None if a.no_cache else dict(policy=a.cache_policy, perturb=a.cache_perturb,
                                           bounds=("warm", "perturb", "flushed"), keep=bool(a.sram_model))
    if a.sram_model and not a.cache:
        sys.exit("--sram-model demande le modele de cache (sans --no-cache)")
    t0 = time.time()
    device = json.loads((ROOT / "tweaks/model-cycles_OS1.13/device.json").read_text(encoding="utf-8"))

    print("Demarrage a froid natif des deux images", flush=True)
    stock, img = Staged(a.stock, "stock", cache=a.cache or dict(policy="rr", perturb=0, bounds=())), \
        Staged(a.image, "image", cache=a.cache or dict(policy="rr", perturb=0, bounds=()))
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
    cache_config = cache_configuration(a, stock, img)
    del stock, img
    sanity = cache_sanity(a.stock, a.cache) if a.cache else None

    results = {}
    for name in a.scenarios.split(","):
        if name == "delay":
            results[name] = delay_check(a, a.stock, a.image)
        else:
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
        stubs=dict(peripherals="lus a 0 (minuteurs DMA 0xfc07000c), sauf l'eDMA : transferts lances par START "
                               "executes aussitot, scatter/gather compris (edma.py), CSR relu a 0", sr=hex(0x2700),
                   movec="sautes au demarrage", page0="projetee",
                   ctx="RAW 0x800015a0, masques trig/LFO/evenement = trig, release 0, SND_KILL 0, arret 0, tampon k&1",
                   levels="0x40fe4cd0/0x40fe4c90 = 127 (pistes jouees), 0 sinon ; velocite 0x40fe4cdc = 127<<8",
                   raw_params="voix : voice_parity ; mixeur et FX : measure_playback_stages.py (auteur) ; "
                              "velocite -> destination neutre (16384, destination 0)",
                   settings="0x400449ce (defauts des reglages globaux de l'OS, sortie principale comprise)",
                   macsr="0x20 et accumulateurs a 0 avant chaque bloc et chaque appel de lissage (comme l'IRQ "
                         "0x40058ca0 ; le LFO 0x400918b0 bloque sinon)",
                   dma="eDMA emule (edma.py) : lignes du delay et de la reverb d'origine copiees comme par le "
                       "materiel, instantanement, sans passer par les caches",
                   delay_glide="temps de delay lisse 0x8000b980 pose au point fixe de sa cible (sinon 0 apres un "
                               "demarrage a froid, et le delay glisse depuis un temps nul)",
                   track_level=f"mot de niveau du mixeur = {LEVEL} (64) : la somme des voix ne sature pas",
                   warmup=dict(smoothing_calls=a.warm_smooth, full_blocks_without_trig=a.warm_blocks)),
        fx_prep=dict(address=hex(FX_PREP), note="le stock l'appelle du mixeur (etape X) ; la 3.08 l'appelle une fois "
                     "par bloc depuis l'enveloppe de V 0x401b72c8 ou depuis le delay 0x401b7372 : colonne fx_prep"),
        skipped={"d": "FX par piste, HALL et sidechain de la 3.08 : leur etat (mode, actif, pret, gain) vit dans le BSS "
                      "des modules, sans table de symboles dans le depot (BUILD.json ne donne que des drapeaux) ; "
                      "sidechain et HALL sont des crochets de build plus un etat d'interface, pas des parametres du "
                      "bloc RAW : on ne peut pas les allumer par la memoire sans deviner des adresses"},
        cache=dict(config=cache_config, policy=a.cache["policy"] if a.cache else None,
                   bounds=dict(warm="etat garde d'un bloc a l'autre (meilleur cas)",
                               perturb=f"{a.cache_perturb} lignes etrangeres chargees dans chaque cache avant "
                                       "chaque bloc",
                               flushed="caches vides au debut de chaque bloc (pire cas ; les reecritures des lignes "
                                       "sales du bloc precedent ne sont pas comptees)"),
                   penalties=a.penalties,
                   estimate="instructions + P x (defauts I + defauts D + reecritures) + P/2 x (acces sans cache + "
                            "ecritures write-through) ; P en cycles par ligne de 16 octets, hypothese ; pas des cycles",
                   sanity=sanity,
                   not_modelled="pipeline, tampon d'ecriture (DESB), tampon de remplissage, prechargement du fetch, "
                                "cache de branchements, contention du bus avec le DMA, pile reelle de l'IRQ (la pile "
                                "du banc 0x9f00xxxx est comptee a part, d_bench), OS entre deux blocs")
        if a.cache else None,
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
