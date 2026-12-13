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
