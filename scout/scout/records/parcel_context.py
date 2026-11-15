"""Parcel part of the area report (work package AI-5).

Sources: subsystem-area-intel.md sections 3.2, 3.4 (steps 8, 9 and 13), 5.1, 6.3 and row AI-5.
subsystem-property-context.md sections 5.2 and 5.3.

The report job (scout.jobs.area_report) calls this module through one handler and one post step.
install() registers them. scout.jobs.tasks calls install() for the worker.

Layers. The handler serves each core.gis_layer row with the item table parcel, parcel_district or
parcel_document. Each layer has one role:

| Role      | Layers                                           | Query                                    |
|-----------|--------------------------------------------------|------------------------------------------|
| primary   | slco_parcels, lehi_parcels, ada_parcels          | The matcher of PC-2: APN, point, 5 m buffer |
| fallback  | ugrc_lir_utah (fallback_for lehi_parcels)        | The matcher, when the primary has no parcel |
| attribute | slco_legal, ugrc_lir_slco, slc_parcels (apn mode) | The parcel number of the matched parcel  |
| attribute | slco_zones, lehi_zoning, lehi_subdivisions       | The exact listing point                  |
| district  | ugrc_tax_entities, ada_school_zones, ada_districts_* | The exact listing point              |
| document  | ada_subdivisions                                 | The exact listing point                  |

Rules:
1. The parcel number comes only from the stored listing (core.listing_detail.parcel_apn). The job sends
   no RealtyAPI request.
2. The primary query follows the matcher of PC-2. The attribute query by APN is first. Then the point
   query. Then the 5 m buffer query. A buffer result keeps only the parcels that contain the point.
   If no parcel contains the point, it keeps the parcels within 5 m. The matcher sorts them by distance.
3. lehi_parcels has two id fields. The query uses PARCELID first, then PARCEL_NO. The id field that
   equals the parcel number gives apn_raw. When lehi_parcels gives no parcel, the job queries the
   fallback layer ugrc_lir_utah.
4. A field that is not in the allowlist of the layer never reaches this module (scout.connectors.arcgis
   drops it). slc_parcels needs outFields=*, so this module also keeps only the fields of SLC_KEEP_FIELDS
   before it writes raw.record.
5. Several layers can give the same column. merge_columns() selects the value. The layer with the lower
   rank wins: primary 0, legal description 1, other APN layers 2, point layers 3. flags.field_layers
   records the layer of each column. A column in locked_fields keeps its value.
6. The tax values (market_value, taxable_value, tax_rate and the others) go through store_match() of PC-2.
   For slco_parcels, ugrc_lir_utah and ada_parcels the field maps of PC-4 give these values, so the report
   and the PC-4 path store the same numbers.
7. Ada HOMEEXEMPT is a negative number. raw.record and flags.HOMEEXEMPT keep the sign.
   exemption_amount holds the size as a positive number (the PC-4 rule).
8. A taxing entity is stored with rate_info for information only. No code of this module adds the rates.
9. One raw.record is written for the selected parcel only. The other parcels of a buffer result are not
   stored.
10. All database writes run in the post step, inside the data transaction of the report. A failed write
    of one layer changes only the outcome of that layer.

The module imports no HTTP library. Each request goes through the ArcgisClient of the report job.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from psycopg import AsyncConnection, sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from scout.connectors.arcgis import (
    NO_DISTANCE_HOSTS,
    ArcgisClient,
    ArcgisFeature,
    ArcgisQuery,
    ArcgisResult,
    apn_query,
    envelope_around,
    envelope_query,
    point_query,
    radius_query,
    short_text,
)
from scout.connectors.parcels.geometry import contains, distance_m
from scout.connectors.parcels.layers import ADA, LAYERS_BY_KEY, SLCO, UTAH, count, money, tax_rate, year
from scout.connectors.parcels.layers import slc_context as slc_city_context
from scout.ingest.connector import RawItem
from scout.ingest.raw_store import set_parse_result, store_raw
from scout.jobs.area_report import (
    RESULT_OUTCOMES,
    FetchContext,
    LayerHandler,
    StoreContext,
    register_handler,
    register_post_step,
    unregister_handler,
    unregister_post_step,
)
from scout.records.activity import ACTOR, LayerSpec, _source_value, to_date, to_text, to_url
from scout.records.apn import ApnError, normalize_apn
from scout.records.match import (
    PARCEL_VALUE_COLUMNS,
    ListingInput,
    MatchResult,
    ParcelRow,
    match_parcel,
    store_match,
)

log = logging.getLogger(__name__)

PARCEL_TABLES = ("parcel", "parcel_district", "parcel_document")
# The primary parcel layer of each county (design section 5.1: P1, P7, P12) and the fallback P8.
COUNTY_OF_LAYER: Mapping[str, str] = {
    "slco_parcels": SLCO,
    "lehi_parcels": UTAH,
    "ugrc_lir_utah": UTAH,
    "ada_parcels": ADA,
}
PRIMARY_KEYS = ("slco_parcels", "lehi_parcels", "ada_parcels")
# Other id fields of a layer. The query tries them after the id field of field_map.apn_raw.
ALT_ID_FIELDS: Mapping[str, tuple[str, ...]] = {"lehi_parcels": ("PARCEL_NO",)}
# Layer fields that go to core.parcel.flags with the value of the layer.
FLAG_FIELDS: Mapping[str, tuple[str, ...]] = {
    "slco_parcels": ("lot_use", "neighborhood_code", "parent_parcel"),
    "lehi_parcels": ("TOT_CUR_TAXES", "BOOK_PAGE", "GLA_BEDROOMS_RES", "BATHROOMS_RES", "UNIT_COUNT_1"),
    "ada_parcels": ("HOMEEXEMPT", "SECTION"),
}
# Keep list of the Salt Lake City parcel layer (design section 5.1, row P6).
SLC_KEEP_FIELDS = frozenset(
    name.lower()
    for name in (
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
    )
)
# Columns of core.parcel that store_match() of PC-2 writes.
MATCH_COLUMNS: tuple[str, ...] = ("unit", *PARCEL_VALUE_COLUMNS)
# Columns of core.parcel that work package AI-1 added and that a layer can give.
EXT_COLUMNS: tuple[str, ...] = (
    "acres",
    "land_use_code",
    "housing_units",
    "subdivision",
    "lot",
    "block",
    "legal_desc",
    "zoning_class",
    "zoning_code_url",
    "future_land_use",
    "last_vesting_entry",
)
MERGE_COLUMNS: tuple[str, ...] = (*MATCH_COLUMNS, *EXT_COLUMNS)
DOC_REF_KINDS = frozenset({"book_page", "entry", "instrument"})
SCRATCH_KEY = "parcel_context"
# The buffer query asks for a little more than 5 m, because the client rounds the distance to 0.001 mile.
BUFFER_QUERY_EXTRA_M = 1.5
BUFFER_TOLERANCE_M = 0.5
RANK_PRIMARY, RANK_LEGAL, RANK_APN, RANK_POINT, RANK_UNKNOWN = 0, 1, 2, 3, 9
MAX_TEXT = 4000
NO_PARCEL_TEXT = "The report has no parcel. The app did not store this result."
NO_APN_TEXT = "The report has no parcel number. The layer was not queried."


# Legal description ------------------------------------------------------------------------------------------

_LOT_ITEM = r"\d+[A-Z]?"
_LOT_RE = re.compile(rf"\bLOTS?\s+({_LOT_ITEM}(?:\s*(?:&|,|AND|THRU|THROUGH|TO|-)\s*{_LOT_ITEM})*)", re.I)
_BLOCK_RE = re.compile(r"\b(?:BLK|BLOCK)\s+(\d+[A-Z]?|[A-Z])\b", re.I)
# A Salt Lake County Recorder reference: book, dash, page with 4 digits. A parcel number with dashes
# (15-13-428-019-0000) does not match, because no dash can be next to the reference.
_BOOK_PAGE_RE = re.compile(r"(?<![\d-])(\d{3,5})-(\d{4})(?![\d-])")


@dataclass(frozen=True)
class LegalParts:
    """The parts of a legal description text. Each part can be empty."""

    lot: str | None = None
    block: str | None = None
    book_pages: tuple[str, ...] = ()


def parse_legal(text: str | None, *, book_pages: bool = True) -> LegalParts:
    """Return the lot, the block and the book-page numbers of a legal description.

    Example: "W 61 FT OF LOTS 1 & 44 BLK 3 QUAYLES ADD. ... 3827-0033 9167-1581" gives the lot "1 & 44",
    the block "3" and the references 3827-0033 and 9167-1581. The function reads the first lot text
    and the first block text. It keeps the order of the references and removes duplicates.
    """
    if not text:
        return LegalParts()
    lot = _LOT_RE.search(text)
    block = _BLOCK_RE.search(text)
    refs: list[str] = []
    if book_pages:
        for m in _BOOK_PAGE_RE.finditer(text):
            ref = f"{m[1]}-{m[2]}"
            if ref not in refs:
                refs.append(ref)
    return LegalParts(
        lot=" ".join(lot[1].split()).upper() if lot else None,
        block=block[1].upper() if block else None,
        book_pages=tuple(refs),
    )


# Values -----------------------------------------------------------------------------------------------------


def to_acres(value: Any) -> Decimal | None:
    """Return an area in acres with 4 decimals, or None for a missing, negative or invalid value."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value).replace(",", "").strip())
    except (InvalidOperation, ValueError):
        return None
    if not number.is_finite() or number < 0 or number >= Decimal(1_000_000):
        return None
    return number.quantize(Decimal("0.0001"))


def to_units(value: Any) -> float | None:
    """Return a count of housing units (0 or more), or None."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(str(value).replace(",", "").strip())
    except ValueError:
        return None
    return number if math.isfinite(number) and 0 <= number <= 1_000_000 else None


def to_rate_info(value: Any) -> Decimal | None:
    """Return a district rate with 6 decimals for information, or None. The app never adds these values."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return None
    if not number.is_finite() or abs(number) >= Decimal(10_000):
        return None
    return number.quantize(Decimal("0.000001"))


def _text(value: Any) -> str | None:
    text = to_text(value)
    return text[:MAX_TEXT] if text else None


_COLUMN_PARSERS: Mapping[str, Any] = {
    "market_value": money,
    "land_value": money,
    "building_value": money,
    "taxable_value": money,
    "exemption_amount": money,
    "tax_rate": tax_rate,
    "year_built": year,
    "building_sqft": count,
    "acres": to_acres,
    "housing_units": to_units,
    "zoning_code_url": to_url,
}


def map_columns(layer: LayerSpec, attributes: Mapping[str, Any]) -> dict[str, Any]:
    """Return the core.parcel columns that the field_map of the layer gives. A missing value is None."""
    out: dict[str, Any] = {}
    for column, rule in layer.field_map.items():
        if column in MERGE_COLUMNS:
            out[column] = _COLUMN_PARSERS.get(column, _text)(_source_value(rule, attributes))
    return out


def _json_value(value: Any) -> Any:
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, str):
        return value.replace("\x00", "")
    return value


def raw_attributes(layer: LayerSpec, attributes: Mapping[str, Any]) -> dict[str, Any]:
    """Return the attributes for raw.record. The Salt Lake City parcel layer keeps only its keep list."""
    items = attributes.items()
    if layer.out_fields == ("*",):
        items = [(k, v) for k, v in items if str(k).lower() in SLC_KEEP_FIELDS]  # type: ignore[assignment]
    return {str(k): _json_value(v) for k, v in items}


# Geometry ---------------------------------------------------------------------------------------------------


def geojson_rings(geometry: Mapping[str, Any] | None) -> list[tuple[tuple[float, float], ...]]:
    """Return each ring of a GeoJSON Polygon or MultiPolygon. Other types give an empty list."""
    if not isinstance(geometry, Mapping):
        return []
    kind, coordinates = geometry.get("type"), geometry.get("coordinates") or []
    polygons = [coordinates] if kind == "Polygon" else coordinates if kind == "MultiPolygon" else []
    rings: list[tuple[tuple[float, float], ...]] = []
    for polygon in polygons:
        for ring in polygon:
            points = tuple((float(p[0]), float(p[1])) for p in ring)
            if len(points) >= 3:
                rings.append(points)
    return rings


# Merge ------------------------------------------------------------------------------------------------------


def layer_rank(layer: LayerSpec | None) -> tuple[int, str]:
    """Return the rank of a layer for the column merge. The lower rank wins."""
    if layer is None:
        return (RANK_UNKNOWN, "")
    if layer.key in COUNTY_OF_LAYER:
        return (RANK_PRIMARY, layer.key)
    if layer.item_table == "parcel" and layer.item_kind == "legal":
        return (RANK_LEGAL, layer.key)
    if layer.item_table == "parcel" and layer.query_mode == "apn":
        return (RANK_APN, layer.key)
    return (RANK_POINT, layer.key)


@dataclass
class Contribution:
    """What one layer gives to the parcel of the report."""

    layer_key: str
    rank: tuple[int, str]
    columns: dict[str, Any] = field(default_factory=dict)
    flags: dict[str, Any] = field(default_factory=dict)
    districts: list[tuple[str, Decimal | None]] | None = None
    documents: list[tuple[str, str, str | None, date | None]] | None = None
    raw: list[RawItem] = field(default_factory=list)
    features: int = 0
    items: int = 0


def merge_columns(
    current: Mapping[str, Any],
    owners: Mapping[str, str],
    ranks: Mapping[str, tuple[int, str]],
    locked: frozenset[str],
    contributions: Sequence[Contribution],
) -> tuple[dict[str, Any], dict[str, str]]:
    """Return the new column values and the layer of each column.

    current: the stored values. owners: the stored layer of each column (flags.field_layers).
    ranks: the rank of each known layer. A layer that is not known has the last rank.

    Rules:
    - A locked column does not change.
    - A layer with a value takes a column that has no layer, that it has already, or that a layer with
      a higher rank number has.
    - A layer with no value for a column that it has clears the column.
    """
    values = {c: current.get(c) for c in MERGE_COLUMNS}
    layers = {c: k for c, k in owners.items() if c in MERGE_COLUMNS and isinstance(k, str)}
    unknown = (RANK_UNKNOWN, "")
    # The layer with the highest rank number goes first. A better layer then replaces its values.
    for part in sorted(contributions, key=lambda c: c.rank, reverse=True):
        for column, value in part.columns.items():
            if column not in MERGE_COLUMNS or column in locked:
                continue
            owner = layers.get(column)
            if value is None:
                if owner == part.layer_key:
                    values[column] = None
                    del layers[column]
                continue
            if owner is None or owner == part.layer_key or part.rank <= ranks.get(owner, unknown):
                values[column] = value
                layers[column] = part.layer_key
    return values, layers


# Parcel source for the matcher ------------------------------------------------------------------------------


class PrimaryQueryFailed(Exception):
    """A query of a primary parcel layer gave no usable answer. result holds the outcome."""

    def __init__(self, result: ArcgisResult) -> None:
        super().__init__(result.error_text or result.outcome)
        self.result = result


@dataclass(frozen=True)
class Candidate:
    """One parcel of a query result: the matcher row and the feature of the layer."""

    row: ParcelRow
    feature: ArcgisFeature


def _apn_or_none(value: Any) -> str | None:
    try:
        return normalize_apn(to_text(value))
    except ApnError:
        return None


def build_row(
    layer: LayerSpec,
    county_fips: str,
    attributes: Mapping[str, Any],
    apn_raw: str,
    fetched_at: datetime | None,
) -> ParcelRow:
    """Return the matcher row of one parcel feature. Raise ValueError for an unusable parcel number."""
    columns = map_columns(layer, attributes)
    values = {c: columns[c] for c in PARCEL_VALUE_COLUMNS if columns.get(c) is not None}
    unit = columns.get("unit")
    tax_year = year(_source_value(layer.field_map.get("tax_year"), attributes), 1990)
    flags: dict[str, Any] = {"source_layer": layer.key}
    shared = LAYERS_BY_KEY.get(layer.key)
    if shared is not None and shared.key in COUNTY_OF_LAYER:
        # The field map of PC-4 gives the tax values, so both paths store the same numbers.
        base = shared.mapper(attributes, fetched_at)
        values.update(base.values)
        unit = base.unit or unit
        tax_year = base.tax_year if base.tax_year is not None else tax_year
        flags.update(base.flags)
    for name in FLAG_FIELDS.get(layer.key, ()):
        value = _json_value(attributes.get(name))
        if value is not None:
            flags[name] = value
    return ParcelRow(
        county_fips=county_fips,
        apn_raw=apn_raw,
        unit=unit,
        tax_year=tax_year,
        values=values,
        flags=flags,
        fetched_at=fetched_at,
    )


class ReportParcelSource:
    """ParcelSource of the PC-2 matcher over the ArcGIS client of the report and one catalog layer."""

    def __init__(
        self,
        client: ArcgisClient,
        layer: LayerSpec,
        county_fips: str,
        *,
        lon: float,
        lat: float,
        listing_apn: str | None,
    ) -> None:
        self.layer = layer
        self._client = client
        self._arcgis = layer.arcgis
        self._county = county_fips
        self._lon, self._lat = lon, lat
        self._listing_apn = listing_apn
        primary = self._arcgis.id_field
        if primary is None:
            raise ValueError(f"Layer {layer.key} has no id field (field_map.apn_raw).")
        self.id_fields: tuple[str, ...] = (primary, *ALT_ID_FIELDS.get(layer.key, ()))
        self.results: list[ArcgisResult] = []
        self.candidates: dict[str, Candidate] = {}

    async def _query(self, query: ArcgisQuery, *, tolerate_error: bool = False) -> ArcgisResult | None:
        result = await self._client.query(self._arcgis, query)
        self.results.append(result)
        if result.outcome in RESULT_OUTCOMES:
            return result
        if tolerate_error and result.outcome == "error" and result.requests_made > 0:
            # A second id field can have a number type. Some servers then refuse the text compare.
            log.info("Layer %s: the query of a second id field failed. The job continues.", self.layer.key)
            return None
        raise PrimaryQueryFailed(result)

    def _parcel_number(self, attributes: Mapping[str, Any], id_field: str | None) -> str | None:
        """Return the parcel number text of a feature: the id field that equals the listing APN."""
        fields = (id_field,) if id_field else self.id_fields
        texts = [t for t in (to_text(attributes.get(f)) for f in fields) if t]
        for text in texts:
            if self._listing_apn is not None and _apn_or_none(text) == self._listing_apn:
                return text
        return texts[0] if texts else None

    def _candidates(self, result: ArcgisResult, id_field: str | None) -> list[Candidate]:
        out: list[Candidate] = []
        for feature in result.features:
            apn_raw = self._parcel_number(feature.attributes, id_field)
            if apn_raw is None:
                continue
            try:
                row = build_row(self.layer, self._county, feature.attributes, apn_raw, result.fetched_at)
            except ValueError as exc:
                log.warning("Layer %s: one feature has no usable parcel number. %s", self.layer.key, exc)
                continue
            rings = geojson_rings(feature.geometry)
            if rings:
                inside = contains(rings, self._lon, self._lat)
                meters = 0.0 if inside else round(distance_m(rings, self._lon, self._lat), 2)
                row = replace(row, contains_point=inside, distance_m=meters)
            out.append(Candidate(row, feature))
        return out

    def _keep(self, candidates: Sequence[Candidate]) -> list[ParcelRow]:
        for candidate in candidates:
            self.candidates[candidate.row.apn_norm] = candidate
        return [c.row for c in candidates]

    async def query_apn(self, apn_norm: str) -> Sequence[ParcelRow]:
        for number, id_field in enumerate(self.id_fields):
            result = await self._query(apn_query(apn_norm, id_field=id_field), tolerate_error=number > 0)
            if result is None:
                continue
            found = [c for c in self._candidates(result, id_field) if c.row.apn_norm == apn_norm]
            if found:
                return self._keep(found)
        return []

    async def query_point(self, lon: float, lat: float, buffer_m: float) -> Sequence[ParcelRow]:
        if buffer_m <= 0:
            query = point_query(lon, lat)
        elif self._arcgis.host in NO_DISTANCE_HOSTS:
            # The host ignores the distance parameter. The box can give more parcels than the circle.
            query = envelope_query(envelope_around(lon, lat, buffer_m), exact=True)
        else:
            query = radius_query(lon, lat, buffer_m + BUFFER_QUERY_EXTRA_M, exact=True)
        result = await self._query(query)
        assert result is not None
        candidates = self._candidates(result, None)
        inside = [c for c in candidates if c.row.contains_point is True]
        if inside:
            # Only the parcels that contain the point stay (a condo stack has more than one).
            return self._keep(inside)
        if buffer_m <= 0:
            # The server says that each parcel intersects the point. The matcher sorts by distance.
            return self._keep(candidates)
        limit = buffer_m + BUFFER_TOLERANCE_M
        near = [c for c in candidates if c.row.distance_m is not None and c.row.distance_m <= limit]
        return self._keep(near)


def combine_results(
    layer_key: str,
    results: Sequence[ArcgisResult],
    outcome: str,
    features: tuple[ArcgisFeature, ...] = (),
    text: str | None = None,
) -> ArcgisResult:
    """Return one result for the report row of a layer that got more than one query."""
    last = results[-1] if results else None
    times = [r.fetched_at for r in results if r.fetched_at is not None]
    return ArcgisResult(
        layer_key=layer_key,
        outcome=outcome,
        features=features,
        pages=sum(r.pages for r in results),
        requests_made=sum(r.requests_made for r in results),
        http_status=last.http_status if last else None,
        error_text=text,
        duration_ms=sum(r.duration_ms for r in results),
        fetched_at=max(times) if times else None,
    )


# State of one report ----------------------------------------------------------------------------------------


@dataclass
class ParcelState:
    """The parcel values of one report. The fetch step and the post step share it."""

    primary_key: str | None
    county_fips: str | None
    listing_apn: str | None = None
    listing_unit: str | None = None
    address_line: str | None = None
    stored_parcel_id: int | None = None
    stored_apn: str | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    resolved: bool = False
    primary_result: ArcgisResult | None = None
    # None when the primary queries failed, or when the primary layer had no parcel and the fallback
    # queries failed. A result with the method none means: each query worked and no parcel matched.
    match: MatchResult | None = None
    match_layer: str | None = None
    candidate: Candidate | None = None
    contributions: dict[str, Contribution] = field(default_factory=dict)


def _state(scratch: Mapping[str, Any]) -> ParcelState | None:
    state = scratch.get(SCRATCH_KEY)
    return state if isinstance(state, ParcelState) else None


def primary_layer(catalog: Mapping[str, LayerSpec]) -> LayerSpec | None:
    """Return the primary parcel layer of the listing areas, or None."""
    for key in PRIMARY_KEYS:
        layer = catalog.get(key)
        if layer is not None and layer.fallback_for is None:
            return layer
    return None


_STATE_SQL = """
SELECT l.address_line, l.unit, d.parcel_apn, c.parcel_id, p.apn_norm
  FROM core.listing l
  LEFT JOIN core.listing_detail d ON d.listing_id = l.id
  LEFT JOIN core.listing_context c ON c.listing_id = l.id
  LEFT JOIN core.parcel p ON p.id = c.parcel_id
 WHERE l.id = %s
"""


async def _match_on(
    ctx: FetchContext, state: ParcelState, layer: LayerSpec
) -> tuple[ArcgisResult, MatchResult | None, Candidate | None]:
    """Run the matcher on one layer. Return the report result, the match and the selected parcel."""
    county = COUNTY_OF_LAYER[layer.key]
    job = ctx.job
    listing = ListingInput(
        listing_id=job.listing_id,
        county_fips=county,
        lon=job.lon,
        lat=job.lat,
        apn=state.listing_apn,
        unit=state.listing_unit,
        address_line=state.address_line,
    )
    source = ReportParcelSource(
        ctx.client, layer, county, lon=job.lon, lat=job.lat, listing_apn=_apn_or_none(state.listing_apn)
    )
    try:
        match = await match_parcel(listing, source)
    except PrimaryQueryFailed as exc:
        failed = exc.result
        result = replace(
            combine_results(layer.key, source.results, failed.outcome, text=failed.error_text),
            http_status=failed.http_status,
        )
        return result, None, None
    if match.parcel is None:
        return combine_results(layer.key, source.results, "empty", text=match.reason), match, None
    candidate = source.candidates[match.parcel.apn_norm]
    truncated = any(r.outcome == "truncated" for r in source.results)
    result = combine_results(
        layer.key,
        source.results,
        "ok",
        (candidate.feature,),
        "One query had more records than its pages. The match used the received records."
        if truncated
        else None,
    )
    return result, match, candidate


async def _resolve(ctx: FetchContext, state: ParcelState) -> ArcgisResult:
    """Run the primary parcel queries one time for the report. Later calls return the same result."""
    async with state.lock:
        if state.resolved:
            assert state.primary_result is not None
            return state.primary_result
        assert state.primary_key is not None
        layer = ctx.catalog[state.primary_key]
        try:
            result, match, candidate = await _match_on(ctx, state, layer)
            match_layer = layer.key
            if match is None or match.parcel is None:
                fallback = next(
                    (
                        s
                        for s in sorted(ctx.catalog.values(), key=lambda s: s.key)
                        if s.fallback_for == layer.key and s.state != "off" and s.key in COUNTY_OF_LAYER
                    ),
                    None,
                )
                if fallback is not None:
                    other, other_match, other_candidate = await _match_on(ctx, state, fallback)
                    ctx.extra[fallback.key] = other
                    if other_match is None:
                        # The fallback query failed. The app does not know if the parcel is there.
                        # No match result makes the report keep the stored parcel link.
                        match, candidate = None, None
                    elif other_match.parcel is not None:
                        match, candidate, match_layer = other_match, other_candidate, fallback.key
        except Exception as exc:  # noqa: BLE001 - the other layers of the report must continue.
            log.exception("Report %s: the parcel match failed.", ctx.job.report_id)
            text = f"The parcel match did not run. {type(exc).__name__}: {short_text(exc)}"
            result, match, candidate, match_layer = (
                ArcgisResult(layer.key, "error", error_text=text),
                None,
                None,
                layer.key,
            )
        state.primary_result, state.match, state.candidate, state.match_layer = (
            result,
            match,
            candidate,
            match_layer,
        )
        state.resolved = True
        return result


async def report_parcel(ctx: FetchContext) -> tuple[str | None, Mapping[str, Any] | None] | None:
    """Return the parcel number and the GeoJSON polygon of the parcel that this report matched.

    The house permit part (AI-6) calls this function in its fetch step. The function runs the primary
    parcel queries one time for the report. Return None when this report does not query the primary
    parcel layer (a cached result, or an area with no parcel layer). The caller then reads the stored
    parcel. Return (None, None) when the queries gave no parcel.
    """
    state = _state(ctx.scratch)
    if state is None or state.primary_key is None or state.primary_key not in ctx.planned:
        return None
    await _resolve(ctx, state)
    if state.match is None or state.match.parcel is None or state.candidate is None:
        return (None, None)
    return (state.match.parcel.apn_norm, state.candidate.feature.geometry)


# Handler ----------------------------------------------------------------------------------------------------


def _first_usable(
    features: Sequence[ArcgisFeature], id_field: str | None, apn: str | None
) -> ArcgisFeature | None:
    """Return the feature of the parcel: the id field equals the APN. With no APN, the first feature."""
    for feature in features:
        if apn is None or id_field is None or _apn_or_none(feature.attributes.get(id_field)) == apn:
            return feature
    return None


def _raw_item(layer: LayerSpec, name: str, rows: Sequence[Mapping[str, Any]]) -> RawItem:
    return RawItem(
        external_id=f"{layer.key}:{name}"[:300],
        payload={"layer": layer.key, "rows": [raw_attributes(layer, r) for r in rows]},
        source_url=layer.url,
    )


def attribute_contribution(
    layer: LayerSpec, features: Sequence[ArcgisFeature], apn: str | None, *, listing_id: int | None = None
) -> Contribution:
    """Return the columns of an attribute layer (legal text, zoning, subdivision, city fields)."""
    part = Contribution(layer.key, layer_rank(layer), features=len(features))
    by_apn = layer.query_mode == "apn"
    id_field = layer.arcgis.id_field if by_apn else None
    feature = _first_usable(features, id_field, apn if by_apn else None)
    if feature is None:
        return part
    attributes = feature.attributes
    part.columns = map_columns(layer, attributes)
    legal = part.columns.get("legal_desc")
    if legal:
        parsed = parse_legal(legal, book_pages=layer.item_kind == "legal")
        for column, value in (("lot", parsed.lot), ("block", parsed.block)):
            if part.columns.get(column) is None and value is not None:
                part.columns[column] = value
        if parsed.book_pages:
            part.documents = [(ref, "book_page", "legal", None) for ref in parsed.book_pages]
    if layer.out_fields == ("*",) and "PARCEL_PIN" in {str(k).upper() for k in attributes}:
        # The Salt Lake City parcel layer: zoning and flags only (subsystem-property-context.md 5.2).
        _, _, _, flags = slc_city_context(attributes)
        part.flags = {**flags, "context_layer": layer.key}
    # With no parcel number, the name of the raw record is the listing. The record is then not parsed.
    part.raw = [_raw_item(layer, apn or f"listing-{listing_id}", [attributes])]
    part.items = 1
    return part


def district_contribution(layer: LayerSpec, features: Sequence[ArcgisFeature]) -> Contribution:
    """Return the district rows of a district layer. rate_info is information only."""
    part = Contribution(layer.key, layer_rank(layer), features=len(features), districts=[])
    assert part.districts is not None
    seen: set[str] = set()
    for feature in features:
        name = _text(_source_value(layer.field_map.get("name"), feature.attributes))
        if name is None or name in seen:
            continue
        seen.add(name)
        rate = to_rate_info(_source_value(layer.field_map.get("rate_info"), feature.attributes))
        part.districts.append((name[:300], rate))
        part.raw.append(_raw_item(layer, name, [feature.attributes]))
    part.items = len(part.districts)
    return part


def document_contribution(layer: LayerSpec, features: Sequence[ArcgisFeature]) -> Contribution:
    """Return the recorded document references of a document layer (Ada subdivision plats)."""
    part = Contribution(layer.key, layer_rank(layer), features=len(features), documents=[])
    assert part.documents is not None
    seen: set[str] = set()
    field_map = layer.field_map
    for feature in features:
        attributes = feature.attributes
        ref = _text(_source_value(field_map.get("doc_ref"), attributes))
        kind = _text(_source_value(field_map.get("ref_kind"), attributes))
        if ref is None or kind not in DOC_REF_KINDS or ref in seen:
            continue
        seen.add(ref)
        doc_type = _text(_source_value(field_map.get("doc_type"), attributes)) or layer.item_kind
        recorded = to_date(_source_value(field_map.get("recorded_on"), attributes))
        part.documents.append((ref[:200], kind, doc_type, recorded))
        part.raw.append(_raw_item(layer, ref, [attributes]))
    part.items = len(part.documents)
    return part


def primary_contribution(layer: LayerSpec, candidate: Candidate, row: ParcelRow) -> Contribution:
    """Return the columns, the flags and the document references of the matched parcel."""
    attributes = candidate.feature.attributes
    part = Contribution(layer.key, layer_rank(layer), features=1, items=1)
    part.columns = map_columns(layer, attributes)
    for column in MATCH_COLUMNS:
        # The matcher row holds the tax values of the PC-4 field map.
        part.columns[column] = row.unit if column == "unit" else row.values.get(column)
    legal = part.columns.get("legal_desc")
    if legal:
        parsed = parse_legal(legal, book_pages=False)
        for column, value in (("lot", parsed.lot), ("block", parsed.block)):
            if part.columns.get(column) is None and value is not None:
                part.columns[column] = value
    part.flags = dict(row.flags)
    vesting = part.columns.get("last_vesting_entry")
    part.documents = [(str(vesting)[:200], "entry", "vesting", None)] if vesting else []
    part.raw = [_raw_item(layer, row.apn_norm, [attributes])]
    return part


class ParcelHandler(LayerHandler):
    """Handler of the layers with the item tables parcel, parcel_district and parcel_document."""

    def claims(self, layer: LayerSpec, parts: frozenset[str]) -> bool:
        return layer.item_table in PARCEL_TABLES

    async def prepare(self, conn: AsyncConnection, ctx: FetchContext) -> None:
        primary = primary_layer(ctx.catalog)
        state = ParcelState(
            primary_key=primary.key if primary else None,
            county_fips=COUNTY_OF_LAYER[primary.key] if primary else None,
        )
        cur = await conn.execute(_STATE_SQL, (ctx.job.listing_id,))
        row = await cur.fetchone()
        if row is not None:
            state.address_line, state.listing_unit, state.listing_apn = row[0], row[1], to_text(row[2])
            state.stored_parcel_id = None if row[3] is None else int(row[3])
            state.stored_apn = row[4]
        ctx.scratch[SCRATCH_KEY] = state

    async def _parcel_apn(self, ctx: FetchContext, state: ParcelState) -> str | None:
        """Return the parcel number for the attribute layers: the matched parcel, else the stored parcel."""
        if state.primary_key is not None and state.primary_key in ctx.planned:
            await _resolve(ctx, state)
            if state.match is not None:
                return state.match.parcel.apn_norm if state.match.parcel else None
        return state.stored_apn

    async def fetch(self, ctx: FetchContext, layer: LayerSpec) -> ArcgisResult:
        state = _state(ctx.scratch)
        if state is None:
            raise RuntimeError("The parcel handler has no state. The job did not call prepare().")
        if layer.key == state.primary_key:
            return await _resolve(ctx, state)
        if layer.item_table == "parcel" and layer.query_mode == "apn":
            apn = await self._parcel_apn(ctx, state)
            if apn is None:
                return ArcgisResult(layer.key, "empty", error_text=NO_APN_TEXT)
            return await ctx.client.query(layer.arcgis, apn_query(apn, return_geometry=False))
        if layer.query_mode != "point":
            raise ValueError(f"Layer {layer.key}: the query mode {layer.query_mode} has no parcel query.")
        return await ctx.client.query(
            layer.arcgis, point_query(ctx.job.lon, ctx.job.lat, return_geometry=False)
        )

    async def store(
        self, conn: AsyncConnection, ctx: StoreContext, layer: LayerSpec, result: ArcgisResult
    ) -> int:
        """Prepare the rows of the layer. The post step apply_parcel() writes them. Return the item count."""
        state = _state(ctx.scratch)
        if state is None:
            raise RuntimeError("The parcel handler has no state. The job did not call prepare().")
        if layer.key == state.primary_key:
            matched = state.match is not None and state.match.parcel is not None
            return int(matched and state.match_layer == layer.key)
        if layer.item_table == "parcel_district":
            part = district_contribution(layer, result.features)
        elif layer.item_table == "parcel_document":
            part = document_contribution(layer, result.features)
        else:
            apn = state.stored_apn
            if state.match is not None:
                apn = state.match.parcel.apn_norm if state.match.parcel else None
            part = attribute_contribution(layer, result.features, apn, listing_id=ctx.job.listing_id)
        state.contributions[layer.key] = part
        return part.items

    async def copy_cached(
        self, conn: AsyncConnection, ctx: StoreContext, layer: LayerSpec, source_report_id: int
    ) -> None:
        """A cached parcel layer needs no copy. The parcel rows belong to the listing, not to a report."""


# Storage ----------------------------------------------------------------------------------------------------

_ROW_COLUMNS = ("id", "tax_year", *MERGE_COLUMNS, "flags", "locked_fields")
_SELECT_ROW = sql.SQL("SELECT {} FROM core.parcel").format(
    sql.SQL(", ").join(sql.Identifier(c) for c in _ROW_COLUMNS)
)

_GEOM_SQL = """
UPDATE core.parcel p
   SET geom = CASE WHEN 'geom' = ANY (p.locked_fields) OR g.geom IS NULL THEN p.geom ELSE g.geom END,
       layer_key = %(layer_key)s,
       fetched_at = coalesce(%(fetched_at)s::timestamptz, p.fetched_at)
  FROM (SELECT CASE WHEN m IS NULL OR ST_IsEmpty(m) THEN NULL ELSE m::geography END AS geom
          FROM (SELECT ST_Multi(ST_CollectionExtract(
                         CASE WHEN ST_IsValid(x) THEN x ELSE ST_MakeValid(x) END, 3)) AS m
                  FROM (SELECT ST_SetSRID(ST_GeomFromGeoJSON(%(geom)s::text), 4326) AS x) s) t) g
 WHERE p.id = %(id)s
"""

_DISTANCE_SQL = """
UPDATE core.parcel p
   SET match_distance_m = (SELECT ST_Distance(l.geom, p.geom)::real FROM core.listing l WHERE l.id = %s)
 WHERE p.id = %s AND p.geom IS NOT NULL
"""

_COPY_DETAILS_SQL = (
    """
    INSERT INTO core.parcel_district (parcel_id, layer_key, name, kind, rate_info)
    SELECT %(new)s, layer_key, name, kind, rate_info FROM core.parcel_district WHERE parcel_id = %(old)s
    ON CONFLICT DO NOTHING
    """,
    """
    INSERT INTO core.parcel_document (parcel_id, doc_ref, ref_kind, doc_type, recorded_on, link_url,
                                      layer_key)
    SELECT %(new)s, doc_ref, ref_kind, doc_type, recorded_on, link_url, layer_key
      FROM core.parcel_document WHERE parcel_id = %(old)s
    ON CONFLICT DO NOTHING
    """,
)

# The point layer rows of the old parcel go to the new parcel. A layer that has rows there is not copied.
_COPY_POINT_DETAILS_SQL = (
    """
    INSERT INTO core.parcel_district (parcel_id, layer_key, name, kind, rate_info)
    SELECT %(new)s, o.layer_key, o.name, o.kind, o.rate_info
      FROM core.parcel_district o
     WHERE o.parcel_id = %(old)s AND o.layer_key = ANY (%(keys)s)
       AND NOT EXISTS (SELECT 1 FROM core.parcel_district n
                        WHERE n.parcel_id = %(new)s AND n.layer_key = o.layer_key)
    ON CONFLICT DO NOTHING
    """,
    """
    INSERT INTO core.parcel_document (parcel_id, doc_ref, ref_kind, doc_type, recorded_on, link_url,
                                      layer_key)
    SELECT %(new)s, o.doc_ref, o.ref_kind, o.doc_type, o.recorded_on, o.link_url, o.layer_key
      FROM core.parcel_document o
     WHERE o.parcel_id = %(old)s AND o.layer_key = ANY (%(keys)s)
    ON CONFLICT DO NOTHING
    """,
)

_FLU_SQL = """
SELECT q.layer_key, coalesce(q.land_use, q.title)
  FROM core.listing_item_link k JOIN core.plan_item q ON q.id = k.plan_item_id
 WHERE k.report_id = %s AND k.relation = 'contains_listing' AND q.kind = 'future_land_use'
   AND q.hidden_at IS NULL
 ORDER BY k.distance_m, q.id
 LIMIT 1
"""

_SUMMARY_SQL = """
SELECT p.id, p.apn_norm, p.county_fips, p.tax_year, c.parcel_match, p.layer_key, p.match_distance_m,
       (SELECT count(*) FROM core.parcel_district d WHERE d.parcel_id = p.id),
       (SELECT count(*) FROM core.parcel_document d WHERE d.parcel_id = p.id)
  FROM core.listing_context c JOIN core.parcel p ON p.id = c.parcel_id
 WHERE c.listing_id = %s
"""


async def _select_row(
    conn: AsyncConnection, where: sql.Composable, params: Sequence[Any]
) -> dict[str, Any] | None:
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(sql.SQL("{} WHERE {}").format(_SELECT_ROW, where), params)
    return await cur.fetchone()


def _db_value(value: Any) -> Any:
    return Jsonb(value) if isinstance(value, dict) else value


async def _write_columns(
    conn: AsyncConnection, parcel_id: int, changes: Mapping[str, Any], flags: Mapping[str, Any], run_id: int
) -> None:
    """Write the changed columns and the flags of one parcel row. The column names are constants."""
    unknown = sorted(set(changes) - set(MERGE_COLUMNS))
    if unknown:
        raise ValueError(f"The column(s) {unknown} are not parcel columns of the report.")
    sets = [sql.SQL("{} = %s").format(sql.Identifier(c)) for c in changes]
    sets.append(sql.SQL("flags = %s, last_seen_at = now(), last_run_id = %s"))
    params: list[Any] = [*changes.values(), Jsonb(dict(flags)), run_id]
    if changes:
        sets.append(sql.SQL("updated_at = now(), updated_by = %s"))
        params.append(ACTOR)
    params.append(parcel_id)
    await conn.execute(
        sql.SQL("UPDATE core.parcel SET {} WHERE id = %s").format(sql.SQL(", ").join(sets)), params
    )


def _flags_json(flags: Mapping[str, Any]) -> dict[str, Any]:
    return json.loads(json.dumps(dict(flags), default=str))


async def _point_values_of_old_parcel(
    conn: AsyncConnection, ctx: StoreContext, state: ParcelState, existing: Mapping[str, Any] | None
) -> tuple[int | None, list[str], list[Contribution]]:
    """Return the point layer values of the old parcel when the report matched an other parcel.

    A point layer result is of the listing point, not of the parcel number. This report can have that
    result in the cache, or not in its parts. Then the result must go to the new parcel, or the values
    stay empty until the cache time ends. A layer with a new result in this report is not in the answer.
    The values of an APN layer are of the old parcel number. They do not go to the new parcel.

    Return the id of the old parcel, the layer keys, and one contribution with columns for each layer.
    """
    match = state.match
    old_id = state.stored_parcel_id
    if match is None or match.parcel is None or old_id is None:
        return None, [], []
    if state.stored_apn == match.parcel.apn_norm or (existing is not None and int(existing["id"]) == old_id):
        return None, [], []
    keys = sorted(
        key
        for key, layer in ctx.catalog.items()
        if layer.item_table in PARCEL_TABLES
        and layer.query_mode == "point"
        and layer.state != "off"
        and key not in state.contributions
    )
    if not keys:
        return None, [], []
    old = await _select_row(conn, sql.SQL("id = %s"), (old_id,))
    if old is None:
        return None, [], []
    owners = (old["flags"] or {}).get("field_layers") or {}
    parts: list[Contribution] = []
    for key in keys:
        columns = {
            c: old[c] for c, k in owners.items() if k == key and c in MERGE_COLUMNS and old[c] is not None
        }
        if columns:
            parts.append(Contribution(key, layer_rank(ctx.catalog[key]), columns=columns))
    return old_id, keys, parts


async def _store_columns(
    conn: AsyncConnection, ctx: StoreContext, state: ParcelState, parts: Sequence[Contribution]
) -> tuple[int | None, bool]:
    """Merge and write the columns of the parcel. Return the parcel id and True for a new row."""
    job = ctx.job
    ranks = {key: layer_rank(layer) for key, layer in ctx.catalog.items()}
    match = state.match
    primary = match.parcel if match is not None else None
    existing: dict[str, Any] | None
    carried_from: int | None = None
    if primary is not None:
        existing = await _select_row(
            conn,
            sql.SQL("county_fips = %s AND apn_norm = %s AND tax_year IS NOT DISTINCT FROM %s FOR UPDATE"),
            (primary.county_fips, primary.apn_norm, primary.tax_year),
        )
        base: Mapping[str, Any] = existing or {}
        if existing is None:
            # A new tax year gives a new row. The values of the other layers come from the newest row.
            older = await _select_row(
                conn,
                sql.SQL(
                    "county_fips = %s AND apn_norm = %s ORDER BY tax_year DESC NULLS LAST, id DESC LIMIT 1"
                ),
                (primary.county_fips, primary.apn_norm),
            )
            if older is not None:
                carried_from = int(older["id"])
                owners_old = (older["flags"] or {}).get("field_layers") or {}
                keep = {
                    c: k for c, k in owners_old.items() if ranks.get(k, (RANK_UNKNOWN, ""))[0] != RANK_PRIMARY
                }
                base = {**{c: older[c] for c in keep if c in MERGE_COLUMNS}, "flags": {"field_layers": keep}}
        moved_from, moved_keys, moved_parts = await _point_values_of_old_parcel(conn, ctx, state, existing)
        parts = [*moved_parts, *parts]
    elif match is None and state.stored_parcel_id is not None:
        existing = await _select_row(conn, sql.SQL("id = %s FOR UPDATE"), (state.stored_parcel_id,))
        base = existing or {}
        if existing is None:
            return None, False
    else:
        return None, False

    old_flags: dict[str, Any] = dict(base.get("flags") or {})
    owners = old_flags.get("field_layers") if isinstance(old_flags.get("field_layers"), dict) else {}
    locked = frozenset(base.get("locked_fields") or ())
    values, layers = merge_columns(base, owners or {}, ranks, locked, parts)
    flags = {k: v for k, v in old_flags.items() if k != "field_layers"}
    for part in sorted(parts, key=lambda c: c.rank, reverse=True):
        flags.update(part.flags)
    flags["field_layers"] = dict(sorted(layers.items()))
    flags = _flags_json(flags)

    if primary is not None:
        assert match is not None
        layer = ctx.catalog[state.match_layer or ""]
        if layer.source_id is None:
            raise ValueError(f"Layer {layer.key} has no core.source row. The parcel cannot be stored.")
        row = replace(
            primary,
            unit=values.get("unit"),
            values={c: values[c] for c in PARCEL_VALUE_COLUMNS if values.get(c) is not None},
            flags=flags,
        )
        stored = MatchResult(match.method, row, match.candidates, match.reason)
        parcel_id = await store_match(
            conn,
            listing_id=job.listing_id,
            result=stored,
            source_id=layer.source_id,
            actor=ACTOR,
            run_id=job.run_id,
        )
        assert parcel_id is not None
        changes = {c: values[c] for c in EXT_COLUMNS if values[c] != base.get(c) or existing is None}
        await _write_columns(
            conn, parcel_id, {c: _db_value(v) for c, v in changes.items()}, flags, job.run_id
        )
        feature = state.candidate.feature if state.candidate else None
        await conn.execute(
            _GEOM_SQL,
            {
                "id": parcel_id,
                "layer_key": layer.key,
                "fetched_at": primary.fetched_at,
                "geom": json.dumps(feature.geometry) if feature and feature.geometry else None,
            },
        )
        await conn.execute(_DISTANCE_SQL, (job.listing_id, parcel_id))
        if carried_from is not None:
            for statement in _COPY_DETAILS_SQL:
                await conn.execute(statement, {"new": parcel_id, "old": carried_from})
        if moved_from is not None and moved_from != parcel_id and moved_keys:
            for statement in _COPY_POINT_DETAILS_SQL:
                await conn.execute(statement, {"new": parcel_id, "old": moved_from, "keys": moved_keys})
        return parcel_id, existing is None

    assert existing is not None
    parcel_id = int(existing["id"])
    changes = {c: values[c] for c in MERGE_COLUMNS if values[c] != existing.get(c)}
    await _write_columns(conn, parcel_id, {c: _db_value(v) for c, v in changes.items()}, flags, job.run_id)
    return parcel_id, False


async def _store_details(conn: AsyncConnection, parcel_id: int, layer: LayerSpec, part: Contribution) -> None:
    """Replace the district rows and the document rows that one layer gave for the parcel."""
    if part.districts is not None:
        await conn.execute(
            "DELETE FROM core.parcel_district WHERE parcel_id = %s AND layer_key = %s", (parcel_id, layer.key)
        )
        for name, rate in part.districts:
            await conn.execute(
                "INSERT INTO core.parcel_district (parcel_id, layer_key, name, kind, rate_info) "
                "VALUES (%s, %s, %s, %s, %s)",
                (parcel_id, layer.key, name, layer.item_kind, rate),
            )
    if part.documents is not None:
        await conn.execute(
            "DELETE FROM core.parcel_document WHERE parcel_id = %s AND layer_key = %s", (parcel_id, layer.key)
        )
        for ref, kind, doc_type, recorded in part.documents:
            await conn.execute(
                """
                INSERT INTO core.parcel_document (parcel_id, doc_ref, ref_kind, doc_type, recorded_on,
                                                  layer_key)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (parcel_id, doc_ref) DO UPDATE
                   SET ref_kind = EXCLUDED.ref_kind, doc_type = EXCLUDED.doc_type,
                       recorded_on = coalesce(EXCLUDED.recorded_on, core.parcel_document.recorded_on),
                       layer_key = EXCLUDED.layer_key
                """,
                (parcel_id, ref, kind, doc_type, recorded, layer.key),
            )


async def _store_raw(
    conn: AsyncConnection, ctx: StoreContext, layer: LayerSpec, part: Contribution, parcel_id: int | None
) -> None:
    if layer.source_id is None:
        raise ValueError(f"Layer {layer.key} has no core.source row. The raw records cannot be stored.")
    for item in part.raw:
        stored = await store_raw(conn, source_id=layer.source_id, run_id=ctx.job.run_id, item=item)
        ctx.records_changed += int(stored.created or stored.changed)
        if parcel_id is None:
            await set_parse_result(
                conn, stored.id, status="skipped", error=NO_PARCEL_TEXT, entity_type="parcel"
            )
        else:
            await set_parse_result(conn, stored.id, status="ok", entity_type="parcel", entity_id=parcel_id)


def _mark_failed(ctx: StoreContext, layer_key: str, exc: BaseException) -> None:
    outcome = ctx.outcomes.get(layer_key)
    log.error("Report %s, layer %s: the parcel store step failed. %s", ctx.job.report_id, layer_key, exc)
    if outcome is not None:
        outcome.outcome, outcome.failed, outcome.item_count = "error", True, 0
        outcome.error_text = f"The store step failed. {type(exc).__name__}: {short_text(exc)}"


async def apply_parcel(conn: AsyncConnection, ctx: StoreContext) -> None:
    """Post step of the report job: write the parcel, its districts, its documents and the raw records."""
    state = _state(ctx.scratch)
    if state is None:
        return
    job = ctx.job
    usable = {
        key: part
        for key, part in state.contributions.items()
        if key in ctx.outcomes and ctx.outcomes[key].outcome in RESULT_OUTCOMES
    }
    parts = [part for part in usable.values() if part.columns or part.flags]
    match = state.match if state.resolved else None
    primary_part: Contribution | None = None
    if match is not None and match.parcel is not None and state.candidate is not None:
        layer = ctx.catalog[state.match_layer or ""]
        primary_part = primary_contribution(layer, state.candidate, match.parcel)
        usable[layer.key] = primary_part
        parts.append(primary_part)
    if "parcel" in job.parts:
        cur = await conn.execute(_FLU_SQL, (job.report_id,))
        found = await cur.fetchone()
        if found is not None and found[1]:
            plan = ctx.catalog.get(found[0])
            parts.append(
                Contribution(found[0], layer_rank(plan), columns={"future_land_use": _text(found[1])})
            )

    parcel_id: int | None = None
    try:
        async with conn.transaction():
            if match is not None and match.parcel is None:
                # Each query worked and no parcel matched. The listing keeps no parcel link.
                first = next((k for k in PRIMARY_KEYS if k in ctx.catalog), None)
                source_id = ctx.catalog[first].source_id if first else None
                if source_id is not None:
                    await store_match(
                        conn,
                        listing_id=job.listing_id,
                        result=match,
                        source_id=source_id,
                        actor=ACTOR,
                        run_id=job.run_id,
                    )
            else:
                parcel_id, created = await _store_columns(conn, ctx, state, parts)
                if primary_part is not None:
                    ctx.rows_created += int(created)
                    ctx.rows_updated += int(not created)
    except Exception as exc:  # noqa: BLE001 - a failed parcel write must not stop the report.
        parcel_id = None
        key = state.match_layer if primary_part is not None else state.primary_key
        if key is not None and key in ctx.outcomes:
            _mark_failed(ctx, key, exc)
        else:
            log.exception("Report %s: the parcel columns were not stored.", job.report_id)

    for key in sorted(usable):
        part, layer = usable[key], ctx.catalog[key]
        outcome = ctx.outcomes.get(key)
        ctx.records_seen += part.features
        try:
            async with conn.transaction():
                await _store_raw(conn, ctx, layer, part, parcel_id)
                if parcel_id is not None:
                    await _store_details(conn, parcel_id, layer, part)
        except Exception as exc:  # noqa: BLE001 - one failed layer must not stop the report.
            _mark_failed(ctx, key, exc)
            continue
        if parcel_id is None and part.items and outcome is not None and outcome.outcome in RESULT_OUTCOMES:
            outcome.item_count = 0
            outcome.error_text = NO_PARCEL_TEXT
            # The cache query needs fetched_at. A result that was not stored must not be a cache source.
            outcome.fetched_at = None
            if outcome.outcome == "ok":
                outcome.outcome = "empty"

    cur = await conn.execute(_SUMMARY_SQL, (job.listing_id,))
    row = await cur.fetchone()
    if row is None:
        ctx.summary["parcel"] = None
    else:
        ctx.summary["parcel"] = {
            "parcel_id": int(row[0]),
            "apn": row[1],
            "county_fips": row[2],
            "tax_year": row[3],
            "match": row[4],
            "layer_key": row[5],
            "match_distance_m": None if row[6] is None else round(float(row[6]), 1),
            "districts": int(row[7]),
            "documents": int(row[8]),
        }


# Registration -----------------------------------------------------------------------------------------------

HANDLER = ParcelHandler()


def install() -> None:
    """Register the parcel handler and the post step with the report job. A second call changes nothing."""
    register_handler(HANDLER)
    register_post_step(apply_parcel)


def uninstall() -> None:
    """Remove the parcel handler and the post step. Tests use this function."""
    unregister_handler(HANDLER)
    unregister_post_step(apply_parcel)
