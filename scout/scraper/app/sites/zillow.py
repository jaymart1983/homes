"""
Zillow adapter — richer search results (inline photo `imgSrc` + agent `brokerName`)
but guarded by PerimeterX "Press & Hold". When challenged we hand off to the relay
(noVNC to the phone), wait for you to solve it, then resume.

Technique: navigate to the Zillow search page for the area (establishes the _px
session), then read the embedded search-results JSON. Slowed-down, one region at a
time. We only keep: address, beds, baths, sqft, photo, price, agent, link.
"""
from __future__ import annotations

import json
import re

from ..relay import relay

SITE = "zillow"


async def is_blocked(page) -> bool:
    try:
        if await page.locator("#px-captcha, [id*='px-captcha']").count() > 0:
            return True
        txt = (await page.title()).lower()
        return "denied" in txt or "press" in txt and "hold" in txt
    except Exception:  # noqa: BLE001
        return False


def _to_int(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def _parse_results(html: str) -> list[dict]:
    """Pull the search-results array out of the embedded __NEXT_DATA__/searchPageState."""
    out = []
    # Zillow embeds list results in a JSON blob; find listResults arrays.
    for m in re.finditer(r'"listResults":(\[.*?\])(?:,"resultsHash"|,"mapResults"|\})', html, re.S):
        try:
            arr = json.loads(m.group(1))
        except Exception:  # noqa: BLE001
            continue
        for p in arr:
            zpid = p.get("zpid") or p.get("id")
            if not zpid:
                continue
            hi = p.get("hdpData", {}).get("homeInfo", {}) if isinstance(p.get("hdpData"), dict) else {}
            out.append({
                "id": f"zillow:{zpid}", "source_site": "zillow",
                "address": p.get("address") or hi.get("streetAddress"),
                "lat": p.get("latLong", {}).get("latitude") or hi.get("latitude"),
                "lng": p.get("latLong", {}).get("longitude") or hi.get("longitude"),
                "price": _to_int(p.get("unformattedPrice") or hi.get("price")),
                "beds": _to_int(p.get("beds") or hi.get("bedrooms")),
                "baths": _to_int(p.get("baths") or hi.get("bathrooms")),
                "sqft": _to_int(p.get("area") or hi.get("livingArea")),
                "status": hi.get("homeStatus") or "active",
                "thumbnail_url": p.get("imgSrc"),
                "agent": p.get("brokerName"),
                "url": ("https://www.zillow.com" + p["detailUrl"]) if p.get("detailUrl", "").startswith("/")
                       else p.get("detailUrl"),
            })
        if out:
            break
    return out


async def scrape(page, location: str, max_pages: int = 1, with_photos: bool = True) -> list[dict]:
    # Zillow search results already carry imgSrc inline, so with_photos is a no-op here.
    slug = location.strip().lower().replace(", ", "-").replace(",", "-").replace(" ", "-")
    await page.goto(f"https://www.zillow.com/homes/for_sale/{slug}_rb/",
                    wait_until="domcontentloaded")
    if await is_blocked(page):
        ok = await relay.wait_until_solved(SITE, lambda: is_blocked(page))
        if not ok:
            raise RuntimeError("zillow challenge not solved in time")
    html = await page.content()
    return _parse_results(html)
