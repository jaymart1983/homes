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


def _iter_json_blobs(html: str):
    """Yield parsed JSON from embedded <script> payloads (__NEXT_DATA__ etc.)."""
    for m in re.finditer(r'<script[^>]*>\s*(\{.*?\})\s*</script>', html, re.S):
        try:
            yield json.loads(m.group(1))
        except Exception:  # noqa: BLE001
            continue
    for m in re.finditer(r'__NEXT_DATA__\s*=\s*(\{.*?\})\s*[;<]', html, re.S):
        try:
            yield json.loads(m.group(1))
        except Exception:  # noqa: BLE001
            continue


def _walk_listings(node, out, seen):
    """Depth-first hunt for listing-shaped dicts, wherever Zillow moves them.

    Keyed off shape (zpid + coords/price) rather than a fixed path, so a markup
    reshuffle doesn't silently return zero the way the old listResults regex did.
    """
    if isinstance(node, dict):
        zpid = node.get("zpid") or node.get("id")
        if zpid and ("latLong" in node or "hdpData" in node or "unformattedPrice" in node
                     or "detailUrl" in node):
            if str(zpid) not in seen:
                seen.add(str(zpid))
                out.append(node)
        for v in node.values():
            _walk_listings(v, out, seen)
    elif isinstance(node, list):
        for v in node:
            _walk_listings(v, out, seen)


def _parse_results(html: str) -> list[dict]:
    """Pull the search-results array out of the embedded __NEXT_DATA__/searchPageState."""
    out = []
    raw: list = []
    seen: set = set()
    for blob in _iter_json_blobs(html):
        _walk_listings(blob, raw, seen)
    if not raw:   # fallback: the historical listResults array, if it still exists
        for m in re.finditer(r'"listResults":(\[.*?\])(?:,"resultsHash"|,"mapResults"|\})', html, re.S):
            try:
                raw.extend(json.loads(m.group(1)))
            except Exception:  # noqa: BLE001
                continue
    for p in raw:
        zpid = p.get("zpid") or p.get("id")
        if not zpid:
            continue
        hi = p.get("hdpData", {}).get("homeInfo", {}) if isinstance(p.get("hdpData"), dict) else {}
        out.append({
            "id": f"zillow:{zpid}", "source_site": "zillow",
            "address": p.get("address") or hi.get("streetAddress"),
            "lat": (p.get("latLong") or {}).get("latitude") or hi.get("latitude"),
            "lng": (p.get("latLong") or {}).get("longitude") or hi.get("longitude"),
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
    return out


async def scrape(page, location: str, max_pages: int = 1, with_photos: bool = True) -> list[dict]:
    # Zillow search results already carry imgSrc inline, so with_photos is a no-op here.
    slug = location.strip().lower().replace(", ", "-").replace(",", "-").replace(" ", "-")
    url = f"https://www.zillow.com/homes/for_sale/{slug}_rb/"
    await page.goto(url, wait_until="domcontentloaded")
    if await is_blocked(page):
        ok = await relay.wait_until_solved(SITE, lambda: is_blocked(page))
        if not ok:
            raise RuntimeError("zillow challenge not solved in time")
        # Solving clears PerimeterX but leaves the browser on its block-page shell;
        # the results are only fetched by navigating again. Without this the old code
        # parsed the shell and silently returned zero even after a successful solve.
        await page.goto(url, wait_until="domcontentloaded")
        if await is_blocked(page):
            raise RuntimeError("zillow still blocked after solve")
    # Results hydrate client-side — give the cards/payload a chance to land.
    try:
        await page.wait_for_selector(
            '[data-test="property-card"], #search-page-list-container, article[id^="zpid_"]',
            timeout=20000)
    except Exception:  # noqa: BLE001
        pass
    rows = _parse_results(await page.content())
    if not rows:
        raise RuntimeError("zillow returned no listings (page structure changed or still gated)")
    return rows
