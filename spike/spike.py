#!/usr/bin/env python3
"""Phase-1-Spike: ONE Kleinanzeigen search page via Playwright (headless).

Goal: prove that from the home IP we can fetch a search page politely
(sequential, heavy resources blocked, CSS kept) and extract listings.
Extracts .ad-listitem cards; also probes JSON-LD cards as fallback source.
Writes spike_out/result.json + page.html (fixture for parser tests).

Usage: .venv/bin/python spike/spike.py "<search-url>" [max_items]
"""
import asyncio
import json
import re
import sys
from pathlib import Path

from playwright.async_api import async_playwright

OUT = Path(__file__).parent / "spike_out"
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36")

BLOCKED_TYPES = {"image", "media", "font"}
BLOCKED_URL_PARTS = ("/liberty/", "/gdpr/", "promotion-frontend",
                     "kameleoon", "sgtm-legacy")


async def main() -> int:
    url = sys.argv[1] if len(sys.argv) > 1 else "https://www.kleinanzeigen.de/s-suche/rog-ally/k0"
    max_items = int(sys.argv[2]) if len(sys.argv) > 2 else 10
    OUT.mkdir(parents=True, exist_ok=True)

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        ctx = await browser.new_context(user_agent=UA, locale="de-DE")

        async def route_handler(route):
            req = route.request
            if (req.resource_type in BLOCKED_TYPES
                    or any(p in req.url for p in BLOCKED_URL_PARTS)):
                await route.abort()
            else:
                await route.continue_()

        await ctx.route("**/*", route_handler)
        page = await ctx.new_page()
        resp = await page.goto(url, wait_until="domcontentloaded", timeout=60_000)
        status = resp.status if resp else None
        await page.wait_for_timeout(2500)

        title = await page.title()
        html = await page.content()
        (OUT / "page.html").write_text(html, encoding="utf-8")
        low = html.lower()
        blocked_signs = [k for k in ("datadome", "captcha", "slider",
                                     "bitte bestätigen", "sind sie ein roboter")
                         if k in low]

        jsonld_count = html.count("application/ld+json")
        await browser.close()

    sys.path.insert(0, str(Path(__file__).parent))
    from parser import parse_search_page

    parsed = parse_search_page(html)
    listings = [{
        "ad_id": l.ad_id, "title": l.title, "url": l.url,
        "price_text": l.price_text, "price_eur": l.price_eur,
        "negotiable": l.negotiable, "location": l.location,
        "posted_hint": l.posted_hint,
        "has_image": bool(l.image_url),
        "description_snippet": (l.description or "")[:120],
    } for l in parsed[:max_items]]

    result = {
        "url": url, "http_status": status, "page_title": title,
        "blocked_signs": blocked_signs, "listing_count": len(parsed),
        "json_ld_scripts": jsonld_count, "listings_sample": listings,
    }
    (OUT / "result.json").write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if (status == 200 and len(parsed) > 0 and not blocked_signs) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
