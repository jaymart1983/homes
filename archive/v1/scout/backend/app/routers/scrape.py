"""
Scrape-queue management + the priority photo-enrichment hooks.

The server-side scheduler drains the queue gently. These endpoints let the UI add
regions, watch progress, and request high-priority photo fetches for a route or
the area around your current GPS position (the rest of the photos backfill slowly).
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import itinerary_store, scheduler
from ..db import is_up, pool
from ..permissions import need, need_any

router = APIRouter(prefix="/scrape", tags=["scrape"])


def _db():
    if not is_up():
        raise HTTPException(503, "database unavailable")


@router.get("/queue", dependencies=[need("queue:view")])
async def queue(limit: int = 200):
    _db()
    async with pool().acquire() as conn:
        rows = await conn.fetch(
            """SELECT id, kind, location, priority, status, attempts, last_error,
                      result, not_before, recur_seconds, expires_at, updated_at
               FROM scrape_queue ORDER BY
                 CASE status WHEN 'running' THEN 0 WHEN 'queued' THEN 1 ELSE 2 END,
                 priority, updated_at DESC LIMIT $1""", limit)
        summary = await conn.fetch(
            "SELECT status, count(*) FROM scrape_queue GROUP BY status")
    return {"summary": {r["status"]: r["count"] for r in summary},
            "jobs": [dict(r) for r in rows]}


class EnqueueBody(BaseModel):
    kind: str                      # realestate | events | campgrounds_osm | campgrounds_rec | photo_enrich
    location: str | None = None
    params: dict = {}
    priority: int = 100
    recur_seconds: int | None = None


@router.post("/enqueue", dependencies=[need("queue:run")])
async def enqueue(body: EnqueueBody):
    _db()
    if body.kind not in scheduler.HANDLERS:
        raise HTTPException(400, f"unknown kind; valid: {list(scheduler.HANDLERS)}")
    async with pool().acquire() as conn:
        await scheduler.enqueue(conn, body.kind, location=body.location,
                                params=body.params, priority=body.priority,
                                recur_seconds=body.recur_seconds)
    return {"queued": body.kind, "location": body.location}


@router.post("/photos/route/{itinerary_id}", dependencies=[need("route:view")])
async def photos_for_route(itinerary_id: str):
    """High-priority: fetch photos for the houses on a planned route, now."""
    _db()
    async with pool().acquire() as conn:
        it = await itinerary_store.get(conn, itinerary_id)
        if it is None:
            raise HTTPException(404, "unknown itinerary")
        ids = [s.id for s in it.stops]
        await scheduler.enqueue(conn, "photo_enrich", params={"ids": ids}, priority=1)
    return {"queued_photos_for": len(ids)}


class NearBody(BaseModel):
    lat: float
    lng: float
    radius_m: float = 3000


@router.post("/photos/listing", dependencies=[need_any("listings:view", "map:view", "dashboard:view", "invest:view", "route:view", "neighborhoods:view")])
async def photo_for_listing(id: str):
    """Fetch ONE listing's photo right now (synchronous) — used when you open a
    listing whose thumbnail hasn't been backfilled yet. Returns the photo URL."""
    _db()
    async with pool().acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, thumbnail_url, details->>'listing_url' AS url FROM listings WHERE id=$1", id)
        if not row:
            raise HTTPException(404, "unknown listing")
        if row["thumbnail_url"]:
            return {"photo": row["thumbnail_url"], "cached": True}
        if not row["url"]:
            raise HTTPException(422, "listing has no source URL to fetch from")
        try:
            res = await scheduler._scraper_post(
                "/enrich_photos", {"listings": [{"id": row["id"], "url": row["url"]}]}, timeout=60.0)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(502, f"scraper unreachable: {exc}")
        photo = (res.get("photos") or {}).get(row["id"])
        if photo:
            await conn.execute(
                "UPDATE listings SET thumbnail_url=$2, photo_state='done' WHERE id=$1", row["id"], photo)
            return {"photo": photo}
        if row["id"] in (res.get("no_photo") or []):
            await conn.execute(
                "UPDATE listings SET photo_state='skip' WHERE id=$1 AND photo_state='pending'", row["id"])
            return {"photo": None, "reason": "no_photo"}
        return {"photo": None, "reason": "blocked"}


@router.post("/listing/detail", dependencies=[need_any("listings:view", "map:view", "dashboard:view", "invest:view", "route:view", "neighborhoods:view")])
async def listing_detail_now(id: str):
    """Fetch ONE listing's facts (year built, lot, HOA, days-on-Redfin, tax,
    assessment) + photo right now — used when you open a listing. Caches into
    details so reopening is instant."""
    _db()
    import json
    async with pool().acquire() as conn:
        row = await conn.fetchrow(
            """SELECT id, thumbnail_url, details->>'listing_url' AS url,
                      details->'facts' AS facts, details->>'facts_state' AS facts_state
               FROM listings WHERE id=$1""", id)
        if not row:
            raise HTTPException(404, "unknown listing")
        if row["facts_state"]:                       # already enriched
            f = row["facts"]
            f = json.loads(f) if isinstance(f, str) else (f or {})
            return {"facts": f, "photo": row["thumbnail_url"], "cached": True}
        if not row["url"]:
            raise HTTPException(422, "listing has no source URL to fetch from")
        try:
            res = await scheduler._scraper_post(
                "/enrich_details", {"listings": [{"id": row["id"], "url": row["url"]}]}, timeout=80.0)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(502, f"scraper unreachable: {exc}")
        d = (res.get("details") or {}).get(row["id"])
        if d is None:
            return {"facts": {}, "photo": row["thumbnail_url"], "reason": "blocked"}
        facts = d.get("facts") or {}
        state = "nodata" if (not facts and row["id"] in (res.get("no_data") or [])) else "done"
        await scheduler._store_detail(conn, row["id"], facts, d.get("photo"), state)
        return {"facts": facts, "photo": d.get("photo") or row["thumbnail_url"]}


@router.post("/photos/near", dependencies=[need_any("listings:view", "map:view", "dashboard:view", "invest:view", "route:view", "neighborhoods:view")])
async def photos_near(body: NearBody):
    """High-priority: fetch photos for listings near your GPS position, now."""
    _db()
    d = body.radius_m / 111000.0  # rough deg
    bbox = [body.lat - d, body.lng - d, body.lat + d, body.lng + d]
    async with pool().acquire() as conn:
        await scheduler.enqueue(conn, "photo_enrich",
                                params={"bbox": bbox, "limit": 15}, priority=2)
    return {"queued": "near", "bbox": bbox}


@router.post("/approve/{job_id}", dependencies=[need("queue:run")])
async def approve_job(job_id: int):
    """Approve a CAPTCHA-gated job (needs_approval → queued, top priority). The scrape
    then starts and pauses for the human to solve the CAPTCHA via the noVNC surface."""
    import json
    _db()
    async with pool().acquire() as conn:
        row = await conn.fetchrow("SELECT params FROM scrape_queue WHERE id=$1", job_id)
        if not row:
            raise HTTPException(404, "unknown job")
        p = row["params"] if isinstance(row["params"], dict) else json.loads(row["params"] or "{}")
        p["approved"] = True
        await conn.execute(
            """UPDATE scrape_queue SET status='queued', priority=1, params=$2::jsonb,
               not_before=now(), updated_at=now() WHERE id=$1""", job_id, json.dumps(p))
    return {"approved": job_id, "status": "queued"}
