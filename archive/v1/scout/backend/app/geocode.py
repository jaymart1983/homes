"""
Geocoding helper. US-first (perfect for the Idaho use case): the free US Census
geocoder needs no key. Falls back to OpenStreetMap Nominatim for anything Census
can't resolve (rural addresses, POIs, venue names for events).

Both are best-effort and return None on failure so callers never hard-fail an
ingest just because one address wouldn't geocode.
"""
from __future__ import annotations

import asyncio

import httpx

_CENSUS = "https://geocoding.geo.census.gov/geocoder/locations/onelineaddress"
_NOMINATIM = "https://nominatim.openstreetmap.org/search"
_UA = "scout-selfhosted/0.2 (personal use)"

# Be polite to Nominatim (max 1 req/sec). Census has no such limit.
_nominatim_lock = asyncio.Lock()


async def _census(client: httpx.AsyncClient, address: str) -> tuple[float, float] | None:
    try:
        r = await client.get(
            _CENSUS,
            params={"address": address, "benchmark": "Public_AR_Current", "format": "json"},
            timeout=10.0,
        )
        r.raise_for_status()
        matches = r.json().get("result", {}).get("addressMatches", [])
        if matches:
            c = matches[0]["coordinates"]
            return float(c["y"]), float(c["x"])  # (lat, lng)
    except Exception as exc:  # noqa: BLE001
        print(f"[geocode] census failed for {address!r}: {exc}")
    return None


async def _nominatim(client: httpx.AsyncClient, address: str) -> tuple[float, float] | None:
    try:
        async with _nominatim_lock:
            r = await client.get(
                _NOMINATIM,
                params={"q": address, "format": "json", "limit": 1},
                headers={"User-Agent": _UA},
                timeout=10.0,
            )
            await asyncio.sleep(1.0)  # rate-limit courtesy
        r.raise_for_status()
        data = r.json()
        if data:
            return float(data[0]["lat"]), float(data[0]["lon"])
    except Exception as exc:  # noqa: BLE001
        print(f"[geocode] nominatim failed for {address!r}: {exc}")
    return None


async def reverse(lat: float, lng: float) -> tuple[str | None, str | None]:
    """Reverse-geocode (lat,lng) -> (city, state) via Nominatim. Rate-limited + best-effort."""
    try:
        async with _nominatim_lock:
            async with httpx.AsyncClient() as client:
                r = await client.get(
                    "https://nominatim.openstreetmap.org/reverse",
                    params={"lat": lat, "lon": lng, "format": "json", "zoom": 10, "addressdetails": 1},
                    headers={"User-Agent": _UA}, timeout=10.0)
            await asyncio.sleep(1.1)  # respect Nominatim's 1 req/sec policy
        r.raise_for_status()
        a = r.json().get("address", {})
        city = a.get("city") or a.get("town") or a.get("village") or a.get("hamlet") or a.get("county")
        return city, a.get("state")
    except Exception as exc:  # noqa: BLE001
        print(f"[geocode] reverse failed {lat},{lng}: {exc}")
        return None, None


async def geocode(address: str, *, client: httpx.AsyncClient | None = None) -> tuple[float, float] | None:
    """Return (lat, lng) for an address/place string, or None. Census then Nominatim."""
    if not address or not address.strip():
        return None
    owns = client is None
    client = client or httpx.AsyncClient()
    try:
        return await _census(client, address) or await _nominatim(client, address)
    finally:
        if owns:
            await client.aclose()
