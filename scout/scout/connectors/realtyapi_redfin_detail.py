"""RealtyAPI Redfin detail job, rule A (work package L9).

Sources: subsystem-listings.md sections 4.3 (scheme mls), 4.5, 4.6 (rules 4 and 5), 4.7, 5.4, 5.5, 6.3 and
11 (row L9). PLAN.md section 5, rule 3 (detail filter) and section 13.3, row L9.

Rule A: only new listings get a detail request. A price change or a status change never gets one.

Queue (queue_details()):
1. A listing is "new" when it has no core.listing_detail row and detail_state is 'none'.
2. The queue takes a new listing only when each condition is true:
   - It passes the setting listings.detail_filter (scout.api.photos): the price band (in_band), not hidden,
     and the optional minimum square feet, beds and baths.
   - It is not a builder plan. A builder plan gets detail_state 'skipped' and never a detail request.
   - Its status is not off_market or sold.
   - It has a Redfin id and a Redfin listingId (core.listing_external_id, scheme redfin).
     The request /detailsbyid needs both.
3. A queued listing that no longer passes these conditions goes back to 'none'. A later change can queue it.
4. A setting listings.detail_filter that is not valid queues nothing.
5. The queue step skips a listing row that another transaction holds (for example a search run).
   The next queue step takes it. The queue step thus never waits for a search run.

Run (connector "realtyapi-redfin-detail", run kind "enrich"):
1. prepare() reads the queued listings: Utah first, then newest first (list_date, then first_seen_at).
   When another run of the provider has not finished (for example the daily search run), the run plans
   no request. The search run holds row locks on core.listing until its end.
   It reads no more listings than the run limit (parameter max_details, default DEFAULT_MAX_DETAILS) and the
   credits that remain today and this month. The daily room keeps a reserve for the daily search run
   (scout.egress.budget.search_run_credit_limit of the enabled search parts).
2. fetch() sends one detail request for each listing through the L4 client and ctx.http (scout.egress).
3. A refused request stops the queue for this run: a budget limit (for example the daily limit), a pause,
   a stop of the provider, the L8 limit of bad requests, a server error after the retries, or a network error.
   The run keeps each detail that it received before the stop. The other listings stay queued.
4. HTTP 400 or 404 and a detail that fails the schema check set detail_state 'error'. No retry.
   A response for another propertyId also sets 'error' and writes no data.
5. finish() writes the data in the data transaction of the run, for each received detail:
   - one raw.record (external_id redfin:<propertyId>:detail) with only the sections of design section 4.5,
   - one core.listing_detail row, with the provenance columns,
   - listing_agent and listing_office on core.listing, only when they are empty and not locked,
   - mls_name and the scheme mls id (<mls name>:<mls number>), only when they are empty,
   - core.listing_event rows from the property history. An event that the listing has already is not added.
   - detail_state 'done'.
   Then finish() runs queue_details() for the next run.

Why fetch() returns no raw item: the framework gives each candidate of type "listing" to the listing sink
(scout.ingest.merge). A detail is not a search row. Thus finish() writes the raw records and the data.
The data transaction of the run still holds all writes. A run that stops with an error keeps no data.
The run limit keeps that loss small (DEFAULT_MAX_DETAILS detail requests at most).

Source: the source realtyapi-redfin-detail (migration 0160_l9_detail_source.sql). The provider is
realtyapi-redfin, so the search and the details share one budget. A separate source keeps the detail raw
records out of a reprocess run of the search connector. A reprocess run of this connector is refused.
Use apply_detail() to write a stored detail response with 0 requests.

History events (design section 4.5): each event of belowTheFold.propertyHistoryInfo.events[] gives one
core.listing_event row with detail.origin "detail_history". An event is "already present" when the listing
has an event of the same kind and the same price within HISTORY_MATCH_WINDOW. A repeat detail request thus
adds no event, and the "listed" event of the search sink is not added again. Rental events are not sale
history and are not written. An unknown event text gives a warning and no row.

No log line and no error of this module holds a listing value.
"""

from __future__ import annotations

import logging
import math
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any

from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from scout.api import photos
from scout.connectors.models_redfin import RedfinDetails, RedfinSchemaError, parse_detail
from scout.connectors.realtyapi_redfin_client import (
    CREDITS_PER_REQUEST,
    PROVIDER_KEY,
    ApiKey,
    DetailRecord,
    DetailSchemaError,
    ListingRef,
    RealtyApiHttpError,
    RealtyApiRedfinClient,
    RealtyApiResponseError,
)
from scout.egress import budget
from scout.ingest.connector import Candidate, Connector, RawItem, RejectRecord, SkipRecord
from scout.ingest.errors import RunStopped, is_network_error
from scout.ingest.provider_state import SendRefused
from scout.ingest.raw_store import set_parse_result, store_raw
from scout.ingest.registry import register_connector

if TYPE_CHECKING:
    from psycopg import AsyncConnection

    from scout.ingest.connector import AreaRef
    from scout.ingest.context import RunContext

log = logging.getLogger(__name__)

CONNECTOR_KEY = "realtyapi-redfin-detail"
DETAIL_SOURCE_SLUG = "realtyapi-redfin-detail"
ID_SCHEME = "redfin"
MLS_SCHEME = "mls"
RAW_SUFFIX = ":detail"
AUDIT_CHANNEL = "connector"

#: Detail requests of one run, when the run gives no max_details parameter.
#: The run writes all data in one transaction. A run that stops with an error loses at most this many details.
DEFAULT_MAX_DETAILS = 200
#: Upper limit of the parameter max_details. It is the daily limit of the first-load period (design 5.5).
MAX_DETAILS_LIMIT = 1500

#: Two events of the same kind and price closer than this are one event (history rule).
HISTORY_MATCH_WINDOW = timedelta(days=2)
HISTORY_ORIGIN = "detail_history"

#: Event text of the property history to (event kind, status after the event). Lower case.
#: The list holds each text in a sample of 3,147 of the 9,441 detail responses of the first pull of
#: 2026-11-14 (aggregate counts only).
HISTORY_KINDS: Mapping[str, tuple[str, str | None]] = {
    "listed": ("listed", "active"),
    "coming soon": ("listed", "coming_soon"),
    "relisted": ("relisted", "active"),
    "price changed": ("price_change", None),
    "pending": ("status_change", "pending"),
    "contingent": ("status_change", "pending"),
    "listing removed": ("off_market", "off_market"),
    "delisted": ("off_market", "off_market"),
    "sold (public records)": ("sold", "sold"),
    "sold (mls)": ("sold", "sold"),
}
#: Rental events are not sale history. They give no row and no warning.
HISTORY_IGNORED = frozenset({"listed for rent", "rental removed"})

# detail_state values (migration 0012).
STATE_NONE = "none"
STATE_QUEUED = "queued"
STATE_DONE = "done"
STATE_SKIPPED = "skipped"
STATE_ERROR = "error"

# Warning codes. A warning never holds a listing value.
WARN_VALUE_RANGE = "value_out_of_range"
WARN_HISTORY_UNKNOWN = "history_unknown_event"
WARN_HISTORY_NO_DATE = "history_no_date"
WARN_MLS_ID_OTHER_LISTING = "mls_id_on_other_listing"
WARN_LISTING_ID_DIFFERS = "detail_listing_id_differs"

# Column ranges (migration 0012 and 0005).
INT_MAX = 2_147_483_647
STORIES_MAX = 200
YEAR_MIN, YEAR_MAX = 1700, 2100
TAX_RATE_LIMIT = Decimal(100)  # numeric(6,4): less than 100.
MAX_SHORT_TEXT = 200
MAX_MLS_ID_TEXT = 200

_DIGITS = "^[0-9]{1,20}$"


class DetailReprocessRefused(RuntimeError):
    """A reprocess run of the detail job was requested. The framework gives detail candidates to no sink."""


# ------------------------------------------------------------------------------------------ data types


@dataclass(frozen=True)
class DetailTask:
    """One queued listing of a run."""

    listing_id: int
    property_id: str
    listing_ref: str
    utah: bool

    @property
    def ref(self) -> ListingRef:
        return ListingRef(self.property_id, self.listing_ref)

    @property
    def external_id(self) -> str:
        return raw_external_id(self.property_id)


@dataclass(frozen=True)
class HistoryRow:
    """One core.listing_event row from the property history of a detail response."""

    kind: str
    at: datetime
    price: int | None
    status: str | None
    description: str
    source: str | None

    def event_detail(self) -> dict[str, Any]:
        out: dict[str, Any] = {"origin": HISTORY_ORIGIN, "description": self.description[:MAX_SHORT_TEXT]}
        if self.source:
            out["source"] = self.source[:MAX_SHORT_TEXT]
        return out


@dataclass(frozen=True)
class DetailData:
    """The values of one detail response (the result of normalize())."""

    columns: Mapping[str, Any]
    listing_agent: str | None
    listing_office: str | None
    mls_number: str | None
    history: tuple[HistoryRow, ...]
    warnings: tuple[str, ...]


@dataclass(frozen=True)
class QueueResult:
    """Counts of queue_details()."""

    queued: int = 0
    dequeued: int = 0
    builder_skipped: int = 0
    filter_valid: bool = True


@dataclass(frozen=True)
class ApplyResult:
    """Result of apply_detail() for one listing."""

    listing_id: int
    created: bool
    events: int
    filled: tuple[str, ...]
    warnings: tuple[str, ...] = ()


@dataclass
class DetailStats:
    """Counts of one run. They hold no listing value."""

    planned: int = 0
    received: int = 0
    written: int = 0
    events: int = 0
    errors: Counter[str] = field(default_factory=Counter)
    warnings: Counter[str] = field(default_factory=Counter)
    stop_reason: str | None = None


def raw_external_id(property_id: str) -> str:
    """Return the raw.record external_id of a detail response (design section 4.6, rule 4)."""
    return f"{ID_SCHEME}:{property_id}{RAW_SUFFIX}"


def property_id_of(external_id: str) -> str | None:
    """Return the propertyId of a detail raw external_id, or None for another id."""
    prefix = f"{ID_SCHEME}:"
    if not external_id.startswith(prefix) or not external_id.endswith(RAW_SUFFIX):
        return None
    pid = external_id[len(prefix) : -len(RAW_SUFFIX)]
    return pid if pid.isdigit() else None


# ------------------------------------------------------------------------------------------ pure rules


def _text(value: str | None, limit: int | None = None) -> str | None:
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    return text[:limit] if limit else text


def _bounded(value: int | None, low: int, high: int, name: str, warnings: list[str]) -> int | None:
    if value is None:
        return None
    if low <= value <= high:
        return value
    warnings.append(f"{WARN_VALUE_RANGE}:{name}")
    return None


def _tax_rate(value: float | None, warnings: list[str]) -> Decimal | None:
    """Return the tax rate with 4 decimal places, as numeric(6,4) stores it."""
    if value is None:
        return None
    if not math.isfinite(value) or value < 0:
        warnings.append(f"{WARN_VALUE_RANGE}:property_tax_rate")
        return None
    try:
        rate = Decimal(str(value)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    except InvalidOperation:
        warnings.append(f"{WARN_VALUE_RANGE}:property_tax_rate")
        return None
    if rate >= TAX_RATE_LIMIT:
        warnings.append(f"{WARN_VALUE_RANGE}:property_tax_rate")
        return None
    return rate


def _number(value: Any) -> float | int | None:
    """Return a JSON number. A Decimal becomes a float. A value that is not finite becomes None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def tax_history(details: RedfinDetails) -> list[dict[str, Any]] | None:
    """Return [{year, taxes_due, land_value, improvement_value}], newest year first (migration 0012)."""
    rows = []
    for item in details.tax_history:
        row = {
            "year": item.roll_year,
            "taxes_due": _number(item.taxes_due),
            "land_value": _number(item.taxable_land_value),
            "improvement_value": _number(item.taxable_improvement_value),
        }
        if any(value is not None for value in row.values()):
            rows.append(row)
    rows.sort(key=lambda r: (r["year"] is None, -(r["year"] or 0)))
    return rows or None


def schools(details: RedfinDetails) -> list[dict[str, Any]] | None:
    """Return [{name, grades, rating, distance_mi}] (migration 0012)."""
    rows = [
        {
            "name": _text(s.name, MAX_SHORT_TEXT),
            "grades": _text(s.grade_ranges, 40),
            "rating": s.great_schools_rating,
            "distance_mi": _number(s.distance_in_miles),
        }
        for s in details.schools
    ]
    rows = [r for r in rows if r["name"] is not None]
    return rows or None


def amenities(details: RedfinDetails) -> list[dict[str, Any]] | None:
    """Return the MLS amenity groups as key-value lists: [{group, entries: [{name, values}]}]."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for title, entry in details.amenity_entries:
        name = _text(entry.amenity_name, MAX_SHORT_TEXT) or _text(entry.reference_name, MAX_SHORT_TEXT)
        values = [v.strip() for v in entry.amenity_values if isinstance(v, str) and v.strip()]
        if name is None and not values:
            continue
        groups.setdefault(_text(title, MAX_SHORT_TEXT) or "", []).append({"name": name, "values": values})
    return [{"group": group or None, "entries": entries} for group, entries in groups.items()] or None


def walk_score(details: RedfinDetails) -> dict[str, Any] | None:
    """Return {walk, bike, transit} from neighborhoodStats.walkScoreData."""
    stats = details.neighborhood_stats
    data = stats.walk_score_data if stats else None
    if data is None:
        return None
    out = {
        "walk": _number(data.walk_score.value) if data.walk_score else None,
        "bike": _number(data.bike_score.value) if data.bike_score else None,
        "transit": _number(data.transit_score.value) if data.transit_score else None,
    }
    return out if any(v is not None for v in out.values()) else None


def history_kind(description: str) -> tuple[str, str | None] | None:
    """Return (kind, status) for an event text. Return None for a text that has no kind."""
    key = description.strip().lower()
    if key in HISTORY_KINDS:
        return HISTORY_KINDS[key]
    if key.startswith("sold"):
        return ("sold", "sold")
    return None


def history_rows(details: RedfinDetails, warnings: list[str]) -> tuple[HistoryRow, ...]:
    """Return the history rows of a detail response. A repeat inside the response is removed."""
    rows: list[HistoryRow] = []
    seen: set[tuple[str, datetime, int | None]] = set()
    for event in details.history_events:
        description = (event.event_description or "").strip()
        key = description.lower()
        if key in HISTORY_IGNORED:
            continue
        mapped = history_kind(description) if description else None
        if mapped is None:
            warnings.append(WARN_HISTORY_UNKNOWN)
            continue
        at = event.at
        if at is None:
            warnings.append(WARN_HISTORY_NO_DATE)
            continue
        price = _bounded(event.shown_price, 0, INT_MAX, "history_price", warnings)
        kind, status = mapped
        ident = (kind, at, price)
        if ident in seen:
            continue
        seen.add(ident)
        rows.append(HistoryRow(kind, at, price, status, description, _text(event.source, MAX_SHORT_TEXT)))
    rows.sort(key=lambda r: r.at)
    return tuple(rows)


def new_history(
    rows: Iterable[HistoryRow],
    existing: Iterable[tuple[str, datetime, int | None]],
    window: timedelta = HISTORY_MATCH_WINDOW,
) -> list[HistoryRow]:
    """Return the rows that the listing does not have yet.

    A row is present when an event of the same kind and the same price is within the window.
    """
    known = list(existing)
    out: list[HistoryRow] = []
    for row in rows:
        if any(k == row.kind and p == row.price and abs(at - row.at) <= window for k, at, p in known):
            continue
        out.append(row)
        known.append((row.kind, row.at, row.price))
    return out


def detail_data(details: RedfinDetails) -> DetailData:
    """Return the values of one detail response (design section 4.5). The function is pure."""
    warnings: list[str] = []
    basic = details.basic_info
    columns = {
        "description": details.description,
        "parcel_apn": _text(basic.apn, MAX_SHORT_TEXT) if basic else None,
        "stories": _bounded(details.stories, 0, STORIES_MAX, "stories", warnings),
        # Redfin gives 0 for "no renovation". 0 is not a year.
        "year_renovated": _bounded(
            basic.year_renovated if basic and basic.year_renovated else None,
            YEAR_MIN,
            YEAR_MAX,
            "year_renovated",
            warnings,
        ),
        "tax_history": tax_history(details),
        "insurance_estimate": _bounded(
            details.insurance_estimate, 0, INT_MAX, "insurance_estimate", warnings
        ),
        "property_tax_rate": _tax_rate(details.property_tax_rate, warnings),
        "schools": schools(details),
        "amenities": amenities(details),
        "walk_score": walk_score(details),
        "mls_source_name": _text(details.mls_source_name, MAX_SHORT_TEXT),
        "mls_disclaimer": _text(details.mls_disclaimer),
    }
    panel = details.main_house_info_panel_info
    panel_main = panel.main_house_info if panel else None
    return DetailData(
        columns=columns,
        listing_agent=_text(details.listing_agent, MAX_SHORT_TEXT),
        listing_office=_text(details.listing_office, MAX_SHORT_TEXT),
        mls_number=_text(panel_main.mls_id, 100) if panel_main else None,
        history=history_rows(details, warnings),
        warnings=tuple(warnings),
    )


def run_size(
    *,
    max_details: int,
    daily_limit: int | None,
    credits_today: int,
    monthly_cap: int | None,
    credits_month: int,
    search_reserve: int,
    credits_per_request: int = CREDITS_PER_REQUEST,
) -> int:
    """Return the count of detail requests that a run plans.

    The daily room keeps search_reserve credits for the daily search run. The budget counter still checks
    each request (scout.egress.budget.reserve()). This plan only keeps the run inside the limits.
    """
    size = max_details
    if daily_limit is not None:
        size = min(size, (daily_limit - credits_today - search_reserve) // credits_per_request)
    if monthly_cap is not None:
        size = min(size, (monthly_cap - credits_month) // credits_per_request)
    return max(0, size)


def max_details_param(params: Mapping[str, Any]) -> int:
    """Return the run limit from the parameter max_details. A bad value raises ValueError."""
    value = params.get("max_details", DEFAULT_MAX_DETAILS)
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_DETAILS_LIMIT:
        raise ValueError(f"The parameter max_details must be a whole number from 1 to {MAX_DETAILS_LIMIT}.")
    return value


# ------------------------------------------------------------------------------------------ SQL rules


def eligible_sql(flt: photos.DetailFilter, alias: str = "l") -> sql.Composable:
    """Return the SQL condition of a listing that can get a detail request (queue rule 2)."""
    lid = sql.Identifier(alias, "id")
    return sql.SQL(
        """({detail}
        AND {status} NOT IN ('off_market', 'sold')
        AND NOT {builder} AND {kind} IS DISTINCT FROM 'builder_plan'
        AND NOT EXISTS (SELECT 1 FROM core.listing_detail d WHERE d.listing_id = {lid})
        AND EXISTS (SELECT 1 FROM core.listing_external_id x
                     WHERE x.listing_id = {lid} AND x.scheme = {scheme}
                       AND x.external_id ~ {digits} AND x.listing_ref ~ {digits}))"""
    ).format(
        detail=photos.detail_filter_sql(flt, alias),
        status=sql.Identifier(alias, "status"),
        builder=sql.Identifier(alias, "is_builder_plan"),
        kind=sql.Identifier(alias, "listing_kind"),
        lid=lid,
        scheme=sql.Literal(ID_SCHEME),
        digits=sql.Literal(_DIGITS),
    )


#: Utah first (design section 5.4). The region comes from the city or ZIP area.
#: The state text is the fallback.
UTAH_SQL = sql.SQL(
    "coalesce((SELECT a.region = 'utah' FROM core.area a"
    " WHERE a.id = coalesce(l.city_area_id, l.zip_area_id)), l.state = 'UT', false)"
)

_UNSET: Any = object()


def _state_update(new_state: str, condition: sql.Composable) -> sql.Composable:
    """Return an UPDATE of detail_state for each listing that matches the condition (alias l).

    The update skips a row that another transaction holds, for example a search run. The next queue step
    takes that row. Thus the queue step never waits for a search run and never makes a deadlock with it.
    """
    return sql.SQL(
        """
        UPDATE core.listing SET detail_state = {state}
         WHERE id IN (SELECT l.id FROM core.listing l WHERE {condition} FOR UPDATE OF l SKIP LOCKED)
        """
    ).format(state=sql.Literal(new_state), condition=condition)


async def queue_details(conn: AsyncConnection, flt: photos.DetailFilter | None = _UNSET) -> QueueResult:
    """Queue each new listing that can get a detail request (queue rules 1 to 4). Send no request.

    Call it inside a transaction: after a search run, and at the end of a detail run.
    """
    if flt is _UNSET:
        flt = await photos.load_detail_filter(conn)
    cur = await conn.execute(
        _state_update(
            STATE_SKIPPED,
            sql.SQL(
                "l.detail_state IN ('none', 'queued')"
                " AND (l.is_builder_plan OR l.listing_kind = 'builder_plan')"
            ),
        )
    )
    builder = cur.rowcount
    if flt is None:
        log.error(
            "The setting %s is not valid. The detail queue takes no listing until the owner corrects it.",
            photos.SETTING_KEY,
        )
        return QueueResult(builder_skipped=builder, filter_valid=False)
    cur = await conn.execute(
        _state_update(STATE_NONE, sql.SQL("l.detail_state = 'queued' AND NOT {}").format(eligible_sql(flt)))
    )
    dequeued = cur.rowcount
    cur = await conn.execute(
        _state_update(STATE_QUEUED, sql.SQL("l.detail_state = 'none' AND {}").format(eligible_sql(flt)))
    )
    queued = cur.rowcount
    if queued or dequeued or builder:
        log.info(
            "Detail queue: %s listings queued, %s taken off the queue, %s builder plans skipped.",
            queued,
            dequeued,
            builder,
        )
    return QueueResult(queued=queued, dequeued=dequeued, builder_skipped=builder)


async def listing_run_open(conn: AsyncConnection, run_id: int, provider_key: str = PROVIDER_KEY) -> bool:
    """Return True when another run of a source of the provider has not finished (for example a search run).

    Such a run holds row locks on core.listing until its end.
    """
    cur = await conn.execute(
        """
        SELECT EXISTS (SELECT 1 FROM jobs.run r JOIN core.source s ON s.id = r.source_id
                        WHERE s.provider_key = %s AND r.finished_at IS NULL AND r.id <> %s)
        """,
        (provider_key, run_id),
    )
    row = await cur.fetchone()
    return bool(row and row[0])


async def queued_tasks(conn: AsyncConnection, flt: photos.DetailFilter, limit: int) -> list[DetailTask]:
    """Return up to limit queued listings that still pass the queue rules: Utah first, then newest first."""
    if limit <= 0:
        return []
    query = sql.SQL(
        """
        SELECT l.id, x.external_id, x.listing_ref, {utah} AS utah
          FROM core.listing l
          JOIN LATERAL (SELECT external_id, listing_ref FROM core.listing_external_id x
                         WHERE x.listing_id = l.id AND x.scheme = {scheme}
                           AND x.external_id ~ {digits} AND x.listing_ref ~ {digits}
                         ORDER BY x.external_id LIMIT 1) x ON true
         WHERE l.detail_state = 'queued' AND {eligible}
         ORDER BY 4 DESC, l.list_date DESC NULLS LAST, l.first_seen_at DESC, l.id DESC
         LIMIT {limit}
        """
    ).format(
        utah=UTAH_SQL,
        scheme=sql.Literal(ID_SCHEME),
        digits=sql.Literal(_DIGITS),
        eligible=eligible_sql(flt),
        limit=sql.Literal(int(limit)),
    )
    cur = await conn.execute(query)
    return [DetailTask(int(r[0]), str(r[1]), str(r[2]), bool(r[3])) for r in await cur.fetchall()]


async def search_reserve(conn: AsyncConnection, provider_key: str = PROVIDER_KEY) -> int:
    """Return the credits that a daily search run can use (0 when the provider has no enabled part)."""
    cur = await conn.execute(
        "SELECT count(*) FROM jobs.search_part WHERE provider_key = %s AND enabled", (provider_key,)
    )
    row = await cur.fetchone()
    parts = int(row[0]) if row else 0
    return budget.search_run_credit_limit(parts) if parts > 0 else 0


# ------------------------------------------------------------------------------------------ writes


def _json(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime):
        return value.isoformat()
    return value


_DETAIL_COLUMNS: tuple[str, ...] = (
    "description",
    "parcel_apn",
    "stories",
    "year_renovated",
    "tax_history",
    "insurance_estimate",
    "property_tax_rate",
    "schools",
    "amenities",
    "walk_score",
    "mls_source_name",
    "mls_disclaimer",
)
_JSON_COLUMNS = frozenset({"tax_history", "schools", "amenities", "walk_score"})


def _db_value(column: str, value: Any) -> Any:
    if column in _JSON_COLUMNS and value is not None:
        return Jsonb(value)
    return value


async def _audit(
    conn: AsyncConnection,
    rows: Sequence[tuple[str, str, str, str | None, Any, Any]],
    actor: str,
) -> None:
    """Write ops.audit_log rows: (table, row id, action, field, old value, new value)."""
    if not rows:
        return
    async with conn.cursor() as cur:
        await cur.executemany(
            """
            INSERT INTO ops.audit_log (actor, channel, route, table_name, row_id, action, field,
                                       old_value, new_value)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            [
                (
                    actor,
                    AUDIT_CHANNEL,
                    CONNECTOR_KEY,
                    table,
                    row_id,
                    action,
                    column,
                    None if column is None else Jsonb(_json(old)),
                    None if column is None else Jsonb(_json(new)),
                )
                for table, row_id, action, column, old, new in rows
            ],
        )


async def _write_detail_row(
    conn: AsyncConnection,
    listing_id: int,
    data: DetailData,
    *,
    raw_id: int,
    source_id: int,
    run_id: int | None,
    actor: str,
    fetched_at: datetime,
) -> bool:
    """Insert or update the core.listing_detail row. Return True for a new row.

    An update keeps each locked column. A hidden row gets only the sighting columns.
    """
    cur = await conn.execute(
        "SELECT locked_fields, hidden_at FROM core.listing_detail WHERE listing_id = %s FOR UPDATE",
        (listing_id,),
    )
    found = await cur.fetchone()
    if found is None:
        values = {col: _db_value(col, data.columns.get(col)) for col in _DETAIL_COLUMNS}
        field_source = {col: source_id for col in _DETAIL_COLUMNS if data.columns.get(col) is not None}
        await conn.execute(
            sql.SQL(
                """
                INSERT INTO core.listing_detail (listing_id, {cols}, fetched_at, raw_record_id, source_id,
                                                 first_seen_at, last_seen_at, last_run_id, created_by,
                                                 updated_by, field_source)
                VALUES (%(listing_id)s, {vals}, %(fetched_at)s, %(raw_id)s, %(source_id)s,
                        %(fetched_at)s, %(fetched_at)s, %(run_id)s, %(actor)s, %(actor)s, %(field_source)s)
                """
            ).format(
                cols=sql.SQL(", ").join(sql.Identifier(c) for c in _DETAIL_COLUMNS),
                vals=sql.SQL(", ").join(sql.Placeholder(c) for c in _DETAIL_COLUMNS),
            ),
            {
                **values,
                "listing_id": listing_id,
                "fetched_at": fetched_at,
                "raw_id": raw_id,
                "source_id": source_id,
                "run_id": run_id,
                "actor": actor,
                "field_source": Jsonb(field_source),
            },
        )
        await _audit(conn, [("core.listing_detail", str(listing_id), "insert", None, None, None)], actor)
        return True
    locked = set(found[0] or ())
    if found[1] is not None:
        await conn.execute(
            "UPDATE core.listing_detail SET last_seen_at = %s, last_run_id = %s WHERE listing_id = %s",
            (fetched_at, run_id, listing_id),
        )
        return False
    columns = [c for c in _DETAIL_COLUMNS if c not in locked]
    sets = [sql.SQL("{} = {}").format(sql.Identifier(c), sql.Placeholder(c)) for c in columns]
    written = {c: source_id for c in columns if data.columns.get(c) is not None}
    await conn.execute(
        sql.SQL(
            """
            UPDATE core.listing_detail
               SET {sets}, fetched_at = %(fetched_at)s, raw_record_id = %(raw_id)s, source_id = %(source_id)s,
                   last_seen_at = %(fetched_at)s, last_run_id = %(run_id)s, updated_at = now(),
                   updated_by = %(actor)s, field_source = field_source || %(written)s
             WHERE listing_id = %(listing_id)s
            """
        ).format(sets=sql.SQL(", ").join(sets)),
        {
            **{c: _db_value(c, data.columns.get(c)) for c in columns},
            "fetched_at": fetched_at,
            "raw_id": raw_id,
            "source_id": source_id,
            "run_id": run_id,
            "actor": actor,
            "written": Jsonb(written),
            "listing_id": listing_id,
        },
    )
    await _audit(conn, [("core.listing_detail", str(listing_id), "update", None, None, None)], actor)
    return False


async def _fill_listing(
    conn: AsyncConnection,
    listing: Mapping[str, Any],
    data: DetailData,
    *,
    source_id: int,
    actor: str,
) -> tuple[list[str], list[str]]:
    """Fill empty columns of core.listing from the detail (design 4.3 and 4.5). Return (filled, warnings)."""
    listing_id = int(listing["id"])
    locked = set(listing["locked_fields"] or ())
    wanted = {
        "listing_agent": data.listing_agent,
        "listing_office": data.listing_office,
        "mls_name": data.columns.get("mls_source_name"),
    }
    changes = {
        col: value
        for col, value in wanted.items()
        if value is not None and listing[col] is None and col not in locked
    }
    if changes:
        sets = [sql.SQL("{} = {}").format(sql.Identifier(c), sql.Placeholder(c)) for c in changes]
        await conn.execute(
            sql.SQL(
                """
                UPDATE core.listing
                   SET {sets}, field_source = field_source || %(written)s, updated_at = now(),
                       updated_by = %(actor)s
                 WHERE id = %(id)s
                """
            ).format(sets=sql.SQL(", ").join(sets)),
            {
                **changes,
                "written": Jsonb(dict.fromkeys(changes, source_id)),
                "actor": actor,
                "id": listing_id,
            },
        )
        await _audit(
            conn,
            [("core.listing", str(listing_id), "update", col, None, value) for col, value in changes.items()],
            actor,
        )
    warnings: list[str] = []
    mls_name = data.columns.get("mls_source_name")
    mls_number = data.mls_number or _text(listing["mls_number"], 100)
    if mls_name and mls_number:
        ext_id = f"{mls_name}:{mls_number}"[:MAX_MLS_ID_TEXT]
        cur = await conn.execute(
            """
            INSERT INTO core.listing_external_id (scheme, external_id, listing_id)
            VALUES (%s, %s, %s)
            ON CONFLICT (scheme, external_id) DO NOTHING
            """,
            (MLS_SCHEME, ext_id, listing_id),
        )
        if cur.rowcount == 0:
            cur = await conn.execute(
                "SELECT listing_id FROM core.listing_external_id WHERE scheme = %s AND external_id = %s",
                (MLS_SCHEME, ext_id),
            )
            other = await cur.fetchone()
            if other is not None and int(other[0]) != listing_id:
                warnings.append(WARN_MLS_ID_OTHER_LISTING)
    return list(changes), warnings


async def _write_history(
    conn: AsyncConnection,
    listing_id: int,
    rows: Sequence[HistoryRow],
    *,
    source_id: int,
    run_id: int | None,
    raw_id: int,
) -> int:
    """Insert the history rows that the listing does not have. Return the count."""
    if not rows:
        return 0
    cur = await conn.execute(
        "SELECT kind, at, price FROM core.listing_event WHERE listing_id = %s", (listing_id,)
    )
    existing = [(str(r[0]), r[1], r[2]) for r in await cur.fetchall()]
    new = new_history(rows, existing)
    if not new:
        return 0
    async with conn.cursor() as wcur:
        await wcur.executemany(
            """
            INSERT INTO core.listing_event (listing_id, at, kind, price, status, detail, source_id, run_id,
                                            raw_record_id)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            [
                (
                    listing_id,
                    r.at,
                    r.kind,
                    r.price,
                    r.status,
                    Jsonb(r.event_detail()),
                    source_id,
                    run_id,
                    raw_id,
                )
                for r in new
            ],
        )
    return len(new)


async def apply_detail(
    conn: AsyncConnection,
    *,
    listing_id: int,
    data: DetailData,
    raw_id: int,
    source_id: int,
    run_id: int | None,
    fetched_at: datetime,
    actor: str = f"connector:{DETAIL_SOURCE_SLUG}",
) -> ApplyResult | None:
    """Write one detail to the listing (module rule 5). Return None when the listing does not exist.

    Call it inside a transaction. An import of stored detail responses uses this function with 0 requests.
    """
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT id, listing_agent, listing_office, mls_name, mls_number, locked_fields, hidden_at
              FROM core.listing WHERE id = %s FOR UPDATE
            """,
            (listing_id,),
        )
        listing = await cur.fetchone()
    if listing is None:
        return None
    created = await _write_detail_row(
        conn,
        listing_id,
        data,
        raw_id=raw_id,
        source_id=source_id,
        run_id=run_id,
        actor=actor,
        fetched_at=fetched_at,
    )
    filled: list[str] = []
    warnings: list[str] = list(data.warnings)
    events = 0
    # A hidden listing keeps its data and gets no event (merge rule of hidden rows, scout.ingest.merge).
    if listing["hidden_at"] is None:
        filled, fill_warnings = await _fill_listing(conn, listing, data, source_id=source_id, actor=actor)
        warnings.extend(fill_warnings)
        events = await _write_history(
            conn, listing_id, data.history, source_id=source_id, run_id=run_id, raw_id=raw_id
        )
    await conn.execute("UPDATE core.listing SET detail_state = 'done' WHERE id = %s", (listing_id,))
    await set_parse_result(conn, raw_id, status="ok", entity_type="listing", entity_id=listing_id)
    return ApplyResult(listing_id, created, events, tuple(filled), tuple(warnings))


# ------------------------------------------------------------------------------------------ connector


@register_connector
class RealtyApiRedfinDetailConnector(Connector):
    """The detail job of rule A (design section 6.3, job listings.details)."""

    key = CONNECTOR_KEY
    source_slug = DETAIL_SOURCE_SLUG
    provider_key = PROVIDER_KEY
    run_kind = "enrich"

    def __init__(self, *, api_key: ApiKey | None = None) -> None:
        """Give the key only in tests. In a run, fetch() reads it from the environment."""
        self._api_key = api_key
        self._tasks: list[DetailTask] = []
        self._by_pid: dict[str, DetailTask] = {}
        self._fetched: list[tuple[DetailTask, DetailRecord, datetime]] = []
        self._errors: list[tuple[DetailTask, str]] = []
        self.stats = DetailStats()
        self.queue: QueueResult | None = None

    # -- framework parts

    async def prepare(self, conn: AsyncConnection, ctx: RunContext) -> None:
        """Read the queued listings of this run (module run rule 1). Send no request and write no row."""
        if ctx.run_kind == "reprocess":
            raise DetailReprocessRefused(
                "The detail job has no reprocess run. Use apply_detail() to write stored detail responses."
            )
        self._tasks, self._by_pid, self._fetched, self._errors = [], {}, [], []
        self.stats = DetailStats()
        self.queue = None
        max_details = max_details_param(ctx.params)
        if await listing_run_open(conn, ctx.run_id):
            # The search run holds row locks on core.listing. The detail run waits for the next start.
            log.warning(
                "Run %s: another run of the provider %s has not finished. The detail job sends no request.",
                ctx.run_id,
                PROVIDER_KEY,
            )
            return
        flt = await photos.load_detail_filter(conn)
        if flt is None:
            log.error(
                "Run %s: the setting %s is not valid. The detail job sends no request.",
                ctx.run_id,
                photos.SETTING_KEY,
            )
            return
        usage = await budget.read_usage(conn, PROVIDER_KEY)
        if usage.settings_error is not None:
            log.error(
                "Run %s: the budget settings are not valid. The detail job sends no request.", ctx.run_id
            )
            return
        reserve = await search_reserve(conn)
        size = run_size(
            max_details=max_details,
            daily_limit=usage.daily_credit_limit,
            credits_today=usage.credits_today,
            monthly_cap=usage.monthly_credit_cap,
            credits_month=usage.credits_month,
            search_reserve=reserve,
        )
        self._tasks = await queued_tasks(conn, flt, size)
        self._by_pid = {t.property_id: t for t in self._tasks}
        self.stats.planned = len(self._tasks)
        log.info(
            "Run %s: %s queued listings planned. Limit %s, credits today %s of %s, search reserve %s.",
            ctx.run_id,
            len(self._tasks),
            size,
            usage.credits_today,
            usage.daily_credit_limit,
            reserve,
        )

    def plan(self, area: AreaRef | None, params: Mapping[str, Any]) -> Sequence[DetailTask]:
        """Return the listings that prepare() read. The area is not used. The queue covers each area."""
        return list(self._tasks)

    async def fetch(self, ctx: RunContext, request: DetailTask) -> list[RawItem]:
        """Send the detail request of one listing (module run rules 2 to 4). Return no raw item.

        finish() writes the raw record and the data of each received detail.
        """
        task = request
        if self.stats.stop_reason is not None:
            return []
        client = RealtyApiRedfinClient(ctx.http, self._key())
        try:
            record = await client.detail(task.ref)
        except budget.BudgetExceeded as exc:
            self._stop(ctx, f"budget_{exc.limit}")
            return []
        except SendRefused as exc:
            self._stop(ctx, f"refused_{type(exc).__name__}")
            return []
        except RunStopped:
            # The gate stops the run on the fifth HTTP 400 or 404. This listing gave one of them.
            self._error(task, "bad_request")
            self._stop(ctx, "bad_request_limit")
            return []
        except budget.RunCreditLimitExceeded:
            self._stop(ctx, "run_credit_limit")
            return []
        except RealtyApiHttpError as exc:
            if exc.category == "bad_request":
                self._error(task, f"http_{exc.status_code}")
                return []
            self._stop(ctx, f"http_{exc.category}")
            return []
        except (DetailSchemaError, RealtyApiResponseError):
            self._error(task, "schema")
            try:
                note = getattr(ctx.http, "note_failure", None)
                if note is not None:
                    await note("detail_schema", {"listing_id": task.listing_id})
            except SendRefused as exc:
                self._stop(ctx, f"refused_{type(exc).__name__}")
            return []
        except Exception as exc:
            if not is_network_error(exc):
                raise
            self._stop(ctx, f"network_{type(exc).__name__}")
            return []
        if "detail_property_id_differs" in record.warnings:
            self._error(task, "property_id_differs")
            return []
        self.stats.received += 1
        self._fetched.append((task, record, datetime.now(UTC)))
        return []

    def normalize(self, raw: RawItem) -> Sequence[Candidate]:
        """Return the detail values of one stored detail response. The function is pure.

        Raise SkipRecord for a response of a listing that this run did not plan. Raise RejectRecord for a
        response that fails the schema check.
        """
        pid = property_id_of(raw.external_id)
        task = self._by_pid.get(pid) if pid is not None else None
        if task is None:
            raise SkipRecord("detail_not_planned")
        if not isinstance(raw.payload, Mapping):
            raise RejectRecord("details: the payload is not a JSON object.")
        try:
            details = parse_detail({"details": raw.payload})
        except RedfinSchemaError as exc:
            raise RejectRecord(str(exc)) from None
        return [Candidate("listing", {"listing_id": task.listing_id, "detail": detail_data(details)})]

    async def finish(self, conn: AsyncConnection, ctx: RunContext) -> None:
        """Write each received detail, mark the errors, and queue new listings (module run rule 5)."""
        actor = f"connector:{DETAIL_SOURCE_SLUG}"
        for task, record, fetched_at in self._fetched:
            item = RawItem(external_id=task.external_id, payload=dict(record.payload))
            ctx.counters.records_seen += 1
            stored = await store_raw(conn, source_id=ctx.source_id, run_id=ctx.run_id, item=item)
            if stored.created or stored.changed:
                ctx.counters.records_changed += 1
            try:
                candidate = self.normalize(item)[0]
            except RejectRecord as exc:
                ctx.counters.rejects += 1
                self.stats.errors["schema"] += 1
                await set_parse_result(conn, stored.id, status="reject", error=exc.reason[:500])
                await self._set_state(conn, task.listing_id, STATE_ERROR)
                continue
            data: DetailData = candidate.data["detail"]
            if WARN_LISTING_ID_DIFFERS in record.warnings:
                self.stats.warnings[WARN_LISTING_ID_DIFFERS] += 1
            result = await apply_detail(
                conn,
                listing_id=task.listing_id,
                data=data,
                raw_id=stored.id,
                source_id=ctx.source_id,
                run_id=ctx.run_id,
                fetched_at=fetched_at,
                actor=actor,
            )
            if result is None:
                await set_parse_result(conn, stored.id, status="skipped", error="listing_missing")
                continue
            self.stats.written += 1
            self.stats.events += result.events
            for warning in result.warnings:
                self.stats.warnings[warning.split(":", 1)[0]] += 1
            ctx.counters.rows_created += int(result.created)
            ctx.counters.rows_updated += int(not result.created)
        for task, _reason in self._errors:
            await self._set_state(conn, task.listing_id, STATE_ERROR)
        self.queue = await queue_details(conn)
        log.info(
            "Run %s: %s details planned, %s received, %s written, %s history events, errors %s, stop %s.",
            ctx.run_id,
            self.stats.planned,
            self.stats.received,
            self.stats.written,
            self.stats.events,
            dict(self.stats.errors),
            self.stats.stop_reason,
        )

    # -- helpers

    async def _set_state(self, conn: AsyncConnection, listing_id: int, state: str) -> None:
        await conn.execute(
            "UPDATE core.listing SET detail_state = %s WHERE id = %s AND detail_state = 'queued'",
            (state, listing_id),
        )

    def _stop(self, ctx: RunContext, reason: str) -> None:
        self.stats.stop_reason = reason
        log.warning(
            "Run %s: the detail queue stops (%s). The run keeps the received details. "
            "The other listings stay queued.",
            ctx.run_id,
            reason,
        )

    def _error(self, task: DetailTask, reason: str) -> None:
        self._errors.append((task, reason))
        self.stats.errors[reason] += 1

    def _key(self) -> ApiKey:
        if self._api_key is None:
            self._api_key = ApiKey.from_env()
        return self._api_key
