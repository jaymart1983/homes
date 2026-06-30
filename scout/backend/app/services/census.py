"""US Census ACS demographics for a point (free). Point→tract via the FCC block API,
then ACS 5-year (B-series, stable). Census key optional (secrets 'census') — raises the
rate limit but works keyless at low volume. Cached ~1wk. try/except → None on any issue."""
from __future__ import annotations

import time

import httpx

from . import secrets

_cache: dict = {}
_TTL = 604800
_UA = {"User-Agent": "scout-selfhosted/0.2 (personal)"}
_VARS = ("B01002_001E,B19013_001E,B25003_001E,B25003_002E,B11005_001E,B11005_002E,"
         "B15003_001E,B15003_022E,B15003_023E,B15003_024E,B15003_025E")


async def _tract(lat: float, lng: float):
    async with httpx.AsyncClient(timeout=12.0, headers=_UA, follow_redirects=True) as c:
        r = await c.get("https://geo.fcc.gov/api/census/block/find",
                        params={"latitude": lat, "longitude": lng, "format": "json"})
        r.raise_for_status()
        fips = ((r.json() or {}).get("Block") or {}).get("FIPS")
    if not fips or len(fips) < 11:
        return None
    return fips[:2], fips[2:5], fips[5:11]   # state, county, tract


async def demographics(lat: float, lng: float) -> dict | None:
    key = (round(lat, 3), round(lng, 3))
    now = time.time()
    hit = _cache.get(key)
    if hit and now - hit[0] < _TTL:
        return hit[1]
    t = await _tract(lat, lng)
    if not t:
        return None
    st, co, tr = t
    ck = await secrets.get_secret("census")
    if not ck:
        # Census API now requires a key (keyless returns a "Missing Key" page).
        return {"error": "census_key_required", "tract": f"{st}{co}{tr}"}
    params = {"get": _VARS, "for": f"tract:{tr}", "in": f"state:{st} county:{co}", "key": ck}
    async with httpx.AsyncClient(timeout=15.0, headers=_UA, follow_redirects=True) as c:
        r = await c.get("https://api.census.gov/data/2022/acs/acs5", params=params)
        r.raise_for_status()
        # Census returns 200 + an HTML "Missing Key"/error page for a bad/undecryptable key
        # instead of JSON — degrade cleanly rather than throwing a json-parse error.
        try:
            rows = r.json()
        except ValueError:
            bad = "Missing Key" in r.text or "valid" in r.text.lower()
            return {"error": "census_key_invalid" if bad else "census_unavailable",
                    "tract": f"{st}{co}{tr}"}
    if not isinstance(rows, list) or len(rows) < 2:
        return {"error": "census_no_data", "tract": f"{st}{co}{tr}"}
    d = dict(zip(rows[0], rows[1]))

    def num(k):
        try:
            v = float(d.get(k))
            return v if v > -1e8 else None
        except (TypeError, ValueError):
            return None

    occ, own = num("B25003_001E"), num("B25003_002E")
    hh, hhk = num("B11005_001E"), num("B11005_002E")
    edu = num("B15003_001E")
    ba = sum(num(f"B15003_0{n}E") or 0 for n in (22, 23, 24, 25))
    out = {
        "median_age": num("B01002_001E"),
        "median_income": num("B19013_001E"),
        "owner_pct": round(own / occ * 100) if occ and own is not None else None,
        "families_with_kids_pct": round(hhk / hh * 100) if hh and hhk is not None else None,
        "bachelors_pct": round(ba / edu * 100) if edu else None,
        "tract": f"{st}{co}{tr}",
    }
    _cache[key] = (now, out)
    return out
