"""Banc portable : demarrage a froid natif d'une image MAIN OS (stock 1.13 ou Supermodel SMCLEAN1) et moteur de la
vraie boucle des voix sur la memoire ainsi obtenue, sans metadonnees de build ni chemin absolu.

Pourquoi : les preuves historiques (test_stock_machine_parity.py, measure_stock_voice_cost.py) partent d'un instantane
pris apres le chargeur, puis reinjectent le code des modules et les copies SRAM tardives a partir de BUILD.json /
output/firmware/*.json, absents du depot. Ici tout vient des .syx :

  1. section 3 depaquetee (mtlib) et posee a 0x40000400, comme le fait le bootloader ;
  2. execution du propre code de demarrage de l'image de 0x4000052c a 0x40000542, c'est-a-dire jusqu'a l'activation
     des caches, juste avant l'appel du main de l'OS 0x400cefa0 : copie ROM -> SRAM 0x4000045c puis, pour l'OS
     d'origine, effacement du BSS 0x400004b2 ; pour une image SMCLEAN1, l'entree 0x401aa180 recopie le chargeur a
     0x466f0000, qui copie la charge utile a 0x43000000, efface BSS, 0x46700000..0x46a00000 et la SRAM, puis pose
     chaque segment de la table (copie brute, ou delta-16 quand le bit 31 de la longueur est mis) ;
  3. verification que la memoire finale contient exactement chaque segment decode ici en Python (deux encodages) ;
  4. initialisation native du moteur audio 0x4005974c (voix remises a zero par le code de l'image, detours compris).

L'EMAC est emulee par emac_state.ExtendedEMAC (comme les preuves de l'auteur) mais decodee a l'execution : un crochet
global compte les instructions et, a la premiere rencontre d'un mot de ligne A, desassemble a partir de cette adresse
(objdump m68k, emac.objdump_tool). Aucune plage de code n'est a declarer, et un saut pose a la place d'une instruction
EMAC d'origine n'est jamais pris pour de l'EMAC. Le compte est celui de mcengine.Engine.count_instructions (verifie
identique, bloc par bloc, sur l'OS d'origine par voice_parity.py).

Ce banc compte des instructions Unicorn, pas des cycles ColdFire (voir README.md).
"""
import hashlib
import os
import pathlib
import struct
import sys
import tempfile

import numpy as np
from unicorn import Uc, UcError, UC_ARCH_M68K, UC_MODE_BIG_ENDIAN, UC_HOOK_CODE, UC_HOOK_MEM_UNMAPPED
from unicorn import m68k_const as C

HERE = pathlib.Path(__file__).resolve().parent
for _p in (HERE.parent, HERE.parent.parent):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mtlib import aplib, container          # noqa: E402
from mtlib.syx import unwrap                # noqa: E402
import emac                                 # noqa: E402
from emac_state import ExtendedEMAC         # noqa: E402
import mcengine as E                        # noqa: E402

BASE = 0x40000400
BOOT_FROM, BOOT_TO = 0x4000052c, 0x40000542  # copie SRAM, chargeur / clearBSS ; s'arrete avant caches et main
AUDIO_INIT = 0x4005974c                      # init native du moteur : 0x400564e2, 0x400582c4, remise a zero des voix
VOICE_CALL = 0x4005981e                      # jsr de la fonction audio 0x4005979e vers la boucle des voix
SMCLEAN = 0x401aa140                         # en-tete SMCLEAN1 (fin du MAIN OS 1.13 d'origine)
MIX_GAIN = 0x40a78c08                        # gains du mixeur par piste (test_model_tg.MIX_GAIN)
TRACK_LEVEL = 0x40fe4cdc                     # 6 x 16 bits que test_stock_machine_parity.py met a 127 << 8
# Bloc de controle du banc, hors de toute zone de l'OS ou des modules : retour, parametres des pistes, pile.
SCRATCH = 0x9f000000
STOP = SCRATCH
PARAMS = SCRATCH + 0x1000
STACK = SCRATCH + 0x10000
MAPS = ((0x00000000, 0x00001000),            # 0x4005974c efface *(voix+0x318) avant de l'avoir pose : 48 octets a 0
        (0x40000000, 0x08000000),            # image, BSS, SDRAM (voix, transit 0x43000000, modules 0x466f0000..)
        (0x48000000, 0x08000000),            # vue sans cache de la SDRAM
        (0x80000000, 0x00020000),            # SRAM interne
        (0x90000000, 0x00020000),            # pile du demarrage
        (0xec000000, 0x00100000),            # FlexBus (bit 11 efface au demarrage)
        (0xfc000000, 0x00100000),            # peripheriques, lus a 0 (minuteurs DMA du regulateur de charge)
        (SCRATCH, 0x00020000))
EMAC_MNEMONICS = ("macl", "msacl", "macw", "msacw", "movclrl")


def read_main_os(path):
    """(MAIN OS depaquete, SHA-256 du fichier .syx)."""
    raw = pathlib.Path(path).read_bytes()
    stream, _ = unwrap(raw)
    pkg = container.parse(stream)
    sec = next(s for s in pkg["sections"] if s["id"] == 3)
    image, _ = aplib.depack(pkg["blob"][sec["off"]:sec["off"] + sec["size"]])
    return image, hashlib.sha256(raw).hexdigest()


def smclean(image):
    """En-tete et segments SMCLEAN1 decodes comme le chargeur 0x466f0000 : spans = [(adresse, octets, encodage)].
    None pour une image sans SMCLEAN1 (OS d'origine)."""
    at = SMCLEAN - BASE
    if image[at:at + 8] != b"SMCLEAN1":
        return None
    (version, entry, run, loader_src, loader_size, payload_src, payload_size, decoded_size, count,
     boot) = struct.unpack_from(">10I", image, at + 8)
    assert version == 1 and payload_size == decoded_size, (version, payload_size, decoded_size)
    payload = image[payload_src - BASE:payload_src - BASE + payload_size]
    assert struct.unpack_from(">I", payload)[0] == count
    spans = []
    for i in range(count):
        dst, raw_len, off = struct.unpack_from(">III", payload, 4 + 12 * i)
        if raw_len & 0x80000000:
            # delta-16 (boucle 0x466f00b6) : n = (raw_len >> 1) & 0x3ffffffe octets source ; chaque mot 16 bits signe
            # s'ajoute a un cumul 32 bits parti de 0, ecrit en mot long : 2 n octets en sortie.
            n = (raw_len >> 1) & 0x3ffffffe
            acc, out = 0, bytearray()
            for d in struct.unpack_from(">%dh" % (n // 2), payload, off):
                acc = (acc + d) & 0xffffffff
                out += struct.pack(">I", acc)
            spans.append((dst, bytes(out), "delta16"))
        else:                                # copie de mots longs : raw_len & 0x7ffffffc octets
            n = raw_len & 0x7ffffffc
            spans.append((dst, payload[off:off + n], "raw"))
    return dict(entry=entry, run=run, loader=(loader_src, loader_size), payload=(payload_src, payload_size),
                boot=boot, spans=spans)


def _privileged_sites(regions):
    sites = set()
    for at, raw in regions:
        sites.update(at + i for i in range(0, len(raw) - 3, 2) if raw[i:i + 2] == b"\x4e\x7b")
    return sites


class Booted:
    """Une image demarree a froid par son propre code, puis moteur audio initialise par son 0x4005974c.
    patches : [(va, octets)] ecrits avant le demarrage (contrefactuels du banc)."""

    def __init__(self, path, label, patches=()):
        self.label = label
        self.image, self.sha256 = read_main_os(path)
        self.main_os_sha256 = hashlib.sha256(self.image).hexdigest()
        self.layout = smclean(self.image)
        uc = self.uc = Uc(UC_ARCH_M68K, UC_MODE_BIG_ENDIAN)
        uc.ctl_set_cpu_model(C.UC_CPU_M68K_ANY)
        for at, size in MAPS:
            uc.mem_map(at, size)
        uc.mem_write(BASE, self.image)
        uc.mem_write(STOP, b"\x4e\x71\x4e\x71")
        self.unmapped = []
        uc.hook_add(UC_HOOK_MEM_UNMAPPED, self._on_unmapped)
        self._boot()
        for va, raw in patches:
            uc.mem_write(va, bytes(raw))
        self.emac = ExtendedEMAC(uc)
        self.kind = {}            # pc -> False (pas EMAC) ou octets de l'instruction EMAC decodee
        self.window = {}          # decodages objdump deja faits : adresse -> (taille, mnemonique, operandes)
        self.count = 0
        self.emac_sites = 0
        uc.hook_add(UC_HOOK_CODE, self._step)
        self.call(AUDIO_INIT)
        self.init_instructions = self.count
        self.trk = [dict(machine=0, pitch=64, note=60, color=0, shape=0, sweep=0, contour=0,
                         punch=0, gate=0, finetune=64, decay=40) for _ in range(6)]

    def _on_unmapped(self, uc, access, addr, size, value, ud):
        self.unmapped.append((uc.reg_read(C.UC_M68K_REG_PC), addr))
        return False

    def _boot(self):
        """Demarrage natif de 0x4000052c a 0x40000542 ; les movec (caches, ACR) sont sautes."""
        uc = self.uc
        regions = [(BASE, self.image)]
        if self.layout:
            src, n = self.layout["loader"]
            regions.append((self.layout["run"], self.image[src - BASE:src - BASE + n]))
            regions += [(at, raw) for at, raw, _ in self.layout["spans"]]
        self.boot_movec = []                     # movec sautes mais notes : (pc, code du registre, valeur ecrite)

        def skip(u, pc, size, data):
            w = struct.unpack(">H", bytes(u.mem_read(pc + 2, 2)))[0]
            rn = (C.UC_M68K_REG_A0 if w & 0x8000 else C.UC_M68K_REG_D0) + ((w >> 12) & 7)
            self.boot_movec.append((pc, w & 0xfff, u.reg_read(rn) & 0xffffffff))
            u.reg_write(C.UC_M68K_REG_PC, pc + 4)
        hooks = [uc.hook_add(UC_HOOK_CODE, skip, begin=s, end=s) for s in _privileged_sites(regions)]
        uc.reg_write(C.UC_M68K_REG_SR, 0x2700)
        uc.reg_write(C.UC_M68K_REG_A7, 0x90010000)
        uc.emu_start(BOOT_FROM, BOOT_TO, count=400_000_000)
        assert uc.reg_read(C.UC_M68K_REG_PC) == BOOT_TO, hex(uc.reg_read(C.UC_M68K_REG_PC))
        for h in hooks:
            uc.hook_del(h)
        assert not self.unmapped, [(hex(a), hex(b)) for a, b in self.unmapped[:4]]
        self.span_check = None
        if self.layout:
            spans = self.layout["spans"]
            # Un segment ulterieur l'emporte sur un precedent : on compare la memoire a la superposition attendue.
            expected = {}
            for at, raw, _ in spans:
                for i in range(0, len(raw), 4):
                    expected[at + i] = raw[i:i + 4]
            different = [hex(a) for a, w in expected.items() if bytes(uc.mem_read(a, 4)) != w]
            self.span_check = dict(spans=len(spans), raw=sum(e == "raw" for *_, e in spans),
                                   delta16=sum(e == "delta16" for *_, e in spans),
                                   bytes=sum(len(r) for _, r, _ in spans), words_different=len(different),
                                   first_different=different[:8])
            assert not different, different[:8]

    # --- EMAC decodee a l'execution, et compteur d'instructions ---
    def _decode(self, pc):
        if pc not in self.window:
            try:
                raw = bytes(self.uc.mem_read(pc, 0x400))
            except UcError:
                raw = bytes(self.uc.mem_read(pc, 16))
            fd, path = tempfile.mkstemp(suffix=".bin")
            try:
                os.write(fd, raw)
                os.close(fd)
                self.window.update(emac.disasm(path, pc, pc, pc + len(raw) - 10))
            finally:
                os.unlink(path)
        size, mn, ops = self.window[pc]
        if mn in EMAC_MNEMONICS or (mn == "movel" and any(r in ops for r in ("%acc", "%macsr", "%mask"))):
            self.emac.ops[pc] = (size, mn, ops)
            f = self.emac._compile(pc, size, mn, ops)
            if f is not None:
                self.emac.fast[pc] = f
            else:
                self.emac.fast.pop(pc, None)
            self.emac_sites += 1
            return bytes(self.uc.mem_read(pc, size))
        return False

    def _step(self, uc, pc, size, ud):
        self.count += 1
        k = self.kind.get(pc)
        if k is None:
            k = self.kind[pc] = self._decode(pc) if uc.mem_read(pc, 1)[0] >> 4 == 0xA else False
        if k:
            if bytes(uc.mem_read(pc, len(k))) != k:          # code reecrit depuis le decodage
                self.window.pop(pc, None)
                k = self.kind[pc] = self._decode(pc)
                if not k:
                    return
            self.emac._hook(uc, pc, size, None)

    # --- appels ---
    def call(self, fn, *args, limit=20_000_000):
        sp = STACK - 0x400
        self.uc.mem_write(sp, struct.pack(">I" + "I" * len(args), STOP, *[a & 0xffffffff for a in args]))
        self.uc.reg_write(C.UC_M68K_REG_A7, sp)
        self.uc.reg_write(C.UC_M68K_REG_SR, 0x2700)
        self.uc.emu_start(fn, STOP, count=limit)
        pc = self.uc.reg_read(C.UC_M68K_REG_PC)
        assert pc == STOP, (self.label, hex(fn), hex(pc))
        return self.uc.reg_read(C.UC_M68K_REG_D0)

    def u32(self, va):
        return struct.unpack(">I", self.uc.mem_read(va, 4))[0]

    def set(self, t, **kw):
        self.trk[t].update(kw)

    def _write_params(self):
        """Comme mcengine.Engine._write_params, dans le bloc du banc (PARAMS)."""
        for t in range(6):
            self.uc.mem_write(E.PMOD + 4 * t, struct.pack(">i", int(round(self.trk[t]["note"] * 65536))))
            p = PARAMS + 0xe + t * 0x42
            for k, slot in E.SLOT.items():
                self.uc.mem_write(p + slot * 2, struct.pack(">h", int(round(self.trk[t][k] * 256))))

    def block(self, trig_mask=0, release_mask=0, entry=E.VOICE_LOOP):
        """Un bloc de 32 trames : entry(out=0x80001858, params, trig, release), detours de l'image compris.
        Retourne (pcm 6 x 32 int64, instructions executees)."""
        self._write_params()
        sp = STACK - 0x100
        self.uc.mem_write(sp, struct.pack(">IIIII", STOP, E.TRACK_BASE, PARAMS, trig_mask, release_mask))
        self.uc.reg_write(C.UC_M68K_REG_A7, sp)
        self.uc.reg_write(C.UC_M68K_REG_SR, 0x2700)
        before = self.count
        self.uc.emu_start(entry, STOP, count=20_000_000)
        pc = self.uc.reg_read(C.UC_M68K_REG_PC)
        assert pc == STOP, (self.label, hex(entry), hex(pc))
        raw = self.uc.mem_read(E.TRACK_BASE, 6 * 0x80)
        return np.frombuffer(bytes(raw), dtype=">i4").reshape(6, 32).astype(np.int64), self.count - before
