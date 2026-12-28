# -*- coding: utf-8 -*-
"""
Envois : lit mes commandes vendues (non payées, payées, envoyées) et range leurs cartes comme dans un classeur.

Ce fichier s'utilise depuis le module « Envois » du cockpit. Il ne fait que lire : rien ne change sur Cardmarket.

1. Les pages « Unpaid », « Paid » et « Sent » donnent les numéros des commandes.
2. La page de chaque commande donne l'acheteur, l'adresse, l'envoi, les montants et les cartes. Une commande déjà lue n'est
   relue que si elle a changé de page (payée, envoyée), ou si on le demande.

Données : Panier/envois.json. Une commande qui n'est plus dans ces trois pages en est retirée, avec l'adresse de l'acheteur.
"""
import importlib.util
import re
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote

RACINE = Path(__file__).resolve().parent


def _charger(nom, fichier):
    spec = importlib.util.spec_from_file_location(nom, RACINE / fichier)
    module = importlib.util.module_from_spec(spec)
    sys.modules[nom] = module                  # demandé par les dataclasses
    spec.loader.exec_module(module)
    return module


ventes = _charger("envois_ventes", "3_ventes.py")
scrap, logos = ventes.scrap, ventes.logos

FICHIER = RACINE / "Panier" / "envois.json"
JOURNAL = RACINE / "Panier" / "envois_lecture.log"         # ce que montrait la dernière page sans commande reconnue
STATUTS = {"unpaid": ("Unpaid", "non payées"), "paid": ("Paid", "payées"), "sent": ("Sent", "envoyées")}
PRIX = re.compile(r"\d[\d.\s]*,\d\d\s*€")
DATE = re.compile(r"(\d\d)\.(\d\d)\.(\d{4})")
SPECIAL = re.compile(r"(first|1st) edition\??|signed\??|altered\??|playset|foil", re.I)
_verrou = threading.Lock()


# ---------------------------------------------------------------- lecture des pages

def lire_liste(jetons):
    """(numéros des commandes, nombre de pages) d'une page « Unpaid », « Paid » ou « Sent »."""
    jetons = scrap.sans_icones(jetons)
    liens = [m.group(1) for m in (re.search(r"/Orders/(\d+)\b", lien) for _, lien, *_ in jetons) if m]
    # sans lien sur la ligne, le numéro écrit suffit à retrouver la commande
    liens = liens or [m.group(1) for m in (re.fullmatch(r"(?:Sale\s*)?#?\s*(\d{8,12})", texte) for texte, *_ in jetons) if m]
    pages = [int(m.group(1)) for texte, lien, *_ in jetons
             for m in (re.fullmatch(r"Page \d+ of (\d+)\+?", texte), re.search(r"/Orders/Sales/\w+\?(?:[^#]*&)?site=(\d+)", lien)) if m]
    return list(dict.fromkeys(liens)), max(pages, default=1)


def rang(numero):
    """Clé de classement d'un numéro : 2, 10, 101, puis les séries à lettres (RC2, RC20, TG5)."""
    m = re.fullmatch(r"([^\d]*)(\d+)(.*)", numero)
    return f"{m.group(1).strip().upper()} {int(m.group(2)):06d}{m.group(3)}" if m else f"~{numero}"


def lire_cartes(jetons):
    """Les cartes d'une commande. Une carte va de son lien à son prix ; la quantité est juste avant : « 1 », « x »."""
    cartes, c, nombre, avant = [], None, 1, ""
    for texte, lien, genre in jetons:
        bas = texte.lower()
        m = re.search(r"/Products/([^/?#]+)/([^/?#]+)/([^?#]+)", lien) if genre == "Hyperlink" else None
        if m and (c is None or lien != c["lien"]):
            nom = re.sub(r"\s+", " ", texte)
            code = re.search(r"\(([^()]*?)\s*([^\s()]+)\)$", nom)
            c = {"nom": nom, "lien": lien, "code": code.group(1) if code else "", "numero": code.group(2) if code else "",
                 "extension": "", "rarete": "", "etat": "", "langue": "", "reverse": False, "special": "", "commentaire": "",
                 "prix": None, "quantite": nombre, "_slug": unquote(m.group(2)).replace("-", " ")}
            nombre = 1
        elif c is None:
            if bas == "x" and avant.isdigit():
                nombre = int(avant)
            elif re.fullmatch(r"\d+\s*x", bas):
                nombre = int(bas.rstrip("x "))
        elif PRIX.fullmatch(texte):
            c["prix"] = scrap.prix_en_nombre(texte)
            c["extension"] = c["extension"] or c["_slug"]
            c["rang"] = rang(c["numero"])
            del c["_slug"]
            cartes.append(c)
            c = None
        elif re.sub(r"\s+", " ", texte) == c["nom"]:
            pass                               # le texte du lien, répété
        elif re.fullmatch(r"#\S+", texte) and not c["etat"]:
            c["numero"] = texte[1:]
        elif texte in scrap.ETATS:
            c["etat"] = c["etat"] or texte
        elif genre == "Hyperlink" and not c["extension"]:
            c["extension"] = texte
        elif "reverse holo" == bas:
            c["reverse"] = True
        elif genre != "Text" and SPECIAL.fullmatch(texte):
            c["special"] = ", ".join(filter(None, [c["special"], texte]))
        elif c["etat"] and not c["langue"] and (genre != "Text" or bas in scrap.LANGUES):
            c["langue"] = scrap.LANGUES.get(bas, (texte, 0))[0]
        elif c["langue"]:
            c["commentaire"] = c["commentaire"] or texte
        elif c["extension"] and not c["etat"] and texte != c["extension"]:
            c["rarete"] = c["rarete"] or texte
        avant = texte
    return cartes


def lire_commande(jetons):
    """Tout ce que montre la page d'une commande. Ce qui manque reste vide."""
    jetons = scrap.sans_icones(jetons)
    debut = next((i for i, (t, *_) in enumerate(jetons) if re.fullmatch(r"Sale #\d+", t)), 0)
    jetons = jetons[debut:]
    textes = [re.sub(r"\s+", " ", t).strip(" |") for t, *_ in jetons]

    def montant(libelle):
        return next((scrap.prix_en_nombre(b) for a, b in zip(textes, textes[1:]) if a == libelle and PRIX.fullmatch(b)), None)

    dates = {}
    for i, t in enumerate(textes):
        m = re.match(r"(Unpaid|Paid|Sent|Arrived)\s*:", t)
        suite = " ".join(textes[i:i + 4])
        d = DATE.search(suite) if m else None
        if d and m.group(1).lower() not in dates:
            heure = re.match(r"\s*(\d\d:\d\d)", suite[d.end():])
            dates[m.group(1).lower()] = f"{d.group(3)}-{d.group(2)}-{d.group(1)}" + (f" {heure.group(1)}" if heure else "")

    envoi = next((i for i, t in enumerate(textes) if t.startswith("Shipping Method:")), len(textes))
    titre = max((i for i, t in enumerate(textes[:envoi]) if t == "Shipping address"), default=None)
    adresse = [] if titre is None or envoi == len(textes) else [        # fenêtre trop étroite : le site replie l'adresse et les montants
        t for t in textes[titre + 1:envoi] if not t.startswith("Shipping Method")]
    fin = next((i for i, t in enumerate(textes) if i > envoi and re.search(r"\(\d+\)$|^Sort by", t)), envoi + 20)
    details = [t for t in textes[envoi + 1:fin] if t and t != "Shipping Costs"]
    suivi = next((t for t in details if re.search(r"track", t, re.I)), "")
    garantie = next((b for a, b in zip(details, details[1:]) if a == "Trustee Service" and b in ("Yes", "No")), "")
    poids = next((t for t in details if re.fullmatch(r"\(max\..*\)", t)), "")
    contenu = next((int(m.group(1)) for m in (re.fullmatch(r"(\d+) Articles?", t) for t in textes) if m), None)
    contenu = contenu or sum(int(m.group(1)) for m in (re.fullmatch(r"Pokémon .*\((\d+)\)", t) for t in textes) if m) or None
    return {
        "acheteur": next((t for t, lien, *_ in jetons if "/Users/" in lien), ""), "dates": dates,
        "adresse": list(dict.fromkeys(adresse)), "pays": adresse[-1] if adresse else "",
        "methode": details[0] if details else "", "poids": poids.strip("()"),
        "suivi": None if not suivi else not re.search(r"\b(no|not|without)\b|un-?tracked", suivi, re.I), "garantie": garantie == "Yes",
        "articles": contenu,
        "valeur": montant("Article Value"), "port": montant("Shipping"), "total": montant("Total"), "cartes": lire_cartes(jetons)}


def manque(c):
    """Ce qui n'a pas pu être lu dans cette commande, ou ""."""
    lues = sum(x["quantite"] for x in c["cartes"])
    if c["articles"] is None:
        return "nombre d'articles introuvable"
    return "" if lues == c["articles"] else f"{lues} articles lus sur {c['articles']}"


# ---------------------------------------------------------------- données

def lire():
    d = ventes.lire_json(FICHIER, {})
    return {"date": d.get("date", ""), "manques": d.get("manques", []), "commandes": d.get("commandes", {})}


def _ecrire(d):
    with _verrou:
        ventes.ecrire_json(FICHIER, d)


def tableau():
    """Ce qu'affiche le module : les commandes, la plus ancienne d'abord."""
    d = lire()
    quand = lambda c: c["dates"].get("paid") or c["dates"].get("unpaid") or ""          # noqa: E731
    commandes = sorted(({"id": n, "manque": manque(c), "lien": f"{scrap.BASE}/en/Pokemon/Orders/{n}", **c} for n, c in d["commandes"].items()),
                       key=lambda c: (quand(c), c["id"]))
    return {**d, "commandes": commandes}


# ---------------------------------------------------------------- relevé

def page_liste(statut, numero):
    nom, libelle = STATUTS[statut]
    adresse = f"/en/Pokemon/Orders/Sales/{nom}" + (f"?site={numero}" if numero > 1 else "")
    return ventes.Page(f"Commandes {libelle}" + (f", page {numero}" if numero > 1 else ""), adresse, scrap.BASE + adresse, (statut, numero))


def page_commande(numero, statut):
    return ventes.Page(f"Commande {numero}", f"/Orders/{numero}", f"{scrap.BASE}/en/Pokemon/Orders/{numero}", (statut, numero))


def attendre_stable(automate, page, pause, lire_page, complete):
    """Lit la page jusqu'à ce qu'elle soit complète, ou qu'elle ne change plus. Renvoie (résultat, éléments)."""
    vu, depuis, debut = None, time.monotonic(), time.monotonic()
    while True:
        jetons = ventes.lire_ici(automate, page, pause)[2]
        resultat = lire_page(jetons)
        if resultat != vu:
            vu, depuis = resultat, time.monotonic()
        if time.monotonic() - depuis > (0.6 if complete(resultat) else 4) or time.monotonic() - debut > 40:
            return resultat, jetons
        pause()


def relever(automate, relais, pause, tout=False):
    """Lit les trois pages de commandes, puis les commandes nouvelles ou qui ont avancé. Renvoie vrai si tout est lu."""
    avant, manques, vues = lire()["commandes"], [], {}
    commandes = dict(avant)
    pages, faites, ratees = [page_liste(s, 1) for s in STATUTS], [0], set()

    def garder(date=""):
        _ecrire({"date": date or lire()["date"], "manques": list(dict.fromkeys(manques)), "commandes": commandes})

    def une_liste(p, attendre):
        statut, numero = p.objet
        (numeros, combien), jetons = attendre_stable(automate, p, attendre, lire_liste, lambda x: bool(x[0]))
        for n in numeros:
            vues.setdefault(n, statut)
        if not numeros:
            JOURNAL.write_text(f"{p.nom}\n" + "\n".join(" | ".join(j) for j in jetons), encoding="utf-8")
        print(f"  {len(numeros)} commandes")
        if numero == 1:
            pages[1:1] = [page_liste(statut, n) for n in range(2, combien + 1)]
        for n in numeros:
            deja = commandes.get(n)
            if vues[n] == statut and (tout or not deja or deja["statut"] != statut or manque(deja) or not deja["adresse"] and statut != "unpaid"):
                if not any(x.objet == (statut, n) for x in pages):
                    pages.append(page_commande(n, statut))

    def une_commande(p, attendre):
        statut, numero = p.objet
        c, _ = attendre_stable(automate, p, attendre, lire_commande, lambda x: not manque(x) and x["total"] is not None and x["adresse"])
        if not c["cartes"] and commandes.get(numero, {}).get("cartes"):
            manques.append(f"commande {numero} : aucune carte lue, je garde la lecture précédente")
            return
        commandes[numero] = {"statut": statut, "lue": datetime.now().strftime(ventes.FORMAT), **c}
        if manque(c):
            manques.append(f"commande {numero} : {manque(c)}")
        elif statut != "unpaid" and not c["adresse"]:
            manques.append(f"commande {numero} : adresse introuvable, élargis la fenêtre du relevé")
        garder()
        print(f"  {c['acheteur']}, {c['articles'] or len(c['cartes'])} articles")

    def faire(p, attendre):
        print(f"[{faites[0] + 1}/{faites[0] + len(pages)}] {p.nom}")
        liste = p.objet[1] in range(1, 1000)
        if not attendre:
            manques.append(f"{p.nom} illisible")
            if liste:
                ratees.add(p.objet[0])
        elif liste:
            une_liste(p, attendre)
        else:
            une_commande(p, attendre)
        faites[0] += 1

    ventes.visiter(pages, faire, automate, relais, pause, "La lecture de tes commandes")
    if not vues and avant and not ratees:
        manques.append("aucune commande trouvée : je garde la lecture précédente")
    elif not ratees:
        commandes = {n: c for n, c in commandes.items() if n in vues}      # arrivée ou annulée : l'adresse n'a plus à rester ici
    for n, statut in vues.items():
        if n in commandes:
            commandes[n]["statut"] = statut
    garder(datetime.now().strftime(ventes.FORMAT))
    print(f"{len(vues)} commandes en cours.")
    for m in dict.fromkeys(manques):
        print(f"! {m}")
    return not manques


def travailler(automate, arret, connexion, relais, tout=False):
    def pause():
        if arret():
            raise KeyboardInterrupt
        time.sleep(0.3)
    print("Reste devant l'écran pour la première page : la suite se fait en arrière-plan." if relais
          else "Ne touche ni au clavier ni à la souris pendant ce temps.")
    try:
        scrap.ouvrir_session(automate, connexion, pause)
        logos.preparer(logos.series(x["lien"] for c in lire()["commandes"].values() for x in c["cartes"]), automate, scrap, pause)
        return relever(automate, relais, pause, tout)
    except KeyboardInterrupt:
        print("\nArrêté.")
        return False
    finally:
        automate.sys.fermer()
