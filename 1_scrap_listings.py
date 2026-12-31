# -*- coding: utf-8 -*-
"""
Script 1 : récupère les listings Cardmarket et les range dans Panier/listings.csv

  double-clic sur Cardmarket.bat        ouvre le cockpit dans le navigateur (cockpit.py)
  python 1_scrap_listings.py            menu dans la console, en secours
  python 1_scrap_listings.py SOURCE     sans menu

SOURCE est au choix :
  - une liste Wants : https://www.cardmarket.com/en/Pokemon/Wants/12345678
  - un fichier .txt, .csv ou .xlsx contenant des URL de cartes. Les filtres de l'URL
    (language, minCondition, isReverseHolo) sont respectés. Quantité, prix maximum et nom
    facultatifs : URL;2 ou URL;2;max=3,50;# Meowth (30C 144)
  - un dossier contenant de tels fichiers
Une liste Wants est d'abord recopiée dans Panier/wants_<numéro>.txt, puis traitée comme un fichier.
Chaque source relevée est gardée dans Panier/listes.json : tu peux en suivre plusieurs à la fois.

Les pages s'ouvrent deux par deux dans ton navigateur par défaut, avec ta session habituelle. Le script
lit les offres affichées par l'accessibilité de Windows (ce qu'utilise un lecteur d'écran), sans rien
télécharger, complète le CSV et ferme l'onglet. Les offres sont triées par prix : il clique sur
« afficher plus » jusqu'à dépasser l'offre la moins chère de plus du prix d'une lettre suivie, car
au-delà commander la moins chère à part revient moins cher (--toutes-offres pour tout lire).
Cette limite se règle liste par liste dans le cockpit : pour comparer les états entre eux, mieux vaut tout
lire. C'est le réglage de départ des listes qui acceptent d'autres états que MT et NM.
La liste Wants est lue de la même façon. Si une lecture directe ne marche pas, le script passe tout seul
au Ctrl+S. Au tout premier relevé, une carte est lue des deux façons pour vérifier la lecture directe ; si
elles diffèrent, une deuxième carte est vérifiée, puis tout le relevé se fait par Ctrl+S et le détail va
dans Panier/lecture_directe.log. Une fois vérifiée, la lecture directe n'est contrôlée de nouveau que si
elle se met à échouer ou à rendre des offres incomplètes (Panier/lecture_verifiee.txt garde ce résultat).
Il a besoin du clavier et de la fenêtre du navigateur : laisse le PC tranquille pendant ce temps.
Il ne tape rien tant que la bonne page n'est pas affichée. Si le site demande une vérification ou une
connexion, fais-la et rafraîchis la page : il attend sans limite de temps et reprend tout seul.
Depuis le cockpit, le relevé peut continuer en arrière-plan : la connexion, les listes et la première
carte se lisent au premier plan, puis une fenêtre à part, rangée au bord de l'écran, relève les suivantes sans
clavier ni souris. Une notification Windows prévient s'il faut revenir (page bloquée, Ctrl+S nécessaire).
Avec --manuel, c'est toi qui cliques sur « afficher plus », puis fais Ctrl+S et Entrée sur chaque page.
Seules les offres des vendeurs de ton pays sont gardées, sauf si tu acceptes l'international (Réglages du cockpit).
Le CSV contient les cartes de toutes tes listes ; une carte présente dans plusieurs n'est relevée qu'une
fois. Si tu t'arrêtes, relance : les cartes relevées depuis moins de 24 h ne sont pas redemandées (sauf
--tout).

Ensuite : python 2_optimiser_panier.py

Installation : python -m pip install beautifulsoup4 lxml openpyxl
"""
import argparse
import contextlib
import csv
import ctypes
import json
import os
import queue
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from collections import Counter, defaultdict
from ctypes import wintypes
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from html import unescape
from itertools import count
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qsl, quote, unquote

from bs4 import BeautifulSoup

import pays as lieux

DOSSIER = Path(__file__).resolve().parent / "Panier"
LISTINGS = DOSSIER / "listings.csv"
FRAIS_CSV = DOSSIER / "frais_port.csv"
DIAGNOSTIC = DOSSIER / "lecture_directe.log"     # différences entre lecture directe et Ctrl+S
ILLISIBLE = DOSSIER / "offre_illisible.log"      # dernier exemple d'offre que le script n'a pas su lire
DERNIERE_SOURCE = DOSSIER / "derniere_source.txt"
HISTORIQUE = DOSSIER / "historique.db"            # durée de vie de chaque offre, relevé après relevé
LISTES = DOSSIER / "listes.json"                  # les listes suivies et leurs cartes
COLONNES = ["Carte", "Quantité voulue", "Vendeur", "Etat", "Langue", "Reverse", "Prix", "Stock",
            "Conforme", "Suivi seul", "Ventes", "Commentaire", "Coupé", "Relevé le", "Lien", "Pays", "Zone"]
FORMAT_DATE = "%d/%m/%Y %H:%M"

ATTENTE_CONNEXION = 30         # secondes laissées pour se connecter après l'ouverture de la première page
PATIENCE = 300                 # secondes d'attente d'une page avant de passer à la suivante
STABILITE = 3                  # secondes d'affichage sans changement avant le Ctrl+S automatique
ESSAIS = 2                     # nombre de Ctrl+S automatiques par page
DELAI_FICHIER = 30             # secondes laissées au navigateur pour écrire la page
ECHECS_MAX = 2                 # pages ratées d'affilée avant l'arrêt du mode automatique
CLICS_MAX = 60                 # clics sur « afficher plus » par carte, au maximum
VERIFICATIONS = 2              # cartes lues des deux façons avant de renoncer à la lecture directe
PRECHARGE = 2                  # fiches ouvertes à la fois : celle qu'on lit et la suivante
LETTRE_DEFAUT = 2.52           # prix d'une lettre suivie si frais_port.csv n'existe pas encore
OFFRES_MAX = 300               # Cardmarket n'affiche jamais plus d'offres que ça
OFFRES_PAR_PAGE = 50           # offres affichées par Cardmarket avant le premier « afficher plus »
DELAI_ALERTE = 30              # secondes sans la bonne page avant de prévenir par une notification
TITRE_RELAIS = "Relevé des cartes"     # page du cockpit qui mène d'une carte à la suivante, sans « Cardmarket » dedans
LISERE = 12                    # pixels laissés à l'écran par la fenêtre rangée : entièrement cachée, elle s'endormirait
NAVIGATEURS = {"msedge.exe", "chrome.exe", "firefox.exe", "brave.exe", "opera.exe", "vivaldi.exe"}
RELU_H = 6                     # pendant un ajout au panier, une carte relevée depuis moins longtemps n'est pas relue
FRAICHEUR_H = 24               # une carte relevée depuis moins longtemps n'est pas redemandée

BASE = "https://www.cardmarket.com"

ETATS = ["MT", "NM", "EX", "GD", "LP", "PL", "PO"]   # du meilleur au moins bon
ETATS_NOMS = {
    "mint": "MT", "near mint": "NM", "excellent": "EX", "good": "GD",
    "light played": "LP", "played": "PL", "poor": "PO",
}
LANGUES = {   # libellé -> (nom affiché, code dans l'URL Cardmarket)
    "english": ("Anglais", 1), "anglais": ("Anglais", 1),
    "french": ("Français", 2), "français": ("Français", 2),
    "german": ("Allemand", 3), "allemand": ("Allemand", 3),
    "spanish": ("Espagnol", 4), "espagnol": ("Espagnol", 4),
    "italian": ("Italien", 5), "italien": ("Italien", 5),
}
PAYS_FRANCE = 12               # dans l'identifiant des cartes ; le filtre ouvert vient de lieux.adresse()


@dataclass
class Souhait:
    nom: str
    chemin: str                 # ex. "30th-Celebration/Meowth-V2-30C143"
    quantite: int
    langues: set                # vide = toutes
    etat_min: str               # "" = tous
    reverse: str                # "Yes", "No" ou "Any"
    prix_max: float             # 0 = pas de limite
    codes_langue: list = field(default_factory=list)
    requete: str = ""           # filtres d'origine quand la carte vient d'un fichier d'URL

    @property
    def url(self):
        """Adresse avec les filtres : sert aussi d'identifiant de la carte dans le CSV."""
        params = [f"sellerCountry={PAYS_FRANCE}"]
        if self.requete:
            params += [p for p in self.requete.split("&") if p and not p.lower().startswith("sellercountry=")]
        else:
            if self.codes_langue:
                params.append("language=" + ",".join(map(str, self.codes_langue)))
            if self.etat_min:
                params.append(f"minCondition={ETATS.index(self.etat_min) + 1}")
            if self.reverse != "Any":
                params.append(f"extra[isReverseHolo]={self.reverse[0]}")
        return f"{BASE}/en/Pokemon/Products/Singles/{self.chemin}?{'&'.join(params)}"


# ---------------------------------------------------------------- lecture des pages enregistrées

def lire(path):
    return path.read_text(encoding="utf-8", errors="replace")


def prix_en_nombre(texte):
    m = re.search(r"\d[\d.\s\xa0]*(?:,\d+)?", texte or "")
    if not m:
        return None
    return float(re.sub(r"[.\s\xa0]", "", m.group(0)).replace(",", "."))


def etat_depuis(el):
    if el is None:
        return ""
    for tag in [el, *el.select("[class*='condition-']")]:
        for c in tag.get("class", []):
            code = c.removeprefix("condition-").upper()
            if c.startswith("condition-") and code in ETATS:
                return code
    badge = el.select_one(".badge") or el
    texte = badge.get_text(strip=True)
    return texte.upper() if texte.upper() in ETATS else ETATS_NOMS.get(texte.lower(), "")


def libelles(el):
    """Tous les textes d'info-bulle présents dans un bloc."""
    for tag in [el, *el.find_all(True)]:
        for attr in ("title", "aria-label", "data-original-title", "data-bs-original-title"):
            if tag.get(attr):
                yield tag[attr].strip()


def lire_wants(path):
    soup = BeautifulSoup(lire(path), "lxml")
    souhaits, alertes = [], []
    for case in soup.select("tr input[data-id-want]"):
        tr = case.find_parent("tr")
        a = tr.select_one('td.name a[href*="/Products/Singles/"]')
        if not a:
            alertes.append(f"Ligne ignorée (pas une carte à l'unité) : {tr.get_text(' ', strip=True)[:60]}")
            continue
        nom = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
        chemin = re.search(r"/Products/Singles/([^?#]+)", a["href"]).group(1)

        langues, codes = set(), []
        for lib in libelles(tr.select_one("td.languages")):
            if lib.lower() in LANGUES:
                nom_l, code = LANGUES[lib.lower()]
                if nom_l not in langues:
                    langues.add(nom_l)
                    codes.append(code)

        # colonnes à trois choix, dans l'ordre : reverse, signée, 1re édition, altérée
        ternaires = [td.get_text(strip=True) for td in tr.select("td.ternary-header")]
        reverse = {"y": "Yes", "yes": "Yes", "oui": "Yes", "n": "No", "no": "No", "non": "No"}.get(
            ternaires[0].lower() if ternaires else "", "Any")
        for titre, val in zip(("signée", "1re édition", "altérée"), ternaires[1:]):
            if val.lower() not in ("any", "tous", "toutes", "indifférent", ""):
                alertes.append(f"{nom} : le critère « {titre} = {val} » n'est pas vérifié, contrôle avant d'acheter.")

        quantite = tr.select_one("td.amount")
        prix = tr.select_one("td.buyPrice")
        souhaits.append(Souhait(
            nom=nom, chemin=chemin,
            quantite=int(quantite.get("data-amount") or 1) if quantite else 1,
            langues=langues, etat_min=etat_depuis(tr.select_one("td.condition .article-condition")),
            reverse=reverse, prix_max=prix_en_nombre(prix.get_text(strip=True)) or 0 if prix else 0,
            codes_langue=codes,
        ))
    return souhaits, alertes


def chemin_de_page(html):
    """Retrouve la carte d'une fiche enregistrée grâce à l'adresse canonique ou aux liens de changement de langue."""
    trouves = re.findall(
        r'cardmarket\.com/(?:en|fr|de|es|it)/Pokemon/Products/Singles/([^"\'?#<>\s&]+/[^"\'?#<>\s&]+)', html)
    return Counter(trouves).most_common(1)[0][0] if trouves else None


def maximum_atteint(html):
    """Le message « nombre maximum de résultats » est-il affiché (présent mais caché sinon) ?"""
    notice = re.search(r"""<[^>]*\bid=["']MaxResultsReachedNotice["'][^>]*>""", html)
    return bool(notice) and "d-none" not in notice.group(0)


def est_conforme(s, prix, etat, langue, reverse):
    """L'offre respecte-t-elle les critères voulus ? Une langue illisible est laissée passer."""
    return not (
        s.etat_min and (not etat or ETATS.index(etat) > ETATS.index(s.etat_min))
        or s.langues and langue and langue not in s.langues
        or s.reverse != "Any" and reverse != (s.reverse == "Yes")
        or s.prix_max and prix > s.prix_max)


def propre(commentaire):
    """Commentaire du vendeur sur une ligne, sans ce qu'Excel prendrait pour une formule au début."""
    return " ".join(commentaire.split()).lstrip("=+-@ ")[:300]


def ligne_offre(s, vendeur, prix, etat, langue, reverse, suivi, ventes, stock, maintenant, commentaire=""):
    return {
        **ligne_vide(s), "Vendeur": vendeur, "Etat": etat or "?", "Langue": langue or "?",
        "Reverse": "oui" if reverse else "non", "Prix": f"{prix:.2f}".replace(".", ","), "Stock": stock,
        "Conforme": "oui" if est_conforme(s, prix, etat, langue, reverse) else "non",
        "Suivi seul": "oui" if suivi else "non", "Ventes": ventes, "Commentaire": propre(commentaire),
        "Relevé le": maintenant}


NOTES = {"outstanding", "very good", "good", "average", "bad", "this seller has not enough sales to get a rating"}


def sans_icones(jetons):
    """Retire les icônes du site, que le navigateur transmet comme des caractères d'une police spéciale."""
    propres = [(re.sub(r"[\ue000-\uf8ff]", "", texte).strip(), *reste) for texte, *reste in jetons]
    return [j for j in propres if j[0]]


def analyser_jetons(jetons, s, partout=False):
    """
    Lit les offres dans les éléments affichés, [(texte, lien, type)] dans l'ordre de la page.
    Une offre = note, ventes, pays, vendeur (lien /Users/), état, langue, prix, stock.
    Renvoie (lignes de CSV sans ligne vide, offres écartées par motif, prix de toutes les offres ou None).
    partout : garde tous les pays, et ajoute à chaque ligne « Pays », « Moi » (mon offre) et « Special » (signée, altérée...).
    """
    jetons = sans_icones(jetons)
    lignes, ecartees, tous, maintenant, moi_r = [], Counter(), [], datetime.now().strftime(FORMAT_DATE), lieux.lire()
    pays_i = [i for i, (texte, *_) in enumerate(jetons) if re.match(r"item location\s*:", texte, re.I)]
    # le pays est suivi du lien du vendeur ; l'offre va jusqu'au pays suivant
    debuts = [i for n, i in enumerate(pays_i)
              if any("/Users/" in lien for _, lien, *_ in jetons[i:min([i + 6, *pays_i[n + 1:n + 2]])])]
    for n, i in enumerate(debuts):
        fin = debuts[n + 1] if n + 1 < len(debuts) else len(jetons)
        bloc = jetons[i:fin]
        vendeur = next(texte for texte, lien, *_ in bloc if "/Users/" in lien)
        # les ventes sont le premier nombre après la note, juste avant le pays
        avant, ventes = jetons[max(0, i - 14):i], ""
        note = max((k for k, (texte, *_) in enumerate(avant) if texte.lower() in NOTES), default=None)
        if note is not None:
            m = re.match(r"(\d+)\s*([KM]?)\b", " ".join(texte for texte, *_ in avant[note + 1:note + 4]))
            if m:
                ventes = str(int(m.group(1)) * {"": 1, "K": 1000, "M": 1000000}[m.group(2)])
        etat = langue = ""
        prix = stock = None
        reverse = suivi = inachetable = moi = special = False
        textes, infobulles = [], []            # commentaire du vendeur : un texte, ou une icône si la fenêtre est étroite
        for texte, _, genre in bloc:
            bas = texte.lower()
            if not etat and texte in ETATS:
                etat = texte
            elif etat and not langue and bas in LANGUES:
                langue = LANGUES[bas][0]
            elif "reverse holo" in bas and prix is None:
                reverse = True
            elif "tracked shipping" in bas and "only" in bas or "untracked shipping is not eligible" in bas:
                suivi = True
            elif bas.startswith("you cannot buy"):
                inachetable = True
            elif genre == "Group" and bas == "edit":
                moi = True
            elif prix is None and re.fullmatch(r"\d[\d.\s]*,\d\d\s*€", texte):
                prix = prix_en_nombre(texte)
            elif prix is not None and stock is None and re.fullmatch(r"\d+", texte):
                stock = texte
            elif langue and prix is None and not texte.startswith("<img") and bas not in LANGUES:
                if genre == "Text":
                    textes.append(texte)
                elif genre == "Group" and not re.fullmatch(r"(first|1st) edition|signed|altered|playset|foil", bas):
                    infobulles.append(texte)
                elif genre == "Group":
                    special = True
        tous.append(prix)
        pays = bloc[0][0].split(":", 1)[1].strip()
        if not prix:
            ecartees["sans prix lisible"] += 1
        elif not partout and not lieux.accepte(pays, moi_r):
            ecartees["d'un autre pays"] += 1
        elif inachetable:
            ecartees["non vendue(s) chez toi"] += 1
        else:
            lignes.append(ligne_offre(s, vendeur, prix, etat, langue, reverse, suivi, ventes, stock or "1", maintenant,
                                      " ".join(textes) or " ".join(dict.fromkeys(infobulles))))
            lignes[-1]["Pays"] = pays
            if partout:
                lignes[-1].update(Moi=moi, Special=special)
    return lignes, ecartees, tous


def deconnecte(jetons):
    """La page propose-t-elle de se connecter ?"""
    return any("/Login" in lien or texte.lower() in ("log in", "login", "sign up") for texte, lien, *_ in jetons)


def connecte(jetons):
    """La page montre-t-elle un compte ouvert ?"""
    return not deconnecte(jetons) and any(
        re.search(r"/(User_Logout|Account|ShoppingCart)\b", lien) for _, lien, *_ in jetons)


def analyser_wants(jetons):
    """
    Lit une liste Wants dans les éléments affichés. Une ligne = quantité, carte (lien), extension, langues,
    état, quatre critères Any/Y/N, prix maximum, alerte Y/N. Renvoie (souhaits, alertes) comme lire_wants(),
    ou None si une ligne ne se lit pas complètement : mieux vaut alors passer par Ctrl+S.
    """
    jetons = sans_icones(jetons)
    cartes = [i for i, (texte, lien, *_) in enumerate(jetons)
              if texte and "/Products/" in lien and any(re.fullmatch(r"\d+", x[0]) for x in jetons[max(0, i - 4):i])]
    souhaits, alertes = [], []
    for n, i in enumerate(cartes):
        nom, lien, *_ = jetons[i]
        m = re.search(r"/Products/Singles/([^?#]+)", lien)
        if not m:
            alertes.append(f"Ligne ignorée (pas une carte à l'unité) : {nom[:60]}")
            continue
        ligne = jetons[i + 1:cartes[n + 1] if n + 1 < len(cartes) else i + 60]
        quantite = next(int(x[0]) for x in reversed(jetons[max(0, i - 4):i]) if re.fullmatch(r"\d+", x[0]))
        ou_etat = next((k for k, x in enumerate(ligne) if x[0] in ETATS), None)
        # les cellules répètent leur contenu : seuls les textes comptent
        criteres = [(k, x[0].lower()) for k, x in enumerate(ligne) if x[2] == "Text"
                    and x[0].lower() in ("any", "y", "n", "yes", "no")]
        if len(criteres) != 5 or ou_etat is not None and ou_etat > criteres[0][0]:
            return None
        langues, codes = set(), []
        for texte, *_ in ligne[:criteres[0][0] if ou_etat is None else ou_etat]:
            if texte.lower() in LANGUES:
                nom_l, code = LANGUES[texte.lower()]
                if nom_l not in langues:
                    langues.add(nom_l)
                    codes.append(code)
        for titre, (_, val) in zip(("signée", "1re édition", "altérée"), criteres[1:4]):
            if val != "any":
                alertes.append(f"{nom} : le critère « {titre} = {val} » n'est pas vérifié, contrôle avant d'acheter.")
        prix = next((prix_en_nombre(x[0]) for x in ligne[criteres[3][0]:criteres[4][0]]
                     if re.fullmatch(r"\d[\d.\s]*,\d\d\s*€", x[0])), None)
        souhaits.append(Souhait(
            nom=re.sub(r"\s+", " ", nom), chemin=m.group(1), quantite=quantite, langues=langues,
            etat_min=ligne[ou_etat][0] if ou_etat is not None else "",
            reverse={"a": "Any", "y": "Yes", "n": "No"}[criteres[0][1][0]], prix_max=prix or 0, codes_langue=codes))
    return (souhaits, alertes) if cartes else None


def prix_lettre():
    """Prix d'une lettre suivie d'une carte envoyée depuis mon pays, d'après la grille de port."""
    if lieux.lire()["pays"] != lieux.FRANCE:
        return lieux.lettre_suivie(lieux.lire()["pays"]) or LETTRE_DEFAUT
    try:
        prix = [prix_en_nombre(x["Affranchissement"]) + prix_en_nombre(x["Emballage"])
                for x in csv.DictReader(lire_texte(FRAIS_CSV), delimiter=";") if x["Suivi"].strip().lower() == "oui"]
        return round(min(prix), 2)
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        return LETTRE_DEFAUT


def assez_lu(lignes, tous, s, lettre):
    """
    Les offres suivantes sont-elles inutiles ? Oui si la dernière affichée dépasse de plus d'une lettre
    le prix auquel on peut déjà avoir la quantité voulue. Ne vaut que si la page est triée par prix.
    Une offre étrangère compte avec la lettre de son pays : la moins chère de la page n'est pas toujours la moins chère livrée.
    """
    if not tous or None in tous or tous != sorted(tous):
        return False
    chez_moi, lettres, livrees = lieux.lire()["pays"], {}, []
    for x in lignes:
        if x["Conforme"] == "oui":
            p = x.get("Pays") or chez_moi
            if p not in lettres:
                lettres[p] = lettre if p == chez_moi else lieux.lettre_suivie(p)
            if lettres[p] is not None:         # sans tarif, l'offre ne sera pas proposée
                livrees.append((prix_en_nombre(x["Prix"]) + lettres[p], int(x["Stock"])))
    reste = s.quantite
    for cout, stock in sorted(livrees):
        reste -= stock
        if reste <= 0:
            return tous[-1] > cout
    return False


def lecture_saine(lignes, ecartees):
    """
    Les offres lues sont-elles complètes ? Si le site change sa page, les prix, états ou ventes manquent en masse : mieux vaut alors le Ctrl+S que des données fausses.
    """
    nombre = len(lignes) + sum(ecartees.values())
    manques = ecartees["sans prix lisible"] + sum(
        x["Etat"] == "?" or x["Ventes"] == "" for x in lignes)
    return manques <= nombre * 0.05


def differences(directes, enregistrees):
    """Écarts entre la lecture directe et celle du Ctrl+S (au-delà de 1000, les ventes sont arrondies)."""
    def cle(x):
        ventes = int(x["Ventes"]) if x["Ventes"] else -1
        return (*(x[k] for k in ("Vendeur", "Prix", "Etat", "Langue", "Reverse", "Stock", "Conforme", "Suivi seul")),
                ventes if ventes < 1000 else 1000)
    a, b = (Counter(cle(x) for x in lot if x["Vendeur"]) for lot in (directes, enregistrees))
    return [f"lecture directe seule : {x}" for x in a - b] + [f"Ctrl+S seul : {x}" for x in b - a]


def lire_offres(html, s):
    """Renvoie (une ligne de CSV par offre d'un pays accepté, conforme ou non ; nb d'offres écartées par motif)."""
    lignes, ecartees, maintenant, moi_r = [], Counter(), datetime.now().strftime(FORMAT_DATE), lieux.lire()
    deja = set()

    def illisible(motif):
        ecartees[motif] += 1
        ILLISIBLE.write_text(f"{motif} : {s.nom}\n{s.url}\n\n{art}", encoding="utf-8")

    for art in BeautifulSoup(html, "lxml").select("div.article-row"):
        if art.get("id"):                      # même offre chargée deux fois par « afficher plus »
            if art["id"] in deja:
                continue
            deja.add(art["id"])
        a = art.select_one(".seller-name a[href*='/Users/']")
        # l'icône « envoi suivi uniquement » porte la même classe que le prix : on prend le premier avec un montant
        prix = next((x for x in (prix_en_nombre(el.get_text(strip=True)) for el in art.select(".color-primary"))
                     if x), None)
        if not a or not prix:
            illisible("sans vendeur ou prix lisible")
            continue
        etat = etat_depuis(art.select_one(".article-condition"))
        langue = pays = ventes = ""
        reverse = suivi = inachetable = False
        for lib in libelles(art):
            bas = lib.lower()
            if bas in LANGUES:
                langue = LANGUES[bas][0]
            elif "reverse holo" in bas:
                reverse = True
            elif "tracked shipping" in bas and "only" in bas or "untracked shipping is not eligible" in bas:
                suivi = True
            elif bas.startswith("you cannot buy"):
                inachetable = True
            m = re.match(r"([\d.,\s]+)sales\b", bas)
            if m:
                ventes = re.sub(r"\D", "", m.group(1))
            m = re.match(r"(?:item location|article situé|localisation|lieu)[^:]*:\s*(.+)", lib, re.I)
            if m:
                pays = m.group(1).strip()
        if not pays:
            illisible("sans pays lisible")
            continue
        if not lieux.accepte(pays, moi_r):
            ecartees["d'un autre pays"] += 1
            continue
        if inachetable:
            ecartees["non vendue(s) chez toi"] += 1
            continue
        stock_el = art.select_one(".item-count")
        mot = art.select_one(".product-comments .text-truncate")
        bulle = art.select_one(".product-comments [aria-label]")
        m = re.search(r"\d+", stock_el.get_text() if stock_el else "")
        lignes.append(ligne_offre(s, a.get_text(strip=True), prix, etat, langue, reverse, suivi, ventes,
                                  m.group(0) if m else "1", maintenant,
                                  mot.get_text(" ", strip=True) if mot else bulle["aria-label"] if bulle else ""))
        lignes[-1]["Pays"] = pays
    return lignes or [{**ligne_vide(s), "Relevé le": maintenant}], ecartees


# ---------------------------------------------------------------- source des cartes

def lire_texte(path):
    """Lignes d'un fichier texte, y compris réenregistré par Excel (cp1252)."""
    brut = path.read_bytes()
    try:
        return brut.decode("utf-8-sig").splitlines()
    except UnicodeDecodeError:
        return brut.decode("cp1252", errors="replace").splitlines()


def lignes_fichier(path):
    """Lignes de texte d'un .txt/.csv, ou d'un .xlsx (cellules jointes par « ; », liens compris)."""
    if path.suffix.lower() in (".xlsx", ".xlsm"):
        from openpyxl import load_workbook
        for ws in load_workbook(path, data_only=True):
            for ligne in ws.iter_rows():
                yield ";".join(str(c.hyperlink.target if c.hyperlink and c.hyperlink.target else c.value)
                               for c in ligne if c.value is not None)
        return
    yield from lire_texte(path)


def lire_fichier_urls(path):
    """Une carte par URL différente trouvée dans le fichier."""
    noms_langue = {code: nom for nom, code in LANGUES.values()}
    souhaits, alertes = {}, []
    for ligne in lignes_fichier(path):
        m = re.search(r"""cardmarket\.com/\w\w/Pokemon/Products/Singles/([^\s;,"'<>?#/]+/[^\s;,"'<>?#/]+)"""
                      r"""(?:\?([^\s;"'<>#]*))?"?(?:\s*[;\t]\s*(\d+)\s*(?:;\s*max=([\d.,]+)\s*)?(?:;\s*#\s*(.+?)\s*)?$)?""", ligne)
        if not m:
            if "cardmarket.com" in ligne:
                alertes.append(f"Ligne ignorée (pas une URL de carte à l'unité) : {ligne.strip()[:80]}")
            continue
        chemin, requete, quantite = m.group(1), (m.group(2) or "").rstrip(","), 1
        if m.group(3) and re.match(r'\s*"?https?://', ligne):     # seulement si la ligne est « URL;2 »
            quantite = int(m.group(3))
        param = {k.lower(): v for k, v in parse_qsl(requete)}
        codes = [int(c) for c in param.get("language", "").split(",") if c.isdigit()]
        connus = all(c in noms_langue for c in codes)
        etat = param.get("mincondition", "")
        reverse = next((v for k, v in param.items() if "isreverseholo" in k), "")
        s = Souhait(
            nom=m.group(5) or unquote(chemin.split("/")[1]).replace("-", " "), chemin=chemin, quantite=max(1, quantite),
            # langue sans traduction ici (japonais...) : on s'en remet au filtre du site
            langues={noms_langue[c] for c in codes} if connus else set(),
            etat_min=ETATS[int(etat) - 1] if etat in list("1234567") else "",
            reverse={"Y": "Yes", "N": "No"}.get(reverse.upper(), "Any"),
            prix_max=prix_en_nombre(m.group(4)) or 0,
            codes_langue=codes, requete=requete,
        )
        souhaits.setdefault(s.url, s)
    return list(souhaits.values()), alertes


def ecrire_wants(souhaits, numero):
    """Recopie une liste Wants dans un fichier texte que lire_fichier_urls sait relire."""
    fichier = DOSSIER / f"wants_{numero}.txt"
    lignes = [f"# Liste Wants {numero}, recopiée le {datetime.now().strftime(FORMAT_DATE)} (refaite à chaque relevé)"]
    for s in souhaits:
        prix = f";max={s.prix_max:.2f}".replace(".", ",") if s.prix_max else ""
        lignes.append(f"{s.url};{s.quantite}{prix};# {s.nom}")
    fichier.write_text("\n".join(lignes) + "\n", encoding="utf-8")
    return fichier


def lire_dossier(dossier):
    """Cartes de tous les fichiers du dossier (sans les sous-dossiers), sans doublon."""
    souhaits, alertes = {}, []
    for p in sorted(dossier.iterdir()):
        if (not p.is_file() or p.name.startswith("~$") or p in (LISTINGS, DERNIERE_SOURCE)
                or p.suffix.lower() not in (".txt", ".csv", ".xlsx", ".xlsm")):
            continue
        try:
            cartes, avis = lire_fichier_urls(p)
        except Exception as e:                 # classeur abîmé, protégé ou verrouillé
            alertes.append(f"{p.name} : illisible ({e})")
            continue
        alertes += avis
        if cartes:
            print(f"  {p.name} : {len(cartes)} carte(s)")
        for s in cartes:
            souhaits.setdefault(s.url, s)
    return list(souhaits.values()), alertes


def lire_source(chemin):
    if chemin.is_dir():
        return lire_dossier(chemin)
    return (lire_wants if chemin.suffix.lower() in (".html", ".htm") else lire_fichier_urls)(chemin)


def id_wants(source):
    m = re.search(r"cardmarket\.com/\w\w/Pokemon/Wants/(\d+)", str(source))
    return m.group(1) if m else None


def verifier_source(source):
    """Renvoie la source prête à l'emploi, ou lève ValueError."""
    source = (source or "").strip().strip("\"'")
    if id_wants(source):
        return source
    if source.lower().startswith("http"):
        raise ValueError(f"URL non reconnue : {source}\nAttendu : {BASE}/en/Pokemon/Wants/<numéro>")
    for p in (Path(source).expanduser(), Path(__file__).resolve().parent / source):
        if source and p.exists():
            return str(p.resolve())
    raise ValueError(f"Fichier ou dossier introuvable : {source}" if source else "Aucune source indiquée.")


# ---------------------------------------------------------------- listes suivies

VERROU_LISTES = threading.Lock()               # le relevé et le cockpit modifient tous deux listes.json


def cle_liste(source):
    """Identifiant d'une liste : son numéro Cardmarket, sinon son chemin."""
    return id_wants(source) or str(source)


def lire_listes():
    """
    {identifiant: {"source", "nom", "nom_choisi": renommée à la main ?, "cartes": [{"lien", "nom", "quantite"}]
    ou None si la liste n'a pas encore été lue}}. À la première utilisation, reprend le dernier relevé.
    """
    if LISTES.exists():
        return json.loads(LISTES.read_text(encoding="utf-8"))
    listings = lire_listings()
    if not listings or not DERNIERE_SOURCE.exists():
        return {}
    source = DERNIERE_SOURCE.read_text(encoding="utf-8").strip()
    return {cle_liste(source): {"source": source, "nom": nom_liste(source), "nom_choisi": False, "cartes": [
        {"lien": lien, "nom": x[0]["Carte"], "quantite": int(x[0]["Quantité voulue"] or 1)}
        for lien, x in listings.items()]}}


def modifier_listes(action):
    """Applique action(listes) puis enregistre."""
    with VERROU_LISTES:
        listes = lire_listes()
        resultat = action(listes)
        provisoire = LISTES.with_suffix(".tmp")
        provisoire.write_text(json.dumps(listes, ensure_ascii=False, indent=1), encoding="utf-8")
        for essai in range(20):
            try:
                provisoire.replace(LISTES)
                return resultat
            except PermissionError:            # OneDrive ou l'antivirus lit le fichier : ça ne dure pas
                if essai == 19:
                    raise
                time.sleep(0.25)


def nom_liste(source):
    return f"Wants {id_wants(source)}" if id_wants(source) else Path(source).stem


def nom_depuis_titre(titre):
    """« Dragon | Cardmarket - Edge » -> « Dragon »"""
    m = re.match(r"\s*(.+?)\s*\|\s*Cardmarket", titre or "")
    return m.group(1) if m else ""


def noter_liste(source, souhaits, nom=""):
    """Enregistre le contenu d'une liste (souhaits = None : pas encore lue)."""
    def action(listes):
        liste = listes.setdefault(cle_liste(source), {"nom": nom_liste(source), "nom_choisi": False, "cartes": None})
        liste["source"] = source
        if nom and not liste["nom_choisi"]:
            liste["nom"] = nom
        if souhaits is not None:
            liste["cartes"] = [{"lien": s.url, "nom": s.nom, "quantite": s.quantite} for s in souhaits]
    modifier_listes(action)


def tout_lire(liste):
    """Faut-il lire toutes les offres de cette liste ? Sans choix de ta part : oui si elle accepte d'autres
    états que MT et NM, car il faut alors comparer les états entre eux."""
    if liste.get("tout_lire") is not None:
        return liste["tout_lire"]
    return any((re.search(r"mincondition=(\d)", c["lien"], re.I) or ["", "7"])[1] > "2" for c in liste["cartes"] or [])


def cartes_entieres(listes):
    """Liens des cartes à lire entièrement : il suffit qu'une des listes qui les contiennent le demande."""
    return {c["lien"] for liste in listes.values() if tout_lire(liste) for c in liste["cartes"] or []}


def quantites_voulues(listes):
    """{lien: quantité} toutes listes confondues : une carte présente dans deux listes n'est voulue qu'une fois."""
    voulues = {}
    for liste in listes.values():
        for c in liste["cartes"] or []:
            voulues[c["lien"]] = max(c["quantite"], voulues.get(c["lien"], 0))
    return voulues


# ---------------------------------------------------------------- CSV

def ligne_vide(s):
    """Carte sans offre : garde sa place dans le CSV pour que le script 2 la signale."""
    return {**dict.fromkeys(COLONNES, ""), "Carte": s.nom, "Quantité voulue": s.quantite, "Lien": s.url}


def lire_listings():
    """{lien de la carte: ses lignes} du CSV existant."""
    listings = {}
    if LISTINGS.exists():
        for ligne in csv.DictReader(lire_texte(LISTINGS), delimiter=";"):
            listings.setdefault(ligne.get("Lien"), []).append(ligne)
    return listings


# ---------------------------------------------------------------- historique des prix

"""
Panier/historique.db garde la durée de vie de chaque offre : « debut » est le premier relevé où elle est vue, « vu » le
dernier, « fin » celui où elle a disparu (vendue ou retirée). Un prix changé termine une offre et en commence une autre.
Un relevé où rien ne bouge n'ajoute donc presque rien au fichier.
"""


def date_iso(texte):
    """« 23/12/2026 04:50 » -> « 2026-12-23 04:50 », qui se trie comme un texte."""
    return datetime.strptime(texte, FORMAT_DATE).strftime("%Y-%m-%d %H:%M")


def noter_historique(listings):
    """
    Ajoute à l'historique les relevés de {lien: lignes} qui n'y sont pas encore. Un problème ici n'arrête jamais un
    relevé : il est seulement signalé.
    """
    try:
        with contextlib.closing(sqlite3.connect(HISTORIQUE, timeout=10)) as base, base:
            base.executescript("""
                CREATE TABLE IF NOT EXISTS releves (lien TEXT, date TEXT, PRIMARY KEY (lien, date)) WITHOUT ROWID;
                CREATE TABLE IF NOT EXISTS offres (lien TEXT, vendeur TEXT, etat TEXT, langue TEXT, reverse INTEGER, prix REAL,
                    stock INTEGER, debut TEXT, vu TEXT, fin TEXT);
                CREATE INDEX IF NOT EXISTS par_lien ON offres (lien, fin);""")
            derniers = dict(base.execute("SELECT lien, MAX(date) FROM releves GROUP BY lien"))
            for lien, lignes in listings.items():
                if not lignes or not lignes[0].get("Relevé le"):
                    continue
                date = date_iso(lignes[0]["Relevé le"])
                if date <= derniers.get(lien, ""):
                    continue
                vues = Counter()
                for x in lignes:
                    if x.get("Vendeur"):
                        vues[x["Vendeur"], x["Etat"], x["Langue"], int(x["Reverse"] == "oui"), prix_en_nombre(x["Prix"])] += int(x["Stock"] or 1)
                # une lecture arrêtée avant la fin ne dit rien des offres plus chères
                limite = max((c[4] for c in vues), default=0) if lignes[0].get("Coupé") == "oui" else float("inf")
                for n, *cle in base.execute("SELECT rowid, vendeur, etat, langue, reverse, prix FROM offres WHERE lien = ? AND fin IS NULL",
                                            (lien,)).fetchall():
                    stock = vues.pop(tuple(cle), None)
                    if stock:
                        base.execute("UPDATE offres SET vu = ?, stock = ? WHERE rowid = ?", (date, stock, n))
                    elif cle[4] <= limite:
                        base.execute("UPDATE offres SET fin = ? WHERE rowid = ?", (date, n))
                base.executemany("INSERT INTO offres VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)",
                                 [(lien, *cle, stock, date, date) for cle, stock in vues.items()])
                base.execute("INSERT INTO releves VALUES (?, ?)", (lien, date))
    except (sqlite3.Error, OSError, ValueError) as e:
        print(f"  ! Historique des prix non mis à jour : {e}")


def ecrire_listings(listings):
    """Remplace le CSV d'un coup ; patiente s'il est ouvert dans Excel."""
    provisoire = LISTINGS.with_suffix(".tmp")
    with provisoire.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, COLONNES, delimiter=";", extrasaction="ignore")
        w.writeheader()
        for lignes in listings.values():
            w.writerows(lignes)
    prevenu = False
    while True:
        try:
            provisoire.replace(LISTINGS)
            return
        except PermissionError:
            if not prevenu:
                print(f"! Ferme {LISTINGS.name} (ouvert dans Excel ?) : j'attends pour enregistrer.")
                prevenu = True
            time.sleep(1)


def noter_releve(listings, s, lignes, coupee):
    """Remplace les offres d'une carte dans le CSV et l'historique. coupee : la lecture s'est arrêtée avant la dernière offre."""
    lignes = lignes or [{**ligne_vide(s), "Relevé le": datetime.now().strftime(FORMAT_DATE)}]
    listings[s.url] = [{**x, "Coupé": "oui" if coupee else "non", "Zone": lieux.zone()} for x in lignes]
    ecrire_listings(listings)
    noter_historique({s.url: listings[s.url]})
    return lignes


def souhaits_suivis():
    """{lien: Souhait} de toutes les listes suivies, avec leurs critères, tels que le relevé les lit."""
    listes, suivis = lire_listes(), {}
    voulues = quantites_voulues(listes)
    for cle, liste in listes.items():
        source = str(liste.get("source") or "")
        fichier = DOSSIER / f"wants_{id_wants(source) or cle}.txt" if id_wants(source) or cle.isdigit() else Path(source)
        try:
            cartes = lire_source(fichier)[0] if fichier.exists() else []
        except Exception:                      # classeur ouvert ou abîmé : ses cartes ne sont pas mises à jour
            continue
        for s in cartes:
            if s.url in voulues:
                suivis.setdefault(s.url, replace(s, quantite=voulues[s.url]))
    return suivis


def est_recente(lignes, heures=FRAICHEUR_H):
    if lignes and "Suivi seul" not in lignes[0]:            # relevé d'une ancienne version, incomplet
        return False
    try:
        releve = datetime.strptime(lignes[0]["Relevé le"], FORMAT_DATE)
    except (IndexError, KeyError, ValueError, TypeError):   # jamais relevée
        return False
    return datetime.now() - releve < timedelta(hours=heures)


def est_coupee(lignes):
    """La lecture de cette carte s'est-elle arrêtée avant la dernière offre ?"""
    if lignes and lignes[0].get("Coupé"):
        return lignes[0]["Coupé"] == "oui"
    nombre = sum(bool(x.get("Vendeur")) for x in lignes)       # relevé d'avant cette colonne : page pleine ?
    return nombre > 0 and nombre % OFFRES_PAR_PAGE == 0


def a_jour(lignes, entiere):
    """Inutile de relever de nouveau cette carte ? entiere : toutes ses offres sont demandées."""
    return est_recente(lignes) and lieux.zone_lue(lignes) and not (entiere and est_coupee(lignes))


# ---------------------------------------------------------------- Ctrl+S automatique (Windows)

class _Clavier(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _Souris(ctypes.Structure):   # inutilisée, mais c'est elle qui donne sa taille à la structure
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _Donnees(ctypes.Union):
    _fields_ = [("ki", _Clavier), ("mi", _Souris)]


class _Entree(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _Donnees)]


# Processus PowerShell gardé ouvert pendant le relevé : il lit la page affichée et actionne « afficher
# plus » par l'accessibilité de Windows. Une commande par ligne en entrée, une réponse par ligne en
# sortie ; séparateurs : U+001E entre les éléments, U+001F entre les champs.
LECTEUR = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$A = [System.Windows.Automation.AutomationElement]
$Valeur = [System.Windows.Automation.ValuePattern]
$tout = [System.Windows.Automation.TreeScope]::Descendants
$document = New-Object System.Windows.Automation.PropertyCondition($A::ControlTypeProperty, [System.Windows.Automation.ControlType]::Document)
$bouton = New-Object System.Windows.Automation.PropertyCondition($A::AutomationIdProperty, 'loadMoreButton')
$cache = New-Object System.Windows.Automation.CacheRequest
$cache.Add($A::NameProperty); $cache.Add($A::ControlTypeProperty); $cache.Add($Valeur::ValueProperty)
$cache.TreeFilter = [System.Windows.Automation.Automation]::RawViewCondition
$cache.AutomationElementMode = [System.Windows.Automation.AutomationElementMode]::None
$cachePlein = $cache.Clone()
$cachePlein.AutomationElementMode = [System.Windows.Automation.AutomationElementMode]::Full
$FS = [string][char]0x1F; $RS = [string][char]0x1E
function Page($h, $motif = '^https://www\.cardmarket\.com/') {
  $f = $A::FromHandle([IntPtr]$h)
  foreach ($d in $f.FindAll($tout, $document)) {
    $u = [string]$d.GetCurrentPropertyValue($Valeur::ValueProperty)
    if ($u -match $motif) { return @($d, $u) }
  }
}
while ($null -ne ($ligne = [Console]::In.ReadLine())) {
  try {
    $commande, $h, $numero, $prixVoulu, $vendeurVoulu = $ligne -split ' '
    if ($commande -eq 'suivante') {
      # lien de la page relais du cockpit : ouvre la carte à lire dans le même onglet
      $p = Page ([int64]$h) '^http://127\.0\.0\.1:\d+/relais$'
      $l = if ($p) { $p[0].FindFirst($tout, (New-Object System.Windows.Automation.PropertyCondition($A::AutomationIdProperty, 'suivante'))) }
      if ($l) { $l.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke(); [Console]::Out.WriteLine('ok') }
      else { [Console]::Out.WriteLine('vide') }
      continue
    }
    if ($commande -eq 'retour') {
      # bouton « Précédent » du navigateur, au-dessus de la page
      $f = $A::FromHandle([IntPtr][int64]$h); $noms = @(); $reponse = 'non'
      $d = $f.FindFirst($tout, $document)
      $haut = if ($d) { $d.Current.BoundingRectangle.Top } else { [double]::MaxValue }
      foreach ($e in $f.FindAll($tout, (New-Object System.Windows.Automation.PropertyCondition($A::ControlTypeProperty, [System.Windows.Automation.ControlType]::Button)))) {
        if ($e.Current.BoundingRectangle.Top -ge $haut) { continue }
        $noms += $e.Current.Name
        if ($e.Current.Name -match '^(Back|Retour|Pr\u00E9c\u00E9dent|Reculer|Page pr\u00E9c\u00E9dente|Revenir)\b' -and $e.Current.IsEnabled) {
          $e.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke(); $reponse = 'ok'; break
        }
      }
      [Console]::Out.WriteLine($reponse + $FS + (($noms -join ' | ') -replace '[\r\n\x1E\x1F]+', ' '))
      continue
    }
    $p = Page ([int64]$h)
    if (-not $p) { [Console]::Out.WriteLine('vide'); continue }
    if ($commande -eq 'retirer') {
      # liste Wants : clique sur la corbeille de la premiere ligne de cette carte, reconnue a l'identifiant du bouton
      $actif = $cachePlein.Activate()
      try { $elements = $p[0].FindAll($tout, [System.Windows.Automation.Condition]::TrueCondition) } finally { $actif.Dispose() }
      $voulue = [uri]::UnescapeDataString($numero); $ici = ''; $reponse = 'non'
      foreach ($e in $elements) {
        $v = [string]$e.GetCachedPropertyValue($Valeur::ValueProperty)
        if ($v -match '/Products/Singles/([^?#]+)') { $ici = [uri]::UnescapeDataString($Matches[1]) }
        elseif ($ici -ceq $voulue -and $e.GetCachedPropertyValue($A::ControlTypeProperty) -eq [System.Windows.Automation.ControlType]::Button -and $e.Current.AutomationId -cmatch '^deleteWant[0-9a-f]+$') {
          if ($e.Current.IsEnabled) { $e.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke(); $reponse = 'ok' }
          break
        }
      }
      [Console]::Out.WriteLine($reponse)
      continue
    }
    if ($commande -eq 'stylo') {
      # ouvre la modification de mon offre : le numero-ieme bouton Edit de la page, si elle est bien a ce prix
      $actif = $cachePlein.Activate()
      try { $elements = $p[0].FindAll($tout, [System.Windows.Automation.Condition]::TrueCondition) } finally { $actif.Dispose() }
      $n = 0; $prix = ''; $trouve = $false; $reponse = 'non'
      foreach ($e in $elements) {
        $nom = ([string]$e.GetCachedPropertyValue($A::NameProperty)).Trim(); $genre = $e.GetCachedPropertyValue($A::ControlTypeProperty)
        if ($trouve) {
          if ($genre -eq [System.Windows.Automation.ControlType]::Button -and $e.Current.IsEnabled) {
            $e.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke(); $reponse = 'ok'
          }
          break
        }
        if ($nom -match '^\d[\d.\s]*,\d\d\s*\u20AC$') { $prix = $nom -replace '[^\d,]', '' }
        elseif ($nom -eq 'Edit' -and $genre -eq [System.Windows.Automation.ControlType]::Group) {
          $n++
          if ($n -eq [int]$numero) { if ($prix -ne $prixVoulu) { break }; $trouve = $true }
        }
      }
      [Console]::Out.WriteLine($reponse)
      continue
    }
    if ($commande -match '^(formulaire|prix|valider)$') {
      # fenetre « Edit ... » du site : la lire, y mettre un prix, ou l'enregistrer
      $m = $p[0].FindFirst($tout, (New-Object System.Windows.Automation.PropertyCondition($A::AutomationIdProperty, 'modal')))
      if (-not $m) { [Console]::Out.WriteLine('ferme'); continue }
      $titre = ''; $prix = @(); $mot = @(); $listes = @(); $envoi = @()
      foreach ($e in $m.FindAll($tout, [System.Windows.Automation.Condition]::TrueCondition)) {
        $c = $e.Current; $genre = $c.ControlType.ProgrammaticName.Substring(12)
        if (-not $titre -and $c.Name -match '^\s*Edit ') { $titre = $c.Name }
        if ($genre -eq 'Edit') { if ($c.Name -match '^(0[.,]00|Price)$') { $prix += $e } elseif ($c.Name -eq 'Comments') { $mot += $e } }
        elseif ($genre -eq 'ComboBox') { $listes += $e }
        elseif ($genre -eq 'Button' -and $c.Name.Trim() -eq 'Edit article') { $envoi += $e }
      }
      if ($prix.Count -ne 1 -or $listes.Count -ne 3 -or $envoi.Count -ne 1) {
        [Console]::Out.WriteLine('inconnu' + $FS + "prix $($prix.Count), listes $($listes.Count), boutons $($envoi.Count)"); continue
      }
      $lirePrix = { [string]$prix[0].GetCurrentPropertyValue($Valeur::ValueProperty) }
      if ($commande -eq 'prix') { $prix[0].GetCurrentPattern($Valeur::Pattern).SetValue($numero) }
      if ($commande -eq 'valider') {
        if ((& $lirePrix) -ne $numero -or -not $envoi[0].Current.IsEnabled) { [Console]::Out.WriteLine('non'); continue }
        $envoi[0].GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
        [Console]::Out.WriteLine('ok'); continue
      }
      $champs = @($titre, (& $lirePrix)) + @($listes | ForEach-Object { [string]$_.GetCurrentPropertyValue($Valeur::ValueProperty) }) + @($(if ($mot.Count) { [string]$mot[0].GetCurrentPropertyValue($Valeur::ValueProperty) } else { '' }))
      [Console]::Out.WriteLine('formulaire' + $FS + (($champs | ForEach-Object { $_ -replace '[\r\n\x1E\x1F]+', ' ' }) -join $FS))
      continue
    }
    if ($commande -match '^(courrier|rediger|envoyer)$') {
      # conversation avec un vendeur : lire le champ du message, y mettre un texte (en JSON, sur une ligne), ou l'envoyer s'il n'a pas bouge
      $champ = @(); $envoi = @()
      foreach ($e in $p[0].FindAll($tout, [System.Windows.Automation.Condition]::TrueCondition)) {
        $c = $e.Current; $genre = $c.ControlType.ProgrammaticName.Substring(12)
        if ($genre -eq 'Edit' -and $c.Name -match '^\s*Message to \S') { $champ += $e }
        elseif ($genre -eq 'Button' -and $c.Name -match '(^|\W)Send\s*$') { $envoi += $e }
      }
      if ($champ.Count -ne 1 -or $envoi.Count -ne 1) {
        [Console]::Out.WriteLine('inconnu' + $FS + "champs $($champ.Count), boutons $($envoi.Count)"); continue
      }
      $lireTexte = { ([string]$champ[0].GetCurrentPropertyValue($Valeur::ValueProperty)) -replace '\r\n?', "`n" }
      $voulu = if ($numero) { [string](($ligne -split ' ', 3)[2] | ConvertFrom-Json) } else { '' }
      if ($commande -eq 'rediger') { $champ[0].GetCurrentPattern($Valeur::Pattern).SetValue($voulu) }
      if ($commande -eq 'envoyer') {
        if (-not $voulu -or (& $lireTexte).Trim() -cne $voulu -or -not $envoi[0].Current.IsEnabled) { [Console]::Out.WriteLine('non'); continue }
        $envoi[0].GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
        [Console]::Out.WriteLine('ok'); continue
      }
      [Console]::Out.WriteLine('courrier' + $FS + ($champ[0].Current.Name -replace '[\r\n\x1E\x1F]+', ' ') + $FS + (ConvertTo-Json -Compress ([string](& $lireTexte))))
      continue
    }
    $b = $p[0].FindFirst($tout, $bouton)
    if ($commande -eq 'plus') {
      if ($b -and $b.Current.IsEnabled) {
        $b.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
        [Console]::Out.WriteLine('ok')
      } else { [Console]::Out.WriteLine('non') }
      continue
    }
    if ($commande -eq 'panier') {
      # clique sur le bouton d'achat demandé, seulement s'il est bien celui de ce vendeur à ce prix
      $actif = $cachePlein.Activate()
      try { $elements = $p[0].FindAll($tout, [System.Windows.Automation.Condition]::TrueCondition) } finally { $actif.Dispose() }
      $n = 0; $vendeur = ''; $prix = ''; $reponse = 'non'
      foreach ($e in $elements) {
        $nom = ([string]$e.GetCachedPropertyValue($A::NameProperty)).Trim()
        if (-not $nom) { continue }
        if (([string]$e.GetCachedPropertyValue($Valeur::ValueProperty)) -match '/Users/') { $vendeur = $nom; $prix = '' }
        elseif (-not $prix -and $nom -match '^\d[\d.\s]*,\d\d\s*\u20AC$') { $prix = $nom -replace '[^\d,]', '' }
        elseif ($nom -eq 'Put in shopping cart' -and $e.GetCachedPropertyValue($A::ControlTypeProperty) -eq [System.Windows.Automation.ControlType]::Button) {
          $n++
          if ($n -eq [int]$numero) {
            if ($vendeur -eq $vendeurVoulu -and $prix -eq $prixVoulu -and $e.Current.IsEnabled) {
              $e.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
              $reponse = 'ok'
            }
            break
          }
        }
      }
      [Console]::Out.WriteLine($reponse)
      continue
    }
    $actif = $cache.Activate()
    try { $elements = $p[0].FindAll($tout, [System.Windows.Automation.Condition]::TrueCondition) } finally { $actif.Dispose() }
    $s = New-Object System.Text.StringBuilder
    [void]$s.Append('page' + $FS + $p[1] + $FS + [int][bool]$b)
    foreach ($e in $elements) {
      $n = $e.GetCachedPropertyValue($A::NameProperty)
      if ($n) {
        $v = [string]$e.GetCachedPropertyValue($Valeur::ValueProperty)
        if ($v -notmatch '/(Users|Products|Login|Account|ShoppingCart|PostGetAction|Orders)\b') { $v = '' }
        [void]$s.Append($RS + ($n -replace '[\r\n\x1E\x1F]+', ' ') + $FS + ($v -replace '[\r\n\x1E\x1F]+', ' ') + $FS + $e.GetCachedPropertyValue($A::ControlTypeProperty).ProgrammaticName.Substring(12))
      }
    }
    [Console]::Out.WriteLine($s.ToString())
  } catch { [Console]::Out.WriteLine('erreur' + $FS + ($_.Exception.Message -replace '[\r\n]+', ' ')) }
}
"""


class Lecteur:
    """Dialogue avec le processus LECTEUR, relancé s'il ne répond plus."""

    def __init__(self):
        self.processus = self.reponses = None

    def demander(self, commande, hwnd, delai=20):
        """Réponse brute, ou None si la lecture n'est pas possible."""
        try:
            if not self.processus or self.processus.poll() is not None:
                self._demarrer()
            self.processus.stdin.write(f"{commande} {hwnd}\n".encode("ascii"))
            self.processus.stdin.flush()
            reponse = self.reponses.get(timeout=delai)
        except (OSError, queue.Empty):
            self.fermer()
            return None
        return None if reponse is None or reponse.startswith("erreur") else reponse

    def _demarrer(self):
        self.processus = subprocess.Popen(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", LECTEUR],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW)
        self.reponses = queue.Queue()

        def ecouter(sortie, reponses):
            for ligne in sortie:
                reponses.put(ligne.decode("utf-8", errors="replace").rstrip("\r\n"))
            reponses.put(None)
        threading.Thread(target=ecouter, args=(self.processus.stdout, self.reponses), daemon=True).start()

    def fermer(self):
        if self.processus:
            self.processus.kill()
            self.processus.wait()
            self.processus.stdin.close()
        self.processus = None


class Windows:
    """Le strict nécessaire de l'API Windows : fenêtre au premier plan et frappes clavier."""
    ENTREE, ECHAP, CTRL = 0x0D, 0x1B, 0x11

    def __init__(self):
        self.lecteur = Lecteur()
        self.fenetre = None                    # fenêtre du relevé en arrière-plan ; sinon, celle au premier plan
        self.place = None                      # où elle était avant d'être rangée
        self.u = ctypes.WinDLL("user32", use_last_error=True)
        self.k = ctypes.WinDLL("kernel32", use_last_error=True)
        self.rappel = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        for f, retour, arguments in (
            (self.u.GetForegroundWindow, wintypes.HWND, []),
            (self.u.GetAncestor, wintypes.HWND, [wintypes.HWND, wintypes.UINT]),
            (self.u.GetWindowTextW, ctypes.c_int, [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]),
            (self.u.GetClassNameW, ctypes.c_int, [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]),
            (self.u.GetWindowThreadProcessId, wintypes.DWORD, [wintypes.HWND, wintypes.LPDWORD]),
            (self.u.IsWindowVisible, wintypes.BOOL, [wintypes.HWND]),
            (self.u.IsIconic, wintypes.BOOL, [wintypes.HWND]),
            (self.u.ShowWindow, wintypes.BOOL, [wintypes.HWND, ctypes.c_int]),
            (self.u.SetForegroundWindow, wintypes.BOOL, [wintypes.HWND]),
            (self.u.EnumWindows, wintypes.BOOL, [self.rappel, wintypes.LPARAM]),
            (self.u.IsWindow, wintypes.BOOL, [wintypes.HWND]),
            (self.u.GetWindowRect, wintypes.BOOL, [wintypes.HWND, wintypes.LPRECT]),
            (self.u.SetWindowPos, wintypes.BOOL, [wintypes.HWND, wintypes.HWND, *[ctypes.c_int] * 4, wintypes.UINT]),
            (self.u.EnumDisplayMonitors, wintypes.BOOL, [wintypes.HDC, wintypes.LPRECT, ctypes.c_void_p, wintypes.LPARAM]),
            (self.u.GetMonitorInfoW, wintypes.BOOL, [wintypes.HMONITOR, ctypes.c_void_p]),
            (self.u.SendMessageTimeoutW, ctypes.c_ssize_t, [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
                                                            wintypes.UINT, wintypes.UINT, ctypes.c_void_p]),
            (self.k.SetThreadExecutionState, wintypes.DWORD, [wintypes.DWORD]),
            (self.u.SendInput, wintypes.UINT, [wintypes.UINT, ctypes.POINTER(_Entree), ctypes.c_int]),
            (self.k.OpenProcess, wintypes.HANDLE, [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]),
            (self.k.QueryFullProcessImageNameW, wintypes.BOOL,
             [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, wintypes.LPDWORD]),
            (self.k.CloseHandle, wintypes.BOOL, [wintypes.HANDLE]),
        ):
            f.restype, f.argtypes = retour, arguments

    def _chemin_programme(self, hwnd):
        pid = wintypes.DWORD()
        self.u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        h = self.k.OpenProcess(0x1000, False, pid.value)       # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ""
        try:
            tampon, taille = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
            ok = self.k.QueryFullProcessImageNameW(h, 0, tampon, ctypes.byref(taille))
            return tampon.value if ok else ""
        finally:
            self.k.CloseHandle(h)

    def _programme(self, hwnd):
        return Path(self._chemin_programme(hwnd)).name.lower()

    def _titre(self, hwnd):
        tampon = ctypes.create_unicode_buffer(512)
        self.u.GetWindowTextW(hwnd, tampon, 512)
        return tampon.value

    def _fenetres(self, debut):
        """Fenêtres de navigateur dont le titre commence ainsi."""
        trouves = []

        def voir(hwnd, _):
            if self.u.IsWindowVisible(hwnd) and self._titre(hwnd).startswith(debut) and self._programme(hwnd) in NAVIGATEURS:
                trouves.append(hwnd)
            return True
        self.u.EnumWindows(self.rappel(voir), 0)
        return trouves

    def _titre_cardmarket(self, hwnd):
        """Titre de la fenêtre si c'est un navigateur sur Cardmarket, sinon ""."""
        tampon = ctypes.create_unicode_buffer(512)
        self.u.GetWindowTextW(hwnd, tampon, 512)
        # le programme compte aussi : l'Explorateur ou un éditeur ouvert sur ce dossier a le même mot en titre
        return tampon.value if "Cardmarket" in tampon.value and self._programme(hwnd) in NAVIGATEURS else ""

    def page_active(self):
        """(fenêtre, titre) si une page Cardmarket est au premier plan, ou dans la fenêtre du relevé, sinon None."""
        hwnd = self.fenetre or self.u.GetForegroundWindow()
        titre = self._titre_cardmarket(hwnd) if hwnd else ""
        return (hwnd, titre) if titre else None

    def sur_cockpit(self):
        """L'onglet du cockpit est-il au premier plan ?"""
        tampon = ctypes.create_unicode_buffer(512)
        self.u.GetWindowTextW(self.u.GetForegroundWindow(), tampon, 512)
        return tampon.value.startswith("Cockpit cartes")

    # ---- relevé en arrière-plan

    def ouvrir_relais(self, url, pause):
        """Ouvre la page relais dans une fenêtre à part et la suit désormais. Faux si elle n'apparaît pas."""
        self.fenetre = self.place = None
        avant = set(self._fenetres(TITRE_RELAIS))
        hwnd = self.u.GetForegroundWindow()
        if self._programme(hwnd) not in NAVIGATEURS:
            hwnd = next(iter(self._fenetres("Cockpit cartes")), None)
        programme = self._chemin_programme(hwnd) if hwnd else ""
        if programme:
            subprocess.Popen([programme, "-new-window" if "firefox" in programme.lower() else "--new-window", url])
        else:
            webbrowser.open_new(url)
        fin = time.monotonic() + 15
        while time.monotonic() < fin:
            nouvelles = [h for h in self._fenetres(TITRE_RELAIS) if h not in avant]
            if nouvelles:
                self.fenetre = nouvelles[0]
                return True
            pause()
        return False

    def relais_ouvert(self):
        return bool(self.fenetre and self.u.IsWindow(self.fenetre))

    def sur_relais(self):
        """La page relais est-elle affichée dans la fenêtre du relevé ?"""
        return self.relais_ouvert() and self._titre(self.fenetre).startswith(TITRE_RELAIS)

    def suivante(self):
        """Suit le lien de la page relais. Faux si cette page n'est pas affichée."""
        return self.lecteur.demander("suivante", self.fenetre) == "ok"

    def _commande(self, numero):
        """Commande de navigateur (celle des touches multimédia), sans clavier ni premier plan."""
        self.u.SendMessageTimeoutW(self.fenetre, 0x319, self.fenetre, numero << 16, 2, 2000, None)     # WM_APPCOMMAND

    def reculer(self, essai):
        """Page précédente : par commande, ou une fois sur deux par le bouton. Renvoie les boutons vus, pour le journal."""
        if essai % 2 == 0:
            self._commande(1)                                  # APPCOMMAND_BROWSER_BACKWARD
            return ""
        return self.lecteur.demander("retour", self.fenetre) or ""

    def ranger(self):
        """
        Pousse la fenêtre hors de l'écran, sauf un liseré en bas à droite, sans lui donner la main. Une page
        réduite ou entièrement cachée s'endort et ne se lit plus ; ce liseré suffit à la garder éveillée.
        """
        if self.u.IsIconic(self.fenetre) or not self.place:
            self.u.ShowWindow(self.fenetre, 4)                 # SW_SHOWNOACTIVATE : ni réduite, ni agrandie
        r = wintypes.RECT()
        self.u.GetWindowRect(self.fenetre, ctypes.byref(r))
        self.place = self.place or (r.left, r.top, max(600, r.right - r.left), max(500, r.bottom - r.top))
        droite, bas = self._coin()
        self.u.SetWindowPos(self.fenetre, -1, droite - LISERE, bas - 40, 1300, 800, 0x10)     # au-dessus, sans activer
        # assez large pour que le site affiche les commentaires des vendeurs

    def _coin(self):
        """Bas à droite de l'écran le plus à droite, hors barre des tâches : rien ne déborde sur un autre écran."""
        class Ecran(ctypes.Structure):
            _fields_ = [("taille", wintypes.DWORD), ("tout", wintypes.RECT), ("utile", wintypes.RECT), ("options", wintypes.DWORD)]
        coins = []

        def voir(ecran, *_):
            e = Ecran(taille=ctypes.sizeof(Ecran))
            if self.u.GetMonitorInfoW(ecran, ctypes.byref(e)):
                coins.append((e.tout.right, e.utile.bottom))
            return True
        genre = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, wintypes.LPRECT, wintypes.LPARAM)
        self.u.EnumDisplayMonitors(None, None, genre(voir), 0)
        return max(coins) if coins else (self.u.GetSystemMetrics(0), self.u.GetSystemMetrics(1) - 60)

    def reduite(self):
        return bool(self.u.IsIconic(self.fenetre))

    def montrer(self):
        """Remet la fenêtre rangée à sa place, sans lui donner la main."""
        if self.place and self.relais_ouvert():
            self.u.ShowWindow(self.fenetre, 4)
            self.u.SetWindowPos(self.fenetre, -2, *self.place, 0x10)
            self.place = None

    def fermer_relais(self):
        """Ferme l'onglet du relevé s'il affiche encore une page du relevé, et revient au premier plan."""
        if self.relais_ouvert():
            self.montrer()
            if self.page_active() or self._titre(self.fenetre).startswith(TITRE_RELAIS):
                self._commande(31)                             # APPCOMMAND_CLOSE
        self.fenetre = self.place = None

    def present(self):
        """L'utilisateur est-il devant le cockpit ou devant Cardmarket ?"""
        return self.sur_cockpit() or bool(self._titre_cardmarket(self.u.GetForegroundWindow()))

    def eveille(self, oui):
        """Empêche l'écran et le PC de se mettre en veille pendant le relevé."""
        self.k.SetThreadExecutionState(0x80000003 if oui else 0x80000000)

    def dialogue_actif(self, hwnd):
        """La boîte « Enregistrer sous » de cette fenêtre est-elle au premier plan ?"""
        devant = self.u.GetForegroundWindow()
        if not devant or devant == hwnd:
            return False
        classe = ctypes.create_unicode_buffer(64)
        self.u.GetClassNameW(devant, classe, 64)
        return classe.value == "#32770" and self.u.GetAncestor(devant, 3) == hwnd   # GA_ROOTOWNER

    def ramener(self):
        """Met au premier plan un navigateur affichant Cardmarket (Windows peut refuser)."""
        trouves = []

        def voir(hwnd, _):
            if self.u.IsWindowVisible(hwnd) and self._titre_cardmarket(hwnd):
                trouves.append(hwnd)
            return True
        self.u.EnumWindows(self.rappel(voir), 0)
        if trouves:
            if self.u.IsIconic(trouves[0]):
                self.u.ShowWindow(trouves[0], 9)               # SW_RESTORE
            self.u.SetForegroundWindow(trouves[0])

    def lire_page(self, hwnd):
        """(adresse, le bouton « afficher plus » est-il là ?, [(texte, lien, type)]) de la page affichée, ou None."""
        reponse = self.lecteur.demander("lire", hwnd)
        if not reponse or not reponse.startswith("page\x1f"):
            return None
        tete, *elements = reponse.split("\x1e")
        _, adresse, bouton = tete.split("\x1f")
        return adresse, bouton == "1", [tuple(e.split("\x1f")) for e in elements]

    def cliquer_plus(self, hwnd):
        return self.lecteur.demander("plus", hwnd) == "ok"

    def cliquer_panier(self, hwnd, numero, vendeur, prix):
        """
        Clique sur le bouton d'achat n° numero de la page, si c'est bien celui de ce vendeur à ce prix.
        Vrai si le clic est fait, faux s'il ne l'est pas, None si on ne sait pas.
        """
        reponse = self.lecteur.demander(f"panier {hwnd} {numero} {prix:.2f}".replace(".", ","), vendeur)
        return None if reponse is None else reponse == "ok"

    def ouvrir_modification(self, hwnd, numero, prix):
        """Clique sur le n° numero des boutons « Edit » de la page, si l'offre est bien à ce prix. None si on ne sait pas."""
        reponse = self.lecteur.demander(f"stylo {hwnd} {numero}", f"{prix:.2f}".replace(".", ","))
        return None if reponse is None else reponse == "ok"

    def retirer_want(self, hwnd, chemin):
        """Clique sur la corbeille de cette carte dans la liste Wants affichée. None si on ne sait pas."""
        reponse = self.lecteur.demander(f"retirer {hwnd}", quote(chemin))
        return None if reponse is None else reponse == "ok"

    def formulaire(self, hwnd, prix=None):
        """
        Fenêtre « Edit … » du site, après y avoir mis ce prix s'il est donné : {titre, prix, etat, langue, quantite,
        commentaire}, "ferme" si elle n'est pas là, "inconnu" si elle ne ressemble pas à celle attendue, ou None.
        """
        reponse = self.lecteur.demander("formulaire" if prix is None else "prix", hwnd if prix is None else f"{hwnd} {prix:.2f}")
        if not reponse or not reponse.startswith("formulaire\x1f"):
            return reponse and reponse.split("\x1f")[0]
        return dict(zip(("titre", "prix", "etat", "langue", "quantite", "commentaire"), reponse.split("\x1f")[1:]))

    def valider_formulaire(self, hwnd, prix):
        """Enregistre la modification, si ce prix est toujours dans le champ. None si on ne sait pas."""
        reponse = self.lecteur.demander("valider", f"{hwnd} {prix:.2f}")
        return None if reponse is None else reponse == "ok"

    def courrier(self, hwnd, texte=None):
        """
        Champ de la conversation affichée, après y avoir mis ce texte s'il est donné : {prenom, texte}. "inconnu" si la
        page n'a pas le champ et le bouton attendus, None si on ne sait pas.
        """
        reponse = self.lecteur.demander("courrier" if texte is None else "rediger", hwnd if texte is None else f"{hwnd} {json.dumps(texte)}")
        if not reponse or not reponse.startswith("courrier\x1f"):
            return reponse and reponse.split("\x1f")[0]
        _, nom, contenu = reponse.split("\x1f")
        return {"prenom": re.sub(r"^\s*Message to\s+|\s*(\.{3}|…)\s*$", "", nom).strip(), "texte": json.loads(contenu)}

    def envoyer_courrier(self, hwnd, texte):
        """Clique sur « Send », si ce texte est toujours dans le champ. None si on ne sait pas."""
        reponse = self.lecteur.demander("envoyer", f"{hwnd} {json.dumps(texte)}")
        return None if reponse is None else reponse == "ok"

    def fermer(self):
        self.lecteur.fermer()

    def _envoyer(self, touches):
        """touches : (code virtuel, caractère unicode, relâchée). Envoi d'un seul bloc."""
        if self.fenetre:                                       # en arrière-plan, le clavier est à l'utilisateur
            raise RuntimeError("aucune frappe pendant le relevé en arrière-plan")
        entrees = (_Entree * len(touches))()
        for e, (vk, car, haut) in zip(entrees, touches):
            e.type = 1                                         # INPUT_KEYBOARD
            e.u.ki = _Clavier(vk, car, (4 if car else 0) | (2 if haut else 0), 0, 0)
        self.u.SendInput(len(entrees), entrees, ctypes.sizeof(_Entree))

    def touche(self, vk):
        self._envoyer([(vk, 0, False), (vk, 0, True)])

    def ctrl(self, lettre):
        vk = ord(lettre)
        self._envoyer([(self.CTRL, 0, False), (vk, 0, False), (vk, 0, True), (self.CTRL, 0, True)])

    def texte(self, texte):
        brut = texte.encode("utf-16-le")
        codes = [int.from_bytes(brut[i:i + 2], "little") for i in range(0, len(brut), 2)]
        self._envoyer([(0, c, haut) for c in codes for haut in (False, True)])


class Automate:
    """Enregistre la page affichée à ta place, sans jamais taper dans une autre fenêtre."""

    def __init__(self, systeme):
        self.sys, self.fiche = systeme, None
        self.muet = False                      # vrai pendant la connexion : ne pas prendre la main
        self.aveugle = False                   # vrai si l'accessibilité ne montre rien : inutile d'insister
        self.fond = False                      # vrai pendant le relevé en arrière-plan : Fond surveille lui-même
        self.delai, self.notifier = DELAI_ALERTE, None         # notifier(titre, texte), fourni par le cockpit
        self.reste = False                     # reste-t-il un « afficher plus » sur la dernière fiche lue ?
        self.nouvelle_page()

    def nouvelle_page(self):
        self.page, self.depuis = None, time.monotonic()
        self.absence = self.dernier_signal = self.depuis
        self.alerte = ""
        self.ramenee = self.prevenu = False

    @property
    def blocage(self):
        """Ce qui bloque en ce moment, ou ""."""
        return self.alerte if time.monotonic() - self.dernier_signal < 4 else ""

    def bloque(self, raison):
        """À appeler tant que ça bloque : prévient une seule fois, dans le journal et par une notification."""
        nouveau = self.blocage != raison
        self.alerte, self.dernier_signal = raison, time.monotonic()
        if nouveau:
            print(f"  En pause : {raison}")
            if self.notifier:
                self.notifier("Relevé en pause", raison)

    def prete(self):
        """Vrai quand la même page Cardmarket est au premier plan depuis quelques secondes."""
        maintenant, page = time.monotonic(), self.sys.page_active()
        if page != self.page or page is None:
            self.page, self.depuis = page, maintenant
        if page:
            return maintenant - self.depuis >= STABILITE
        self._signaler_absence()
        return False

    def _signaler_absence(self):
        """La bonne page n'est pas là : ramène le navigateur une fois, puis prévient."""
        if self.muet or self.fond:
            return
        maintenant = time.monotonic()
        if maintenant - self.dernier_signal > 5:       # nouvelle absence
            self.absence, self.ramenee, self.prevenu, self.alerte = maintenant, False, False, ""
        self.dernier_signal = maintenant
        ecoule = maintenant - self.absence
        if ecoule > 2 * STABILITE and not self.ramenee:
            self.ramenee = True
            self.sys.ramener()
        if ecoule > 10 and not self.prevenu:
            self.prevenu = True
            print("  J'attends la bonne page. Rafraîchis-la ou reconnecte-toi si besoin : je reprends tout seul.")
        if ecoule > self.delai and self.notifier:
            self.bloque("la bonne page n'est pas affichée. Reviens sur Cardmarket : rafraîchis la page ou reconnecte-toi.")

    def lire(self):
        """La fiche affichée au premier plan (voir Windows.lire_page), ou None."""
        page = self.sys.page_active()
        if page != self.page:
            self.page, self.depuis = page, time.monotonic()
        if not page:
            self._signaler_absence()
            return None
        self.fiche = self.sys.lire_page(self.page[0])
        return self.fiche

    def bonne_page(self, morceau, nom=""):
        """
        La page affichée est-elle celle attendue ? Reconnue à son adresse et à la session ouverte. Si
        l'accessibilité ne montre rien, on se rabat sur le titre : jamais une page de connexion.
        """
        fiche = self.lire()
        if fiche:
            return morceau in unquote(fiche[0]) and not deconnecte(fiche[2])
        titre = self.page[1].lower() if self.page else ""
        mots = re.findall(r"\w+", nom.lower())
        return bool(titre) and not re.search(r"log ?in|sign ?up|connexion", titre) and (
            time.monotonic() - self.depuis > STABILITE) and (not mots or mots[0] in titre)

    def derouler(self, s, lettre, pause, assez=None):
        """
        Clique sur « afficher plus » jusqu'à ce que tout soit lu, ou que la suite soit trop chère (lettre).
        pause() est appelée entre deux lectures. Renvoie (lignes, écartées, complet, clics) ; None si la
        fiche n'est pas lisible. assez(lignes, prix) remplace la limite de prix, et garde les offres de tous les pays.
        """
        if self.aveugle:
            return None
        clics = sans_effet = 0
        offres, vues, depuis = None, -1, time.monotonic()
        attendues = 1                          # nombre d'offres à atteindre pour considérer la page chargée
        while True:
            fiche = self.lire()
            maintenant = time.monotonic()
            if fiche and s.chemin in unquote(fiche[0]) and not deconnecte(fiche[2]):
                offres, self.reste = analyser_jetons(fiche[2], s, bool(assez)), fiche[1]
                nombre = len(offres[2])
                if nombre < vues:              # page rafraîchie : on repart de zéro
                    attendues, sans_effet = 1, 0
                if nombre != vues:
                    vues, depuis = nombre, maintenant
                stable = maintenant - depuis
                if nombre >= attendues:
                    if assez(offres[0], offres[2]) if assez else lettre is not None and assez_lu(offres[0], offres[2], s, lettre):
                        return (*offres[:2], True, clics)
                    if fiche[1]:
                        if clics >= CLICS_MAX:
                            return (*offres[:2], False, clics)
                        if self.sys.cliquer_plus(self.page[0]):
                            clics += 1
                            attendues, depuis = nombre + 1, time.monotonic()
                    elif stable > 1.5:         # plus de bouton : tout est affiché
                        return (*offres[:2], nombre < OFFRES_MAX, clics)
                elif clics and not fiche[1] and stable > 6 or not clics and stable > 5:
                    return (*offres[:2], not fiche[1], clics)      # rien de plus n'est arrivé
                elif clics and stable > 10:    # clic sans effet : on réessaie une fois
                    sans_effet += 1
                    if sans_effet > 1:
                        return (*offres[:2], False, clics)
                    attendues = nombre
            elif fiche or not self.page:       # autre page, connexion, vérification : on attend
                depuis = maintenant
                self._signaler_absence()
            elif maintenant - depuis > 15:     # bonne page peut-être, mais illisible
                return (*offres[:2], False, clics) if offres else None
            pause()

    def enregistrer(self, fichier):
        """Ctrl+S, chemin du fichier, Entrée. Renvoie vrai si la boîte de dialogue a été validée."""
        page = self.sys.page_active()
        if not page or page != self.page:
            return False
        fenetre = page[0]
        self.sys.ctrl("S")
        if not self._patienter(lambda: self.sys.dialogue_actif(fenetre), 10):
            return False
        time.sleep(0.7)                                        # le champ du nom prend la main
        if not self.sys.dialogue_actif(fenetre):
            return False
        self.sys.ctrl("A")
        self.sys.texte(str(fichier))
        time.sleep(0.5)
        if not self.sys.dialogue_actif(fenetre):
            return False
        self.sys.touche(self.sys.ENTREE)
        if self._patienter(lambda: not self.sys.dialogue_actif(fenetre), 5):
            return True
        self.sys.touche(self.sys.ECHAP)                        # refusé : on referme la boîte
        return False

    def fermer_onglet(self):
        """Ferme l'onglet enregistré, seulement s'il est toujours affiché."""
        if self.page and self.sys.page_active() == self.page:
            self.sys.ctrl("W")

    @staticmethod
    def _patienter(condition, secondes):
        fin = time.monotonic() + secondes
        while not condition():
            if time.monotonic() > fin:
                return False
            time.sleep(0.2)
        return True


# ---------------------------------------------------------------- relevé en arrière-plan

def notifier(titre, texte):
    """Notification Windows, sans attendre. Les textes passent par l'environnement : rien n'est interprété."""
    script = r"""
$t = [System.Security.SecurityElement]::Escape($env:NOTIF_TITRE); $x = [System.Security.SecurityElement]::Escape($env:NOTIF_TEXTE)
try {
  [void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
  [void][Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime]
  $xml = New-Object Windows.Data.Xml.Dom.XmlDocument
  $xml.LoadXml("<toast duration='long'><visual><binding template='ToastGeneric'><text>$t</text><text>$x</text></binding></visual></toast>")
  $id = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
  [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($id).Show((New-Object Windows.UI.Notifications.ToastNotification $xml))
} catch {
  Add-Type -AssemblyName System.Windows.Forms, System.Drawing
  $n = New-Object System.Windows.Forms.NotifyIcon
  $n.Icon = [System.Drawing.SystemIcons]::Information; $n.Visible = $true
  $n.ShowBalloonTip(20000, $env:NOTIF_TITRE, $env:NOTIF_TEXTE, 'Info'); Start-Sleep 20; $n.Dispose()
}"""
    try:
        return subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                                env={**os.environ, "NOTIF_TITRE": titre, "NOTIF_TEXTE": texte},
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError:
        return None                            # le journal du cockpit le dit aussi


class Relais:
    """Lien avec la page relais du cockpit : son adresse, la carte vers laquelle elle mène, le bouton « Reprendre »."""

    def __init__(self, url):
        self.url, self.cible, self.reprendre = url, "", threading.Event()


class Perdue(Exception):
    """La fenêtre du relevé a été fermée, ou l'utilisateur a demandé à reprendre."""


class Fond:
    """
    Lit les cartes dans une fenêtre à part, sans clavier ni premier plan : le lien de la page relais mène à la
    carte, « page précédente » ramène au relais, et ainsi de suite. Les cartes d'essai se lisent fenêtre
    affichée ; ensuite elle est rangée au bord de l'écran.
    """

    def __init__(self, automate, relais, pause):
        self.a, self.sys, self.relais, self._pause = automate, automate.sys, relais, pause
        self.rangee, self.vu, self.carte = False, time.monotonic(), None
        self.methode = 0                       # façon de revenir au relais qui a marché : 0 commande, 1 bouton

    def ouvrir(self):
        self.relais.reprendre.clear()
        ouvert = self.sys.ouvrir_relais(self.relais.url, self._pause)
        self.a.fond = ouvert
        return ouvert

    def ranger(self):
        self.sys.ranger()
        self.rangee = True

    def fermer(self):
        self.a.fond = False
        self.sys.fermer_relais()

    def _bonne(self):
        """
        La carte voulue est-elle affichée, session ouverte ? D'après la dernière lecture. Le panier du site doit
        être visible : une page endormie ne montre rien, et passerait pour une carte sans offre.
        """
        f = self.a.fiche
        return bool(self.a.page and f and self.carte.chemin in unquote(f[0]) and connecte(f[2]) and not deconnecte(f[2]))

    def _veiller(self, bonne):
        """Garde la fenêtre éveillée, et prévient quand la bonne page manque depuis trop longtemps."""
        maintenant = time.monotonic()
        if bonne:
            self.vu = maintenant
            if self.a.alerte:                  # c'est reparti
                self.a.alerte = ""
                print("  C'est reparti.")
            if self.rangee and not self.sys.place:     # remontrée pendant le blocage, ou rouverte
                self.sys.ranger()
        elif not self.sys.relais_ouvert():
            self.a.bloque("la fenêtre du relevé est fermée. Reviens sur le cockpit et clique sur « Reprendre ».")
        elif maintenant - self.vu > self.a.delai:
            if not self.a.alerte:
                self.sys.montrer()
            self.a.bloque(f"{self.carte.nom} ne s'affiche pas. Reviens sur la fenêtre du relevé : rafraîchis la page ou "
                          "reconnecte-toi, puis clique sur « Reprendre » dans le cockpit si rien ne se passe.")
        if self.rangee and not self.a.alerte and self.sys.reduite():
            self.sys.ranger()

    def pause(self):
        """Pause entre deux lectures d'une carte déjà affichée."""
        self._pause()
        if self.relais.reprendre.is_set() or not self.sys.relais_ouvert():
            raise Perdue
        self._veiller(self._bonne())

    def aller(self, s, essai):
        """
        Affiche cette carte, sans limite de temps. essai : premières cartes, fenêtre affichée ; faux si le
        passage d'une carte à l'autre ne marche pas dans ce navigateur. None si la carte reste illisible après
        deux clics sur « Reprendre ».
        """
        if s is not self.carte:
            self.reprises = 0
        self.carte, self.relais.cible = s, lieux.adresse(s.url)
        self.a.nouvelle_page()
        self.a.fiche = None
        debut = self.vu = time.monotonic()
        clic = recul = None
        reculs, boutons = 0, ""
        while True:
            maintenant = time.monotonic()
            if self.relais.reprendre.is_set():
                self.relais.reprendre.clear()
                self.reprises += 1
                if self.reprises > 1 and self.sys.relais_ouvert():
                    self.a.alerte = ""
                    return None
                if not self.sys.relais_ouvert() or not self.sys.suivante():
                    self.sys.fermer_relais()   # la page s'est perdue : on repart d'une fenêtre neuve
                    self.a.alerte = ""
                    self.ouvrir()
                    clic = None
                else:
                    clic = maintenant
                self.vu = maintenant
            if self.sys.relais_ouvert():
                if clic is None or maintenant - clic > 10:
                    if self.sys.suivante():
                        clic = maintenant
                        if reculs:             # le dernier essai est celui qui a ramené au relais
                            self.methode = (self.methode + reculs - 1) % 2
                            reculs = 0
                    elif clic is None and reculs < 4 and (recul is None or maintenant - recul > 4):
                        boutons = self.sys.reculer(self.methode + reculs) or boutons
                        recul, reculs = maintenant, reculs + 1
                if clic is not None:
                    fiche = self.a.lire()
                    if not fiche:
                        self.a.fiche = None
                    if self._bonne():
                        self._veiller(True)
                        return True
                    if essai and maintenant - debut > 20 and (fiche and deconnecte(fiche[2]) or self.sys.suivante()):
                        return self._noter(s, "session perdue par ce passage" if fiche else "la carte ne s'ouvre pas", boutons)
                elif essai and maintenant - debut > 20:
                    return self._noter(s, "retour au relais impossible", boutons)
            self._veiller(False)
            self._pause()

    def _noter(self, s, raison, boutons):
        (DOSSIER / "arriere_plan.log").write_text(f"{datetime.now().strftime(FORMAT_DATE)} {s.nom}\n{raison}\nBoutons : {boutons}\n", encoding="utf-8")
        print(f"  Arrière-plan impossible ici : {raison} (voir arriere_plan.log).")
        return False


# ---------------------------------------------------------------- navigateur

def nouvelles_pages(dossiers, vus):
    """Pages complètes enregistrées (Ctrl+S) depuis le dernier passage."""
    pages = []
    for d in dossiers:
        for p in d.glob("*.htm*"):
            try:
                info = p.stat()
                signature = (info.st_mtime_ns, info.st_size)
                if vus.get(p) == signature:
                    continue
                html = lire(p)
            except OSError:
                continue                       # fichier encore en cours d'écriture
            if "</html>" not in html[-2000:].lower():
                continue                       # incomplet : on réessaie au prochain passage
            vus[p] = signature
            pages.append((p, html))
    return pages


def attendre_fiche(automate, lot, pause):
    """
    Attend, sans limite de temps, qu'une de ces cartes soit affichée ; reconnue à l'adresse de la page.
    None si une page du site est là mais que l'accessibilité ne montre rien.
    """
    automate.nouvelle_page()
    illisible = cockpit = None
    while True:
        fiche, maintenant = automate.lire(), time.monotonic()
        if fiche:
            adresse = unquote(fiche[0])
            memes = [s for s in lot if s.chemin in adresse]
            if memes and not deconnecte(fiche[2]):
                return next((s for s in memes if unquote(lieux.adresse(s.url)) == adresse), memes[0])
            automate._signaler_absence()
        illisible = (illisible or maintenant) if automate.page and not fiche else None
        if illisible and maintenant - illisible > 15:
            return None
        # l'onglet suivant n'est pas passé devant tout seul : on le rouvre, une fois
        if cockpit != "rouvert":
            cockpit = (cockpit or maintenant) if automate.sys.sur_cockpit() else None
            if cockpit and maintenant - cockpit > 6:
                cockpit = "rouvert"
                webbrowser.open_new_tab(lieux.adresse(lot[0].url))
        pause()


def ouvrir_session(automate, connexion, pause):
    """Ouvre le site et attend que la session soit ouverte (ou confirmée depuis le cockpit)."""
    connexion.attend = True
    webbrowser.open_new_tab(f"{BASE}/en/Pokemon")
    print("Connecte-toi dans l'onglet qui vient de s'ouvrir : je continue dès que ta session est ouverte.")
    automate.nouvelle_page()
    automate.muet = True
    while not connexion.faite():
        fiche = automate.lire()
        if fiche and connecte(fiche[2]):
            automate.fermer_onglet()
            break
        pause()
    automate.muet = connexion.attend = False
    print("Session ouverte.")


# ---------------------------------------------------------------- passage d'une page à l'autre

FOND_IMPOSSIBLE = ("le passage en arrière-plan ne marche pas dans ce navigateur. Reviens sur le cockpit et clique sur « Reprendre », "
                   "puis laisse le PC tranquille.")


def attendre_retour(automate, relais, pause, raison):
    """Attend que l'utilisateur soit devant le navigateur, ou qu'il clique sur « Reprendre »."""
    relais.reprendre.clear()
    debut = depuis = None
    while not relais.reprendre.is_set():
        maintenant = time.monotonic()
        debut = debut or maintenant
        depuis = (depuis or maintenant) if automate.sys.present() else None
        if depuis and maintenant - depuis > 2:
            break
        if maintenant - debut > 3:
            automate.bloque(raison)
        pause()
    automate.alerte = ""


def visiter(pages, faire, automate, relais, pause, verbe="Le travail", ranger_seul=False):
    """
    Ouvre ces pages une à une et appelle faire(page, pause), avec pause=None si la page est illisible. En arrière-plan
    dès la première page faite, quand c'est possible ; sinon au premier plan. faire peut ajouter des pages à la liste,
    et peut être rappelée pour la même page si la fenêtre s'est perdue en route.
    ranger_seul : la fenêtre se range dès que la première page s'affiche, sans attendre qu'elle soit faite (une page peut être longue).
    """
    faites, rangee = 0, False

    def prevenir(fond):
        """Range la fenêtre et dit que la place est libre."""
        fond.ranger()
        print(f"{verbe} se fait en arrière-plan : tu peux utiliser ton PC. Laisse la session Windows ouverte.")
        if automate.notifier:
            automate.notifier("Tu peux faire autre chose", f"{verbe} continue en arrière-plan. Je te préviens si j'ai besoin de toi.")

    if relais:
        fond = Fond(automate, relais, pause)
        automate.sys.eveille(True)
        try:
            if not fond.ouvrir():
                print("La fenêtre du relevé ne s'est pas ouverte.")
            else:
                while pages:
                    try:
                        ouverte = fond.aller(pages[0], faites < 2)
                        if ouverte is False:
                            rangee = fond.rangee
                            break
                        if ranger_seul and ouverte and not fond.rangee:
                            prevenir(fond)
                        faire(pages[0], fond.pause if ouverte else None)
                    except Perdue:
                        continue
                    pages.pop(0)
                    faites += 1
                    if ouverte and pages and not fond.rangee:      # le retour au relais est vérifié à la page suivante
                        prevenir(fond)
        finally:
            fond.fermer()
            automate.sys.eveille(False)
        if rangee and pages:                   # l'utilisateur se sert de son PC : jamais de frappe avant son retour
            attendre_retour(automate, relais, pause, FOND_IMPOSSIBLE)
        if pages:
            print("Je continue au premier plan : ne touche ni au clavier ni à la souris.")
    while pages:
        webbrowser.open_new_tab(pages[0].url)
        lisible = attendre_fiche(automate, [pages[0]], pause)
        faire(pages[0], pause if lisible else None)
        automate.fermer_onglet()
        pages.pop(0)


# ---------------------------------------------------------------- listes Wants

def page_liste(numero, nom=""):
    """La page d'une liste Wants, pour Fond et visiter()."""
    return SimpleNamespace(nom=f"La liste {nom or numero}", chemin=f"/Wants/{numero}", url=f"{BASE}/en/Pokemon/Wants/{numero}")


def sur_liste(fiche, numero):
    """Cette liste est-elle affichée, session ouverte ?"""
    return bool(fiche and re.search(rf"/Wants/{numero}(?![/\d])", fiche[0]) and not deconnecte(fiche[2]))


def liste_vide(numero):
    """Cette liste était-elle vide la dernière fois ?"""
    return lire_listes().get(numero, {}).get("cartes") == []


def lire_liste_affichee(automate, numero, pause):
    """(souhaits, alertes) de la liste déjà affichée, une fois qu'elle ne bouge plus ; ([], []) si elle est vide, None si elle ne se lit pas."""
    depuis = avant = None
    while True:
        fiche, maintenant = automate.lire(), time.monotonic()
        if automate.page and (not fiche or sur_liste(fiche, numero)):
            lue = analyser_wants(fiche[2]) if fiche else None
            if depuis is None or lue != avant:
                depuis, avant = maintenant, lue
            if lue and maintenant - depuis > 1.5:          # plus rien ne bouge
                return lue
            if not lue and maintenant - depuis > 10:
                vide = fiche and (liste_vide(numero) or any(re.match(r"0 Wants\b", texte) for texte, *_ in fiche[2]))
                return ([], []) if vide else None
        else:                                  # connexion, vérification, autre page : on attend
            depuis = None
            automate._signaler_absence()
        pause()


def chemin_de(lien):
    """« .../Products/Singles/EX-Dragon/Absol-DR1?language=2 » -> « EX-Dragon/Absol-DR1 »"""
    m = re.search(r"/Products/Singles/([^?#]+)", lien)
    return unquote(m.group(1)) if m else ""


def noter_wants(numero, souhaits):
    """Recopie une liste lue sur le site dans le fichier et dans les listes suivies."""
    cartes = lire_source(ecrire_wants(souhaits, numero))[0] if souhaits else []
    if not souhaits:
        ecrire_wants([], numero)

    def action(listes):
        if numero in listes:
            listes[numero]["cartes"] = [{"lien": s.url, "nom": s.nom, "quantite": s.quantite} for s in cartes]
    modifier_listes(action)


def retirer_wants(demandes, automate, arret, connexion, relais=None):
    """
    Supprime des cartes de listes Wants sur le site. demandes : {numéro: (nom de la liste, {chemin: nom de la carte})}.
    Une carte à la fois : le clic ne compte que si la liste relue a exactement cette ligne en moins ; au moindre doute, on
    s'arrête. Renvoie vrai si toutes ont été retirées.
    """
    def pause():
        if arret():
            raise KeyboardInterrupt
        time.sleep(0.3)

    nombre = sum(len(cartes) for _, cartes in demandes.values())
    compte = {"traitees": 0, "retirees": 0, "ratees": 0}
    traitees = {}                              # (numéro, chemin) -> résultat : une page reprise ne recompte rien

    def resultat(numero, chemin, texte, reussi):
        if (numero, chemin) in traitees:
            return
        traitees[numero, chemin] = reussi
        compte["traitees"] += 1
        compte["retirees" if reussi else "ratees"] += 1
        print(f"[{compte['traitees']}/{nombre}] {demandes[numero][1][chemin]}\n  {'' if reussi else '! '}{texte}")

    def confirmer(numero, chemin, avant):
        """La liste après le clic, si elle a perdu cette ligne et aucune autre ; "autre" si elle a changé autrement ; None sans réponse."""
        attendue, fin, vide = list(avant), time.monotonic() + CONFIRMATION, None
        attendue.remove(chemin)
        while time.monotonic() < fin:          # sans regarder l'arrêt : on veut savoir si ce clic a compté
            time.sleep(0.4)
            fiche = automate.lire()
            if not sur_liste(fiche, numero) or not connecte(fiche[2]):
                vide = None
                continue
            lue = analyser_wants(fiche[2])
            if not lue:                        # plus aucune carte : seulement si c'était la dernière, et que ça dure
                vide = vide or time.monotonic()
                if not attendue and time.monotonic() - vide > 3:
                    return []
                continue
            vide, ici = None, [s.chemin for s in lue[0]]
            if sorted(map(unquote, ici)) == sorted(attendue):
                return lue[0]
            if len(ici) < len(attendue):       # page en cours d'affichage, ou plus de lignes parties que prévu
                time.sleep(2)
                encore = analyser_wants((automate.lire() or ("", False, []))[2])
                if encore and sorted(unquote(s.chemin) for s in encore[0]) == sorted(attendue):
                    return encore[0]
                if encore and len(encore[0]) < len(attendue):
                    return "autre"
        return None

    def faire(p, attendre):
        numero, (nom, cartes) = p.numero, demandes[p.numero]
        lue = lire_liste_affichee(automate, numero, attendre) if attendre else None
        if not lue:
            for c in cartes:
                resultat(numero, c, f"liste « {nom} » illisible, rien n'a été retiré", False)
            return
        souhaits = lue[0]
        time.sleep(PAGE_PRETE)                 # les scripts du site se chargent
        for c in cartes:
            retirees = 0
            while any(unquote(s.chemin) == c for s in souhaits):
                attendre()                     # l'arrêt demandé est pris en compte entre deux cartes
                if automate.sys.retirer_want(automate.page[0], c) is False:
                    resultat(numero, c, f"bouton de suppression introuvable dans « {nom} »", False)
                    break
                apres = confirmer(numero, c, [unquote(s.chemin) for s in souhaits])
                if apres is None or apres == "autre":
                    resultat(numero, c, "non confirmé par le site : vérifie ta liste" if apres is None else "la liste n'a pas changé comme prévu : vérifie-la sur le site", False)
                    print("Dans le doute, j'arrête là.")
                    del pages[1:]
                    return
                souhaits, retirees = apres, retirees + 1
                noter_wants(numero, souhaits)
            else:
                resultat(numero, c, f"retirée de « {nom} »" if retirees else f"n'était déjà plus dans « {nom} »", True)
        noter_wants(numero, souhaits)
        if getattr(automate, "fond", False) and len(pages) > 1:      # chaque suppression recharge la page : on revient au relais
            for _ in range(sum(traitees.get((numero, c), False) for c in cartes) + 1):
                if automate.sys.sur_relais():
                    break
                automate.sys.reculer(0)
                time.sleep(0.7)

    pages = []
    for numero, (nom, _) in demandes.items():
        p = page_liste(numero, nom)
        p.numero = numero
        pages.append(p)
    print("Reste devant l'écran pour la première liste : la suite se fait en arrière-plan." if relais
          else "Ne touche ni au clavier ni à la souris pendant ce temps.")
    try:
        ouvrir_session(automate, connexion, pause)
        visiter(pages, faire, automate, relais, pause, "Le ménage dans tes listes", ranger_seul=True)
    except KeyboardInterrupt:
        print("\nArrêté.")
    finally:
        automate.sys.fermer()
    print(f"\n{compte['retirees']} carte(s) sur {nombre} retirée(s) de tes listes.")
    return compte["retirees"] == nombre


# ---------------------------------------------------------------- remplir le panier Cardmarket

BOUTON_PANIER = "put in shopping cart"
EN_VACANCES = "vendeur en vacances"
CONFIRMATION = 15              # secondes laissées au site pour confirmer un ajout
PAGE_PRETE = 1.5               # secondes entre l'affichage d'une fiche et le premier clic : ses scripts se chargent


@dataclass
class Article:
    """Une ligne du panier calculé, à ajouter sur Cardmarket."""
    cle: str                    # identifiant choisi par le cockpit
    nom: str
    url: str
    vendeur: str
    etat: str
    langue: str
    reverse: bool
    prix: float
    quantite: int = 1
    paye: float = 0.0           # prix de l'offre vraiment ajoutée, ou trouvée plus chère ; 0 si aucune

    @property
    def chemin(self):
        return re.search(r"/Products/Singles/([^?#]+)", self.url).group(1)


def offres_achetables(jetons):
    """[(numéro du bouton d'achat dans la page, offre)] ; l'offre a les colonnes du CSV."""
    tout = Souhait("", "", 1, set(), "", "Any", 0)
    offres, numero, debut = [], 0, None
    for i, (texte, _, genre) in enumerate(jetons):
        if re.match(r"item location\s*:", texte, re.I):
            debut = i
        elif genre == "Button" and texte.strip().lower() == BOUTON_PANIER:
            numero += 1
            if debut is not None:
                lignes = analyser_jetons(jetons[debut:i + 1], tout)[0]
                if len(lignes) == 1:
                    offres.append((numero, lignes[0]))
            debut = None
    return offres


def montant_panier(jetons):
    """Ce qu'affiche le panier en haut de la page (« CART ( 60,52 € ) 1 »), ou None s'il est illisible."""
    return next((" ".join(texte.split()) for texte, lien, *_ in sans_icones(jetons) if re.search(r"/ShoppingCart/?$", lien)), None)


def trouver_offre(jetons, a):
    """(numéro du bouton, offre) de la ligne voulue la moins chère, ou None."""
    memes = [(prix_en_nombre(o["Prix"]), n, o) for n, o in offres_achetables(jetons)
             if o["Vendeur"].lower() == a.vendeur.lower() and o["Etat"] == a.etat and o["Langue"] == a.langue
             and o["Reverse"] == ("oui" if a.reverse else "non")]
    return min(memes, key=lambda x: x[:2])[1:] if memes else None


@dataclass(eq=False)
class Lot:
    """La page d'une carte et ce qu'on y prend, chez un ou plusieurs vendeurs ; ou le profil d'un vendeur à vérifier."""
    nom: str
    chemin: str
    url: str
    articles: list
    vendeur: str = ""


def remplir_panier(articles, automate, arret, connexion, suivi, relais=None):
    """
    Ajoute ces articles au panier Cardmarket, une page de carte à la fois. N'achète rien : la commande
    reste à valider sur le site. suivi(article, ajoutés, message) est appelée après chaque article.
    relais : pour continuer en arrière-plan après la première page.
    Au passage, les offres de chaque carte suivie sont relevées, avant le premier clic : après, celle du panier manquerait.
    Un clic n'est jamais refait sans savoir si le précédent a compté : mieux vaut un oubli qu'un doublon.
    Renvoie vrai si tout a été ajouté.
    """
    def pause():
        if arret():
            raise KeyboardInterrupt
        time.sleep(0.3)

    attente = [pause]                          # celle de la page en cours : en arrière-plan, elle surveille aussi la fenêtre
    faits, finis = Counter(), set()            # par article ; la même page peut revenir si la fenêtre s'est perdue en route

    def lire_fiche(a):
        """La page de cette carte, session ouverte ; attend sans limite de temps qu'elle soit devant."""
        while True:
            fiche = automate.lire()
            if fiche and a.chemin in unquote(fiche[0]) and not deconnecte(fiche[2]):
                return fiche
            automate._signaler_absence()
            attente[0]()

    def chercher(a):
        """Affiche plus d'offres jusqu'à trouver la ligne : (numéro, offre, fiche), ou None."""
        clics, vues, depuis = 0, -1, time.monotonic()
        while True:
            fiche = lire_fiche(a)
            trouvee = trouver_offre(fiche[2], a)
            if trouvee:
                return (*trouvee, fiche)
            tous = analyser_jetons(fiche[2], Souhait("", "", 1, set(), "", "Any", 0))[2]
            if len(tous) != vues:
                vues, depuis = len(tous), time.monotonic()
            # offres triées par prix : au-delà du prix attendu, inutile de continuer
            depasse = tous and None not in tous and tous == sorted(tous) and tous[-1] > a.prix + 0.005
            stable = time.monotonic() - depuis
            if stable > 1.5 and tous and (depasse or not fiche[1] or clics >= CLICS_MAX) or stable > 10:
                return None
            if stable > 0.5 and tous and fiche[1] and not depasse and automate.sys.cliquer_plus(automate.page[0]):
                clics, depuis = clics + 1, time.monotonic()
            attente[0]()

    def ajouter(a):
        """(exemplaires ajoutés, message). Un clic ajoute un exemplaire."""
        while faits[id(a)] < a.quantite:
            fait = faits[id(a)]
            trouvee = chercher(a)
            if not trouvee:
                return fait, "offre introuvable : vendue, ou modifiée depuis le relevé"
            numero, offre, fiche = trouvee
            prix = a.paye = prix_en_nombre(offre["Prix"])
            if prix > a.prix + 0.005:
                return fait, f"prix monté à {offre['Prix']} € : je ne l'ajoute pas"
            avant = montant_panier(fiche[2])
            if avant is None:
                return fait, "panier illisible en haut de la page : je n'ai pas cliqué"
            clic = automate.sys.cliquer_panier(automate.page[0], numero, offre["Vendeur"], prix)
            if clic is False:
                return fait, "la page a changé au moment du clic : je n'ai pas cliqué"
            fin = time.monotonic() + CONFIRMATION
            doute = fait, "ajout non confirmé par le site : vérifie ton panier avant de recommencer"
            try:
                while montant_panier(lire_fiche(a)[2]) in (avant, None):
                    if time.monotonic() > fin:
                        return doute
                    time.sleep(0.3)        # sans regarder l'arrêt : on veut savoir si ce clic a compté
            except Perdue:                 # fenêtre fermée juste après le clic : il a pu compter, on ne le refait pas
                return doute
            faits[id(a)] += 1
        return a.quantite, ""

    suivis, entieres, lettre = None, set(), prix_lettre()
    releves = set()

    def relever(lot):
        """Met à jour le relevé de cette carte avec sa page déjà ouverte. Un souci ici n'empêche jamais l'ajout."""
        nonlocal suivis
        try:
            if suivis is None:
                suivis = souhaits_suivis() if (DOSSIER / "lecture_verifiee.txt").exists() else {}
                entieres.update(cartes_entieres(lire_listes()) if suivis else ())
            s, listings = suivis.get(lot.articles[0].url), lire_listings()
            if not s or est_recente(listings.get(s.url), RELU_H) and a_jour(listings[s.url], s.url in entieres):
                return
            lu = automate.derouler(s, None if s.url in entieres else lettre, attente[0])
            if not lu or not lu[0] or not lu[2] or not lecture_saine(*lu[:2]):
                return
            noter_releve(listings, s, lu[0], automate.reste)
            releves.add(s.url)
            print(f"  Relevé mis à jour : {len(lu[0])} offres")
        except (OSError, ValueError, KeyError) as e:
            print(f"  ! Relevé non mis à jour : {e}")

    compte = {"complets": 0, "doutes": 0}
    lots = {}
    for a in articles:                         # une carte prise chez deux vendeurs : une seule page
        lots.setdefault(a.url, Lot(a.nom, a.chemin, lieux.adresse(a.url), [])).articles.append(a)
    pages = list(lots.values())

    des_vendeurs = {}                          # vendeur -> ses articles
    for a in articles:
        des_vendeurs.setdefault(a.vendeur, []).append(a)
    absentes, vus, verifies, partis = defaultdict(list), set(), set(), set()

    def en_vacances(lot):
        """Le profil de ce vendeur dit-il « On Vacation » ?"""
        fin, debut = time.monotonic() + 15, None
        while time.monotonic() < fin:
            textes = [t.strip().lower() for t, *_ in sans_icones(lire_fiche(lot)[2])]
            if "on vacation" in textes:
                return True
            if lot.vendeur.lower() in textes:
                debut = debut or time.monotonic()
                if time.monotonic() - debut > 2:
                    return False
            attente[0]()
        return False

    def verifier_vendeur(lot, attendre):
        print(f"  {lot.vendeur} : ses cartes sont introuvables, je regarde s'il est en vacances.")
        attente[0] = attendre or pause
        if not attendre or not en_vacances(lot):
            print("  Pas en vacances : ses cartes sont vendues, ou modifiées.")
            return
        partis.add(lot.vendeur)
        try:
            lieux.noter_vacances(lot.vendeur)
        except (OSError, ValueError) as e:
            print(f"  ! Vacances non notées : {e}")
        print(f"  ! {lot.vendeur} est en vacances : je mets ses offres de côté jusqu'à son retour.")
        for a in absentes[lot.vendeur]:
            suivi(a, faits[id(a)], EN_VACANCES)

    def faire(lot, attendre):
        if lot.vendeur:
            return verifier_vendeur(lot, attendre)
        if attendre:
            attente[0] = attendre
            time.sleep(PAGE_PRETE)
            if any(id(a) not in finis for a in lot.articles) and not any(faits[id(a)] for a in lot.articles):
                relever(lot)
        for a in lot.articles:
            if id(a) in finis:
                continue
            pause()                            # l'arrêt demandé compte ici, jamais entre un clic et sa confirmation
            print(f"[{len(finis) + 1}/{len(articles)}] {a.nom} chez {a.vendeur}")
            fait, message = (faits[id(a)], EN_VACANCES) if a.vendeur in partis else ajouter(a) if attendre else (faits[id(a)], "page illisible")
            finis.add(id(a))
            compte["complets"] += fait == a.quantite
            compte["doutes"] = compte["doutes"] + 1 if "non confirmé" in message else 0
            print(f"  {'Ajoutée' if fait == a.quantite else '! ' + message}"
                  + (f" ({fait} sur {a.quantite})" if a.quantite > 1 else ""))
            suivi(a, fait, message)
            if message.startswith("offre introuvable"):
                absentes[a.vendeur].append(a)
            elif attendre and message != EN_VACANCES:
                vus.add(a.vendeur)
            # aucune de ses cartes n'est là : toutes vendues, c'est peu probable
            if (a.vendeur not in vus | verifies and absentes[a.vendeur]
                    and len(absentes[a.vendeur]) >= min(2, len(des_vendeurs[a.vendeur]))):
                verifies.add(a.vendeur)
                pages.insert(1, Lot(f"Profil de {a.vendeur}", f"/Users/{a.vendeur}", f"{BASE}/en/Pokemon/Users/{a.vendeur}", [], a.vendeur))
        if compte["doutes"] >= ECHECS_MAX and len(pages) > 1:
            print("Le site ne confirme plus les ajouts : j'arrête là.")
            del pages[1:]

    print("Reste devant l'écran pour la première page : la suite se fait en arrière-plan." if relais
          else "Mode automatique : ne touche ni au clavier ni à la souris pendant l'ajout.")
    try:
        ouvrir_session(automate, connexion, pause)
        visiter(pages, faire, automate, relais, pause, "L'ajout au panier")
    except KeyboardInterrupt:
        print("\nArrêté.")
    finally:
        automate.sys.fermer()
    if releves:
        print(f"\n{len(releves)} carte(s) mise(s) à jour dans le relevé.")
    print(f"\n{compte['complets']} article(s) sur {len(articles)} dans ton panier Cardmarket. "
          "Vérifie-le et valide la commande toi-même sur le site.")
    return compte["complets"] == len(articles)


def scraper(source, tout, telechargements, attente=ATTENTE_CONNEXION, patience=PATIENCE, rythme=1.0,
            automate=None, arret=None, toutes=False,
            connexion=None, relais=None, sauf=()):
    """Relève les cartes d'une source, ou d'une liste de sources ; les pages enregistrées par l'automate
    sont effacées à la fin.
    arret() : fourni par le cockpit, renvoie vrai quand il faut s'arrêter.
    toutes : lire toutes les offres, même celles trop chères pour servir.
    connexion : fourni par le cockpit ; .attend indique qu'on attend la connexion, .faite() qu'elle est
    confirmée à la main.
    relais : fourni par le cockpit pour continuer en arrière-plan après la première carte.
    sauf : adresses, sans critères, des cartes déjà achetées ; leur ancien relevé reste en place."""
    with tempfile.TemporaryDirectory(prefix="cardmarket_", ignore_cleanup_errors=True) as pages:
        try:
            return _scraper([source] if isinstance(source, str) else list(source), tout, telechargements, attente, patience, rythme, automate, Path(pages), arret,
                            None if toutes else prix_lettre(), connexion, relais if automate else None, {s.split("?")[0] for s in sauf})
        finally:
            if automate:
                automate.sys.fermer()


def _scraper(sources, tout, telechargements, attente, patience, rythme, automate, pages, arret, lettre, connexion, relais=None, sauf=frozenset()):
    """Ouvre les pages et complète le CSV. Renvoie vrai si toutes les cartes ont été relevées."""
    DOSSIER.mkdir(parents=True, exist_ok=True)
    dossiers = [d for d in (DOSSIER, telechargements, pages) if d.is_dir()]
    numeros = count(1)
    vus = {}
    for d in dossiers:                         # ce qui existe déjà n'est pas une nouvelle page
        for p in d.glob("*.htm*"):
            info = p.stat()
            vus[p] = (info.st_mtime_ns, info.st_size)
    wants = None                               # numéro de la liste Wants en cours de lecture
    listings, faites, souhaits, a_faire, liste, lues = {}, set(), [], [], [], set()
    affichage = {}                             # {url: toutes les offres utiles sont-elles affichées ?}
    partielles = []                            # cartes dont il manque peut-être des offres
    coupees = {}                               # {url: la lecture s'est-elle arrêtée avant la dernière offre ?}
    entieres = set()                           # cartes dont il faut lire toutes les offres

    def derouler(s, entre=None):
        """Lit les offres affichées, jusqu'au bout ou jusqu'à la limite de prix selon la carte."""
        lu = automate.derouler(s, None if s.url in entieres else lettre, entre or pause)
        if lu:
            coupees[s.url] = automate.reste
        return lu

    def relever(ouverte=None):
        """Lit les pages qui viennent d'être enregistrées."""
        for p, html in nouvelles_pages(dossiers, vus):
            if hash(html) in lues:                   # même fichier signalé deux fois par le navigateur
                continue
            lues.add(hash(html))
            if "data-id-want" in html:
                if wants and re.search(rf"/Wants/{wants}\b", html):
                    liste[:] = [p]
                continue
            chemin = chemin_de_page(html)
            if not chemin:
                continue                       # page sans rapport (connexion, autre site)
            # la carte ouverte d'abord, sinon une autre de la liste (de préférence pas encore relevée)
            memes = sorted((s for s in souhaits if s.chemin == chemin), key=lambda s: s.url in faites)
            cible = ouverte if ouverte and chemin == ouverte.chemin else memes[0] if memes else ouverte
            if cible and not memes:            # redirection probable vers une autre adresse
                print(f"  ! Page « {chemin} » prise pour {cible.nom} : vérifie que c'est la bonne carte.")
            if cible:
                lignes, ecartees = lire_offres(html, cible)
                nombre = sum(bool(x["Vendeur"]) for x in lignes) + sum(ecartees.values())
                # sans l'automate (page enregistrée à la main), 50 offres pile trahissent un oubli du bouton
                complet = affichage.get(cible.url, nombre != OFFRES_PAR_PAGE)
                ranger(cible, lignes, ecartees, complet and not maximum_atteint(html))

    def ranger(cible, lignes, ecartees, complet):
        """Met les offres d'une carte dans le CSV."""
        lignes = noter_releve(listings, cible, lignes, coupees.get(cible.url, not complet))
        faites.add(cible.url)
        offres = [x for x in lignes if x["Vendeur"]]
        bonnes = sum(x["Conforme"] == "oui" for x in offres)
        ou = "tous pays" if lieux.zone() == lieux.MONDE else lieux.PAYS[lieux.zone()][1]
        print(f"  {cible.nom} : {len(offres)} offres ({ou}), dont {bonnes} conformes"
              + "".join(f", {n} {motif} écartée(s)" for motif, n in ecartees.items()))
        if not complet:
            partielles.append(cible.nom)
            print("  ! Il reste peut-être des offres non affichées pour cette carte.")

    def pause():
        if arret and arret():
            raise KeyboardInterrupt
        time.sleep(min(rythme, 0.3))

    def verifier_lecture(s):
        """Lit une carte des deux façons. Vrai si la lecture directe donne exactement la même chose."""
        automate.nouvelle_page()
        webbrowser.open_new_tab(lieux.adresse(s.url))
        directe = derouler(s) if affichee([s]) else None
        affichage[s.url] = bool(directe and directe[2])
        automate.aveugle = directe is None
        terminer(s, ouverte=True)
        if s.url not in faites:
            return False
        ecarts = differences(directe[0], listings[s.url]) if directe else ["page illisible par l'accessibilité"]
        if not ecarts:
            print("  Lecture directe vérifiée : pas besoin de Ctrl+S pour la suite.")
            return True
        DIAGNOSTIC.write_text("\n".join([s.nom, s.url, *ecarts, "", *(
            " | ".join(j) for j in (automate.fiche or ("", False, []))[2])]), encoding="utf-8")
        print(f"  Lecture directe différente ({len(ecarts)} écart(s), voir {DIAGNOSTIC.name}).")
        return False

    def lire_directement(cartes):
        """Lit ces cartes sans Ctrl+S, la suivante se chargeant pendant ce temps. Renvoie celles qui restent."""
        restantes, ratees, echecs = list(cartes), [], 0
        while restantes and echecs < ECHECS_MAX:
            lot, restantes = restantes[:PRECHARGE], restantes[PRECHARGE:]
            for s in lot:
                webbrowser.open_new_tab(lieux.adresse(s.url))
            echecs += 1                        # remis à zéro si tout le lot est lu
            while lot:
                s = affichee(lot)
                if not s:                      # page illisible
                    break
                lot.remove(s)
                print(f"[{len(faites) + 1}/{len(a_faire)}] {s.nom}")
                lu = derouler(s)
                if lu and not lecture_saine(*lu[:2]):
                    print("  ! Offres mal lues : la page du site a peut-être changé.")
                    lu = None
                if lu:
                    ranger(s, *lu[:3])
                    automate.fermer_onglet()
                else:
                    ratees.append(s)
                    break
            else:
                echecs = 0
            ratees += lot
        return ratees + restantes

    def ranger_fond(fond):
        """Range la fenêtre du relevé et dit que la place est libre."""
        fond.ranger()
        print("La suite se fait en arrière-plan : tu peux utiliser ton PC. La fenêtre du relevé est rangée en bas à "
              "droite de l'écran ; laisse la session Windows ouverte.")
        if automate.notifier:
            automate.notifier("Tu peux faire autre chose", "Le relevé continue en arrière-plan. Je te préviens si j'ai besoin de toi.")

    def lire_listes_en_fond():
        """
        Lit les listes Wants dans la fenêtre du relevé, rangée dès la première. Renvoie {source: ((souhaits, alertes), nom)}
        et laisse la fenêtre ouverte pour les cartes ; une liste absente du résultat se relit au premier plan.
        """
        nonlocal fond_pret, relais
        lues, a_lire = {}, [s for s in sources if id_wants(s)]
        connues, f = {k: x["nom"] for k, x in lire_listes().items()}, Fond(automate, relais, pause)
        automate.sys.eveille(True)
        fond_pret = f
        if not f.ouvrir():
            fermer_fond()
            return lues
        for n, source in enumerate(a_lire):
            numero = id_wants(source)
            print(f"Lecture de la liste {connues.get(numero, numero)} ({n + 1} sur {len(a_lire)})...")
            while True:
                try:
                    ouverte = f.aller(page_liste(numero, connues.get(numero, "")), not f.rangee)
                    if ouverte is False:
                        rangee = f.rangee
                        fermer_fond()
                        if rangee:
                            attendre_retour(automate, relais, pause, FOND_IMPOSSIBLE)
                        relais = None          # inutile de réessayer pour les cartes
                        print("Je continue au premier plan : ne touche ni au clavier ni à la souris.")
                        return lues
                    if ouverte and not f.rangee and n:      # le retour au relais est vérifié à la deuxième liste
                        ranger_fond(f)
                    lue = lire_liste_affichee(automate, numero, f.pause) if ouverte else None
                    break
                except Perdue:
                    continue
            if lue:
                lues[source] = lue, nom_depuis_titre(automate.page[1] if automate.page else "")
            else:
                print("  ! Liste illisible en arrière-plan, reprise au premier plan.")
        if len(lues) < len(a_lire):            # il faut le clavier : la fenêtre se ferme, et on attend ton retour
            rangee = f.rangee
            fermer_fond()
            if rangee:
                attendre_retour(automate, relais, pause, "une liste ne se lit pas en arrière-plan. Reviens sur le cockpit et clique sur « Reprendre », puis laisse le PC tranquille.")
        return lues

    def fermer_fond():
        nonlocal fond_pret
        if fond_pret:
            fond_pret.fermer()
            automate.sys.eveille(False)
        fond_pret = None

    fond_pret = None                           # fenêtre du relevé déjà ouverte par la lecture des listes

    def lire_en_fond(cartes):
        """Lit ces cartes en arrière-plan dès que la première est lue. Renvoie celles qui restent."""
        nonlocal fond_pret
        fond, ratees, echecs = fond_pret or Fond(automate, relais, pause), [], 0
        automate.sys.eveille(True)
        try:
            if not fond_pret and not fond.ouvrir():
                print("La fenêtre du relevé ne s'est pas ouverte : je continue au premier plan.")
                return lire_directement(cartes[:1]) + lire_directement(cartes[1:])
            for n, s in enumerate(cartes):
                while True:
                    try:
                        ouverte = fond.aller(s, n < 2 and not fond.rangee)
                        if ouverte is False:
                            fond.fermer()
                            if fond.rangee:
                                attendre_retour(automate, relais, pause, FOND_IMPOSSIBLE)
                            print("Je continue au premier plan : ne touche ni au clavier ni à la souris.")
                            return ratees + lire_directement(cartes[n:])
                        print(f"[{len(faites) + 1}/{len(a_faire)}] {s.nom}")
                        lu = derouler(s, fond.pause) if ouverte else None
                        break
                    except Perdue:
                        continue
                if lu and not lecture_saine(*lu[:2]):
                    print("  ! Offres mal lues : la page du site a peut-être changé.")
                    lu = None
                if lu:
                    ranger(s, *lu[:3])
                    echecs = 0
                else:
                    print(f"  ! {s.nom} illisible, reprise à la fin.")
                    ratees.append(s)
                    echecs += 1
                    if echecs >= ECHECS_MAX:
                        return ratees + cartes[n + 1:]
                if ouverte and n + 1 < len(cartes) and not fond.rangee:      # le retour au relais est vérifié à la carte suivante
                    ranger_fond(fond)
            return ratees
        finally:
            fond_pret = None
            fond.fermer()
            automate.sys.eveille(False)

    def lire_cartes(cartes):
        return (lire_en_fond if relais else lire_directement)(cartes)

    def affichee(lot):
        return attendre_fiche(automate, lot, pause)

    def se_connecter():
        ouvrir_session(automate, connexion, pause)

    def lire_liste(url):
        """La liste Wants lue directement : (souhaits, alertes), ou None s'il faut passer par Ctrl+S."""
        automate.nouvelle_page()
        webbrowser.open_new_tab(url)
        return lire_liste_affichee(automate, wants, pause)

    def attendre(fini, secondes, ouverte=None):
        """Surveille les enregistrements jusqu'à ce que fini() soit vrai ou que le temps soit écoulé."""
        fin = time.monotonic() + (secondes or 0)          # secondes = None : sans limite
        while True:
            relever(ouverte)
            if arret and arret():
                raise KeyboardInterrupt
            if fini() or secondes is not None and time.monotonic() > fin:
                return
            time.sleep(rythme)

    def obtenir(url, fini, ouverte=None):
        """Ouvre une page et attend son enregistrement, fait par l'automate ou à la main."""
        if automate:
            automate.nouvelle_page()
        webbrowser.open_new_tab(url)
        if not automate:
            attendre(fini, patience + (0 if ouverte else attente), ouverte)
            return
        terminer(ouverte, fini)

    def terminer(s, fini=None, ouverte=False):
        """Enregistre par Ctrl+S la page déjà ouverte. ouverte : ses offres sont déjà toutes affichées."""
        fini = fini or (lambda: s.url in faites)
        morceau, nom = (s.chemin, s.nom) if s else (f"/Wants/{wants}", "")
        for _ in range(ESSAIS):
            # sans limite de temps, et jamais de frappe sur une page de connexion
            attendre(lambda: fini() or automate.bonne_page(morceau, nom) and automate.prete(), None, s)
            if fini():                                 # enregistrée à la main
                return
            if s and not ouverte:
                lu = derouler(s)
                affichage[s.url] = bool(lu and lu[2])
            if automate.enregistrer(pages / f"page{next(numeros)}.html"):
                attendre(fini, DELAI_FICHIER, s)
            if fini():
                automate.fermer_onglet()
                return
        print("  Ctrl+S automatique sans succès : fais Ctrl+S puis Entrée toi-même sur cette page.")
        attendre(fini, patience, s)

    if automate:
        print("Mode automatique : ne touche ni au clavier ni à la souris "
              + ("jusqu'au passage en arrière-plan." if relais else "pendant le relevé."))
    else:
        print("Enregistrements surveillés dans : " + ", ".join(str(d) for d in dossiers if d != pages))
    def lire_une_liste(source, deja=None):
        """Souhaits d'une source, qui est aussi notée dans listes.json ; [] si elle n'a pas pu être lue."""
        nonlocal wants, attente
        wants, lue, nom = id_wants(source), None, ""
        liste.clear()
        if wants:
            url = f"{BASE}/en/Pokemon/Wants/{wants}"
            if automate and attente:
                webbrowser.open_new_tab(url)
                print(f"Connecte-toi si besoin : la suite démarre dans {attente} s.")
                attendre(lambda: liste, attente)
                attente = 0
            if not automate:
                print("Connecte-toi si besoin, puis Ctrl+S et Entrée sur la page de ta liste.")
            if deja:                           # déjà lue en arrière-plan
                lue, nom = deja
            elif automate and not liste:
                print(f"Lecture de la liste Wants {wants}...")
                lue = lire_liste(url)
                nom = nom_depuis_titre(automate.page[1] if automate.page else "")
                if lue:
                    automate.fermer_onglet()
                else:
                    print("Lecture directe de la liste impossible : je passe par Ctrl+S.")
                    automate.nouvelle_page()
                    terminer(None, lambda: liste)
            elif not liste:
                obtenir(url, lambda: liste)
            if not liste and not lue:
                print("Liste non enregistrée : relance quand tu es prêt.")
                return []
            if liste:
                titre = re.search(r"<title>([^<]*)</title>", lire(liste[0]))
                nom = nom_depuis_titre(unescape(titre.group(1))) if titre else nom
        chemin_liste = Path(source) if not wants else liste[0] if liste else None
        cartes, alertes = lue or lire_source(chemin_liste)
        if wants and cartes:
            chemin_liste = ecrire_wants(cartes, wants)
            cartes, avis = lire_source(chemin_liste)
            alertes += avis
            print(f"Liste recopiée dans {chemin_liste}")
        for a in alertes:
            print("!", a)
        if lue and not cartes and wants:
            noter_wants(wants, [])
            print(f"Liste {nom or wants} vide : rien à relever.")
            return None
        if not cartes:
            print(f"Aucune carte à l'unité trouvée dans {chemin_liste or source}")
            return []
        noter_liste(source, cartes, nom)
        DERNIERE_SOURCE.write_text(source, encoding="utf-8")
        return cartes

    echouees = []                              # listes qui n'ont pas pu être lues
    try:
        connecter = bool(automate and connexion)
        if connecter and any(map(id_wants, sources)):
            se_connecter()
            connecter = False
        toutes_cartes = {}
        en_fond = bool(automate and relais and not attente and (DOSSIER / "lecture_verifiee.txt").exists() and any(map(id_wants, sources)))
        deja = lire_listes_en_fond() if en_fond else {}
        for source in sources:
            cartes = lire_une_liste(source, deja.get(source))
            if cartes is None:                 # liste vide sur le site
                continue
            if not cartes:
                echouees.append(nom_liste(source))
            for s in cartes:
                toutes_cartes.setdefault(s.url, s)
        if not toutes_cartes:
            return not echouees

        # une carte présente dans plusieurs listes n'est relevée qu'une fois
        listes = lire_listes()
        voulues = quantites_voulues(listes)
        entieres |= cartes_entieres(listes)
        souhaits += [replace(s, quantite=voulues[s.url]) for s in toutes_cartes.values()]
        anciens = lire_listings()
        achetees = 0
        noter_historique(anciens)              # les prix d'avant, s'ils n'y sont pas déjà
        for s in souhaits:
            avant = [{**x, "Quantité voulue": s.quantite} for x in anciens.get(s.url, [])]
            # l'ancien relevé reste en place jusqu'au nouveau : un arrêt en route ne fait rien perdre
            listings[s.url] = avant if avant and "Suivi seul" in avant[0] else [ligne_vide(s)]
            if s.url.split("?")[0] in sauf:
                achetees += 1
            elif tout or not a_jour(avant, lettre is None or s.url in entieres):
                a_faire.append(s)
        for lien, lignes in anciens.items():   # les cartes des autres listes restent telles quelles
            if lien in voulues and lien not in listings:
                listings[lien] = [{**x, "Quantité voulue": voulues[lien]} for x in lignes]
        ecrire_listings(listings)
        print(f"{len(souhaits)} cartes, {len(a_faire)} à relever.")
        if achetees:
            print(f"{achetees} carte(s) déjà achetée(s), ignorée(s).")
        if a_faire and attente and not wants:
            webbrowser.open_new_tab(lieux.adresse(a_faire[0].url))
            print(f"Connecte-toi si besoin : la suite démarre dans {attente} s.")
            attendre(lambda: a_faire[0].url in faites, attente, a_faire[0])
        if a_faire:
            print(("" if automate else "Pour chaque carte : « afficher plus » jusqu'au bout, puis Ctrl+S et Entrée. ")
                  + "La suivante s'ouvre toute seule." + ("" if arret else " Ctrl+C ici pour arrêter.") + "\n")
        if automate and a_faire:
            if connecter:
                se_connecter()
            limitees = 0 if lettre is None else sum(s.url not in entieres for s in a_faire)
            if len(a_faire) > limitees:
                print(f"{len(a_faire) - limitees} carte(s) lues jusqu'à la dernière offre.")
            if limitees:
                print(f"{limitees} carte(s) lues jusqu'à " + f"{lettre:.2f}".replace(".", ",")
                      + " € au-dessus de l'offre la moins chère.")
            verifiee = DOSSIER / "lecture_verifiee.txt"
            if verifiee.exists():              # la première carte toujours seule, puis les autres deux par deux
                reste = lire_en_fond(a_faire) if relais else lire_directement(a_faire[:1]) + lire_directement(a_faire[1:])
                if reste:
                    verifiee.unlink()
                    automate.aveugle = not faites      # rien de lisible du tout : ne pas attendre sur chaque carte
                    print(f"{len(reste)} carte(s) à reprendre par Ctrl+S ; la lecture directe sera revérifiée la prochaine fois.")
            else:
                print("Première carte lue des deux façons, avec un Ctrl+S, pour vérifier la lecture directe.")
                for n, s in enumerate(a_faire[:VERIFICATIONS], 1):   # une fiche inhabituelle ne condamne pas tout
                    print(f"[{n}/{len(a_faire)}] {s.nom}")
                    if verifier_lecture(s):
                        verifiee.write_text(f"Lecture directe vérifiée le {datetime.now().strftime(FORMAT_DATE)} sur {s.nom}\n"
                                            "Efface ce fichier pour refaire la vérification.\n", encoding="utf-8")
                        reste = lire_cartes(a_faire[n:]) if a_faire[n:] else []
                        if reste:
                            print(f"Lecture directe interrompue : {len(reste)} carte(s) à reprendre par Ctrl+S.")
                        break
                else:
                    print("Lecture directe non fiable : je continue par Ctrl+S.")
        echecs = 0
        if relais and faites and len(faites) < len(a_faire):
            attendre_retour(automate, relais, pause, f"{len(a_faire) - len(faites)} carte(s) à enregistrer par Ctrl+S. Reviens sur le cockpit et clique sur "
                            "« Reprendre », puis laisse le PC tranquille.")
        for n, s in enumerate(a_faire, 1):
            if s.url in faites:
                continue
            print(f"[{len(faites) + 1 if automate else n}/{len(a_faire)}] {s.nom}")
            obtenir(lieux.adresse(s.url), lambda: s.url in faites, s)
            if s.url in faites:
                echecs = 0
                continue
            echecs += 1
            if automate and echecs >= ECHECS_MAX:
                print(f"  {echecs} pages ratées d'affilée : j'arrête là.")
                break
            print("  pas d'enregistrement, je passe à la suivante")
    except KeyboardInterrupt:
        print("\nArrêté.")
    finally:
        fermer_fond()
    if not listings:
        return False
    restent = sum(s.url not in faites for s in a_faire)
    print(f"\nListings : {LISTINGS}")
    if partielles:
        print(f"! Offres peut-être incomplètes : {', '.join(dict.fromkeys(partielles))}")
    if echouees:
        print(f"! Listes non lues : {', '.join(echouees)}")
    print(f"Il manque {restent} carte(s) : relance pour les compléter." if restent
          else "Tout est relevé." + ("" if arret else " Ensuite : python 2_optimiser_panier.py"))
    return not restent and not echouees


# ---------------------------------------------------------------- menu

def parcourir(dossier=False):
    """Fenêtre de choix de Windows ; à défaut, chemin tapé dans la console."""
    try:
        import tkinter
        from tkinter import filedialog
        racine = tkinter.Tk()
    except Exception:
        return input("Chemin (tu peux le glisser ici) > ")
    racine.withdraw()
    racine.attributes("-topmost", True)
    depart = str(Path(__file__).resolve().parent)
    try:
        if dossier:
            return filedialog.askdirectory(parent=racine, initialdir=depart, title="Dossier des listes de cartes")
        return filedialog.askopenfilename(
            parent=racine, initialdir=depart, title="Fichier d'URL de cartes",
            filetypes=[("Listes de cartes", "*.txt *.csv *.xlsx *.xlsm"), ("Tous les fichiers", "*.*")])
    finally:
        racine.destroy()


def oui(question):
    return input(f"{question} [O/n] > ").strip().lower() in ("", "o", "oui", "y", "yes")


def optimiser(source):
    subprocess.run([sys.executable, str(Path(__file__).resolve().parent / "2_optimiser_panier.py"),
                    *(["--listes", cle_liste(source)] if source else [])])


def demander_source(choix, derniere):
    if choix == "1":
        return parcourir()
    if choix == "2":
        return parcourir(dossier=True)
    if choix == "3":
        lien = input("Lien ou numéro de la liste Wants > ").strip()
        return f"{BASE}/en/Pokemon/Wants/{lien}" if lien.isdigit() else lien
    return derniere


def menu(tout, telechargements, automate):
    while True:
        derniere = DERNIERE_SOURCE.read_text(encoding="utf-8").strip() if DERNIERE_SOURCE.exists() else ""
        print("\n=== Relevé Cardmarket ===\n"
              "  1. Un fichier de cartes (.txt, .csv, .xlsx)\n"
              "  2. Un dossier de fichiers\n"
              "  3. Une liste Wants Cardmarket")
        if derniere:
            print(f"  4. Reprendre la dernière source : {derniere}")
        print("  5. Optimiser le panier avec le dernier relevé\n"
              "  0. Quitter")
        choix = input("Ton choix > ").strip()
        if choix == "0":
            return
        if choix == "5":
            optimiser(derniere)
            continue
        if choix not in ("1", "2", "3") and not (choix == "4" and derniere):
            print("Choix non reconnu.")
            continue
        source = demander_source(choix, derniere)
        if not source:                         # fenêtre de choix refermée
            continue
        try:
            source = verifier_source(source)
            if not id_wants(source):           # la liste Wants, elle, n'est lisible qu'une fois connecté
                cartes = lire_source(Path(source))[0]
                if not cartes:
                    print("Aucune URL de carte à l'unité trouvée.")
                    continue
                if not oui(f"{len(cartes)} carte(s) trouvée(s). Continuer ?"):
                    continue
        except Exception as e:
            print(f"Source illisible : {e}")
            continue
        refaire = tout
        if not tout and any(map(est_recente, lire_listings().values())):
            refaire = input("Refaire aussi les cartes relevées depuis moins de 24 h ? [o/N] > "
                            ).strip().lower() in ("o", "oui", "y", "yes")
        webbrowser.open_new_tab(f"{BASE}/en/Pokemon")
        input("\nCardmarket s'ouvre dans ton navigateur. Connecte-toi, puis reviens ici et appuie sur Entrée > ")
        if scraper(source, refaire, telechargements, attente=0, automate=automate) and oui("Optimiser le panier maintenant ?"):
            optimiser(source)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("source", nargs="?", help="URL de liste Wants, fichier d'URL ou dossier (sans rien : menu)")
    ap.add_argument("--tout", action="store_true", help="redemande aussi les cartes relevées récemment")
    ap.add_argument("--attente", type=int, default=ATTENTE_CONNEXION, metavar="S",
                    help="secondes pour se connecter (défaut : %(default)s)")
    ap.add_argument("--telechargements", type=Path, default=Path.home() / "Downloads",
                    help="dossier où ton navigateur enregistre (Téléchargements par défaut)")
    ap.add_argument("--toutes-offres", action="store_true", help="lit aussi les offres trop chères pour servir")
    ap.add_argument("--manuel", action="store_true", help="fais Ctrl+S toi-même sur chaque page")
    args = ap.parse_args()
    automate = None
    if not args.manuel:
        if sys.platform == "win32":
            automate = Automate(Windows())
        else:
            print("Le Ctrl+S automatique ne marche que sous Windows : passage en mode manuel.")
    try:
        if not args.source:
            menu(args.tout, args.telechargements, automate)
            return
        source = verifier_source(args.source)
    except ValueError as e:
        sys.exit(str(e))
    except (KeyboardInterrupt, EOFError):
        print()
        return
    sys.exit(0 if scraper(source, args.tout, args.telechargements, args.attente, automate=automate,
                          toutes=args.toutes_offres) else 1)


if __name__ == "__main__":
    for flux in (sys.stdout, sys.stderr):
        if hasattr(flux, "reconfigure"):
            flux.reconfigure(encoding="utf-8")
    main()
