"""GET /api/near: the nearest rows of one map layer for the Android Auto app (work package AA-01).

Rules:
- The route needs a device token with the scope near:read (scout.auth.device_tokens). A login session
  does not open it. The token gets 403 on each other route.
- The response uses an explicit field list for each layer. It has no photo, no URL and no description.
- The route reads the database only. It sends no request to a data source.
- The route does not log the position and does not store it. Uvicorn writes the query string of each
  request to its access log, so PositionLogFilter removes the query of this route from that line.
- One token gets 60 answers each minute at most. The car app sends one request after each 200 m.

Layers:
- listings: visible listings with the default map filters (in band, no builder plan, not dismissed).
  is_new and price_changed use the last 7 days, as "Drive with me" does.
  alert is true for a new listing that matches a saved search of the token owner with notify feed or push.
- events: scheduled events that start in the next 14 days or that run now.
- campgrounds: places of the category campground that are not closed.
- places: restaurants, coffee shops, bars, wine bars, breweries, wineries and distilleries.
  A closed place is not in the result.

Radius: a request with no radius_m uses the radius of its layer (DEFAULT_RADIUS_M): 5 km for listings and
places, 25 km for events, 100 km for campgrounds.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from psycopg import AsyncConnection
from psycopg.rows import dict_row

from scout.api.output_filter import scrub
from scout.auth.deps import get_pools
from scout.auth.device_tokens import NEAR_PATH, DeviceToken, RequestLimit, require_near_token
from scout.core import saved_search

router = APIRouter(prefix="/api", tags=["near"])

Layer = Literal["listings", "events", "campgrounds", "places"]
DEFAULT_LIMIT = 6
MAX_LIMIT = 12
MIN_RADIUS_M = 100
MAX_RADIUS_M = 100_000
# The car app sends no radius. Each layer has its own radius.
# Listings and places are dense in a city. Events are fewer. A campground is far from a city.
DEFAULT_RADIUS_M: dict[str, int] = {
    "listings": 5000,
    "places": 5000,
    "events": 25_000,
    "campgrounds": 100_000,
}
MARK_DAYS = 7
EVENT_DAYS = 14
PLACE_CATEGORIES = ("restaurant", "coffee", "bar", "wine_bar", "brewery", "winery", "distillery")
LIMIT = RequestLimit(max_requests=60, window_seconds=60)

LISTING_ITEM_FIELDS = (
    "kind",
    "id",
    "lat",
    "lon",
    "distance_m",
    "address",
    "city",
    "price",
    "beds",
    "baths",
    "sqft",
    "status",
    "is_new",
    "price_changed",
    "alert",
)
PLACE_ITEM_FIELDS = (
    "kind",
    "id",
    "lat",
    "lon",
    "distance_m",
    "title",
    "category",
    "address",
    "city",
    "status",
)
EVENT_ITEM_FIELDS = (
    "kind",
    "id",
    "lat",
    "lon",
    "distance_m",
    "title",
    "category",
    "venue",
    "starts_at",
    "all_day",
)

ACCESS_LOGGER = "uvicorn.access"
POSITION_REMOVED = "[position removed]"


class PositionLogFilter(logging.Filter):
    """Removes the query string of /api/near from an access log line of Uvicorn.

    The query string holds the position of the car. Uvicorn gives these arguments to its access logger:
    client address, method, path with query string, HTTP version, status code.
    The filter changes only the third argument. It never drops a line.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str):
            path, mark, _query = args[2].partition("?")
            if mark and path.rstrip("/") == NEAR_PATH:
                record.args = (*args[:2], f"{NEAR_PATH}?{POSITION_REMOVED}", *args[3:])
        return True


def install_position_log_filter() -> None:
    """Add the filter to the access logger of Uvicorn one time."""
    logger = logging.getLogger(ACCESS_LOGGER)
    if not any(isinstance(f, PositionLogFilter) for f in logger.filters):
        logger.addFilter(PositionLogFilter())


# The app imports this module before it serves a request. The log setup of Uvicorn keeps the filter.
install_position_log_filter()

_POINT = "ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography"


def _pick(row: dict[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    return {name: row[name] for name in fields}


async def _alert_ids(conn: AsyncConnection, user_id: int, new_ids: list[int]) -> set[int]:
    """Return the ids that match a saved search of the user with notify feed or push."""
    if not new_ids:
        return set()
    cur = await conn.execute(
        """
        SELECT filters FROM core.saved_search
         WHERE user_id = %s AND entity_type = 'listing' AND notify IN ('feed', 'push')
         ORDER BY id
        """,
        (user_id,),
    )
    found: set[int] = set()
    for (stored,) in await cur.fetchall():
        try:
            where, params = saved_search.where_sql(saved_search.parse_filters(stored))
        except saved_search.SavedSearchError:
            # A stored filter that is not valid gives no alert. The Settings page shows the problem.
            continue
        params["ids"] = new_ids
        cur = await conn.execute(
            f"SELECT l.id FROM core.listing l WHERE l.id = ANY(%(ids)s) AND {where}",  # noqa: S608 - constants only.
            params,
        )
        found.update(r[0] for r in await cur.fetchall())
    return found


async def _listings(conn: AsyncConnection, user_id: int, params: dict[str, Any]) -> list[dict[str, Any]]:
    where, filter_params = saved_search.where_sql(saved_search.ListingFilters())
    since = datetime.now(UTC) - timedelta(days=MARK_DAYS)
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"""
            SELECT 'listing' AS kind, l.id,
                   ST_Y(l.geom::geometry) AS lat, ST_X(l.geom::geometry) AS lon,
                   round(ST_Distance(l.geom, {_POINT}))::int AS distance_m,
                   concat_ws(' ', l.address_line, l.unit) AS address, l.city,
                   l.list_price AS price, l.beds, l.baths::float8 AS baths, l.sqft, l.status,
                   {saved_search.NEW_SINCE_SQL} AS is_new,
                   EXISTS (SELECT 1 FROM core.listing_event e
                            WHERE e.listing_id = l.id AND e.kind = 'price_change' AND e.at >= %(since)s)
                     AS price_changed
              FROM core.listing l
             WHERE {where} AND l.geom IS NOT NULL AND ST_DWithin(l.geom, {_POINT}, %(radius)s)
             ORDER BY ST_Distance(l.geom, {_POINT}), l.id
             LIMIT %(limit)s
            """,  # noqa: S608 - the text holds constant names only. Values are bound.
            {**filter_params, **params, "since": since},
        )
        rows = await cur.fetchall()
    alerts = await _alert_ids(conn, user_id, [r["id"] for r in rows if r["is_new"]])
    for row in rows:
        row["alert"] = row["id"] in alerts
    return [_pick(r, LISTING_ITEM_FIELDS) for r in rows]


async def _places(conn: AsyncConnection, categories: tuple[str, ...], params: dict[str, Any]) -> list[dict]:
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"""
            SELECT 'place' AS kind, p.id,
                   ST_Y(p.geom::geometry) AS lat, ST_X(p.geom::geometry) AS lon,
                   round(ST_Distance(p.geom, {_POINT}))::int AS distance_m,
                   p.name AS title, p.category, p.address_line AS address, p.city, p.status
              FROM core.place p
             WHERE p.hidden_at IS NULL AND p.duplicate_of IS NULL AND p.review_state = 'accepted'
               AND p.status <> 'closed' AND p.category = ANY(%(categories)s)
               AND p.geom IS NOT NULL AND ST_DWithin(p.geom, {_POINT}, %(radius)s)
             ORDER BY ST_Distance(p.geom, {_POINT}), p.id
             LIMIT %(limit)s
            """,  # noqa: S608 - the text holds constant names only. Values are bound.
            {**params, "categories": list(categories)},
        )
        return [_pick(r, PLACE_ITEM_FIELDS) for r in await cur.fetchall()]


async def _events(conn: AsyncConnection, params: dict[str, Any]) -> list[dict[str, Any]]:
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"""
            SELECT 'event' AS kind, e.id,
                   ST_Y(e.geom::geometry) AS lat, ST_X(e.geom::geometry) AS lon,
                   round(ST_Distance(e.geom, {_POINT}))::int AS distance_m,
                   e.title, e.category, e.venue_text AS venue, e.starts_at, e.all_day
              FROM core.event e
             WHERE e.hidden_at IS NULL AND e.status = 'scheduled' AND e.review_state = 'accepted'
               AND e.starts_at <= now() + make_interval(days => %(days)s)
               AND coalesce(e.ends_at, e.starts_at + interval '3 hours') >= now()
               AND e.geom IS NOT NULL AND ST_DWithin(e.geom, {_POINT}, %(radius)s)
             ORDER BY ST_Distance(e.geom, {_POINT}), e.starts_at, e.id
             LIMIT %(limit)s
            """,  # noqa: S608 - the text holds constant names only. Values are bound.
            {**params, "days": EVENT_DAYS},
        )
        return [_pick(r, EVENT_ITEM_FIELDS) for r in await cur.fetchall()]


@router.get("/near")
async def near(
    request: Request,
    response: Response,
    token: Annotated[DeviceToken, Depends(require_near_token)],
    lat: Annotated[float, Query(ge=-90, le=90, allow_inf_nan=False)],
    lon: Annotated[float, Query(ge=-180, le=180, allow_inf_nan=False)],
    layer: Layer = "listings",
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    radius_m: Annotated[int | None, Query(ge=MIN_RADIUS_M, le=MAX_RADIUS_M)] = None,
) -> dict:
    """Return the nearest rows of one layer, nearest first."""
    wait = LIMIT.allow(token.id)
    if wait:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "The car app sent too many requests. Wait one minute.",
            headers={"Retry-After": str(wait)},
        )
    radius = DEFAULT_RADIUS_M[layer] if radius_m is None else radius_m
    params = {"lat": lat, "lon": lon, "radius": radius, "limit": limit}
    async with get_pools(request).app.connection() as conn:
        if layer == "listings":
            items = await _listings(conn, token.user_id, params)
        elif layer == "events":
            items = await _events(conn, params)
        elif layer == "campgrounds":
            items = await _places(conn, ("campground",), params)
        else:
            items = await _places(conn, PLACE_CATEGORIES, params)
    response.headers["Cache-Control"] = "no-store"
    return scrub({"layer": layer, "items": items, "generated_at": datetime.now(UTC).isoformat()})
