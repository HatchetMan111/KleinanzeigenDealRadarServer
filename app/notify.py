"""Telegram notification — sent ONLY for confirmed good deals (is_alarm)."""
import html
import json
import os
import urllib.parse
import urllib.request


def api_call(token: str, method: str, fields: dict | None = None,
             params: dict | None = None) -> tuple[bool, object]:
    """Telegram Bot API call. Returns (True, result) or (False, description).

    Telegram error bodies ({"ok":false,"description":"chat not found"}) are
    surfaced instead of being swallowed — the settings test button shows
    them, which is how wrong chat-ids/usernames are diagnosed.
    """
    url = f"https://api.telegram.org/bot{token}/{method}"
    data = None
    if fields is not None:
        data = urllib.parse.urlencode(fields).encode()
    elif params:
        url += "?" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=30) as r:
            body = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read().decode())
        except Exception:  # noqa: BLE001
            return False, f"HTTP {e.code}"
    except Exception as e:  # noqa: BLE001 - notify must never crash the poll loop
        return False, str(e)
    if body.get("ok"):
        return True, body.get("result")
    return False, str(body.get("description") or f"HTTP-Fehler ohne Beschreibung: {body}")


def _post(token: str, method: str, fields: dict) -> bool:
    ok, _ = api_call(token, method, fields=fields)
    return ok


def format_caption(*, title, url, price_eur, median_eur, discount_pct,
                   verdict: dict, location: str | None) -> str:
    esc = html.escape
    lines = [f"🕵️ <b>{esc(title[:110])}</b>"]
    if median_eur is None:
        # Free-Value-Modus: kein Median, dafür Wertschätzung des LLM
        est = verdict.get("estimated_value_eur") or 0
        lines.append(
            f"🎁 <b>KOSTENLOS</b> · geschätzter Wert ca. <b>{est:.0f} €</b> "
            f"· Score {verdict.get('score', '?')}/100")
    else:
        lines.append(
            f"💶 <b>{price_eur:.0f} €</b> · Marktmedian {median_eur:.0f} € "
            f"(−{discount_pct:.0%}) · Score {verdict.get('score', '?')}/100")
    drop_from = verdict.get("price_drop_from") or 0
    if drop_from and price_eur is not None and drop_from > price_eur:
        lines.append(f"📉 Preis gesenkt: {drop_from:.0f} € → {price_eur:.0f} € "
                     f"(−{(drop_from - price_eur) / drop_from:.0%})")
    if location:
        lines.append(f"📍 {esc(location)}")
    for reason in (verdict.get("reasons") or [])[:3]:
        lines.append(f"• {esc(reason)}")
    if verdict.get("condition_notes"):
        lines.append(f"🧾 {esc(verdict['condition_notes'][:160])}")
    lines.append(f'<a href="{esc(url)}">Inserat öffnen →</a>')
    # Kleinanzeigens Android-App reklamiert per assetlinks ALLE https-Links
    # auf www.kleinanzeigen.de für sich (handle_all_urls) und landet dabei
    # oft auf der Startseite statt beim Inserat. Der http-Link wird von der
    # App-Zuordnung nicht erfasst und landet im Browser; die Klartext-URL
    # lässt sich zusätzlich lange drücken -> "Im Browser öffnen"/kopieren.
    http_url = url.replace("https://", "http://", 1) if url.startswith("https://") else url
    lines.append(f'🌐 Falls die App falsch landet: <a href="{esc(http_url)}">im Browser öffnen</a>')
    lines.append(f"<code>{esc(url)}</code>")
    return "\n".join(lines)[:1000]


def send_telegram(*, title, url, price_eur, median_eur, discount_pct, verdict,
                  location=None, image_url=None,
                  token: str | None = None, chat_id: str | None = None) -> bool:
    token = token or os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = chat_id or os.environ.get("TELEGRAM_CHAT_ID", "")
    if not token or not chat_id:
        return False
    caption = format_caption(title=title, url=url, price_eur=price_eur,
                             median_eur=median_eur, discount_pct=discount_pct,
                             verdict=verdict, location=location)
    if image_url and _post(token, "sendPhoto",
                           {"chat_id": chat_id, "photo": image_url,
                            "caption": caption, "parse_mode": "HTML"}):
        return True
    return _post(token, "sendMessage",
                 {"chat_id": chat_id, "text": caption, "parse_mode": "HTML",
                  "disable_web_page_preview": "false"})
