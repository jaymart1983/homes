"""Read API for the place and event map layers (work package UI-02, PLAN.md sections 9.3 and 9.4).

Routes:
- GET /api/place-categories   each place category with its layer group and the count of visible places.
                              The web app makes the layer chips from this list.
- GET /api/events.geojson     one pin for each event series in a date window. Query: from, to (dates of
                              the America/Denver day, both included), category. Default window: today
                              and the next 30 days. The window is 366 days or less.
- GET /api/events/{id}        one event, its safe links and the dates of its series.

The places themselves come from GET /api/places.geojson (scout.api.read). The open-status vote of a
person comes from /api/places/{id}/status (work package AI-10).

Rules:
- Each route needs a full session. Each response uses an explicit field list and the output filter.
- A series is the series_key of the source. When a source gives no series_key, the events with the same
  title at the same venue are one series. So a show with 8 nights gets one pin.
- The pin of a series is its first occurrence in the window that is not cancelled.
- An event with no point gets no pin. A hidden event never shows.
- Each link goes out only when it passes the URL scheme check (http or https, no portal host).
- The app sends no outbound request here.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response, status
from psycopg.rows import dict_row

from scout.api.db import Pools
from scout.api.output_filter import scrub
from scout.api.read import GEOJSON_MEDIA_TYPE, etag_response
from scout.auth.deps import check_change, get_pools, require_user
from scout.connectors.news_rss import UnsafeLink, safe_link

PoolsDep = Annotated[Pools, Depends(get_pools)]
EventId = Annotated[int, Path(ge=1, le=2**63 - 1)]
EventCategory = Literal[
    "music", "sports", "theatre", "arts", "festival", "market", "family", "community", "other"
]

router = APIRouter(
    prefix="/api", tags=["map-layers"], dependencies=[Depends(require_user), Depends(check_change)]
)

DAY_TZ = "America/Denver"
DEFAULT_DAYS = 30
MAX_WINDOW_DAYS = 366
MAX_OCCURRENCES = 60
MAX_DESCRIPTION = 2000

# The series key of an event. The source key wins. Else: the same title at the same venue place, or at the
# same point (about 10 m). An event with no venue and no point is its own series.
SERIES_SQL = """coalesce(e.series_key,
         'auto:' || md5(lower(btrim(e.title)) || '|' ||
                        coalesce('p' || e.venue_place_id::text,
                                 ST_AsText(ST_SnapToGrid(e.geom::geometry, 0.0001)),
                                 'e' || e.id::text)))"""

# One UTC form for each time, so that the web app reads the same text from each server setting.
UTC_SQL = """to_char({col} AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"')"""


def _utc(col: str) -> str:
    return UTC_SQL.format(col=col)


def checked_link(url: Any) -> str | None:
    """Return the link when it passes the URL scheme check, else None."""
    try:
        return safe_link(url)
    except UnsafeLink:
        return None


@router.get("/place-categories")
async def place_categories(pools: PoolsDep) -> dict[str, Any]:
    """Return each place category with its layer group and the counts of the visible places."""
    async with pools.app.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT c.key, c.label, c.layer_group, c.icon, c.sort,
                   count(p.id)::int AS count,
                   (count(p.id) FILTER (WHERE p.status = 'open'))::int AS open_count,
                   (count(p.id) FILTER (WHERE p.status = 'closed'))::int AS closed_count
              FROM core.place_category c
              LEFT JOIN core.place p
                ON p.category = c.key
               AND p.hidden_at IS NULL AND p.duplicate_of IS NULL
               AND p.review_state = 'accepted' AND p.geom IS NOT NULL
             GROUP BY c.key
             ORDER BY c.sort, c.key
            """
        )
        rows = await cur.fetchall()
    return {"categories": scrub(rows)}


def _window(day_from: date | None, day_to: date | None) -> tuple[date, date]:
    today = datetime.now(ZoneInfo(DAY_TZ)).date()
    start = day_from or today
    end = day_to or (start + timedelta(days=DEFAULT_DAYS))
    if end < start:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "The end date must be on or after the start date.")
    if (end - start).days + 1 > MAX_WINDOW_DAYS:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, f"The date window must be {MAX_WINDOW_DAYS} days or less."
        )
    return start, end


@router.get("/events.geojson")
async def events_geojson(
    request: Request,
    pools: PoolsDep,
    day_from: Annotated[date | None, Query(alias="from")] = None,
    day_to: Annotated[date | None, Query(alias="to")] = None,
    category: EventCategory | None = None,
) -> Response:
    """Return one pin for each event series in the date window as GeoJSON."""
    start, end = _window(day_from, day_to)
    params: dict[str, Any] = {"start": start, "end": end, "tz": DAY_TZ}
    extra = ""
    if category:
        extra = " AND e.category = %(category)s"
        params["category"] = category
    sql = f"""
        WITH win AS (
          SELECT e.id, e.title, e.category, e.starts_at, e.ends_at, e.all_day, e.tz, e.venue_place_id,
                 e.venue_text, e.geom, e.status, e.review_state, e.source_id, {SERIES_SQL} AS skey
            FROM core.event e
           WHERE e.hidden_at IS NULL
             AND e.geom IS NOT NULL
             AND e.starts_at < ((%(end)s::date + 1)::timestamp AT TIME ZONE %(tz)s)
             AND coalesce(e.ends_at, e.starts_at) >= (%(start)s::date::timestamp AT TIME ZONE %(tz)s)
             {extra}
        ), ranked AS (
          SELECT w.*,
                 count(*) OVER s AS n,
                 min(w.starts_at) OVER s AS first_at,
                 max(w.starts_at) OVER s AS last_at,
                 row_number() OVER (PARTITION BY w.skey
                                    ORDER BY (w.status = 'cancelled'), w.starts_at, w.id) AS rn
            FROM win w
          WINDOW s AS (PARTITION BY w.skey)
        )
        SELECT json_build_object(
                 'type', 'FeatureCollection',
                 'features', coalesce(json_agg(json_build_object(
                   'type', 'Feature',
                   'id', r.id,
                   'geometry', ST_AsGeoJSON(r.geom::geometry, 6)::json,
                   'properties', json_build_object(
                     'id', r.id, 'title', r.title, 'category', r.category,
                     'starts_at', {_utc("r.starts_at")}, 'ends_at', {_utc("r.ends_at")},
                     'all_day', r.all_day, 'tz', r.tz,
                     'venue', coalesce(v.name, r.venue_text),
                     'status', r.status, 'review_state', r.review_state, 'source', s.slug,
                     'series', r.skey, 'count', r.n,
                     'first_at', {_utc("r.first_at")}, 'last_at', {_utc("r.last_at")}))
                 ORDER BY r.starts_at, r.id), '[]'::json))
          FROM ranked r
          JOIN core.source s ON s.id = r.source_id
          LEFT JOIN core.place v ON v.id = r.venue_place_id
         WHERE r.rn = 1
    """  # noqa: S608 - the SQL text is built from constants. Values are bound.
    async with pools.app.connection() as conn:
        cur = await conn.execute(sql, params)  # type: ignore[arg-type]
        row = await cur.fetchone()
    payload = row[0] if row else {"type": "FeatureCollection", "features": []}
    return etag_response(request, payload, GEOJSON_MEDIA_TYPE)


@router.get("/events/{event_id}")
async def event_detail(event_id: EventId, pools: PoolsDep) -> dict[str, Any]:
    """Return one event, its safe links and the dates of its series (from yesterday, 60 or fewer)."""
    async with pools.app.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"""
            SELECT e.id, e.title, e.category,
                   {_utc("e.starts_at")} AS starts_at, {_utc("e.ends_at")} AS ends_at, e.all_day, e.tz,
                   e.status, e.review_state, e.url, e.ticket_urls, e.description,
                   coalesce(v.name, e.venue_text) AS venue, v.id AS venue_place_id,
                   v.address_line AS venue_address, v.city AS venue_city, v.state AS venue_state,
                   ST_Y(e.geom::geometry) AS lat, ST_X(e.geom::geometry) AS lon,
                   s.slug AS source, s.attribution, {SERIES_SQL} AS skey
              FROM core.event e
              JOIN core.source s ON s.id = e.source_id
              LEFT JOIN core.place v ON v.id = e.venue_place_id
             WHERE e.id = %s AND e.hidden_at IS NULL
            """,  # noqa: S608 - the SQL text is built from constants. Values are bound.
            (event_id,),
        )
        ev = await cur.fetchone()
        if ev is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "The event does not exist.")
        await cur.execute(
            f"""
            SELECT e.id, {_utc("e.starts_at")} AS starts_at, {_utc("e.ends_at")} AS ends_at, e.status
              FROM core.event e
             WHERE e.hidden_at IS NULL
               AND {SERIES_SQL} = %(skey)s
               AND (e.id = %(id)s OR coalesce(e.ends_at, e.starts_at) >= now() - interval '1 day')
             ORDER BY e.starts_at, e.id
             LIMIT %(limit)s
            """,  # noqa: S608 - the SQL text is built from constants. Values are bound.
            {"skey": ev["skey"], "id": event_id, "limit": MAX_OCCURRENCES},
        )
        occurrences = await cur.fetchall()
    description = ev["description"]
    if isinstance(description, str) and len(description) > MAX_DESCRIPTION:
        description = description[: MAX_DESCRIPTION - 1] + "…"
    out = {
        "id": ev["id"],
        "title": ev["title"],
        "category": ev["category"],
        "starts_at": ev["starts_at"],
        "ends_at": ev["ends_at"],
        "all_day": ev["all_day"],
        "tz": ev["tz"],
        "status": ev["status"],
        "review_state": ev["review_state"],
        "url": checked_link(ev["url"]) if ev["url"] else None,
        "ticket_urls": [u for u in (checked_link(t) for t in ev["ticket_urls"] or []) if u],
        "description": description,
        "venue": ev["venue"],
        "venue_place_id": ev["venue_place_id"],
        "venue_address": ev["venue_address"],
        "venue_city": ev["venue_city"],
        "venue_state": ev["venue_state"],
        "lat": ev["lat"],
        "lon": ev["lon"],
        "source": ev["source"],
        "attribution": ev["attribution"],
        "occurrences": occurrences,
    }
    return scrub(out)
