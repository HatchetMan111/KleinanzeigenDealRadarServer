"""Poll loop: searches -> scrape -> dedup -> variant median -> LLM -> Telegram.

First poll of a search only *seeds* the market sample (no judging, no
alarms). Later polls judge only genuinely new listings that pass the
deterministic prefilter. Run: `python -m app.service --once|--loop|--eval N`
"""
import argparse
import asyncio
import json
import os
import random
import time
from pathlib import Path

import yaml

from .parser import Listing
from .scoring import (DEFAULT_FREE_VALUE_HINTS, JudgeError, fulfillment_ok,
                      is_alarm, judge_listing, match_variant, prefilter,
                      prefilter_free)
from .scraper import BlockedError, fetch_search_page_sync
from .settings import SettingsStore
from .storage import Store

BASE = Path(__file__).resolve().parent.parent


def load_searches(path: Path) -> list[dict]:
    if not path.exists():
        return []
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return data.get("searches", []) if isinstance(data, dict) else data


# Nativer Suchauftrag: verschenkte Sachen mit echtem Wert (>= 40 €).
# Wird beim ersten Start einmalig angelegt (Meta-Flag) — danach normal über
# die UI verwaltbar; Löschen in der UI bleibt respektiert (kein Neu-Anlegen).
NATIVE_FREE_SEARCH = {
    "name": "🎁 Kostenloses > 40 € (nativ)",
    "url": "https://www.kleinanzeigen.de/s-zu-verschenken/k0",
    "enabled": True,
    "mode": "free_value",
    "min_value_eur": 40,
    "poll_minutes": 10,
    "price_drop_pct": 0.15,
    "exclude_keywords": ["defekt", "kaputt", "broken", "nicht funktionsfähig",
                         "schrott", "nur zum ausschlachten", "zum ausschlachten"],
    "value_hints": list(DEFAULT_FREE_VALUE_HINTS),
}


def ensure_free_value_hints(store: Store) -> int:
    """Merge the default value hints into existing free_value searches.

    Searches created before the hint list was expanded (or via slug-only
    sanitizing) would otherwise keep rejecting items like 'Wohnwand' at the
    prefilter. Idempotent; returns how many searches were updated.
    """
    updated = 0
    for row in store.searches(enabled_only=False):
        if "mode" not in row.keys() or row["mode"] != "free_value":
            continue
        current = json.loads(row["value_hints_json"] or "[]") \
            if "value_hints_json" in row.keys() else []
        merged = list(dict.fromkeys([*current, *DEFAULT_FREE_VALUE_HINTS]))[:120]
        if merged != current:
            store.db.execute(
                "UPDATE searches SET value_hints_json=? WHERE id=?",
                (json.dumps(merged, ensure_ascii=False), row["id"]))
            store.db.commit()
            updated += 1
    return updated


def ensure_native_searches(store: Store) -> bool:
    """Create the built-in free-value search exactly once per database."""
    if store.get_meta("native_free_v1"):
        return False
    store.upsert_search(dict(NATIVE_FREE_SEARCH))
    store.set_meta("native_free_v1", "1")
    return True


def slugify_keywords(keywords: str) -> str:
    """'ROG Ally X!' -> 'rog-ally-x' (Kleinanzeigen-Such-Slug aus Freitext)."""
    import re
    import unicodedata
    text = unicodedata.normalize("NFKD", str(keywords or ""))
    text = text.encode("ascii", "ignore").decode()
    parts = re.findall(r"[a-z0-9]+", text.lower())
    return "-".join(parts)[:80]


def _clamp_float(value, default: float, lo: float, hi: float) -> float:
    try:
        return max(lo, min(float(value), hi))
    except (TypeError, ValueError):
        return default


def sanitize_search_proposal(raw: dict) -> dict:
    """LLM-Vorschlag -> gültige cfg für Store.upsert_search (deterministisch).

    Die URL baut ausschließlich dieser Code aus den Keywords; alle
    Zahlen-/Enum-Werte werden geklemmt, ungültige PLZ verworfen.
    """
    import re
    keywords = str(raw.get("keywords") or "").strip()
    slug = slugify_keywords(keywords)
    if not slug:
        raise JudgeError("Aus dem Text ließen sich keine Suchbegriffe ableiten")
    mode = raw.get("mode") if raw.get("mode") in ("deal", "free_value") else "deal"
    fulfillment = raw.get("fulfillment") if raw.get("fulfillment") in ("any", "shipping", "local") else "any"
    plz = str(raw.get("home_plz") or "").strip()
    if fulfillment == "local" and not re.fullmatch(r"\d{5}", plz):
        fulfillment, plz = "any", ""
    try:
        radius = int(raw.get("radius_km") or 25)
    except (TypeError, ValueError):
        radius = 25
    try:
        threshold = float(raw.get("discount_threshold") or 0.25)
    except (TypeError, ValueError):
        threshold = 0.25
    try:
        poll = int(raw.get("poll_minutes") or 10)
    except (TypeError, ValueError):
        poll = 10
    variants = []
    for v in (raw.get("variants") or [])[:6]:
        if isinstance(v, dict) and v.get("name") and v.get("keywords"):
            variants.append({"name": str(v["name"])[:40],
                             "keywords": [str(k)[:40] for k in v["keywords"][:8]]})
    if mode == "free_value":
        url = "https://www.kleinanzeigen.de/s-zu-verschenken/k0"
    else:
        url = f"https://www.kleinanzeigen.de/s-suche/{slug}/k0"
    return {
        "name": str(raw.get("name") or keywords)[:60],
        "url": url,
        "enabled": True,
        "mode": mode,
        "min_value_eur": 40.0,
        "fulfillment": fulfillment,
        "home_plz": plz,
        "radius_km": max(1, min(radius, 500)),
        "exclude_keywords": [str(k)[:40] for k in (raw.get("exclude_keywords") or [])[:10]],
        "variants": variants,
        "value_hints": (list(dict.fromkeys(
            [str(h)[:40] for h in (raw.get("value_hints") or [])[:10]]
            + DEFAULT_FREE_VALUE_HINTS))[:80]
            if mode == "free_value" else []),
        "discount_threshold": max(0.05, min(threshold, 0.9)),
        "price_drop_pct": _clamp_float(raw.get("price_drop_pct"), 0.15, 0.0, 0.9),
        "poll_minutes": max(5, poll),
    }


def _normalize_import_url(raw_url: str) -> tuple[str, dict] | None:
    """Normalize a Kleinanzeigen URL for import/dedup.

    Keeps only path + locationStr/radius — plus `id` for saved-search
    login-links (m-suche-verwenden.html?id=…), where the id IS the search.
    Returns (clean_url, query_params) or None for foreign hosts.
    """
    import re
    from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

    parsed = urlparse(raw_url)
    if "kleinanzeigen.de" not in parsed.netloc:
        return None
    qs = parse_qs(parsed.query)
    keep_keys = ["locationStr", "radius"]
    if "suche-verwenden" in parsed.path:
        keep_keys.append("id")
    keep = {k: qs[k] for k in keep_keys if k in qs}
    clean = urlunparse(parsed._replace(
        scheme="https", netloc="www.kleinanzeigen.de",
        query=urlencode(keep, doseq=True), fragment=""))
    return clean, keep


def _draft_from_url(clean_url: str, keep: dict, parsed_path: str) -> dict:
    import re
    segments = [s for s in parsed_path.split("/") if s]
    slug = ""
    for i, seg in enumerate(segments):
        if seg == "s-suche" and i + 1 < len(segments):
            slug = segments[i + 1]
            break
        if seg.startswith("s-"):
            slug = seg[2:]
            break
    saved_id = (keep.get("id") or [""])[0]
    if slug:
        name = slug.replace("-", " ").strip().title()
    elif saved_id:
        # Login-Link einer gespeicherten Suche: unterscheidbar benennen statt
        # generischem "Importierte Suche" (sonst ununterscheidbar bei mehreren)
        name = f"Gespeicherte Suche #{saved_id}"
    else:
        name = "Importierte Suche"
    plz = (keep.get("locationStr") or [""])[0]
    try:
        radius = int((keep.get("radius") or ["25"])[0])
    except ValueError:
        radius = 25
    is_local = bool(re.fullmatch(r"\d{5}", plz))
    return {
        "name": name[:60],
        "url": clean_url,
        "enabled": True,
        "fulfillment": "local" if is_local else "any",
        "home_plz": plz if is_local else "",
        "radius_km": max(1, min(radius, 500)),
        "_needs_resolve": "suche-verwenden" in parsed_path,
    }


def parse_import_urls(text: str) -> list[dict]:
    """Extract Kleinanzeigen search URLs from pasted text (bulk import).

    Accepts the URLs users copy from their browser/app for saved searches
    (one per line, or buried in copied share text). Tracking parameters are
    stripped — only path + locationStr/radius (and the id of saved-search
    login-links) stay, which also makes duplicate detection stable across
    re-pastes. Login-links get `_needs_resolve=True` so the importer can
    try to follow them to the real search URL first.
    """
    import re
    from urllib.parse import urlparse

    found: list[dict] = []
    seen: set[str] = set()
    for m in re.finditer(r"https?://[^\s\"'<>)}]+", text or ""):
        raw_url = m.group(0).rstrip(".,;")
        normalized = _normalize_import_url(raw_url)
        if not normalized:
            continue
        clean, keep = normalized
        if clean in seen:
            continue
        seen.add(clean)
        found.append(_draft_from_url(clean, keep, urlparse(clean).path))
    return found


def import_search_urls(store: Store, text: str, resolver=None) -> dict:
    """Create searches from pasted URLs; duplicates (by URL) are skipped,
    so re-pasting the same list weekly only adds what's actually new.

    resolver(url)->final_url (optional, e.g. scraper.resolve_redirect_sync
    with the poller profile): for saved-search login-links the final URL is
    used when it lands on a real search page; when it lands on the login
    page (no session), the link is imported as-is with a warning and a
    distinguishable name ("Gespeicherte Suche #<id>").
    """
    from .scraper import is_login_url

    existing = {r["url"] for r in store.searches(enabled_only=False)}
    created, skipped, warnings = [], [], []
    for draft in parse_import_urls(text):
        needs_resolve = draft.pop("_needs_resolve", False)
        if needs_resolve and resolver is not None:
            try:
                final = resolver(draft["url"])
            except Exception:  # noqa: BLE001 - resolver is best-effort
                final = None
            if final and not is_login_url(final):
                normalized = _normalize_import_url(final)
                if normalized:
                    clean, keep = normalized
                    from urllib.parse import urlparse as _up
                    resolved = _draft_from_url(clean, keep, _up(clean).path)
                    resolved.pop("_needs_resolve", None)
                    if not resolved["name"].startswith("Gespeicherte Suche"):
                        draft = resolved
                    elif draft["url"] not in existing:
                        pass  # unresolved: keep id-link + distinct name below
                else:
                    warnings.append(draft["name"])
            else:
                warnings.append(draft["name"])
        if draft["url"] in existing:
            skipped.append(draft["name"])
            continue
        sid = store.upsert_search(draft)
        created.append({"id": sid, "name": draft["name"], "url": draft["url"]})
        existing.add(draft["url"])
    return {"created": created, "skipped": skipped, "warnings": warnings}


def propose_search_from_text(text: str, settings: dict) -> dict:
    """Plain-language wish -> sanitized search-job cfg (via configured LLM)."""
    from .scoring import propose_search
    if not (text or "").strip():
        raise JudgeError("Bitte erst beschreiben, was gesucht wird")
    raw = propose_search(text, model=settings.get("openrouter_model") or None,
                         api_key=settings.get("openrouter_api_key") or None)
    return sanitize_search_proposal(raw)


def judge_and_maybe_notify(store: Store, search_row, listing: Listing,
                           variant: str | None,
                           price_drop_from: float | None = None) -> dict:
    """Full pipeline for ONE new listing. Returns outcome dict."""
    exclude = json.loads(search_row["exclude_json"] or "[]")
    threshold = float(search_row["discount_threshold"])
    mode = search_row["mode"] if "mode" in search_row.keys() else "deal"
    min_value = float(search_row["min_value_eur"]) if "min_value_eur" in search_row.keys() else 40.0

    # Wanted-Anzeigen ("Suche …") sind Käufer, keine Angebote — nie ein Deal
    # und nie Teil der Preis-Basis.
    if listing.wanted:
        store.set_verdict(search_row["id"], listing.ad_id, status="rejected",
                          median_eur=None, discount_pct=None, score=None,
                          verdict={"prefilter": "Wanted-Anzeige (kein Angebot)",
                                   "mode": mode})
        return {"outcome": "rejected", "reason": "wanted_ad", "discount": None,
                "median": None, "mode": mode}

    # Erfüllung zuerst: „nur Versand“ / Abhol-Umkreis gilt für beide Modi
    fulfillment = search_row["fulfillment"] if "fulfillment" in search_row.keys() else "any"
    radius_km = int(search_row["radius_km"]) if "radius_km" in search_row.keys() else 25
    ful_ok, ful_reason = fulfillment_ok(
        fulfillment=fulfillment, shipping=listing.shipping,
        distance_km=listing.distance_km, radius_km=radius_km)
    if not ful_ok:
        store.set_verdict(search_row["id"], listing.ad_id, status="rejected",
                          median_eur=None, discount_pct=None, score=None,
                          verdict={"prefilter": ful_reason, "mode": mode})
        return {"outcome": "rejected", "reason": ful_reason, "discount": None,
                "median": None, "mode": mode}

    if mode == "free_value":
        hints = json.loads(search_row["value_hints_json"] or "[]") \
            if "value_hints_json" in search_row.keys() else []
        passed, reason = prefilter_free(
            price_eur=listing.price_eur, title=listing.title,
            description=listing.description, exclude_keywords=exclude,
            value_hints=hints)
        median, discount = None, None
        if not passed:
            store.set_verdict(search_row["id"], listing.ad_id, status="rejected",
                              median_eur=None, discount_pct=None, score=None,
                              verdict={"prefilter": reason, "mode": mode})
            return {"outcome": "rejected", "reason": reason, "discount": None,
                    "median": None, "mode": mode}
    else:
        median, n = store.variant_median(search_row["id"], variant, exclude_ad_id=listing.ad_id)
        passed, discount, reason = prefilter(
            price_eur=listing.price_eur, title=listing.title, median_eur=median,
            sample_n=n, exclude_keywords=exclude, discount_threshold=threshold)
        if not passed:
            store.set_verdict(search_row["id"], listing.ad_id, status="rejected",
                              median_eur=median, discount_pct=discount, score=None,
                              verdict={"prefilter": reason})
            return {"outcome": "rejected", "reason": reason, "discount": discount, "median": median}

    cfg = SettingsStore().get_all()  # UI settings win over .env
    try:
        verdict = judge_listing(
            title=listing.title, description=listing.description,
            price_eur=listing.price_eur, median_eur=median, discount_pct=discount,
            image_url=listing.image_url,
            model=cfg["openrouter_model"] or None,
            api_key=cfg["openrouter_api_key"] or None,
            mode=mode, min_value_eur=min_value)
    except JudgeError as e:
        store.set_verdict(search_row["id"], listing.ad_id, status="seen",
                          median_eur=median, discount_pct=discount, score=None,
                          verdict={"judge_error": str(e)})
        return {"outcome": "judge_error", "reason": str(e), "discount": discount, "median": median}

    if price_drop_from:
        verdict["price_drop_from"] = price_drop_from
    if mode == "free_value":
        est = float(verdict.get("estimated_value_eur") or 0)
        discount = 1.0 - ((listing.price_eur or 0.0) / est) if est > 0 else None

    from .notify import send_telegram
    alarm = is_alarm(verdict=verdict, discount_pct=discount,
                     discount_threshold=threshold, mode=mode,
                     min_value_eur=min_value)
    notified = False
    if alarm and not os.environ.get("DEALRADAR_EVAL_NO_NOTIFY"):
        notified = send_telegram(
            title=listing.title, url=listing.url, price_eur=listing.price_eur,
            median_eur=median, discount_pct=discount, verdict=verdict,
            location=listing.location, image_url=listing.image_url,
            token=cfg["telegram_bot_token"] or None,
            chat_id=cfg["telegram_chat_id"] or None)
    store.set_verdict(search_row["id"], listing.ad_id,
                      status="alarmed" if alarm else "judged",
                      median_eur=median, discount_pct=discount,
                      score=verdict["score"], verdict=verdict, notified=notified)
    return {"outcome": "alarmed" if alarm else "judged", "verdict": verdict,
            "discount": discount, "median": median, "notified": notified}


def build_effective_url(search_row) -> str:
    """Umkreis-Suchen bekommen locationStr/radius als URL-Parameter
    (serverseitig gefiltert — sonst kämen auf Seite 1 nur bundesweite
    Neu-Inserate an). Eine bereits in der URL enthaltene Filterung des
    Nutzers hat Vorrang und wird nicht überschrieben."""
    keys = search_row.keys()
    if "fulfillment" not in keys or search_row["fulfillment"] != "local":
        return search_row["url"]
    plz = str(search_row["home_plz"] or "").strip() if "home_plz" in keys else ""
    if not plz:
        return search_row["url"]
    from urllib.parse import parse_qs, urlencode, urlparse, urlunparse
    parsed = urlparse(search_row["url"])
    qs = parse_qs(parsed.query)
    qs.setdefault("locationStr", [plz])
    radius = int(search_row["radius_km"]) if "radius_km" in keys else 25
    qs.setdefault("radius", [str(radius)])
    return urlunparse(parsed._replace(query=urlencode(qs, doseq=True)))


def poll_search(store: Store, search_row, profile_dir: str | None) -> dict:
    variants = json.loads(search_row["variants_json"] or "[]")
    listings = fetch_search_page_sync(build_effective_url(search_row), profile_dir)
    # Deal-Modus braucht erst ein Markt-Sample (Median) -> erster Poll seedet nur.
    # Free-Value schätzt Werte einzeln -> wird ab dem ersten Poll ausgewertet,
    # sonst blieben alle Gratis-Treffer der ersten Seite ewig "seeded".
    mode = search_row["mode"] if "mode" in search_row.keys() else "deal"
    first_poll = not search_row["seeded"]
    seeding = first_poll and mode != "free_value"
    new_count = judged = alarms = 0
    for listing in listings:
        if not listing.ad_id:
            continue
        variant = match_variant(listing.title, variants)
        old_price = store.get_listing_price(search_row["id"], listing.ad_id)
        is_new = store.record_listing(search_row["id"], listing, variant)
        if not is_new:
            # Preis-Drop-Alarm: erneut durch die volle Pipeline (inkl. KI),
            # sobald der Preis um >= Schwelle (und >= 5 EUR) gefallen ist.
            drop_threshold = float(search_row["price_drop_pct"]) \
                if "price_drop_pct" in search_row.keys() else 0.15
            if (drop_threshold > 0 and old_price and listing.price_eur is not None
                    and listing.price_eur < old_price
                    and (old_price - listing.price_eur) / old_price >= drop_threshold
                    and old_price - listing.price_eur >= 5):
                outcome = judge_and_maybe_notify(
                    store, search_row, listing, variant,
                    price_drop_from=old_price)
                judged += 1
                alarms += 1 if outcome["outcome"] == "alarmed" else 0
                time.sleep(random.uniform(1.0, 2.5))
            continue
        new_count += 1
        if seeding:
            store.set_verdict(search_row["id"], listing.ad_id, status="seeded",
                              median_eur=None, discount_pct=None, score=None, verdict=None)
            continue
        outcome = judge_and_maybe_notify(store, search_row, listing, variant)
        judged += 1
        alarms += 1 if outcome["outcome"] == "alarmed" else 0
        time.sleep(random.uniform(1.0, 2.5))  # politeness between LLM/notify steps
    store.mark_polled(search_row["id"], seeded=first_poll)
    return {"search": search_row["name"], "fetched": len(listings),
            "new": new_count, "judged": judged, "alarms": alarms, "seeding": seeding}


def re_evaluate_listings(store: Store, search_id: int | None = None,
                         limit: int = 50, mode: str | None = "free_value") -> dict:
    """Run seeded listings through the normal judge pipeline.

    Background-job friendly: caller (API) runs this in a thread, since LLM
    calls can take a while. Returns outcome counters. mode=None evaluates
    seeded listings of ALL searches (deal samples get a per-item estimate).
    """
    rows = store.seeded_candidates(limit=limit, search_id=search_id, mode=mode)
    counts = {"checked": len(rows), "judged": 0, "alarmed": 0,
              "rejected": 0, "errors": 0}
    for row in rows:
        srow = store.get_search(row["search_id"])
        if srow is None:
            continue
        listing = Listing(
            ad_id=row["ad_id"], title=row["title"] or "", url=row["url"] or "",
            price_text=None, price_eur=row["price_eur"],
            negotiable=bool(row["negotiable"]), location=row["location"],
            posted_hint=None, description=row["description"],
            image_url=row["image_url"],
            shipping=bool(row["shipping"]) if "shipping" in row.keys() else False,
            distance_km=row["distance_km"] if "distance_km" in row.keys() else None,
            wanted=bool(row["wanted"]) if "wanted" in row.keys() else False)
        outcome = judge_and_maybe_notify(store, srow, listing, row["variant"])
        key = outcome.get("outcome")
        if key in counts:
            counts[key] += 1
        elif key == "judge_error":
            counts["errors"] += 1
        time.sleep(random.uniform(1.0, 2.5))  # politeness between LLM calls
    return counts


def run_once(store: Store, searches_cfg: list[dict], profile_dir: str | None) -> list[dict]:
    # searches.yaml only seeds an EMPTY database — afterwards the Web-UI is
    # the source of truth, so UI edits are never overwritten by the file.
    # IMPORTANT ORDER: yaml-seed BEFORE the native search, otherwise the
    # native row makes the DB "non-empty" and the example search never lands
    # on fresh installs (caught in the fresh-install simulation).
    if searches_cfg and not store.searches(enabled_only=False):
        for cfg in searches_cfg:
            store.upsert_search(cfg)
    ensure_native_searches(store)  # nativer "Kostenloses > 40 €"-Suchauftrag (einmalig)
    ensure_free_value_hints(store)  # Default-Wert-Hinweise in Gratis-Suchen nachziehen
    results = []
    for row in store.searches(enabled_only=True):
        try:
            results.append(poll_search(store, row, profile_dir))
        except BlockedError as e:
            results.append({"search": row["name"], "error": f"blocked: {e}"})
        except Exception as e:  # noqa: BLE001 - one bad search must not kill the loop
            results.append({"search": row["name"], "error": str(e)})
        time.sleep(random.uniform(3.0, 6.0))  # sequential, jittered — never concurrent
    return results


def main() -> int:
    ap = argparse.ArgumentParser(description="KleinanzeigenDealRadar service")
    ap.add_argument("--once", action="store_true", help="one poll cycle over all searches")
    ap.add_argument("--loop", action="store_true", help="poll forever (min interval across searches)")
    ap.add_argument("--eval", type=int, metavar="N", help="judge N unjudged candidates, print verdicts, no notify")
    args = ap.parse_args()

    db_path = os.environ.get("DEALRADAR_DB", str(BASE / "data" / "dealradar.db"))
    searches_path = Path(os.environ.get("DEALRADAR_SEARCHES", str(BASE / "config" / "searches.yaml")))
    profile_dir = os.environ.get("DEALRADAR_PROFILE_DIR") or str(BASE / "data" / "browser-profile")
    store = Store(db_path)
    searches_cfg = load_searches(searches_path)

    if args.eval:
        os.environ["DEALRADAR_EVAL_NO_NOTIFY"] = "1"
        rows = store.unjudged_candidates(limit=args.eval)
        for r in rows:
            fake = Listing(ad_id=r["ad_id"], title=r["title"], url=r["url"],
                           price_text=None, price_eur=r["price_eur"],
                           negotiable=bool(r["negotiable"]), location=r["location"],
                           posted_hint=None, description=r["description"],
                           image_url=r["image_url"])
            srow = next(s for s in store.searches(enabled_only=False) if s["id"] == r["search_id"])
            # eval never notifies: temporarily break telegram config check via is_alarm path guard
            out = judge_and_maybe_notify(store, srow, fake, r["variant"])
            print(json.dumps({"ad_id": r["ad_id"], "title": r["title"],
                              "price": r["price_eur"], **out}, ensure_ascii=False, default=str))
        return 0

    if args.loop:
        while True:
            results = run_once(store, searches_cfg, profile_dir)
            print(json.dumps(results, ensure_ascii=False, default=str), flush=True)
            sleep_s = 600  # fixed 10 min floor matches search poll_minutes default
            print(f"next poll in ~{sleep_s}s", flush=True)
            time.sleep(sleep_s)
    else:
        results = run_once(store, searches_cfg, profile_dir)
        print(json.dumps(results, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
