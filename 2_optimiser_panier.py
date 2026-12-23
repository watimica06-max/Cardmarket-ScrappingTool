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
import json
import sys
import webbrowser
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import datetime
from html import escape
from pathlib import Path
from urllib.parse import quote

import numpy as np
import pandas as pd
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import csr_matrix

DOSSIER = Path(__file__).resolve().parent / "Panier"
LISTINGS = DOSSIER / "listings.csv"
FRAIS_CSV = DOSSIER / "frais_port.csv"
VENDEURS_CSV = DOSSIER / "vendeurs.csv"
LISTES = DOSSIER / "listes.json"        # écrit par le script 1
SORTIE = DOSSIER / "panier_a_acheter.html"

BASE = "https://www.cardmarket.com"
EXCLUS_TXT = DOSSIER / "vendeurs_exclus.txt"      # ton propre compte et les vendeurs à éviter, un par ligne
VENDEURS_EXCLUS = ({v.strip().lower() for v in EXCLUS_TXT.read_text(encoding="utf-8-sig").splitlines() if v.strip()}
                   if EXCLUS_TXT.exists() else set())
ETATS = ["MT", "NM", "EX", "GD", "LP", "PL", "PO"]   # du meilleur au moins bon
PRIX_FACTICE = 9_000           # au-delà, le vendeur bloque sa carte : ce n'est pas un vrai prix
PENALITE = 100_000             # coût fictif d'une carte non achetée : on l'évite toujours si possible

# Au-delà de ce montant, l'envoi suivi est obligatoire.
SEUIL_SUIVI = 25.0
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
    cartes, offres, alertes = [], [], []
    if "Suivi seul" in df.columns:
        VENDEURS_SUIVI.update(df.loc[df["Suivi seul"].str.strip().str.lower() == "oui", "Vendeur"].str.lower())
        VENTES.update(zip(df["Vendeur"].str.lower(), df["Ventes"] if "Ventes" in df.columns else ""))
    else:
        alertes.append("Relevé fait avec l'ancienne version (offres et envois suivis incomplets) : refais le script 1")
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
                  and o["Vendeur"].lower() not in VENDEURS_EXCLUS]
        if not bonnes:
            alertes.append(f"{premiere['Carte']} : aucune offre conforme")
        for o in bonnes:
            offres.append(Offre(i, o["Vendeur"], o["Etat"], o["Langue"], o["Reverse"] == "oui",
                                float(o["Prix"].replace(",", ".")), int(o["Stock"] or 1), o["Relevé le"]))
    return cartes, offres, alertes


# ---------------------------------------------------------------- frais de port

def lire_frais():
    """[(envoi, cartes max, suivi, coût emballage compris)]"""
    if not FRAIS_CSV.exists():
        FRAIS_CSV.write_text(FRAIS_DEFAUT, encoding="utf-8-sig")
        print(f"Grille des frais de port créée : {FRAIS_CSV}")
    df = pd.read_csv(FRAIS_CSV, sep=";", decimal=",", encoding="utf-8-sig")
    if list(df.columns) != FRAIS_DEFAUT.splitlines()[0].split(";"):
        sys.exit(f"{FRAIS_CSV.name} n'a pas les colonnes attendues : renomme-le, il sera recréé.")
    return [(envoi, int(cartes), str(suivi).strip().lower() == "oui",
             round(float(affranchissement) + float(emballage), 2))
            for envoi, cartes, suivi, affranchissement, emballage in df.itertuples(index=False)]


def seuil_suivi(vendeur):
    """Montant au-delà duquel ce vendeur doit envoyer en suivi."""
    v = vendeur.lower()
    return 0.0 if TOUT_SUIVI or v in VENDEURS_SUIVI else SEUIL_SUIVI_NOUVEAU if v in NOUVEAUX_VENDEURS else SEUIL_SUIVI


def tranches(frais, vendeur):
    """[(cartes max, valeur max, coût, envoi)] : sans suivi, la valeur est plafonnée."""
    return [(n, 99_999.0 if suivi else seuil_suivi(vendeur), c, envoi) for envoi, n, suivi, c in frais]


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
    suivis = {envoi for envoi, _, suivi, _ in frais if suivi}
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
                      "nb": nb, "valeur": valeur, "port": port, "envoi": envoi, "suivi": envoi in res["suivis"],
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
            suivant = min((p.prix for p in memes if p.vendeur != o.vendeur), default=None)
            lignes.append([o.carte, vendeurs.setdefault(o.vendeur, len(vendeurs)), o.etat, o.langue, o.reverse,
                           o.prix, o.stock, suivant, 1 + sum(p.prix < o.prix for p in memes), len(memes),
                           1 + sum(p.prix < o.prix for p in groupe), len(groupe),
                           signaux(o, groupe, rapports, criteres, normales, prime)])
    return {
        "cartes": [{"lien": c.lien, "nom": c.nom, "releve": dates.get(i, "")} for i, c in enumerate(cartes)],
        "vendeurs": [{"nom": v, "ventes": VENTES.get(v.lower(), ""), "nouveau": v.lower() in NOUVEAUX_VENDEURS,
                      "seuil": seuil_suivi(v)} for v in vendeurs],
        "frais": [[n, suivi, cout, envoi] for envoi, n, suivi, cout in lire_frais()], "etats": ETATS,
        "offres": lignes}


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
