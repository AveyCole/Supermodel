"""Modele des caches du MCF54415 pour le banc du bloc audio : cache d'instructions et cache de donnees, nourris par le
flot d'instructions executees et les acces memoire du CPU (crochets Unicorn), etat garde d'un bloc a l'autre.

Configuration lue dans les images, pas supposee (cache_config) :

  - registres ecrits par movec : ceux que le demarrage natif de portable.Booted execute (il les saute mais les note),
    puis la sequence 0x40000542..0x40000556 juste avant le main (move.l #imm,d0 ; movec d0,reg), decodee ici ;
    inventaire statique de tous les `movec` precedes d'un move.l #imm (image, chargeur et segments SMCLEAN1) et de ceux
    du bootloader (section 2 du .syx), en preuve dans le JSON ;
  - decodage des bits : arch/m68k/include/asm/m54xxacr.h de Linux (CACR_DEC 0x80000000, DESB 0x20000000, DDCM bits
    26..25, DCINVA 0x01000000, BEC 0x00080000, BCINVA 0x00040000, IEC 0x00008000, DNFB 0x2000, IDPI 0x1000, IHLCK 0x800,
    IDCM 0x400, ICINVA 0x100, EUSP 0x20 ; ACR : base bits 31..24, masque 23..16, E 0x8000, S 0x6000, CM bits 6..5 :
    00 write-through, 01 copyback, 10/11 sans cache) ; ACR0/ACR1 servent les donnees, ACR2/ACR3 les instructions
    (V4, meme en-tete) ;
  - geometrie : 8 Ko + 8 Ko, 4 voies, 128 ensembles, lignes de 16 octets (MCF54418RM chapitre 6, notes/155 ;
    8 Ko + 8 Ko : fiche MCF5441x, notes/26) ;
  - SRAM 0x80000000 (RAMBAR1 = 0x80000235 pose par le bootloader) : hors cache, un cycle (notes/26) ;
  - remplacement : pseudo round-robin, un compteur de 2 bits par ensemble qui avance a chaque remplacement, les voies
    invalides d'abord (comportement decrit pour le V4 ; le detail compteur par ensemble / par cache n'est pas verifie
    dans le manuel) ; LRU en option (--cache-policy lru) pour la sensibilite ;
  - donnees copyback : allocation en lecture et en ecriture, ligne sale reecrite a l'eviction ; write-through : pas
    d'allocation en ecriture, chaque ecriture va au bus ; sans cache (precis) : chaque acces va au bus.

Bornes entre deux blocs (le reste de l'OS tourne entre deux IRQ audio et chasse des lignes ; il n'est pas execute) :
  warm     etat garde tel quel (meilleur cas) ;
  perturb  N lignes etrangeres chargees dans chaque cache avant chaque bloc, reparties sur les ensembles
           (--cache-perturb) ;
  flushed  caches vides au debut de chaque bloc (pire cas).

Ce ne sont pas des cycles : ni pipeline, ni tampon d'ecriture (DESB), ni tampon de remplissage, ni prechargement du
fetch, ni cache de branchements, ni contention du bus avec le DMA ; le cout estime (instructions + penalite x
transferts de lignes) n'est qu'un ordre de grandeur, voir README.md.
"""
import pathlib
import struct

LINE_BITS = 4
SETS = 128
WAYS = 4
CREG = {0x002: "CACR", 0x004: "ACR0", 0x005: "ACR1", 0x006: "ACR2", 0x007: "ACR3", 0x008: "MMUBAR", 0x801: "VBR",
        0xc04: "RAMBAR0", 0xc05: "RAMBAR1"}
KIND_I, KIND_R, KIND_W = 0, 1, 2
CLASSES = ("cb", "wt", "inh", "sram", "periph", "bench", "other")


# --- configuration ---
def decode_cacr(v):
    ddcm = ("write-through", "copyback", "sans cache precis", "sans cache imprecis")[(v >> 25) & 3]
    bits = {"DEC": 0x80000000, "DWP": 0x40000000, "DESB": 0x20000000, "DDPI": 0x10000000, "DHLCK": 0x08000000,
            "DCINVA": 0x01000000, "BEC": 0x00080000, "BCINVA": 0x00040000, "IEC": 0x00008000, "DNFB": 0x2000,
            "IDPI": 0x1000, "IHLCK": 0x800, "IDCM": 0x400, "ICINVA": 0x100, "EUSP": 0x20}
    known = sum(bits.values()) | 0x06000000
    return dict(value=hex(v), set=[k for k, m in bits.items() if v & m], data_default=ddcm,
                instruction_default="sans cache" if v & 0x400 else "en cache",
                data_cache=bool(v & 0x80000000), instruction_cache=bool(v & 0x8000),
                undecoded_bits=hex(v & ~known & 0xffffffff))


def decode_acr(v):
    if not v & 0x8000:
        return dict(value=hex(v), enabled=False)
    base, mask = v >> 24, (v >> 16) & 0xff
    lo = (base & ~mask & 0xff) << 24
    hi = lo | (mask << 24) | 0xffffff
    mode = ("write-through", "copyback", "sans cache precis", "sans cache imprecis")[(v >> 5) & 3]
    return dict(value=hex(v), enabled=True, range=[hex(lo), hex(hi)], mode=mode,
                access=("utilisateur", "superviseur", "tous", "tous")[(v >> 13) & 3])


def movec_sites(regions):
    """Tous les `move.l #imm,Rn ; movec Rn,creg` des regions [(adresse, octets)] : [(va, registre, valeur)]."""
    out = []
    for at, raw in regions:
        for i in range(6, len(raw) - 3, 2):
            if raw[i:i + 2] != b"\x4e\x7b":
                continue
            w = struct.unpack_from(">H", raw, i + 2)[0]
            reg = CREG.get(w & 0xfff)
            if reg is None:
                continue
            rn = (w >> 12) & 7
            mov = struct.unpack_from(">H", raw, i - 6)[0]
            # move.l #imm,Dn = 0x203c | Dn << 9 ; reg Dn de movec si bit 15 = 0
            if not w & 0x8000 and mov == (0x203c | rn << 9):
                out.append((at + i, reg, struct.unpack_from(">I", raw, i - 4)[0]))
            else:
                out.append((at + i, reg, None))
    return out


def post_boot_movec(uc, start, stop):
    """Sequence move.l #imm,Dn ; movec Dn,creg de start a stop (avant le main) : [(va, registre, valeur)]."""
    raw = bytes(uc.mem_read(start, stop - start))
    out, i = [], 0
    while i + 10 <= len(raw):
        mov, imm, op, w = struct.unpack_from(">HIHH", raw, i)
        if op == 0x4e7b and mov & 0xf1ff == 0x203c and not w & 0x8000 and (w >> 12) & 7 == (mov >> 9) & 7:
            out.append((start + i + 6, CREG.get(w & 0xfff, hex(w & 0xfff)), imm))
            i += 10
        else:
            break
    return out


def bootloader_movec(syx_path):
    """movec du bootloader (section 2 du .syx), en preuve : [(decalage dans la section, registre, valeur)]."""
    from mtlib import aplib, container
    from mtlib.syx import unwrap
    stream, _ = unwrap(pathlib.Path(syx_path).read_bytes())
    pkg = container.parse(stream)
    sec = next(s for s in pkg["sections"] if s["id"] == 2)
    data, _ = aplib.depack(pkg["blob"][sec["off"]:sec["off"] + sec["size"]])
    out = []
    for i in range(0, len(data) - 3, 2):
        if data[i:i + 2] == b"\x4e\x7b":
            w = struct.unpack_from(">H", data, i + 2)[0]
            reg = CREG.get(w & 0xfff)
            if reg in ("CACR", "ACR0", "ACR1", "ACR2", "ACR3", "RAMBAR1"):
                prev = data[max(0, i - 6):i]
                val = None
                if len(prev) == 6 and prev[:2] == b"\x20\x3c":
                    val = struct.unpack(">I", prev[2:])[0]
                elif data[i - 2:i] == b"\x42\x80":                  # clr.l d0
                    val = 0
                elif data[i - 18:i - 16] == b"\x20\x3c" and data[i - 12:i - 10] == b"\x02\x80" \
                        and data[i - 6:i - 4] == b"\x00\x80":         # move.l #a,d0 ; andi.l #b,d0 ; ori.l #c,d0
                    a, b, c = (struct.unpack_from(">I", data, i - k)[0] for k in (16, 10, 4))
                    val = (a & b) | c
                out.append((i, reg, val))
    return out


class Config:
    """Classes d'adresse par octet de poids fort (granularite des ACR : 16 Mo).
    regs : valeurs finales {CACR, ACR0..3} ; un ACR absent vaut 0 (remise a zero / efface par le bootloader)."""

    def __init__(self, regs):
        self.regs = {k: regs.get(k, 0) for k in ("CACR", "ACR0", "ACR1", "ACR2", "ACR3")}
        cacr = self.regs["CACR"]
        default = ("wt", "cb", "inh", "inh")[(cacr >> 25) & 3] if cacr & 0x80000000 else "inh"
        self.d_class = [default] * 256
        for name in ("ACR1", "ACR0"):                 # ACR0 prioritaire en cas de recouvrement
            v = self.regs[name]
            if v & 0x8000 and cacr & 0x80000000:
                base, mask = v >> 24, (v >> 16) & 0xff
                cm = ("wt", "cb", "inh", "inh")[(v >> 5) & 3]
                for top in range(256):
                    if (top & ~mask & 0xff) == (base & ~mask & 0xff):
                        self.d_class[top] = cm
        i_default = "inh" if (cacr & 0x400 or not cacr & 0x8000) else "cb"
        self.i_class = [i_default] * 256
        for name in ("ACR3", "ACR2"):
            v = self.regs[name]
            if v & 0x8000 and cacr & 0x8000:
                base, mask = v >> 24, (v >> 16) & 0xff
                cm = "inh" if (v >> 6) & 1 else "cb"
                for top in range(256):
                    if (top & ~mask & 0xff) == (base & ~mask & 0xff):
                        self.i_class[top] = cm
        for table in (self.d_class, self.i_class):
            table[0x80] = "sram"                      # RAMBAR1 : 64 Ko a 0x80000000, prioritaire, jamais en cache
            table[0x9f] = "bench"                     # bloc du banc : pile, contexte, retour (pas sur la machine)
            for top in (0xec, 0xfc):
                table[top] = "periph"
            table[0x00] = "other"

    def summary(self):
        d = {}
        for top in range(256):
            d.setdefault(self.d_class[top], []).append(top)
        return {k: [hex(t << 24) for t in v] for k, v in d.items() if k not in ("inh",)}


# --- caches ---
class Cache:
    """Un cache 4 voies x 128 ensembles, lignes de 16 octets. Les adresses manipulees sont des numeros de ligne."""

    def __init__(self, policy="rr"):
        self.policy = policy
        self.flush()

    def flush(self):
        self.ways = [[None] * WAYS for _ in range(SETS)] if self.policy == "rr" else [[] for _ in range(SETS)]
        self.rr = [0] * SETS
        self.dirty = set()

    def lookup(self, line):
        """True si la ligne est presente (met a jour LRU)."""
        ways = self.ways[line & (SETS - 1)]
        if line in ways:
            if self.policy == "lru" and ways[0] != line:
                ways.remove(line)
                ways.insert(0, line)
            return True
        return False

    def fill(self, line):
        """Charge une ligne absente ; rend la ligne evincee si elle etait sale (a reecrire), sinon None."""
        s = line & (SETS - 1)
        ways = self.ways[s]
        if self.policy == "rr":
            try:
                w = ways.index(None)
            except ValueError:
                w = self.rr[s]
                self.rr[s] = (w + 1) & (WAYS - 1)
            victim = ways[w]
            ways[w] = line
        else:
            victim = ways.pop() if len(ways) == WAYS else None
            ways.insert(0, line)
        if victim is not None and victim in self.dirty:
            self.dirty.discard(victim)
            return victim
        return None


COUNTERS = ("i_fetch", "i_miss", "i_sram", "i_other", "d_read", "d_read_miss", "d_write", "d_write_miss", "d_wb",
            "d_wt_store", "d_uncached", "d_sram", "d_periph", "d_bench", "d_other")


def reloc_lines(ranges):
    """Plages [(debut, fin)] en octets -> ensemble des numeros de ligne de 16 octets qu'elles touchent."""
    out = set()
    for lo, hi in ranges:
        out.update(range(lo >> LINE_BITS, (hi + (1 << LINE_BITS) - 1) >> LINE_BITS))
    return frozenset(out)


def merge_ranges(ranges):
    """Union de plages [(debut, fin)] : liste triee sans recouvrement."""
    out = []
    for lo, hi in sorted(ranges):
        if out and lo <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], hi))
        else:
            out.append((lo, hi))
    return out


class Model:
    """I + D pour une borne : 'warm', 'perturb' (N lignes etrangeres par cache avant chaque bloc) ou 'flushed'.
    reloc (facultatif) : dict(code=[(debut, fin)], data=[(debut, fin)]) traitees comme si elles vivaient en SRAM
    (relocalisation modelisee, --sram-model) : une ligne de code de ces plages est lue en SRAM (i_sram, ni defaut ni
    ligne de cache occupee), un acces aux donnees de ces plages est un acces SRAM (d_sram, ni defaut ni allocation)."""

    def __init__(self, config, bound, policy="rr", perturb=0, reloc=None):
        self.cfg, self.bound, self.perturb = config, bound, perturb
        self.icache, self.dcache = Cache(policy), Cache(policy)
        self.alien = 0x7f000000 >> LINE_BITS          # lignes etrangeres : jamais touchees par le banc
        self.between_wb = 0
        reloc = reloc or {}
        self.ireloc = reloc_lines(reloc.get("code", ()))
        self.dreloc = reloc_lines(reloc.get("data", ()))

    def before_block(self):
        if self.bound == "flushed":
            self.icache.flush()
            self.dcache.flush()
        elif self.bound == "perturb":
            for _ in range(self.perturb):
                self.icache.fill(self.alien) if not self.icache.lookup(self.alien) else None
                if not self.dcache.lookup(self.alien) and self.dcache.fill(self.alien) is not None:
                    self.between_wb += 1
                self.alien += 1

    def run(self, trace, nstages, misses=None):
        """trace : entiers (ligne << 5 | etape << 2 | type). Rend [compteurs par etape] ; misses (dict) recoit
        (type, ligne, etape) -> defauts, pour les pires plages."""
        self.before_block()
        out = [dict.fromkeys(COUNTERS, 0) for _ in range(nstages)]
        icls, dcls = self.cfg.i_class, self.cfg.d_class
        ic, dc = self.icache, self.dcache
        ilookup, ifill, dlookup, dfill, dirty = ic.lookup, ic.fill, dc.lookup, dc.fill, dc.dirty
        ireloc, dreloc = self.ireloc, self.dreloc
        last_d = -1
        for ev in trace:
            kind = ev & 3
            st = (ev >> 2) & 7
            line = ev >> 5
            c = out[st]
            if kind == KIND_I:
                if ireloc and line in ireloc:          # code relocalise en SRAM (modele)
                    c["i_sram"] += 1
                    continue
                cl = icls[line >> 20]
                if cl == "cb":
                    c["i_fetch"] += 1
                    if not ilookup(line):
                        c["i_miss"] += 1
                        ifill(line)
                        if misses is not None:
                            k = (0, line, st)
                            misses[k] = misses.get(k, 0) + 1
                elif cl == "sram":
                    c["i_sram"] += 1
                else:
                    c["i_other"] += 1
                continue
            if dreloc and line in dreloc:              # donnees relocalisees en SRAM (modele)
                c["d_sram"] += 1
                continue
            cl = dcls[line >> 20]
            w = kind == KIND_W
            if cl == "cb" or cl == "wt":
                if w:
                    c["d_write"] += 1
                else:
                    c["d_read"] += 1
                if ev == last_d and not (w and cl == "wt"):  # meme ligne, meme type qu'avant : present
                    continue
                last_d = ev
                if dlookup(line):
                    if w:
                        if cl == "cb":
                            dirty.add(line)
                        else:
                            c["d_wt_store"] += 1
                    continue
                if w and cl == "wt":                   # write-through : pas d'allocation en ecriture
                    c["d_wt_store"] += 1
                    continue
                c["d_write_miss" if w else "d_read_miss"] += 1
                if misses is not None:
                    k = (kind, line, st)
                    misses[k] = misses.get(k, 0) + 1
                if dfill(line) is not None:
                    c["d_wb"] += 1
                if w:
                    dirty.add(line)
            elif cl == "sram":
                c["d_sram"] += 1
            elif cl == "inh":
                c["d_uncached"] += 1
            elif cl == "periph":
                c["d_periph"] += 1
            elif cl == "bench":
                c["d_bench"] += 1
            else:
                c["d_other"] += 1
        return out


def line_transfers(c):
    """Transferts de lignes de 16 octets avec la SDRAM : remplissages I et D, reecritures."""
    return c["i_miss"] + c["d_read_miss"] + c["d_write_miss"] + c["d_wb"]


def single_transfers(c):
    """Acces isoles au bus SDRAM : sans cache et ecritures write-through."""
    return c["d_uncached"] + c["d_wt_store"]


def estimate(n, c, penalty):
    """Cout estime (pas des cycles) : instructions + penalite x lignes + penalite/2 x acces isoles."""
    return n + penalty * line_transfers(c) + penalty / 2 * single_transfers(c)


# --- regroupement des defauts en plages ---
def code_ranges(misses, entries, blocks, region_of, top=10):
    """Defauts d'instructions par fonction (plus grande entree appelee <= adresse) : plages concretes."""
    import bisect
    ent = sorted(entries)
    groups = {}
    for (kind, line, st), n in misses.items():
        if kind != KIND_I:
            continue
        addr = line << LINE_BITS
        i = bisect.bisect_right(ent, addr) - 1
        fn = ent[i] if i >= 0 and addr - ent[i] < 0x4000 else addr & ~0xff
        g = groups.setdefault(fn, dict(misses=0, lines=set(), stages={}))
        g["misses"] += n
        g["lines"].add(line)
        g["stages"][st] = g["stages"].get(st, 0) + n
    rows = []
    for fn, g in groups.items():
        lo, hi = min(g["lines"]) << LINE_BITS, (max(g["lines"]) + 1) << LINE_BITS
        rows.append(dict(entry=hex(fn), range=[hex(min(lo, fn)), hex(hi)], bytes=hi - min(lo, fn),
                         lines_missed=len(g["lines"]), misses_per_block=round(g["misses"] / blocks, 1),
                         stages=g["stages"], region=region_of(fn)))
    rows.sort(key=lambda r: -r["misses_per_block"])
    return rows[:top]


def data_ranges(misses, blocks, region_of, top=10, gap=4):
    """Defauts de donnees regroupes en plages contigues (ecart <= gap lignes)."""
    per_line = {}
    for (kind, line, st), n in misses.items():
        if kind == KIND_I:
            continue
        d = per_line.setdefault(line, dict(r=0, w=0, stages={}))
        d["r" if kind == KIND_R else "w"] += n
        d["stages"][st] = d["stages"].get(st, 0) + n
    rows, cur = [], None
    for line in sorted(per_line):
        d = per_line[line]
        if cur is None or line - cur["last"] > gap:
            cur = dict(first=line, last=line, r=0, w=0, lines=0, stages={})
            rows.append(cur)
        cur["last"] = line
        cur["r"] += d["r"]
        cur["w"] += d["w"]
        cur["lines"] += 1
        for s, n in d["stages"].items():
            cur["stages"][s] = cur["stages"].get(s, 0) + n
    out = []
    for g in rows:
        lo, hi = g["first"] << LINE_BITS, (g["last"] + 1) << LINE_BITS
        out.append(dict(range=[hex(lo), hex(hi)], bytes=hi - lo, lines_missed=g["lines"],
                        read_misses_per_block=round(g["r"] / blocks, 1),
                        write_misses_per_block=round(g["w"] / blocks, 1),
                        misses_per_block=round((g["r"] + g["w"]) / blocks, 1), stages=g["stages"],
                        region=region_of(lo)))
    out.sort(key=lambda r: -r["misses_per_block"])
    return out[:top]
