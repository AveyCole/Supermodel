"""eDMA minimal du MCF5441x pour le banc : transferts lances par logiciel (bit START du CSR d'un TCD), avec
scatter/gather. Sans lui, les lignes de delay et de reverb de l'OS d'origine ne bougent pas en emulation.

Pourquoi : la preparation des FX 0x4005802e programme le canal 30 (TCD 0xfc0453c0) pour lire les prises du delay
(0x4a400000.., vue sans cache de la SDRAM) vers la SRAM (0x8000b588, 0x8000b6a0), puis, par une chaine de TCD en SRAM
(0x8000b960 -> 0x8000a780 ..), les prises des peignes de la reverb (0x4a3dxxxx -> 0x8000afd4 ..). Le mixeur programme le
canal 42 (TCD 0xfc045540, 0x4005742c..0x40057480) pour ecrire le tampon de travail SRAM 0x8000b590 dans la ligne du
delay, puis la chaine 0x8000a560 pour la reverb. Ces copies sont faites par le materiel, pas par le CPU : sans eDMA
emule, le delay et la reverb d'origine relisent dans la SRAM ce qui s'y trouvait, et leur sortie n'a pas de sens.

Ce qui est emule (MCF54418RM, chapitre eDMA ; disposition du TCD : SADDR, ATTR, SOFF, NBYTES, SLAST, DADDR, CITER,
DOFF, DLAST_SGA, BITER, CSR) : une ecriture du CSR avec START execute aussitot toute la boucle majeure (CITER boucles
mineures de NBYTES octets, tailles SSIZE/DSIZE, pas SOFF/DOFF, modulo SMOD/DMOD) ; si ESG, le TCD pointe par DLAST_SGA
est charge dans le canal et execute tant que son CSR a START ; sinon SLAST/DLAST sont ajoutes. Le transfert est
instantane (pas de cout de bus) et ne passe pas par les caches : ce sont des acces du maitre DMA, pas du CPU. Non
emule : declenchement materiel (ERQ, SSI), liens de canaux autres que la boucle sur soi, boucle mineure etendue (EMLM),
interruptions.
"""
import struct

from unicorn import UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE

TCD_BASE, TCD_END = 0xfc045000, 0xfc045800   # 64 canaux de 32 octets
SIZES = {0: 1, 1: 2, 2: 4, 4: 16, 5: 32}
START, ESG = 0x0001, 0x0010


class EDMA:
    def __init__(self, uc):
        self.uc = uc
        self.starts = 0                            # START traites (chaines comprises)
        self.bytes = 0                             # octets copies
        self.log = None                            # liste de (canal, src, dst, octets) si on veut tracer
        uc.hook_add(UC_HOOK_MEM_WRITE, self._on_write, begin=TCD_BASE, end=TCD_END - 1)
        # Le mixeur attend la fin du transfert en relisant le CSR : transfert deja fini, CSR lu a 0.
        uc.hook_add(UC_HOOK_MEM_READ, self._on_read, begin=TCD_BASE, end=TCD_END - 1)

    def _on_read(self, uc, access, addr, size, value, ud):
        off = (addr - TCD_BASE) & 31
        if off <= 0x1e < off + size:
            uc.mem_write(addr, bytes(size))

    def _on_write(self, uc, access, addr, size, value, ud):
        off = (addr - TCD_BASE) & 31
        if not off <= 0x1e < off + size:
            return
        csr = (value >> 8 * (off + size - 0x20)) & 0xffff
        if csr & START:
            self.run(TCD_BASE + (addr - TCD_BASE) // 32 * 32, (addr - TCD_BASE) // 32)

    def run(self, at, channel):
        uc = self.uc
        for _ in range(256):                       # garde contre une chaine qui boucle
            (saddr, attr, soff, nbytes, slast, daddr, citer, doff, dlast,
             biter, csr) = struct.unpack(">IHhIiIHhiHH", bytes(uc.mem_read(at, 32)))
            self.starts += 1
            ssize, dsize = SIZES[(attr >> 8) & 7], SIZES[attr & 7]
            smod, dmod = (attr >> 11) & 31, (attr >> 3) & 31
            loops = (citer & 0x1ff) if citer & 0x8000 else (citer & 0x7fff)
            loops = loops or 1
            sm = (1 << smod) - 1 if smod else 0xffffffff
            dm = (1 << dmod) - 1 if dmod else 0xffffffff
            first = (saddr, daddr)
            for _ in range(loops):
                buf = bytearray()
                for _ in range(nbytes // ssize):
                    buf += uc.mem_read(saddr, ssize)
                    saddr = (saddr & ~sm & 0xffffffff) | ((saddr + soff) & sm)
                for j in range(nbytes // dsize):
                    uc.mem_write(daddr, bytes(buf[j * dsize:(j + 1) * dsize]))
                    daddr = (daddr & ~dm & 0xffffffff) | ((daddr + doff) & dm)
                self.bytes += nbytes
            if self.log is not None:
                self.log.append((channel, first[0], first[1], loops * nbytes))
            if csr & ESG:
                nxt = bytes(uc.mem_read(dlast & 0xffffffff, 32))
                uc.mem_write(at, nxt)
                if not struct.unpack(">H", nxt[30:32])[0] & START:
                    return
                continue
            uc.mem_write(at, struct.pack(">I", (saddr + slast) & 0xffffffff))
            uc.mem_write(at + 16, struct.pack(">I", (daddr + dlast) & 0xffffffff))
            uc.mem_write(at + 20, struct.pack(">H", biter))
            return
        raise RuntimeError("chaine eDMA trop longue (canal %d)" % channel)
