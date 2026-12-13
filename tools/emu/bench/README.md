# Banc portable de la boucle des voix et du bloc audio complet

Compare, bloc par bloc, l'OS 1.13 d'origine et une image Supermodel sur la vraie boucle des six voix natives : PCM par
piste et nombre d'instructions executees. Tout vient des deux `.syx` : ni `BUILD.json` (sauf pour verifier un hash
s'il decrit l'image), ni `output/`, ni chemin absolu.

## Lancer

```sh
.venv/bin/python tools/emu/bench/voice_parity.py \
    --image docs/flasher/Supermodel_Full_3.08_6786ab1d8e7b.syx \
    --stock firmware/model-cycles_OS1.13.syx \
    --output build/bench/stock-parity-308.json
```

Il faut Python 3.12+ avec `unicorn`, `capstone` et `numpy` (le `.venv` du depot), et un `objdump` m68k de binutils
2.40 ou plus pour decoder l'EMAC : `$M68K_OBJDUMP` s'il est defini, sinon `m68k-linux-gnu-objdump` ou
`m68k-elf-objdump` trouve dans le `PATH` (Homebrew : `brew install m68k-elf-binutils`). Environ 80 s sur un Mac
Apple Silicon. Options : `--blocks` (40), `--track-blocks` (12, cout piste par piste, 0 pour sauter),
`--no-reference`, `--strict` (tout ecart PCM devient un echec). Sortie non nulle si une ligne `ECHEC` s'affiche.

## Ce que fait le banc

1. `portable.Booted` depaquete la section 3, la pose a `0x40000400` et execute le propre code de demarrage de l'image
   de `0x4000052c` a `0x40000542` (copie SRAM, chargeur SMCLEAN1, effacements, segments), juste avant l'activation des
   caches et le main `0x400cefa0`. Pour une image SMCLEAN1, chaque segment pose par son chargeur est compare au
   decodage Python de la table (copie brute et delta-16).
2. Initialisation native du moteur audio `0x4005974c`, detours de l'image compris.
3. Scenario de `test_stock_machine_parity.py` : machines 0..5, note 60, PUNCH, Decay 110, autres parametres a 64,
   Attack/Filtre/Resonance `0/32512/0`, niveaux `127 << 8`, gains de mixeur `0x20000000` (`test_model_tg.engine`),
   trig des six pistes au bloc 0, puis 40 blocs de 32 trames par `0x400a7d4a(out, params, trig, release)`.
4. Controles : l'OS d'origine demarre ici et le moteur historique `mcengine` donnent le meme PCM et le meme nombre
   d'instructions a chaque bloc ; l'image donne le meme PCM par la cible reelle de la fonction audio (`jsr` a
   `0x4005981e`) que par `0x400a7d4a` ; une piste qui differe et dont la machine a un detour connu est rejouee avec ce
   detour remis aux octets d'origine.

## Resultat 3.08 Full

- KICK, SNARE, METAL, PERC, TONE : PCM identique au stock sur 40 blocs.
- CHORD differe des le bloc 2 (ecart max 35,8 M pour une crete de 637 M, environ 5,6 %). Avec le detour `0x400a8906`
  remis a l'origine, les six pistes redeviennent identiques au stock : l'ecart vient de l'oscillateur `chord_fast`
  (`tools/machines/chord_cpu/oscillator.S`, compile avec `CHORD_ECO_LOOKUP`), qui lit la table d'onde sans
  interpolation entre deux echantillons. C'est un changement de son de la 3.08, pas une erreur du banc ; le
  commentaire en tete du source annonce pourtant « Conserver interpolation ».
- Instructions par bloc, six pistes : bloc 0 (attaque) 45842 stock contre 40438 ; regime 42256 contre 35158
  (-16,8 %). Par la cible reelle `0x46905a9c`, l'image coute environ 124 instructions de plus par bloc.

## Ce que le banc ne mesure pas

- Ce sont des instructions Unicorn, pas des cycles ColdFire : ni cache d'instructions ou de donnees, ni attente de bus
  SDRAM/SRAM, ni cout propre des instructions EMAC, ni branchements. Les notes 218 et 219 montrent qu'un compte
  d'instructions n'a pas predit la charge mesuree sur la machine : un gain ici n'est qu'une indication.
- Seule la boucle des voix (et son enveloppe) est mesuree : pas le mixeur, les effets, l'USB, l'interruption audio
  complete, l'interface ni le sequenceur. Le main de l'OS `0x400cefa0` n'est pas execute ; seul `0x4005974c` initialise
  le moteur.
- Les peripheriques sont lus a 0 (minuteurs DMA du regulateur de charge inclus), les `movec` (caches, ACR) sont
  sautes, la page `0x0` est projetee (la premiere remise a zero des voix y efface 48 octets avant d'avoir pose leur
  pointeur), SR vaut `0x2700` a chaque bloc.
- Les valeurs du scenario (niveaux, gains, Attack/Filtre/Resonance) sont celles des preuves de l'auteur, pas celles d'un
  kit reel ; une seule note, sans modulation, sans LFO ni p-lock.
- Aucune ecoute ni mesure sur la machine (`hardware_tested: false`).

# Bloc audio complet par etape (`audio_block.py`)

Meme demarrage a froid (`portable.Booted`), mais chaque bloc de 32 trames execute ce que l'interruption audio
`0x40058c5e` appelle a `0x40059382` : `0x4005979e` dans l'OS d'origine, la chaine d'enveloppes de l'image
(`0x467a02e6` en 3.08) qui finit par `0x4005979e`. Les instructions sont reparties entre les lettres de l'auteur.

```sh
.venv/bin/python tools/emu/bench/audio_block.py \
    --image docs/flasher/Supermodel_Full_3.08_6786ab1d8e7b.syx \
    --stock firmware/model-cycles_OS1.13.syx \
    --output build/bench/audio-block-308.json
```

Environ 8 min, modele de cache compris. Options : `--scenarios six,four,retrig,delay`,
`--blocks` (40), `--retrig-blocks` (96), `--delay-blocks` (240), `--warm-smooth` (800), `--warm-blocks` (4),
`--no-reference`, `--no-cache`, `--cache-policy rr|lru` (rr), `--cache-perturb` (256), `--penalties` (20,40,80). Sortie
non nulle si une ligne `ECHEC` s'affiche.

## Etapes et adresses

Le corps de `0x4005979e` est identique dans les deux images hors cibles des `jsr` (verifie a chaque lancement) : les
sept marqueurs materiels de l'auteur (`tools/audio_profile_assets.py`, note 217) valent pour les deux.

| Etape | Bornes (marqueurs) | Appels, OS d'origine | Cible dans la 3.08 |
|---|---|---|---|
| S | `0x4005979e..0x400597ba`, `0x400597cc..0x4005980a` | lissage `0x40058474`, velocite `0x40056e24` | memes |
| L | `0x400597ba..0x400597cc` | LFO `0x40091ab2` | `0x4679096c` |
| V | `0x4005980a..0x40059824` | boucle des voix `0x400a7d4a` | `0x46905a9c` |
| F | `0x40059824..0x40059858` | volume `0x40056d9c`, copie `0x4008f1f0`, `0x40056f58` | `0x467abdda`, meme, `0x4014b088` |
| X | `0x40059858..0x40059878` | `0x40056ea8`, mixeur `0x400567ba` (envois, delay `0x40057488`, reverb `0x400579c4`, sortie) | meme, `0x401b7cb4` |
| R* | entree de la cible de `0x40059382` jusqu'a `0x4005979e`, puis `0x40059878` jusqu'au retour | | enveloppes `0x467a02e6` .. `0x467886d0` |

R* n'est que la part mesurable de R : le R materiel couvre aussi tout le reste de l'IRQ (sequenceur, USB, DMA,
regulateur), qui n'est pas execute ici.

`0x4005802e` (preparation des FX : pointeurs du delay, modulation de la reverb) change d'etape : le stock l'appelle du
mixeur (X) ; la 3.08 l'appelle une fois par bloc depuis l'enveloppe de V `0x401b72c8`, ou depuis le delay
`0x401b7372`. La derniere colonne du tableau compte ses instructions par etape.

## Ce qui est mesure

Par etape et par bloc : instructions executees ; part executee en SRAM `0x8000xxxx` (un cycle, sans cache, note 26)
ou en DDR `0x40..0x4fxxxxxx` (derriere le cache d'instructions de 8 Ko) ; nombre de lignes de 16 octets distinctes
touchees par le code, toutes et en DDR seulement. Le trig est le bloc ou le masque de trig est pose ; le regime exclut
les blocs de trig et le bloc qui suit. La part d'une etape est sa part des instructions du bloc mesure, pas une part
du budget de 90112 ticks.

Mise en place, identique pour les deux images : reglages globaux par defaut `0x400449ce` (sans eux la sortie principale
`0x404e9b54` vaut 0 et le mixeur ecrit du silence) ; bloc brut `0x800015a0` (voix de `voice_parity`, mixeur et FX de
`measure_playback_stages.py` de l'auteur, mot de niveau de piste 16384 pour que la somme ne sature pas, velocite ->
destination neutre) ; 800 appels de lissage (les parametres lisses egalent les bruts, verifie) ; MACSR `0x20` et
accumulateurs a 0 avant chaque bloc comme l'IRQ `0x40058ca0` (sinon le LFO `0x400918b0` bloque dans `0x40092272`) ;
eDMA emule (`edma.py`, voir plus bas) ; temps de delay lisse de l'OS d'origine `0x8000b980` pose a son point fixe ;
4 blocs de chauffe sans trig.

eDMA et temps de delay. Le delay et la reverb d'origine ne lisent ni n'ecrivent leurs lignes eux-memes :
`0x4005802e` programme le canal eDMA 30 (TCD `0xfc0453c0` : prises du delay `0x4a40xxxx`/`0x4a7ffbf0` et des peignes
de la reverb `0x4a3dxxxx`, vue sans cache, vers la SRAM `0x8000b588..`, puis chaine scatter/gather `0x8000b960`) et le
mixeur le canal 42 (TCD `0xfc045540` : SRAM `0x8000b590` vers la ligne du delay, puis ecritures de la reverb), et
attend la fin sur le CSR `0xfc0453de`. `edma.py` execute chaque transfert au START (boucles mineures et majeures,
SOFF/DOFF, modulo SMOD/DMOD, SLAST/DLAST, scatter/gather), instantanement et hors caches. Sans lui, les tampons de
prises restaient perimes et le stock rendait un signal humide faux des le bloc 2. Le temps de delay d'origine est la
cible `t = ((p + 256) * 48000 >> 10) * 900 / tempo` (bornee a 384000 echantillons ; `p` = premier mot de
`params+428`, tempo `0x40149310` en 1/120 de BPM, 14400 = 120 BPM dans les deux images apres le demarrage) lissee dans
`0x8000b980` (`x <- (255 (x >> 1) + 32 (t >> 1)) >> 7`). Apres un demarrage a froid ce mot vaut 0 : le delay partait
d'un temps nul et glissait pendant des centaines de blocs. Le banc le pose a son point fixe `64 (t >> 1)` et verifie
qu'un appel natif de `0x4005802e` le laisse inchange. Le delay de la 3.08 (`0x46947038`, moteur a 12 kHz) refait le
meme calcul de `t` et prend la cible sans lissage a sa premiere activation. Contexte (`fp-44` de
l'IRQ) : `0x800015a0`, masques trig/LFO/evenement = trig, release 0, SND_KILL 0, arret 0, tampon de sortie `k & 1`.

Scenarios :

- `six` : celui de `voice_parity` (six machines natives, note 60, PUNCH, Decay 110), envois 0, trig au bloc 0 ;
- `four` : KICK, SNARE, METAL, CHORD sur les pistes 1-4, envois delay et reverb a 64, PUNCH, trig au bloc 0 ;
  pistes 5-6 jamais declenchees ;
- `retrig` : `four` redeclenche toutes les 24 blocs (16 ms) pendant que les notes sonnent, 96 blocs ;
- `delay` : KICK, SNARE, METAL sur les pistes 1-3 (pas de CHORD, dont l'ECO change le PCM), envoi delay 64 seul,
  temps `1792` (6000 echantillons = 1/16 de note a 120 BPM = 187,5 blocs), trig au bloc 0, 240 blocs ; chaque image est
  rejouee sans envoi et le signal humide est la difference des sorties mixees ;
- FX par piste, HALL et sidechain de la 3.08 : pas de scenario. Leur etat (mode, actif, pret, gain) vit dans le BSS
  des modules, sans table de symboles dans le depot (`BUILD.json` ne donne que des drapeaux) ; sidechain et HALL sont
  des crochets de build plus un etat d'interface, pas des parametres du bloc brut. Les allumer par la memoire
  demanderait de deviner des adresses.

Controles : PCM des voix au marqueur F et sortie du mixeur `0x4a3ed080 + 256 * tampon`, stock contre image. Une voix
qui differe est rejouee avec le detour connu de sa machine remis a l'origine ; si la sortie mixee differe encore,
l'image est rejouee avec aussi `0x40056610..0x40058474` remis aux octets du stock (32 sites dans la 3.08 : mixeur,
envois, delay, reverb, `0x4005802e`) et l'appel anticipe de `0x4005802e` dans V saute (`0x401b72d2`). Controle du
banc : sur l'OS d'origine, l'etape V donne le meme PCM et 7 instructions de plus par bloc que la boucle seule de
`voice_parity` (memes parametres, memes blocs de chauffe).

## Resultat 3.08 Full

Instructions par bloc, stock / 3.08 (moyennes ; part du bloc en regime ; SRAM en regime ; lignes DDR en regime) :

| `six` | trig | regime | part | SRAM 3.08 | lignes DDR |
|---|---|---|---|---|---|
| V | 45993 / 40677 | 42263 / 35288 (-16,5 %) | 58,5 / 65,4 % | 18 % | 602 / 756 |
| F | 6755 / 6714 | 6755 / 6714 | 9,4 / 12,4 % | 73 % | 65 / 109 |
| X | 20182 / 8394 | 20146 / 8358 (-58,5 %) | 27,9 / 15,5 % | 0 % | 337 / 245 |
| L | 1149 / 1622 | 1029 / 1502 (+46 %) | 1,4 / 2,8 % | 0 % | 46 / 91 |
| S | 2033 / 2033 | 2033 / 2033 | 2,8 / 3,8 % | 0 % | 24 / 24 |
| R* | 4 / 50 | 4 / 50 | 0 / 0,1 % | 30 % | 2 / 17 |
| bloc | 76116 / 59490 | 72230 / 53945 (-25,3 %) | | 21 % | 1065 / 1229 |

| `four` | trig | regime | part | SRAM 3.08 | lignes DDR |
|---|---|---|---|---|---|
| V | 45993 / 41131 | 45695 / 38319 (-16,1 %) | 60,4 / 57,9 % | 24 % | 460 / 674 |
| F | 6755 / 6714 | 6755 / 6714 | 8,9 / 10,1 % | 73 % | 65 / 109 |
| X | 20182 / 9150 | 20142 / 17553 (-12,9 %) | 26,6 / 26,5 % | 0 % | 337 / 496 |
| L | 1109 / 1582 | 1029 / 1502 | 1,4 / 2,3 % | 0 % | 46 / 91 |
| S | 2033 / 2033 | 2033 / 2033 | 2,7 / 3,1 % | 0 % | 24 / 24 |
| bloc | 76076 / 60660 | 75658 / 66172 (-12,5 %) | | 21 % | 923 / 1396 |

`retrig` (96 blocs) : bloc 75808 / 61644 au trig, 75656 / 61257 en regime ; V 45766 / 35835 et 45701 / 33411.

- **V domine** dans la 3.08 (54 a 65 % du bloc), puis X (15 a 29 %). Le gain de X dans `six` (-58 %) vient d'un saut,
  pas d'un DSP plus rapide : quand les bus d'envoi sont silencieux (`0x401b7304` : 192 mots sous 65536), la 3.08 pose
  `0x401b72f0` et ne passe ni par la reverb ni par le delay d'origine, ni par `0x4005802e`. Avec des envois a 64, X ne
  gagne plus que 13 %.
- **Trig contre regime** : dans `six`, le bloc de trig coute 5 % de plus que le regime dans le stock et 10 % dans la
  3.08 (V +15 %), puis le cout revient en deux blocs. Dans `four`, la 3.08
  est moins chere au bloc 0 (envois encore silencieux, FX sautes) puis atteint son maximum au bloc 1 : 71593 contre
  66172 en regime (+8 %), quand les FX se reveillent (X 20881, init du moteur de delay `0x46947000`). Le stock a son
  maximum au meme bloc (77160). Un retrig sur des notes qui sonnent ne coute qu'environ 500 instructions de plus dans
  les deux images.
- **Pistes muettes** : dans `four` et `retrig`, V de la 3.08 tombe de 38308 a 25594 au bloc 60 et y reste ; le stock
  ne bouge pas. Cause verifiee : la 3.08 saute le rendu d'une voix inactive. En `0x46702020`, un compteur par voix
  (octet `+0x5e + voix` d'une structure globale, remis a 0 quand la machine change) est compare a 64 ; a 64 ou plus, si
  la structure de la voix (table `0x467020dc` : `0x42308828 + 0x31c * voix`) a `+560 = 0`, `+564 = 0` et `+572 = 1`,
  le code saute en `0x8000e944` (retour 1, voix non rendue) au lieu de `0x8000e930`. Au bloc 60 (64e bloc apres le
  debut de la mise en place, chauffe comprise), seules les voix 5 et 6, jamais declenchees, prennent ce saut
  (`0x4670204e`, verifie bloc par bloc) ; les pistes 1-4 sont toujours rendues et leur PCM ne change pas. Disparaissent
  alors `0x4691fc00..0x4691feff`, `0x4692d000..`, du code SRAM `0x80005c00..` et `0x400a95xx/9dxx`. Le regime de `four`
  (40 blocs) est avant cette bascule et compte donc le rendu de deux voix muettes ; celui de `retrig` la melange. Sur
  la machine, une piste muette depuis plus de 64 blocs (43 ms) ne coute plus son rendu dans la 3.08.
- **Empreinte de code** : le bloc touche 1065 lignes DDR distinctes dans le stock (plus de deux fois les 512 lignes du
  cache de 8 Ko) et 1229 a 1396 dans la 3.08, malgre 21 % des instructions en SRAM. L, F et R* touchent aussi plus de
  lignes. Une baisse d'instructions peut donc coexister avec plus de defauts de cache.
- **PCM** : seules les voix CHORD different, et redeviennent identiques avec le detour `0x400a8906` remis (`chord_fast`
  ECO, voir plus haut). Sortie mixee : dans `six`, identique une fois ce detour remis. Dans `four` et `retrig`, elle
  differe encore (1,19 M pour une crete de 5,5 M) ; identique au bit pres sur tous les blocs quand on remet en plus
  le chemin mixeur/FX. La difference est donc dans le chemin FX de la 3.08.
- **Delay** : l'absence d'echo de la 3.08 sur 260 blocs etait attendue, et l'echo du stock des le bloc 2 un artefact
  du banc. Avec `params+428 = 11000` et 120 BPM, les deux images calculent la meme cible de 32976 echantillons
  (0,687 s, environ 1030 blocs ; la 3.08 la range `(t + 2) >> 2 << 8` = 2110464 pour son moteur a 12 kHz). Le signal
  humide precoce du stock venait du temps lisse `0x8000b980` parti de 0 et des tampons de prises que le DMA non emule
  ne remplissait pas. Avec l'eDMA et le point fixe, `delay` donne le premier bloc humide a 188 dans les deux images
  (attendu 187,5) ; humide 3.08 contre stock : correlation 0,925, energie 0,84, ecart max 576168 pour une crete de
  1,42 M (stock) et 0,94 M (3.08) : meme retard, pas le meme son (nouveau moteur a 12 kHz). Le moteur de la 3.08
  rend aussi du silence quand son entree reste sous 65536 (`0x469470cc`), sans queue ; consequence a l'ecoute non
  verifiee. Dans `four` et `retrig`, aucune des deux images n'a d'echo dans la fenetre mesuree.

# Modele de cache (`cache.py`)

`audio_block.py` le lance par defaut : chaque ligne de code executee (crochet `UC_HOOK_CODE`) et chaque acces aux
donnees (`UC_HOOK_MEM_READ|WRITE`, plus les lectures du MAC avec chargement, faites par `emac_state` hors Unicorn)
alimentent un cache I et un cache D par image, persistants d'un bloc a l'autre, sur les memes scenarios.

## Configuration, lue dans les images

- Executes juste avant le main (`0x40000548`, `0x40000552`, dans les deux images, apres `0x40000542`) :
  `CACR = 0xa50ce100`, `ACR0 = 0x4007e020`. Le bootloader (section 2) a laisse `ACR0 = ACR1 = 0` et
  `CACR = 0x0008c000` (offsets `0x4d2..0x4e0`), `RAMBAR1 = 0x80000235` ; ACR2/ACR3 ne sont jamais ecrits (0 au reset).
  Le chargeur SMCLEAN1 de la 3.08 ecrit `CACR = 0x000cc100` pendant le demarrage (`0x401aa19a`, `0x466f0064`, notes
  par `portable.Booted.boot_movec`), puis le main de l'OS remet la valeur ci-dessus. Configuration finale identique
  dans les deux images (controle `ok`).
- `CACR 0xa50ce100` (bits de `arch/m68k/include/asm/m54xxacr.h`) : DEC (cache D actif), DESB (tampon d'ecriture),
  DDCM = 10 (donnees hors ACR : sans cache, precis), DCINVA, BEC, BCINVA, IEC (cache I actif), DNFB, ICINVA ;
  IDCM = 0 (instructions hors ACR : en cache) ; bit `0x4000` non decode.
- `ACR0 0x4007e020` : `0x40000000..0x47ffffff`, tout mode, copyback. Donc : DDR `0x40..0x47` en copyback (code et
  donnees) ; vue sans cache `0x48..0x4f` (lignes du delay et de la reverb, `0x4a3ed0xx`) sans cache en donnees ; SRAM
  `0x80000000` hors cache (RAMBAR) ; peripheriques `0xec/0xfc` hors cache.
- Statique, non execute par le banc : la 3.08 contient aussi `ACR1 = 0x4c03e000` (`0x4c000000..0x4fffffff`,
  write-through) en `0x46730dc2` et dans la fin de l'image (`0x401bda9a` etc.), dans une routine d'effacement du BSS qui
  finit par `jmp 0x4000053a`, et `CACR = 0xa40ce100` (meme valeur sans DCINVA) en `0x467afa62`. Aucun appel direct
  trouve ; non resolu. Sans effet ici : le bloc n'accede a rien entre `0x4c000000` et `0x4fffffff`.

## Hypotheses

- Geometrie : 8 Ko I + 8 Ko D, 4 voies, lignes de 16 octets, 128 ensembles (MCF54418RM ch. 6, note 155 ; note 26).
- Remplacement : pseudo round-robin par ensemble (un compteur de 2 bits par ensemble, avance a chaque remplissage),
  `--cache-policy lru` pour la sensibilite. Le manuel n'est pas dans le depot : la politique exacte n'est pas verifiee.
- Copyback : allocation en lecture et en ecriture, ligne sale reecrite a l'eviction ; write-through : pas
  d'allocation en ecriture ; sans cache : chaque acces compte un acces isole au bus.
- Bornes entre deux blocs (l'OS qui tourne entre deux IRQ n'est pas execute) : `warm` (etat garde, meilleur cas),
  `perturb` (256 lignes etrangeres chargees dans chaque cache avant chaque bloc, la moitie du cache), `flushed`
  (caches vides, pire cas ; les reecritures des lignes sales perdues ne sont pas comptees).
- Pile et contexte du banc (`0x9f00xxxx`) comptes a part (`d_bench`) : l'emplacement de la vraie pile de l'IRQ n'est
  pas etabli.
- Cout estime, pas des cycles : instructions + P x (defauts I + defauts D + reecritures) + P/2 x (acces sans cache +
  ecritures write-through), P = 20, 40, 80 cycles par ligne (hypothese, aucune mesure de la latence DDR2 8 bits).

Controles (`ok` a chaque lancement, rr et lru) : 4 Ko de code ou de donnees parcourus deux fois -> 256 defauts puis
0 ; 16 Ko -> 1024 puis 1024 ; 5 lignes du meme ensemble (pas de 2 Ko) x 10 tours -> 50 defauts, 4 lignes -> 4.

## Resultat 3.08 Full (rr)

Defauts par bloc, stock / 3.08, regime (trig) ; D = defauts en lecture + en ecriture :

| | `warm` I | `warm` D | `warm` reecr. | `flushed` I | `flushed` D |
|---|---|---|---|---|---|
| `six` | 1097 / 1360 (594 / 778) | 181 / 399 (49 / 219) | 75 / 194 | 1097 / 1372 (690 / 871) | 499 / 625 |
| `four` | 982 / 1603 (595 / 839) | 96 / 371 (49 / 220) | 51 / 216 | 1008 / 1619 (691 / 921) | 463 / 620 |
| `retrig` | 983 / 1558 (888 / 1388) | 99 / 334 (84 / 289) | 53 / 191 | 1009 / 1571 (932 / 1417) | 463 / 586 |

Par etape, `four`, `warm`, regime : I V 539 / 883, X 326 / 491, F 50 / 102, L 44 / 90, S 21 / 22, R* 1 / 16 ;
D V 66 / 226, X 28 / 85, F 1 / 31, L 1 / 25. Acces sans cache : 64 / 64 (ecritures du mixeur en `0x4a3ed000..`,
etape X) ; donnees en SRAM 17956 / 14669. `perturb` est entre les deux bornes, pres de `flushed`. Tableaux complets
(toutes etapes, trois bornes, trig et regime) dans la sortie et le JSON (`cache`, `cache_offenders`).

Cout estime en regime, stock / 3.08 (`warm`) : `six` P=20 99936 / 93645 (-6 %), P=40 +4,5 %, P=80 +16 % ; `four`
P=20 +12 %, P=40 +27 %, P=80 +45 % ; `retrig` +5, +19, +36 %. En `flushed` : `six` -9, 0, +9 % ; `four` +7, +18, +29 %.

- **Le code ne tient pas dans le cache, dans aucune des deux images.** Le bloc touche 923 a 1065 lignes de DDR dans le
  stock et 1229 a 1397 dans la 3.08 pour 512 lignes de cache I : meme garde chaud, le stock rate environ 1000 lignes
  par bloc et la 3.08 1360 a 1600 (+24 a +63 %). Les borner `warm` et `flushed` donne presque le meme compte : le code
  se chasse lui-meme a chaque bloc.
- **Donnees** : la 3.08 a 2 a 4 fois plus de defauts D en `warm` (structures de voix `0x42308820..0x42309ac0`, tables
  lues dans les modules, `0x40a78970..`) et 2,5 a 4 fois plus de reecritures.
- Moins d'instructions (-12,5 a -25 %) mais plus de defauts : selon la penalite, le bloc de la 3.08 coute autant ou
  plus que le stock des que les envois FX sont actifs. Estimation seulement.

Pires plages de code de la 3.08 (`four`, `warm`, defauts I par bloc de regime) :

| Plage | Taille | Defauts | Etape | Region |
|---|---|---|---|---|
| `0x46947038..0x46947770` | 1848 o | 67,7 | X | module 3.08 (nouveau delay) |
| `0x40057b86..0x40058030` | 1194 o | 67,0 | X | OS 1.13 (apres l'entree de la reverb `0x400579c4`) |
| `0x4691fa00..0x4691fe60` | 1120 o | 60,0 | V | module 3.08 |
| `0x400567ba..0x40056b50` | 918 o | 53,5 | X | OS 1.13 (mixeur) |
| `0x400aa08c..0x400aa3d0` | 836 o | 48,0 | V | OS 1.13 (boucle des voix) |
| `0x4005802e..0x40058480` | 1106 o | 41,9 | V | OS 1.13 (`0x4005802e`, appele depuis V) |
| `0x4692d000..0x4692d190` | 400 o | 39,0 | V | module 3.08 |
| `0x40056b42..0x40056da0` | 606 o | 38,0 | X | OS 1.13 |
| `0x400ab3b0..0x400ab6f0` | 832 o | 35,0 | V | OS 1.13 (boucle des voix) |
| `0x400aae88..0x400ab250` | 968 o | 34,0 | V | OS 1.13 (boucle des voix) |

Pires plages de donnees (meme borne) : `0x42309010..0x42309690` (1664 o, 49,8, V), `0x42308820..0x42308e90`
(1648 o, 49,2, V), `0x40a78970..0x40a78c90` (800 o, 28,6, X/F), `0x42309800..0x42309ac0` (704 o, 26,3, V),
`0x4673c220..0x4673c620` (1024 o, 21,3 en lecture, V, module 3.08), `0x40fe4b90..0x40fe4df0` (608 o, 18,9, X). Une
plage de code est regroupee par fonction (plus grande cible de `jsr`/`bsr`/`jmp` vue en dessous, a moins de 16 Ko).

## Limites du modele

Pas des cycles : ni pipeline, ni tampon d'ecriture (DESB), ni tampon de remplissage, ni prechargement du fetch, ni
cache de branchements, ni contention du bus avec l'eDMA (qui copie hors caches et sans duree), ni coherence DMA/cache.
L'OS entre deux blocs n'est pas execute : seules les trois bornes l'encadrent. Politique de remplacement et
penalites supposees. Aucune mesure sur la machine (`hardware_tested: false`).

## Ce que ce banc ne mesure pas

- Instructions Unicorn, pas des cycles ColdFire : ni attente SDRAM/SRAM, ni cout propre des instructions EMAC, des
  divisions ou des branchements ; le modele de cache compte des defauts, pas leur cout ; les notes 218 et 219
  montrent qu'un compte d'instructions n'a pas predit la charge mesuree. Ce n'est pas un pourcentage de CPU ni une part du budget de 90112 ticks du regulateur.
- Placement (note 26) : la SRAM `0x8000xxxx` repond en un cycle sans cache ; la DDR passe par 8 Ko de cache
  d'instructions et 8 Ko de cache de donnees, modelises par `cache.py` avec les limites dites plus bas.
- Seule la cible du `jsr 0x40059382` est executee : pas le reste de l'IRQ, le sequenceur, l'USB, l'interface. Les
  peripheriques sont lus a 0 ; l'eDMA copie tout au START, sans duree ni contention ; aucune autre interruption ne
  coupe le bloc.
- Etat des FX de la 3.08 (modes par projet, delay, HALL, sidechain) : valeurs laissees par le demarrage, pas celles
  d'un projet charge ; le scenario (d) n'est pas fait. Un seul jeu de parametres, sans p-lock ni modulation.
- Aucune ecoute ni mesure sur la machine (`hardware_tested: false`).


# Carte de la SRAM et relocalisation modelisee

## Carte de la SRAM (`sram_map.py`)

```sh
.venv/bin/python tools/emu/bench/sram_map.py \
    --image docs/flasher/Supermodel_Full_3.08_6786ab1d8e7b.syx \
    --stock firmware/model-cycles_OS1.13.syx \
    --output build/bench/sram-map-308.json
```

Environ 5 min. Pour chaque image, octet par octet sur `0x80000000..0x8000ffff` : contenu apres le demarrage natif,
segments SMCLEAN1 poses en SRAM, references statiques (operandes desassembles par objdump dans l'image, les modules
`0x466f0000..0x46a00000` et le code SRAM execute ; tables de mots `0x8000xxxx` ; references faibles), acces
dynamiques (lectures, ecritures, instructions, eDMA) pendant l'init du moteur, la mise en place du banc et tous les
blocs de `six`, `four`, `retrig` et `delay`. Sortie : plages libres au sens strict, trous de 256 o et plus (nuls, sans acces ni operande ; part dans les donnees et dans la BSS du stock) et carte
par 16 o dans le JSON (`map16`, `holes`, `free`, `static_refs`, `runtime_map`).

Ce que montre la 3.08 Full (`6786ab1d8e7b`) :

- Pile, VBR, contexte : rien en SRAM. Pile initiale `0x48000000` (`movea.l` en `0x400004f2`, DDR), VBR
  `0x40000000` (`movec` en `0x400cefc2`, les deux images), changement de tache `0x40000410` qui range les registres
  dans le TCB pointe par `0x422fef30` (DDR) ; aucun `move.l #imm,sp` ni `lea abs,sp` vers `0x8000xxxx`.
- Demarrage du stock (`0x4000045c`) : copie `0x4019b590..0x401a2a50` en `0x80000000` (donnees initialisees jusqu'a
  `0x800074c0`, BSS jusqu'a `0x80008000`), puis `0x401a2a50..0x401aa140` en `0x80008000` (donnees jusqu'a
  `0x8000f6f0`, BSS jusqu'a `0x80010000`). La 3.08 garde ce demarrage, puis son chargeur SMCLEAN1 (`0x401aa180` ->
  `0x466f0000`) pose 6 segments en SRAM (25344 o bruts) : `0x80001c00..0x80006300`, `0x80007000..0x80007500`,
  `0x8000a300..0x8000a600`, `0x8000b400..0x8000b600`, `0x8000b900..0x8000ba00`, `0x8000e600..0x8000f700`.
- Occupe dans la 3.08 (contenu, references, acces) :

| Plage | Taille | Contenu (preuve) |
|---|---|---|
| `0x80000000..0x80001c5c` | 7260 o | donnees initialisees du stock (references `0x4000xxxx`, `0x4013f4xx`.., tables `0x46709axx`) |
| `0x80001c5c..0x800062b4` | 18008 o | zone 1 des tables CHORD du stock, reprise : code et tables Syntakt, `sram_audio337` (`0x80005268..0x800062b4`, execute par le banc : 1334 o) |
| `0x800062b4..0x800070c4` | 3600 o | deux etats de voix Syntakt de 1800 o (`0x800062b4`, `0x800069bc`, references `0x46731104/08`) ; nuls apres demarrage, non touches par le banc (pas de voix Syntakt dans les scenarios) |
| `0x800070c4..0x800074b4` | 1008 o | code et tables de mod (segment SMCLEAN `0x80007000..0x80007500`, execute) |
| `0x80008000..0x8000cac0` | 19136 o | donnees initialisees du stock : anneaux USB `0x80009800..0x80009f00`, voix `0x8000bd98 + 0x30 t`, TCD et tampons eDMA (`0x8000a560`, `0x8000a780`, `0x8000b960`, `0x8000b588..0x8000b6a0`, `0x8000afd4`), brouillon `0x8000beb8..0x8000c8e8` |
| `0x8000cac0..0x8000e6e0` | 7200 o | zone 2 des tables CHORD, reprise : quatre etats de voix Syntakt (`0x8000cac0 + 1800 k`) |
| `0x8000e6e0..0x8000eae0` | 1024 o | queue SRAM_HOT de la 3.08 (code execute par le banc et tables) |
| `0x8000eae0..0x8000f6f0` | 3088 o | donnees du stock lues a chaque bloc (sinus `0x8000eee4`, etc.), reposees par le segment `0x8000e600..0x8000f700` |

- Libre, au sens prudent : seulement les deux fins de BSS du stock, nulles dans les deux images, sans aucun acces
  dynamique (stock comme 3.08), sans operande qui pointe dedans, sans mention dans les notes ni dans les outils :

| Trou | Taille | Ce qui reste a juger |
|---|---|---|
| `0x80007500..0x80008000` | 2816 o | apres le segment SMCLEAN `0x80007000..0x80007500` (contenu jusqu'a `0x800074b4`) ; un `move.l #0x80007fff,d2` (`0x467d46b6`) est une constante, pas une adresse ; tables et references faibles dedans : valeurs `0x8000xxxx` (masques, table monotone `0x46709e00`), verifiees a la main |
| `0x8000f700..0x80010000` | 2304 o | apres le segment SMCLEAN `0x8000e600..0x8000f700` ; 37 adresses de « tables » viennent de tables de masques/coefficients (`0x4014e2ea`, `0x4015bc26`, `0x40161fd8`...), pas de pointeurs |

  Soit 5120 o, en deux morceaux. Les autres trous du JSON (`holes`) sont dans les donnees initialisees du stock :
  objets nuls au depart et servis hors du banc (anneaux USB, etats des voix Syntakt, brouillon partage), donc pas
  libres. Le bootstrap (menu de demarrage) se sert aussi de la SRAM (note 222, `0x80007a04`) mais l'OS la recharge
  au demarrage : sans effet en marche.
- Ce que le banc ne voit pas : le main, l'interface, le sequenceur, l'USB, le MIDI, les autres interruptions, les
  voix Syntakt, les machines non jouees. Une adresse calculee (base + index) n'apparait statiquement que par sa base :
  un objet de BSS du stock que seul le code non execute atteint par une base plus basse resterait invisible. Les deux
  trous restent donc « libres d'apres le banc et le desassemblage », pas prouves sur la machine.

## Relocalisation modelisee en SRAM (`--sram-model`)

```sh
.venv/bin/python tools/emu/bench/audio_block.py \
    --image docs/flasher/Supermodel_Full_3.08_6786ab1d8e7b.syx --stock firmware/model-cycles_OS1.13.syx \
    --output build/bench/audio-block-308-sram.json --scenarios four,six,retrig \
    --sram-model greedy --sram-budget 2816,2304
```

Option a part, sans effet sur le lancement standard (memes nombres, JSON identique hors `seconds`). Les traces de
l'image (chauffe comprise) sont gardees puis rejouees dans un modele `warm` neuf ou les plages donnees sont traitees
comme de la SRAM : une ligne de code relocalisee ne rate jamais et n'occupe aucune ligne du cache I ; une donnee
relocalisee est un acces SRAM, sans defaut ni allocation dans le cache D. Le compte d'instructions ne change pas.
Controle `ok` a chaque scenario : le rejeu sans relocalisation redonne exactement le modele `warm` du bloc.

- `greedy` : les pires plages de code (par fonction, `cache.code_ranges`, 10 au plus), triees par defauts evites par
  octet, en ensembles cumulatifs `code1`, `code2`, `code4`, `code8`, `codeN` ; `code-budget<trous>` : les memes plages
  placees au premier trou qui convient (arrondies a 16 o) dans les trous donnes par `--sram-budget` ; donnees, a
  part car plus invasives : `data-voix` (structures des voix, de la premiere a la derniere plage chaude de
  `0x42300000..0x42310000`), `data-tables` (tables chaudes), `data-tout`, puis `code4+data-tables` et
  `code-tout+data-tout`.
- `nom=debut-fin[:code|data],...` : un ensemble explicite (plusieurs, separes par `;`), p. ex.
  `--sram-model "tm_render=0x4692d000-0x4692d1a0:code"`.
- Pour chaque plage de code candidate, `reloc.py` lit l'image demarree (OS et modules) et compte ce qu'un deplacement
  casserait : sorties relatives vers l'exterieur (`bsr`, `bra`, `jsr %pc@`), tables de sauts relatives au PC,
  entrees absolues et relatives depuis l'exterieur, points d'entree, mots alignes qui pointent dedans (tables de
  pointeurs) ; difficulte `facile` (une entree, rien a reecrire au-dela de ses appelants), `moyen`, `difficile`.

Resultat 3.08 Full, `four`, borne `warm`, regime (defauts par bloc ; cout estime contre la 3.08 et contre le stock) :

| Ensemble | Code | Donnees | I | D | Reecr. | Lignes DDR | P=20 | P=40 | P=80 |
|---|---|---|---|---|---|---|---|---|---|
| 3.08 actuelle | 0 | 0 | 1603 | 371 | 216 | 1396 | stock +11,9 % | +27,0 % | +44,7 % |
| `code1` (`0x4692d000`) | 400 | 0 | 1554 | 371 | 216 | 1371 | -0,9 % ; +10,9 % | -1,3 % ; +25,4 % | -1,6 % ; +42,4 % |
| `code2` | 1006 | 0 | 1514 | 371 | 216 | 1333 | -1,6 % ; +10,1 % | -2,3 % ; +24,1 % | -2,9 % ; +40,5 % |
| `code4` | 2746 | 0 | 1380 | 371 | 216 | 1246 | -4,0 % ; +7,3 % | -5,8 % ; +19,7 % | -7,3 % ; +34,1 % |
| `code-budget2816+2304` | 4772 | 0 | 1241 | 371 | 216 | 1143 | -6,5 % ; +4,5 % | -9,3 % ; +15,1 % | -11,9 % ; +27,6 % |
| `code8` | 6996 | 0 | 1118 | 371 | 216 | 1067 | -8,8 % ; +2,0 % | -12,5 % ; +11,1 % | -15,9 % ; +21,7 % |
| `code10` | 9812 | 0 | 985 | 371 | 216 | 963 | -11,2 % ; -0,6 % | -15,9 % ; +6,7 % | -20,3 % ; +15,4 % |
| `data-voix` | 0 | 4768 | 1603 | 104 | 47 | 1396 | -7,9 % ; +3,0 % | -11,2 % ; +12,7 % | -14,3 % ; +24,0 % |
| `data-tables` | 0 | 2432 | 1603 | 221 | 129 | 1396 | -4,3 % ; +7,1 % | -6,1 % ; +19,2 % | -7,7 % ; +33,5 % |
| `code4+data-tables` | 2746 | 2432 | 1380 | 221 | 129 | 1246 | -8,3 % ; +2,6 % | -11,8 % ; +11,9 % | -15,1 % ; +22,9 % |
| `code-tout+data-tout` | 9812 | 7200 | 985 | 73 | 36 | 963 | -19,8 % ; -10,3 % | -28,3 % ; -8,9 % | -35,9 % ; -7,3 % |

Par etape (`four`, I / D) : 3.08 V 883 / 226, X 491 / 85, F 102 / 31, L 90 / 25 ; `code-budget` V 698, X 325, F 96,
L 88 ; `data-voix` D V 47, X 24, F 16, L 17. `six` (3.08 : -6,3 / +4,5 / +16,2 % contre le stock) : `code1`
(`0x400a7e6c`, 260 o) -1,0 / -1,3 / -1,7 % ; `code-budget` (3934 o) -6,8 / -9,6 / -12,0 %, soit -12,7 / -5,6 / +2,2 %
contre le stock ; `data-voix` (2800 o) -6,6 / -9,3 / -11,6 %. `retrig` (3.08 : +4,6 / +19,2 / +36,3 %) :
`code-budget` (4772 o) -6,6 / -9,4 / -11,9 % ; `data-voix` -7,2 / -10,3 / -13,0 %. Detail par etape et au trig dans
le JSON (`sram_model`).

- **Effet marginal** : chaque ensemble evite 1,25 a 1,5 fois les defauts propres de ses plages (`four` : `code1` 49
  pour 39, `code-budget` 361 pour 280, `code10` 618 pour 484 ; `six` : `code10` 508 pour 362), parce que les lignes
  liberees cessent de chasser le reste. Pas de coude : meme `code10` laisse 963 lignes de DDR pour 512 lignes de
  cache I, et la baisse reste a peu pres proportionnelle aux octets deplaces. Il faudrait sortir pres de la moitie du
  code du bloc pour que le reste tienne dans le cache.
- **Ce qui tient dans les 5120 o libres** : `code-budget` en `four` et `retrig` = `0x4692d000`, `0x40056b42`,
  `0x400567ba`, `0x400aa08c`, `0x40057b86`, `0x400ab3b0` (4772 o, environ -6,5 / -9,3 / -11,9 %), mais quatre de ces
  plages sont du code de l'OS 1.13 difficile a deplacer (ci-dessous). `data-voix` (4768 o) ne tient dans aucun des
  deux trous (2816 o au plus) et demanderait de deplacer les structures des voix, adressees par l'OS depuis la base de
  la piste : invasif.

Candidats de code (`four`, defauts par bloc de regime, analyse de `reloc.py`) :

| Plage | Taille | Defauts | /octet | Difficulte | Pourquoi |
|---|---|---|---|---|---|
| `0x4692d000..0x4692d1a0` | 416 o | 39,0 | 0,094 | facile | module 3.08 `tm_render` (`tools/machines/track_fx/native-two-mix300.S`, lie par `ld` a `CODE`), une seule entree : `jmp 0x4692d000` pose en `0x400a9884` ; sorties `jmp 0x400a988c` et `rts` absolues ; le `jmp %pc@` interne reste dans la fonction |
| `0x4691fa00..0x4691fe84` | 1156 o | 60,0 | 0,052 | facile | module 3.08 `om_osc` (`steady-mod-second.S`) et son installeur ; entree `jmp` pose en `0x400a82cc` par `move.l #om_osc` (`0x4691fe70`) ; sorties `jmp 0x400a8330` et `jmp 0x46905d22` absolues |
| `0x40056b42..0x40056da0` | 606 o | 38,0 | 0,063 | moyen | OS 1.13 : 3 entrees, 4 appels absolus + 1 relatif a reecrire, 1 pointeur, 1 sortie relative |
| `0x400567ba..0x40056b50` | 918 o | 53,5 | 0,058 | difficile | mixeur de l'OS : 3 tables de sauts relatives au PC, 5 sorties relatives |
| `0x400aa08c..0x400aa3d0` | 836 o | 48,0 | 0,057 | difficile | boucle des voix : aucun appel direct mais 12 mots de table qui pointent dedans (aiguillage par machine) |
| `0x40057b86..0x40058030` | 1194 o | 67,0 | 0,056 | difficile | apres l'entree de la reverb : 3 entrees, 3 pointeurs |
| `0x46947038..0x46947770` | 1848 o | 67,7 | 0,037 | difficile | nouveau delay de la 3.08 : 8 entrees, 7 appels relatifs depuis le module |

Ensembles explicites des deux modules (`--sram-model "tm_render=0x4692d000-0x4692d1a0:code;om_osc=0x4691fa00-0x4691fe84:code;tm+om=..."`) :
`four` `tm_render` I 1554 (-49), -0,9 / -1,3 / -1,6 % ; `om_osc` I 1526 (-77), -1,4 / -2,0 / -2,5 % ; les deux
(1572 o) I 1477 (-126), -2,3 / -3,3 / -4,1 % ; `six` les deux -2,1 / -3,0 / -3,8 %.

### Realisme et limites

- Deplacer du code : un module de la 3.08 est lie par `ld` a l'adresse `CODE` de son generateur ; le placer en SRAM
  revient a changer cette adresse et a faire poser le segment par le chargeur SMCLEAN1 (comme `sram_audio337`). Les
  `jmp`/`jsr` absolus restent justes ; ce qui casse : les `bsr`/`bra`/`jsr %pc@` vers l'exterieur (portee de 16 bits
  ou deplacement relatif faux), les tables de sauts relatives au PC, les pointeurs vers la plage dans les tables,
  les litteraux `#adresse` des installeurs. Pour l'OS 1.13 (`0x4005xxxx`, `0x400axxxx`) : copier la fonction en SRAM
  et poser un `jmp` (trampoline) a son ancienne adresse, reecrire chaque appel ou pointeur trouve, ou garder
  l'original et ne deplacer qu'une boucle interne. `reloc.py` ne voit que les references directes : un calcul
  d'adresse ou un pointeur ecrit a l'execution lui echappe.
- Les plages de `cache.code_ranges` vont du premier au dernier octet rate d'une fonction, pas de son entree a son
  `rts` : une vraie relocalisation deplace la fonction entiere (souvent un peu plus grande).
- Rien ne change dans le compte d'instructions : ni le cout d'un trampoline, ni l'attente d'une SRAM partagee avec
  l'eDMA (le bus SRAM sert aussi les TCD et tampons audio ; contention non modelisee). La SRAM est supposee repondre
  en un cycle (note 26), non mesure.
- Une donnee relocalisee doit l'etre en entier (`data-voix` prend l'enveloppe des plages chaudes) ; les structures
  des voix sont adressees depuis la base de la piste par l'OS : les deplacer touche tout l'OS.
- Borne `warm` seule (le rejeu ne refait pas `perturb` ni `flushed`) ; `delay` n'a pas de modele de cache dans ce
  banc et n'est pas rejoue.
