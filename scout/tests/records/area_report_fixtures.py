"""Synthetic ArcGIS features for the area report tests (work package AI-4).

Each value is made for the tests. No file of a real layer is the source, so no personal field can occur.
The field names follow scout/data/gis_layers.yaml.
"""

from __future__ import annotations

import math
from datetime import UTC, date, datetime
from typing import Any

from scout.connectors.arcgis import ArcgisFeature

# Fixture listing of the acceptance checks (Salt Lake City).
SLC_LON, SLC_LAT = -111.8931668, 40.7319291
# A point on Main Street in Lehi.
LEHI_LON, LEHI_LAT = -111.8508, 40.3880
# A point in downtown Boise.
BOISE_LON, BOISE_LAT = -116.2023, 43.6150

M_PER_DEG_LAT = 111_045.0
UDOT_STATEWIDE_PINS = (18818, 18819)
UDOT_LOCAL_PINS = (15680, 16392, 17471, 19854, 20013)
UDOT_SEGMENTS = 765


def epoch_ms(day: date) -> int:
    """Return the ArcGIS date value (milliseconds) of midnight UTC of the day."""
    return int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp() * 1000)


def north_of(lon: float, lat: float, meters: float) -> tuple[float, float]:
    """Return the point that is the given distance north of the point."""
    return (lon, lat + meters / M_PER_DEG_LAT)


def point(lon: float, lat: float) -> dict[str, Any]:
    return {"type": "Point", "coordinates": [lon, lat]}


def line(lon: float, lat: float, meters_north: float, length_m: float = 40.0) -> dict[str, Any]:
    """Return a short west-east line whose nearest part is meters_north of the point."""
    x, y = north_of(lon, lat, meters_north)
    dx = length_m / (111_320.0 * math.cos(math.radians(lat)))
    return {"type": "LineString", "coordinates": [[x, y], [x + dx, y]]}


def square(lon: float, lat: float, half_m: float = 30.0) -> dict[str, Any]:
    """Return a square polygon around the point (GeoJSON, counterclockwise)."""
    dy = half_m / M_PER_DEG_LAT
    dx = half_m / (111_320.0 * math.cos(math.radians(lat)))
    ring = [
        [lon - dx, lat - dy],
        [lon + dx, lat - dy],
        [lon + dx, lat + dy],
        [lon - dx, lat + dy],
        [lon - dx, lat - dy],
    ]
    return {"type": "Polygon", "coordinates": [ring]}


def feature(attributes: dict[str, Any], geometry: dict[str, Any] | None = None) -> ArcgisFeature:
    return ArcgisFeature(attributes=attributes, geometry=geometry)


def udot_features(lon: float = SLC_LON, lat: float = SLC_LAT) -> list[ArcgisFeature]:
    """Return 765 UDOT segments of 7 pins. 2 pins are statewide programs (deny list)."""
    pins = (*UDOT_STATEWIDE_PINS, *UDOT_LOCAL_PINS)
    out: list[ArcgisFeature] = []
    for n in range(UDOT_SEGMENTS):
        pin = pins[n % len(pins)]
        out.append(
            feature(
                {
                    "pin": pin,
                    "pin_desc": f"Project {pin}",
                    "public_desc": f"Road work of project {pin}.",
                    "pin_stat_nm": "Under Construction",
                    "proj_typ_nm": "Preservation",
                    "forecast_st_yr": 2026,
                    "projected_start_date": epoch_ms(date(2026, 4, 1)),
                    "est_compl_dat": epoch_ms(date(2027, 10, 1)),
                    "substantially_complete_date": None,
                    "project_value": 1_250_000.0 + pin,
                    "cnty_name": "SALT LAKE",
                    "route_id": "0089P",
                },
                line(lon, lat, 200.0 + (n % 50) * 20.0),
            )
        )
    return out


def arcgis_json(features: list[ArcgisFeature], *, exceeded: bool = False) -> dict[str, Any]:
    """Return an ArcGIS query response body with the features (Esri JSON geometry)."""
    rows = []
    for item in features:
        row: dict[str, Any] = {"attributes": dict(item.attributes)}
        geom = item.geometry
        if geom is not None:
            if geom["type"] == "Point":
                row["geometry"] = {"x": geom["coordinates"][0], "y": geom["coordinates"][1]}
            elif geom["type"] == "LineString":
                row["geometry"] = {"paths": [geom["coordinates"]]}
            elif geom["type"] == "Polygon":
                # Esri outer rings are clockwise. GeoJSON outer rings are counterclockwise.
                row["geometry"] = {"rings": [list(reversed(ring)) for ring in geom["coordinates"]]}
            else:
                raise ValueError(f"The fixture has no Esri form for {geom['type']}.")
        rows.append(row)
    body: dict[str, Any] = {"features": rows}
    if exceeded:
        body["exceededTransferLimit"] = True
    return body
