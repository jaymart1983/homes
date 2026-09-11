"""
Misc UI-support endpoints: app settings (home location), address autocomplete
(Photon — free, no key), and a dashboard summary with heuristic suggestions.
"""
from __future__ import annotations

import json

import httpx
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from ..config import settings
from ..db import is_up, pool
from ..permissions import need, need_any

router = APIRouter(tags=["meta"])


# ───────────────────────── settings (home location, etc.) ─────────────────────────

class SettingBody(BaseModel):
    key: str
    value: dict


@router.get("/settings")
async def get_settings():
    if not is_up():
        return {}
    async with pool().acquire() as conn:
        rows = await conn.fetch("SELECT key, value FROM app_settings")
    out = {}
    for r in rows:
        v = r["value"]
        out[r["key"]] = json.loads(v) if isinstance(v, str) else v
    return out


@router.put("/settings", dependencies=[need("settings:edit")])
async def put_setting(body: SettingBody):
    if not is_up():
        raise HTTPException(503, "database unavailable")
    async with pool().acquire() as conn:
        await conn.execute(
            """INSERT INTO app_settings (key, value) VALUES ($1, $2::jsonb)
               ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_at=now()""",
            body.key, json.dumps(body.value))
    return {"ok": True, "key": body.key}


# ───────────────────────── address autocomplete (Photon) ─────────────────────────

@router.get("/geocode/suggest")
async def geocode_suggest(q: str = Query(..., min_length=2), limit: int = 6):
    """Address/place autocomplete via Photon (komoot). Returns label + lat/lng."""
    try:
        async with httpx.AsyncClient(
                timeout=8.0,
                headers={"User-Agent": "scout-selfhosted/0.2 (personal)"}) as c:
            r = await c.get("https://photon.komoot.io/api/",
                            params={"q": q, "limit": limit, "lang": "en"})
            r.raise_for_status()
            feats = r.json().get("features", [])
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"geocoder unavailable: {exc}")
    out = []
    for f in feats:
        p = f.get("properties", {})
        coords = f.get("geometry", {}).get("coordinates", [None, None])
        label = ", ".join(x for x in [
            p.get("name"),
            p.get("street") and f"{p.get('housenumber','')} {p['street']}".strip(),
            p.get("city") or p.get("county"), p.get("state"), p.get("postcode"),
        ] if x)
        out.append({"label": label or p.get("name") or q,
                    "lat": coords[1], "lng": coords[0],
                    "city": p.get("city"), "state": p.get("state")})
    return out


# ───────────────────────── detail (everything in the DB) ─────────────────────────

def _campground_source_url(cid: str, provider: str, meta: dict) -> str | None:
    if isinstance(meta, dict) and meta.get("website"):
        return meta["website"]
    if provider == "recreation_gov":
        return f"https://www.recreation.gov/camping/campgrounds/{cid}"
    if cid.startswith("osm:"):
        return "https://www.openstreetmap.org/" + cid[4:]  # osm:node/123 -> node/123
    return None


@router.get("/listings/detail", dependencies=[need_any("listings:view", "map:view", "dashboard:view", "invest:view", "route:view", "neighborhoods:view")])
async def listing_detail(id: str):
    if not is_up():
        raise HTTPException(503, "database unavailable")
    async with pool().acquire() as conn:
        r = await conn.fetchrow(
            """SELECT id, source_site, address, ST_Y(geom::geometry) AS lat,
                      ST_X(geom::geometry) AS lng, price, beds, baths, sqft, status,
                      is_open_house, open_house_at, thumbnail_url, details,
                      first_seen, last_seen
               FROM listings WHERE id=$1""", id)
        if not r:
            raise HTTPException(404, "listing not found")
        snaps = await conn.fetch(
            """SELECT price, status, observed_at FROM listing_snapshots
               WHERE listing_id=$1 ORDER BY observed_at DESC LIMIT 12""", id)
    d = dict(r)
    details = d.pop("details", None)
    details = json.loads(details) if isinstance(details, str) else (details or {})
    d["url"] = details.get("listing_url")
    d["agent"] = details.get("agent")
    d["facts"] = details.get("facts") or {}
    d["snapshots"] = [dict(s) for s in snaps]
    return d


# Listing-photo CDNs we accept into a gallery (keeps out icons/logos/tracking pixels).
_PHOTO_CDNS = ("cdn-redfin.com/photo", "photos.zillowstatic.com", "zillowstatic.com/fp")


def is_listing_photo(u: str) -> bool:
    return any(h in u for h in _PHOTO_CDNS)


@router.get("/listings/gallery", dependencies=[need_any("listings:view", "map:view", "dashboard:view", "invest:view", "route:view", "neighborhoods:view")])
async def listing_gallery(id: str):
    """Photo set for the Window Shop swiper. Cached in details.photos; on first
    request, loads the listing page through the stealth scraper and keeps the
    Redfin-CDN photo URLs found in the DOM. Falls back to the single thumbnail."""
    if not is_up():
        raise HTTPException(503, "database unavailable")
    async with pool().acquire() as conn:
        r = await conn.fetchrow("SELECT thumbnail_url, details FROM listings WHERE id=$1", id)
    if not r:
        raise HTTPException(404, "listing not found")
    details = r["details"]
    details = json.loads(details) if isinstance(details, str) else (details or {})
    cached = details.get("photos") or []
    if cached:
        return {"photos": cached, "cached": True}
    url = details.get("listing_url")
    fetched: list[str] = []
    if url:
        from ..config import settings
        try:
            async with httpx.AsyncClient(timeout=90) as c:
                resp = await c.post(f"{settings.scraper_base_url}/fetch_extract", json={
                    "url": url, "wait_ms": 1500, "row_selector": "img", "limit": 200,
                    "fields": [{"key": "src", "kind": "attr", "attr": "src"},
                               {"key": "dsrc", "kind": "attr", "attr": "data-src"}]})
                resp.raise_for_status()
                seen: set[str] = set()
                for row in resp.json().get("rows", []):
                    for u in (row.get("src"), row.get("dsrc")):
                        if u and is_listing_photo(u) and u not in seen:
                            seen.add(u)
                            fetched.append(u)
        except Exception:  # noqa: BLE001 — gallery is best-effort; swiper falls back
            fetched = []
    if fetched:
        async with pool().acquire() as conn:
            await conn.execute(
                "UPDATE listings SET details = details || jsonb_build_object('photos', $2::jsonb) WHERE id=$1",
                id, json.dumps(fetched[:40]))
        return {"photos": fetched[:40], "cached": False}
    return {"photos": [r["thumbnail_url"]] if r["thumbnail_url"] else [], "cached": False}


@router.get("/campgrounds/detail", dependencies=[need_any("camp:view", "map:view", "dashboard:view", "explore:view", "events:view")])
async def campground_detail(id: str):
    if not is_up():
        raise HTTPException(503, "database unavailable")
    async with pool().acquire() as conn:
        r = await conn.fetchrow(
            """SELECT id, provider, name, meta, ST_Y(geom::geometry) AS lat,
                      ST_X(geom::geometry) AS lng FROM campgrounds WHERE id=$1""", id)
        if not r:
            raise HTTPException(404, "campground not found")
        watches = await conn.fetch(
            "SELECT start_date, end_date, enabled FROM campground_watches WHERE campground_id=$1", id)
        avail = await conn.fetchval(
            """SELECT count(*) FROM (
                 SELECT DISTINCT ON (site_id, night) status FROM availability_snapshots
                 WHERE campground_id=$1 ORDER BY site_id, night, observed_at DESC
               ) t WHERE status='available'""", id)
    d = dict(r)
    meta = d.get("meta")
    meta = json.loads(meta) if isinstance(meta, str) else (meta or {})
    d["meta"] = meta
    from ..routers.campgrounds import (_campground_city_state, _campground_source,
                                       _derive_type, _display_name)
    d["type"] = _derive_type(d["provider"], d["name"], meta)
    d["display_name"] = _display_name(d["name"], meta)
    d["city"], d["state"] = _campground_city_state(meta)
    d["url"], d["source_label"], d["is_reservation"] = _campground_source(id, d["provider"], meta)
    d["image"] = meta.get("preview_image_url")
    d["watches"] = [dict(w) for w in watches]
    d["available_site_nights"] = avail or 0
    return d


@router.get("/events/detail", dependencies=[need_any("events:view", "map:view", "dashboard:view", "explore:view")])
async def event_detail(id: str):
    if not is_up():
        raise HTTPException(503, "database unavailable")
    async with pool().acquire() as conn:
        r = await conn.fetchrow(
            """SELECT id, source, title, category, venue, url, area, image, starts_at, ends_at,
                      size_estimate, meta, ST_Y(geom::geometry) AS lat, ST_X(geom::geometry) AS lng
               FROM events WHERE id=$1""", id)
        if not r:
            raise HTTPException(404, "event not found")
    d = dict(r)
    meta = d.get("meta")
    d["meta"] = json.loads(meta) if isinstance(meta, str) else (meta or {})
    from ..routers.events import _derive_type
    d["type"] = _derive_type(d.get("title"), d.get("category"))
    return d


# ───────────────────────── dashboard summary + suggestions ─────────────────────────

@router.get("/dashboard/summary", dependencies=[need("dashboard:view")])
async def dashboard_summary():
    if not is_up():
        raise HTTPException(503, "database unavailable")
    async with pool().acquire() as conn:
        counts = await conn.fetchrow(
            """SELECT (SELECT count(*) FROM listings) AS listings,
                      (SELECT count(*) FROM campgrounds) AS campgrounds,
                      (SELECT count(*) FROM events) AS events,
                      (SELECT count(*) FROM listings WHERE last_seen > now()-interval '24 hours') AS listings_24h,
                      (SELECT count(*) FROM availability_changes WHERE detected_at > now()-interval '7 days') AS openings_7d""")
        recent_listings = await conn.fetch(
            """SELECT id, address, price, beds, baths, sqft, thumbnail_url,
                      details->>'listing_url' AS url
               FROM listings WHERE source_site='redfin'
               ORDER BY last_seen DESC LIMIT 6""")
        upcoming_events = await conn.fetch(
            """SELECT id, title, venue, area, url, image, starts_at,
                      ST_Y(geom::geometry) AS lat, ST_X(geom::geometry) AS lng
               FROM events WHERE starts_at >= now()
               ORDER BY starts_at ASC LIMIT 6""")
        # Suggestion: campgrounds near an upcoming event (PostGIS) — trip ideas.
        near_event = await conn.fetch(
            """SELECT e.title AS event, e.starts_at, c.name AS campground, c.id AS campground_id,
                      round((ST_Distance(e.geom, c.geom)/1609.0)::numeric, 1) AS miles
               FROM events e
               JOIN LATERAL (SELECT id, name, geom FROM campgrounds
                             WHERE geom IS NOT NULL AND ST_DWithin(geom, e.geom, 40000)
                             ORDER BY e.geom <-> geom LIMIT 1) c ON TRUE
               WHERE e.geom IS NOT NULL AND e.starts_at >= now()
               ORDER BY e.starts_at ASC LIMIT 5""")
        listings_by_area = await conn.fetch(
            """SELECT trim(split_part(address, ',', 2)) AS area, count(*) AS n
               FROM listings WHERE source_site='redfin' AND address IS NOT NULL
               GROUP BY 1 ORDER BY n DESC LIMIT 8""")
    return {
        "counts": dict(counts),
        "recent_listings": [dict(r) for r in recent_listings],
        "upcoming_events": [dict(r) for r in upcoming_events],
        "suggestions_camp_near_event": [dict(r) for r in near_event],
        "listings_by_area": [dict(r) for r in listings_by_area],
    }


@router.get("/dashboard/trends", dependencies=[need("dashboard:view")])
async def dashboard_trends(metric: str = Query("new", pattern="^(new|active|avg_dom|removed)$"),
                           days: int = Query(60, ge=7, le=365)):
    """Daily trend series, bucketed by the LOCAL calendar day (settings.local_tz).

    `new`/`active`/`avg_dom` use each listing's market list date: facts.list_date,
    stamped when the detail fetch captured days_on_redfin, falling back to
    first_seen − days_on_redfin for rows enriched before the stamp existed. It must
    never be CURRENT_DATE − days_on_redfin: DOM is a frozen snapshot, so that formula
    drifts every listing a day forward per day, and it put ~1.6k of them on a UTC
    'tomorrow'. `removed` counts listings flagged off-market per local day."""
    import datetime as dt
    from collections import Counter
    if not is_up():
        raise HTTPException(503, "database unavailable")
    tz = settings.local_tz
    async with pool().acquire() as conn:
        today = await conn.fetchval("SELECT (now() AT TIME ZONE $1)::date", tz)
        span = [today - dt.timedelta(days=i) for i in range(days - 1, -1, -1)]
        if metric == "removed":
            rows = await conn.fetch(
                """SELECT ((details->>'removed_at')::timestamptz AT TIME ZONE $2)::date AS d, count(*) AS n
                   FROM listings
                   WHERE source_site='redfin' AND (details->>'removed_at') ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}'
                     AND ((details->>'removed_at')::timestamptz AT TIME ZONE $2)::date >= $1
                   GROUP BY 1""", span[0], tz)
            by_day = {r["d"]: r["n"] for r in rows}
            series = [{"day": d.isoformat(), "value": int(by_day.get(d, 0))} for d in span]
        else:
            rows = await conn.fetch(
                """SELECT COALESCE((details->'facts'->>'list_date')::date,
                                   (first_seen AT TIME ZONE $1)::date
                                     - (details->'facts'->>'days_on_redfin')::int) AS list_date
                   FROM listings
                   WHERE source_site='redfin'
                     AND lower(replace(COALESCE(status,''),' ','_')) NOT IN ('off_market','sold')
                     AND (details->'facts'->>'days_on_redfin') ~ '^[0-9]+$'""", tz)
            dates = [r["list_date"] for r in rows if r["list_date"] and r["list_date"] <= today]
            if metric == "new":
                c = Counter(dates)
                series = [{"day": d.isoformat(), "value": int(c.get(d, 0))} for d in span]
            elif metric == "active":
                series = [{"day": d.isoformat(), "value": sum(1 for x in dates if x <= d)} for d in span]
            else:  # avg_dom
                series = []
                for d in span:
                    doms = [(d - x).days for x in dates if x <= d]
                    series.append({"day": d.isoformat(), "value": round(sum(doms) / len(doms), 1) if doms else 0})
    return {"metric": metric, "days": days, "series": series, "today": today.isoformat()}


@router.get("/weather")
async def weather(lat: float, lng: float, days: int = 5):
    """Open-Meteo forecast (no key). Degrades gracefully on any error."""
    from ..services import weather as wx
    try:
        return await wx.forecast(lat, lng, days)
    except Exception as exc:  # noqa: BLE001
        return {"current": None, "days": [], "error": str(exc)[:120]}


@router.get("/context", dependencies=[need_any("listings:view", "map:view", "dashboard:view", "invest:view", "route:view", "neighborhoods:view")])
async def area_context(lat: float, lng: float, address: str | None = None):
    """Flood / parks / walk / schools for a point. Each field is null when its source
    is unavailable or unkeyed — never errors."""
    from ..services import area_context as ac
    try:
        return await ac.context(lat, lng, address)
    except Exception as exc:  # noqa: BLE001
        return {"flood": None, "parks": None, "walk": None, "schools": None, "error": str(exc)[:120]}


# ───────────────────────── feature flags ─────────────────────────
_FEATURE_DEFAULTS = {"invest": True, "neighborhoods": True, "explore": True,
                     "research": True, "news": True, "ai": True}


@router.get("/features")
async def get_features():
    if not is_up():
        return _FEATURE_DEFAULTS
    async with pool().acquire() as conn:
        row = await conn.fetchrow("SELECT value FROM app_settings WHERE key='features'")
    saved = {}
    if row:
        v = row["value"]
        saved = json.loads(v) if isinstance(v, str) else (v or {})
    return {**_FEATURE_DEFAULTS, **saved}


@router.put("/features", dependencies=[need("settings:edit")])
async def put_features(body: dict):
    if not is_up():
        raise HTTPException(503, "database unavailable")
    async with pool().acquire() as conn:
        row = await conn.fetchrow("SELECT value FROM app_settings WHERE key='features'")
        cur = {}
        if row:
            v = row["value"]
            cur = json.loads(v) if isinstance(v, str) else (v or {})
        cur.update({k: bool(v) for k, v in (body or {}).items()})
        await conn.execute(
            """INSERT INTO app_settings (key, value) VALUES ('features', $1::jsonb)
               ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_at=now()""",
            json.dumps(cur))
    return {**_FEATURE_DEFAULTS, **cur}


@router.get("/demographics", dependencies=[need_any("neighborhoods:view", "listings:view", "map:view", "invest:view")])
async def demographics(lat: float, lng: float):
    from ..services import census
    try:
        return await census.demographics(lat, lng) or {"error": "no_data"}
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)[:120]}


@router.get("/assessor", dependencies=[need_any("invest:view", "listings:view", "map:view")])
async def assessor(lat: float, lng: float):
    """Parcel/assessor record at a point (best-effort, keyless where possible).
    None outside coverage; richer Ada-County fields need an `ada_arcgis_token` secret."""
    from ..services import assessor as asr
    try:
        return await asr.parcel(lat, lng) or {"error": "no_parcel"}
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)[:120]}


# ───────────────────────── Invest: transparent flip/value ranker ─────────────────────────
@router.get("/invest", dependencies=[need("invest:view")])
async def invest(area: str | None = Query(None, description="city filter, e.g. Boise"),
                 limit: int = Query(40, ge=1, le=120)):
    """Rank ACTIVE Redfin listings by an explainable Flip/Value score built only from data
    we already hold: below-area $/sqft, recorded price cuts, days-on-Redfin, and how the list
    price compares to the county assessed value (vs the area-typical price:assessed ratio).
    Each result carries the signal breakdown so the score is never a black box."""
    if not is_up():
        raise HTTPException(503, "database unavailable")
    sql = """
    WITH active AS (
      SELECT id, address, price, beds, baths, sqft, thumbnail_url,
             details->>'listing_url' AS url,
             NULLIF(trim(split_part(address, ',', 2)), '') AS area,
             COALESCE(NULLIF((details->'facts'->>'price_per_sqft'),'')::float,
                      CASE WHEN sqft > 0 THEN price::float / sqft END) AS ppsf,
             NULLIF((details->'facts'->>'days_on_redfin'),'')::int AS dom,
             NULLIF((details->'facts'->>'assessment'),'')::float AS assessment
      FROM listings
      WHERE source_site='redfin' AND COALESCE(status,'') NOT IN ('off_market','sold')
        AND price IS NOT NULL AND price > 0 AND address IS NOT NULL
        -- residential flip candidates only: drop land/commercial/multifamily that game $/sqft
        AND beds >= 1 AND sqft BETWEEN 500 AND 10000
        AND COALESCE(details->'facts'->>'property_type','') NOT ILIKE 'Vacant Land'
        AND COALESCE(details->'facts'->>'property_type','') NOT ILIKE '%Multi-Family%'
    ),
    area_stat AS (
      SELECT area,
             percentile_cont(0.5) WITHIN GROUP (ORDER BY ppsf) AS med_ppsf,
             percentile_cont(0.5) WITHIN GROUP (ORDER BY price/NULLIF(assessment,0))
               FILTER (WHERE assessment > 0) AS med_ratio,
             count(*) AS n
      FROM active WHERE ppsf IS NOT NULL GROUP BY area
    ),
    cuts AS (
      SELECT listing_id, count(*) FILTER (WHERE price < prev) AS n_cuts
      FROM (SELECT listing_id, price,
                   lag(price) OVER (PARTITION BY listing_id ORDER BY observed_at) AS prev
            FROM listing_snapshots) s
      WHERE prev IS NOT NULL GROUP BY listing_id
    )
    SELECT a.id, a.address, a.price, a.beds, a.baths, a.sqft, a.thumbnail_url, a.url,
           a.area, a.ppsf, a.dom, a.assessment,
           s.med_ppsf, s.med_ratio, s.n AS area_n, COALESCE(c.n_cuts,0) AS n_cuts
    FROM active a
    JOIN area_stat s ON s.area = a.area
    LEFT JOIN cuts c ON c.listing_id = a.id
    WHERE a.ppsf IS NOT NULL AND s.n >= 4
    """
    args: list = []
    if area:
        args.append(f"%{area}%")
        sql += " AND a.area ILIKE $1"
    async with pool().acquire() as conn:
        rows = await conn.fetch(sql, *args)

    out = []
    for r in rows:
        ppsf, med = r["ppsf"], r["med_ppsf"]
        below = max(0.0, (med - ppsf) / med) if med and med > 0 else 0.0      # 0..1 cheaper
        n_cuts = r["n_cuts"] or 0
        dom = r["dom"] or 0
        ratio = (r["price"] / r["assessment"]) if r["assessment"] else None
        med_ratio = r["med_ratio"]
        assess_edge = (max(0.0, (med_ratio - ratio) / med_ratio)
                       if ratio and med_ratio and med_ratio > 0 else 0.0)     # 0..1 low vs assessed

        s_ppsf = min(below, 0.5) / 0.5                 # cap at 50% below area
        s_cuts = min(n_cuts, 3) / 3.0
        s_dom = min(dom, 180) / 180.0
        s_assess = min(assess_edge, 0.5) / 0.5
        score = round(45 * s_ppsf + 20 * s_cuts + 15 * s_dom + 20 * s_assess)

        signals = []
        if below > 0.03:
            signals.append(f"{round(below*100)}% below area $/sqft "
                           f"(${round(ppsf)} vs ${round(med)})")
        if n_cuts:
            signals.append(f"{n_cuts} price cut{'s' if n_cuts > 1 else ''}")
        if dom >= 45:
            signals.append(f"{dom} days on Redfin")
        if assess_edge > 0.05 and r["assessment"]:
            signals.append("priced low vs assessed value")
        if not signals:
            signals.append("at-market — no value signal")

        out.append({
            "id": r["id"], "address": r["address"], "price": r["price"],
            "beds": r["beds"], "baths": float(r["baths"]) if r["baths"] is not None else None,
            "sqft": r["sqft"], "ppsf": round(ppsf) if ppsf else None,
            "area": r["area"], "area_median_ppsf": round(med) if med else None,
            "dom": dom or None, "price_cuts": n_cuts,
            "assessment": int(r["assessment"]) if r["assessment"] else None,
            "score": score, "signals": signals,
            "url": r["url"], "thumbnail_url": r["thumbnail_url"],
        })
    out.sort(key=lambda x: x["score"], reverse=True)
    return out[:limit]


# ───────────────────── Explore: cross-domain family-adventure planner ─────────────────
@router.get("/explore", dependencies=[need("explore:view")])
async def explore(lat: float = 43.61, lng: float = -116.20,
                  radius: float = Query(250, ge=10, le=600, description="drive radius, miles")):
    """Blend, within a drive radius of a point: campgrounds (availability-flagged), off-road
    routes (USFS MVUM), unique places (OSM parks/attractions), upcoming family events, and the
    weather. Every section is independently try/except → [] so one outage never breaks the page."""
    if not is_up():
        raise HTTPException(503, "database unavailable")
    import asyncio
    meters = radius * 1609.34

    async def _campgrounds():
        sql = """
          WITH avail AS (
            SELECT campground_id, count(*) AS nights FROM (
              SELECT DISTINCT ON (campground_id, site_id, night) campground_id, status
              FROM availability_snapshots
              ORDER BY campground_id, site_id, night, observed_at DESC
            ) t WHERE status='available' GROUP BY campground_id
          )
          SELECT c.id, c.name, c.provider,
                 ST_Y(c.geom::geometry) AS lat, ST_X(c.geom::geometry) AS lng,
                 round((ST_Distance(c.geom, ST_MakePoint($1,$2)::geography)/1609.0)::numeric,1) AS miles,
                 COALESCE(a.nights,0) AS available_nights
          FROM campgrounds c LEFT JOIN avail a ON a.campground_id=c.id
          WHERE c.geom IS NOT NULL
            AND ST_DWithin(c.geom, ST_MakePoint($1,$2)::geography, $3)
          ORDER BY (COALESCE(a.nights,0) > 0) DESC, c.geom <-> ST_MakePoint($1,$2)::geography
          LIMIT 14
        """
        async with pool().acquire() as conn:
            rows = await conn.fetch(sql, lng, lat, meters)
        return [dict(r) for r in rows]

    async def _events():
        sql = """
          SELECT id, title, venue, area, starts_at, category,
                 ST_Y(geom::geometry) AS lat, ST_X(geom::geometry) AS lng,
                 round((ST_Distance(geom, ST_MakePoint($1,$2)::geography)/1609.0)::numeric,1) AS miles
          FROM events
          WHERE geom IS NOT NULL AND starts_at >= now()
            AND ST_DWithin(geom, ST_MakePoint($1,$2)::geography, $3)
          ORDER BY starts_at ASC LIMIT 12
        """
        async with pool().acquire() as conn:
            rows = await conn.fetch(sql, lng, lat, meters)
        return [dict(r) for r in rows]

    async def _offroad():
        from ..services import offroad as orr
        return await orr.near(lat, lng, radius)

    async def _places():
        from ..services import area_context as ac
        return await ac.parks(lat, lng) or []

    async def _weather():
        from ..services import weather as wx
        return await wx.forecast(lat, lng, 5)

    async def _safe(coro, timeout=12):
        try:
            return await asyncio.wait_for(coro, timeout)
        except Exception:  # noqa: BLE001
            return []

    camps, evs, orr, places, wx = await asyncio.gather(
        _safe(_campgrounds()), _safe(_events()), _safe(_offroad()),
        _safe(_places()), _safe(_weather()))
    return {
        "center": {"lat": lat, "lng": lng}, "radius_mi": radius,
        "campgrounds": camps, "offroad": orr, "places": places,
        "events": evs, "weather": wx if isinstance(wx, dict) else None,
    }


# ───────────────────── Neighborhoods: where-to-live area scoring ─────────────────────
@router.get("/neighborhoods", dependencies=[need("neighborhoods:view")])
async def neighborhoods(limit: int = Query(20, ge=1, le=40)):
    """Score Treasure-Valley areas on signals that don't need a key — amenity vibrancy
    (OSM, walkable count), new-build activity, listing supply, and price tier — then fold
    in ACS family/age (if a `census` key is set) and Walk Score (if `walkscore` is set).
    Each area carries its signal breakdown so the ranking is explainable."""
    if not is_up():
        raise HTTPException(503, "database unavailable")
    sql = """
      SELECT NULLIF(trim(split_part(address, ',', 2)), '') AS area,
             count(*) AS n,
             avg(ST_Y(geom::geometry)) AS lat, avg(ST_X(geom::geometry)) AS lng,
             percentile_cont(0.5) WITHIN GROUP (ORDER BY price) AS med_price,
             percentile_cont(0.5) WITHIN GROUP (ORDER BY
               COALESCE(NULLIF((details->'facts'->>'price_per_sqft'),'')::float,
                        CASE WHEN sqft>0 THEN price::float/sqft END)) AS med_ppsf,
             count(*) FILTER (WHERE (details->'facts'->>'year_built') ~ '^[0-9]+$'
                              AND (details->'facts'->>'year_built')::int >= 2020) AS new_n,
             count(*) FILTER (WHERE (details->'facts'->>'year_built') ~ '^[0-9]+$') AS yr_n
      FROM listings
      WHERE source_site='redfin' AND COALESCE(status,'') NOT IN ('off_market','sold')
        AND address IS NOT NULL AND geom IS NOT NULL AND price IS NOT NULL
      GROUP BY 1 HAVING count(*) >= 8
      ORDER BY n DESC
    """
    async with pool().acquire() as conn:
        rows = await conn.fetch(sql)
    rows = [r for r in rows if r["area"] and r["lat"] is not None][:limit]
    if not rows:
        return []

    from ..services import census as _census
    from ..services import neighborhoods as _nb
    from ..services import secrets as _secrets
    from ..services import area_context as _ac

    pts = [(float(r["lat"]), float(r["lng"])) for r in rows]
    vibr = await _nb.vibrancy_many(pts)

    have_census = bool(await _secrets.get_secret("census"))
    have_walk = bool(await _secrets.get_secret("walkscore"))
    demo, walks = [None] * len(rows), [None] * len(rows)
    if have_census:
        import asyncio
        demo = await asyncio.gather(*(_census.demographics(la, ln) for la, ln in pts),
                                    return_exceptions=True)
    if have_walk:
        import asyncio
        walks = await asyncio.gather(*(_ac.walk(la, ln, None) for la, ln in pts),
                                     return_exceptions=True)

    max_vibr = max([v for v in vibr if v] or [1]) or 1
    out = []
    for i, r in enumerate(rows):
        v = vibr[i] if isinstance(vibr[i], int) else None
        new_pct = round(r["new_n"] / r["yr_n"] * 100) if r["yr_n"] else None
        d = demo[i] if isinstance(demo[i], dict) and "error" not in demo[i] else None
        w = walks[i] if isinstance(walks[i], dict) else None

        s_vibr = (v / max_vibr) if v else 0.0
        s_new = (new_pct / 100.0) if new_pct is not None else 0.0
        s_supply = min(r["n"], 400) / 400.0
        s_fam = ((d.get("families_with_kids_pct") or 0) / 100.0) if d else 0.0
        s_walk = ((w.get("walk") or 0) / 100.0) if w else 0.0
        # Weights: amenity vibrancy 30, walk 20 (key), family 20 (key), new-build 15, supply 15.
        # When the keyed signals are absent their weight redistributes via renorm below.
        parts = [(30, s_vibr), (15, s_new), (15, s_supply)]
        if w:
            parts.append((20, s_walk))
        if d:
            parts.append((20, s_fam))
        wsum = sum(p[0] for p in parts)
        score = round(sum(wt * val for wt, val in parts) / wsum * 100) if wsum else 0

        signals = []
        if v is not None:
            signals.append(f"{v} walkable amenities nearby")
        if new_pct is not None:
            signals.append(f"{new_pct}% new builds (2020+)")
        if w and w.get("walk") is not None:
            signals.append(f"Walk Score {w['walk']}")
        if d and d.get("families_with_kids_pct") is not None:
            signals.append(f"{d['families_with_kids_pct']}% families w/ kids")
        if d and d.get("median_age") is not None:
            signals.append(f"median age {round(d['median_age'])}")
        signals.append(f"{r['n']} active listings")

        out.append({
            "area": r["area"], "lat": round(float(r["lat"]), 5), "lng": round(float(r["lng"]), 5),
            "score": score, "signals": signals,
            "n_listings": r["n"],
            "median_price": int(r["med_price"]) if r["med_price"] else None,
            "median_ppsf": round(r["med_ppsf"]) if r["med_ppsf"] else None,
            "new_build_pct": new_pct, "vibrancy": v,
            "walk": (w.get("walk") if w else None),
            "family_pct": (d.get("families_with_kids_pct") if d else None),
            "needs_keys": {"census": not have_census, "walkscore": not have_walk},
        })
    out.sort(key=lambda x: x["score"], reverse=True)
    return out
