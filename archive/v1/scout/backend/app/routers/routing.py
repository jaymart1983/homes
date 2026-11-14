"""
/route/most-houses — given origin, destination and filters, pull matching
listings from a PostGIS corridor around the direct line, then run the optimizer
to choose and order the stops. Returns a master itinerary the app walks via the
leg-relay (Valhalla/Maps drive each leg; the app advances on arrival).
"""
from __future__ import annotations

import uuid

from fastapi import APIRouter, HTTPException

from .. import itinerary_store
from ..config import settings
from ..db import is_up, pool
from ..models import Itinerary, LatLng, MostHousesRequest, RouteStop
from ..optimization import Candidate, build_itinerary
from ..permissions import need

router = APIRouter(prefix="/route", tags=["routing"])


async def _corridor_candidates(req: MostHousesRequest) -> list[Candidate]:
    """
    Fetch matching listings within a bounding corridor of the origin->dest line.
    We over-fetch with a buffered line (ST_DWithin against the segment) and let
    the optimizer apply the precise corridor + ordering.
    """
    corridor = req.corridor_m or settings.default_corridor_m
    where = [
        "ST_DWithin(geom, ST_MakeLine(ST_MakePoint($1,$2), ST_MakePoint($3,$4))::geography, $5)"
    ]
    args: list = [
        req.origin.lng, req.origin.lat,
        req.destination.lng, req.destination.lat,
        corridor * 1.5,  # a little wider than the optimizer's corridor as a pre-filter
    ]
    f = req.filters
    if f.min_beds is not None:
        args.append(f.min_beds)
        where.append(f"beds >= ${len(args)}")
    if f.open_house_only:
        where.append("is_open_house = true")
    if f.max_price is not None:
        args.append(f.max_price)
        where.append(f"price <= ${len(args)}")

    sql = f"""
        SELECT id, ST_Y(geom::geometry) AS lat, ST_X(geom::geometry) AS lng,
               price, beds, is_open_house, address, thumbnail_url,
               details->>'listing_url' AS url
        FROM listings
        WHERE {' AND '.join(where)}
        LIMIT 2000
    """  # nosec B608 - values are parameterized ($N args); f-string only builds clause/column structure
    async with pool().acquire() as conn:
        rows = await conn.fetch(sql, *args)

    cands = []
    for r in rows:
        # Score: base 1, +1.5 for open house, +0.25 per bed over 2 (capped).
        score = 1.0
        if r["is_open_house"]:
            score += 1.5
        if r["beds"]:
            score += min(max(r["beds"] - 2, 0) * 0.25, 1.0)
        cands.append(Candidate(
            id=r["id"], lat=r["lat"], lng=r["lng"], score=score,
            meta={"address": r["address"], "price": r["price"],
                  "thumbnail_url": r["thumbnail_url"], "url": r["url"]},
        ))
    return cands


@router.post("/most-houses", dependencies=[need("route:view")], response_model=Itinerary)
async def most_houses(req: MostHousesRequest):
    if not is_up():
        raise HTTPException(503, "database unavailable")

    max_stops = req.max_stops or (
        settings.default_max_stops_relay if req.mode == "relay"
        else settings.default_max_stops_handoff
    )
    corridor = req.corridor_m or settings.default_corridor_m

    candidates = await _corridor_candidates(req)
    it = build_itinerary(
        (req.origin.lat, req.origin.lng),
        (req.destination.lat, req.destination.lng),
        candidates,
        max_stops=max_stops, corridor_m=corridor, randomness=req.randomness,
    )

    meta_by_id = {c.id: c.meta for c in candidates}
    stops = [
        RouteStop(
            id=s.id, seq=s.seq, lat=s.lat, lng=s.lng, score=s.score,
            detour_m=s.detour_m,
            address=meta_by_id.get(s.id, {}).get("address"),
            price=meta_by_id.get(s.id, {}).get("price"),
            thumbnail_url=meta_by_id.get(s.id, {}).get("thumbnail_url"),
            url=meta_by_id.get(s.id, {}).get("url"),
        )
        for s in it.stops
    ]
    # Other listings inside the corridor that weren't auto-selected — the UI shows
    # these as toggleable so the user can add/remove stops.
    selected_ids = {s.id for s in it.stops}
    candidates = [
        RouteStop(
            id=c.id, seq=0, lat=c.lat, lng=c.lng, score=c.score, detour_m=0.0,
            address=meta_by_id.get(c.id, {}).get("address"),
            price=meta_by_id.get(c.id, {}).get("price"),
            thumbnail_url=meta_by_id.get(c.id, {}).get("thumbnail_url"),
            url=meta_by_id.get(c.id, {}).get("url"), selected=False,
        )
        for c in it.considered_pool if c.id not in selected_ids
    ][:80]

    itinerary_id = uuid.uuid4().hex[:12]
    out = Itinerary(
        itinerary_id=itinerary_id,
        origin=req.origin, destination=req.destination, stops=stops,
        candidates=candidates,
        direct_m=it.direct_m, total_added_m=it.total_added_m,
        considered=it.considered, mode=req.mode,
    )
    async with pool().acquire() as conn:
        await itinerary_store.save(conn, out)
    return out
