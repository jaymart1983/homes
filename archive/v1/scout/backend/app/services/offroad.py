"""Off-road / OHV opportunities near a point — USFS Motor Vehicle Use Map (keyless).

The USFS MVUM ArcGIS service publishes which forest roads/trails are open to which vehicle
types (ATV, motorcycle, 4WD >50", truck, …). We intersect a bounded envelope around the
point (point-in-polygon/large radii are unreliable + return thousands), dedupe by name, and
map each to a friendly {name, kind, allows[], forest, miles}. Best-effort: [] on any error.
BLM OHV areas are an optional add later. Cached ~1 day per rounded point+radius."""
from __future__ import annotations

import time

import httpx

_cache: dict = {}
_TTL = 86400
_UA = {"User-Agent": "scout-selfhosted/0.2 (personal)"}
_MVUM = "https://apps.fs.usda.gov/arcx/rest/services/EDW/EDW_MVUM_01/MapServer"
# Off-road trips are a "drive out and wheel" day plan — bound the search to ~70mi around the
# point even when the overall explore radius is larger, so we surface genuinely-near options.
_MAX_PAD_DEG = 1.0

# Vehicle-permission fields on the MVUM layers → friendly labels.
_VEHICLES = [
    ("atv", "ATV"), ("motorcycle", "Motorcycle"), ("fourwd_gt50inches", "4WD"),
    ("highclearancevehicle", "High-clearance"), ("truck", "Truck"),
    ("otherwheeled_ohv", "OHV"), ("other_ohv_lt50inches", "OHV <50\""),
    ("tracked_ohv_gt50inches", "Tracked OHV"),
]


def _allows(a: dict) -> list[str]:
    out = []
    for field, label in _VEHICLES:
        v = a.get(field)
        if isinstance(v, str) and v.strip().lower() in ("open", "yes", "y", "true"):
            out.append(label)
    return out


async def _query(layer: int, env: str):
    params = {
        "geometry": env, "geometryType": "esriGeometryEnvelope", "inSR": 4326,
        "spatialRel": "esriSpatialRelIntersects",
        "outFields": ("name,mvum_symbol_name,forestname,districtname,gis_miles,seg_length,"
                      "atv,motorcycle,fourwd_gt50inches,highclearancevehicle,truck,"
                      "otherwheeled_ohv,other_ohv_lt50inches,tracked_ohv_gt50inches"),
        "returnGeometry": "false", "resultRecordCount": 40, "f": "json",
    }
    async with httpx.AsyncClient(timeout=20.0, headers=_UA, follow_redirects=True) as c:
        r = await c.get(f"{_MVUM}/{layer}/query", params=params)
        r.raise_for_status()
        j = r.json()
    if j.get("error"):
        return []
    return j.get("features") or []


async def near(lat: float, lng: float, radius_mi: float = 60.0) -> list[dict]:
    pad = min(radius_mi / 69.0, _MAX_PAD_DEG)
    key = (round(lat, 2), round(lng, 2), round(pad, 2))
    now = time.time()
    hit = _cache.get(key)
    if hit and now - hit[0] < _TTL:
        return hit[1]
    env = f"{lng - pad},{lat - pad},{lng + pad},{lat + pad}"
    feats = []
    for layer, kind in ((2, "Trail"), (1, "Road")):
        try:
            feats += [(kind, f.get("attributes") or {}) for f in await _query(layer, env)]
        except Exception:  # noqa: BLE001
            continue
    out, seen = [], set()
    for kind, a in feats:
        nm = (a.get("name") or "").strip().title()
        if not nm or nm in seen:
            continue
        seen.add(nm)
        allows = _allows(a)
        out.append({
            "name": nm, "kind": kind, "allows": allows,
            "symbol": a.get("mvum_symbol_name"),
            "forest": a.get("forestname"),
            "district": a.get("districtname"),
            "miles": round(a["gis_miles"], 1) if a.get("gis_miles") else
                     (round(a["seg_length"], 1) if a.get("seg_length") else None),
        })
        if len(out) >= 20:
            break
    # Prefer segments that actually permit a vehicle (some rows are closed/unknown).
    out.sort(key=lambda x: (len(x["allows"]) == 0, -len(x["allows"])))
    _cache[key] = (now, out)
    return out
