#!/usr/bin/env python3
"""Carte de la SRAM interne (64 Ko, 0x80000000..0x8000ffff, RAMBAR1 = 0x80000235) : OS 1.13 d'origine contre une image
Supermodel, octet par octet, a partir des deux .syx seulement.

Trois sources de preuve, combinees de facon prudente :

  1. contenu : la SRAM apres le demarrage natif (portable.Booted). L'OS d'origine copie 0x4019b590..0x401a2a50 a
     0x80000000 et efface jusqu'a 0x80008000, puis 0x401a2a50..0x401aa140 a 0x80008000 et efface jusqu'a 0x80010000
     (0x4000045c) : donnees initialisees et code en SRAM, puis BSS. Pour une image SMCLEAN1, chaque segment de la table
     pose en SRAM est liste (adresse, taille) : c'est ce que les mods y placent ;
  2. references statiques, dans la memoire demarree (image 0x40000400.., modules 0x466f0000..0x46a00000, SRAM
     elle-meme) desassemblee par objdump : operandes (abs.l partout, #imm.l des move/movea/lea/pea/cmpa/adda/suba ;
     en SRAM, seulement le code que le banc a execute), tables (au moins 3 mots pairs consecutifs de valeur
     0x8000xxxx) et references faibles (tout autre mot de 32 bits qui tombe dans la SRAM). Tables et faibles
     comprennent des faux positifs (tables de valeurs 0x8000xxxx, masques) : ils ne peuvent que marquer une plage
     occupee. Les `move.l #imm,sp` et `lea abs,sp` sont listes a part (pile en SRAM) ;
  3. acces dynamiques : lectures, ecritures et instructions executees en SRAM pendant l'init du moteur 0x4005974c, la
     mise en place du banc audio_block (reglages, lissage, preparation des FX) et tous les blocs des scenarios six,
     four, retrig et delay (avec et sans envoi), plus les octets lus ou ecrits par l'eDMA emule (TCD en SRAM compris).

Une plage n'est dite libre que si elle est nulle apres le demarrage, sans reference statique qui pointe dedans et sans
acces dynamique. Ce que le banc ne voit pas : le main de l'OS, l'interface, le sequenceur, l'USB, le MIDI, les autres
interruptions ; une adresse calculee (base + index) n'apparait statiquement que par sa base. D'ou la seconde colonne :
la reference statique la plus proche en dessous de chaque plage libre (un tableau qui commence la peut s'y etendre).

    .venv/bin/python tools/emu/bench/sram_map.py \\
        --image docs/flasher/Supermodel_Full_3.08_6786ab1d8e7b.syx --stock firmware/model-cycles_OS1.13.syx \\
        --output build/bench/sram-map-308.json
"""
import argparse
import bisect
import json
import os
import re
import subprocess
import tempfile
import pathlib
import struct
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent), str(HERE.parent.parent)]

import audio_block as AB                    # noqa: E402
import emac as EM                           # noqa: E402
import portable as P                        # noqa: E402
from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE, UC_MEM_WRITE  # noqa: E402

SRAM, SRAM_SIZE = 0x80000000, 0x10000
MODULES = (0x466f0000, 0x46a00000)
R, W, X, D = 1, 2, 4, 8                     # lu, ecrit, execute, touche par l'eDMA
PHASES = ("init", "setup", "blocks")


class _DmaView:
    """Vue de l'Uc pour edma.EDMA : note les octets SRAM lus et ecrits par le maitre DMA (hors crochets Unicorn)."""

    def __init__(self, uc, owner):
        self._uc, self._owner = uc, owner

    def _mark(self, addr, n):
        for a in range(addr, addr + n):
            if SRAM <= a < SRAM + SRAM_SIZE:
                self._owner.mark(a - SRAM, D)

    def mem_read(self, addr, n):
        self._mark(addr, n)
        return self._uc.mem_read(addr, n)

    def mem_write(self, addr, data):
        self._mark(addr, len(data))
        return self._uc.mem_write(addr, data)

    def __getattr__(self, name):
        return getattr(self._uc, name)


class Mapped(AB.Staged):
    """Staged + carte des acces a la SRAM par phase (boot exclu : il copie et efface toute la SRAM)."""

    def __init__(self, path, label):
        self.phase = None
        self.maps = {p: bytearray(SRAM_SIZE) for p in PHASES}
        self.sp_writes = []
        super().__init__(path, label)
        self.dma.uc = _DmaView(self.uc, self)

    def mark(self, off, flag):
        if self.phase is not None:
            self.maps[self.phase][off] |= flag

    def _boot(self):
        uc = self.uc
        uc.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, self._sram_mem, begin=SRAM, end=SRAM + SRAM_SIZE - 1)
        uc.hook_add(UC_HOOK_CODE, self._sram_code, begin=SRAM, end=SRAM + SRAM_SIZE - 1)
        super()._boot()
        self.after_boot = bytes(uc.mem_read(SRAM, SRAM_SIZE))
        self.phase = "init"                      # Booted.__init__ appelle ensuite AUDIO_INIT

    def _sram_mem(self, uc, access, addr, size, value, ud):
        if self.phase is not None:
            m, f = self.maps[self.phase], W if access == UC_MEM_WRITE else R
            for a in range(addr - SRAM, min(addr - SRAM + size, SRAM_SIZE)):
                m[a] |= f

    def _sram_code(self, uc, pc, size, ud):
        if self.phase is not None:
            m = self.maps[self.phase]
            for a in range(pc - SRAM, min(pc - SRAM + size, SRAM_SIZE)):
                m[a] |= X


def play(path, label, spec, blocks, warm):
    b = Mapped(path, label)
    b.phase = "setup"
    AB.setup(b, spec, *warm)
    b.phase = "blocks"
    mask = sum(1 << t for t in spec["tracks"])
    trigs = set(AB.trig_blocks(spec, blocks))
    for k in range(blocks):
        b.audio_block(AB.ctx_for(mask if k in trigs else 0, k))
    assert not b.unmapped, (label, [(hex(a), hex(c)) for a, c in b.unmapped[:4]])
    return b


# --- references statiques ---
ADDR_IMM = ("movel", "moveal", "lea", "pea", "cmpal", "addal", "subal")   # #imm.l pris pour une adresse
OPERAND = re.compile(r"(#?)(-?)(0x[0-9a-f]+|\d+)")


def objdump_refs(at, raw):
    """Operandes SRAM des instructions decodees (balayage lineaire d'objdump, EMAC comprise) : [(site, cible)].
    Un operande absolu 0x8000xxxx compte toujours ; un immediat seulement pour un mnemonique d'adresse (ADDR_IMM),
    pas pour andi/eori/addi/cmpi (masques, constantes)."""
    fd, tmp = tempfile.mkstemp(suffix=".bin")
    try:
        os.write(fd, raw)
        os.close(fd)
        out = subprocess.run([EM.objdump_tool(), "-D", "-b", "binary", "-m", "m68k:isa-c:emac",
                              f"--adjust-vma={at:#x}", tmp], capture_output=True, text=True, check=True).stdout
    finally:
        os.unlink(tmp)
    refs = []
    for ln in out.splitlines():
        parts = ln.split("\t")
        if len(parts) < 3 or ("0x8000" not in parts[2] and "#-21474" not in parts[2]):
            continue
        mn, _, ops = parts[2].strip().partition(" ")
        for imm, neg, num in OPERAND.findall(ops):
            v = int(num, 16) if num.startswith("0x") else int(num)
            v = (-v if neg else v) & 0xffffffff
            if SRAM <= v < SRAM + SRAM_SIZE and (not imm or mn in ADDR_IMM):
                refs.append((int(parts[0].strip().rstrip(":"), 16), v - SRAM))
    return refs


def static_refs(b, executed):
    """References statiques a la SRAM dans la memoire demarree.
    strong : operandes d'instructions (objdump_refs) ; table : suites d'au moins 3 mots de 32 bits pairs a valeur
    SRAM (tables de pointeurs, p. ex. CHORD 0x40118590) ; weak : tout autre mot a valeur SRAM (souvent des donnees :
    tables Q31 pres de -1, motifs 0x8000). Piles : move.l #imm,sp / lea abs,sp vers la SRAM."""
    regions = [(P.BASE, bytes(b.uc.mem_read(P.BASE, len(b.image)))), (SRAM, b.after_boot)]
    # Le contenu de la SRAM est surtout des donnees (tables CHORD de l'OS d'origine, etats de voix) : ses operandes
    # ne comptent comme forts que si l'instruction a ete executee par le banc ; les autres vont dans weak.
    if b.layout:
        lo, hi = MODULES
        regions.append((lo, bytes(b.uc.mem_read(lo, hi - lo))))
    strong, table, weak, stacks = {}, {}, {}, []
    for at, raw in regions:
        sites = set()
        for site, off in objdump_refs(at, raw):
            if at == SRAM and not executed[site - SRAM]:
                continue
            strong.setdefault(off, []).append(site)
            sites.add(site)
        hits = []
        for i in range(0, len(raw) - 3, 2):
            if raw[i] != 0x80 or raw[i + 1] != 0x00:
                continue
            v = struct.unpack_from(">I", raw, i)[0]
            hits.append((at + i, v - SRAM))
            if i >= 2 and raw[i - 2:i] in (b"\x2e\x7c", b"\x4f\xf9"):     # movea.l #imm,sp ; lea abs.l,sp
                stacks.append(dict(site=hex(at + i - 2), value=hex(v)))
        pos = {s: off for s, off in hits}
        for s, off in hits:
            if any(s - d in sites for d in (2, 4, 6, 8)) or s in sites:
                continue                                         # deja compte comme operande
            run = [s]
            for step in (-4, 4):
                k = s + step
                while k in pos and not pos[k] & 1:
                    run.append(k)
                    k += step
            (table if len(run) >= 3 and not off & 1 else weak).setdefault(off, []).append(s)
    return strong, table, weak, stacks


def runs(flags, pred):
    """Plages contigues [debut, fin) ou pred(i) est vrai."""
    out, start = [], None
    for i in range(len(flags) + 1):
        ok = i < len(flags) and pred(i)
        if ok and start is None:
            start = i
        elif not ok and start is not None:
            out.append((start, i))
            start = None
    return out


def analyse(b, runtime, strong, table, weak, minimum=64):
    """Plages libres : nulles apres demarrage, sans reference forte ni table qui pointe dedans, sans acces dynamique ;
    pour chacune, la reference la plus proche en dessous (un objet qui y commence peut s'etendre) et les references
    faibles qui tombent dedans (a juger a la main)."""
    content = b.after_boot
    ref_at = bytearray(SRAM_SIZE)
    for refs in (strong, table):
        for off in refs:
            if 0 <= off < SRAM_SIZE:
                ref_at[off] = 1
    used = bytearray(1 if (content[i] or ref_at[i] or runtime[i]) else 0 for i in range(SRAM_SIZE))
    free = [(lo, hi) for lo, hi in runs(used, lambda i: not used[i]) if hi - lo >= minimum]
    keys = sorted(set(o for r in (strong, table) for o in r if 0 <= o < SRAM_SIZE))
    rows = []
    for lo, hi in free:
        j = bisect.bisect_left(keys, lo) - 1
        below = keys[j] if j >= 0 else None
        k = bisect.bisect_left(keys, hi)
        above = keys[k] if k < len(keys) else None
        last_used = next((i for i in range(lo - 1, -1, -1) if used[i]), None)
        sites = (strong.get(below, []) + table.get(below, [])) if below is not None else []
        rows.append(dict(range=[hex(SRAM + lo), hex(SRAM + hi)], bytes=hi - lo,
                         ref_below=hex(SRAM + below) if below is not None else None,
                         ref_below_sites=[hex(x) for x in sites[:4]],
                         ref_above=hex(SRAM + above) if above is not None else None,
                         last_used_below=hex(SRAM + last_used) if last_used is not None else None,
                         weak_inside={hex(SRAM + o): [hex(x) for x in v[:3]] for o, v in sorted(weak.items())
                                      if lo <= o < hi}))
    return used, free, rows


STOCK_INIT = ((0x0000, 0x74c0), (0x8000, 0xf6f0))   # copies de donnees initialisees du stock (0x4000045c), puis BSS


def holes(b, runtime, strong, table, weak, minimum=256):
    """Vue par trous, moins morcelee que analyse() : nulle apres demarrage, sans acces dynamique, sans operande qui
    pointe dedans ; les references de table et faibles sont comptees (souvent des tables de valeurs 0x8000xxxx, a
    juger a la main), et la part dans chaque zone du stock : donnees initialisees (un objet du stock ou d'un mod y vit
    sans doute, nul au depart ou servi hors du banc : USB, interface, voix Syntakt) ou BSS (seulement efface)."""
    content = b.after_boot
    hit = bytearray(SRAM_SIZE)
    for off in strong:
        if 0 <= off < SRAM_SIZE:
            hit[off] = 1
    out = []
    for lo, hi in runs(hit, lambda i: not (content[i] or runtime[i] or hit[i])):
        if hi - lo < minimum:
            continue
        inside = lambda r: sum(1 for o in r if lo <= o < hi)
        data = sum(max(0, min(hi, z) - max(lo, a)) for a, z in STOCK_INIT)
        out.append(dict(range=[hex(SRAM + lo), hex(SRAM + hi)], bytes=hi - lo, stock_data=data, stock_bss=hi - lo - data,
                        tables_inside=inside(table), weak_inside=inside(weak)))
    return out


def used_runs(b, runtime, strong, table, gran=16):
    """Carte grossiere des plages occupees (tranches de gran octets fusionnees) : ce qui les occupe."""
    tags = []
    for lo in range(0, SRAM_SIZE, gran):
        seg = range(lo, lo + gran)
        t = ""
        if any(runtime[i] & X for i in seg):
            t += "x"
        if any(runtime[i] & W for i in seg):
            t += "w"
        if any(runtime[i] & R for i in seg):
            t += "r"
        if any(runtime[i] & D for i in seg):
            t += "d"
        if any(b.after_boot[i] for i in seg):
            t += "c"
        if any(i in strong or i in table for i in seg):
            t += "s"
        tags.append(t)
    out, i = [], 0
    while i < len(tags):
        j = i
        while j + 1 < len(tags) and bool(tags[j + 1]) == bool(tags[i]):
            j += 1
        kinds = sorted(set("".join(tags[i:j + 1])))
        out.append(dict(range=[hex(SRAM + i * gran), hex(SRAM + (j + 1) * gran)], bytes=(j + 1 - i) * gran,
                        used=bool(tags[i]), evidence="".join(kinds)))
        i = j + 1
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--image", type=pathlib.Path, required=True)
    ap.add_argument("--stock", type=pathlib.Path, required=True)
    ap.add_argument("--output", type=pathlib.Path, required=True)
    ap.add_argument("--scenarios", default="six,four,retrig,delay")
    ap.add_argument("--blocks", type=int, default=40)
    ap.add_argument("--retrig-blocks", type=int, default=96)
    ap.add_argument("--delay-blocks", type=int, default=240)
    a = ap.parse_args()
    t0 = time.time()
    warm = (800, 4)
    result = dict(bench="tools/emu/bench/sram_map.py", hardware_tested=False, images={})
    for label, path in (("stock", a.stock), ("image", a.image)):
        runtime = bytearray(SRAM_SIZE)
        by_phase = {p: bytearray(SRAM_SIZE) for p in PHASES}
        first = None
        for name in a.scenarios.split(","):
            spec = AB.SCENARIOS[name]
            blocks = a.retrig_blocks if spec["retrig"] else a.delay_blocks if name == "delay" else a.blocks
            variants = [spec, dict(spec, sends=(0, 0))] if name == "delay" else [spec]
            for v in variants:
                print(f"{label} {name} {v['sends']} : {blocks} blocs", flush=True)
                b = play(path, label, v, blocks, warm)
                first = first or b
                for p in PHASES:
                    m = b.maps[p]
                    for i in range(SRAM_SIZE):
                        if m[i]:
                            by_phase[p][i] |= m[i]
                            runtime[i] |= m[i]
        b = first
        strong, table, weak, stacks = static_refs(b, bytes(1 if x & X else 0 for x in runtime))
        used, free, rows = analyse(b, runtime, strong, table, weak)
        segs = [dict(dst=hex(at), end=hex(at + len(raw)), bytes=len(raw), encoding=enc)
                for at, raw, enc in (b.layout["spans"] if b.layout else []) if SRAM <= at < SRAM + SRAM_SIZE]
        nonzero = sum(1 for x in b.after_boot if x)
        touched = {k: sum(1 for x in runtime if x & f) for k, f in (("read", R), ("write", W), ("exec", X),
                                                                     ("dma", D))}
        touched["any"] = sum(1 for x in runtime if x)
        n_ref = lambda r: sum(1 for o in r if 0 <= o < SRAM_SIZE)
        print(f"\n== {label} : SRAM non nulle apres demarrage {nonzero} o ; acces dynamiques {touched} ; "
              f"adresses SRAM referencees : operandes {n_ref(strong)}, tables {n_ref(table)}, faibles {n_ref(weak)}",
              flush=True)
        print(f"  segments SMCLEAN1 en SRAM : {len(segs)} ({sum(s['bytes'] for s in segs)} o)", flush=True)
        for s in segs:
            print(f"    {s['dst']}..{s['end']} {s['bytes']} o {s['encoding']}", flush=True)
        print(f"  pile en SRAM (move.l #imm,sp / lea abs,sp vers 0x8000xxxx) : {stacks or 'aucune'}", flush=True)
        print(f"  plages libres (nulles apres demarrage, sans operande ni table, sans acces ; >= 64 o) : "
              f"{len(free)}, {sum(h - l for l, h in free)} o ; octets occupes {sum(used)}", flush=True)
        for r in rows:
            print(f"    {r['range'][0]}..{r['range'][1]} {r['bytes']:6d} o ; ref en dessous {r['ref_below']} "
                  f"(sites {r['ref_below_sites'][:2]}) ; dernier octet occupe {r['last_used_below']} ; "
                  f"ref au-dessus {r['ref_above']} ; faibles dedans {len(r['weak_inside'])}", flush=True)
        big = holes(b, runtime, strong, table, weak)
        print(f"  trous (nuls, sans acces ni operande ; tables et faibles comptees ; >= 256 o) : {len(big)}", flush=True)
        for r in big:
            print(f"    {r['range'][0]}..{r['range'][1]} {r['bytes']:6d} o ; donnees du stock {r['stock_data']} o, BSS du stock {r['stock_bss']} o ; tables {r['tables_inside']}, "
                  f"faibles {r['weak_inside']}", flush=True)
        exec_runs = [(hex(SRAM + lo), hex(SRAM + hi), hi - lo) for lo, hi in runs(runtime, lambda i: runtime[i] & X)]
        dump = lambda r: {hex(SRAM + o): [hex(x) for x in v[:6]] + (["..."] if len(v) > 6 else [])
                          for o, v in sorted(r.items()) if 0 <= o < SRAM_SIZE}
        result["images"][label] = dict(
            file=path.name, nonzero_after_boot=nonzero, touched=touched, smclean_sram_segments=segs,
            stack_in_sram=stacks, free=rows, holes=big, free_bytes=sum(h - l for l, h in free), used_bytes=sum(used),
            executed_runs=exec_runs, map16=used_runs(b, runtime, strong, table),
            phases={p: dict(read=sum(1 for x in m if x & R), write=sum(1 for x in m if x & W),
                            exec=sum(1 for x in m if x & X), dma=sum(1 for x in m if x & D))
                    for p, m in by_phase.items()},
            static_refs=dict(operands=dump(strong), tables=dump(table), weak=dump(weak)),
            runtime_map=runtime.hex(), after_boot=b.after_boot.hex())
    result["seconds"] = round(time.time() - t0, 1)
    a.output.parent.mkdir(parents=True, exist_ok=True)
    a.output.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    print(f"Ecrit {a.output} ({result['seconds']} s)", flush=True)


if __name__ == "__main__":
    main()
