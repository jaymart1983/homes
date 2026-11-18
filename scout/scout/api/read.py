"""Read API for the map layers: places and areas. The listing routes are in scout.api.listings (L11).

Rules:
- Each route needs a full session.
- Each response uses an explicit field list.
- The output filter removes each portal image URL from each text value (E-8).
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
#: Setting of the map default of the location check (migration 1351).
SHOW_UNVERIFIED = "places.show_unverified"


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


@router.get("/places.geojson")
async def places_geojson(
    request: Request,
    category: Annotated[str | None, Query(pattern=r"^[a-z][a-z0-9_]{0,31}$")] = None,
    bbox: Annotated[str | None, Query(max_length=100)] = None,
) -> Response:
    """Return the visible, accepted places as GeoJSON. Use category=campground for the campground layer.

    Each feature has location_class and unverified. The web map hides a place with unverified true unless the
    person turns on "Show unverified places". The setting places.show_unverified (default true) gives
    the rule:
    true: only the class suspect is unverified. false: each place is unverified except the classes verified
    and moved and the class unknown with an address point near the point (reason address-near).
    """
    box = _bbox(bbox)
    where = "p.hidden_at IS NULL AND p.duplicate_of IS NULL AND p.review_state = 'accepted'"
    where += " AND p.geom IS NOT NULL"
    params: dict[str, Any] = {"show_all": True}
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
                           'legacy', s.slug LIKE 'legacy%%',
                           -- OPT-LAYERS: the optional Google place ID and the Utah DABS licence type.
                           'google_place_id', p.google_place_id, 'alcohol_licence', p.alcohol_licence,
                           -- Location check: the map hides the class suspect by default.
                           'location_class', p.location_class,
                           'unverified', CASE WHEN %(show_all)s
                                              THEN coalesce(p.location_class = 'suspect', false)
                                              ELSE NOT coalesce(p.location_class IN ('verified', 'moved')
                                                                OR (p.location_class = 'unknown'
                                                                    AND p.location_reason = 'address-near'),
                                                                false) END,
                           -- PLC-02: the attribution of each source of the row (for example ODbL for OSM).
                           'attribution', (SELECT coalesce(json_agg(DISTINCT a.attribution), '[]'::json)
                                             FROM core.source a
                                            WHERE a.attribution IS NOT NULL
                                              AND (a.id = p.source_id OR a.id::text IN (
                                                     SELECT e.value FROM jsonb_each_text(p.field_source) e)))
                         )) AS feature
                  FROM core.place p
                  JOIN core.source s ON s.id = p.source_id
                 WHERE {where}) f
    """  # noqa: S608 - the WHERE text is built from constants. Values are bound.
    async with get_pools(request).app.connection() as conn:
        cur = await conn.execute("SELECT value FROM ops.setting WHERE key = %s", (SHOW_UNVERIFIED,))
        setting = await cur.fetchone()
        params["show_all"] = setting is None or setting[0] is not False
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
