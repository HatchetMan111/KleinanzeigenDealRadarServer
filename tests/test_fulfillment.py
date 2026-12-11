"""Erfüllung: Nur-Versand-Filter + Abhol-Umkreis (URL-Parameter + Distanz-Gate)."""
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from app.parser import parse_search_page
from app.scoring import fulfillment_ok
from app.service import build_effective_url
from app.storage import Store

FIXTURE = Path(__file__).parent / "fixtures" / "search_page.html"


def test_variant_median_without_variants_uses_overall_median(tmp_path):
    """Regression: Suchen OHNE Varianten bekamen nie einen Median (None-Fallback
    suchte nur Varianten mit >=3 Samples) -> nie bewertet, Marktwert '—'."""
    from app.parser import Listing
    store = Store(tmp_path / "novar.db")
    sid = store.upsert_search({"name": "Pcs", "url": "https://example.invalid/p"})
    for i, price in enumerate([150, 149, 100, 200, 120]):
        store.record_listing(sid, Listing(
            ad_id=str(i), title=f"PC {i}", url=f"https://x/{i}", price_text=f"{price} €",
            price_eur=float(price), negotiable=False, location="97993 Creglingen",
            posted_hint=None, description="", image_url=None), None)
    med, n = store.variant_median(sid, None)
    assert n == 5 and med == 149.0
    # Mit ausgeschlossener eigener Anzeige bleibt der Median stabil
    med2, n2 = store.variant_median(sid, None, exclude_ad_id="0")
    assert n2 == 4 and med2 == 134.5


def test_wanted_detection_and_median_exclusion(tmp_path):
    from app.parser import Listing, is_wanted
    assert is_wanted("Suche ausgemusterten PC / Workstation")
    assert is_wanted("Suche: Fahrrad")
    assert is_wanted("Gaming PC gesucht")
    assert is_wanted("HP Z420", "Ich suche einen PC fürs Büro")
    assert not is_wanted("HP Z420 Workstation zu verkaufen")

    store = Store(tmp_path / "w.db")
    sid = store.upsert_search({"name": "Pcs", "url": "https://example.invalid/p"})
    def mk(ad_id, price, wanted=False):
        return Listing(ad_id=ad_id, title="Suche PC" if wanted else f"PC {ad_id}",
                       url=f"https://x/{ad_id}", price_text=f"{price} €",
                       price_eur=float(price), negotiable=False,
                       location="97993 Creglingen", posted_hint=None,
                       description="", image_url=None, wanted=wanted)
    for i, p in enumerate([100, 120, 140]):
        store.record_listing(sid, mk(str(i), p), None)
    store.record_listing(sid, mk("99", 9999, wanted=True), None)  # darf Median nicht ziehen
    med, n, mn, mx = store.variant_stats(sid, None)
    assert (med, n, mn, mx) == (120.0, 3, 100.0, 140.0)
    med2, _ = store.variant_median(sid, None)
    assert med2 == 120.0


def test_re_evaluate_deal_seeded_with_mode_any(tmp_path, monkeypatch):
    import app.service as service
    from app.parser import Listing
    store = Store(tmp_path / "rd.db")
    sid = store.upsert_search({"name": "Pcs", "url": "https://example.invalid/p",
                               "mode": "deal"})
    store.record_listing(sid, Listing(
        ad_id="5", title="HP Z420", url="https://x/5", price_text="45 €",
        price_eur=45.0, negotiable=False, location="97993 Creglingen",
        posted_hint=None, description="", image_url=None), None)
    store.set_verdict(sid, "5", status="seeded", median_eur=None,
                      discount_pct=None, score=None, verdict=None)
    # Default (free_value) fasst Deal-Seeded nicht an
    assert service.re_evaluate_listings(store)["checked"] == 0

    def fake_judge(store_, row, listing, variant):
        store_.set_verdict(row["id"], listing.ad_id, status="judged",
                           median_eur=200.0, discount_pct=0.77, score=80,
                           verdict={"score": 80, "estimated_value_eur": 110})
        return {"outcome": "judged"}
    monkeypatch.setattr(service, "judge_and_maybe_notify", fake_judge)
    counts = service.re_evaluate_listings(store, mode=None)
    assert counts["checked"] == 1 and counts["judged"] == 1


def test_parser_shipping_flag_on_live_fixture():
    listings = parse_search_page(FIXTURE.read_text(encoding="utf-8"))
    assert any(l.shipping for l in listings)
    assert any(not l.shipping for l in listings)
    # Fixture stammt aus einer Suche OHNE Umkreis -> keine Distanz-Angaben
    assert all(l.distance_km is None for l in listings)


def test_parser_distance_and_shipping_from_card():
    html = """<html><body><ul>
    <li><article>
      <h3><a href="/s-anzeige/testrad/123456789-1-1">Testrad</a></h3>
      <div>97980 Bad Mergentheim (24 km)</div>
      <p>100 €</p><span>Versand möglich</span>
    </article></li>
    <li><article>
      <h3><a href="/s-anzeige/testrad2/123456790-1-1">Nur Abholung</a></h3>
      <div>97980 Bad Mergentheim (ca. 25 km)</div>
      <p>50 € VB</p>
    </article></li>
    </ul></body></html>"""
    ls = parse_search_page(html)
    assert len(ls) == 2
    assert ls[0].shipping is True and ls[0].distance_km == 24.0
    assert ls[0].location == "97980 Bad Mergentheim"
    assert ls[1].shipping is False and ls[1].distance_km == 25.0


def test_fulfillment_ok_logic():
    assert fulfillment_ok(fulfillment="any", shipping=False, distance_km=999)[0]
    assert fulfillment_ok(fulfillment="shipping", shipping=True, distance_km=None)[0]
    ok, reason = fulfillment_ok(fulfillment="shipping", shipping=False, distance_km=None)
    assert not ok and "Versand" in reason
    assert fulfillment_ok(fulfillment="local", shipping=False, distance_km=20, radius_km=25)[0]
    # +2 km Toleranz (Kleinanzeigen rundet "ca.")
    assert fulfillment_ok(fulfillment="local", shipping=False, distance_km=27, radius_km=25)[0]
    ok2, reason2 = fulfillment_ok(fulfillment="local", shipping=False, distance_km=80, radius_km=25)
    assert not ok2 and "Umkreis" in reason2
    # keine Distanz-Angabe -> serverseitige Filterung vertrauen
    assert fulfillment_ok(fulfillment="local", shipping=False, distance_km=None, radius_km=25)[0]


def test_build_effective_url():
    row = {"url": "https://www.kleinanzeigen.de/s-suche/fahrrad/k0",
           "fulfillment": "local", "home_plz": "97993", "radius_km": 30}
    url = build_effective_url(row)
    assert "locationStr=97993" in url and "radius=30" in url

    # Nutzer-URL mit eigener Filterung wird nicht überschrieben
    row2 = {**row, "url": "https://www.kleinanzeigen.de/s-suche/fahrrad/k0?locationStr=10115&radius=5"}
    url2 = build_effective_url(row2)
    assert "locationStr=10115" in url2 and "radius=5" in url2 and "97993" not in url2

    # shipping/any: URL unverändert
    row3 = {**row, "fulfillment": "shipping"}
    assert build_effective_url(row3) == row["url"]
    row4 = {**row, "fulfillment": "local", "home_plz": ""}
    assert build_effective_url(row4) == row["url"]


def test_storage_fulfillment_roundtrip_and_migration(tmp_path):
    store = Store(tmp_path / "t.db")
    sid = store.upsert_search({
        "name": "Lokal", "url": "https://example.invalid/s",
        "fulfillment": "local", "home_plz": "97993", "radius_km": 15,
    })
    row = store.get_search(sid)
    assert row["fulfillment"] == "local" and row["home_plz"] == "97993" and row["radius_km"] == 15

    # alte listings-Tabelle (ohne shipping/distance) wird migriert, Daten bleiben
    db = tmp_path / "old2.db"
    conn = sqlite3.connect(db)
    conn.execute("""CREATE TABLE listings (
        search_id INTEGER NOT NULL, ad_id TEXT NOT NULL, title TEXT,
        PRIMARY KEY (search_id, ad_id))""")
    conn.execute("INSERT INTO listings VALUES (1,'42','Alt-Inserat')")
    conn.commit(); conn.close()
    store2 = Store(db)
    cols = {r[1] for r in store2.db.execute("PRAGMA table_info(listings)")}
    assert {"shipping", "distance_km"} <= cols
    assert store2.db.execute("SELECT title FROM listings WHERE ad_id='42'").fetchone()[0] == "Alt-Inserat"
    Store(db)  # zweites Öffnen darf nicht knallen
