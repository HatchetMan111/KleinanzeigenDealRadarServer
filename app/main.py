"""Web-UI (local/LAN, no login — home service).

Everything is entered here: API keys/model, Telegram, and all search jobs
(with per-variant keywords). Secrets are stored server-side only
(data/settings.json, 0600) and never sent back to the browser in full.
"""
import html
import json
import os
import threading
import urllib.error
import urllib.request
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse

from .notify import api_call as _telegram_api_call
from .settings import SettingsStore
from .storage import Store

BASE = Path(__file__).resolve().parent.parent
DB_PATH = os.environ.get("DEALRADAR_DB", str(BASE / "data" / "dealradar.db"))
store = Store(DB_PATH)
app = FastAPI(title="KleinanzeigenDealRadar")

BADGES = {"alarmed": "🚨 Deal-Alarm", "judged": "🤖 KI-geprüft", "rejected": "— kein Deal",
          "seeded": "🌱 Markt-Sample", "seen": "🔎 neu"}
_polling: set[int] = set()
_poll_lock = threading.Lock()


def _settings() -> SettingsStore:
    return SettingsStore()  # re-reads DEALRADAR_SETTINGS env each call


def parse_variants_text(text: str) -> list[dict]:
    """UI format, one variant per line:  name: keyword1, keyword2, …"""
    variants = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or ":" not in line:
            continue
        name, rest = line.split(":", 1)
        kws = [k.strip() for k in rest.split(",") if k.strip()]
        if name.strip() and kws:
            variants.append({"name": name.strip(), "keywords": kws})
    return variants


def variants_to_text(variants: list[dict]) -> str:
    return "\n".join(f"{v.get('name', '')}: {', '.join(v.get('keywords', []))}" for v in variants)


def _search_public(row) -> dict:
    return {
        "id": row["id"], "name": row["name"], "url": row["url"],
        "enabled": bool(row["enabled"]),
        "variants": json.loads(row["variants_json"] or "[]"),
        "exclude_keywords": json.loads(row["exclude_json"] or "[]"),
        "discount_threshold": row["discount_threshold"],
        "mode": row["mode"] if "mode" in row.keys() else "deal",
        "min_value_eur": row["min_value_eur"] if "min_value_eur" in row.keys() else 40,
        "value_hints": json.loads(row["value_hints_json"] or "[]") if "value_hints_json" in row.keys() else [],
        "fulfillment": row["fulfillment"] if "fulfillment" in row.keys() else "any",
        "home_plz": row["home_plz"] if "home_plz" in row.keys() else "",
        "radius_km": row["radius_km"] if "radius_km" in row.keys() else 25,
        "price_drop_pct": row["price_drop_pct"] if "price_drop_pct" in row.keys() else 0.15,
        "poll_minutes": row["poll_minutes"],
        "seeded": bool(row["seeded"]), "last_poll": row["last_poll"],
        "listings_count": int(store.db.execute(
            "SELECT COUNT(*) FROM listings WHERE search_id=?", (row["id"],)
        ).fetchone()[0]),
    }


def _verdict_text(row) -> str:
    try:
        v = json.loads(row["verdict_json"] or "{}")
    except ValueError:
        return ""
    if v.get("prefilter"):
        return v["prefilter"]
    bits = []
    est = v.get("estimated_value_eur") or 0
    if est:
        bits.append(f"Wert ca. {est:.0f} €")
    if row["score"] is not None:
        bits.append(f"Score {row['score']}")
    for r in (v.get("reasons") or [])[:2]:
        bits.append(str(r))
    return " · ".join(bits)


# --------------------------------------------------------------- listings
@app.get("/api/listings")
def api_listings(limit: int = 100):
    return [{k: r[k] for k in r.keys()} for r in store.recent(limit=limit)]


@app.get("/api/stats")
def api_stats():
    return store.stats()


def _run_re_evaluate(search_id, limit, mode="free_value"):
    from .service import re_evaluate_listings  # late import
    try:
        re_evaluate_listings(store, search_id=search_id, limit=limit, mode=mode)
    except Exception:  # noqa: BLE001 - background job must not kill the API
        pass


@app.post("/api/listings/re-evaluate")
async def api_re_evaluate(req: Request):
    """Nachbewerten: seeded Gratis-Inserate einmalig durch die KI schicken
    (Hintergrund-Thread, weil LLM-Calls dauern können)."""
    try:
        body = await req.json()
    except Exception:  # noqa: BLE001 - empty body is fine
        body = {}
    search_id = body.get("search_id")
    limit = int(body.get("limit") or 50)
    mode_raw = body.get("mode")
    mode = None if mode_raw == "any" else (
        mode_raw if mode_raw in ("free_value", "deal") else "free_value")
    threading.Thread(target=_run_re_evaluate, args=(search_id, limit, mode), daemon=True).start()
    return {"ok": True, "started": True,
            "hint": "Nachbewertung läuft im Hintergrund (KI-Calls dauern) — Seite in 1–2 Min. neu laden."}


@app.post("/api/feedback")
async def api_feedback(req: Request):
    body = await req.json()
    store.set_feedback(int(body["search_id"]), str(body["ad_id"]), str(body.get("feedback", "")))
    return {"ok": True}


# --------------------------------------------------------------- searches
@app.get("/api/searches")
def api_searches():
    return [_search_public(r) for r in store.searches(enabled_only=False)]


@app.post("/api/searches")
async def api_upsert_search(req: Request):
    body = await req.json()
    variants = body.get("variants")
    if isinstance(variants, str):
        variants = parse_variants_text(variants)
    exclude = body.get("exclude_keywords") or []
    if isinstance(exclude, str):
        exclude = [k.strip() for k in exclude.replace(";", ",").split(",") if k.strip()]
    hints = body.get("value_hints") or []
    if isinstance(hints, str):
        hints = [k.strip() for k in hints.replace(";", ",").split(",") if k.strip()]
    cfg = {
        "mode": body.get("mode", "deal"),
        "min_value_eur": float(body.get("min_value_eur", 40) or 40),
        "value_hints": hints,
        "fulfillment": body.get("fulfillment", "any"),
        "home_plz": str(body.get("home_plz", "") or "").strip(),
        "radius_km": int(body.get("radius_km", 25) or 25),
        "price_drop_pct": float(body.get("price_drop_pct", 0.15) if body.get("price_drop_pct") is not None else 0.15),
        "name": str(body.get("name", "")).strip(),
        "url": str(body.get("url", "")).strip(),
        "enabled": body.get("enabled", True),
        "variants": variants or [],
        "exclude_keywords": exclude,
        "discount_threshold": float(body.get("discount_threshold", 0.25)),
        "poll_minutes": int(body.get("poll_minutes", 10)),
    }
    if not cfg["name"] or not cfg["url"].startswith("http"):
        return JSONResponse({"ok": False, "error": "Name und gültige URL nötig"}, status_code=400)
    sid = store.upsert_search(cfg)
    return {"ok": True, "id": sid, "search": _search_public(store.get_search(sid))}


@app.post("/api/searches/import")
async def api_import_searches(req: Request):
    """Bulk-import existing Kleinanzeigen search URLs (e.g. copied from the
    saved searches on kleinanzeigen.de). Idempotent: re-pasting the same
    list later only creates what's new (weekly sync substitute)."""
    body = await req.json()
    import asyncio
    from .scraper import resolve_redirect_sync
    from .service import import_search_urls
    text = str(body.get("text", "") or "")
    profile = os.environ.get("DEALRADAR_PROFILE_DIR") or str(BASE / "data" / "browser-profile")
    # Resolver läuft im Thread (Playwright-Start dauert Sekunden) und folgt
    # gespeicherten-Suchen-Links bis zur echten Such-URL, falls die
    # Browser-Session eingeloggt ist; ohne Login bleibt der ID-Link stehen.
    result = await asyncio.to_thread(
        import_search_urls, store, text,
        lambda u: resolve_redirect_sync(u, profile))
    return {"ok": True, **result}


@app.post("/api/searches/{search_id}/enabled")
async def api_toggle_search(search_id: int, req: Request):
    body = await req.json()
    store.set_search_enabled(search_id, bool(body.get("enabled", True)))
    return {"ok": True}


@app.delete("/api/searches/{search_id}")
def api_delete_search(search_id: int):
    store.delete_search(search_id)
    return {"ok": True}


def _poll_one(search_id: int) -> None:
    from .service import poll_search  # late import: keeps API boot fast
    with _poll_lock:
        if search_id in _polling:
            return
        _polling.add(search_id)
    try:
        row = store.get_search(search_id)
        if row is not None:
            profile = os.environ.get("DEALRADAR_PROFILE_DIR") or str(BASE / "data" / "browser-profile")
            poll_search(store, row, profile)
    except Exception:  # noqa: BLE001 - background poll must not kill the API
        pass
    finally:
        with _poll_lock:
            _polling.discard(search_id)


@app.post("/api/searches/{search_id}/poll-now")
def api_poll_now(search_id: int):
    if store.get_search(search_id) is None:
        return JSONResponse({"ok": False, "error": "Suche nicht gefunden"}, status_code=404)
    threading.Thread(target=_poll_one, args=(search_id,), daemon=True).start()
    return {"ok": True, "started": True,
            "hint": "Poll läuft im Hintergrund (Playwright) — Seite in ~30 s neu laden."}


@app.post("/api/search-orders/from-text")
async def api_search_from_text(req: Request):
    """Plain-language wish -> search job. The configured LLM proposes the
    fields; service.sanitize_search_proposal builds/validates everything
    (URL construction stays deterministic code, never the LLM)."""
    body = await req.json()
    text = str(body.get("text", "") or "").strip()
    if not text:
        return JSONResponse({"ok": False, "error": "Bitte erst beschreiben, was gesucht wird."}, status_code=400)
    from .scoring import JudgeError
    from .service import propose_search_from_text
    settings = _settings().get_all()
    if not settings.get("openrouter_api_key"):
        return JSONResponse({"ok": False, "error": "KI nicht konfiguriert: OpenRouter-Key erst unter Einstellungen eintragen."}, status_code=400)
    try:
        proposal = propose_search_from_text(text, settings)
    except JudgeError as e:
        return JSONResponse({"ok": False, "error": f"KI konnte keinen Suchauftrag daraus machen: {e}"}, status_code=502)
    if body.get("create", True):
        sid = store.upsert_search(proposal)
        return {"ok": True, "created": True, "id": sid,
                "search": _search_public(store.get_search(sid)), "proposal": proposal}
    return {"ok": True, "created": False, "proposal": proposal}


# --------------------------------------------------------------- settings
@app.get("/api/settings")
def api_get_settings():
    return _settings().public()


@app.post("/api/settings")
async def api_update_settings(req: Request):
    body = await req.json()
    allowed = ("openrouter_api_key", "openrouter_model", "telegram_bot_token", "telegram_chat_id")
    values = {k: body[k] for k in allowed if k in body}
    clear = [c for c in (body.get("clear") or []) if c in allowed]
    _settings().update(values, clear=clear)
    return {"ok": True, "settings": _settings().public()}


@app.post("/api/settings/test-telegram")
def api_test_telegram():
    cfg = _settings().get_all()
    if not cfg["telegram_bot_token"] or not cfg["telegram_chat_id"]:
        return {"ok": False, "error": "Telegram-Token/Chat-ID fehlen — erst oben speichern."}
    ok, res = _telegram_api_call(cfg["telegram_bot_token"], "sendMessage", fields={
        "chat_id": cfg["telegram_chat_id"],
        "text": "🕵️ KleinanzeigenDealRadar: Testnachricht — Telegram ist verbunden. ✅",
    })
    return {"ok": ok, "error": "" if ok else f"Telegram: {res}"}


@app.post("/api/settings/discover-telegram")
async def api_discover_telegram(req: Request):
    """Find chat ids from recent messages to the bot (getUpdates).

    Fixes the classic mistake of entering the bot's @username as chat_id:
    Telegram needs the numeric chat id, which only appears after the user
    has sent the bot a message (e.g. /start).
    """
    body = await req.json()
    token = str(body.get("token") or "").strip() or _settings().get("telegram_bot_token")
    if not token:
        return JSONResponse({"ok": False, "error": "Token fehlt — erst oben eintragen."}, status_code=400)
    ok, res = _telegram_api_call(token, "getUpdates",
                                 params={"limit": "20", "allowed_updates": '["message","my_chat_member"]'})
    if not ok:
        return {"ok": False, "error": f"Telegram: {res}"}
    chats: dict[int, dict] = {}
    for upd in res or []:
        if not isinstance(upd, dict):
            continue
        for key in ("message", "my_chat_member"):
            chat = ((upd.get(key) or {}).get("chat") or {})
            cid = chat.get("id")
            if cid is not None and cid not in chats:
                chats[cid] = {
                    "id": cid, "type": chat.get("type"),
                    "name": chat.get("title") or chat.get("first_name")
                            or chat.get("username") or str(cid),
                }
    return {"ok": True, "chats": list(chats.values())}


@app.post("/api/settings/test-openrouter")
def api_test_openrouter():
    key = _settings().get("openrouter_api_key")
    if not key:
        return {"ok": False, "error": "OpenRouter-Key fehlt — erst oben speichern."}
    req = urllib.request.Request(
        "https://openrouter.ai/api/v1/auth/key",
        headers={"Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return {"ok": False, "error": f"OpenRouter HTTP {e.code} — Key ungültig?"}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}
    safe = {k: data.get(k) for k in ("usage", "limit", "is_free_tier", "limit_remaining") if k in data}
    return {"ok": True, "detail": safe}


# --------------------------------------------------------------- pages
FAVICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
<rect width="64" height="64" rx="14" fill="#17202a"/>
<circle cx="27" cy="27" r="15" fill="none" stroke="#7ee2a0" stroke-width="6"/>
<line x1="38" y1="38" x2="52" y2="52" stroke="#7ee2a0" stroke-width="7" stroke-linecap="round"/>
<circle cx="27" cy="27" r="4" fill="#7ee2a0"/>
</svg>"""


@app.get("/favicon.svg")
def favicon_svg():
    from fastapi.responses import Response
    return Response(content=FAVICON_SVG, media_type="image/svg+xml")


@app.get("/favicon.ico")
def favicon_ico():
    # Browsers fall back to /favicon.ico — delivering the SVG there works in
    # Chrome/Firefox/Safari even with an .ico path (link tags point to .svg too).
    from fastapi.responses import Response
    return Response(content=FAVICON_SVG, media_type="image/svg+xml")


_PAGE_CSS = """
:root{
  --bg:#ffffff; --fg:#17202a; --muted:#5b6b7a; --border:#c9d4e0;
  --card:#f4f7fa; --input:#ffffff; --accent:#137333; --accent-bg:#e6f4ea;
  --link:#0b57d0; --danger:#b3261e;
}
:root[data-theme="dark"]{
  --bg:#12151a; --fg:#e8edf2; --muted:#9aa7b4; --border:#3a434f;
  --card:#1b2027; --input:#161a20; --accent:#7ee2a0; --accent-bg:#1c2b22;
  --link:#8ab4ff; --danger:#ff8a80;
}
*{box-sizing:border-box}
body{font-family:system-ui,sans-serif;margin:0;background:var(--bg);color:var(--fg)}
header{display:flex;align-items:center;gap:1.2rem;flex-wrap:wrap;
  padding:.7rem 1.2rem;border-bottom:1px solid var(--border);background:var(--card)}
header .brand{font-weight:700;font-size:1.05rem;text-decoration:none;color:var(--fg)}
nav a{margin-right:1rem;text-decoration:none;color:var(--muted);font-weight:600;padding:.2rem 0}
nav a.active{color:var(--accent);border-bottom:2px solid var(--accent)}
header .spacer{flex:1}
main{max-width:1200px;margin:0 auto;padding:1rem 1.2rem 2rem}
section{border:1px solid var(--border);border-radius:8px;padding:1rem;margin:1rem 0;background:var(--card)}
label{display:block;margin:.5rem 0 .15rem;font-weight:600}
input,textarea,select{width:100%;max-width:640px;padding:.4rem;font-size:1rem;border:1px solid var(--border);
  border-radius:6px;background:var(--input);color:var(--fg)}
button{margin:.2rem;padding:.4rem .8rem;cursor:pointer;border:1px solid var(--border);
  border-radius:6px;background:var(--input);color:var(--fg)}
button:hover{border-color:var(--accent)}
a{color:var(--link)}
table{border-collapse:collapse;width:100%}
td,th{border:1px solid var(--border);padding:.35rem;vertical-align:top}
.hint{color:var(--muted);font-size:.9em}
.chips{display:flex;gap:.6rem;flex-wrap:wrap;margin:.8rem 0}
.chip{background:var(--card);border:1px solid var(--border);border-radius:999px;padding:.3rem .8rem}
.chip b{color:var(--accent)}
.flash-card{outline:3px solid var(--accent);outline-offset:2px}
.chip-linear{background:var(--card);border:1px solid var(--border);border-radius:6px;padding:.1rem .45rem;font-size:.92em}
pre{white-space:pre-wrap}
td{overflow-wrap:anywhere}
.thumb{width:72px;height:54px;object-fit:cover;border-radius:6px;border:1px solid var(--border);float:left;margin:0 .55rem .2rem 0;background:var(--card)}
@media (max-width:760px){
  header{padding:.6rem .8rem;gap:.6rem}
  header .brand{font-size:1rem}
  nav a{padding:.55rem .4rem;margin-right:.4rem;display:inline-block}
  main{padding:.7rem .7rem 1.6rem}
  section{padding:.8rem}
  button{min-height:42px;padding:.55rem .9rem;font-size:1rem}
  input,textarea,select{padding:.55rem}
  /* Inserat-Tabelle wird zu Karten (jede Zeile ein Inserat) */
  table.listings thead{display:none}
  table.listings tr{display:block;border:1px solid var(--border);border-radius:10px;
    margin:0 0 .8rem;padding:.5rem .2rem;background:var(--input)}
  table.listings td{display:block;border:none;padding:.25rem .6rem}
  table.listings td::before{content:attr(data-label);display:block;
    font-size:.72rem;font-weight:700;color:var(--muted);text-transform:uppercase;letter-spacing:.03em}
  table.listings td[data-label=""]::before,
  table.listings td:not([data-label])::before{display:none}
  table.listings td a{font-weight:600}
  .thumb{width:100%;height:150px;float:none;display:block;margin:0 0 .45rem}
}
"""

_THEME_HEAD_JS = """<script>
// Theme vor dem ersten Zeichnen setzen (kein Flackern), localStorage gewinnt,
// sonst System-Einstellung (prefers-color-scheme).
(function(){try{
  var t=localStorage.getItem('dealradar-theme');
  if(!t){t=window.matchMedia&&window.matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light';}
  document.documentElement.dataset.theme=t;
}catch(e){document.documentElement.dataset.theme='light';}})();
</script>"""

_THEME_BODY_JS = """<script>
function themeLabel(){
  var dark=document.documentElement.dataset.theme==='dark';
  var b=document.getElementById('theme-toggle');
  if(b){b.textContent=dark?'☀️ Hell':'🌙 Dunkel';}
}
function toggleTheme(){
  var next=document.documentElement.dataset.theme==='dark'?'light':'dark';
  document.documentElement.dataset.theme=next;
  try{localStorage.setItem('dealradar-theme',next);}catch(e){}
  themeLabel();
}
themeLabel();
</script>"""


def _shell(title: str, active: str, content: str) -> HTMLResponse:
    nav_main = ' class="active"' if active == "main" else ""
    nav_settings = ' class="active"' if active == "settings" else ""
    nav_searches = ' class="active"' if active == "searches" else ""
    return HTMLResponse(f"""<!doctype html><html lang="de"><head><meta charset=utf-8>
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" media="(prefers-color-scheme: light)" content="#ffffff">
<meta name="theme-color" media="(prefers-color-scheme: dark)" content="#12151a">
<title>{html.escape(title)} · KleinanzeigenDealRadar</title>
<link rel="icon" type="image/svg+xml" href="/favicon.svg">
<link rel="shortcut icon" href="/favicon.ico">
{_THEME_HEAD_JS}
<style>{_PAGE_CSS}</style></head><body>
<header>
<a class="brand" href="/">🕵️ KleinanzeigenDealRadar</a>
<nav><a href="/"{nav_main}>Hauptseite</a><a href="/suchauftraege"{nav_searches}>Suchaufträge</a><a href="/einstellungen"{nav_settings}>Einstellungen</a></nav>
<span class="spacer"></span>
<button id="theme-toggle" onclick="toggleTheme()" title="Hell/Dunkel umschalten">🌙 Dunkel</button>
</header>
<main>{content}</main>
{_THEME_BODY_JS}
</body></html>""")


@app.get("/", response_class=HTMLResponse)
def index():
    stats = store.stats()
    rows = []
    median_cache: dict = {}  # (search_id, variant) -> (median, n), einmal pro Request
    for r in store.recent(limit=200):
        badge = BADGES.get(r["status"], r["status"])
        if r["notified"]:
            badge += " · 📲 gesendet"
        # Preis = Angebotspreis des Inserats; Marktwert = eigene Spalte daneben
        # (Free-Value: KI-Schätzung, Deal-Modus: Median der Vergleichsinserate)
        is_free = ("search_mode" in r.keys() and r["search_mode"] == "free_value")
        if r["price_eur"] is None:
            price_str = "🎁 Kostenlos" if is_free else "—"
        elif r["price_eur"] == 0:
            price_str = "🎁 Kostenlos"
        else:
            price_str = f"{r['price_eur']:.0f} €"
        try:
            verdict_obj = json.loads(r["verdict_json"] or "{}")
        except ValueError:
            verdict_obj = {}
        est = verdict_obj.get("estimated_value_eur") or 0
        is_wanted = "wanted" in r.keys() and bool(r["wanted"])
        if is_wanted:
            market_str = "—"
        elif est:
            # Per-Item-Schaetzung der KI — genauer als der Gruppen-Median,
            # der heterogene Inserate (z. B. alter Xeon-PC vs. Server) vermischt
            market_str = f"ca. {est:.0f} € <span class='hint'>(geschätzt)</span>"
        elif r["median_eur"]:
            market_str = f"Ø {r['median_eur']:.0f} € <span class='hint'>(Median)</span>"
        else:
            # Live-Median aus den gesammelten Preisen — zeigt den Marktwert
            # auch bei seeded Einträgen (noch kein gespeicherter Median).
            # Spanne + Stichprobe zeigen, wenn der Median grob ist.
            key = (r["search_id"], r["variant"])
            if key not in median_cache:
                median_cache[key] = store.variant_stats(r["search_id"], r["variant"])
            med, n_samples, mn, mx = median_cache[key]
            if med and n_samples >= 3:
                market_str = f"Ø {med:.0f} € <span class='hint'>(Median)</span>"
                if mn is not None and mx is not None and mx >= 3 * max(mn, 1) and mx - mn >= 150:
                    market_str += f"<br><span class='hint'>Spanne {mn:.0f}–{mx:.0f} € · n={n_samples}</span>"
            else:
                market_str = "—"
        # Foto per Hotlink (kein Server-Download!): Browser laedt lazy direkt
        # vom Kleinanzeigen-CDN; kein extra Scrape-Verkehr durch den CT.
        thumb = ""
        if r["image_url"]:
            thumb = (f"<img class='thumb' src='{html.escape(r['image_url'])}' "
                     f"loading='lazy' referrerpolicy='no-referrer' alt=''>")
        wanted_badge = "<span class='hint'>🔍 Wanted – kein Angebot</span> " if is_wanted else ""
        rows.append(
            "<tr>"
            f"<td data-label='Zeit'>{html.escape(r['first_seen'][:16].replace('T', ' '))}</td>"
            f"<td data-label='Suche'>{html.escape(r['search_name'])}</td>"
            f"<td data-label='Inserat'>{thumb}{wanted_badge}<a href='{html.escape(r['url'] or '')}' target='_blank' rel='noopener'>"
            f"{html.escape((r['title'] or '')[:90])}</a><br><small>{html.escape(_verdict_text(r))}</small></td>"
            f"<td data-label='Preis'>{price_str}</td>"
            f"<td data-label='Marktwert'>{market_str}</td>"
            f"<td data-label='Status'>{badge}</td>"
            f"<td data-label='Feedback'>{html.escape(r['feedback'] or '')}</td>"
            "<td data-label='Bewerten'>" + "".join(
                f"<button onclick=\"fb({r['search_id']},'{r['ad_id']}','{label}')\">{label}</button>"
                for label in ("deal", "kein_deal", "betrug")) + "</td></tr>"
        )
    listings_html = "".join(rows) or '<tr><td colspan=8>Keine Inserate — lege in den <a href="/einstellungen">Einstellungen</a> eine Suche an und klicke „Jetzt pollen“.</td></tr>'
    content = f"""
<h1>📋 Inserate &amp; KI-Urteile</h1>
<div class="chips">
<span class="chip">🔍 Suchaufträge: <b>{stats['searches']}</b></span>
<span class="chip">📋 Inserate: <b>{stats['listings']}</b></span>
<span class="chip">🤖 KI-geprüft: <b>{stats['judged']}</b></span>
<span class="chip">🚨 Alarme: <b>{stats['alarmed']}</b></span>
</div>
<p class="hint"><a href="/suchauftraege">Suchaufträge</a> anlegen &amp; verwalten · Keys &amp; Telegram unter <a href="/einstellungen">Einstellungen</a>.
Feedback (deal / kein_deal / betrug) hilft, die KI-Urteile zu kalibrieren.</p>
<p><button onclick="reevaluate()">🔁 Sample mit KI nachbewerten</button>
<span class="hint">Bewertet die noch unausgewerteten Inserate der ersten Seite (Status 🌱) nachträglich mit der KI — Gratis-Wertschätzung und Deal-Bewertung pro Inserat.</span></p>
<div id="reeval-result"></div>
<section><table class="listings"><thead><tr><th>Zeit</th><th>Suche</th><th>Inserat / Urteil</th><th>Preis</th><th>Marktwert</th><th>Status</th><th>Feedback</th><th></th></tr></thead>
<tbody>{listings_html}</tbody></table></section>
<script>
async function reevaluate() {{
  const el = document.getElementById('reeval-result');
  el.innerHTML = '<span class="hint">⏳ Nachbewertung startet …</span>';
  try {{
    const r = await (await fetch('/api/listings/re-evaluate', {{method:'POST',
      headers:{{'Content-Type':'application/json'}}, body: JSON.stringify({{mode:'any', limit:50}})}})).json();
    el.innerHTML = r.ok
      ? '⏳ ' + escapeHtmlMain(r.hint || 'läuft …')
      : '❌ ' + escapeHtmlMain(r.error || 'Fehler');
  }} catch (e) {{ el.innerHTML = '❌ Netzwerkfehler: ' + escapeHtmlMain(String(e)); }}
}}
function escapeHtmlMain(x) {{ const d=document.createElement('div'); d.textContent=String(x??''); return d.innerHTML; }}
async function fb(searchId, adId, label) {{
  await fetch('/api/feedback', {{method:'POST', headers:{{'Content-Type':'application/json'}},
    body: JSON.stringify({{search_id: searchId, ad_id: adId, feedback: label}})}});
  location.reload();
}}
</script>"""
    return _shell("Inserate", "main", content)


@app.get("/einstellungen", response_class=HTMLResponse)
def settings_page():
    content = """
<h1>⚙️ Einstellungen</h1>
<p class="hint">Hier wird alles eingetragen — Suchaufträge, KI-Key und Telegram. Die <a href="/">Hauptseite</a> zeigt nur die Ergebnisse.</p>

<section><h2>🤖 KI (OpenRouter) &amp; 📲 Telegram</h2>
<div id="settings-status" class="hint">lade…</div>
<label>OpenRouter API-Key <span class="hint">(leer lassen = behalten; wird nie im Klartext angezeigt)</span></label>
<input id="s-key" type="password" autocomplete="off" placeholder="sk-or-…">
<label>OpenRouter-Modell</label>
<input id="s-model">
<label>Telegram Bot-Token <span class="hint">(von @BotFather)</span></label>
<input id="s-tg-token" type="password" autocomplete="off" placeholder="123456:ABC-DEF…">
<label>Telegram Chat-ID <span class="hint">(NUMERISche ID — NICHT der Bot-Name! Am einfachsten unten ermitteln: dem Bot einmal /start schicken, dann „Chat-ID ermitteln“ klicken)</span></label>
<input id="s-tg-chat">
<p><button type="button" onclick="discoverTelegram()">🔎 Chat-ID ermitteln</button></p>
<div id="tg-chats"></div>
<p>
<button onclick="saveSettings()">💾 Einstellungen speichern</button>
<button onclick="testTelegram()">📲 Telegram testen</button>
<button onclick="testOpenRouter()">🔑 OpenRouter-Key testen</button>
<button onclick="clearSecrets()">🔑 Keys löschen</button>
</p><pre id="settings-result"></pre></section>

<p class="hint">🔍 Suchaufträge legst du auf der eigenen Seite an: <a href="/suchauftraege">Suchaufträge verwalten →</a></p>

<script>
function escapeHtml(x) { const d=document.createElement('div'); d.textContent=String(x??''); return d.innerHTML; }
function showSettings(s) {
  document.getElementById('settings-status').innerHTML =
    'OpenRouter-Key: ' + (s.openrouter_api_key.configured ? '✅ gesetzt ' + s.openrouter_api_key.hint : '❌ fehlt') +
    ' · Telegram: ' + (s.telegram_bot_token.configured ? '✅ ' + s.telegram_bot_token.hint : '❌ fehlt') +
    ' · Quelle: ' + s.source;
  document.getElementById('s-model').value = s.openrouter_model || '';
  document.getElementById('s-tg-chat').value = s.telegram_chat_id || '';
  document.getElementById('s-key').placeholder = s.openrouter_api_key.configured ? 'Behalten (' + s.openrouter_api_key.hint + ')' : 'sk-or-…';
  document.getElementById('s-tg-token').placeholder = s.telegram_bot_token.configured ? 'Behalten (' + s.telegram_bot_token.hint + ')' : 'Token von @BotFather';
}
async function loadSettings() { showSettings(await (await fetch('/api/settings')).json()); }
async function saveSettings(extra) {
  const body = {openrouter_model: document.getElementById('s-model').value,
    telegram_chat_id: document.getElementById('s-tg-chat').value,
    openrouter_api_key: document.getElementById('s-key').value,
    telegram_bot_token: document.getElementById('s-tg-token').value, ...(extra || {})};
  const r = await (await fetch('/api/settings', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(body)})).json();
  document.getElementById('s-key').value = ''; document.getElementById('s-tg-token').value = '';
  showSettings(r.settings);
  document.getElementById('settings-result').textContent = 'Gespeichert.';
}
async function clearSecrets() { saveSettings({clear: ['openrouter_api_key','telegram_bot_token']}); }
async function discoverTelegram() {
  const out = document.getElementById('tg-chats');
  out.innerHTML = '<span class="hint">suche Chats beim Bot …</span>';
  const token = document.getElementById('s-tg-token').value;
  const r = await (await fetch('/api/settings/discover-telegram', {method:'POST',
    headers:{'Content-Type':'application/json'}, body: JSON.stringify({token: token})})).json();
  if (!r.ok) { out.innerHTML = '❌ ' + escapeHtml(r.error || 'Fehler'); return; }
  if (!r.chats.length) {
    out.innerHTML = '<span class="hint">⚠️ Keine Nachrichten gefunden: Öffne den Bot in Telegram, drücke <b>START</b> (oder schreib „hi“), danach hier erneut klicken.</span>';
    return;
  }
  out.innerHTML = '<span class="hint">Gefunden — anklicken zum Übernehmen:</span><br>' + r.chats.map(c =>
    '<button type="button" onclick="setChat(' + c.id + ')">📲 ' + escapeHtml(c.name) + ' (' + c.id + ') übernehmen</button>').join(' ');
}
function setChat(id) {
  document.getElementById('s-tg-chat').value = String(id);
  document.getElementById('tg-chats').innerHTML = '<span class="hint">✅ Chat-ID ' + id + ' übernommen — jetzt „Einstellungen speichern“ und „Telegram testen“ klicken.</span>';
}
async function testTelegram() {
  const r = await (await fetch('/api/settings/test-telegram', {method:'POST'})).json();
  document.getElementById('settings-result').textContent = r.ok ? '✅ Telegram-Testnachricht gesendet.' : '❌ ' + r.error;
}
async function testOpenRouter() {
  const r = await (await fetch('/api/settings/test-openrouter', {method:'POST'})).json();
  document.getElementById('settings-result').textContent = r.ok ? '✅ Key gültig: ' + JSON.stringify(r.detail) : '❌ ' + r.error;
}
loadSettings();

</script>"""
    return _shell("Einstellungen", "settings", content)


@app.get("/suchauftraege", response_class=HTMLResponse)
def searches_page():
    content = """
<h1>🔍 Suchaufträge</h1>
<p class="hint">Hier siehst du, was gesucht wird — und kannst Suchen anlegen, bearbeiten, pausieren, sofort pollen oder löschen.
Keys &amp; Telegram stehen unter <a href="/einstellungen">Einstellungen</a>, die Treffer auf der <a href="/">Hauptseite</a>.</p>

<div id="search-result"></div>

<section><h2>🤖 Suchauftrag in eigenen Worten beschreiben</h2>
<p class="hint">Einfach sagen, was du suchst — die bereits eingerichtete KI (Einstellungen) legt den Suchauftrag daraus direkt an:</p>
<textarea id="ai-text" rows="3" placeholder="z. B.: Ich suche ein E-Bike in der Nähe von Creglingen, nur mit Versand, nichts Defektes — oder: verschenkte Möbel über 40 € zum Abholen"></textarea>
<p><button id="ai-btn" onclick="createFromText()">✨ Von KI anlegen lassen</button></p>
</section>

<section><h2>📥 Bestehende Suchen übernehmen (Bulk-Import)</h2>
<p class="hint">Hast du die Suche schon auf kleinanzeigen.de gespeichert? Kopiere ihre URL(s) von dort (Gespeicherte Suche öffnen → URL aus der Adressleiste/App-Link kopieren) und füge sie hier zeilenweise ein. Duplikate werden erkannt — du kannst dieselbe Liste auch wöchentlich erneut einfügen, angelegt wird nur Neues. Name und Umkreis (falls in der URL) werden automatisch übernommen.</p>
<p class="hint"><b>So geht's mit gespeicherten Suchen:</b> 1) Link im Browser öffnen (eingeloggt) &nbsp; 2) warten, bis in der Adressleiste eine <code>s-suche/…</code>-URL steht &nbsp; 3) <b>diese</b> URL hier einfügen. Wichtig: <code>m-suche-verwenden.html?id=…</code>-Links sind Login-Links — ohne Login nicht auflösbar (🔒-Hinweis an der Karte, bleibt sonst leer).</p>
<textarea id="import-text" rows="5" placeholder="https://www.kleinanzeigen.de/s-suche/fahrrad/k0?locationStr=97993&amp;radius=25&#10;https://www.kleinanzeigen.de/s-suche/rog-ally/k0"></textarea>
<p><button id="import-btn" onclick="importUrls()">📥 URLs importieren</button></p>
</section>

<section><h2>➕ Neuer Suchauftrag / bearbeiten</h2>
<label>Name</label><input id="q-name" placeholder="z. B. ROG Ally">
<label>Kleinanzeigen-Such-URL</label><input id="q-url" placeholder="https://www.kleinanzeigen.de/s-suche/rog-ally/k0">
<label>Modus</label>
<select id="q-mode">
<option value="deal">🎯 Deal-Modus — Preis vs. Marktmedian (unterhändlerbar)</option>
<option value="free_value">🎁 Nur Kostenloses — Alarm ab Mindestwert (Default 40 €)</option>
</select>
<label>Mindestwert in € (nur Modus „Nur Kostenloses“)</label><input id="q-minvalue" type="number" value="40" min="0">
<label>Wert-Hinweise, nur für Kostenlos-Modus (Komma-getrennt: sofa, fahrrad, waschmaschine, …)</label><input id="q-hints" placeholder="sofa, fahrrad, waschmaschine, klavier">
<label>Erfüllung / Abholung</label>
<select id="q-fulfillment">
<option value="any">🌍 Überall — Abholung oder Versand egal</option>
<option value="local">📍 Nur Abholung im Umkreis (PLZ + Radius unten)</option>
<option value="shipping">📦 Nur mit Versand (liefern lassen)</option>
</select>
<label>PLZ für Umkreis (nur bei „Umkreis“)</label><input id="q-plz" placeholder="97993" maxlength="5" inputmode="numeric">
<label>Radius in km (nur bei „Umkreis“)</label><input id="q-radius" type="number" value="25" min="1" max="500">
<p class="hint">Der Umkreis wird direkt in der Kleinanzeigen-Suche angewendet (locationStr + Radius) — die Treffer kommen also schon lokal gefiltert zurück. „Nur Versand“ filtert auf Inserate mit „Versand möglich“.</p>
<label>Poll-Intervall (Minuten, mind. 5)</label><input id="q-poll" type="number" value="10" min="5">
<label>Deal-Schwelle: % unter Varianten-Median (z. B. 25)</label><input id="q-discount" type="number" value="25" min="1" max="90">
<label>📉 Preis-Drop-Alarm ab % Preissenkung (0 = aus, Default 15)</label><input id="q-drop" type="number" value="15" min="0" max="90">
<label>Ausschluss-Wörter (Komma-getrennt, z. B. defekt, kaputt)</label><input id="q-exclude" placeholder="defekt, kaputt, ersatzteil">
<label>Modell-Varianten — eine Zeile je Variante: <code>name: keyword1, keyword2</code></label>
<textarea id="q-variants" rows="4" placeholder="ally-x: ally x, xbox ally x&#10;z1: z1"></textarea>
<p class="hint">Varianten oben = spezifischste zuerst. Inserate ohne Varianten-Treffer werden gegen den billigsten Varianten-Median geprüft.
Zum Bearbeiten unten auf „✏️ Bearbeiten“ klicken — die Werte landen hier im Formular; Speichern mit dem gleichen Namen überschreibt sie.</p>
<button onclick="saveSearch()">💾 Suchauftrag speichern</button>
</section>

<section><h2>📋 Aktive &amp; pausierte Suchaufträge</h2>
<div id="search-list">lade…</div>
</section>

<script>
function escapeHtml(x) { const d=document.createElement('div'); d.textContent=String(x??''); return d.innerHTML; }
async function loadSearches(highlightId) {
  const list = await (await fetch('/api/searches')).json();
  window._searches = list;
  document.getElementById('search-list').innerHTML = list.length ? list.map(s => {
    const variants = (s.variants||[]).length
      ? s.variants.map(v => '<span class="chip-linear">' + escapeHtml(v.name) + ': <i>' + escapeHtml((v.keywords||[]).join(', ')) + '</i></span>').join(' ')
      : '<span class="hint">keine Varianten (ein Median für alles)</span>';
    const exclude = (s.exclude_keywords||[]).length ? escapeHtml(s.exclude_keywords.join(', ')) : '—';
    return '<div id="search-card-' + s.id + '" style="border:1px solid var(--border);border-radius:8px;padding:.8rem;margin:.6rem 0;background:var(--input)">' +
    '<b style="font-size:1.05em">' + escapeHtml(s.name) + '</b> ' +
    (s.enabled ? '🟢 aktiv' : '⚪ pausiert') +
    '<br><span class="hint">🔗 <a href="' + escapeHtml(s.url) + '" target="_blank" rel="noopener">' + escapeHtml(s.url) + '</a></span>' +
    (s.url.includes('suche-verwenden') ? '<br>🔒 <b>Login-Link</b> (gespeicherte Suche): Zum Aktivieren im Browser öffnen (eingeloggt), dann die finale URL aus der Adressleiste hier importieren — ohne Login bleibt diese Suche leer.' : '') +
    '<br>' + (s.mode === 'free_value'
      ? '🎁 <b>Nur Kostenloses</b> — Alarm ab Wert ca. <b>' + (s.min_value_eur ?? 40) + ' €</b>'
        + ((s.value_hints||[]).length ? ' · Wert-Hinweise: <i>' + escapeHtml(s.value_hints.join(', ')) + '</i>' : '')
      : '🎯 <b>Deal-Modus</b> — Preis vs. Marktmedian') +
    '<br>🚚 ' + (s.fulfillment === 'shipping'
      ? '<b>Nur Versand</b> (liefern lassen)'
      : s.fulfillment === 'local'
        ? '📍 <b>Abholung im Umkreis</b> von <b>' + (s.radius_km ?? 25) + ' km</b> um PLZ <b>' + escapeHtml(s.home_plz || '?') + '</b>'
        : '🌍 Überall — Abholung oder Versand egal') +
    '<br>🏷️ Varianten: ' + variants +
    '<br>🚫 Ausschluss: ' + exclude +
    '<br><small>🎯 Deal-Schwelle: −' + Math.round(s.discount_threshold*100) + '% unter Varianten-Median' +
    (s.price_drop_pct ? ' · 📉 Drop-Alarm ab ' + Math.round(s.price_drop_pct*100) + '%' : '') +
    ' · ⏱️ alle ' + s.poll_minutes + ' min' +
    ' · 📋 ' + (s.listings_count ?? '?') + ' Inserate' +
    ' · ' + (s.seeded ? '🌱 Markt geseedet' : '🌱 noch nicht geseedet') +
    ' · letzter Poll: ' + (s.last_poll ? escapeHtml(s.last_poll.slice(0,16).replace('T',' ')) : '—') + '</small>' +
    '<br><button onclick="pollNow(' + s.id + ')">▶ Jetzt pollen</button> ' +
    '<button onclick="toggleSearch(' + s.id + ',' + (!s.enabled) + ')">' + (s.enabled ? '⏸ Pausieren' : '▶ Aktivieren') + '</button> ' +
    '<button onclick="editSearch(' + s.id + ')">✏️ Bearbeiten</button> ' +
    '<button onclick="deleteSearch(' + s.id + ')">🗑 Löschen</button></div>';
  }).join('')
    : '<p class="hint">Noch keine Suchaufträge — oben eintragen und speichern.</p>';
  if (highlightId) {
    const card = document.getElementById('search-card-' + highlightId);
    if (card) { card.classList.add('flash-card'); card.scrollIntoView({behavior:'smooth', block:'center'}); }
  }
}
function showSearchResult(ok, htmlText) {
  const el = document.getElementById('search-result');
  el.innerHTML = '<div style="border-radius:8px;padding:.8rem 1rem;border:1px solid var(--border);margin:1rem 0;' +
    (ok ? 'background:var(--accent-bg)' : 'background:var(--card)') + '">' + htmlText + '</div>';
}
async function saveSearch() {
  const body = {name: document.getElementById('q-name').value, url: document.getElementById('q-url').value,
    poll_minutes: document.getElementById('q-poll').value,
    discount_threshold: (document.getElementById('q-discount').value || 25) / 100,
    price_drop_pct: (document.getElementById('q-drop').value || 0) / 100,
    mode: document.getElementById('q-mode').value,
    min_value_eur: document.getElementById('q-minvalue').value,
    value_hints: document.getElementById('q-hints').value,
    fulfillment: document.getElementById('q-fulfillment').value,
    home_plz: document.getElementById('q-plz').value,
    radius_km: document.getElementById('q-radius').value,
    exclude_keywords: document.getElementById('q-exclude').value,
    variants: document.getElementById('q-variants').value};
  const r = await (await fetch('/api/searches', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(body)})).json();
  if (!r.ok) { showSearchResult(false, '❌ <b>Nicht gespeichert:</b> ' + escapeHtml(r.error || 'Fehler')); return; }
  showSearchResult(true, '✅ <b>Suchauftrag gespeichert:</b> „' + escapeHtml(body.name) + '“ — unten in der Liste markiert. Mit „▶ Jetzt pollen“ gleich die ersten Treffer holen.');
  await loadSearches(r.id);
}
async function importUrls() {
  const text = document.getElementById('import-text').value;
  const btn = document.getElementById('import-btn');
  if (!text.trim()) { showSearchResult(false, '❌ Bitte erst mindestens eine Kleinanzeigen-URL einfügen.'); return; }
  btn.disabled = true; const old = btn.textContent; btn.textContent = '📥 importiere …';
  try {
    const r = await (await fetch('/api/searches/import', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({text: text})})).json();
    if (!r.ok) { showSearchResult(false, '❌ <b>Import fehlgeschlagen:</b> ' + escapeHtml(r.error || 'Fehler')); return; }
    const createdNames = (r.created || []).map(c => '„' + escapeHtml(c.name) + '“').join(', ');
    showSearchResult(true, '✅ <b>Import fertig:</b> ' +
      ((r.warnings && r.warnings.length) ? '<br>⚠️ ' + r.warnings.length + ' Login-Link(s) ohne Session nicht auflösbar (' + escapeHtml(r.warnings.join(', ')) + ') — bitte finale URL aus dem Browser (eingeloggt geöffnet) importieren.' : '') +
      (r.created.length ? '<b>' + r.created.length + ' neu angelegt</b>' + (createdNames ? ' (' + createdNames + ')' : '') : '<b>keine neue Suche</b>') +
      (r.skipped.length ? ' · ' + r.skipped.length + ' Duplikat(e) übersprungen: ' + escapeHtml(r.skipped.join(', ')) : '') +
      (r.created.length || r.skipped.length ? '' : '<br><span class="hint">Keine gültige kleinanzeigen.de-URL gefunden — prüfe die eingefügten Links.</span>'));
    if (r.created.length) { document.getElementById('import-text').value = ''; }
    await loadSearches(r.created.length ? r.created[0].id : undefined);
  } catch (e) {
    showSearchResult(false, '❌ Netzwerkfehler beim Import: ' + escapeHtml(String(e)));
  } finally {
    btn.disabled = false; btn.textContent = old;
  }
}
async function createFromText() {
  const btn = document.getElementById('ai-btn');
  const text = document.getElementById('ai-text').value;
  if (!text.trim()) { showSearchResult(false, '❌ Bitte erst beschreiben, was du suchst.'); return; }
  btn.disabled = true; const old = btn.textContent; btn.textContent = '🤖 KI denkt nach …';
  try {
    const r = await (await fetch('/api/search-orders/from-text', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({text: text, create: true})})).json();
    if (!r.ok) { showSearchResult(false, '❌ <b>Nicht angelegt:</b> ' + escapeHtml(r.error || 'Fehler')); return; }
    const s = r.search;
    showSearchResult(true, '✅ <b>Suchauftrag von der KI angelegt:</b> „' + escapeHtml(s.name) + '“<br><small>🔗 ' + escapeHtml(s.url) + '<br>' +
      (s.mode === 'free_value' ? '🎁 Nur Kostenloses ab ca. ' + (s.min_value_eur ?? 40) + ' € Wert' : '🎯 Deal-Modus (−' + Math.round(s.discount_threshold*100) + '% unter Marktmedian)') +
      ' · ' + (s.fulfillment === 'shipping' ? '📦 Nur Versand' : s.fulfillment === 'local' ? '📍 Umkreis ' + s.radius_km + ' km um ' + escapeHtml(s.home_plz) : '🌍 Überall') +
      ((s.variants||[]).length ? '<br>🏷️ Varianten: ' + escapeHtml(s.variants.map(v => v.name).join(', ')) : '') +
      '<br>Unten markiert — bei Bedarf dort „✏️ Bearbeiten“ oder „▶ Jetzt pollen“.');
    document.getElementById('ai-text').value = '';
    await loadSearches(r.id);
  } catch (e) {
    showSearchResult(false, '❌ Netzwerkfehler beim KI-Aufruf: ' + escapeHtml(String(e)));
  } finally {
    btn.disabled = false; btn.textContent = old;
  }
}
function editSearch(id) {
  const s = window._searches.find(x => x.id === id); if (!s) return;
  document.getElementById('q-name').value = s.name;
  document.getElementById('q-url').value = s.url;
  document.getElementById('q-poll').value = s.poll_minutes;
  document.getElementById('q-discount').value = Math.round(s.discount_threshold * 100);
  document.getElementById('q-drop').value = Math.round((s.price_drop_pct ?? 0.15) * 100);
  document.getElementById('q-mode').value = s.mode || 'deal';
  document.getElementById('q-minvalue').value = s.min_value_eur ?? 40;
  document.getElementById('q-hints').value = (s.value_hints||[]).join(', ');
  document.getElementById('q-fulfillment').value = s.fulfillment || 'any';
  document.getElementById('q-plz').value = s.home_plz || '';
  document.getElementById('q-radius').value = s.radius_km ?? 25;
  document.getElementById('q-exclude').value = (s.exclude_keywords||[]).join(', ');
  document.getElementById('q-variants').value = (s.variants||[]).map(v => v.name + ': ' + (v.keywords||[]).join(', ')).join('\\n');
  window.scrollTo({top: 0, behavior: 'smooth'});
}
async function toggleSearch(id, enabled) {
  await fetch('/api/searches/' + id + '/enabled', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({enabled}) });
  loadSearches();
}
async function deleteSearch(id) {
  if (!confirm('Suche inkl. ihrer Inserate löschen? Das lässt sich nicht rückgängig machen.')) return;
  await fetch('/api/searches/' + id, {method:'DELETE'}); loadSearches();
}
async function pollNow(id) {
  const r = await (await fetch('/api/searches/' + id + '/poll-now', {method:'POST'})).json();
  alert(r.hint || 'gestartet'); setTimeout(() => loadSearches(), 35000);
}
loadSearches();
</script>"""
    return _shell("Suchaufträge", "searches", content)
