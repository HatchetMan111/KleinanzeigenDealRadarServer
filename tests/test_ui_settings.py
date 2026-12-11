"""UI/settings API tests: everything enterable via the web UI, secrets masked."""
import os
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="dealradar-test-")
os.environ["DEALRADAR_DB"] = str(Path(_TMP) / "test.db")
os.environ["DEALRADAR_SETTINGS"] = str(Path(_TMP) / "settings.json")
for k in ("OPENROUTER_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "OPENROUTER_MODEL"):
    os.environ.pop(k, None)

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

import app.main as main_module  # noqa: E402
from app.main import parse_variants_text  # noqa: E402

client = TestClient(main_module.app)


def test_parse_variants_text():
    v = parse_variants_text("ally-x: ally x, xbox ally x\nz1: z1\n\nbrokenline\nx: ")
    assert v == [{"name": "ally-x", "keywords": ["ally x", "xbox ally x"]},
                 {"name": "z1", "keywords": ["z1"]}]


def test_settings_masked_and_persisted():
    r = client.post("/api/settings", json={
        "openrouter_api_key": "sk-or-v1-secret1234",
        "openrouter_model": "google/gemini-2.5-flash-lite",
        "telegram_bot_token": "999:ABCsecret5678",
        "telegram_chat_id": "424242",
    })
    assert r.status_code == 200, r.text
    pub = r.json()["settings"]
    # secrets never returned in full
    assert pub["openrouter_api_key"] == {"configured": True, "hint": "••••1234"}
    assert pub["telegram_bot_token"]["hint"] == "••••5678"
    assert pub["telegram_chat_id"] == "424242"
    assert "secret" not in r.text

    # empty secret fields keep the stored value
    r2 = client.post("/api/settings", json={"openrouter_api_key": "", "telegram_bot_token": ""})
    assert r2.json()["settings"]["openrouter_api_key"]["configured"] is True

    # clear removes secrets
    r3 = client.post("/api/settings", json={"clear": ["openrouter_api_key", "telegram_bot_token"]})
    assert r3.json()["settings"]["openrouter_api_key"]["configured"] is False
    assert r3.json()["settings"]["telegram_bot_token"]["configured"] is False

    # settings file permissions: owner-only
    mode = Path(_TMP, "settings.json").stat().st_mode & 0o777
    assert mode == 0o600


def test_search_crud_via_api():
    r = client.post("/api/searches", json={
        "name": "Testsuche",
        "url": "https://www.kleinanzeigen.de/s-suche/rog-ally/k0",
        "poll_minutes": 10,
        "discount_threshold": 0.25,
        "exclude_keywords": "defekt, kaputt",
        "variants": "ally-x: ally x\nz1: z1",
    })
    assert r.status_code == 200, r.text
    sid = r.json()["id"]
    search = r.json()["search"]
    assert search["variants"] == [{"name": "ally-x", "keywords": ["ally x"]},
                                   {"name": "z1", "keywords": ["z1"]}]
    assert search["exclude_keywords"] == ["defekt", "kaputt"]
    assert search["enabled"] is True
    assert search["listings_count"] == 0

    # toggle off/on
    assert client.post(f"/api/searches/{sid}/enabled", json={"enabled": False}).status_code == 200
    assert client.get("/api/searches").json()[0]["enabled"] is False
    assert client.post(f"/api/searches/{sid}/enabled", json={"enabled": True}).status_code == 200

    # validation
    bad = client.post("/api/searches", json={"name": "", "url": ""})
    assert bad.status_code == 400

    # delete
    assert client.delete(f"/api/searches/{sid}").status_code == 200
    assert client.get("/api/searches").json() == []


def test_pages_split_and_favicon_and_theme():
    # Ein Inserat seeden, damit die (mobile) Karten-Zeilen mit data-labels rendern
    from app.parser import Listing
    client.post("/api/searches", json={
        "name": "Mobil-Test", "url": "https://www.kleinanzeigen.de/s-suche/test/k0"})
    sid = client.get("/api/searches").json()[0]["id"]
    main_module.store.record_listing(sid, Listing(
        ad_id="999", title="Testrad", url="https://example.invalid/999",
        price_text="100 €", price_eur=100.0, negotiable=False,
        location="97993 Creglingen", posted_hint="Heute",
        description="d", image_url="https://img.example.invalid/x.jpg"), None)
    # Seeded Deal-Einträge ohne gespeicherten Median: Marktwert muss live
    # aus den gesammelten Preisen kommen (100/120/140 -> Ø 120 €)
    for i, price in enumerate([120, 140], start=2):
        main_module.store.record_listing(sid, Listing(
            ad_id=str(1000 + i), title=f"Rad {i}", url=f"https://example.invalid/{i}",
            price_text=f"{price} €", price_eur=float(price), negotiable=False,
            location="97993 Creglingen", posted_hint="Heute",
            description="d", image_url=None), None)
    # Gratis-Eintrag mit KI-Wertschätzung für Marktwert-Spalte + "Kostenlos"-Anzeige
    fid = main_module.store.upsert_search({
        "name": "Mobil-Free", "url": "https://example.invalid/f", "mode": "free_value"})
    main_module.store.record_listing(fid, Listing(
        ad_id="888", title="Wohnwand zu verschenken", url="https://example.invalid/888",
        price_text="Zu verschenken", price_eur=0.0, negotiable=False,
        location="97993 Creglingen", posted_hint="Heute",
        description="Zu verschenken", image_url="https://img.example.invalid/wohnwand.jpg"), None)
    main_module.store.set_verdict(fid, "888", status="judged", median_eur=None,
                                  discount_pct=1.0, score=72,
                                  verdict={"score": 72, "good_deal": True,
                                           "estimated_value_eur": 90})
    # Wanted-Anzeige: wird als solche markiert, ohne Marktwert
    main_module.store.record_listing(sid, Listing(
        ad_id="777", title="Suche ausgemusterten PC", url="https://example.invalid/777",
        price_text=None, price_eur=None, negotiable=False,
        location="97993 Creglingen", posted_hint="Heute",
        description="Ich suche einen PC", image_url=None, wanted=True), None)

    main_html = client.get("/").text
    # Hauptseite: nur Inserate + Nav, KEINE Formulare (nicht erschlagen)
    for marker in ("Inserate", "Hauptseite", "Einstellungen", "theme-toggle",
                   'rel="icon"', "/favicon.svg", "data-theme", "dealradar-theme",
                   # Mobil: Karten-Tabelle statt breiter Tabelle
                   'class="listings"', "data-label='Preis'", "@media (max-width:760px)",
                   'name="theme-color"',
                   # Marktwert-Spalte + Foto-Hotlink + Gratis-Anzeige
                   "Marktwert", "data-label='Marktwert'", "class='thumb'",
                   "Kostenlos", "ca. 90 €", "Ø 120 €", "Wanted – kein Angebot"):
        assert marker in main_html, marker
    assert "OpenRouter API-Key" not in main_html
    assert 'id="q-name"' not in main_html

    # Einstellungsseite: nur Keys/Telegram (Suchaufträge haben eigene Seite)
    settings_html = client.get("/einstellungen").text
    for marker in ("OpenRouter", "Telegram", 'id="s-key"', 'href="/suchauftraege"'):
        assert marker in settings_html, marker
    assert 'id="q-name"' not in settings_html
    assert "Inserate &amp; KI-Urteile" not in settings_html

    # Suchauftrags-Seite: Übersicht (was wird gesucht) + Aktionen inkl. Löschen
    searches_html = client.get("/suchauftraege").text
    for marker in ("Suchaufträge", 'id="q-name"', "Modell-Varianten", "Ausschluss",
                   "Jetzt pollen", "Löschen", "Bearbeiten", "theme-toggle"):
        assert marker in searches_html, marker
    assert 'id="s-key"' not in searches_html

    # Favicon wird ausgeliefert (Tab/Adresleiste)
    svg = client.get("/favicon.svg")
    assert svg.status_code == 200 and "<svg" in svg.text
    ico = client.get("/favicon.ico")
    assert ico.status_code == 200 and "<svg" in ico.text


def test_telegram_discover_and_error_passthrough(monkeypatch):
    def fake_api(token, method, fields=None, params=None):
        if method == "getUpdates":
            return True, [
                {"message": {"chat": {"id": 424242, "type": "private", "first_name": "Phil"}}},
                {"message": {"chat": {"id": 424242, "type": "private", "first_name": "Phil"}}},
                {"my_chat_member": {"chat": {"id": -100123, "type": "supergroup", "title": "Homelab"}}},
            ]
        if method == "sendMessage":
            return False, "Bad Request: chat not found"
        raise AssertionError(method)

    monkeypatch.setattr(main_module, "_telegram_api_call", fake_api)

    r = client.post("/api/settings/discover-telegram", json={"token": "x"})
    assert r.status_code == 200, r.text
    chats = r.json()["chats"]
    assert [c["id"] for c in chats] == [424242, -100123]  # dedupliziert
    assert chats[0]["name"] == "Phil"

    # Test-Button reicht die echte Telegram-Fehlermeldung durch
    client.post("/api/settings", json={
        "telegram_bot_token": "x", "telegram_chat_id": "ProxmoxHermesAgentBot"})
    r2 = client.post("/api/settings/test-telegram")
    assert r2.json()["ok"] is False
    assert "chat not found" in r2.json()["error"]

    # UI-Hilfe vorhanden + danach Settings wieder leer räumen
    assert "Chat-ID ermitteln" in client.get("/einstellungen").text
    client.post("/api/settings", json={"clear": ["telegram_bot_token", "openrouter_api_key"]})
