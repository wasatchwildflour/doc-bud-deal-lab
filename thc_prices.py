"""
THC price-per-mg scanner for Utah dispensaries.

Scans every product on:
  - WholesomeCo          https://www.wholesome.co/shop
  - The Flower Shop      https://theflowershopusa.com/menu  (Logan + Ogden, UT)

works out how many mg of THC each package contains, and writes
thc-prices.html (a sortable, filterable page).

  - Flower / pre-rolls / vapes / concentrates: THC mg = grams x 1000 x THC%
  - Edibles / tinctures / beverages / topicals: total THC mg from the label

Run:  py thc_prices.py        (standard library only, no installs)
"""
import html
import json
import re
import sys
import time
import urllib.request
from datetime import datetime
import shutil


def now_utah():
    """Current time in Utah, so dates are right even on GitHub's UTC servers."""
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("America/Denver"))
    except Exception:          # Windows without tzdata: the PC clock is Utah time anyway
        return datetime.now()
from pathlib import Path

HERE = Path(__file__).parent
OUT = HERE / "thc-prices.html"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"

# The Flower Shop stores to include (menu slug -> label). Arizona stores also
# exist (phoenix, mesa, ahwatukee) if you ever want them.
FLOWER_SHOP_STORES = {"logan": "Flower Shop – Logan", "ogden": "Flower Shop – Ogden"}


def fetch(url, accept="*/*"):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read().decode("utf-8", "replace")


def text(s):
    return html.unescape(re.sub(r"<[^>]+>", "", s or "")).strip()


def money(s):
    m = re.search(r"\$([\d,]+(?:\.\d+)?)", s or "")
    return float(m.group(1).replace(",", "")) if m else None


def num(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def grams_from(*labels):
    for lbl in labels:
        if not lbl:
            continue
        m = re.search(r"(\d*\.?\d+)\s*(?:g|gr|gram|grams)\b", lbl, re.I)
        if m:
            return float(m.group(1))
        m = re.search(r"(\d*\.?\d+)\s*oz\b", lbl, re.I)
        if m:
            return float(m.group(1)) * 28.0
    return None


def finish(item):
    """Fill thc_mg / per_mg / per_g from thc_pct + grams, or an explicit thc_mg."""
    item.setdefault("thc_mg", None)
    item.setdefault("note", "")
    if item["thc_mg"] is None and item.get("thc_pct") is not None:
        if item.get("grams"):
            item["thc_mg"] = item["grams"] * 1000 * item["thc_pct"] / 100
        elif not item["note"]:
            item["note"] = "Size not found"
    if item["thc_mg"] is None and not item["note"]:
        item["note"] = "No THC listed"
    item["per_mg"] = item["price"] / item["thc_mg"] if item["thc_mg"] and item["price"] else None
    item["per_g"] = (item["price"] / item["grams"]
                     if item.get("grams") and item["price"] and item.get("thc_pct") is not None else None)
    return item


# ---------------------------------------------------------------- WholesomeCo
WC = "https://www.wholesome.co"
WC_CATS = {"Vape Cartridges": "Vapes"}
ITEM_RE = re.compile(r'<li class="productListItem"[^>]*>(.*?)</li>', re.S)


def wc_parse(page):
    items = []
    for block in ITEM_RE.findall(page):
        payload = {}
        m = re.search(r'data-analytics-rudderstack-payload-value="([^"]*)"', block)
        if m:
            try:
                payload = json.loads(html.unescape(m.group(1)))
            except ValueError:
                pass
        name = text((re.search(r"<h2>(.*?)</h2>", block, re.S) or [None, ""])[1])
        if not name:
            continue
        href = (re.search(r'class="productListItem-link" href="([^"]+)"', block) or [None, ""])[1]
        price_html = (re.search(r'class="productListItem-price">(.*?)</div>', block, re.S) or [None, ""])[1]
        price = money((re.search(r"<span>(.*?)</span>", price_html, re.S) or [None, ""])[1])
        regular = money((re.search(r"<s>(.*?)</s>", price_html, re.S) or [None, ""])[1])
        cann = {text(l): text(a) for l, a in re.findall(
            r'cannabinoidBadge-label">(.*?)</span><span class="cannabinoidBadge-amount">(.*?)</span>', block)}
        cat = (payload.get("category") or "").split(" › ")[0] or "Other"
        variant = payload.get("variant") or ""
        item = {
            "store": "WholesomeCo",
            "name": name,
            "brand": text((re.search(r'<div class="brand">(.*?)</div>', block, re.S) or [None, ""])[1]),
            "url": WC + href if href.startswith("/") else href,
            "category": WC_CATS.get(cat, cat),
            "variant": variant,
            "price": price if price is not None else payload.get("price"),
            "regular": regular,
            "deal": text((re.search(r'class="specialsBadge[^"]*">(.*?)</div>', block, re.S) or [None, ""])[1]),
            "thc_label": cann.get("THC", ""),
            "thc_pct": None, "grams": None, "thc_mg": None,
        }
        thc = cann.get("THC")
        if thc:
            n = float(re.sub(r"[^\d.]", "", thc) or 0)
            if "%" in thc:
                item["thc_pct"] = n
                item["grams"] = grams_from(variant, name)
            else:
                item["thc_mg"] = n
        items.append(finish(item))
    return items


def scan_wholesome():
    print("WholesomeCo:")
    seen, items, path, page_no = set(), [], "/shop?per=100", 0
    while path and page_no < 60:
        page_no += 1
        page = fetch(WC + path, "text/vnd.turbo-stream.html, text/html")
        new = [i for i in wc_parse(page) if i["url"] not in seen]
        seen.update(i["url"] for i in new)
        items += new
        m = re.search(r'class="loadMore-link"[^>]*href="([^"]+)"', page) or \
            re.search(r'href="([^"]+)"[^>]*class="loadMore-link"', page)
        path = re.sub(r"per=\d+", "per=100", html.unescape(m.group(1))) if m else None
        if path:
            time.sleep(0.5)
    print(f"  {len(items)} products")
    return items


# ------------------------------------------------------------ The Flower Shop
FS = "https://theflowershopusa.com"
FS_TABS = ["flower", "vape", "extract", "edible", "tincture", "topical"]  # no pre-rolls in Utah
FS_KIND = {"flower": "Flower", "pre-roll": "Pre-Rolls", "vape": "Vapes", "extract": "Concentrates",
           "edible": "Edibles", "tincture": "Tinctures", "topical": "Topicals"}
# Jane price slots -> grams
WEIGHTS = {"half_gram": 0.5, "gram": 1, "two_gram": 2, "eighth_ounce": 3.5,
           "quarter_ounce": 7, "half_ounce": 14, "ounce": 28, "each": None}
WEIGHT_LABEL = {"half_gram": "0.5 g", "gram": "1 g", "two_gram": "2 g", "eighth_ounce": "3.5 g",
                "quarter_ounce": "7 g", "half_ounce": "14 g", "ounce": "28 g"}

MG = r"(\d+(?:\.\d+)?)\s*mg"


def fs_products(slug, tab):
    """All product records for one store tab. currentPage=50 makes the menu
    return every product in the category in a single response."""
    raw = fetch(f"{FS}/menu/{slug}/{tab}.data?currentPage=50")
    blobs = []

    def walk(v):
        if isinstance(v, str):
            if len(v) > 200 and v[0] == "{":
                try:
                    blobs.append(json.loads(v))
                except ValueError:
                    pass
        elif isinstance(v, list):
            for x in v:
                walk(x)
        elif isinstance(v, dict):
            for x in v.values():
                walk(x)

    for line in raw.splitlines():
        if line.strip():
            walk(json.loads(line))
    lists = [b for b in blobs if "searchFacets" in b] or blobs
    out, seen = [], set()
    for b in lists:
        for p in (b.get("products") or []) + (b.get("cachedProducts") or []):
            a = p.get("attributes") or {}
            if a.get("name") and a.get("product_id") not in seen:
                seen.add(a.get("product_id"))
                out.append(a)
    return out


def label_thc_mg(name, amount, dosage, price=None):
    """Total THC mg in the package, read from the product's label text."""
    n = name or ""
    # explicit package total: "(613.77mg THC TOTAL)", "(102.17mg per PACKAGE)", "(485mg THC per Container)"
    m = re.search(MG + r"\s*(?:THC\s*)?(?:total|per\s*(?:package|pack|container|bottle|jar|unit\b))", n, re.I)
    if m:
        return float(m.group(1))
    count = None
    m = (re.search(r"\b(\d+)\s*(?:pk|pack|ct|count)\b", n, re.I) or
         re.search(r"^(\d+)\s*pk$", amount or "", re.I))
    if m:
        count = int(m.group(1))
    ml = re.search(r"(\d+(?:\.\d+)?)\s*ml", n + " " + (amount or ""), re.I)
    # per mL x volume: "(5.21mg THC per mL)", "[33.6mg x 30ml]"
    m = re.search(MG + r"\s*(?:THC\s*)?per\s*ml", n, re.I)
    if m and ml:
        return float(m.group(1)) * float(ml.group(1))
    # "[33.6mg x 30ml]" is usually per mL, but some labels mean the bottle total
    # ("[140mg x 30ml]" on a $32 topical). Per mL that would be >30 mg per dollar,
    # which no product here comes close to, so read it as the total instead.
    m = re.search(MG + r"\s*x\s*\d", n, re.I)
    if m and ml:
        per_ml_total = float(m.group(1)) * float(ml.group(1))
        if price and per_ml_total / price > 30:
            return float(m.group(1))
        return per_ml_total
    # per piece / shot / capsule / pill / patch x count
    m = re.search(MG + r"\s*(?:THC\s*)?per\s*(piece|shot|capsule|pill|gummy|tablet|serving|chew|mint|can|drink|patch)",
                  n, re.I)
    if m and count:
        return float(m.group(1)) * count
    if re.search(r"mg\s*(?:THC\s*)?per\s*\w+", n, re.I) or re.search(r"spray", n, re.I):
        return None  # e.g. "per Spray": unknown number of servings
    d = dosage or ""
    m = re.search(MG + r"\s*THC", d, re.I) or re.fullmatch(r"\s*" + MG + r"\s*", d, re.I)
    dose_mg = float(m.group(1)) if m else None
    # bare mg figure in the name, e.g. "(40mg)[10pk]", "(10mg THC/5mg CBN)", "Snooze 100mg [1pk]"
    m = re.search(MG + r"\s*THC", n, re.I) or re.search(MG + r"(?!\s*(?:CBD|CBN|CBG|CBC|CBDA|THCA))", n, re.I)
    if m and count:
        bare = float(m.group(1))
        if count == 1:
            return bare
        # Usually per piece. Only read it as the package total when the dosage
        # field agrees AND per-piece would mean an implausible >30 mg per dollar.
        if price and dose_mg == bare and bare * count / price > 30:
            return bare
        return bare * count
    return dose_mg


def fs_items(slug, store, tab, a):
    name = (a.get("name") or "").strip()
    kind = FS_KIND.get(tab, tab.title())
    if tab == "edible" and "drink" in (a.get("kind_root_subtype") or "").lower():
        kind = "Beverages"
    url = f"{FS}/menu/{slug}/products/{a.get('product_id')}/{a.get('unique_slug') or a.get('url_slug') or ''}"
    pct = num(a.get("percent_thc"))
    if not pct:
        m = re.search(r"(\d+(?:\.\d+)?)\s*%", name)
        pct = float(m.group(1)) if m else None
    name_g = grams_from(*(re.findall(r"\[([^\]]+)\]", name) + [a.get("amount") or ""]))
    if name_g is None and tab in ("vape", "extract"):  # "[4000mg]" = a 4 g device
        m = re.search(r"\[\s*(\d{3,5})\s*mg\s*\]", name, re.I)
        name_g = int(m.group(1)) / 1000 if m else None
    label_mg = label_thc_mg(name, a.get("amount"), a.get("dosage"),
                            num(a.get("price_each")) or num(a.get("price_gram")))
    slots = [k for k in WEIGHTS if a.get(f"price_{k}") is not None]
    rows = []
    for slot in slots:
        regular = num(a.get(f"price_{slot}"))
        special = a.get(f"special_price_{slot}") or {}
        price = num(special.get("discount_price")) if special.get("discount_price") else regular
        grams = WEIGHTS[slot]
        if len(slots) == 1 and name_g:  # e.g. "[5g]" sold in the 3.5 g price slot
            grams = name_g
        item = {
            "store": store,
            "name": name,
            "brand": a.get("brand") or "",
            "url": url,
            "category": kind,
            "variant": WEIGHT_LABEL.get(slot, "") if not (len(slots) == 1 and name_g) else f"{name_g:g} g",
            "price": price,
            "regular": regular if price is not None and regular and regular > price else None,
            "deal": (special.get("special_custom_badge") or "").strip() or (
                f"{float(special.get('discount_percent') or 0):g}% off" if special else ""),
            "thc_pct": None, "grams": None, "thc_mg": None,
        }
        if label_mg is not None and (pct is None or tab in ("edible", "tincture", "topical") or
                                     re.search(r"total|package|container", name, re.I)):
            item["thc_mg"] = label_mg
            item["thc_label"] = f"{label_mg:,.0f} mg"
            item["grams"] = grams if pct is not None else None
        elif pct is not None:
            item["thc_pct"] = pct
            item["thc_label"] = f"{pct:g}%"
            item["grams"] = grams
            if grams is None:
                g = grams_from(name, a.get("amount") or "")
                item["grams"] = g
        else:
            item["thc_label"] = ""
            if re.search(r"mg\s*CBD", name, re.I) and not re.search(r"mg\s*THC", name, re.I):
                item["note"] = "CBD only"
        if item["variant"] == "" and slot == "each":
            item["variant"] = a.get("amount") or ""
        rows.append(finish(item))
    return rows


def scan_flower_shop():
    items = []
    for slug, store in FLOWER_SHOP_STORES.items():
        print(f"{store}:")
        n0 = len(items)
        for tab in FS_TABS:
            try:
                prods = fs_products(slug, tab)
            except Exception as e:
                print(f"  {tab}: skipped ({e})")
                continue
            for a in prods:
                items += fs_items(slug, store, tab, a)
            time.sleep(0.5)
        print(f"  {len(items) - n0} products/sizes")
    return items


# ------------------------------------------------------------------- history
HISTORY = HERE / "price_history.json"


def track_history(items):
    """Remember every listing's price between scans (price_history.json) so the
    page can show price drops, new arrivals and the lowest price seen.
    Returns True when there was no earlier scan to compare against."""
    try:
        hist = json.loads(HISTORY.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        hist = {}
    today = now_utah().strftime("%Y-%m-%d")
    # "Earlier scan" means one from a previous day, so re-running the scan
    # several times in one day keeps showing changes since yesterday.
    first_run = not any(h["first"] < today for h in hist.values())
    for i in items:
        if i["price"] is None:
            continue
        key = f'{i["store"]}|{i["url"]}|{i["variant"]}|{i["grams"]}'
        h = hist.setdefault(key, {"first": today, "low": i["price"], "points": []})
        before = [p for d, p in h["points"] if d < today]
        i["prev_price"] = before[-1] if before and before[-1] != i["price"] else None
        i["is_new"] = h["first"] == today and not first_run
        h["low"] = min(h["low"], i["price"])
        pts = [p for p in h["points"] if p[0] < today] + [[today, i["price"]]]
        if len(pts) > 1 and pts[-2][1] == i["price"]:
            pts.pop()          # only record days when the price changed
        h["points"] = pts[-60:]
        i["first_seen"] = h["first"]
        i["low_price"] = h["low"]
        i["history"] = h["points"]
    HISTORY.write_text(json.dumps(hist), encoding="utf-8")
    return first_run


# ---------------------------------------------------------------------- main
def main():
    print("Scanning ...")
    items = []
    for scan in (scan_wholesome, scan_flower_shop):
        try:
            items += scan()
        except Exception as e:
            print(f"  ! {scan.__name__} failed: {e}")
    priced = [i for i in items if i["per_mg"]]
    print(f"Done: {len(items)} listings, {len(priced)} with a price per mg of THC.")
    if not priced:
        # Every store failed: keep yesterday's page instead of publishing an empty one.
        raise SystemExit("No prices found, so nothing was updated.")
    first_run = track_history(items)
    template = (HERE / "page_template.html").read_text(encoding="utf-8")
    data = json.dumps({"scanned": now_utah().strftime("%b %d, %Y %I:%M %p"),
                       "first_run": first_run, "items": items})
    OUT.write_text(template.replace("/*__DATA__*/null", data.replace("</", "<\\/")), encoding="utf-8")
    print(f"Wrote {OUT}")
    write_site(template, data)


SITE = HERE / "site"
ASSETS = HERE / "site_assets"
MANIFEST = {
    "name": "Doc Bud's Deal Lab", "short_name": "Deal Lab",
    "description": "Utah dispensary deals ranked by price per mg of THC.",
    "start_url": "./", "scope": "./", "display": "standalone",
    "background_color": "#fbfdf9", "theme_color": "#fbfdf9",
    "icons": [{"src": "icon-192.png", "sizes": "192x192", "type": "image/png"},
              {"src": "icon-512.png", "sizes": "512x512", "type": "image/png"}],
}


def write_site(template, data):
    """Build the website (site/) that GitHub Pages serves. Same page, but the
    price list is loaded from data.json, plus the home-screen icons."""
    SITE.mkdir(exist_ok=True)
    (SITE / "index.html").write_text(template, encoding="utf-8")
    (SITE / "data.json").write_text(data, encoding="utf-8")
    (SITE / "manifest.webmanifest").write_text(json.dumps(MANIFEST, indent=2), encoding="utf-8")
    for f in ASSETS.glob("*.png"):
        shutil.copy(f, SITE / f.name)
    print(f"Wrote {SITE} (website)")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("Error:", e)
        sys.exit(1)
