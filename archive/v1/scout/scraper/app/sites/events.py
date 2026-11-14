"""
Local-events scraper. No good free local-events API exists, so we extract
schema.org JSON-LD `Event` markup — which a huge share of event sites and
aggregators embed — from a few aggregator pages per city, OR from any URLs an AI
browser extension feeds us. Generic JSON-LD parsing means it works on most pages.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import random
import re

_LD = re.compile(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', re.S | re.I)


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.strip().lower()).strip("-")


def aggregator_urls(location: str) -> list[str]:
    # location like "Boise, ID"
    parts = [p.strip() for p in location.split(",")]
    city = parts[0] if parts else location
    state = parts[1] if len(parts) > 1 else ""
    cslug = _slug(city)
    sslug = _slug(state)
    # Verified to return JSON-LD events when fetched headless (Boise: 11 + 36).
    # Eventbrite + 10times returned 0 (JS-rendered, no static JSON-LD) — dropped.
    return [
        f"https://allevents.in/{cslug}/all",
        f"https://www.bandsintown.com/c/{cslug}-{sslug}",   # concerts / larger venues
    ]


def _walk(node, out: list):
    """Collect dicts whose @type includes Event."""
    if isinstance(node, list):
        for x in node:
            _walk(x, out)
    elif isinstance(node, dict):
        t = node.get("@type", "")
        types = t if isinstance(t, list) else [t]
        if any("Event" in str(x) for x in types):
            out.append(node)
        if "@graph" in node:
            _walk(node["@graph"], out)


def _addr(loc) -> tuple[str | None, str | None]:
    """Return (venue_name, address_string) from a JSON-LD location."""
    if isinstance(loc, list):
        loc = loc[0] if loc else None
    if isinstance(loc, str):
        return loc, None
    if isinstance(loc, dict):
        name = loc.get("name")
        a = loc.get("address")
        if isinstance(a, dict):
            addr = ", ".join(str(a.get(k)) for k in
                             ("streetAddress", "addressLocality", "addressRegion", "postalCode")
                             if a.get(k))
        else:
            addr = a if isinstance(a, str) else None
        return name, addr
    return None, None


def extract_events(html: str, area: str) -> list[dict]:
    out, seen = [], set()
    for m in _LD.finditer(html):
        raw = m.group(1).strip()
        try:
            data = json.loads(raw)
        except Exception:  # noqa: BLE001
            continue
        evs: list = []
        _walk(data, evs)
        for e in evs:
            title = e.get("name")
            start = e.get("startDate")
            url = e.get("url")
            if not title:
                continue
            venue, addr = _addr(e.get("location"))
            key = hashlib.sha1(f"{title}|{start}|{venue}".encode(),
                               usedforsecurity=False).hexdigest()[:16]   # dedup id, not security
            if key in seen:
                continue
            seen.add(key)
            geo = e.get("location", {})
            geo = geo.get("geo") if isinstance(geo, dict) else None
            lat = lng = None
            if isinstance(geo, dict):
                try:
                    lat, lng = float(geo.get("latitude")), float(geo.get("longitude"))
                except (TypeError, ValueError):
                    pass
            img = e.get("image")
            if isinstance(img, list):
                img = img[0] if img else None
            if isinstance(img, dict):
                img = img.get("url") or img.get("contentUrl")
            out.append({
                "id": f"evt:{key}", "source": "jsonld", "title": title[:300],
                "category": (e.get("@type") if isinstance(e.get("@type"), str) else "Event"),
                "starts_at": start, "ends_at": e.get("endDate"),
                "venue": venue or addr, "lat": lat, "lng": lng,
                "image": img if isinstance(img, str) else None,
                "url": url if isinstance(url, str) else None,
                "meta": {"address": addr, "description": (e.get("description") or "")[:500]},
            })
    return out


async def scrape(page, location: str, urls: list[str] | None = None,
                 lat=None, lng=None, radius_mi=None) -> list[dict]:
    # lat/lng/radius reserved for radius-aware sources; JSON-LD city pages use location.
    targets = urls or aggregator_urls(location)
    all_events, seen = [], set()
    for u in targets:
        n = 0
        try:
            await page.goto(u, wait_until="domcontentloaded", timeout=30000)
            html = await page.content()
            for ev in extract_events(html, location):
                if ev["id"] not in seen:
                    seen.add(ev["id"])
                    all_events.append(ev)
                    n += 1
        except Exception as exc:  # noqa: BLE001
            print(f"[events] {u} failed (non-fatal): {exc}")
        print(f"[events] source {u} -> {n} new events")   # per-source counts (keep winners)
        await asyncio.sleep(random.uniform(2.0, 5.0))
    return all_events
