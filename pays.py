"""
Réglages personnels communs à tous les scripts, et frais de port par pays du vendeur.

  Panier/reglages.json   ton pseudo, ton pays, et si tu achètes à l'étranger.
  Panier/frais_port.csv  la grille de France vers la France, modifiable à la main ou dans le cockpit.
  Panier/ports.json      les autres grilles : tarifs officiels de https://help.cardmarket.com/en/ShippingCosts,
                         vers ton pays, ou montants saisis dans le cockpit.
"""
import json
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

DOSSIER = Path(__file__).resolve().parent / "Panier"
API = "https://help.cardmarket.com/api/shippingCosts?locale=en&fromCountry={}&toCountry={}&preview=false"
FRANCE, MONDE = "France", "monde"
SANS_PLAFOND = 99_999.0

# nom affiché par Cardmarket en anglais -> (numéro du filtre sellerCountry, nom français)
PAYS = {
    "Austria": (1, "Autriche"), "Belgium": (2, "Belgique"), "Bulgaria": (3, "Bulgarie"), "Croatia": (35, "Croatie"),
    "Cyprus": (5, "Chypre"), "Czech Republic": (6, "République tchèque"), "Denmark": (8, "Danemark"), "Estonia": (9, "Estonie"),
    "Finland": (11, "Finlande"), "France": (12, "France"), "Germany": (7, "Allemagne"), "Greece": (14, "Grèce"),
    "Hungary": (15, "Hongrie"), "Iceland": (37, "Islande"), "Ireland": (16, "Irlande"), "Italy": (17, "Italie"),
    "Japan": (36, "Japon"), "Latvia": (21, "Lettonie"), "Liechtenstein": (18, "Liechtenstein"), "Lithuania": (19, "Lituanie"),
    "Luxembourg": (20, "Luxembourg"), "Malta": (22, "Malte"), "Netherlands": (23, "Pays-Bas"), "Norway": (24, "Norvège"),
    "Poland": (25, "Pologne"), "Portugal": (26, "Portugal"), "Romania": (27, "Roumanie"), "Singapore": (29, "Singapour"),
    "Slovakia": (31, "Slovaquie"), "Slovenia": (30, "Slovénie"), "Spain": (10, "Espagne"), "Sweden": (28, "Suède"),
    "Switzerland": (4, "Suisse"), "United Kingdom": (13, "Royaume-Uni"),
}
DEPART = {"pseudo": "", "pays": FRANCE, "international": False}
# poids maximum en grammes -> cartes : 4, 17 et 40 d'après Cardmarket ; au-delà, compté large
CARTES = [(1000, 400), (500, 200), (250, 100), (100, 40), (50, 17), (20, 4)]


# ---------------------------------------------------------------- réglages

def _lire(nom):
    try:
        d = json.loads((DOSSIER / nom).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _ecrire(nom, d):
    DOSSIER.mkdir(exist_ok=True)
    provisoire = DOSSIER / (nom + ".tmp")
    provisoire.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    for essai in range(20):                    # OneDrive ou l'antivirus peut tenir le fichier un instant
        try:
            provisoire.replace(DOSSIER / nom)
            return
        except PermissionError:
            time.sleep(0.1)
    raise ValueError(f"{nom} est utilisé par un autre programme : réessaie.")


def lire():
    r = {**DEPART, **{k: v for k, v in _lire("reglages.json").items() if k in DEPART}}
    return r if r["pays"] in PAYS else {**r, "pays": FRANCE}


def enregistrer(recus):
    """Garde les réglages reçus de la page. Lève ValueError s'ils sont illisibles."""
    r = lire()
    if "pseudo" in recus:
        r["pseudo"] = str(recus["pseudo"] or "").strip()[:60]
    if "pays" in recus:
        if recus["pays"] not in PAYS:
            raise ValueError("Pays inconnu.")
        r["pays"] = recus["pays"]
    if "international" in recus:
        r["international"] = bool(recus["international"])
    _ecrire("reglages.json", r)
    return r


# ---------------------------------------------------------------- vendeurs en vacances

FORMAT_VU = "%d/%m/%Y %H:%M"                   # celui de « Relevé le »


def lire_vacances():
    """{vendeur: date où son profil disait « On Vacation »}"""
    try:
        d = json.loads((DOSSIER / "vacances.json").read_text(encoding="utf-8"))
        return {str(v): q for v, q in d.items() if datetime.strptime(q, FORMAT_VU)}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def noter_vacances(vendeur, parti=True):
    d = {v: q for v, q in lire_vacances().items() if v.lower() != vendeur.lower()}
    if parti:
        d[vendeur] = datetime.now().strftime(FORMAT_VU)
    _ecrire("vacances.json", d)


def en_vacances(vus):
    """
    {vendeur: date} de ceux qui y sont encore. vus : (vendeur, « Relevé le ») de chaque offre relevée. Le site cache les offres d'un
    vendeur en vacances : une offre relevée après cette date prouve son retour.
    """
    partis = {v.lower(): (v, datetime.strptime(q, FORMAT_VU)) for v, q in lire_vacances().items()}
    for vendeur, releve in vus:
        p = partis.get((vendeur or "").lower())
        if p and releve and datetime.strptime(releve, FORMAT_VU) > p[1]:
            del partis[vendeur.lower()]
    return {v: q.strftime(FORMAT_VU) for v, q in partis.values()}


def zone(r=None):
    """Ce que couvre un relevé avec ces réglages : un pays, ou « monde »."""
    r = r or lire()
    return MONDE if r["international"] else r["pays"]


def accepte(pays, r):
    return r["international"] or pays.strip().lower() == r["pays"].lower()


def zone_lue(lignes, r=None):
    """Ce relevé couvre-t-il ce que demandent les réglages ? Un relevé d'avant ces réglages ne couvre que la France."""
    lue = lignes and lignes[0].get("Zone") or FRANCE
    return lue in (MONDE, zone(r))


def adresse(url, r=None):
    """
    L'adresse à ouvrir pour une carte. Celle des listes sert d'identifiant et contient toujours sellerCountry=12 :
    seul le filtre change, l'identifiant jamais.
    """
    if any(x in url for x in ("/Account/", "/Users/", "/Wants/")):      # une conversation, un profil, une liste : pas de filtre
        return url
    r = r or lire()
    avant, _, filtres = url.partition("?")
    reste = [p for p in filtres.split("&") if p and not p.lower().startswith("sellercountry=")]
    if not r["international"]:
        reste.insert(0, f"sellerCountry={PAYS[r['pays']][0]}")
    return avant + ("?" + "&".join(reste) if reste else "")


# ---------------------------------------------------------------- frais de port

def lire_ports():
    """{"destination", "date", "pays": {pays: [[envoi, cartes max, suivi, valeur max, prix]]}, "manuels": [pays]} vers mon pays."""
    p = _lire("ports.json")
    if p.get("destination") != lire()["pays"]:
        p = {}
    return {"destination": lire()["pays"], "date": p.get("date", ""), "pays": p.get("pays", {}), "manuels": p.get("manuels", [])}


def _montant(texte):
    """« 2.500,00 € » -> 2500.0"""
    return float("".join(c for c in str(texte) if c.isdigit() or c == ",").replace(",", "."))


def simplifier(lignes):
    """Retire les envois qu'un autre remplace toujours : au moins autant de cartes, de valeur et de suivi, sans coûter plus."""
    gardees = []
    for x in sorted(lignes, key=lambda x: (x[4], -x[3], -x[1], not x[2])):
        if not any(g[1] >= x[1] and g[3] >= x[3] and g[2] >= x[2] for g in gardees):
            gardees.append(x)
    return sorted(gardees, key=lambda x: (x[2], x[1], x[3]))


def tarifs(origine, destination):
    """Les envois officiels d'un pays à l'autre : [[envoi, cartes max, suivi, valeur max, prix emballage compris]]."""
    demande = urllib.request.Request(API.format(PAYS[origine][0], PAYS[destination][0]),
                                     headers={"User-Agent": "card-cockpit", "Accept": "application/json"})
    with urllib.request.urlopen(demande, timeout=20) as reponse:
        recus = json.load(reponse)
    lignes = []
    for x in recus:
        cartes = next((n for poids, n in CARTES if x["maxWeight"] >= poids), 0)
        if cartes and not x.get("isVirtual"):
            lignes.append([f"{x['name']} {x['maxWeight']} g", cartes, bool(x["isTracked"]),
                           min(SANS_PLAFOND, _montant(x["maxValue"])), _montant(x["price"])])
    return simplifier(lignes)


def charger_ports():
    """Relit les tarifs officiels vers mon pays, pays par pays. Garde les grilles saisies à la main. Renvoie (ports, pays en échec)."""
    p, echecs = lire_ports(), []

    def un(origine):
        try:
            return origine, tarifs(origine, p["destination"])
        except (OSError, ValueError, KeyError, TypeError):
            return origine, None

    voulus = [x for x in PAYS if x not in p["manuels"] and not (x == FRANCE == p["destination"])]     # France -> France : frais_port.csv
    with ThreadPoolExecutor(4) as fils:
        for origine, lignes in fils.map(un, voulus):
            if lignes is None:
                echecs.append(origine)
            elif lignes:
                p["pays"][origine] = lignes
            else:
                p["pays"].pop(origine, None)                           # pas d'envoi entre ces deux pays
    if len(echecs) < len(voulus):
        p["date"] = datetime.now().strftime("%d/%m/%Y %H:%M")
        _ecrire("ports.json", p)
    return p, echecs


def enregistrer_port(pays, lignes):
    """Grille d'un autre pays saisie à la main ; vide : on la retire, et le prochain chargement remet les tarifs officiels."""
    if pays not in PAYS:
        raise ValueError("Pays inconnu.")
    p = lire_ports()
    p["manuels"] = [x for x in p["manuels"] if x != pays] + ([pays] if lignes else [])
    if lignes:
        p["pays"][pays] = lignes
    else:
        p["pays"].pop(pays, None)
    _ecrire("ports.json", p)


def lettre_suivie(pays):
    """Le moins cher des envois suivis d'une carte depuis ce pays, ou None."""
    return min((x[4] for x in lire_ports()["pays"].get(pays, []) if x[2]), default=None)
