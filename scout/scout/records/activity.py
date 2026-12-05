"""Activity, plan and nearby permit items of the area report (work package AI-4).

Sources: subsystem-area-intel.md sections 3.2, 3.3, 3.4 (steps 8 to 12), 6.2 and row AI-4.

This module has two parts.

Part 1, pure functions (no database, no network):
- LayerSpec holds one core.gis_layer row.
- map_layer_features() changes the filtered features of one layer into items for core.permit,
  core.activity_item or core.plan_item. It uses the field_map of the layer. It applies these rules:
  1. A feature with no source id gives no item.
  2. A feature whose id or group id is in deny_ids gives no item (UDOT statewide programs).
  3. A feature that the where_filter of the layer does not permit gives no item. The server applies the
     same filter. The client applies it again, so a server that ignores the filter adds no item
     (UDOT statuses, COMPASS "Built", "Denied" and "Withdrawn").
  4. Features with the same source id become one item. Their geometries are merged (UDOT segments of one pin).
  5. An activity item whose end date is before today gives no item.
  6. A layer with a group field that is not the id field gets a group id. A record with no parent is
     its own group (Boise Development Tracker).
  7. An activity or plan feature with no geometry cannot be stored (geom is NOT NULL). It becomes an
     "unplaced" item. The report summary lists it.
- band_for() gives the distance band. plan_group() gives the long-range group of a plan item.

Part 2, storage (inside the data transaction of the report job):
- store_items() writes one raw.record for each item, writes the item row and links it to the listing with
  the distance and the band. PostGIS computes the distance from the listing point to the nearest part
  of the item geometry.
  A radius query gives only the features inside the radius of one listing, and an item is shared between
  listings. Thus the geometry of an item of more than one feature (a layer with a group field, or two
  or more features with one id) keeps its stored parts and gets the new parts, up to 2,000 parts.
  The geometry of each other item is replaced. A part that the source removed stays in a merged geometry.
- copy_cached_links() copies the links of an earlier report for a layer that the cache serves.

The module imports no HTTP library. It sends no request.
"""

from __future__ import annotations

import json
import logging
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

import psycopg
from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from scout.connectors.arcgis import ArcgisFeature, ArcgisLayer
from scout.ingest.connector import RawItem
from scout.ingest.raw_store import set_parse_result, store_raw
from scout.records.apn import ApnError, normalize_apn

log = logging.getLogger(__name__)

METERS_PER_MILE = 1609.344
# Distance bands of the report (design section 3.3): the band value in miles and its outer limit in meters.
BANDS: tuple[tuple[Decimal, float], ...] = (
    (Decimal("0.25"), 0.25 * METERS_PER_MILE),
    (Decimal("0.50"), 0.50 * METERS_PER_MILE),
    (Decimal("1.00"), 1.00 * METERS_PER_MILE),
)
# Line and polygon layers are generalized to about 10 m (maxAllowableOffset). An item this far outside
# the radius still gets a link.
RADIUS_TOLERANCE_M = 15.0
# A point layer says that the feature contains the listing point. The stored shape can differ a little.
CONTAINS_TOLERANCE_M = 25.0
# Plan items with a start year after today plus 5 years go to the long-range group (design value).
LONG_RANGE_YEARS = 5
ACTOR = "connector:area_report"
# The largest count of parts in a merged item geometry (store_items(), items of more than one feature).
MAX_GEOM_PARTS = 2000
ITEM_TABLES = ("permit", "activity_item", "plan_item")
MAX_TITLE = 300
MAX_REJECT_TEXT = 300

DATE_COLUMNS = frozenset({"applied_on", "issued_on", "finaled_on", "starts_on", "ends_on", "hearing_on"})
INT_COLUMNS = frozenset({"units", "housing_units"})
YEAR_COLUMNS = frozenset({"start_year"})
BOOL_COLUMNS = frozenset({"full_closure"})
URL_COLUMNS = frozenset({"link_url", "plan_url"})
# Numeric columns with the count of digits before the decimal point.
NUMERIC_COLUMNS: dict[str, int] = {"job_value": 10, "value_usd": 12, "cost_usd": 12, "max_du_acre": 4}

# Data columns of each item table, without layer_key, external_id and the provenance columns.
TABLE_COLUMNS: dict[str, tuple[str, ...]] = {
    "permit": (
        "kind",
        "permit_type",
        "work_desc",
        "job_value",
        "units",
        "applied_on",
        "issued_on",
        "finaled_on",
        "status",
        "apn_raw",
        "apn_norm",
        "address_line",
        "detail",
        "link_url",
        "source_stale",
    ),
    "activity_item": (
        "group_id",
        "kind",
        "title",
        "description",
        "status",
        "agency",
        "starts_on",
        "ends_on",
        "hearing_on",
        "full_closure",
        "housing_units",
        "value_usd",
        "detail",
        "link_url",
        "source_stale",
    ),
    "plan_item": (
        "kind",
        "plan_name",
        "title",
        "description",
        "phase",
        "start_year",
        "cost_usd",
        "land_use",
        "max_du_acre",
        "plan_url",
        "detail",
        "source_stale",
    ),
}
LINK_COLUMN = {"permit": "permit_id", "activity_item": "activity_item_id", "plan_item": "plan_item_id"}

_URL_RE = re.compile(r"^https?://\S+$")
_ISO_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?:[T ].*)?$")
_US_DATE_RE = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})(?:\s.*)?$")


# Bands and groups -------------------------------------------------------------------------------------------


def band_for(distance_m: float) -> Decimal | None:
    """Return the distance band in miles (0.25, 0.50 or 1.00), or None for a distance over 1 mile."""
    if not isinstance(distance_m, int | float) or not math.isfinite(distance_m) or distance_m < 0:
        return None
    for band, limit in BANDS:
        if distance_m <= limit:
            return band
    return None


def plan_group(start_year: int | None, today: date) -> str:
    """Return "long_range" for a start year after today plus 5 years. Else return "default".

    An item with no start year shows by default (design section 3.2).
    """
    if start_year is not None and start_year > today.year + LONG_RANGE_YEARS:
        return "long_range"
    return "default"


# Layer ------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class LayerSpec:
    """The values of one core.gis_layer row that the report job reads."""

    key: str
    provider_key: str
    source_slug: str | None
    source_id: int | None
    parts: frozenset[str]
    item_table: str
    item_kind: str
    url: str
    geometry_type: str | None
    area_slugs: tuple[str, ...]
    query_mode: str
    out_fields: tuple[str, ...]
    strip_fields: tuple[str, ...]
    where_filter: str | None
    deny_ids: frozenset[str]
    field_map: Mapping[str, Any]
    group_field: str | None
    state: str
    fallback_for: str | None = None

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> LayerSpec:
        """Return the layer of a row mapping with the column names of core.gis_layer and source_id."""
        field_map = row.get("field_map") or {}
        if isinstance(field_map, str):
            field_map = json.loads(field_map)
        return cls(
            key=str(row["key"]),
            provider_key=str(row["provider_key"]),
            source_slug=row.get("source_slug"),
            source_id=row.get("source_id"),
            parts=frozenset(row.get("parts") or ()),
            item_table=str(row["item_table"]),
            item_kind=str(row["item_kind"]),
            url=str(row["url"]),
            geometry_type=row.get("geometry_type"),
            area_slugs=tuple(row.get("area_slugs") or ()),
            query_mode=str(row["query_mode"]),
            out_fields=tuple(row.get("out_fields") or ()),
            strip_fields=tuple(row.get("strip_fields") or ()),
            where_filter=row.get("where_filter") or None,
            deny_ids=frozenset(str(v) for v in (row.get("deny_ids") or ())),
            field_map=dict(field_map),
            group_field=row.get("group_field") or None,
            state=str(row.get("state") or "off"),
            fallback_for=row.get("fallback_for") or None,
        )

    @property
    def stale(self) -> bool:
        return self.state == "stale"

    @property
    def arcgis(self) -> ArcgisLayer:
        """Return the query values of the layer. Raise ValueError when a value breaks a client rule."""
        apn_source = self.field_map.get("apn_raw")
        return ArcgisLayer(
            key=self.key,
            provider_key=self.provider_key,
            url=self.url,
            out_fields=self.out_fields,
            strip_fields=self.strip_fields,
            geometry_type=self.geometry_type,
            where_filter=self.where_filter,
            id_field=apn_source if isinstance(apn_source, str) else None,
        )


# Values -----------------------------------------------------------------------------------------------------


def to_text(value: Any) -> str | None:
    """Return a trimmed text, or None for an empty value. A whole float gives no decimal point."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return str(int(value)) if value == int(value) else str(value)
    if isinstance(value, int | str):
        # PostgreSQL text cannot hold the NUL character.
        text = str(value).replace("\x00", "").strip()
        return text or None
    return None


def to_date(value: Any) -> date | None:
    """Return the date of an ArcGIS date value (milliseconds since 1970, UTC) or of a date text."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        if not math.isfinite(value) or not -2.3e12 < value < 7.3e12:
            return None
        return datetime.fromtimestamp(value / 1000.0, tz=UTC).date()
    if isinstance(value, str):
        text = value.strip()
        try:
            if m := _ISO_DATE_RE.match(text):
                return date(int(m[1]), int(m[2]), int(m[3]))
            if m := _US_DATE_RE.match(text):
                return date(int(m[3]), int(m[1]), int(m[2]))
        except ValueError:
            return None
    return None


def to_int(value: Any, *, low: int = 0, high: int = 2_000_000_000) -> int | None:
    """Return a whole number in the range, or None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        text = value.strip().replace(",", "")
        try:
            value = float(text)
        except ValueError:
            return None
    if isinstance(value, int | float):
        if not math.isfinite(value) or value != int(value):
            return None
        number = int(value)
        return number if low <= number <= high else None
    return None


def to_decimal(value: Any, digits: int) -> Decimal | None:
    """Return a value of 0 or more with 2 decimals and at most the given digits before the point."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = value.strip().replace(",", "").removeprefix("$").strip()
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    if not number.is_finite() or number < 0:
        return None
    number = number.quantize(Decimal("0.01"))
    return number if number < Decimal(10) ** digits else None


def to_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, int | float):
        return {0: False, 1: True}.get(value)  # type: ignore[arg-type]
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("yes", "y", "true", "t", "1"):
            return True
        if text in ("no", "n", "false", "f", "0"):
            return False
    return None


def to_url(value: Any) -> str | None:
    text = to_text(value)
    return text if text is not None and _URL_RE.fullmatch(text) else None


def _convert(column: str, value: Any) -> Any:
    if column in DATE_COLUMNS:
        return to_date(value)
    if column in INT_COLUMNS:
        return to_int(value)
    if column in YEAR_COLUMNS:
        return to_int(value, low=1990, high=2100)
    if column in BOOL_COLUMNS:
        return to_bool(value)
    if column in URL_COLUMNS:
        return to_url(value)
    if column in NUMERIC_COLUMNS:
        return to_decimal(value, NUMERIC_COLUMNS[column])
    return to_text(value)


def _source_value(rule: Any, attributes: Mapping[str, Any]) -> Any:
    """Return the value of one field_map rule (forms of scout/data/gis_layers.yaml)."""
    if isinstance(rule, str):
        return attributes.get(rule)
    if isinstance(rule, Mapping):
        if "const" in rule:
            return rule["const"]
        if "join" in rule:
            parts = [t for t in (to_text(attributes.get(str(f))) for f in rule["join"]) if t]
            return str(rule.get("sep", " ")).join(parts) or None
        if "field" in rule:
            key = to_text(attributes.get(str(rule["field"])))
            lookup = rule.get("map")
            return lookup.get(key) if key is not None and isinstance(lookup, Mapping) else None
    return None


def _rule_fields(rule: Any) -> list[str]:
    if isinstance(rule, str):
        return [rule]
    if isinstance(rule, Mapping):
        if "join" in rule:
            return [str(f) for f in rule["join"]]
        if "field" in rule and "const" not in rule:
            return [str(rule["field"])]
    return []


# Where rule -------------------------------------------------------------------------------------------------

_NAME = r"([A-Za-z_][A-Za-z0-9_]*)"
_LIST = r"\(\s*('(?:[^']|'')*'(?:\s*,\s*'(?:[^']|'')*')*)\s*\)"
_IN_RE = re.compile(rf"^{_NAME}\s+(NOT\s+)?IN\s*{_LIST}$", re.I)
_NULL_OR_RE = re.compile(rf"^{_NAME}\s+IS\s+NULL\s+OR\s+{_NAME}\s+NOT\s+IN\s*{_LIST}$", re.I)
_EQ_RE = re.compile(rf"^{_NAME}\s*=\s*('(?:[^']|'')*')$", re.I)
_VALUE_RE = re.compile(r"'((?:[^']|'')*)'")


@dataclass(frozen=True)
class WhereRule:
    """A where_filter that the client can apply again: field IN, field NOT IN, or field = value."""

    field: str
    values: frozenset[str]
    negate: bool = False
    null_ok: bool = False


def _values(text: str) -> frozenset[str]:
    return frozenset(v.replace("''", "'").strip().casefold() for v in _VALUE_RE.findall(text))


def parse_where(text: str | None) -> WhereRule | None:
    """Return the rule of a simple where_filter, or None when the client cannot read the filter."""
    if not text:
        return None
    text = text.strip()
    if m := _NULL_OR_RE.match(text):
        if m[1].lower() != m[2].lower():
            return None
        return WhereRule(m[1], _values(m[3]), negate=True, null_ok=True)
    if m := _IN_RE.match(text):
        return WhereRule(m[1], _values(m[3]), negate=bool(m[2]))
    if m := _EQ_RE.match(text):
        return WhereRule(m[1], _values(m[2]))
    return None


def where_keeps(rule: WhereRule, attributes: Mapping[str, Any]) -> bool:
    """Return False when the rule refuses the feature. The compare ignores case and outer spaces.

    A feature that does not have the field stays, because the client cannot apply the rule.
    """
    name = next((k for k in attributes if k.lower() == rule.field.lower()), None)
    if name is None:
        return True
    value = to_text(attributes[name])
    if value is None:
        return rule.null_ok
    return (value.casefold() in rule.values) != rule.negate


# Geometry ---------------------------------------------------------------------------------------------------

_SINGLE_OF = {"MultiPoint": "Point", "MultiLineString": "LineString", "MultiPolygon": "Polygon"}
_MULTI_OF = {v: k for k, v in _SINGLE_OF.items()}


def _singles(geometry: Mapping[str, Any]) -> list[dict[str, Any]]:
    kind = geometry.get("type")
    if kind in _MULTI_OF:
        return [{"type": kind, "coordinates": geometry.get("coordinates")}]
    if kind in _SINGLE_OF:
        return [{"type": _SINGLE_OF[kind], "coordinates": c} for c in geometry.get("coordinates") or []]
    if kind == "GeometryCollection":
        return [s for g in geometry.get("geometries") or [] for s in _singles(g)]
    return []


def merge_geometries(geometries: Sequence[Mapping[str, Any] | None]) -> dict[str, Any] | None:
    """Return one GeoJSON geometry with each different part of the given geometries, or None."""
    parts: list[dict[str, Any]] = []
    seen: set[str] = set()
    for geometry in geometries:
        if not isinstance(geometry, Mapping):
            continue
        for single in _singles(geometry):
            key = json.dumps(single, sort_keys=True)
            if key not in seen:
                seen.add(key)
                parts.append(single)
    if not parts:
        return None
    if len(parts) == 1:
        return parts[0]
    kinds = {p["type"] for p in parts}
    if len(kinds) == 1:
        return {"type": _MULTI_OF[kinds.pop()], "coordinates": [p["coordinates"] for p in parts]}
    return {"type": "GeometryCollection", "geometries": parts}


# Map --------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class MappedItem:
    """One item for core.permit, core.activity_item or core.plan_item."""

    table: str
    kind: str
    layer_key: str
    external_id: str
    columns: Mapping[str, Any]
    detail: Mapping[str, Any]
    geometry: Mapping[str, Any] | None
    raw_rows: tuple[Mapping[str, Any], ...]
    source_stale: bool = False
    # The count of features that gave this item.
    feature_count: int = 1

    def summary(self) -> dict[str, Any]:
        """Return the short JSON form of an unplaced item for the report summary."""
        out: dict[str, Any] = {
            "layer_key": self.layer_key,
            "table": self.table,
            "kind": self.kind,
            "external_id": self.external_id,
        }
        for name in ("title", "status", "starts_on", "ends_on", "start_year", "full_closure"):
            value = self.columns.get(name)
            if value is not None:
                out[name] = value.isoformat() if isinstance(value, date) else value
        return out


@dataclass(frozen=True)
class MapResult:
    """The items of one layer. dropped counts the features that gave no item, by reason."""

    items: tuple[MappedItem, ...] = ()
    unplaced: tuple[MappedItem, ...] = ()
    dropped: Mapping[str, int] = field(default_factory=dict)
    features: int = 0


def _json_safe(value: Any) -> Any:
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, str):
        # PostgreSQL jsonb cannot hold the NUL character.
        return value.replace("\x00", "")
    return value


def _first(values: Sequence[Any]) -> Any:
    return next((v for v in values if v is not None), None)


def _title(layer: LayerSpec, columns: Mapping[str, Any], external_id: str) -> str:
    for name in ("title", "address_line", "description", "land_use"):
        text = to_text(columns.get(name))
        if text:
            return text[:MAX_TITLE]
    return f"{layer.item_kind.replace('_', ' ')} {external_id}"[:MAX_TITLE]


def map_layer_features(layer: LayerSpec, features: Sequence[ArcgisFeature], *, today: date) -> MapResult:
    """Return the items of the filtered features of one layer. See the rules in the module text."""
    if layer.item_table not in ITEM_TABLES:
        raise ValueError(f"Layer {layer.key}: the item table {layer.item_table} is not an activity table.")
    field_map = layer.field_map
    id_rule = field_map.get("external_id")
    where = parse_where(layer.where_filter)
    mapped_fields = {f.lower() for rule in field_map.values() for f in _rule_fields(rule)}
    dropped = {"no_id": 0, "denied_id": 0, "where": 0, "ended": 0}
    groups: dict[str, list[ArcgisFeature]] = {}
    for item in features:
        attributes = item.attributes
        external_id = to_text(_source_value(id_rule, attributes))
        if external_id is None:
            dropped["no_id"] += 1
            continue
        group_value = to_text(attributes.get(layer.group_field)) if layer.group_field else None
        if external_id in layer.deny_ids or (group_value is not None and group_value in layer.deny_ids):
            dropped["denied_id"] += 1
            continue
        if where is not None and not where_keeps(where, attributes):
            dropped["where"] += 1
            continue
        groups.setdefault(external_id, []).append(item)

    items: list[MappedItem] = []
    unplaced: list[MappedItem] = []
    wanted = TABLE_COLUMNS[layer.item_table]
    for external_id, members in groups.items():
        columns: dict[str, Any] = {}
        for column, rule in field_map.items():
            if column == "external_id" or column not in wanted:
                continue
            values = [_convert(column, _source_value(rule, m.attributes)) for m in members]
            # The segments of one project can have different end dates. The item keeps the last one.
            dates = [v for v in values if v is not None] if column == "ends_on" else []
            columns[column] = max(dates) if dates else _first(values)
        ends_on = columns.get("ends_on")
        if layer.item_table == "activity_item" and isinstance(ends_on, date) and ends_on < today:
            dropped["ended"] += len(members)
            continue
        if layer.item_table == "permit":
            try:
                columns["apn_norm"] = normalize_apn(columns.get("apn_raw"))
            except ApnError:
                columns["apn_norm"] = None
        else:
            columns["title"] = _title(layer, columns, external_id)
        if layer.item_table == "plan_item" and not columns.get("plan_name"):
            columns["plan_name"] = layer.key
        if layer.item_table == "activity_item" and layer.group_field and not columns.get("group_id"):
            group_value = _first([to_text(m.attributes.get(layer.group_field)) for m in members])
            columns["group_id"] = group_value or external_id
        detail: dict[str, Any] = {}
        raw_rows: list[Mapping[str, Any]] = []
        for member in members:
            row = {str(k): _json_safe(v) for k, v in member.attributes.items()}
            if row not in raw_rows:
                raw_rows.append(row)
            for name, value in row.items():
                if value is not None and name.lower() not in mapped_fields:
                    detail.setdefault(name, value)
        mapped = MappedItem(
            table=layer.item_table,
            kind=layer.item_kind,
            layer_key=layer.key,
            external_id=external_id,
            columns=columns,
            detail=detail,
            geometry=merge_geometries([m.geometry for m in members]),
            raw_rows=tuple(raw_rows),
            source_stale=layer.stale,
            feature_count=len(members),
        )
        if mapped.geometry is None and layer.item_table != "permit":
            unplaced.append(mapped)
        else:
            items.append(mapped)
    return MapResult(tuple(items), tuple(unplaced), dropped, len(features))


# Storage ----------------------------------------------------------------------------------------------------


@dataclass
class StoreCount:
    """Counts of one store_items() call."""

    raw_changed: int = 0
    created: int = 0
    updated: int = 0
    linked: int = 0
    rejects: int = 0


_GEOM_SQL = "ST_SetSRID(ST_GeomFromGeoJSON(%(geom)s), 4326)::geography"


# The parts of the stored geometry and of the new geometry, with no part two times. The stored parts
# come first. When the stored geometry has each new part, the result is the stored geometry, so a report
# that brings no new part changes nothing. Above MAX_GEOM_PARTS the new geometry replaces the stored one.
_MERGED_GEOM_SQL = f"""(
    SELECT CASE WHEN bool_and(u.old) THEN t.geom
                WHEN count(*) > {MAX_GEOM_PARTS} THEN EXCLUDED.geom
                ELSE ST_Collect(u.g ORDER BY u.old DESC, u.path)::geography END
      FROM (SELECT DISTINCT ON (ST_AsEWKB(d.g)) d.g, d.old, d.path
              FROM (SELECT o.geom AS g, true AS old, o.path FROM ST_Dump(t.geom::geometry) o
                    UNION ALL
                    SELECT n.geom, false, n.path FROM ST_Dump(EXCLUDED.geom::geometry) n) d
             ORDER BY ST_AsEWKB(d.g), d.old DESC) u)"""  # noqa: S608 - the limit is a constant of this module.

# The geometry after an upsert. A locked geometry stays. An item of more than one feature keeps its
# stored parts and gets the new parts (%(merge_geom)s). Each other item gets the new geometry.
_NEW_GEOM_SQL = f"""CASE
    WHEN 'geom' = ANY (t.locked_fields) THEN t.geom
    WHEN %(merge_geom)s AND t.geom IS NOT NULL AND EXCLUDED.geom IS NOT NULL THEN {_MERGED_GEOM_SQL}
    ELSE EXCLUDED.geom END"""


def _upsert_sql(table: str) -> str:
    columns = TABLE_COLUMNS[table]
    names = ", ".join(columns)
    values = ", ".join(f"%({c})s" for c in columns)
    keep = ",\n  ".join(
        f"{c} = CASE WHEN '{c}' = ANY (t.locked_fields) THEN t.{c} ELSE EXCLUDED.{c} END" for c in columns
    )
    old = ", ".join(f"t.{c}" for c in columns)
    new = ", ".join(f"EXCLUDED.{c}" for c in columns)
    changed = (
        f"(({old}) IS DISTINCT FROM ({new}) "
        f"OR ST_AsBinary(t.geom) IS DISTINCT FROM ST_AsBinary({_NEW_GEOM_SQL}))"
    )
    return f"""
INSERT INTO core.{table} AS t (layer_key, external_id, {names}, geom,
                               source_id, last_run_id, created_by, updated_by)
VALUES (%(layer_key)s, %(external_id)s, {values}, {_GEOM_SQL},
        %(source_id)s, %(run_id)s, %(actor)s, %(actor)s)
ON CONFLICT (layer_key, external_id) DO UPDATE SET
  {keep},
  geom = {_NEW_GEOM_SQL},
  last_seen_at = now(),
  last_run_id = EXCLUDED.last_run_id,
  updated_at = CASE WHEN {changed} THEN now() ELSE t.updated_at END,
  updated_by = CASE WHEN {changed} THEN EXCLUDED.updated_by ELSE t.updated_by END
RETURNING id, (xmax = 0) AS inserted, hidden_at IS NOT NULL AS hidden
"""  # noqa: S608 - the table and column names are constants of this module.


_UPSERT_SQL = {table: _upsert_sql(table) for table in ITEM_TABLES}


def _link_sql(table: str) -> str:
    column = LINK_COLUMN[table]
    return f"""
INSERT INTO core.listing_item_link (listing_id, report_id, {column}, relation, distance_m, band_mi)
SELECT l.id, %(report_id)s, i.id,
       CASE WHEN (d.m = 0 AND ST_Dimension(i.geom::geometry) = 2) OR (%(point_mode)s AND d.m <= %(contains)s)
            THEN 'contains_listing' ELSE 'nearby' END,
       d.m,
       CASE WHEN d.m <= %(b1)s THEN 0.25 WHEN d.m <= %(b2)s THEN 0.50 ELSE 1.00 END
  FROM core.listing l
  JOIN core.{table} i ON i.id = %(item_id)s
  CROSS JOIN LATERAL (SELECT ST_Distance(l.geom, i.geom)::real AS m) d
 WHERE l.id = %(listing_id)s AND i.geom IS NOT NULL AND d.m <= %(max_m)s
ON CONFLICT DO NOTHING
RETURNING id
"""  # noqa: S608 - the table and column names are constants of this module.


_LINK_SQL = {table: _link_sql(table) for table in ITEM_TABLES}


def _row_params(layer: LayerSpec, item: MappedItem, run_id: int | None) -> dict[str, Any]:
    params: dict[str, Any] = {c: item.columns.get(c) for c in TABLE_COLUMNS[item.table]}
    params.update(
        kind=item.kind,
        detail=Jsonb(dict(item.detail)),
        source_stale=item.source_stale,
        layer_key=layer.key,
        external_id=item.external_id,
        geom=None if item.geometry is None else json.dumps(item.geometry),
        source_id=layer.source_id,
        run_id=run_id,
        actor=ACTOR,
        # A radius query gives only the features inside the radius of one listing. The item is shared
        # between listings. Thus an item of more than one feature keeps the parts of earlier reports.
        merge_geom=bool(layer.group_field) or item.feature_count > 1,
    )
    return params


def raw_item(layer: LayerSpec, item: MappedItem) -> RawItem:
    """Return the raw record of one item: the allowlisted attributes of its features, with no geometry."""
    return RawItem(
        external_id=f"{layer.key}:{item.external_id}",
        payload={"layer": layer.key, "rows": [dict(r) for r in item.raw_rows]},
        source_url=layer.url,
    )


async def store_items(
    conn: AsyncConnection,
    layer: LayerSpec,
    result: MapResult,
    *,
    listing_id: int,
    report_id: int,
    run_id: int,
    radius_m: float,
) -> StoreCount:
    """Write the raw records, the item rows and the listing links of one layer.

    Call it inside the data transaction of the report. A row that the database refuses (for example a bad
    geometry) becomes a raw record with parse_status "reject". The other rows stay.
    A hidden item gets no link. An item outside the radius gets no link.
    """
    if layer.source_id is None:
        raise ValueError(f"Layer {layer.key} has no core.source row. The items cannot be stored.")
    count = StoreCount()
    point_mode = layer.query_mode == "point"
    max_m = min(radius_m, METERS_PER_MILE) + RADIUS_TOLERANCE_M
    for item in result.unplaced:
        stored = await store_raw(conn, source_id=layer.source_id, run_id=run_id, item=raw_item(layer, item))
        count.raw_changed += int(stored.created or stored.changed)
        await set_parse_result(
            conn, stored.id, status="skipped", error="The feature has no geometry.", entity_type=item.table
        )
    for item in result.items:
        stored = await store_raw(conn, source_id=layer.source_id, run_id=run_id, item=raw_item(layer, item))
        count.raw_changed += int(stored.created or stored.changed)
        try:
            async with conn.transaction():
                cur = await conn.execute(_UPSERT_SQL[item.table], _row_params(layer, item, run_id))  # type: ignore[arg-type]
                row = await cur.fetchone()
                assert row is not None
                item_id, inserted, hidden = int(row[0]), bool(row[1]), bool(row[2])
                linked = 0
                if not hidden:
                    cur = await conn.execute(
                        _LINK_SQL[item.table],  # type: ignore[arg-type]
                        {
                            "report_id": report_id,
                            "listing_id": listing_id,
                            "item_id": item_id,
                            "point_mode": point_mode,
                            "contains": CONTAINS_TOLERANCE_M,
                            "b1": BANDS[0][1],
                            "b2": BANDS[1][1],
                            "max_m": max_m,
                        },
                    )
                    linked = len(await cur.fetchall())
        except psycopg.Error as exc:
            count.rejects += 1
            text = " ".join(str(exc).split())[:MAX_REJECT_TEXT]
            log.warning("Layer %s: the database refused the item %s. %s", layer.key, item.external_id, text)
            await set_parse_result(conn, stored.id, status="reject", error=text, entity_type=item.table)
            continue
        count.created += int(inserted)
        count.updated += int(not inserted)
        count.linked += linked
        await set_parse_result(conn, stored.id, status="ok", entity_type=item.table, entity_id=item_id)
    return count


_COPY_SQL = """
INSERT INTO core.listing_item_link (listing_id, report_id, permit_id, activity_item_id, plan_item_id,
                                    relation, distance_m, band_mi)
SELECT k.listing_id, %(report_id)s, k.permit_id, k.activity_item_id, k.plan_item_id,
       k.relation, k.distance_m, k.band_mi
  FROM core.listing_item_link k
  LEFT JOIN core.permit p ON p.id = k.permit_id
  LEFT JOIN core.activity_item a ON a.id = k.activity_item_id
  LEFT JOIN core.plan_item q ON q.id = k.plan_item_id
 WHERE k.report_id = %(source_report_id)s AND k.listing_id = %(listing_id)s
   AND coalesce(p.layer_key, a.layer_key, q.layer_key) = %(layer_key)s
   AND coalesce(p.hidden_at, a.hidden_at, q.hidden_at) IS NULL
   AND (k.distance_m <= %(max_m)s OR k.relation = 'on_parcel')
   AND (a.ends_on IS NULL OR a.ends_on >= %(today)s)
ON CONFLICT DO NOTHING
RETURNING id
"""


async def copy_cached_links(
    conn: AsyncConnection,
    layer_key: str,
    *,
    listing_id: int,
    report_id: int,
    source_report_id: int,
    radius_m: float,
    today: date,
) -> int:
    """Copy the links of an earlier report of the same listing for one layer. Return the count.

    The copy leaves out a hidden item, an activity item that ended before today and an item outside the
    radius of the new report.
    """
    cur = await conn.execute(
        _COPY_SQL,
        {
            "report_id": report_id,
            "source_report_id": source_report_id,
            "listing_id": listing_id,
            "layer_key": layer_key,
            "max_m": min(radius_m, METERS_PER_MILE) + RADIUS_TOLERANCE_M,
            "today": today,
        },
    )
    return len(await cur.fetchall())
