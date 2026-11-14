"""
Check car prices against the brands' own UAE websites, on this PC, for free.

    python -m autoedits.pricecheck --setup          once: install the browser it uses
    python -m autoedits.pricecheck                  rows that expire in the next 21 days
    python -m autoedits.pricecheck --all            every row that has an official page
    python -m autoedits.pricecheck --brand toyota   one brand
    python -m autoedits.pricecheck --apply          ...and re-date the rows the site confirms

No paid service, no credits, no API key. Pages are fetched straight from the
brand sites by this computer: first as plain HTML with requests, and, when
that page builds its prices with JavaScript, again in a real (headless)
Chromium through Playwright, which is free and open source.

Which page is checked
    A row's own source_url, when that domain is a brand or distributor site
    (tier "manufacturer" in data/sources.csv). For rows whose source is a
    listing site, add the brand's page to data/price_pages.csv:
        brand,model,url
        Hyundai,Tucson,https://<the official Hyundai UAE page for the Tucson>
    Only manufacturer-tier domains are accepted there too; a listing site is
    exactly what this exists to check against.

What counts as confirmed
    The row's price_from appears on the page as a dirham amount, within 300
    characters of the model's name. On a page that is about one model (its
    name is in the URL) the name test is skipped. A page that shows the price
    without 5% VAT (price_from / 1.05) is reported as "vat", not confirmed.

What it never does
    Change a price. A page can show a monthly instalment, an older model year
    or another trim, and a regex cannot tell those apart from the real thing.
    A disagreement is reported with the figures the page shows; you decide.
    --apply only moves checked_on to today on rows the site confirms, and
    rewrites only those lines of data/cars.csv.

Every run writes work/pricecheck_<date>.csv with one line per row checked.
"""

from __future__ import annotations

import csv
import html
import io
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

import requests

from . import cars
from .config import ROOT, WORK
from .sources import tier_of

PAGES_PATH = ROOT / "data" / "price_pages.csv"
HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                         "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"}
NEAR = 300               # characters between a model's name and its price
PAUSE = 2.0              # seconds between pages, to be polite to the sites
MAX_PAGES = 80           # per run
MIN_PRICE = 10_000       # below this a number is a fee, an instalment or a spec

# "AED 120,900", "120,900 AED", "Dhs 99,900", "AED120900", "د.إ 120,900"
# Thousands are grouped with a comma or a no-break space, never a plain space:
# "AED 71,900 360° view" read as 71,900,360 on nissan-dubai.com (11 Nov 2026).
_NUM = r"(\d{1,3}(?:[,\u00a0\u202f]\d{3})+|\d{4,7})(?:\.\d{2})?"
# \u20c3 is the UAE dirham sign introduced in 2025; sites that adopt it
# (often through a web font) show no "AED" at all.
_CUR = r"(?:AED|Dhs?\.?|DH|د\.إ|درهم|\u20c3)"
_AMOUNT = re.compile(rf"{_CUR}\s*{_NUM}|{_NUM}\s*{_CUR}", re.I)
# A grouped number with no currency beside it: "Starting from 76,900".
_BARE = re.compile(r"(?<![\d,.])(\d{2,3},\d{3})(?![\d,])")
SNAPSHOTS = WORK / "pricecheck_pages"


# ----------------------------------------------------------------- parsing --

def amounts(text: str) -> list[tuple[int, int]]:
    """(position, dirhams) for every dirham amount in the text."""
    out = []
    for m in _AMOUNT.finditer(text):
        raw = m.group(1) or m.group(2)
        value = int(re.sub(r"[,\u00a0\u202f]", "", raw))
        if value >= MIN_PRICE:
            out.append((m.start(), value))
    return out


def bare_amounts(text: str) -> list[tuple[int, int]]:
    """Grouped numbers with no currency label, for pages that draw the dirham
    sign as an image or icon font. Only ever used when a page has no labelled
    amount at all, and only to confirm an exact match beside the model's name."""
    out = []
    for m in _BARE.finditer(text):
        value = int(m.group(1).replace(",", ""))
        if value >= MIN_PRICE:
            out.append((m.start(), value))
    return out


def _name_pattern(model: str) -> re.Pattern:
    """"Land Cruiser 70" -> land[\\s-]*cruiser[\\s-]*70, case-insensitive."""
    parts = re.findall(r"[a-z0-9]+", model.lower())
    return re.compile(r"[\s\-]*".join(map(re.escape, parts)), re.I)


def _about_one_model(url: str, model: str) -> bool:
    path = re.sub(r"[^a-z0-9]", "", urlparse(url).path.lower())
    name = re.sub(r"[^a-z0-9]", "", model.lower())
    return len(name) >= 3 and name in path


def html_text(raw: str) -> str:
    """Visible-ish text from HTML, without a parser dependency."""
    raw = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", raw)
    raw = re.sub(r"(?s)<[^>]+>", " ", raw)
    return re.sub(r"\s+", " ", html.unescape(raw))


@dataclass
class Result:
    brand: str
    model: str
    year: str
    price: int
    url: str
    verdict: str                 # confirmed | vat | differs | no price | unreachable
    seen: list[int] = field(default_factory=list)
    note: str = ""


def judge(row: dict, url: str, text: str) -> Result:
    """Compare one row with one page's text."""
    price = int(row["price_from_aed"])
    res = Result(row["brand"], row["model"], row.get("year", ""), price, url, "no price")
    found = amounts(text)
    bare = not found
    if bare:
        found = bare_amounts(text)
    if not found:
        return res
    if _about_one_model(url, row["model"]):
        near = [v for _, v in found]
    else:
        spots = [m.start() for m in _name_pattern(row["model"]).finditer(text)]
        near = [v for pos, v in found if any(abs(pos - s) <= NEAR for s in spots)]
    res.seen = sorted(set(near))[:8]
    if bare:
        res.note = "no currency label on the page; "
    if price in near:
        res.verdict = "confirmed"
    elif round(price / 1.05) in near or round(price / 1.05, -2) in near:
        res.verdict, res.note = "vat", "the site shows this price without 5% VAT"
    elif near and not bare:
        res.verdict = "differs"
        res.note = f"closest on the page: {min(near, key=lambda v: abs(v - price)):,}"
    elif near:
        # Unlabelled numbers can be anything (a mileage, a quota); they may
        # confirm an exact price but never claim a different one.
        res.note += "the price is not among the numbers beside the name"
    else:
        res.note += "prices on the page, none near this model's name"
    res.note = res.note.strip("; ")
    return res


# ---------------------------------------------------------------- fetching --

def fetch_plain(url: str) -> str:
    r = requests.get(url, headers=HEADERS, timeout=25)
    r.raise_for_status()
    return html_text(r.text)


def fetch_browser(url: str) -> str:
    """The page as a browser renders it. Needs: python -m autoedits.pricecheck --setup"""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page(user_agent=HEADERS["User-Agent"])
            page.goto(url, timeout=45_000, wait_until="domcontentloaded")
            page.wait_for_timeout(5_000)       # prices often arrive after load
            return re.sub(r"\s+", " ", page.inner_text("body"))
        finally:
            browser.close()


def page_text(url: str, cache: dict) -> str | None:
    """Plain HTML first; a real browser when the plain page shows no prices."""
    if url in cache:
        return cache[url]
    text = None
    try:
        text = fetch_plain(url)
    except requests.RequestException:
        text = None
    if not text or not amounts(text):
        try:
            text = fetch_browser(url)
        except ImportError:
            print("  (Playwright is not installed, so pages that load their "
                  "prices with JavaScript cannot be read. "
                  "Run: python -m autoedits.pricecheck --setup)")
        except Exception as exc:                        # noqa: BLE001
            print(f"  browser could not open {url}: {str(exc)[:120]}")
    cache[url] = text
    time.sleep(PAUSE)
    return text


# ---------------------------------------------------------------- choosing --

def official_pages() -> dict[tuple[str, str], str]:
    """(brand, model) -> URL from data/price_pages.csv, brand sites only."""
    if not PAGES_PATH.exists():
        return {}
    out = {}
    with open(PAGES_PATH, newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            url = (r.get("url") or "").strip()
            if url and tier_of(url) == "manufacturer":
                out[(r["brand"].strip().lower(), r["model"].strip().lower())] = url
            elif url:
                print(f"  price_pages.csv: skipped {url} (not a brand site in sources.csv)")
    return out


def page_for(row: dict, extra: dict) -> str | None:
    if tier_of(row.get("source_url", "")) == "manufacturer":
        return row["source_url"]
    return extra.get((row["brand"].lower(), row["model"].lower()))


def due(rows: list[dict], within_days: int = 21) -> list[dict]:
    today = date.today()
    out = []
    for r in rows:
        if not cars.usable(r):
            continue
        d = cars.expires_on(r)
        if d is not None and (d - today).days <= within_days:
            out.append(r)
    return out


# ---------------------------------------------------------------- applying --

def _key(r: dict) -> tuple:
    return (r["brand"], r["model"], r.get("year", ""), r["price_from_aed"],
            r.get("source_url", ""))


def apply(confirmed: list[dict], path: Path | None = None, today: str | None = None) -> int:
    """Move checked_on to today on these rows. Every other line is left byte-for-byte."""
    path = path or cars.CSV_PATH
    today = today or date.today().isoformat()
    want = {_key(r) for r in confirmed}
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    header = next(csv.reader([lines[0]]))
    changed = 0
    for i, line in enumerate(lines[1:], start=1):
        vals = next(csv.reader([line]), None)
        if not vals or len(vals) != len(header):
            continue
        row = dict(zip(header, vals))
        if _key(row) in want and row.get("checked_on") != today:
            row["checked_on"] = today
            buf = io.StringIO()
            csv.writer(buf, lineterminator="").writerow([row[h] for h in header])
            lines[i] = buf.getvalue() + ("\n" if line.endswith("\n") else "")
            changed += 1
    if changed:
        path.write_text("".join(lines), encoding="utf-8")
    return changed


# --------------------------------------------------------------------- run --

def run(all_rows: bool = False, brand: str | None = None, do_apply: bool = False,
        fetch=page_text, verbose: bool = True) -> list[Result]:
    rows = cars.load()
    pick = rows if all_rows or brand else due(rows)
    if brand:
        pick = [r for r in pick if r["brand"].lower() == brand.lower()]
    pick = [r for r in pick if (r.get("price_from_aed") or "").isdigit()]
    extra = official_pages()

    results, no_page, cache, urls = [], [], {}, set()
    for r in pick:
        url = page_for(r, extra)
        if not url:
            no_page.append(r)
            continue
        if url not in urls and len(urls) >= MAX_PAGES:
            continue
        urls.add(url)
        if verbose:
            print(f"  {r['brand']} {r['model']} ...", end=" ", flush=True)
        text = fetch(url, cache)
        res = (judge(r, url, text) if text else
               Result(r["brand"], r["model"], r.get("year", ""),
                      int(r["price_from_aed"]), url, "unreachable"))
        results.append((r, res))
        if text and res.verdict == "no price":
            # What the checker actually saw, so a page it cannot read can be
            # diagnosed without guessing.
            SNAPSHOTS.mkdir(parents=True, exist_ok=True)
            name = re.sub(r"[^a-z0-9]+", "_", url.lower().split("//", 1)[-1])[:90]
            (SNAPSHOTS / f"{name}.txt").write_text(text, encoding="utf-8")
        if verbose:
            print(res.verdict + (f" ({res.note})" if res.note else ""))

    out = WORK / f"pricecheck_{date.today().isoformat()}.csv"
    with open(out, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["brand", "model", "year", "our_price", "verdict", "seen_near_name",
                    "note", "url"])
        for _, x in results:
            w.writerow([x.brand, x.model, x.year, x.price, x.verdict,
                        " ".join(f"{v}" for v in x.seen), x.note, x.url])

    counts: dict[str, int] = {}
    for _, x in results:
        counts[x.verdict] = counts.get(x.verdict, 0) + 1
    if verbose:
        print(f"\n  {len(results)} checked: " +
              ", ".join(f"{n} {k}" for k, n in sorted(counts.items())))
        if no_page:
            print(f"  {len(no_page)} have no brand page on file (their source is a "
                  f"listing site). Add one per model to data/price_pages.csv, e.g.:")
            for r in no_page[:5]:
                print(f"      {r['brand']},{r['model']},https://...")
        print(f"  Report: {out}")
        if any(x.verdict == "no price" for _, x in results):
            print(f"  Pages with no readable price were saved as text in {SNAPSHOTS}")

    if do_apply:
        n = apply([r for r, x in results if x.verdict == "confirmed"])
        if verbose:
            print(f"  --apply: {n} row(s) re-dated to today in data/cars.csv. "
                  f"Prices were not changed.")
    return [x for _, x in results]


def setup() -> int:
    """Install Playwright and its Chromium into this environment (one time)."""
    for cmd in ([sys.executable, "-m", "pip", "install", "playwright"],
                [sys.executable, "-m", "playwright", "install", "chromium"]):
        print("$ " + " ".join(cmd[1:]))
        if subprocess.run(cmd).returncode != 0:
            print("\n  That step failed. On Ubuntu, if Chromium complains about "
                  "missing libraries, run once:\n"
                  "      sudo python -m playwright install-deps chromium")
            return 1
    print("\n  Ready. Try: python -m autoedits.pricecheck --brand toyota")
    return 0


if __name__ == "__main__":
    args = sys.argv[1:]
    if "--help" in args or "-h" in args:
        print(__doc__)
        raise SystemExit(0)
    if "--setup" in args:
        raise SystemExit(setup())
    brand = args[args.index("--brand") + 1] if "--brand" in args else None
    res = run(all_rows="--all" in args, brand=brand, do_apply="--apply" in args)
    raise SystemExit(0)
