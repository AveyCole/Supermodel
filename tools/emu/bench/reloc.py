"""Difficulte de relocalisation d'une plage de code vers la SRAM : balayage statique (objdump, balayage lineaire) de la
memoire demarree d'une image, pour --sram-model d'audio_block.py.

Deplacer du code ColdFire ailleurs casse tout ce qui depend de son adresse :

  - sortants relatifs au PC (bra/bsr/bcc, jsr/jmp/lea/pea %pc@(...)) vers une cible hors de la plage : la distance
    change, chaque site est a reecrire (en abs.l, ou la cible a deplacer aussi) ; un bsr.w ne porte pas de 0x4xxxxxxx
    a 0x8000xxxx (+-32 Ko) : un appel relatif hors de la plage devient un jsr abs.l ;
  - internes absolus (jsr/jmp/lea/pea/move abs.l, #imm.l vers une adresse de la plage) : pointeurs vers la vieille
    copie, a reloger ; tables de sauts relatives au PC (jmp %pc@(d,dn) / movel %pc@(d,dn)) : sures si la table bouge
    avec le code, a verifier ;
  - entrants (sites hors de la plage qui visent l'interieur) : appels absolus et relatifs a rediriger, ou un
    trampoline `jmp abs.l` pose a l'ancienne entree (6 octets, un saut de plus par appel) ; un entrant vers le milieu
    de la plage (pas son entree) exige un trampoline par cible ;
  - code de l'OS d'origine (0x4005xxxx, 0x400axxxx) : tout le reste de l'OS l'appelle par adresse ; chaque detour d'une
    image (jsr vers un module) ecrit dans la plage doit suivre.

Balayage lineaire : sur des donnees, objdump decode du bruit (faux sites) ; les comptes sont un ordre de grandeur, la
liste des sites permet de verifier a la main. Non vu : adresses calculees, pointeurs de fonctions en donnees hors des
mots 0x4xxxxxxx alignes (comptes a part, `data_pointers`).
"""
import os
import re
import struct
import subprocess
import tempfile

import emac as EM

BRANCH = re.compile(r"^(b[a-z]{2,3}[swl]?|bra[swl]?|bsr[swl]?|db[a-z]+)$")
HEX = re.compile(r"(%pc@\()?(0x[0-9a-f]+)")
IMM = re.compile(r"#(-?\d+)")


def disassemble(at, raw):
    """[(site, mnemonique, operandes)] par balayage lineaire."""
    fd, tmp = tempfile.mkstemp(suffix=".bin")
    try:
        os.write(fd, raw)
        os.close(fd)
        out = subprocess.run([EM.objdump_tool(), "-D", "-b", "binary", "-m", "m68k:isa-c:emac",
                              f"--adjust-vma={at:#x}", tmp], capture_output=True, text=True, check=True).stdout
    finally:
        os.unlink(tmp)
    rows = []
    for ln in out.splitlines():
        parts = ln.split("\t")
        if len(parts) < 3 or not parts[0].strip().endswith(":"):
            continue
        mn, _, ops = parts[2].strip().partition(" ")
        try:
            rows.append((int(parts[0].strip()[:-1], 16), mn, ops))
        except ValueError:
            continue
    return rows


class Index:
    """References de code a code dans les regions [(adresse, octets)] : (site, cible, relative au PC ?, mnemonique,
    table de sauts ?) ; et mots de 32 bits alignes qui ressemblent a un pointeur de code (tables de fonctions)."""

    def __init__(self, regions):
        self.refs = []
        self.words = []
        for at, raw in regions:
            for site, mn, ops in disassemble(at, raw):
                if mn.startswith(".") or mn == "illegal":
                    continue
                jump_table = "%pc@(" in ops and ("%d" in ops.split("%pc@(", 1)[1] or "%a" in ops.split("%pc@(", 1)[1])
                for pc, h in HEX.findall(ops):
                    v = int(h, 16)
                    rel = bool(pc) or bool(BRANCH.match(mn))
                    self.refs.append((site, v, rel, mn, jump_table))
                for m in IMM.findall(ops):
                    v = int(m) & 0xffffffff
                    if 0x40000000 <= v < 0x48000000 and mn in ("movel", "moveal", "lea", "pea", "cmpal"):
                        self.refs.append((site, v, False, mn, False))
            for i in range(0, len(raw) - 3, 4):
                v = struct.unpack_from(">I", raw, i)[0]
                if 0x40000400 <= v < 0x47000000 and not v & 1:
                    self.words.append((at + i, v))

    def analyse(self, lo, hi):
        out_rel, int_abs, in_abs, in_rel, tables, entries = [], [], [], [], [], set()
        for site, v, rel, mn, jt in self.refs:
            inside_site, inside_t = lo <= site < hi, lo <= v < hi
            if inside_site and jt:
                tables.append((site, mn))
            if inside_site and not inside_t and rel:
                out_rel.append((site, v, mn))
            elif inside_site and inside_t and not rel:
                int_abs.append((site, v, mn))
            elif not inside_site and inside_t:
                (in_rel if rel else in_abs).append((site, v, mn))
                entries.add(v)
        ptrs = [(at, v) for at, v in self.words if lo <= v < hi and not lo <= at < hi]
        h = lambda x: [hex(a) for a in x]
        return dict(range=[hex(lo), hex(hi)], bytes=hi - lo,
                    outgoing_pc_relative=len(out_rel), outgoing_pc_relative_sites=[(hex(s), hex(t), m)
                                                                                    for s, t, m in out_rel[:8]],
                    internal_absolute=len(int_abs), internal_absolute_sites=[(hex(s), hex(t), m)
                                                                             for s, t, m in int_abs[:8]],
                    pc_relative_jump_tables=len(tables), jump_table_sites=[(hex(s), m) for s, m in tables[:8]],
                    incoming_absolute=len(in_abs), incoming_pc_relative=len(in_rel),
                    incoming_sites=[(hex(s), hex(t), m) for s, t, m in (in_abs + in_rel)[:8]],
                    entry_points=h(sorted(entries))[:12], entry_point_count=len(entries),
                    data_pointers=len(ptrs), data_pointer_sites=[(hex(a), hex(v)) for a, v in ptrs[:6]])


def difficulty(r):
    """Classement grossier : facile (peu de sites a reecrire, une entree), moyen, difficile."""
    fix = r["outgoing_pc_relative"] + r["internal_absolute"] + r["pc_relative_jump_tables"]
    ins = r["incoming_absolute"] + r["incoming_pc_relative"] + r["data_pointers"]
    entries = r["entry_point_count"] + r["data_pointers"]      # un pointeur en donnees est une entree de plus
    if r["pc_relative_jump_tables"] or entries > 4 or fix > 40:
        return "difficile", fix, ins
    if entries > 1 or fix > 12:
        return "moyen", fix, ins
    return "facile", fix, ins
