"""Playwright fetch of ONE search page at a time (sequential = polite).

Learnings baked in: block image/media/font + adtech/gdpr scripts, but NOT
CSS (inner_text/hidden markers depend on it in other scrapers); a single
page load per poll by default; detect DataDome/captcha signs and fail
loudly instead of hammering.
"""
import asyncio
from pathlib import Path

from playwright.async_api import async_playwright

from .parser import Listing, parse_search_page

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36")
BLOCKED_TYPES = {"image", "media", "font"}
BLOCKED_URL_PARTS = ("/liberty/", "/gdpr/", "promotion-frontend",
                     "kameleoon", "sgtm-legacy")
BLOCK_SIGNS = ("datadome", "captcha", "slider", "bitte bestätigen",
               "sind sie ein roboter")


class BlockedError(RuntimeError):
    pass


async def fetch_search_page(url: str, profile_dir: str | Path | None = None) -> list[Listing]:
    async with async_playwright() as pw:
        if profile_dir:
            Path(profile_dir).mkdir(parents=True, exist_ok=True)
            ctx = await pw.chromium.launch_persistent_context(
                str(profile_dir), headless=True, user_agent=UA, locale="de-DE")
        else:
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
        await page.wait_for_timeout(2000)
        html = await page.content()
        status = resp.status if resp else None
        await ctx.close()

    low = html.lower()
    signs = [s for s in BLOCK_SIGNS if s in low]
    if status != 200 or signs:
        raise BlockedError(f"status={status} signs={signs} url={url}")
    return parse_search_page(html)


def fetch_search_page_sync(url: str, profile_dir: str | Path | None = None) -> list[Listing]:
    return asyncio.run(fetch_search_page(url, profile_dir))
