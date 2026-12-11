"""Parser for current (Tailwind/Astro) Kleinanzeigen search pages.

Cards are `<li><article>…</article></li>`; the old `.ad-listitem` class
no longer exists (verified against a live page, 2026-12-11). Each card
also has a matching JSON-LD `ImageObject` script (same order) carrying
title, full description text and the main image URL.

Pure function over HTML -> testable offline against saved fixtures.
"""
import json
import re
from dataclasses import dataclass

from bs4 import BeautifulSoup

PRICE_RE = re.compile(r"^([\d\.,]+)\s*€\s*(VB)?$")
LOCATION_RE = re.compile(r"^(\d{5})\s+(.+)$")
AD_ID_RE = re.compile(r"/s-anzeige/[^/]+/(\d+)-\d+-\d+")
DATE_HINTS = ("Heute", "Gestern", "Vorgestern")
DISTANCE_RE = re.compile(r"\((?:ca\.\s*)?(\d+(?:[.,]\d+)?)\s*km\)")


@dataclass
class Listing:
    ad_id: str | None
    title: str
    url: str
    price_text: str | None
    price_eur: float | None
    negotiable: bool
    location: str | None
    posted_hint: str | None
    description: str | None
    image_url: str | None
    shipping: bool = False          # Karte zeigt „Versand möglich“
    wanted: bool = False            # "Suche …"-Anzeige (Käufer sucht, kein Angebot)
    distance_km: float | None = None  # aus „(ca. 25 km)“ hinter dem Ort, wenn Umkreis-Suche


WANTED_RE = re.compile(r"^\s*(suche|gesucht)\b|\bgesucht\s*$", re.IGNORECASE)


def is_wanted(title: str | None, description: str | None = None) -> bool:
    """Wanted ads ('Suche ausgemusterten PC') are buyers, not offers — they
    must not count as deals nor pollute price medians."""
    if title and WANTED_RE.search(title):
        return True
    desc = (description or "").strip().lower()
    return desc.startswith("ich suche")


def parse_price(text: str | None) -> tuple[float | None, bool]:
    if not text:
        return None, False
    t = text.strip()
    if t.lower() in ("zu verschenken", "kostenlos"):
        return 0.0, False
    m = PRICE_RE.match(t)
    if not m:
        return None, "VB" in t
    amount = m.group(1).replace(".", "").replace(",", ".")
    try:
        return float(amount), bool(m.group(2))
    except ValueError:
        return None, bool(m.group(2))


def _deepest_price(card) -> str | None:
    """Innermost element whose full text is exactly a price."""
    best = None
    for el in card.find_all(True):
        t = el.get_text(" ", strip=True)
        if PRICE_RE.match(t) or t.lower() in ("zu verschenken", "kostenlos"):
            if best is None or len(t) < len(best):
                # deeper/smaller subtree wins: keep first found at leaf level
                if el.find_all(True, recursive=False) == []:
                    return t
                best = t
    return best


def parse_search_page(html: str) -> list[Listing]:
    soup = BeautifulSoup(html, "html.parser")

    # JSON-LD ImageObjects in document order (skip the WebSite one)
    jsonld = []
    for s in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            d = json.loads(s.get_text())
        except (ValueError, TypeError):
            continue
        if isinstance(d, dict) and d.get("@type") == "ImageObject":
            jsonld.append(d)

    listings: list[Listing] = []
    cards = soup.select("li article")
    for idx, card in enumerate(cards):
        link = card.select_one('a[href*="/s-anzeige/"]')
        if not link:
            continue
        href = link.get("href", "")
        title = link.get_text(" ", strip=True)
        m = AD_ID_RE.search(href)
        ad_id = m.group(1) if m else None

        ld = jsonld[idx] if idx < len(jsonld) else {}
        # First link is the image (text = photo count); real title is in <h3>.
        h3 = card.select_one("h3 a")
        if h3:
            title = h3.get_text(" ", strip=True) or title

        price_text = _deepest_price(card)
        price_eur, negotiable = parse_price(price_text)

        location = None
        posted = None
        for el in card.find_all(True):
            t = el.get_text(" ", strip=True)
            if not location and LOCATION_RE.match(t) and len(t) < 60 and "\n" not in t:
                # leaf-ish element containing e.g. "52477 Alsdorf | Heute, 13:29" handled below
                location = t
            if any(d in t for d in DATE_HINTS) and len(t) < 40:
                posted = t

        # Leaf elements often contain "<PLZ Stadt> Heute, 13:29" combined.
        if location:
            location = re.split(r"\s+(?:Heute|Gestern|Vorgestern)\b", location)[0].strip()
        # Card text is pipe-joined in source order: "<n> | <PLZ Stadt> | <date> | ..."
        joined = card.get_text(" | ", strip=True)
        parts = [p.strip() for p in joined.split("|")]
        for p in parts:
            lm = LOCATION_RE.match(p)
            if lm and not location:
                location = p
            if not posted and any(d in p for d in DATE_HINTS) and LENGTH_OK(p):
                posted = p

        # Versand-Flag + Distanz (nur wenn die Suche mit Umkreis lief, steht
        # hinter dem Ort „(ca. 25 km)“ / „(21 km)“)
        shipping = "Versand möglich" in joined
        distance_km = None
        if location:
            dm = DISTANCE_RE.search(location)
            if dm:
                distance_km = float(dm.group(1).replace(",", "."))
                location = DISTANCE_RE.sub("", location).strip()

        listings.append(Listing(
            ad_id=ad_id,
            title=title or (ld.get("title") or ""),
            url=("https://www.kleinanzeigen.de" + href) if href.startswith("/") else href,
            price_text=price_text,
            price_eur=price_eur,
            negotiable=negotiable,
            location=location,
            posted_hint=posted,
            description=ld.get("description"),
            image_url=ld.get("contentUrl"),
            shipping=shipping,
            distance_km=distance_km,
            wanted=is_wanted(title, ld.get("description")),
        ))
    return listings


def LENGTH_OK(p: str) -> bool:
    return len(p) < 40
