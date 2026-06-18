"""Area context for a point: FEMA flood zone (keyless), nearby parks/attractions (OSM,
keyless), Walk Score + GreatSchools (when their key is set). Every call is wrapped so a
missing key or upstream outage yields None — it never breaks the listing modal."""
from __future__ import annotations

import time

import httpx

from . import secrets

_cache: dict = {}
_TTL = 86400


async def flood(lat: float, lng: float) -> dict | None:
    """FEMA NFHL flood zone at a point (no key). Layer 28 = flood hazard zones."""
    url = "https://hazards.fema.gov/arcgis/rest/services/public/NFHL/MapServer/28/query"
    params = {"geometry": f"{lng},{lat}", "geometryType": "esriGeometryPoint", "inSR": 4326,
              "spatialRel": "esriSpatialRelIntersects", "outFields": "FLD_ZONE,ZONE_SUBTY,SFHA_TF",
              "returnGeometry": "false", "f": "json"}
    async with httpx.AsyncClient(timeout=12.0) as c:
        r = await c.get(url, params=params)
        r.raise_for_status()
        feats = (r.json() or {}).get("features", [])
    if not feats:
        return {"zone": "X", "in_floodplain": False, "label": "Minimal risk (Zone X)"}
    a = feats[0].get("attributes", {})
    zone = a.get("FLD_ZONE") or "?"
    sfha = (a.get("SFHA_TF") or "").upper() == "T"
    sub = a.get("ZONE_SUBTY")
    return {"zone": zone, "subtype": sub, "in_floodplain": sfha,
            "label": (f"⚠️ Flood zone {zone}" + (f" ({sub})" if sub else "")) if sfha
                     else f"Low risk (Zone {zone})"}


_parks_cache: dict = {}
_PARKS_TTL = 86400


async def parks(lat: float, lng: float) -> list | None:
    """Nearby parks + attractions via OSM Overpass (keyless). Cached ~1d per rounded point
    so callers like /explore don't re-hit (and block on) Overpass every request."""
    pk = (round(lat, 3), round(lng, 3))
    hit = _parks_cache.get(pk)
    if hit and time.time() - hit[0] < _PARKS_TTL:
        return hit[1]
    q = (f"[out:json][timeout:15];("
         f"node(around:4000,{lat},{lng})[leisure=park];"
         f"way(around:4000,{lat},{lng})[leisure=park];"
         f"node(around:9000,{lat},{lng})[tourism~\"attraction|theme_park|zoo|museum\"];"
         f");out center 10;")
    ua = {"User-Agent": "scout-selfhosted/0.2 (personal)"}     # Overpass 406s the default UA
    for host in ("https://overpass-api.de/api/interpreter", "https://overpass.kumi.systems/api/interpreter"):
        try:
            async with httpx.AsyncClient(timeout=20.0, headers=ua) as c:
                r = await c.post(host, data={"data": q})
                r.raise_for_status()
                els = r.json().get("elements", [])
            out, seen = [], set()
            for e in els:
                nm = (e.get("tags") or {}).get("name")
                if nm and nm not in seen:
                    seen.add(nm)
                    out.append({"name": nm, "kind": (e.get("tags") or {}).get("leisure") or (e.get("tags") or {}).get("tourism")})
            res = out[:8]
            _parks_cache[pk] = (time.time(), res)
            return res
        except Exception:  # noqa: BLE001
            continue
    return None


async def walk(lat: float, lng: float, address: str | None) -> dict | None:
    key = await secrets.get_secret("walkscore")
    if not key:
        return None
    params = {"format": "json", "lat": lat, "lon": lng, "wsapikey": key, "transit": 1, "bike": 1}
    if address:
        params["address"] = address
    async with httpx.AsyncClient(timeout=12.0) as c:
        r = await c.get("https://api.walkscore.com/score", params=params)
        r.raise_for_status()
        j = r.json()
    if j.get("status") != 1:
        return None
    return {"walk": j.get("walkscore"), "walk_desc": j.get("description"),
            "transit": (j.get("transit") or {}).get("score"),
            "bike": (j.get("bike") or {}).get("score")}


async def schools(lat: float, lng: float) -> list | None:
    key = await secrets.get_secret("greatschools")
    if not key:
        return None
    try:
        async with httpx.AsyncClient(timeout=12.0, headers={"X-API-Key": key}) as c:
            r = await c.get("https://gs-api.greatschools.org/nearby-schools",
                            params={"lat": lat, "lon": lng, "limit": 5})
            r.raise_for_status()
            j = r.json()
        items = j.get("schools") or j.get("items") or []
        return [{"name": s.get("name"), "rating": s.get("rating") or s.get("gsRating"),
                 "level": s.get("level") or s.get("levelCode")} for s in items][:5]
    except Exception:  # noqa: BLE001
        return None


async def context(lat: float, lng: float, address: str | None = None) -> dict:
    key = (round(lat, 3), round(lng, 3))
    now = time.time()
    hit = _cache.get(key)
    if hit and now - hit[0] < _TTL:
        return hit[1]
    out = {}
    for name, coro in (("flood", flood(lat, lng)), ("parks", parks(lat, lng)),
                       ("walk", walk(lat, lng, address)), ("schools", schools(lat, lng))):
        try:
            out[name] = await coro
        except Exception:  # noqa: BLE001
            out[name] = None
    _cache[key] = (now, out)
    return out
