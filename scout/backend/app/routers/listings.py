"""
/listings/near — nearest matching listings to a point, for the map+list UI
(phone split-screen and the optional Android Auto POI surface).

Uses PostGIS: `geom` is a geography(Point,4326) column, so ST_Distance returns
meters and the `<->` KNN operator gives an index-assisted nearest-first sort.
"""
from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, HTTPException, Query

from ..db import is_up, pool
from ..models import ListingNear
from ..permissions import need_any

router = APIRouter(prefix="/listings", tags=["listings"])


@router.get("/search", dependencies=[need_any("listings:view", "map:view", "dashboard:view", "invest:view", "route:view", "neighborhoods:view")], response_model=list[ListingNear])
async def listings_search(
    q: str | None = Query(None, description="free text on address"),
    min_beds: int | None = None, min_baths: float | None = None,
    min_sqft: int | None = None, max_sqft: int | None = None,
    min_price: int | None = None, max_price: int | None = None,
    listed_after: dt.date | None = None,
    lat: float | None = None, lng: float | None = None,
    radius_mi: float | None = Query(None, description="distance from lat/lng in miles"),
    south: float | None = None, west: float | None = None,
    north: float | None = None, east: float | None = None,
    sort: str = Query("recent", pattern="^(recent|distance|price)$"),
    include_inactive: bool = False,
    source: str | None = Query(None, description="restrict to one source_site (redfin|zillow); all by default"),
    limit: int = Query(60, ge=1, le=3000),
):
    if not is_up():
        raise HTTPException(503, "database unavailable")
    where = []
    args: list = []
    def add(cond, val):
        args.append(val); where.append(cond.format(n=len(args)))
    if source:                                     # optional: restrict to one source
        add("source_site = ${n}", source)
    if not include_inactive:
        # Hide off-market/sold. Sources disagree on casing/spacing ("Off Market" vs
        # "off_market"), so normalise before comparing.
        where.append("lower(replace(COALESCE(status,''),' ','_')) NOT IN ('off_market','sold')")
    if q:
        add("address ILIKE ${n}", f"%{q}%")
    if min_beds is not None: add("beds >= ${n}", min_beds)
    if min_baths is not None: add("baths >= ${n}", min_baths)
    if min_sqft is not None: add("sqft >= ${n}", min_sqft)
    if max_sqft is not None: add("sqft <= ${n}", max_sqft)
    if min_price is not None: add("price >= ${n}", min_price)
    if max_price is not None: add("price <= ${n}", max_price)
    if listed_after is not None: add("first_seen >= ${n}", listed_after)
    if None not in (south, west, north, east):
        args.append(south); s_i = len(args); args.append(north); n_i = len(args)
        args.append(west); w_i = len(args); args.append(east); e_i = len(args)
        where.append(f"ST_Y(geom::geometry) BETWEEN ${s_i} AND ${n_i}")
        where.append(f"ST_X(geom::geometry) BETWEEN ${w_i} AND ${e_i}")
    dist_sel = "NULL AS distance_m"
    order = "last_seen DESC"
    if lat is not None and lng is not None:
        args.append(lng); xi = len(args); args.append(lat); yi = len(args)
        dist_sel = f"ST_Distance(geom, ST_MakePoint(${xi},${yi})::geography) AS distance_m"
        if radius_mi:
            args.append(radius_mi * 1609.34)
            where.append(f"ST_DWithin(geom, ST_MakePoint(${xi},${yi})::geography, ${len(args)})")
        if sort == "distance":
            order = f"geom <-> ST_MakePoint(${xi},${yi})::geography"
    if sort == "price":
        order = "price ASC NULLS LAST"
    sql = f"""
        SELECT id, address, ST_Y(geom::geometry) AS lat, ST_X(geom::geometry) AS lng,
               price, beds, baths, sqft, is_open_house, thumbnail_url,
               details->>'listing_url' AS url, {dist_sel}
        FROM listings WHERE {' AND '.join(where) if where else 'TRUE'}
        ORDER BY {order} LIMIT {int(limit)}
    """  # nosec B608 - values are parameterized ($N args); f-string only builds clause/column structure
    async with pool().acquire() as conn:
        rows = await conn.fetch(sql, *args)
    return [
        ListingNear(
            id=r["id"], address=r["address"], lat=r["lat"], lng=r["lng"],
            price=r["price"], beds=r["beds"], baths=r["baths"], sqft=r["sqft"],
            is_open_house=r["is_open_house"], thumbnail_url=r["thumbnail_url"],
            url=r["url"], distance_m=round(r["distance_m"], 1) if r["distance_m"] is not None else 0.0,
        ) for r in rows
    ]


@router.get("/near", dependencies=[need_any("listings:view", "map:view", "dashboard:view", "invest:view", "route:view", "neighborhoods:view")], response_model=list[ListingNear])
async def listings_near(
    lat: float = Query(...),
    lng: float = Query(...),
    radius_m: float = Query(8000, ge=1, le=80000),
    limit: int = Query(25, ge=1, le=200),
    min_beds: int | None = Query(None),
    open_house_only: bool = Query(False),
    max_price: int | None = Query(None),
):
    if not is_up():
        raise HTTPException(503, "database unavailable")

    where = ["ST_DWithin(geom, ST_MakePoint($1,$2)::geography, $3)"]
    args: list = [lng, lat, radius_m]
    if min_beds is not None:
        args.append(min_beds)
        where.append(f"beds >= ${len(args)}")
    if open_house_only:
        where.append("is_open_house = true")
    if max_price is not None:
        args.append(max_price)
        where.append(f"price <= ${len(args)}")

    sql = f"""
        SELECT id, address, ST_Y(geom::geometry) AS lat, ST_X(geom::geometry) AS lng,
               price, beds, baths, sqft, is_open_house, thumbnail_url,
               details->>'listing_url' AS url,
               ST_Distance(geom, ST_MakePoint($1,$2)::geography) AS distance_m
        FROM listings
        WHERE {' AND '.join(where)}
        ORDER BY geom <-> ST_MakePoint($1,$2)::geography
        LIMIT {int(limit)}
    """  # nosec B608 - values are parameterized ($N args); f-string only builds clause/column structure
    async with pool().acquire() as conn:
        rows = await conn.fetch(sql, *args)
    return [
        ListingNear(
            id=r["id"], address=r["address"], lat=r["lat"], lng=r["lng"],
            price=r["price"], beds=r["beds"], baths=r["baths"], sqft=r["sqft"],
            is_open_house=r["is_open_house"], thumbnail_url=r["thumbnail_url"],
            url=r["url"], distance_m=round(r["distance_m"], 1),
        )
        for r in rows
    ]
