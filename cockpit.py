# -*- coding: utf-8 -*-
"""
Cockpit : pilote le relevé (script 1), l'optimiseur (script 2), les ventes (script 3), les messages (script 4) et les envois (script 5) depuis le navigateur.

  double-clic sur Cardmarket.bat
  python cockpit.py [--port 8770] [--sans-navigateur]

Le serveur n'écoute que sur ce PC (127.0.0.1). Il s'arrête avec le bouton « Quitter », ou seul après
deux heures sans page ouverte. Erreurs éventuelles : Panier/cockpit.log

Le titre de la page ne doit pas contenir « Cardmarket » : l'automate du script 1 la prendrait pour
une fiche à enregistrer et à fermer.
"""
import argparse
import importlib.util
import json
import re
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import count
from pathlib import Path

import pays as lieux

RACINE = Path(__file__).resolve().parent
DOSSIER = RACINE / "Panier"
PAGE_RELAIS = """<!doctype html><html lang="fr"><meta charset="utf-8"><meta name="referrer" content="no-referrer">
<title>%s</title><body style="font:16px 'Segoe UI',sans-serif;padding:2rem;max-width:40rem">
<h1 style="font-size:1.2rem">%s</h1>
<p>%s</p>
<p><a id="suivante" href="/relais/suivante" rel="noreferrer">Carte suivante</a></p></body></html>"""
TEXTES_RELAIS = ("Fenêtre du relevé",
                 "Cette fenêtre passe toute seule d'une carte à l'autre. Laisse-la ouverte et utilise une autre fenêtre pour naviguer.")
PORT = 8770
INACTIVITE = 2 * 3600          # secondes sans requête avant l'arrêt du serveur
LIMITE_CALCUL = 60             # secondes au maximum par calcul de panier
_numeros = count(1)


def version():
    """Change dès que le programme est modifié : le cockpit déjà ouvert sait alors qu'il doit redémarrer."""
    return ",".join(str((RACINE / f).stat().st_mtime_ns) for f in ("cockpit.py", "1_scrap_listings.py", "3_ventes.py", "4_messages.py", "5_envois.py", "6_fouille.py", "logos.py", "pays.py"))


VERSION = version()


class Erreur(Exception):
    """Message à montrer tel quel dans la page."""


def langue(accepte=None):
    """« fr » ou « en » : le choix fait dans la page, sinon la langue du navigateur (accepte), sinon le français."""
    try:
        choix = (DOSSIER / "langue.txt").read_text(encoding="utf-8").strip()
    except OSError:
        choix = ""
    return choix if choix in ("fr", "en") else "fr" if accepte is None or accepte.strip().lower().startswith("fr") else "en"


def traduire(texte):
    """Une phrase du programme dans la langue choisie, d'après anglais.json. Même règle que tS() dans la page."""
    if langue() != "en":
        return texte
    phrases = json.loads((RACINE / "anglais.json").read_text(encoding="utf-8"))["serveur"]
    for fr, en in sorted(phrases.items(), key=lambda x: -len(re.sub(r"\{\d+#?\}", "", x[0]))):
        modele = "".join(r"(\d+)" if m.endswith("#}") and m.startswith("{") else "(.+?)" if re.fullmatch(r"\{\d+\}", m) else re.escape(m)
                         for m in re.split(r"(\{\d+#?\})", fr))
        m = re.fullmatch(modele, texte, re.IGNORECASE)
        if m:
            r = re.sub(r"\{(\d+)\}", lambda x: traduire(m.group(int(x.group(1)) + 1)), en)
            return r[0].upper() + r[1:] if texte[0].isupper() else r
    return texte


def notifier(titre, texte):
    scrap.notifier(traduire(titre), traduire(texte))


def charger(fichier):
    """Charge un script comme module neuf : chaque calcul a ainsi ses propres réglages."""
    nom = f"module_{next(_numeros)}"
    spec = importlib.util.spec_from_file_location(nom, RACINE / fichier)
    module = importlib.util.module_from_spec(spec)
    sys.modules[nom] = module                  # demandé par les dataclasses
    try:
        spec.loader.exec_module(module)
    finally:
        del sys.modules[nom]
    return module


scrap = charger("1_scrap_listings.py")
ventes = charger("3_ventes.py")
messages = charger("4_messages.py")
envois = charger("5_envois.py")
fouille = charger("6_fouille.py")
logos = envois.logos


# ---------------------------------------------------------------- relevé

class Sortie:
    """Remplace sys.stdout : ce qu'écrit le relevé va dans son journal, le reste où il allait."""

    def __init__(self, origine):
        self.origine, self.fils = origine, {}

    def write(self, texte):
        cible = self.fils.get(threading.get_ident())
        if cible:
            cible(texte)
        elif self.origine:
            self.origine.write(texte)
        return len(texte)

    def flush(self):
        if self.origine:
            self.origine.flush()


class Connexion:
    """Lien entre le relevé qui attend la connexion et le bouton « Je suis connecté »."""

    def __init__(self):
        self.attend, self.confirmee = False, threading.Event()
        self.faite = self.confirmee.is_set


# ce qui a empêché un ajout, d'après le début du message du script 1
ECHECS = (("prix monté", "prix"), ("offre introuvable", "introuvable"), (scrap.EN_VACANCES, "vacances"), ("ajout non confirmé", "doute"))


class Releve:
    """Le travail en cours dans le navigateur, un seul à la fois : relevé, ajout au panier Cardmarket, ventes ou messages."""

    def __init__(self, sortie):
        self.sortie, self.verrou, self.connexion = sortie, threading.Lock(), Connexion()
        self.fil, self.stop = None, threading.Event()
        self.lignes, self.reste, self.fait, self.total, self.reussi = [], "", 0, 0, None
        self.genre, self.numero, self.ajouts = "releve", 0, []
        self.automate = self.relais = None
        self.etapes = []                       # moment où chaque carte a commencé, pour estimer le temps restant

    @property
    def en_cours(self):
        return bool(self.fil and self.fil.is_alive())

    def ecrire(self, texte):
        *lignes, self.reste = (self.reste + texte).split("\n")
        for x in lignes:
            m = re.match(r"\[(\d+)/(\d+)\]", x)
            if m:
                self.fait, self.total = int(m.group(1)) - 1, int(m.group(2))
                self.etapes.append(time.monotonic())
            if x.strip():
                self.lignes.append(x)

    def lancer(self, genre, travail):
        """travail(automate) fait le travail et renvoie vrai s'il est complet."""
        with self.verrou:
            if self.en_cours:
                raise Erreur("Un travail est déjà en cours dans le navigateur : attends sa fin ou arrête-le.")
            self.stop.clear()
            self.connexion = Connexion()
            self.lignes, self.reste, self.fait, self.total, self.reussi, self.etapes = [], "", 0, 0, None, []
            self.genre, self.numero, self.ajouts = genre, int(time.time() * 1000), []
            self.fil = threading.Thread(target=self._travailler, args=(travail,), daemon=True)
            self.fil.start()

    def relever(self, sources, tout, manuel, adresse="", delai=scrap.DELAI_ALERTE, sauf=()):
        """adresse : celle du cockpit, pour continuer en arrière-plan ; vide pour rester au premier plan."""
        def travail(automate):
            self.relais = scrap.Relais(adresse + "relais") if adresse and automate and not manuel else None
            if automate:
                automate.delai = delai
            reussi = scrap.scraper(
                sources, tout, Path.home() / "Downloads", attente=0, automate=None if manuel else automate,
                arret=self.stop.is_set, connexion=self.connexion, relais=self.relais, sauf=sauf)
            trouvees = affaires_nouvelles()
            if trouvees:
                print(f"{trouvees} : regarde le module Nouveautés.")
            if self.relais and not self.stop.is_set():
                notifier("Relevé terminé" if reussi else "Relevé incomplet",
                         (trouvees or "Tes listes sont à jour.") if reussi else "Regarde le journal dans le cockpit.")
            return reussi
        self.lancer("releve", travail)

    def remplir(self, articles, adresse, delai):
        def suivi(article, fait, message):
            self.ajouts.append({"cle": article.cle, "nom": article.nom, "vendeur": article.vendeur, "lien": article.url, "prix": article.prix,
                                "paye": article.paye, "fait": fait, "voulu": article.quantite, "message": message,
                                "genre": next((g for debut, g in ECHECS if message.startswith(debut)), "autre") if message else ""})

        def travail(automate):
            self.relais = scrap.Relais(adresse + "relais") if adresse else None
            automate.delai = delai
            reussi = scrap.remplir_panier(articles, automate, self.stop.is_set, self.connexion, suivi, self.relais)
            if self.relais and not self.stop.is_set():
                notifier("Panier rempli" if reussi else "Panier incomplet",
                         "Vérifie-le, puis valide la commande sur le site." if reussi else "Regarde le journal dans le cockpit.")
            return reussi
        self.lancer("panier", travail)

    def vendre(self, genre, etapes, tout, changements, adresse, delai):
        """genre : « ventes » (lectures) ou « prix » (modifications)."""
        def suivi(offre, nouveau, resultat):
            self.ajouts.append({"n": offre["n"], "nouveau": nouveau, "resultat": resultat})

        def travail(automate):
            self.relais = scrap.Relais(adresse + "relais") if adresse else None
            automate.delai = delai
            reussi = ventes.travailler(etapes, automate, self.stop.is_set, self.connexion, self.relais, tout, changements, suivi)
            if self.relais and not self.stop.is_set():
                notifier("Mes ventes : terminé" if reussi else "Mes ventes : à regarder", "Le détail est dans le cockpit.")
            return reussi
        self.lancer(genre, travail)

    def ecrire_aux_vendeurs(self, liste, adresse, delai):
        def suivi(vendeur, resultat):
            self.ajouts.append({"vendeur": vendeur, "resultat": resultat})

        def travail(automate):
            self.relais = scrap.Relais(adresse + "relais") if adresse else None
            automate.delai = delai
            reussi = messages.travailler(liste, automate, self.stop.is_set, self.connexion, self.relais, suivi)
            if self.relais and not self.stop.is_set():
                notifier("Messages : terminé" if reussi else "Messages : à regarder", "Le détail est dans le cockpit.")
            return reussi
        self.lancer("messages", travail)

    def alleger_listes(self, demandes, adresse, delai):
        def travail(automate):
            self.relais = scrap.Relais(adresse + "relais") if adresse else None
            automate.delai = delai
            reussi = scrap.retirer_wants(demandes, automate, self.stop.is_set, self.connexion, self.relais)
            if self.relais and not self.stop.is_set():
                notifier("Listes : terminé" if reussi else "Listes : à regarder", "Le détail est dans le cockpit.")
            return reussi
        self.lancer("listes", travail)

    def fouiller(self, vendeur, filtres, sauf, adresse, delai):
        def travail(automate):
            self.relais = scrap.Relais(adresse + "relais") if adresse else None
            automate.delai = delai
            reussi = fouille.travailler(vendeur, filtres, sauf, automate, self.stop.is_set, self.connexion, self.relais)
            if self.relais and not self.stop.is_set():
                notifier("Fouille : terminée" if reussi else "Fouille : à regarder", "Le résultat est sur la page du vendeur.")
            return reussi
        self.lancer("fouille", travail)

    def lire_commandes(self, tout, adresse, delai):
        def travail(automate):
            self.relais = scrap.Relais(adresse + "relais") if adresse else None
            automate.delai = delai
            reussi = envois.travailler(automate, self.stop.is_set, self.connexion, self.relais, tout)
            if self.relais and not self.stop.is_set():
                notifier("Envois : terminé" if reussi else "Envois : à regarder", "Le détail est dans le cockpit.")
            return reussi
        self.lancer("envois", travail)

    def _travailler(self, travail):
        moi = threading.get_ident()
        self.sortie.fils[moi] = self.ecrire
        self.relais = None
        try:
            self.automate = scrap.Automate(scrap.Windows()) if sys.platform == "win32" else None
            if self.automate:
                self.automate.notifier = notifier
            self.reussi = travail(self.automate)
            if self.reussi:
                self.fait = self.total
        except Exception as e:
            self.reussi = False
            self.ecrire(f"! Erreur : {e}\n")
            noter(traceback.format_exc())
        finally:
            self.ecrire("\n")
            del self.sortie.fils[moi]

    def restant(self):
        """Secondes restantes, d'après les 20 dernières cartes ; None tant qu'on ne sait pas, ou pendant un blocage."""
        etapes = self.etapes[-21:]
        if not self.en_cours or len(etapes) < 4 or self.automate and self.automate.blocage:
            return None
        durees = sorted(b - a for a, b in zip(etapes, etapes[1:]))
        normales = [d for d in durees if d <= 5 * durees[len(durees) // 2]]       # sans les pauses
        moyenne = sum(normales) / len(normales)
        ici = min(moyenne, time.monotonic() - etapes[-1])
        return round(max(0, moyenne * (self.total - self.fait) - ici))

    def etat(self, depuis=0):
        return {"en_cours": self.en_cours, "arret": self.stop.is_set() and self.en_cours,
                "connexion": self.en_cours and self.connexion.attend, "fait": self.fait,
                "blocage": self.automate.blocage if self.en_cours and self.automate else "", "reprendre": bool(self.relais),
                "genre": self.genre, "numero": self.numero, "ajouts": self.ajouts,
                "total": self.total, "restant": self.restant(), "reussi": self.reussi, "lignes": self.lignes[depuis:], "n": len(self.lignes)}


def affaires_nouvelles():
    """« 3 affaires nouvelles... » depuis le relevé précédent, avec les réglages de départ ; "" s'il n'y en a pas."""
    try:
        optimiseur = charger("2_optimiser_panier.py")
        n = len(optimiseur.nouveautes(optimiseur.Config(), optimiseur.ReglagesColis())["affaires"])
    except (Exception, SystemExit):            # un relevé réussi ne doit pas échouer pour ce résumé
        noter(traceback.format_exc())
        return ""
    return f"{n} affaire{'s' if n > 1 else ''} nouvelle{'s' if n > 1 else ''} ou à prix baissé" if n else ""


def noter(texte):
    with (DOSSIER / "cockpit.log").open("a", encoding="utf-8") as f:
        f.write(f"--- {datetime.now():%d/%m/%Y %H:%M:%S}\n{texte}\n")


def choisir_chemin(genre):
    """Fenêtre de choix de Windows, dans un processus à part (tkinter n'aime pas les fils d'exécution)."""
    fait = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--choisir", genre],
                          stdout=subprocess.PIPE, stdin=subprocess.DEVNULL,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return fait.stdout.decode("utf-8").strip()


# ---------------------------------------------------------------- données

def refuser_essai(corps):
    """Une page ouverte avant la fin des essais à blanc demande encore « essai » : ne rien enregistrer pour de vrai à sa place."""
    if corps.get("essai"):
        raise Erreur("Les essais n'existent plus : recharge la page.")


class Cockpit:
    def __init__(self, sortie):
        self.releve = Releve(sortie)
        self.ecriture = threading.Lock()
        self.calculs = threading.Semaphore(2)  # calculs simultanés
        self.demande = 0                       # dernière demande de calcul reçue
        self.cache = {}
        self.adresse = ""                      # http://127.0.0.1:port/, posée au démarrage

    def etat(self):
        listes, listings, cartes = scrap.lire_listes(), scrap.lire_listings(), []
        noms = {c["lien"]: c["nom"] for x in listes.values() for c in x["cartes"] or []}
        entieres = scrap.cartes_entieres(listes)
        for lien, nom in noms.items():
            lignes = listings.get(lien) or [{}]
            prix = [float(x["Prix"].replace(",", ".")) for x in lignes
                    if x.get("Vendeur") and x["Conforme"].strip().lower() == "oui"]
            cartes.append({
                "lien": lien, "nom": nom, "offres": len(prix), "prix": min(prix) if prix else None,
                "releve": lignes[0].get("Relevé le") or "", "recente": scrap.a_jour(lignes, lien in entieres)})
        optimiseur = charger("2_optimiser_panier.py")
        return {
            "cartes": cartes,
            "listes": [{"cle": cle, "nom": x["nom"], "source": x["source"], "wants": bool(scrap.id_wants(x["source"])),
                        "tout_lire": scrap.tout_lire(x),
                        "cartes": None if x["cartes"] is None else [[c["lien"], c["quantite"]] for c in x["cartes"]]}
                       for cle, x in listes.items()],
            "modes": [{"cle": k, "nom": v[0], "aide": v[1]} for k, v in optimiseur.MODES.items()],
            "ventes_nouveau": optimiseur.VENTES_NOUVEAU, "perime": version() != VERSION,
            "lettre": scrap.prix_lettre(), "reglages": self.reglages(),
            "vacances": lieux.en_vacances((x.get("Vendeur"), x.get("Relevé le")) for l in listings.values() for x in l),
        }

    def reglages(self):
        """Réglages personnels, et l'état des tarifs de port vers ce pays."""
        r, ports = lieux.lire(), lieux.lire_ports()
        return {**r, "liste": [[p, n, fr] for p, (n, fr) in lieux.PAYS.items()], "ports": {"date": ports["date"], "pays": len(ports["pays"])},
                "numero": lieux.PAYS[r["pays"]][0]}

    def regler(self, corps):
        if self.releve.en_cours:
            raise Erreur("Attends la fin du travail en cours pour changer ces réglages.")
        try:
            lieux.enregistrer(corps)
        except ValueError as e:
            raise Erreur(str(e))
        self.cache.clear()
        return self.reglages()

    def charger_ports(self, _):
        with self.ecriture:
            ports, echecs = lieux.charger_ports()
        self.cache.clear()
        if not ports["pays"]:
            raise Erreur("Tarifs introuvables : le site d'aide de Cardmarket ne répond pas. Réessaie plus tard, ou saisis-les à la main.")
        return {**self.reglages(), "echecs": echecs}

    def ports(self, corps):
        """La grille d'un pays ; avec « lignes », l'enregistre."""
        pays, lignes = str(corps.get("pays") or ""), []
        if "lignes" in corps:
            for x in corps["lignes"] or []:
                envoi = str(x.get("envoi") or "").strip()[:80]
                try:
                    cartes, valeur, prix = int(x["cartes"]), *(float(str(x[k] or 0).replace(",", ".")) for k in ("valeur", "prix"))
                except (KeyError, TypeError, ValueError):
                    raise Erreur(f"Montant ou nombre de cartes invalide : {envoi or 'ligne sans nom'}")
                if not envoi or cartes < 1 or not 0 <= prix < 1000 or valeur < 0:
                    raise Erreur(f"Ligne invalide : {envoi or 'sans nom'}")
                lignes.append([envoi, cartes, bool(x.get("suivi")), min(valeur or lieux.SANS_PLAFOND, lieux.SANS_PLAFOND), round(prix, 2)])
            try:
                with self.ecriture:
                    lieux.enregistrer_port(pays, lignes)
            except ValueError as e:
                raise Erreur(str(e))
            self.cache.clear()
        p = lieux.lire_ports()
        return {"pays": pays, "date": p["date"], "manuel": pays in p["manuels"], "lignes": [
            {"envoi": e, "cartes": n, "suivi": s, "valeur": "" if v >= lieux.SANS_PLAFOND else v, "prix": c} for e, n, s, v, c in p["pays"].get(pays, [])]}

    def choisir_langue(self, corps):
        if corps.get("langue") not in ("fr", "en"):
            raise Erreur("Demande illisible.")
        (DOSSIER / "langue.txt").write_text(corps["langue"], encoding="utf-8")
        return {"ok": True}

    def ajouter_liste(self, corps):
        """Ajoute une liste. Un fichier est lu tout de suite, une liste Wants au moment du relevé."""
        try:
            source, cartes = scrap.verifier_source(str(corps.get("source") or "")), None
            if not scrap.id_wants(source):
                cartes = scrap.lire_source(Path(source))[0]
        except Exception as e:
            raise Erreur(f"Source illisible : {e}")
        if cartes == []:
            raise Erreur("Aucune URL de carte à l'unité trouvée dans cette source.")
        cle = scrap.cle_liste(source)
        if cle in scrap.lire_listes():
            raise Erreur("Cette liste est déjà dans le cockpit.")
        scrap.noter_liste(source, cartes)
        return {"cle": cle, "cartes": None if cartes is None else len(cartes)}

    def modifier_liste(self, corps):
        """Renomme une liste, choisit les offres à y lire, ou la retire du cockpit."""
        cle, nom = str(corps.get("cle") or ""), str(corps.get("nom") or "").strip()[:80]
        if corps.get("retirer") and self.releve.en_cours:
            raise Erreur("Attends la fin du relevé pour retirer une liste.")

        def action(listes):
            if cle not in listes:
                raise Erreur("Cette liste n'est plus dans le cockpit.")
            if corps.get("retirer"):
                del listes[cle]
            elif isinstance(corps.get("tout_lire"), bool):
                listes[cle]["tout_lire"] = corps["tout_lire"]
            elif nom:
                listes[cle].update(nom=nom, nom_choisi=True)
            else:
                raise Erreur("Donne un nom à la liste.")
        scrap.modifier_listes(action)
        return {"ok": True}

    def retirer_wants(self, corps):
        """Supprime des cartes de mes listes Wants, sur Cardmarket."""
        if sys.platform != "win32":
            raise Erreur("Les listes ne se modifient que sous Windows.")
        try:
            delai = min(600, max(10, int(corps.get("delai") or scrap.DELAI_ALERTE)))
            voulues = {scrap.chemin_de(str(c)) for c in corps["cartes"]} - {""}
        except (KeyError, TypeError, ValueError):
            raise Erreur("Demande illisible.")
        demandes = {}
        for cle, liste in scrap.lire_listes().items():
            cartes = {scrap.chemin_de(c["lien"]): c["nom"] for c in liste["cartes"] or [] if scrap.chemin_de(c["lien"]) in voulues}
            if cartes and scrap.id_wants(liste["source"]):
                demandes[scrap.id_wants(liste["source"])] = liste["nom"], cartes
        if not demandes:
            raise Erreur("Aucune de ces cartes n'est dans une liste Wants de Cardmarket.")
        self.releve.alleger_listes(demandes, self.adresse if corps.get("fond", True) else "", delai)
        return self.releve.etat()

    def lancer_releve(self, corps):
        listes = scrap.lire_listes()
        sources = [listes[c]["source"] for c in corps.get("listes") or [] if c in listes]
        if not sources:
            raise Erreur("Coche au moins une liste.")
        for s in sources:
            try:
                scrap.verifier_source(s)
            except ValueError as e:
                raise Erreur(str(e))
        try:
            delai = min(600, max(10, int(corps.get("delai") or scrap.DELAI_ALERTE)))
        except (TypeError, ValueError):
            raise Erreur("Délai illisible.")
        self.releve.relever(sources, bool(corps.get("tout")), bool(corps.get("manuel")),
                            self.adresse if corps.get("fond") else "", delai, [str(x) for x in corps.get("sauf") or []])
        return self.releve.etat()

    def remplir_panier(self, corps):
        """Ajoute les cartes choisies au panier Cardmarket, sans rien commander."""
        if sys.platform != "win32":
            raise Erreur("L'ajout automatique ne marche que sous Windows.")
        optimiseur, articles = charger("2_optimiser_panier.py"), []
        try:
            corrections = optimiseur.lire_corrections()
        except SystemExit as e:
            raise Erreur(str(e))
        for a in corps.get("articles") or []:
            try:
                article = scrap.Article(str(a["cle"]), str(a["nom"]), str(a["lien"]), str(a["vendeur"]), str(a["etat"]),
                                        str(a["langue"]), bool(a["reverse"]), float(a["prix"]), int(a["quantite"]))
            except (KeyError, TypeError, ValueError):
                raise Erreur("Carte illisible dans le panier.")
            # sur le site, l'offre porte toujours l'état annoncé par le vendeur
            article.etat = optimiseur.etat_annonce(corrections, article.vendeur, article.url, article.etat, article.langue, article.reverse, article.prix)
            if (not re.match(r"https://www\.cardmarket\.com/\w\w/Pokemon/Products/Singles/[^/?#]+/[^/?#]+", article.url)
                    or not re.fullmatch(r"[\w.\-]+", article.vendeur) or not 1 <= article.quantite <= 50):
                raise Erreur(f"Carte refusée : {article.nom} chez {article.vendeur}")
            articles.append(article)
        if not articles:
            raise Erreur("Aucune carte à ajouter.")
        try:
            delai = min(600, max(10, int(corps.get("delai") or scrap.DELAI_ALERTE)))
        except (TypeError, ValueError):
            raise Erreur("Demande illisible.")
        self.releve.remplir(articles, self.adresse if corps.get("fond", True) else "", delai)
        return self.releve.etat()

    def tableau_ventes(self):
        try:
            return ventes.tableau()
        except ValueError as e:
            raise Erreur(str(e))

    def regler_ventes(self, corps):
        with self.ecriture:
            try:
                ventes.enregistrer_reglages(corps)
            except (KeyError, TypeError, ValueError, AttributeError):
                raise Erreur("Réglage illisible.")
        return self.tableau_ventes()

    def preparer_photo(self, corps):
        with self.ecriture:
            try:
                return {"photo": ventes.preparer_photo(corps["n"], corps["date"], corps["image"])}
            except (KeyError, TypeError, ValueError) as e:
                raise Erreur(str(e) if type(e) is ValueError else "Demande illisible.")
            except OSError:
                raise Erreur("La photo n'a pas pu être enregistrée : vérifie la place sur le disque, puis réessaie.")

    def noter_photo(self, corps):
        with self.ecriture:
            if self.releve.en_cours:
                raise Erreur("Attends la fin du travail en cours.")
            try:
                ventes.noter_photo(corps["n"], corps["date"])
            except (KeyError, TypeError, ValueError) as e:
                raise Erreur(str(e) if type(e) is ValueError else "Demande illisible.")
        return {"ok": True}

    def lancer_ventes(self, corps):
        """Relève mes offres et leur marché, ou modifie les prix choisis dans la page."""
        if sys.platform != "win32":
            raise Erreur("Les ventes ne se pilotent que sous Windows.")
        refuser_essai(corps)
        etapes = corps.get("etapes")
        if etapes not in (["stock"], ["marche"], ["stock", "marche"], ["prix"], ["stock", "marche", "auto"]):
            raise Erreur("Étapes inconnues.")
        changements = []
        try:
            delai = min(600, max(10, int(corps.get("delai") or scrap.DELAI_ALERTE)))
            if etapes == ["prix"]:
                changements = ventes.verifier_changements(corps.get("changements") or [], str(corps.get("date") or ""))
                if not changements:
                    raise Erreur("Aucun prix à modifier.")
            elif etapes == ["marche"] and not ventes.STOCK.exists():
                raise Erreur("Lis d'abord tes offres.")
            elif "auto" in etapes and not ventes.tableau()["eprouve"]:
                raise Erreur("Modifie d'abord un prix à la main depuis le tableau : l'automatique s'ouvre après un premier succès.")
        except (KeyError, TypeError, ValueError) as e:
            raise Erreur(str(e) if isinstance(e, ValueError) else "Demande illisible.")
        self.releve.vendre("prix" if etapes == ["prix"] or "auto" in etapes else "ventes", etapes, bool(corps.get("tout")), changements,
                           self.adresse if corps.get("fond", True) else "", delai)
        return self.releve.etat()

    def tableau_envois(self):
        try:
            return envois.tableau()
        except ValueError as e:
            raise Erreur(str(e))

    def lancer_envois(self, corps):
        """Lit mes commandes vendues ; rien ne change sur le site."""
        if sys.platform != "win32":
            raise Erreur("Les ventes ne se pilotent que sous Windows.")
        try:
            delai = min(600, max(10, int(corps.get("delai") or scrap.DELAI_ALERTE)))
        except (TypeError, ValueError):
            raise Erreur("Demande illisible.")
        self.releve.lire_commandes(bool(corps.get("tout")), self.adresse if corps.get("fond", True) else "", delai)
        return self.releve.etat()

    def tableau_messages(self, corps):
        try:
            return messages.tableau(corps.get("cles") or [], scrap.lire_listings())
        except ValueError as e:
            raise Erreur(str(e))

    def regler_messages(self, corps):
        try:
            messages.regler(corps.get("langue"), corps.get("texte"), corps.get("vendeur"))
        except ValueError as e:
            raise Erreur(str(e))
        return {"ok": True}

    def noter_messages(self, corps):
        """Cartes demandées à la main, ou à redemander."""
        try:
            messages.noter([str(c)[:500] for c in corps.get("cartes") or []], "envoyé" if corps.get("envoye") else "")
        except ValueError as e:
            raise Erreur(str(e))
        return {"ok": True}

    def envoyer_messages(self, corps):
        if sys.platform != "win32":
            raise Erreur("Les messages ne partent que sous Windows.")
        refuser_essai(corps)
        try:
            delai = min(600, max(10, int(corps.get("delai") or scrap.DELAI_ALERTE)))
            liste = messages.verifier(corps.get("messages") or [])
        except (KeyError, TypeError, ValueError) as e:
            raise Erreur(str(e) if isinstance(e, ValueError) else "Demande illisible.")
        if not liste:
            raise Erreur("Aucun message à envoyer.")
        self.releve.ecrire_aux_vendeurs(liste, self.adresse if corps.get("fond", True) else "", delai)
        return self.releve.etat()

    def arreter_releve(self, corps):
        self.releve.stop.set()
        return self.releve.etat()

    def reprendre(self, corps):
        if self.releve.relais:
            self.releve.relais.reprendre.set()
        return self.releve.etat()

    def confirmer_connexion(self, corps):
        self.releve.connexion.confirmee.set()
        return self.releve.etat()

    def parcourir(self, corps):
        return {"chemin": choisir_chemin("dossier" if corps.get("genre") == "dossier" else "fichier")}

    def panier(self, corps):
        """Calcule une configuration. « tour » identifie la demande : une plus récente rend l'ancienne inutile."""
        tour = int(corps.get("tour") or 0)
        self.demande = max(self.demande, tour)
        def paires(nom):
            return tuple(sorted((str(lien), max(1, int(q))) for lien, q in corps.get(nom) or []))
        cartes = paires("cartes")
        reglages = dict(
            suivi=str(corps.get("suivi") or "prudent"),
            ventes_nouveau=max(0, int(corps.get("ventes_nouveau") or 0)),
            sans_nouveaux=bool(corps.get("sans_nouveaux")),
            max_vendeurs=max(0, int(corps.get("max_vendeurs") or 0)),
            exclus=tuple(sorted(str(v) for v in corps.get("exclus") or [])),
            cartes=tuple(lien for lien, _ in cartes), quantites=cartes, autres=paires("autres"))
        with self.calculs:
            if tour < self.demande:
                return {"perime": True}
            fichiers = [DOSSIER / n for n in ("listings.csv", "frais_port.csv", "vendeurs.csv", "corrections.json",
                                                    "vendeurs_exclus.txt", "reglages.json", "ports.json", "vacances.json")]
            cle = (tuple(reglages.items()), tuple(f.stat().st_mtime_ns if f.exists() else 0 for f in fichiers))
            if cle not in self.cache:
                optimiseur = charger("2_optimiser_panier.py")
                try:
                    res = optimiseur.resume(optimiseur.calculer(optimiseur.Config(**reglages), LIMITE_CALCUL))
                except (ValueError, SystemExit) as e:
                    raise Erreur(str(e))
                if len(self.cache) > 200:
                    self.cache.clear()
                self.cache[cle] = res
            return self.cache[cle]

    def affaires(self, corps):
        """Cherche les bonnes affaires selon les critères choisis dans la page."""
        optimiseur = charger("2_optimiser_panier.py")
        try:
            criteres = optimiseur.Criteres(
                euros=max(0.0, float(corps.get("euros") or 0)), pct=min(99.0, max(0.0, float(corps.get("pct") or 0))),
                appuis=max(1, int(corps.get("appuis") or 1)), prix_max=max(0.0, float(corps.get("prix_max") or 0)),
                signaux=tuple(str(s) for s in corps.get("signaux") or []),
                etat_max=max(1.0, float(corps.get("etat_max") or 1)),
                reverse_plus=max(0.0, float(corps.get("reverse_plus") or 0)),
                entre_reverses=bool(corps.get("entre_reverses")))
            return optimiseur.affaires(optimiseur.Config(
                suivi=str(corps.get("suivi") or "prudent"),
                ventes_nouveau=max(0, int(corps.get("ventes_nouveau") or 0))), criteres)
        except (TypeError, ValueError, SystemExit) as e:
            raise Erreur(str(e))

    def colis(self, corps):
        """Les colis à prendre et les cartes à attendre."""
        return self._acheter(corps, lambda o, config, reglages: o.colis(config, reglages))

    def nouveautes(self, corps):
        """Ce qui a changé depuis le relevé précédent, ou depuis quelques jours."""
        try:
            jours = min(3650, max(0, int(corps.get("jours") or 0)))
        except (TypeError, ValueError):
            raise Erreur("Période illisible.")
        return self._acheter(corps, lambda o, config, reglages: o.nouveautes(config, reglages, jours))

    def vendeur(self, corps):
        """Les cartes de tes listes chez un vendeur."""
        return self._acheter(corps, lambda o, config, reglages: o.vendeur(config, reglages, str(corps.get("vendeur") or "")))

    def fouille(self, corps):
        """Les annonces trouvées en fouillant un vendeur, avec leur avis."""
        return self._acheter(corps, lambda o, config, reglages: o.fouille(config, reglages, str(corps.get("vendeur") or "")))

    def lancer_fouille(self, corps):
        """Lit les annonces d'un vendeur qui passent les filtres choisis, puis leurs prix ailleurs."""
        if sys.platform != "win32":
            raise Erreur("La fouille ne marche que sous Windows.")
        vendeur = str(corps.get("vendeur") or "").strip()
        try:
            delai = min(600, max(10, int(corps.get("delai") or scrap.DELAI_ALERTE)))
            filtres = fouille.verifier_filtres(vendeur, corps.get("filtres") or {})
            sauf = [str(x) for x in corps.get("sauf") or []]
        except (TypeError, AttributeError):
            raise Erreur("Demande illisible.")
        except ValueError as e:
            raise Erreur("Demande illisible." if "could not convert" in str(e) or "invalid literal" in str(e) else str(e))
        self.releve.fouiller(vendeur, filtres, sauf, self.adresse if corps.get("fond", True) else "", delai)
        return self.releve.etat()

    def historique(self, corps):
        return charger("2_optimiser_panier.py").historique_carte(str(corps.get("lien") or ""))

    def _acheter(self, corps, calcul):
        """Lance un calcul du module Colis avec les réglages reçus de la page."""
        optimiseur = charger("2_optimiser_panier.py")
        try:
            defaut = optimiseur.ReglagesColis()
            def nombre(nom, mini, maxi):
                return min(maxi, max(mini, float(corps[nom]))) if corps.get(nom) is not None else getattr(defaut, nom)
            demandes = corps.get("bonus") or {}
            with self.calculs:
                return calcul(optimiseur, optimiseur.Config(
                    suivi=str(corps.get("suivi") or "prudent"), ventes_nouveau=max(0, int(corps.get("ventes_nouveau") or 0)),
                    sans_nouveaux=bool(corps.get("sans_nouveaux")), exclus=tuple(str(v) for v in corps.get("exclus") or []),
                    cartes=tuple(str(c) for c in corps.get("cartes") or [])), optimiseur.ReglagesColis(
                    bonus=tuple((e, min(20.0, max(0.1, float(demandes.get(e, b))))) for e, b in defaut.bonus),
                    affaire=nombre("affaire", 0, 95), ecart=nombre("ecart", 0, 1000), rabais=nombre("rabais", 0, 500),
                    fois=nombre("fois", 0, 100), gain=nombre("gain", 0, 1000), cartes_min=int(nombre("cartes_min", 1, 40)),
                    par_colis=int(nombre("par_colis", 1, 50)), budget=nombre("budget", 0, 100000), prix_max=nombre("prix_max", 0, 100000), prix_min=nombre("prix_min", 0, 100000),
                    etats=tuple(e for e in optimiseur.ETATS if e in (corps.get("etats") or [])),
                    reverses=corps.get("reverses") if corps.get("reverses") in ("sans", "seules") else "",
                    colis_max=int(nombre("colis_max", 0, 1000)),
                    plafonds=tuple((str(c), float(p)) for c, p in (corps.get("plafonds") or {}).items()),
                    gardes=tuple({"vendeur": str(g["vendeur"]), "lignes": [{
                        **{k: str(x[k]) for k in ("carte", "lien", "etat", "langue")}, "reverse": bool(x["reverse"]),
                        "prix": float(x["prix"]), "quantite": max(1, int(x["quantite"])), "manuel": bool(x.get("manuel"))} for x in g["lignes"]],
                        "refusees": [{"lien": str(x["lien"]), "etat": str(x["etat"]), "reverse": bool(x["reverse"]), "prix": float(x["prix"])}
                                     for x in g.get("refusees") or []]}
                        for g in corps.get("gardes") or [])))
        except (KeyError, TypeError, ValueError, SystemExit) as e:
            raise Erreur(str(e))

    def chez(self, corps):
        """Les offres d'une carte chez les vendeurs de mes autres colis."""
        noms = [str(v)[:100] for v in corps.get("vendeurs") or []][:500]
        return self._acheter(corps, lambda o, config, reglages: o.chez(config, reglages, str(corps.get("lien") or ""), noms))

    def offres_cartes(self, corps):
        """Les offres les moins chères de chaque carte des listes."""
        return self._acheter(corps, lambda o, config, reglages: o.offres_cartes(config, reglages))

    def autour(self, corps):
        """Le meilleur colis à construire autour d'une carte, chez chaque vendeur qui l'a."""
        etats = [str(e) for e in corps.get("etats_carte") or []]
        return self._acheter(corps, lambda o, config, reglages: o.autour(config, reglages, str(corps.get("lien") or ""), etats))

    def vacances(self, corps):
        """Oublie les vacances d'un vendeur : ses offres comptent de nouveau."""
        with self.ecriture:
            lieux.noter_vacances(str(corps.get("vendeur") or "")[:100], False)
        return {"ok": True}

    def corrections(self):
        try:
            return {"corrections": charger("2_optimiser_panier.py").lire_corrections()}
        except SystemExit as e:
            raise Erreur(str(e))

    def vendues(self):
        """Les offres jugées à la main qui ne sont plus au relevé. Sans certitude (carte pas relevée, vendeur en vacances, lecture arrêtée avant), rien."""
        par, listings = {}, scrap.lire_listings()
        for lien, lignes in listings.items():
            if lignes and lignes[0].get("Relevé le"):
                par.setdefault(lien.split("?")[0], []).extend(lignes)
        absents, finies = {v.lower() for v in lieux.en_vacances((x.get("Vendeur"), x.get("Relevé le")) for l in listings.values() for x in l)}, []
        for c in self.corrections()["corrections"]:
            lignes = par.get(c["lien"].split("?")[0])
            if not lignes or c["vendeur"].lower() in absents:
                continue
            prix = [float(x["Prix"].replace(",", ".")) for x in lignes if x.get("Prix")]
            if any(scrap.est_coupee([x]) for x in lignes[:1]) and prix and c["prix"] >= max(prix):
                continue
            if not any(x["Vendeur"].lower() == c["vendeur"].lower() and x["Etat"] == c["etat"] and x["Langue"] == c["langue"]
                       and (x["Reverse"] == "oui") == bool(c["reverse"]) for x in lignes if x.get("Vendeur")):
                finies.append(c)
        return {"vendues": finies}

    def corriger(self, corps):
        """Écarte une offre, corrige son état, le confirme, ou annule une correction (avis vide)."""
        optimiseur = charger("2_optimiser_panier.py")
        try:
            avis, prix = str(corps.get("avis") or ""), float(corps["prix"])
            textes = [str(corps[k])[:300] for k in ("vendeur", "nom", "lien", "etat", "langue")]
        except (KeyError, TypeError, ValueError):
            raise Erreur("Offre illisible.")
        if avis not in ("", "ecarter", "ok", *optimiseur.ETATS):
            raise Erreur("Correction inconnue.")
        with self.ecriture:
            try:
                return {"corrections": optimiseur.corriger(*textes, bool(corps.get("reverse")), prix, avis, str(corps.get("annonce") or ""))}
            except PermissionError:
                raise Erreur("corrections.json est utilisé par un autre programme : réessaie.")
            except SystemExit as e:
                raise Erreur(str(e))

    def vendeurs(self):
        optimiseur = charger("2_optimiser_panier.py")
        corrections, tous = optimiseur.lire_vendeurs(), {}
        for lignes in scrap.lire_listings().values():
            for x in lignes:
                if x["Vendeur"]:
                    v = tous.setdefault(x["Vendeur"].lower(), {
                        "nom": x["Vendeur"], "ventes": x.get("Ventes") or "", "cartes": 0,
                        "suivi": (x.get("Suivi seul") or "") == "oui", "pays": x.get("Pays") or lieux.FRANCE})
                    v["cartes"] += 1
        for v, nouveau in corrections.items():
            tous.setdefault(v, {"nom": v, "ventes": "", "cartes": 0, "suivi": False, "pays": ""})["correction"] = nouveau
        return {"vendeurs": sorted(tous.values(), key=lambda v: (-v["cartes"], v["nom"].lower()))}

    def corriger_vendeur(self, corps):
        nom, nouveau = str(corps.get("vendeur") or "").strip().lower(), corps.get("nouveau")
        if not nom or re.search(r"[;\r\n]", nom) or nouveau not in (True, False, None):
            raise Erreur("Correction de vendeur invalide.")
        optimiseur = charger("2_optimiser_panier.py")
        with self.ecriture:
            corrections = optimiseur.lire_vendeurs()
            corrections.pop(nom, None)
            if nouveau is not None:
                corrections[nom] = nouveau
            try:
                optimiseur.ecrire_vendeurs(corrections)
            except PermissionError:
                raise Erreur("Ferme vendeurs.csv dans Excel, puis réessaie.")
        return {"ok": True}

    def frais(self):
        optimiseur = charger("2_optimiser_panier.py")
        try:
            optimiseur.lire_frais()            # crée la grille au besoin et la vérifie
        except SystemExit as e:
            raise Erreur(str(e))
        lignes = optimiseur.FRAIS_CSV.read_text(encoding="utf-8-sig").splitlines()[1:]
        return {"frais": [dict(zip(("envoi", "cartes", "suivi", "timbre", "emballage"), x.split(";")))
                          for x in lignes if x.strip()]}

    def enregistrer_frais(self, corps):
        optimiseur, lignes = charger("2_optimiser_panier.py"), []
        for x in corps.get("frais") or []:
            envoi = str(x.get("envoi") or "").strip()
            try:
                cartes = int(x["cartes"])
                montants = [float(str(x[k]).replace(",", ".")) for k in ("timbre", "emballage")]
            except (KeyError, ValueError):
                raise Erreur(f"Montant ou nombre de cartes invalide : {envoi or 'ligne sans nom'}")
            if not envoi or re.search(r"[;\r\n\"]", envoi) or cartes < 1 or not all(0 <= m < 1000 for m in montants):
                raise Erreur(f"Ligne invalide : {envoi or 'sans nom'}")
            lignes.append(";".join([envoi, str(cartes), "oui" if x.get("suivi") in (True, "oui") else "non",
                                    *(f"{m:.2f}".replace(".", ",") for m in montants)]))
        if not any(";oui;" in x for x in lignes):
            raise Erreur("Garde au moins un envoi suivi : il est obligatoire au-delà de 25 €.")
        with self.ecriture:
            try:
                optimiseur.FRAIS_CSV.write_text(
                    "\n".join([optimiseur.FRAIS_DEFAUT.splitlines()[0], *lignes]) + "\n", encoding="utf-8-sig")
            except PermissionError:
                raise Erreur("Ferme frais_port.csv dans Excel, puis réessaie.")
        return self.frais()


# ---------------------------------------------------------------- serveur

class Requete(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    cockpit = None                             # posé au démarrage

    def log_message(self, *_):
        pass

    def envoyer(self, code, contenu, genre="application/json; charset=utf-8", vers=None):
        brut = contenu if isinstance(contenu, bytes) else json.dumps(contenu, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", genre)
        self.send_header("Content-Length", str(len(brut)))
        if vers:
            self.send_header("Location", vers)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'self' 'unsafe-inline'; frame-ancestors 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(brut)

    def autorisee(self):
        """Refuse les requêtes qu'un autre site ouvert dans le navigateur pourrait envoyer ici."""
        port = self.server.server_address[1]
        hotes = {f"127.0.0.1:{port}", f"localhost:{port}"}
        origine = self.headers.get("Origin")
        return self.headers.get("Host") in hotes and (
            origine is None or origine in {f"http://{h}" for h in hotes})

    def traiter(self, action, *arguments):
        self.server.derniere_requete = time.monotonic()
        try:
            self.envoyer(200, action(*arguments))
        except Erreur as e:
            self.envoyer(400, {"erreur": str(e)})
        except ConnectionError:
            pass                               # page fermée entre-temps
        except Exception as e:
            noter(traceback.format_exc())
            self.envoyer(500, {"erreur": f"Erreur inattendue : {e} (détail dans Panier/cockpit.log)"})

    def do_GET(self):
        if not self.autorisee():
            return self.envoyer(403, {"erreur": "Accès refusé."})
        chemin, _, requete = self.path.partition("?")
        c = self.cockpit
        if chemin == "/":
            return self.envoyer(200, (RACINE / "cockpit.html").read_bytes(), "text/html; charset=utf-8")
        if chemin == "/langue.js":
            choix = langue(self.headers.get("Accept-Language") or "")
            (DOSSIER / "langue.txt").write_text(choix, encoding="utf-8")     # les notifications suivent la page
            textes = (RACINE / "anglais.json").read_text(encoding="utf-8") if choix == "en" else "{}"
            return self.envoyer(200, f'const LANGUE = "{choix}", ANGLAIS = {textes};'.encode("utf-8"), "text/javascript; charset=utf-8")
        if chemin.startswith("/relais"):
            self.server.derniere_requete = time.monotonic()
            cible = c.releve.relais.cible if c.releve.relais and c.releve.en_cours else ""
            if chemin == "/relais/suivante" and cible.startswith("https://www.cardmarket.com/"):
                return self.envoyer(302, b"", "text/html; charset=utf-8", cible)
            return self.envoyer(200, (PAGE_RELAIS % (scrap.TITRE_RELAIS, *map(traduire, TEXTES_RELAIS))).encode("utf-8"), "text/html; charset=utf-8")
        if re.fullmatch(r"/photos/[\w-]+\.jpg", chemin, re.A):
            try:
                return self.envoyer(200, (ventes.PHOTOS / chemin.rsplit("/", 1)[1]).read_bytes(), "image/jpeg")
            except OSError:
                return self.envoyer(404, {"erreur": "Page inconnue."})
        if chemin == "/logos/expicons.png":
            try:
                return self.envoyer(200, logos.IMAGE.read_bytes(), "image/png")
            except OSError:
                return self.envoyer(404, {"erreur": "Page inconnue."})
        if chemin == "/api/ping":
            return self.traiter(lambda: {"cockpit": str(RACINE), "version": VERSION})
        if chemin == "/api/releve":
            m = re.search(r"depuis=(\d+)", requete)
            return self.traiter(c.releve.etat, int(m.group(1)) if m else 0)
        actions = {"/api/etat": c.etat, "/api/vendeurs": c.vendeurs, "/api/frais": c.frais, "/api/corrections": c.corrections, "/api/vendues": c.vendues, "/api/ventes": c.tableau_ventes,
                   "/api/envois": c.tableau_envois, "/api/logos": lambda: {"positions": logos.positions()}}
        if chemin in actions:
            return self.traiter(actions[chemin])
        self.envoyer(404, {"erreur": "Page inconnue."})

    def do_POST(self):
        taille = int(self.headers.get("Content-Length") or 0)
        if not self.autorisee() or self.headers.get_content_type() != "application/json" or taille > 5_000_000:
            self.close_connection = True
            return self.envoyer(403, {"erreur": "Accès refusé."})
        try:
            corps = json.loads(self.rfile.read(taille) or b"{}")
            assert isinstance(corps, dict)
        except (ValueError, AssertionError):
            return self.envoyer(400, {"erreur": "Requête illisible."})
        c = self.cockpit
        actions = {"/api/listes": c.ajouter_liste, "/api/listes/retirer": c.retirer_wants, "/api/liste": c.modifier_liste, "/api/releve": c.lancer_releve,
                   "/api/remplir": c.remplir_panier, "/api/ventes/lancer": c.lancer_ventes, "/api/ventes/reglages": c.regler_ventes,
                   "/api/envois/lancer": c.lancer_envois,
                   "/api/photos/preparer": c.preparer_photo, "/api/photos/noter": c.noter_photo,
                   "/api/messages": c.tableau_messages, "/api/messages/regler": c.regler_messages, "/api/messages/noter": c.noter_messages,
                   "/api/messages/envoyer": c.envoyer_messages, "/api/releve/stop": c.arreter_releve,
                   "/api/releve/reprendre": c.reprendre,
                   "/api/releve/connecte": c.confirmer_connexion, "/api/parcourir": c.parcourir, "/api/panier": c.panier,
                   "/api/affaires": c.affaires, "/api/colis": c.colis, "/api/vendeur": c.vendeur, "/api/fouille": c.fouille, "/api/fouille/lancer": c.lancer_fouille, "/api/chez": c.chez, "/api/autour": c.autour, "/api/cartes": c.offres_cartes, "/api/vacances": c.vacances, "/api/nouveautes": c.nouveautes, "/api/historique": c.historique, "/api/correction": c.corriger,
                   "/api/vendeurs": c.corriger_vendeur, "/api/frais": c.enregistrer_frais, "/api/quitter": self.quitter,
                   "/api/redemarrer": self.redemarrer, "/api/langue": c.choisir_langue, "/api/reglages": c.regler,
                   "/api/ports": c.ports, "/api/ports/charger": c.charger_ports}
        if self.path in actions:
            return self.traiter(actions[self.path], corps)
        self.envoyer(404, {"erreur": "Page inconnue."})

    def quitter(self, _):
        if self.cockpit.releve.en_cours:
            raise Erreur("Arrête d'abord le relevé ou l'ajout au panier en cours.")
        threading.Timer(0.5, self.server.shutdown).start()
        return {"ok": True}

    def redemarrer(self, corps):
        """Relance le programme, sur le même port : la page n'a plus qu'à se recharger."""
        resultat = self.quitter(corps)
        self.server.relancer = True
        return resultat


class Serveur(ThreadingHTTPServer):
    daemon_threads = True
    relancer = False
    allow_reuse_address = False                # sous Windows, True laisserait deux cockpits sur le même port


def deja_ouvert(port):
    """Version de ce cockpit s'il tourne déjà sur ce port, sinon None ("" pour les premières versions)."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=2) as r:
            reponse = json.load(r)
        return reponse.get("version", "") if reponse.get("cockpit") == str(RACINE) else None
    except (OSError, ValueError, AttributeError):
        return None


def arreter(port):
    """Arrête le cockpit d'une ancienne version. Faux s'il refuse (relevé en cours)."""
    demande = urllib.request.Request(f"http://127.0.0.1:{port}/api/quitter", data=b"{}",
                                     headers={"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(demande, timeout=5).close()
    except OSError:
        return False
    fin = time.monotonic() + 15
    while deja_ouvert(port) is not None:
        if time.monotonic() > fin:
            return False
        time.sleep(0.3)
    return True


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--sans-navigateur", action="store_true", help="n'ouvre pas la page")
    ap.add_argument("--choisir", choices=("fichier", "dossier"), help=argparse.SUPPRESS)
    args = ap.parse_args()
    if args.choisir:
        sys.stdout.buffer.write((scrap.parcourir(args.choisir == "dossier") or "").encode("utf-8"))
        return
    DOSSIER.mkdir(exist_ok=True)
    sys.stdout = Sortie(sys.stdout)
    serveur = None
    for port in range(args.port, args.port + 10):
        ouvert = deja_ouvert(port)
        if ouvert is not None and (ouvert == VERSION or not arreter(port)):
            break
        for _ in range(10 if ouvert is not None else 1):       # l'ancien met un instant à libérer le port
            try:
                serveur = Serveur(("127.0.0.1", port), Requete)
                break
            except OSError:                    # port pris par un autre programme
                time.sleep(0.3)
        if serveur:
            break
    else:
        raise SystemExit("Aucun port libre pour le cockpit.")
    adresse = f"http://127.0.0.1:{port}/"
    if not args.sans_navigateur:
        webbrowser.open(adresse)
    if not serveur:
        return
    print(f"Cockpit : {adresse}")
    scrap.noter_historique(scrap.lire_listings())      # point de départ de l'historique : le relevé déjà fait
    Requete.cockpit = Cockpit(sys.stdout)
    Requete.cockpit.adresse = adresse
    serveur.derniere_requete = time.monotonic()

    def surveiller():
        while time.monotonic() - serveur.derniere_requete < INACTIVITE or Requete.cockpit.releve.en_cours:
            time.sleep(30)
        serveur.shutdown()
    threading.Thread(target=surveiller, daemon=True).start()
    try:
        serveur.serve_forever()
    except KeyboardInterrupt:
        pass
    serveur.server_close()
    if serveur.relancer:
        subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--port", str(port), "--sans-navigateur"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        noter(traceback.format_exc())
        raise
