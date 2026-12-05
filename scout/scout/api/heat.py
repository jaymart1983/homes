"""Price heat layer of the map (work package OPT-HEAT, PLAN.md section 12.4 table).

The layer is an optional part. The setting optional.price_heat turns it on. The value after install is false.

Rules:
- Each route needs a full session. Only the admin can change the switch.
- The layer reads core.listing only. It sends no outbound request.
- The layer uses the rows of the default map: status active or coming_soon, not hidden, in the price band,
  not a builder plan, with a known price.
- The server puts the listings in square cells in Web Mercator meters. The cell size follows the zoom.
  A cell needs MIN_COUNT listings or more. A cell with fewer listings is not in the result.
- The server counts full cells. It moves each edge of the view outward to the cell grid before the query.
  Thus a cell at the edge of the view has the same count and median as in the middle of the view.
- A view below MIN_ZOOM, or a view that is MAX_VIEW_LON_DEG wide or wider, gets no cells and no error.
  PostGIS cannot make a geography box of that width.
- Each cell has the median of the measure, the count and t: the position of the median between the
  5th and the 95th percentile of the cell medians in the view (0 to 1). The map colors the cells by t.
- With the switch off, the data route returns 404 and reads no listing.
"""

from __future__ import annotations

import math
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict

from scout.api.read import GEOJSON_MEDIA_TYPE, _bbox, etag_response
from scout.auth.deps import check_change, get_pools, require_admin, require_user
from scout.auth.sessions import SessionInfo

router = APIRouter(prefix="/api", tags=["heat"], dependencies=[Depends(require_user), Depends(check_change)])

SETTING_KEY = "optional.price_heat"
MEASURES: dict[str, str] = {"price": "List price", "ppsf": "Price for each square foot"}
# A home with less living area than this gives no price for each square foot (bad or partial data).
MIN_SQFT = 300
MIN_COUNT = 3
# Cell edge in screen pixels at the zoom of the request.
CELL_PX = 40
MAX_CELLS = 4000
MIN_ZOOM = 6.0
MAX_ZOOM = 17.0
# A view of this width in degrees of longitude, or wider, gets no cells.
MAX_VIEW_LON_DEG = 180.0
# The index filter uses a box that is this much larger than the cells on each side (about 1 km).
# The edges of a geography box are great-circle arcs. The margin is larger than the bend of a short arc.
SEARCH_PAD_DEG = 0.01
# The largest distance in degrees between two points on an edge of the search box.
SEARCH_SEGMENT_DEG = 0.5
MAX_SEARCH_LAT = 89.0
EARTH_RADIUS_M = 6378137.0
WORLD_M = 2 * math.pi * EARTH_RADIUS_M
OFF_TEXT = f"The price heat layer is off. The admin can turn it on with the setting {SETTING_KEY}."

HeatMeasure = Literal["price", "ppsf"]

_CELLS_SQL = """
WITH near AS (
  SELECT ST_Transform(l.geom::geometry, 3857) AS g,
         CASE WHEN %(measure)s = 'price' THEN l.list_price::float8
              WHEN l.sqft >= %(min_sqft)s THEN l.list_price::float8 / l.sqft END AS v
    FROM core.listing l
   WHERE l.status IN ('active', 'coming_soon')
     AND l.hidden_at IS NULL
     AND l.in_band
     AND NOT l.is_builder_plan
     AND l.list_price IS NOT NULL
     AND l.geom && ST_Segmentize(
           ST_MakeEnvelope(%(west)s, %(south)s, %(east)s, %(north)s, 4326), %(segment)s
         )::geography
),
pts AS (
  SELECT floor(ST_X(g) / %(cell)s)::bigint AS cx, floor(ST_Y(g) / %(cell)s)::bigint AS cy, v FROM near
)
SELECT cx,
       cy,
       count(*) AS n,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY v) AS median
  FROM pts
 WHERE v IS NOT NULL
   AND cx >= %(cx0)s AND cx < %(cx1)s
   AND cy >= %(cy0)s AND cy < %(cy1)s
 GROUP BY 1, 2
HAVING count(*) >= %(min_count)s
 ORDER BY 1, 2
 LIMIT %(limit)s
"""


def setting_enabled(value: Any) -> bool:
    """Only the JSON value true turns the layer on. Each other value means off."""
    return value is True


async def heat_enabled(conn: Any) -> bool:
    cur = await conn.execute("SELECT value FROM ops.setting WHERE key = %s", (SETTING_KEY,))
    row = await cur.fetchone()
    return row is not None and setting_enabled(row[0])


def mercator_x(lon: float) -> float:
    return EARTH_RADIUS_M * math.radians(lon)


def mercator_y(lat: float) -> float:
    lat = max(min(lat, 85.0511), -85.0511)
    return EARTH_RADIUS_M * math.log(math.tan(math.pi / 4 + math.radians(lat) / 2))


def lon_of(x: float) -> float:
    return math.degrees(x / EARTH_RADIUS_M)


def lat_of(y: float) -> float:
    return math.degrees(2 * math.atan(math.exp(y / EARTH_RADIUS_M)) - math.pi / 2)


def cell_size_m(zoom: float, bbox: tuple[float, float, float, float]) -> float:
    """Return the cell edge in meters. A large view gets larger cells, so it has MAX_CELLS or fewer."""
    zoom = max(MIN_ZOOM, min(MAX_ZOOM, zoom))
    cell = WORLD_M / (256 * 2**zoom) * CELL_PX
    west, south, east, north = bbox
    area = (mercator_x(east) - mercator_x(west)) * (mercator_y(north) - mercator_y(south))
    if area / (cell * cell) > MAX_CELLS:
        cell = math.sqrt(area / MAX_CELLS)
    return cell


def view_too_wide(zoom: float, bbox: tuple[float, float, float, float]) -> bool:
    """Return true when the view gets no cells: the zoom is below MIN_ZOOM or the view is too wide."""
    return zoom < MIN_ZOOM or bbox[2] - bbox[0] >= MAX_VIEW_LON_DEG


def cell_range(bbox: tuple[float, float, float, float], cell: float) -> tuple[int, int, int, int]:
    """Return the cells that touch the view as cx0, cy0, cx1, cy1. The values cx1 and cy1 are not included.

    Each edge of the view moves outward to the cell grid. The result has one cell or more on each axis.
    """
    west, south, east, north = bbox
    cx0 = math.floor(mercator_x(west) / cell)
    cy0 = math.floor(mercator_y(south) / cell)
    cx1 = max(math.ceil(mercator_x(east) / cell), cx0 + 1)
    cy1 = max(math.ceil(mercator_y(north) / cell), cy0 + 1)
    return cx0, cy0, cx1, cy1


def search_box(cells: tuple[int, int, int, int], cell: float) -> tuple[float, float, float, float] | None:
    """Return the west, south, east, north box for the index filter. It contains each cell of the range.

    Return None when the box is MAX_VIEW_LON_DEG wide or wider.
    """
    cx0, cy0, cx1, cy1 = cells
    west = max(lon_of(cx0 * cell) - SEARCH_PAD_DEG, -180.0)
    east = min(lon_of(cx1 * cell) + SEARCH_PAD_DEG, 180.0)
    south = max(lat_of(cy0 * cell) - SEARCH_PAD_DEG, -MAX_SEARCH_LAT)
    north = min(lat_of(cy1 * cell) + SEARCH_PAD_DEG, MAX_SEARCH_LAT)
    if east - west >= MAX_VIEW_LON_DEG:
        return None
    return west, south, east, north


def percentile(sorted_values: list[float], q: float) -> float:
    """Return the q quantile (0 to 1) with linear interpolation. The list must not be empty."""
    if len(sorted_values) == 1:
        return sorted_values[0]
    pos = q * (len(sorted_values) - 1)
    low = math.floor(pos)
    high = min(low + 1, len(sorted_values) - 1)
    return sorted_values[low] + (sorted_values[high] - sorted_values[low]) * (pos - low)


def build_collection(rows: list[tuple[int, int, int, float]], cell: float, measure: str) -> dict[str, Any]:
    """Return the GeoJSON cells with the median, the count and t, and the legend values."""
    medians = sorted(float(r[3]) for r in rows)
    if medians:
        lo, hi = percentile(medians, 0.05), percentile(medians, 0.95)
    else:
        lo = hi = 0.0
    span = hi - lo
    features = []
    for cx, cy, n, median in rows:
        value = float(median)
        t = 0.5 if span <= 0 else max(0.0, min(1.0, (value - lo) / span))
        x0, y0, x1, y1 = cx * cell, cy * cell, (cx + 1) * cell, (cy + 1) * cell
        w, s, e, nn = (round(lon_of(x0), 6), round(lat_of(y0), 6), round(lon_of(x1), 6), round(lat_of(y1), 6))
        features.append(
            {
                "type": "Feature",
                "id": f"{cx}:{cy}",
                "geometry": {"type": "Polygon", "coordinates": [[[w, s], [e, s], [e, nn], [w, nn], [w, s]]]},
                "properties": {
                    "count": int(n),
                    "median": round(value, 2 if measure == "ppsf" else 0),
                    "t": round(t, 3),
                },
            }
        )
    return {
        "type": "FeatureCollection",
        "features": features,
        "legend": {
            "measure": measure,
            "label": MEASURES[measure],
            "unit": "USD" if measure == "price" else "USD per square foot",
            "low": round(lo, 2),
            "high": round(hi, 2),
            "cell_m": round(cell, 1),
            "min_count": MIN_COUNT,
        },
    }


@router.get("/heat/config")
async def heat_config(request: Request) -> dict:
    """Return the switch value and the measures of the layer."""
    async with get_pools(request).app.connection() as conn:
        enabled = await heat_enabled(conn)
    return {
        "enabled": enabled,
        "measures": [{"key": k, "label": v} for k, v in MEASURES.items()],
        "min_count": MIN_COUNT,
    }


class HeatSwitch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool


@router.put("/heat/config")
async def set_heat_config(
    request: Request, body: HeatSwitch, admin: Annotated[SessionInfo, Depends(require_admin)]
) -> dict:
    """Turn the layer on or off. Only the admin can do this."""
    async with get_pools(request).app.connection() as conn:
        await conn.execute(
            """
            INSERT INTO ops.setting (key, value, updated_at, updated_by) VALUES (%s, %s, now(), %s)
            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now(),
                                            updated_by = EXCLUDED.updated_by
            """,
            (SETTING_KEY, Jsonb(body.enabled), f"user:{admin.user_id}"),
        )
    return {"enabled": body.enabled}


@router.get("/heat.geojson")
async def heat_cells(
    request: Request,
    bbox: Annotated[str, Query(description="west,south,east,north")],
    zoom: Annotated[float, Query(ge=0, le=24)] = 11.0,
    measure: HeatMeasure = "price",
) -> Response:
    """Return the heat cells in the view as GeoJSON. Return 404 when the layer is off."""
    box = _bbox(bbox)
    assert box is not None
    cell = cell_size_m(zoom, box)
    cells = cell_range(box, cell)
    search = None if view_too_wide(zoom, box) else search_box(cells, cell)
    rows: list[tuple[int, int, int, float]] = []
    async with get_pools(request).app.connection() as conn:
        if not await heat_enabled(conn):
            raise HTTPException(status.HTTP_404_NOT_FOUND, OFF_TEXT)
        # A view that is too wide gets no cells. The query does not run.
        if search is not None:
            cur = await conn.execute(
                _CELLS_SQL,
                {
                    "measure": measure,
                    "min_sqft": MIN_SQFT,
                    "west": search[0],
                    "south": search[1],
                    "east": search[2],
                    "north": search[3],
                    "segment": SEARCH_SEGMENT_DEG,
                    "cell": cell,
                    "cx0": cells[0],
                    "cy0": cells[1],
                    "cx1": cells[2],
                    "cy1": cells[3],
                    "min_count": MIN_COUNT,
                    "limit": MAX_CELLS * 2,
                },
            )
            rows = await cur.fetchall()
    return etag_response(request, build_collection(rows, cell, measure), GEOJSON_MEDIA_TYPE)
