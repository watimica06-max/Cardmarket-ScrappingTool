# Cockpit cartes

Outil local pour préparer ses achats de cartes Pokémon sur Cardmarket : relever les offres de ses listes Wants, calculer le panier le moins cher port compris et repérer les bonnes affaires.

Tout tourne sur ton PC. Le cockpit s'ouvre dans le navigateur, mais son serveur n'écoute que sur `127.0.0.1`.

## Installation

Il faut Windows et Python 3.12.

```powershell
git clone https://github.com/watimica06-max/Cardmarket-ScrappingTool.git
```

```powershell
python -m pip install -r requirements.txt
```

La seconde commande se lance dans le dossier du projet. Double-clique ensuite sur `Cardmarket.bat`.

## Utilisation

1. **Listes et relevé** : ajoute le lien d'une ou plusieurs listes Wants, puis lance le relevé. Cardmarket s'ouvre dans ton navigateur ; connecte-toi si besoin. Reste devant l'écran pour la première carte ; la suite se fait en arrière-plan, et une notification te prévient s'il faut revenir.
2. **Panier** : choisis les cartes et le mode de suivi. Le calcul donne l'achat le moins cher, frais de port compris.
3. **Colis à prendre** : choisit les colis qui valent le coup aujourd'hui, port compris, et donne un prix cible aux cartes à attendre.
4. **Nouveautés** : ce qui a changé entre deux relevés (affaires apparues, prix baissés, offres parties) et l'historique des prix de chaque carte.
5. **Bonnes affaires** : cherche les prix qui décrochent du marché, compare les vendeurs d'une carte et donne un avis sur leurs autres cartes.
6. **Vendeurs** et **Frais de port** : corrige les nouveaux vendeurs et la grille des tarifs.

Après une photo ou un message du vendeur, le menu « Corriger » écarte une offre, rectifie son état ou le confirme. La correction vaut dans tous les modules et reste après un nouveau relevé.

Le cockpit peut ajouter les cartes choisies au panier Cardmarket. Il ne passe jamais la commande.

## Fichiers

| Fichier | Rôle |
|---|---|
| `Cardmarket.bat` | Lance le cockpit |
| `cockpit.py` | Serveur local |
| `cockpit.html` | Page du cockpit |
| `1_scrap_listings.py` | Relevé des offres et remplissage du panier Cardmarket |
| `2_optimiser_panier.py` | Calcul du panier et des bonnes affaires |

Le dossier `Panier` est créé au premier lancement. Il contient tes données (listes, offres, vendeurs, grille de port) et n'est pas envoyé sur Git. Pour ne jamais voir un vendeur, ou ton propre compte, écris son pseudo dans `Panier/vendeurs_exclus.txt`, un par ligne.
