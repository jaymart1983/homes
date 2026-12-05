"""Parcel matcher (work package PC-2, subsystem-property-context.md section 5.3, rules 3 to 8).

The matcher finds the parcel of one listing. It uses a parcel source: an object with two async query
functions. The connectors of PC-4 supply the sources and map the layer fields to ParcelRow. This module
sends no request itself. It opens no network connection.

Order of the queries:

1. Attribute query by APN, when the listing has an APN. A hit gives parcel_match = apn.
2. Point query (buffer 0 m), when there is no APN or no hit. A hit gives parcel_match = point.
3. Point query with a 5 m buffer, when the point is in no parcel. A hit gives parcel_match = buffer.
4. No hit gives parcel_match = none.

Rules for the rows of one query:

- Rule 3: rows with the same key (county_fips, apn_norm) become one parcel. The row with the newest tax
  year stays. If the newest rows still differ, the first stays and the flag duplicate_rows holds the count.
  Exception: newest rows with two or more different unit numbers stay as separate candidates for rule 7.
- Rule 7: two or more parcels with a unit number are a condo stack. The unit number of the listing
  selects one parcel (parcel_match = address). If no unit or more than one unit matches, the result is none.
  This rule also applies to an APN hit that has rows with different unit numbers.
- Rule 7, one parcel from a point query or a buffer query: if the parcel and the listing each have a unit
  number and the numbers differ, the result is none. If one side has no unit number, the parcel stays.
- Several parcels with no unit number: sort by containment, then by distance. In Ada County a row with
  PROPCODE R comes first (subsystem-area-intel.md section 3.4, item 13).

store_match writes the parcel row to core.parcel and the match to core.listing_context.
"""

from __future__ import annotations

import logging
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal, Protocol, get_args

from psycopg import AsyncConnection, sql
from psycopg.types.json import Jsonb

from scout.records.apn import ApnError, check_county, normalize_apn

log = logging.getLogger(__name__)

MatchMethod = Literal["apn", "point", "buffer", "address", "none"]
MATCH_METHODS: frozenset[str] = frozenset(get_args(MatchMethod))

# Rule 6: the buffer of the second point query, in meters.
BUFFER_M = 5.0
ADA = "16001"

# Value columns of core.parcel that a parcel row can set. Owner names and mailing addresses have no column.
PARCEL_VALUE_COLUMNS = (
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
)
# Columns that store_match writes and that a lock in locked_fields protects.
_DATA_COLUMNS = ("apn_raw", "unit", *PARCEL_VALUE_COLUMNS, "flags")

# Layer fields with owner data. A flag key that matches is refused. PC-4 also checks each outFields list.
_OWNER_KEY = re.compile(r"OWNER|(^|_)OWN(_|\d|$)|CARE_?NAME|MAIL", re.I)

# Words in front of a unit number. The unit normalizer removes them.
_UNIT_WORDS = frozenset({"UNIT", "UNT", "APT", "APARTMENT", "STE", "SUITE", "NO", "NUM", "NUMBER"})
# A unit number in an address line: "#4", "# 4", "Unit 4B", "Apt. 12", "Ste 300".
_ADDRESS_UNIT = re.compile(r"(?:#|\b(?:UNIT|UNT|APT|APARTMENT|STE|SUITE)\b\.?)\s*([A-Z0-9][A-Z0-9-]*)", re.I)


# Data types ----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ParcelRow:
    """One parcel row of a layer, after the field map of the connector.

    values holds core.parcel value columns (PARCEL_VALUE_COLUMNS). flags holds other layer attributes.
    contains_point and distance_m describe the position of the listing point. None means not known.
    """

    county_fips: str
    apn_raw: str
    unit: str | None = None
    tax_year: int | None = None
    values: Mapping[str, Any] = field(default_factory=dict)
    flags: Mapping[str, Any] = field(default_factory=dict)
    contains_point: bool | None = None
    distance_m: float | None = None
    fetched_at: datetime | None = None
    apn_norm: str = field(init=False)

    def __post_init__(self) -> None:
        check_county(self.county_fips)
        raw = str(self.apn_raw).strip()
        apn = normalize_apn(raw)
        if apn is None:
            raise ValueError(f"The parcel number {self.apn_raw!r} has no letter or digit.")
        unknown = sorted(set(self.values) - set(PARCEL_VALUE_COLUMNS))
        if unknown:
            raise ValueError(f"The value column(s) {unknown} are not columns of core.parcel.")
        owner = sorted(k for k in self.flags if _OWNER_KEY.search(k))
        if owner:
            raise ValueError(f"The flag key(s) {owner} look like owner fields. Do not store owner data.")
        unit = self.unit.strip() if isinstance(self.unit, str) else self.unit
        object.__setattr__(self, "apn_raw", raw)
        object.__setattr__(self, "apn_norm", apn)
        object.__setattr__(self, "unit", unit or None)
        object.__setattr__(self, "values", dict(self.values))
        object.__setattr__(self, "flags", dict(self.flags))


@dataclass(frozen=True)
class ListingInput:
    """The listing data that the matcher uses. apn is the raw parcel number of the stored listing."""

    listing_id: int | None
    county_fips: str
    lon: float
    lat: float
    apn: str | None = None
    unit: str | None = None
    address_line: str | None = None

    def __post_init__(self) -> None:
        check_county(self.county_fips)
        if not (math.isfinite(self.lon) and math.isfinite(self.lat)):
            raise ValueError("The listing point is not a finite coordinate.")
        if not (-180.0 <= self.lon <= 180.0 and -90.0 <= self.lat <= 90.0):
            raise ValueError("The listing point is outside the WGS 84 range.")


@dataclass(frozen=True)
class MatchResult:
    """Result of one match. parcel is None only for the method none."""

    method: MatchMethod
    parcel: ParcelRow | None
    candidates: int
    reason: str

    def __post_init__(self) -> None:
        if self.method not in MATCH_METHODS:
            raise ValueError(f"The match method {self.method!r} is not known.")
        if (self.method == "none") != (self.parcel is None):
            raise ValueError("The method none must have no parcel. Each other method must have a parcel.")


class ParcelSource(Protocol):
    """A parcel layer client of one county (PC-4). It sends its requests through scout.egress."""

    async def query_apn(self, apn_norm: str) -> Sequence[ParcelRow]:
        """Return the rows whose parcel number equals apn_norm."""
        ...

    async def query_point(self, lon: float, lat: float, buffer_m: float) -> Sequence[ParcelRow]:
        """Return the rows that intersect the point (buffer_m = 0) or the circle around the point."""
        ...


# Unit numbers --------------------------------------------------------------------------------------------


def normalize_unit(text: str | None) -> str | None:
    """Return the unit number in a form for comparison, or None when the text has no unit number.

    The function removes "#", the words UNIT, APT, STE and others, and each character that is not
    a letter or a digit. It removes leading zeros. Examples: "Unit 04" gives "4". "APT. 4-B" gives "4B".
    """
    if not text:
        return None
    tokens = re.findall(r"[A-Z0-9]+", text.upper().replace("#", " "))
    joined = "".join(t for t in tokens if t not in _UNIT_WORDS)
    if not joined:
        return None
    stripped = joined.lstrip("0")
    return stripped or "0"


def unit_from_address(address_line: str | None) -> str | None:
    """Return the normalized unit number of an address line, or None. The last unit marker wins."""
    if not address_line:
        return None
    found = _ADDRESS_UNIT.findall(address_line)
    return normalize_unit(found[-1]) if found else None


def listing_unit(listing: ListingInput) -> str | None:
    """Return the normalized unit of the listing: the unit column first, then the address line."""
    return normalize_unit(listing.unit) or unit_from_address(listing.address_line)


# Duplicate rows (rule 3) ---------------------------------------------------------------------------------


def _content(r: ParcelRow) -> tuple[Any, ...]:
    return (r.unit, r.tax_year, sorted(r.values.items()), sorted(r.flags.items(), key=lambda kv: kv[0]))


def _year(r: ParcelRow) -> int:
    return -1 if r.tax_year is None else r.tax_year


def dedupe(rows: Iterable[ParcelRow]) -> list[ParcelRow]:
    """Make one parcel of the rows with the same key (county_fips, apn_norm). Keep the first-seen order.

    Exception: the newest rows of one key can have two or more different unit numbers. Then each unit
    stays as a separate candidate. Rule 7 selects one of them by the unit number of the listing.
    """
    groups: dict[tuple[str, str], list[ParcelRow]] = {}
    for r in rows:
        groups.setdefault((r.county_fips, r.apn_norm), []).append(r)
    out: list[ParcelRow] = []
    for group in groups.values():
        if len(group) == 1:
            out.append(group[0])
            continue
        newest_year = max(_year(r) for r in group)
        newest = [r for r in group if _year(r) == newest_year]
        by_unit: dict[str | None, list[ParcelRow]] = {}
        for r in newest:
            by_unit.setdefault(normalize_unit(r.unit), []).append(r)
        if len([u for u in by_unit if u is not None]) >= 2:
            # Different units are different parcels. Do not merge them.
            parts = list(by_unit.values())
        else:
            parts = [newest]
        # All rows of the group have one key. The parcel contains the point if one row contains it.
        contains_any = any(r.contains_point is True for r in group)
        distances = [r.distance_m for r in group if r.distance_m is not None]
        for part in parts:
            chosen = part[0]
            flags = dict(chosen.flags)
            if any(_content(r) != _content(chosen) for r in part[1:]):
                # The count covers all rows of the key, or the rows of one unit after a split by unit.
                flags["duplicate_rows"] = len(group) if len(parts) == 1 else len(part)
            out.append(
                replace(
                    chosen,
                    flags=flags,
                    contains_point=True if contains_any else chosen.contains_point,
                    distance_m=min(distances) if distances else None,
                )
            )
    return out


# Selection -----------------------------------------------------------------------------------------------


def _sort_key(r: ParcelRow) -> tuple[int, float, int, str]:
    containment = {True: 0, None: 1, False: 2}[r.contains_point]
    distance = math.inf if r.distance_m is None else r.distance_m
    propcode = str(r.flags.get("PROPCODE") or "").strip().upper()
    ada_rank = 0 if r.county_fips == ADA and propcode.startswith("R") else 1
    return (containment, distance, ada_rank, r.apn_norm)


def _select(rows: list[ParcelRow], listing: ListingInput, method: MatchMethod) -> MatchResult:
    n = len(rows)
    if n == 1:
        if method in ("point", "buffer"):
            # Rule 7: a layer can return only one row of a condo stack. The units must not differ.
            # An APN hit has no such check, because the parcel number identifies the parcel.
            row_unit = normalize_unit(rows[0].unit)
            unit = listing_unit(listing)
            if row_unit is not None and unit is not None and row_unit != unit:
                reason = f"The {method} parcel has the unit {row_unit}. The listing has the unit {unit}."
                return MatchResult("none", None, 1, reason)
        return MatchResult(method, rows[0], 1, f"One parcel matched by {method}.")
    if any(r.unit for r in rows):
        # Rule 7: a condo stack. Only the unit number of the listing can select the parcel.
        unit = listing_unit(listing)
        if unit is None:
            return MatchResult(
                "none", None, n, f"{n} parcels with unit numbers matched. The listing has no unit number."
            )
        hits = [r for r in rows if normalize_unit(r.unit) == unit]
        if len(hits) == 1:
            return MatchResult("address", hits[0], n, f"The unit {unit} selected one of {n} parcels.")
        return MatchResult(
            "none", None, n, f"{len(hits)} of {n} parcels have the unit {unit}. One is necessary."
        )
    best = sorted(rows, key=_sort_key)[0]
    return MatchResult(
        method, best, n, f"{n} parcels matched by {method}. The first by containment and distance stays."
    )


async def match_parcel(listing: ListingInput, source: ParcelSource) -> MatchResult:
    """Find the parcel of a listing with the rules of section 5.3. The source sends the requests."""
    try:
        apn = normalize_apn(listing.apn)
    except ApnError as exc:
        log.warning(
            "Listing %s has an unusable APN. The matcher uses the point query. %s", listing.listing_id, exc
        )
        apn = None
    if apn is not None:
        found = await source.query_apn(apn)
        rows = dedupe(r for r in found if r.county_fips == listing.county_fips and r.apn_norm == apn)
        if rows:
            return _select(rows, listing, "apn")
    steps: tuple[tuple[MatchMethod, float], ...] = (("point", 0.0), ("buffer", BUFFER_M))
    for method, buffer_m in steps:
        found = await source.query_point(listing.lon, listing.lat, buffer_m)
        rows = dedupe(r for r in found if r.county_fips == listing.county_fips)
        if rows:
            return _select(rows, listing, method)
    return MatchResult("none", None, 0, f"No parcel within {BUFFER_M:g} m of the listing point.")


# Storage -------------------------------------------------------------------------------------------------


def _db_value(column: str, value: Any) -> Any:
    if column == "flags":
        return Jsonb(value)
    if column == "tax_rate" and isinstance(value, float):
        # Send the decimal text of the value. A float8 parameter can add binary noise to numeric(12,10).
        return Decimal(repr(value))
    return value


def _upsert_parcel_sql() -> sql.Composed:
    ident = sql.Identifier
    insert_cols = ["county_fips", "apn_norm", "tax_year", *_DATA_COLUMNS]
    insert_cols += ["fetched_at", "source_id", "last_run_id", "created_by", "updated_by", "field_source"]

    def locked(c: str) -> sql.Composed:
        return sql.SQL("{} = ANY(p.locked_fields)").format(sql.Literal(c))

    sets = [
        sql.SQL("{c} = CASE WHEN {lk} THEN p.{c} ELSE EXCLUDED.{c} END").format(c=ident(c), lk=locked(c))
        for c in _DATA_COLUMNS
    ]
    changed = sql.SQL(" OR ").join(
        sql.SQL("(NOT {lk} AND p.{c} IS DISTINCT FROM EXCLUDED.{c})").format(c=ident(c), lk=locked(c))
        for c in _DATA_COLUMNS
    )
    return sql.SQL(
        """INSERT INTO core.parcel AS p ({cols}) VALUES ({vals})
ON CONFLICT (county_fips, apn_norm, tax_year) DO UPDATE SET
  {sets},
  updated_at = CASE WHEN {changed} THEN now() ELSE p.updated_at END,
  updated_by = CASE WHEN {changed} THEN EXCLUDED.updated_by ELSE p.updated_by END,
  field_source = p.field_source || (EXCLUDED.field_source - p.locked_fields),
  fetched_at = COALESCE(EXCLUDED.fetched_at, p.fetched_at),
  last_run_id = COALESCE(EXCLUDED.last_run_id, p.last_run_id),
  last_seen_at = now()
RETURNING id"""
    ).format(
        cols=sql.SQL(", ").join(map(ident, insert_cols)),
        vals=sql.SQL(", ").join(sql.Placeholder() * len(insert_cols)),
        sets=sql.SQL(",\n  ").join(sets),
        changed=changed,
    )


_UPSERT_PARCEL = _upsert_parcel_sql()

_UPSERT_CONTEXT = """
INSERT INTO core.listing_context AS c (listing_id, computed_at, parcel_id, parcel_match, value_sources)
VALUES (%s, now(), %s, %s, %s)
ON CONFLICT (listing_id) DO UPDATE SET
  computed_at = now(),
  parcel_id = EXCLUDED.parcel_id,
  parcel_match = EXCLUDED.parcel_match,
  value_sources = c.value_sources || EXCLUDED.value_sources
"""


async def store_match(
    conn: AsyncConnection,
    *,
    listing_id: int,
    result: MatchResult,
    source_id: int,
    actor: str,
    run_id: int | None = None,
) -> int | None:
    """Write the parcel to core.parcel and the match to core.listing_context. Return the parcel id.

    The two writes run in one transaction (a savepoint inside a transaction of the caller).
    A column in locked_fields keeps its value. The method none removes the parcel link of the listing.
    The caller commits.
    """
    if not actor or not actor.strip():
        raise ValueError("The actor text is empty.")
    parcel_id: int | None = None
    async with conn.transaction():
        p = result.parcel
        if p is not None:
            data = {c: p.values.get(c) for c in PARCEL_VALUE_COLUMNS}
            data.update(apn_raw=p.apn_raw, unit=p.unit, flags=p.flags)
            field_source = {c: source_id for c in _DATA_COLUMNS if data[c] not in (None, {})}
            params = [p.county_fips, p.apn_norm, p.tax_year]
            params += [_db_value(c, data[c]) for c in _DATA_COLUMNS]
            params += [p.fetched_at, source_id, run_id, actor, actor, Jsonb(field_source)]
            cur = await conn.execute(_UPSERT_PARCEL, params)
            row = await cur.fetchone()
            assert row is not None
            parcel_id = int(row[0])
        sources = Jsonb({"parcel_id": source_id, "parcel_match": source_id})
        await conn.execute(_UPSERT_CONTEXT, (listing_id, parcel_id, result.method, sources))
    log.info(
        "Listing %s: parcel match %s, parcel %s, %d candidate(s).",
        listing_id,
        result.method,
        parcel_id,
        result.candidates,
    )
    return parcel_id
