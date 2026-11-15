"""Optional map layers: crime, air quality and weather (work package OPT-LAYERS, PLAN.md section 13.9).

Routes:
- GET /api/optional-layers                          the layers that are on, with style and attribution.
- GET /api/optional-layers/{key}/features.geojson   the features of one layer. Query: bbox (optional).

Rules:
- Each route needs a full session. The app sends no outbound request here. It reads core.ref_layer and
  core.ref_feature only. The worker fills these tables (scout.connectors.optional).
- Each layer has its own provider switch (jobs.provider.enabled). The switch is off after install.
  The admin changes it on the Jobs page. With the switch off, the layer is not in the list and the
  feature route returns 404. The stored features stay in the database.
- A layer with no import yet (no core.ref_layer row) is not in the list.
- A hidden feature never shows. Each response passes the output filter.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response, status
from psycopg.rows import dict_row

from scout.api.read import GEOJSON_MEDIA_TYPE, _bbox, etag_response
from scout.auth.deps import check_change, get_pools, require_user

router = APIRouter(
    prefix="/api", tags=["optional-layers"], dependencies=[Depends(require_user), Depends(check_change)]
)

#: Layer key -> (kind, provider key). Keep it equal to the connectors of scout.connectors.optional.
#: A test compares the two lists.
LAYERS: dict[str, tuple[str, str]] = {
    "crime_boise": ("crime", "opt-crime-boise"),
    "air_quality": ("air", "airnow"),
    "weather_forecast": ("weather", "nws-weather"),
}
MAX_FEATURES = 5000
OFF_TEXT = "The layer is off or does not exist. The admin can turn on its provider on the Jobs page."

LayerKey = Annotated[str, Path(pattern=r"^[a-z][a-z0-9_]{0,63}$")]

_LIST_SQL = """
SELECT l.key, l.name, l.attribution, l.note, l.map_style AS style, l.feature_count,
       to_char(l.imported_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"') AS imported_at
  FROM core.ref_layer l
  JOIN core.source s ON s.id = l.source_id
  JOIN jobs.provider p ON p.key = s.provider_key
 WHERE l.key = ANY (%(keys)s) AND l.enabled AND p.enabled AND p.key = ANY (%(providers)s)
 ORDER BY l.key
"""

_ON_SQL = """
SELECT 1
  FROM core.ref_layer l
  JOIN core.source s ON s.id = l.source_id
  JOIN jobs.provider p ON p.key = s.provider_key
 WHERE l.key = %(key)s AND l.enabled AND p.enabled AND p.key = %(provider)s
"""

_FEATURES_SQL = """
SELECT json_build_object(
         'type', 'FeatureCollection',
         'features', coalesce(json_agg(json_build_object(
           'type', 'Feature',
           'id', f.id,
           'geometry', ST_AsGeoJSON(f.geom::geometry, 6)::json,
           'properties', f.properties || jsonb_build_object('name', f.name)) ORDER BY f.id), '[]'::json))
  FROM (
    SELECT id, name, geom, properties
      FROM core.ref_feature
     WHERE layer_key = %(key)s AND hidden_at IS NULL
       AND (%(all)s OR geom && ST_MakeEnvelope(%(west)s, %(south)s, %(east)s, %(north)s, 4326)::geography)
     ORDER BY id DESC
     LIMIT %(limit)s
  ) f
"""


@router.get("/optional-layers")
async def optional_layers(request: Request) -> dict[str, Any]:
    """Return each optional layer that is on and has data."""
    async with get_pools(request).app.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            _LIST_SQL, {"keys": list(LAYERS), "providers": [provider for _, provider in LAYERS.values()]}
        )
        rows = await cur.fetchall()
    layers = [{**row, "kind": LAYERS[row["key"]][0]} for row in rows]
    return {"layers": layers}


@router.get("/optional-layers/{key}/features.geojson")
async def optional_layer_features(
    request: Request,
    key: LayerKey,
    bbox: Annotated[str | None, Query(description="west,south,east,north")] = None,
) -> Response:
    """Return the features of one optional layer as GeoJSON. Return 404 when the layer is off."""
    entry = LAYERS.get(key)
    if entry is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, OFF_TEXT)
    box = _bbox(bbox)
    west, south, east, north = box or (0.0, 0.0, 0.0, 0.0)
    async with get_pools(request).app.connection() as conn:
        cur = await conn.execute(_ON_SQL, {"key": key, "provider": entry[1]})
        if await cur.fetchone() is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, OFF_TEXT)
        cur = await conn.execute(
            _FEATURES_SQL,
            {
                "key": key,
                "all": box is None,
                "west": west,
                "south": south,
                "east": east,
                "north": north,
                "limit": MAX_FEATURES,
            },
        )
        row = await cur.fetchone()
    payload = row[0] if row else {"type": "FeatureCollection", "features": []}
    return etag_response(request, payload, GEOJSON_MEDIA_TYPE)
