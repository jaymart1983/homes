"""Amenity 'vibrancy' for an area centroid via OSM Overpass (keyless).

Uses Overpass `out count;` — returns just a tally of nearby walkable amenities (cafes,
restaurants, bars, shops, parks) within ~1.5km — so each call is tiny and fast. Results are
cached ~1 week per rounded centroid and fetched concurrently for all areas. Any failure →
None (the neighborhood score then leans on the other, internal signals)."""
from __future__ import annotations

import asyncio
import time

import httpx

_cache: dict = {}
_TTL = 604800
_UA = {"User-Agent": "scout-selfhosted/0.2 (personal)"}
_HOSTS = ("https://overpass-api.de/api/interpreter",
          "https://overpass.kumi.systems/api/interpreter")


async def vibrancy(lat: float, lng: float) -> int | None:
    """Count of walkable amenities within ~1.5km of the point (None on error)."""
    key = (round(lat, 3), round(lng, 3))
    now = time.time()
    hit = _cache.get(key)
    if hit and now - hit[0] < _TTL:
        return hit[1]
    q = (f'[out:json][timeout:12];('
         f'node(around:1500,{lat},{lng})[amenity~"cafe|restaurant|bar|pub|fast_food"];'
         f'node(around:1500,{lat},{lng})[shop~"supermarket|convenience|bakery|greengrocer"];'
         f'node(around:1500,{lat},{lng})[leisure~"park|fitness_centre|playground"];'
         f'way(around:1500,{lat},{lng})[leisure=park];'
         f');out count;')
    for host in _HOSTS:
        try:
            async with httpx.AsyncClient(timeout=18.0, headers=_UA) as c:
                r = await c.post(host, data={"data": q})
                r.raise_for_status()
                j = r.json()
            # Overpass `out count;` → {"elements":[{"type":"count","tags":{"total":"N",...}}]}
            els = j.get("elements") or []
            total = None
            if els:
                tags = els[0].get("tags") or {}
                total = int(tags.get("total") or tags.get("nodes") or 0)
            _cache[key] = (now, total)
            return total
        except Exception:  # noqa: BLE001
            continue
    return None


async def vibrancy_many(points: list[tuple[float, float]]) -> list[int | None]:
    """Throttled vibrancy lookups — Overpass only grants ~2 concurrent slots, so firing all
    at once gets most rate-limited (429). A semaphore of 2 keeps them flowing; the 1-week
    cache makes every repeat call instant, so the score stabilizes after the first load."""
    sem = asyncio.Semaphore(2)

    async def _one(lat, lng):
        async with sem:
            return await vibrancy(lat, lng)

    return await asyncio.gather(*(_one(lat, lng) for lat, lng in points))
