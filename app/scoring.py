"""Deal scoring: per-variant median prefilter (free) + LLM judge (OpenRouter).

Design rules learned from comparable projects:
- Market price is *arithmetic* (median of comparable listings), never the
  LLM's guess. The LLM only judges relevance/condition/bundle/scam signals
  and must NOT invent a market price.
- One median per price-relevant variant (e.g. ROG Ally Z1 vs. Ally X);
  unlabelled listings are compared against the cheapest variant median.
- LLM is called ONLY for listings that already pass the deterministic
  prefilter, to keep cost near zero and false alarms low.
"""
import json
import os
import urllib.error
import urllib.request

HARD_SCAM_FLAGS = (
    "vorkasse", "vorauszahlung", "nur überweisung", "western union",
    "paypal friends", "gift card", "gutschein statt", "sehr unrealistisch",
    "stockfoto", "gestohlenes foto", "betrug", "scam",
)
MIN_MEDIAN_SAMPLES = 5
ALARM_MIN_SCORE = 70


class JudgeError(RuntimeError):
    pass


def match_variant(title: str, variants: list[dict]) -> str | None:
    """First matching variant wins — order variants most-specific first."""
    t = (title or "").lower()
    for v in variants:
        if any(kw.lower() in t for kw in v.get("keywords", [])):
            return v["name"]
    return None


def prefilter(*, price_eur, title, median_eur, sample_n, exclude_keywords,
              discount_threshold) -> tuple[bool, float | None, str]:
    """Deterministic gate. Returns (passed, discount_pct, reason)."""
    if price_eur is None:
        return False, None, "no_price"
    if sample_n < MIN_MEDIAN_SAMPLES or median_eur is None:
        return False, None, f"insufficient_market_data(n={sample_n})"
    title_l = (title or "").lower()
    for kw in exclude_keywords:
        if kw.lower() in title_l:
            return False, None, f"excluded_keyword:{kw}"
    discount = 1.0 - (price_eur / median_eur) if median_eur > 0 else 0.0
    if discount < discount_threshold:
        return False, discount, f"discount_too_small({discount:.0%}<{discount_threshold:.0%})"
    return True, discount, "candidate"


def _openrouter_chat(messages: list[dict], model: str, api_key: str) -> str:
    payload = json.dumps({
        "model": model, "messages": messages, "temperature": 0.2,
        "response_format": {"type": "json_object"},
    }).encode()
    req = urllib.request.Request(
        "https://openrouter.ai/api/v1/chat/completions",
        data=payload, method="POST",
        headers={"Authorization": f"Bearer {api_key}",
                 "Content-Type": "application/json",
                 "X-Title": "KleinanzeigenDealRadar"},
    )
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            body = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        raise JudgeError(f"OpenRouter HTTP {e.code}: {e.read()[:300]!r}") from e
    except Exception as e:  # noqa: BLE001 - surface as JudgeError for caller
        raise JudgeError(str(e)) from e
    try:
        return body["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError, TypeError) as e:
        raise JudgeError(f"unexpected OpenRouter body: {str(body)[:300]}") from e


def judge_listing(*, title, description, price_eur, median_eur, discount_pct,
                  image_url, model: str | None = None, api_key: str | None = None) -> dict:
    """Ask the LLM for a structured verdict. Never computes market price."""
    model = model or os.environ.get("OPENROUTER_MODEL", "google/gemini-2.5-flash-lite")
    api_key = api_key or os.environ.get("OPENROUTER_API_KEY", "")
    if not api_key:
        raise JudgeError("OPENROUTER_API_KEY fehlt")

    system = (
        "Du bewertest ein Kleinanzeigen-Inserat auf Deal-Qualität. "
        "Antworte AUSSCHLIESSLICH mit JSON: {\"score\":0-100,\"good_deal\":bool,"
        "\"condition_notes\":\"...\",\"scam_flags\":[\"...\"],\"reasons\":[\"...\"]}. "
        "Der Marktmedian wird dir als Fakt gegeben — erfinde KEINEN eigenen Marktpreis. "
        "score: Preisvorteil gegenüber Median + Zustand + Vollständigkeit (OVP/Zubehör) "
        "minus Defekte/Risiken. good_deal=true nur bei echtem Schnäppchen in gutem Zustand. "
        "scam_flags: konkrete Verdachtsmomente (Vorkasse, unrealistischer Preis, "
        "Stockfoto-Hinweise, Druck zur schnellen Zahlung). Beschreibungen auf Deutsch."
    )
    user_text = (
        f"Titel: {title}\nPreis: {price_eur} €\nMarktmedian (vergleichbare Inserate): "
        f"{median_eur:.0f} €\nAbweichung zum Median: {discount_pct:.1%}\n\n"
        f"Beschreibung:\n{(description or '')[:3000]}"
    )
    content: list[dict] = [{"type": "text", "text": user_text}]
    if image_url:
        content.append({"type": "image_url", "image_url": {"url": image_url}})

    raw = _openrouter_chat(
        [{"role": "system", "content": system},
         {"role": "user", "content": content}], model, api_key)
    return _parse_verdict(raw)


def _parse_verdict(raw: str) -> dict:
    text = (raw or "").strip()
    if text.startswith("```"):
        text = text.strip("`").strip()
        if text.lower().startswith("json"):
            text = text[4:].strip()
    try:
        d = json.loads(text)
    except ValueError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end == -1:
            raise JudgeError(f"kein JSON in LLM-Antwort: {raw[:300]!r}")
        d = json.loads(text[start:end + 1])
    return {
        "score": int(d.get("score", 0)),
        "good_deal": bool(d.get("good_deal", False)),
        "condition_notes": str(d.get("condition_notes", ""))[:500],
        "scam_flags": [str(x)[:120] for x in (d.get("scam_flags") or [])][:8],
        "reasons": [str(x)[:200] for x in (d.get("reasons") or [])][:5],
    }


def has_hard_scam(verdict: dict) -> bool:
    flags = " ".join(verdict.get("scam_flags") or []).lower()
    return any(h in flags for h in HARD_SCAM_FLAGS)


def is_alarm(*, verdict: dict, discount_pct: float | None, discount_threshold: float) -> bool:
    return (
        discount_pct is not None
        and discount_pct >= discount_threshold
        and verdict.get("good_deal", False)
        and int(verdict.get("score", 0)) >= ALARM_MIN_SCORE
        and not has_hard_scam(verdict)
    )
