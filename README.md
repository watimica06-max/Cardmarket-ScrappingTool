# Card cockpit

**English** · [Français](README.fr.md)

A local cockpit for buying and selling Pokémon cards at the right price on Cardmarket.

It scans the offers for your Wants lists, works out the cheapest basket with shipping included, spots good deals and keeps the prices of your own sales up to date. Everything runs on your PC: the page opens in your browser, and its server only listens on `127.0.0.1`.

![Find: the orders that are worth it, shipping included](docs/images/en/colis.png)

*The screenshots show made-up data.*

## What it does

**Find**: what you could buy

- **Suggested parcels**: the orders worth placing today, and a target price for the cards that can wait.
- **My cards**: browse your lists, with the prices on sale, and open the page of a card or a seller.
- **What's new**: what changed between two scans, and the price history of each card.
- **Deals**: prices that break away from the market, and advice on the same seller's other cards.
- **A whole list**: the cheapest way to buy the chosen cards, spread across sellers and shipping costs.
- **The search box**: a card, to see who to buy it from and which other cards absorb the shipping; or a seller, to see all their offers for your lists.

**My parcels**: what you kept, followed through to the order, then a record of the parcels you ordered, with photo requests in the seller's language.

**My prices**: compares each of your offers with the market, suggests a price and changes it on the site. A tab finds your expensive offers without a photo and prepares the image to add, front and back side by side.

**Shipments**: reads your unpaid, paid and sent orders, and sorts their cards by set, normal then Reverse, by number.

**Settings**: your Wants lists, new sellers, shipping costs country by country, your exclusions (cards, maximum prices, offers, sellers), the message templates and your account.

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

Open **Settings**, **My account** tab, before your first scan.

- **My username**: your own offers are never suggested to buy.
- **My country**: France by default. It is used to filter sellers and to work out shipping.
- **Accepted sellers**: your country only, or all countries.
- **Load the official rates**: reads the shipping costs to your country from [Cardmarket's help page](https://help.cardmarket.com/en/ShippingCosts), for about thirty countries. You need this to buy abroad, or if you are not in France.

You can correct each table in **Settings**, **Shipping costs** tab. After switching to all countries, run a new scan: foreign offers were not kept before.

## Your first purchase

1. In **Settings**, **My lists** tab, paste the link to a Wants list, tick it, choose **Update** and click **Start the scan**.
2. Cardmarket opens. Sign in if needed and stay at the screen for the first card.
3. A notification tells you when you can do something else. Another one calls you back if a page gets stuck.
4. Open **Find**: **Suggested parcels** to start from the best offers, or **A whole list** to buy a specific list.

Later on, the **Update** button at the bottom of the menu re-reads your purchases, sales or orders from any screen.

![A whole list: the cheapest total for each tracking mode](docs/images/en/panier.png)

**Keep** sends a parcel to **My parcels**, where you follow it step by step: needs your decision, photo to request, photo requested, ready, in the cart, ordered. A new calculation does not change a kept parcel. If it finds something better, it shows the cards involved and the price difference, and you choose between your parcel and the proposal. After most actions, **Undo** puts everything back as it was.

![My parcels: each kept parcel at its step](docs/images/en/mes-colis.png)

Click a seller name to see their other cards. **Add to the parcel** forces a card into their parcel, then **Run the calculation again** rearranges the other parcels around it.

**Dig through their other listings**, on a seller's page, looks for bargains outside your lists to complete their parcel. You first choose the filters (price, condition, language, Reverse, name, expansion) and how many cards to compare: the cockpit reads only those listings, then other sellers' prices for each. A card found this way can go in the parcel; it is never searched for elsewhere.

A card completes a parcel when it costs at least 10% less than the same card elsewhere, in the same condition or better, shipping included. If a copy in worse condition is a better buy, the card is not added automatically: the seller page marks it **Your call** and explains why. A link on each parcel shows how many cards are waiting for your decision.

The cockpit can add the cards of one parcel, or of all ready parcels, to your Cardmarket cart, in the background after the first page. It also updates the scanned prices of the cards it opens. It never places the order.

Once you have placed the order, click **Ordered**: the cards are no longer suggested or scanned. If the seller cancels one, open **Ordered** in **My parcels** and click **Cancelled by the seller**: it is looked for again, from the others.

To tidy your lists, tick cards in **My cards** (already bought) or in **Settings**, **My exclusions** tab, then click **Remove from my Cardmarket lists**. Once you confirm, the cockpit deletes them one by one from your Wants lists on the site, in the background. It checks each deletion and stops at the slightest doubt. It cannot put them back.

If a photo or a message from the seller changes things, the **Correct** menu skips the offer or fixes its condition. The correction applies everywhere and survives a new scan. **Who to buy it from?** compares a card across your other sellers, then across all sellers, shipping included.

![What's new: the deals that appeared since the previous scan](docs/images/en/nouveautes.png)

On every screen, the title gives the result and **My rules** sums up the current settings: **Edit** opens them. Click a card to see its details on the right. The line of dots places its price among the other offers, from cheapest to most expensive.

Your choices show at once, but parcels are only recalculated with **Run the calculation again**, so you can make several in a row. **Do not buy** sets a card aside, or keeps it only up to a price.

## Asking sellers for a photo

1. On a doubtful card, click **Ask for a photo**: its parcel goes to **My parcels**, with a message ready for the seller.
2. The language follows the seller's country: French, German, Spanish or Italian, and English for other countries. You can change it for one seller.
3. Edit the default message for each language in **Settings**, **Message templates** tab, or only the one for a given seller. `{prenom}` becomes the first name shown by Cardmarket.
4. Click **Send this message** and confirm. The parcel moves to **Photo requested**. Once the photo arrives, **The card is fine** makes it ready, or you correct the condition.

A message already in the conversation is not sent again, and everything stops if the site does not confirm a message.

## Aligning your selling prices

1. At the bottom of the menu, click **Update**, then **My sales**: the cockpit reads your offers, then the page of each card.
2. In **My prices**, choose the cards to align: price, set, condition, language, rarity, Reverse.
3. Choose the target price and the safeguards. A large drop or a large rise goes to **To check**.
4. The first time, tick a single card, click **Change** and check it on the site before going further.

![My prices: suggested prices and safeguards](docs/images/en/ventes.png)

An offer is compared with the same card, in the same language and in the same condition or better. When changing a suggested price, the cockpit checks it again with the offers on screen; if the market has moved, it changes nothing and shows the new suggestion. You can exclude a card, give it a minimum price or correct the suggested price by hand. **Sales: do everything, prices included**, under **Update** then **Other updates**, unlocks after a first successful change.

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
| Automatic reading fails | Tick **Press Ctrl+S myself** in **Settings**, **My lists** tab |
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
| `6_fouille.py` | Digs through a seller's listings, with filters |
| `logos.py`, `logos.json` | Where each set is in Cardmarket's logo image, downloaded on first use and updated on its own |

---

Released under the [MIT licence](LICENSE). Personal project, not affiliated with Cardmarket, Nintendo or The Pokémon Company.
