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

# Wert-Hinweise für den Free-Value-Vorfilter: Begriffe, die auf einen
# Gegenstand mit plausiblem Restwert hindeuten (ohne Hint kein LLM-Call).
# Bewusst breit — „Wohnwand“ fehlte hier und hat echte Deals ausgesperrt.
DEFAULT_FREE_VALUE_HINTS = [
    "sofa", "couch", "sessel", "bett", "schrank", "kommode", "wohnwand",
    "sideboard", "regal", "vitrine", "kleiderschrank", "einbauschrank",
    "esszimmer", "sitzgruppe", "garnitur", "lowboard", "tv-bank", "garderobe",
    "waschmaschine", "kühlschrank", "gefrierschrank", "spülmaschine",
    "trockner", "fernseher", "smart tv", "laptop", "notebook", "monitor",
    "fahrrad", "e-bike", "ebike", "klavier", "flügel", "gitarre", "kamera",
    "objektiv", "drohne", "playstation", "xbox", "nintendo", "konsole",
    "espressomaschine", "kaffeemaschine", "grill", "trampolin", "snowboard",
    "motorrad", "roller", "anhänger", "kinderwagen", "kinderbett",
    "etagenbett", "massagesessel", "bohrmaschine", "staubsauger",
    "soundbar", "lautsprecher", "mikrowelle", "backofen", "einbauküche",
    "küchenzeile", "gartenmöbel", "gartenbank", "massivholz", "leder",
]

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


def fulfillment_ok(*, fulfillment: str, shipping: bool, distance_km: float | None,
                   radius_km: int = 25) -> tuple[bool, str]:
    """Fulfillment gate, applied before mode-specific prefilters.

    - any:      alles durch
    - shipping: nur Karten mit „Versand möglich“
    - local:    Umkreis wird primär serverseitig über die Such-URL
                (locationStr/radius) angewendet; hier nur als Sicherheitsnetz:
                wenn Kleinanzeigen die Distanz in den Ort schreibt
                („(ca. 25 km)“), muss sie im Radius (+2 km Toleranz) liegen.
                Fehlt die Angabe, vertrauen wir der serverseitigen Filterung.
    """
    if fulfillment == "shipping":
        return (True, "ok") if shipping else (False, "kein Versand möglich")
    if fulfillment == "local":
        if distance_km is not None and distance_km > radius_km + 2:
            return False, f"ausserhalb Umkreis: {distance_km:.0f} km > {radius_km} km"
        return True, "ok"
    return True, "ok"


def prefilter_free(*, price_eur, title, description, exclude_keywords,
                   value_hints) -> tuple[bool, str]:
    """Gate for mode='free_value' (Kostenloses > X €), before any LLM call.

    Accepts price 0 *or* missing price (some cards in the zu-verschenken
    category carry no price element), rejects anything with a real price.
    Requires a value hint so the LLM is not called for every freebie
    (cotton pads, cable scraps, …).
    """
    if price_eur not in (None, 0.0):
        return False, f"not_free({price_eur})"
    text = f"{title or ''} {description or ''}".lower()
    for kw in exclude_keywords:
        if kw.lower() in text:
            return False, f"excluded_keyword:{kw}"
    if not any(h.lower() in text for h in value_hints):
        return False, "no_value_hint"
    return True, "candidate"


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
                  image_url, model: str | None = None, api_key: str | None = None,
                  mode: str = "deal", min_value_eur: float = 40) -> dict:
    """Ask the LLM for a structured verdict.

    mode='deal': market price is the given median — the LLM must not invent one.
    mode='free_value': item is given away for free; here the LLM *must*
    estimate the realistic used-market value (estimated_value_eur) itself,
    because there is no price to compare against a median.
    """
    model = model or os.environ.get("OPENROUTER_MODEL", "google/gemini-2.5-flash-lite")
    api_key = api_key or os.environ.get("OPENROUTER_API_KEY", "")
    if not api_key:
        raise JudgeError("OPENROUTER_API_KEY fehlt")

    common = (
        "Antworte AUSSCHLIESSLICH mit JSON: {\"score\":0-100,\"good_deal\":bool,"
        "\"estimated_value_eur\":Zahl,\"condition_notes\":\"...\","
        "\"scam_flags\":[\"...\"],\"reasons\":[\"...\"]}. "
        "scam_flags: konkrete Verdachtsmomente (Vorkasse, unrealistischer Preis, "
        "Stockfoto-Hinweise, Druck zur schnellen Zahlung). Beschreibungen auf Deutsch."
    )
    if mode == "free_value":
        system = (
            "Du bewertest ein KOSTENLOS abgegebenes Kleinanzeigen-Inserat. " + common +
            " estimated_value_eur: schätze den Preis, zu dem der Gegenstand im beschriebenen "
            "Zustand auf dem deutschen Gebrauchtmarkt realistisch in wenigen Tagen verkauft "
            "würde (NICHT Neupreis, NICHT persönlicher Nutzen des Abholers). Wenn die "
            "Beschreibung leer oder dürftig ist, schätze aus Titel und Foto (Größe, Material, "
            "Zustand). Typische Gebrauchtpreise als Orientierung: komplette Wohnwand/Sofa "
            "je nach Zustand 40–200 €, Kleiderschrank 40–150 €, Waschmaschine 80–250 € — "
            "Defekte/alt/abgenutzt entsprechend niedriger, aber nicht automatisch 0. "
            "score: Zustand + Vollständigkeit + Nutzbarkeit des Gegenstands selbst — "
            "Abholaufwand (Transport, Strecke) NICHT abziehen, außer der Gegenstand ist "
            "wertlos/defekt. good_deal=true nur, wenn es ein nutzbares Gut mit echtem "
            f"Wert über {min_value_eur:.0f} € ist (kein Schrott/Defekt-Müll)."
        )
        user_text = (
            f"Titel: {title}\nPreis: KOSTENLOS (Zu verschenken)\n"
            f"Gesucht: Wert über {min_value_eur:.0f} €\n\n"
            f"Beschreibung:\n{(description or '')[:3000]}"
        )
    else:
        system = (
            "Du bewertest ein Kleinanzeigen-Inserat auf Deal-Qualität. " + common +
            " Der Marktmedian wird dir als Fakt gegeben und bestimmt den Preisvorteil (discount) — "
            "er gilt für die ganze Vergleichsgruppe und ist für ein einzelnes Inserat oft grob "
            "(z. B. alter Xeon-PC neben neuem i7-PC mit starker GPU). estimated_value_eur: schätze "
            "zusätzlich den realistischen Marktwert DIESES konkreten Inserats aus Konfiguration, "
            "Zustand und Fotos — unabhängig vom Median. "
            "score: Preisvorteil gegenüber Median + Zustand + Vollständigkeit (OVP/Zubehör) "
            "minus Defekte/Risiken. good_deal=true nur bei echtem Schnäppchen in gutem Zustand."
        )
        user_text = (
            f"Titel: {title}\nPreis: {price_eur} €\nMarktmedian (vergleichbare Inserate): "
            f"{median_eur:.0f} €\nAbweichung zum Median: {discount_pct:.1%}\n\n"
            f"Beschreibung:\n{(description or '')[:3000]}"
        )
    content: list[dict] = [{"type": "text", "text": user_text}]
    if image_url:
        content.append({"type": "image_url", "image_url": {"url": image_url}})

    messages = [{"role": "system", "content": system},
                {"role": "user", "content": content}]
    try:
        raw = _openrouter_chat(messages, model, api_key)
    except JudgeError:
        if not image_url:
            raise
        # Some (free) models reject image input — retry text-only instead of
        # losing the verdict entirely (title+description still carry signal).
        messages = [{"role": "system", "content": system},
                    {"role": "user", "content": [{"type": "text", "text": user_text}]}]
        raw = _openrouter_chat(messages, model, api_key)
    return _parse_verdict(raw)


def _extract_json_object(raw: str) -> dict:
    """Robust JSON-object extraction from an LLM reply (fences/prose tolerant)."""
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
    return d if isinstance(d, dict) else {}


def _parse_verdict(raw: str) -> dict:
    d = _extract_json_object(raw)
    raw_value = d.get("estimated_value_eur", 0)
    try:
        s = str(raw_value).replace("€", "").replace(" ", "").strip()
        if "," in s and "." in s:      # deutsches Format: 1.234,50
            s = s.replace(".", "").replace(",", ".")
        elif "," in s:                  # deutsches Dezimalkomma: 250,50
            s = s.replace(",", ".")
        estimated = float(s or 0)       # sonst: Punkt = Dezimalpunkt (250.5)
    except ValueError:
        estimated = 0.0
    return {
        "score": int(d.get("score", 0)),
        "good_deal": bool(d.get("good_deal", False)),
        "estimated_value_eur": estimated,
        "condition_notes": str(d.get("condition_notes", ""))[:500],
        "scam_flags": [str(x)[:120] for x in (d.get("scam_flags") or [])][:8],
        "reasons": [str(x)[:200] for x in (d.get("reasons") or [])][:5],
    }


def propose_search(text: str, *, model: str | None = None,
                   api_key: str | None = None) -> dict:
    """Turn a plain-language wish into a structured search-job proposal.

    The caller sanitizes/builds the Kleinanzeigen URL — the LLM only
    supplies the semantics (keywords, mode, fulfillment, variants…).
    """
    model = model or os.environ.get("OPENROUTER_MODEL", "google/gemini-2.5-flash-lite")
    api_key = api_key or os.environ.get("OPENROUTER_API_KEY", "")
    if not api_key:
        raise JudgeError("OPENROUTER_API_KEY fehlt — erst in den Einstellungen eintragen")
    system = (
        "Du verwandelst einen Wunsch in eigenen Worten in einen strukturierten "
        "Kleinanzeigen-Suchauftrag. Antworte AUSSCHLIESSLICH mit JSON in exakt "
        "diesem Schema: {\"name\":\"kurzer deutscher Name\",\"keywords\":\"1-3 Suchwörter, "
        "klein, durch Leerzeichen getrennt, z. B. 'rog ally'\",\"mode\":\"deal\"|\"free_value\","
        "\"min_value_eur\":40,\"fulfillment\":\"any\"|\"shipping\"|\"local\","
        "\"home_plz\":\"\",\"radius_km\":25,\"exclude_keywords\":[\"...\"],"
        "\"variants\":[{\"name\":\"...\",\"keywords\":[\"...\"]}],\"discount_threshold\":0.25,"
        "\"poll_minutes\":10}. Regeln: mode nur 'free_value', wenn der Nutzer Kostenloses/"
        "Geschenktes will, sonst 'deal'. fulfillment 'shipping', wenn Versand gewünscht ist; "
        "'local', wenn ein Umkreis/eine PLZ genannt wird (home_plz dann 5-stellig, sonst leer). "
        "variants nur bei klar unterscheidbaren Modellvarianten (z. B. Z1 vs. Ally X), "
        "spezifischste zuerst. exclude_keywords aus dem Wunsch ableiten (z. B. defekt, kaputt). "
        "discount_threshold als Anteil (0.25 = 25 %). Keine URL erfinden."
    )
    raw = _openrouter_chat(
        [{"role": "system", "content": system},
         {"role": "user", "content": f"Wunsch: {text[:2000]}"}], model, api_key)
    return _extract_json_object(raw)


def has_hard_scam(verdict: dict) -> bool:
    flags = " ".join(verdict.get("scam_flags") or []).lower()
    return any(h in flags for h in HARD_SCAM_FLAGS)


def is_alarm(*, verdict: dict, discount_pct: float | None, discount_threshold: float,
             mode: str = "deal", min_value_eur: float = 40) -> bool:
    if mode == "free_value":
        # Kostenloses zählt nur, wenn der geschätzte Marktwert die Schwelle
        # klar erreicht — knapp darunter ist kein Alarm (kein Kleinkram-Spam).
        estimated = float(verdict.get("estimated_value_eur") or 0)
        return (
            estimated >= min_value_eur
            and verdict.get("good_deal", False)
            and int(verdict.get("score", 0)) >= ALARM_MIN_SCORE
            and not has_hard_scam(verdict)
        )
    return (
        discount_pct is not None
        and discount_pct >= discount_threshold
        and verdict.get("good_deal", False)
        and int(verdict.get("score", 0)) >= ALARM_MIN_SCORE
        and not has_hard_scam(verdict)
    )
