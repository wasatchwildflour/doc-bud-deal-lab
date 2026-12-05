# Doc Bud's Deal Lab

Utah dispensary deals ranked by price per mg of THC. It covers WholesomeCo and The Flower Shop's Logan and Ogden stores.

**Live page:** https://wasatchwildflour.github.io/doc-bud-deal-lab/

## How it works

- `thc_prices.py` scans every product on each store's online menu. For each one it works out the THC in mg:
  - **Flower, vapes and concentrates:** grams × 1000 × THC %.
  - **Edibles, tinctures and similar products:** the total mg on the label.
- It then builds the website in `site/` and keeps a price history in `price_history.json`. The history is what lets the page show price drops and new items.
- `.github/workflows/update-prices.yml` runs the scan on GitHub every morning at 10 AM Utah time and publishes the page with GitHub Pages.
- If a store's menu can't be read, the page keeps that store's last prices for up to a week, with a note saying how old they are. The next scheduled run that morning tries again.

## Updating by hand

- **On GitHub:** open the **Actions** tab, choose **Update prices**, then **Run workflow**.
- **On the PC:** double-click `Update Prices.bat`. It runs the same scan and opens a local copy of the page.

Prices are pre-tax menu prices, and lab % is a label value, so always check the store before buying.
