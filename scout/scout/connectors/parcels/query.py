"""ArcGIS REST query helpers for the parcel layers (work package PC-4).

Sources: subsystem-property-context.md sections 5.1 and 5.3, subsystem-area-intel.md section 3.3.

Rules:
- The attribute query uses where=<id field>='<apn>'. The APN must be normalized (A to Z and 0 to 9 only).
  Thus no quote or SQL text from a listing can reach the where clause.
- The point query states inSR=4326 and spatialRel=esriSpatialRelIntersects. It sends no box.
- The buffer query sends distance and units=esriSRUnit_Meter. A host that ignores distance
  (apps.saltlakecounty.gov) gets an envelope instead. The caller then keeps only the parcels within the
  buffer distance. A client rule refuses a distance query to apps.saltlakecounty.gov.
- ArcGIS can return an error object with HTTP 200. parse_response() reads it and raises ParcelQueryError.
- No out_fields list can name an owner, care-of, applicant or contact field. The response filter keeps
  only the fields of the layer allowlist. It also drops each field that looks like an owner field.

This module sends no request. It opens no network connection.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

# Fields with personal data (the same pattern as the check on core.gis_layer.out_fields of AI-1).
OWNER_FIELD_RE = re.compile(r"owner|own_|care_|applicant|contact|phone|e_?mail|mgr", re.I)
# The host that ignores the distance parameter (subsystem-area-intel.md section 3.3, measured).
NO_DISTANCE_HOSTS = frozenset({"apps.saltlakecounty.gov"})
APN_RE = re.compile(r"^[A-Z0-9]{1,32}$")
# A parcel query at one point never needs more rows. More rows mean a wrong query.
MAX_FEATURES = 200
# Meters for each degree of latitude, and for each degree of longitude at the equator.
M_PER_DEG_LAT = 110_574.0
M_PER_DEG_LON = 111_320.0
MAX_TEXT = 300

Params = list[tuple[str, str]]
Ring = tuple[tuple[float, float], ...]


class ParcelQueryError(Exception):
    """A parcel layer query did not give a usable answer.

    kind is one of:
    - arcgis_error: the body has an ArcGIS error object (also with HTTP 200).
    - http_status: the HTTP status is not 200.
    - bad_json: the body is not JSON.
    - bad_response: the JSON has no feature list, or too many features.
    - refused: the egress rules refused the request. The request did not leave.
    - network: the request left, but no complete response arrived.
    """

    STORED_KINDS = frozenset({"arcgis_error", "http_status", "bad_json", "bad_response"})

    def __init__(
        self,
        layer_key: str,
        kind: str,
        detail: str,
        *,
        http_status: int | None = None,
        code: int | None = None,
    ) -> None:
        super().__init__(f"Parcel layer {layer_key}: {kind}. {detail}")
        self.layer_key = layer_key
        self.kind = kind
        self.detail = detail
        self.http_status = http_status
        self.code = code

    @property
    def response_error(self) -> bool:
        """True when the request left and the server gave an answer. Only these errors are stored."""
        return self.kind in self.STORED_KINDS

    def as_payload(self) -> dict[str, Any]:
        """Return the error as a JSON object for raw.record. It holds no URL and no query value."""
        return {
            "layer": self.layer_key,
            "kind": self.kind,
            "detail": self.detail,
            "http_status": self.http_status,
            "code": self.code,
        }


@dataclass(frozen=True)
class Feature:
    """One feature of a response, after the field filter. rings is None when the query had no geometry."""

    attributes: Mapping[str, Any]
    rings: tuple[Ring, ...] | None = None


@dataclass(frozen=True)
class QueryResult:
    """The features of one response. exceeded is True when the server had more rows than it sent."""

    features: tuple[Feature, ...]
    exceeded: bool = False


# Field lists ---------------------------------------------------------------------------------------------


def owner_fields(fields: Iterable[str]) -> list[str]:
    """Return each field name that looks like an owner, care-of, applicant or contact field."""
    return [f for f in fields if OWNER_FIELD_RE.search(f)]


def check_out_fields(fields: Sequence[str], *, allow_wildcard: bool = False) -> None:
    """Raise ValueError for an empty list, an owner field, or a wildcard that is not permitted."""
    if not fields:
        raise ValueError("The out_fields list is empty.")
    bad = owner_fields(fields)
    if bad:
        raise ValueError(f"The out_fields list names owner or contact fields: {bad}. Remove them.")
    if "*" in fields and (not allow_wildcard or len(fields) != 1):
        raise ValueError(
            "The out_fields wildcard is permitted only alone and only for a layer with a strip rule."
        )
    for f in fields:
        if f != "*" and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", f):
            raise ValueError(f"The field name {f!r} is not a valid ArcGIS field name.")


def _clean_value(value: Any) -> Any:
    """Trim the spaces of a text value. Change an empty text to None. Keep other values."""
    if isinstance(value, str):
        text = value.strip()
        return text[:MAX_TEXT] if text else None
    return value


def keep_attributes(attributes: Mapping[str, Any], keep_fields: Sequence[str]) -> dict[str, Any]:
    """Return only the allowlisted fields, with the names of the allowlist.

    The compare ignores the case of the field names, because ArcGIS servers differ in the case.
    A field that looks like an owner field never passes, also when an allowlist names it by mistake.
    """
    wanted = {f.lower(): f for f in keep_fields if not OWNER_FIELD_RE.search(f)}
    kept: dict[str, Any] = {}
    for name, value in attributes.items():
        canonical = wanted.get(str(name).lower())
        if canonical is not None:
            kept[canonical] = _clean_value(value)
    return kept


# Query parameters ----------------------------------------------------------------------------------------


def _coord(value: float, low: float, high: float, name: str) -> str:
    if not (math.isfinite(value) and low <= value <= high):
        raise ValueError(f"The {name} value is not a valid WGS 84 coordinate.")
    return f"{value:.7f}"


def check_apn(apn_norm: str) -> str:
    """Return the APN when it is a normalized APN. Raise ValueError for each other value."""
    if not isinstance(apn_norm, str) or not APN_RE.fullmatch(apn_norm):
        raise ValueError(
            "The APN for an attribute query must be normalized: A to Z and 0 to 9, 1 to 32 characters."
        )
    return apn_norm


def _common(out_fields: Sequence[str], *, geometry: bool) -> Params:
    params: Params = [
        ("outFields", ",".join(out_fields)),
        ("returnGeometry", "true" if geometry else "false"),
    ]
    if geometry:
        params += [("outSR", "4326"), ("geometryPrecision", "7")]
    params.append(("f", "json"))
    return params


def attribute_params(id_field: str, apn_norm: str, out_fields: Sequence[str]) -> Params:
    """Return the parameters of the attribute query by APN."""
    check_apn(apn_norm)
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", id_field):
        raise ValueError(f"The id field {id_field!r} is not a valid ArcGIS field name.")
    return [("where", f"{id_field}='{apn_norm}'"), *_common(out_fields, geometry=False)]


def point_params(lon: float, lat: float, out_fields: Sequence[str]) -> Params:
    """Return the parameters of the point query: the parcels that contain the point."""
    x = _coord(lon, -180.0, 180.0, "longitude")
    y = _coord(lat, -90.0, 90.0, "latitude")
    return [
        ("geometry", f"{x},{y}"),
        ("geometryType", "esriGeometryPoint"),
        ("inSR", "4326"),
        ("spatialRel", "esriSpatialRelIntersects"),
        *_common(out_fields, geometry=False),
    ]


def envelope(lon: float, lat: float, half_m: float) -> tuple[float, float, float, float]:
    """Return the box (xmin, ymin, xmax, ymax) in degrees around the point, half_m meters to each side."""
    dlat = half_m / M_PER_DEG_LAT
    dlon = half_m / (M_PER_DEG_LON * max(math.cos(math.radians(lat)), 1e-6))
    return (lon - dlon, lat - dlat, lon + dlon, lat + dlat)


def buffer_params(host: str, lon: float, lat: float, buffer_m: float, out_fields: Sequence[str]) -> Params:
    """Return the parameters of the buffer query. The response has the parcel geometry.

    A host in NO_DISTANCE_HOSTS gets an envelope. The caller then keeps only the parcels within buffer_m.
    """
    if not (math.isfinite(buffer_m) and 0 < buffer_m <= 50):
        raise ValueError("The buffer must be more than 0 m and 50 m or less.")
    x = _coord(lon, -180.0, 180.0, "longitude")
    y = _coord(lat, -90.0, 90.0, "latitude")
    if host in NO_DISTANCE_HOSTS:
        xmin, ymin, xmax, ymax = envelope(lon, lat, buffer_m)
        return [
            ("geometry", f"{xmin:.7f},{ymin:.7f},{xmax:.7f},{ymax:.7f}"),
            ("geometryType", "esriGeometryEnvelope"),
            ("inSR", "4326"),
            ("spatialRel", "esriSpatialRelIntersects"),
            *_common(out_fields, geometry=True),
        ]
    return [
        ("geometry", f"{x},{y}"),
        ("geometryType", "esriGeometryPoint"),
        ("inSR", "4326"),
        ("spatialRel", "esriSpatialRelIntersects"),
        ("distance", f"{buffer_m:g}"),
        ("units", "esriSRUnit_Meter"),
        *_common(out_fields, geometry=True),
    ]


def check_host_rule(host: str, params: Sequence[tuple[str, str]]) -> None:
    """Client rule: refuse a distance query to a host that ignores the distance parameter."""
    if host in NO_DISTANCE_HOSTS and any(name == "distance" for name, _ in params):
        raise ValueError(
            f"The host {host} ignores the distance parameter. Use an envelope or the exact point."
        )


# Response ------------------------------------------------------------------------------------------------


def _short(text: Any) -> str:
    """Return a short single-line text for an error detail. Remove each URL."""
    s = re.sub(r"https?://\S+", "[url]", str(text))
    s = " ".join(s.split())
    return s[:MAX_TEXT]


def _rings(geometry: Any) -> tuple[Ring, ...] | None:
    if not isinstance(geometry, Mapping):
        return None
    raw = geometry.get("rings")
    if not isinstance(raw, list):
        return None
    rings: list[Ring] = []
    for ring in raw:
        if not isinstance(ring, list):
            continue
        pts = tuple(
            (float(p[0]), float(p[1]))
            for p in ring
            if isinstance(p, list | tuple) and len(p) >= 2 and all(isinstance(v, int | float) for v in p[:2])
        )
        if len(pts) >= 3:
            rings.append(pts)
    return tuple(rings) or None


def parse_response(layer_key: str, status_code: int, body: bytes, keep_fields: Sequence[str]) -> QueryResult:
    """Read one ArcGIS query response. Return the filtered features or raise ParcelQueryError."""
    if status_code != 200:
        raise ParcelQueryError(
            layer_key, "http_status", f"The server answered HTTP {status_code}.", http_status=status_code
        )
    try:
        data = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        raise ParcelQueryError(
            layer_key, "bad_json", "The body is not JSON.", http_status=status_code
        ) from None
    if not isinstance(data, Mapping):
        raise ParcelQueryError(
            layer_key, "bad_response", "The JSON is not an object.", http_status=status_code
        )
    error = data.get("error")
    if error is not None:
        code = error.get("code") if isinstance(error, Mapping) else None
        message = error.get("message") if isinstance(error, Mapping) else error
        details = error.get("details") if isinstance(error, Mapping) else None
        text = _short(message)
        if isinstance(details, list) and details:
            text = _short(f"{text} {' '.join(str(d) for d in details[:3])}")
        raise ParcelQueryError(
            layer_key,
            "arcgis_error",
            text or "The error object has no message.",
            http_status=status_code,
            code=code if isinstance(code, int) else None,
        )
    features = data.get("features")
    if not isinstance(features, list):
        raise ParcelQueryError(
            layer_key, "bad_response", "The JSON has no feature list.", http_status=status_code
        )
    if len(features) > MAX_FEATURES:
        raise ParcelQueryError(
            layer_key,
            "bad_response",
            f"The response has {len(features)} features. The limit for one parcel query is {MAX_FEATURES}.",
            http_status=status_code,
        )
    out: list[Feature] = []
    for item in features:
        if not isinstance(item, Mapping) or not isinstance(item.get("attributes"), Mapping):
            continue
        out.append(Feature(keep_attributes(item["attributes"], keep_fields), _rings(item.get("geometry"))))
    return QueryResult(tuple(out), bool(data.get("exceededTransferLimit")))
