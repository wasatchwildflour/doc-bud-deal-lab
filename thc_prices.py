"""
THC price-per-mg scanner for Utah dispensaries.

Scans every product on:
  - WholesomeCo          https://www.wholesome.co/shop
  - The Flower Shop      https://theflowershopusa.com/menu  (Logan + Ogden, UT)

works out how many mg of THC each package contains, and writes
thc-prices.html (a sortable, filterable page) plus the website in site/.

  - Flower / pre-rolls / vapes / concentrates: THC mg = grams x 1000 x THC%
  - Edibles / tinctures / beverages / topicals: total THC mg from the label

If a store's menu can't be read, the page keeps that store's listings from the
last published scan (for up to a week) and says how old they are.

Run:  py thc_prices.py        (standard library only, no installs)
"""
import html
import http.client
import json
import os
import re
import shutil
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).parent
OUT = HERE / "thc-prices.html"
SITE = HERE / "site"
ASSETS = HERE / "site_assets"
HISTORY = HERE / "price_history.json"
# The published price list. A store whose menu can't be read keeps its listings from here.
LIVE_DATA = "https://wasatchwildflour.github.io/doc-bud-deal-lab/data.json"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"

# The Flower Shop stores to include (menu slug -> label). Arizona stores also
# exist (phoenix, mesa, ahwatukee) if you ever want them.
FLOWER_SHOP_STORES = {"logan": "Flower Shop – Logan", "ogden": "Flower Shop – Ogden"}

MAX_STALE_DAYS = 7         # how long a store's old listings may stand in for a failed scan
FORGET_AFTER_DAYS = 120    # price history of listings gone from every menu this long is dropped


def now_utah():
    """Current time in Utah, so dates are right even on GitHub's UTC servers."""
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("America/Denver"))
    except Exception:          # Windows without tzdata: the PC clock is Utah time anyway
        return datetime.now()


def fetch(url, accept="*/*", tries=3):
    """Download a page as text. A timeout, dropped connection or server hiccup
    gets two more tries after a short wait."""
    for attempt in range(1, tries + 1):
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if e.code not in (408, 425, 429, 500, 502, 503, 504) or attempt == tries:
                raise
        except (OSError, http.client.HTTPException):
            if attempt == tries:
                raise
        time.sleep(5 * attempt)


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


def first_number(s):
    """The first number in a label such as "22.5%", "1,000 mg" or "20-25%"."""
    m = re.search(r"\d+(?:\.\d+)?", (s or "").replace(",", ""))
    return float(m.group()) if m else None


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


def size_from_name(name):
    """A pack size or volume written in a product name, e.g. "[20pk]" or "[30 mL]"."""
    m = re.search(r"\b(\d+(?:\.\d+)?)\s*(pk|pack|ct|count|ml|oz)\b", name or "", re.I)
    if not m:
        return ""
    unit = m.group(2).lower()
    return m.group(1) + ("pk" if unit in ("pk", "pack", "ct", "count") else unit)


def finish(item):
    """Fill thc_mg / per_mg / per_g / size from thc_pct + grams, or an explicit thc_mg."""
    item.setdefault("thc_mg", None)
    item.setdefault("note", "")
    if item["thc_mg"] is None and item.get("thc_pct") is not None:
        if item.get("grams"):
            item["thc_mg"] = item["grams"] * 1000 * item["thc_pct"] / 100
        elif not item["note"]:
            item["note"] = "Size not found"
    if item["thc_mg"] is None and not item["note"]:
        item["note"] = "No THC listed"
    price, mg, grams = item["price"], item["thc_mg"], item.get("grams")
    item["per_mg"] = round(price / mg, 6) if mg and price else None
    item["per_g"] = round(price / grams, 2) if grams and price and item.get("thc_pct") is not None else None
    if mg is not None:
        item["thc_mg"] = round(mg, 2)
    item["size"] = f"{grams:g} g" if grams else (item.get("variant") or size_from_name(item.get("name")))
    return item


# ---------------------------------------------------------------- WholesomeCo
WC = "https://www.wholesome.co"
WC_CATS = {"Vape Cartridges": "Vapes"}
ITEM_RE = re.compile(r'<li class="productListItem"[^>]*>(.*?)</li>', re.S)


def wc_item(block):
    """One listing from a WholesomeCo menu page (None if it has no name)."""
    payload = {}
    m = re.search(r'data-analytics-rudderstack-payload-value="([^"]*)"', block)
    if m:
        try:
            payload = json.loads(html.unescape(m.group(1)))
        except ValueError:
            pass
    if not isinstance(payload, dict):
        payload = {}
    name = text((re.search(r"<h2>(.*?)</h2>", block, re.S) or [None, ""])[1])
    if not name:
        return None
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
        "price": price if price is not None else num(payload.get("price")),
        "regular": regular,
        "deal": text((re.search(r'class="specialsBadge[^"]*">(.*?)</div>', block, re.S) or [None, ""])[1]),
        "thc_label": cann.get("THC", ""),
        "thc_pct": None, "grams": None, "thc_mg": None,
    }
    thc = cann.get("THC")
    n = first_number(thc)       # a range like "20-25%" counts as its low end
    if n is not None:
        if "%" in thc:
            item["thc_pct"] = n
            item["grams"] = grams_from(variant, name)
        else:
            item["thc_mg"] = n
    elif first_number(cann.get("CBD")):
        item["note"] = "CBD only"
    return finish(item)


def wc_parse(page):
    items = []
    for block in ITEM_RE.findall(page):
        try:
            item = wc_item(block)
        except Exception as e:       # one odd listing shouldn't sink the whole store
            print(f"  skipped a listing ({type(e).__name__}: {e})")
            continue
        if item:
            items.append(item)
    return items


def scan_wholesome():
    """Every listing on WholesomeCo's menu, 100 per page. Returns (items, problems)."""
    seen, items, problems = set(), [], []
    path, page_no = "/shop?per=100", 0
    while path and page_no < 60:
        page_no += 1
        try:
            page = fetch(WC + path, "text/vnd.turbo-stream.html, text/html")
        except Exception as e:
            problems.append(f"page {page_no} didn't load ({e})")
            break
        for i in wc_parse(page):
            key = (i["url"], i["variant"])
            if key not in seen:
                seen.add(key)
                items.append(i)
        m = (re.search(r'class="loadMore-link"[^>]*href="([^"]+)"', page) or
             re.search(r'href="([^"]+)"[^>]*class="loadMore-link"', page))
        path = re.sub(r"per=\d+", "per=100", html.unescape(m.group(1))) if m else None
        if path:
            time.sleep(0.5)
    return items, problems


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
        special = a.get(f"special_price_{slot}")
        special = special if isinstance(special, dict) else {}
        sale = num(special.get("discount_price"))
        price = sale if sale and (regular is None or sale < regular) else regular
        deal = ""
        if special:
            deal = (special.get("special_custom_badge") or "").strip()
            if not deal and regular and price and price < regular:
                off = num(special.get("discount_percent")) or round((1 - price / regular) * 100)
                deal = f"{off:g}% off"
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
            "deal": deal,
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


def scan_flower_shop(slug, store):
    """Every listing on one Flower Shop store's menu. Returns (items, problems)."""
    items, problems = [], []
    for tab in FS_TABS:
        try:
            prods = fs_products(slug, tab)
        except urllib.error.HTTPError as e:
            if e.code != 404:            # 404: the store has no such category right now
                problems.append(f"{tab} menu didn't load ({e})")
            continue
        except Exception as e:
            problems.append(f"{tab} menu didn't load ({e})")
            continue
        for a in prods:
            try:
                items += fs_items(slug, store, tab, a)
            except Exception as e:       # one odd product shouldn't sink the whole store
                print(f"  skipped {a.get('name')!r} ({type(e).__name__}: {e})")
        time.sleep(0.5)
    return items, problems


# ---------------------------------------------------------------- all stores
def store_scans():
    """(store name, scan) for every store. Each scan returns (items, problems)."""
    yield "WholesomeCo", scan_wholesome
    for slug, store in FLOWER_SHOP_STORES.items():
        yield store, lambda slug=slug, store=store: scan_flower_shop(slug, store)


def previous_scan():
    """The last published price list, or the local copy if the site can't be reached."""
    try:
        return json.loads(fetch(f"{LIVE_DATA}?t={int(time.time())}", "application/json"))
    except Exception as e:
        print(f"  (couldn't load the published price list: {e})")
    try:
        return json.loads((SITE / "data.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def label_date(label):
    """The date in a scan label such as "Dec 04, 2026 10:04 AM"."""
    try:
        return datetime.strptime(label, "%b %d, %Y %I:%M %p").date()
    except (TypeError, ValueError):
        return None


def scan_all(prev, now):
    """Scan every store. A store whose menu can't be read, or that suddenly lists
    less than half as much as last time, keeps its listings from the last published
    scan for up to MAX_STALE_DAYS. Returns (fresh items, kept items, stores, complete)."""
    today, label = now.date(), now.strftime("%b %d, %Y %I:%M %p")
    prev = prev if isinstance(prev, dict) else {}
    prev_items = [i for i in prev.get("items") or [] if isinstance(i, dict)]
    prev_stores = prev.get("stores") if isinstance(prev.get("stores"), dict) else {}
    fresh, kept, stores, complete = [], [], {}, True
    for store, scan in store_scans():
        print(f"{store}:")
        try:
            items, problems = scan()
            problems = list(problems)
        except Exception as e:
            items, problems = [], [f"{type(e).__name__}: {e}"]
        old = [i for i in prev_items if i.get("store") == store]
        info = prev_stores.get(store) or {}
        if not info and old:             # price lists from before stores were tracked
            d = label_date(prev.get("scanned"))
            info = {"scanned": prev.get("scanned"), "date": d.isoformat() if d else None, "count": len(old)}
        try:
            age = (today - date.fromisoformat(info["date"])).days
        except (KeyError, TypeError, ValueError):
            age = None
        if not items and not problems:
            problems.append("no products found")
        elif not problems and info.get("count") and len(items) < info["count"] / 2 and age is not None and age < 2:
            problems.append(f"only {len(items)} listings, down from {info['count']}")
        if not problems:
            fresh += items
            stores[store] = {"scanned": label, "date": today.isoformat(), "count": len(items)}
            print(f"  {len(items)} listings")
            continue
        complete = False
        print("  ! " + "; ".join(problems))
        if old and age is not None and age <= MAX_STALE_DAYS:
            kept += old
            stores[store] = {**info, "stale": True}
            print(f"  showing its {len(old)} listings from {info.get('scanned')} instead")
        elif items:                      # nothing older to fall back on, so use what did load
            fresh += items
            stores[store] = {"scanned": label, "date": today.isoformat(), "count": len(items)}
            print(f"  using the {len(items)} listings that did load")
        else:
            stores[store] = {**info, "stale": True, "missing": True}
            print("  left out of the page")
    return fresh, kept, stores, complete


# ------------------------------------------------------------------- history
def track_history(items, today):
    """Remember every listing's price between scans (price_history.json) so the
    page can show price drops, new arrivals and the lowest price seen.
    Returns True when there was no earlier scan to compare against."""
    try:
        hist = json.loads(HISTORY.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        hist = {}
    day = today.isoformat()
    # "Earlier scan" means one from a previous day, so re-running the scan
    # several times in one day keeps showing changes since yesterday.
    first_run = not any(h["first"] < day for h in hist.values())
    for h in hist.values():              # entries saved before "seen" was tracked
        h.setdefault("seen", max([h["first"]] + [d for d, _ in h["points"]]))
    for i in items:
        if i["price"] is None:
            continue
        key = f'{i["store"]}|{i["url"]}|{i["variant"]}|{i["grams"]}'
        h = hist.setdefault(key, {"first": day, "low": i["price"], "points": []})
        before = [p for d, p in h["points"] if d < day]
        i["prev_price"] = before[-1] if before and before[-1] != i["price"] else None
        i["is_new"] = h["first"] == day and not first_run
        h["low"] = min(h["low"], i["price"])
        pts = [p for p in h["points"] if p[0] < day] + [[day, i["price"]]]
        if len(pts) > 1 and pts[-2][1] == i["price"]:
            pts.pop()          # only record days when the price changed
        h["points"] = pts[-60:]
        h["seen"] = day
        i["low_price"] = h["low"]
        i["changes"] = len(h["points"]) - 1
    # Forget listings that haven't been on any menu for months, so the file doesn't grow forever.
    cutoff = (today - timedelta(days=FORGET_AFTER_DAYS)).isoformat()
    hist = {k: h for k, h in hist.items() if h["seen"] >= cutoff}
    HISTORY.write_text(json.dumps(hist, separators=(",", ":")), encoding="utf-8")
    return first_run


def compact(item):
    """Leave out empty fields so data.json stays small (the page treats missing as empty)."""
    return {k: v for k, v in item.items() if v is not None and v != "" and v is not False}


# ---------------------------------------------------------------------- main
def main():
    now = now_utah()
    print("Loading the last published price list ...")
    prev = previous_scan()
    print("Scanning ...")
    fresh, kept, stores, complete = scan_all(prev, now)
    if not any(i["per_mg"] for i in fresh):
        # Nothing could be read at all: leave the current page as it is.
        raise SystemExit("No prices found, so nothing was updated.")
    first_run = track_history(fresh, now.date())
    items = [compact(i) for i in fresh] + kept
    print(f"Done: {len(items)} listings, {sum(1 for i in items if i.get('per_mg'))} with a price per mg of THC.")
    scanned = now.strftime("%b %d, %Y %I:%M %p")
    data = json.dumps({"scanned": scanned, "first_run": first_run, "stores": stores, "items": items},
                      ensure_ascii=False, separators=(",", ":"))
    template = (HERE / "page_template.html").read_text(encoding="utf-8")
    # Escape "<" so nothing in a product name can end the page's <script> early.
    embedded = data.replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    OUT.write_text(template.replace("/*__DATA__*/null", embedded), encoding="utf-8")
    print(f"Wrote {OUT}")
    write_site(template, data, scanned)
    report(complete)


def report(complete):
    """Tell the GitHub workflow whether every store was read, so that after a
    partial scan the next scheduled run tries again."""
    if not complete:
        print("Not every store could be read (see above). On GitHub, the next scheduled run tries again.")
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write(f"complete={'true' if complete else 'false'}\n")


MANIFEST = {
    "name": "Dino Deals", "short_name": "Dino Deals",
    "description": "Utah dispensary deals ranked by price per mg of THC.",
    "start_url": "./", "scope": "./", "display": "standalone",
    "background_color": "#fbfdf9", "theme_color": "#fbfdf9",
    "icons": [{"src": "icon-192.png?v=bong", "sizes": "192x192", "type": "image/png"},   # ?v= makes phones fetch a new icon
              {"src": "icon-512.png?v=bong", "sizes": "512x512", "type": "image/png"}],
}


def write_site(template, data, scanned):
    """Build the website (site/) that GitHub Pages serves: the same page, but the
    price list is loaded from data.json, plus the home-screen icons."""
    SITE.mkdir(exist_ok=True)
    (SITE / "index.html").write_text(template, encoding="utf-8")
    (SITE / "data.json").write_text(data, encoding="utf-8")
    # A tiny file the page checks to see whether a newer scan is out.
    (SITE / "version.json").write_text(json.dumps({"scanned": scanned}), encoding="utf-8")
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
