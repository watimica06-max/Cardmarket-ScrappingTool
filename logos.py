# -*- coding: utf-8 -*-
"""
Logos des séries. Cardmarket les range tous dans une seule image, et chaque page dit où se trouve chacun.

L'image est téléchargée une fois dans Panier/logos, qui reste sur ce PC. Les positions viennent de la liste ci-dessous et des pages
Cardmarket enregistrées dans le dossier du programme : celle des extensions les donne toutes.
"""
import json
import re
import threading
import urllib.request
from pathlib import Path

RACINE = Path(__file__).resolve().parent
DOSSIER = RACINE / "Panier" / "logos"
IMAGE = DOSSIER / "expicons.png"
APPRIS = DOSSIER / "positions.json"            # {"url", "vues": {page: date}, "positions": {série: [x, y]}}
URL = "https://static.cardmarket.com/img/3486659e76e27a066b65aaf8261f5ca4/expansionicons/expicons.png"
MOTIF = re.compile(r"//static\.cardmarket\.com/img/\w+/expansionicons/expicons\.png")
COTE, PAR_LIGNE = 21, 10
POIDS_MAX = 10_000_000
_verrou = threading.Lock()

# Séries qui se suivent dans l'image : (première case, noms dans les adresses du site)
SUITES = (
    (279, "EX-Ruby-Sapphire EX-Sandstorm EX-Dragon EX-Team-Magma-vs-Team-Aqua EX-Hidden-Legends EX-FireRed-LeafGreen EX-Team-Rocket-Returns "
          "EX-Deoxys EX-Emerald EX-Unseen-Forces EX-Delta-Species EX-Legend-Maker EX-Holon-Phantoms EX-Crystal-Guardians EX-Dragon-Frontiers "
          "EX-Power-Keepers Diamond-Pearl Mysterious-Treasures Secret-Wonders Great-Encounters Majestic-Dawn Legends-Awakened Stormfront Platinum "
          "Rising-Rivals Supreme-Victors Arceus HeartGold-SoulSilver Unleashed Undaunted Triumphant Call-of-Legends Black-White Emerging-Powers "
          "Noble-Victories Next-Destinies Dark-Explorers Dragons-Exalted Boundaries-Crossed Plasma-Storm Plasma-Freeze Plasma-Blast "
          "Legendary-Treasures XY Flashfire Furious-Fists Phantom-Forces"),
    (328, "Primal-Clash"), (362, "Roaring-Skies"), (492, "Team-Up"),
)


def _connues():
    return {nom: [-COTE * (case % PAR_LIGNE), -COTE * (case // PAR_LIGNE)]
            for debut, noms in SUITES for case, nom in enumerate(noms.split(), debut)}


def _lire():
    try:
        d = json.loads(APPRIS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    return {"url": d.get("url") or URL, "vues": d.get("vues") or {}, "positions": d.get("positions") or {}}


def _dans_la_page(html):
    """(adresse de l'image, {série: [x, y]}) d'une page Cardmarket enregistrée."""
    from bs4 import BeautifulSoup
    adresse, positions = MOTIF.search(html), {}
    if not adresse:
        return "", {}
    for e in BeautifulSoup(html, "lxml").select('[style*="expicons"]'):
        m = re.search(r"background-position:\s*(-?\d+)(?:px)?\s+(-?\d+)(?:px)?", e["style"])
        parent, series = e, set()
        for _ in range(6):                     # la série est dans le lien le plus proche, s'il n'y en a qu'un
            parent = parent.parent
            if parent is None or series:
                break
            liens = [parent.get("href") or "", *(a["href"] for a in parent.select("a[href]"))]
            series = {s.group(1) for s in (re.search(r"/Expansions/([^/?#]+)", x) for x in liens) if s}
        if m and len(series) == 1:
            positions[series.pop()] = [int(m.group(1)), int(m.group(2))]
    return "https:" + adresse.group(0), positions


def positions():
    """{série: [x, y]} ; vide tant que l'image n'est pas là. Lit au passage les pages enregistrées depuis la dernière fois."""
    with _verrou:
        d, change = _lire(), False
        for page in sorted(RACINE.glob("*.html"), key=lambda p: p.stat().st_mtime):
            date = page.stat().st_mtime_ns
            if page.name == "cockpit.html" or d["vues"].get(page.name) == date:
                continue
            try:
                url, trouvees = _dans_la_page(page.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                continue
            d["vues"][page.name], change = date, True
            d["positions"].update(trouvees)
            if url and url != d["url"]:        # le site a refait son image : l'ancienne ne correspond plus
                d["url"] = url
                IMAGE.unlink(missing_ok=True)
        if change:
            DOSSIER.mkdir(parents=True, exist_ok=True)
            APPRIS.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        return {**_connues(), **d["positions"]} if IMAGE.exists() else {}


def completer():
    """Télécharge l'image si elle manque. Sans elle, le cockpit montre le code de la série : ce n'est jamais une raison d'arrêter."""
    positions()
    if IMAGE.exists():
        return
    try:
        with urllib.request.urlopen(urllib.request.Request(_lire()["url"], headers={"User-Agent": "Mozilla/5.0"}), timeout=20) as r:
            octets = r.read(POIDS_MAX + 1)
        if not octets.startswith(b"\x89PNG\r\n\x1a\n") or len(octets) > POIDS_MAX:
            raise ValueError
        DOSSIER.mkdir(parents=True, exist_ok=True)
        provisoire = IMAGE.with_suffix(".tmp")
        provisoire.write_bytes(octets)
        provisoire.replace(IMAGE)
        print("Logos des séries téléchargés.")
    except (OSError, ValueError):
        print("Logos des séries indisponibles : j'affiche leur code à la place.")
