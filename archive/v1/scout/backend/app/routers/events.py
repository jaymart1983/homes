"""
Events API. Add a city/state to start pulling events (optionally for a limited
time range), browse them, join to nearby campgrounds, and accept AI-extension-fed
event-site URLs. Scraping runs via the server-side scheduler (events jobs).
"""
from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from .. import scheduler
from ..db import is_up, pool
from ..permissions import need, need_any

router = APIRouter(prefix="/events", tags=["events"])


def _db():
    if not is_up():
        raise HTTPException(503, "database unavailable")


# Keyword buckets used both to FILTER by type and to DERIVE a type for display.
TYPE_KEYWORDS = {
    "Music": ["music", "concert", "band", " dj", "live", "tour", "symphony", "jazz", "blues", "orchestra"],
    "Arts/Crafts": ["art", "craft", "gallery", "paint", "exhibit", "maker", "pottery", "theatre", "theater"],
    "Sporting": ["game", "race", " run", "rodeo", "tournament", "sport", " vs ", "marathon", "golf", "ride", "ski"],
    "Food/Drink": ["food", "beer", "wine", "brew", "taste", "dinner", "culinary", "farmers"],
    "Family": ["family", "kids", "child", "all ages", "zoo", "story time", "pumpkin"],
    "Festival/Market": ["festival", "market", "fair", "expo", "celebration"],
}
FAMILY_KEYWORDS = ["family", "kids", "child", "all ages", "zoo", "story time"]


def _derive_type(title: str | None, category: str | None) -> str:
    hay = f"{title or ''} {category or ''}".lower()
    for t, kws in TYPE_KEYWORDS.items():
        if any(k in hay for k in kws):
            return t
    return "Other"


@router.get("", dependencies=[need_any("events:view", "map:view", "dashboard:view", "explore:view")])
async def list_events(limit: int = Query(200, ge=1, le=1000),
                      q: str | None = None, city: str | None = None,
                      state: str | None = None, type: str | None = None,
                      family_friendly: bool = False, upcoming: bool = True,
                      date_from: dt.date | None = None, date_to: dt.date | None = None):
    _db()
    where = []
    args: list = []
    def add(cond, val):
        args.append(val); where.append(cond.format(n=len(args)))
    if date_from:
        add("starts_at >= ${n}", date_from)
    if date_to:
        add("starts_at <= ${n}", date_to)
    elif upcoming:
        where.append("(starts_at IS NULL OR starts_at >= now() - interval '1 day')")
    if q:
        add("(title ILIKE ${n} OR venue ILIKE ${n})", f"%{q}%")
    if city:
        add("(area ILIKE ${n} OR venue ILIKE ${n})", f"%{city}%")
    if state:
        add("area ILIKE ${n}", f"%{state}%")
    if type and type in TYPE_KEYWORDS:
        kws = TYPE_KEYWORDS[type]
        ors = []
        for kw in kws:
            args.append(f"%{kw.strip()}%")
            ors.append(f"(title ILIKE ${len(args)} OR category ILIKE ${len(args)})")
        where.append("(" + " OR ".join(ors) + ")")
    if family_friendly:
        ors = []
        for kw in FAMILY_KEYWORDS:
            args.append(f"%{kw}%")
            ors.append(f"title ILIKE ${len(args)}")
        where.append("(" + " OR ".join(ors) + ")")
    sql = """SELECT id, title, category, venue, url, area, image, starts_at, ends_at,
                    ST_Y(geom::geometry) AS lat, ST_X(geom::geometry) AS lng
             FROM events"""
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY starts_at NULLS LAST LIMIT " + str(limit)
    async with pool().acquire() as conn:
        rows = await conn.fetch(sql, *args)
    out = []
    for r in rows:
        d = dict(r)
        d["type"] = _derive_type(d.get("title"), d.get("category"))
        out.append(d)
    return out


class WatchBody(BaseModel):
    location: str
    refresh_hours: int = 24
    months: int | None = None     # None = indefinite; else expire after N months


@router.post("/watch", dependencies=[need("events:manage")])
async def watch(body: WatchBody):
    """Start (or refresh) pulling events for an area; recurs until it expires."""
    _db()
    expires = None
    if body.months:
        expires = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=30 * body.months)
    async with pool().acquire() as conn:
        await conn.execute(
            """INSERT INTO event_watches (location, refresh_seconds, expires_at)
               VALUES ($1,$2,$3)""",
            body.location, body.refresh_hours * 3600, expires)
        # immediate first pull + recurring
        await scheduler.enqueue(conn, "events", location=body.location, priority=80,
                                recur_seconds=body.refresh_hours * 3600, expires_at=expires)
    return {"watching": body.location, "refresh_hours": body.refresh_hours,
            "expires_at": expires.isoformat() if expires else None}


class SourcesBody(BaseModel):
    location: str
    urls: list[str]               # AI browser extension supplies discovered event pages


@router.post("/sources", dependencies=[need("events:manage")])
async def sources(body: SourcesBody):
    """AI-extension hook: scrape specific event-page URLs (generic JSON-LD)."""
    _db()
    async with pool().acquire() as conn:
        await scheduler.enqueue(conn, "events", location=body.location,
                                params={"urls": body.urls}, priority=70)
    return {"queued": len(body.urls), "location": body.location}


@router.post("/refresh", dependencies=[need("events:manage")])
async def refresh(location: str = "Boise, ID"):
    _db()
    async with pool().acquire() as conn:
        await scheduler.enqueue(conn, "events", location=location, priority=70)
    return {"queued": location}


@router.get("/near-campgrounds", dependencies=[need_any("events:view", "map:view", "dashboard:view", "explore:view")])
async def near_campgrounds(radius_m: float = Query(40000, ge=100, le=200000),
                           limit: int = Query(100, ge=1, le=500)):
    """Events with a campground within radius_m (PostGIS join) — trip suggestions."""
    _db()
    async with pool().acquire() as conn:
        rows = await conn.fetch(
            """SELECT e.id, e.title, e.starts_at, e.venue,
                      ST_Y(e.geom::geometry) AS lat, ST_X(e.geom::geometry) AS lng,
                      c.name AS campground, ST_Distance(e.geom, c.geom) AS dist_m
               FROM events e
               JOIN LATERAL (
                   SELECT name, geom FROM campgrounds
                   WHERE geom IS NOT NULL AND ST_DWithin(geom, e.geom, $1)
                   ORDER BY e.geom <-> geom LIMIT 1
               ) c ON TRUE
               WHERE e.geom IS NOT NULL
                 AND (e.starts_at IS NULL OR e.starts_at >= now())
               ORDER BY e.starts_at NULLS LAST LIMIT $2""", radius_m, limit)
    return [dict(r) for r in rows]
