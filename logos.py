# -*- coding: utf-8 -*-
"""
Logos des séries. Cardmarket les range tous dans une seule image, et la page de ses extensions dit où se trouve chacun.

logos.json, livré avec le programme, donne ces positions. L'image n'est pas livrée : elle est téléchargée une fois dans
Panier/logos. Quand une de tes cartes vient d'une série plus récente que logos.json, la page des extensions est enregistrée par
le Ctrl+S automatique du relevé, au début d'une lecture de tes ventes ou de tes commandes, et relue ici. Une fois par mois au plus.
"""
import json
import re
import shutil
import threading
import time
import urllib.request
import webbrowser
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

RACINE = Path(__file__).resolve().parent
LIVRES = RACINE / "logos.json"                 # {"date", "url", "positions": {série: [x, y]}}
DOSSIER = RACINE / "Panier" / "logos"
IMAGE = DOSSIER / "expicons.png"
APPRIS = DOSSIER / "appris.json"               # pareil, lu sur ce PC, avec "image" (adresse de l'image gardée) et "essai" (date du dernier)
PAGE = "https://www.cardmarket.com/en/Pokemon/Expansions"
MOTIF = re.compile(r"//static\.cardmarket\.com/img/\w+/expansionicons/expicons\.png")
POIDS_MAX = 10_000_000
ATTENTE_ESSAI = timedelta(days=30)
_verrou = threading.Lock()


def _lire(chemin):
    try:
        d = json.loads(chemin.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    return {"date": "", "url": "", "positions": {}, "image": "", "essai": "", **(d if isinstance(d, dict) else {})}


def _noter(**choses):
    with _verrou:
        DOSSIER.mkdir(parents=True, exist_ok=True)
        provisoire = APPRIS.with_suffix(".tmp")
        provisoire.write_text(json.dumps({**_lire(APPRIS), **choses}, ensure_ascii=False), encoding="utf-8")
        provisoire.replace(APPRIS)


def _actuels():
    """(adresse de l'image, {série: [x, y]}) : les plus récents l'emportent, livrés ou appris."""
    vieux, recents = sorted((_lire(LIVRES), _lire(APPRIS)), key=lambda d: d["date"])
    return recents["url"] or vieux["url"], {**vieux["positions"], **recents["positions"]}


def positions():
    """{série: [x, y]} ; vide tant que l'image n'est pas là."""
    return _actuels()[1] if IMAGE.exists() else {}


def lire_page(html):
    """(adresse de l'image, {série: [x, y]}) de la page des extensions."""
    from bs4 import BeautifulSoup
    adresse, trouvees = MOTIF.search(html), {}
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
            trouvees[series.pop()] = [int(m.group(1)), int(m.group(2))]
    return "https:" + adresse.group(0), trouvees


def telecharger():
    """Télécharge l'image si elle manque ou si le site l'a refaite. Renvoie vrai si elle est à jour."""
    adresse = _actuels()[0]
    if IMAGE.exists() and (_lire(APPRIS)["image"] or _lire(LIVRES)["url"]) == adresse:
        return True
    try:
        with urllib.request.urlopen(urllib.request.Request(adresse, headers={"User-Agent": "Mozilla/5.0"}), timeout=20) as r:
            octets = r.read(POIDS_MAX + 1)
        if not octets.startswith(b"\x89PNG\r\n\x1a\n") or len(octets) > POIDS_MAX:
            raise ValueError
        DOSSIER.mkdir(parents=True, exist_ok=True)
        provisoire = IMAGE.with_suffix(".tmp")
        provisoire.write_bytes(octets)
        provisoire.replace(IMAGE)
        _noter(image=adresse)
        print("Logos des séries téléchargés.")
        return True
    except (OSError, ValueError):
        return False


def _enregistrer_page(automate, scrap, pause):
    """La page des extensions, enregistrée au premier plan par Ctrl+S ; "" si ça n'a pas marché."""
    fichier = DOSSIER / "extensions.html"
    DOSSIER.mkdir(parents=True, exist_ok=True)
    fichier.unlink(missing_ok=True)
    webbrowser.open_new_tab(PAGE)
    page, html = SimpleNamespace(nom="Extensions", chemin="/Pokemon/Expansions", url=PAGE), ""
    try:
        fin = time.monotonic() + 60
        def attendre():
            if time.monotonic() > fin:
                raise TimeoutError
            pause()
        if not scrap.attendre_fiche(automate, [page], attendre):
            return ""
        while not automate.prete():
            attendre()
        if automate.enregistrer(fichier):
            taille = -1
            while not fichier.exists() or fichier.stat().st_size != taille or not taille:
                taille = fichier.stat().st_size if fichier.exists() else -1
                attendre()
                time.sleep(0.7)
            html = fichier.read_text(encoding="utf-8", errors="replace")
        automate.fermer_onglet()
    except (TimeoutError, OSError):
        pass
    finally:
        fichier.unlink(missing_ok=True)
        for d in DOSSIER.glob("extensions*"):  # le dossier d'images que le navigateur ajoute
            if d.is_dir():
                shutil.rmtree(d, ignore_errors=True)
    return html


def preparer(series, automate, scrap, pause):
    """À appeler session ouverte, avant le travail en arrière-plan : complète les logos de ces séries. N'arrête jamais le travail."""
    a_jour = telecharger()
    manquent = {s for s in series if s} - set(_actuels()[1])
    essai = _lire(APPRIS)["essai"]
    if a_jour and not manquent or essai > (date.today() - ATTENTE_ESSAI).isoformat():
        return
    print("Nouvelle série : je lis une fois la page des extensions pour son logo. Ne touche à rien quelques secondes.")
    _noter(essai=date.today().isoformat())
    adresse, trouvees = lire_page(_enregistrer_page(automate, scrap, pause))
    if len(trouvees) < 100:                    # la vraie page en a des centaines
        print("Logos non mis à jour : j'affiche le nom de la série à la place, et je réessaierai dans un mois.")
        return
    _noter(date=date.today().isoformat(), url=adresse, positions=trouvees)
    telecharger()
    print(f"Logos à jour : {len(trouvees)} séries.")


def series(liens):
    """Les séries de ces adresses de cartes."""
    return {m.group(1) for m in (re.search(r"/Products/\w+/([^/?#]+)/", x) for x in liens) if m}
