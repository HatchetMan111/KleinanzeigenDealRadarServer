"""Bulk-Import bestehender Kleinanzeigen-Suchen per URL-Einfügen (idempotent)."""
import os
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="dealradar-import-test-")
os.environ.setdefault("DEALRADAR_DB", str(Path(_TMP) / "test.db"))
os.environ.setdefault("DEALRADAR_SETTINGS", str(Path(_TMP) / "settings.json"))

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))

from app.service import import_search_urls, parse_import_urls  # noqa: E402
from app.storage import Store  # noqa: E402

MESSY = """
Hier meine Suchen:
https://www.kleinanzeigen.de/s-suche/fahrrad/k0?locationStr=97993&radius=30&utm_source=app
"Link2": https://www.kleinanzeigen.de/s-rog-ally/k0c236?foo=bar
Doppelt: https://www.kleinanzeigen.de/s-suche/fahrrad/k0?locationStr=97993&radius=30
Fremdlink: https://example.com/s-suche/ignore/k0
"""


def test_parse_import_urls_extracts_and_normalizes():
    drafts = parse_import_urls(MESSY)
    assert len(drafts) == 2  # Dublette + Fremdlink rausgefallen
    bike, ally = drafts
    assert bike["url"] == "https://www.kleinanzeigen.de/s-suche/fahrrad/k0?locationStr=97993&radius=30"
    assert bike["fulfillment"] == "local" and bike["home_plz"] == "97993" and bike["radius_km"] == 30
    assert bike["name"] == "Fahrrad"
    # Tracking-Parameter gestript, Kategorie-URL: Name aus dem Slug
    assert "foo=bar" not in ally["url"]
    assert ally["fulfillment"] == "any"


def test_import_is_idempotent(tmp_path):
    store = Store(tmp_path / "i.db")
    first = import_search_urls(store, MESSY)
    assert len(first["created"]) == 2 and not first["skipped"]
    second = import_search_urls(store, MESSY)
    assert second["created"] == [] and len(second["skipped"]) == 2
    assert len(store.searches(enabled_only=False)) == 2


def test_import_endpoint_and_ui():
    from fastapi.testclient import TestClient
    import app.main as main_module

    client = TestClient(main_module.app)
    text = "https://www.kleinanzeigen.de/s-suche/test-import-xyz/k0"
    r = client.post("/api/searches/import", json={"text": text})
    assert r.status_code == 200, r.text
    assert len(r.json()["created"]) == 1
    sid = r.json()["created"][0]["id"]
    try:
        r2 = client.post("/api/searches/import", json={"text": text})
        assert r2.json()["created"] == [] and len(r2.json()["skipped"]) == 1
    finally:
        client.delete(f"/api/searches/{sid}")

    html = client.get("/suchauftraege").text
    assert 'id="import-text"' in html and "importieren" in html
