"""Map of the RealtyAPI Redfin detail fields to the local records (work package PC-3).

The design names the path scout/connectors/realtyapi/normalize_records.py. The file is not in a folder
"realtyapi", because .gitignore ignores each path with that name (the name of the key file).

Sources: subsystem-property-context.md sections 3, 5.2 (table core.tax_history), 6.2 and 10 (row PC-3).
research/realtyapi-test.md section 12.1. research/realtyapi-structure.md (JSON types).

Input: the stored detail payload of raw.record (the sections of subsystem-listings.md 4.5). The detail job
(work package L9) stores it. This module sends no request and imports no HTTP client. Thus each function of
this module costs 0 credits, and a reprocess sends 0 requests.

Field map (paths below belowTheFold.publicRecordsInfo, except the amenities):

| Value | Path | Target |
|---|---|---|
| Tax paid each year | allTaxInfo[].rollYear, .taxesDue | core.tax_history.roll_year, .taxes_due |
| Old land and improvement values | allTaxInfo[].taxableLandValue, .taxableImprovementValue | same table |
| APN | basicInfo.apn | core.tax_history.apn_norm (PC-2 rule), RecordFields.apn_norm |
| Year built, stories, finished square feet | basicInfo | RecordFields (model inputs of PC-7) |
| Property tax rate (percent of the price) | mortgageCalculatorInfo.propertyTaxRate | RecordFields |
| Redfin insurance estimate | (calc).homeInsuranceData.homeInsuranceYearlyEstimate | RecordFields |
| Pool flag | (calc).homeInsuranceData.hasPrivatePool | RecordFields |
| Roof, construction, heating text | amenities.superGroups[].amenityGroups[].amenityEntries[] | RecordFields |

(calc) is mortgageCalculatorInfo.

Rules of the map (record_fields()):
1. A tax row needs a roll year from TAX_YEAR_MIN to TAX_YEAR_MAX (the check of core.tax_history). Other rows
   are dropped with a warning.
2. A value outside the range of its column becomes null with a warning. The row keeps its other values.
3. A row with no value (no tax, no land value, no improvement value) is dropped.
4. When a year occurs two times, the first row with a value stays. The other row gives a warning.
5. taxes_due is the decimal text of the JSON number, rounded half up to 2 places. No float arithmetic.
6. A warning holds a code and a column name only. No log line, error or warning holds a listing value.

Rules of the write (write_tax_history()):
1. The key is (listing_id, roll_year). A new year gets a row with the provenance columns.
2. A locked column keeps its value. A hidden row gets only the sighting columns.
3. A row with no change gets only the sighting columns (last_seen_at, last_run_id).
4. A year that the response no longer has keeps its row. The role scout_worker cannot delete a row.
5. One ops.audit_log row records each listing that got a new or changed row. It holds no value.
6. A null value never replaces a stored value. This rule applies when the response has no value for a column,
   and when map rule 2 sets the value to null. Thus field_source names only a source that supplied the value.

Callers:
- The detail job calls apply_records() for each detail that it writes, in the savepoint of the listing.
  A failure of the records write never fails the detail write.
- reprocess() reads the stored raw record of each core.listing_detail row and writes the tax rows again.
  Command: python -m scout.connectors.realtyapi_normalize_records.
  Runbook: scout/ops/runbooks/detail-records.md.
- load_record_fields() gives the insurance model (PC-7) the fields of one listing.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import math
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from scout.connectors.models_redfin import RedfinDetails, RedfinSchemaError, TaxYear, parse_detail
from scout.records.apn import ApnError, normalize_apn

if TYPE_CHECKING:
    from psycopg import AsyncConnection

log = logging.getLogger(__name__)

ACTOR = "connector:realtyapi-redfin-detail"
REPROCESS_ACTOR = "reprocess:realtyapi-redfin-detail"
AUDIT_CHANNEL = "connector"
AUDIT_ROUTE = "pc-3-records"
TABLE = "core.tax_history"

#: Check of core.tax_history.roll_year (migration 0300_pc_1_property_context.sql).
TAX_YEAR_MIN, TAX_YEAR_MAX = 1990, 2100
#: numeric(12,2): less than 10,000,000,000.
TAXES_DUE_LIMIT = Decimal(10_000_000_000)
INT_MAX = 2_147_483_647
YEAR_BUILT_MIN, YEAR_BUILT_MAX = 1700, 2100
STORIES_MAX = 200
TAX_RATE_LIMIT = Decimal(100)
MAX_TEXT = 200
MAX_AMENITY_VALUES = 20
#: Listings of one reprocess batch. Each listing has its own transaction.
REPROCESS_BATCH = 200
#: Longest wait for a row lock in reprocess(). A held listing is skipped and counted as busy.
LOCK_TIMEOUT = "200ms"

WARN_VALUE_RANGE = "value_out_of_range"
WARN_TAX_NO_YEAR = "tax_row_no_year"
WARN_TAX_YEAR_RANGE = "tax_row_year_out_of_range"
WARN_TAX_YEAR_REPEATED = "tax_row_year_repeated"
WARN_TAX_EMPTY = "tax_row_no_value"

STATUS_WRITTEN = "written"
STATUS_REJECT = "reject"
STATUS_BUSY = "busy"
STATUS_ERROR = "error"
STATUS_MISSING = "listing_missing"

#: Data columns of core.tax_history that a detail supplies. The key columns are not in this list.
DATA_COLUMNS = ("apn_norm", "taxes_due", "land_value", "improvement_value")

#: Amenity entry names (lower case) that hold the wall material. The entry "Exterior Features" and the entry
#: "New Construction" are not materials, so the match is exact, except for the two parts below.
CONSTRUCTION_NAMES = frozenset(
    {
        "construction",
        "construction type",
        "exterior",
        "exterior finish",
        "exterior material",
        "exterior materials",
        "exterior type",
        "exterior wall",
        "exterior walls",
    }
)
CONSTRUCTION_PARTS = ("construction material", "siding")

_BUSY_ERRORS: tuple[type[Exception], ...] = (
    psycopg.errors.LockNotAvailable,
    psycopg.errors.DeadlockDetected,
)
_WRITE_ERRORS: tuple[type[Exception], ...] = (psycopg.Error, ValueError, TypeError)


class RecordsSchemaError(ValueError):
    """The stored detail payload is not a valid detail object. The message holds no listing value."""


# ------------------------------------------------------------------------------------------ data types


@dataclass(frozen=True)
class TaxRow:
    """One core.tax_history row of a detail response."""

    roll_year: int
    taxes_due: Decimal | None
    land_value: int | None
    improvement_value: int | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "roll_year": self.roll_year,
            "taxes_due": None if self.taxes_due is None else format(self.taxes_due, "f"),
            "land_value": self.land_value,
            "improvement_value": self.improvement_value,
        }


@dataclass(frozen=True)
class RecordFields:
    """The local-record values of one detail response. tax_rows is in year order, oldest first."""

    apn_raw: str | None = None
    apn_norm: str | None = None
    year_built: int | None = None
    stories: int | None = None
    sqft_finished: int | None = None
    #: Percent of the price, for example 0.4326. Not a fraction.
    property_tax_rate: Decimal | None = None
    #: Redfin homeInsuranceYearlyEstimate in USD each year. The method is not published.
    redfin_estimate: int | None = None
    has_private_pool: bool | None = None
    roof: tuple[str, ...] = ()
    construction: tuple[str, ...] = ()
    heating: tuple[str, ...] = ()
    tax_rows: tuple[TaxRow, ...] = ()
    warnings: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        """Return the fields as plain JSON values."""
        return {
            "apn_raw": self.apn_raw,
            "apn_norm": self.apn_norm,
            "year_built": self.year_built,
            "stories": self.stories,
            "sqft_finished": self.sqft_finished,
            "property_tax_rate": None
            if self.property_tax_rate is None
            else format(self.property_tax_rate, "f"),
            "redfin_estimate": self.redfin_estimate,
            "has_private_pool": self.has_private_pool,
            "roof": list(self.roof),
            "construction": list(self.construction),
            "heating": list(self.heating),
            "tax_rows": [row.as_dict() for row in self.tax_rows],
            "warnings": list(self.warnings),
        }


@dataclass(frozen=True)
class WriteResult:
    """Counts of write_tax_history() for one listing."""

    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    #: Hidden rows. They got only the sighting columns.
    hidden: int = 0

    @property
    def changed(self) -> bool:
        return self.inserted > 0 or self.updated > 0


@dataclass(frozen=True)
class RecordsOutcome:
    """Result of apply_records() for one listing."""

    status: str
    result: WriteResult = WriteResult()
    warnings: tuple[str, ...] = ()


@dataclass
class ReprocessStats:
    """Counts of one reprocess(). They hold no listing value."""

    listings: int = 0
    written: int = 0
    rows_inserted: int = 0
    rows_updated: int = 0
    rows_unchanged: int = 0
    rejects: int = 0
    busy: int = 0
    errors: int = 0
    warnings: Counter[str] = field(default_factory=Counter)


# ------------------------------------------------------------------------------------------ pure map


def _bounded(value: int | None, low: int, high: int, name: str, warnings: list[str]) -> int | None:
    if value is None:
        return None
    if low <= value <= high:
        return value
    warnings.append(f"{WARN_VALUE_RANGE}:{name}")
    return None


def _money(value: float | int | None, warnings: list[str]) -> Decimal | None:
    """Return taxesDue with 2 decimal places (map rule 5), or None for a value outside numeric(12,2)."""
    if value is None:
        return None
    try:
        if not math.isfinite(value):
            raise InvalidOperation
        amount = Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, OverflowError):
        amount = None
    if amount is None or amount < 0 or amount >= TAXES_DUE_LIMIT:
        warnings.append(f"{WARN_VALUE_RANGE}:taxes_due")
        return None
    # Decimal("-0.00") is not less than 0. Return a plain zero.
    return amount if amount != 0 else Decimal("0.00")


def _tax_rate(value: float | None, warnings: list[str]) -> Decimal | None:
    """Return the tax rate with 4 decimal places, as core.listing_detail.property_tax_rate stores it."""
    if value is None:
        return None
    try:
        if not math.isfinite(value):
            raise InvalidOperation
        rate = Decimal(str(value)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, OverflowError):
        rate = None
    if rate is None or rate < 0 or rate >= TAX_RATE_LIMIT:
        warnings.append(f"{WARN_VALUE_RANGE}:property_tax_rate")
        return None
    return rate


def _tax_row(item: TaxYear, warnings: list[str]) -> TaxRow | None:
    """Return the row of one allTaxInfo element, or None when map rule 1 drops it."""
    if item.roll_year is None:
        warnings.append(WARN_TAX_NO_YEAR)
        return None
    if not TAX_YEAR_MIN <= item.roll_year <= TAX_YEAR_MAX:
        warnings.append(WARN_TAX_YEAR_RANGE)
        return None
    return TaxRow(
        roll_year=item.roll_year,
        taxes_due=_money(item.taxes_due, warnings),
        land_value=_bounded(item.taxable_land_value, 0, INT_MAX, "land_value", warnings),
        improvement_value=_bounded(item.taxable_improvement_value, 0, INT_MAX, "improvement_value", warnings),
    )


def tax_rows(details: RedfinDetails, warnings: list[str]) -> tuple[TaxRow, ...]:
    """Return the tax rows of a detail in year order, oldest first (map rules 1 to 5)."""
    rows: dict[int, TaxRow] = {}
    for item in details.tax_history:
        row = _tax_row(item, warnings)
        if row is None:
            continue
        if row.taxes_due is None and row.land_value is None and row.improvement_value is None:
            warnings.append(WARN_TAX_EMPTY)
            continue
        if row.roll_year in rows:
            warnings.append(WARN_TAX_YEAR_REPEATED)
            continue
        rows[row.roll_year] = row
    return tuple(rows[year] for year in sorted(rows))


def _apn(raw: str | None, warnings: list[str]) -> tuple[str | None, str | None]:
    """Return (apn text, normalized apn). A value with no letter or digit gives (None, None)."""
    if raw is None:
        return None, None
    try:
        norm = normalize_apn(raw)
    except ApnError:
        warnings.append(f"{WARN_VALUE_RANGE}:apn")
        return raw.strip()[:MAX_TEXT] or None, None
    if norm is None:
        return None, None
    return raw.strip()[:MAX_TEXT], norm


def _insurance_data(payload: Mapping[str, Any]) -> Mapping[str, Any]:
    """Return mortgageCalculatorInfo.homeInsuranceData of the payload, or an empty mapping."""
    node: Any = payload
    for key in ("belowTheFold", "publicRecordsInfo", "mortgageCalculatorInfo", "homeInsuranceData"):
        node = node.get(key) if isinstance(node, Mapping) else None
    return node if isinstance(node, Mapping) else {}


def _plain_int(value: Any) -> int | None:
    """Return a JSON integer. A bool, a float or text gives None."""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _is_construction(name: str) -> bool:
    return name in CONSTRUCTION_NAMES or any(part in name for part in CONSTRUCTION_PARTS)


def amenity_text(details: RedfinDetails) -> dict[str, tuple[str, ...]]:
    """Return the roof, construction and heating values of the MLS amenity entries.

    The entry name selects the group: amenityName, or referenceName when the entry has no name.
    Each value is trimmed. A value occurs one time.
    """
    out: dict[str, list[str]] = {"roof": [], "construction": [], "heating": []}
    for _title, entry in details.amenity_entries:
        name = (entry.amenity_name or entry.reference_name or "").replace("_", " ").strip().lower()
        if not name:
            continue
        if "roof" in name:
            target = out["roof"]
        elif "heat" in name:
            target = out["heating"]
        elif _is_construction(name):
            target = out["construction"]
        else:
            continue
        for value in entry.amenity_values:
            text = value.strip()[:MAX_TEXT] if isinstance(value, str) else ""
            if text and text not in target and len(target) < MAX_AMENITY_VALUES:
                target.append(text)
    return {key: tuple(values) for key, values in out.items()}


def record_fields(payload: Any) -> RecordFields:
    """Return the local-record values of one stored detail payload. The function is pure.

    payload is the details object (raw.record.payload of the detail source).
    Raise RecordsSchemaError when the payload is not a valid detail object.
    """
    if not isinstance(payload, Mapping):
        raise RecordsSchemaError("The detail payload is not a JSON object.")
    try:
        details = parse_detail({"details": payload})
    except RedfinSchemaError as exc:
        raise RecordsSchemaError(str(exc)) from None
    warnings: list[str] = []
    basic = details.basic_info
    apn_raw, apn_norm = _apn(basic.apn if basic else None, warnings)
    insurance = _insurance_data(payload)
    year_built = basic.year_built if basic and basic.year_built is not None else None
    if year_built is None:
        year_built = _plain_int(insurance.get("yearBuilt"))
    pool = insurance.get("hasPrivatePool")
    text = amenity_text(details)
    return RecordFields(
        apn_raw=apn_raw,
        apn_norm=apn_norm,
        year_built=_bounded(year_built, YEAR_BUILT_MIN, YEAR_BUILT_MAX, "year_built", warnings),
        stories=_bounded(details.stories, 0, STORIES_MAX, "stories", warnings),
        sqft_finished=_bounded(
            basic.sq_ft_finished if basic else None, 0, INT_MAX, "sqft_finished", warnings
        ),
        property_tax_rate=_tax_rate(details.property_tax_rate, warnings),
        redfin_estimate=_bounded(details.insurance_estimate, 0, INT_MAX, "redfin_estimate", warnings),
        has_private_pool=pool if isinstance(pool, bool) else None,
        roof=text["roof"],
        construction=text["construction"],
        heating=text["heating"],
        tax_rows=tax_rows(details, warnings),
        warnings=tuple(warnings),
    )


# ------------------------------------------------------------------------------------------ database


def _row_values(row: TaxRow, apn_norm: str | None) -> dict[str, Any]:
    return {
        "apn_norm": apn_norm,
        "taxes_due": row.taxes_due,
        "land_value": row.land_value,
        "improvement_value": row.improvement_value,
    }


async def write_tax_history(
    conn: AsyncConnection,
    *,
    listing_id: int,
    fields: RecordFields,
    source_id: int,
    run_id: int | None,
    seen_at: datetime,
    actor: str = ACTOR,
) -> WriteResult:
    """Write the tax rows of one listing to core.tax_history (module write rules 1 to 6).

    Call it inside a transaction. The listing must exist. The function sends no request.
    """
    if not fields.tax_rows:
        return WriteResult()
    cur = await conn.execute(
        """
        SELECT roll_year, apn_norm, taxes_due, land_value, improvement_value, locked_fields, hidden_at
          FROM core.tax_history WHERE listing_id = %s ORDER BY roll_year FOR UPDATE
        """,
        (listing_id,),
    )
    existing = {int(r[0]): r for r in await cur.fetchall()}
    inserted = updated = unchanged = hidden = 0
    for row in fields.tax_rows:
        values = _row_values(row, fields.apn_norm)
        found = existing.get(row.roll_year)
        if found is None:
            field_source = {col: source_id for col, value in values.items() if value is not None}
            cur = await conn.execute(
                """
                INSERT INTO core.tax_history (listing_id, roll_year, apn_norm, taxes_due, land_value,
                                              improvement_value, source_id, first_seen_at, last_seen_at,
                                              last_run_id, created_by, updated_by, field_source)
                VALUES (%(listing_id)s, %(roll_year)s, %(apn_norm)s, %(taxes_due)s, %(land_value)s,
                        %(improvement_value)s, %(source_id)s, %(seen_at)s, %(seen_at)s, %(run_id)s,
                        %(actor)s, %(actor)s, %(field_source)s)
                ON CONFLICT (listing_id, roll_year) DO NOTHING
                """,
                {
                    **values,
                    "listing_id": listing_id,
                    "roll_year": row.roll_year,
                    "source_id": source_id,
                    "seen_at": seen_at,
                    "run_id": run_id,
                    "actor": actor,
                    "field_source": Jsonb(field_source),
                },
            )
            inserted += cur.rowcount
            continue
        old = dict(zip(DATA_COLUMNS, found[1:5], strict=True))
        locked = set(found[5] or ())
        changed = (
            []
            if found[6] is not None
            else [
                # Write rule 6: a null value does not replace a stored value.
                c
                for c in DATA_COLUMNS
                if c not in locked and values[c] is not None and old[c] != values[c]
            ]
        )
        params = {"seen_at": seen_at, "run_id": run_id, "listing_id": listing_id, "roll_year": row.roll_year}
        if not changed:
            await conn.execute(
                """
                UPDATE core.tax_history
                   SET last_seen_at = greatest(last_seen_at, %(seen_at)s),
                       last_run_id = coalesce(%(run_id)s, last_run_id)
                 WHERE listing_id = %(listing_id)s AND roll_year = %(roll_year)s
                """,
                params,
            )
            hidden += int(found[6] is not None)
            unchanged += int(found[6] is None)
            continue
        sets = sql.SQL(", ").join(
            sql.SQL("{} = {}").format(sql.Identifier(c), sql.Placeholder(c)) for c in changed
        )
        await conn.execute(
            sql.SQL(
                """
                UPDATE core.tax_history
                   SET {sets}, last_seen_at = greatest(last_seen_at, %(seen_at)s),
                       last_run_id = coalesce(%(run_id)s, last_run_id), updated_at = now(),
                       updated_by = %(actor)s, field_source = field_source || %(written)s
                 WHERE listing_id = %(listing_id)s AND roll_year = %(roll_year)s
                """
            ).format(sets=sets),
            {
                **params,
                **{c: values[c] for c in changed},
                "actor": actor,
                "written": Jsonb({c: source_id for c in changed}),
            },
        )
        updated += 1
    result = WriteResult(inserted=inserted, updated=updated, unchanged=unchanged, hidden=hidden)
    if result.changed:
        await conn.execute(
            """
            INSERT INTO ops.audit_log (actor, channel, route, table_name, row_id, action)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (actor, AUDIT_CHANNEL, AUDIT_ROUTE, TABLE, str(listing_id), "update" if updated else "insert"),
        )
    return result


async def apply_records(
    conn: AsyncConnection,
    *,
    listing_id: int,
    payload: Any,
    source_id: int,
    run_id: int | None,
    seen_at: datetime,
    actor: str = ACTOR,
) -> RecordsOutcome:
    """Write the local records of one stored detail payload in a savepoint. Never raise a write error.

    Call it inside a transaction, after the detail write of the listing. A failure rolls back only the
    savepoint of this function. Thus the detail write stays. reprocess() can write the rows later.
    The log line holds the listing id and the error class only.
    """
    try:
        fields = record_fields(payload)
    except RecordsSchemaError:
        return RecordsOutcome(STATUS_REJECT)
    try:
        async with conn.transaction():
            result = await write_tax_history(
                conn,
                listing_id=listing_id,
                fields=fields,
                source_id=source_id,
                run_id=run_id,
                seen_at=seen_at,
                actor=actor,
            )
    except _BUSY_ERRORS:
        log.info(
            "Another transaction holds the tax rows of listing %s. The detail stays. "
            "A reprocess writes the tax rows with 0 requests.",
            listing_id,
        )
        return RecordsOutcome(STATUS_BUSY, warnings=fields.warnings)
    except _WRITE_ERRORS as exc:
        log.error(
            "The tax rows of listing %s could not be written (%s). The detail stays. "
            "A reprocess writes the tax rows with 0 requests.",
            listing_id,
            type(exc).__name__,
        )
        return RecordsOutcome(STATUS_ERROR, warnings=fields.warnings)
    return RecordsOutcome(STATUS_WRITTEN, result, fields.warnings)


_STORED_SQL = """
SELECT d.listing_id, r.payload, r.source_id, r.last_run_id, d.fetched_at
  FROM core.listing_detail d
  JOIN raw.record r ON r.id = d.raw_record_id
 WHERE r.payload IS NOT NULL AND r.parse_status <> 'reject'
"""


async def load_record_fields(conn: AsyncConnection, listing_id: int) -> RecordFields | None:
    """Return the local-record values of one listing from its stored detail. Send no request.

    Return None when the listing has no stored detail, or when the stored payload is not valid.
    """
    cur = await conn.execute(_STORED_SQL + " AND d.listing_id = %s", (listing_id,))
    row = await cur.fetchone()
    if row is None:
        return None
    try:
        return record_fields(row[1])
    except RecordsSchemaError:
        return None


async def _reprocess_one(
    conn: AsyncConnection, row: Sequence[Any], stats: ReprocessStats, actor: str
) -> None:
    listing_id = int(row[0])
    stats.listings += 1
    try:
        fields = record_fields(row[1])
    except RecordsSchemaError:
        stats.rejects += 1
        return
    for warning in fields.warnings:
        stats.warnings[warning] += 1
    try:
        async with conn.transaction():
            await conn.execute(sql.SQL("SET LOCAL lock_timeout = {}").format(sql.Literal(LOCK_TIMEOUT)))
            # The lock keeps the listing row and stops a wait for a run that holds it.
            cur = await conn.execute(
                "SELECT 1 FROM core.listing WHERE id = %s FOR KEY SHARE NOWAIT", (listing_id,)
            )
            if await cur.fetchone() is None:
                return
            result = await write_tax_history(
                conn,
                listing_id=listing_id,
                fields=fields,
                source_id=int(row[2]),
                run_id=None,
                seen_at=row[4],
                actor=actor,
            )
    except _BUSY_ERRORS:
        stats.busy += 1
        return
    except _WRITE_ERRORS as exc:
        stats.errors += 1
        log.error(
            "Reprocess: the tax rows of listing %s could not be written (%s).", listing_id, type(exc).__name__
        )
        return
    stats.written += 1
    stats.rows_inserted += result.inserted
    stats.rows_updated += result.updated
    stats.rows_unchanged += result.unchanged + result.hidden


async def reprocess(
    conn: AsyncConnection,
    *,
    listing_ids: Iterable[int] | None = None,
    batch_size: int = REPROCESS_BATCH,
    actor: str = REPROCESS_ACTOR,
) -> ReprocessStats:
    """Write the tax rows again from the stored detail of each listing. Send 0 requests.

    The function reads core.listing_detail and raw.record only. It has no HTTP client.
    Each listing has its own transaction (a savepoint when the caller has a transaction open).
    A listing row that another transaction holds is skipped and counted in busy. Run the function again later.
    listing_ids limits the work to these listings. The default is each listing with a stored detail.
    """
    if batch_size < 1:
        raise ValueError("batch_size must be 1 or more.")
    ids = None if listing_ids is None else sorted({int(i) for i in listing_ids})
    stats = ReprocessStats()
    after = 0
    while True:
        query = _STORED_SQL + " AND d.listing_id > %(after)s"
        if ids is not None:
            query += " AND d.listing_id = ANY(%(ids)s::bigint[])"
        query += " ORDER BY d.listing_id LIMIT %(limit)s"
        cur = await conn.execute(query, {"after": after, "ids": ids, "limit": batch_size})  # type: ignore[arg-type]
        rows = await cur.fetchall()
        if not rows:
            break
        for row in rows:
            await _reprocess_one(conn, row, stats, actor)
        after = int(rows[-1][0])
    log.info(
        "Reprocess of the detail records: %s listings read, %s written, %s rows new, %s rows changed, "
        "%s rows with no change, %s bad payloads, %s busy, %s errors, warnings %s. Requests: 0.",
        stats.listings,
        stats.written,
        stats.rows_inserted,
        stats.rows_updated,
        stats.rows_unchanged,
        stats.rejects,
        stats.busy,
        stats.errors,
        dict(stats.warnings),
    )
    return stats


# ------------------------------------------------------------------------------------------ command


async def _amain(listing_ids: list[int] | None) -> int:
    from scout.jobs.config import WorkerConfigError, load_worker_settings

    try:
        settings = load_worker_settings()
    except WorkerConfigError as exc:
        log.error("%s", exc)
        return 2
    async with await psycopg.AsyncConnection.connect(
        settings.conninfo("scout-detail-records"), autocommit=True
    ) as conn:
        stats = await reprocess(conn, listing_ids=listing_ids)
    if stats.errors or stats.busy:
        log.error(
            "The reprocess did not write %s listings. Run the command again.", stats.errors + stats.busy
        )
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Write core.tax_history again from the stored detail responses with 0 requests (PC-3)."
    )
    parser.add_argument(
        "--listing-id", type=int, action="append", help="Limit the work to this listing. Repeat for more."
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return asyncio.run(_amain(args.listing_id))


if __name__ == "__main__":
    raise SystemExit(main())
