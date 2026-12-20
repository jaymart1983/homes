"""Saved Areas of the map (AIR-PLAN section 3.3, stream S5).

A person saves the map view (a rectangle) or a drawn polygon with a name. Both persons see each area.
A delete sets deleted_at. The name of a deleted area is free again.

Functions for other parts (for example the AiR tools of stream S3):
- list_areas(conn)       each area that is not deleted, in dropdown order.
- get_area(conn, id)     one area, or None.
- listing_ids(conn, id)  the ids of the visible listings inside the area.
- save_ai_area(conn, ...) AiR or AiF saves an area from research (round 4). It replaces an older AI area with
                          the same name. It never changes an area of a person.
- clean_geometry(conn, g) check a GeoJSON Polygon or MultiPolygon and repair it with ST_MakeValid.
- ids_in_geometry(conn, g) the ids of the visible listings inside a checked geometry.

Shapes (owner, 2026-11-18): an area is a Polygon or a MultiPolygon (migration 1330) with 2,000 points or
fewer. A person draws one ring. AiR and AiF can send several parts and holes, for example a city boundary.

The functions need only SELECT on core.saved_area and core.listing. They do not read the schema auth,
so the worker role can call them.
"""

from __future__ import annotations

import json
import math
from typing import Any

from psycopg import AsyncConnection, errors
from psycopg.rows import dict_row

from scout.core import area_coverage

NAME_MAX = 60
NOTE_MAX = 1000
#: The sources of an area that AiR or AiF saved.
AI_SOURCES = ("air", "aif")
#: An area has at most this count of points, over all its rings.
MAX_VERTICES = 2000
#: An area has at most this count of rings, over all its parts.
MAX_RINGS = 100


class SavedAreaError(Exception):
    """Base error of this module."""


class AreaNotFound(SavedAreaError):
    """The area does not exist or is deleted."""


class DuplicateName(SavedAreaError):
    """An area with the same name (case-insensitive) exists."""


class BadShape(SavedAreaError):
    """The bounds or the polygon are not valid."""


def clean_name(name: str) -> str:
    """Return the name with no space at the start or end. Raise BadShape for a bad length."""
    text = " ".join(str(name).split())
    if not 1 <= len(text) <= NAME_MAX:
        raise BadShape(f"The name must have 1 to {NAME_MAX} characters.")
    return text


def check_bounds(bounds: list[float] | tuple[float, ...]) -> tuple[float, float, float, float]:
    """Return west, south, east, north. Raise BadShape for values that are not a valid box."""
    if len(bounds) != 4 or not all(isinstance(v, int | float) and math.isfinite(v) for v in bounds):
        raise BadShape("The bounds must be four numbers: west, south, east, north.")
    w, s, e, n = (float(v) for v in bounds)
    if not (-180 <= w < e <= 180 and -90 <= s < n <= 90):
        raise BadShape("The bounds must have west < east and south < north, inside the world.")
    return w, s, e, n


def bounds_polygon(bounds: list[float] | tuple[float, ...]) -> dict[str, Any]:
    """Return the GeoJSON Polygon of the bounds (a closed ring, counterclockwise)."""
    w, s, e, n = check_bounds(bounds)
    return {"type": "Polygon", "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]]}


def _check_ring(points: Any) -> list[list[float]]:
    """Return one closed ring of [lon, lat] points. Raise BadShape for a bad ring."""
    if not isinstance(points, list):
        raise BadShape("Each ring must be a list of [longitude, latitude] points.")
    ring: list[list[float]] = []
    for pt in points:
        if (
            not isinstance(pt, list | tuple)
            or len(pt) < 2
            or not all(
                isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v) for v in pt[:2]
            )
        ):
            raise BadShape("Each polygon point must be [longitude, latitude].")
        lon, lat = float(pt[0]), float(pt[1])
        if not (-180 <= lon <= 180 and -90 <= lat <= 90):
            raise BadShape("A polygon point is outside the world.")
        ring.append([lon, lat])
    if ring and ring[0] != ring[-1]:
        ring.append(list(ring[0]))
    if len(ring) < 4:
        raise BadShape("Each ring must have three or more points.")
    return ring


def _check_rings(rings: Any) -> list[list[list[float]]]:
    if not isinstance(rings, list) or not rings:
        raise BadShape("A polygon must have one outer ring.")
    return [_check_ring(r) for r in rings]


def check_geometry(geometry: Any, *, allow_multi: bool = True, allow_holes: bool = True) -> dict[str, Any]:
    """Return a GeoJSON Polygon or MultiPolygon with closed rings. Raise BadShape for another shape.

    The function closes an open ring. It checks the point count (MAX_VERTICES) and the ring count
    (MAX_RINGS). The database checks the geometry (clean_geometry).
    """
    kind = geometry.get("type") if isinstance(geometry, dict) else None
    if kind == "Polygon":
        parts = [_check_rings(geometry.get("coordinates"))]
    elif kind == "MultiPolygon" and allow_multi:
        raw = geometry.get("coordinates")
        if not isinstance(raw, list) or not raw:
            raise BadShape("A MultiPolygon must have one or more polygons.")
        parts = [_check_rings(p) for p in raw]
    else:
        kinds = "Polygon or MultiPolygon" if allow_multi else "Polygon"
        raise BadShape(f"The geometry must be a GeoJSON {kinds}.")
    if not allow_holes and any(len(p) > 1 for p in parts):
        raise BadShape("The polygon must have exactly one ring and no holes.")
    if sum(len(p) for p in parts) > MAX_RINGS:
        raise BadShape(f"The area must have {MAX_RINGS} rings or fewer.")
    points = sum(len(r) - 1 for p in parts for r in p)
    if points > MAX_VERTICES:
        raise BadShape(f"The area must have {MAX_VERTICES} points or fewer. Simplify the boundary.")
    if len(parts) == 1:
        return {"type": "Polygon", "coordinates": parts[0]}
    return {"type": "MultiPolygon", "coordinates": parts}


def check_polygon(geometry: dict[str, Any]) -> dict[str, Any]:
    """Return a GeoJSON Polygon with one closed outer ring (an area that a person draws)."""
    return check_geometry(geometry, allow_multi=False, allow_holes=False)


# The polygon of a request goes in as GeoJSON text (parameter geojson). The database checks that it is valid.

_SELECT = """
SELECT a.id, a.name, a.source, a.note, a.sort, a.user_id AS created_by, a.created_at, a.updated_at,
       ST_XMin(g.box) AS west, ST_YMin(g.box) AS south, ST_XMax(g.box) AS east, ST_YMax(g.box) AS north,
       ST_AsGeoJSON(a.geom, 6) AS geojson,
       (SELECT count(*) FROM core.listing l
         WHERE l.hidden_at IS NULL AND ST_Covers(a.geom, l.geom)) AS listing_count,
       a.coverage_state, a.coverage_searches, a.coverage_note,
       a.coverage_area_id IS NULL
         OR EXISTS (SELECT 1 FROM jobs.run_area ra WHERE ra.area_id = a.coverage_area_id AND ra.complete)
         AS coverage_ready,
       a.coverage_area_id IS NULL
         OR EXISTS (SELECT 1 FROM jobs.overture_load o WHERE o.region = 'saved-' || a.coverage_area_id)
         OR NOT EXISTS (SELECT 1 FROM jobs.schedule s WHERE s.kind = 'places.overture' AND s.enabled)
         AS places_ready,
       EXISTS (SELECT 1 FROM core.area c
                WHERE c.slug = ANY(%(parcel_slugs)s) AND c.hidden_at IS NULL
                  AND ST_Intersects(c.geom, a.geom))
         OR ST_Intersects(a.geom, ST_MakeEnvelope(%(uc_w)s, %(uc_s)s, %(uc_e)s, %(uc_n)s, 4326)::geography)
         AS parcels
  FROM core.saved_area a
  CROSS JOIN LATERAL (SELECT ST_Envelope(a.geom::geometry) AS box) g
 WHERE a.deleted_at IS NULL
"""
_ORDER = " ORDER BY a.sort, a.id"
#: The parcel sources cover Salt Lake County (with Lehi), Utah County and Ada County (connectors/parcels).
#: Utah County has no polygon in core.area. Its box stands in for it.
PARCEL_SLUGS = ("ut-salt-lake-county", "ut-lehi", "id-ada-county")
UTAH_COUNTY_BOX = (-112.21, 39.81, -110.86, 40.58)
_SELECT_PARAMS = {
    "parcel_slugs": list(PARCEL_SLUGS),
    "uc_w": UTAH_COUNTY_BOX[0],
    "uc_s": UTAH_COUNTY_BOX[1],
    "uc_e": UTAH_COUNTY_BOX[2],
    "uc_n": UTAH_COUNTY_BOX[3],
}


def _view(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "name": row["name"],
        "bounds": [round(float(row[k]), 6) for k in ("west", "south", "east", "north")],
        "geometry": json.loads(row["geojson"]),
        "source": row["source"],
        "note": row.get("note"),
        "listing_count": int(row["listing_count"]),
        "created_by": row["created_by"],
        "sort": int(row["sort"]),
        "coverage": _coverage_view(row),
    }


def _coverage_view(row: dict[str, Any]) -> dict[str, Any]:
    """The data pull state of an area (owner, 2026-11-18).

    data: ready, loading (the first listing run or the first Overture places load has not finished) or none
    (no pull added). parcels: false when no parcel source covers the area (outside the three counties).
    """
    state = row.get("coverage_state") or "covered"
    if state in ("covered", "added"):
        ready = row.get("coverage_ready", True) and row.get("places_ready", True)
        data = "ready" if ready else "loading"
    else:
        data = "none"
    return {
        "state": state,
        "searches_per_day": int(row.get("coverage_searches") or 0),
        "note": row.get("coverage_note"),
        "data": data,
        "parcels": bool(row.get("parcels", True)),
    }


async def list_areas(
    conn: AsyncConnection,
    *,
    user_id: int | None = None,
    scope: str = "all",
) -> list[dict[str, Any]]:
    """Return areas visible to user_id (or all areas when user_id is None), in dropdown order."""
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(_SELECT + _ORDER, _SELECT_PARAMS)  # type: ignore[arg-type]
    rows = [_view(r) for r in await cur.fetchall()]
    if user_id is None:
        return rows

    from scout.core import sharing

    norm_scope = sharing.normalize_scope(scope)
    acct_shares = await sharing.account_shares_incoming(conn, user_id)
    item_shares = await sharing.item_shares_incoming(conn, user_id, "saved_area")
    visible: list[dict[str, Any]] = []
    for area in rows:
        owner_id = area.get("created_by")
        is_seed = area.get("source") == "seed" or owner_id is None
        access = sharing.resolve_access(
            user_id=user_id,
            owner_user_id=int(owner_id) if owner_id is not None else None,
            item_id=int(area["id"]),
            acct_shares=acct_shares,
            item_shares=item_shares,
            seed_readable=is_seed,
        )
        if access is None:
            continue
        is_mine = access == "owner"
        if not sharing.matches_scope(norm_scope, is_mine=is_mine):
            continue
        area["access"] = access
        area["mine"] = is_mine
        visible.append(area)
    return visible


async def get_area(conn: AsyncConnection, area_id: int) -> dict[str, Any] | None:
    """Return one area that is not deleted, or None."""
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(_SELECT + " AND a.id = %(id)s", {**_SELECT_PARAMS, "id": area_id})  # type: ignore[arg-type]
    row = await cur.fetchone()
    return _view(row) if row else None


async def listing_ids(conn: AsyncConnection, area_id: int) -> list[int]:
    """Return the ids of the visible listings inside the area. An unknown area gives an empty list."""
    cur = conn.cursor()
    await cur.execute(
        """
        SELECT coalesce(array_agg(l.id ORDER BY l.id), '{}')
          FROM core.listing l JOIN core.saved_area a ON a.id = %s AND a.deleted_at IS NULL
         WHERE l.hidden_at IS NULL AND ST_Covers(a.geom, l.geom)
        """,
        (area_id,),
    )
    row = await cur.fetchone()
    return [int(v) for v in row[0]] if row else []


def _shape(bounds: Any, geometry: Any) -> tuple[dict[str, Any], str]:
    if (bounds is None) == (geometry is None):
        raise BadShape("Send bounds or geometry, not both.")
    if bounds is not None:
        return bounds_polygon(bounds), "bounds"
    return check_polygon(geometry), "drawn"


_CHECK_SQL = """
SELECT ST_IsValid(g) AS valid, ST_GeometryType(f) AS kind, ST_Area(f::geography) AS area,
       ST_AsGeoJSON(f, 7) AS fixed, ST_AsGeoJSON(big.geom, 7) AS largest,
       ST_Area(big.geom::geography) AS big_area,
       ST_X((ST_IsValidDetail(g)).location) AS cross_lon, ST_Y((ST_IsValidDetail(g)).location) AS cross_lat
  FROM (SELECT g, CASE WHEN ST_NumGeometries(m) = 1 THEN ST_GeometryN(m, 1) ELSE m END AS f
          FROM (SELECT g, CASE WHEN ST_IsValid(g) THEN g
                               ELSE ST_CollectionExtract(ST_MakeValid(g), 3) END AS m
                  FROM (SELECT ST_SetSRID(ST_GeomFromGeoJSON(%(geojson)s::text), 4326) AS g) x) y) z
  LEFT JOIN LATERAL (SELECT p.geom FROM ST_Dump(z.f) p
                      ORDER BY ST_Area(p.geom::geography) DESC LIMIT 1) big ON true
"""
#: A person draws one ring. A repair that splits it keeps the largest part when that part holds this share
#: of the area or more (owner, 2026-11-18). The rest is snapped detail, for example a loop along a road.
KEEP_LARGEST_SHARE = 0.95


async def clean_geometry(conn: AsyncConnection, geometry: Any, *, allow_multi: bool = True) -> dict[str, Any]:
    """Check a GeoJSON shape and return a valid Polygon or MultiPolygon. Raise BadShape.

    PostGIS checks the shape (ST_IsValid). A shape that is not valid gets ST_MakeValid, for example a ring
    that touches itself or has a spike. With allow_multi False (a person draws one ring), a repair that
    splits the shape into parts keeps the largest part when it holds 95 percent of the area or more.
    Else the error names the place where the edges cross.
    """
    shape = check_geometry(geometry, allow_multi=allow_multi, allow_holes=allow_multi)
    try:
        async with conn.transaction():
            cur = conn.cursor()
            await cur.execute(_CHECK_SQL, {"geojson": json.dumps(shape)})  # type: ignore[arg-type]
            row = await cur.fetchone()
    except (errors.DataError, errors.InternalError):
        raise BadShape("The polygon is not valid.") from None
    if not row or not row[3] or not row[2] or row[2] <= 0:
        raise BadShape("The polygon is not valid. It has no area.")
    if row[0]:
        return shape
    if row[1] == "ST_Polygon" or (allow_multi and row[1] == "ST_MultiPolygon"):
        fixed: dict[str, Any] = json.loads(row[3])
        return check_geometry(fixed, allow_multi=allow_multi, allow_holes=True)
    if row[1] == "ST_MultiPolygon" and row[4] and row[5] and row[5] >= KEEP_LARGEST_SHARE * row[2]:
        return check_geometry(json.loads(row[4]), allow_multi=False, allow_holes=True)
    where = f" near {row[7]:.5f}, {row[6]:.5f}" if row[6] is not None and row[7] is not None else ""
    raise BadShape(f"The edges of the shape cross{where}. Make the segment there straight or move a point.")


async def ids_in_geometry(conn: AsyncConnection, geometry: dict[str, Any], limit: int = 5000) -> list[int]:
    """Return the ids of the visible listings inside a checked geometry, limit or fewer."""
    cur = conn.cursor()
    await cur.execute(
        """
        SELECT coalesce(array_agg(id ORDER BY id), '{}') FROM (
          SELECT l.id FROM core.listing l
           WHERE l.hidden_at IS NULL
             AND ST_Covers(ST_SetSRID(ST_GeomFromGeoJSON(%(geojson)s::text), 4326)::geography, l.geom)
           ORDER BY l.id LIMIT %(limit)s) x
        """,
        {"geojson": json.dumps(geometry), "limit": limit},
    )
    row = await cur.fetchone()
    return [int(v) for v in row[0]] if row else []


async def _check_seed_name_conflict(
    conn: AsyncConnection, clean: str, *, exclude_id: int | None = None
) -> None:
    cur = await conn.execute(
        """
        SELECT 1 FROM core.saved_area
         WHERE user_id IS NULL
           AND deleted_at IS NULL
           AND lower(name) = lower(%s)
           AND (%s::bigint IS NULL OR id <> %s::bigint)
         LIMIT 1
        """,
        (clean, exclude_id, exclude_id),
    )
    if await cur.fetchone() is not None:
        raise DuplicateName(f'An area with the name "{clean}" exists.')


async def create_area(
    conn: AsyncConnection,
    *,
    name: str,
    user_id: int | None,
    bounds: Any = None,
    geometry: Any = None,
) -> dict[str, Any]:
    """Save a new area. Raise DuplicateName or BadShape."""
    clean = clean_name(name)
    polygon, source = _shape(bounds, geometry)
    polygon = await clean_geometry(conn, polygon, allow_multi=False)
    await _check_seed_name_conflict(conn, clean)
    try:
        async with conn.transaction():
            cur = conn.cursor()
            await cur.execute(
                """
                INSERT INTO core.saved_area (user_id, name, geom, source, sort)
                VALUES (%(user_id)s, %(name)s,
                        ST_SetSRID(ST_GeomFromGeoJSON(%(geojson)s::text), 4326)::geography, %(source)s,
                        (SELECT coalesce(max(sort), -1) + 1 FROM core.saved_area WHERE deleted_at IS NULL))
                RETURNING id
                """,
                {"user_id": user_id, "name": clean, "geojson": json.dumps(polygon), "source": source},
            )
            row = await cur.fetchone()
    except errors.UniqueViolation:
        raise DuplicateName(f'An area with the name "{clean}" exists.') from None
    assert row is not None
    await area_coverage.safe_add(conn, int(row[0]), f"user:{user_id}" if user_id else "user")
    area = await get_area(conn, int(row[0]))
    assert area is not None
    return area


async def update_area(
    conn: AsyncConnection,
    area_id: int,
    *,
    name: str | None = None,
    bounds: Any = None,
    geometry: Any = None,
) -> dict[str, Any]:
    """Rename an area or change its polygon. Raise AreaNotFound, DuplicateName or BadShape."""
    params: dict[str, Any] = {"id": area_id, "name": None, "geojson": None, "source": None}
    if name is not None:
        params["name"] = clean_name(name)
        await _check_seed_name_conflict(conn, params["name"], exclude_id=area_id)
    if bounds is not None or geometry is not None:
        polygon, params["source"] = _shape(bounds, geometry)
        polygon = await clean_geometry(conn, polygon, allow_multi=False)
        params["geojson"] = json.dumps(polygon)
    if params["name"] is not None or params["geojson"] is not None:
        try:
            async with conn.transaction():
                cur = conn.cursor()
                await cur.execute(
                    """
                    UPDATE core.saved_area
                       SET name = coalesce(%(name)s::text, name),
                           geom = CASE WHEN %(geojson)s::text IS NULL THEN geom
                                       ELSE ST_SetSRID(ST_GeomFromGeoJSON(%(geojson)s::text), 4326)::geography
                                  END,
                           source = coalesce(%(source)s::text, source),
                           updated_at = now()
                     WHERE id = %(id)s AND deleted_at IS NULL
                    RETURNING id
                    """,
                    params,
                )
                row = await cur.fetchone()
        except errors.UniqueViolation:
            raise DuplicateName(f'An area with the name "{params["name"]}" exists.') from None
        if row is None:
            raise AreaNotFound("The saved area does not exist.")
        if params["geojson"] is not None:
            await area_coverage.safe_remove(conn, area_id)
            await area_coverage.safe_add(conn, area_id, "user")
    area = await get_area(conn, area_id)
    if area is None:
        raise AreaNotFound("The saved area does not exist.")
    return area


async def delete_area(conn: AsyncConnection, area_id: int) -> None:
    """Set deleted_at of the area. Raise AreaNotFound when it does not exist or is deleted."""
    async with conn.transaction():
        cur = conn.cursor()
        await cur.execute(
            "UPDATE core.saved_area SET deleted_at = now() WHERE id = %s AND deleted_at IS NULL RETURNING id",
            (area_id,),
        )
        row = await cur.fetchone()
    if row is None:
        raise AreaNotFound("The saved area does not exist.")
    await area_coverage.safe_remove(conn, area_id)


def _shape_of(bounds: Any, geometry: Any) -> dict[str, Any]:
    """Return the shape of a box or of a GeoJSON Polygon or MultiPolygon. A shape wins when both are given."""
    if geometry is not None:
        return check_geometry(geometry)
    if bounds is not None:
        return bounds_polygon(bounds)
    raise BadShape("Send a polygon or a box.")


async def save_ai_area(
    conn: AsyncConnection,
    *,
    name: str,
    actor: str,
    note: str,
    bounds: Any = None,
    geometry: Any = None,
) -> tuple[dict[str, Any], bool]:
    """Save an area of AiR or AiF. Return the area and True for a new area, False for a replaced one.

    An area of AiR or AiF with the same name (case-insensitive) gets the new polygon and note.
    An area of a person with the same name raises DuplicateName. Raise BadShape for a bad shape.
    """
    if actor not in AI_SOURCES:
        raise ValueError(f"Unknown actor {actor!r}.")
    clean = clean_name(name)
    polygon = await clean_geometry(conn, _shape_of(bounds, geometry), allow_multi=True)
    params = {
        "name": clean,
        "geojson": json.dumps(polygon),
        "source": actor,
        "note": " ".join(str(note or "").split())[:NOTE_MAX] or None,
    }
    try:
        async with conn.transaction():
            cur = conn.cursor()
            await cur.execute(
                "SELECT id, source FROM core.saved_area"
                " WHERE lower(name) = lower(%(name)s) AND deleted_at IS NULL"
                " FOR UPDATE",
                params,
            )
            found = await cur.fetchone()
            if found is not None and found[1] not in AI_SOURCES:
                raise DuplicateName(f'An area of a person has the name "{clean}". Use another name.')
            if found is not None:
                await cur.execute(
                    """
                    UPDATE core.saved_area
                       SET geom = ST_SetSRID(ST_GeomFromGeoJSON(%(geojson)s::text), 4326)::geography,
                           source = %(source)s, note = %(note)s, updated_at = now()
                     WHERE id = %(id)s
                    RETURNING id
                    """,
                    {**params, "id": found[0]},
                )
            else:
                await cur.execute(
                    """
                    INSERT INTO core.saved_area (user_id, name, geom, source, note, sort)
                    VALUES (NULL, %(name)s,
                            ST_SetSRID(ST_GeomFromGeoJSON(%(geojson)s::text), 4326)::geography, %(source)s,
                            %(note)s,
                            (SELECT coalesce(max(sort), -1) + 1 FROM core.saved_area
                              WHERE deleted_at IS NULL))
                    RETURNING id
                    """,
                    params,
                )
            row = await cur.fetchone()
    except errors.UniqueViolation:
        raise DuplicateName(f'An area with the name "{clean}" exists.') from None
    assert row is not None
    if found is not None:
        await area_coverage.safe_remove(conn, int(row[0]))
    await area_coverage.safe_add(conn, int(row[0]), actor)
    area = await get_area(conn, int(row[0]))
    assert area is not None
    return area, found is None


async def coverage_preview(
    conn: AsyncConnection, *, bounds: Any = None, geometry: Any = None
) -> dict[str, Any]:
    """Return what a new area of this shape adds to the data pulls (area_coverage.Plan.view). Save nothing."""
    polygon, _ = _shape(bounds, geometry)
    polygon = await clean_geometry(conn, polygon, allow_multi=False)
    return (await area_coverage.plan(conn, polygon)).view()
