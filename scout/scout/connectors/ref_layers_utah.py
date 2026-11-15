"""Utah reference layers (work package REF-01, proposal-data-first.md section 7.5, slc.md section 10).

Five connectors, one for each publisher. Each connector imports the layers of its source from
scout/data/ref_layers.yaml into core.ref_layer and core.ref_feature:

| Connector  | Layers |
|------------|--------|
| ref-fema   | FEMA NFHL flood zones (layer 28) |
| ref-ugs    | UGS Quaternary fault lines, surface fault rupture special study zones |
| ref-ugrc   | SGID liquefaction potential (Wasatch Front) |
| ref-ffsl   | FFSL high risk wildfire boundary (WUI) |
| ref-uta    | TRAX and FrontRunner lines and stations |

Each connector has its own provider row (off after install), core.source row and yearly schedule row
(migration 0370_ref_01_ref_layers.sql). One connector failure does not stop the other layers.

point_facts() reads the stored layers for one point. It sends no request.
Work package PC-5 builds the hazard flags of each listing on the same layer keys.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, ClassVar

from psycopg import AsyncConnection

from scout.connectors.ref_layers import ArcGISRefLayerConnector
from scout.ingest.registry import register_connector
from scout.jobs.kinds import register_schedule_kind

# Layer keys of scout/data/ref_layers.yaml that point_facts() reads.
FLOOD_LAYER = "fema_flood_zones"
FAULT_LAYER = "ugs_faults"
RUPTURE_LAYER = "ugs_fault_rupture_zones"
LIQUEFACTION_LAYER = "sgid_liquefaction"
WUI_LAYER = "ffsl_wildfire_wui"
TRAX_STATION_LAYER = "uta_trax_stations"
FRONTRUNNER_STATION_LAYER = "uta_frontrunner_stations"
POINT_LAYERS = (
    FLOOD_LAYER,
    FAULT_LAYER,
    RUPTURE_LAYER,
    LIQUEFACTION_LAYER,
    WUI_LAYER,
    TRAX_STATION_LAYER,
    FRONTRUNNER_STATION_LAYER,
)

# Liquefaction classes of the SGID layer, from low to high (slc.md 10.2).
LIQUEFACTION_CLASSES = ("VL", "L", "M", "H")
LIQUEFACTION_LABELS = {"VL": "Very low", "L": "Low", "M": "Moderate", "H": "High"}
FLOOD_UNKNOWN = "unknown"


class _UtahRefLayers(ArcGISRefLayerConnector):
    """Base of the Utah connectors. The key, the source slug and the provider key are equal."""

    key: ClassVar[str]


@register_connector
class FemaFloodZones(_UtahRefLayers):
    key = "ref-fema"
    source_slug = "ref-fema"
    provider_key = "ref-fema"


@register_connector
class UgsFaults(_UtahRefLayers):
    key = "ref-ugs"
    source_slug = "ref-ugs"
    provider_key = "ref-ugs"


@register_connector
class UgrcLiquefaction(_UtahRefLayers):
    key = "ref-ugrc"
    source_slug = "ref-ugrc"
    provider_key = "ref-ugrc"


@register_connector
class FfslWildfire(_UtahRefLayers):
    key = "ref-ffsl"
    source_slug = "ref-ffsl"
    provider_key = "ref-ffsl"


@register_connector
class UtaRail(_UtahRefLayers):
    key = "ref-uta"
    source_slug = "ref-uta"
    provider_key = "ref-uta"


UTAH_CONNECTORS: tuple[type[_UtahRefLayers], ...] = (
    FemaFloodZones,
    UgsFaults,
    UgrcLiquefaction,
    FfslWildfire,
    UtaRail,
)
# Schedule kind of each connector. Migration 0370 adds the schedule rows (off after install).
SCHEDULE_KINDS = {
    "ref_layers.fema": "ref-fema",
    "ref_layers.ugs": "ref-ugs",
    "ref_layers.ugrc": "ref-ugrc",
    "ref_layers.ffsl": "ref-ffsl",
    "ref_layers.uta": "ref-uta",
}
for _kind, _connector in SCHEDULE_KINDS.items():
    register_schedule_kind(_kind, _connector)


# ---------------------------------------------------------------- point lookup


@dataclass(frozen=True)
class NearestStation:
    """The nearest station of a station layer."""

    name: str | None
    distance_m: float


@dataclass(frozen=True)
class PointFacts:
    """Reference values at one point. None means "unknown".

    A value is unknown when the layer has no complete import, or the point is outside the import box.
    Inside the box, no flood polygon gives "unknown" (not zone X). No liquefaction polygon gives None.
    No rupture zone and no wildfire polygon give False.
    """

    flood_zone: str
    flood_zone_subtype: str | None
    flood_sfha: bool | None
    liquefaction_class: str | None
    fault_rupture_zone: bool | None
    fault_distance_m: float | None
    wildfire_wui: bool | None
    nearest_trax_station: NearestStation | None
    nearest_frontrunner_station: NearestStation | None

    @property
    def liquefaction_label(self) -> str | None:
        return None if self.liquefaction_class is None else LIQUEFACTION_LABELS[self.liquefaction_class]


# The f-strings below insert only the constant _POINT. Each value goes in as a query parameter.
_POINT = "ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography"

_COVERAGE_SQL = f"""
SELECT key, (imported_at IS NOT NULL AND import_extent IS NOT NULL AND ST_Intersects(import_extent, {_POINT}))
  FROM core.ref_layer
 WHERE key = ANY (%(keys)s)
"""  # noqa: S608

_INSIDE_SQL = f"""
SELECT properties
  FROM core.ref_feature
 WHERE layer_key = %(layer)s AND hidden_at IS NULL AND ST_Intersects(geom, {_POINT})
 ORDER BY id
"""  # noqa: S608

_NEAREST_SQL = f"""
SELECT name, ST_Distance(geom, {_POINT})
  FROM core.ref_feature
 WHERE layer_key = %(layer)s AND hidden_at IS NULL
 ORDER BY geom <-> {_POINT}
 LIMIT 1
"""  # noqa: S608


def _check_point(lon: float, lat: float) -> None:
    if not (math.isfinite(lon) and math.isfinite(lat) and -180 <= lon <= 180 and -90 <= lat <= 90):
        raise ValueError("The point must have a longitude from -180 to 180 and a latitude from -90 to 90.")


def pick_flood_zone(rows: list[dict[str, Any]]) -> tuple[str, str | None, bool | None]:
    """Return the zone, the subtype and the SFHA flag of the flood polygons at a point.

    A special flood hazard area (SFHA_TF = T) wins over each other polygon. No polygon gives "unknown".
    """
    zones = [r for r in rows if isinstance(r.get("FLD_ZONE"), str) and r["FLD_ZONE"].strip()]
    if not zones:
        return FLOOD_UNKNOWN, None, None
    zones.sort(key=lambda r: (r.get("SFHA_TF") != "T", r["FLD_ZONE"]))
    best = zones[0]
    sfha = best.get("SFHA_TF")
    return (
        best["FLD_ZONE"].strip(),
        best.get("ZONE_SUBTY"),
        True if sfha == "T" else False if sfha == "F" else None,
    )


def pick_liquefaction(rows: list[dict[str, Any]]) -> str | None:
    """Return the highest liquefaction class of the polygons at a point, or None."""
    found = [r.get("RelativeHazard") for r in rows]
    ranked = [c for c in found if c in LIQUEFACTION_CLASSES]
    if not ranked:
        return None
    return max(ranked, key=LIQUEFACTION_CLASSES.index)


async def point_facts(conn: AsyncConnection, lon: float, lat: float) -> PointFacts:
    """Read the reference values at one point from core.ref_feature. The function sends no request."""
    _check_point(lon, lat)
    base = {"lon": lon, "lat": lat}
    cur = await conn.execute(_COVERAGE_SQL, {**base, "keys": list(POINT_LAYERS)})
    covered = {str(k): bool(v) for k, v in await cur.fetchall()}

    async def inside(layer: str) -> list[dict[str, Any]] | None:
        if not covered.get(layer):
            return None
        rows = await (await conn.execute(_INSIDE_SQL, {**base, "layer": layer})).fetchall()
        return [r[0] for r in rows]

    async def nearest(layer: str) -> NearestStation | None:
        if not covered.get(layer):
            return None
        row = await (await conn.execute(_NEAREST_SQL, {**base, "layer": layer})).fetchone()
        return None if row is None else NearestStation(name=row[0], distance_m=float(row[1]))

    flood = await inside(FLOOD_LAYER)
    zone, subtype, sfha = pick_flood_zone(flood) if flood is not None else (FLOOD_UNKNOWN, None, None)
    liquefaction = await inside(LIQUEFACTION_LAYER)
    rupture = await inside(RUPTURE_LAYER)
    wui = await inside(WUI_LAYER)
    fault = await nearest(FAULT_LAYER)
    return PointFacts(
        flood_zone=zone,
        flood_zone_subtype=subtype,
        flood_sfha=sfha,
        liquefaction_class=pick_liquefaction(liquefaction) if liquefaction is not None else None,
        fault_rupture_zone=None if rupture is None else bool(rupture),
        fault_distance_m=None if fault is None else fault.distance_m,
        wildfire_wui=None if wui is None else bool(wui),
        nearest_trax_station=await nearest(TRAX_STATION_LAYER),
        nearest_frontrunner_station=await nearest(FRONTRUNNER_STATION_LAYER),
    )
