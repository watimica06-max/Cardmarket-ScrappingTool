# -*- coding: utf-8 -*-
"""
Messages aux vendeurs : demande une photo des cartes « à vérifier », dans la langue du vendeur.

Ce fichier s'utilise depuis le module « Messages » du cockpit. La page compose les textes d'après les modèles gardés ici ;
le texte montré est celui qui part, sauf {prenom}, remplacé par le prénom que Cardmarket affiche dans la conversation.

Avant chaque envoi, la conversation doit être celle du vendeur, le champ vide, et le message absent de la conversation. Au
premier envoi que le site ne confirme pas, tout s'arrête.

Données : Panier/messages.json (modèles modifiés, langue et texte par vendeur, cartes déjà demandées).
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


ventes = _charger("messages_ventes", "3_ventes.py")
scrap = ventes.scrap

FICHIER = RACINE / "Panier" / "messages.json"
LONGUEUR = 1600                # limite de Cardmarket
CONFIRMATION = 15              # secondes laissées au site pour montrer le message envoyé
LANGUES = {"fr": "Français", "en": "Anglais", "de": "Allemand", "es": "Espagnol", "it": "Italien"}
# langue du message d'après le pays du vendeur ; l'anglais pour tous les autres
PAR_PAYS = {"France": "fr", "Luxembourg": "fr", "Germany": "de", "Austria": "de", "Switzerland": "de", "Liechtenstein": "de",
            "Spain": "es", "Italy": "it"}
MODELES = {
    "fr": "Bonjour {prenom},\n\nAvant de commander, j'aimerais vérifier l'état de :\n{cartes}\n\n"
          "Pourriez-vous m'envoyer une photo recto verso, et me dire s'il y a un pli, une déchirure ou une trace d'humidité ?\n\n"
          "Merci d'avance et bonne journée !",
    "en": "Hello {prenom},\n\nBefore ordering, I would like to check the condition of:\n{cartes}\n\n"
          "Could you please send me a photo of the front and back, and tell me about any crease, tear or water damage?\n\n"
          "Thank you in advance and have a nice day!",
    "de": "Hallo {prenom},\n\nvor der Bestellung möchte ich gerne den Zustand prüfen von:\n{cartes}\n\n"
          "Könnten Sie mir bitte ein Foto von Vorder- und Rückseite schicken und mir sagen, ob es Knicke, Risse oder Wasserschäden gibt?\n\n"
          "Vielen Dank im Voraus und einen schönen Tag!",
    "es": "Hola, {prenom}:\n\nAntes de hacer el pedido, me gustaría comprobar el estado de:\n{cartes}\n\n"
          "¿Podría enviarme una foto del anverso y del reverso, e indicarme si hay algún pliegue, rotura o daño por humedad?\n\n"
          "Muchas gracias de antemano y que tenga un buen día.",
    "it": "Ciao {prenom},\n\nprima di ordinare vorrei verificare le condizioni di:\n{cartes}\n\n"
          "Potresti inviarmi una foto fronte e retro e dirmi se ci sono pieghe, strappi o danni da umidità?\n\n"
          "Grazie in anticipo e buona giornata!",
}
_verrou = threading.Lock()


# ---------------------------------------------------------------- données

def lire():
    d = ventes.lire_json(FICHIER, {})
    return {"modeles": d.get("modeles", {}), "vendeurs": d.get("vendeurs", {}), "demandes": d.get("demandes", {})}


def _modifier(action):
    with _verrou:
        d = lire()
        action(d)
        ventes.ecrire_json(FICHIER, d)


def _pseudo(nom):
    nom = str(nom or "")
    if not re.fullmatch(r"[\w.-]{1,60}", nom):
        raise ValueError("Pseudo de vendeur illisible.")
    return nom


def _texte(texte):
    texte = str(texte or "").replace("\r\n", "\n")
    if len(texte) > LONGUEUR:
        raise ValueError(f"Un message ne peut pas dépasser {LONGUEUR} caractères.")
    return texte if texte.strip() else ""


def regler(langue, texte=None, vendeur=""):
    """Garde un modèle, ou le texte et la langue d'un vendeur. texte vide : retour au modèle ; None : la langue seulement."""
    if langue not in LANGUES:
        raise ValueError("Langue inconnue.")
    vendeur, texte = _pseudo(vendeur) if vendeur else "", None if texte is None else _texte(texte)

    def action(d):
        if vendeur:
            v = d["vendeurs"].setdefault(vendeur, {"textes": {}})
            v["langue"] = langue
            textes = v["textes"]
        else:
            textes = d["modeles"]
        if texte:
            textes[langue] = texte
        elif texte is not None:
            textes.pop(langue, None)
    _modifier(action)


def noter(cartes, etat):
    """Retient que ces cartes ont été demandées : « envoyé », « incertain », ou "" pour les redemander."""
    def action(d):
        for c in cartes:
            if etat:
                d["demandes"][c] = {"date": datetime.now().strftime(ventes.FORMAT), "etat": etat}
            else:
                d["demandes"].pop(c, None)
    _modifier(action)


def tableau(cles, listings):
    """
    Ce qu'il faut à la page pour ces offres « à vérifier ». cles : vendeur|adresse de la carte|état|langue|reverse.
    listings : le relevé, {lien: [lignes]}.
    """
    d, cles = lire(), [str(c) for c in cles]
    chemins, offres, pays = {c.split("|")[1] for c in cles if c.count("|") == 4}, {}, {}
    vendeurs = {c.split("|")[0] for c in cles}
    for lien, lignes in listings.items():
        for x in lignes:
            if x.get("Vendeur") in vendeurs:
                pays[x["Vendeur"]] = x.get("Pays") or ventes.lieux.FRANCE
        chemin = lien.split("?")[0]
        if chemin not in chemins:
            continue
        for c in cles:
            if c.count("|") != 4 or c.split("|")[1] != chemin:
                continue
            vendeur, _, etat, langue, reverse = c.split("|")
            memes = [x for x in lignes if x.get("Vendeur") == vendeur and x["Etat"] == etat and x["Langue"] == langue
                     and (x["Reverse"] == "oui") == (reverse == "true")]
            x = min(memes, key=lambda x: float(x["Prix"].replace(",", ".")), default=None)
            if x or c not in offres:
                offres[c] = {"nom": next((x["Carte"] for x in lignes if x.get("Carte")), ""), "lien": lien,
                             "prix": float(x["Prix"].replace(",", ".")) if x else None, "commentaire": x.get("Commentaire") or "" if x else ""}
    return {**d, "langues": LANGUES, "defauts": MODELES, "par_pays": PAR_PAYS, "pays": pays, "offres": offres, "longueur": LONGUEUR}


# ---------------------------------------------------------------- envoi

def verifier(demandes):
    """[{vendeur, texte, cartes}] prêts à partir, d'après ceux reçus de la page. Lève ValueError au moindre doute."""
    prets = []
    for m in demandes:
        vendeur, texte = _pseudo(m["vendeur"]), _texte(m["texte"]).strip()
        if not texte:
            raise ValueError(f"Le message pour {vendeur} est vide.")
        inconnues = set(re.findall(r"\{[^{}\n]*\}", texte)) - {"{prenom}"}
        if inconnues:
            raise ValueError(f"Balise inconnue dans le message pour {vendeur} : {', '.join(sorted(inconnues))}")
        prets.append({"vendeur": vendeur, "texte": texte, "cartes": [str(c)[:500] for c in m.get("cartes") or []]})
    if len({m["vendeur"].lower() for m in prets}) != len(prets):
        raise ValueError("Le même vendeur est demandé deux fois.")
    return prets


def _simple(texte):
    return " ".join(texte.split())


def _presences(jetons, texte):
    """Combien de fois chaque ligne de ce texte apparaît dans la page."""
    page = "\n".join(_simple(t) for t, *_ in jetons)
    return [page.count(_simple(l)) for l in texte.split("\n") if l.strip()]


def envoyer_un(automate, page, m, pause, essai):
    """Écrit à un vendeur, sa conversation déjà affichée. Renvoie (état à retenir ou "", ce qui s'est passé)."""
    vendeur, fin = m["vendeur"], time.monotonic() + 12
    time.sleep(scrap.PAGE_PRETE)               # les scripts du site se chargent
    while True:
        adresse, _, jetons = ventes.lire_ici(automate, page, pause)
        hwnd, sys_ = automate.page[0], automate.sys
        champ = sys_.courrier(hwnd)
        titre = any(_simple(t).lower() == f"messages with {vendeur}".lower() for t, *_ in jetons)
        if isinstance(champ, dict) and titre and unquote(adresse).split("?")[0].rstrip("/").lower().endswith("/" + vendeur.lower()):
            break
        if time.monotonic() > fin:
            return "", "la page ne ressemble pas à la conversation que je connais"
        pause()
    if champ["texte"].strip():
        return "", "un brouillon est déjà dans le champ : envoie-le ou efface-le toi-même"
    texte = m["texte"].replace("{prenom}", champ["prenom"] or vendeur)
    if len(texte) > LONGUEUR:
        return "", f"le message dépasse {LONGUEUR} caractères"
    avant = _presences(jetons, texte)
    if all(avant):
        return "envoyé", "déjà dans la conversation, rien de nouveau envoyé"
    champ, fin = sys_.courrier(hwnd, texte), time.monotonic() + 4
    while not isinstance(champ, dict) or champ["texte"].strip() != texte:
        if time.monotonic() > fin:
            return "", "le texte n'est pas passé dans le champ"
        pause()
        champ = sys_.courrier(hwnd)
    if essai:
        sys_.courrier(hwnd, "")
        return "", "essai : message écrit puis effacé, rien d'envoyé"
    if sys_.envoyer_courrier(hwnd, texte) is False:
        return "", "le bouton « Send » n'a pas répondu"
    fin = time.monotonic() + CONFIRMATION
    while time.monotonic() < fin:              # sans regarder l'arrêt : on veut savoir si ce message est parti
        time.sleep(0.3)
        fiche = automate.lire()
        if fiche and page.chemin in unquote(fiche[0]):
            champ = sys_.courrier(hwnd)
            if isinstance(champ, dict) and not champ["texte"].strip() and all(b > a for a, b in zip(avant, _presences(fiche[2], texte))):
                return "envoyé", "envoyé"
    return "incertain", "non confirmé par le site : regarde la conversation"


def travailler(messages, automate, arret, connexion, relais, essai=False, suivi=None):
    """Envoie ces messages l'un après l'autre. Renvoie vrai s'ils sont tous passés."""
    def pause():
        if arret():
            raise KeyboardInterrupt
        time.sleep(0.3)

    pages = [ventes.Page(f"Message à {m['vendeur']}", f"/Account/Messages/{m['vendeur']}",
                         f"{scrap.BASE}/en/Pokemon/Account/Messages/{m['vendeur']}", m) for m in messages]
    nombre, compte = len(pages), {"traites": 0, "faits": 0}

    def faire(p, attendre):
        m = p.objet
        print(f"[{compte['traites'] + 1}/{nombre}] {m['vendeur']}")
        etat, resultat = envoyer_un(automate, p, m, attendre, essai) if attendre else ("", "page illisible")
        if etat:
            noter(m["cartes"], etat)
        compte["traites"] += 1
        reussi = etat == "envoyé" or essai and resultat.startswith("essai")
        compte["faits"] += reussi
        print(f"  {'' if reussi else '! '}{resultat[0].upper() + resultat[1:]}")
        if suivi:
            suivi(m["vendeur"], resultat)
        if (etat == "incertain" or "ne ressemble pas" in resultat) and len(pages) > 1:
            print("Le site ne réagit pas comme prévu : j'arrête là.")
            del pages[1:]

    print("Reste devant l'écran pour les deux premières pages : la suite se fait en arrière-plan." if relais
          else "Ne touche ni au clavier ni à la souris pendant ce temps.")
    try:
        scrap.ouvrir_session(automate, connexion, pause)
        ventes.visiter(pages, faire, automate, relais, pause, "L'envoi des messages")
        print(f"\n{compte['faits']} message(s) sur {nombre} " + ("essayé(s), rien n'a été envoyé." if essai else "envoyé(s)."))
    except KeyboardInterrupt:
        print("\nArrêté.")
    finally:
        automate.sys.fermer()
    return compte["faits"] == nombre
