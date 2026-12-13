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

Environ 5 min. Options : `--scenarios six,four,retrig`, `--blocks` (40), `--retrig-blocks` (96), `--warm-smooth`
(800), `--warm-blocks` (4), `--no-reference`. Sortie non nulle si une ligne `ECHEC` s'affiche.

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
attente DMA `0xfc0453de` lue a 0 (transfert fini tout de suite) ; 4 blocs de chauffe sans trig. Contexte (`fp-44` de
l'IRQ) : `0x800015a0`, masques trig/LFO/evenement = trig, release 0, SND_KILL 0, arret 0, tampon de sortie `k & 1`.

Scenarios :

- `six` : celui de `voice_parity` (six machines natives, note 60, PUNCH, Decay 110), envois 0, trig au bloc 0 ;
- `four` : KICK, SNARE, METAL, CHORD sur les pistes 1-4, envois delay et reverb a 64, PUNCH, trig au bloc 0 ;
  pistes 5-6 jamais declenchees ;
- `retrig` : `four` redeclenche toutes les 24 blocs (16 ms) pendant que les notes sonnent, 96 blocs ;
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
| X | 20182 / 9150 | 20146 / 17553 (-12,9 %) | 26,6 / 26,5 % | 0 % | 337 / 496 |
| L | 1109 / 1582 | 1029 / 1502 | 1,4 / 2,3 % | 0 % | 46 / 91 |
| S | 2033 / 2033 | 2033 / 2033 | 2,7 / 3,1 % | 0 % | 24 / 24 |
| bloc | 76076 / 60660 | 75662 / 66172 (-12,5 %) | | 21 % | 923 / 1396 |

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
- **Pistes muettes** : dans `four` et `retrig`, V de la 3.08 tombe de 38300 a 25600 au bloc 60 (64e bloc apres la
  mise en place) et y reste ; le stock ne bouge pas. Disparaissent alors `0x4691fc00..0x4691feff`, `0x4692d000..`, du
  code SRAM `0x80005c00..` et `0x400a95xx/9dxx`, sans changer le PCM des pistes 1-4 ; les pistes 5-6, jamais
  declenchees, sont muettes. Probablement un saut des voix inactives apres un delai ; non verifie plus avant. Le
  regime de `four` (40 blocs) est avant cette bascule ; celui de `retrig` la melange.
- **Empreinte de code** : le bloc touche 1065 lignes DDR distinctes dans le stock (plus de deux fois les 512 lignes du
  cache de 8 Ko) et 1229 a 1396 dans la 3.08, malgre 21 % des instructions en SRAM. L, F et R* touchent aussi plus de
  lignes. Une baisse d'instructions peut donc coexister avec plus de defauts de cache.
- **PCM** : seules les voix CHORD different, et redeviennent identiques avec le detour `0x400a8906` remis (`chord_fast`
  ECO, voir plus haut). Sortie mixee : dans `six`, identique une fois ce detour remis. Dans `four` et `retrig`, elle
  differe encore (1,36 M pour une crete de 5,4 M) ; identique au bit pres sur tous les blocs quand on remet en plus
  le chemin mixeur/FX. La difference est donc dans le chemin FX de la 3.08, sans en connaitre la cause exacte : sur
  260 blocs avec le seul envoi delay, le stock donne du signal humide des le bloc 2, la 3.08 aucun. Le nouveau delay
  (`0x46804e1c` -> `0x4680222a` -> `0x467a1354` -> `0x46947000`) calcule sa longueur a partir du premier mot de
  `params+428` et du tempo `0x40149310` ; une longueur bien plus grande expliquerait l'absence d'echo, non verifie.

## Ce que ce banc ne mesure pas

- Instructions Unicorn, pas des cycles ColdFire : ni cache, ni attente SDRAM/SRAM, ni cout propre des instructions
  EMAC, des divisions ou des branchements ; les notes 218 et 219 montrent qu'un compte d'instructions n'a pas predit la
  charge mesuree. Ce n'est pas un pourcentage de CPU ni une part du budget de 90112 ticks du regulateur.
- Placement (note 26) : la SRAM `0x8000xxxx` repond en un cycle sans cache ; la DDR passe par 8 Ko de cache
  d'instructions et 8 Ko de cache de donnees. Le banc compte les lignes de code touchees, pas les defauts de cache, et
  ne voit rien des donnees.
- Seule la cible du `jsr 0x40059382` est executee : pas le reste de l'IRQ, le sequenceur, l'USB, l'interface. Les
  peripheriques sont lus a 0, le DMA finit tout de suite, aucune autre interruption ne coupe le bloc.
- Etat des FX de la 3.08 (modes par projet, delay, HALL, sidechain) : valeurs laissees par le demarrage, pas celles
  d'un projet charge ; le scenario (d) n'est pas fait. Un seul jeu de parametres, sans p-lock ni modulation.
- Aucune ecoute ni mesure sur la machine (`hardware_tested: false`).
