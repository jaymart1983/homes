"""ArcGIS REST query client of the area report (work package AI-3).

Sources: subsystem-area-intel.md sections 3.2 to 3.4, 8.1, 8.2 and row AI-3.

The client sends the query requests of one core.gis_layer row and returns the filtered features with one
outcome. The outcome values are the CHECK values of core.listing_report_layer.outcome.

Query modes (design section 3.3):
- radius: the features within a distance of the listing point. distance in statute miles, 1 mile or less.
  Line and polygon layers also send maxAllowableOffset=0.0001 and geometryPrecision=5.
- point: the features that contain the exact listing point (future land use, zoning, parcel, districts).
- apn: the features whose id field equals the parcel number.
- envelope: the features that intersect a box. Line and polygon layers send maxAllowableOffset.

Rules:
1. A client rule refuses a distance query to a host that ignores the distance parameter
   (apps.saltlakecounty.gov, measured in design section 3.3). The request does not leave.
2. ArcGIS can return an error object with HTTP 200. The client reads it and gives the outcome "error".
3. When a response has exceededTransferLimit true, the client sends the next page with resultOffset.
   It sends 3 pages or fewer for each query (design value). When more records remain after the last page,
   the outcome is "truncated" and the result holds the count of the received features.
   A failed later page (for example a server that refuses paging) also gives "truncated".
   The client drops a feature that an earlier page of the same query already gave. A page with features
   and no new feature stops the query with "truncated" (a server that ignores resultOffset).
4. The client drops each field that is not in the out_fields allowlist. For a layer with out_fields "*",
   it drops each field that matches a strip_fields pattern. Then it keeps only the fields of the keep
   list of the layer (keep_fields, or WILDCARD_KEEP_FIELDS, plus the id field). A wildcard layer with no
   keep list keeps only its id field. In both cases the client drops each field that looks
   like a personal field (owner, care-of, applicant, contact, phone, e-mail, staff). It does this before
   the function returns, so no personal field reaches raw.record or a log.
5. Each request goes through an ArcgisHttp. EgressArcgisHttp sends it through scout.egress:
   GatedHttp (switches, block rule) -> the given client (budget, allowlist, path prefixes, gap, ledger).
   The egress client refuses a path outside the path prefixes of the provider row before any DNS query.
6. An optional RequestCap limits the requests of one report for each host (design section 8.2 item 6).

This module imports no HTTP library. It sends no request itself.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from fnmatch import fnmatchcase
from typing import Any, Protocol
from urllib.parse import urlsplit

from psycopg_pool import AsyncConnectionPool

from scout.egress.allowlist import EgressDenied
from scout.egress.budget import BudgetExceeded, RunCreditLimitExceeded
from scout.egress.deny import is_egress_denied_host
from scout.egress.http import EgressNetworkError
from scout.ingest.gate import EgressClient, GatedHttp
from scout.ingest.provider_state import (
    GlobalPauseOn,
    NetworkNotAllowed,
    ProviderBlocked,
    ProviderDisabled,
    SendRefused,
)
from scout.records.gis_layers_seed import FIELD_RE, LAYER_URL_RE, PERSONAL_FIELD_RE, STRIP_RE

log = logging.getLogger(__name__)

# Design values (subsystem-area-intel.md sections 3.3, 3.4 and 8.2).
MAX_PAGES = 3
MAX_OFFSET_DEG = "0.0001"
LINE_PRECISION = "5"
EXACT_PRECISION = "7"
METERS_PER_MILE = 1609.344
MAX_RADIUS_M = METERS_PER_MILE
# The radius of core.listing_report.radius_m (100 m to 1,609 m) rounds to whole meters.
RADIUS_TOLERANCE_M = 0.5
HOST_REQUEST_CAP = 12
# A box larger than this is a wrong query. The yearly parcel point import (AI-9) uses smaller boxes.
MAX_ENVELOPE_DEG = 2.0
MAX_TEXT = 4000
MAX_ERROR_TEXT = 300
M_PER_DEG_LAT = 110_574.0
M_PER_DEG_LON = 111_320.0

# Hosts that ignore the distance parameter (design section 3.3, measured on 2026-11-14).
NO_DISTANCE_HOSTS = frozenset({"apps.saltlakecounty.gov"})
# A parcel number for the where clause. Letters, digits and dashes only, so no quote or SQL text can pass.
# The dash form is for layers such as slc_bldg_permits (ParcelNumber 15-13-428-019-0000).
APN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,39}$")

# Keep lists of the layers with out_fields "*" (design section 5.1). The key is the layer key.
# A new field of the server does not pass, so a new or renamed owner field cannot reach raw.record.
# The catalog (core.gis_layer) has no keep list column. A catalog value keep_fields replaces this list.
WILDCARD_KEEP_FIELDS: Mapping[str, tuple[str, ...]] = {
    # Row P6.
    "slc_parcels": (
        "PARCEL_PIN",
        "UNIT",
        "ZONING",
        "OVERLAYS",
        "OVDIST1",
        "OVDIST2",
        "OVDIST3",
        "OVDIST4",
        "Landmark_Site",
        "FP100YR",
        "WUI",
        "COMCOUNCIL",
        "CITYCOUNCIL",
        "PLAN_AREA",
        "CPP_AREA",
        "SUBDIVISION",
        "BLOCK",
        "Lot",
        "LEGAL_DESC",
        "ModDate",
    ),
}

MODES = ("radius", "point", "apn", "envelope")
GEOMETRY_TYPES = ("point", "line", "polygon")
OUTCOMES = ("ok", "empty", "error", "truncated", "cached", "off", "denied", "blocked", "budget")
BLOCK_STATUSES = frozenset({403, 429})

Params = list[tuple[str, str]]


class ArcgisRuleError(ValueError):
    """A client rule refuses the query. The request does not leave."""


# Layer ------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ArcgisLayer:
    """The query values of one core.gis_layer row."""

    key: str
    provider_key: str
    url: str
    out_fields: tuple[str, ...]
    strip_fields: tuple[str, ...] = ()
    geometry_type: str | None = None
    where_filter: str | None = None
    id_field: str | None = None
    # The keep list of a wildcard layer. None means the list of WILDCARD_KEEP_FIELDS for the layer key.
    keep_fields: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        if not LAYER_URL_RE.fullmatch(self.url):
            raise ValueError(
                f"Layer {self.key}: the URL must be https and end with MapServer or FeatureServer "
                "and a layer id."
            )
        if is_egress_denied_host(self.host):
            raise ValueError(f"Layer {self.key}: the host {self.host} is on the deny list.")
        if self.geometry_type is not None and self.geometry_type not in GEOMETRY_TYPES:
            raise ValueError(f"Layer {self.key}: the geometry type {self.geometry_type!r} is not known.")
        if not self.out_fields:
            raise ValueError(f"Layer {self.key}: the out_fields list is empty.")
        if "*" in self.out_fields:
            if len(self.out_fields) != 1 or not self.strip_fields:
                raise ValueError(
                    f"Layer {self.key}: the out_fields wildcard is permitted only alone "
                    "and only with strip_fields."
                )
        else:
            for name in self.out_fields:
                if not FIELD_RE.fullmatch(name):
                    raise ValueError(f"Layer {self.key}: the field name {name!r} is not valid.")
                if PERSONAL_FIELD_RE.search(name):
                    raise ValueError(
                        f"Layer {self.key}: the out_fields list names the personal field {name!r}."
                    )
        for pattern in self.strip_fields:
            if not STRIP_RE.fullmatch(pattern):
                raise ValueError(f"Layer {self.key}: the strip pattern {pattern!r} is not valid.")
        if self.id_field is not None and not FIELD_RE.fullmatch(self.id_field):
            raise ValueError(f"Layer {self.key}: the id field {self.id_field!r} is not valid.")
        if self.keep_fields is not None:
            if "*" not in self.out_fields:
                raise ValueError(
                    f"Layer {self.key}: keep_fields is only for a layer with the wildcard out_fields."
                )
            for name in self.keep_fields:
                if not FIELD_RE.fullmatch(name):
                    raise ValueError(f"Layer {self.key}: the keep field name {name!r} is not valid.")
                if PERSONAL_FIELD_RE.search(name):
                    raise ValueError(
                        f"Layer {self.key}: the keep_fields list names the personal field {name!r}."
                    )

    @property
    def host(self) -> str:
        return (urlsplit(self.url).hostname or "").lower()

    @property
    def query_url(self) -> str:
        return self.url + "/query"

    @property
    def wildcard(self) -> bool:
        return self.out_fields == ("*",)

    @property
    def keep_names(self) -> Mapping[str, str]:
        """Return the keep list of a wildcard layer: lower-case name to the name of the list.

        The list is keep_fields, or the list of WILDCARD_KEEP_FIELDS for the layer key, plus the id field.
        A wildcard layer with no keep list keeps only its id field.
        """
        names = self.keep_fields if self.keep_fields is not None else WILDCARD_KEEP_FIELDS.get(self.key, ())
        keep = {name.lower(): name for name in names}
        if self.id_field:
            keep.setdefault(self.id_field.lower(), self.id_field)
        return keep

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> ArcgisLayer:
        """Return the layer of one core.gis_layer row (a mapping with the column names).

        The id field of the apn mode is the source field of field_map.apn_raw, when it is a field name.
        The keep list of a wildcard layer is the row value keep_fields, when the row has it.
        """
        field_map = row.get("field_map") or {}
        if isinstance(field_map, str):
            field_map = json.loads(field_map)
        apn_source = field_map.get("apn_raw") if isinstance(field_map, Mapping) else None
        return cls(
            key=str(row["key"]),
            provider_key=str(row["provider_key"]),
            url=str(row["url"]),
            out_fields=tuple(row.get("out_fields") or ()),
            strip_fields=tuple(row.get("strip_fields") or ()),
            geometry_type=row.get("geometry_type"),
            where_filter=row.get("where_filter") or None,
            id_field=apn_source if isinstance(apn_source, str) else None,
            keep_fields=tuple(row["keep_fields"]) if row.get("keep_fields") else None,
        )


# Query ------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ArcgisQuery:
    """One query of a layer. Use the functions radius_query, point_query, apn_query and envelope_query."""

    mode: str
    lon: float | None = None
    lat: float | None = None
    radius_m: float | None = None
    apn: str | None = None
    id_field: str | None = None
    bbox: tuple[float, float, float, float] | None = None
    where: str | None = None
    return_geometry: bool = True
    return_centroid: bool = False
    page_size: int | None = None
    # True keeps the full shapes of a radius query or an envelope query (no maxAllowableOffset).
    # The parcel buffer query (AI-5) uses it, because a 10 m offset changes a lot polygon too much.
    exact: bool = False

    def __post_init__(self) -> None:
        if self.mode not in MODES:
            raise ValueError(f"The query mode {self.mode!r} is not known.")
        if self.page_size is not None and not 1 <= self.page_size <= 2000:
            raise ValueError("The page size must be 1 to 2,000.")


def _check_point(lon: float, lat: float) -> None:
    if not (isinstance(lon, int | float) and isinstance(lat, int | float)):
        raise ValueError("The point needs numeric coordinates.")
    if not (math.isfinite(lon) and -180.0 <= lon <= 180.0 and math.isfinite(lat) and -90.0 <= lat <= 90.0):
        raise ValueError("The point is not a valid WGS 84 coordinate.")


def radius_query(
    lon: float, lat: float, radius_m: float, *, where: str | None = None, exact: bool = False
) -> ArcgisQuery:
    """Return a query for the features within radius_m meters of the point. The maximum is 1 mile."""
    _check_point(lon, lat)
    if not (math.isfinite(radius_m) and 0 < radius_m <= MAX_RADIUS_M + RADIUS_TOLERANCE_M):
        raise ValueError("The radius must be more than 0 m and 1 mile (1,609 m) or less.")
    return ArcgisQuery("radius", lon=lon, lat=lat, radius_m=radius_m, where=where, exact=exact)


def point_query(lon: float, lat: float, *, return_geometry: bool = True) -> ArcgisQuery:
    """Return a query for the features that contain the exact point."""
    _check_point(lon, lat)
    return ArcgisQuery("point", lon=lon, lat=lat, return_geometry=return_geometry)


def apn_query(apn: str, *, id_field: str | None = None, return_geometry: bool = True) -> ArcgisQuery:
    """Return a query for the features whose id field equals the parcel number.

    id_field replaces the id field of the layer (for example PARCEL_NO of lehi_parcels).
    """
    if not isinstance(apn, str) or not APN_RE.fullmatch(apn):
        raise ValueError("The parcel number must have letters, digits and dashes only, 1 to 40 characters.")
    if id_field is not None and not FIELD_RE.fullmatch(id_field):
        raise ValueError(f"The id field {id_field!r} is not valid.")
    return ArcgisQuery("apn", apn=apn, id_field=id_field, return_geometry=return_geometry)


def envelope_query(
    bbox: tuple[float, float, float, float],
    *,
    where: str | None = None,
    return_geometry: bool = True,
    return_centroid: bool = False,
    page_size: int | None = None,
    exact: bool = False,
) -> ArcgisQuery:
    """Return a query for the features that intersect the box (xmin, ymin, xmax, ymax) in WGS 84."""
    xmin, ymin, xmax, ymax = bbox
    _check_point(xmin, ymin)
    _check_point(xmax, ymax)
    if not (xmin < xmax and ymin < ymax):
        raise ValueError("The box needs xmin < xmax and ymin < ymax.")
    if xmax - xmin > MAX_ENVELOPE_DEG or ymax - ymin > MAX_ENVELOPE_DEG:
        raise ValueError(f"The box is larger than {MAX_ENVELOPE_DEG} degrees.")
    return ArcgisQuery(
        "envelope",
        bbox=(float(xmin), float(ymin), float(xmax), float(ymax)),
        where=where,
        return_geometry=return_geometry,
        return_centroid=return_centroid,
        page_size=page_size,
        exact=exact,
    )


def envelope_around(lon: float, lat: float, half_m: float) -> tuple[float, float, float, float]:
    """Return the box (xmin, ymin, xmax, ymax) in degrees around the point, half_m meters to each side."""
    _check_point(lon, lat)
    if not (math.isfinite(half_m) and half_m > 0):
        raise ValueError("The half size of the box must be more than 0 m.")
    dlat = half_m / M_PER_DEG_LAT
    dlon = half_m / (M_PER_DEG_LON * max(math.cos(math.radians(lat)), 1e-6))
    return (lon - dlon, lat - dlat, lon + dlon, lat + dlat)


def _num(value: float) -> str:
    return f"{value:.7f}"


def _miles(radius_m: float) -> str:
    text = f"{radius_m / METERS_PER_MILE:.3f}".rstrip("0").rstrip(".")
    return text or "0.001"


def _where(layer: ArcgisLayer, query: ArcgisQuery) -> str:
    parts: list[str] = []
    if layer.where_filter:
        parts.append(layer.where_filter)
    if query.where:
        parts.append(query.where)
    if query.mode == "apn":
        id_field = query.id_field or layer.id_field
        if not id_field:
            raise ArcgisRuleError(f"Layer {layer.key} has no id field. An apn query is not possible.")
        parts.append(f"{id_field}='{query.apn}'")
    if not parts:
        return "1=1"
    if len(parts) == 1:
        return parts[0]
    return " AND ".join(f"({p})" for p in parts)


def build_params(layer: ArcgisLayer, query: ArcgisQuery, *, offset: int = 0) -> Params:
    """Return the query parameters of one page. This function sends no request.

    Raise ArcgisRuleError when a client rule refuses the query.
    """
    params: Params = []
    generalize = False
    if query.mode in ("radius", "point"):
        assert query.lon is not None and query.lat is not None
        params += [
            ("geometry", f"{_num(query.lon)},{_num(query.lat)}"),
            ("geometryType", "esriGeometryPoint"),
            ("inSR", "4326"),
            ("spatialRel", "esriSpatialRelIntersects"),
        ]
        if query.mode == "radius":
            assert query.radius_m is not None
            params += [("distance", _miles(query.radius_m)), ("units", "esriSRUnit_StatuteMile")]
            generalize = True
    elif query.mode == "envelope":
        assert query.bbox is not None
        params += [
            ("geometry", ",".join(_num(v) for v in query.bbox)),
            ("geometryType", "esriGeometryEnvelope"),
            ("inSR", "4326"),
            ("spatialRel", "esriSpatialRelIntersects"),
        ]
        generalize = True
    params += [
        ("where", _where(layer, query)),
        ("outFields", ",".join(layer.out_fields)),
        ("returnGeometry", "true" if query.return_geometry else "false"),
    ]
    if query.return_geometry or query.return_centroid:
        params.append(("outSR", "4326"))
    if query.return_geometry:
        if generalize and not query.exact and layer.geometry_type in ("line", "polygon"):
            params += [("maxAllowableOffset", MAX_OFFSET_DEG), ("geometryPrecision", LINE_PRECISION)]
        else:
            params.append(("geometryPrecision", EXACT_PRECISION))
    if query.return_centroid:
        params.append(("returnCentroid", "true"))
    if query.page_size is not None:
        params.append(("resultRecordCount", str(query.page_size)))
    if offset > 0:
        params.append(("resultOffset", str(offset)))
    params.append(("f", "json"))
    check_host_rule(layer.host, params)
    return params


def check_host_rule(host: str, params: Sequence[tuple[str, str]]) -> None:
    """Client rule: refuse a distance query to a host that ignores the distance parameter."""
    if host in NO_DISTANCE_HOSTS and any(name == "distance" for name, _ in params):
        raise ArcgisRuleError(
            f"The host {host} ignores the distance parameter. Use the exact point, the APN or an envelope."
        )


# Features ---------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ArcgisFeature:
    """One feature after the field filter. geometry is GeoJSON in WGS 84, or None."""

    attributes: Mapping[str, Any]
    geometry: Mapping[str, Any] | None = None
    object_id: str | None = None
    centroid: tuple[float, float] | None = None


def _personal(name: str) -> bool:
    return bool(PERSONAL_FIELD_RE.search(name))


def _stripped(name: str, patterns: Sequence[str]) -> bool:
    lower = name.lower()
    return any(fnmatchcase(lower, p.lower()) for p in patterns)


def _clean_value(value: Any) -> Any:
    """Trim the spaces of a text value. Change an empty text to None. Keep other values."""
    if isinstance(value, str):
        text = value.strip()
        return text[:MAX_TEXT] if text else None
    return value


def filter_attributes(layer: ArcgisLayer, attributes: Mapping[str, Any]) -> dict[str, Any]:
    """Return only the permitted fields of one feature.

    - An allowlist layer keeps the fields of out_fields, with the names of the allowlist. The compare
      ignores the case, because ArcGIS servers differ in the case of the field names.
    - A wildcard layer drops each field that matches a strip_fields pattern. Then it keeps only the
      fields of its keep list (ArcgisLayer.keep_names). The compare ignores the case.
      The result has the field names of the server.
    - A personal field never passes.
    """
    kept: dict[str, Any] = {}
    if layer.wildcard:
        keep = layer.keep_names
        for name, value in attributes.items():
            text = str(name)
            if _personal(text) or _stripped(text, layer.strip_fields):
                continue
            if text.lower() not in keep:
                continue
            kept[text] = _clean_value(value)
        return kept
    wanted = {f.lower(): f for f in layer.out_fields if not _personal(f)}
    for name, value in attributes.items():
        canonical = wanted.get(str(name).lower())
        if canonical is not None:
            kept[canonical] = _clean_value(value)
    return kept


def _xy(point: Any) -> tuple[float, float] | None:
    if not isinstance(point, list | tuple) or len(point) < 2:
        return None
    x, y = point[0], point[1]
    if not (isinstance(x, int | float) and isinstance(y, int | float)) or isinstance(x, bool):
        return None
    if not (math.isfinite(x) and math.isfinite(y)):
        return None
    return (float(x), float(y))


def _line(points: Any) -> list[tuple[float, float]]:
    if not isinstance(points, list):
        return []
    return [p for p in (_xy(item) for item in points) if p is not None]


def _closed(ring: list[tuple[float, float]]) -> list[tuple[float, float]] | None:
    if len(ring) < 3:
        return None
    if ring[0] != ring[-1]:
        ring = [*ring, ring[0]]
    return ring if len(ring) >= 4 else None


def _signed_area(ring: Sequence[tuple[float, float]]) -> float:
    """Return the signed area. A negative value means a clockwise ring (an ArcGIS outer ring)."""
    return sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(ring, ring[1:], strict=False)) / 2.0


def _inside(point: tuple[float, float], ring: Sequence[tuple[float, float]]) -> bool:
    x, y = point
    inside = False
    for (x1, y1), (x2, y2) in zip(ring, ring[1:], strict=False):
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def _polygons(rings: Any) -> list[list[list[tuple[float, float]]]]:
    """Group ArcGIS rings into polygons. Clockwise rings are outer rings. Other rings are holes.

    A hole that no outer ring contains becomes an outer ring (some servers do not keep the order).
    """
    if not isinstance(rings, list):
        return []
    closed = [r for r in (_closed(_line(item)) for item in rings) if r is not None]
    outers: list[list[list[tuple[float, float]]]] = []
    holes: list[list[tuple[float, float]]] = []
    for ring in closed:
        area = _signed_area(ring)
        if area == 0:
            continue
        if area < 0:
            outers.append([ring])
        else:
            holes.append(ring)
    for hole in holes:
        owner = next((poly for poly in outers if _inside(hole[0], poly[0])), None)
        if owner is None:
            outers.append([list(reversed(hole))])
        else:
            owner.append(hole)
    return outers


def _coords(ring: Sequence[tuple[float, float]]) -> list[list[float]]:
    return [[x, y] for x, y in ring]


def to_geojson(geometry: Any) -> dict[str, Any] | None:
    """Return the GeoJSON geometry of an ArcGIS JSON geometry in WGS 84, or None for an empty geometry.

    GeoJSON outer rings are counterclockwise and holes are clockwise (RFC 7946). ArcGIS uses the reverse.
    """
    if not isinstance(geometry, Mapping):
        return None
    if "x" in geometry:
        point = _xy([geometry.get("x"), geometry.get("y")])
        return {"type": "Point", "coordinates": list(point)} if point else None
    if "points" in geometry:
        points = _line(geometry.get("points"))
        return {"type": "MultiPoint", "coordinates": [list(p) for p in points]} if points else None
    if "paths" in geometry:
        paths = [p for p in (_line(item) for item in geometry.get("paths") or []) if len(p) >= 2]
        if not paths:
            return None
        if len(paths) == 1:
            return {"type": "LineString", "coordinates": _coords(paths[0])}
        return {"type": "MultiLineString", "coordinates": [_coords(p) for p in paths]}
    if "rings" in geometry:
        polygons = _polygons(geometry.get("rings"))
        if not polygons:
            return None
        # Reverse each ring: ArcGIS clockwise outer rings become GeoJSON counterclockwise outer rings.
        shapes = [[_coords(list(reversed(ring))) for ring in poly] for poly in polygons]
        if len(shapes) == 1:
            return {"type": "Polygon", "coordinates": shapes[0]}
        return {"type": "MultiPolygon", "coordinates": shapes}
    return None


# Responses --------------------------------------------------------------------------------------------------


class ArcgisResponseError(Exception):
    """One response gave no usable page. outcome is "error" or "blocked"."""

    def __init__(self, outcome: str, text: str, *, http_status: int | None = None) -> None:
        super().__init__(text)
        self.outcome = outcome
        self.text = text
        self.http_status = http_status


@dataclass(frozen=True)
class ArcgisPage:
    """The features of one response. exceeded is True when the server has more records.

    identities has one text for each feature, in the same order. The client uses it to find a feature
    that an earlier page already gave.
    """

    features: tuple[ArcgisFeature, ...]
    exceeded: bool
    identities: tuple[str, ...] = ()


def short_text(text: Any) -> str:
    """Return a short single-line text for an error. Remove each URL."""
    s = re.sub(r"https?://\S+", "[url]", str(text))
    return " ".join(s.split())[:MAX_ERROR_TEXT]


def _object_id(raw: Mapping[str, Any], id_name: Any) -> str | None:
    if not isinstance(id_name, str):
        return None
    for name, value in raw.items():
        if (
            str(name).lower() == id_name.lower()
            and isinstance(value, int | str)
            and not isinstance(value, bool)
        ):
            return str(value)
    return None


def _identity(item: Mapping[str, Any], object_id: str | None) -> str:
    """Return the identity of one feature of a response.

    The identity is the object id, when the response has it. If not, it is a hash of the full feature
    before the field filter. The hash is one-way, so no personal value stays in the identity.
    """
    if object_id is not None:
        return "oid:" + object_id
    text = json.dumps(item, sort_keys=True, separators=(",", ":"), default=str)
    return "sha:" + hashlib.sha256(text.encode()).hexdigest()


def parse_page(layer: ArcgisLayer, status_code: int, body: bytes) -> ArcgisPage:
    """Read one ArcGIS query response. Return the filtered features or raise ArcgisResponseError."""
    if status_code in BLOCK_STATUSES:
        raise ArcgisResponseError(
            "blocked", f"The server answered HTTP {status_code}.", http_status=status_code
        )
    if status_code != 200:
        raise ArcgisResponseError(
            "error", f"The server answered HTTP {status_code}.", http_status=status_code
        )
    try:
        data = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        raise ArcgisResponseError("error", "The body is not JSON.", http_status=status_code) from None
    if not isinstance(data, Mapping):
        raise ArcgisResponseError("error", "The JSON is not an object.", http_status=status_code)
    error = data.get("error")
    if error is not None:
        if isinstance(error, Mapping):
            code = error.get("code")
            text = short_text(error.get("message") or "")
            details = error.get("details")
            if isinstance(details, list) and details:
                text = short_text(f"{text} {' '.join(str(d) for d in details[:3])}")
            prefix = f"ArcGIS error {code}: " if isinstance(code, int) else "ArcGIS error: "
        else:
            prefix, text = "ArcGIS error: ", short_text(error)
        raise ArcgisResponseError("error", prefix + (text or "no message."), http_status=status_code)
    features = data.get("features")
    if not isinstance(features, list):
        raise ArcgisResponseError("error", "The JSON has no feature list.", http_status=status_code)
    id_name = data.get("objectIdFieldName")
    out: list[ArcgisFeature] = []
    identities: list[str] = []
    for item in features:
        if not isinstance(item, Mapping) or not isinstance(item.get("attributes"), Mapping):
            continue
        raw = item["attributes"]
        centroid = item.get("centroid")
        point = _xy([centroid.get("x"), centroid.get("y")]) if isinstance(centroid, Mapping) else None
        object_id = _object_id(raw, id_name)
        out.append(
            ArcgisFeature(
                attributes=filter_attributes(layer, raw),
                geometry=to_geojson(item.get("geometry")),
                object_id=object_id,
                centroid=point,
            )
        )
        identities.append(_identity(item, object_id))
    return ArcgisPage(tuple(out), data.get("exceededTransferLimit") is True, tuple(identities))


# HTTP -------------------------------------------------------------------------------------------------------


class ArcgisHttp(Protocol):
    """Sends one GET request to the query endpoint of a layer. Returns the status and the body bytes."""

    async def get(self, layer: ArcgisLayer, params: Sequence[tuple[str, str]]) -> tuple[int, bytes]: ...


def _body(response: Any) -> bytes:
    content = getattr(response, "content", None)
    return bytes(content) if isinstance(content, bytes | bytearray) else b""


class EgressArcgisHttp:
    """ArcgisHttp over scout.egress. It keeps one GatedHttp for each provider.

    client: an EgressHttpClient, or a BudgetedClient around it. The gate checks the provider switches
    before each request and applies the block rule (HTTP 403 or 429) after each response.
    """

    def __init__(self, pool: AsyncConnectionPool, client: EgressClient, *, run_id: int | None) -> None:
        self._pool = pool
        self._client = client
        self._run_id = run_id
        self._gates: dict[str, GatedHttp] = {}

    @property
    def requests_made(self) -> int:
        return sum(g.requests_made for g in self._gates.values())

    async def get(self, layer: ArcgisLayer, params: Sequence[tuple[str, str]]) -> tuple[int, bytes]:
        gate = self._gates.get(layer.provider_key)
        if gate is None:
            gate = GatedHttp(
                self._pool, provider_key=layer.provider_key, run_id=self._run_id, client=self._client
            )
            self._gates[layer.provider_key] = gate
        response = await gate.request("GET", layer.query_url, params=list(params))
        return response.status_code, _body(response)


@dataclass
class RequestCap:
    """The request limit of one report for each host (design section 8.2 item 6). Pages count too."""

    limit: int = HOST_REQUEST_CAP
    used: dict[str, int] = field(default_factory=dict)

    def take(self, host: str) -> bool:
        """Count one request for the host. Return False when the host has no request left."""
        count = self.used.get(host, 0)
        if count >= self.limit:
            return False
        self.used[host] = count + 1
        return True


# Result -----------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ArcgisResult:
    """The result of one layer query. outcome is a value of core.listing_report_layer.outcome."""

    layer_key: str
    outcome: str
    features: tuple[ArcgisFeature, ...] = ()
    pages: int = 0
    requests_made: int = 0
    http_status: int | None = None
    error_text: str | None = None
    duration_ms: int = 0
    fetched_at: datetime | None = None

    @property
    def item_count(self) -> int:
        return len(self.features)


def refusal_outcome(exc: BaseException) -> str:
    """Return the layer outcome of a refused request (the request did not leave)."""
    if isinstance(exc, EgressDenied):
        return "denied"
    if isinstance(exc, BudgetExceeded | RunCreditLimitExceeded):
        return "budget"
    if isinstance(exc, GlobalPauseOn | ProviderDisabled | NetworkNotAllowed):
        return "off"
    if isinstance(exc, SendRefused):
        # ProviderBlocked, ProviderPaused, ProviderSettingsInvalid and EgressBusy.
        return "error" if getattr(exc, "outcome", "") == "paused" else "blocked"
    return "error"


def _now() -> datetime:
    return datetime.now(UTC)


class ArcgisClient:
    """Sends the queries of the area report layers through an ArcgisHttp."""

    def __init__(
        self,
        http: ArcgisHttp,
        *,
        max_pages: int = MAX_PAGES,
        cap: RequestCap | None = None,
        clock: Callable[[], datetime] = _now,
    ) -> None:
        if max_pages < 1:
            raise ValueError("max_pages must be 1 or more.")
        self._http = http
        self._max_pages = max_pages
        self._cap = cap
        self._clock = clock

    async def query(self, layer: ArcgisLayer, query: ArcgisQuery) -> ArcgisResult:
        """Send the pages of one query. Return the result. This method raises no egress refusal."""
        started = time.monotonic()
        features: list[ArcgisFeature] = []
        # The identities of the features of the earlier pages. The client drops a repeated feature.
        seen: set[str] = set()
        # The count of the features that the server sent. It is the offset of the next page.
        received = 0
        pages = 0
        requests = 0
        status: int | None = None
        fetched_at: datetime | None = None

        def result(outcome: str, text: str | None = None, http_status: int | None = None) -> ArcgisResult:
            return ArcgisResult(
                layer_key=layer.key,
                outcome=outcome,
                features=tuple(features),
                pages=pages,
                requests_made=requests,
                http_status=http_status if http_status is not None else status,
                error_text=text,
                duration_ms=int((time.monotonic() - started) * 1000),
                fetched_at=fetched_at,
            )

        try:
            build_params(layer, query)
        except ArcgisRuleError as exc:
            log.warning("Layer %s: a client rule refused the query. %s", layer.key, exc)
            return result("denied", str(exc))

        while True:
            if self._cap is not None and not self._cap.take(layer.host):
                text = (
                    f"The report reached the limit of {self._cap.limit} requests for the host {layer.host}."
                )
                return result("budget", text)
            params = build_params(layer, query, offset=received)
            try:
                status, body = await self._http.get(layer, params)
            except EgressNetworkError as exc:
                requests += 1
                text = f"Page {pages + 1}: {type(exc).__name__}: {short_text(exc)}"
                log.warning("Layer %s: the request failed. %s", layer.key, text)
                return result("truncated" if pages else "error", text, None)
            except ProviderBlocked as exc:
                # The gate raises this error after a response with HTTP 403 or 429. The request left.
                requests += 1
                fetched_at = self._clock()
                text = f"Page {pages + 1}: the server answered HTTP 403 or 429. {short_text(exc)}"
                log.warning("Layer %s: %s", layer.key, text)
                return result("blocked", text, None)
            except (EgressDenied, SendRefused, RunCreditLimitExceeded) as exc:
                outcome = refusal_outcome(exc)
                text = f"Page {pages + 1}: the request did not leave. {type(exc).__name__}: {short_text(exc)}"
                log.warning("Layer %s: %s", layer.key, text)
                return result(outcome, text, None)
            requests += 1
            fetched_at = self._clock()
            try:
                page = parse_page(layer, status, body)
            except ArcgisResponseError as exc:
                log.warning("Layer %s, page %s: %s", layer.key, pages + 1, exc.text)
                if exc.outcome == "blocked" or not pages:
                    return result(exc.outcome, exc.text, exc.http_status)
                # A later page failed. The earlier pages stay. Some servers refuse paging.
                return result("truncated", f"Page {pages + 1} failed: {exc.text}", exc.http_status)
            pages += 1
            received += len(page.features)
            # Compare only with the earlier pages. Two equal rows in one page are two records.
            identities = page.identities or tuple(f"row:{pages}:{i}" for i in range(len(page.features)))
            new = [f for f, ident in zip(page.features, identities, strict=True) if ident not in seen]
            seen.update(identities)
            features.extend(new)
            if page.features and not new and pages > 1:
                text = (
                    f"The server does not page. Page {pages} repeated the features of the earlier pages. "
                    f"The result holds {len(features)} features."
                )
                log.warning("Layer %s: %s", layer.key, text)
                return result("truncated", text)
            if not page.exceeded:
                return result("ok" if features else "empty")
            if pages >= self._max_pages or not page.features:
                text = (
                    f"The layer has more records after {pages} pages. "
                    f"The result holds {len(features)} features."
                )
                return result("truncated", text)
