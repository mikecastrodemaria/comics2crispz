"""crispz-studio - comic: modele de projet BD, layouts de planche, casting.

Couche PUREMENT geometrique et documentaire: aucun import torch / cz_pipeline, donc
importable et testable sans GPU (les tests tournent en <1s). Le moteur (txt2img,
omni, inpaint) est appele par l'appelant -- ce module lui dit QUOI generer, a
QUELLE taille, avec QUELLES references, et recompose la planche apres coup.

Contient:
  - LAYOUTS / PAGE_PRESETS : gabarits de planche (fractions) et formats de page
  - panel_rects / gen_size : geometrie des cases -> pixels, et taille de generation
  - casting : resolution des @Name -> description + refs Omni + LoRA
  - projet : new_project / load_project / save_project / add_chapter / add_page
  - compose_page / export_pdf : assemblage de la planche finale

Principe important (rappel du bug corrige plusieurs fois ici): un FRAGMENT ne recoit
jamais le prompt de la scene. La passe de detail sur un crop passe par detail_prompt(),
qui renvoie une description LOCALE, jamais le texte du panneau. Voir detail_prompt().
"""

import os
import re
import sys
import json
import math
import random

from PIL import Image, ImageDraw, ImageOps

from prompt_variants import expand_variants, has_variants

SCHEMA_VERSION = 1

# Tolerance sur les fractions de layout (un bord a 0.5 doit etre reconnu comme
# interieur, un bord a 1.0 comme exterieur, malgre les flottants).
_EPS = 1e-6

# Alignement des dimensions de generation. 32 et pas 16: le transformer Z-Image
# patchifie par 2 le latent VAE (voir cz_pipeline.round_to_multiple).
GEN_ALIGN = 32


# ----------------------------------------------------------------------------
# Gabarits
# ----------------------------------------------------------------------------
# Une case = (x, y, w, h) en FRACTIONS de la zone utile (page moins les marges).
# L'ordre de la liste = l'ordre de lecture des cases.
LAYOUTS = {
    # 1 case
    "splash":   [(0, 0, 1, 1)],
    # N bandes pleine largeur, empilees
    "2-rows":   [(0, 0, 1, 1 / 2), (0, 1 / 2, 1, 1 / 2)],
    "3-rows":   [(0, 0, 1, 1 / 3), (0, 1 / 3, 1, 1 / 3), (0, 2 / 3, 1, 1 / 3)],
    "4-rows":   [(0, r / 4, 1, 1 / 4) for r in range(4)],
    # N colonnes pleine hauteur
    "2-cols":   [(0, 0, 1 / 2, 1), (1 / 2, 0, 1 / 2, 1)],
    "3-cols":   [(c / 3, 0, 1 / 3, 1) for c in range(3)],
    # grilles regulieres
    "4-grid":   [(c / 2, r / 2, 1 / 2, 1 / 2) for r in range(2) for c in range(2)],
    "6-grid":   [(c / 2, r / 3, 1 / 2, 1 / 3) for r in range(3) for c in range(2)],
    "9-grid":   [(c / 3, r / 3, 1 / 3, 1 / 3) for r in range(3) for c in range(3)],
    "12-grid":  [(c / 3, r / 4, 1 / 3, 1 / 4) for r in range(4) for c in range(3)],   # gaufrier 4x3
    # un bandeau d'ouverture, puis le reste
    "3-hero":   [(0, 0, 1, .4), (0, .4, 1 / 2, .6), (1 / 2, .4, 1 / 2, .6)],
    "4-hero":   [(0, 0, 1, .4), (0, .4, 1 / 3, .6), (1 / 3, .4, 1 / 3, .6),
                 (2 / 3, .4, 1 / 3, .6)],
    "5-hero":   [(0, 0, 1, .45), (0, .45, 1 / 2, .275), (1 / 2, .45, 1 / 2, .275),
                 (0, .725, 1 / 2, .275), (1 / 2, .725, 1 / 2, .275)],
}

# Anciens noms, encore presents dans les project.json et les scripts existants.
# Le vocabulaire d'origine melangeait trois logiques ('2-up' empile mais '2-side'
# juxtapose, '3-strip' empile mais '3-classic' non, '4-wide-top' descriptif): on ne
# pouvait pas deviner '3-rows' a partir de '2-up'. Le schema est desormais regulier
# -- <n>-rows / <n>-cols / <n>-grid / <n>-hero, plus 'splash' (terme BD consacre) --
# et cette table ne sert qu'a lire l'existant. Les noms sont NORMALISES a l'ecriture:
# un project.json ecrit par cette version ne contient que des noms canoniques.
LEGACY_LAYOUTS = {
    "2-up": "2-rows", "3-strip": "3-rows",
    "2-side": "2-cols",
    "3-classic": "3-hero", "4-wide-top": "4-hero",
    # variantes que l'on ecrit naturellement (et que des LLM produisent)
    "3-up": "3-rows", "4-up": "4-rows", "1-up": "splash", "full": "splash",
    "2-row": "2-rows", "3-row": "3-rows", "4-row": "4-rows",
    "2-col": "2-cols", "3-col": "3-cols",
    "2-strip": "2-rows", "4-strip": "4-rows",
}

# Formats de planche courants. dpi sert a l'export (PDF) et a rien d'autre.
PAGE_PRESETS = {
    # formats imprimes traditionnels (300 dpi): marge ~2 cm (236 px), gouttiere
    # 5 mm (59 px) - les valeurs d'usage en impression, modifiables ensuite
    "Franco-Belge 24x32 cm":   {"width": 2835, "height": 3780, "dpi": 300, "margin": 236, "gutter": 59},
    "A4 300dpi":               {"width": 2480, "height": 3508, "dpi": 300, "margin": 236, "gutter": 59},
    "US comic 17x26 cm":       {"width": 1988, "height": 3075, "dpi": 300, "margin": 200, "gutter": 59},
    "Manga 13x18 cm":          {"width": 1535, "height": 2126, "dpi": 300, "margin": 150, "gutter": 47},
    "Graphic novel 17x24 cm":  {"width": 2008, "height": 2835, "dpi": 300, "margin": 200, "gutter": 59},
    "Square album 21x21 cm":   {"width": 2480, "height": 2480, "dpi": 300, "margin": 236, "gutter": 59},
    "Landscape 29.7x21 cm":    {"width": 3508, "height": 2480, "dpi": 300, "margin": 236, "gutter": 59},
    # numerique
    "Web":                     {"width": 1280, "height": 1980, "dpi": 96, "margin": 96, "gutter": 48},
    "Webtoon":                 {"width": 800, "height": 1280, "dpi": 96, "margin": 40, "gutter": 80},
}

# Une ligne d'explication par format, pour le wizard (jamais dans project.json)
PAGE_NOTES = {
    "Franco-Belge 24x32 cm": "hardcover album, colour, 48-64 pages",
    "A4 300dpi": "Franco-Belge A4 21x29.7 cm, print",
    "US comic 17x26 cm": "stapled comic book, 22-32 pages per issue",
    "Manga 13x18 cm": "pocket size, black & white, reads right to left",
    "Graphic novel 17x24 cm": "thicker book, 100+ pages, soft or hard cover",
    "Square album 21x21 cm": "children's picture book",
    "Landscape 29.7x21 cm": "landscape album",
    "Web": "screen only, fastest",
    "Webtoon": "tall pages for a vertical phone scroll",
}

DEFAULT_PAGE = {
    "width": 2480, "height": 3508, "dpi": 300,
    "margin": 96,          # blanc autour de la zone utile (px)
    "gutter": 48,          # gouttiere ENTRE deux cases (px)
    "background": "#ffffff",
    "border": 0,           # cadre noir autour de chaque case (px, 0 = aucun)
    "border_color": "#000000",
}

PANEL_STATUS = ("draft", "locked")

# Role d'une planche dans le LIVRE. L'ordre de publication est trie par rang:
# les 'cover' ouvrent l'album, les 'back' le ferment - meme si des planches
# d'histoire sont ajoutees apres coup. 'title' = page de garde d'un chapitre
# (traitee comme l'histoire pour l'ordre, mais exclue de la numerotation).
# Les anciens project.json sans 'role' sont lus comme 'story'.
PAGE_ROLES = ("cover", "title", "story", "back")
_ROLE_RANK = {"cover": 0, "title": 1, "story": 1, "back": 2}


# Ordre d'affichage: par nombre de cases, puis par famille. Trier alphabetiquement
# melangerait '2-cols' et '2-rows' avec '4-grid' sans logique lisible.
_FAMILY_RANK = {"splash": 0, "rows": 1, "cols": 2, "grid": 3, "hero": 4}


def _layout_rank(name):
    n, _, fam = name.partition("-")
    return (int(n) if n.isdigit() else 1, _FAMILY_RANK.get(fam or name, 9), name)


def layout_names():
    """Noms canoniques, du plus simple au plus dense. Les anciens noms n'y figurent
    PAS: un seul nom par gabarit dans l'UI, la doc et les scripts."""
    return sorted(LAYOUTS, key=_layout_rank)


def canonical_layout(name):
    """Nom canonique d'un gabarit: lui-meme, ou sa traduction depuis un ancien nom.
    None si inconnu. Point d'entree unique du parseur, de l'etat et de l'API."""
    n = str(name or "").strip().lower()
    if n in LAYOUTS:
        return n
    return LEGACY_LAYOUTS.get(n)


def layout_cells(name):
    """Cases d'un gabarit. Accepte les anciens noms. ValueError si inconnu."""
    canon = canonical_layout(name)
    cells = LAYOUTS.get(canon) if canon else None
    if cells is None:
        raise ValueError(f"unknown layout '{name}' (known: {', '.join(layout_names())})")
    return list(cells)


def validate_cells(cells):
    """Verifie qu'un gabarit tient dans [0,1] et que ses cases ne se chevauchent pas.
    Renvoie la liste des problemes (vide = gabarit sain)."""
    problems = []
    for i, cell in enumerate(cells):
        if len(cell) != 4:
            problems.append(f"cell {i}: expected 4 values, got {len(cell)}")
            continue
        x, y, w, h = cell
        if w <= 0 or h <= 0:
            problems.append(f"cell {i}: non-positive size {w}x{h}")
        if x < -_EPS or y < -_EPS or x + w > 1 + _EPS or y + h > 1 + _EPS:
            problems.append(f"cell {i}: out of the unit square ({x},{y},{w},{h})")
    for i in range(len(cells)):
        for j in range(i + 1, len(cells)):
            ax, ay, aw, ah = cells[i]
            bx, by, bw, bh = cells[j]
            ox = min(ax + aw, bx + bw) - max(ax, bx)
            oy = min(ay + ah, by + bh) - max(ay, by)
            if ox > _EPS and oy > _EPS:
                problems.append(f"cells {i} and {j} overlap")
    return problems


# ----------------------------------------------------------------------------
# Geometrie
# ----------------------------------------------------------------------------
def panel_rects(cells, page_w, page_h, margin=0, gutter=0):
    """Fractions -> rectangles pixel (x, y, w, h) sur la planche.

    Chaque case est rentree de gutter/2 sur ses bords INTERIEURS uniquement: deux
    cases voisines sont donc separees d'exactement `gutter`, et les cases de bord
    touchent exactement la marge (pas de demi-gouttiere parasite au bord de page)."""
    cw = page_w - 2 * margin
    ch = page_h - 2 * margin
    if cw <= 0 or ch <= 0:
        raise ValueError(f"margin {margin} too large for a {page_w}x{page_h} page")
    g = gutter / 2.0
    out = []
    for idx, (fx, fy, fw, fh) in enumerate(cells):
        x0 = margin + fx * cw
        y0 = margin + fy * ch
        x1 = margin + (fx + fw) * cw
        y1 = margin + (fy + fh) * ch
        if fx > _EPS:
            x0 += g
        if fy > _EPS:
            y0 += g
        if fx + fw < 1 - _EPS:
            x1 -= g
        if fy + fh < 1 - _EPS:
            y1 -= g
        x0, y0, x1, y1 = int(round(x0)), int(round(y0)), int(round(x1)), int(round(y1))
        if x1 <= x0 or y1 <= y0:
            raise ValueError(f"cell {idx} collapsed: gutter {gutter} / margin {margin} "
                             f"too large for a {page_w}x{page_h} page")
        out.append((x0, y0, x1 - x0, y1 - y0))
    return out


def _align(x, m=GEN_ALIGN):
    return max(m, int(round(float(x) / m) * m))


def gen_size(rect_w, rect_h, target_pixels=1024 * 1024, align=GEN_ALIGN, max_side=2048):
    """Taille de GENERATION d'une case: garde le ratio du rectangle final, vise
    ~target_pixels de surface, aligne sur `align`, plafonne le grand cote.

    On ne genere pas a la taille d'impression (une case A4 300dpi fait 2000+ px de
    haut, hors budget VRAM et hors distribution du modele): on genere a resolution
    de travail au BON RATIO, l'upscale se fait a l'export."""
    if rect_w <= 0 or rect_h <= 0:
        raise ValueError(f"invalid rect {rect_w}x{rect_h}")
    ar = float(rect_w) / float(rect_h)
    h = math.sqrt(float(target_pixels) / ar)
    w = ar * h
    big = max(w, h)
    if big > max_side:
        k = max_side / big
        w, h = w * k, h * k
    return _align(w, align), _align(h, align)


# Au-dela de ce ratio, une case sort de la distribution d'entrainement des modeles
# de diffusion (FLUX.2 Klein annonce 512-1536 px par cote): le rendu s'etire, les
# personnages s'allongent, la composition part. Ce n'est PAS une propriete du
# gabarit seul - elle depend du format de page: '2-cols' est raisonnable sur une
# page paysage et catastrophique sur un portrait 1280x1980 (1:3.5).
MAX_GEN_ASPECT = 2.5



# ----------------------------------------------------------------------------
# Gabarits obliques: des formes pretes pour N cases, en fractions de la ZONE
# UTILE (interieur des marges, u/v 0..1). apply_shape_preset les convertit en
# fractions de page pour la planche courante. La mise en page (layout) reste
# celle de la planche: seules les formes changent.
# ----------------------------------------------------------------------------
SHAPE_PRESETS = {
    "diagonal-2": {                     # deux cases separees par une diagonale
        "label": "Diagonal split (2)",
        "shapes": [{"pts": [[0, 0], [1, 0], [1, 0.38], [0, 0.62]], "z": 0},
                   {"pts": [[0, 0.62], [1, 0.38], [1, 1], [0, 1]], "z": 0}]},
    "slant-3": {                        # bande large + deux cases obliques (page de gauche)
        "label": "Slanted trio (3)",
        "shapes": [{"pts": [[0, 0], [1, 0], [1, 0.42], [0, 0.42]], "z": 0},
                   {"pts": [[0, 0.42], [0.62, 0.42], [0.42, 1], [0, 1]], "z": 0},
                   {"pts": [[0.62, 0.42], [1, 0.42], [1, 1], [0.42, 1]], "z": 0}]},
    "stairs-3": {                       # trois cases en escalier
        "label": "Stairs (3)",
        "shapes": [{"pts": [[0, 0], [1, 0], [1, 0.25], [0, 0.4]], "z": 0},
                   {"pts": [[0, 0.4], [1, 0.25], [1, 0.62], [0, 0.72]], "z": 0},
                   {"pts": [[0, 0.72], [1, 0.62], [1, 1], [0, 1]], "z": 0}]},
    "burst-4": {                        # eclat manga: 4 cases en croix diagonale
        "label": "Manga burst (4)",
        "shapes": [{"pts": [[0, 0], [1, 0], [0.5, 0.5]], "z": 0},
                   {"pts": [[1, 0], [1, 1], [0.5, 0.5]], "z": 0},
                   {"pts": [[1, 1], [0, 1], [0.5, 0.5]], "z": 0},
                   {"pts": [[0, 1], [0, 0], [0.5, 0.5]], "z": 0}]},
    "wide-under-2": {                   # une case pleine page dessous, deux inserts devant
        "label": "Wide under two inserts (3)",
        "shapes": [{"pts": [[0, 0], [1, 0], [1, 1], [0, 1]], "z": 0},
                   {"pts": [[0.05, 0.55], [0.47, 0.55], [0.47, 0.95], [0.05, 0.95]], "z": 1},
                   {"pts": [[0.53, 0.55], [0.95, 0.55], [0.95, 0.95], [0.53, 0.95]], "z": 1}]},
    "inset-2": {                        # un gros plan arrondi pose sur une case pleine page
        "label": "Rounded inset (2)",
        "shapes": [{"pts": [[0, 0], [1, 0], [1, 1], [0, 1]], "z": 0},
                   {"pts": [[0.58, 0.05, 0.4], [0.95, 0.05, 0.4], [0.95, 0.4, 0.4],
                            [0.58, 0.4, 0.4]], "z": 1}]},
    "tilt-4": {                         # quatre cases, gouttieres penchees (action)
        "label": "Tilted grid (4)",
        "shapes": [{"pts": [[0, 0], [0.55, 0], [0.45, 0.5], [0, 0.5]], "z": 0},
                   {"pts": [[0.55, 0], [1, 0], [1, 0.5], [0.45, 0.5]], "z": 0},
                   {"pts": [[0, 0.5], [0.45, 0.5], [0.55, 1], [0, 1]], "z": 0},
                   {"pts": [[0.45, 0.5], [1, 0.5], [1, 1], [0.55, 1]], "z": 0}]},
}


def shape_preset_shapes(name, pg):
    """Formes d'un gabarit oblique converties en fractions de PAGE pour ce
    format (zone utile = interieur des marges)."""
    preset = SHAPE_PRESETS.get(name)
    if preset is None:
        raise ValueError(f"unknown shape preset '{name}' (known: "
                         f"{', '.join(sorted(SHAPE_PRESETS))})")
    W, H = float(pg["width"]), float(pg["height"])
    m = float(pg.get("margin") or 0)
    cw, ch = W - 2 * m, H - 2 * m
    out = []
    for sh in preset["shapes"]:
        pts = [[round((m + u * cw) / W, 4), round((m + v * ch) / H, 4),
                (float(q[2]) if len(q) > 2 else 0.0)] for q in sh["pts"] for u, v in [q[:2]]]
        out.append({"points": pts, "z": int(sh.get("z") or 0)})
    return out

# ----------------------------------------------------------------------------
# Forme d'une case: par defaut le rectangle de sa cellule; optionnellement
# panel['shape'] = {"points": [[fx, fy, r?], ...], "z": 0} en FRACTIONS DE
# PAGE (0..1), r = arrondi du coin (0..1, fraction du demi-cote le plus court).
# La case est generee au ratio de sa boite englobante, puis DECOUPEE par le
# polygone a la composition; z ordonne la superposition (grand = dessus).
# ----------------------------------------------------------------------------
def _round_corners(pts, steps=10):
    """[(x, y, r)] -> polygone dense (px): chaque coin de rayon r > 0 est
    remplace par une courbe de Bezier quadratique tangente aux deux cotes."""
    n = len(pts)
    if n < 3:
        return [(x, y) for x, y, *_ in pts]
    out = []
    for i in range(n):
        x, y = pts[i][0], pts[i][1]
        r = float(pts[i][2]) if len(pts[i]) > 2 else 0.0
        if r <= 0.001:
            out.append((x, y))
            continue
        ax, ay = pts[i - 1][0], pts[i - 1][1]
        bx, by = pts[(i + 1) % n][0], pts[(i + 1) % n][1]
        la = math.hypot(ax - x, ay - y) or 1.0
        lb = math.hypot(bx - x, by - y) or 1.0
        d = min(1.0, max(0.0, r)) * 0.5 * min(la, lb)
        p0 = (x + (ax - x) / la * d, y + (ay - y) / la * d)
        p2 = (x + (bx - x) / lb * d, y + (by - y) / lb * d)
        for k in range(steps + 1):
            t = k / steps
            out.append(((1 - t) ** 2 * p0[0] + 2 * (1 - t) * t * x + t * t * p2[0],
                        (1 - t) ** 2 * p0[1] + 2 * (1 - t) * t * y + t * t * p2[1]))
    return out


def _inset_polygon(poly, d):
    """Polygone rentre de d px vers l'interieur (chaque cote decale le long
    de sa normale, sommets = intersections des cotes decales). Sert a
    reserver la demi-gouttiere entre deux cases obliques voisines, comme
    panel_rects le fait pour les rectangles."""
    n = len(poly)
    if n < 3 or d <= 0:
        return list(poly)
    area = 0.0
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        area += x1 * y2 - x2 * y1
    sign = -1.0 if area > 0 else 1.0          # sens de parcours -> normale interieure
    lines = []
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        dx, dy = x2 - x1, y2 - y1
        L = math.hypot(dx, dy)
        if L < 1e-9:
            lines.append(None)
            continue
        nx, ny = sign * dy / L, -sign * dx / L
        lines.append((x1 + nx * d, y1 + ny * d, dx, dy))
    out = []
    for i in range(n):
        a = lines[i - 1]
        b = lines[i]
        if a is None or b is None:
            out.append(tuple(poly[i]))
            continue
        ax, ay, adx, ady = a
        bx, by, bdx, bdy = b
        den = adx * bdy - ady * bdx
        if abs(den) < 1e-9:                    # cotes paralleles (arrondis denses)
            out.append((bx, by))
            continue
        t = ((bx - ax) * bdy - (by - ay) * bdx) / den
        out.append((ax + adx * t, ay + ady * t))
    return out


def shape_points(shape, pg):
    """panel['shape'] -> [(x, y, r)] en px de page, ou None si pas de forme."""
    pts = (shape or {}).get("points") or []
    if len(pts) < 3:
        return None
    out = []
    for p_ in pts:
        fx, fy = float(p_[0]), float(p_[1])
        r = float(p_[2]) if len(p_) > 2 and p_[2] is not None else 0.0
        out.append((max(0.0, min(1.0, fx)) * pg["width"],
                    max(0.0, min(1.0, fy)) * pg["height"], max(0.0, min(1.0, r))))
    return out


# Une case AJOUTEE au-dela des cellules du gabarit ('case libre'): pas de
# cellule, donc une forme obligatoire - par defaut un rectangle centre, pose
# par-dessus (z 1). Un papillon qui traverse deux cases, un insert, un
# element decoratif: c'est une case libre, souvent 'frameless' (sans cadre ni
# fond, seul son sujet detoure est dessine).
# frameless panels: the subject alone on a plain ground (see resolve_panel)
FRAMELESS_PROMPT = ("isolated on a plain pure white background, the subject only, "
                    "centered, no scenery, no setting, no ground, no other elements")
FRAMELESS_NEGATIVE = "background, scenery, landscape, setting, environment, frame, border"
FREE_PANEL_DEFAULT = {"points": [[0.3, 0.35, 0], [0.7, 0.35, 0], [0.7, 0.65, 0], [0.3, 0.65, 0]],
                      "z": 1}


MAX_PANEL_INSET = 0.15
MAX_FRAMING_ZOOM = 3.0


def frame_image(img, w, h, framing=None, zoom_extra=1.0):
    """Cadrage du dessin dans son cadre (masque de decoupe + image de fond):
    framing = {'zoom': 1..3, 'dx': -1..1, 'dy': -1..1}. Le dessin couvre le
    cadre (ImageOps.fit) a zoom x, puis glisse de dx*w / dy*h pixels sans
    jamais laisser de vide (borne au debattement). zoom_extra multiplie le
    zoom (hors-cadre). Renvoie (vue w*h, dessin agrandi, origine de la vue
    dans le dessin agrandi)."""
    from PIL import ImageOps, Image
    fr = framing or {}
    try:
        z = float(fr.get("zoom") or 1.0)
    except (TypeError, ValueError):
        z = 1.0
    z = max(1.0, min(MAX_FRAMING_ZOOM, z)) * max(1.0, float(zoom_extra or 1.0))
    def _f(k):
        try:
            return max(-1.0, min(1.0, float(fr.get(k) or 0.0)))
        except (TypeError, ValueError):
            return 0.0
    dx, dy = _f("dx"), _f("dy")
    zw, zh = max(w, int(round(w * z))), max(h, int(round(h * z)))
    big = ImageOps.fit(img, (zw, zh), Image.LANCZOS)
    ox = max(0, min(zw - w, int(round((zw - w) / 2.0 - dx * w))))
    oy = max(0, min(zh - h, int(round((zh - h) / 2.0 - dy * h))))
    return big.crop((ox, oy, ox + w, oy + h)), big, (ox, oy)


def panel_inset_px(panel, pg):
    """Marge interne propre a la case (panel['inset'], fraction de la largeur
    de page, 0-0.15) en pixels: le cadre rentre d'autant tout autour, en plus
    de la demi-gouttiere commune."""
    try:
        f = float((panel or {}).get("inset") or 0)
    except (TypeError, ValueError):
        f = 0.0
    f = max(0.0, min(MAX_PANEL_INSET, f))
    return f * float(pg["width"]) if f > 0 else 0.0


def page_geometry(project, page, pg=None, inset=True):
    """Geometrie de chaque case: [{'rect': (x, y, w, h), 'poly': [(x, y)...]|None,
    'z': int, 'index': i}]. rect = cellule du gabarit, ou boite englobante du
    polygone quand la case a une forme. Les cases libres (au-dela des
    cellules) ont toujours une forme (FREE_PANEL_DEFAULT a defaut).
    inset=False ignore la marge interne des cases (rect brut de la cellule,
    point de depart de l'editeur de forme)."""
    pg = pg or page_size(project.get("page"))
    cells = layout_cells(page["layout"])
    base = panel_rects(cells, pg["width"], pg["height"], pg["margin"], pg["gutter"])
    panels = page.get("panels") or []
    out = []
    for i in range(max(len(base), len(panels))):
        panel = panels[i] if i < len(panels) else None
        ipx = panel_inset_px(panel, pg) if inset else 0.0
        if i < len(base):
            rect = base[i]
            if ipx:
                x, y, w, h = rect
                d = int(round(min(ipx, (min(w, h) - 2) / 2.0)))
                rect = (x + d, y + d, max(1, w - 2 * d), max(1, h - 2 * d))
            shape = (panel or {}).get("shape") or None
        else:
            rect = None
            shape = (panel or {}).get("shape") or FREE_PANEL_DEFAULT
        poly, z = None, 0
        pts = shape_points(shape, pg) if shape else None
        if pts:
            poly = _round_corners(pts)
            # demi-gouttiere reservee tout autour, comme pour les cellules,
            # plus la marge interne propre a la case
            poly = _inset_polygon(poly, float(pg.get("gutter") or 0) / 2.0 + ipx)
            xs = [q[0] for q in poly]
            ys = [q[1] for q in poly]
            x0, y0 = int(math.floor(min(xs))), int(math.floor(min(ys)))
            rect = (x0, y0, max(1, int(math.ceil(max(xs)) - x0)),
                    max(1, int(math.ceil(max(ys)) - y0)))
            try:
                z = int(shape.get("z") or 0)
            except (TypeError, ValueError):
                z = 0
        if rect is None:                      # case libre sans forme lisible
            rect = base[0] if base else (0, 0, pg["width"], pg["height"])
        out.append({"rect": rect, "poly": poly, "z": z, "index": i})
    return out


def page_rects(project, page, pg=None, inset=True):
    """Rectangles (boites) des cases, formes comprises - remplace panel_rects
    partout ou l'on a le projet sous la main."""
    return [g["rect"] for g in page_geometry(project, page, pg, inset=inset)]


def cell_shape(project, page, index):
    """La forme 'rectangle' d'une cellule en fractions de page: point de depart
    de l'editeur de coins (4 coins, pas d'arrondi)."""
    pg = page_size(project.get("page"))
    x, y, w, h = page_rects(project, page, pg, inset=False)[index]
    W, H = float(pg["width"]), float(pg["height"])
    return {"points": [[x / W, y / H, 0], [(x + w) / W, y / H, 0],
                       [(x + w) / W, (y + h) / H, 0], [x / W, (y + h) / H, 0]], "z": 0}


def extreme_cells(layout, page, max_aspect=MAX_GEN_ASPECT, target_pixels=1024 * 1024):
    """Cases d'un gabarit dont le ratio de GENERATION depasse `max_aspect`, pour ce
    format de page. Renvoie [(index, w, h, ratio)], vide si tout va bien.

    Sert a prevenir a la COMPOSITION du livre plutot qu'a la decouverte du rendu."""
    pg = page_size(page)
    cells = layout_cells(layout)
    rects = panel_rects(cells, pg["width"], pg["height"], pg["margin"], pg["gutter"])
    out = []
    for i, r in enumerate(rects):
        w, h = gen_size(r[2], r[3], target_pixels=target_pixels)
        ar = max(w / h, h / w)
        if ar > max_aspect:
            out.append((i, w, h, ar))
    return out


def layout_warning(layout, page, max_aspect=MAX_GEN_ASPECT):
    """Message (str) si ce gabarit produit des cases hors plage sur ce format de
    page, sinon None."""
    bad = extreme_cells(layout, page, max_aspect=max_aspect)
    if not bad:
        return None
    worst = max(bad, key=lambda b: b[3])
    return (f"layout '{layout}' on this page format generates {len(bad)} cell(s) "
            f"outside the model's usable aspect range - worst {worst[1]}x{worst[2]} "
            f"(1:{worst[3]:.2f}, limit 1:{max_aspect:g}). Expect stretched figures; "
            f"prefer a rows/grid layout, or a wider page format.")


def page_size(preset_or_dict):
    """Resout un format de page: nom de PAGE_PRESETS ou dict deja complet."""
    if isinstance(preset_or_dict, str):
        p = PAGE_PRESETS.get(preset_or_dict)
        if p is None:
            raise ValueError(f"unknown page preset '{preset_or_dict}' "
                             f"(known: {', '.join(sorted(PAGE_PRESETS))})")
        preset_or_dict = p
    page = dict(DEFAULT_PAGE)
    page.update(preset_or_dict or {})
    return page


# ----------------------------------------------------------------------------
# Casting: @Name -> description + references Omni + LoRA
# ----------------------------------------------------------------------------
# @@ = un @ litteral. @Name = une entree de casting.
_AT = re.compile(r"@@|@([A-Za-z0-9_\-]+)")


def new_character(desc, refs=None, lora=None, negative="", kind="character"):
    """Fiche de casting. `lora` = 'fichier.safetensors:0.85' ou une liste.
    `kind` = 'character' (defaut) ou 'setting' (decor/lieu): les deux se
    substituent pareil dans les prompts, mais un decor n'est JAMAIS choisi par
    detail_prompt() comme sujet d'une passe de detail (un crop de visage refine
    avec 'a ruined castle' derive vers le chateau). Les fiches d'anciens
    project.json sans 'kind' sont lues comme 'character'."""
    if kind not in ("character", "setting"):
        raise ValueError(f"kind must be 'character' or 'setting', got {kind!r}")
    loras = [lora] if isinstance(lora, str) else list(lora or [])
    return {"desc": (desc or "").strip(), "refs": list(refs or []),
            "loras": [l for l in loras if l], "negative": (negative or "").strip(),
            "kind": kind}


def _casting_lookup(casting, name):
    """(cle canonique, fiche) pour un @Name: recherche exacte puis insensible a la
    casse (le scenariste tape @hero ou @Hero). (None, None) si absent. On renvoie la
    CLE et pas seulement la fiche: c'est elle qui sert a dedupliquer, sinon @hero et
    @Hero comptent comme deux personnages differents."""
    if name in casting:
        return name, casting[name]
    low = name.lower()
    for key, val in casting.items():
        if key.lower() == low:
            return key, val
    return None, None


def _casting_get(casting, name):
    """Fiche d'un @Name (voir _casting_lookup), ou None."""
    return _casting_lookup(casting, name)[1]


def resolve_casting(text, casting, max_refs=None):
    """Remplace les @Name par leur description et collecte refs / LoRA / negatifs.

    Renvoie un dict:
      prompt   : texte avec les @Name substitues (@@ -> @)
      refs     : chemins de reference, dans l'ordre d'apparition, dedupliques
      loras    : specs LoRA 'nom[:poids]', dedupliquees par fichier (1er poids gagne)
      negative : negatifs cumules des personnages cites
      used     : noms de casting effectivement resolus
      unknown  : @Name absents du casting (le nom nu reste dans le prompt)

    Un @Name inconnu n'est PAS laisse tel quel dans le prompt: '@Superhero' partirait
    tel quel dans l'encodeur de texte. On garde le nom nu et on remonte l'oubli."""
    casting = casting or {}
    refs, loras, negs, used, unknown = [], [], [], [], []
    seen_lora_files = set()

    def _sub(m):
        if m.group(0) == "@@":
            return "@"
        name = m.group(1)
        key, char = _casting_lookup(casting, name)
        if not char:
            if name not in unknown:
                unknown.append(name)
            return name
        if key not in used:
            used.append(key)
        for r in char.get("refs") or []:
            if r not in refs:
                refs.append(r)
        for spec in char.get("loras") or []:
            fname = str(spec).split(":", 1)[0].strip().lower()
            if fname and fname not in seen_lora_files:
                seen_lora_files.add(fname)
                loras.append(spec)
        neg = (char.get("negative") or "").strip()
        if neg and neg not in negs:
            negs.append(neg)
        return (char.get("desc") or "").strip() or name

    prompt = _AT.sub(_sub, text or "")
    # La substitution laisse parfois des doubles espaces / virgules orphelines.
    prompt = re.sub(r"\s{2,}", " ", prompt).strip()
    prompt = re.sub(r"\s+,", ",", prompt).strip(" ,")
    if max_refs is not None:
        refs = refs[:int(max_refs)]
    return {"prompt": prompt, "refs": refs, "loras": loras,
            "negative": ", ".join(negs), "used": used, "unknown": unknown}


# ----------------------------------------------------------------------------
# Modele de projet
# ----------------------------------------------------------------------------
def new_project(name, description="", page=None, style=None, casting=None):
    return {
        "schema": SCHEMA_VERSION,
        "name": name or "Untitled",
        "description": description or "",
        "page": page_size(page or DEFAULT_PAGE),
        "style": {"prompt_suffix": "", "negative": "", "loras": [], "mood": "",
                  **(style or {})},
        "casting": dict(casting or {}),
        "chapters": [],
    }


def _next_id(existing, prefix, width=2):
    n = 1
    taken = {e.get("id") for e in existing}
    while f"{prefix}{n:0{width}d}" in taken:
        n += 1
    return f"{prefix}{n:0{width}d}"


def add_chapter(project, name, synopsis="", mood=""):
    """`mood` = ambiance visuelle DU CHAPITRE (palette, lumiere, meteo...),
    qui remplace le mood global du style (style['mood']) pour ses planches.
    Vide = le mood global s'applique."""
    chapter = {"id": _next_id(project["chapters"], "ch"), "name": name or "Chapter",
               "synopsis": synopsis or "", "pages": [], "mood": (mood or "").strip()}
    project["chapters"].append(chapter)
    return chapter


def chapter_of_page(project, page):
    """Le chapitre qui contient cette planche (None si aucune). `page` =
    le dict de la planche (identite d'objet: les ids de planche p01, p02...
    se repetent d'un chapitre a l'autre) ou son id quand il est unique."""
    chapters = project.get("chapters") or []
    if isinstance(page, dict):
        for ch in chapters:
            if any(pg is page for pg in ch.get("pages") or []):
                return ch
        page = page.get("id")
    hits = [ch for ch in chapters
            if any(pg.get("id") == page for pg in ch.get("pages") or [])]
    return hits[0] if len(hits) == 1 else None


def effective_mood(project, page):
    """Mood applique a une planche: celui du chapitre s'il est renseigne,
    sinon le mood global du style (style['mood']), sinon rien."""
    ch = chapter_of_page(project, page) if page else None
    mood = (ch or {}).get("mood") or ""
    if not str(mood).strip():
        mood = (project.get("style") or {}).get("mood") or ""
    return str(mood).strip()


def new_panel(pid, text=""):
    return {"id": pid, "text": text or "", "seed": -1, "status": "draft",
            "image": None, "refs": [], "loras": [], "notes": ""}


def add_page(project, chapter_id, layout="4-grid", texts=None, role="story"):
    """Ajoute une planche a un chapitre. Cree autant de panneaux que le gabarit a
    de cases; `texts` (optionnel) pre-remplit les textes dans l'ordre de lecture.
    `role` (PAGE_ROLES) place la planche dans le livre: cover en tete, back en
    queue, title/story dans l'ordre du document.

    Plus de textes que de cases = ERREUR, pas une troncature silencieuse: le
    decoupage d'un scenariste ne doit jamais disparaitre sans un mot. L'appelant
    choisit un gabarit plus grand ou coupe la planche en deux."""
    if role not in PAGE_ROLES:
        raise ValueError(f"role must be one of {PAGE_ROLES}, got {role!r}")
    chapter = find_chapter(project, chapter_id)
    cells = layout_cells(layout)
    layout = canonical_layout(layout)        # jamais d'ancien nom dans le fichier
    if texts and len(texts) > len(cells):
        raise ValueError(
            f"{len(texts)} texts for layout '{layout}' ({len(cells)} cells): "
            f"pick a larger layout or split the page - texts are never dropped")
    page = {"id": _next_id(chapter["pages"], "p"), "layout": layout,
            "role": role, "panels": []}
    for i in range(len(cells)):
        txt = texts[i] if texts and i < len(texts) else ""
        page["panels"].append(new_panel(f"pn{i + 1}", txt))
    chapter["pages"].append(page)
    return page


def set_layout(project, chapter_id, page_id, layout):
    """Change le gabarit d'une planche en gardant le travail deja fait: les panneaux
    existants sont conserves dans l'ordre, les cases en trop sont ajoutees vides.

    Renvoie (page, removed): en reduisant, les panneaux excedentaires sont RETIRES
    de la planche mais RENDUS a l'appelant (texte, seed, image comprises) - a lui
    de les re-injecter ailleurs, de les proposer a l'utilisateur ou de les jeter
    en connaissance de cause. Rien n'est detruit silencieusement."""
    page = find_page(project, chapter_id, page_id)
    n = len(layout_cells(layout))
    layout = canonical_layout(layout)        # jamais d'ancien nom dans le fichier
    panels = page["panels"]
    while len(panels) < n:
        panels.append(new_panel(f"pn{len(panels) + 1}"))
    removed = []
    if len(panels) > n:
        # les cases LIBRES (forme propre, au-dela des cellules) survivent au
        # changement de gabarit; les cases de cellule en trop sont rendues
        keep = [pn for pn in panels[n:] if pn.get("shape")]
        removed = [pn for pn in panels[n:] if not pn.get("shape")]
        del panels[n:]
        panels.extend(keep)
    page["layout"] = layout
    return page, removed


def find_chapter(project, chapter_id):
    for c in project["chapters"]:
        if c["id"] == chapter_id:
            return c
    raise KeyError(f"chapter '{chapter_id}' not found")


def find_page(project, chapter_id, page_id):
    for p in find_chapter(project, chapter_id)["pages"]:
        if p["id"] == page_id:
            return p
    raise KeyError(f"page '{page_id}' not found in chapter '{chapter_id}'")


def find_panel(project, chapter_id, page_id, panel_id):
    for pn in find_page(project, chapter_id, page_id)["panels"]:
        if pn["id"] == panel_id:
            return pn
    raise KeyError(f"panel '{panel_id}' not found in {chapter_id}/{page_id}")


def iter_panels(project):
    """(chapter, page, panel, index_de_case) sur tout le projet, dans l'ordre."""
    for chapter in project["chapters"]:
        for page in chapter["pages"]:
            for i, panel in enumerate(page["panels"]):
                yield chapter, page, panel, i


def panel_path(project_dir, chapter_id, page_id, panel_id, ext="png"):
    return os.path.join(project_dir, "panels", chapter_id, page_id, f"{panel_id}.{ext}")


def page_path(project_dir, chapter_id, page_id, ext="png"):
    return os.path.join(project_dir, "pages", chapter_id, f"{page_id}.{ext}")


# ----------------------------------------------------------------------------
# Variantes {a|b|c} (prompt_variants, syntaxe partagee par toute la famille)
# ----------------------------------------------------------------------------
def _seed_of(panel):
    """Seed stockee du panneau; None (script sans seed=) ou invalide -> -1."""
    try:
        return int(panel.get("seed") if panel.get("seed") is not None else -1)
    except (TypeError, ValueError):
        return -1


def _expand_text(text, seed):
    """Developpe les groupes {a|b|c} d'UN champ avec son propre random.Random(seed):
    meme seed + meme texte = meme choix, quel que soit l'appelant (rendu du
    panneau, storyboard, variation, passe de detail). Un texte sans groupe est
    rendu tel quel, sans aucun tirage."""
    if not text or not has_variants(text):
        return text
    out = expand_variants(text, random.Random(int(seed)) if int(seed) >= 0
                          else random.Random())
    print(f"[Variants] {text} -> {out}", file=sys.stderr, flush=True)
    return out


def _panel_variant_texts(project, page, panel):
    """Tous les textes qui composent le prompt de ce panneau, bruts: texte de la
    case, style, ambiance, et description / negatif des fiches citees."""
    casting = project.get("casting") or {}
    style = project.get("style") or {}
    texts = [panel.get("text") or "", style.get("prompt_suffix") or "",
             style.get("element_suffix") or "", style.get("negative") or "",
             effective_mood(project, page) or ""]
    for name in resolve_casting(panel.get("text") or "", casting)["used"]:
        char = casting.get(name) or {}
        texts += [char.get("desc") or "", char.get("negative") or ""]
    return texts


def panel_seed(project, page, panel):
    """Seed de rendu du panneau. Un panneau dont un texte utilise {a|b|c} et dont la
    seed vaut -1 recoit une seed CONCRETE, ecrite dans panel['seed'] (l'appelant
    sauvegarde le projet comme d'habitude): les options tirees doivent survivre a
    un nouveau rendu, a une variation, au storyboard et a la passe de detail. Sans
    groupe, rien ne change: -1 reste -1 (le moteur tire la seed, comme avant)."""
    seed = _seed_of(panel)
    if seed < 0 and any(has_variants(t)
                        for t in _panel_variant_texts(project, page, panel)):
        seed = random.randint(0, 2**31 - 1)
        panel["seed"] = seed
    return seed


def _expanded_casting(casting, seed):
    """Copie du casting dont desc / negatif ont leurs groupes developpes (seed)."""
    out = {}
    for name, char in (casting or {}).items():
        c = dict(char)
        for key in ("desc", "negative"):
            if c.get(key):
                c[key] = _expand_text(c[key], seed)
        out[name] = c
    return out


# ----------------------------------------------------------------------------
# Ce qu'il faut envoyer au moteur pour UNE case
# ----------------------------------------------------------------------------
def resolve_panel(project, page, panel, index=None, target_pixels=1024 * 1024):
    """Tout ce dont l'appelant a besoin pour generer ce panneau: prompt resolu,
    negatif, refs Omni, LoRA, et la taille de generation au ratio de la case.

    Le style du projet est applique en SUFFIXE (apres le texte du panneau) et ses
    LoRA passent en dernier: une LoRA de personnage prime sur la LoRA de style si
    les deux designent le meme fichier."""
    if index is None:
        index = page["panels"].index(panel)
    pg = page_size(project.get("page"))
    rects = page_rects(project, page, pg)
    if index >= len(rects):
        raise ValueError(f"panel {panel['id']} has no cell in layout '{page['layout']}'")
    rw, rh = rects[index][2], rects[index][3]

    # Variantes {a|b|c}: developpees AVANT la substitution des @Name, avec la seed
    # du panneau (fixee et memorisee si besoin). '{@Lea|@Sam}' ne cite donc qu'UN
    # personnage: seules ses refs, LoRA et negatifs partent au moteur, et la
    # detection de visages ne voit que lui.
    seed = panel_seed(project, page, panel)
    res = resolve_casting(_expand_text(panel.get("text", ""), seed),
                          _expanded_casting(project.get("casting"), seed))
    style = dict(project.get("style") or {})
    for key in ("prompt_suffix", "element_suffix", "negative"):
        if style.get(key):
            style[key] = _expand_text(style[key], seed)
    # ordre: texte de la case (casting resolu), style du livre, mood
    # (chapitre > global) - le mood est une ambiance, jamais un sujet
    if panel.get("frameless"):
        # an isolated element (butterflies, a prop, a SFX) cut out of a
        # plain ground. The book's style suffix and mood describe a SCENE
        # ("huge flowers growing out of ruins, cold night") and would fill
        # the ground again, so they are dropped: the panel text, the
        # isolation clause, the style's rendering words for elements
        # (element_suffix, e.g. "black and white pen ink lines"), the
        # LoRAs and the negative remain
        parts = [res["prompt"], FRAMELESS_PROMPT,
                 (style.get("element_suffix") or "").strip()]
        negs = [res["negative"], (style.get("negative") or "").strip(),
                FRAMELESS_NEGATIVE]
    else:
        parts = [res["prompt"], (style.get("prompt_suffix") or "").strip(),
                 _expand_text(effective_mood(project, page), seed)]
        negs = [res["negative"], (style.get("negative") or "").strip()]
    prompt = ", ".join(p for p in parts if p)

    loras = list(res["loras"]) + list(panel.get("loras") or [])
    seen = set()
    merged = []
    for spec in loras + list(style.get("loras") or []):
        key = str(spec).split(":", 1)[0].strip().lower()
        if key and key not in seen:
            seen.add(key)
            merged.append(spec)

    refs = list(res["refs"])
    for r in panel.get("refs") or []:
        if r not in refs:
            refs.append(r)

    gw, gh = gen_size(rw, rh, target_pixels=target_pixels)
    return {"prompt": prompt,
            "negative": ", ".join(n for n in negs if n),
            "refs": refs, "loras": merged,
            "width": gw, "height": gh,
            "rect": rects[index],
            # .get(k, default) rend None quand la clef EXISTE a None -- ce que
            # produit le parseur de script pour une case sans seed=. int(None)
            # plantait la resolution entiere (cf. _seed_of).
            "seed": seed,
            "unknown": res["unknown"]}


def detail_prompt(project, panel, subject=None):
    """Prompt LOCAL pour une passe de detail (visage / main) sur un CROP du panneau.

    Ne renvoie JAMAIS le texte de scene: envoyer le prompt global sur un fragment
    fait deriver le crop vers la scene entiere (bug corrige quatre fois dans ce
    repo -- voir l'historique du detailer). On renvoie la description du personnage
    cite en premier, ou `subject` si l'appelant sait mieux, ou une chaine vide -- un
    prompt vide est un resultat VALIDE et sur, pas un cas d'echec."""
    if subject:
        return subject.strip()
    # texte DEVELOPPE (meme seed que le rendu): dans '{@Lea|@Sam}' le sujet est
    # le personnage reellement tire, pas le premier cite
    text = _expand_text(panel.get("text") or "", _seed_of(panel))
    m = _AT.search(text)
    while m:
        if m.group(0) != "@@":
            char = _casting_get(project.get("casting") or {}, m.group(1))
            # kind 'setting' saute: 'wide shot of @Castle, @Hero on the ramparts'
            # doit detailler Hero, pas renvoyer le chateau comme sujet de visage.
            if char and char.get("kind", "character") == "character":
                # Meme option {a|b|c} que le rendu du panneau (meme seed, meme champ).
                return (_expand_text(char.get("desc") or "", _seed_of(panel)) or "").strip()
        m = _AT.search(text, m.end())
    return ""


# ----------------------------------------------------------------------------
# Composition de la planche
# ----------------------------------------------------------------------------
def _placeholder_font(px):
    """Police du label de placeholder, proportionnelle a la case. La bitmap PIL
    par defaut fait ~10 px: invisible sur une planche de 2048 px de large."""
    from PIL import ImageFont
    for name in ("arial.ttf", "segoeui.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, px)
        except Exception:
            continue
    return ImageFont.load_default()


def _placeholder(size, label, background="#ffffff"):
    img = Image.new("RGB", size, background)
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, size[0] - 1, size[1] - 1], outline="#b0b0b0", width=max(2, size[0] // 200))
    d.line([0, 0, size[0] - 1, size[1] - 1], fill="#e0e0e0", width=max(1, size[0] // 300))
    d.line([0, size[1] - 1, size[0] - 1, 0], fill="#e0e0e0", width=max(1, size[0] // 300))
    d.text((size[0] // 2, size[1] // 2), label, fill="#808080", anchor="mm",
           font=_placeholder_font(max(14, min(size) // 10)))
    return img


def compose_page(project, page, images=None, fit="cover", placeholders=True):
    """Assemble une planche PIL a partir des images de ses panneaux.

    images : dict panel_id -> PIL.Image (prioritaire), sinon on charge panel['image'].
    fit    : 'cover' = remplit la case et recadre au centre (defaut, sans bande vide);
             'contain' = image entiere, fond visible autour.
    placeholders : dessine une case barree numerotee pour les panneaux non rendus."""
    pg = page_size(project.get("page"))
    geom = page_geometry(project, page, pg)
    sheet = Image.new("RGB", (pg["width"], pg["height"]), pg["background"])
    draw = ImageDraw.Draw(sheet)
    border = int(pg.get("border") or 0)
    gutter = int(pg.get("gutter") or 0)

    # ordre de superposition: z croissant, puis ordre de lecture
    breakouts = []              # (panel, geometry, image) a poser HORS cadre a la fin
    for g in sorted(geom, key=lambda g: (g["z"], g["index"])):
        i, rect, poly = g["index"], g["rect"], g["poly"]
        if i >= len(page["panels"]):
            break
        panel = page["panels"][i]
        x, y, w, h = rect
        bo = panel.get("breakout") or {}
        zoom = 1.0
        if panel.get("frameless"):
            # sans cadre ni fond: seul le sujet detoure existe sur la planche
            img = None
            if panel.get("image") and os.path.isfile(panel["image"]):
                with Image.open(panel["image"]) as im_:
                    _, big, (ox, oy) = frame_image(im_.convert("RGB"), w, h,
                                                   panel.get("framing"))
                breakouts.append((panel, g, big, (x - ox, y - oy)))
            continue
        if bo.get("enabled"):
            try:
                zoom = max(1.0, min(1.6, float(bo.get("zoom") or 1.0)))
            except (TypeError, ValueError):
                zoom = 1.0
        img = (images or {}).get(panel["id"])
        if img is None and panel.get("image") and os.path.isfile(panel["image"]):
            img = Image.open(panel["image"])
        if img is None:
            if not placeholders:
                continue
            img = _placeholder((w, h), f"{page['id']}.{panel['id']}", pg["background"])
        else:
            img = img.convert("RGB")
            if fit == "contain":
                canvas = Image.new("RGB", (w, h), pg["background"])
                scaled = ImageOps.contain(img, (w, h), Image.LANCZOS)
                canvas.paste(scaled, ((w - scaled.width) // 2, (h - scaled.height) // 2))
                img = canvas
            else:
                # cadrage: le dessin couvre le cadre (zoom, glissement),
                # le cadre en montre une fenetre; hors cadre, le sujet
                # detoure du dessin agrandi depasse au meme cadrage
                img, big, (ox, oy) = frame_image(img, w, h, panel.get("framing"), zoom)
                if bo.get("enabled"):
                    breakouts.append((panel, g, big, (x - ox, y - oy)))
        if poly is None:
            sheet.paste(img, (x, y))
            if border > 0:
                draw.rectangle([x, y, x + w - 1, y + h - 1],
                               outline=pg.get("border_color", "#000000"), width=border)
            continue
        # case a forme: masque polygonal, halo de gouttiere (fond de page) pour
        # se detacher d'une case du dessous, puis contour le long du polygone
        mask = Image.new("L", (pg["width"], pg["height"]), 0)
        ImageDraw.Draw(mask).polygon(poly, fill=255)
        layer = Image.new("RGB", (pg["width"], pg["height"]), pg["background"])
        layer.paste(img, (x, y))
        closed = poly + [poly[0]]
        if border > 0:
            # cadre = anneau d'epaisseur constante entre la forme et son
            # retrait de `border` px (un trait large ferait des coins en
            # biseau aux angles aigus); dessine SUR le calque puis decoupe
            # par le masque: toujours a l'interieur, jamais sur une voisine
            ring = Image.new("L", (pg["width"], pg["height"]), 0)
            rd = ImageDraw.Draw(ring)
            rd.polygon(poly, fill=255)
            inner = _inset_polygon(poly, border)
            if len(inner) >= 3:
                rd.polygon(inner, fill=0)
            layer.paste(Image.new("RGB", layer.size, pg.get("border_color", "#000000")),
                        (0, 0), ring)
        if gutter > 0 and g["z"] > 0:
            # insert pose PAR-DESSUS: un halo de fond le detache de la case
            # du dessous (les voisines de meme niveau ont deja leur demi-
            # gouttiere par le retrait du polygone)
            draw.line(closed, fill=pg["background"], width=2 * gutter, joint="curve")
        sheet.paste(layer, (0, 0), mask)
    # ---- sujets hors cadre: le detourage (RGBA, taille du dessin) est pose
    # par-dessus TOUTES les cases, sans decoupe, cadre au meme zoom que le
    # dessin; un lisere optionnel (px) le detache des voisines
    for panel, g, fitted, pos in breakouts:
        cp = (panel.get("breakout") or {}).get("cutout")
        if not (cp and os.path.isfile(cp)):
            continue
        try:
            with Image.open(cp) as m:
                m = m.convert("RGBA")
                m = ImageOps.fit(m, fitted.size, Image.LANCZOS)
        except Exception:
            continue
        alpha = m.split()[3]
        try:
            outline = int((panel.get("breakout") or {}).get("outline") or 0)
        except (TypeError, ValueError):
            outline = 0
        if outline > 0:
            from PIL import ImageFilter
            halo = alpha.filter(ImageFilter.MaxFilter(outline * 2 + 1))
            sheet.paste(Image.new("RGB", m.size, pg["background"]), pos, halo)
        sheet.paste(m.convert("RGB"), pos, alpha)
    return sheet


def export_pdf(images, path, dpi=300):
    """Multi-page PDF a partir d'une liste d'images de planches (ordre = pagination)."""
    imgs = [im.convert("RGB") for im in images if im is not None]
    if not imgs:
        raise ValueError("export_pdf: no page to export")
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    imgs[0].save(path, "PDF", resolution=float(dpi), save_all=True,
                 append_images=imgs[1:])
    return path


# ----------------------------------------------------------------------------
# Persistance (project.json)
# ----------------------------------------------------------------------------
def project_json_path(project_dir):
    return os.path.join(project_dir, "project.json")


def save_project(project, project_dir):
    """Ecriture ATOMIQUE (tmp + os.replace): un crash en cours d'ecriture ne laisse
    jamais un project.json tronque -- c'est le seul endroit ou vit le scenario."""
    os.makedirs(project_dir, exist_ok=True)
    dst = project_json_path(project_dir)
    tmp = dst + f".{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(project, f, indent=2, ensure_ascii=False)
    # Windows refuse os.replace() sur un fichier qu'un AUTRE lecteur tient
    # ouvert (PermissionError WinError 5): un sondage UI qui relit
    # project.json pendant qu'un batch le sauve suffit. La fenetre dure des
    # millisecondes -> on reessaie brievement au lieu d'echouer.
    import time
    for attempt in range(40):
        try:
            os.replace(tmp, dst)
            return dst
        except PermissionError:
            if attempt == 39:
                raise
            time.sleep(0.05)
    return dst


def load_project(project_dir):
    """Relit un projet et complete les cles absentes (tolerant aux fichiers ecrits
    par une version anterieure du schema)."""
    path = project_json_path(project_dir) if os.path.isdir(project_dir) else project_dir
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f) or {}
    if int(data.get("schema", 0)) > SCHEMA_VERSION:
        raise ValueError(f"project schema {data.get('schema')} is newer than this build "
                         f"(supports {SCHEMA_VERSION}); update crispz-studio")
    data.setdefault("schema", SCHEMA_VERSION)
    data.setdefault("name", "Untitled")
    data.setdefault("description", "")
    data["page"] = page_size(data.get("page"))
    style = data.get("style") or {}
    data["style"] = {"prompt_suffix": "", "negative": "", "loras": [], **style}
    data.setdefault("casting", {})
    data.setdefault("chapters", [])
    for chapter in data["chapters"]:
        chapter.setdefault("pages", [])
        for page in chapter["pages"]:
            page.setdefault("layout", "4-grid")
            for i, panel in enumerate(page.setdefault("panels", [])):
                base = new_panel(panel.get("id") or f"pn{i + 1}")
                base.update(panel)
                base["id"] = base["id"] or f"pn{i + 1}"
                page["panels"][i] = base
    return data


# ----------------------------------------------------------------------------
# Lettrage: dialogues, bulles, cartouches, onomatopees
# ----------------------------------------------------------------------------
# Le texte n'est JAMAIS demande au modele (Z-Image invente des lettres:
# 'Mendian Station'), il est dessine vectoriellement APRES la composition:
# editable sans regenerer l'image, traduisible, net a l'impression.
DIALOGUE_KINDS = ("speech", "thought", "caption", "sfx")

# Formes de bulle: round = ellipse (classique), rounded = rectangle a coins
# arrondis (compact, lecture dense), angular = polygone a pans coupes (voix
# dure, mecanique, cri). Resolution: style de la replique > style.bubble du
# projet > 'round'.
BUBBLE_STYLES = ("round", "rounded", "angular")

# Polices essayees dans l'ordre (Windows puis fallbacks libres).
_BUBBLE_FONTS = ("comicbd.ttf", "comic.ttf", "segoeui.ttf", "arial.ttf",
                 "DejaVuSans.ttf")
_SFX_FONTS = ("impact.ttf", "arialbd.ttf", "comicbd.ttf", "DejaVuSans-Bold.ttf")


def add_dialogue(panel, text, speaker=None, kind="speech", anchor=None,
                 style=None):
    """Ajoute une replique a une case. `anchor` = (fx, fy) en fractions de la
    case, vers quoi pointe la queue de la bulle (defaut: bouche du locuteur
    detectee, sinon bas de la bulle). `style` = forme de bulle (BUBBLE_STYLES),
    None = style du projet."""
    if kind not in DIALOGUE_KINDS:
        raise ValueError(f"kind must be one of {DIALOGUE_KINDS}, got {kind!r}")
    if style is not None and style not in BUBBLE_STYLES:
        raise ValueError(f"style must be one of {BUBBLE_STYLES}, got {style!r}")
    text = (text or "").strip()
    if not text:
        raise ValueError("empty dialogue text")
    d = {"speaker": (speaker or "").strip(), "text": text, "kind": kind}
    if anchor:
        d["anchor"] = [float(anchor[0]), float(anchor[1])]
    if style:
        d["style"] = style
    panel.setdefault("dialogue", []).append(d)
    return d


def parse_dialogue(block):
    """Syntaxe scenariste -> liste de repliques, une par ligne:
         Kira: On y va.                 -> speech (speaker Kira)
         Kira (think): Trop tard.       -> thought
         Rook (angular): The case stays -> speech, bulle a pans coupes
         Kira (think, rounded): ...     -> thought, rectangle arrondi
         CAP: Trois heures plus tot.    -> caption (narration)
         SFX: KRAK                      -> onomatopee
       Modificateurs entre parentheses (cumulables, virgule): think/thought =
       pensee; round/rounded/angular = forme de bulle (BUBBLE_STYLES). Une
       parenthese inconnue reste dans le nom du locuteur. Une ligne sans ':'
       est une caption. Lignes vides ignorees."""
    out = []
    for line in (block or "").splitlines():
        line = line.strip()
        if not line:
            continue
        head, sep, text = line.partition(":")
        if not sep or not text.strip():
            out.append({"speaker": "", "text": line, "kind": "caption"})
            continue
        head, text = head.strip(), text.strip()
        low = head.lower()
        mh = re.match(r"^(cap|sfx)\s*\(([^)]+)\)$", low)
        if low in ("cap", "sfx") or mh:
            d = {"speaker": "", "text": text,
                 "kind": "caption" if (mh.group(1) if mh else low) == "cap" else "sfx"}
            if mh:
                raw_mods = re.match(r"^(.*?)\s*\(([^)]+)\)$", head).group(2)
                for tok in raw_mods.split(","):
                    tok = tok.strip()
                    if tok.lower() in ("hidden", "off", "muet"):
                        d["hidden"] = True
                    elif tok.lower().startswith("font="):
                        d["font"] = tok[5:].strip()
                    elif tok.lower().startswith("outline="):
                        try:
                            d["outline"] = float(tok[8:])
                        except ValueError:
                            pass
                    elif tok.lower().startswith("width="):
                        try:
                            d["width"] = float(tok[6:])
                        except ValueError:
                            pass
                    elif tok.lower().startswith("color="):
                        c = outline_color(tok[6:])
                        if c:
                            d["color"] = c
                    elif tok.lower().startswith("halo_color="):
                        c = outline_color(tok[11:])
                        if c:
                            d["halo_color"] = c
                    elif tok.lower().startswith("halo="):
                        try:
                            d["halo"] = float(tok[5:])
                        except ValueError:
                            pass
            out.append(d)
        else:
            kind, style, hidden, font, outline, width = "speech", None, False, None, None, None
            color, halo, halo_color = None, None, None
            m = re.match(r"^(.*?)\s*\(([^)]+)\)$", head)
            if m:
                known = True
                k2, s2, h2, f2, o2, w2, c2 = kind, style, hidden, font, None, None, None
                hk2, hc2 = None, None
                for tok in m.group(2).split(","):
                    tok = tok.strip()
                    tl = tok.lower()
                    if tl in ("think", "thought", "pense"):
                        k2 = "thought"
                    elif tl in BUBBLE_STYLES:
                        s2 = tl
                    elif tl in ("hidden", "off", "muet"):
                        h2 = True                 # kept in the script, not lettered
                    elif tl.startswith("font="):
                        f2 = tok[5:].strip() or None
                    elif tl.startswith("outline="):
                        try:
                            o2 = float(tok[8:])
                        except ValueError:
                            known = False
                            break
                    elif tl.startswith("width="):
                        try:
                            w2 = float(tok[6:])
                        except ValueError:
                            known = False
                            break
                    elif tl.startswith("color="):
                        c2 = outline_color(tok[6:])
                        if not c2:
                            known = False
                            break
                    elif tl.startswith("halo_color="):
                        hc2 = outline_color(tok[11:])
                        if not hc2:
                            known = False
                            break
                    elif tl.startswith("halo="):
                        try:
                            hk2 = float(tok[5:])
                        except ValueError:
                            known = False
                            break
                    else:
                        known = False
                        break
                if known:
                    head, kind, style, hidden, font = m.group(1).strip(), k2, s2, h2, f2
                    outline, width, color = o2, w2, c2
                    halo, halo_color = hk2, hc2
            d = {"speaker": head, "text": text, "kind": kind}
            if style:
                d["style"] = style
            if hidden:
                d["hidden"] = True
            if font:
                d["font"] = font
            if outline is not None:
                d["outline"] = outline
            if width is not None:
                d["width"] = width
            if color:
                d["color"] = color
            if halo is not None:
                d["halo"] = halo
            if halo_color:
                d["halo_color"] = halo_color
            out.append(d)
    return out


def outline_color(value):
    """'#rrggbb' (or '#rgb') -> normalised '#rrggbb'; None for anything else.
    Colour of a balloon's border / tail, a caption's frame, a SFX's letter
    stroke (modifier color=#rrggbb); black when absent."""
    v = str(value or "").strip().lower()
    m = re.match(r"^#?([0-9a-f]{6})$", v)
    if m:
        return "#" + m.group(1)
    m = re.match(r"^#?([0-9a-f]{3})$", v)
    if m:
        return "#" + "".join(ch * 2 for ch in m.group(1))
    return None


# Polices proposees dans l'UI (fichier -> libelle). Sondees a la demande: seules
# celles qui se chargent sont listees. Un dossier fonts/ a cote de ce module
# (ou du projet) ajoute ses .ttf/.otf - c'est la que vont les polices BD
# telechargees (Komika, Anime Ace, Blambot...).
FONT_CANDIDATES = (
    ("comicbd.ttf", "Comic Sans Bold"), ("comic.ttf", "Comic Sans"),
    ("segoepr.ttf", "Segoe Print"), ("segoeprb.ttf", "Segoe Print Bold"),
    ("segoesc.ttf", "Segoe Script"), ("segoescb.ttf", "Segoe Script Bold"),
    ("impact.ttf", "Impact"), ("arialbd.ttf", "Arial Bold"), ("arial.ttf", "Arial"),
    ("ariblk.ttf", "Arial Black"), ("georgia.ttf", "Georgia"),
    ("verdana.ttf", "Verdana"), ("trebucbd.ttf", "Trebuchet Bold"),
    ("bahnschrift.ttf", "Bahnschrift"), ("calibri.ttf", "Calibri"),
    ("DejaVuSans.ttf", "DejaVu Sans"), ("DejaVuSans-Bold.ttf", "DejaVu Sans Bold"),
)
_FONT_DIRS = [os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts")]


def _resolve_font(name):
    """Nom de police -> chemin si elle vit dans un dossier fonts/, sinon le
    nom tel quel (PIL cherche dans les polices systeme)."""
    if not name:
        return None
    for d in _FONT_DIRS:
        p = os.path.join(d, os.path.basename(str(name)))
        if os.path.isfile(p):
            return p
    return str(name)


def available_fonts(extra_dirs=()):
    """[{'file', 'label'}] des polices utilisables ici: candidates systeme qui
    se chargent + tout .ttf/.otf des dossiers fonts/ (module, puis extra_dirs,
    p.ex. le dossier du livre)."""
    from PIL import ImageFont
    out, seen = [], set()
    dirs = list(_FONT_DIRS) + [d for d in extra_dirs if d]
    for d in dirs:
        if not os.path.isdir(d):
            continue
        for f in sorted(os.listdir(d)):
            if f.lower().endswith((".ttf", ".otf")) and f not in seen:
                seen.add(f)
                out.append({"file": f, "label": os.path.splitext(f)[0]})
    for f, label in FONT_CANDIDATES:
        if f in seen:
            continue
        try:
            ImageFont.truetype(f, 20)
        except Exception:
            continue
        seen.add(f)
        out.append({"file": f, "label": label})
    return out


def _font(candidates, px):
    from PIL import ImageFont
    for name in candidates:
        if not name:
            continue
        try:
            return ImageFont.truetype(_resolve_font(name), px)
        except Exception:
            continue
    return ImageFont.load_default()


def manual_breaks(text):
    """'\\n' tape dans une replique (deux caracteres) = retour a la ligne
    force; les vrais retours sont gardes tels quels."""
    return str(text or "").replace("\\n", "\n")


def _wrap(draw, text, font, max_w):
    """Coupe le texte en lignes tenant dans max_w pixels (par mots). Un
    retour force (\\n dans la replique) commence toujours une ligne."""
    lines = []
    for para in manual_breaks(text).split("\n"):
        words, cur = para.split(), ""
        for w in words:
            cand = (cur + " " + w).strip()
            if cur and draw.textlength(cand, font=font) > max_w:
                lines.append(cur)
                cur = w
            else:
                cur = cand
        lines.append(cur)
    return lines or [""]


def _overlap_area(a, b):
    """Aire d'intersection de deux rects (x, y, w, h)."""
    ox = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    oy = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
    return max(0, ox) * max(0, oy)


def _face_zone(box, panel_rect, grow=0.15):
    """Bbox visage (x1,y1,x2,y2) -> rect interdit (x,y,w,h), elargi de `grow`
    et borne a la case."""
    x1, y1, x2, y2 = box
    gx, gy = (x2 - x1) * grow, (y2 - y1) * grow
    x1, y1, x2, y2 = x1 - gx, y1 - gy, x2 + gx, y2 + gy
    px, py, pw, ph = panel_rect
    x1, y1 = max(px, x1), max(py, y1)
    x2, y2 = min(px + pw, x2), min(py + ph, y2)
    return (int(x1), int(y1), max(0, int(x2 - x1)), max(0, int(y2 - y1)))


def _point_in_poly(px, py, poly):
    """Point dans un polygone (ray casting)."""
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if (y1 > py) != (y2 > py):
            xi = x1 + (py - y1) * (x2 - x1) / ((y2 - y1) or 1e-9)
            if px < xi:
                inside = not inside
    return inside


def _rect_in_poly(r, poly, inset=2):
    """Le rect (x, y, w, h) tient-il ENTIEREMENT dans le polygone ? Les quatre
    coins et les milieux des cotes (une case oblique peut couper un cote)."""
    x, y, w, h = r
    x0, y0, x1, y1 = x + inset, y + inset, x + w - inset, y + h - inset
    pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1),
           ((x0 + x1) / 2, y0), ((x0 + x1) / 2, y1), (x0, (y0 + y1) / 2), (x1, (y0 + y1) / 2)]
    return all(_point_in_poly(px, py, poly) for px, py in pts)


def _place_rect(panel_rect, bw, bh, forbidden, taken, prefer, inside=None):
    """Position d'un rect bw x bh dans la case: balaye du haut vers le bas,
    ordre des colonnes selon `prefer` ('left' / 'right' / 'center').

    Priorite absolue: ZERO recouvrement des zones visage (`forbidden`) et des
    bulles deja posees (`taken`). `inside(rect) -> bool` (case a forme):
    une bulle doit tenir dans le polygone; les positions hors forme ne sont
    prises qu'en dernier recours. Si aucune position propre n'existe, renvoie
    celle qui recouvre le MOINS de visage (dernier recours, jamais silencieux:
    le placement est signale clipped=True dans le retour du lettrage)."""
    x, y, w, h = panel_rect
    pad = 8
    cols = {"left": [x + pad, x + w - bw - pad, x + (w - bw) // 2],
            "right": [x + w - bw - pad, x + pad, x + (w - bw) // 2],
            "center": [x + (w - bw) // 2, x + pad, x + w - bw - pad]}[prefer]
    if inside is not None:
        # case a forme: plus de colonnes candidates (un coin oblique peut
        # interdire les bords), toujours dans l'ordre de preference
        span = max(0, w - bw - 2 * pad)
        extra = [x + pad + span * k / 6.0 for k in range(7)]
        cols = cols + [c for c in extra if all(abs(c - o) > 4 for o in cols)]
    step = max(16, bh // 3)
    best, best_ov = None, None
    best_out, best_out_ov = None, None
    yy = y + pad
    while yy + bh <= y + h - pad:
        for xx in cols:
            xx = max(x + 2, min(int(xx), x + w - bw - 2))
            r = (xx, yy, bw, bh)
            if any(_overlap_area(r, t) > 0 for t in taken):
                continue
            ov = sum(_overlap_area(r, f) for f in forbidden)
            if inside is not None and not inside(r):
                if best_out is None or ov < best_out_ov:
                    best_out, best_out_ov = r, ov
                continue
            if ov == 0:
                return r, True
            if best is None or ov < best_ov:
                best, best_ov = r, ov
        yy += step
    if best is not None:
        return best, False
    return (best_out or (cols[0], y + pad, bw, bh)), False


def _pos_rect(d, panel_rect, bw, bh, forbidden, page=None):
    """Position MANUELLE d'une bulle: d['pos'] = coin haut-gauche en FRACTIONS
    de case, ecrit par Comic Studio quand l'utilisateur deplace la bulle.
    Prioritaire sur le placement automatique (_place_rect). Une bulle
    punaisee peut SORTIR de sa case (deborder sur la gouttiere ou la
    voisine, un titre sur la marge): elle n'est clampee que dans la PAGE
    (`page` = (W, H)); sans page, dans la case comme avant. clean=False si
    elle recouvre un visage: on ne la re-deplace PAS (l'utilisateur l'a
    posee la volontairement), on le signale seulement.
    Renvoie ((x, y, w, h), clean) ou None si pas de position manuelle."""
    pos = d.get("pos")
    if not pos:
        return None
    x, y, w, h = panel_rect
    if page:
        W, H = page
        bx = max(2, min(x + int(float(pos[0]) * w), W - bw - 2))
        by = max(2, min(y + int(float(pos[1]) * h), H - bh - 2))
    else:
        bx = max(x + 2, min(x + int(float(pos[0]) * w), x + w - bw - 2))
        by = max(y + 2, min(y + int(float(pos[1]) * h), y + h - bh - 2))
    r = (bx, by, bw, bh)
    clean = all(_overlap_area(r, f) == 0 for f in forbidden)
    return r, clean


def _thought_steps(dist, fpx):
    """Nombre de ronds d'une queue de PENSEE: ~1 rond tous les 1.6 corps de
    police le long du trajet bulle->pointe, borne a [2, 8]. Une pensee
    lointaine trace un vrai chapelet, une pensee collee reste sobre."""
    return max(2, min(8, int(round(dist / max(12.0, fpx * 1.6)))))


def _tail_tip(bubble_center, mouth, face_box):
    """Tail tip, picked from where the bubble sits relative to the face -
    always DESIGNATING the mouth without ever crossing or covering the face:

      - bubble BELOW the face (the common case now that bubbles avoid
        faces): tip just UNDER the chin, at the mouth's x - the tail rises
        straight toward the mouth. A side tip here seemed to point at the
        cheek/ear.
      - otherwise (bubble above or beside): AT MOUTH HEIGHT, just beside
        the face, on the bubble's side - the readable cheek convention.
        (v1 stopped the tail where the mouth->bubble segment left the bbox:
        with a bubble above it exited through the FOREHEAD - fixed.)"""
    mx, my = mouth
    cx, cy = bubble_center
    x1, y1, x2, y2 = face_box
    if cy > y2:
        margin_y = max(6, 0.10 * (y2 - y1))
        return (int(mx), int(y2 + margin_y))
    margin = max(6, 0.12 * (x2 - x1))
    tip_x = x1 - margin if cx < mx else x2 + margin
    return (int(tip_x), int(my))


def _cos(a, b):
    """Similarite cosinus de deux vecteurs (listes de floats)."""
    num = sum(x * y for x, y in zip(a, b))
    da = math.sqrt(sum(x * x for x in a))
    db = math.sqrt(sum(x * x for x in b))
    return num / (da * db) if da and db else 0.0


def _match_speakers(speakers, faces, char_embeddings=None, threshold=0.2):
    """Apparie les locuteurs (noms lower, ordre de citation) aux visages d'une
    case -> {speaker: face}.

    1. RECONNAISSANCE d'abord: si char_embeddings fournit l'embedding du
       portrait de reference d'un locuteur et que les visages detectes portent
       le leur, appariement glouton par meilleure similarite cosinus (>= threshold).
    2. Les locuteurs restants prennent les visages restants dans le SENS DE
       LECTURE (1er locuteur cite = visage le plus a gauche) - l'heuristique
       v1, qui reste le fallback quand il n'y a pas de references."""
    result = {}
    remaining = list(range(len(faces)))
    if char_embeddings:
        pairs = []
        for s in speakers:
            emb = char_embeddings.get(s)
            if not emb:
                continue
            for j in remaining:
                fe = faces[j].get("embedding")
                if fe:
                    pairs.append((_cos(emb, fe), s, j))
        for score, s, j in sorted(pairs, key=lambda t: -t[0]):
            if score < threshold:
                break
            if s in result or j not in remaining:
                continue
            result[s] = faces[j]
            remaining.remove(j)
    for s in speakers:
        if s in result:
            continue
        if not remaining:
            break
        result[s] = faces[remaining.pop(0)]
    return result


def render_lettering(project, page, sheet, face_detector=None,
                     char_embeddings=None):
    """Dessine les dialogues sur la planche composee (in place) et renvoie la
    liste des placements [{panel, kind, rect, tip, clean}].

    Une replique peut porter d['pos'] = [fx, fy] (coin haut-gauche en fractions
    de case, ecrit par Comic Studio au drag): la bulle est alors posee LA,
    clampee dans la case, au lieu du placement automatique. d['anchor'] (deja
    en v1) pilote de la meme facon la POINTE de la queue. d['scale'] (0.4-3.0)
    est une HOMOTHETIE par replique: police, marges, queue et bulle grandissent
    ensemble, proportions conservees.

    Avec `face_detector` (callable image -> [{'box': (x1,y1,x2,y2),
    'mouth': (x,y)|None}], voir cz_face.detect_faces_full):
      - les bulles ne recouvrent JAMAIS un visage (zones interdites elargies;
        si la case est trop pleine, recouvrement minimal et clean=False);
      - la queue d'une bulle vise la BOUCHE de son locuteur: les locuteurs
        sont apparies aux visages dans le sens de lecture (1er locuteur =
        visage le plus a gauche), un `anchor` explicite gagne toujours;
      - un locuteur SANS visage (voix hors-champ, cri derriere, narrateur)
        recoit une bulle generique: queue vers le bord de case le plus proche.
    Sans detecteur: comportement v1 (empilage haut, alternance gauche/droite)."""
    pg = page_size(project.get("page"))
    cells = layout_cells(page["layout"])
    geom = page_geometry(project, page, pg)
    rects = [g_["rect"] for g_ in geom]
    draw = ImageDraw.Draw(sheet)
    placements = []

    for i, rect in enumerate(rects):
        if i >= len(page["panels"]):
            break
        panel = page["panels"][i]
        dialogue = panel.get("dialogue") or []
        if not dialogue:
            continue
        x, y, w, h = rect
        poly_i = geom[i]["poly"] if i < len(geom) else None
        inside = (lambda r_, _p=poly_i: _rect_in_poly(r_, _p)) if poly_i else None

        # --- visages de la case (coordonnees planche) ---
        faces = []
        if face_detector is not None:
            try:
                for f in face_detector(sheet.crop((x, y, x + w, y + h))) or []:
                    bx1, by1, bx2, by2 = f["box"]
                    faces.append({
                        "box": (x + bx1, y + by1, x + bx2, y + by2),
                        "mouth": ((x + f["mouth"][0], y + f["mouth"][1])
                                  if f.get("mouth") else None),
                        "embedding": f.get("embedding")})
            except Exception:
                faces = []
        faces.sort(key=lambda f: f["box"][0])            # sens de lecture
        forbidden = [_face_zone(f["box"], rect) for f in faces]

        # locuteur -> visage: reconnaissance par embeddings (portraits de
        # reference du casting) puis fallback sens de lecture
        # d['hidden']: la replique reste dans le scenario mais n'est pas
        # lettree (le texte est deja DANS l'image, ou on veut la case muette)
        dialogue = [d for d in dialogue if not d.get("hidden")]
        if not dialogue:
            continue
        speakers = []
        for d in dialogue:
            s = (d.get("speaker") or "").strip().lower()
            if d.get("kind") in ("speech", "thought") and s and s not in speakers:
                speakers.append(s)
        face_of = _match_speakers(speakers, faces, char_embeddings)

        # taille de police RELATIVE a la planche rendue (pas des px absolus):
        # la meme bulle garde la meme proportion a l'ecran (1980 px de haut)
        # et a l'impression (3508 px) - avant, le plafond de 44 px rendait le
        # texte deux fois plus petit sur la sortie print
        ph = sheet.height
        fpx = max(int(ph * 0.008), min(int(ph * 0.0225), h // 22))
        book_font = (project.get("style") or {}).get("font") or None
        bubble_fonts = ([book_font] if book_font else []) + list(_BUBBLE_FONTS)
        font = _font(bubble_fonts, fpx)
        pad = max(8, fpx // 2)
        taken = []
        side = 0

        for d in dialogue:
            kind = d.get("kind", "speech")
            text = d.get("text") or ""
            # police: celle de la replique > celle du livre > defauts
            d_fonts = ([d["font"]] if d.get("font") else []) + bubble_fonts
            # Homothetie par replique (Comic Studio): d['scale'] multiplie la
            # police -> bulle ET texte grandissent ensemble, memes proportions.
            try:
                scale = float(d.get("scale") or 1.0)
            except (TypeError, ValueError):
                scale = 1.0
            scale = max(0.4, min(3.0, scale))
            fpx_d = fpx if scale == 1.0 else max(10, int(round(fpx * scale)))
            font_d = font if (scale == 1.0 and not d.get("font")) \
                else _font(d_fonts, fpx_d)
            pad_d = max(8, fpx_d // 2)
            sfx_fonts = ([d["font"]] if d.get("font") else []) + list(_SFX_FONTS)
            # epaisseur du contour (bulle, cartouche, trait du SFX): x0.3..x3
            try:
                outline_k = float(d.get("outline") or 1.0)
            except (TypeError, ValueError):
                outline_k = 1.0
            outline_k = max(0.3, min(3.0, outline_k))
            bw = max(1, int(round(3 * outline_k)))
            oc = outline_color(d.get("color")) or "#000000"   # couleur du contour
            # halo: un second trait, plus large, A L'EXTERIEUR du contour
            # (blanc par defaut) pour decoller un cri ou une bulle du dessin
            try:
                halo_k = float(d.get("halo") or 0.0)
            except (TypeError, ValueError):
                halo_k = 0.0
            halo_k = max(0.0, min(3.0, halo_k))
            hc = outline_color(d.get("halo_color")) or "#ffffff"
            hpx = max(2, int(round(4 * halo_k))) if halo_k > 0 else 0
            # largeur de la bulle / du SFX: x0.3..x2 de la largeur habituelle
            # (>1 = plus large que la case, pour un titre ou un cri)
            try:
                width_k = float(d.get("width") or 1.0)
            except (TypeError, ValueError):
                width_k = 1.0
            width_k = max(0.3, min(2.0, width_k))
            text = manual_breaks(text)
            if kind == "sfx":
                # auto-fit: un cri long ou un TITRE de couverture ne doit pas
                # deborder la case -> la police retrecit jusqu'a tenir en
                # largeur (une echelle manuelle desserre/serre ce plafond)
                size = int(max(fpx * 2, h // 8) * scale)
                sfx_font = _font(sfx_fonts, size)
                sw = max(1, int(round(max(3, fpx_d // 5) * outline_k)))
                bb = draw.textbbox((0, 0), text, font=sfx_font, stroke_width=sw,
                                   align="center")
                while size > 10 and bb[2] - bb[0] > int(w * 0.92 * width_k):
                    size = int(size * 0.85)
                    sfx_font = _font(sfx_fonts, size)
                    bb = draw.textbbox((0, 0), text, font=sfx_font, stroke_width=sw,
                                       align="center")
                bw_, bh_ = bb[2] - bb[0], bb[3] - bb[1]
                (rx, ry, _, _), clean = _pos_rect(d, rect, bw_, bh_, forbidden, page=sheet.size) \
                    or _place_rect(rect, bw_, bh_, forbidden, taken, "center", inside=inside)
                if hpx:
                    hsw = sw + max(2, int(round(max(3, fpx_d // 5) * halo_k)))
                    draw.text((rx, ry), text, font=sfx_font, fill=hc,
                              stroke_width=hsw, stroke_fill=hc, align="center")
                draw.text((rx, ry), text, font=sfx_font, fill="#ffffff",
                          stroke_width=sw, stroke_fill=oc, align="center")
                taken.append((rx, ry, bw_, bh_))
                placements.append({"panel": panel["id"], "kind": kind,
                                   "rect": (rx, ry, bw_, bh_), "tip": None,
                                   "clean": clean})
                continue

            # la largeur de coupe suit l'echelle (vraie homothetie: la bulle
            # garde ses proportions), plafonnee a la case
            max_text_w = int(min(w * 0.92,
                                 w * (0.86 if kind == "caption" else 0.58) * scale)
                             * width_k)
            lines = _wrap(draw, text, font_d, max_text_w)
            line_h = fpx_d + 4
            text_w = max(int(draw.textlength(l, font=font_d)) for l in lines)
            text_h = line_h * len(lines)

            if kind == "caption":
                bw_, bh_ = text_w + pad_d * 2, text_h + pad_d * 2
                (bx0, by0, _, _), clean = _pos_rect(d, rect, bw_, bh_, forbidden, page=sheet.size) \
                    or _place_rect(rect, bw_, bh_, forbidden, taken, "left", inside=inside)
                if hpx:
                    draw.rectangle([bx0 - hpx, by0 - hpx, bx0 + bw_ + hpx, by0 + bh_ + hpx],
                                   fill=hc)
                draw.rectangle([bx0, by0, bx0 + bw_, by0 + bh_],
                               fill="#fdf6d8", outline=oc, width=bw)
                ty = by0 + pad_d
                for l in lines:
                    draw.text((bx0 + pad_d, ty), l, font=font_d, fill="#000000")
                    ty += line_h
                taken.append((bx0, by0, bw_, bh_))
                placements.append({"panel": panel["id"], "kind": kind,
                                   "rect": (bx0, by0, bw_, bh_), "tip": None,
                                   "clean": clean})
                continue

            # --- speech / thought ---
            bstyle = d.get("style") or (project.get("style") or {}).get("bubble") \
                or "round"
            if bstyle not in BUBBLE_STYLES:
                bstyle = "round"
            if bstyle == "round":     # ellipse: le texte tient dans l'inscrite
                bw_ = int((text_w + pad_d * 2) * 1.25)
                bh_ = int((text_h + pad_d * 2) * 1.45)
            else:                     # rectangle arrondi / pans coupes: compact
                bw_ = text_w + pad_d * 3
                bh_ = text_h + pad_d * 3
            prefer = "left" if side == 0 else "right"
            spk = (d.get("speaker") or "").strip().lower()
            fc = face_of.get(spk)
            if fc:  # pres du locuteur: colonne du cote de son visage
                prefer = "left" if (fc["box"][0] + fc["box"][2]) / 2 < x + w / 2 \
                    else "right"
            (bx0, by0, _, _), clean = _pos_rect(d, rect, bw_, bh_, forbidden, page=sheet.size) \
                or _place_rect(rect, bw_, bh_, forbidden, taken, prefer, inside=inside)
            cx, cy = bx0 + bw_ // 2, by0 + bh_ // 2

            # pointe de la queue: anchor explicite > bouche du locuteur > bord
            if d.get("anchor"):
                ax, ay = d["anchor"]
                tip = (max(x + 2, min(x + int(ax * w), x + w - 2)),
                       max(y + 2, min(y + int(ay * h), y + h - 2)))
            elif fc:
                bx1, by1, bx2, by2 = fc["box"]
                # sans keypoints: la bouche est ~au 4/5 de la hauteur du visage
                mouth = fc.get("mouth") or ((bx1 + bx2) / 2,
                                            by1 + 0.82 * (by2 - by1))
                tip = _tail_tip((cx, cy), mouth, fc["box"])
                tip = (max(x + 2, min(tip[0], x + w - 2)),
                       max(y + 2, min(tip[1], y + h - 2)))
            else:
                # No face info (no detector, or unmatched speaker): aim the
                # tail BELOW the bubble, slightly toward the panel centre -
                # where characters are drawn in the vast majority of panels.
                # (v1 aimed at the nearest vertical edge: without a face
                # detector EVERY tail seemed to point at nothing.)
                tx = cx + int((x + w / 2 - cx) * 0.35)
                tip = (max(x + 2, min(tx, x + w - 2)),
                       min(y + h - 4, by0 + bh_ + int(0.22 * h)))

            # base de la queue: bord de la bulle COTE pointe (bas si la pointe
            # est dessous, haut si elle est au-dessus de la bulle)
            tail_up = tip[1] < by0
            base_y = by0 + int(bh_ * (0.18 if tail_up else 0.82))
            base_out = base_y + (3 if tail_up else -3)
            if hpx:
                if kind == "speech":
                    tri = [(cx - fpx_d // 2, base_y), (cx + fpx_d // 2, base_y), tip]
                    draw.polygon(tri, fill=hc)
                    draw.line(tri + [tri[0]], fill=hc, width=2 * hpx, joint="curve")
                if bstyle == "rounded":
                    draw.rounded_rectangle([bx0 - hpx, by0 - hpx, bx0 + bw_ + hpx, by0 + bh_ + hpx],
                                           radius=max(8, min(bh_ // 3, fpx_d)) + hpx, fill=hc)
                elif bstyle == "angular":
                    c_ = max(6, min(bw_, bh_) // 5)
                    hp = [(bx0 + c_, by0), (bx0 + bw_ - c_, by0),
                          (bx0 + bw_, by0 + c_), (bx0 + bw_, by0 + bh_ - c_),
                          (bx0 + bw_ - c_, by0 + bh_), (bx0 + c_, by0 + bh_),
                          (bx0, by0 + bh_ - c_), (bx0, by0 + c_)]
                    draw.polygon(hp, fill=hc)
                    draw.line(hp + [hp[0]], fill=hc, width=2 * hpx, joint="curve")
                else:
                    draw.ellipse([bx0 - hpx, by0 - hpx, bx0 + bw_ + hpx, by0 + bh_ + hpx], fill=hc)
            if kind == "speech":
                draw.polygon([(cx - fpx_d // 2, base_y),
                              (cx + fpx_d // 2, base_y),
                              tip], fill="#ffffff", outline=oc)
            if bstyle == "rounded":
                draw.rounded_rectangle([bx0, by0, bx0 + bw_, by0 + bh_],
                                       radius=max(8, min(bh_ // 3, fpx_d)),
                                       fill="#ffffff", outline=oc, width=bw)
            elif bstyle == "angular":
                c = max(6, min(bw_, bh_) // 5)
                pts = [(bx0 + c, by0), (bx0 + bw_ - c, by0),
                       (bx0 + bw_, by0 + c), (bx0 + bw_, by0 + bh_ - c),
                       (bx0 + bw_ - c, by0 + bh_), (bx0 + c, by0 + bh_),
                       (bx0, by0 + bh_ - c), (bx0, by0 + c)]
                draw.polygon(pts, fill="#ffffff")
                draw.line(pts + [pts[0]], fill=oc, width=bw, joint="curve")
            else:
                draw.ellipse([bx0, by0, bx0 + bw_, by0 + bh_],
                             fill="#ffffff", outline=oc, width=bw)
            if kind == "speech":
                draw.polygon([(cx - fpx_d // 2 + 3, base_out),
                              (cx + fpx_d // 2 - 3, base_out),
                              (tip[0], tip[1] + (4 if tail_up else -4))],
                             fill="#ffffff")
            else:
                # Thought circles trail from the bubble EDGE facing the tip
                # (exit point of the centre->tip ray from the bubble rect).
                # v1 always started from the bubble BOTTOM: with a tip above
                # (mouth above, bubble below the face) the segment crossed
                # the bubble and the circles landed on the text.
                dx, dy = tip[0] - cx, tip[1] - cy
                t = min((bw_ / 2) / abs(dx) if dx else float("inf"),
                        (bh_ / 2) / abs(dy) if dy else float("inf"))
                t = 1.0 if t == float("inf") else min(t, 1.0)
                ex, ey = cx + dx * t, cy + dy * t
                # Nombre de ronds PROPORTIONNEL a la distance bulle->pointe
                # (voir _thought_steps), rayons decroissants vers la pointe.
                dist = math.hypot(tip[0] - ex, tip[1] - ey)
                n = _thought_steps(dist, fpx_d)
                for i in range(n):
                    k = (i + 1) / (n + 1.0)
                    r = max(2, int(round(fpx_d * (0.34 - 0.20 * k))))
                    px_ = int(ex + (tip[0] - ex) * k)
                    py_ = int(ey + (tip[1] - ey) * k)
                    if hpx:
                        draw.ellipse([px_ - r - hpx, py_ - r - hpx, px_ + r + hpx, py_ + r + hpx],
                                     fill=hc)
                    draw.ellipse([px_ - r, py_ - r, px_ + r, py_ + r],
                                 fill="#ffffff", outline=oc, width=max(1, int(round(2 * outline_k))))
            ty = by0 + (bh_ - text_h) // 2
            for l in lines:
                lw = draw.textlength(l, font=font_d)
                draw.text((bx0 + (bw_ - lw) // 2, ty), l, font=font_d,
                          fill="#000000")
                ty += line_h
            taken.append((bx0, by0, bw_, bh_))
            placements.append({"panel": panel["id"], "kind": kind,
                               "rect": (bx0, by0, bw_, bh_), "tip": tip,
                               "clean": clean})
            side = 1 - side
    return placements


# ----------------------------------------------------------------------------
# Character sheets & exports
# ----------------------------------------------------------------------------
def sheet_prompt(char, style=None, seed=-1):
    """(prompt, negative) pour generer la planche de reference d'une fiche de
    casting: un portrait canonique (seed fixe cote appelant) qui sert ensuite
    de ref Omni. Pour un decor (kind 'setting'): un plan d'ensemble vide.
    Les groupes {a|b|c} des champs sont developpes avec `seed` (-1 = tirage libre)."""
    char = _expanded_casting({"_": char}, seed)["_"]
    style = dict(style or {})
    for key in ("prompt_suffix", "negative"):
        if style.get(key):
            style[key] = _expand_text(style[key], seed)
    desc = (char.get("desc") or "").strip()
    if char.get("kind", "character") == "setting":
        base = f"{desc}, wide establishing shot, empty scene, no people"
    else:
        base = (f"character reference sheet of {desc}, front view portrait and "
                f"full body, neutral grey background, consistent design")
    suffix = (style.get("prompt_suffix") or "").strip()
    prompt = ", ".join(p for p in (base, suffix) if p)
    negs = [char.get("negative") or "", style.get("negative") or ""]
    return prompt, ", ".join(n for n in negs if n)


def export_cbz(pages, path):
    """CBZ (format standard des liseuses BD): zip d'images numerotees.
    `pages` = images PIL ou chemins de fichiers, dans l'ordre de pagination."""
    import io
    import zipfile
    if not pages:
        raise ValueError("export_cbz: no page to export")
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as z:
        for i, p in enumerate(pages):
            name = f"{i + 1:03d}.png"
            if isinstance(p, str):
                z.write(p, name)
            else:
                buf = io.BytesIO()
                p.convert("RGB").save(buf, "PNG")
                z.writestr(name, buf.getvalue())
    return path


# ----------------------------------------------------------------------------
# Orchestration de rendu (le moteur est INJECTE: testable sans GPU)
# ----------------------------------------------------------------------------
def render_project(project, project_dir, engine, only=None, force=False,
                   progress=None):
    """Genere les cases du projet via `engine(spec) -> PIL.Image`.

    spec = resolve_panel() + {'chapter','page','panel'} (les ids). Une case qui
    a deja une image est sautee sauf `force`. `only` filtre par id complet
    'ch01.p02.pn3' ou par prefixe ('ch01', 'ch01.p02'). L'image est sauvee via
    panel_path() et le project.json est mis a jour apres CHAQUE case (un crash
    au milieu ne perd rien). Renvoie la liste des ids rendus."""
    only = set(only or [])

    def _selected(cid, pid, pnid):
        if not only:
            return True
        full = f"{cid}.{pid}.{pnid}"
        return any(full == o or full.startswith(o + ".") for o in only)

    rendered = []
    for chapter, page, panel, i in iter_panels(project):
        pnid = f"{chapter['id']}.{page['id']}.{panel['id']}"
        if not _selected(chapter["id"], page["id"], panel["id"]):
            continue
        if panel.get("image") and os.path.isfile(panel["image"]) and not force:
            continue
        spec = resolve_panel(project, page, panel, index=i)
        spec.update({"chapter": chapter["id"], "page": page["id"],
                     "panel": panel["id"]})
        if progress:
            progress(pnid, spec)
        img = engine(spec)
        if img is None:
            continue
        dst = panel_path(project_dir, chapter["id"], page["id"], panel["id"])
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        img.save(dst)
        panel["image"] = dst
        panel["status"] = "rendered"
        save_project(project, project_dir)
        rendered.append(pnid)
    return rendered


def set_page_role(project, chapter_id, page_id, role):
    """Change le role d'une planche dans le livre (PAGE_ROLES)."""
    if role not in PAGE_ROLES:
        raise ValueError(f"role must be one of {PAGE_ROLES}, got {role!r}")
    page = find_page(project, chapter_id, page_id)
    page["role"] = role
    return page


def book_order(project):
    """(chapter, page) dans l'ORDRE DE PUBLICATION: les 'cover' d'abord, puis
    title/story chapitre par chapitre dans l'ordre du document, les 'back' en
    dernier - meme si des planches ont ete ajoutees apres le dos. Tri STABLE:
    a rang egal, l'ordre du document est conserve."""
    flat = [(ch, pg) for ch in project["chapters"] for pg in ch["pages"]]
    return sorted(flat, key=lambda t: _ROLE_RANK.get(t[1].get("role", "story"), 1))


def _draw_page_number(sheet, pg, number):
    """Folio bas-centre, dans la marge (jamais sur les cases)."""
    draw = ImageDraw.Draw(sheet)
    margin = int(pg.get("margin") or 0)
    fpx = max(14, min(36, margin - 8)) if margin >= 24 else 0
    if not fpx:
        return                                  # pas de marge = pas de folio
    font = _font(_BUBBLE_FONTS, fpx)
    text = str(number)
    tw = draw.textlength(text, font=font)
    try:                                        # encre selon la luminance du fond
        from PIL import ImageColor
        r, g, b = ImageColor.getrgb(pg.get("background", "#ffffff"))[:3]
        ink = "#000000" if (0.299 * r + 0.587 * g + 0.114 * b) > 128 else "#e8e8e8"
    except Exception:
        ink = "#000000"
    draw.text(((pg["width"] - tw) // 2, pg["height"] - margin + (margin - fpx) // 2),
              text, font=font, fill=ink)


def compose_book(project, project_dir, letter=True, fit="cover",
                 face_detector=None, char_embeddings=None, numbers=None):
    """Compose et sauve TOUT le livre dans l'ordre de publication (book_order):
    couvertures, chapitres, dos. Renvoie la liste des chemins, prete pour
    export_pdf / export_cbz.

    numbers: None = suit project['page']['page_numbers'] (defaut False, pour ne
    pas alterer les albums existants); True/False force. Seules les planches
    'story' sont foliotees (1, 2, ...) - couvertures, pages de garde et dos
    n'ont jamais de numero."""
    pg_conf = page_size(project.get("page"))
    if numbers is None:
        numbers = bool(pg_conf.get("page_numbers", False))
    paths, folio = [], 0
    for chapter, page in book_order(project):
        sheet = compose_page(project, page, fit=fit)
        if letter:
            render_lettering(project, page, sheet, face_detector=face_detector,
                             char_embeddings=char_embeddings)
        if page.get("role", "story") == "story":
            folio += 1
            if numbers:
                _draw_page_number(sheet, pg_conf, folio)
        dst = page_path(project_dir, chapter["id"], page["id"])
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        sheet.save(dst)
        paths.append(dst)
    return paths


def compose_chapter(project, project_dir, chapter_id, letter=True, fit="cover",
                    face_detector=None, char_embeddings=None):
    """Compose et sauve toutes les planches d'un chapitre (+ lettrage), renvoie
    la liste des chemins dans l'ordre de pagination."""
    chapter = find_chapter(project, chapter_id)
    paths = []
    for page in chapter["pages"]:
        sheet = compose_page(project, page, fit=fit)
        if letter:
            render_lettering(project, page, sheet, face_detector=face_detector,
                             char_embeddings=char_embeddings)
        dst = page_path(project_dir, chapter_id, page["id"])
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        sheet.save(dst)
        paths.append(dst)
    return paths
