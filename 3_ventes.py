# -*- coding: utf-8 -*-
"""
Mes ventes : lit tes offres sur Cardmarket, compare chacune au marché, conseille un prix et le modifie sur le site.

Ce fichier s'utilise depuis le module « Mes ventes » du cockpit. Le travail se fait en trois temps :
1. relever_stock : toutes les pages de « My Offers ». Le site s'arrête à 300 offres par recherche ; au-delà, la lecture se
   fait par tranches de prix, et le nombre d'offres lues est comparé à celui annoncé par le site.
2. relever_marche : la page de chaque carte à comparer, dans sa langue, tous pays confondus.
3. modifier_prix : la fenêtre « Edit » du site, remplie et enregistrée une offre à la fois. Avant d'enregistrer, l'offre,
   son ancien prix, son état, sa langue et sa quantité doivent être ceux attendus ; sinon rien n'est envoyé.

Données, dans le dossier Panier : ventes_stock.json (tes offres), ventes_marche.json (les prix des autres),
ventes_reglages.json (réglages, cartes exclues, prix planchers), ventes_journal.csv (chaque modification).
"""
import base64
import csv
import functools
import hashlib
import importlib.util
import json
import math
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import unquote

RACINE = Path(__file__).resolve().parent


def _charger(nom, fichier):
    spec = importlib.util.spec_from_file_location(nom, RACINE / fichier)
    module = importlib.util.module_from_spec(spec)
    sys.modules[nom] = module                  # demandé par les dataclasses
    spec.loader.exec_module(module)
    return module


scrap = _charger("ventes_scrap", "1_scrap_listings.py")
_optimiseur = None

import logos
import pays as lieux

DOSSIER = RACINE / "Panier"
STOCK, MARCHE = DOSSIER / "ventes_stock.json", DOSSIER / "ventes_marche.json"
REGLAGES, JOURNAL = DOSSIER / "ventes_reglages.json", DOSSIER / "ventes_journal.csv"
FORMAT = "%Y-%m-%d %H:%M"
PHOTOS = DOSSIER / "photos"    # photos préparées, une par offre
POIDS_PHOTO = 3_500_000        # octets ; le site refuse au-delà de 10 Mo
PAGE_STOCK = f"{scrap.BASE}/en/Pokemon/Stock/Offers/Singles"
OFFRES_PAR_PAGE = 20           # offres par page de « My Offers »
PRIX_SITE = 0.02               # prix le plus bas accepté par Cardmarket
PRIX_IMAGE = 1.0               # prix le plus bas pour une offre qui a une photo
FRAIS_H = 24                   # un marché relevé depuis moins longtemps n'est pas relu
GROS_ECART = 0.5               # en euros : en dessous, une forte variation en % ne demande pas ton avis
ECART_ISOLE = 0.2              # en euros : en dessous, un prix bas n'est pas traité comme isolé
VIEUX_H = 72                   # au-delà, un prix conseillé est à vérifier
CONFIRMATION = 15              # secondes laissées au site pour confirmer une modification
BOUGE = "le marché a bougé"
DOUTES_MAX = 2                 # modifications non confirmées d'affilée avant l'arrêt
ETATS_SITE = {"MT": "Mint", "NM": "Near Mint", "EX": "Excellent", "GD": "Good", "LP": "Light Played", "PL": "Played", "PO": "Poor"}
GRADEE = re.compile(r"\b(PCA|PSA|CGC|BGS|CCC|SGC|ACE|AFG|graded|grad[ée]e?s?)\b", re.I)
# la version d'une carte, telle que les vendeurs l'écrivent en commentaire
SANS_HOLO = re.compile(r"\b(?:non|not|no|pas|sans)[\s-]*holo\w*", re.I)
SANS_AUTRE = re.compile(r"\b(?:non|not|no|pas|sans)[\s-]*(?:rev(?:erse)?s?|stamp\w*)\b", re.I)
HOLO_BRUIT = re.compile(r"\d+\s*\+?\s*holo\w*|\bholo\w*\s+cards?\b|\bcartes?\s+holo\w*"                                       # « 200+ holo cards available »
                        r"|\b(?:rayures?|rayée?s?|griffes?|scratch\w*|traces?)\s+(?:\w+\W+){0,3}holo\w*|\bholo\w*\s+(?:scratch|bleed|wear|ray)\w*", re.I)
MOTS_VERSION = (("stamp", re.compile(r"\bstamp|\bflocon|\bsnowflake", re.I)), ("reverse", re.compile(r"\brev(?:erse)?s?\b|\br[\s.-]?holo", re.I)),
                ("holo", re.compile(r"\bholo(?:s|graphi\w*)?\b", re.I)))
EFFETS = ("normale", "holo", "stamp", "reverse")          # ce que peut être une offre cochée Reverse ; « reverse » = miroir
HOLOS = ("Holo Rare", "Ultra Rare", "Secret Rare")         # raretés dont la carte de base est déjà holo
MOTIFS = ("brade", "version", "carte", "compter")          # pourquoi l'offre d'un autre ne compte pas ; « compter » : elle compte malgré son commentaire

DEPART = {
    "rang": 1,                 # place visée : 1 = le moins cher
    "ecart": 0.01,             # combien sous le concurrent visé ; 0 = au même prix
    "meilleurs": True,         # un meilleur état moins cher est aussi un concurrent
    "pays": "",                # "" = tous les pays ; sinon, seulement le mien (« France », la valeur d'origine)
    "isole": 40,               # un prix seul, plus bas que le suivant de ce %, est ignoré ; 0 = jamais
    "seuil": 0.05,             # ne pas bouger pour moins que ça
    "sens": "",                # "baisse", "hausse" ou les deux
    "baisse_max": 50, "hausse_max": 30,        # au-delà de ce %, la modification est à vérifier
    "plancher": PRIX_SITE,     # jamais sous ce prix
    "prix_min": 0, "prix_max": 0,              # cartes à aligner, d'après leur prix actuel ; 0 = pas de limite
    "etats": [], "langues": [], "extensions": [], "raretes": [], "reverses": "",
    "gradees": False,          # aligner aussi les cartes gradées
    "exclus": {},              # {clé de l'offre: nom} : laissées de côté à la main
    "inclus": {},              # {clé de l'offre: nom} : alignées à la main, malgré les filtres ou une note
    "planchers": {},           # {clé de l'offre: prix minimum}
    "ignores": [],             # vendeurs dont le prix ne compte pas
    "versions": True,          # ne pas compter une offre dont le commentaire annonce une autre version que la mienne
    "ecartees": {},            # {clé de l'offre d'un autre: {motif, prix, nom}}
    "effets": {},              # {clé d'une offre cochée Reverse: {effet, nom}} : ce qu'elle est vraiment, tranché par moi
}


# ---------------------------------------------------------------- données

def lire_json(chemin, defaut):
    try:
        return json.loads(chemin.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return defaut
    except ValueError:
        raise ValueError(f"{chemin.name} est illisible : répare-le ou renomme-le.")


def ecrire_json(chemin, donnees):
    chemin.parent.mkdir(exist_ok=True)
    provisoire = chemin.with_suffix(".tmp")
    provisoire.write_text(json.dumps(donnees, ensure_ascii=False, indent=None if chemin == MARCHE else 1), encoding="utf-8")
    provisoire.replace(chemin)


def lire_reglages():
    return {**DEPART, **{k: v for k, v in lire_json(REGLAGES, {}).items() if k in DEPART}}


def enregistrer_reglages(recus):
    """Garde les réglages reçus de la page, chacun dans ses limites. Lève ValueError s'ils sont illisibles."""
    r = lire_reglages()
    bornes = {"rang": (1, 20), "ecart": (0, 100), "isole": (0, 95), "seuil": (0, 100), "baisse_max": (0, 100),
              "hausse_max": (0, 1000), "plancher": (PRIX_SITE, 10000), "prix_min": (0, 100000), "prix_max": (0, 100000)}
    for k, v in recus.items():
        if k in bornes:
            v = float(v)
            if not math.isfinite(v):
                raise ValueError("Réglage illisible.")
            v = min(bornes[k][1], max(bornes[k][0], v))
            r[k] = int(v) if k == "rang" else round(v, 2)
        elif k in ("meilleurs", "gradees", "versions"):
            r[k] = bool(v)
        elif k in ("etats", "langues", "extensions", "raretes", "ignores"):
            r[k] = [str(x)[:100] for x in v]
        elif k == "pays":
            r[k] = "France" if v else ""
        elif k == "sens":
            r[k] = v if v in ("baisse", "hausse") else ""
        elif k == "reverses":
            r[k] = v if v in ("sans", "seules") else ""
        elif k in ("exclus", "inclus"):
            r[k] = {str(c)[:300]: str(n)[:200] for c, n in v.items()}
        elif k == "planchers":
            r[k] = {str(c)[:300]: round(max(PRIX_SITE, float(p)), 2) for c, p in v.items() if p and math.isfinite(float(p))}
        elif k == "ecartees":
            r[k] = {str(c)[:600]: {"motif": x["motif"], "prix": round(float(x["prix"]), 2), "nom": str(x["nom"])[:200]}
                    for c, x in v.items() if x["motif"] in MOTIFS and math.isfinite(float(x["prix"]))}
        elif k == "effets":
            r[k] = {str(c)[:600]: {"effet": x["effet"], "nom": str(x["nom"])[:200]} for c, x in v.items() if x["effet"] in EFFETS}
    ecrire_json(REGLAGES, r)
    return r


def noter_modification(o, nouveau, resultat):
    """Ajoute une ligne au journal des modifications ; un fichier ouvert dans Excel n'arrête pas le travail."""
    try:
        neuf = not JOURNAL.exists()
        with JOURNAL.open("a", encoding="utf-8-sig" if neuf else "utf-8", newline="") as f:
            w = csv.writer(f, delimiter=";")
            if neuf:
                w.writerow(["Date", "Carte", "Extension", "Etat", "Langue", "Reverse", "Ancien prix", "Nouveau prix", "Résultat", "Lien"])
            w.writerow([datetime.now().strftime(FORMAT), o["nom"], o["extension"], o["etat"], o["langue"], "oui" if o["reverse"] else "non",
                        *(f"{p:.2f}".replace(".", ",") for p in (o["prix"], nouveau)), resultat, o["lien"]])
    except OSError as e:
        print(f"  ! Journal des modifications non mis à jour : {e}")


def lire_journal(combien=50):
    if not JOURNAL.exists():
        return []
    with JOURNAL.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f, delimiter=";"))[-combien:][::-1]


# ---------------------------------------------------------------- lecture de « My Offers »

def lire_mes_offres(jetons):
    """
    Mes offres dans les éléments affichés de « My Offers ». Une offre va du lien de la carte au bouton « Edit ».
    Renvoie (offres, nombre de boutons « Edit ») : les deux doivent être égaux, sinon la page est mal lue.
    """
    jetons, offres, boutons, o = scrap.sans_icones(jetons), [], 0, None
    for texte, lien, genre in jetons:
        m = re.search(r"/Products/Singles/([^/?#]+/[^/?#]+)(?:\?([^#]*))?", lien) if genre == "Hyperlink" else None
        bas = texte.lower()
        if m:
            code = re.search(r"\blanguage=(\d+)", m.group(2) or "")
            o = {"nom": re.sub(r"\s+", " ", texte), "chemin": unquote(m.group(1)), "code": int(code.group(1)) if code else 0,
                 "extension": "", "rarete": "", "etat": "", "langue": "", "reverse": False, "scan": False, "special": False,
                 "commentaire": "", "prix": None, "quantite": None}
        elif genre == "Group" and bas == "edit":
            boutons += 1
            if o and o["prix"] and o["etat"] and o["quantite"]:
                offres.append(o)
            o = None
        elif o is None:
            continue
        elif genre == "Hyperlink" and not o["extension"] and texte not in scrap.ETATS:
            o["extension"] = texte
        elif genre == "Image" and not o["etat"]:
            o["rarete"] = texte
        elif texte in scrap.ETATS and not o["langue"]:
            o["etat"] = texte
        elif texte.startswith("<img"):
            o["scan"] = o["scan"] or "scan" in bas
        elif genre == "Group" and o["prix"] is None and o["etat"]:
            if "reverse holo" in bas:
                o["reverse"] = True
            elif re.fullmatch(r"(first|1st) edition\??|signed\??|altered\??|playset|foil", bas):
                o["special"] = True
            elif not o["langue"]:
                o["langue"] = scrap.LANGUES.get(bas, (texte, 0))[0]
            else:
                o["commentaire"] = o["commentaire"] or texte       # fenêtre étroite : une bulle remplace le texte
        elif o["prix"] is None and re.fullmatch(r"\d[\d.\s]*,\d\d\s*€", texte):
            o["prix"] = scrap.prix_en_nombre(texte)
        elif o["prix"] is not None and o["quantite"] is None and re.fullmatch(r"\d+", texte):
            o["quantite"] = int(texte)
        elif o["langue"] and o["prix"] is None and genre == "Text":
            o["commentaire"] = texte
    return offres, boutons


def compte_annonce(jetons):
    """(nombre d'offres annoncé, « et plus » ?, nombre de pages) d'une page de « My Offers »."""
    textes = [t for t, *_ in scrap.sans_icones(jetons)]
    i = next((i for i, t in enumerate(textes) if t == "Hits"), 0)
    m = re.fullmatch(r"([\d.,\s]+)(\+?)", textes[i - 1]) if i else None
    pages = next((p for p in (re.fullmatch(r"Page \d+ of (\d+)\+?", t) for t in textes) if p), None)
    return (int(re.sub(r"\D", "", m.group(1))) if m else None, bool(m and m.group(2)), int(pages.group(1)) if pages else 1)


def mon_nom(jetons):
    return next((m.group(1) for m in (re.search(r"Articles From (\S+)$", t) for t, *_ in jetons) if m), "")


def decorer(offres):
    """Complète des offres lues : adresse, clé (la même tant que l'offre n'est pas refaite), numéro, gradée ou non."""
    for n, o in enumerate(offres):
        o.update(n=n, gradee=bool(GRADEE.search(o["commentaire"])), marche=f"{o['chemin']}|{o['code']}",
                 lien=f"{scrap.BASE}/en/Pokemon/Products/Singles/{o['chemin']}" + (f"?language={o['code']}" if o["code"] else ""))
        o["cle"] = "|".join([o["chemin"], o["langue"], o["etat"], *(k for k in ("reverse", "gradee", "special") if o[k])])
    return offres


@dataclass(eq=False)
class Page:
    """Une page à ouvrir. chemin : ce que son adresse doit contenir."""
    nom: str
    chemin: str
    url: str
    objet: object = None


def page_stock(tranche, numero):
    bas, haut = tranche
    filtres = [f"minPrice={bas / 100:.2f}"] if bas else []
    filtres += [f"maxPrice={haut / 100:.2f}"] if haut else []
    adresse = PAGE_STOCK + ("?" + "&".join([*filtres, f"site={numero}"]) if filtres or numero > 1 else "")
    nom = "Mes offres" + (f" de {bas / 100:.2f} €" if bas else "") + (f" jusqu'à {haut / 100:.2f} €" if haut else "") + f", page {numero}"
    return Page(nom, adresse.split(".com")[1], adresse, (tranche, numero))


def couper(tranche):
    """Coupe une tranche de prix (en centimes, 0 = sans limite) en deux, ou None si c'est impossible."""
    bas, haut = tranche
    milieu = int(math.sqrt(max(bas, 1) * haut)) if haut else max(bas * 4, 100)
    if haut and (milieu >= haut or milieu < bas):
        milieu = haut - 1
    return None if haut and haut <= max(bas, 2) else ((bas, milieu), (milieu + 1, haut))


# ---------------------------------------------------------------- passage d'une page à l'autre

visiter = scrap.visiter


def lire_ici(automate, page, pause):
    """La page affichée, session ouverte ; attend qu'elle soit là."""
    while True:
        fiche = automate.lire()
        if fiche and page.chemin in unquote(fiche[0]) and not scrap.deconnecte(fiche[2]):
            return fiche
        automate._signaler_absence()
        pause()


# ---------------------------------------------------------------- relevé de mes offres

def relever_stock(automate, relais, pause):
    """Lit toutes mes offres et les enregistre. Renvoie vrai si le compte y est."""
    pages, lues, nom, manques = [page_stock((0, 0), 1)], [], [""], []
    tranches = {}                              # {tranche: [offres annoncées, offres lues]}
    faites = [0]

    def faire(p, attendre):
        tranche, numero = p.objet
        print(f"[{faites[0] + 1}/{faites[0] + len(pages)}] {p.nom}")
        if not attendre:
            manques.append(f"{p.nom} illisible")
            return
        vues, depuis, debut = None, time.monotonic(), time.monotonic()
        while True:                            # attend que la page ne bouge plus
            fiche = lire_ici(automate, p, attendre)
            offres, boutons = lire_mes_offres(fiche[2])
            annonce, plus, combien = compte_annonce(fiche[2])
            if (len(offres), boutons, annonce) != vues:
                vues, depuis = (len(offres), boutons, annonce), time.monotonic()
            pleine = boutons and (boutons == OFFRES_PAR_PAGE or numero == combien)
            if time.monotonic() - depuis > (0.6 if pleine and annonce else 4):
                break
            if time.monotonic() - debut > 40:
                break
            attendre()
        faites[0] += 1
        nom[0] = nom[0] or mon_nom(fiche[2])
        hors = [o for o in offres if round(o["prix"] * 100) < tranche[0] or tranche[1] and round(o["prix"] * 100) > tranche[1]]
        if hors:                               # chaque tranche rendrait les mêmes offres : on lit ce que le site montre sans filtre
            if "sans filtre" not in tranches:
                manques.append("le site n'applique pas mon filtre de prix : seules ses premières offres sont lues")
                lues.clear()
                tranches.clear()
                tranches["sans filtre"] = None
                pages[1:] = [page_stock((0, 0), n) for n in range(1, max(combien, 1) + 1)]
            return
        if "sans filtre" in tranches:
            tranches.setdefault(tranche, [annonce or 0, 0, 0])
        elif numero == 1:
            if plus:
                moities = couper(tranche)
                if moities:
                    print(f"  Plus de {annonce} offres : je les lis par tranches de prix.")
                    pages[1:1] = [page_stock(m, 1) for m in moities]
                    return
                manques.append(f"plus de {annonce} offres entre {tranche[0] / 100:.2f} et {tranche[1] / 100:.2f} €")
            tranches[tranche] = [annonce or 0, 0, 0]
            pages[1:1] = [page_stock(tranche, n) for n in range(2, combien + 1)]
        if len(offres) != boutons:
            manques.append(f"{p.nom} : {boutons - len(offres)} offre(s) mal lue(s)")
        tranches[tranche][1] += len(offres)
        tranches[tranche][2] += sum(o["quantite"] for o in offres)
        lues.extend(offres)
        print(f"  {len(offres)} offres")

    visiter(pages, faire, automate, relais, pause, "La lecture de tes offres")
    for annonce, n, exemplaires in filter(None, tranches.values()):
        if annonce not in (n, exemplaires):
            manques.append(f"{n} offres lues sur {annonce} annoncées")
    if not lues:
        print("! Aucune offre lue : je garde le relevé précédent.")
        return False
    ecrire_json(STOCK, {"date": datetime.now().strftime(FORMAT), "compte": nom[0], "manques": list(dict.fromkeys(manques)), "offres": decorer(lues)})
    print(f"{len(lues)} offres en vente, pour {sum(o['prix'] * o['quantite'] for o in lues):.2f} €.")
    for m in dict.fromkeys(manques):
        print(f"! {m}")
    return not manques


# ---------------------------------------------------------------- marché

def dans_le_choix(o, r):
    """"" si cette offre est à aligner avec ces réglages, sinon la raison."""
    if o["cle"] in r["exclus"]:
        return "laissée de côté par toi"
    if o["cle"] in r["inclus"]:
        return ""
    if o["gradee"] and not r["gradees"]:
        return "gradée"
    if o["prix"] < r["prix_min"] or r["prix_max"] and o["prix"] > r["prix_max"]:
        return "hors des prix choisis"
    for champ, cle in (("etats", "etat"), ("langues", "langue"), ("extensions", "extension"), ("raretes", "rarete")):
        if r[champ] and o[cle] not in r[champ]:
            return "hors des filtres"
    if r["reverses"] and o["reverse"] != (r["reverses"] == "seules"):
        return "hors des filtres"
    return ""


@functools.lru_cache(None)
def defauts(commentaire):
    global _optimiseur
    _optimiseur = _optimiseur or _charger("ventes_optimiseur", "2_optimiser_panier.py")
    return _optimiseur.defauts(commentaire)


def version(o):
    """Ce que le commentaire dit de la version : {"holo"}, {"non holo"}, {"reverse"}, {"stamp"}, ou rien."""
    return _version(o["commentaire"])


@functools.lru_cache(None)
def _version(commentaire):
    texte = SANS_AUTRE.sub(" ", HOLO_BRUIT.sub(" ", commentaire))
    sans, texte = SANS_HOLO.search(texte), SANS_HOLO.sub(" ", texte)
    dits = {nom for nom, mots in MOTS_VERSION if mots.search(texte)}
    return dits - {"holo"} if dits & {"stamp", "reverse"} else {"non holo"} if sans else dits


def autre_version(o, x):
    """
    "oui" si l'offre x annonce une autre version que la mienne, "peut-être" si on ne peut pas trancher, sinon "".
    La case Reverse du site mélange les Reverse classiques, les holo et les cartes « stamp » : seul le commentaire les distingue.
    """
    mienne, autre = version(o), version(x)
    if o["extension"].startswith("EX "):       # dans les séries EX, la Reverse porte le logo de l'extension : c'est aussi la « stamp »
        mienne, autre = ({"reverse"} if v & {"stamp", "reverse"} else v for v in (mienne, autre))
    if not autre or mienne & autre:
        return ""
    holo = o["rarete"] == "Holo Rare"
    if not o["reverse"]:
        if autre & {"stamp", "reverse"}:       # case Reverse oubliée
            return "oui"
        return "oui" if mienne == {"non holo"} or autre == {"non holo"} and (mienne or holo) else ""
    if mienne:
        return "oui"
    if autre == {"holo"}:                      # la case Reverse cochée pour une holo ordinaire, ou une vraie variante holo
        return "oui" if holo else "peut-être"
    return "oui" if autre == {"non holo"} and holo else ""


def litige(offres):
    """Un commentaire parle de « holo », « stamp » ou « flocon » et des offres sont cochées Reverse : la case ne suffit plus à dire ce qu'elles sont."""
    return any(x["reverse"] for x in offres) and any(version(x) & {"holo", "non holo", "stamp"} for x in offres if not x["moi"])


def base_holo(o, offres):
    """La carte normale est-elle holo ? D'après sa rareté, sauf si plusieurs vendeurs écrivent « non holo » (Blaziken EM 1 : non holo, holo et stamp)."""
    return o["rarete"] in HOLOS and sum(version(x) == {"non holo"} for x in offres if not x["moi"] and not x["reverse"]) < 2


def effet(o, x, offres):
    """
    Ce qu'est l'offre x de ma carte o : (un des EFFETS, vrai si c'est à trancher). Non cochée Reverse, c'est la carte normale.
    Cochée, c'est ce que dit le commentaire ; sans précision, la Reverse de sa série : stamp en série EX, sinon miroir.
    """
    if not x["reverse"]:
        return "normale", False
    dits = version(x)
    if dits == {"holo"}:
        return "normale" if base_holo(o, offres) else "holo", True
    sienne = "stamp" if o["extension"].startswith("EX ") or "stamp" in dits else "reverse"
    return sienne, not dits & {"stamp", "reverse"}


def cle_mienne(o):
    return "moi|" + o["cle"]


def mon_effet(o, offres, r):
    """(ce qu'est ma carte, vrai si c'est à trancher)"""
    choisi = r["effets"].get(cle_mienne(o)) if o["reverse"] else None
    return (choisi["effet"], False) if choisi else effet(o, o, offres)


def cle_offre(marche, x):
    """Désigne l'offre d'un autre vendeur. Le commentaire en fait partie : s'il change, l'offre compte de nouveau."""
    return "|".join([marche, x["vendeur"], x["etat"], "reverse" if x["reverse"] else "", x["commentaire"]])[:600]


def trier(o, offres, r, compte):
    """
    [(offre d'un autre, pourquoi elle ne compte pas ou "")] pour la même carte, tous états confondus, triées par prix.
    Carte en litige : les offres cochées Reverse y sont aussi si ce qu'elles sont est à trancher (motif « case ») ou tranché.
    """
    ignores, chez_moi, tri = {v.lower() for v in r["ignores"]} | {compte.lower()}, r["pays"] and lieux.lire()["pays"], []
    dispute = r["versions"] and litige(offres)
    mienne = mon_effet(o, offres, r)[0] if dispute else ""
    comme = {**o, "reverse": o["reverse"] and mienne != "normale"}
    for x in offres:
        meme_case = x["reverse"] == o["reverse"]
        if (x["moi"] or x["vendeur"].lower() in ignores or not (meme_case or dispute) or x["langue"] not in (o["langue"], "?")
                or x["etat"] not in scrap.ETATS or bool(GRADEE.search(x["commentaire"])) != o["gradee"]
                or r["pays"] and x["pays"] != chez_moi):
            continue
        cle = cle_offre(o["marche"], x)
        choix = r["ecartees"].get(cle, {})
        motif = choix.get("motif", "")
        if motif == "brade" and x["prix"] > choix["prix"] + 0.004:
            motif = ""                         # il a remonté son prix : l'offre compte de nouveau
        if dispute:
            tranche = r["effets"].get(cle) if x["reverse"] else None
            sien, doute = (tranche["effet"], False) if tranche else effet(o, x, offres)
            if sien != mienne and not doute and not tranche:
                continue
            motif = motif or ("" if sien == mienne else "version" if tranche else "case")
        if not motif and r["versions"] and not (dispute and x["reverse"]) and autre_version(comme, x) == "oui":
            motif = "commentaire"
        if not motif and x["special"] and not o["special"]:
            motif = "special"                  # une GD altérée se vend moins cher qu'une LP : ce n'est pas le prix d'une GD
        tri.append((x, "" if motif == "compter" else motif or ("defaut" if defauts(x["commentaire"]) else "")))
    return sorted(tri, key=lambda t: t[0]["prix"])


def rivaux(o, comparees, r):
    """Le meilleur prix de chaque vendeur pour le même état, ou un meilleur état."""
    mien, vus = scrap.ETATS.index(o["etat"]), {}
    for x in comparees:
        rang = scrap.ETATS.index(x["etat"])
        if rang == mien or rang < mien and r["meilleurs"]:
            vus.setdefault(x["vendeur"].lower(), x)
    return list(vus.values())


def est_frais(marche, cle, heures=FRAIS_H):
    try:
        return datetime.now() - datetime.strptime(marche[cle]["date"], FORMAT) < timedelta(hours=heures)
    except (KeyError, ValueError):
        return False


def en_offre(x):
    return {"vendeur": x["Vendeur"], "pays": x["Pays"], "etat": x["Etat"], "langue": x["Langue"], "reverse": x["Reverse"] == "oui",
            "prix": scrap.prix_en_nombre(x["Prix"]), "stock": int(x["Stock"] or 1), "commentaire": x["Commentaire"],
            "special": x["Special"], "moi": x["Moi"]}


def a_comparer(stock, r, marche, tout):
    """{clé du marché: mes offres à aligner} dont les prix sont à relire."""
    cartes = {}
    for o in stock["offres"]:
        if not dans_le_choix(o, r) and (tout or not est_frais(marche, o["marche"])):
            cartes.setdefault(o["marche"], []).append(o)
    return cartes


def relever_marche(automate, relais, pause, tout):
    """Relève les prix des autres pour mes offres à aligner. Renvoie vrai si tout est lu."""
    stock, r, marche = lire_json(STOCK, None), lire_reglages(), lire_json(MARCHE, {})
    if not stock:
        raise ValueError("Lis d'abord tes offres.")
    cartes = a_comparer(stock, r, marche, tout)
    if not cartes:
        print(f"Tous les prix ont moins de {FRAIS_H} h : rien à relever.")
        return True
    pages = [Page(l[0]["nom"], l[0]["chemin"], l[0]["lien"], l) for l in cartes.values()]
    nombre, ratees, faites = len(pages), [], [0]

    def faire(p, attendre):
        print(f"[{faites[0] + 1}/{nombre}] {p.nom}")

        def assez(lignes, prix):               # on connaît le bas du marché de chacune de mes offres : inutile d'aller plus loin
            offres = [en_offre(x) for x in lignes]
            return all(len(rivaux(o, [x for x, motif in trier(o, offres, r, stock["compte"]) if not motif], r)) >= r["rang"] + 4 for o in p.objet)
        lu = attendre and automate.derouler(scrap.Souhait(p.nom, p.chemin, 1, set(), "", "Any", 0), None, attendre, assez)
        faites[0] += 1
        if not lu or not scrap.lecture_saine(*lu[:2]):
            print("  ! Offres illisibles.")
            ratees.append(p.nom)
            return
        marche[p.objet[0]["marche"]] = {"date": datetime.now().strftime(FORMAT), "complet": bool(lu[2]), "offres": [en_offre(x) for x in lu[0]]}
        ecrire_json(MARCHE, marche)
        print(f"  {len(lu[0])} offres")

    visiter(pages, faire, automate, relais, pause, "La lecture du marché")
    if ratees:
        print(f"! {len(ratees)} carte(s) illisible(s) : {', '.join(ratees[:10])}")
    return not ratees


# ---------------------------------------------------------------- prix conseillé

def conseiller(o, m, r, compte):
    """Le prix conseillé pour mon offre. Signée, altérée ou 1re édition : toujours à vérifier, car son prix se juge à part."""
    c = conseil(o, m, r, compte)
    if m and r["versions"] and litige(m["offres"]):
        mien, doute = mon_effet(o, m["offres"], r)
        restent = changent = 0
        for a in c["autres"]:                  # celles dont la réponse change le conseil sont montrées en premier
            if a["doute"] and not a["confirmee"]:
                contraire = mien if a["effet"] != mien else "normale" if mien != "normale" else "stamp"
                autre = conseil(o, m, {**r, "effets": {**r["effets"], a["cle"]: {"effet": contraire}}}, compte)
                a["compte"] = autre["avis"] != c["avis"] or abs((autre["cible"] or 0) - (c["cible"] or 0)) >= max(0.01, r["seuil"]) - 0.001
                restent, changent = restent + 1, changent + a["compte"]
        c = {**c, "litige": {"base_holo": base_holo(o, m["offres"]), "effet": mien, "doute": doute, "cle": cle_mienne(o), "confirmee": cle_mienne(o) in r["effets"]}}
        if restent:
            c = {**c, "avis": "verifier", "raisons": [f"offres Reverse à trancher : {restent}, dont {changent} qui changent le prix", *c["raisons"]]}
        if doute:
            c = {**c, "avis": "verifier", "raisons": ["dis d'abord quelle version est la tienne", *c["raisons"]]}
    refuse = (m or {}).get("refuses", {}).get(o["cle"])
    if refuse is not None and c["avis"] in ("baisser", "monter", "verifier") and c["cible"]:
        c = {**c, "avis": "verifier", "raisons": [f"le marché a bougé : {refuse:.2f} € n'était plus le bon prix au moment de le changer", *c["raisons"]]}
    if not o["special"] or c["avis"] == "inconnu":
        return c
    return {**c, "avis": "verifier", "raisons": ["signée, altérée ou 1re édition : prix à juger toi-même", *c["raisons"]]}


def conseil(o, m, r, compte):
    """
    Le prix conseillé pour mon offre o, d'après le marché m de sa carte. Renvoie {avis, cible, raisons, place, rivaux}.
    avis : baisser, monter, ok, verifier (à décider toi-même), seul (personne à qui se comparer), inconnu (marché pas lu).
    """
    if not m:
        return {"avis": "inconnu", "cible": None, "raisons": [], "place": None, "rivaux": []}
    cents = lambda x: round(x * 100)           # noqa: E731
    triees = trier(o, m["offres"], r, compte)
    comparees = [x for x, motif in triees if not motif]
    liste, raisons, doutes = rivaux(o, comparees, r), [], []
    mien = cents(o["prix"])
    resultat = {"place": 1 + sum(cents(x["prix"]) < mien for x in liste), "date": m["date"],
                "rivaux": [[x["etat"], x["prix"], x["vendeur"], x["pays"]] for x in liste[:6]],
                "dessous": [[x["etat"], x["prix"]] for x in comparees if scrap.ETATS.index(x["etat"]) > scrap.ETATS.index(o["etat"])][:3]}
    rang = scrap.ETATS.index(o["etat"])
    dispute = r["versions"] and litige(m["offres"])
    def version_de(x, cle):
        """Ce que la page montre de l'offre x : ce qu'elle est, si c'est à trancher, si je l'ai déjà fait."""
        if not dispute or not x["reverse"]:
            return {"effet": "", "doute": False, "confirmee": False}
        suppose, doute = effet(o, x, m["offres"])
        return {"effet": r["effets"][cle]["effet"] if cle in r["effets"] else suppose, "doute": doute, "confirmee": cle in r["effets"]}
    resultat["autres"] = [{"cle": (cle := cle_offre(o["marche"], x)), "motif": motif, "choisi": cle in r["ecartees"], **version_de(x, cle),
                           **{k: x[k] for k in ("etat", "prix", "vendeur", "pays", "commentaire", "reverse")}}
                          for x, motif in triees if scrap.ETATS.index(x["etat"]) <= rang and (r["meilleurs"] or x["etat"] == o["etat"])][:30]
    if not liste:
        return {**resultat, "avis": "seul", "cible": None, "raisons": ["personne d'autre dans cet état ou mieux"]}
    def viser(parmi):
        """(concurrent visé, prix en centimes) : celui à la place voulue, ou le dernier s'ils sont moins nombreux."""
        x = parmi[min(r["rang"], len(parmi)) - 1]
        return x, cents(x["prix"]) - cents(r["ecart"])
    isole = lambda a, b: r["isole"] and b["prix"] - a["prix"] >= ECART_ISOLE and a["prix"] < (1 - r["isole"] / 100) * b["prix"]  # noqa: E731
    def decroche(l):
        """Le premier prix est très en dessous du suivant, ou nettement sous lui et très en dessous du prix habituel (le milieu des trois suivants)."""
        a, b = l[0], l[1]
        return isole(a, b) or (len(l) >= 4 and b["prix"] - a["prix"] >= ECART_ISOLE and a["prix"] < (1 - r["isole"] / 200) * b["prix"] and isole(a, l[2]))
    utiles = list(liste)
    vise, cible = viser(utiles)
    # un prix seul très en dessous des autres sera vite vendu : descendre à son niveau ferait perdre de l'argent
    while cible < mien and len(utiles) >= 3 and len(liste) - len(utiles) < 2 and utiles[0]["stock"] < 3 and decroche(utiles) and cle_offre(o["marche"], utiles[0]) not in r["ecartees"]:
        next(a for a in resultat["autres"] + [{}] if not a or a["cle"] == cle_offre(o["marche"], utiles[0]) and a["prix"] == utiles[0]["prix"])["motif"] = "isole"
        raisons.append(f"prix isolé ignoré : {utiles[0]['etat']} à {utiles[0]['prix']:.2f} €")
        utiles.pop(0)
        vise, cible = viser(utiles)
        if cible >= mien:                      # sans lui, je suis déjà bien placé : ce n'est pas une raison de monter
            return {**resultat, "avis": "ok", "cible": None, "raisons": raisons}
    if cible < mien and len(utiles) == 2 and isole(*utiles):
        doutes.append("le moins cher est très en dessous du suivant")
    if r["versions"] and autre_version(o, vise) == "peut-être" and not r["ecartees"].get(cle_offre(o["marche"], vise)):
        doutes.append("le concurrent visé annonce une holo : peut-être une autre version")
    # la case Reverse est souvent cochée au hasard : si plusieurs « Reverse » aussi belles sont moins chères, monter au-dessus d'elles ferait rater la vente
    if cible > mien and not o["reverse"]:
        autres = trier(o, [{**x, "reverse": False} for x in m["offres"] if x["reverse"] and cle_offre(o["marche"], x) not in r["effets"]], r, compte)
        autres = [x for x in rivaux(o, [x for x, motif in autres if not motif], r) if cents(x["prix"]) < cible]
        if len(autres) >= 2:
            vise = autres[0]
            cible = max(mien, cents(vise["prix"]) - cents(r["ecart"]))
            raisons.append(f"{len(autres)} offres cochées Reverse sont moins chères, dès {vise['prix']:.2f} €")
    if vise["etat"] != o["etat"]:
        raisons.append(f"une {vise['etat']} est à {vise['prix']:.2f} €")
    # aucune offre aussi bon marché dans mon état ni juste au-dessus : le prix d'une carte bien plus belle n'est pas le mien, sauf si une moins belle se vend déjà plus cher
    pires = resultat["dessous"]
    if cible > mien and all(rang - scrap.ETATS.index(x["etat"]) >= 2 for x in [*utiles, vise] if x["prix"] <= vise["prix"]) and not (pires and cents(pires[0][1]) > mien):
        return {**resultat, "avis": "ok", "cible": None, "raisons": [*raisons, "trop belle pour servir de comparaison"]}
    planchers = [cents(r["plancher"]), cents(r["planchers"].get(o["cle"], 0)), cents(PRIX_IMAGE) if o["scan"] else 0]
    if cible < max(planchers):
        cible = max(planchers)
        raisons.append(f"ton prix minimum : {cible / 100:.2f} €" if cible == planchers[1] else "prix plancher" if cible != cents(PRIX_IMAGE) or not o["scan"] else "1 € minimum avec une photo")
    ecart = cible - mien
    if abs(ecart) < max(1, cents(r["seuil"])) or r["sens"] == ("hausse" if ecart < 0 else "baisse"):
        return {**resultat, "avis": "ok", "cible": None, "raisons": raisons}
    pct = abs(ecart) / mien * 100
    gros = abs(ecart) >= cents(GROS_ECART)
    if gros and ecart < 0 and pct > r["baisse_max"]:
        doutes.append(f"baisse de {pct:.0f} %")
    if gros and ecart > 0 and pct > r["hausse_max"]:
        doutes.append(f"hausse de {pct:.0f} %")
    if gros and ecart > 0 and len(utiles) < 2:
        doutes.append("un seul vendeur pour comparer")
    dessous = resultat["dessous"]
    if ecart < 0 and dessous and not o["special"] and cents(dessous[0][1]) - cible >= max(cents(ECART_ISOLE), cents(r["seuil"])):
        doutes.append(f"une {dessous[0][0]} se vend plus cher ({dessous[0][1]:.2f} €)")
    if ecart < 0 and "stamp" in version(o) and not version(vise) and not o["extension"].startswith("EX ") and not r["ecartees"].get(cle_offre(o["marche"], vise)):
        doutes.append("le concurrent visé ne dit pas si sa carte est une stamp")
    if not m["complet"] and len(liste) < r["rang"] + 2:
        doutes.append("marché lu en partie")
    if not est_frais({0: m}, 0, VIEUX_H):
        doutes.append("prix relevés il y a plus de 3 jours")
    return {**resultat, "avis": "verifier" if doutes else "baisser" if ecart < 0 else "monter", "cible": cible / 100, "raisons": doutes + raisons}


def tableau():
    """Tout ce qu'affiche le module : mes offres, leur position, le prix conseillé, les réglages et le journal."""
    stock, r, marche = lire_json(STOCK, {}), lire_reglages(), lire_json(MARCHE, {})
    offres = []
    for o in stock.get("offres", []):
        hors = dans_le_choix(o, r)
        offres.append({**o, "hors": hors, **({"avis": "hors", "cible": None, "raisons": [hors], "place": None, "rivaux": []} if hors
                                             else conseiller(o, marche.get(o["marche"]), r, stock["compte"])),
                       "plancher": r["planchers"].get(o["cle"]), "photo": photo_prete(o)})
    journal = lire_journal()
    return {"date": stock.get("date", ""), "manques": stock.get("manques", []), "offres": offres, "reglages": r, "depart": DEPART,
            "a_relever": len(a_comparer(stock, r, marche, False)) if stock else 0,
            "a_relire": len(a_comparer(stock, r, marche, True)) if stock else 0,
            "journal": journal, "eprouve": any(x["Résultat"] == "modifié" for x in lire_journal(100000))}


# ---------------------------------------------------------------- photos

def fichier_photo(o):
    """Le fichier de la photo préparée pour cette offre. Le commentaire distingue deux exemplaires de la même carte."""
    nom = re.sub(r"[^A-Za-z0-9]+", "-", o["chemin"].split("/")[-1]).strip("-")
    return PHOTOS / f"{nom}_{o['etat']}_{hashlib.sha1((o['cle'] + '|' + o['commentaire']).encode()).hexdigest()[:8]}.jpg"


def photo_prete(o):
    """{nom, chemin, date} de la photo préparée, ou None."""
    f = fichier_photo(o)
    try:
        return {"nom": f.name, "chemin": str(f), "date": f.stat().st_mtime_ns}
    except OSError:
        return None


def mon_offre(stock, n, date):
    if not stock or stock["date"] != date:
        raise ValueError("Tes offres ont été relues entre-temps : recharge la page.")
    o = next((o for o in stock["offres"] if o["n"] == n), None)
    if not o:
        raise ValueError("Une offre a changé : recharge la page.")
    return o


def preparer_photo(n, date, image):
    """Range la photo (JPG, en base64) préparée par la page, prête à être choisie sur Cardmarket. Renvoie sa description."""
    o, brut = mon_offre(lire_json(STOCK, {}), n, date), base64.b64decode(image, validate=True)
    if not brut.startswith(b"\xff\xd8\xff") or len(brut) > POIDS_PHOTO:
        raise ValueError("Photo refusée : il faut une image JPG de moins de 3,5 Mo.")
    PHOTOS.mkdir(parents=True, exist_ok=True)
    fichier_photo(o).write_bytes(brut)
    return photo_prete(o)


def noter_photo(n, date):
    """La photo est sur le site : l'offre quitte la liste, sans attendre la prochaine lecture de mes offres, qui le confirmera."""
    stock = lire_json(STOCK, {})
    mon_offre(stock, n, date)["scan"] = True
    ecrire_json(STOCK, stock)


# ---------------------------------------------------------------- modification sur le site

@dataclass
class Changement:
    offre: dict
    nouveau: float
    conseille: bool = False     # le prix conseillé, pas un prix tapé à la main : à revérifier devant la page


def verifier_changements(demandes, date):
    """[Changement] à partir de [{n, ancien, nouveau}] reçus de la page. Lève ValueError au moindre désaccord."""
    stock, changements = lire_json(STOCK, {}), []
    if not stock or stock["date"] != date:
        raise ValueError("Tes offres ont été relues entre-temps : recharge la page.")
    par_n, marche, reglages = {o["n"]: o for o in stock["offres"]}, lire_json(MARCHE, {}), lire_reglages()
    for d in demandes:
        o, nouveau = par_n.get(d["n"]), round(float(d["nouveau"]), 2)
        if not o or abs(o["prix"] - float(d["ancien"])) > 0.004:
            raise ValueError("Une offre a changé : recharge la page.")
        mini = PRIX_IMAGE if o["scan"] else PRIX_SITE
        if not math.isfinite(nouveau) or not mini <= nouveau <= 50000:
            raise ValueError(f"Prix refusé pour {o['nom']} : {mini:.2f} € minimum" + (" avec une photo." if o["scan"] else "."))
        if abs(nouveau - o["prix"]) > 0.004:
            cible = conseiller(o, marche.get(o["marche"]), reglages, stock["compte"])["cible"]
            changements.append(Changement(o, nouveau, cible is not None and abs(cible - nouveau) < 0.005))
    if len({c.offre["n"] for c in changements}) != len(changements):
        raise ValueError("La même offre est demandée deux fois.")
    return changements


def mes_lignes(jetons):
    """[(numéro du bouton « Edit », ma ligne)] sur la page d'une carte."""
    tout, lignes, numero, debut = scrap.Souhait("", "", 1, set(), "", "Any", 0), [], 0, None
    for i, (texte, _, genre) in enumerate(jetons):
        if re.match(r"item location\s*:", texte, re.I):
            debut = i
        elif genre == "Group" and texte.strip() == "Edit":
            numero += 1
            if debut is not None:
                lues = scrap.analyser_jetons(jetons[debut:i + 1], tout, True)[0]
                if len(lues) == 1:
                    lignes.append((numero, en_offre(lues[0])))
            debut = None
    return lignes


def semblables(jetons, o, prix):
    """Numéros des boutons « Edit » de mes offres identiques à o, à ce prix."""
    return [n for n, x in mes_lignes(jetons) if x["etat"] == o["etat"] and x["langue"] == o["langue"] and x["reverse"] == o["reverse"]
            and x["stock"] == o["quantite"] and x["commentaire"] == scrap.propre(o["commentaire"]) and x["special"] == o["special"] and abs(x["prix"] - prix) < 0.005]


def marche_affiche(automate, page, fiche, offres, r, compte, pause):
    """
    Le marché de cette carte d'après les offres déjà à l'écran, sans jamais cliquer sur « afficher plus » ; None si elles ne
    suffisent pas à connaître le bas du marché pour chacune de mes offres.
    """
    souhait, avant = scrap.Souhait(page.nom, page.chemin, 1, set(), "", "Any", 0), None
    for _ in range(6):                         # deux lectures pareilles : la page a fini de s'afficher
        lignes, ecartees, _ = scrap.analyser_jetons(fiche[2], souhait, True)
        lues = [en_offre(x) for x in lignes]
        if lues and lues == avant:
            break
        avant = lues
        pause()
        fiche = lire_ici(automate, page, pause)
    else:
        return None
    if not scrap.lecture_saine(lignes, ecartees):
        return None
    if fiche[1] and not all(len(rivaux(o, [x for x, motif in trier(o, lues, r, compte) if not motif], r)) >= r["rang"] + 4 for o in offres):
        return None
    return {"date": datetime.now().strftime(FORMAT), "complet": True, "offres": lues}


def changer(automate, page, c, pause, controler=None):
    """
    Modifie le prix d'une offre sur la page de sa carte, déjà affichée. Renvoie "modifié", ou ce qui l'a empêché.
    controler(fiche) : dernier avis avant d'ouvrir la modification ; "" pour continuer.
    """
    o, fin = c.offre, time.monotonic() + 8
    time.sleep(scrap.PAGE_PRETE)               # les scripts du site se chargent
    while True:
        fiche = lire_ici(automate, page, pause)
        jetons = fiche[2]
        avant, deja = semblables(jetons, o, o["prix"]), semblables(jetons, o, c.nouveau)
        if avant or time.monotonic() > fin:
            break
        pause()
    if not avant:
        return "modifié" if deja else "offre introuvable à ce prix : vendue, ou modifiée depuis le relevé"
    empeche = controler(fiche) if controler else ""
    if empeche:
        return empeche
    hwnd, sys_ = automate.page[0], automate.sys
    if not sys_.ouvrir_modification(hwnd, avant[0], o["prix"]):
        return "le bouton « Edit » n'a pas répondu"

    def bon(f, prix):
        """Le formulaire est-il bien celui de cette offre, avec ce prix dans le champ ?"""
        return isinstance(f, dict) and f["etat"] == ETATS_SITE[o["etat"]] and scrap.LANGUES.get(f["langue"].lower(), (f["langue"],))[0] == o["langue"] \
            and scrap.propre(f["commentaire"]) == scrap.propre(o["commentaire"]) and f["quantite"] == str(o["quantite"]) \
            and re.fullmatch(r"\d*[.,]?\d*", f["prix"]) and abs(float(f["prix"].replace(",", ".") or 0) - prix) < 0.005
    fin, f = time.monotonic() + 12, None
    while not isinstance(f, dict):
        f = sys_.formulaire(hwnd)
        if time.monotonic() > fin:
            return "la fenêtre de modification ne ressemble pas à celle que je connais" if f == "inconnu" else "la fenêtre de modification ne s'ouvre pas"
        pause()
    if not bon(f, o["prix"]):
        if f["quantite"] != str(o["quantite"]):
            return f"{o['quantite']} exemplaires, mais le site n'en propose que {f['quantite']} : à modifier à la main"
        return "la fenêtre de modification montre une autre offre"
    f, fin = sys_.formulaire(hwnd, c.nouveau), time.monotonic() + 4
    while not bon(f, c.nouveau):               # le navigateur met un instant à montrer la nouvelle valeur
        if time.monotonic() > fin:
            return "le nouveau prix n'est pas passé dans le formulaire"
        pause()
        f = sys_.formulaire(hwnd)
    if sys_.valider_formulaire(hwnd, c.nouveau) is False:
        return "le bouton « Edit article » n'a pas répondu"
    fin = time.monotonic() + CONFIRMATION
    while time.monotonic() < fin:              # sans regarder l'arrêt : on veut savoir si cette modification a compté
        fiche = automate.lire()
        if fiche and page.chemin in unquote(fiche[0]) and len(semblables(fiche[2], o, c.nouveau)) > len(deja) \
                and len(semblables(fiche[2], o, o["prix"])) < len(avant):
            return "modifié"
        time.sleep(0.3)
    return "non confirmé par le site : vérifie cette offre"


def modifier_prix(changements, automate, relais, pause, suivi=None):
    """Applique ces changements. Renvoie vrai s'ils sont tous passés."""
    pages = [Page(c.offre["nom"], c.offre["chemin"], c.offre["lien"], c) for c in changements]
    nombre, compte = len(pages), {"faits": 0, "doutes": 0, "traites": 0, "releves": 0, "bouges": 0}
    reglages = lire_reglages()

    def controler(p, c, fiche, attendre):
        """Met le marché de la carte à jour avec la page ouverte, et revérifie un prix conseillé : "" s'il tient toujours."""
        stock, marche, o = lire_json(STOCK, {}), lire_json(MARCHE, {}), c.offre
        miennes = [x for x in stock.get("offres", []) if x["marche"] == o["marche"] and not dans_le_choix(x, reglages)] or [o]
        neuf = marche_affiche(automate, p, fiche, miennes, reglages, stock.get("compte", ""), attendre)
        if not neuf:
            return ""                          # pas assez d'offres à l'écran : le prix demandé reste le meilleur avis
        cible = conseiller(o, neuf, reglages, stock.get("compte", ""))["cible"]
        # le même prix, à moins que ce qui ne vaut pas la peine de bouger d'après les réglages
        tient = not c.conseille or cible is not None and abs(cible - c.nouveau) < max(0.005, reglages["seuil"] - 0.001)
        refuses = {k: x for k, x in marche.get(o["marche"], {}).get("refuses", {}).items() if k != o["cle"]}
        if not tient:
            refuses[o["cle"]] = c.nouveau
        if refuses:
            neuf["refuses"] = refuses
        marche[o["marche"]] = neuf
        ecrire_json(MARCHE, marche)
        compte["releves"] += 1
        if tient:
            return ""
        compte["bouges"] += 1
        return f"{BOUGE} : {cible:.2f} € conseillés maintenant, je n'ai rien changé" if cible is not None else f"{BOUGE} : ton prix actuel est bon, je n'ai rien changé"

    def faire(p, attendre):
        c, o = p.objet, p.objet.offre
        print(f"[{compte['traites'] + 1}/{nombre}] {o['nom']} {o['etat']}{' Reverse' if o['reverse'] else ''} : {o['prix']:.2f} € -> {c.nouveau:.2f} €")
        resultat = changer(automate, p, c, attendre, lambda fiche: controler(p, c, fiche, attendre)) if attendre else "page illisible"
        compte["traites"] += 1
        reussi = resultat == "modifié"
        compte["faits"] += reussi
        compte["doutes"] = compte["doutes"] + 1 if re.search("non confirmé|ne ressemble pas", resultat) else 0
        print(f"  {'' if reussi else '! '}{resultat[0].upper() + resultat[1:]}")
        noter_modification(o, c.nouveau, resultat)
        if resultat == "modifié":
            stock = lire_json(STOCK, {})
            for x in stock.get("offres", []):
                if x["n"] == o["n"] and x["cle"] == o["cle"]:
                    x["prix"] = c.nouveau
            ecrire_json(STOCK, stock)
        if suivi:
            suivi(o, c.nouveau, resultat)
        if compte["doutes"] >= DOUTES_MAX and len(pages) > 1:
            print("Le site ne réagit pas comme prévu : j'arrête là.")
            del pages[1:]

    visiter(pages, faire, automate, relais, pause, "La modification des prix")
    if compte["releves"]:
        print(f"\n{compte['releves']} carte(s) mise(s) à jour dans les prix du marché.")
    if compte["bouges"]:
        print(f"{compte['bouges']} prix laissé(s) tel(s) quel(s) : le marché a bougé, regarde les nouveaux conseils.")
    print(f"\n{compte['faits']} offre(s) sur {nombre} modifiée(s).")
    return compte["faits"] == nombre


# ---------------------------------------------------------------- travail demandé par le cockpit

def travailler(etapes, automate, arret, connexion, relais, tout=False, changements=(), suivi=None):
    """
    etapes : parmi « stock », « marche », « prix » (changements choisis) et « auto » (tous les conseils sûrs). Une étape ratée
    arrête les modifications automatiques. Renvoie vrai si tout est fait.
    """
    def pause():
        if arret():
            raise KeyboardInterrupt
        time.sleep(0.3)
    print("Reste devant l'écran pour la première page : la suite se fait en arrière-plan." if relais
          else "Ne touche ni au clavier ni à la souris pendant ce temps.")
    reussi = True
    try:
        scrap.ouvrir_session(automate, connexion, pause)
        if "prix" not in etapes:
            logos.preparer(logos.series(o["lien"] for o in lire_json(STOCK, {}).get("offres", [])), automate, scrap, pause)
        for etape in etapes:
            if etape == "stock":
                reussi = relever_stock(automate, relais, pause) and reussi
            elif etape == "marche":
                reussi = relever_marche(automate, relais, pause, tout) and reussi
            elif etape == "prix":
                reussi = modifier_prix(list(changements), automate, relais, pause, suivi) and reussi
            elif not reussi:
                print("! Relevé incomplet : je ne modifie aucun prix tout seul. Regarde les conseils et choisis.")
            else:
                surs = [Changement(o, o["cible"], True) for o in tableau()["offres"] if o["avis"] in ("baisser", "monter")]
                print(f"{len(surs)} prix à modifier." if surs else "Aucun prix à modifier.")
                reussi = not surs or modifier_prix(surs, automate, relais, pause, suivi)
    except KeyboardInterrupt:
        print("\nArrêté.")
        reussi = False
    finally:
        automate.sys.fermer()
    return reussi
