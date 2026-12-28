# Card cockpit

**English** · [Français](README.fr.md)

A local cockpit for buying and selling Pokémon cards at the right price on Cardmarket.

It scans the offers for your Wants lists, works out the cheapest basket with shipping included, spots good deals and keeps the prices of your own sales up to date. Everything runs on your PC: the page opens in your browser, and its server only listens on `127.0.0.1`.

![Parcels to buy: the orders that are worth it, shipping included](docs/images/en/colis.png)

*The screenshots show made-up data.*

## What it does

**To buy**

- **Parcels to buy**: the orders worth placing today, and a target price for the cards that can wait.
- **Start from a card**: for a card you really want, every seller who has it, the cards from your lists to add so they absorb the shipping, and what the card then costs you.
- **Basket for a list**: the cheapest way to buy the chosen cards, spread across sellers and shipping costs.
- **Deals**: prices that break away from the market, and advice on the same seller's other cards.
- **What's new**: what changed between two scans, and the price history of each card.
- **A seller**: all their offers for the cards in your lists, their rank against other sellers, and the parcel each card is in.
- **Messages**: a ready-made photo request for each card “to check”, in the seller's language.
- **Set aside**: the cards, offers and sellers you have ruled out, undone in one click.

**To sell**

- **My sales**: compares each of your offers with the market, suggests a price and changes it on the site.
- **Photos**: finds your expensive offers without a photo and prepares the image to add, front and back side by side.
- **Shipments**: reads your unpaid, paid and sent orders, and sorts their cards by set, normal then Reverse, by number.

**To set up**

- **Lists and scan**: your Wants lists and the reading of offers, in the background after the first card.
- **Sellers and shipping**: new sellers and shipping costs, country by country.
- **Settings**: your username, your country, and whether you accept sellers from abroad.

The interface is available in English and French. Switch at the bottom of the menu.

## Installation

You need Windows, Python 3.12 and a browser signed in to your Cardmarket account. The program is tested with Edge.

```powershell
git clone https://github.com/watimica06-max/Cardmarket-ScrappingTool.git
```

```powershell
cd Cardmarket-ScrappingTool
```

```powershell
python -m pip install -r requirements.txt
```

Then double-click `Cardmarket.bat`. Without Git, use the **Code** button, then **Download ZIP**.

## Personal settings

Open **Settings** before your first scan.

- **My username**: your own offers are never suggested to buy.
- **My country**: France by default. It is used to filter sellers and to work out shipping.
- **Accepted sellers**: your country only, or all countries.
- **Load the official rates**: reads the shipping costs to your country from [Cardmarket's help page](https://help.cardmarket.com/en/ShippingCosts), for about thirty countries. You need this to buy abroad, or if you are not in France.

You can correct each table in **Sellers and shipping**. After switching to all countries, run a new scan: foreign offers were not kept before.

## Your first purchase

1. In **Lists and scan**, paste the link to a Wants list, tick it, choose **Update** and click **Start the scan**.
2. Cardmarket opens. Sign in if needed and stay at the screen for the first card.
3. A notification tells you when you can do something else. Another one calls you back if a page gets stuck.
4. Open **Parcels to buy** to start from the best offers, or **Basket for a list** to buy a specific list.

![Basket: the cheapest total for each tracking mode](docs/images/en/panier.png)

In **Parcels to buy**, **Keep this parcel** holds the parcels you plan to order, and a filter shows only those, or only the ones left to decide on. A new calculation does not change a kept parcel. If it finds something better, it shows the cards involved and the price difference, and you choose between your parcel and the proposal.

Click a seller name to see their other cards. **Add to the parcel** forces a card into their parcel, then **Run the calculation again** rearranges the other parcels around it.

A card completes a parcel when it costs at least 10% less than the same card elsewhere, in the same condition or better, shipping included. If a copy in worse condition is a better buy, the card is not added automatically: the seller page marks it **Your call** and explains why. A link on each parcel shows how many cards are waiting for your decision.

The cockpit can add the cards of one parcel, or of all selected parcels, to your Cardmarket cart, in the background after the first page. It also updates the scanned prices of the cards it opens. It never places the order.

If a photo or a message from the seller changes things, the **Correct** menu skips the offer or fixes its condition. The correction applies everywhere and survives a new scan. While you wait for an answer, **Tag as “to check”** marks the offer, and a filter shows the parcels concerned.

![What's new: the deals that appeared since the previous scan](docs/images/en/nouveautes.png)

On every screen, the title gives the result and **My rules** sums up the current settings: **Edit** opens them. Click a card to see its details on the right. The line of dots places its price among the other offers, from cheapest to most expensive.

Your choices show at once, but parcels are only recalculated with **Run the calculation again**, so you can make several in a row. **Do not buy** sets a card aside, or keeps it only up to a price.

## Asking sellers for a photo

1. Tag doubtful cards as **“to check”**: the **Messages** module prepares one message per seller, with the list of cards.
2. The language follows the seller's country: French, German, Spanish or Italian, and English for other countries. You can change it for one seller.
3. Edit the default message for each language, or only the one for a given seller. `{prenom}` becomes the first name shown by Cardmarket.
4. Click **Send** and confirm. The cards move to **Waiting for a reply**, where you correct their condition once the photo arrives.

A message already in the conversation is not sent again, and everything stops if the site does not confirm a message.

## Aligning your selling prices

1. In **My sales**, click **Update**: the cockpit reads your offers, then the page of each card.
2. Choose the cards to align: price, set, condition, language, rarity, Reverse.
3. Choose the target price and the safeguards. A large drop or a large rise goes to **To check**.
4. The first time, tick a single card, click **Change** and check it on the site before going further.

![My sales: suggested prices and safeguards](docs/images/en/ventes.png)

An offer is compared with the same card, in the same language and in the same condition or better. When changing a suggested price, the cockpit checks it again with the offers on screen; if the market has moved, it changes nothing and shows the new suggestion. You can exclude a card, give it a minimum price or correct the suggested price by hand. **Do everything, prices included**, under **Other actions**, unlocks after a first successful change.

Cardmarket's Reverse box mixes several versions. If a comment mentions “holo”, “stamp” or “flocon”, an unticked offer remains the normal card, and you decide for each ticked offer: normal, holo, stamp or mirror Reverse.

This module is recent: start with inexpensive cards.

## Your data

The `Panier` folder is created on first launch. It holds your lists, the offers, the sellers, the history and your settings. Git ignores it: it stays on your PC. The program never asks for your password, you sign in to the site yourself.

To never see a seller, write the username in `Panier/vendeurs_exclus.txt`, one per line.

## Troubleshooting

| Problem | Solution |
|---|---|
| The window reports a missing module | Run `python -m pip install -r requirements.txt` again |
| The scan is paused | Fix the page in the browser, then click **Resume** |
| Automatic reading fails | Tick **Press Ctrl+S myself** in **Lists and scan** |
| The cockpit no longer responds | Run `Cardmarket.bat` again |

The scan relies on Cardmarket's page layout: if the site changes, `1_scrap_listings.py` may need adapting.

## Files

The code and its comments are in French. `anglais.json` holds the English texts.

| File | Role |
|---|---|
| `Cardmarket.bat` | Starts the cockpit |
| `cockpit.py` | Local server |
| `cockpit.html` | Cockpit page |
| `anglais.json` | English translation |
| `1_scrap_listings.py` | Scans offers and fills the Cardmarket cart |
| `2_optimiser_panier.py` | Works out baskets, parcels and deals |
| `pays.py` | Personal settings, countries and shipping costs |
| `3_ventes.py` | Reads your offers, suggests prices and changes them on the site |
| `4_messages.py` | Messages to sellers: templates, tracking and sending |
| `5_envois.py` | Reads the orders you sold and lists the cards to prepare |
| `logos.py`, `logos.json` | Where each set is in Cardmarket's logo image, downloaded on first use and updated on its own |

---

Released under the [MIT licence](LICENSE). Personal project, not affiliated with Cardmarket, Nintendo or The Pokémon Company.
