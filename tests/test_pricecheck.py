"""The official-site price checker, with the web stubbed. Nothing is fetched.

    python tests/test_pricecheck.py
"""

from __future__ import annotations

import io
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from autoedits import pricecheck as PC               # noqa: E402

ROW = {"brand": "Toyota", "model": "Land Cruiser 70", "year": "2026",
       "price_from_aed": "177900", "source_url": "https://www.toyota.ae/en/new-cars",
       "checked_on": "2026-09-06", "confidence": "single-source"}


def test_the_dirham_formats_on_brand_sites_are_read():
    text = ("from AED 120,900 | 99,900 AED | Dhs 64,500 | AED145000 | "
            "AED 1,099 per month | 2,500 km | from AED 84,900.00")
    assert [v for _, v in PC.amounts(text)] == [120900, 99900, 64500, 145000, 84900]


def test_a_price_beside_another_model_does_not_confirm():
    """On a page listing every model, 177,900 under the Land Cruiser FJ is not
    a confirmation of the Land Cruiser 70."""
    text = ("Land Cruiser 70 Starting from AED 189,900 " + "x " * 400 +
            "Land Cruiser FJ Starting from AED 177,900")
    r = PC.judge(ROW, "https://www.toyota.ae/en/new-cars", text)
    assert r.verdict == "differs" and r.seen == [189900], r


def test_the_price_next_to_the_name_confirms():
    text = "Land Cruiser 70 | Starting from AED 177,900 | Book a test drive"
    assert PC.judge(ROW, "https://www.toyota.ae/en/new-cars", text).verdict == "confirmed"
    # "Land-Cruiser 70" and other spacing still count as the name.
    text = "LAND-CRUISER70 from AED 177,900"
    assert PC.judge(ROW, "https://www.toyota.ae/en/new-cars", text).verdict == "confirmed"


def test_a_page_about_one_model_needs_no_name_test():
    url = "https://www.toyota.ae/en/new-cars/land-cruiser-70"
    assert PC.judge(ROW, url, "Starting from AED 177,900").verdict == "confirmed"


def test_a_price_without_vat_is_reported_not_confirmed():
    row = dict(ROW, price_from_aed="89145")            # 84,900 + 5% VAT
    r = PC.judge(row, "https://x/land-cruiser-70", "From AED 84,900 excl. VAT")
    assert r.verdict == "vat", r


def test_a_number_after_a_price_is_not_glued_onto_it():
    assert [v for _, v in PC.amounts("AED 71,900 360 view | AED\u00a0120\u00a0900")] \
        == [71900, 120900]


def test_the_new_dirham_sign_counts_as_a_currency():
    assert [v for _, v in PC.amounts("\u20c3 177,900")] == [177900]


def test_a_page_without_currency_labels_can_confirm_but_not_contradict():
    """toyota.ae (11 Nov 2026) returned 30 rows with no price: its figures
    carry no "AED" text, most likely the new dirham sign drawn as an icon."""
    ok = PC.judge(ROW, "https://www.toyota.ae/en/new-cars",
                  "Land Cruiser 70 Starting from 177,900")
    assert ok.verdict == "confirmed" and "no currency label" in ok.note, ok
    other = PC.judge(ROW, "https://www.toyota.ae/en/new-cars",
                     "Land Cruiser 70 Starting from 189,900 | 12,500 km")
    assert other.verdict == "no price", "an unlabelled number contradicted a price"


def test_a_page_with_no_prices_says_so():
    r = PC.judge(ROW, "https://x/land-cruiser-70", "Book a test drive today")
    assert r.verdict == "no price"


def test_only_brand_sites_are_used():
    agg = dict(ROW, source_url="https://www.zigwheels.ae/new-cars/toyota")
    assert PC.page_for(ROW, {}) == ROW["source_url"]
    assert PC.page_for(agg, {}) is None
    assert PC.page_for(agg, {("toyota", "land cruiser 70"):
                             "https://www.toyota.ae/en/new-cars/lc70"}).endswith("lc70")


def test_apply_moves_only_the_date_of_confirmed_rows():
    head = "brand,model,year,segment,powertrain,price_from_aed,price_to_aed,source_url,checked_on,confidence,notes\n"
    lines = [
        'Toyota,Land Cruiser 70,2026,Full Size SUV,Petrol,177900,,https://www.toyota.ae/en/new-cars,2026-09-06,single-source,"a, b"\n',
        'Toyota,Yaris,2026,Sedan,Petrol,64900,,https://www.toyota.ae/en/new-cars,2026-09-06,cross-checked,\n',
    ]
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "cars.csv"
        p.write_text(head + "".join(lines), encoding="utf-8")
        n = PC.apply([ROW], path=p, today="2026-11-11")
        out = p.read_text(encoding="utf-8").splitlines(keepends=True)
    assert n == 1
    assert out[0] == head and out[2] == lines[1], "an unrelated line changed"
    assert out[1] == lines[0].replace("2026-09-06", "2026-11-11"), out[1]
    assert "177900" in out[1], "the price changed"


def test_the_browser_is_used_only_when_plain_html_shows_no_prices():
    calls = []
    real = PC.fetch_plain, PC.fetch_browser, PC.PAUSE
    try:
        PC.PAUSE = 0
        PC.fetch_plain = lambda u: calls.append("plain") or (
            "AED 177,900" if "static" in u else "<div id=app></div>")
        PC.fetch_browser = lambda u: calls.append("browser") or "AED 177,900"
        PC.page_text("https://static/x", {})
        PC.page_text("https://spa/x", {})
    finally:
        PC.fetch_plain, PC.fetch_browser, PC.PAUSE = real
    assert calls == ["plain", "plain", "browser"], calls


def test_a_run_reports_and_does_not_write_without_apply():
    real_load, real_extra = PC.cars.load, PC.official_pages
    real_apply = PC.apply
    try:
        PC.cars.load = lambda: [dict(ROW)]
        PC.official_pages = lambda: {}
        PC.apply = lambda *a, **k: (_ for _ in ()).throw(AssertionError("wrote"))
        with redirect_stdout(io.StringIO()):
            res = PC.run(all_rows=True,
                         fetch=lambda url, cache: "Land Cruiser 70 AED 177,900")
    finally:
        PC.cars.load, PC.official_pages, PC.apply = real_load, real_extra, real_apply
    assert [r.verdict for r in res] == ["confirmed"]


if __name__ == "__main__":
    bad = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"ok    {name}")
            except AssertionError as exc:
                bad += 1
                print(f"FAIL  {name}\n      {exc}")
    raise SystemExit(bad)
