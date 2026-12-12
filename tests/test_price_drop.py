"""Preis-Drop-Alarm: Preissenkung eines beobachteten Inserats löst Re-Bewertung aus."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from app.notify import format_caption
from app.parser import Listing
from app.storage import Store


def _listing(ad_id, price, title="HP Z420"):
    return Listing(ad_id=ad_id, title=title, url=f"https://x/{ad_id}",
                   price_text=f"{price} €", price_eur=float(price), negotiable=False,
                   location="97993 Creglingen", posted_hint=None,
                   description="", image_url=None)


def test_poll_triggers_rejudge_only_on_real_drop(tmp_path, monkeypatch):
    import app.service as service

    store = Store(tmp_path / "drop.db")
    sid = store.upsert_search({
        "name": "Pcs", "url": "https://example.invalid/p", "mode": "deal",
        "price_drop_pct": 0.15})
    calls = []
    def fake_judge(store_, row, listing, variant, price_drop_from=None):
        calls.append((listing.ad_id, price_drop_from))
        return {"outcome": "judged"}
    monkeypatch.setattr(service, "judge_and_maybe_notify", fake_judge)

    # Poll 1: Seed mit Preis 200
    monkeypatch.setattr(service, "fetch_search_page_sync",
                        lambda url, profile: [_listing("1", 200)])
    service.poll_search(store, store.get_search(sid), None)
    assert calls == []  # Seed pollt nur

    # Poll 2: Preis unverändert -> kein Re-Judge
    service.poll_search(store, store.get_search(sid), None)
    assert calls == []

    # Poll 3: kleine Senkung 200 -> 190 (5 % < 15 %) -> kein Re-Judge
    monkeypatch.setattr(service, "fetch_search_page_sync",
                        lambda url, profile: [_listing("1", 190)])
    service.poll_search(store, store.get_search(sid), None)
    assert calls == []

    # Poll 4: echte Senkung 190 -> 150 (21 % ggü. vorherigem Preis) -> Re-Judge mit Herkunftspreis
    monkeypatch.setattr(service, "fetch_search_page_sync",
                        lambda url, profile: [_listing("1", 150)])
    service.poll_search(store, store.get_search(sid), None)
    assert calls == [("1", 190.0)]
    assert store.get_listing_price(sid, "1") == 150.0


def test_drop_threshold_zero_disables(tmp_path, monkeypatch):
    import app.service as service
    store = Store(tmp_path / "drop0.db")
    sid = store.upsert_search({
        "name": "Aus", "url": "https://example.invalid/p", "mode": "deal",
        "price_drop_pct": 0})
    store.record_listing(sid, _listing("1", 500), None)
    calls = []
    monkeypatch.setattr(service, "judge_and_maybe_notify",
                        lambda *a, **k: calls.append(1) or {"outcome": "judged"})
    monkeypatch.setattr(service, "fetch_search_page_sync",
                        lambda url, profile: [_listing("1", 100)])
    service.poll_search(store, store.get_search(sid), None)
    assert calls == []


def test_judge_stores_price_drop_from_in_verdict(tmp_path, monkeypatch):
    import app.service as service
    store = Store(tmp_path / "judge.db")
    sid = store.upsert_search({
        "name": "Pcs", "url": "https://example.invalid/p", "mode": "deal",
        "discount_threshold": 0.25})
    for i in range(5):  # Median 200 als Vergleichsbasis
        store.record_listing(sid, _listing(f"m{i}", 200), None)
    store.record_listing(sid, _listing("deal1", 150), None)

    monkeypatch.setattr(service, "judge_listing", lambda **kw: {
        "score": 85, "good_deal": True, "estimated_value_eur": 180,
        "condition_notes": "gut", "scam_flags": [], "reasons": ["günstig"]})

    row = store.get_search(sid)
    out = service.judge_and_maybe_notify(
        store, row, _listing("deal1", 150), None, price_drop_from=200.0)
    assert out["outcome"] == "alarmed"
    import json
    dbrow = store.db.execute(
        "SELECT verdict_json FROM listings WHERE search_id=? AND ad_id='deal1'",
        (sid,)).fetchone()
    assert json.loads(dbrow[0])["price_drop_from"] == 200.0


def test_caption_shows_price_drop():
    cap = format_caption(
        title="HP Z420", url="https://x/1", price_eur=150.0, median_eur=200.0,
        discount_pct=0.25,
        verdict={"score": 85, "estimated_value_eur": 180, "reasons": [],
                 "price_drop_from": 200.0},
        location=None)
    assert "Preis gesenkt: 200 € → 150 € (−25%)" in cap
