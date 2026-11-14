"""Read API for the map and the listing view (phase 0).

Rules:
- Each route needs a full session.
- Each response uses an explicit field list. No response has a photo URL field (E-8).
- The output filter also removes each portal image URL from each text value.
- The GeoJSON routes send an ETag. A request with a matching If-None-Match gets 304.
"""

from __future__ import annotations

import hashlib
import json
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from psycopg.rows import dict_row

from scout.api.output_filter import scrub
from scout.auth.deps import check_change, get_pools, require_user

router = APIRouter(prefix="/api", tags=["read"], dependencies=[Depends(require_user), Depends(check_change)])

GEOJSON_MEDIA_TYPE = "application/geo+json"
LEGACY_NOTE = "data from before 2026-11-03"

# Listing fields that the API sends. The list has no photo field and no portal URL field.
LISTING_FIELDS = (
    "address_line",
    "unit",
    "city",
    "state",
    "postal_code",
    "status",
    "list_price",
    "list_date",
    "beds",
    "baths",
    "sqft",
    "lot_sqft",
    "year_built",
    "property_type",
    "hoa_fee_monthly",
    "open_house_at",
)
# Columns from work package L1. The query reads them through to_jsonb(), so the route also works
# on a database with no L1 migration. A missing column gives null.
LISTING_OPTIONAL_FIELDS = ("in_band", "price_known")
LISTING_DETAIL_FIELDS = (
    "county",
    "status_detail",
    "off_market_date",
    "mls_name",
    "mls_number",
    "listing_agent",
    "listing_office",
    "first_seen_at",
    "last_seen_at",
)


def _props_sql(fields: tuple[str, ...]) -> str:
    # The field names are constants in this module, not user input.
    parts = [f"'{f}', l.{f}" for f in fields]
    parts += [f"'{f}', to_jsonb(l) -> '{f}'" for f in LISTING_OPTIONAL_FIELDS]
    parts += [
        "'source', s.slug",
        "'legacy', s.slug LIKE 'legacy%%'",
        f"'data_note', CASE WHEN s.slug LIKE 'legacy%%' THEN '{LEGACY_NOTE}' END",
    ]
    return "json_build_object(" + ", ".join(parts) + ")"


def _bbox(bbox: str | None) -> tuple[float, float, float, float] | None:
    if bbox is None:
        return None
    try:
        west, south, east, north = (float(p) for p in bbox.split(","))
    except ValueError:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "bbox must be west,south,east,north.") from None
    if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "bbox is outside the valid range.")
    return west, south, east, north


def etag_response(request: Request, payload: Any, media_type: str = "application/json") -> Response:
    """Return the payload as JSON with a strong ETag. Return 304 when If-None-Match matches."""
    body = json.dumps(scrub(payload), separators=(",", ":"), ensure_ascii=False, default=str).encode()
    etag = '"' + hashlib.sha256(body).hexdigest()[:32] + '"'
    headers = {"ETag": etag, "Cache-Control": "private, no-cache"}
    match = request.headers.get("if-none-match", "")
    if etag in [tag.strip().removeprefix("W/") for tag in match.split(",")]:
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    return Response(content=body, media_type=media_type, headers=headers)


@router.get("/listings.geojson")
async def listings_geojson(
    request: Request,
    bbox: Annotated[str | None, Query(max_length=100)] = None,
) -> Response:
    """Return the visible listings as a GeoJSON FeatureCollection. Hidden rows are not in the result."""
    box = _bbox(bbox)
    where = "l.hidden_at IS NULL"
    params: dict[str, Any] = {}
    if box:
        where += " AND l.geom && ST_MakeEnvelope(%(w)s, %(s)s, %(e)s, %(n)s, 4326)::geography"
        params = dict(zip(("w", "s", "e", "n"), box, strict=True))
    sql = f"""
        SELECT json_build_object(
                 'type', 'FeatureCollection',
                 'features', coalesce(json_agg(f.feature ORDER BY f.id), '[]'::json))
          FROM (SELECT l.id, json_build_object(
                         'type', 'Feature',
                         'id', l.id,
                         'geometry', ST_AsGeoJSON(l.geom::geometry, 6)::json,
                         'properties', {_props_sql(LISTING_FIELDS)}) AS feature
                  FROM core.listing l
                  JOIN core.source s ON s.id = l.source_id
                 WHERE {where}) f
    """  # noqa: S608 - each name in the text is a module constant. Values are bound.
    async with get_pools(request).app.connection() as conn:
        cur = await conn.execute(sql, params)
        row = await cur.fetchone()
    return etag_response(
        request, row[0] if row else {"type": "FeatureCollection", "features": []}, GEOJSON_MEDIA_TYPE
    )


@router.get("/listings/{listing_id}")
async def listing_detail(listing_id: int, request: Request) -> dict:
    """Return one visible listing with its events. The result has no photo URL field."""
    sql = f"""
        SELECT l.id, ST_Y(l.geom::geometry) AS lat, ST_X(l.geom::geometry) AS lon,
               {_props_sql(LISTING_FIELDS + LISTING_DETAIL_FIELDS)} AS properties
          FROM core.listing l
          JOIN core.source s ON s.id = l.source_id
         WHERE l.id = %s AND l.hidden_at IS NULL
    """  # noqa: S608 - each name in the text is a module constant. Values are bound.
    async with get_pools(request).app.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(sql, (listing_id,))
        row = await cur.fetchone()
        if row is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "The listing does not exist.")
        await cur.execute(
            """
            SELECT e.at, e.kind, e.price, e.status, s.slug AS source
              FROM core.listing_event e JOIN core.source s ON s.id = e.source_id
             WHERE e.listing_id = %s ORDER BY e.at DESC LIMIT 200
            """,
            (listing_id,),
        )
        events = await cur.fetchall()
    result = {"id": row["id"], "lat": row["lat"], "lon": row["lon"], **row["properties"], "events": events}
    return scrub(result)


@router.get("/places.geojson")
async def places_geojson(
    request: Request,
    category: Annotated[str | None, Query(pattern=r"^[a-z][a-z0-9_]{0,31}$")] = None,
    bbox: Annotated[str | None, Query(max_length=100)] = None,
) -> Response:
    """Return the visible, accepted places as GeoJSON. Use category=campground for the campground layer."""
    box = _bbox(bbox)
    where = "p.hidden_at IS NULL AND p.duplicate_of IS NULL AND p.review_state = 'accepted'"
    where += " AND p.geom IS NOT NULL"
    params: dict[str, Any] = {}
    if category:
        where += " AND p.category = %(category)s"
        params["category"] = category
    if box:
        where += " AND p.geom && ST_MakeEnvelope(%(w)s, %(s)s, %(e)s, %(n)s, 4326)::geography"
        params.update(zip(("w", "s", "e", "n"), box, strict=True))
    sql = f"""
        SELECT json_build_object(
                 'type', 'FeatureCollection',
                 'features', coalesce(json_agg(f.feature ORDER BY f.id), '[]'::json))
          FROM (SELECT p.id, json_build_object(
                         'type', 'Feature',
                         'id', p.id,
                         'geometry', ST_AsGeoJSON(p.geom::geometry, 6)::json,
                         'properties', json_build_object(
                           'name', p.name, 'category', p.category, 'status', p.status,
                           'address_line', p.address_line, 'city', p.city, 'state', p.state,
                           'phone', p.phone, 'website', p.website, 'source', s.slug,
                           'legacy', s.slug LIKE 'legacy%%')) AS feature
                  FROM core.place p
                  JOIN core.source s ON s.id = p.source_id
                 WHERE {where}) f
    """  # noqa: S608 - the WHERE text is built from constants. Values are bound.
    async with get_pools(request).app.connection() as conn:
        cur = await conn.execute(sql, params)
        row = await cur.fetchone()
    return etag_response(
        request, row[0] if row else {"type": "FeatureCollection", "features": []}, GEOJSON_MEDIA_TYPE
    )


@router.get("/areas")
async def areas(request: Request) -> dict:
    """Return the areas with a label point. The result has no polygon."""
    async with get_pools(request).app.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT id, slug, name, kind, region, parent_id, collect,
                   ST_Y(label_point::geometry) AS label_lat, ST_X(label_point::geometry) AS label_lon,
                   ST_XMin(b) AS west, ST_YMin(b) AS south, ST_XMax(b) AS east, ST_YMax(b) AS north
              FROM core.area, LATERAL (SELECT Box2D(geom::geometry) AS b) bb
             WHERE NOT is_rule_area
             ORDER BY region, kind, name
            """
        )
        rows = await cur.fetchall()
    return {"areas": scrub(rows)}
