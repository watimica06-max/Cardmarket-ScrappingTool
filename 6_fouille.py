# -*- coding: utf-8 -*-
"""
Fouille ponctuelle des annonces d'un vendeur : d'autres bonnes affaires à prendre avec une carte qu'on lui achète déjà.

Ce fichier s'utilise depuis la page « Un vendeur » du cockpit. Le travail se fait en deux temps, dans la même fenêtre :
1. la page « Singles » du vendeur, avec les filtres choisis (prix, état, langue...) : jamais toutes ses annonces ;
2. la fiche de chaque carte trouvée, dans sa langue, pour connaître les prix des autres vendeurs.
Les cartes des listes suivies ne sont pas relues : le relevé les compare déjà. Le jugement (affaire, complément...) se fait
dans 2_optimiser_panier.py, avec les mêmes règles que pour les autres cartes.

Données : Panier/fouilles.json {"vendeurs": {pseudo: dernière fouille}, "marche": {carte|langue: prix des vendeurs}}.
"""
import importlib.util
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit

RACINE = Path(__file__).resolve().parent


def _charger(nom, fichier):
    spec = importlib.util.spec_from_file_location(nom, RACINE / fichier)
    module = importlib.util.module_from_spec(spec)
    sys.modules[nom] = module                  # demandé par les dataclasses
    spec.loader.exec_module(module)
    return module


ventes = _charger("fouille_ventes", "3_ventes.py")
scrap, lieux = ventes.scrap, ventes.lieux

FICHIER = RACINE / "Panier" / "fouilles.json"
PAGES_MAX = 15                 # le site ne montre pas plus de 300 annonces par recherche
PLEINE = 20                    # annonces par page : en dessous, c'est la dernière
CARTES_MAX = 200               # cartes comparées par fouille, au plus
ASSEZ = 4                      # autres vendeurs à connaître, au même état ou mieux, pour juger un prix
OFFRES_MAX = 150               # offres lues par carte, au plus
GARDE_J = 90                   # jours pendant lesquels une fouille est gardée
TRIS = {"cher": "price_desc", "pas_cher": "price_asc", "nom": "name_asc"}
DEPART = {"prix_min": 1.0, "prix_max": 10.0, "etat": "", "langue": "Français", "reverse": "", "nom": "", "tri": "cher", "maximum": 40, "adresse": ""}
CODES = {nom: code for nom, code in scrap.LANGUES.values()}


# ---------------------------------------------------------------- données

def lire_fouilles():
    d = ventes.lire_json(FICHIER, {})
    return {"vendeurs": d.get("vendeurs", {}), "marche": d.get("marche", {})}


def _enregistrer(d):
    limite = (datetime.now() - timedelta(days=GARDE_J)).strftime(ventes.FORMAT)
    ventes.ecrire_json(FICHIER, {k: {nom: x for nom, x in d[k].items() if x["date"] >= limite} for k in ("vendeurs", "marche")})


def verifier_filtres(vendeur, recus):
    """Les filtres reçus de la page, chacun dans ses limites. Lève ValueError s'ils sont illisibles."""
    if not re.fullmatch(r"[\w.\-]+", vendeur):
        raise ValueError("Pseudo de vendeur illisible.")
    f = {**DEPART, **{k: v for k, v in recus.items() if k in DEPART}}
    for k in ("prix_min", "prix_max"):
        f[k] = round(min(100_000.0, max(0.0, float(f[k] or 0))), 2)
    if f["prix_max"] and f["prix_max"] < f["prix_min"]:
        raise ValueError("Le prix maximum est sous le prix minimum.")
    f["maximum"] = min(CARTES_MAX, max(1, int(f["maximum"] or DEPART["maximum"])))
    f["nom"], f["adresse"] = str(f["nom"]).strip()[:80], str(f["adresse"]).strip()[:600]
    for k, permis in (("etat", ("", *scrap.ETATS)), ("langue", ("", *CODES)), ("reverse", ("", "sans", "seules")), ("tri", tuple(TRIS))):
        if f[k] not in permis:
            raise ValueError("Filtre inconnu.")
    if f["adresse"]:
        _filtres_colles(vendeur, f["adresse"])
    return f


def _filtres_colles(vendeur, adresse):
    """L'extension et la rareté d'une page de ce vendeur filtrée sur Cardmarket, d'après son adresse."""
    a = urlsplit(adresse)
    if a.hostname != "www.cardmarket.com" or not re.fullmatch(rf"/\w\w/Pokemon/Users/{re.escape(vendeur)}/Offers/Singles/?", unquote(a.path), re.I):
        raise ValueError(f"Ce n'est pas l'adresse des annonces de {vendeur} sur Cardmarket.")
    choix = {k: v for k, v in parse_qsl(a.query) if k in ("idExpansion", "idRarity") and re.fullmatch(r"[1-9]\d{0,8}", v)}
    if not choix:
        raise ValueError("Cette adresse ne contient ni extension ni rareté : choisis-les sur Cardmarket, clique sur « Search », puis copie l'adresse.")
    return choix


def page_annonces(vendeur, f, numero):
    p = {}
    if f["nom"]:
        p["name"] = f["nom"]
    if f["prix_min"]:
        p["minPrice"] = f"{f['prix_min']:.2f}"
    if f["prix_max"]:
        p["maxPrice"] = f"{f['prix_max']:.2f}"
    if f["langue"]:
        p["idLanguage"] = CODES[f["langue"]]
    if f["etat"] and f["etat"] != "PO":
        p["condition"] = scrap.ETATS.index(f["etat"]) + 1
    if f["reverse"]:
        p["isReverseHolo"] = "Y" if f["reverse"] == "seules" else "N"
    if f["adresse"]:
        p.update(_filtres_colles(vendeur, f["adresse"]))
    p["sortBy"] = TRIS[f["tri"]]
    if numero > 1:
        p["site"] = numero
    chemin = f"/Users/{vendeur}/Offers/Singles"
    return ventes.Page(f"Annonces de {vendeur}, page {numero}", chemin, f"{scrap.BASE}/en/Pokemon{chemin}?{urlencode(p, quote_via=quote)}", numero)


# ---------------------------------------------------------------- lecture de la page du vendeur

def lire_annonces(jetons):
    """
    Les annonces dans les éléments affichés. Une annonce va du lien de sa carte à celui de la suivante : extension, rareté,
    état, langue, commentaire, prix, quantité. Renvoie (annonces, nombre de lignes avec un prix mais mal lues).
    """
    annonces, mal_lues, o = [], 0, None

    def finir():
        nonlocal mal_lues
        if o and o["prix"] and not o["inachetable"]:
            if o["etat"] and o["langue"]:
                annonces.append(o)
            else:
                mal_lues += 1
    for texte, lien, genre in scrap.sans_icones(jetons):
        m = re.search(r"/Products/Singles/([^/?#]+/[^/?#]+)(?:\?([^#]*))?", lien) if genre == "Hyperlink" else None
        bas = texte.lower()
        if m:
            chemin = unquote(m.group(1))
            if o and o["chemin"] == chemin and not o["etat"]:          # image puis nom : deux liens vers la même carte
                o["nom"] = o["nom"] if texte.startswith("<img") else re.sub(r"\s+", " ", texte)
                continue
            finir()
            code = re.search(r"\blanguage=(\d+)", m.group(2) or "")
            o = {"nom": re.sub(r"\s+", " ", texte), "chemin": chemin, "code": int(code.group(1)) if code else 0, "etat": "", "langue": "",
                 "reverse": False, "special": False, "commentaire": "", "prix": None, "quantite": 0, "inachetable": False}
        elif o is None:
            continue
        elif bas.startswith("you cannot buy"):
            o["inachetable"] = True
        elif o["prix"] is not None:
            if not o["quantite"] and re.fullmatch(r"\d+", texte):
                o["quantite"] = int(texte)
        elif not o["etat"]:
            o["etat"] = texte if texte in scrap.ETATS else ""
        elif re.fullmatch(r"\d[\d.\s]*,\d\d\s*€", texte):
            o["prix"] = scrap.prix_en_nombre(texte)
        elif texte.startswith("<img") or texte in scrap.ETATS:
            continue
        elif genre == "Group" and "reverse holo" in bas:
            o["reverse"] = True
        elif genre == "Group" and re.fullmatch(r"(first|1st) edition\??|signed\??|altered\??|playset\??|foil", bas):
            o["special"] = True
        elif genre == "Group" and not o["langue"]:
            o["langue"] = scrap.LANGUES.get(bas, (texte, 0))[0]
        elif genre in ("Group", "Text") and o["langue"]:
            o["commentaire"] = texte if genre == "Text" else o["commentaire"] or texte
    finir()
    for x in annonces:
        x["quantite"] = x["quantite"] or 1
        x["commentaire"] = scrap.propre(x["commentaire"])
        x["code"] = CODES.get(x["langue"], x["code"])
        x["marche"] = f"{x['chemin']}|{x['code']}"
        del x["inachetable"]
    return annonces, mal_lues


def motif_refus(x, f, suivies, sauf):
    """Pourquoi cette annonce n'est pas comparée, ou "". Les filtres sont revérifiés : le site peut en ignorer un."""
    if (x["prix"] < f["prix_min"] - 1e-9 or f["prix_max"] and x["prix"] > f["prix_max"] + 1e-9 or f["langue"] and x["langue"] != f["langue"]
            or f["etat"] and scrap.ETATS.index(x["etat"]) > scrap.ETATS.index(f["etat"]) or f["reverse"] and x["reverse"] != (f["reverse"] == "seules")):
        return "filtres"
    if x["chemin"] in sauf:
        return "exclues"
    if x["chemin"] in suivies:
        return "suivies"
    if x["special"] or ventes.GRADEE.search(x["commentaire"]) or x["langue"] not in CODES:
        return "particulieres"
    return "abimees" if ventes.defauts(x["commentaire"]) else ""


# ---------------------------------------------------------------- marché

def _en_offre(x):
    return {"vendeur": x["Vendeur"], "pays": x["Pays"], "ventes": x["Ventes"], "suivi": x["Suivi seul"] == "oui", "etat": x["Etat"], "langue": x["Langue"],
            "reverse": x["Reverse"] == "oui", "prix": scrap.prix_en_nombre(x["Prix"]), "stock": int(x["Stock"] or 1), "commentaire": x["Commentaire"]}


def comparables(lignes):
    """Les offres d'une fiche qui servent de comparaison : ni les miennes, ni les signées, ni les gradées."""
    return [_en_offre(x) for x in lignes if not x["Moi"] and not x["Special"] and not ventes.GRADEE.search(x["Commentaire"])]


def assez_connu(vendeur, annonces, offres):
    """Connaît-on assez d'autres vendeurs pour juger chacune de ces annonces ?"""
    def autres(o):
        return {x["vendeur"] for x in offres if x["vendeur"].lower() != vendeur.lower() and x["reverse"] == o["reverse"] and x["etat"] in scrap.ETATS
                and scrap.ETATS.index(x["etat"]) <= scrap.ETATS.index(o["etat"])}
    return all(len(autres(o)) >= ASSEZ for o in annonces)


def completer(entree, vendeur, annonces):
    """Ajoute au marché les annonces du vendeur que la lecture, arrêtée plus bas, n'a pas vues."""
    siennes = next((x for x in entree["offres"] if x["vendeur"].lower() == vendeur.lower()), {})
    for o in annonces:
        if not any(x["vendeur"].lower() == vendeur.lower() and all(x[k] == o[k] for k in ("etat", "langue", "reverse", "prix")) for x in entree["offres"]):
            entree["offres"].append({"vendeur": vendeur, "pays": siennes.get("pays", ""), "ventes": siennes.get("ventes", ""), "suivi": siennes.get("suivi", False),
                                     **{k: o[k] for k in ("etat", "langue", "reverse", "prix", "commentaire")}, "stock": o["quantite"]})


# ---------------------------------------------------------------- travail demandé par le cockpit

def travailler(vendeur, filtres, sauf, automate, arret, connexion, relais):
    """Lit les annonces filtrées du vendeur, puis le marché de chaque carte retenue. Renvoie vrai si tout est lu."""
    def pause():
        if arret():
            raise KeyboardInterrupt
        time.sleep(0.3)
    print("Reste devant l'écran pour la première page : la suite se fait en arrière-plan." if relais
          else "Ne touche ni au clavier ni à la souris pendant ce temps.")
    sauf = {unquote(scrap.chemin_de(c)) for c in sauf}
    suivies = {unquote(scrap.chemin_de(lien)) for lien, l in scrap.lire_listings().items() if lien and l and l[0].get("Relevé le")}
    pages, lues, retenues, refus = [page_annonces(vendeur, filtres, 1)], {}, {}, {}
    d, ratees, faites = lire_fouilles(), [], [0]
    fouille = {"date": datetime.now().strftime(ventes.FORMAT), "filtres": filtres, "annonce": None, "lues": 0, "refus": refus, "restantes": 0, "manques": [], "offres": []}

    def lire_page(p, attendre):
        """(annonces, nombre annoncé par le site, nombre de pages ou None) une fois la page immobile."""
        vues, depuis, debut = None, time.monotonic(), time.monotonic()
        while True:
            fiche = ventes.lire_ici(automate, p, attendre)
            annonces, mal = lire_annonces(fiche[2])
            annonce, _, combien = ventes.compte_annonce(fiche[2])
            affiche = any(re.fullmatch(r"Page \d+ of \d+\+?", x) for x, *_ in scrap.sans_icones(fiche[2]))
            if (len(annonces), mal, annonce) != vues:
                vues, depuis = (len(annonces), mal, annonce), time.monotonic()
            if time.monotonic() - depuis > (1 if annonces else 4) or time.monotonic() - debut > 40:
                return annonces, mal, annonce, combien if affiche else None
            attendre()

    def annonces_lues(p, attendre):
        numero = p.objet
        if not attendre:
            fouille["manques"].append(f"{p.nom} illisible")
        else:
            annonces, mal, annonce, combien = lire_page(p, attendre)
            if mal:
                fouille["manques"].append(f"{p.nom} : {mal} annonce(s) mal lue(s)")
            if numero == 1:
                fouille["annonce"] = annonce
            repetee = numero > 1 and annonces and annonces == lues.get(numero - 1)
            if repetee:
                fouille["manques"].append("le site montre deux fois la même page : je m'arrête là")
            else:
                lues[numero] = annonces
                print(f"  {len(annonces)} annonces")
                for x in annonces:
                    motif = motif_refus(x, filtres, suivies, sauf)
                    if motif:
                        refus[motif] = refus.get(motif, 0) + 1
                    else:
                        retenues.setdefault(x["marche"], []).append(x)
                suite = numero < combien if combien else len(annonces) >= PLEINE
                if suite and len(retenues) < filtres["maximum"] and numero < PAGES_MAX:
                    pages.append(page_annonces(vendeur, filtres, numero + 1))
                    return
        # dernière page : place aux cartes
        if refus.get("filtres"):
            print(f"  {refus['filtres']} annonce(s) hors de tes filtres, ignorée(s) : le site ne les a pas tous appliqués.")
        cartes = dict(list(retenues.items())[:filtres["maximum"]])
        fouille.update(lues=sum(map(len, lues.values())), restantes=len(retenues) - len(cartes), offres=[x for l in cartes.values() for x in l])
        if lues:
            d["vendeurs"][vendeur] = fouille
        a_lire = []
        for cle, l in cartes.items():
            if ventes.est_frais(d["marche"], cle) and assez_ou_complet(d["marche"][cle], l):
                completer(d["marche"][cle], vendeur, l)
            else:
                d["marche"].pop(cle, None)     # un prix périmé ne sert pas de comparaison
                a_lire.append(ventes.Page(l[0]["nom"], l[0]["chemin"], f"{scrap.BASE}/en/Pokemon/Products/Singles/{l[0]['chemin']}?language={l[0]['code']}", l))
        _enregistrer(d)
        print(f"{len(cartes)} carte(s) à comparer, dont {len(cartes) - len(a_lire)} déjà relevée(s) depuis moins de {ventes.FRAIS_H} h.")
        pages.extend(a_lire)

    def assez_ou_complet(entree, l):
        return entree["complet"] or assez_connu(vendeur, l, entree["offres"])

    def carte_lue(p, attendre):
        def assez(lignes, prix):
            return len(lignes) >= OFFRES_MAX or assez_connu(vendeur, p.objet, comparables(lignes))
        lu = attendre and automate.derouler(scrap.Souhait(p.nom, p.chemin, 1, set(), "", "Any", 0), None, attendre, assez)
        # le vendeur la vend : une fiche sans aucune offre est une fiche mal lue
        if not lu or not lu[0] or not scrap.lecture_saine(*lu[:2]):
            print("  ! Offres illisibles.")
            ratees.append(p.nom)
            return
        entree = {"date": datetime.now().strftime(ventes.FORMAT), "nom": p.nom, "complet": not automate.reste, "offres": comparables(lu[0])}
        completer(entree, vendeur, p.objet)
        d["marche"][p.objet[0]["marche"]] = entree
        _enregistrer(d)
        print(f"  {len(lu[0])} offres")

    def faire(p, attendre):
        print(f"[{faites[0] + 1}/{faites[0] + len(pages)}] {p.nom}")
        (annonces_lues if isinstance(p.objet, int) else carte_lue)(p, attendre)
        faites[0] += 1

    reussi = False
    try:
        scrap.ouvrir_session(automate, connexion, pause)
        scrap.visiter(pages, faire, automate, relais, pause, "La fouille")
        if ratees:
            fouille["manques"].append(f"{len(ratees)} carte(s) illisible(s) : {', '.join(ratees[:10])}")
        for m in fouille["manques"]:
            print(f"! {m}")
        if lues:
            _enregistrer(d)
            print(f"Fouille terminée chez {vendeur} : {len(fouille['offres'])} annonce(s) comparée(s).")
        reussi = bool(lues) and not fouille["manques"]
    except KeyboardInterrupt:
        print("\nArrêté.")
    finally:
        automate.sys.fermer()
    return reussi
