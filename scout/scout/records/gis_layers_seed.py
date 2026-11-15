"""Layer catalog seed builder (subsystem-area-intel.md sections 5 and 6.1, work package AI-2).

scout/data/gis_layers.yaml holds one entry for each GIS layer that the area report can query.
This module reads the file, checks each rule of the catalog and writes the SQL seed
scout/db/seeds/gis_layers.sql for the tables core.source and core.gis_layer.

Rules of the seed:
- A new layer gets state "off". Only the metadata check (scout/scout/records/gis_layer_check.py) sets
  the planned state, after one metadata request confirmed each field of the layer.
- A later load updates the definition of a layer. It keeps the state of a layer that an admin changed.
  A change of the URL or of a field list sets the layer off again (trigger of migration 0350).
- The seed is idempotent. It does not delete a row. It needs no network.

Load it with psql:

    psql -X -v ON_ERROR_STOP=1 -d scoutguide -f scout/db/seeds/gis_layers.sql

Usage:
    python -m scout.records.gis_layers_seed            Write scout/db/seeds/gis_layers.sql.
    python -m scout.records.gis_layers_seed --check    Exit with 1 if the seed file is not up to date.

This module opens no network connection.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

from scout.egress.deny import is_egress_denied_host

PROJECT_DIR = Path(__file__).resolve().parents[2]
DATA_FILE = PROJECT_DIR / "data" / "gis_layers.yaml"
SEED_FILE = PROJECT_DIR / "db" / "seeds" / "gis_layers.sql"

# Personal data fields (subsystem-area-intel.md row AI-2). No out_fields entry can match it.
# The same pattern is the CHECK of core.gis_layer.out_fields (migration 0320).
OWNER_FIELD_RE = re.compile(r"owner|own_|care_|applicant|contact|phone|e_?mail|mgr", re.I)
# Staff and person fields that the AI-2 research found in the layers. No out_fields entry can match it.
STAFF_FIELD_RE = re.compile(
    r"inspector|engineer|manager|prjmjr|creator|editor|^author$|_user$|sponsor|developerid|careof|mailto",
    re.I,
)
# Fields of a wildcard layer that must match a strip pattern (OWNER_FIELD_RE, STAFF_FIELD_RE and the
# care-of and name-list fields of the Salt Lake City parcel layer).
PERSONAL_FIELD_RE = re.compile(OWNER_FIELD_RE.pattern + "|" + STAFF_FIELD_RE.pattern + "|multi_names", re.I)

KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
AREA_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}$")
DESIGN_REF_RE = re.compile(r"^[PA][0-9]{1,2}$")
FIELD_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
STRIP_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}\*?$")
# An ArcGIS layer URL ends with the service type and a numeric layer id (design section 5).
LAYER_URL_RE = re.compile(r"^https://[a-z0-9.-]+/\S*/(?:MapServer|FeatureServer)/([0-9]{1,4})$")
VERSION_RE = re.compile(r"^[0-9]{4}\.[0-9]+$")

PARTS = ("parcel", "house_permit", "activity", "plan")
QUERY_MODES = ("radius", "point", "apn")
GEOMETRIES = ("point", "line", "polygon")
STATES = ("active", "stale", "off")
MAX_NOTE = 500
MAX_WHERE = 500

# Item kinds of each item table. The CHECK constraints of migration 0320 hold the first four lists.
ITEM_KINDS: dict[str, frozenset[str]] = {
    "permit": frozenset({"building", "right_of_way"}),
    "activity_item": frozenset({"road_project", "closure", "roadwork_event", "development"}),
    "plan_item": frozenset(
        {
            "rtp_project",
            "tip_project",
            "cip_project",
            "five_year_plan",
            "future_land_use",
            "general_plan_area",
        }
    ),
    "parcel": frozenset({"parcel", "legal", "zoning", "subdivision"}),
    "parcel_district": frozenset({"school", "fire", "sewer_water", "tax_entity", "cra"}),
    "parcel_document": frozenset({"plat", "vesting", "legal"}),
}

# Columns of each item table that a field_map can fill (migrations 0300 and 0320).
ITEM_COLUMNS: dict[str, frozenset[str]] = {
    "parcel": frozenset(
        {
            "apn_raw",
            "unit",
            "tax_year",
            "market_value",
            "land_value",
            "building_value",
            "taxable_value",
            "exemption_amount",
            "tax_district",
            "tax_rate",
            "year_built",
            "building_sqft",
            "construction",
            "zoning",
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
        }
    ),
    "parcel_district": frozenset({"name", "rate_info"}),
    "parcel_document": frozenset({"doc_ref", "ref_kind", "doc_type", "recorded_on", "link_url"}),
    "permit": frozenset(
        {
            "external_id",
            "permit_type",
            "work_desc",
            "job_value",
            "units",
            "applied_on",
            "issued_on",
            "finaled_on",
            "status",
            "apn_raw",
            "address_line",
            "link_url",
        }
    ),
    "activity_item": frozenset(
        {
            "external_id",
            "group_id",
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
            "link_url",
        }
    ),
    "plan_item": frozenset(
        {
            "external_id",
            "plan_name",
            "title",
            "description",
            "phase",
            "start_year",
            "cost_usd",
            "land_use",
            "max_du_acre",
            "plan_url",
        }
    ),
}

# Columns that each field_map of an item table must fill (NOT NULL columns and the unique key).
REQUIRED_COLUMNS: dict[str, frozenset[str]] = {
    "permit": frozenset({"external_id"}),
    "activity_item": frozenset({"external_id", "title"}),
    "plan_item": frozenset({"external_id", "plan_name", "title"}),
    "parcel_district": frozenset({"name"}),
    "parcel_document": frozenset({"doc_ref", "ref_kind"}),
    "parcel": frozenset(),
}
# A parcel row of kind "parcel" needs the parcel number.
REQUIRED_PARCEL_COLUMNS = frozenset({"apn_raw"})

# core.source rows that other packages add. PC-4 adds them in 0360_pc_4_parcel_providers.sql.
EXTERNAL_SOURCES = frozenset({"slco-gis", "slc-gis", "ugrc", "ada-gis"})

ACTOR = "seed:gis_layers"


class SeedError(ValueError):
    """The catalog file has a value that is not valid."""


@dataclass(frozen=True)
class Source:
    """One core.source row of a layer owner."""

    slug: str
    name: str
    provider: str
    licence: str
    attribution: str


@dataclass(frozen=True)
class Layer:
    """One core.gis_layer row."""

    key: str
    design_ref: str
    provider: str
    source: str
    parts: tuple[str, ...]
    item_table: str
    item_kind: str
    url: str
    geometry: str
    areas: tuple[str, ...]
    query_mode: str
    out_fields: tuple[str, ...]
    strip_fields: tuple[str, ...]
    where_filter: str | None
    deny_ids: tuple[str, ...]
    field_map: dict[str, Any]
    group_field: str | None
    fallback_for: str | None
    state: str
    state_note: str | None
    licence_note: str | None

    @property
    def wildcard(self) -> bool:
        return self.out_fields == ("*",)

    @property
    def layer_id(self) -> int:
        match = LAYER_URL_RE.match(self.url)
        assert match is not None
        return int(match.group(1))

    @property
    def host(self) -> str:
        return urlsplit(self.url).hostname or ""


@dataclass(frozen=True)
class Catalog:
    """All values of gis_layers.yaml after the checks."""

    version: str
    research_checked_on: dt.date
    sources: tuple[Source, ...]
    layers: tuple[Layer, ...]

    def layer(self, key: str) -> Layer:
        for layer in self.layers:
            if layer.key == key:
                return layer
        raise KeyError(key)


# Field map ------------------------------------------------------------------------------------------------


def map_source_fields(value: Any) -> list[str]:
    """Return the source fields that one field_map value reads. A constant reads no field."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, Mapping):
        if "const" in value:
            return []
        if "join" in value:
            return [str(f) for f in value["join"]]
        if "field" in value:
            return [str(value["field"])]
    return []


def field_map_sources(field_map: Mapping[str, Any]) -> list[str]:
    """Return each source field of a field_map, in order, with no repeat."""
    seen: dict[str, None] = {}
    for value in field_map.values():
        for name in map_source_fields(value):
            seen.setdefault(name, None)
    return list(seen)


def _check_map_value(w: str, column: str, value: Any) -> None:
    if isinstance(value, str):
        if not FIELD_RE.match(value):
            raise SeedError(f"{w}: field_map.{column} names the field {value!r}, which is not a valid name.")
        return
    if not isinstance(value, Mapping):
        raise SeedError(f"{w}: field_map.{column} must be a field name or a mapping.")
    forms = [k for k in ("const", "join", "field") if k in value]
    if len(forms) != 1:
        raise SeedError(f"{w}: field_map.{column} must have exactly one of const, join or field.")
    form = forms[0]
    if form == "const":
        if set(value) != {"const"} or not isinstance(value["const"], str | int | float | bool):
            raise SeedError(f"{w}: field_map.{column} has a const that is not a single value.")
    elif form == "join":
        fields = value["join"]
        if set(value) - {"join", "sep"} or not isinstance(fields, list) or len(fields) < 2:
            raise SeedError(
                f"{w}: field_map.{column} join needs a list of 2 or more fields and an optional sep."
            )
        if not all(isinstance(f, str) and FIELD_RE.match(f) for f in fields):
            raise SeedError(f"{w}: field_map.{column} join has a field name that is not valid.")
        if not isinstance(value.get("sep", " "), str):
            raise SeedError(f"{w}: field_map.{column} sep must be text.")
    else:
        lookup = value.get("map")
        if set(value) != {"field", "map"} or not isinstance(lookup, Mapping) or not lookup:
            raise SeedError(f"{w}: field_map.{column} needs field and a non-empty map.")
        if not isinstance(value["field"], str) or not FIELD_RE.match(value["field"]):
            raise SeedError(f"{w}: field_map.{column} names a field that is not valid.")
        if not all(isinstance(k, str) for k in lookup):
            raise SeedError(f"{w}: field_map.{column} map keys must be text. Quote each key.")


# Reader ---------------------------------------------------------------------------------------------------


def _text(entry: Mapping[str, Any], name: str, w: str, *, required: bool = True) -> str | None:
    value = entry.get(name)
    if value is None or value == "":
        if required:
            raise SeedError(f"{w}: the value {name} is missing.")
        return None
    if not isinstance(value, str):
        raise SeedError(f"{w}: the value {name} must be text.")
    if len(value) > MAX_NOTE:
        raise SeedError(f"{w}: the value {name} is longer than {MAX_NOTE} characters.")
    return value.strip()


def _names(entry: Mapping[str, Any], name: str, w: str, *, required: bool = True) -> tuple[str, ...]:
    value = entry.get(name)
    if value is None:
        if required:
            raise SeedError(f"{w}: the list {name} is missing.")
        return ()
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise SeedError(f"{w}: {name} must be a list of text values.")
    if len(set(value)) != len(value):
        raise SeedError(f"{w}: {name} has a value two times.")
    if required and not value:
        raise SeedError(f"{w}: the list {name} is empty.")
    return tuple(value)


def _source(entry: Any, i: int) -> Source:
    w = f"sources[{i}]"
    if not isinstance(entry, Mapping):
        raise SeedError(f"{w}: each source must be a mapping.")
    slug = _text(entry, "slug", w) or ""
    if not SLUG_RE.match(slug):
        raise SeedError(f"{w}: the slug {slug!r} is not valid.")
    provider = _text(entry, "provider", w) or ""
    if not SLUG_RE.match(provider):
        raise SeedError(f"{w}: the provider key {provider!r} is not valid.")
    return Source(
        slug=slug,
        name=_text(entry, "name", w) or "",
        provider=provider,
        licence=_text(entry, "licence", w) or "",
        attribution=_text(entry, "attribution", w) or "",
    )


def _layer(entry: Any, i: int) -> Layer:
    if not isinstance(entry, Mapping):
        raise SeedError(f"layers[{i}]: each layer must be a mapping.")
    key = entry.get("key")
    if not isinstance(key, str) or not KEY_RE.match(key):
        raise SeedError(f"layers[{i}]: the key {key!r} is not valid.")
    w = f"layer {key}"
    known = {
        "key",
        "design_ref",
        "provider",
        "source",
        "parts",
        "item_table",
        "item_kind",
        "url",
        "geometry",
        "areas",
        "query_mode",
        "out_fields",
        "strip_fields",
        "where_filter",
        "deny_ids",
        "field_map",
        "group_field",
        "fallback_for",
        "state",
        "state_note",
        "licence_note",
    }
    unknown = sorted(set(entry) - known)
    if unknown:
        raise SeedError(f"{w}: the values {', '.join(unknown)} are not known.")

    design_ref = _text(entry, "design_ref", w) or ""
    if not DESIGN_REF_RE.match(design_ref):
        raise SeedError(f"{w}: design_ref {design_ref!r} must be a row of design section 5, for example P1.")
    provider = _text(entry, "provider", w) or ""
    source = _text(entry, "source", w) or ""
    if not SLUG_RE.match(provider) or not SLUG_RE.match(source):
        raise SeedError(f"{w}: the provider key or the source slug is not valid.")

    parts = _names(entry, "parts", w)
    if not set(parts) <= set(PARTS):
        raise SeedError(f"{w}: parts must be a subset of {', '.join(PARTS)}.")
    item_table = _text(entry, "item_table", w) or ""
    if item_table not in ITEM_KINDS:
        raise SeedError(f"{w}: the item table {item_table!r} is not known.")
    item_kind = _text(entry, "item_kind", w) or ""
    if item_kind not in ITEM_KINDS[item_table]:
        raise SeedError(f"{w}: the item kind {item_kind!r} is not valid for the table {item_table}.")

    url = _text(entry, "url", w) or ""
    match = LAYER_URL_RE.match(url)
    if match is None:
        raise SeedError(f"{w}: the URL must be https and end with MapServer or FeatureServer and a layer id.")
    parsed = urlsplit(url)
    if parsed.query or parsed.fragment or parsed.port or parsed.username:
        raise SeedError(f"{w}: the URL must have no query, fragment, port or user name.")
    if is_egress_denied_host(parsed.hostname or ""):
        raise SeedError(f"{w}: the URL host is on the egress deny list.")

    geometry = _text(entry, "geometry", w) or ""
    if geometry not in GEOMETRIES:
        raise SeedError(f"{w}: geometry must be one of {', '.join(GEOMETRIES)}.")
    areas = _names(entry, "areas", w)
    if not all(AREA_SLUG_RE.match(a) for a in areas):
        raise SeedError(f"{w}: an area slug is not valid.")
    query_mode = _text(entry, "query_mode", w) or ""
    if query_mode not in QUERY_MODES:
        raise SeedError(
            f"{w}: query_mode must be one of {', '.join(QUERY_MODES)}. "
            "The statewide feeds (statewide_cache) belong to AI-7."
        )

    out_fields = _names(entry, "out_fields", w)
    strip_fields = _names(entry, "strip_fields", w, required=False)
    if "*" in out_fields:
        if out_fields != ("*",):
            raise SeedError(f"{w}: the wildcard * must be the only out_fields entry.")
        if not strip_fields:
            raise SeedError(f"{w}: the wildcard out_fields needs a non-empty strip_fields list.")
    else:
        bad = [f for f in out_fields if not FIELD_RE.match(f)]
        if bad:
            raise SeedError(f"{w}: these out_fields entries are not valid names: {', '.join(bad)}.")
        if strip_fields:
            raise SeedError(f"{w}: strip_fields is only for a layer with the wildcard out_fields.")
    personal = [f for f in out_fields if OWNER_FIELD_RE.search(f) or STAFF_FIELD_RE.search(f)]
    if personal:
        raise SeedError(
            f"{w}: out_fields names personal or staff fields: {', '.join(personal)}. Remove them."
        )
    if not all(STRIP_RE.match(p) for p in strip_fields):
        raise SeedError(
            f"{w}: a strip_fields pattern is not valid. Use a name with an optional * at the end."
        )

    where_filter = _text(entry, "where_filter", w, required=False)
    if where_filter is not None and (
        len(where_filter) > MAX_WHERE or ";" in where_filter or "--" in where_filter or "/*" in where_filter
    ):
        raise SeedError(f"{w}: where_filter must be one short expression with no ; and no comment.")
    deny_ids = _names(entry, "deny_ids", w, required=False)

    field_map = entry.get("field_map")
    if not isinstance(field_map, Mapping) or not field_map:
        raise SeedError(f"{w}: field_map must be a non-empty mapping.")
    field_map = {str(k): v for k, v in field_map.items()}
    columns = ITEM_COLUMNS[item_table]
    unknown_columns = sorted(set(field_map) - columns)
    if unknown_columns:
        raise SeedError(f"{w}: field_map names columns that {item_table} does not have: {unknown_columns}.")
    for column, value in field_map.items():
        _check_map_value(w, column, value)
    required = REQUIRED_COLUMNS[item_table] | (
        REQUIRED_PARCEL_COLUMNS if item_kind == "parcel" else frozenset()
    )
    if item_table == "parcel" and item_kind == "legal":
        required = REQUIRED_PARCEL_COLUMNS
    missing = sorted(required - set(field_map))
    if missing:
        raise SeedError(f"{w}: field_map must fill the columns {', '.join(missing)}.")

    group_field = _text(entry, "group_field", w, required=False)
    if group_field is not None and not FIELD_RE.match(group_field):
        raise SeedError(f"{w}: group_field is not a valid field name.")
    if out_fields != ("*",):
        needed = [*field_map_sources(field_map), *([group_field] if group_field else [])]
        absent = [f for f in needed if f not in out_fields]
        if absent:
            raise SeedError(
                f"{w}: field_map or group_field reads fields that are not in out_fields: {absent}."
            )
    for name in field_map_sources(field_map):
        if OWNER_FIELD_RE.search(name) or STAFF_FIELD_RE.search(name):
            raise SeedError(f"{w}: field_map reads the personal field {name}.")

    fallback_for = _text(entry, "fallback_for", w, required=False)
    if fallback_for is not None and (fallback_for == key or not KEY_RE.match(fallback_for)):
        raise SeedError(f"{w}: fallback_for must name an other layer.")
    state = _text(entry, "state", w) or ""
    if state not in STATES:
        raise SeedError(f"{w}: state must be one of {', '.join(STATES)}.")

    return Layer(
        key=key,
        design_ref=design_ref,
        provider=provider,
        source=source,
        parts=parts,
        item_table=item_table,
        item_kind=item_kind,
        url=url,
        geometry=geometry,
        areas=areas,
        query_mode=query_mode,
        out_fields=out_fields,
        strip_fields=strip_fields,
        where_filter=where_filter,
        deny_ids=deny_ids,
        field_map=field_map,
        group_field=group_field,
        fallback_for=fallback_for,
        state=state,
        state_note=_text(entry, "state_note", w, required=False),
        licence_note=_text(entry, "licence_note", w, required=False),
    )


def parse_catalog(doc: Any) -> Catalog:
    """Check a parsed catalog document. Return the catalog. Raise SeedError for each rule that fails."""
    if not isinstance(doc, Mapping):
        raise SeedError("The catalog file must hold a mapping.")
    version = str(doc.get("version", ""))
    if not VERSION_RE.match(version):
        raise SeedError("The value version must look like 2026.1.")
    checked_on = doc.get("research_checked_on")
    if not isinstance(checked_on, dt.date):
        raise SeedError("The value research_checked_on must be a date.")
    raw_sources = doc.get("sources")
    raw_layers = doc.get("layers")
    if not isinstance(raw_sources, list) or not isinstance(raw_layers, list) or not raw_layers:
        raise SeedError("The catalog needs a list sources and a non-empty list layers.")
    sources = tuple(_source(s, i) for i, s in enumerate(raw_sources))
    slugs = [s.slug for s in sources]
    if len(set(slugs)) != len(slugs):
        raise SeedError("A source slug occurs two times.")
    if set(slugs) & EXTERNAL_SOURCES:
        raise SeedError("A source of PC-4 is in the sources list. PC-4 adds it.")
    layers = tuple(_layer(entry, i) for i, entry in enumerate(raw_layers))

    keys = [layer.key for layer in layers]
    if len(set(keys)) != len(keys):
        raise SeedError("A layer key occurs two times.")
    urls = [layer.url for layer in layers]
    if len(set(urls)) != len(urls):
        raise SeedError("A layer URL occurs two times.")
    known_sources = set(slugs) | EXTERNAL_SOURCES
    seen: set[str] = set()
    for layer in layers:
        if layer.source not in known_sources:
            raise SeedError(f"layer {layer.key}: the source {layer.source!r} is not in the sources list.")
        if layer.fallback_for is not None and layer.fallback_for not in seen:
            raise SeedError(f"layer {layer.key}: fallback_for must name a layer earlier in the file.")
        seen.add(layer.key)
    return Catalog(version=version, research_checked_on=checked_on, sources=sources, layers=layers)


def load_catalog(path: Path = DATA_FILE) -> Catalog:
    """Read and check the catalog file."""
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise SeedError(f"{path.name}: the YAML is not valid: {exc}") from None
    return parse_catalog(doc)


# SQL writer -----------------------------------------------------------------------------------------------


def _lit(value: Any) -> str:
    """Return a SQL literal for a Python value."""
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, tuple | list):
        if not value:
            return "'{}'::text[]"
        return "ARRAY[" + ", ".join(_lit(str(v)) for v in value) + "]::text[]"
    if isinstance(value, dict):
        return _lit(json.dumps(value, sort_keys=True, ensure_ascii=False)) + "::jsonb"
    return "'" + str(value).replace("'", "''") + "'"


SOURCE_COLUMNS = ("slug", "name", "kind", "provider_key", "licence", "attribution")
# Definition columns of core.gis_layer. The seed writes them on each load.
LAYER_COLUMNS = (
    "key",
    "design_ref",
    "provider_key",
    "source_slug",
    "parts",
    "item_table",
    "item_kind",
    "url",
    "geometry_type",
    "area_slugs",
    "query_mode",
    "out_fields",
    "strip_fields",
    "where_filter",
    "deny_ids",
    "field_map",
    "group_field",
    "fallback_for",
    "planned_state",
    "state_note",
    "licence_note",
)
WAITING_NOTE = "Waiting for the metadata check."


def _layer_values(layer: Layer) -> list[Any]:
    return [
        layer.key,
        layer.design_ref,
        layer.provider,
        layer.source,
        layer.parts,
        layer.item_table,
        layer.item_kind,
        layer.url,
        layer.geometry,
        layer.areas,
        layer.query_mode,
        layer.out_fields,
        layer.strip_fields,
        layer.where_filter,
        layer.deny_ids,
        layer.field_map,
        layer.group_field,
        layer.fallback_for,
        layer.state,
        layer.state_note,
        layer.licence_note,
    ]


def _rows(rows: Sequence[Sequence[Any]]) -> str:
    return ",\n".join("  (" + ", ".join(_lit(v) for v in row) + ")" for row in rows)


def build_seed_sql(catalog: Catalog) -> str:
    """Return the text of scout/db/seeds/gis_layers.sql."""
    source_rows = [[s.slug, s.name, "api", s.provider, s.licence, s.attribution] for s in catalog.sources]
    source_upd = [c for c in SOURCE_COLUMNS if c != "slug"]
    layer_upd = [c for c in LAYER_COLUMNS if c != "key"]
    # The definition columns that a later load compares. state_note is in the list, planned_state too.
    change = (
        "(" + ", ".join(f"t.{c}" for c in layer_upd) + ")\n"
        "  IS DISTINCT FROM (" + ", ".join(f"EXCLUDED.{c}" for c in layer_upd) + ")"
    )
    layer_set = ",\n".join(f"  {c} = EXCLUDED.{c}" for c in layer_upd if c not in ("state_note",))
    parts = [
        "-- Layer catalog seed (subsystem-area-intel.md sections 5 and 6.1, work package AI-2).\n"
        "-- Generated by scout/scout/records/gis_layers_seed.py from scout/data/gis_layers.yaml.\n"
        "-- Do not edit this file.\n"
        "-- Regenerate: cd scout && uv run python -m scout.records.gis_layers_seed\n"
        "-- Load: psql -X -v ON_ERROR_STOP=1 -d <database> -f scout/db/seeds/gis_layers.sql\n"
        "-- The seed needs no network. It is idempotent. It does not delete a row.\n"
        "-- A new layer gets state off. The metadata check (python -m scout.records.gis_layer_check) sets\n"
        "-- the planned state after one metadata request confirmed each field of the layer.\n"
        f"-- Catalog version {catalog.version}. "
        f"Research metadata check {catalog.research_checked_on.isoformat()}.\n"
        "BEGIN;\nSET LOCAL ROLE scout_owner;\n",
        "-- Layer owners (subsystem-area-intel.md section 6.4).\n"
        "-- PC-4 adds slco-gis, slc-gis, ugrc and ada-gis.",
        f"INSERT INTO core.source AS t ({', '.join(SOURCE_COLUMNS)}) VALUES\n{_rows(source_rows)}\n"
        "ON CONFLICT (slug) DO UPDATE SET\n"
        + ",\n".join(f"  {c} = EXCLUDED.{c}" for c in source_upd)
        + "\nWHERE ("
        + ", ".join(f"t.{c}" for c in source_upd)
        + ")\n  IS DISTINCT FROM ("
        + ", ".join(f"EXCLUDED.{c}" for c in source_upd)
        + ");\n",
        f"-- {len(catalog.layers)} layers. A new layer is off until the metadata check passes.\n"
        "-- A load keeps the state that an admin set. It moves a checked layer to a new planned state.",
        f"INSERT INTO core.gis_layer AS t ({', '.join(LAYER_COLUMNS)}, state, fields_check_note) VALUES\n"
        + _rows([[*_layer_values(layer), "off", WAITING_NOTE] for layer in catalog.layers])
        + "\nON CONFLICT (key) DO UPDATE SET\n"
        + layer_set
        + ",\n  state = CASE WHEN t.fields_checked_at IS NOT NULL AND t.state = t.planned_state"
        "\n               THEN EXCLUDED.planned_state ELSE t.state END,"
        "\n  state_note = CASE WHEN t.state = t.planned_state THEN EXCLUDED.state_note ELSE t.state_note END"
        f"\nWHERE {change};\n",
        "RESET ROLE;\nCOMMIT;\n",
    ]
    return "\n".join(parts)


def current_seed_sql() -> str:
    """Read the catalog file, check it and return the seed text."""
    return build_seed_sql(load_catalog())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write the layer catalog seed.")
    parser.add_argument(
        "--check", action="store_true", help="Exit with 1 if the seed file is not up to date."
    )
    args = parser.parse_args(argv)
    try:
        text = current_seed_sql()
    except SeedError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    if args.check:
        if not SEED_FILE.exists() or SEED_FILE.read_text(encoding="utf-8") != text:
            print(f"ERROR: {SEED_FILE} is not up to date. Run the module with no option.", file=sys.stderr)
            return 1
        print(f"{SEED_FILE} is up to date.")
        return 0
    SEED_FILE.write_text(text, encoding="utf-8")
    print(f"Wrote {SEED_FILE}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
