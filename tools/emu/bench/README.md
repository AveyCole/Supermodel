# Banc portable de la boucle des voix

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
