# Cockpit cartes

[English](README.md) · **Français**

Un cockpit local pour acheter et vendre ses cartes Pokémon au bon prix sur Cardmarket.

Il relève les offres de tes listes Wants, calcule le panier le moins cher port compris, repère les bonnes affaires et tient à jour les prix de tes propres ventes. Tout tourne sur ton PC : la page s'ouvre dans ton navigateur, et son serveur n'écoute que sur `127.0.0.1`.

![Colis à prendre : les commandes qui valent le coup, port compris](docs/images/fr/colis.png)

*Les captures montrent des données inventées.*

## Ce qu'il fait

**Pour acheter**

- **Panier d'une liste** : l'achat le moins cher pour les cartes choisies, en répartissant les vendeurs et les frais de port.
- **Colis à prendre** : les commandes qui valent le coup aujourd'hui, et un prix cible pour les cartes à attendre.
- **Bonnes affaires** : les prix qui décrochent du marché, et un avis sur les autres cartes du même vendeur.
- **Nouveautés** : ce qui a changé entre deux relevés, et l'historique des prix de chaque carte.
- **Partir d'une carte** : pour une carte que tu veux absolument, chaque vendeur qui l'a, les cartes de tes listes à prendre avec elle pour amortir le port, et ce qu'elle te coûte alors.
- **Un vendeur** : toutes ses offres pour les cartes de tes listes, leur place face aux autres vendeurs et le colis où se trouve chaque carte.
- **Messages** : une demande de photo toute prête pour chaque carte « à vérifier », dans la langue du vendeur.
- **Écartés** : les cartes, offres et vendeurs que tu as mis de côté, à annuler en un clic.

**Pour vendre**

- **Mes ventes** : compare chacune de tes offres au marché, conseille un prix et le modifie sur le site.
- **Photos** : repère tes offres chères sans photo et prépare l'image à ajouter, recto et verso côte à côte.
- **Envois** : lit tes commandes non payées, payées et envoyées, et range leurs cartes par extension, normales puis Reverse, par numéro.

**Pour régler**

- **Listes et relevé** : tes listes Wants et la lecture des offres, en arrière-plan après la première carte.
- **Vendeurs et port** : les nouveaux vendeurs et les frais de port, pays par pays.
- **Réglages** : ton pseudo, ton pays, et si tu acceptes les vendeurs étrangers.

L'interface existe en français et en anglais. Le choix se fait en bas du menu.

## Installation

Il faut Windows, Python 3.12 et un navigateur connecté à ton compte Cardmarket. Le programme est testé avec Edge.

```powershell
git clone https://github.com/watimica06-max/Cardmarket-ScrappingTool.git
```

```powershell
cd Cardmarket-ScrappingTool
```

```powershell
python -m pip install -r requirements.txt
```

Double-clique ensuite sur `Cardmarket.bat`. Sans Git, utilise le bouton **Code** puis **Download ZIP**.

## Réglages personnels

Ouvre **Réglages** avant ton premier relevé.

- **Mon pseudo** : tes propres offres ne te sont jamais proposées à l'achat.
- **Mon pays** : la France par défaut. Il sert à filtrer les vendeurs et à calculer le port.
- **Vendeurs acceptés** : ton pays seulement, ou tous les pays.
- **Charger les tarifs officiels** : lit les frais de port vers ton pays sur la [page d'aide de Cardmarket](https://help.cardmarket.com/fr/ShippingCosts), pour une trentaine de pays. C'est nécessaire pour acheter à l'étranger, ou si tu n'es pas en France.

Tu peux corriger chaque grille dans **Vendeurs et port**. Après un passage à l'international, relance un relevé : les offres étrangères n'étaient pas gardées.

## Premier achat

1. Dans **Listes et relevé**, colle le lien d'une liste Wants, coche-la, choisis **Mettre à jour** et clique sur **Lancer le relevé**.
2. Cardmarket s'ouvre. Connecte-toi si besoin et reste devant l'écran pour la première carte.
3. Une notification te dit quand tu peux faire autre chose. Une autre te rappelle si une page bloque.
4. Ouvre **Colis à prendre** pour partir des bons plans, ou **Panier d'une liste** pour acheter une liste précise.

![Panier : le total le moins cher selon le mode de suivi](docs/images/fr/panier.png)

Dans **Colis à prendre**, **Garder ce colis** retient les colis que tu comptes commander, et un filtre affiche seulement ceux-là ou ceux qui restent à décider. Un nouveau calcul ne modifie pas un colis gardé. S'il trouve mieux, il montre les cartes concernées et l'écart de prix, et tu choisis entre ton colis et la proposition.

Clique sur le nom d'un vendeur pour voir ses autres cartes. **Ajouter au colis** force une carte dans son colis, puis **Relancer le calcul** réorganise les autres colis autour.

Une carte complète un colis si elle coûte au moins 10 % de moins que la même carte ailleurs, au même état ou mieux, port compris. Si un exemplaire en moins bon état est plus avantageux, elle n'est pas ajoutée d'office : la page du vendeur l'affiche **À toi de trancher** et explique pourquoi. Un lien sur chaque colis indique combien de cartes attendent ta décision.

Le cockpit peut ajouter les cartes d'un colis, ou de tous les colis sélectionnés, à ton panier Cardmarket, en arrière-plan après la première page. Il en profite pour mettre à jour les prix relevés des cartes ouvertes. Il ne passe jamais la commande.

Si une photo ou un message du vendeur change la donne, le menu **Corriger** écarte l'offre ou rectifie son état. La correction vaut partout et reste après un nouveau relevé. En attendant une réponse, **Marquer « à vérifier »** pose un repère sur l'offre, et un filtre montre les colis concernés.

![Nouveautés : les affaires apparues depuis le relevé précédent](docs/images/fr/nouveautes.png)

Sur chaque écran, le titre donne le résultat et **Mes règles** résume les réglages en cours : **Modifier** les ouvre. Clique sur une carte pour voir son détail à droite. La ligne de points place son prix parmi les autres offres, de la moins chère à la plus chère.

Tes choix s'affichent aussitôt, mais les colis ne se recalculent qu'avec **Relancer le calcul** : tu peux en enchaîner plusieurs. **Ne pas acheter** met une carte de côté, ou la garde seulement jusqu'à un prix.

## Demander une photo aux vendeurs

1. Marque les cartes douteuses **« à vérifier »** : le module **Messages** prépare un message par vendeur, avec la liste des cartes.
2. La langue suit le pays du vendeur : français, allemand, espagnol ou italien, et anglais pour les autres pays. Tu peux la changer pour un vendeur.
3. Modifie le message par défaut de chaque langue, ou seulement celui d'un vendeur. `{prenom}` devient le prénom affiché par Cardmarket.
4. Clique sur **Envoyer** et confirme. Les cartes passent dans **En attente de réponse**, où tu corriges leur état quand la photo arrive.

Un message déjà présent dans la conversation n'est pas renvoyé, et tout s'arrête si le site ne confirme pas un envoi.

## Aligner ses prix de vente

1. Dans **Mes ventes**, clique sur **Mettre à jour** : le cockpit lit tes offres, puis la page de chaque carte.
2. Choisis les cartes à aligner : prix, extension, état, langue, rareté, Reverse.
3. Choisis le prix visé et les garde-fous. Une forte baisse ou une forte hausse passe dans **À vérifier**.
4. La première fois, coche une seule carte, clique sur **Modifier** et vérifie-la sur le site avant de continuer.

![Mes ventes : prix conseillés et garde-fous](docs/images/fr/ventes.png)

Une offre est comparée à la même carte, dans la même langue et dans le même état ou mieux. Au moment de changer un prix conseillé, le cockpit le revérifie avec les offres affichées ; si le marché a bougé, il ne change rien et te montre le nouveau conseil. Tu peux exclure une carte, lui fixer un prix minimum ou corriger le prix conseillé à la main. **Tout faire, prix compris**, dans **Autres actions**, se débloque après une première modification réussie.

La case Reverse de Cardmarket mélange plusieurs versions. Si un commentaire parle de « holo », « stamp » ou « flocon », une offre non cochée reste la carte normale, et tu tranches pour chaque offre cochée : normale, holo, stamp ou Reverse miroir.

Ce module est récent : commence par des cartes peu chères.

## Tes données

Le dossier `Panier` est créé au premier lancement. Il contient tes listes, les offres, les vendeurs, l'historique et tes réglages. Git l'ignore : il reste sur ton PC. Le programme ne demande jamais ton mot de passe, tu te connectes toi-même sur le site.

Pour ne jamais voir un vendeur, écris son pseudo dans `Panier/vendeurs_exclus.txt`, un par ligne.

## En cas de souci

| Problème | Solution |
|---|---|
| La fenêtre signale un module manquant | Relance `python -m pip install -r requirements.txt` |
| Le relevé est en pause | Règle la page dans le navigateur, puis clique sur **Reprendre** |
| La lecture automatique échoue | Coche **Faire Ctrl+S moi-même** dans **Listes et relevé** |
| Le cockpit ne répond plus | Relance `Cardmarket.bat` |

Le relevé s'appuie sur la mise en page de Cardmarket : si le site change, il peut falloir adapter `1_scrap_listings.py`.

## Fichiers

| Fichier | Rôle |
|---|---|
| `Cardmarket.bat` | Lance le cockpit |
| `cockpit.py` | Serveur local |
| `cockpit.html` | Page du cockpit |
| `anglais.json` | Traduction anglaise |
| `1_scrap_listings.py` | Relevé des offres et remplissage du panier Cardmarket |
| `2_optimiser_panier.py` | Calcul du panier, des colis et des bonnes affaires |
| `pays.py` | Réglages personnels, pays et frais de port |
| `3_ventes.py` | Lecture de tes offres, prix conseillés et modification sur le site |
| `4_messages.py` | Messages aux vendeurs : modèles, suivi et envoi |
| `5_envois.py` | Lecture de tes commandes vendues et liste des cartes à préparer |
| `logos.py`, `logos.json` | Place de chaque série dans l'image des logos de Cardmarket, téléchargée au premier usage et mise à jour toute seule |

---

Sous [licence MIT](LICENSE). Projet personnel, sans lien avec Cardmarket, Nintendo ou The Pokémon Company.
