"""Free-Value-Modus: Kostenloses > 40 € — Prefilter, Wert-Alarm, nativer Suchauftrag."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from app.notify import format_caption
from app.scoring import _parse_verdict, is_alarm, prefilter_free
from app.service import NATIVE_FREE_SEARCH, ensure_native_searches
from app.storage import Store

HINTS = ["sofa", "fahrrad", "waschmaschine", "klavier"]


def test_prefilter_free():
    ok, _ = prefilter_free(price_eur=0.0, title="Sofa zu verschenken",
                           description="Gut erhalten", exclude_keywords=["defekt"],
                           value_hints=HINTS)
    assert ok
    # Kategorie „Zu verschenken“: Preis-Element kann fehlen -> None ist ok
    ok2, _ = prefilter_free(price_eur=None, title="Klavier abzugeben",
                            description="", exclude_keywords=[], value_hints=HINTS)
    assert ok2
    # alles mit echtem Preis ist kein Free-Deal
    ok3, reason3 = prefilter_free(price_eur=25.0, title="Sofa 25 €",
                                  description="", exclude_keywords=[], value_hints=HINTS)
    assert not ok3 and reason3.startswith("not_free")
    # Defekt-Ausschluss schlägt den Wert-Hint
    ok4, reason4 = prefilter_free(price_eur=0.0, title="Sofa defekt",
                                  description="Motor defekt", exclude_keywords=["defekt"],
                                  value_hints=HINTS)
    assert not ok4 and reason4.startswith("excluded_keyword")
    # Kleinkram ohne Wert-Hint spart den LLM-Call
    ok5, reason5 = prefilter_free(price_eur=0.0, title="Baumwollpads",
                                  description="Ungeöffnet", exclude_keywords=[],
                                  value_hints=HINTS)
    assert not ok5 and reason5 == "no_value_hint"


def test_free_alarm_threshold():
    good = {"score": 85, "good_deal": True, "scam_flags": [], "estimated_value_eur": 120}
    assert is_alarm(verdict=good, discount_pct=1.0, discount_threshold=0.25,
                    mode="free_value", min_value_eur=40)
    # exakt an der Schwelle zählt, knapp darunter nicht
    assert is_alarm(verdict={**good, "estimated_value_eur": 40}, discount_pct=1.0,
                    discount_threshold=0.25, mode="free_value", min_value_eur=40)
    assert not is_alarm(verdict={**good, "estimated_value_eur": 39.9}, discount_pct=1.0,
                        discount_threshold=0.25, mode="free_value", min_value_eur=40)
    # Betrugsflagblocker gilt auch im Free-Modus
    assert not is_alarm(verdict={**good, "scam_flags": ["Nur Vorkasse"]}, discount_pct=1.0,
                        discount_threshold=0.25, mode="free_value", min_value_eur=40)


def test_estimated_value_parsing():
    assert _parse_verdict('{"score": 90, "good_deal": true, "estimated_value_eur": 250.5}')["estimated_value_eur"] == 250.5
    assert _parse_verdict('{"score": 90, "estimated_value_eur": "1.234,50 €"}')["estimated_value_eur"] == 1234.5
    assert _parse_verdict('{"score": 90, "estimated_value_eur": "450"}')["estimated_value_eur"] == 450.0
    assert _parse_verdict('{"score": 90}')["estimated_value_eur"] == 0.0


def test_free_caption_without_median():
    cap = format_caption(title="Sofa zu verschenken", url="https://x/1", price_eur=0.0,
                         median_eur=None, discount_pct=None,
                         verdict={"score": 88, "estimated_value_eur": 150, "reasons": ["guter Zustand"]},
                         location="10115 Berlin")
    assert "KOSTENLOS" in cap and "150" in cap


def test_caption_has_browser_fallback_link():
    # Kleinanzeigen-App reklamiert alle https-Links (assetlinks) und landet
    # oft falsch -> http-Variante + Klartext-URL als Ausweichweg mitschicken
    url = "https://www.kleinanzeigen.de/s-anzeige/x/123-1-1"
    cap = format_caption(title="Rad", url=url, price_eur=100.0, median_eur=200.0,
                         discount_pct=0.5, verdict={"score": 80, "reasons": []},
                         location=None)
    assert f'href="http://www.kleinanzeigen.de/s-anzeige/x/123-1-1"' in cap
    assert f"<code>{url}</code>" in cap
    assert "im Browser öffnen" in cap


def test_migration_from_old_schema(tmp_path):
    import sqlite3
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.execute("""CREATE TABLE searches (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE NOT NULL,
        url TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
        variants_json TEXT NOT NULL DEFAULT '[]', exclude_json TEXT NOT NULL DEFAULT '[]',
        discount_threshold REAL NOT NULL DEFAULT 0.25, poll_minutes INTEGER NOT NULL DEFAULT 10,
        seeded INTEGER NOT NULL DEFAULT 0, last_poll TEXT)""")
    conn.execute("INSERT INTO searches (name,url) VALUES ('alt','https://example.invalid')")
    conn.commit(); conn.close()

    store = Store(db)  # Migration muss mode/min_value/hints ergänzen, ohne die Zeile zu verlieren
    row = store.searches(enabled_only=False)[0]
    assert row["name"] == "alt" and row["mode"] == "deal" and row["min_value_eur"] == 40
    # zweites Öffnen (CT-Neustart) darf nicht scheitern
    Store(db)


def test_wohnwand_passes_prefilter_with_default_hints():
    from app.scoring import DEFAULT_FREE_VALUE_HINTS
    # Der gemeldete Fall: Titel "Wohnwand zu verschenken", Beschreibung nur "Zu verschenken"
    ok, reason = prefilter_free(price_eur=0.0, title="Wohnwand zu verschenken",
                                description="Zu verschenken", exclude_keywords=[],
                                value_hints=DEFAULT_FREE_VALUE_HINTS)
    assert ok, reason
    assert "wohnwand" in DEFAULT_FREE_VALUE_HINTS


def test_free_search_judges_on_first_poll_but_deal_seeds(tmp_path, monkeypatch):
    from app.parser import Listing
    import app.service as service

    def fake_fetch(url, profile):
        return [Listing(ad_id="1", title="Sofa zu verschenken", url="https://x/1",
                        price_text="Zu verschenken", price_eur=0.0, negotiable=False,
                        location="97993 Creglingen", posted_hint="Heute",
                        description="Gut erhalten", image_url=None, shipping=False)]

    calls = []
    def fake_judge(store, row, listing, variant):
        calls.append(listing.ad_id)
        store.set_verdict(row["id"], listing.ad_id, status="judged",
                          median_eur=None, discount_pct=1.0, score=80,
                          verdict={"score": 80, "good_deal": True})
        return {"outcome": "judged"}

    monkeypatch.setattr(service, "fetch_search_page_sync", fake_fetch)
    monkeypatch.setattr(service, "judge_and_maybe_notify", fake_judge)

    # Free-Value: schon der erste Poll bewertet (kein Median nötig)
    store = Store(tmp_path / "free.db")
    sid = store.upsert_search({"name": "free", "url": "https://example.invalid/f",
                               "mode": "free_value"})
    service.poll_search(store, store.get_search(sid), None)
    assert calls == ["1"]
    assert store.get_search(sid)["seeded"] == 1

    # Deal-Modus: erster Poll seedet nur (Median-Sample), keine Bewertung
    calls.clear()
    store2 = Store(tmp_path / "deal.db")
    sid2 = store2.upsert_search({"name": "deal", "url": "https://example.invalid/d",
                                 "mode": "deal"})
    service.poll_search(store2, store2.get_search(sid2), None)
    assert calls == []
    assert store2.get_search(sid2)["seeded"] == 1


def test_re_evaluate_seeded_free_listings(tmp_path, monkeypatch):
    import app.service as service
    from app.parser import Listing

    store = Store(tmp_path / "re.db")
    sid = store.upsert_search({"name": "free", "url": "https://example.invalid/f",
                               "mode": "free_value"})
    store.record_listing(sid, Listing(
        ad_id="7", title="Wohnwand zu verschenken", url="https://x/7",
        price_text="Zu verschenken", price_eur=0.0, negotiable=False,
        location="97993 Creglingen", posted_hint="Heute",
        description="Zu verschenken", image_url=None), None)
    store.set_verdict(sid, "7", status="seeded", median_eur=None,
                      discount_pct=None, score=None, verdict=None)

    def fake_judge(store_, row, listing, variant):
        store_.set_verdict(row["id"], listing.ad_id, status="judged",
                           median_eur=None, discount_pct=1.0, score=75,
                           verdict={"score": 75, "estimated_value_eur": 55})
        return {"outcome": "judged"}

    monkeypatch.setattr(service, "judge_and_maybe_notify", fake_judge)
    counts = service.re_evaluate_listings(store)
    assert counts["checked"] == 1 and counts["judged"] == 1
    # zweiter Lauf: nichts mehr seeded
    assert service.re_evaluate_listings(store)["checked"] == 0


def test_ensure_free_value_hints_merges_defaults(tmp_path):
    from app.service import ensure_free_value_hints
    store = Store(tmp_path / "h.db")
    sid = store.upsert_search({"name": "f", "url": "https://example.invalid/f",
                               "mode": "free_value", "value_hints": ["slugwort"]})
    assert ensure_free_value_hints(store) == 1
    row = store.get_search(sid)
    import json as _json
    hints = _json.loads(row["value_hints_json"])
    assert "slugwort" in hints and "wohnwand" in hints
    assert ensure_free_value_hints(store) == 0  # idempotent


def test_run_once_seeds_yaml_example_and_native_on_fresh_db(tmp_path, monkeypatch):
    """Fresh-install order (found in simulation): YAML example AND native
    free search must both land in an empty DB."""
    import app.service as service
    monkeypatch.setattr(service, "fetch_search_page_sync", lambda url, profile: [])
    store = Store(tmp_path / "fresh.db")
    example = {"name": "Beispiel", "url": "https://example.invalid/b",
               "mode": "deal"}
    service.run_once(store, [example], None)
    names = [r["name"] for r in store.searches(enabled_only=False)]
    assert "Beispiel" in names
    assert any("Kostenloses" in n for n in names)


def test_native_search_created_once_and_stays_deleted(tmp_path):
    store = Store(tmp_path / "t.db")
    assert ensure_native_searches(store) is True
    rows = store.searches(enabled_only=False)
    assert len(rows) == 1
    row = rows[0]
    assert row["name"] == NATIVE_FREE_SEARCH["name"]
    assert row["mode"] == "free_value" and row["min_value_eur"] == 40
    assert row["enabled"] == 1
    assert "zu-verschenken" in row["url"]

    # zweiter Aufruf legt nichts Neues an
    assert ensure_native_searches(store) is False
    assert len(store.searches(enabled_only=False)) == 1

    # Löschen in der UI wird respektiert (Meta-Flag verhindert Neu-Anlage)
    store.delete_search(row["id"])
    assert ensure_native_searches(store) is False
    assert store.searches(enabled_only=False) == []
