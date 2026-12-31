# -*- coding: utf-8 -*-
"""
Script 2 : calcule l'achat le moins cher, frais de port compris, à partir de Panier/listings.csv

  python 2_optimiser_panier.py                      réglages par défaut
  python 2_optimiser_panier.py --comparer           compare les quatre modes de suivi
  python 2_optimiser_panier.py --suivi tout --cartes "Meowth,Zapdos" --max-vendeurs 5
  python 2_optimiser_panier.py --listes "Dragon"    seulement les cartes de ces listes

Le cockpit (Cardmarket.bat) propose les mêmes réglages dans le navigateur.

Résultat : Panier/panier_a_acheter.html, qui s'ouvre tout seul dans le navigateur. Un bloc par
vendeur, un lien par carte, et une case à cocher au fur et à mesure (les coches sont gardées).

Frais de port : ceux que Cardmarket facture, dans la grille Panier/frais_port.csv.
Nouveaux vendeurs : reconnus à leur nombre de ventes dans le relevé. Pour corriger un vendeur, mets oui
ou non dans Panier/vendeurs.csv : ce fichier passe avant le relevé.
Mets « non » dans la colonne Conforme du CSV pour écarter une offre.
Vendeurs à ne jamais proposer, dont ton propre compte : Panier/vendeurs_exclus.txt, un par ligne.

Installation : python -m pip install numpy scipy pandas
"""
import argparse
import contextlib
import json
import re
import sqlite3
import sys
import time
import unicodedata
import webbrowser
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from html import escape
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote, unquote

import numpy as np
import pandas as pd
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import csr_matrix

import pays as lieux

DOSSIER = Path(__file__).resolve().parent / "Panier"
LISTINGS = DOSSIER / "listings.csv"
FRAIS_CSV = DOSSIER / "frais_port.csv"
VENDEURS_CSV = DOSSIER / "vendeurs.csv"
LISTES = DOSSIER / "listes.json"        # écrit par le script 1
HISTORIQUE = DOSSIER / "historique.db"  # écrit par le script 1
FOUILLES = DOSSIER / "fouilles.json"    # écrit par le script 6
CORRECTIONS = DOSSIER / "corrections.json"      # offres écartées ou dont l'état est corrigé depuis le cockpit
SORTIE = DOSSIER / "panier_a_acheter.html"

BASE = "https://www.cardmarket.com"
EXCLUS_TXT = DOSSIER / "vendeurs_exclus.txt"      # ton propre compte et les vendeurs à éviter, un par ligne
VENDEURS_EXCLUS = ({v.strip().lower() for v in EXCLUS_TXT.read_text(encoding="utf-8-sig").splitlines() if v.strip()}
                   if EXCLUS_TXT.exists() else set()) | {lieux.lire()["pseudo"].lower()} - {""}
ETATS = ["MT", "NM", "EX", "GD", "LP", "PL", "PO"]   # du meilleur au moins bon
PRIX_FACTICE = 9_000           # au-delà, le vendeur bloque sa carte : ce n'est pas un vrai prix
PENALITE = 100_000             # coût fictif d'une carte non achetée : on l'évite toujours si possible

# Au-delà de ce montant, l'envoi suivi est obligatoire.
SEUIL_SUIVI = 25.0
CHEZ_MOI = lieux.lire()["pays"]
PAYS_VENDEUR = {}              # vendeur en minuscules -> son pays, d'après le relevé
SEUIL_SUIVI_NOUVEAU = 0.0      # le même seuil pour un nouveau vendeur : fixé par le mode de suivi
# Cardmarket ne publie pas de montant minimum pour les nouveaux vendeurs : d'où le choix du mode.
MODES = {   # mode -> (nom, explication, seuil des nouveaux vendeurs)
    "prudent": ("Nouveaux vendeurs suivis", "Suivi compté dès le premier euro chez un nouveau vendeur", 0.0),
    "dix": ("Nouveaux suivis dès 10 €", "Lettre simple jusqu'à 10 € chez un nouveau vendeur", 10.0),
    "minimum": ("Suivi minimum", "Les nouveaux vendeurs sont traités comme les autres", SEUIL_SUIVI),
    "tout": ("Tout en suivi", "Toutes les commandes partent en envoi suivi", 0.0),
}
# Cardmarket protège les 5 premières ventes d'un vendeur. On prend large : moins de 10 ventes, soit les
# vendeurs « pas assez de ventes pour être noté », car le compteur peut avoir bougé d'ici la commande.
VENTES_NOUVEAU = 10
NOUVEAUX_VENDEURS = set()      # rempli depuis le relevé et vendeurs.csv
VENDEURS_SUIVI = set()         # suivi toujours obligatoire ; complété par la colonne « Suivi seul » du relevé
VENTES = {}                    # nombre de ventes par vendeur, pour repérer les nouveaux
TOUT_SUIVI = False             # vrai en mode « tout »

# Port facturé par Cardmarket = affranchissement + forfait d'emballage.
# Lettres de 20 / 50 / 100 g = 4 / 17 / 40 cartes selon Cardmarket ; colis : compté à 2,5 g par carte.
FRAIS_DEFAUT = """Envoi;Cartes max;Suivi;Affranchissement;Emballage
Lettre 20 g;4;non;1,52;0,30
Lettre 50 g;17;non;3,10;0,30
Lettre 100 g;40;non;3,10;0,30
Lettre suivie 20 g;4;oui;2,02;0,50
Lettre suivie 50 g;17;oui;3,60;0,50
Lettre suivie 100 g;40;oui;3,60;0,50
Colis 250 g;100;oui;5,49;1,00
Colis 500 g;200;oui;7,59;1,00
Colis 1 kg;400;oui;9,59;1,00
"""


@dataclass
class Carte:
    nom: str
    quantite: int
    lien: str


@dataclass
class Config:
    suivi: str = "prudent"      # clé de MODES
    ventes_nouveau: int = VENTES_NOUVEAU
    sans_nouveaux: bool = False
    max_vendeurs: int = 0       # 0 = pas de limite
    exclus: tuple = ()          # vendeurs à écarter
    cartes: tuple = None        # liens des cartes à acheter ; None = toutes
    quantites: tuple = ()       # ((lien, quantité), ...) quand elle diffère de celle du relevé
    autres: tuple = ()          # ((lien, quantité), ...) cartes à chercher en plus chez les vendeurs du panier


@dataclass
class Criteres:
    """Ce qui fait une bonne affaire (module « Bonnes affaires » du cockpit)."""
    euros: float = 1.0          # écart minimum en euros
    pct: float = 25.0           # écart minimum en % du prix de référence
    appuis: int = 2             # autres vendeurs qui confirment ce prix de référence
    prix_max: float = 0.0       # 0 = pas de limite
    signaux: tuple = ("decroche", "inverse", "reverse", "rare")
    etat_max: float = 2.0       # au plus ce nombre de fois le prix du deuxième état inférieur en vente
    reverse_plus: float = 50.0  # Reverse : au plus ce % au-dessus des normales les moins chères du même état
    entre_reverses: bool = False    # garder aussi les Reverse bradées seulement par rapport aux autres Reverse


@dataclass
class Offre:
    carte: int                  # position de la carte dans la liste
    vendeur: str
    etat: str
    langue: str
    reverse: bool
    prix: float
    stock: int
    releve: str = ""
    commentaire: str = ""
    verif: str = ""             # "ok" : état vérifié à la main ; un état : celui de l'annonce, corrigé depuis


# Ce qu'un vendeur écrit quand la carte est abîmée au-delà de son état, sans accents. « pas de pli » ne compte pas.
DEFAUTS = re.compile(r"""\b(destroy\w*|detruit\w*|damage\w*|abime\w*|dechir\w*|torn|tears?|ripped|plis?|pliee?s?|pliures?|creas\w*|bend\w*|bent
    |fold\w*|cornee?s?|ecornee?s?|trouee?s?|trous?|scotch\w*|taches?|tachee?s?|stain\w*|ecrit|ecriture|written|writing|stylo|feutre
    |water\s*damage\w*|degats?|humidite|gondole\w*|warped|decollee?s?|delamin\w*|peel\w*|brulee?s?|burn\w*|ray(?:ee?s?|ures?)|scratch\w*
    |arrachee?s?|manque\s+un)\b""", re.X)
ENCRE = re.compile(r"\b(ink|inked|encre)\b")       # traces d'encre : la carte reste achetable, mais compte comme une PO
NEGATION = re.compile(r"\b(pas|aucune?|sans|no|not|ni|jamais|without|sous)\b(\W+\w+){0,2}\W*$")      # « sous pli » : l'enveloppe


def defauts(commentaire, motif=DEFAUTS):
    """Mots du commentaire qui annoncent une carte abîmée, tels que le vendeur les a écrits. motif : DEFAUTS ou ENCRE."""
    simple = "".join(unicodedata.normalize("NFD", c)[0] for c in commentaire).lower()
    if len(simple) != len(commentaire):        # caractère qui change de longueur en minuscule : très rare
        commentaire = simple
    trouves = []
    for m in motif.finditer(simple):
        avant = re.split(r"[,;.!()\[\]/+]|\b(?:mais|but)\b", simple[:m.start()])[-1]
        if not NEGATION.search(avant):
            trouves.append(commentaire[m.start():m.end()].lower())
    return list(dict.fromkeys(trouves))


# ---------------------------------------------------------------- corrections faites à la main

"""
Ce que l'utilisateur sait d'une offre après une photo ou un message du vendeur. Une correction suit l'offre
(vendeur, carte, état annoncé, langue, reverse), même si le vendeur change son prix ; s'il vend plusieurs
exemplaires semblables, le prix dit lequel. avis : « ecarter », « ok » (état vérifié), ou le véritable état.
"""


def lire_corrections():
    if not CORRECTIONS.exists():
        return []
    try:
        return json.loads(CORRECTIONS.read_text(encoding="utf-8"))
    except ValueError:
        sys.exit(f"{CORRECTIONS.name} est illisible : répare-le ou renomme-le.")


def _offre_cle(vendeur, lien, etat, langue, reverse):
    return vendeur.lower(), lien.split("?")[0], etat, langue, bool(reverse)


def trouver_correction(corrections, vendeur, lien, etat, langue, reverse, prix, seule=True):
    """La correction de cette offre, dont l'état est celui de l'annonce, ou None. seule : aucun autre exemplaire semblable."""
    cle = _offre_cle(vendeur, lien, etat, langue, reverse)
    memes = [c for c in corrections if _offre_cle(c["vendeur"], c["lien"], c["etat"], c["langue"], c["reverse"]) == cle]
    exacte = next((c for c in memes if abs(c["prix"] - prix) < 0.005), None)
    return exacte or (memes[-1] if memes and seule else None)


def etat_annonce(corrections, vendeur, lien, etat, langue, reverse, prix):
    """État affiché sur Cardmarket pour une offre dont l'état a peut-être été corrigé ici."""
    memes = [c for c in corrections if c["avis"] == etat
             and _offre_cle(c["vendeur"], c["lien"], etat, c["langue"], c["reverse"]) == _offre_cle(vendeur, lien, etat, langue, reverse)]
    c = next((c for c in memes if abs(c["prix"] - prix) < 0.005), memes[-1] if memes else None)
    return c["etat"] if c else etat


def corriger(vendeur, nom, lien, etat, langue, reverse, prix, avis, annonce=""):
    """Enregistre une correction ; avis vide pour l'annuler. etat : celui affiché dans le cockpit ; annonce : celui du vendeur, s'il est connu."""
    corrections = lire_corrections()
    etat = annonce if annonce in ETATS else etat_annonce(corrections, vendeur, lien, etat, langue, reverse, prix)
    ancienne = trouver_correction(corrections, vendeur, lien, etat, langue, reverse, prix)
    if avis == etat and not ancienne:          # état baissé d'après le commentaire (encre), que l'utilisateur rétablit
        avis = "ok"
    if ancienne and (not avis or abs(ancienne["prix"] - prix) < 0.005):
        corrections.remove(ancienne)
    if avis and avis != etat:
        corrections.append({"vendeur": vendeur, "nom": nom, "lien": lien.split("?")[0], "etat": etat, "langue": langue,
                            "reverse": bool(reverse), "prix": prix, "avis": avis, "date": datetime.now().strftime("%d/%m/%Y")})
    provisoire = CORRECTIONS.with_suffix(".tmp")
    provisoire.write_text(json.dumps(corrections, ensure_ascii=False, indent=1), encoding="utf-8")
    provisoire.replace(CORRECTIONS)
    return corrections


def accepte(lien, etat):
    """La carte cherchée accepte-t-elle cet état ? (minCondition dans son adresse)"""
    m = re.search(r"[?&]minCondition=(\d)", lien)
    return not m or etat in ETATS and ETATS.index(etat) < int(m.group(1))


def etat_reel(corrections, vendeur, lien, etat, langue, reverse, prix, commentaire, seule):
    """(état, vérif) de cette offre après les corrections faites à la main et l'encre signalée, ou None si elle est écartée."""
    verif, c = "", trouver_correction(corrections, vendeur, lien, etat, langue, reverse, prix, seule)
    if c and (c["avis"] == "ecarter" or c["avis"] != "ok" and not accepte(lien, c["avis"])):
        return None
    if c:
        etat, verif = (etat, "ok") if c["avis"] == "ok" else (c["avis"], etat)
    if not verif and etat != "PO" and defauts(commentaire, ENCRE) and not defauts(commentaire):
        if not accepte(lien, "PO"):
            return None
        etat, verif = "PO", etat
    return etat, verif


def lire_listings():
    """Renvoie (cartes, offres conformes, alertes)."""
    if not LISTINGS.exists():
        sys.exit(f"{LISTINGS} n'existe pas : lance d'abord « python 1_scrap_listings.py ».")
    for encodage in ("utf-8-sig", "cp1252"):   # cp1252 : fichier réenregistré par Excel
        try:
            df = pd.read_csv(LISTINGS, sep=";", dtype=str, keep_default_na=False, encoding=encodage)
            break
        except UnicodeDecodeError:
            continue
    attendues = {"Carte", "Quantité voulue", "Vendeur", "Etat", "Langue", "Reverse", "Prix", "Stock",
                 "Conforme", "Relevé le", "Lien"}
    if attendues - set(df.columns):
        sys.exit(f"Colonnes manquantes dans {LISTINGS.name} : {', '.join(sorted(attendues - set(df.columns)))}")
    cartes, offres, alertes, corrections = [], [], [], lire_corrections()
    corriges = {c["vendeur"].lower() for c in corrections}
    if "Suivi seul" in df.columns:
        VENDEURS_SUIVI.update(df.loc[df["Suivi seul"].str.strip().str.lower() == "oui", "Vendeur"].str.lower())
        VENTES.update(zip(df["Vendeur"].str.lower(), df["Ventes"] if "Ventes" in df.columns else ""))
    else:
        alertes.append("Relevé fait avec l'ancienne version (offres et envois suivis incomplets) : refais le script 1")
    if "Pays" in df.columns:
        PAYS_VENDEUR.update((v.lower(), p) for v, p in zip(df["Vendeur"], df["Pays"]) if v and p)
    absents = {v.lower() for v in lieux.en_vacances(zip(df["Vendeur"], df["Relevé le"]))}
    reglages, grilles, sans_tarif = lieux.lire(), lire_frais(), Counter()
    for lien, bloc in df.groupby("Lien", sort=False):
        i, premiere = len(cartes), bloc.iloc[0]
        cartes.append(Carte(premiere["Carte"], int(premiere["Quantité voulue"]), lien))
        if not premiere["Relevé le"]:
            alertes.append(f"{premiere['Carte']} : listings pas encore relevés")
            continue
        releve = pd.to_datetime(premiere["Relevé le"], dayfirst=True, errors="coerce")
        if pd.notna(releve) and (datetime.now() - releve).days >= 2:
            alertes.append(f"{premiere['Carte']} : prix datant de {(datetime.now() - releve).days} jours")
        bonnes = [o for o in bloc.to_dict("records")
                  if o["Vendeur"] and o["Conforme"].strip().lower() == "oui"
                  and o["Vendeur"].lower() not in VENDEURS_EXCLUS and o["Vendeur"].lower() not in absents
                  and lieux.accepte(pays_vendeur(o["Vendeur"]), reglages)]
        sans_tarif.update(pays_vendeur(o["Vendeur"]) for o in bonnes if pays_vendeur(o["Vendeur"]) not in grilles)
        bonnes = [o for o in bonnes if pays_vendeur(o["Vendeur"]) in grilles]
        if not bonnes:
            alertes.append(f"{premiere['Carte']} : aucune offre conforme")
        for o in bonnes:
            etat, prix, commentaire, siennes = o["Etat"], float(o["Prix"].replace(",", ".")), o.get("Commentaire", ""), ()
            memes = set()
            if o["Vendeur"].lower() in corriges:
                siennes = corrections
                memes = {p["Prix"] for p in bonnes if all(p[k] == o[k] for k in ("Vendeur", "Etat", "Langue", "Reverse"))}
            reel = etat_reel(siennes, o["Vendeur"], lien, etat, o["Langue"], o["Reverse"] == "oui", prix, commentaire, len(memes) == 1)
            if not reel:
                continue
            etat, verif = reel
            offres.append(Offre(i, o["Vendeur"], etat, o["Langue"], o["Reverse"] == "oui", prix, int(o["Stock"] or 1), o["Relevé le"],
                                commentaire, verif))
    alertes += [f"{n} offre(s) sans frais de port connus ({lieux.PAYS.get(p, (0, p))[1]}) : charge les tarifs dans « Frais de port »"
                for p, n in sans_tarif.most_common()]
    return cartes, offres, alertes


# ---------------------------------------------------------------- frais de port

def pays_vendeur(vendeur):
    return PAYS_VENDEUR.get(vendeur.lower(), lieux.FRANCE)


def lire_frais():
    """{pays du vendeur: [(envoi, cartes max, suivi, coût emballage compris, valeur max)]} vers mon pays."""
    autres = {p: [(envoi, n, suivi, cout, valeur) for envoi, n, suivi, valeur, cout in lignes]
              for p, lignes in lieux.lire_ports()["pays"].items()}
    return {**autres, lieux.FRANCE: _lire_france()} if CHEZ_MOI == lieux.FRANCE else autres


def _lire_france():
    if not FRAIS_CSV.exists():
        FRAIS_CSV.write_text(FRAIS_DEFAUT, encoding="utf-8-sig")
        print(f"Grille des frais de port créée : {FRAIS_CSV}")
    df = pd.read_csv(FRAIS_CSV, sep=";", decimal=",", encoding="utf-8-sig")
    if list(df.columns) != FRAIS_DEFAUT.splitlines()[0].split(";"):
        sys.exit(f"{FRAIS_CSV.name} n'a pas les colonnes attendues : renomme-le, il sera recréé.")
    return [(envoi, int(cartes), str(suivi).strip().lower() == "oui",
             round(float(affranchissement) + float(emballage), 2), lieux.SANS_PLAFOND)
            for envoi, cartes, suivi, affranchissement, emballage in df.itertuples(index=False)]


def seuil_suivi(vendeur):
    """Montant au-delà duquel ce vendeur doit envoyer en suivi."""
    v = vendeur.lower()
    return 0.0 if TOUT_SUIVI or v in VENDEURS_SUIVI else SEUIL_SUIVI_NOUVEAU if v in NOUVEAUX_VENDEURS else SEUIL_SUIVI


def tranches(frais, vendeur):
    """[(cartes max, valeur max, coût, envoi)] depuis le pays du vendeur : sans suivi, la valeur est plafonnée."""
    return [(n, valeur if suivi else min(valeur, seuil_suivi(vendeur)), c, envoi)
            for envoi, n, suivi, c, valeur in frais.get(pays_vendeur(vendeur), [])]


def frais_colis(frais, vendeur, nb, valeur):
    """Envoi le moins cher qui accepte ce colis, (coût, envoi) ; None si aucun."""
    return min(((c, envoi) for n, v, c, envoi in tranches(frais, vendeur) if nb <= n and valeur <= v + 1e-6),
               key=lambda t: t[0], default=None)


# ---------------------------------------------------------------- nouveaux vendeurs

def lire_vendeurs():
    """{vendeur en minuscules: est-ce un nouveau vendeur ?}"""
    if not VENDEURS_CSV.exists():
        return {}
    for encodage in ("utf-8-sig", "cp1252"):   # cp1252 : fichier réenregistré par Excel
        try:
            lignes = VENDEURS_CSV.read_text(encoding=encodage).splitlines()[1:]
            break
        except UnicodeDecodeError:
            continue
    champs = [x.split(";") for x in lignes if ";" in x]
    return {c[0].strip().lower(): c[1].strip().lower() == "oui" for c in champs}


def classer_vendeurs(corrections):
    """{vendeur: nouveau ?} d'après le nombre de ventes, puis les corrections faites à la main."""
    return {**{v: int(n) < VENTES_NOUVEAU for v, n in VENTES.items() if str(n).isdigit()}, **corrections}


def ecrire_vendeurs(vendeurs):
    VENDEURS_CSV.write_text("Vendeur;Nouveau\n" + "".join(
        f"{v};{'oui' if n else 'non'}\n" for v, n in sorted(vendeurs.items())), encoding="utf-8-sig")


# ---------------------------------------------------------------- optimisation

def optimiser(cartes, offres, frais, limite_s=120, max_vendeurs=0):
    """
    Programme linéaire en nombres entiers :
      x = exemplaires pris dans chaque offre, z = tranche de port retenue par vendeur,
      u = exemplaires introuvables. On minimise cartes + port.
    Renvoie (quantité par offre, manquants par carte, écart max avec l'optimum en euros).
    """
    vt = [(v, n, val, c) for v in dict.fromkeys(o.vendeur for o in offres) for n, val, c, _ in tranches(frais, v)]
    no, nz, nc = len(offres), len(vt), len(cartes)
    z_de = defaultdict(list)
    for j, (v, *_) in enumerate(vt):
        z_de[v].append(no + j)
    offres_de = defaultdict(list)
    for k, o in enumerate(offres):
        offres_de[o.vendeur].append(k)

    cout = np.array([o.prix for o in offres] + [t[3] for t in vt] + [PENALITE] * nc, float)
    haut = np.array([min(o.stock, cartes[o.carte].quantite) for o in offres]
                    + [1] * nz + [s.quantite for s in cartes], float)

    L, C, V, bas_c, haut_c = [], [], [], [], []

    def contrainte(coefs, bas, haut_):
        for col, val in coefs:
            L.append(len(bas_c)); C.append(col); V.append(val)
        bas_c.append(bas); haut_c.append(haut_)

    par_carte = defaultdict(list)
    for k, o in enumerate(offres):
        par_carte[o.carte].append(k)
    for i, s in enumerate(cartes):                       # chaque carte dans la quantité voulue
        contrainte([(k, 1) for k in par_carte[i]] + [(no + nz + i, 1)], s.quantite, s.quantite)
    for v, ks in offres_de.items():
        zs = z_de[v]
        contrainte([(z, 1) for z in zs], 0, 1)             # une seule tranche de port par vendeur
        contrainte([(k, 1) for k in ks] + [(z, -vt[z - no][1]) for z in zs], -np.inf, 0)
        contrainte([(k, offres[k].prix) for k in ks] + [(z, -vt[z - no][2]) for z in zs], -np.inf, 0)
        for k in ks:                                       # redondant, mais accélère beaucoup le calcul
            contrainte([(k, 1)] + [(z, -haut[k]) for z in zs], -np.inf, 0)

    # la même carte demandée avec des critères différents (deux listes) : un exemplaire ne se vend qu'une fois
    articles = defaultdict(lambda: defaultdict(list))
    for k, o in enumerate(offres):
        lien = cartes[o.carte].lien.split("?")[0]
        if lien:
            articles[lien, o.vendeur, o.etat, o.langue, o.reverse, o.prix][o.carte].append(k)
    for par_critere in articles.values():
        if len(par_critere) > 1:
            contrainte([(k, 1) for ks in par_critere.values() for k in ks], 0,
                       max(sum(offres[k].stock for k in ks) for ks in par_critere.values()))

    if max_vendeurs:
        contrainte([(no + j, 1) for j in range(nz)], 0, max_vendeurs)

    A = csr_matrix((V, (L, C)), shape=(len(bas_c), len(cout)))
    res = milp(cout, integrality=np.ones(len(cout)), bounds=Bounds(0, haut),
               constraints=LinearConstraint(A, bas_c, haut_c),
               options={"time_limit": limite_s, "mip_rel_gap": 0})
    if res.x is None:
        sys.exit(f"Le calcul a échoué : {res.message}")
    x = np.round(res.x).astype(int)
    ecart = 0.0 if res.status == 0 else max(0.0, res.fun - res.mip_dual_bound)
    return x[:no], x[no + nz:], ecart


def cout_total(offres, quantites, frais):
    """Recalcule le coût indépendamment du solveur : (cartes, port, détail par vendeur)."""
    colis = {}
    for o, q in zip(offres, quantites):
        if q:
            nb, val = colis.get(o.vendeur, (0, 0.0))
            colis[o.vendeur] = (nb + int(q), val + o.prix * int(q))
    detail = {}
    for v, (nb, val) in colis.items():
        port = frais_colis(frais, v, nb, val)
        if port is None:
            return None
        detail[v] = (nb, round(val, 2), *port)
    return (round(sum(d[1] for d in detail.values()), 2),
            round(sum(d[2] for d in detail.values()), 2), detail)


def achat_naif(cartes, offres):
    """Pour comparer : prendre l'offre la moins chère de chaque carte, sans penser au port."""
    q = np.zeros(len(offres), int)
    reste = [s.quantite for s in cartes]
    for k in sorted(range(len(offres)), key=lambda k: offres[k].prix):
        o = offres[k]
        q[k] = min(o.stock, reste[o.carte])
        reste[o.carte] -= q[k]
    return q


# ---------------------------------------------------------------- cartes des autres listes

def completer(cartes, offres, detail, frais):
    """
    Cartes (d'autres listes) en vente chez les vendeurs du panier : pour chacune, la meilleure offre de
    chaque vendeur, et ce que coûterait au mieux la même quantité commandée seule, port compris.
    """
    par_carte = defaultdict(list)
    for o in offres:
        par_carte[o.carte].append(o)
    trouvees = []
    for i, c in enumerate(cartes):
        meilleures = {}
        for o in sorted(par_carte[i], key=lambda o: o.prix):
            if o.vendeur in detail:
                meilleures.setdefault(o.vendeur, o)
        choix = []
        for v, o in meilleures.items():
            q = min(o.stock, c.quantite)
            seules = [p.prix * q + envoi[0] for p in par_carte[i] if p.stock >= q
                      for envoi in [frais_colis(frais, p.vendeur, q, p.prix * q)] if envoi]
            choix.append({"vendeur": v, "prix": o.prix, "quantite": q, "etat": o.etat, "langue": o.langue,
                          "reverse": o.reverse, "seule": round(min(seules), 2) if seules else None})
        if choix:
            trouvees.append({"carte": c.nom, "lien": c.lien, "releve": par_carte[i][0].releve, "choix": choix})
    return trouvees


# ---------------------------------------------------------------- calcul complet

def preparer(config):
    """
    Lit le relevé et classe les vendeurs selon la configuration : (cartes, offres, alertes, corrections).
    Règle les variables du module : une seule configuration à la fois par module chargé.
    """
    global SEUIL_SUIVI_NOUVEAU, TOUT_SUIVI, VENTES_NOUVEAU
    if config.suivi not in MODES:
        raise ValueError(f"Mode de suivi inconnu : {config.suivi}")
    SEUIL_SUIVI_NOUVEAU, TOUT_SUIVI = MODES[config.suivi][2], config.suivi == "tout"
    VENTES_NOUVEAU = config.ventes_nouveau
    cartes, offres, alertes = lire_listings()
    corrections = lire_vendeurs()
    vendeurs = classer_vendeurs(corrections)
    if VENTES:                                 # nombre de ventes illisible : on compte large
        vendeurs = {**{o.vendeur.lower(): True for o in offres}, **vendeurs}
    NOUVEAUX_VENDEURS.clear()
    NOUVEAUX_VENDEURS.update(v for v, nouveau in vendeurs.items() if nouveau)
    return cartes, offres, alertes, corrections


def calculer(config, limite_s=120):
    """
    Panier le moins cher pour cette configuration, sous forme de dictionnaire. Lève ValueError si rien
    n'est calculable.
    """
    cartes, offres, alertes, corrections = preparer(config)
    exclus = {v.strip().lower() for v in config.exclus if v.strip()}
    offres = [o for o in offres if o.vendeur.lower() not in exclus
              and not (config.sans_nouveaux and o.vendeur.lower() in NOUVEAUX_VENDEURS)]

    def garder(quantites):
        """Seulement ces cartes, dans ces quantités, avec leurs offres."""
        gardees = [i for i, c in enumerate(cartes) if c.lien in quantites]
        place = {i: n for n, i in enumerate(gardees)}
        return ([replace(cartes[i], quantite=quantites[cartes[i].lien]) for i in gardees],
                [replace(o, carte=place[o.carte]) for o in offres if o.carte in place])

    relevees = {c.lien: c.quantite for c in cartes}
    autres = garder(dict(config.autres))
    if config.cartes is not None:
        voulues = {lien: relevees[lien] for lien in config.cartes if lien in relevees}
        ecartees = [c.nom for c in cartes if c.lien not in voulues]
        absentes = len(set(config.cartes)) - len(voulues)
        cartes, offres = garder({**voulues, **{lien: q for lien, q in config.quantites if lien in voulues}})
        noms = {c.nom for c in cartes}
        alertes = [a for a in alertes if a.rsplit(" : ", 1)[0] in noms or a.rsplit(" : ", 1)[0] not in ecartees]
        if absentes:
            alertes.append(f"{absentes} carte(s) choisie(s) pas encore relevée(s) : mets la liste à jour")
    if not cartes:
        raise ValueError("Aucune des cartes choisies n'est encore relevée : mets la liste à jour."
                         if config.cartes else "Aucune carte choisie.")
    if not offres:
        raise ValueError("Aucune offre ne correspond à ces réglages.")

    frais = lire_frais()
    quantites, manquants, ecart = optimiser(cartes, offres, frais, limite_s, config.max_vendeurs)
    if not any(quantites):
        raise ValueError("Aucun achat possible avec ces réglages.")
    total_cartes, port, detail = cout_total(offres, quantites, frais)
    naif = cout_total(offres, achat_naif(cartes, offres), frais)
    economie = naif[0] + naif[1] - total_cartes - port if naif and not any(manquants) else 0
    alertes += [f"{c.nom} : il manque {m} exemplaire(s) sur {c.quantite}"
                for c, m in zip(cartes, manquants) if m]
    alertes += [f"{v} a {VENTES[v]} ventes mais vendeurs.csv dit « nouveau = {'oui' if nouveau else 'non'} »"
                for v, nouveau in corrections.items() if v in {x.lower() for x in detail}
                and str(VENTES.get(v, "")).isdigit() and nouveau != (int(VENTES[v]) < VENTES_NOUVEAU)]
    if ecart > 0.005:
        alertes.append(f"Calcul arrêté avant la fin : il reste peut-être jusqu'à {euros(ecart)} à gagner")
    suivis = {envoi for lignes in frais.values() for envoi, _, suivi, *_ in lignes if suivi}
    return {"cartes": cartes, "offres": offres, "quantites": quantites, "manquants": [int(m) for m in manquants],
            "ecart": float(ecart), "total_cartes": total_cartes, "port": port, "detail": detail,
            "economie": round(economie, 2), "alertes": alertes, "suivis": suivis,
            "tranches": {v: tranches(frais, v) for v in detail}, "complements": completer(*autres, detail, frais)}


def resume(res):
    """Le résultat de calculer() en types simples, pour le cockpit."""
    lignes = defaultdict(list)
    for o, q in zip(res["offres"], res["quantites"]):
        if q:
            c = res["cartes"][o.carte]
            lignes[o.vendeur].append({"carte": c.nom, "lien": c.lien, "quantite": int(q), "etat": o.etat,
                                      "langue": o.langue, "reverse": o.reverse, "prix": o.prix})
    return {
        "total": round(res["total_cartes"] + res["port"], 2), "cartes": res["total_cartes"], "port": res["port"],
        "economie": res["economie"], "optimal": res["ecart"] <= 0.005, "manquants": sum(res["manquants"]),
        "alertes": res["alertes"], "complements": res["complements"],
        "vendeurs": [{"nom": v, "ventes": VENTES.get(v.lower(), ""), "nouveau": v.lower() in NOUVEAUX_VENDEURS,
                      "nb": nb, "valeur": valeur, "port": port, "envoi": envoi, "suivi": envoi in res["suivis"], "pays": pays_vendeur(v),
                      "tranches": res["tranches"][v],
                      "lignes": sorted(lignes[v], key=lambda x: x["carte"])}
                     for v, (nb, valeur, port, envoi)
                     in sorted(res["detail"].items(), key=lambda d: (-d[1][0], d[0].lower()))],
    }


# ---------------------------------------------------------------- bonnes affaires

# Le relevé s'arrête un peu au-dessus de l'offre la moins chère : le haut du marché est inconnu, une moyenne ou
# une médiane n'aurait donc pas de sens. On ne regarde que le bas : quels prix se détachent des suivants ?
GROUPE = 3                     # au plus ce nombre de vendeurs bradent ensemble ; au-delà, c'est le prix normal
PROCHE = 1.5                   # un prix confirme la référence s'il ne la dépasse pas de plus de 50 %
CARTES_RAPPORT = 15            # cartes nécessaires pour estimer l'écart de prix habituel entre deux états


def par_carte(cartes, offres):
    """{(carte, langue, reverse ?): offres triées par prix}"""
    groupes, vues = defaultdict(list), {}
    for o in offres:
        if o.etat in ETATS and o.prix < PRIX_FACTICE:
            chemin = cartes[o.carte].lien.split("?")[0]
            # une carte suivie avec deux critères différents a été relevée deux fois : on garde un seul relevé
            if vues.setdefault((chemin, o.vendeur, o.etat, o.langue, o.reverse, o.prix), o.carte) == o.carte:
                groupes[chemin, o.langue, o.reverse].append(o)
    for groupe in groupes.values():
        groupe.sort(key=lambda o: o.prix)
    return groupes


def rapports_etats(groupes):
    """{(meilleur état, état): prix habituel du second par rapport au premier}, d'après les cartes du relevé."""
    mesures = defaultdict(list)
    for groupe in groupes.values():
        bas = {}
        for o in groupe:
            bas.setdefault(o.etat, o.prix)
        for i, m in enumerate(ETATS):
            for e in ETATS[i + 1:]:
                if m in bas and e in bas:
                    mesures[m, e].append(bas[e] / bas[m])
    return {k: min(1.0, float(np.median(v))) for k, v in mesures.items() if len(v) >= CARTES_RAPPORT}


def moins_chers(offres):
    """Prix le plus bas de chaque vendeur, triés : un vendeur qui a cinq exemplaires ne compte qu'une fois."""
    prix = {}
    for o in offres:
        prix[o.vendeur] = min(o.prix, prix.get(o.vendeur, o.prix))
    return sorted(prix.values())


def prime_reverse(groupes):
    """
    Prix d'une Reverse par rapport à la normale dans le même état, d'après les cartes du relevé. Le rapport
    varie beaucoup d'une carte à l'autre : on retient une valeur prudente, dépassée par trois cartes sur quatre.
    """
    mesures = []
    for (chemin, langue, reverse), groupe in groupes.items():
        if reverse:
            for e in ETATS:
                bas = [min((p.prix for p in g if p.etat == e), default=0)
                       for g in (groupe, groupes.get((chemin, langue, False), []))]
                if all(bas):
                    mesures.append(bas[0] / bas[1])
    return max(1.0, float(np.percentile(mesures, 25))) if len(mesures) >= CARTES_RAPPORT else 1.0


def prix_courant(prix):
    """
    (prix, vendeurs) à partir duquel la moitié des vendeurs, et au moins trois, se regroupent (jusqu'à 50 % au-dessus),
    pour des prix triés. Ni les offres bradées ni les prix fous ne le déplacent. None si les prix sont trop
    peu nombreux ou trop dispersés.
    """
    for a in prix if len(prix) >= 4 else ():
        n = sum(a - 1e-9 <= p <= a * PROCHE + 1e-9 for p in prix)
        if n >= 3 and 2 * n >= len(prix):
            return a, n
    return None


def plancher(prix):
    """
    Bas du marché, pour des prix triés : le premier qu'un autre vendeur confirme (jusqu'à 50 % au-dessus).
    Un prix isolé tout en bas est lui-même une affaire, pas une référence. None s'il n'y a pas de prix.
    """
    return next((a for a, b in zip(prix, prix[1:]) if b <= a * PROCHE + 1e-9), prix[0] if prix else None)


def plancher_etat(etat, offres, rapports):
    """Bas du marché dans cet état ; estimé d'après l'état le plus proche si personne n'en vend."""
    bas = {e: plancher(moins_chers(p for p in offres if p.etat == e)) for e in ETATS}
    if bas[etat]:
        return bas[etat]
    rang, estimations = ETATS.index(etat), []
    for i, e in enumerate(ETATS):
        rapport = rapports.get((e, etat) if i < rang else (etat, e))
        if bas[e] and rapport:
            estimations.append((abs(i - rang), bas[e] * rapport if i < rang else bas[e] / rapport))
    return min(estimations)[1] if estimations else None


def signaux(o, groupe, rapports, criteres, normales=(), prime=1.0):
    """
    Pourquoi cette offre est une bonne affaire : [(signal, prix de référence, vendeurs qui le
    confirment, détail à afficher)].
      decroche : nettement moins chère que l'offre suivante dans le même état, même si un ou deux autres
                 vendeurs bradent aussi ;
      inverse  : moins chère que l'état inférieur, et pas plus de etat_max fois le prix de l'état suivant.
                 EX à 1,50 € quand les GD sont à 3 € : oui si les LP sont à 1 €, non si elles sont à 0,50 € ;
      reverse  : Reverse au prix des normales (offres « normales ») alors que les Reverse valent plus ;
      rare     : seule dans son état, et sous le prix qu'il a d'habitude par rapport aux meilleurs états.
    """
    rang, autres = ETATS.index(o.etat), [p for p in groupe if p.vendeur != o.vendeur]
    memes = moins_chers(p for p in autres if p.etat == o.etat)
    mieux = [p for p in autres if ETATS.index(p.etat) < rang]
    pires = moins_chers(p for p in autres if ETATS.index(p.etat) > rang)
    # un meilleur exemplaire vendu ailleurs plafonne la valeur de celui-ci
    plafond = min((p.prix for p in mieux), default=float("inf"))
    if plafond <= o.prix or criteres.prix_max and o.prix > criteres.prix_max:
        return []

    def confirme(reference, prix):
        return sum(reference - 1e-9 <= p <= reference * PROCHE + 1e-9 for p in prix)

    def ecart_suffisant(reference, pct=criteres.pct):
        ecart = reference - o.prix
        return ecart > 0.004 and ecart >= criteres.euros - 1e-9 and ecart >= reference * pct / 100 - 1e-9

    # si l'état juste en dessous est déjà bradé par deux vendeurs, le prix normal de celui-ci est bas aussi
    dessous = moins_chers(p for p in autres if ETATS.index(p.etat) == rang + 1)
    rapport = rapports.get((o.etat, ETATS[rang + 1])) if len(dessous) > 1 else None
    normal = round(dessous[1] / rapport, 2) if rapport else float("inf")

    def marche(limite):
        """Premier prix qui se détache assez de cette offre dans le même état, ou None."""
        for n in range(min(GROUPE, len(memes))):
            reference = min(memes[n], limite)
            # les autres offres bradées doivent rester minoritaires, et plus proches de celle-ci que de la référence
            ensemble = not n or memes[n - 1] < (o.prix + reference) / 2
            if len(memes) - n > n and ensemble and ecart_suffisant(reference):
                return reference
        return None

    # trop chère face aux états inférieurs, une carte n'est pas une affaire même si son état coûte plus cher encore
    en_vente = {e: moins_chers(p for p in autres if p.etat == e) for e in ETATS[rang + 1:]}
    inferieurs = [(plancher(prix), e) for e, prix in en_vente.items() if prix][:2]
    if len(inferieurs) == 2:                   # ici compte la moins chère à acheter, même si elle est isolée
        inferieurs[1] = (en_vente[inferieurs[1][1]][0], inferieurs[1][1])
    bas = [b for b, _ in inferieurs]
    coherent = not bas or o.prix <= criteres.etat_max * bas[-1] + 1e-9

    trouves = []
    # une Reverse n'intéresse que si elle est au prix des normales
    if o.reverse:
        bas_normal = plancher_etat(o.etat, normales, rapports)
        au_prix_normal = bas_normal and o.prix <= bas_normal * (1 + criteres.reverse_plus / 100) + 1e-9
        if au_prix_normal:
            valeur = marche(plafond) if memes else min(
                plancher_etat(o.etat, autres, rapports) or bas_normal * prime, plafond)
            reference = round(max(valeur or 0, min(bas_normal, plafond)), 2)
            if ecart_suffisant(reference):
                memes_normales = moins_chers(p for p in normales if p.etat == o.etat and p.vendeur != o.vendeur)
                trouves.append(("reverse", reference, confirme(bas_normal, memes_normales) + confirme(reference, memes),
                                round(bas_normal, 2)))
        if not au_prix_normal and not criteres.entre_reverses:
            return []

    reference = marche(min(plafond, normal))
    if reference and coherent:
        trouves.append(("decroche", reference, confirme(reference, moins_chers(
            p for p in autres if ETATS.index(p.etat) >= rang)), None))
    if bas:
        reference = min(bas[0], plafond)
        # si beaucoup de vendeurs sont dans ce cas, c'est le moins bon état qui est trop cher
        if coherent and sum(p < bas[0] for p in memes) < GROUPE and ecart_suffisant(reference, 0):
            appuis = sum(o.prix < p <= bas[0] * PROCHE + 1e-9 for p in pires)
            # l'écart affiché s'arrête à la limite choisie : un état inférieur hors de prix ne le gonfle pas
            if len(bas) > 1:
                reference = round(min(reference, criteres.etat_max * bas[1]), 2)
            trouves.append(("inverse", reference, appuis, inferieurs))
    if not memes and coherent:
        estimations = [(p.prix * rapports[p.etat, o.etat], p.etat) for p in mieux if (p.etat, o.etat) in rapports]
        if estimations:
            reference = round(min(estimations)[0], 2)
            if ecart_suffisant(reference):
                trouves.append(("rare", reference, confirme(plafond, moins_chers(mieux)), None))
    return [s for s in trouves if s[0] in criteres.signaux and s[2] >= criteres.appuis]


def affaires(config, criteres):
    """Toutes les offres du relevé, leur position et leurs signaux, en types simples, pour le cockpit."""
    cartes, offres, _, _ = preparer(config)
    groupes, dates = par_carte(cartes, offres), {o.carte: o.releve for o in offres}
    rapports, prime, vendeurs, lignes = rapports_etats(groupes), prime_reverse(groupes), {}, []
    for (chemin, langue, reverse), groupe in groupes.items():
        normales = groupes.get((chemin, langue, False), []) if reverse else ()
        for o in groupe:
            memes = [p for p in groupe if p.etat == o.etat]
            autres = moins_chers(p for p in memes if p.vendeur != o.vendeur)
            raisons, courant = signaux(o, groupe, rapports, criteres, normales, prime), prix_courant(autres)
            if courant:                        # un meilleur état vendu ailleurs plafonne la valeur
                plafond = min((p.prix for p in groupe if p.vendeur != o.vendeur and ETATS.index(p.etat) < ETATS.index(o.etat)),
                              default=float("inf"))
                if courant[0] > plafond:
                    courant = plafond, 0       # 0 : ce n'est pas le prix de cet état
            suivant = min((p.prix for p in memes if p.vendeur != o.vendeur), default=None)
            lignes.append([o.carte, vendeurs.setdefault(o.vendeur, len(vendeurs)), o.etat, o.langue, o.reverse,
                           o.prix, o.stock, suivant, 1 + sum(p.prix < o.prix for p in memes), len(memes),
                           1 + sum(p.prix < o.prix for p in groupe), len(groupe),
                           raisons, courant, o.commentaire, [] if o.verif else defauts(o.commentaire), o.verif])
    frais = lire_frais()
    return {
        "commentaires": any(o.commentaire for o in offres),
        "cartes": [{"lien": c.lien, "nom": c.nom, "releve": dates.get(i, "")} for i, c in enumerate(cartes)],
        "vendeurs": [{"nom": v, "ventes": VENTES.get(v.lower(), ""), "nouveau": v.lower() in NOUVEAUX_VENDEURS,
                      "pays": pays_vendeur(v), "tranches": tranches(frais, v)} for v in vendeurs],
        "etats": ETATS,
        "offres": lignes}


# ---------------------------------------------------------------- colis à prendre

@dataclass
class ReglagesColis:
    """Ce qui fait un bon colis. bonus : ce qu'on accepte de payer pour un état quand une PO vaut 1."""
    bonus: tuple = (("MT", 2.0), ("NM", 1.85), ("EX", 1.7), ("GD", 1.5), ("LP", 1.3), ("PL", 1.15), ("PO", 1.0))
    affaire: float = 30.0       # une vraie affaire est au moins ce % sous sa valeur...
    ecart: float = 1.0          # ... et d'au moins ce montant
    rabais: float = 10.0        # un complément coûte au moins ce % de moins que la même carte ailleurs, au même état ou mieux
    fois: float = 2.0           # au plus ce nombre de fois la moins chère tous états ; 0 = pas de limite
    gain: float = 2.0           # gain minimum d'un colis, port payé
    cartes_min: int = 1         # cartes par colis, au moins
    par_colis: int = 3          # cartes prises d'habitude chez un vendeur : répartit le port des achats ailleurs
    budget: float = 0.0         # 0 = pas de limite, port compris
    prix_max: float = 0.0       # par carte ; 0 = pas de limite
    prix_min: float = 0.0       # par carte
    etats: tuple = ()           # états achetés ; vide = tous
    reverses: str = ""          # "sans", "seules", ou "" pour les deux
    colis_max: int = 0          # 0 = pas de limite
    plafonds: tuple = ()        # ((adresse sans filtre, prix maximum hors port), ...) : cartes à n'acheter que jusqu'à ce prix
    gardes: tuple = ()          # colis figés : ({"vendeur", "lignes": [{lien, etat, langue, reverse, prix, quantite, manuel}],
                                #   manuel : ajoutée à la main, un conflit ne propose jamais de l'enlever
                                #   "refusees": [{lien, etat, reverse, prix}]}, ...) ; refusees : décochées par l'utilisateur chez ce vendeur


def _marche(config, reglages):
    """
    Les offres groupées par carte, et la valeur de chaque carte ramenée à une PO. Une carte est repérée par
    (adresse, Reverse exigée ?) : suivie dans deux listes, elle ne compte qu'une fois, sauf si l'une exige la Reverse.
    """
    cartes, offres, _, _ = preparer(config)
    voulus, exclus = config.cartes and set(config.cartes), {v.lower() for v in config.exclus}
    frais = lire_frais()
    # cartes trouvées en fouillant un vendeur et mises dans un colis : elles y restent, sans être cherchées ailleurs
    hors = ajouter_fouillees(cartes, offres, reglages.gardes, frais)
    m = SimpleNamespace(cartes=cartes, offres=offres, hors=hors, bonus=dict(reglages.bonus), frais=frais, groupes=defaultdict(list),
                        noms={}, quantites={}, references={})          # noms : cartes cherchées ici
    parts, vues = {p: round(min(x[3] for x in lignes) / max(1, reglages.par_colis), 2) for p, lignes in m.frais.items() if lignes}, set()
    m.part = parts.get(CHEZ_MOI) or min(parts.values(), default=0.0)
    m.part_de = lambda vendeur: parts.get(pays_vendeur(vendeur), m.part)              # part de port d'une carte, selon le pays
    for o in offres:
        carte = cartes[o.carte]
        cle = carte.lien.split("?")[0], bool(re.search(r"isReverseHolo=Y", carte.lien, re.I))
        if o.carte not in hors and (voulus is None or carte.lien in voulus):
            m.noms.setdefault(cle, carte)
        m.quantites[cle] = max(carte.quantite, m.quantites.get(cle, 0))
        signature = (*cle, o.vendeur, o.etat, o.langue, o.reverse, o.prix)
        if (o.etat in m.bonus and o.prix < PRIX_FACTICE and signature not in vues and o.vendeur.lower() not in exclus
                and (o.verif or not defauts(o.commentaire))):
            vues.add(signature)
            m.groupes[cle].append(o)
    for cle, groupe in m.groupes.items():
        groupe.sort(key=lambda o: o.prix)
        m.references[cle] = _reference([(o.vendeur, (o.prix + m.part_de(o.vendeur)) / m.bonus[o.etat], o.reverse) for o in groupe], cle[1])
    return m


def lire_fouilles():
    try:
        d = json.loads(FOUILLES.read_text(encoding="utf-8")) if FOUILLES.exists() else {}
    except ValueError:                         # sans les fouilles, tout le reste se calcule quand même
        print(f"{FOUILLES.name} est illisible : les cartes trouvées en fouillant un vendeur ne sont pas comptées.")
        d = {}
    return {"vendeurs": d.get("vendeurs", {}), "marche": d.get("marche", {})}


def _offres_fouillees(i, entree, lien, frais, corrections, reverse):
    """Les offres du marché relevé pendant une fouille, normales ou Reverse, comme celles du relevé."""
    reglages, classes, offres = lieux.lire(), lire_vendeurs(), []
    releve = datetime.strptime(entree["date"], "%Y-%m-%d %H:%M").strftime("%d/%m/%Y %H:%M")
    absents = {v.lower() for v in lieux.en_vacances((x["vendeur"], releve) for x in entree["offres"])}
    for x in entree["offres"]:
        v = x["vendeur"].lower()
        if x["pays"]:
            PAYS_VENDEUR.setdefault(v, x["pays"])
        if x["suivi"]:
            VENDEURS_SUIVI.add(v)
        if VENTES.get(v, "") == "":
            VENTES[v] = x["ventes"]
            if classes.get(v, not str(x["ventes"]).isdigit() or int(x["ventes"]) < VENTES_NOUVEAU):
                NOUVEAUX_VENDEURS.add(v)
        pays = pays_vendeur(x["vendeur"])
        if x["reverse"] != reverse or x["etat"] not in ETATS or x["prix"] >= PRIX_FACTICE or v in VENDEURS_EXCLUS or v in absents or not lieux.accepte(pays, reglages) or pays not in frais:
            continue
        seule = len({p["prix"] for p in entree["offres"] if all(p[k] == x[k] for k in ("vendeur", "etat", "langue", "reverse"))}) == 1
        reel = etat_reel(corrections, x["vendeur"], lien, x["etat"], x["langue"], x["reverse"], x["prix"], x["commentaire"], seule)
        if reel:
            offres.append(Offre(i, x["vendeur"], reel[0], x["langue"], x["reverse"], x["prix"], x["stock"], releve, x["commentaire"], reel[1]))
    return offres


def _adresse_fouillee(cle):
    chemin, code = cle.rsplit("|", 1)
    return f"{BASE}/en/Pokemon/Products/Singles/{chemin}?language={code}"


def ajouter_fouillees(cartes, offres, gardes, frais):
    """Complète cartes et offres avec les cartes des colis gardés qui viennent d'une fouille. Renvoie leurs positions."""
    suivies, voulues = {unquote(c.lien.split("?")[0]) for c in cartes}, Counter()
    for g in gardes:
        for x in g["lignes"]:
            if unquote(x["lien"].split("?")[0]) not in suivies:
                voulues[x["lien"].split("?")[0], x["langue"], x["reverse"]] += x["quantite"]
    if not voulues:
        return set()
    hors, corrections = set(), lire_corrections()
    for cle, entree in lire_fouilles()["marche"].items():
        lien = _adresse_fouillee(cle)
        for (chemin, langue, reverse), quantite in voulues.items():
            if chemin == lien.split("?")[0]:
                trouvees = [o for o in _offres_fouillees(len(cartes), entree, lien, frais, corrections, reverse) if o.langue == langue]
                if trouvees:
                    hors.add(len(cartes))
                    cartes.append(Carte(entree["nom"], quantite, lien))
                    offres.extend(trouvees)
    return hors


def _filtre(config, reglages):
    """permise(offre, clé) : l'offre respecte-t-elle les filtres, les prix maximum par carte et les refus de l'utilisateur ?"""
    plafonds, refusees = dict(reglages.plafonds), {
        (g["vendeur"], x["lien"].split("?")[0], x["etat"], x["reverse"], x["prix"]) for g in reglages.gardes for x in g.get("refusees", ())}
    return lambda o, cle: not (
        reglages.etats and o.etat not in reglages.etats or o.prix < reglages.prix_min
        or reglages.reverses and o.reverse != (reglages.reverses == "seules")
        or reglages.prix_max and o.prix > reglages.prix_max
        or o.prix > plafonds.get(cle[0], o.prix)
        or (o.vendeur, cle[0], o.etat, o.reverse, o.prix) in refusees
        or config.sans_nouveaux and o.vendeur.lower() in NOUVEAUX_VENDEURS)


def _reference(couts, reverse_exigee):
    """Valeur d'une carte à état égal, d'après [(vendeur, coût ramené à une PO, Reverse ?)] ; None sans trois vendeurs."""
    tous, normales = {}, {}
    for vendeur, c, reverse in couts:
        for prix in (tous,) if reverse else (tous, normales):
            prix[vendeur] = min(c, prix.get(vendeur, c))
    tous, normales = sorted(tous.values()), sorted(normales.values())
    if len(tous) < 3:
        return None
    if not reverse_exigee and len(normales) > 1:                       # des Reverse chères ne donnent pas de valeur à une normale
        return min(tous[2], normales[2] if len(normales) > 2 else normales[1])
    return tous[2]


def _trop_chere(o, groupe, part, fois):
    """part(vendeur) : la part de port d'une carte achetée chez lui."""
    ailleurs = min((p.prix + part(p.vendeur) for p in groupe if p.vendeur != o.vendeur), default=None)
    return bool(fois and ailleurs is not None and o.prix + part(o.vendeur) > fois * ailleurs + 1e-9)


def _vraie_affaire(prix, valeur, reglages):
    return valeur - prix >= max(reglages.ecart, valeur * reglages.affaire / 100) - 1e-9


def _avis(o, groupe, valeur, m, reglages):
    """
    Faut-il prendre cette offre ? (avis, offre comparable, offre en moins bon état), les offres valant (coût, offre) ou None.
      affaire     nettement sous sa valeur : justifie un colis
      complement  dans un colis déjà commandé, revient moins cher que d'acheter la même carte ailleurs, au même état ou mieux
      trancher    pareil, mais un exemplaire en moins bon état est plus avantageux : jamais prise d'office
      normale     sous sa valeur, sans rien économiser de notable par rapport à un achat ailleurs
      chere       au-dessus de sa valeur, ou plus de « fois » la moins chère
    Le port d'une carte compte ailleurs, pas ici : celui du colis est déjà payé.
    """
    b = m.bonus[o.etat]
    couts = [(p.prix + m.part_de(p.vendeur), p) for p in groupe if p.vendeur != o.vendeur]
    pareil = min((x for x in couts if m.bonus[x[1].etat] >= b), key=lambda x: x[0], default=None)
    moindre = min((x for x in couts if m.bonus[x[1].etat] < b), key=lambda x: x[0], default=None)
    # le bonus des états dit combien vaut un meilleur exemplaire : au-delà, le moins bon est plus avantageux
    avantageux = min((x for x in couts if m.bonus[x[1].etat] < b and x[0] / m.bonus[x[1].etat] * b < o.prix - 1e-9), key=lambda x: x[0], default=None)
    economise = (pareil[0] if pareil else valeur) - o.prix >= max(0.01, o.prix * reglages.rabais / 100) - 1e-9
    if valeur - o.prix < 0.01:
        return "chere", pareil, None
    if _trop_chere(o, groupe, m.part_de, reglages.fois):
        seul_moindre = moindre and not _trop_chere(o, [p for p in groupe if m.bonus[p.etat] >= b], m.part_de, reglages.fois)
        return ("trancher" if seul_moindre and economise else "chere"), pareil, moindre
    if _vraie_affaire(o.prix, valeur, reglages):
        return "affaire", pareil, None
    if not economise:
        return "normale", pareil, None
    return ("trancher" if avantageux else "complement"), pareil, avantageux


# ---------------------------------------------------------------- historique et nouveautés

def _lire_historique():
    """(relevés {lien: [dates]}, offres {lien: [(vendeur, état, langue, reverse, prix, début, fin)]})"""
    releves, offres = defaultdict(list), defaultdict(list)
    if HISTORIQUE.exists():
        try:
            with contextlib.closing(sqlite3.connect(HISTORIQUE, timeout=10)) as base:
                for lien, date in base.execute("SELECT lien, date FROM releves ORDER BY date"):
                    releves[lien].append(date)
                for lien, *x in base.execute("SELECT lien, vendeur, etat, langue, reverse, prix, debut, fin FROM offres ORDER BY debut"):
                    offres[lien].append((*x[:3], bool(x[3]), *x[4:]))
        except sqlite3.Error as e:             # sans historique, les colis se calculent quand même
            print(f"Historique des prix illisible : {e}")
            return defaultdict(list), defaultdict(list)
    return releves, offres


def _depart(dates, jours):
    """Relevé auquel comparer le dernier : le précédent, ou celui d'il y a « jours ». None s'il n'y en a qu'un."""
    if len(dates) < 2:
        return None
    if not jours:
        return dates[-2]
    limite = (datetime.now() - timedelta(days=jours)).strftime("%Y-%m-%d %H:%M")
    return max((d for d in dates[:-1] if d <= limite), default=dates[0])


def evolution(o, lien, historique, jours=0):
    """
    Ce qui a changé pour cette offre : ("nouvelle", None, date), ("baisse" ou "hausse", ancien prix, date), ou None.
    """
    releves, offres = historique
    depart = _depart(releves.get(lien, []), jours)
    if not depart:
        return None
    etat = o.verif if o.verif in ETATS else o.etat                     # l'historique connaît l'état annoncé
    memes = [x for x in offres[lien] if x[:4] == (o.vendeur, etat, o.langue, o.reverse)]
    actuelle = next((x for x in memes if abs(x[4] - o.prix) < 0.005 and x[6] is None), None)
    if not actuelle or actuelle[5] <= depart:
        return None
    # un exemplaire semblable, présent au départ et parti depuis : c'est le même, à un autre prix
    avant = [x[4] for x in memes if x[5] <= depart and x[6] and x[6] > depart]
    if avant:
        ancien = min(avant, key=lambda p: abs(p - o.prix))
        return "baisse" if o.prix < ancien else "hausse", ancien, actuelle[5]
    return "nouvelle", None, actuelle[5]


def nouveautes(config, reglages, jours=0):
    """
    Ce qui a changé depuis le relevé précédent (jours = 0) ou depuis « jours » : les affaires apparues ou dont le
    prix a baissé, les affaires parties, et les cartes dont la valeur a bougé.
    """
    m, historique = _marche(config, reglages), _lire_historique()
    releves, passees = historique
    affaires, parties, tendances, comparees = [], [], [], 0
    liens = defaultdict(list)
    for cle, carte in m.noms.items():
        liens[carte.lien].append(cle)
    for lien, cles in liens.items():
        depart = _depart(releves.get(lien, []), jours)
        if not depart:
            continue
        comparees += 1
        cle, carte = cles[0], m.noms[cles[0]]
        r, groupe = m.references.get(cle), m.groupes[cle]
        for o in groupe:
            if not r or m.cartes[o.carte].lien != lien:
                continue
            valeur, e = r * m.bonus[o.etat], evolution(o, lien, historique, jours)
            if o.prix > dict(reglages.plafonds).get(cle[0], o.prix):
                continue
            if e and e[0] != "hausse" and _vraie_affaire(o.prix, valeur, reglages) and not _trop_chere(o, groupe, m.part_de, reglages.fois):
                affaires.append({
                    "carte": carte.nom, "lien": lien, "vendeur": o.vendeur, "ventes": VENTES.get(o.vendeur.lower(), ""),
                    "nouveau": o.vendeur.lower() in NOUVEAUX_VENDEURS, "etat": o.etat, "langue": o.langue, "reverse": o.reverse,
                    "prix": o.prix, "valeur": round(valeur, 2), "type": e[0], "avant": e[1], "date": e[2],
                    "commentaire": o.commentaire, "verif": o.verif,
                    "ailleurs": [[p.prix, p.etat, p.reverse] for p in groupe if p.vendeur != o.vendeur][:4]})
        # la carte telle qu'elle était au départ
        alors = [x for x in passees[lien] if x[5] <= depart and (x[6] is None or x[6] > depart) and x[1] in m.bonus and x[4] < PRIX_FACTICE]
        r0 = _reference([(v, (p + m.part_de(v)) / m.bonus[e], rev) for v, e, _, rev, p, *_ in alors], cle[1])
        if r0:
            encore = {(o.vendeur, o.verif if o.verif in ETATS else o.etat, o.langue, o.reverse) for o in groupe}
            for v, e, langue, rev, p, debut, fin in alors:
                valeur = r0 * m.bonus[e]
                if fin and (v, e, langue, rev) not in encore and _vraie_affaire(p, valeur, reglages):
                    parties.append({"carte": carte.nom, "lien": lien, "vendeur": v, "etat": e, "reverse": rev, "prix": p,
                                    "valeur": round(valeur, 2), "debut": debut, "fin": fin})
        if r and r0 and abs(r - r0) >= max(0.3, 0.1 * r0):
            tendances.append({"carte": carte.nom, "lien": lien, "avant": round(max(0, r0 - m.part), 2), "apres": round(max(0, r - m.part), 2),
                              "pct": round(100 * (r / r0 - 1)), "depuis": depart})
    dates = [d for lien in liens for d in releves.get(lien, [])]
    return {"affaires": sorted(affaires, key=lambda a: a["prix"] - a["valeur"]), "parties": sorted(parties, key=lambda a: a["prix"] - a["valeur"]),
            "tendances": sorted(tendances, key=lambda t: t["pct"]), "comparees": comparees, "cartes": len(liens),
            "premier": min(dates, default=None), "dernier": max(dates, default=None)}


def _ligne_vendeur(m, nom, o, groupe, r, voulue, reglages):
    """Une offre de ce vendeur, sa place et l'avis à son sujet. groupe : les offres de la même carte, r : sa valeur ramenée à une PO."""
    b = m.bonus.get(o.etat)
    valeur, abimee = r * b if r and b else None, bool(not o.verif and defauts(o.commentaire))
    couts = {}
    for p in groupe:
        if p.vendeur != nom:
            couts[p.vendeur] = min(couts.get(p.vendeur, 1e9), (p.prix + m.part_de(p.vendeur)) / m.bonus[p.etat])
    mien, pareil, moindre = (o.prix + m.part_de(nom)) / b if b else None, None, None
    if abimee:
        avis = "abimee"
    elif valeur is None:
        avis = "sans repère"
    else:
        avis, pareil, moindre = _avis(o, groupe, valeur, m, reglages)
    return {
        "carte": m.cartes[o.carte].nom, "lien": m.cartes[o.carte].lien, "etat": o.etat, "langue": o.langue, "reverse": o.reverse, "prix": o.prix,
        "stock": o.stock, "voulue": voulue, "commentaire": o.commentaire, "verif": o.verif, "releve": o.releve,
        "valeur": None if valeur is None else round(valeur, 2), "avis": avis,
        "rang": None if mien is None else 1 + sum(c < mien - 1e-9 for c in couts.values()), "sur": 1 + len(couts),
        **{k: x and {"cout": round(x[0], 2), "prix": x[1].prix, "etat": x[1].etat, "vendeur": x[1].vendeur}
           for k, x in (("pareil", pareil), ("moindre", moindre))},
        "ailleurs": [[p.prix, p.etat, p.reverse, p.vendeur] for p in groupe if p.vendeur != nom][:8]}


def _ranger(lignes):
    """Du plus intéressant au moins intéressant."""
    ordre = {"affaire": 0, "complement": 1, "trancher": 2, "normale": 3, "chere": 4, "sans repère": 5, "abimee": 6}
    lignes.sort(key=lambda x: (ordre[x["avis"]], x["prix"] - (x["valeur"] or 0), x["carte"]))


def fouille(config, reglages, nom):
    """
    Les annonces trouvées en fouillant ce vendeur, jugées comme ses cartes des listes. Une carte n'est comparée qu'à la même
    version (langue, Reverse ou non). Le port n'est pas compté : une fouille sert à compléter un colis déjà décidé.
    """
    m, d = _marche(config, reglages), lire_fouilles()
    nom, f = next(((v, x) for v, x in d["vendeurs"].items() if v.lower() == nom.strip().lower()), (nom, None))
    if not f:
        return {"nom": nom, "fouille": None, "offres": []}
    suivies = {unquote(c.lien.split("?")[0]) for i, c in enumerate(m.cartes) if i not in m.hors}
    resultat, attente, corrections, exclus = [], [], lire_corrections(), {v.lower() for v in config.exclus}
    for x in f["offres"]:
        entree, lien = d["marche"].get(x["marche"]), _adresse_fouillee(x["marche"])
        if lien.split("?")[0] in suivies:      # ajoutée à une liste depuis
            continue
        if not entree:
            attente.append(x["nom"])
            continue
        m.cartes.append(Carte(x["nom"], x["quantite"], lien))
        tous = [o for o in _offres_fouillees(len(m.cartes) - 1, entree, lien, m.frais, corrections, x["reverse"])
                if o.langue == x["langue"] and o.vendeur.lower() not in exclus]
        o = next((o for o in tous if o.vendeur.lower() == nom.lower() and x["etat"] in (o.etat, o.verif) and abs(o.prix - x["prix"]) < 0.005), None)
        if not o:                              # écartée depuis, ou vendeur exclu ou en vacances
            continue
        groupe = sorted((p for p in tous if p.verif or not defauts(p.commentaire)), key=lambda p: p.prix)
        r = _reference([(p.vendeur, (p.prix + m.part_de(p.vendeur)) / m.bonus[p.etat], False) for p in groupe], False)
        resultat.append(_ligne_vendeur(m, o.vendeur, o, groupe, r, x["quantite"], reglages))
    _ranger(resultat)
    return {"nom": nom, "fouille": {k: f[k] for k in ("date", "filtres", "annonce", "lues", "refus", "restantes", "manques")}, "offres": resultat, "attente": attente}


def vendeur(config, reglages, nom):
    """
    Les cartes de toutes les listes en vente chez un vendeur, et la place de chaque offre parmi les autres vendeurs.
    rang : nombre de vendeurs moins chers à état égal, part de port comprise, plus un.
    """
    m = _marche(config, reglages)
    noms = sorted({o.vendeur for o in m.offres}, key=str.lower)
    nom = next((v for v in noms if v.lower() == nom.strip().lower()), nom.strip())
    resultat, vues = [], set()
    for o in m.offres:
        lien = m.cartes[o.carte].lien
        cle = lien.split("?")[0], bool(re.search(r"isReverseHolo=Y", lien, re.I))
        signature = (*cle, o.etat, o.langue, o.reverse, o.prix)
        if o.vendeur != nom or o.carte in m.hors or signature in vues:
            continue
        vues.add(signature)
        resultat.append(_ligne_vendeur(m, nom, o, m.groupes.get(cle, []), m.references.get(cle), m.quantites[cle], reglages))
    _ranger(resultat)
    return {"nom": nom, "connu": nom in noms, "ventes": VENTES.get(nom.lower(), ""), "nouveau": nom.lower() in NOUVEAUX_VENDEURS,
            "pays": pays_vendeur(nom), "tranches": tranches(m.frais, nom), "offres": resultat, "vendeurs": noms}


def chez(config, reglages, lien, vendeurs):
    """Les offres d'une carte chez ces vendeurs, de la moins chère à la plus chère ; les cartes abîmées n'y sont pas."""
    m, voulus = _marche(config, reglages), {v.lower() for v in vendeurs}
    cle = lien.split("?")[0], bool(re.search(r"isReverseHolo=Y", lien, re.I))
    return {"voulue": m.quantites.get(cle, 1), "offres": [
        {"vendeur": o.vendeur, "lien": m.cartes[o.carte].lien, "etat": o.etat, "langue": o.langue, "reverse": o.reverse, "prix": o.prix, "stock": o.stock,
         "commentaire": o.commentaire, "verif": o.verif, "releve": o.releve} for o in m.groupes.get(cle, []) if o.vendeur.lower() in voulus]}


def offres_cartes(config, reglages, combien=12):
    """{adresse d'une carte des listes: [[prix, état, reverse, vendeur, langue]]}, de la moins chère à la plus chère, sans les abîmées."""
    m = _marche(config, reglages)
    return {"offres": {c.lien: [[o.prix, o.etat, o.reverse, o.vendeur, o.langue] for o in sorted(
        m.groupes.get((c.lien.split("?")[0], bool(re.search(r"isReverseHolo=Y", c.lien, re.I))), []), key=lambda o: o.prix)[:combien]] for c in m.cartes}}


def autour(config, reglages, lien, etats=()):
    """
    Un colis construit autour d'une carte voulue à tout prix. Pour chaque vendeur qui l'a : son prix, et les autres
    cartes des listes à prendre avec elle pour amortir le port.
      economie   d'une autre carte : ce qu'elle coûterait ailleurs à état égal, part de port comprise, moins son prix ici
      revient    prix de la carte + la part du port que les autres cartes n'amortissent pas. C'est la différence entre le
                 meilleur colis chez ce vendeur avec la carte, et sans elle : une bonne affaire qu'on prendrait de toute
                 façon chez lui ne fait donc pas paraître la carte moins chère que son prix
      seule      prix de la carte + port ajouté, sans rien d'autre
    Le port ajouté tient compte du colis déjà gardé chez ce vendeur. etats : états acceptés pour la carte ; vide = tous.
    """
    m, permise = _marche(config, reglages), _filtre(config, reglages)
    cle = lien.split("?")[0], bool(re.search(r"isReverseHolo=Y", lien, re.I))
    # la carte peut quitter le colis où elle est déjà : on compare comme si elle n'était nulle part
    figes = [{**g, "lignes": [x for x in g["lignes"] if x["lien"].split("?")[0] != cle[0]]} for g in reglages.gardes]
    gardes, restantes = _colis_gardes(figes, m.cartes, m.offres, m.references, m.bonus, m.frais, m.quantites)
    gardes = {c["nom"]: c for c in gardes if c["lignes"]}

    def economie(o, c, valeur):
        """Un exemplaire en moins bon état compte pour ce qu'il vaudrait dans cet état-ci."""
        b = m.bonus[o.etat]
        return min([valeur] + [(p.prix + m.part_de(p.vendeur)) * max(1.0, b / m.bonus[p.etat]) for p in m.groupes[c] if p.vendeur != o.vendeur]) - o.prix

    options, trop_plein = defaultdict(list), set()                     # vendeur -> ses exemplaires : un meilleur état seulement s'il est plus cher
    for o in m.groupes.get(cle, []):                                   # du moins cher au plus cher
        garde = gardes.get(o.vendeur, {"lignes": (), "prix": 0.0})
        nb = sum(x["quantite"] for x in garde["lignes"])
        if (o.stock < 1 or etats and o.etat not in etats or cle[1] and not o.reverse or config.sans_nouveaux and o.vendeur.lower() in NOUVEAUX_VENDEURS
                or any(m.bonus[p.etat] >= m.bonus[o.etat] for p in options[o.vendeur])):
            continue
        if frais_colis(m.frais, o.vendeur, nb + 1, garde["prix"] + o.prix):
            options[o.vendeur].append(o)
        else:
            trop_plein.add(o.vendeur)
    compagnes = defaultdict(list)                                      # vendeur -> [(offre, clé, valeur, économie)]
    for c in m.noms:
        if c[0] == cle[0] or m.references.get(c) is None or restantes[c] < 1:
            continue
        for o in m.groupes[c]:
            if o.vendeur not in options or not options[o.vendeur] or o.stock < 1 or not permise(o, c):
                continue
            valeur = m.references[c] * m.bonus[o.etat]
            eco = economie(o, c, valeur)
            if eco >= max(0.01, o.prix * reglages.rabais / 100) - 1e-9 and _avis(o, m.groupes[c], valeur, m, reglages)[0] in ("affaire", "complement"):
                compagnes[o.vendeur].append((o, c, valeur, eco))

    resultat, seuls = [], replace(reglages, budget=0.0, colis_max=0, cartes_min=1, gain=0.0)

    def resoudre(choix):
        """Le meilleur colis de chaque vendeur, avec la carte choisie chez lui, ou sans elle si choix est vide."""
        imposees, libres, quantites = [], [], {}
        for v in choix or options:
            if v in choix:
                imposees.append(((choix[v], (v, cle), choix[v].prix, True), 1))
                quantites[v, cle] = 1
            deja = set()
            for x in gardes.get(v, {"lignes": ()})["lignes"]:
                imposees.append(((x["offre"], (v, x["cle"]), x["prix"], True), x["quantite"]))
                quantites[v, x["cle"]] = quantites.get((v, x["cle"]), 0) + x["quantite"]
                deja.add(id(x["offre"]))
            for p, c, _, eco in compagnes[v]:
                if id(p) not in deja:
                    libres.append((p, (v, c), p.prix + eco, v not in choix))
            for c in {c for _, c, *_ in compagnes[v]}:
                quantites[v, c] = quantites.get((v, c), 0) + restantes[c]
        fixes = {id(u[0]) for u, _ in imposees}
        choisis = _choisir_colis([u for u, _ in imposees] + libres, quantites, m.frais, seuls, 30, [q for _, q in imposees])[0]
        return {v: sorted(((p, c[1], x - p.prix, q) for p, c, x, _, q in l if id(p) not in fixes), key=lambda x: -x[2]) for v, l in choisis.items()}

    def bilan(v, avec, o=None):
        """(port ajouté, port ajouté - économies) du colis de ce vendeur, avec ces cartes en plus."""
        garde, ajout = gardes.get(v, {"lignes": (), "prix": 0.0, "port": 0.0}), [(p.prix, q) for p, _, _, q in avec] + ([(o.prix, 1)] if o else [])
        nb = sum(x["quantite"] for x in garde["lignes"]) + sum(q for _, q in ajout)
        port = (frais_colis(m.frais, v, nb, garde["prix"] + sum(p * q for p, q in ajout))[0] if nb else 0.0) - garde["port"]
        return port, port - sum(eco * q for _, _, eco, q in avec)

    sans = resoudre({})
    for tour in range(max(map(len, options.values()), default=0)):     # un calcul pour tous les vendeurs, chacun de son côté
        choix = {v: l[tour] for v, l in options.items() if len(l) > tour}
        choisis = resoudre(choix)
        for v, o in choix.items():
            garde, avec = gardes.get(v), choisis.get(v, [])
            port, net = bilan(v, avec, o)
            resultat.append({
                "nom": v, "ventes": VENTES.get(v.lower(), ""), "nouveau": v.lower() in NOUVEAUX_VENDEURS, "pays": pays_vendeur(v), "tranches": tranches(m.frais, v),
                "garde": {"nb": sum(x["quantite"] for x in garde["lignes"]), "prix": garde["prix"], "port": garde["port"]} if garde else None,
                "carte": {**_ligne_colis(m.cartes, o, None, (m.references.get(cle) or 0) * m.bonus[o.etat], False, 1), "voulue": m.quantites[cle]},
                "avec": [{**_ligne_colis(m.cartes, p, None, m.references[c] * m.bonus[p.etat], False, q), "voulue": m.quantites[c], "economie": round(eco, 2)} for p, c, eco, q in avec],
                "seule": round(o.prix + bilan(v, [], o)[0], 2), "port": round(port, 2), "sans": round(min(0.0, bilan(v, sans.get(v, []))[1]), 2),
                "revient": round(o.prix + min(net - min(0.0, bilan(v, sans.get(v, []))[1]), bilan(v, [], o)[0]), 2)})
    resultat.sort(key=lambda c: (c["revient"], c["seule"]))
    return {"vendeurs": resultat, "pleins": sorted(v for v in trop_plein if not options[v]),
            "etats": [e for e in ETATS if any(o.etat == e for o in m.groupes.get(cle, []))]}


def historique_carte(lien):
    """Le prix le plus bas de chaque état à chaque relevé de cette carte : {"dates": [...], "series": [{etat, reverse, prix: [...]}]}"""
    releves, offres = _lire_historique()
    dates, series = releves.get(lien, []), []
    for reverse in (False, True):
        for etat in ETATS:
            memes = [x for x in offres[lien] if x[1] == etat and x[3] == reverse and x[4] < PRIX_FACTICE]
            if memes:
                series.append({"etat": etat, "reverse": reverse, "prix": [
                    min((x[4] for x in memes if x[5] <= d and (x[6] is None or x[6] > d)), default=None) for d in dates]})
    return {"dates": dates, "series": series}


def colis(config, reglages, limite_s=30):
    """
    Les colis qui valent le coup aujourd'hui, et les cartes à attendre avec leur prix cible.

    Valeur d'une carte : ce qu'elle coûte sans chance particulière, soit le troisième vendeur le moins cher à état
    égal (prix ramené à une PO par le bonus d'état), part de port comprise, puis multiplié par le bonus de l'état. Les
    Reverse n'augmentent pas la valeur d'une carte dont au moins deux normales sont en vente.
    Gain d'un colis : valeur de ses cartes - prix - port. Un seul calcul choisit tous les colis à la fois, de façon
    à gagner le plus possible : aucune carte n'est obligatoire, une carte n'est prise que dans la quantité voulue, et
    chaque colis contient au moins une vraie affaire, que d'autres cartes complètent (voir _avis). Les filtres (prix, états, Reverse) limitent ce qu'on achète, pas
    les prix qui servent de référence. Un colis gardé reste tel quel : le calcul s'adapte autour, budget compris, et
    signale dans « conflits » ce qu'il gagnerait à le modifier (voir _conflits).
    """
    m, historique = _marche(config, reglages), _lire_historique()
    cartes, offres, bonus, frais, part = m.cartes, m.offres, m.bonus, m.frais, m.part
    groupes, noms, quantites, references = m.groupes, m.noms, m.quantites, m.references
    plafonds, permise = dict(reglages.plafonds), _filtre(config, reglages)

    avis = {}                                                          # (offre, clé) -> avis, le même à chaque calcul
    def avis_de(o, cle, valeur):
        if (id(o), cle) not in avis:
            avis[id(o), cle] = _avis(o, groupes[cle], valeur, m, reglages)[0]
        return avis[id(o), cle]

    def resoudre(figes, limite):
        """Le meilleur choix autour des colis figés donnés. Des autres colis gardés, seules les cartes ajoutées à la main restent."""
        gardes, restantes = _colis_gardes(figes, cartes, offres, references, bonus, frais, quantites)
        noms_figes, utiles = {c["nom"] for c in gardes}, []            # utiles : (offre, clé, valeur, vraie affaire ?)
        libres = [{**g, "lignes": [x for x in g["lignes"] if x.get("manuel")]} for g in reglages.gardes if not any(g is f for f in figes)]
        imposees = [x for c in _colis_gardes(libres, cartes, offres, references, bonus, frais, restantes)[0] for x in c["lignes"]]
        def signature(o, cle):
            return o.vendeur, cle, o.etat, o.langue, o.reverse, o.prix
        deja = {signature(x["offre"], x["cle"]) for x in imposees}
        utiles.extend((x["offre"], x["cle"], x["valeur"], True) for x in imposees)
        for cle, groupe in groupes.items():
            if references[cle] is None or cle not in noms or restantes[cle] < 1:
                continue
            for o in groupe:
                valeur = references[cle] * bonus[o.etat]
                if (signature(o, cle) in deja or o.vendeur in noms_figes or not permise(o, cle)
                        or avis_de(o, cle, valeur) not in ("affaire", "complement")):
                    continue
                utiles.append((o, cle, valeur, avis_de(o, cle, valeur) == "affaire"))
        depense = sum(c["prix"] + c["port"] for c in gardes)
        reste = replace(reglages, budget=reglages.budget and max(0.01, reglages.budget - depense),
                        colis_max=reglages.colis_max and max(-1, reglages.colis_max - len(gardes)) or (-1 if reglages.colis_max else 0))
        choisis, envois, optimal = _choisir_colis(utiles, restantes, frais, reste, limite, [x["quantite"] for x in imposees])
        contenu = {c["nom"]: [(x["cle"], x["carte"], x["lien"], x["etat"], x["langue"], x["reverse"], x["prix"], x["quantite"]) for x in c["lignes"]] for c in gardes}
        contenu.update({v: [(cle, cartes[o.carte].nom, cartes[o.carte].lien, o.etat, o.langue, o.reverse, o.prix, q) for o, cle, _, _, q in l]
                        for v, l in choisis.items()})
        total = depense + sum(o.prix * q for l in choisis.values() for o, *_, q in l) + sum(port for _, port in envois.values())
        valeur = sum(c["valeur"] for c in gardes) + sum(v * q for l in choisis.values() for _, _, v, _, q in l)
        return SimpleNamespace(gardes=gardes, restantes=restantes, utiles=utiles, depense=depense, choisis=choisis, envois=envois,
                               optimal=optimal, contenu=contenu, total=total, gain=valeur - total)

    base = resoudre(reglages.gardes, limite_s)
    gardes, restantes, utiles, depense, choisis, envois, optimal = (
        base.gardes, base.restantes, base.utiles, base.depense, base.choisis, base.envois, base.optimal)
    conflits, conflits_complets = _conflits(reglages.gardes, base, resoudre)

    def ailleurs(x, vendeur, economie):
        """Où prendre cette carte dans un autre de mes colis, en aussi bon état, en payant moins au total ; None si nulle part."""
        trouvees = []
        for o in groupes[x["cle"]] if quantites[x["cle"]] == 1 else ():
            colis = base.contenu.get(o.vendeur)
            if (not colis or o.vendeur == vendeur or o.stock < 1 or not permise(o, x["cle"]) or x["reverse"] and not o.reverse
                    or ETATS.index(o.etat) > ETATS.index(x["etat"])):
                continue
            nb, prix = sum(y[-1] for y in colis), sum(y[-2] * y[-1] for y in colis)
            avant, apres = frais_colis(frais, o.vendeur, nb, prix), frais_colis(frais, o.vendeur, nb + 1, prix + o.prix)
            if avant and apres:
                port = apres[0] - avant[0]
                trouvees.append({"vendeur": o.vendeur, "carte": x["carte"], "lien": cartes[o.carte].lien, "etat": o.etat, "langue": o.langue, "reverse": o.reverse,
                                 "prix": o.prix, "port": round(port, 2), "economie": round(economie - o.prix - port, 2)})
        mieux = max(trouvees, key=lambda a: a["economie"], default=None)
        return mieux if mieux and mieux["economie"] > 0.005 else None

    def palier(vendeur):
        """Ce colis gardé a-t-il une carte de trop pour le port d'en dessous ? Si oui, ce que donne la sortie de chacune ; sinon None."""
        c = next(g for g in gardes if g["nom"] == vendeur)
        nb, prix = sum(x["quantite"] for x in c["lignes"]), sum(x["quantite"] * x["prix"] for x in c["lignes"])
        dessous = frais_colis(frais, vendeur, nb - 1, prix) if nb > 1 else None
        if not dessous or dessous[0] > c["port"] - 0.005:
            return None
        sorties = []
        for x in c["lignes"]:
            if x["quantite"] == 1:
                economie = x["prix"] + c["port"] - frais_colis(frais, vendeur, nb - 1, prix - x["prix"])[0]
                sorties.append({**{k: x[k] for k in ("carte", "lien", "etat", "langue", "reverse", "prix", "quantite")},
                                "economie": round(economie, 2), "ailleurs": ailleurs(x, vendeur, economie)})
        return {"nb": nb, "port": c["port"], "dessous": dessous[0], "sorties": sorties}

    for c in conflits:
        for k in c["colis"]:
            k["palier"] = palier(k["vendeur"])
    resultat = []
    for vendeur, lignes in choisis.items():
        envoi, port = envois[vendeur]
        prix, valeur = (sum(x * q for x, q in zip(xs, (q for *_, q in lignes)))
                        for xs in ([o.prix for o, *_ in lignes], [v for _, _, v, _, _ in lignes]))
        resultat.append({
            "nom": vendeur, "ventes": VENTES.get(vendeur.lower(), ""), "nouveau": vendeur.lower() in NOUVEAUX_VENDEURS,
            "envoi": envoi, "port": port, "prix": round(prix, 2), "valeur": round(valeur, 2), "gain": round(valeur - prix - port, 2),
            "lignes": [_ligne_colis(cartes, o, cle, v, vraie, q) for o, cle, v, vraie, q in sorted(lignes, key=lambda x: x[0].prix - x[2])]})
    a_trancher = defaultdict(list)                                     # vendeur -> offres que seul l'utilisateur peut choisir
    for cle in noms:
        if references.get(cle) is not None and restantes[cle] > 0:
            for o in groupes[cle]:
                if permise(o, cle) and avis_de(o, cle, references[cle] * bonus[o.etat]) == "trancher":
                    a_trancher[o.vendeur].append({"lien": cartes[o.carte].lien, "etat": o.etat, "langue": o.langue, "reverse": o.reverse, "prix": o.prix})
    for c in gardes + resultat:
        c["trancher"] = a_trancher[c["nom"]]
        c["tranches"] = tranches(frais, c["nom"])                      # pour recalculer le port dans la page
        c["pays"] = pays_vendeur(c["nom"])
        for x in c["lignes"]:
            x["ailleurs"] = [[p.prix, p.etat, p.reverse] for p in groupes[x["cle"]] if p.vendeur != c["nom"]][:4]
            e = evolution(SimpleNamespace(vendeur=c["nom"], **{k: x[k] for k in ("etat", "langue", "reverse", "prix", "verif")}), x["lien"], historique)
            x["evolution"] = e and list(e)
            del x["cle"]
            x.pop("offre", None)
    prises = {cle for lignes in choisis.values() for _, cle, *_ in lignes}
    bonnes = {cle for _, cle, _, vraie in utiles if vraie}
    attente = []
    for cle, carte in noms.items():
        if cle in prises or restantes[cle] < quantites[cle]:
            continue
        r, groupe = references.get(cle), groupes[cle]
        cibles = {e: round(max(0.0, r * b - max(reglages.ecart, r * b * reglages.affaire / 100)), 2) for e, b in bonus.items()} if r else {}
        cibles = {e: min(c, plafonds.get(cle[0], c)) for e, c in cibles.items()}
        # l'offre la plus proche de sa cible
        proche = min((o for o in groupe if cibles.get(o.etat)), key=lambda o: o.prix / cibles[o.etat], default=groupe[0] if groupe else None)
        attente.append({
            "carte": carte.nom, "lien": carte.lien, "cibles": cibles, "vendeurs": len({o.vendeur for o in groupe}),
            "proche": proche and [proche.prix, proche.etat, proche.vendeur, proche.reverse],
            "rapport": round(proche.prix / cibles[proche.etat], 3) if proche and cibles.get(proche.etat) else None,
            "raison": "sans repère" if not r else "port" if cle in bonnes else "prix"})
    attente.sort(key=lambda a: (a["rapport"] is None, a["rapport"] or 0))
    return {"gardes": gardes, "depasse": bool(reglages.budget and depense > reglages.budget + 0.005),
            "colis": sorted(resultat, key=lambda c: -c["gain"]), "attente": attente, "optimal": optimal, "part": part,
            "conflits": conflits, "conflits_complets": conflits_complets,
            "commentaires": any(o.commentaire for o in offres)}


def _conflits(figes, base, resoudre, seuil=0.10, duree_s=20):
    """
    Ce que le calcul gagnerait à modifier les colis gardés, sans y toucher : ([conflit], tout a été comparé ?).
    Chaque colis gardé est libéré seul, les autres restant figés. Si aucun ne gagne ainsi mais que tout libérer rapporte
    plus, un seul conflit porte sur tous les colis à changer ensemble. Un gain sous le seuil n'est pas signalé.
    """
    if not figes:
        return [], True
    fin = time.monotonic() + duree_s
    def essayer(figes, limite):
        try:
            return resoudre(figes, limite)
        except ValueError:                     # les cartes ajoutées à la main ne tiennent pas dans les limites
            return None
    libre = essayer((), duree_s / 2)
    if libre is None:
        return [], True
    if libre.gain < base.gain + seuil:
        return [], libre.optimal
    conflits, complet = [], libre.optimal
    for g in figes if len(figes) > 1 else ():
        reste_s = fin - time.monotonic()
        if reste_s < 0.5:
            complet = False
            break
        essai = essayer(tuple(x for x in figes if x is not g), reste_s)
        if essai is None:
            continue
        complet = complet and essai.optimal
        conflits.append(_conflit([g["vendeur"]], base, essai, seuil))
    conflits = [c for c in conflits if c]
    if not conflits and (complet or len(figes) == 1):
        conflits = [c for c in [_conflit([g["vendeur"] for g in figes], base, libre, seuil)] if c]
    return sorted(conflits, key=lambda c: -c["gain"]), complet


def _conflit(vendeurs, base, essai, seuil):
    """Les différences entre des colis gardés et ce que propose l'essai, ou None s'il ne vaut pas mieux ou n'y touche pas."""
    if essai.gain < base.gain + seuil:
        return None
    def compter(lignes):
        return Counter({x[:-1]: x[-1] for x in lignes})
    def decrire(x, q):
        _, carte, lien, etat, langue, reverse, prix = x
        return {"carte": carte, "lien": lien, "etat": etat, "langue": langue, "reverse": reverse, "prix": prix, "quantite": q}
    colis = []
    for v in vendeurs:
        avant, apres = compter(base.contenu.get(v, ())), compter(essai.contenu.get(v, ()))
        if avant == apres:
            continue
        quitte, remplacees = [], set()
        for x, q in (avant - apres).items():
            # où la carte serait prise à la place : ce qui est nouveau dans l'essai
            vers = next(((w, y) for w, l in essai.contenu.items() for y in compter(l) - compter(base.contenu.get(w, ())) if y[0] == x[0]), None)
            if vers and vers[0] == v:
                remplacees.add(vers[1])
            quitte.append({**decrire(x, q), "vers": vers and {"vendeur": vers[0], "etat": vers[1][3], "reverse": vers[1][5], "prix": vers[1][6]}})
        colis.append({"vendeur": v, "quitte": quitte, "ajoute": [decrire(x, q) for x, q in (apres - avant).items() if x not in remplacees],
                      "lignes": [decrire(x, q) for x, q in apres.items()]})
    if not colis:
        return None
    # effets sur les autres cartes : achetées en plus, plus achetées, ou prises chez un autre vendeur
    citees = {x["lien"] for k in colis for x in k["quitte"] + k["ajoute"]}
    def autres(contenu):
        return {x[0]: (v, x) for v, l in contenu.items() for x in l if x[2] not in citees}
    avant, apres = autres(base.contenu), autres(essai.contenu)
    def lister(ici, sans):
        return [{**decrire(x[:-1], x[-1]), "vendeur": v} for cle, (v, x) in ici.items() if cle not in sans]
    return {"cartes_en_plus": lister(apres, avant), "cartes_en_moins": lister(avant, apres),
            "deplacees": sum(apres[cle][0] != v for cle, (v, _) in avant.items() if cle in apres),
            "gain": round(essai.gain - base.gain, 2), "total": round(essai.total - base.total, 2), "colis": colis,
            "colis_en_plus": [{"vendeur": v, "lignes": [decrire(x[:-1], x[-1]) for x in essai.contenu[v]]} for v in sorted(set(essai.contenu) - set(base.contenu))],
            "en_plus": sorted(set(essai.contenu) - set(base.contenu)), "en_moins": sorted(set(base.contenu) - set(essai.contenu) - set(vendeurs))}


def _ligne_colis(cartes, o, cle, valeur, vraie, quantite):
    return {"cle": cle, "carte": cartes[o.carte].nom, "lien": cartes[o.carte].lien, "etat": o.etat, "langue": o.langue,
            "reverse": o.reverse, "prix": o.prix, "quantite": quantite, "valeur": round(valeur, 2), "affaire": vraie,
            "commentaire": o.commentaire, "verif": o.verif, "releve": o.releve}


def _colis_gardes(gardes, cartes, offres, references, bonus, frais, quantites):
    """
    Colis figés par l'utilisateur, remis au prix du dernier relevé : ([colis], {carte: quantité encore à trouver}).
    Une offre disparue ou écartée quitte le colis, et sa carte peut être reprise ailleurs.
    """
    resultat, restantes = [], dict(quantites)
    for g in gardes:
        lignes, disparues, changees = [], [], []
        for x in g["lignes"]:
            cle = x["lien"].split("?")[0], bool(re.search(r"isReverseHolo=Y", x["lien"], re.I))
            memes = [o for o in offres if o.vendeur == g["vendeur"] and x["etat"] in (o.etat, o.verif) and o.langue == x["langue"]
                     and o.reverse == x["reverse"] and cartes[o.carte].lien.split("?")[0] == cle[0]]
            o = min(memes, key=lambda o: abs(o.prix - x["prix"]), default=None)
            q = o and min(x["quantite"], o.stock, restantes.get(cle, 0))
            if not q:
                disparues.append(x["carte"])
                continue
            if abs(o.prix - x["prix"]) > 0.005:
                changees.append(f"{x['carte']} : {euros(x['prix'])} → {euros(o.prix)}")
            restantes[cle] -= q
            r = references.get(cle)
            lignes.append({**_ligne_colis(cartes, o, cle, r * bonus[o.etat] if r and o.etat in bonus else o.prix, True, q),
                           "manuel": bool(x.get("manuel")), "offre": o})
        nb, prix = sum(x["quantite"] for x in lignes), sum(x["quantite"] * x["prix"] for x in lignes)
        port, envoi = nb and frais_colis(frais, g["vendeur"], nb, prix) or (0.0, "aucun envoi")
        valeur = sum(x["quantite"] * x["valeur"] for x in lignes)
        v = g["vendeur"].lower()
        resultat.append({"nom": g["vendeur"], "ventes": VENTES.get(v, ""), "nouveau": v in NOUVEAUX_VENDEURS, "envoi": envoi, "port": port,
                         "prix": round(prix, 2), "valeur": round(valeur, 2), "gain": round(valeur - prix - port, 2), "lignes": lignes,
                         "disparues": disparues, "changees": changees})
    return resultat, restantes


def _choisir_colis(utiles, quantites, frais, reglages, limite_s, imposees=()):
    """imposees : quantités à prendre au moins, pour les premières offres utiles.
    Programme linéaire en nombres entiers : ({vendeur: [(offre, clé, valeur, vraie, quantité)]}, {vendeur: (envoi, port)}, optimal ?)."""
    par_vendeur, par_cle = defaultdict(list), defaultdict(list)
    for j, (o, cle, *_) in enumerate(utiles):
        par_vendeur[o.vendeur].append(j)
        par_cle[cle].append(j)
    for v in [v for v, l in par_vendeur.items() if not any(utiles[j][3] for j in l)]:
        del par_vendeur[v]                     # aucune vraie affaire : jamais de colis
    envois = [(v, t) for v in par_vendeur for t in tranches(frais, v)]
    if not envois or reglages.colis_max < 0:
        return {}, {}, True
    nx, n = len(utiles), len(utiles) + len(envois)
    maxi = [min(o.stock, quantites[cle]) if o.vendeur in par_vendeur else 0 for o, cle, *_ in utiles]
    lignes, colonnes, valeurs, bornes = [], [], [], []

    def contrainte(termes, borne):
        for j, v in termes:
            lignes.append(len(bornes))
            colonnes.append(j)
            valeurs.append(v)
        bornes.append(borne)

    for cle, l in par_cle.items():
        contrainte([(j, 1) for j in l], quantites[cle])
    par_envoi = defaultdict(list)
    for k, (v, _) in enumerate(envois):
        par_envoi[v].append(nx + k)
    for v, l in par_vendeur.items():
        e, nombre, total = par_envoi[v], sum(maxi[j] for j in l), sum(maxi[j] * utiles[j][0].prix for j in l)
        contrainte([(j, 1) for j in e], 1)     # un seul envoi, qui accepte le nombre de cartes et leur valeur
        contrainte([(j, 1) for j in l] + [(j, -min(nombre, envois[j - nx][1][0])) for j in e], 0)
        contrainte([(j, utiles[j][0].prix) for j in l] + [(j, -min(total, envois[j - nx][1][1])) for j in e], 0)
        contrainte([(j, reglages.cartes_min) for j in e] + [(j, -1) for j in l], 0)
        contrainte([(j, 1) for j in e] + [(j, -1) for j in l if utiles[j][3]], 0)
        for j in l:
            contrainte([(j, 1)] + [(k, -maxi[j]) for k in e], 0)
    if reglages.colis_max:
        contrainte([(nx + k, 1) for k in range(len(envois))], reglages.colis_max)
    if reglages.budget:
        contrainte([(j, u[0].prix) for j, u in enumerate(utiles)] + [(nx + k, t[2]) for k, (_, t) in enumerate(envois)], reglages.budget)
    cout = np.array([o.prix - valeur for o, _, valeur, _ in utiles] + [t[2] + reglages.gain for _, t in envois])
    r = milp(cout, constraints=LinearConstraint(csr_matrix((valeurs, (lignes, colonnes)), (len(bornes), n)), -np.inf, bornes),
             integrality=np.ones(n), bounds=Bounds(np.array([*imposees] + [0] * (n - len(imposees))), np.array(maxi + [1] * len(envois))),
             options={"time_limit": limite_s, "mip_rel_gap": 1e-6})
    if r.x is None:
        raise ValueError("Le calcul des colis n'a pas abouti : réessaie, ou réduis le nombre de listes.")
    choisis = defaultdict(list)
    for j, (o, cle, valeur, vraie) in enumerate(utiles):
        q = round(r.x[j])
        if q:
            choisis[o.vendeur].append((o, cle, valeur, vraie, q))
    return dict(choisis), {v: (t[3], t[2]) for k, (v, t) in enumerate(envois) if r.x[nx + k] > 0.5}, r.status == 0


# ---------------------------------------------------------------- page d'achat

STYLE = """
body{font:16px/1.45 system-ui,sans-serif;max-width:60rem;margin:0 auto;padding:1rem;color:#1b1f27;background:#f4f5f7}
h1{font-size:1.5rem;margin:.5rem 0}h2{font-size:1.15rem;margin:0}a{color:#0b4fb3}
.barre{position:sticky;top:0;background:#f4f5f7;padding:.6rem 0;font-weight:600;z-index:1}
section,.alertes{background:#fff;border:1px solid #d9dde4;border-radius:8px;padding:1rem;margin:1rem 0}
.alertes{background:#fff7e0;border-color:#e8cf83}.alertes ul{margin:.4rem 0 0;padding-left:1.2rem}
.tete{display:flex;flex-wrap:wrap;gap:.3rem 1rem;justify-content:space-between;align-items:baseline}
.info{color:#59606c;margin:.2rem 0 .6rem}table{width:100%;border-collapse:collapse}
td,th{padding:.45rem .5rem;border-top:1px solid #e6e9ee;text-align:left}
th{font-size:.85rem;color:#59606c;border:0}.n{text-align:right;white-space:nowrap}
input{width:1.2rem;height:1.2rem;vertical-align:middle}tr.fait td{opacity:.45;text-decoration:line-through}
.fini h2::after{content:" ✓";color:#1c7c3c}
"""
SCRIPT = """
const cle = document.body.dataset.cle, cases = [...document.querySelectorAll('input[type=checkbox]')];
let faits = {}; try { faits = JSON.parse(localStorage.getItem(cle)) || {}; } catch (e) {}
function maj() {
  cases.forEach(c => c.closest('tr').classList.toggle('fait', c.checked));
  document.querySelectorAll('section').forEach(s =>
    s.classList.toggle('fini', [...s.querySelectorAll('input')].every(c => c.checked)));
  document.getElementById('compte').textContent = cases.filter(c => c.checked).length;
}
cases.forEach(c => { c.checked = !!faits[c.id]; c.onchange = () => {
  faits[c.id] = c.checked; try { localStorage.setItem(cle, JSON.stringify(faits)); } catch (e) {} maj(); }; });
maj();
"""


def euros(x):
    return f"{x:.2f}".replace(".", ",") + " €"


def ecrire_page(cartes, offres, quantites, total_cartes, port, detail, economie, alertes):
    """Écrit la liste d'achat : un bloc par vendeur, du plus gros colis au plus petit."""
    par_vendeur = defaultdict(list)
    for o, q in zip(offres, quantites):
        if q:
            par_vendeur[o.vendeur].append((o, int(q)))
    blocs, num = [], 0
    for v, (nb, valeur, frais, envoi) in sorted(detail.items(), key=lambda d: (-d[1][0], d[0].lower())):
        lignes = []
        for o, q in sorted(par_vendeur[v], key=lambda c: cartes[c[0].carte].nom):
            num += 1
            c = cartes[o.carte]
            lignes.append(
                f'<tr><td><input type="checkbox" id="c{num}" aria-label="{escape(c.nom)} ajoutée au panier"></td>'
                f'<td><a href="{escape(c.lien)}" target="_blank" rel="noopener">{escape(c.nom)}</a>'
                f'{" · Reverse" if o.reverse else ""}</td><td class="n">{q}</td><td>{escape(o.etat)}</td>'
                f'<td>{escape(o.langue)}</td><td class="n">{euros(o.prix)}</td></tr>')
        boutique = f"{BASE}/en/Pokemon/Users/{quote(v)}/Offers/Singles"
        blocs.append(
            f'<section><div class="tete"><h2><a href="{boutique}" target="_blank" rel="noopener">{escape(v)}</a>'
            f'</h2><strong>{euros(valeur + frais)}</strong></div>'
            f'<p class="info">{nb} carte{"s" if nb > 1 else ""} : {euros(valeur)} · {escape(envoi)} : '
            f'{euros(frais)}</p>'
            '<table><tr><th></th><th>Carte</th><th class="n">Qté</th><th>État</th><th>Langue</th>'
            f'<th class="n">Prix unitaire</th></tr>{"".join(lignes)}</table></section>')
    avis = ('<div class="alertes"><strong>À vérifier</strong><ul>'
            + "".join(f"<li>{escape(a)}</li>" for a in alertes) + "</ul></div>") if alertes else ""
    maintenant = datetime.now()
    SORTIE.write_text(f"""<!DOCTYPE html>
<html lang="fr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Panier à acheter</title><style>{STYLE}</style></head>
<body data-cle="panier-{maintenant:%Y%m%d%H%M%S}">
<h1>Panier à acheter : {euros(total_cartes + port)}</h1>
<p>Cartes {euros(total_cartes)} + port {euros(port)}, chez {len(detail)} vendeur{"s" if len(detail) > 1 else ""}.
{f"Tu gagnes {euros(economie)} par rapport à l'offre la moins chère de chaque carte." if economie > 0.005 else ""}
Calculé le {maintenant:%d/%m/%Y à %H:%M}.</p>
<div class="barre"><span id="compte">0</span> / {num} lignes ajoutées au panier</div>
{avis}{"".join(blocs)}
<script>{SCRIPT}</script></body></html>
""", encoding="utf-8")


def choisir_cartes(filtre):
    """Liens des cartes dont le nom contient un des textes demandés."""
    textes = [x.strip().lower() for x in filtre.split(",") if x.strip()]
    return tuple(c.lien for c in lire_listings()[0] if any(x in c.nom.lower() for x in textes))


def cartes_des_listes(filtre):
    """Liens des cartes des listes désignées par leur nom ou leur numéro."""
    if not LISTES.exists():                    # une seule liste relevée, par une ancienne version
        return tuple(c.lien for c in lire_listings()[0])
    listes = json.loads(LISTES.read_text(encoding="utf-8"))
    textes = {x.strip().lower() for x in filtre.split(",") if x.strip()}
    trouvees = [x for cle, x in listes.items() if textes & {cle.lower(), x["nom"].lower()}]
    if not trouvees:
        sys.exit(f"Aucune liste nommée « {filtre} ». Listes connues : "
                 + (", ".join(x["nom"] for x in listes.values()) or "aucune"))
    return tuple(dict.fromkeys(c["lien"] for x in trouvees for c in x["cartes"] or []))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--suivi", choices=MODES, default="prudent",
                    help="; ".join(f"{k} = {v[1]}" for k, v in MODES.items()))
    ap.add_argument("--comparer", action="store_true", help="affiche le coût de chaque mode, sans créer la page")
    ap.add_argument("--cartes", metavar="NOMS", help="seulement ces cartes (morceaux de nom séparés par des virgules)")
    ap.add_argument("--listes", metavar="NOMS", help="seulement les cartes de ces listes (noms ou numéros)")
    ap.add_argument("--exclure", metavar="VENDEURS", default="", help="vendeurs à écarter, séparés par des virgules")
    ap.add_argument("--sans-nouveaux", action="store_true", help="n'achète rien aux nouveaux vendeurs")
    ap.add_argument("--ventes-nouveau", type=int, default=VENTES_NOUVEAU, metavar="N",
                    help="un vendeur est nouveau en dessous de N ventes (défaut : %(default)s)")
    ap.add_argument("--max-vendeurs", type=int, default=0, metavar="N", help="nombre maximum de vendeurs")
    ap.add_argument("--sans-ouvrir", action="store_true", help="crée la page sans l'ouvrir")
    args = ap.parse_args()
    choisies = choisir_cartes(args.cartes) if args.cartes else None
    if args.listes:
        des_listes = cartes_des_listes(args.listes)
        choisies = tuple(c for c in des_listes if choisies is None or c in choisies)
    config = Config(args.suivi, args.ventes_nouveau, args.sans_nouveaux, max(0, args.max_vendeurs),
                    tuple(args.exclure.split(",")), choisies)
    try:
        if args.comparer:
            for mode, (nom, *_) in MODES.items():
                res = calculer(replace(config, suivi=mode))
                print(f"{mode:8} {euros(res['total_cartes'] + res['port']):>10}  {len(res['detail']):2} vendeur(s)  {nom}"
                      + (f"  ({sum(res['manquants'])} carte(s) manquante(s))" if any(res["manquants"]) else ""))
            return
        res = calculer(config)
    except ValueError as e:
        sys.exit(str(e))
    total_cartes, port, detail = res["total_cartes"], res["port"], res["detail"]
    ecrire_page(res["cartes"], res["offres"], res["quantites"], total_cartes, port, detail,
                res["economie"], res["alertes"])
    print(f"{len(res['cartes'])} cartes, {len(res['offres'])} offres conformes, mode : {MODES[config.suivi][0]}")
    print(f"Cartes {euros(total_cartes)} + port {euros(port)} = {euros(total_cartes + port)}, "
          f"chez {len(detail)} vendeur(s)")
    for a in res["alertes"]:
        print("!", a)
    print(f"\nListe d'achat : {SORTIE}")
    if not args.sans_ouvrir:
        webbrowser.open(SORTIE.as_uri())


if __name__ == "__main__":
    for flux in (sys.stdout, sys.stderr):
        if hasattr(flux, "reconfigure"):
            flux.reconfigure(encoding="utf-8")
    main()
