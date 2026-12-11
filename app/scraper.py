"""Playwright fetch of ONE search page at a time (sequential = polite).

Learnings baked in: block image/media/font + adtech/gdpr scripts, but NOT
CSS (inner_text/hidden markers depend on it in other scrapers); a single
page load per poll by default; detect DataDome/captcha signs and fail
loudly instead of hammering. Login redirects (e.g. saved-search links
that require an account) are detected and reported instead of silently
parsing an empty login page.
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


def is_login_url(url: str) -> bool:
    u = url or ""
    return ("/m-einloggen" in u or "login.kleinanzeigen.de" in u
            or "/u/login" in u)


async def _new_context(pw, profile_dir):
    if profile_dir:
        Path(profile_dir).mkdir(parents=True, exist_ok=True)
        return await pw.chromium.launch_persistent_context(
            str(profile_dir), headless=True, user_agent=UA, locale="de-DE")
    browser = await pw.chromium.launch(headless=True)
    return await browser.new_context(user_agent=UA, locale="de-DE")


async def _block_heavy(route):
    req = route.request
    if (req.resource_type in BLOCKED_TYPES
            or any(p in req.url for p in BLOCKED_URL_PARTS)):
        await route.abort()
    else:
        await route.continue_()


async def fetch_search_page(url: str, profile_dir: str | Path | None = None) -> list[Listing]:
    async with async_playwright() as pw:
        ctx = await _new_context(pw, profile_dir)
        await ctx.route("**/*", _block_heavy)
        page = await ctx.new_page()
        resp = await page.goto(url, wait_until="domcontentloaded", timeout=60_000)
        await page.wait_for_timeout(2000)
        html = await page.content()
        status = resp.status if resp else None
        final_url = page.url
        await ctx.close()

    if is_login_url(final_url):
        raise BlockedError(
            f"Login nötig: {url} leitet auf {final_url} um "
            "(gespeicherte Suche braucht eine eingeloggte Session)")
    low = html.lower()
    signs = [s for s in BLOCK_SIGNS if s in low]
    if status != 200 or signs:
        raise BlockedError(f"status={status} signs={signs} url={url}")
    return parse_search_page(html)


def fetch_search_page_sync(url: str, profile_dir: str | Path | None = None) -> list[Listing]:
    return asyncio.run(fetch_search_page(url, profile_dir))


async def resolve_redirect(url: str, profile_dir: str | Path | None = None) -> str:
    """Follow redirects (e.g. m-suche-verwenden.html?id=…) and return the
    final URL. With a logged-in profile this lands on the real search URL;
    without one it lands on the login page (caller decides via is_login_url).
    """
    async with async_playwright() as pw:
        ctx = await _new_context(pw, profile_dir)
        page = await ctx.new_page()
        await page.goto(url, wait_until="domcontentloaded", timeout=60_000)
        await page.wait_for_timeout(1500)
        final_url = page.url
        await ctx.close()
    return final_url


def resolve_redirect_sync(url: str, profile_dir: str | Path | None = None) -> str:
    return asyncio.run(resolve_redirect(url, profile_dir))
