"""Yearly import of the residential parcel points (work package AI-9).

Sources: subsystem-area-intel.md sections 5.3 (B3, B4, B5), 6.5, 7.7 and 8.1.
The cluster rule of AI-11a reads core.parcel_point: one point for each parcel with its housing units.

Three connectors, one for each source:

- parcel-points-slco: Salt Lake County Land/MapServer/1 (B3). Point inside the polygon. num_housing_units.
- parcel-points-lehi: Lehi City Parcels_for_AGOL layer 51 (B4). Centroid from the server. TOTAL_UNIT_COUNT.
- parcel-points-ada: Ada County Assessor files (B5). Point of the points file. Dwellings of resichar.dbf.

Build decisions (measured on 2026-11-15, scout/ops/runbooks/parcel-points.md has the record):
- No county or UGRC file download with num_housing_units exists. B3 uses the paged layer.
- Lehi layer 51 counts apartment units (440, 344, 330, 317 and 232 units on 5 apartment parcels).
  The UGRC LIR layer gives 17, 20, 5, 8 and 5 for the same parcels. Thus B4 uses layer 51.
- Lehi layer 51 also counts hotel rooms and storage units. Thus is_res needs a residential property type.
- The Ada points file has no point for about 2.2 % of the resichar parcels. The import asks the
  Ada County parcel layer for the centroid of these parcels (8 requests or fewer).

Rules of an import:
1. One import of a source is a cycle. A cycle can need many runs. jobs.parcel_point_import holds the state.
   Each run stores its pages and the new position in one transaction. The next run continues after it.
   Only one run of a source can import at one time. A second run ends "blocked" and sends no request.
2. An ArcGIS page is a keyset page: OBJECTID > position, ordered by OBJECTID, 2000 rows or fewer.
   A change of the layer between two runs thus loses no row and repeats no row.
3. A run sends no request when the last complete import is younger than refresh_days (default 365).
4. Request limits: 80 requests each day for B3, 30 for B4 and 12 for B5. One cycle sends 200, 20 and 10
   requests or fewer. The sum is 230. The provider row can lower the daily limit.
   A B3 run sends 30 pages or fewer (param max_pages). The B3 schedule starts a run each 12 hours.
   A cycle that reaches its limit gets the state held (kind limit), and the admins get a notice.
   Only the param restart starts it again.
5. A server error or a limit after the first fetched page of a run ends the fetch early. The run then
   stores its pages. An error before the first page ends the run with an error or with outcome blocked
   or budget.
   A run stores its pages and the position only when it ends ok. A worker stop, a deploy, the time limit
   or a database error loses the pages of the run. The ledger keeps their requests, and they count for
   the limit of the cycle. B3 needs about 166 requests, so the limit of 200 has room for one lost run
   (30 pages).
6. After the last page of an ArcGIS layer, the run asks the layer for its row count (one request).
   The sink compares the count with the rows that the cycle read. Then it removes each point and each
   raw page that the cycle did not see. These results remove nothing:
   - The cycle read more or fewer rows than the layer has (1 % or more than 5 rows).
   - The cycle read many rows two times (5 %), for example after new OBJECTID values in the layer.
   - The cycle has 0 points, or fewer than half of the earlier points.
   The state is then held (kind result), also for the first import, and the admins get a notice.
   The param allow_shrink accepts the result.
7. The raw record of a page holds parcel number, units, type and point only. No polygon and no owner
   field reaches storage.

Params of a run:
- restart: true starts a new cycle now, in each state.
- allow_shrink: true accepts a held cycle of the kind result. It does not change a cycle of the kind limit.
- refresh_days: age of the last complete import, in days, that permits a new cycle (30 to 3650).
- max_pages: the maximum count of page requests of this run (default: 30 for B3, 1000 for B4 and B5).

Only scout.egress opens a connection. Each request goes through ctx.http.
"""

from __future__ import annotations

import io
import logging
import math
import re
import zipfile
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, ClassVar
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from scout.connectors.parcel_points_geo import (
    GeoFileError,
    parse_tm_prj,
    point_on_surface,
    read_dbf,
    read_shp_points,
)
from scout.egress.http import EgressNetworkError
from scout.ingest.connector import AreaRef, Candidate, Connector, RawItem, RejectRecord, TransientError
from scout.ingest.context import RunContext
from scout.ingest.provider_state import SendRefused
from scout.ingest.registry import register_connector
from scout.ingest.sinks import SinkResult, register_sink
from scout.jobs.kinds import register_schedule_kind
from scout.records.apn import ApnError, normalize_apn

log = logging.getLogger(__name__)

# The connector framework knows a fixed list of entity types (scout/ingest/connector.py).
# A parcel point is reference data. Its candidates use the type ref_feature.
# The sink of this module is registered for the three connector keys only, so it gets these candidates.
ENTITY_TYPE = "ref_feature"
PAGE_SIZE = 2000
DAY_TIMEZONE = "America/Denver"
#: Outcomes of jobs.request_log that mean "the request left the process".
SENT_OUTCOMES = ("sent", "ok", "http_error", "network_error", "timeout")
REFRESH_DAYS = 365
SHRINK_MIN_POINTS = 1000
SHRINK_RATIO = 0.5
# Completeness check of a cycle against the row count of the layer.
# COUNT_RATIO: permitted difference between the rows that the cycle read and the row count.
# REPEAT_RATIO: permitted part of the rows with no point of their own (the cycle read the parcel two times).
# Lehi layer 51 has 807 such rows of 26,998 (3.0 %, measured 2026-11-15). The county layer has 0.
# COUNT_FLOOR: a difference of this many rows or fewer is always permitted.
COUNT_RATIO = 0.01
REPEAT_RATIO = 0.05
COUNT_FLOOR = 5
HOLD_RESULT = "result"
HOLD_LIMIT = "limit"
# First key of the two-key advisory lock of an import. The text "SCPP" as a number.
# The second key is the source id.
IMPORT_LOCK_NS = 0x53435050
MAX_UNITS = 50_000
COORD_DIGITS = 7
DONE_SUFFIX = "#done"
_APN_RE = re.compile(r"^[A-Z0-9]{1,32}$")
# No owner, applicant or contact field can reach storage. Same pattern as core.gis_layer (migration 0320).
DENIED_FIELD_RE = re.compile(r"owner|own_|care_|applicant|contact|phone|e_?mail|mgr", re.I)

SLCO_URL = "https://apps.saltlakecounty.gov/slcogis/rest/services/Land/MapServer/1/query"
LEHI_URL = "https://services5.arcgis.com/rObWD7PYeLl9jJPT/arcgis/rest/services/Parcels_for_AGOL/FeatureServer/51/query"
ADA_POINTS_URL = "https://adacountyassessor.org/public/parcelpointspublic.zip"
ADA_CHARS_URL = "https://adacountyassessor.org/public/parcelCharacteristics.zip"
ADA_LAYER_URL = (
    "https://services2.arcgis.com/dgGjZc6xAH5m5JyP/arcgis/rest/services/Parcels/FeatureServer/5/query"
)
ADA_FILE_HOST = "adacountyassessor.org"

# Lehi layer 51, field PROP_TYPE: the codes that mean housing (measured 2026-11-15).
# 110 conversion to apartments, 111 single family, 112 duplex, 113 triplex, 114 fourplex, 116 condo,
# 118 manufactured home, 119 PUD, 120 apartments, 130 multiple residences, 300 subsidized housing,
# 400 mixed use with apartments, 1181 mobile homes.
# Not housing: 590 lodging (hotel rooms), 540 industrial (storage units), 5xx commercial,
# 9xx vacant or exempt.
LEHI_RES_TYPES = frozenset({110, 111, 112, 113, 114, 116, 118, 119, 120, 130, 300, 400, 1181})

ADA_FILL_BATCH = 800
ADA_FILL_MAX_BATCHES = 8
ADA_FILE_MAX_BYTES = 96 * 1024 * 1024
ADA_FILE_TIMEOUT_S = 600.0
ADA_FILE_DAILY_LIMIT = 4
PAGE_TIMEOUT_S = 120.0
PAGE_MAX_BYTES = 48 * 1024 * 1024


class PageError(RuntimeError):
    """A server answer is an error or is not in the format that the import can read."""


class DailyLimit(SendRefused):
    """The provider reached its request limit of the day. The request did not leave."""

    outcome = "budget"


class ImportBusy(SendRefused):
    """Another run of the same source is in progress. The run sends no request."""


class CycleLimit(RuntimeError):
    """The cycle reached its request limit. The request did not leave."""


class CursorError(RuntimeError):
    """A page does not continue the stored position of the cycle."""


# ---------------------------------------------------------------- source specs


@dataclass(frozen=True)
class SourceSpec:
    """Fixed values of one source."""

    key: str
    connector_key: str
    source_slug: str
    provider_key: str
    county_fips: str
    schedule_kind: str
    daily_limit: int
    cycle_limit: int
    #: Default of the param max_pages: the page requests of one run.
    run_pages: int
    #: Row filter of the ArcGIS layer. None for a file source.
    where: str | None
    #: Box of valid points: west, south, east, north (WGS 84). A point outside the box is skipped.
    box: tuple[float, float, float, float]


SLCO = SourceSpec(
    key="slco",
    connector_key="parcel-points-slco",
    source_slug="slco-res-units",
    provider_key="slco-res-units",
    county_fips="49035",
    schedule_kind="parcel_points.slco",
    daily_limit=80,
    cycle_limit=200,
    # One lost run costs 30 requests. 165 pages + 1 count + 30 = 196, which is below the limit of 200.
    run_pages=30,
    where="num_housing_units > 0",
    box=(-112.35, 40.35, -111.45, 40.98),
)
LEHI = SourceSpec(
    key="lehi",
    connector_key="parcel-points-lehi",
    source_slug="lehi-res-units",
    provider_key="lehi-res-units",
    county_fips="49049",
    schedule_kind="parcel_points.lehi",
    daily_limit=30,
    cycle_limit=20,
    run_pages=1000,
    where="TOTAL_UNIT_COUNT > 0",
    box=(-112.3, 39.7, -110.8, 40.65),
)
ADA = SourceSpec(
    key="ada",
    connector_key="parcel-points-ada",
    source_slug="ada-res-units",
    provider_key="ada-res-units",
    county_fips="16001",
    schedule_kind="parcel_points.ada",
    daily_limit=12,
    cycle_limit=10,
    run_pages=1000,
    where=None,
    box=(-116.75, 42.9, -115.85, 44.0),
)
SPECS: Mapping[str, SourceSpec] = {spec.key: spec for spec in (SLCO, LEHI, ADA)}
SPECS_BY_CONNECTOR: Mapping[str, SourceSpec] = {spec.connector_key: spec for spec in SPECS.values()}


# ---------------------------------------------------------------- rows (pure functions)


@dataclass(frozen=True)
class PointRow:
    """One normalized row for core.parcel_point."""

    apn: str
    is_res: bool
    units: float
    land_use: str | None
    lon: float
    lat: float


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value) if math.isfinite(value) else None
    if isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError:
            return None
        return number if math.isfinite(number) else None
    return None


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text[:80] or None


def _round(value: float) -> float:
    return round(value, COORD_DIGITS)


def normalize_row(spec: SourceSpec, raw: Any) -> PointRow | None:
    """Return the point row of one raw row, or None when the row cannot give a point.

    A raw row is the list [parcel id, units, type code, type text, longitude, latitude].
    Rules for is_res and units (design section 6.5):
    - Salt Lake County: is_res when the units are more than 0.
    - Lehi: is_res when the property type is a housing type and the units are more than 0.
      A row with another type gets 0 units, because its units are rooms or storage units.
    - Ada County: units is the count of dwellings from resichar.dbf, or null with no resichar row.
      is_res when the parcel has a resichar row.
    """
    if not isinstance(raw, list | tuple) or len(raw) != 6:
        return None
    parcel_id, raw_units, code, type_text, raw_lon, raw_lat = raw
    try:
        apn = normalize_apn(parcel_id) if isinstance(parcel_id, str | int) else None
    except ApnError:
        return None
    lon, lat = _number(raw_lon), _number(raw_lat)
    if apn is None or lon is None or lat is None:
        return None
    west, south, east, north = spec.box
    if not (west <= lon <= east and south <= lat <= north):
        return None
    units = _number(raw_units)
    if units is not None and not 0 <= units <= MAX_UNITS:
        return None
    if spec.key == "slco":
        if units is None:
            return None
        return PointRow(apn, units > 0, units, _text(code), lon, lat)
    if spec.key == "lehi":
        type_code = _number(code)
        housing = type_code is not None and int(type_code) in LEHI_RES_TYPES and (units or 0) > 0
        land_use = _text(type_text) or _text(code)
        return PointRow(apn, housing, (units or 0.0) if housing else 0.0, land_use, lon, lat)
    if spec.key == "ada":
        return PointRow(apn, units is not None, units or 0.0, _text(code), lon, lat)
    raise ValueError(f"The source {spec.key!r} is not known.")


def dedupe_rows(rows: Iterable[PointRow]) -> list[PointRow]:
    """Keep one row for each parcel number: the row with the most units, else the first row."""
    best: dict[str, PointRow] = {}
    for row in rows:
        old = best.get(row.apn)
        if old is None or row.units > old.units:
            best[row.apn] = row
    return list(best.values())


@dataclass(frozen=True)
class Page:
    """One parsed ArcGIS page."""

    rows: list[list[Any]]
    next_cursor: int
    last: bool


def _arcgis_body(body: Any) -> Mapping[str, Any]:
    if not isinstance(body, dict):
        raise PageError("The answer of the server is not a JSON object.")
    error = body.get("error")
    if error is not None:
        code = error.get("code") if isinstance(error, Mapping) else None
        raise PageError(f"The server returned the ArcGIS error code {code}.")
    if not isinstance(body.get("features"), list):
        raise PageError("The answer of the server has no feature list.")
    return body


def _slco_row(feature: Mapping[str, Any]) -> list[Any]:
    attrs = feature["attributes"]
    geometry = feature.get("geometry")
    point = point_on_surface(geometry.get("rings")) if isinstance(geometry, Mapping) else None
    lon, lat = (_round(point[0]), _round(point[1])) if point else (None, None)
    return [
        attrs.get("parcel_id"),
        attrs.get("num_housing_units"),
        attrs.get("property_type"),
        None,
        lon,
        lat,
    ]


def _lehi_row(feature: Mapping[str, Any]) -> list[Any]:
    attrs = feature["attributes"]
    centroid = feature.get("centroid")
    x = _number(centroid.get("x")) if isinstance(centroid, Mapping) else None
    y = _number(centroid.get("y")) if isinstance(centroid, Mapping) else None
    lon, lat = (_round(x), _round(y)) if x is not None and y is not None else (None, None)
    return [
        attrs.get("PARCELID"),
        attrs.get("TOTAL_UNIT_COUNT"),
        attrs.get("PROP_TYPE"),
        attrs.get("PROP_TYPE_DESCR"),
        lon,
        lat,
    ]


def parse_page(body: Any, cursor: int, row_of: Callable[[Mapping[str, Any]], list[Any]]) -> Page:
    """Check one keyset page and return its rows. Raise PageError for an answer that is not valid.

    Each feature must have an OBJECTID that is larger than the OBJECTID before it.
    The page is the last page when it has fewer than PAGE_SIZE features and no exceededTransferLimit flag.
    """
    data = _arcgis_body(body)
    features = data["features"]
    if len(features) > PAGE_SIZE:
        raise PageError(f"The page has {len(features)} features. The maximum is {PAGE_SIZE}.")
    more = data.get("exceededTransferLimit") is True
    rows: list[list[Any]] = []
    last_id = cursor
    for feature in features:
        attrs = feature.get("attributes") if isinstance(feature, Mapping) else None
        oid = attrs.get("OBJECTID") if isinstance(attrs, Mapping) else None
        if not isinstance(oid, int) or isinstance(oid, bool) or oid <= last_id:
            raise PageError("A feature of the page has no OBJECTID, or the page is not in OBJECTID order.")
        last_id = oid
        rows.append(row_of(feature))
    if not features and more:
        raise PageError("The page is empty, but the server reports more rows.")
    return Page(rows=rows, next_cursor=last_id, last=not more and len(features) < PAGE_SIZE)


def page_params(spec: SourceSpec, cursor: int) -> dict[str, str]:
    """Return the query values of one keyset page. The field list is fixed. It has no owner field."""
    if spec.key == "slco":
        # maxAllowableOffset is in degrees (outSR 4326). 0.00002 degrees is about 2 m.
        return {
            "where": f"{spec.where} AND OBJECTID > {int(cursor)}",
            "outFields": "OBJECTID,parcel_id,num_housing_units,property_type",
            "orderByFields": "OBJECTID",
            "resultRecordCount": str(PAGE_SIZE),
            "returnGeometry": "true",
            "outSR": "4326",
            "maxAllowableOffset": "0.00002",
            "geometryPrecision": "6",
            "f": "json",
        }
    if spec.key == "lehi":
        return {
            "where": f"{spec.where} AND OBJECTID > {int(cursor)}",
            "outFields": "OBJECTID,PARCELID,PROP_TYPE,PROP_TYPE_DESCR,TOTAL_UNIT_COUNT",
            "orderByFields": "OBJECTID",
            "resultRecordCount": str(PAGE_SIZE),
            "returnGeometry": "false",
            "returnCentroid": "true",
            "outSR": "4326",
            "f": "json",
        }
    raise ValueError(f"The source {spec.key!r} has no ArcGIS page.")


def count_params(spec: SourceSpec) -> dict[str, str]:
    """Return the query values of the row count of the layer. The filter is the filter of the pages."""
    if spec.where is None:
        raise ValueError(f"The source {spec.key!r} has no ArcGIS layer.")
    return {"where": spec.where, "returnCountOnly": "true", "f": "json"}


def parse_count(body: Any) -> int:
    """Return the row count of a count answer. Raise PageError for an answer that is not valid."""
    if not isinstance(body, dict):
        raise PageError("The count answer of the server is not a JSON object.")
    error = body.get("error")
    if error is not None:
        code = error.get("code") if isinstance(error, Mapping) else None
        raise PageError(f"The server returned the ArcGIS error code {code} for the row count.")
    count = body.get("count")
    if not isinstance(count, int) or isinstance(count, bool) or count < 0:
        raise PageError("The count answer of the server has no row count.")
    return count


def count_problem(count: int, rows_read: int, points: int, skipped: int) -> str | None:
    """Compare the rows of one cycle with the row count of the layer. Return the problem, or None.

    rows_read: the rows of all pages of the cycle. points: the different parcels with a point.
    skipped: the rows that gave no point of their own (not valid, or a parcel two times on one page).
    """
    if abs(rows_read - count) > max(COUNT_FLOOR, count * COUNT_RATIO):
        return f"The import read {rows_read} rows. The source has {count} rows."
    repeats = count - points - skipped
    if repeats > max(COUNT_FLOOR, count * REPEAT_RATIO):
        return (
            f"The import read {rows_read} rows, but {repeats} of them are parcels that the import read "
            f"before. The source has {count} rows. The object ids of the source possibly changed."
        )
    return None


# ---------------------------------------------------------------- Ada County files (pure functions)


def _zip_member(archive: zipfile.ZipFile, suffix: str) -> zipfile.ZipInfo:
    found = [info for info in archive.infolist() if info.filename.lower().endswith(suffix)]
    if len(found) != 1:
        raise GeoFileError(f"The archive must hold exactly one file that ends with {suffix}.")
    return found[0]


def read_ada_points(data: bytes) -> dict[str, tuple[str | None, float, float]]:
    """Read the Ada points archive. Return parcel number -> (PROPCODE, longitude, latitude).

    The first point of a parcel wins. The function reads only the fields PARCEL and PROPCODE.
    """
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        prj = archive.read(_zip_member(archive, ".prj")).decode("utf-8", "replace")
        projection = parse_tm_prj(prj)
        points: dict[str, tuple[str | None, float, float]] = {}
        with (
            archive.open(_zip_member(archive, ".dbf")) as dbf,
            archive.open(_zip_member(archive, ".shp")) as shp,
        ):
            _, rows = read_dbf(dbf, ["PARCEL", "PROPCODE"])
            for (parcel, code), point in zip(rows, read_shp_points(shp), strict=True):
                if not parcel or point is None or parcel in points:
                    continue
                lon, lat = projection.inverse(point[0], point[1])
                points[parcel] = (code or None, _round(lon), _round(lat))
    return points


def _dwellings(text: str) -> int:
    """Return the dwelling count of one resichar row. A value that is not 1 to 9 counts as 1."""
    return int(text) if len(text) == 1 and text in "123456789" else 1


def read_ada_units(data: bytes) -> tuple[dict[str, int], date | None]:
    """Read resichar.dbf of the characteristics archive. Return parcel number -> units, and the file date.

    One row is one residential building record. The units of a parcel are the sum of NOOFDWELLI of its rows.
    The value 5 can mean "5 or more", so an apartment parcel can be undercounted (design section 13, item 9).
    """
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        with archive.open(_zip_member(archive, "resichar.dbf")) as dbf:
            info, rows = read_dbf(dbf, ["PARCEL", "NOOFDWELLI"])
            units: dict[str, int] = {}
            for parcel, dwellings in rows:
                if parcel:
                    units[parcel] = units.get(parcel, 0) + _dwellings(dwellings)
    return units, info.updated


def ada_rows(
    points: Mapping[str, tuple[str | None, float, float]], units: Mapping[str, int]
) -> list[list[Any]]:
    """Return the raw rows of the Ada import, in parcel number order."""
    return [
        [parcel, units.get(parcel), code, None, lon, lat]
        for parcel, (code, lon, lat) in sorted(points.items())
    ]


def ada_fill_where(parcels: Sequence[str]) -> str:
    """Return the where clause for the centroids of these parcels. Each number must be letters and digits."""
    for parcel in parcels:
        if not _APN_RE.match(parcel):
            raise ValueError("A parcel number for the fill query is not valid.")
    return "PARCEL IN (" + ",".join(f"'{p}'" for p in parcels) + ")"


# ---------------------------------------------------------------- connector base

_STATE_SQL = """
SELECT i.state, i.hold_kind, i.cycle_first_run_id, i.cycle_started_at, i.cursor_value, i.pages_done,
       i.completed_at,
       (now() - i.completed_at) AS age,
       (SELECT daily_request_budget FROM jobs.provider WHERE key = %(provider)s) AS budget
  FROM jobs.parcel_point_import i
 WHERE i.source_slug = %(slug)s
"""

_SENT_LIST = ", ".join(f"'{o}'" for o in SENT_OUTCOMES)
# The IN list is built from constants.
_SENT_DAY_SQL = f"""
SELECT count(*), count(*) FILTER (WHERE host = %(host)s)
  FROM jobs.request_log
 WHERE provider_key = %(provider)s AND outcome IN ({_SENT_LIST})
   AND at >= (date_trunc('day', now() AT TIME ZONE %(tz)s) AT TIME ZONE %(tz)s)
"""  # noqa: S608
_SENT_SINCE_SQL = f"""
SELECT count(*) FROM jobs.request_log
 WHERE provider_key = %(provider)s AND outcome IN ({_SENT_LIST}) AND at >= %(since)s
"""  # noqa: S608

_HOLD_LIMIT_SQL = """
UPDATE jobs.parcel_point_import
   SET state = 'held', hold_kind = 'limit', hold_reason = %(reason)s, updated_at = now()
 WHERE source_slug = %(slug)s AND state = 'running'
RETURNING cycle_first_run_id
"""

_NOTICE_SQL = """
INSERT INTO ops.notification (user_id, kind, severity, title, body, link, refs)
SELECT NULL, 'parcel_points.held', 'alert', %(title)s, %(body)s, '/jobs', %(refs)s
 WHERE NOT EXISTS (SELECT 1 FROM ops.notification
                    WHERE kind = 'parcel_points.held' AND refs @> %(refs)s)
"""


async def _notify_held(conn: AsyncConnection, spec: SourceSpec, reason: str, first_run: int) -> None:
    """Send one notice to the admins for a held import. One cycle gets one notice."""
    await conn.execute(
        _NOTICE_SQL,
        {
            "title": f"Parcel point import of {spec.source_slug} is held",
            "body": reason,
            "refs": Jsonb({"source": spec.source_slug, "run": first_run}),
        },
    )


@dataclass(frozen=True)
class _Start:
    """Request kind 1: read the state and select the mode of the run. It sends no request."""


@dataclass(frozen=True)
class _PageRequest:
    """Request kind 2: one page."""


@dataclass(frozen=True)
class _Done:
    """Request kind 3: the end of the cycle. It gives the cycle end record.

    For an ArcGIS layer it sends one request: the row count of the layer.
    """


def _int_param(params: Mapping[str, Any], name: str, low: int, high: int, default: int) -> int:
    value = params.get(name, default)
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise ValueError(f"The params value {name} must be a whole number from {low} to {high}.")
    return value


def _today() -> date:
    return datetime.now(ZoneInfo(DAY_TIMEZONE)).date()


class ParcelPointConnector(Connector):
    """Base class of the three connectors. A subclass sets spec and writes _fetch_page()."""

    spec: ClassVar[SourceSpec]
    run_kind: ClassVar[str] = "import"
    max_duration_s: ClassVar[float] = 2 * 3600.0
    #: Tests replace the date function.
    today: Callable[[], date] = staticmethod(_today)

    def __init__(self) -> None:
        self._reset()

    def _reset(self) -> None:
        self._params: Mapping[str, Any] = {}
        self._sent_file_host = 0
        self._mode = "none"
        self._cursor = 0
        self._more = False
        self._finish: str | None = None
        self._pages = 0
        self._kept = 0
        self._sent_run = 0
        self._sent_day = 0
        self._sent_cycle = 0
        self._day_limit = 0
        self._max_pages = 0

    # -- prepare

    async def prepare(self, conn: AsyncConnection, ctx: RunContext) -> None:
        """Take the import lock of the source for the data transaction of the run.

        The lock ends with the transaction, thus also after an error or a worker stop.
        A second run of the same source gets no lock. It ends with outcome blocked before _start().
        Thus the request counts of _start() stay correct for the full run.
        """
        if ctx.run_kind == "reprocess":
            return
        cur = await conn.execute(
            "SELECT pg_try_advisory_xact_lock(%s, %s)", (IMPORT_LOCK_NS, int(ctx.source_id))
        )
        row = await cur.fetchone()
        if row is None or not row[0]:
            raise ImportBusy(
                self.spec.provider_key,
                f"Another run of {self.spec.source_slug} is in progress. This run sends no request.",
            )

    # -- plan

    def plan(self, area: AreaRef | None, params: Mapping[str, Any]) -> Iterator[Any]:  # type: ignore[override]
        """Return the lazy request list of the run. It sends no request.

        The page requests come after fetch() read the state. The runner must read the plan lazily.
        """
        self._reset()
        self._params = dict(params)
        self._max_pages = _int_param(params, "max_pages", 1, 1000, self.spec.run_pages)
        _int_param(params, "refresh_days", 30, 3650, REFRESH_DAYS)
        for name in ("restart", "allow_shrink"):
            if not isinstance(params.get(name, False), bool):
                raise ValueError(f"The params value {name} must be true or false.")
        return self._requests()

    def _requests(self) -> Iterator[Any]:
        yield _Start()
        while self._more:
            yield _PageRequest()
        if self._finish is not None:
            yield _Done()

    # -- fetch

    async def fetch(self, ctx: RunContext, request: Any) -> Iterable[RawItem]:
        if isinstance(request, _Start):
            await self._start(ctx)
            return []
        if isinstance(request, _PageRequest):
            return await self._page(ctx)
        if isinstance(request, _Done):
            return await self._done(ctx)
        raise TypeError(f"The request kind {type(request).__name__} is not known.")

    async def _start(self, ctx: RunContext) -> None:
        spec = self.spec
        async with ctx.http.pool.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            await cur.execute(_STATE_SQL, {"slug": spec.source_slug, "provider": spec.provider_key})
            state = await cur.fetchone()
            if state is None:
                raise LookupError(
                    f"jobs.parcel_point_import has no row for {spec.source_slug}. Apply migration 0470."
                )
            cur2 = await conn.execute(
                _SENT_DAY_SQL, {"provider": spec.provider_key, "tz": DAY_TIMEZONE, "host": ADA_FILE_HOST}
            )
            day = await cur2.fetchone()
            assert day is not None
            self._sent_day, self._sent_file_host = int(day[0]), int(day[1])
            resume = state["state"] == "running" and not self._params.get("restart") and self._can_resume()
            if resume:
                cur2 = await conn.execute(
                    _SENT_SINCE_SQL, {"provider": spec.provider_key, "since": state["cycle_started_at"]}
                )
                row = await cur2.fetchone()
                self._sent_cycle = int(row[0]) if row else 0
        budget = state["budget"]
        self._day_limit = spec.daily_limit if budget is None else max(0, min(spec.daily_limit, int(budget)))
        refresh_days = _int_param(self._params, "refresh_days", 30, 3650, REFRESH_DAYS)
        if self._params.get("restart"):
            self._mode = "new"
        elif state["state"] == "held" and state["hold_kind"] != HOLD_RESULT:
            # The cycle did not read all pages. No param can accept it.
            ctx.log.warning(
                "The import of %s is held, because it reached its request limit. The run sends no request. "
                "Start a run with restart true after you find the cause.",
                spec.source_slug,
            )
        elif state["state"] == "held":
            self._mode = "release" if self._params.get("allow_shrink") else "none"
            if self._mode == "none":
                ctx.log.warning(
                    "The import of %s is held. The run sends no request. "
                    "Start a run with allow_shrink true to accept the result, or with restart true.",
                    spec.source_slug,
                )
        elif resume:
            self._mode = "resume"
            self._cursor = int(state["cursor_value"])
        elif state["state"] == "running":
            self._mode = "new"
        elif state["completed_at"] is None or state["age"].days >= refresh_days:
            self._mode = "new"
        else:
            ctx.log.info(
                "The last import of %s is %s days old. The run sends no request.",
                spec.source_slug,
                state["age"].days,
            )
        if self._mode == "release":
            self._finish = "release"
        elif self._mode in ("new", "resume"):
            self._more = True
        ctx.log.info("Import of %s: mode %s, position %s.", spec.source_slug, self._mode, self._cursor)

    def _can_resume(self) -> bool:
        """Return True if a later run can continue a cycle. A file import always starts again."""
        return True

    def _limit_error(self) -> Exception | None:
        """Return the error of the request limit that the next request would break, or None."""
        spec = self.spec
        if self._sent_day + self._sent_run >= self._day_limit:
            return DailyLimit(
                spec.provider_key,
                f"The provider {spec.provider_key} sent {self._sent_day + self._sent_run} requests today. "
                f"The limit is {self._day_limit}. The request did not leave.",
            )
        if self._sent_cycle + self._sent_run >= spec.cycle_limit:
            return CycleLimit(
                f"The import of {spec.source_slug} sent {self._sent_cycle + self._sent_run} requests. "
                f"The limit of one import is {spec.cycle_limit}. The request did not leave. "
                "Start a run with restart true after you find the cause."
            )
        return None

    def _check_limits(self) -> bool:
        """Check the limits before one request. Return False when the run must stop and keep its pages.

        Raise DailyLimit or CycleLimit when the run has no stored page.
        """
        error = self._limit_error()
        if error is None:
            return True
        if self._pages:
            return False
        raise error

    async def _get_json(
        self, ctx: RunContext, url: str, *, post: Mapping[str, str] | None = None, **kw: Any
    ) -> Any:
        """Send one request and return the JSON body. Raise PageError or TransientError for a bad answer."""
        self._sent_run += 1
        try:
            if post is None:
                response = await ctx.http.get(url, timeout_s=PAGE_TIMEOUT_S, max_bytes=PAGE_MAX_BYTES, **kw)
            else:
                response = await ctx.http.post(
                    url, data=dict(post), timeout_s=PAGE_TIMEOUT_S, max_bytes=PAGE_MAX_BYTES
                )
        except EgressNetworkError as exc:
            raise TransientError(
                f"A request of {self.spec.source_slug} got no complete response ({type(exc).__name__})."
            ) from exc
        if response.status_code >= 500:
            raise TransientError(
                f"The server of {self.spec.source_slug} returned HTTP {response.status_code}."
            )
        if response.status_code != 200:
            raise PageError(f"The server of {self.spec.source_slug} returned HTTP {response.status_code}.")
        try:
            return response.json()  # type: ignore[attr-defined]
        except ValueError as exc:
            raise PageError(f"The answer of the server of {self.spec.source_slug} is not JSON.") from exc

    async def _hold_for_limit(self, ctx: RunContext, reason: str) -> None:
        """Set the state held (kind limit) for a cycle that reached its request limit.

        The write uses its own connection and its own transaction, because the data transaction of the
        run rolls back. A cycle that is not in the state running stays as it is.
        """
        spec = self.spec
        async with ctx.http.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(_HOLD_LIMIT_SQL, {"reason": reason, "slug": spec.source_slug})
            row = await cur.fetchone()
            if row is None:
                return
            await _notify_held(conn, spec, reason, int(row[0]))
        ctx.log.warning("Run %s: the import of %s is held. %s", ctx.run_id, spec.source_slug, reason)

    async def _page(self, ctx: RunContext) -> list[RawItem]:
        if self._pages >= self._max_pages:
            self._more = False
            return []
        try:
            can_send = self._check_limits()
        except CycleLimit as exc:
            # The run has no page, and each later run would stop at the same limit. Hold the cycle.
            await self._hold_for_limit(ctx, str(exc))
            raise
        if not can_send:
            self._more = False
            return []
        try:
            items, last = await self._fetch_page(ctx)
        except (PageError, TransientError, SendRefused) as exc:
            if not self._pages:
                raise
            # Rule 5: the run keeps the pages that it stored. The next run continues after them.
            ctx.log.warning(
                "The import of %s stops after %s pages of this run: %s",
                self.spec.source_slug,
                self._pages,
                exc,
            )
            self._more = False
            return []
        self._pages += 1
        self._kept += len(items)
        if last:
            self._more = False
            self._finish = "complete"
        return items

    async def _fetch_page(self, ctx: RunContext) -> tuple[list[RawItem], bool]:
        """Fetch the next page. Return its raw items and True for the last page of the cycle."""
        raise NotImplementedError

    async def _source_count(self, ctx: RunContext) -> int | None:
        """Return the row count of the source for the completeness check. None means "no check"."""
        return None

    async def _done(self, ctx: RunContext) -> list[RawItem]:
        """Return the cycle end record. Return no record when the row count is not available.

        With no record, the cycle stays in the state running. The next run reads the empty last page
        again and asks for the count again.
        """
        if self._finish == "release":
            return [self._done_item(None)]
        try:
            if not self._check_limits():
                ctx.log.warning(
                    "The import of %s read the last page, but a request limit stops the row count. "
                    "The next run completes the import.",
                    self.spec.source_slug,
                )
                return []
            count = await self._source_count(ctx)
        except (PageError, TransientError, SendRefused) as exc:
            if not self._kept:
                raise
            ctx.log.warning(
                "The import of %s read the last page, but it got no row count: %s "
                "The next run completes the import.",
                self.spec.source_slug,
                exc,
            )
            return []
        ctx.mark_complete()
        return [self._done_item(count)]

    def _page_item(
        self, cursor: int, next_cursor: int, last: bool, rows: list[list[Any]], as_of: date
    ) -> RawItem:
        spec = self.spec
        return RawItem(
            external_id=f"{spec.key}:page:{cursor:012d}",
            payload={
                "kind": "page",
                "source": spec.key,
                "cursor": cursor,
                "next": next_cursor,
                "last": last,
                "as_of": as_of.isoformat(),
                "rows": rows,
            },
        )

    def _done_item(self, count: int | None) -> RawItem:
        spec = self.spec
        return RawItem(
            external_id=spec.key + DONE_SUFFIX,
            payload={
                "kind": "done",
                "source": spec.key,
                "cursor": self._cursor,
                "release": self._finish == "release",
                "count": count,
            },
        )

    # -- normalize

    def normalize(self, raw: RawItem) -> Sequence[Candidate]:
        spec = self.spec
        payload = raw.payload
        if not isinstance(payload, Mapping) or payload.get("source") != spec.key:
            raise RejectRecord(f"The raw record is not a record of the source {spec.key}.")
        kind = payload.get("kind")
        cursor = payload.get("cursor")
        if not isinstance(cursor, int) or isinstance(cursor, bool) or cursor < 0:
            raise RejectRecord("The raw record has no position.")
        if kind == "done":
            count = payload.get("count")
            if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 0):
                raise RejectRecord("The row count of the cycle end record is not valid.")
            return [
                Candidate(
                    ENTITY_TYPE,
                    {
                        "kind": "done",
                        "cursor": cursor,
                        "release": bool(payload.get("release")),
                        "count": count,
                    },
                )
            ]
        if kind != "page":
            raise RejectRecord(f"The raw record kind {kind!r} is not known.")
        next_cursor, raw_rows = payload.get("next"), payload.get("rows")
        if not isinstance(next_cursor, int) or next_cursor < cursor or not isinstance(raw_rows, list):
            raise RejectRecord("The page record has no next position or no row list.")
        try:
            as_of = date.fromisoformat(str(payload.get("as_of")))
        except ValueError:
            raise RejectRecord("The page record has no date.") from None
        normalized = [normalize_row(spec, row) for row in raw_rows]
        rows = dedupe_rows(row for row in normalized if row is not None)
        return [
            Candidate(
                ENTITY_TYPE,
                {
                    "kind": "page",
                    "cursor": cursor,
                    "next": next_cursor,
                    "as_of": as_of,
                    "rows": rows,
                    "skipped": len(raw_rows) - len(rows),
                },
            )
        ]


# ---------------------------------------------------------------- connectors


class _ArcGISPointConnector(ParcelPointConnector):
    """A connector that reads keyset pages of one ArcGIS layer."""

    url: ClassVar[str]
    row_of: ClassVar[Callable[[Mapping[str, Any]], list[Any]]]

    async def _fetch_page(self, ctx: RunContext) -> tuple[list[RawItem], bool]:
        cursor = self._cursor
        body = await self._get_json(ctx, self.url, params=page_params(self.spec, cursor))
        page = parse_page(body, cursor, type(self).row_of)
        self._cursor = page.next_cursor
        if not page.rows:
            # An empty last page has no data. The cycle end record follows.
            return [], page.last
        return [self._page_item(cursor, page.next_cursor, page.last, page.rows, self.today())], page.last

    async def _source_count(self, ctx: RunContext) -> int | None:
        return parse_count(await self._get_json(ctx, self.url, params=count_params(self.spec)))


@register_connector
class SlcoParcelPointConnector(_ArcGISPointConnector):
    """B3: Salt Lake County parcels with housing units.

    About 165 pages. 30 pages or fewer for each run. 80 requests or fewer each day.
    """

    key: ClassVar[str] = SLCO.connector_key
    source_slug: ClassVar[str] = SLCO.source_slug
    provider_key: ClassVar[str | None] = SLCO.provider_key
    spec: ClassVar[SourceSpec] = SLCO
    url: ClassVar[str] = SLCO_URL
    row_of = staticmethod(_slco_row)


@register_connector
class LehiParcelPointConnector(_ArcGISPointConnector):
    """B4: Lehi City parcels with a unit count. About 14 pages."""

    key: ClassVar[str] = LEHI.connector_key
    source_slug: ClassVar[str] = LEHI.source_slug
    provider_key: ClassVar[str | None] = LEHI.provider_key
    spec: ClassVar[SourceSpec] = LEHI
    url: ClassVar[str] = LEHI_URL
    row_of = staticmethod(_lehi_row)


@register_connector
class AdaParcelPointConnector(ParcelPointConnector):
    """B5: the two Ada County Assessor files. One run reads the files and stores all pages.

    The first page request downloads the files and asks the parcel layer for the missing centroids.
    Each page request then gives one page of 2000 rows from memory.
    """

    key: ClassVar[str] = ADA.connector_key
    source_slug: ClassVar[str] = ADA.source_slug
    provider_key: ClassVar[str | None] = ADA.provider_key
    spec: ClassVar[SourceSpec] = ADA

    def __init__(self) -> None:
        super().__init__()

    def _reset(self) -> None:
        super()._reset()
        self._rows: list[list[Any]] | None = None
        self._as_of: date | None = None

    def _can_resume(self) -> bool:
        return False

    async def _download(self, ctx: RunContext, url: str) -> bytes:
        self._sent_run += 1
        try:
            response = await ctx.http.get(url, timeout_s=ADA_FILE_TIMEOUT_S, max_bytes=ADA_FILE_MAX_BYTES)
        except EgressNetworkError as exc:
            raise TransientError(
                f"A file request of {ADA.source_slug} got no complete response ({type(exc).__name__})."
            ) from exc
        if response.status_code >= 500:
            raise TransientError(
                f"The file server of {ADA.source_slug} returned HTTP {response.status_code}."
            )
        if response.status_code != 200:
            raise PageError(f"The file server of {ADA.source_slug} returned HTTP {response.status_code}.")
        return bytes(response.content)  # type: ignore[attr-defined]

    async def _fill(
        self, ctx: RunContext, missing: Sequence[str]
    ) -> dict[str, tuple[str | None, float, float]]:
        """Ask the Ada County parcel layer for the centroid of each parcel with no point.

        The fill is an addition. An error stops the fill, and the import continues with no more points.
        """
        found: dict[str, tuple[str | None, float, float]] = {}
        wanted = [p for p in missing if _APN_RE.match(p)]
        batches = [wanted[i : i + ADA_FILL_BATCH] for i in range(0, len(wanted), ADA_FILL_BATCH)]
        if len(batches) > ADA_FILL_MAX_BATCHES:
            ctx.log.warning(
                "%s residential parcels have no point. The fill asks for the first %s.",
                len(wanted),
                ADA_FILL_BATCH * ADA_FILL_MAX_BATCHES,
            )
        for batch in batches[:ADA_FILL_MAX_BATCHES]:
            if self._limit_error() is not None:
                break
            try:
                body = await self._get_json(
                    ctx,
                    ADA_LAYER_URL,
                    post={
                        "where": ada_fill_where(batch),
                        "outFields": "PARCEL,PROPCODE",
                        "returnGeometry": "false",
                        "returnCentroid": "true",
                        "outSR": "4326",
                        "f": "json",
                    },
                )
                features = _arcgis_body(body)["features"]
            except (PageError, TransientError, SendRefused) as exc:
                ctx.log.warning("The fill of the Ada points stops: %s", exc)
                break
            asked = set(batch)
            for feature in features:
                attrs = feature.get("attributes") if isinstance(feature, Mapping) else None
                centroid = feature.get("centroid") if isinstance(feature, Mapping) else None
                if not isinstance(attrs, Mapping) or not isinstance(centroid, Mapping):
                    continue
                parcel = attrs.get("PARCEL")
                x, y = _number(centroid.get("x")), _number(centroid.get("y"))
                if parcel in asked and parcel not in found and x is not None and y is not None:
                    found[parcel] = (_text(attrs.get("PROPCODE")), _round(x), _round(y))
        return found

    async def _load(self, ctx: RunContext) -> None:
        if self._sent_file_host + 2 > ADA_FILE_DAILY_LIMIT:
            raise DailyLimit(
                ADA.provider_key,
                f"The host {ADA_FILE_HOST} got {self._sent_file_host} requests today. "
                f"The limit is {ADA_FILE_DAILY_LIMIT}. The request did not leave.",
            )
        self._check_limits()
        try:
            points = read_ada_points(await self._download(ctx, ADA_POINTS_URL))
            self._check_limits()
            units, updated = read_ada_units(await self._download(ctx, ADA_CHARS_URL))
        except (GeoFileError, zipfile.BadZipFile, ValueError) as exc:
            raise PageError(f"An Ada County file is not readable: {exc}") from exc
        missing = sorted(parcel for parcel in units if parcel not in points)
        filled = await self._fill(ctx, missing) if missing else {}
        ctx.log.info(
            "Ada files: %s points, %s residential parcels, %s with no point, %s points from the layer.",
            len(points),
            len(units),
            len(missing),
            len(filled),
        )
        merged = dict(points)
        merged.update(filled)
        self._rows = ada_rows(merged, units)
        self._as_of = updated or self.today()

    async def _fetch_page(self, ctx: RunContext) -> tuple[list[RawItem], bool]:
        if self._rows is None:
            await self._load(ctx)
        assert self._rows is not None and self._as_of is not None
        cursor = self._cursor
        rows = self._rows[cursor * PAGE_SIZE : (cursor + 1) * PAGE_SIZE]
        last = (cursor + 1) * PAGE_SIZE >= len(self._rows)
        if not rows:
            return [], True
        self._cursor = cursor + 1
        return [self._page_item(cursor, cursor + 1, last, rows, self._as_of)], last

    async def _page(self, ctx: RunContext) -> list[RawItem]:
        # The pages come from memory. The page limits apply to requests only, so no page stops early.
        items, last = await self._fetch_page(ctx)
        self._pages += 1
        self._kept += len(items)
        if last:
            self._more = False
            self._finish = "complete"
        return items

    async def _done(self, ctx: RunContext) -> list[RawItem]:
        # The files are complete or the run failed. The end record needs no request and no row count.
        ctx.mark_complete()
        return [self._done_item(None)]


# ---------------------------------------------------------------- sink

_LOCK_STATE_SQL = """
SELECT state, cycle_first_run_id, cursor_value, point_count, rows_done, rows_skipped, hold_kind
  FROM jobs.parcel_point_import WHERE source_slug = %s FOR UPDATE
"""

_BEGIN_SQL = """
UPDATE jobs.parcel_point_import
   SET state = 'running', cycle_first_run_id = %(run)s, cycle_started_at = now(), cursor_value = 0,
       pages_done = 0, rows_done = 0, rows_skipped = 0, hold_reason = NULL, hold_kind = NULL,
       updated_at = now()
 WHERE source_slug = %(slug)s
"""

# A parcel that this cycle saw already keeps the row with the most units (a parcel with two features).
# In a reprocess run, first and run are null: each row is updated, and last_run_id does not change.
_UPSERT_SQL = """
WITH r AS (
  SELECT * FROM unnest(%(apn)s::text[], %(res)s::boolean[], %(units)s::real[], %(use)s::text[],
                       %(lon)s::float8[], %(lat)s::float8[]) AS t(apn, is_res, units, land_use, lon, lat)
), up AS (
  INSERT INTO core.parcel_point AS p (county_fips, apn_norm, is_res, units, land_use, geom_m, as_of,
                                      source_id, last_run_id)
  SELECT %(fips)s, r.apn, r.is_res, r.units, r.land_use,
         ST_Transform(ST_SetSRID(ST_MakePoint(r.lon, r.lat), 4326), 5070), %(as_of)s, %(src)s, %(run)s
    FROM r
  ON CONFLICT (county_fips, apn_norm) DO UPDATE
     SET is_res = EXCLUDED.is_res, units = EXCLUDED.units, land_use = EXCLUDED.land_use,
         geom_m = EXCLUDED.geom_m, as_of = EXCLUDED.as_of, source_id = EXCLUDED.source_id,
         last_run_id = coalesce(EXCLUDED.last_run_id, p.last_run_id)
   WHERE NOT coalesce(p.last_run_id >= %(first)s AND p.source_id = EXCLUDED.source_id
                      AND p.units >= EXCLUDED.units, false)
  RETURNING (xmax = 0) AS inserted
)
SELECT count(*) FILTER (WHERE inserted), count(*) FILTER (WHERE NOT inserted) FROM up
"""

_STATS_SQL = """
SELECT count(*), count(*) FILTER (WHERE is_res), coalesce(sum(units) FILTER (WHERE is_res), 0), max(as_of)
  FROM core.parcel_point WHERE source_id = %(src)s AND last_run_id >= %(first)s
"""


class ParcelPointSink:
    """The sink of the three connectors. It writes inside the data transaction of the run."""

    async def apply(
        self, conn: AsyncConnection, ctx: RunContext, candidate: Candidate, raw_id: int
    ) -> SinkResult:
        spec = SPECS_BY_CONNECTOR.get(ctx.connector_key)
        if spec is None:
            raise LookupError(f"The connector {ctx.connector_key} is not a parcel point connector.")
        data = candidate.data
        kind = data.get("kind")
        if ctx.run_kind == "reprocess":
            # A reprocess sends no request. It does not know the source state. It changes no cycle.
            if kind == "page":
                await self._upsert(conn, ctx, spec, data, run=None, first=None)
            return SinkResult(entity_id=None)
        cur = await conn.execute(_LOCK_STATE_SQL, (spec.source_slug,))
        state = await cur.fetchone()
        if state is None:
            raise LookupError(f"jobs.parcel_point_import has no row for {spec.source_slug}.")
        status, first, position, previous = state[0], state[1], int(state[2]), state[3]
        rows_read, skipped = int(state[4]) + int(state[5]), int(state[5])
        cursor = int(data["cursor"])
        if kind == "done" and data.get("release"):
            if status != "held" or state[6] != HOLD_RESULT:
                raise CursorError(
                    f"The import of {spec.source_slug} is not held with a complete result. "
                    "The run cannot release it."
                )
            await self._finalize(conn, ctx, spec, int(first), previous, guard=False)
            return SinkResult(entity_id=None)
        if cursor == 0:
            # Position 0 starts a new cycle. An older cycle that did not end loses its place.
            await conn.execute(_BEGIN_SQL, {"run": ctx.run_id, "slug": spec.source_slug})
            status, first, position = "running", ctx.run_id, 0
            rows_read = skipped = 0
        if status != "running" or position != cursor:
            raise CursorError(
                f"The record of {spec.source_slug} has the position {cursor}. "
                f"The import is {status} at the position {position}. The run kept no data."
            )
        if kind == "page":
            written = await self._upsert(conn, ctx, spec, data, run=ctx.run_id, first=int(first))
            await conn.execute(
                """
                UPDATE jobs.parcel_point_import
                   SET cursor_value = %s, pages_done = pages_done + 1, rows_done = rows_done + %s,
                       rows_skipped = rows_skipped + %s, updated_at = now()
                 WHERE source_slug = %s
                """,
                (int(data["next"]), written, int(data.get("skipped", 0)), spec.source_slug),
            )
            return SinkResult(entity_id=None)
        if kind == "done":
            guard = ctx.params.get("allow_shrink") is not True
            await self._finalize(
                conn,
                ctx,
                spec,
                int(first),
                previous,
                guard=guard,
                count=data.get("count"),
                rows_read=rows_read,
                skipped=skipped,
            )
            return SinkResult(entity_id=None)
        raise ValueError(f"The parcel point candidate kind {kind!r} is not known.")

    async def _upsert(
        self,
        conn: AsyncConnection,
        ctx: RunContext,
        spec: SourceSpec,
        data: Mapping[str, Any],
        *,
        run: int | None,
        first: int | None,
    ) -> int:
        rows: Sequence[PointRow] = data["rows"]
        if not rows:
            return 0
        cur = await conn.execute(
            _UPSERT_SQL,
            {
                "apn": [r.apn for r in rows],
                "res": [r.is_res for r in rows],
                "units": [r.units for r in rows],
                "use": [r.land_use for r in rows],
                "lon": [r.lon for r in rows],
                "lat": [r.lat for r in rows],
                "fips": spec.county_fips,
                "as_of": data["as_of"],
                "src": ctx.source_id,
                "run": run,
                "first": first,
            },
        )
        row = await cur.fetchone()
        assert row is not None
        ctx.counters.rows_created += int(row[0])
        ctx.counters.rows_updated += int(row[1])
        return len(rows)

    async def _finalize(
        self,
        conn: AsyncConnection,
        ctx: RunContext,
        spec: SourceSpec,
        first: int,
        previous: int | None,
        *,
        guard: bool,
        count: int | None = None,
        rows_read: int = 0,
        skipped: int = 0,
    ) -> None:
        """End the cycle: check the guards, remove the old points and raw pages, store the counts.

        Guards: the row count of the source (count, None means "no check") and the shrink guard.
        """
        cur = await conn.execute(_STATS_SQL, {"src": ctx.source_id, "first": first})
        stats = await cur.fetchone()
        assert stats is not None
        points, res_points, unit_sum, as_of = int(stats[0]), int(stats[1]), float(stats[2]), stats[3]
        shrink = previous is not None and previous >= SHRINK_MIN_POINTS and points < previous * SHRINK_RATIO
        problem = None if count is None else count_problem(count, rows_read, points, skipped)
        if guard and (points == 0 or shrink or problem is not None):
            reason = (
                (problem or f"The import read {points} points. The last import had {previous or 0}.")
                + " The import removed no old point. Start a run with allow_shrink true to accept "
                "the result, or with restart true to read the source again."
            )
            await conn.execute(
                "UPDATE jobs.parcel_point_import "
                "SET state = 'held', hold_kind = 'result', hold_reason = %s, updated_at = now() "
                "WHERE source_slug = %s",
                (reason, spec.source_slug),
            )
            await _notify_held(conn, spec, reason, first)
            log.warning("Run %s: the import of %s is held. %s", ctx.run_id, spec.source_slug, reason)
            return
        cur = await conn.execute(
            "DELETE FROM core.parcel_point "
            "WHERE source_id = %s AND (last_run_id IS NULL OR last_run_id < %s)",
            (ctx.source_id, first),
        )
        removed = cur.rowcount
        await conn.execute(
            "UPDATE raw.record SET is_current = false "
            "WHERE source_id = %s AND is_current AND last_run_id < %s",
            (ctx.source_id, first),
        )
        await conn.execute(
            """
            UPDATE jobs.parcel_point_import
               SET state = 'idle', cycle_first_run_id = NULL, hold_reason = NULL, hold_kind = NULL,
                   completed_at = now(),
                   completed_run_id = %(run)s, point_count = %(points)s, res_count = %(res)s,
                   unit_sum = %(units)s, as_of = %(as_of)s, updated_at = now()
             WHERE source_slug = %(slug)s
            """,
            {
                "run": ctx.run_id,
                "points": points,
                "res": res_points,
                "units": unit_sum,
                "as_of": as_of,
                "slug": spec.source_slug,
            },
        )
        refresh_days = _int_param(ctx.params, "refresh_days", 30, 3650, REFRESH_DAYS)
        await conn.execute(
            """
            UPDATE jobs.schedule SET next_due_at = now() + make_interval(days => %s), updated_at = now()
             WHERE kind = %s AND area_id IS NULL
            """,
            (refresh_days, spec.schedule_kind),
        )
        log.info(
            "Run %s: the import of %s is complete: %s points, %s residential, %s units. "
            "The run removed %s old points.",
            ctx.run_id,
            spec.source_slug,
            points,
            res_points,
            round(unit_sum),
            removed,
        )


SINK = ParcelPointSink()
for _spec in SPECS.values():
    register_sink(ENTITY_TYPE, SINK, connector_key=_spec.connector_key)
    register_schedule_kind(_spec.schedule_kind, _spec.connector_key)
