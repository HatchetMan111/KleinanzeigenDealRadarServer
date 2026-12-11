import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent.parent / "spike"))

from app.parser import parse_search_page, parse_price
from app.scoring import _parse_verdict, is_alarm, match_variant, prefilter
from app.storage import Store

FIXTURE = Path(__file__).parent / "fixtures" / "search_page.html"


def test_parse_price():
    assert parse_price("420 € VB") == (420.0, True)
    assert parse_price("1.234,50 €") == (1234.50, False)
    assert parse_price("Zu verschenken") == (0.0, False)
    assert parse_price(None) == (None, False)


def test_parser_on_live_fixture():
    listings = parse_search_page(FIXTURE.read_text(encoding="utf-8"))
    assert len(listings) == 25
    assert all(l.ad_id and l.price_eur is not None and l.title for l in listings)
    assert len({l.ad_id for l in listings}) == 25  # dedup key works
    assert all(l.description and l.image_url for l in listings)


def test_variant_medians_separate_models():
    listings = parse_search_page(FIXTURE.read_text(encoding="utf-8"))
    variants = [
        {"name": "ally-x", "keywords": ["ally x", "xbox ally x", "allyx"]},
        {"name": "z1", "keywords": ["z1"]},
    ]
    groups = {}
    for l in listings:
        v = match_variant(l.title, variants) or "?"
        groups.setdefault(v, []).append(l.price_eur)
    ally_x_median = statistics.median(groups["ally-x"])
    z1_median = statistics.median(groups["z1"])
    # The whole point: Z1 and Ally X must NOT share one median.
    assert ally_x_median > 700
    assert z1_median < 500
    assert ally_x_median - z1_median > 250


def test_prefilter_and_alarm_logic():
    ok, disc, _ = prefilter(price_eur=575, title="ROG Ally X", median_eur=800,
                            sample_n=12, exclude_keywords=[], discount_threshold=0.25)
    assert ok and disc == pytest_approx(0.28125)
    ok2, _, reason = prefilter(price_eur=780, title="ROG Ally X", median_eur=800,
                               sample_n=12, exclude_keywords=[], discount_threshold=0.25)
    assert not ok2 and "discount_too_small" in reason
    ok3, _, reason3 = prefilter(price_eur=300, title="defekt Gerät", median_eur=800,
                                sample_n=12, exclude_keywords=["defekt"], discount_threshold=0.25)
    assert not ok3 and "excluded_keyword" in reason3
    ok4, _, reason4 = prefilter(price_eur=300, title="x", median_eur=800,
                                sample_n=3, exclude_keywords=[], discount_threshold=0.25)
    assert not ok4 and "insufficient_market_data" in reason4

    good = {"score": 85, "good_deal": True, "scam_flags": []}
    assert is_alarm(verdict=good, discount_pct=0.30, discount_threshold=0.25)
    assert not is_alarm(verdict={**good, "scam_flags": ["Nur Vorkasse per Überweisung"]},
                        discount_pct=0.30, discount_threshold=0.25)
    assert not is_alarm(verdict={**good, "score": 40}, discount_pct=0.30, discount_threshold=0.25)


def pytest_approx(v):
    return v  # exact arithmetic in these fixtures


def test_parse_verdict_resilience():
    v = _parse_verdict('```json\n{"score": 88, "good_deal": true, "scam_flags": [], "reasons": ["günstig"]}\n```')
    assert v["score"] == 88 and v["good_deal"] is True
    v2 = _parse_verdict('Hier ist das Urteil: {"score": 10, "good_deal": false} danke')
    assert v2["score"] == 10 and v2["good_deal"] is False


def test_store_dedup_and_median(tmp_path):
    store = Store(tmp_path / "t.db")
    sid = store.upsert_search({
        "name": "test", "url": "https://example.invalid/s",
        "variants": [{"name": "ally-x", "keywords": ["ally x"]}],
    })
    from app.parser import Listing

    def mk(ad_id, price, title="ROG Ally X"):
        return Listing(ad_id=ad_id, title=title, url=f"https://x/{ad_id}",
                       price_text=f"{price} €", price_eur=float(price), negotiable=False,
                       location="10115 Berlin", posted_hint=None,
                       description="desc", image_url=None)

    assert store.record_listing(sid, mk("1", 800), "ally-x") is True
    assert store.record_listing(sid, mk("1", 800), "ally-x") is False  # dedup
    for i, p in enumerate([820, 750, 849, 890], start=2):
        store.record_listing(sid, mk(str(i), p), "ally-x")
    median, n = store.variant_median(sid, "ally-x", exclude_ad_id="999")
    assert n == 5 and median == 820.0
    # unknown variant falls back to cheapest variant median
    med2, _ = store.variant_median(sid, None, exclude_ad_id="999")
    assert med2 == 820.0
