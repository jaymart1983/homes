"""
Campground monitoring API (recreation.gov; Idaho IDPR later).

  GET  /campgrounds/search?q=          discover facilities on recreation.gov
  POST /campgrounds/import             add a campground + (optional) watch
  GET  /campgrounds                    list tracked campgrounds (+ watches)
  POST /campgrounds/{id}/watch         set/replace a date-range watch
  POST /campgrounds/poll               poll all watches now (snapshot+diff+notify)
  GET  /campgrounds/{id}/availability  latest availability snapshot for the range
  GET  /campgrounds/changes            recent unavailable->available transitions
"""
from __future__ import annotations

import datetime as dt
import json

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from ..db import is_up, pool
from ..permissions import need, need_any
from ..services import recreation

router = APIRouter(prefix="/campgrounds", tags=["campgrounds"])


def _require_db():
    if not is_up():
        raise HTTPException(503, "database unavailable")


@router.get("/search", dependencies=[need_any("camp:view", "map:view", "dashboard:view", "explore:view", "events:view")])
async def search(q: str = Query(..., min_length=2), limit: int = Query(10, ge=1, le=25)):
    facs = await recreation.search(q, limit=limit)
    return [f.__dict__ for f in facs]


class ImportBody(BaseModel):
    campground_id: str
    name: str | None = None
    lat: float | None = None
    lng: float | None = None
    start_date: dt.date | None = None
    end_date: dt.date | None = None


@router.post("/import", dependencies=[need("camp:manage")])
async def import_campground(body: ImportBody):
    _require_db()
    name, lat, lng, img = body.name, body.lat, body.lng, None
    if not (name and lat and lng):
        # enrich from recreation.gov search by id
        facs = await recreation.search(body.name or body.campground_id, limit=10)
        match = next((f for f in facs if f.id == body.campground_id), facs[0] if facs else None)
        if match:
            name = name or match.name
            lat = lat if lat is not None else match.lat
            lng = lng if lng is not None else match.lng
            img = match.preview_image_url

    async with pool().acquire() as conn:
        await conn.execute(
            """INSERT INTO campgrounds (id, provider, name, geom, meta)
               VALUES ($1,$2,$3,
                       CASE WHEN $4::float8 IS NULL THEN NULL
                            ELSE ST_MakePoint($5,$4)::geography END,
                       $6::jsonb)
               ON CONFLICT (id) DO UPDATE SET name=COALESCE(EXCLUDED.name, campgrounds.name),
                 geom=COALESCE(EXCLUDED.geom, campgrounds.geom)""",
            body.campground_id, recreation.PROVIDER, name, lat, lng,
            '{"preview_image_url": %s}' % (f'"{img}"' if img else "null"),
        )
        watch = None
        if body.start_date and body.end_date:
            await conn.execute(
                """INSERT INTO campground_watches (campground_id, label, start_date, end_date)
                   VALUES ($1,$2,$3,$4)
                   ON CONFLICT (campground_id, start_date, end_date)
                   DO UPDATE SET enabled=TRUE, label=EXCLUDED.label""",
                body.campground_id, name, body.start_date, body.end_date)
            watch = {"start_date": str(body.start_date), "end_date": str(body.end_date)}
    return {"campground_id": body.campground_id, "name": name, "watch": watch}


class WatchBody(BaseModel):
    start_date: dt.date
    end_date: dt.date
    enabled: bool = True


@router.post("/{campground_id}/watch", dependencies=[need("camp:watch")])
async def set_watch(campground_id: str, body: WatchBody):
    _require_db()
    if body.end_date < body.start_date:
        raise HTTPException(400, "end_date before start_date")
    async with pool().acquire() as conn:
        await conn.execute(
            """INSERT INTO campground_watches (campground_id, start_date, end_date, enabled)
               VALUES ($1,$2,$3,$4)
               ON CONFLICT (campground_id, start_date, end_date)
               DO UPDATE SET enabled=EXCLUDED.enabled""",
            campground_id, body.start_date, body.end_date, body.enabled)
    return {"ok": True}


def _display_name(name: str, meta: dict) -> str:
    """A useful label. OSM site codes like '1013-001' have no name, so fall back to
    the Forest/Park (operator) with the code/node noted."""
    n = (name or "").strip()
    op = (meta.get("operator") if isinstance(meta, dict) else "") or ""
    if n and any(c.isalpha() for c in n) and n.lower() != "campground (unnamed)":
        return n
    base = op or "Campground"
    return f"{base} (site {n})" if n else f"{base} (node)"


def _campground_city_state(meta: dict) -> tuple[str | None, str | None]:
    if not isinstance(meta, dict):
        return None, None
    city = meta.get("city") or meta.get("addr:city")
    state = meta.get("state") or meta.get("addr:state")
    return city, state


# Which providers have an actual online reservation system (worth a "Reserve" link).
def _campground_source(cid: str, provider: str, meta: dict) -> tuple[str | None, str, bool]:
    """Return (url, label, is_reservation)."""
    if provider == "recreation_gov":
        return f"https://www.recreation.gov/camping/campgrounds/{cid}", "Reserve ↗", True
    if provider == "idaho":
        return (meta.get("website") if isinstance(meta, dict) else None) or \
            "https://www.idahostateparks.reserveamerica.com/", "Reserve ↗", True
    website = meta.get("website") if isinstance(meta, dict) else None
    if website:
        return website, "Website ↗", False
    if cid.startswith("osm:"):
        return "https://www.openstreetmap.org/" + cid[4:], "OpenStreetMap", False
    return None, "—", False


def _derive_type(provider: str, name: str, meta: dict) -> str:
    if provider == "recreation_gov":
        return "Federal"
    if provider == "idaho":
        return "State"
    hay = f"{name or ''} {meta.get('operator','') if isinstance(meta, dict) else ''}".lower()
    access = (meta.get("access") if isinstance(meta, dict) else "") or ""
    if "national forest" in hay or "blm" in hay or "national" in hay:
        return "Federal"
    if "state park" in hay or "idpr" in hay:
        return "State"
    if "city" in hay or "county" in hay or "municipal" in hay:
        return "Local"
    if access == "private" or any(k in hay for k in ("koa", " rv", "resort", "private", "campground")):
        return "Private"
    return "Other"


@router.get("", dependencies=[need_any("camp:view", "map:view", "dashboard:view", "explore:view", "events:view")])
async def list_campgrounds(q: str | None = None, type: str | None = None,
                           state: str | None = None, available: bool = False,
                           reservable: bool = False,
                           start_date: dt.date | None = None, end_date: dt.date | None = None,
                           limit: int = Query(500, ge=1, le=5000)):
    _require_db()
    where, args = [], []
    def add(cond, val):
        args.append(val); where.append(cond.format(n=len(args)))
    if q:
        add("c.name ILIKE ${n}", f"%{q}%")
    if reservable:   # only campgrounds with an online reservation system
        where.append("c.provider IN ('recreation_gov','idaho')")
    if state:
        add("(c.name ILIKE ${n} OR c.meta->>'state' ILIKE ${n} OR c.meta->>'addr:state' ILIKE ${n})", f"%{state}%")
    if available:
        sub = "EXISTS (SELECT 1 FROM availability_snapshots s WHERE s.campground_id=c.id AND s.status='available'"
        if start_date:
            args.append(start_date); sub += f" AND s.night >= ${len(args)}"
        if end_date:
            args.append(end_date); sub += f" AND s.night <= ${len(args)}"
        where.append(sub + ")")
    sql = """SELECT c.id, c.name, c.provider, c.meta,
                    ST_Y(c.geom::geometry) AS lat, ST_X(c.geom::geometry) AS lng,
                    COALESCE(json_agg(json_build_object(
                        'start_date', w.start_date, 'end_date', w.end_date,
                        'enabled', w.enabled)) FILTER (WHERE w.id IS NOT NULL), '[]') AS watches
             FROM campgrounds c
             LEFT JOIN campground_watches w ON w.campground_id = c.id"""
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " GROUP BY c.id ORDER BY c.name LIMIT " + str(limit)
    async with pool().acquire() as conn:
        rows = await conn.fetch(sql, *args)
    out = []
    for r in rows:
        d = dict(r)
        meta = d.get("meta")
        meta = json.loads(meta) if isinstance(meta, str) else (meta or {})
        d["type"] = _derive_type(d["provider"], d["name"], meta)
        d["display_name"] = _display_name(d["name"], meta)
        d["city"], d["state"] = _campground_city_state(meta)
        url, label, is_res = _campground_source(d["id"], d["provider"], meta)
        d["source_url"], d["source_label"], d["is_reservation"] = url, label, is_res
        d["image"] = meta.get("preview_image_url")
        if isinstance(d.get("watches"), str):   # asyncpg returns json_agg as text
            try:
                d["watches"] = json.loads(d["watches"])
            except ValueError:
                d["watches"] = []
        if type and d["type"] != type:
            continue
        out.append(d)
    return out


@router.post("/poll", dependencies=[need("camp:watch")])
async def poll(notify: bool = Query(True)):
    _require_db()
    async with pool().acquire() as conn:
        return await recreation.run_poll(conn, notify=notify)


@router.get("/changes", dependencies=[need_any("camp:view", "map:view", "dashboard:view", "explore:view", "events:view")])
async def changes(limit: int = Query(50, ge=1, le=500)):
    _require_db()
    async with pool().acquire() as conn:
        rows = await conn.fetch(
            """SELECT ch.campground_id, c.name, ch.site_id, ch.night,
                      ch.from_status, ch.to_status, ch.detected_at
               FROM availability_changes ch
               LEFT JOIN campgrounds c ON c.id = ch.campground_id
               ORDER BY ch.detected_at DESC LIMIT $1""", limit)
    return [dict(r) for r in rows]


@router.get("/{campground_id}/availability/live", dependencies=[need_any("camp:view", "map:view", "dashboard:view", "explore:view", "events:view")])
async def availability_live(campground_id: str, start: dt.date, end: dt.date):
    """Live availability pulled from the reservation site (recreation.gov only)."""
    _require_db()
    if (end - start).days > 60:
        raise HTTPException(400, "range too wide (max 60 days)")
    async with pool().acquire() as conn:
        prov = await conn.fetchval("SELECT provider FROM campgrounds WHERE id=$1", campground_id)
    if prov != recreation.PROVIDER:
        raise HTTPException(400, "no live reservation API for this campground")
    return await recreation.live_availability(campground_id, start, end)


@router.get("/{campground_id}/availability", dependencies=[need_any("camp:view", "map:view", "dashboard:view", "explore:view", "events:view")])
async def availability(campground_id: str,
                       only_available: bool = Query(False)):
    """Latest snapshot status per (site, night) for a campground."""
    _require_db()
    async with pool().acquire() as conn:
        rows = await conn.fetch(
            """SELECT DISTINCT ON (site_id, night) site_id, night, status, observed_at
               FROM availability_snapshots
               WHERE campground_id=$1
               ORDER BY site_id, night, observed_at DESC""", campground_id)
    out = [dict(r) for r in rows]
    if only_available:
        out = [r for r in out if r["status"] == "available"]
    return out
