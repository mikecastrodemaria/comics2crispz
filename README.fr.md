# comics2crispz (version française)

> La version de référence est [README.md](README.md) (anglais).

Atelier local de création de bandes dessinées, **agnostique du moteur** :
l'app ne génère rien elle-même, elle pilote les outils de la famille crispz
(crispz-studio, crispz-qwen-edit, crispz-krea…) via le
[protocole CLI v1](docs/CLI_PROTOCOL.md) — spec JSON en entrée, JSON en
sortie, routé vers l'instance qui tourne (modèle chaud, une seule file GPU).

Un projet = un dossier avec un `project.json` **compatible famille crispz**
(`cz_comic.py` vendoré) : l'accordéon 🎞 Comic de crispz-studio, son
🎬 Comic Studio, le CLI `--comic` et comics2crispz travaillent sur le même
fichier, chacun stateless.

## Ce que ça produit

📖 **[Four Billion Reasons — lire le PDF](docs/four-billion-reasons.pdf)** — 6 pages,
dessinées de bout en bout par la famille crispz à travers le protocole CLI. Aucune case
retouchée à la main.

| | |
|---|---|
| <img src="docs/img/four-billion-reasons-cover.jpg" width="330" alt="Couverture : un développeur à son clavier, un petit robot rond posé sur le bureau, une énorme machine rouillée dressée derrière lui"> | <img src="docs/img/four-billion-reasons-bugs.jpg" width="420" alt="Une page de neuf cases : le développeur tourne une molette de guidance, compare deux portraits identiques, lit une trace d'erreur"> |
| La couverture. | Page 3 — neuf cases, personnage récurrent, bulles placées par l'app. |

L'histoire est ce qui s'est réellement passé en construisant les moteurs que cette app
pilote : une molette de guidance qui n'est que décorative sur un modèle distillé,
`expected 3072, got 4096` quand une LoRA 9B rencontre une base 4B, onze checkpoints
écartés par un filtre resté réglé sur le modèle précédent. Le livre est le rapport de
bug.

Projet source : `books/klein-genesis/`, construit par
[`tools/make_klein_genesis.py`](tools/make_klein_genesis.py) — le script écrit le
scénario, donc le livre se refait d'une seule commande. Le plus ancien
📖 **[Making of comics2crispz](docs/the-making-of.pdf)** suit pas à pas le tutoriel.

---

## Installer / lancer

```bat
start.bat
```

C'est tout : le premier lancement installe ce qu'il faut (venv + Pillow +
config + un livre d'exemple), puis **ton livre le plus récent s'ouvre dans le
navigateur**. Dans l'app, le **menu 📚** change de livre et **➕ New book** en
crée un (couverture + une première planche 4 cases, prête à remplir) ; le tout
premier lancement affiche un écran d'accueil. Linux/macOS : `./start.sh`.
Avancé : `run.bat books\exemple` (livre précis, sans navigateur),
`start.bat books\autre --port 8771` (deux livres côte à côte).
**Pinokio** : un launcher 1-clic est disponible,
[comics2crispz.pinokio](https://github.com/mikecastrodemaria/comics2crispz.pinokio)
(Install / Start / Update / Reset ; les moteurs de dessin sont les launchers
crispz voisins).

Dépendances : Python 3.10+, Pillow, et rembg pour **Break the frame** / les
cases sans cadre (dans `requirements.txt`, le CPU suffit). `start.bat` relance
`pip install -r requirements.txt` dès que ce fichier a changé depuis la
dernière installation : un ancien venv récupère les nouvelles dépendances tout
seul. Copier `config-sample.json` en `config.json` (local, gitignoré) et pointer
les `engines` vers tes installations crispz.

**Toute la famille crispz est supportée** — klein, flux3, qwen-edit, studio,
krea/krea2, moss, minimax, ideogram, plus crispz-sdxl (ex-Fooocus2026) — et **plus besoin de
lancer le moteur soi-même** : quand une génération a besoin d'un moteur
éteint, Comic Studio démarre son app depuis son dossier (`dir` dans la
config), un moteur à la fois sur le GPU (il n'arrête que l'app qu'il a
lui-même lancée, jamais la tienne). Statut, ▶ Launch et ⏹ Stop par moteur
dans ⚙ Settings ; log de boot dans `logs/<moteur>.log` ; un port dédié par
moteur (voir `config-sample.json`).

## L'UI — quatre modes

- **Flatplan (chemin de fer)** : doubles pages en regard (la page de droite
  porte la chute), badges de rôle, folios, couleurs d'avancement, drag &
  drop pour réordonner (glisser sur une page = insérer avant ; sur un titre
  de chapitre = déplacer en fin), Compose page/book.
- **Page** : aperçu + **🎨 Generate missing** — les cases sans image partent
  au moteur configuré (prompt résolu par le casting @Name, ratio exact de la
  case, sauvegarde après chaque case, case vide sautée avec warning).
- **Script** (étape 2) et **Production** (étape 3) : à venir.

Règles maison héritées de la famille : rien ne se perd en silence, les ids
de pages sont stables (le folio fait foi à l'affichage), écriture atomique
de `project.json`.

## Tutoriel

Le tutoriel complet, étape par étape et avec captures (installation, écriture
du livre en script, flatplan, génération par le moteur, cohérence des
personnages par refs, export PDF), est dans le
[README anglais](README.md#tutorial--a-full-book-step-by-step). Le livre
d'exemple du tutoriel — *The Making of comics2crispz*, la genèse de cette
app racontée en BD — se construit avec :

```bat
.venv\Scripts\python.exe tools\make_making_of.py            REM le projet seul
.venv\Scripts\python.exe tools\make_making_of.py --generate REM + génération via le moteur
```

Le résultat fini de ce tutoriel :
📖 **[The Making of comics2crispz — PDF final](docs/the-making-of.pdf)**
(6 pages, 17 cases, un moteur, zéro retouche manuelle).

Un second livre construit pareil, avec un personnage récurrent sur les six pages :
📖 **[Four Billion Reasons](docs/four-billion-reasons.pdf)** (projet
`books/klein-genesis/`).

### Travaux de fond — progression, pause, stop

La génération du livre entier, « Redraw its panels » et « Redraw the whole
book » tournent en fond. Une barre sous l'en-tête les suit partout : quoi,
page/case x/y, cases dessinées, temps écoulé et estimation du reste, les
derniers éléments avec durée et seed, avertissements à la fin. **⏸ Pause**
prend effet après l'image en cours (rien n'est interrompu à mi-rendu),
**▶ Resume** reprend là où ça s'est arrêté, **⏹ Stop** termine après
l'élément en cours. Les anciens dessins restent dans l'historique.

Clavier en vue Page : **← →** (ou ↑ ↓, PageUp/PageDown) planche précédente /
suivante dans l'ordre du livre (en manga, ← → suivent le sens de lecture) ;
**Esc** retourne au chemin de fer.

### Le format du livre

Le wizard demande le **format du livre** : Franco-Belge 24×32 cm, A4, comic
US 17×26 cm, manga 13×18 cm (coche le sens de lecture droite → gauche),
roman graphique 17×24 cm, album carré 21×21 cm, à l'italienne 29,7×21 cm
(tous en 300 dpi, marges d'impression et gouttières de 5 mm), ou Web /
Webtoon pour l'écran. Les cases sont dessinées à ~1 mégapixel quel que soit
le format (l'export print les agrandit) ; le format fixe les proportions de
la planche et la résolution du lettrage. Le texte des bulles est dimensionné
**par rapport à la planche**, même proportion à l'écran et à l'impression.
Gabarits de `splash` au gaufrier 4×3 `12-grid`.

### Le livre en texte — onglet Script (.czs)

**Script** (onglet d'en-tête) montre tout le livre, ou un chapitre, en texte
au format `.czs`, éditable sur place ou dans n'importe quel éditeur :
`=== ch01 : Nom ===` ouvre un chapitre (`> synopsis`, `~ mood: ambiance`),
`--- page 3-hero` une planche (rôles cover/title/story/back, `seed=N`),
`[pn1] description` une case, puis les répliques (`Nom: texte`, `CAP:`,
`SFX:`, `Nom (think):`). **✔ Check** simule l'import et fait un rapport ;
**⬇ Import** l'applique : chapitres par id, planches par position, cases par
id, les cases dont le texte n'a pas changé gardent leur dessin, les bulles
punaisées restent en place, tout ce qui est retiré est cité, une erreur de
syntaxe refuse tout l'import et pointe la ligne. **💾 .czs** télécharge le
texte ; une copie `script.czs` est gardée dans le dossier du livre.

### Le livre en un fichier — le bundle .md

Dans l'onglet Script, la portée **📦 full bundle (.md)** montre tout ce qui
définit le livre dans un seul Markdown : `## Settings` (nom, page, moteur et
modèle), `## Style` (suffixe, négatif, LoRA, mood, police des bulles),
`## Story bible` (concept, langue), `## Visual bible` (une carte
`### @Nom (character|setting)` par fiche : description, chemins des
références, LoRA, négatif) et `## Script` (le .czs). Lisible comme un
document, exact comme donnée (blocs JSON) : export → import → export est
identique. **💾 Download** l'enregistre, **📂 Open file…** charge un `.md` (ou
`.czs`) dans l'éditeur, **✔ Check** simule l'import section par section,
**⬇ Import** l'applique : une section absente du fichier n'est pas touchée,
les fiches/planches/cases retirées sont citées, une image de référence
absente est signalée par son chemin (les images sont listées, pas incluses :
le bundle est la recette, `panels/` et `pages/` sont le résultat). Une copie
`book.md` est gardée dans le dossier du livre après chaque import.

### Formes de case — coins, côtés, marge interne, cadrage

Une case est par défaut le rectangle de sa cellule. Tout ce qui suit se
trouve dans l'onglet **◆ Shape** du panneau de la case et recompose la
planche aussitôt (pas de regénération : le dessin est seulement découpé et
placé autrement).

**✎ Edit corners** affiche des poignées sur la planche :

| Poignée | Glisser | Notes |
| --- | --- | --- |
| point blanc (coin) | déplace ce coin | double-clic le retire (3 minimum) ; le curseur **round corner** arrondit le coin sélectionné (0–1) |
| un côté | fait coulisser le côté sur sa normale | un côté horizontal monte ou descend, un vertical va à gauche ou à droite, un oblique reste parallèle : on redimensionne comme dans n'importe quel outil de mise en page |
| point central | déplace toute la case | garde la forme, s'arrête au bord de la page |
| point bleu (milieu) | clic : ajoute un coin ici | pour couper un angle ou casser un côté |

**Shift** pendant le glissé d'un coin ou du centre contraint à
l'horizontale / verticale / 45°. **⬆ Front / ⬇ Back** empile la case
au-dessus ou au-dessous de ses voisines (une case large peut passer sous deux
petites, avec un halo de gouttière). **▭ Reset** revient au rectangle de la
cellule. Le dessin est généré au ratio de la boîte de la forme puis découpé à
la composition ; le contour suit le polygone, les bulles automatiques se
placent à l'intérieur (une bulle punaisée à la main reste où tu l'as mise).
**Gabarits obliques** (fenêtre Layout › ✂) : diagonale, trio oblique,
escalier, éclat manga, case large sous deux inserts, insert arrondi, grille
penchée ; appliqués sur une planche du même nombre de cases, puis ajustables
coin par coin.

**Inner margin** (curseur, % de la largeur de page) : le cadre de cette case
rentre depuis sa cellule ou depuis les coins de sa forme, tout autour, en
plus de la demi-gouttière du livre. Pour une case qui doit respirer plus que
les autres, ou un insert qui flotte dans du blanc. Le dessin suit le cadre
réduit ; Edit corners part toujours de la cellule entière.

**Framing : le cadre est un masque de découpe, le dessin est son fond.** À
**×1** le dessin couvre exactement le cadre (on en voit le centre quand les
ratios diffèrent). Monte le **zoom** (×1 à ×3) pour agrandir le dessin dans
le cadre, puis clique **✥ Move image** et fais glisser le dessin sur la
planche pour choisir ce que le cadre montre : un visage plutôt que toute la
rue, un plan plus serré, un autre recadrage pour un autre rythme. Le
décalage est borné, le cadre ne montre jamais de vide ; **↺** recentre à ×1.
Le zoom de Break the frame se multiplie avec celui-ci, et le sujet détouré
suit le même cadrage. Usage typique : le moteur a dessiné une belle scène
mais le personnage est petit, zoom ×1,6 et glisse-le dans le tiers gauche ;
ou réutilise un seul dessin dans deux cases avec deux cadrages (plan large,
puis gros plan).

**Lignes de script** (toutes optionnelles, sous la ligne `[pnN]`) :
`shape=fx,fy[,r] fx,fy …` (fractions de page, `r` = arrondi 0–1,
`shape=rect` remet le rectangle), `z=N`, `inset=0.02`, `framing=zoom,dx,dy`,
`frameless`.

### Hors-cadre, cases libres, éléments sans cadre

**🧍 Break the frame** (onglet Shape) : le sujet de la case est détouré de
son fond et dessiné PAR-DESSUS les cases voisines pendant que le fond reste
dans le cadre, la planche Spider-Man. Coche **enabled**, puis :

- **matte : AI subject** (rembg, dépendance optionnelle listée dans
  `requirements.txt`, quelques secondes sur CPU, modèle téléchargé une fois)
  trouve le sujet principal : un personnage, une main, un monstre devant un
  décor.
- **matte : plain background** garde tout ce qui diffère de la couleur de
  fond relevée sur les bords du dessin : du trait ou plusieurs petits sujets
  (papillons, accessoires, SFX) sur un fond blanc ou crème uni, là où l'IA
  n'en garderait qu'un. Le fond enfermé dans le dessin (le blanc d'une aile,
  un visage) reste. **Tolerance** dit de combien un pixel peut s'écarter de
  la couleur de fond avant de compter comme sujet : monte-la si le grain du
  papier passe, baisse-la si les traits clairs disparaissent. Pillow seul.
- **keep** (−30 … +30 px) grossit (+) ou rétrécit (−) la découpe tout
  autour, quel que soit le détourage : l'IA a mordu dans un contour → +4 ;
  un liseré de fond reste collé au sujet → −3.
- **zoom** cadre le dessin plus serré pour que le sujet déborde davantage ;
  **outline** ajoute un liseré couleur de page autour du sujet pour le
  détacher de la case du dessous.
- **↻ Recompute** après un changement de dessin ; le détourage se recalcule
  aussi tout seul quand le dessin change. Pour une retouche locale, active
  **Paint** (onglet Edit), peins la zone, puis **➕ add painted** /
  **➖ remove painted**.

Les bulles restent toujours au-dessus.

**Cases libres** : **➕ Panel** (bloc de la planche) ajoute une case au-delà
de la grille, avec sa propre forme posée par-dessus : un insert, un bloc de
titre, un élément flottant. Déplace-la et redimensionne-la avec Edit
corners, empile-la avec Front / Back ; **🗑 Remove panel** la retire (texte
cité, dessin gardé dans `_removed/`). Une cellule de grille se retire en
choisissant une grille plus petite ; les cases libres survivent à un
changement de gabarit.

**Éléments sans cadre** : coche **🦋 frameless** (onglet Shape) et la case ne
dessine que son sujet détouré : ni cadre, ni fond. Recette des papillons sur
deux cases :

1. **➕ Panel**, coche **frameless**, texte `three butterflies fluttering`,
   Regenerate. Une case sans cadre a son propre prompt : son texte plus une
   clause d'isolement automatique (fond blanc uni, le sujet seul), les LoRAs
   et le négatif du livre, mais NI le suffixe de style NI le mood, qui
   décrivent une scène et rempliraient le fond. La ligne *Isolated elements*
   de la Bible (onglet Style) porte les mots de rendu pour ces cases :
   `black and white pen ink lines`.
2. Détourage **plain background** (du trait, plusieurs sujets), ajuste
   Tolerance / keep si besoin.
3. Edit corners : glisse le point central pour poser les papillons à cheval
   sur les deux cases, Front pour passer au-dessus.

Sans rembg, les cases sans cadre passent d'elles-mêmes au détourage par
couleur de fond au lieu de refuser.

### Storyboard d'abord, rendu final ensuite

**Production › 🎞 Storyboard missing** croque chaque case manquante en
quelques secondes : 4 steps, demi-taille, style crayonné gris à la place du
style du livre, sans LoRA, références ni détaillers. Les bulles sont
lettrées comme dans le final : on vérifie découpage, cadrage, sens de
lecture et place du texte sur tout le livre avant de payer le vrai rendu.
Les cases croquées sont marquées « storyboard sketch » ; **Production ›
storyboard sketches › 🎨 Final render these** les redessine avec le vrai
style (les croquis restent dans l'historique). Un croquis valide la
structure, pas l'image exacte : le rendu final est un nouveau dessin.


### Le panneau de la case — cinq onglets, plus de défilement

Sélectionner une case ouvre un panneau avec une barre d'outils : **✏️ Panel**
(quoi dessiner, puces @Nom, dialogue, Save), **🎲 Render** (seed, verrou,
Regenerate), **🖌 Edit** (retouche par instruction, Variation, Inpaint,
référence), **🔷 Shape** (coins, hors cadre), **🕘 Versions**. Chaque bouton
ouvre ou replie sa section, plusieurs peuvent rester ouvertes, et la
combinaison est mémorisée. Edit et Versions attendent un dessin. Chaque bloc
de la colonne de droite (planche, bulle, case, raccourcis) a un en-tête façon
Adobe : glisser pour réordonner, ▾ ou double-clic pour replier ; ordre et
états repliés sont mémorisés.

### Bulles — ajouter, masquer, police

Sous la zone de dialogue d'une case, **➕ balloon** ajoute une ligne
(`Nom: texte` ; `CAP:` cartouche, `SFX:` bruit, `Nom (think):` pensée), 💾 Save
recompose. Un clic sur une bulle de la planche change son type, sa forme, sa
taille, sa **police** et sa **visibilité** : une bulle masquée reste dans le
scénario (affichée `Nom (hidden): …` dans la zone de dialogue) mais n'est pas
lettrée, pour un titre que le modèle a déjà dessiné dans l'image ou une case
muette. La police par défaut du livre est dans 📖 Bible › Style ; déposez des
polices BD `.ttf`/`.otf` dans un dossier `fonts/` à côté de l'app ou dans le
livre pour les choisir.
**Outline** règle l'épaisseur du contour (ou du trait noir des lettres SFX /
titre) ; tapez `\n` dans le texte d'une bulle pour forcer un retour à la ligne
(`La fille des\nruines fleuries`).
**Width** (×0,3 à ×2, ou `(width=1.5)` dans le texte) règle la largeur de
coupe d'une bulle, ou la largeur maximale d'un SFX ; au-dessus de ×1 un titre
peut être plus large que sa case. Une bulle glissée à la main peut être
déposée **hors de sa case** (sur la gouttière, la voisine ou la marge, pour
un titre de couverture) : seule la page la retient, la pointe de la queue
continue de viser dans la case.

**Ajouter des polices (Google Fonts ou tout .ttf/.otf).** Sur fonts.google.com,
choisir une police (pour la BD : Bangers, Luckiest Guy, Permanent Marker,
Comic Neue, Patrick Hand), « Get font » → « Download all », dézipper, et
déposer les `.ttf` soit dans `comics2crispz/fonts/` (tous les livres), soit
dans `books/<livre>/fonts/` (ce livre seulement). Elles apparaissent aussitôt
dans la boîte de la bulle et dans Bible › Style sous leur nom de fichier
(`(font=Bangers-Regular.ttf)` dans le texte). Préférer les fichiers statiques
`-Regular` / `-Bold` au fichier variable `[wght]`, rendu dans sa seule graisse
par défaut.

La **forme de bulle par défaut** du livre (round = ovale classique, rounded =
rectangle doux, angular = pans coupés) se règle au wizard et dans 📖 Bible ›
Style ; la forme d'une bulle « (book default: …) » la suit, ou la remplace.

Les répliques acceptent des modificateurs entre parenthèses, cumulables :
`Lea (think, rounded, hidden, font=comicbd.ttf, outline=2, width=1.3, color=#c00000): …`,
idem sur `CAP (…)` / `SFX (…)` ; la boîte de la bulle les écrit pour toi,
l'onglet Script les montre. 

**Couleur du contour et halo.** À côté du curseur **Outline**, une pastille
ouvre le sélecteur de couleur du navigateur : elle colore le bord et la
queue de la bulle, les ronds d'une pensée, le cadre d'un cartouche et le
trait autour des lettres d'un SFX ou d'un titre (noir par défaut ;
`color=#c00000` dans le script). Le contour est dessiné À L'EXTÉRIEUR de la
lettre, qui garde sa forme entière. **Halo** (×0 à ×3, avec sa propre
pastille, blanc par défaut) ajoute un second trait, plus large, à
l'extérieur du contour : le moyen classique de décoller un cri, un titre ou
une bulle d'un dessin chargé ; un `KRRRRAAK` rouge à halo blanc se lit sur
n'importe quel fond. Script : `halo=1.5, halo_color=#ffe000`.

### Corriger une case — Régénérer, Retoucher, Variation, Versions

Cliquer une case sur la planche ouvre son panneau :

- **🎲 Regenerate** redessine cette case seule depuis son texte (et sa seed).
- **✏️ Edit by instruction** garde le dessin et change ce qu'on demande
  (« add heavy rain, keep the ink style ») via le modèle d'édition du moteur
  (crispz-qwen-edit, ou crispz-studio avec un modèle omni). Un moteur sans
  modèle d'édition le dit, il ne devine pas.
- **🔁 Variation** redessine la case À PARTIR de son image avec une force
  (0,3 = même composition légèrement redessinée, 0,6 = vraie variation).
  Tous les moteurs dotés d'un pipeline img2img, donc pas Krea 2 (op `upscale`
  du protocole, facteur 1 = img2img).
- **🖌 Inpaint** redessine SEULEMENT la zone peinte sur la case (pinceau sur
  la planche, gomme, effacer), d'après une description LOCALE de ce qui doit
  y apparaître (« a black cat sitting » ; vide = remplissage cohérent),
  jamais le prompt de scène sur un fragment. Force 1,0 = zone entièrement
  redessinée. Tous les moteurs dotés d'un pipeline inpaint, donc pas Krea 2
  (op `inpaint`) ; le masque reste en `<case>.mask.png`.
- **🕘 Versions** : chacune de ces actions garde la version remplacée dans
  `panels/<ch>/<page>/<case>.history/` (vignette + `index.json`, 10 par case,
  la plus vieille part). Le bandeau sous la case les montre ; un clic la
  remet, la version courante est archivée à son tour : rien n'est jamais
  perdu. **↩ Previous** = raccourci vers la plus récente.

### La Bible visuelle — personnages, décors, style et mood

**📖 Bible** (en-tête) est la seule source des prompts image :

- **Personnages** et **Décors** sont des fiches : `@Nom` (ce qu'on tape dans
  les cases), description visuelle en anglais (ce que le moteur dessine pour
  `@Nom`, l'apparence seulement, ✨ Improve via Ollama), LoRA de la fiche,
  négatif, et **images de référence** (import, ou « utiliser cette case » pour
  faire d'un dessin réussi la référence ; les refs partent aux moteurs omni).
  Chaque fiche liste les cases où elle apparaît ; **🎨 Redraw its panels** les
  redessine après un changement (les anciens dessins restent dans l'historique).
  Renommer une fiche réécrit tous les `@AncienNom` des cases et des locuteurs ;
  supprimer une fiche encore utilisée demande confirmation. Sous le texte de
  chaque case, des puces insèrent `@Nom` au curseur, et 📌 ajoute le dessin
  courant comme référence d'une fiche.
- **Style & mood** : suffixe de style du livre (presets ou texte libre),
  négatif global, LoRA du livre (recherche dans la liste du moteur), et le
  **mood** (palette, lumière, époque, météo) ajouté après le style, qu'un
  chapitre peut surcharger (chapitre 1 lumineux, chapitre 3 nocturne). Un
  exemple en direct montre ce que le moteur recevra ; **🎨 Redraw the whole
  book** applique un nouveau look.

L'histoire (synopsis, arcs) n'entre jamais dans les prompts image ; le mode
fun remplit le casting et un mood depuis le concept.

### Production — le tableau de suivi

**Production** (onglet d'en-tête) compte ce qui manque au livre : cases
dessinées / à dessiner / sans texte / avec un `@Nom` inconnu / verrouillées,
planches composées / jamais composées / à recomposer, bulles posées sur un
visage, et cases dessinées avec un **style plus ancien** que le style courant
(chaque dessin garde une signature : suffixe, négatif, LoRA, moteur, mood).
Chaque compteur est un filtre : un clic liste les planches, on y saute, et on
agit sur exactement cette liste (dessiner, redessiner, composer). Rien n'est
régénéré automatiquement. En vue Page, **🔒 lock** sur une case la protège de
tout « generate missing » / « redraw all » ; seul son propre Regenerate y touche.

## Variantes `{a|b|c}`

Tous les textes qui composent le prompt d'une case acceptent les groupes de variantes
*dynamic prompts*, la syntaxe commune à toute la famille crispz : le texte de la case,
la description ou le négatif d'une fiche de casting, les suffixes et le négatif du
style, et le mood.

```
{a|b|c}            une option, tirée au hasard (liée à la seed) ou dans l'ordre
{a|}               une option vide : une chance sur deux de ne rien mettre
{2$$a|b|c}         deux options distinctes, jointes par ", "
{1-3$$a|b|c}       entre une et trois options
{2$$ and $$a|b|c}  séparateur personnalisé entre les options choisies
{a|{b|c}}          les groupes s'imbriquent, le plus interne en premier
```

- **Avant le casting** : les groupes sont développés dans comics2crispz, avant le
  remplacement des `@Nom`. `{@Lea|@Sam} attend sous la pluie` ne cite qu'un seul
  personnage : seuls ses refs, ses LoRA et son négatif partent au moteur, et la passe
  visages le suit.
- **Une seed fixe** : une case qui utilise un groupe et dont la seed vaut `-1` reçoit
  une seed concrète, écrite dans `project.json` à son premier rendu. Storyboard, rendu
  final, Variation et passe de détail à l'impression tirent alors les mêmes options.
  Remettez la seed de la case à `-1` pour tirer à nouveau.
- Une case **sans** groupe garde la seed `-1` et part au moteur exactement comme
  avant.
- Les moteurs comprennent aussi la syntaxe (protocole CLI) pour les textes qu'on leur
  envoie directement : consignes de retouche et prompts d'inpaint.
- **Improve** (Ollama) garde les groupes ; si un modèle les perd quand même, un avertissement le signale.
  Le bouton **✎** à côté de ✨ Improve (texte de case, description de fiche) ajoute vos
  propres consignes pour une seule réécriture, jamais sauvegardées.

## Tests

```bat
.venv\Scripts\python.exe tools\run_tests.py
```

Sans GPU ni serveur.
