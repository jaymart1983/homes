"""
OpenStreetMap (Overpass API) campground source — free, no key, no CAPTCHA, and it
includes FEDERAL, STATE, LOCAL, and PRIVATE campgrounds/RV parks (anything mapped
as tourism=camp_site / caravan_site). No availability (that's recreation.gov /
IDPR), but it gives near-complete *coverage + locations* for the map.
"""
from __future__ import annotations

import json

import httpx

ENDPOINTS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
]
PROVIDER = "osm"

# Overpass's usage policy requires a client to identify itself; without this the
# public endpoint answers 406 Not Acceptable to httpx's default UA — which silently
# broke every campgrounds_osm job. A 5xx/timeout after this is just server load,
# which the mirror fallback below already handles.
_HEADERS = {
    "User-Agent": "ScoutGuide/1.0 (+https://scoutguide.net; self-hosted campground finder)",
    "Accept": "application/json",
}


def _query(bbox: tuple[float, float, float, float]) -> str:
    s, w, n, e = bbox  # minlat, minlon, maxlat, maxlon
    box = f"{s},{w},{n},{e}"
    # Quality filter: require a real name (with a letter) and exclude private/no-access
    # sites. This drops mis-tagged individual campsites (e.g. "1013-001") and informal
    # user-added pins, leaving actual named/official campgrounds + RV parks.
    flt = '["name"~"[A-Za-z]{3}"]["access"!~"private|customers|no|permit"]'
    return f"""
[out:json][timeout:55];
(
  node["tourism"="camp_site"]{flt}({box});
  way["tourism"="camp_site"]{flt}({box});
  node["tourism"="caravan_site"]{flt}({box});
  way["tourism"="caravan_site"]{flt}({box});
);
out center tags;""".strip()


async def fetch(bbox: tuple[float, float, float, float]) -> list[dict]:
    q = _query(bbox)
    errs = []
    for url in ENDPOINTS:
        try:
            async with httpx.AsyncClient(timeout=90.0) as c:
                r = await c.post(url, data={"data": q}, headers=_HEADERS)
                if r.status_code != 200:
                    errs.append(f"{url.split('/')[2]}:{r.status_code}")
                    continue
                els = r.json().get("elements", [])
                out = []
                for el in els:
                    lat = el.get("lat") or (el.get("center") or {}).get("lat")
                    lng = el.get("lon") or (el.get("center") or {}).get("lon")
                    if lat is None or lng is None:
                        continue
                    tags = el.get("tags", {})
                    out.append({
                        "id": f"osm:{el['type']}/{el['id']}",
                        "name": tags.get("name") or tags.get("operator") or "Campground (unnamed)",
                        "lat": float(lat), "lng": float(lng),
                        "meta": {k: tags.get(k) for k in
                                 ("operator", "access", "website", "fee", "tourism",
                                  "addr:city", "addr:state") if tags.get(k)},
                    })
                return out
        except Exception as exc:  # noqa: BLE001
            errs.append(f"{url.split('/')[2]}:{type(exc).__name__}")
            continue
    raise RuntimeError("overpass failed: " + ", ".join(errs))


async def ingest(conn, bbox: tuple[float, float, float, float]) -> dict:
    rows = await fetch(bbox)
    new = 0
    for cg in rows:
        existed = await conn.fetchval("SELECT 1 FROM campgrounds WHERE id=$1", cg["id"])
        await conn.execute(
            """INSERT INTO campgrounds (id, provider, name, geom, meta)
               VALUES ($1,$2,$3, ST_MakePoint($4,$5)::geography, $6::jsonb)
               ON CONFLICT (id) DO UPDATE SET name=EXCLUDED.name, geom=EXCLUDED.geom,
                 meta=EXCLUDED.meta""",
            cg["id"], PROVIDER, cg["name"], cg["lng"], cg["lat"],
            json.dumps(cg["meta"]))
        if not existed:
            new += 1
    return {"fetched": len(rows), "new": new}
