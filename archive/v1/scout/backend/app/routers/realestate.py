"""
Real-estate ingestion control.

  POST /realestate/pull   pull listings for an area (city/zip) from the RapidAPI
                          provider, upsert + snapshot, notify on new ones
  GET  /realestate/pulls  history of area pulls (rate-limit awareness)
  GET  /realestate/config provider + whether a key is configured (no secret leak)

The on-demand model: pull the area around an upcoming route, or pre-download an
area before you head there. Each pull is ~1 request/page on the free tier.
"""
from __future__ import annotations

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ..config import settings
from ..db import is_up, pool
from ..permissions import need
from ..services import realestate
from ..services.ntfy import push as ntfy_push

router = APIRouter(prefix="/realestate", tags=["realestate"])


class ScrapeBody(BaseModel):
    site: str = "redfin"          # redfin (no captcha) | zillow (relay)
    location: str = "Boise, ID"
    max_pages: int = 1


@router.post("/scrape", dependencies=[need("queue:run")])
async def scrape(body: ScrapeBody):
    """Proxy a scrape to the scraper service (which ingests results here)."""
    try:
        async with httpx.AsyncClient(timeout=360.0) as c:
            r = await c.post(f"{settings.scraper_base_url}/scrape", json=body.model_dump())
            r.raise_for_status()
            return r.json()
    except httpx.HTTPStatusError as exc:
        raise HTTPException(exc.response.status_code, exc.response.text[:300])
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"scraper unreachable: {exc}")


@router.get("/captcha", dependencies=[need("queue:run")])
async def captcha_status():
    try:
        async with httpx.AsyncClient(timeout=5.0) as c:
            return (await c.get(f"{settings.scraper_base_url}/captcha")).json()
    except Exception:  # noqa: BLE001
        return {"pending": False, "novnc_url": None, "reachable": False}


class ScrapedListing(BaseModel):
    id: str
    source_site: str = "redfin"
    address: str | None = None
    lat: float | None = None
    lng: float | None = None
    price: int | None = None
    beds: int | None = None
    baths: float | None = None
    sqft: int | None = None
    status: str | None = None
    thumbnail_url: str | None = None
    url: str | None = None
    agent: str | None = None


class IngestBody(BaseModel):
    listings: list[ScrapedListing]
    location: str | None = None


@router.post("/ingest", dependencies=[need("queue:run")])
async def ingest(body: IngestBody):
    """Receive normalized listings from the scraper service; upsert + snapshot."""
    if not is_up():
        raise HTTPException(503, "database unavailable")
    new = 0
    seen_ids = []
    async with pool().acquire() as conn:
        for s in body.listings:
            rec = realestate.ListingRecord(
                id=s.id, source_site=s.source_site, address=s.address,
                lat=s.lat, lng=s.lng, price=s.price, beds=s.beds, baths=s.baths,
                sqft=s.sqft, status=s.status, thumbnail_url=s.thumbnail_url,
                url=s.url, raw={"agent": s.agent} if s.agent else {},
            )
            ok = await rec_upsert(conn, rec, s.agent, body.location)
            if ok is not None:
                seen_ids.append(s.id)
            if ok:
                new += 1
        # Off-market reconciliation: an active listing tagged to this area that the
        # (complete) pull didn't return is a "miss"; flip to off_market after 2
        # consecutive misses (a single partial/blocked pull won't bury it). Pure DB,
        # no extra Redfin calls. Skip if the pull came back empty (likely a block).
        flipped = 0
        if body.location and seen_ids:
            flipped = await _reconcile_area(conn, body.location, seen_ids)
    if new and body.location:
        from urllib.parse import quote
        from ..notifications import notify
        await notify("listing", "New listings",
                     f"{new} new listing(s) in {body.location}",
                     data={"location": body.location, "count": new,
                           "link": f"tab=listings&q={quote(body.location)}"})
    return {"received": len(body.listings), "new": new, "off_market": flipped}


async def _reconcile_area(conn, location: str, seen_ids: list[str]) -> int:
    """Bump miss-count on active listings of this area not seen in this pull; flip to
    off_market at 2 misses. Returns how many were newly flipped."""
    rows = await conn.fetch(
        """UPDATE listings SET
             details = jsonb_set(COALESCE(details,'{}'::jsonb), '{miss}',
                       to_jsonb(COALESCE((details->>'miss')::int, 0) + 1))
                       || CASE WHEN COALESCE((details->>'miss')::int, 0) + 1 >= 2
                               THEN jsonb_build_object('removed_at', now()::text)
                               ELSE '{}'::jsonb END,
             status = CASE WHEN COALESCE((details->>'miss')::int, 0) + 1 >= 2
                           THEN 'off_market' ELSE status END
           WHERE details->>'pull_area' = $1
             AND NOT (id = ANY($2::text[]))
             AND COALESCE(status,'') NOT IN ('off_market','sold')
           RETURNING (COALESCE((details->>'miss')::int,0) >= 2) AS flipped""",
        location, seen_ids)
    return sum(1 for r in rows if r["flipped"])


async def rec_upsert(conn, rec, agent: str | None, location: str | None = None):
    """Upsert listing core fields. MERGES details (preserves backfilled facts) and
    only fills thumbnail when we have one (re-scrapes carry no photo). Tags the
    pull_area + resets the off-market miss counter. Returns True=new, False=updated,
    None=skipped (no coords)."""
    import json
    if (rec.lat is None or rec.lng is None) and rec.address:
        from ..geocode import geocode
        coords = await geocode(rec.address)
        if coords:
            rec.lat, rec.lng = coords
    if rec.lat is None or rec.lng is None:
        return None
    existed = await conn.fetchval("SELECT 1 FROM listings WHERE id=$1", rec.id)
    await conn.execute(
        """INSERT INTO listings
             (id, source_site, address, geom, price, beds, baths, sqft, status,
              is_open_house, thumbnail_url, details, last_seen)
           VALUES ($1,$2,$3, ST_MakePoint($4,$5)::geography, $6,$7,$8,$9,$10,$11,$12,$13::jsonb, now())
           ON CONFLICT (id) DO UPDATE SET
             address=EXCLUDED.address, geom=EXCLUDED.geom, price=EXCLUDED.price,
             beds=EXCLUDED.beds, baths=EXCLUDED.baths, sqft=EXCLUDED.sqft,
             status=EXCLUDED.status,
             thumbnail_url=COALESCE(EXCLUDED.thumbnail_url, listings.thumbnail_url),
             details=COALESCE(listings.details,'{}'::jsonb) || EXCLUDED.details,
             last_seen=now()""",
        rec.id, rec.source_site, rec.address, rec.lng, rec.lat, rec.price,
        rec.beds, rec.baths, rec.sqft, rec.status, rec.is_open_house,
        rec.thumbnail_url,
        json.dumps({"listing_url": rec.url, "agent": agent, "pull_area": location, "miss": 0}))
    await conn.execute(
        "INSERT INTO listing_snapshots (listing_id, price, status) VALUES ($1,$2,$3)",
        rec.id, rec.price, rec.status)
    return not existed


class PullBody(BaseModel):
    location: str                 # "Boise, ID" or a ZIP
    min_beds: int | None = None
    max_price: int | None = None
    max_pages: int = 1            # each page ≈ 40 listings; keep small for free tier


@router.post("/pull", dependencies=[need("queue:run")])
async def pull(body: PullBody):
    if not is_up():
        raise HTTPException(503, "database unavailable")
    try:
        async with pool().acquire() as conn:
            return await realestate.pull_area(
                conn, body.location,
                {"min_beds": body.min_beds, "max_price": body.max_price},
                max_pages=max(1, min(body.max_pages, 5)))
    except realestate.ProviderError as exc:
        raise HTTPException(502, str(exc))


@router.get("/pulls", dependencies=[need("queue:view")])
async def pulls(limit: int = 25):
    if not is_up():
        raise HTTPException(503, "database unavailable")
    async with pool().acquire() as conn:
        rows = await conn.fetch(
            """SELECT source_site, label, listings, pulled_at
               FROM listing_area_pulls ORDER BY pulled_at DESC LIMIT $1""", limit)
    return [dict(r) for r in rows]


@router.get("/config", dependencies=[need("queue:view")])
async def config():
    provs = [p.strip() for p in settings.realestate_providers.split(",") if p.strip()]
    return {
        "providers": provs,
        "available": list(realestate.REGISTRY.keys()),
        "key_configured": bool(settings.rapidapi_key),
    }
