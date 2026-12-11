"""KI-Freitext -> Suchauftrag: Sanitizing deterministisch, Endpoint ohne/mit Mock-KI."""
import os
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="dealradar-ai-test-")
os.environ.setdefault("DEALRADAR_DB", str(Path(_TMP) / "test.db"))
os.environ["DEALRADAR_SETTINGS"] = str(Path(_TMP) / "settings.json")
os.environ.pop("OPENROUTER_API_KEY", None)

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))

from app.service import sanitize_search_proposal, slugify_keywords  # noqa: E402
from app.scoring import JudgeError  # noqa: E402


def test_slugify():
    assert slugify_keywords("ROG Ally X!") == "rog-ally-x"
    assert slugify_keywords("E-Bike, 28 Zoll") == "e-bike-28-zoll"
    assert slugify_keywords("Käfer & Co.") == "kafer-co"
    assert slugify_keywords("   ") == ""


def test_sanitize_local_shipping_and_clamps():
    cfg = sanitize_search_proposal({
        "name": "E-Bike Creglingen", "keywords": "e-bike",
        "mode": "deal", "fulfillment": "local", "home_plz": "97993",
        "radius_km": 9999, "discount_threshold": 5, "poll_minutes": 1,
        "exclude_keywords": ["defekt", "kaputt"],
        "variants": [{"name": "29 Zoll", "keywords": ["29"]}, {"bad": True}],
    })
    assert cfg["url"] == "https://www.kleinanzeigen.de/s-suche/e-bike/k0"
    assert cfg["fulfillment"] == "local" and cfg["home_plz"] == "97993"
    assert cfg["radius_km"] == 500  # geklemmt
    assert cfg["discount_threshold"] == 0.9
    assert cfg["poll_minutes"] == 5  # Minimum
    assert cfg["variants"] == [{"name": "29 Zoll", "keywords": ["29"]}]

    # ungültige PLZ -> Umkreis verworfen statt kaputte URL
    cfg2 = sanitize_search_proposal({
        "name": "x", "keywords": "sofa", "fulfillment": "local",
        "home_plz": "keine-plz", "radius_km": 10})
    assert cfg2["fulfillment"] == "any" and cfg2["home_plz"] == ""

    # Free-Modus bekommt die Zu-verschenken-URL, keine KI-URL
    cfg3 = sanitize_search_proposal({
        "name": "Gratis Möbel", "keywords": "sofa", "mode": "free_value",
        "fulfillment": "shipping"})
    assert cfg3["url"] == "https://www.kleinanzeigen.de/s-zu-verschenken/k0"
    assert cfg3["min_value_eur"] == 40


def test_sanitize_empty_keywords_fails():
    try:
        sanitize_search_proposal({"name": "x", "keywords": "!!!"})
        raise AssertionError("JudgeError erwartet")
    except JudgeError:
        pass


def test_endpoint_requires_key_then_creates_with_mock(monkeypatch):
    from fastapi.testclient import TestClient
    import app.main as main_module

    client = TestClient(main_module.app)
    # sicherstellen: kein Key hinterlegt
    client.post("/api/settings", json={"clear": ["openrouter_api_key"]})

    r = client.post("/api/search-orders/from-text", json={"text": "E-Bike mit Versand"})
    assert r.status_code == 400
    assert "KI nicht konfiguriert" in r.json()["error"]

    # Key setzen + KI-Antwort mocken (kein echter LLM-Call in Tests)
    client.post("/api/settings", json={"openrouter_api_key": "sk-test-key"})
    def fake_propose(text, settings):
        assert "E-Bike" in text
        return sanitize_search_proposal({
            "name": "E-Bike (KI-Test)", "keywords": "e-bike",
            "fulfillment": "shipping", "exclude_keywords": ["defekt"]})
    monkeypatch.setattr("app.service.propose_search_from_text", fake_propose)

    r2 = client.post("/api/search-orders/from-text",
                     json={"text": "Ich suche ein E-Bike, nur mit Versand", "create": True})
    assert r2.status_code == 200, r2.text
    assert r2.json()["created"] is True
    sid = r2.json()["id"]
    assert r2.json()["search"]["fulfillment"] == "shipping"
    try:
        assert any(s["id"] == sid for s in client.get("/api/searches").json())
    finally:
        client.delete(f"/api/searches/{sid}")

    html = client.get("/suchauftraege").text
    for marker in ('id="ai-text"', "Von KI anlegen lassen", 'id="search-result"',
                   "Suchauftrag gespeichert", "createFromText"):
        assert marker in html, marker
