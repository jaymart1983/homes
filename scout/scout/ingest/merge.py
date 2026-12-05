"""Listing sink: resolve, merge and history (work package L6).

Sources: proposal-data-first.md section 3.6 (steps 3 to 6), subsystem-listings.md sections 4.3, 4.4,
4.6 and 4.7. The framework (scout.ingest.runner) gives each listing candidate to this sink inside the
data transaction of the run.

Resolve (proposal section 3.6, step 3):
1. The external id of the candidate (core.listing_external_id, for example scheme redfin).
2. Else the same address_key and a distance of 30 m or less, on a listing with no id of the same
   scheme. A listing with another id of the scheme is another property of the portal.
   If the candidate point is approximate (location_approximate), the match uses only the address_key,
   and only a key with a ZIP. The approximate point can be far from the home.
3. Else a new listing.

Merge (step 4), for each column group of the candidate:
1. Skip the group if a column of the group is in locked_fields.
2. Skip the group if field_source names a source with a better trust_rank (a lower number).
3. A null value does not replace a stored value. Only list_price, status_detail and open_house_at
   follow the source to null. A null price means that the source hides the price now.
4. A row with no street line does not replace a stored street address.
5. in_band follows the price that the row keeps.
6. An approximate point (location_approximate) does not replace a stored point. The group geom,
   city_area_id and zip_area_id keeps its stored values. Only a new listing uses an approximate point.
7. A reprocess run does not replace a value that is newer than its raw record. The sink reads the
   ops.audit_log rows of the listing with a time after raw.record.last_seen_at. A group with such a
   column keeps its stored values. Example: the reconcile set off_market after the last sighting.
   The stored search row still says active. The reprocess run keeps off_market and writes no event.
   A write of a pull run has the time of its raw record, so it does not stop the group.

History (step 5) writes core.listing_event rows only for these changes (subsystem-listings.md 4.6, rule 5):
- listed: a new listing.
- relisted: a new listingId for a known external id, or a return after off_market or sold.
  A return writes no status_change event.
- price_change: list_price changed to a known value.
- status_change: status changed.
- open_house: a new open-house start time.
Each changed column writes one ops.audit_log row with the old and the new value. A new listing writes
one "insert" row. A sighting with no change writes no event and no audit row.

Hidden rows (step 6): the sink never clears hidden_at. A sighting of a hidden row updates only
last_seen_at, last_run_id, miss_count and the external id. It changes no data, no photo and writes no event.

Each sighting resets miss_count to 0 (subsystem-listings.md section 4.3). A reprocess run is not a
sighting of the source. It uses the time and the run of the raw record and never moves last_seen_at back.

No log line and no error of this module holds a listing value.
"""

from __future__ import annotations

import logging
import math
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from scout.ingest import photos as photo_rows
from scout.ingest.connector import Candidate
from scout.ingest.sinks import SinkResult, register_sink

if TYPE_CHECKING:
    from psycopg import AsyncConnection

    from scout.ingest.context import RunContext

log = logging.getLogger(__name__)

ENTITY_TYPE = "listing"
TABLE = "core.listing"
AUDIT_CHANNEL = "connector"
#: Maximum distance in metres for the address match (proposal-data-first.md section 3.6, design value).
ADDRESS_MATCH_M = 30.0
#: The connector gives this key prefix for a row with no street line. Such a key never matches.
NO_STREET_KEY_PREFIX = "no-street|"
#: Two points closer than this (degrees) are the same point.
GEOM_EPSILON = 1e-9

OFF_MARKET_STATUSES = frozenset({"off_market", "sold"})

#: Column groups. A group is written as a whole, or not at all. The first column names the group.
#: A lock or a field source on any column of a group stops the group.
COLUMN_GROUPS: tuple[tuple[str, ...], ...] = (
    ("address_line", "unit", "address_key"),
    ("geom", "city_area_id", "zip_area_id"),
    ("city",),
    ("state",),
    ("postal_code",),
    ("county",),
    ("status",),
    ("status_detail",),
    ("list_price",),
    ("list_date",),
    ("beds",),
    ("baths",),
    ("sqft",),
    ("lot_sqft",),
    ("year_built",),
    ("property_type",),
    ("hoa_fee_monthly",),
    ("mls_number",),
    ("listing_agent",),
    ("listing_office",),
    ("open_house_at",),
    ("photo_count",),
    ("listing_kind", "is_builder_plan"),
)
MERGE_COLUMNS: tuple[str, ...] = tuple(col for group in COLUMN_GROUPS for col in group)

#: Single columns that follow the source to null (merge rule 3).
CLEARS_ON_NULL = frozenset({"list_price", "status_detail", "open_house_at"})

_SELECT_LISTING = sql.SQL(
    """
    SELECT id, address_line, unit, address_key,
           ST_X(geom::geometry) AS lon, ST_Y(geom::geometry) AS lat, city_area_id, zip_area_id,
           city, state, postal_code, county, status, status_detail, list_price, list_date, off_market_date,
           beds, baths, sqft, lot_sqft, year_built, property_type, hoa_fee_monthly, mls_number,
           listing_agent, listing_office, open_house_at, photo_count, listing_kind, is_builder_plan, in_band,
           field_source, locked_fields, hidden_at, last_seen_at
      FROM core.listing
     WHERE id = %s
       FOR UPDATE
    """
)


class ListingCandidateError(ValueError):
    """A listing candidate misses a key that the sink needs. The connector has a defect."""


# ------------------------------------------------------------------------------------------ pure rules


@dataclass(frozen=True)
class SourceInfo:
    """One core.source row."""

    id: int
    slug: str
    trust_rank: int


def _point(data: Mapping[str, Any]) -> tuple[float, float]:
    return (float(data["lon"]), float(data["lat"]))


def candidate_value(data: Mapping[str, Any], column: str) -> Any:
    """Return the value of a merge column from the candidate data. geom is a (lon, lat) pair."""
    if column == "geom":
        return _point(data)
    return data.get(column)


def stored_value(row: Mapping[str, Any], column: str) -> Any:
    """Return the value of a merge column from a stored row. geom is a (lon, lat) pair."""
    if column == "geom":
        return (float(row["lon"]), float(row["lat"]))
    return row.get(column)


def same_value(column: str, old: Any, new: Any) -> bool:
    """Return True if the stored value and the candidate value are equal for the column."""
    if column == "geom":
        return all(
            math.isclose(a, b, rel_tol=0.0, abs_tol=GEOM_EPSILON) for a, b in zip(old, new, strict=True)
        )
    if old is None or new is None:
        return old is None and new is None
    if isinstance(old, Decimal) or isinstance(new, Decimal):
        return Decimal(str(old)) == Decimal(str(new))
    return bool(old == new)


def group_blocked(
    group: Sequence[str],
    *,
    locked: Sequence[str],
    field_source: Mapping[str, Any],
    ranks: Mapping[int, int],
    my_rank: int,
) -> bool:
    """Return True if a lock or a better source protects a column of the group (merge rules 1 and 2)."""
    for column in group:
        if column in locked:
            return True
        owner = field_source.get(column)
        if owner is None:
            continue
        try:
            owner_rank = ranks.get(int(owner))
        except (TypeError, ValueError):
            continue
        if owner_rank is not None and owner_rank < my_rank:
            return True
    return False


def location_approximate(data: Mapping[str, Any]) -> bool:
    """Return True if the connector marks the candidate point as approximate."""
    return data.get("location_approximate") is True


def address_match_plan(data: Mapping[str, Any]) -> str | None:
    """Return how to match a candidate with no known id to a stored listing (resolve step 2).

    - "near": the same address_key and a distance of ADDRESS_MATCH_M or less.
    - "key": the same address_key at any distance. Use it only for an approximate point.
    - None: no address match.
    """
    key = str(data.get("address_key") or "")
    if not key or key.startswith(NO_STREET_KEY_PREFIX):
        return None
    if not location_approximate(data):
        return "near"
    # The key is "street|unit|zip". A key with no ZIP is too wide without a distance limit.
    if not key.rsplit("|", 1)[-1]:
        return None
    return "key"


def plan_merge(
    stored: Mapping[str, Any],
    data: Mapping[str, Any],
    *,
    ranks: Mapping[int, int],
    my_rank: int,
    newer_writes: Collection[str] = (),
) -> dict[str, tuple[Any, Any]]:
    """Return the columns to write as {column: (old value, new value)}. Apply merge rules 1 to 4, 6 and 7.

    The result holds only columns whose value changes. in_band is not in the result (see final_in_band).
    newer_writes holds the columns with a write that is newer than the raw record (rule 7).
    Only a reprocess run gives it.
    """
    locked = tuple(stored.get("locked_fields") or ())
    field_source = stored.get("field_source") or {}
    changes: dict[str, tuple[Any, Any]] = {}
    for group in COLUMN_GROUPS:
        head = group[0]
        if group_blocked(group, locked=locked, field_source=field_source, ranks=ranks, my_rank=my_rank):
            continue
        if any(column in newer_writes for column in group):
            continue  # Rule 7: the stored value is newer than the raw record.
        if head == "address_line":
            new_key = str(data.get("address_key") or "")
            old_key = str(stored.get("address_key") or "")
            if (
                new_key.startswith(NO_STREET_KEY_PREFIX)
                and old_key
                and not old_key.startswith(NO_STREET_KEY_PREFIX)
            ):
                continue  # Rule 4: a hidden street line does not replace a stored street address.
        if (
            head == "geom"
            and location_approximate(data)
            and stored.get("lon") is not None
            and stored.get("lat") is not None
        ):
            continue  # Rule 6: an approximate point does not replace a stored point.
        if len(group) == 1:
            new = candidate_value(data, head)
            if new is None and head not in CLEARS_ON_NULL:
                continue  # Rule 3.
        for column in group:
            old = stored_value(stored, column)
            new = candidate_value(data, column)
            if not same_value(column, old, new):
                changes[column] = (old, new)
    return changes


def final_in_band(stored: Mapping[str, Any], data: Mapping[str, Any], changes: Mapping[str, Any]) -> bool:
    """Return in_band for the price that the row keeps (merge rule 5)."""
    if "list_price" in changes or same_value("list_price", stored.get("list_price"), data.get("list_price")):
        return bool(data.get("in_band", True))
    return bool(stored.get("in_band", True))


@dataclass(frozen=True)
class EventPlan:
    """One core.listing_event row to write."""

    kind: str
    price: int | None
    status: str | None
    detail: Mapping[str, Any] | None = None


def plan_events(
    stored: Mapping[str, Any],
    changes: Mapping[str, tuple[Any, Any]],
    *,
    old_ref: str | None,
    new_ref: str | None,
    final_price: int | None,
    final_status: str,
) -> list[EventPlan]:
    """Return the history events of one sighting of a stored listing (subsystem-listings.md 4.6, rule 5)."""
    events: list[EventPlan] = []
    old_status = stored.get("status")
    status_change = changes.get("status")
    is_return = (
        status_change is not None
        and old_status in OFF_MARKET_STATUSES
        and status_change[1] not in OFF_MARKET_STATUSES
    )
    new_ref_seen = bool(old_ref) and bool(new_ref) and old_ref != new_ref
    if is_return or new_ref_seen:
        detail: dict[str, Any] = {}
        if is_return:
            detail["previous_status"] = old_status
        if new_ref_seen:
            detail["new_listing_ref"] = True
        events.append(EventPlan("relisted", final_price, final_status, detail))
    if status_change is not None and not is_return:
        events.append(
            EventPlan("status_change", final_price, final_status, {"previous_status": status_change[0]})
        )
    price_change = changes.get("list_price")
    if price_change is not None and price_change[1] is not None:
        events.append(
            EventPlan("price_change", price_change[1], final_status, {"previous_price": price_change[0]})
        )
    return events


def json_value(value: Any) -> Any:
    """Return a JSON form of a column value for ops.audit_log and the event detail."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, tuple) and len(value) == 2 and all(isinstance(v, float) for v in value):
        return {"lon": value[0], "lat": value[1]}
    return value


# ------------------------------------------------------------------------------------------ sink


@dataclass
class _RunState:
    run_id: int
    sources: dict[int, SourceInfo]
    now: datetime


class ListingSink:
    """The sink of the entity type "listing" (proposal-data-first.md section 3.6, steps 3 to 6)."""

    def __init__(self) -> None:
        self._state: _RunState | None = None
        #: Counts of the last run: created, updated, sighted, hidden, relisted, rejected photo URLs
        #: and listings with a rejected photo URL.
        self.stats: Counter[str] = Counter()

    async def _run_state(self, conn: AsyncConnection, ctx: RunContext) -> _RunState:
        if self._state is not None and self._state.run_id == ctx.run_id:
            return self._state
        cur = await conn.execute("SELECT id, slug, trust_rank FROM core.source")
        sources = {int(r[0]): SourceInfo(int(r[0]), str(r[1]), int(r[2])) for r in await cur.fetchall()}
        cur = await conn.execute("SELECT now()")
        row = await cur.fetchone()
        assert row is not None
        self._state = _RunState(ctx.run_id, sources, row[0])
        self.stats = Counter()
        return self._state

    async def apply(
        self, conn: AsyncConnection, ctx: RunContext, candidate: Candidate, raw_id: int
    ) -> SinkResult:
        """Resolve, merge and write the history of one listing candidate."""
        data = candidate.data
        for key in ("id_scheme", "scheme_external_id", "address_key", "lon", "lat", "status"):
            if data.get(key) in (None, ""):
                raise ListingCandidateError(f"The listing candidate has no value for {key!r}.")
        state = await self._run_state(conn, ctx)
        source = state.sources.get(ctx.source_id)
        if source is None:
            raise LookupError(f"The source {ctx.source_id} does not exist in core.source.")
        actor = f"connector:{source.slug}"
        seen_at, seen_run, sighting = await self._sighting(conn, ctx, raw_id, state)

        scheme = str(data["id_scheme"])
        ext_id = str(data["scheme_external_id"])
        cur = await conn.execute(
            """
            SELECT listing_id, listing_ref, portal_path FROM core.listing_external_id
             WHERE scheme = %s AND external_id = %s
               FOR UPDATE
            """,
            (scheme, ext_id),
        )
        ext = await cur.fetchone()
        listing_id: int | None = int(ext[0]) if ext else None
        if listing_id is None:
            listing_id = await self._address_match(conn, data, scheme)
        if listing_id is None:
            new_id = await self._create(conn, ctx, data, raw_id, source, actor, seen_at, seen_run)
            self.stats["created"] += 1
            return SinkResult(new_id, created=True)

        async with conn.cursor(row_factory=dict_row) as dcur:
            await dcur.execute(_SELECT_LISTING, (listing_id,))
            stored = await dcur.fetchone()
        if stored is None:
            raise LookupError(f"The listing {listing_id} of an external id does not exist.")

        await self._write_external_id(conn, data, scheme, ext_id, listing_id, ext)
        await self._mark_sighting(conn, listing_id, stored, seen_at, seen_run, sighting=sighting)
        self.stats["sighted"] += 1
        if stored["hidden_at"] is not None:
            self.stats["hidden"] += 1
            return SinkResult(listing_id)

        ranks = {s.id: s.trust_rank for s in state.sources.values()}
        newer_writes: frozenset[str] = frozenset()
        if not sighting:
            newer_writes = await self._newer_writes(conn, listing_id, seen_at)
        changes = plan_merge(stored, data, ranks=ranks, my_rank=source.trust_rank, newer_writes=newer_writes)
        in_band = final_in_band(stored, data, changes)
        if in_band != bool(stored["in_band"]):
            changes["in_band"] = (bool(stored["in_band"]), in_band)
        status_change = changes.get("status")
        if (
            status_change is not None
            and status_change[0] in OFF_MARKET_STATUSES
            and status_change[1] not in OFF_MARKET_STATUSES
            and stored["off_market_date"] is not None
            and "off_market_date" not in (stored.get("locked_fields") or ())
        ):
            changes["off_market_date"] = (stored["off_market_date"], None)

        if changes:
            await self._update(conn, listing_id, changes, source.id, actor)
            await self._audit(conn, ctx, listing_id, changes, actor)

        final_price = changes["list_price"][1] if "list_price" in changes else stored["list_price"]
        final_status = changes["status"][1] if "status" in changes else stored["status"]
        events = plan_events(
            stored,
            changes,
            old_ref=ext[1] if ext else None,
            new_ref=data.get("listing_ref"),
            final_price=final_price,
            final_status=final_status,
        )
        for event in events:
            await self._event(conn, ctx, listing_id, event, seen_at, raw_id, source.id)
            if event.kind == "relisted":
                self.stats["relisted"] += 1
        opened = await self._open_house_events(conn, ctx, listing_id, data, raw_id, source.id, final_status)
        photos = await self._photos(conn, listing_id, data, source.id, seen_run, actor, seen_at)

        updated = bool(changes) or bool(events) or opened > 0 or photos.any_change
        if updated:
            self.stats["updated"] += 1
        return SinkResult(listing_id, updated=updated)

    # -- resolve

    async def _address_match(self, conn: AsyncConnection, data: Mapping[str, Any], scheme: str) -> int | None:
        plan = address_match_plan(data)
        if plan is None:
            return None
        key = str(data["address_key"])
        lon, lat = _point(data)
        # An approximate point matches on the key alone. The order by distance still picks one row.
        cur = await conn.execute(
            """
            SELECT l.id FROM core.listing l
             WHERE l.address_key = %(key)s
               AND (%(any_distance)s
                    OR ST_DWithin(l.geom, ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography, %(m)s))
               AND NOT EXISTS (SELECT 1 FROM core.listing_external_id x
                                WHERE x.listing_id = l.id AND x.scheme = %(scheme)s)
             ORDER BY ST_Distance(l.geom, ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography), l.id
             LIMIT 1
               FOR UPDATE OF l
            """,
            {
                "key": key,
                "any_distance": plan == "key",
                "lon": lon,
                "lat": lat,
                "m": ADDRESS_MATCH_M,
                "scheme": scheme,
            },
        )
        row = await cur.fetchone()
        return None if row is None else int(row[0])

    # -- sighting

    async def _sighting(
        self, conn: AsyncConnection, ctx: RunContext, raw_id: int, state: _RunState
    ) -> tuple[datetime, int | None, bool]:
        """Return (time, run, is a source sighting).

        A reprocess run uses the time and the run of the raw record.
        """
        if ctx.run_kind != "reprocess":
            return state.now, ctx.run_id, True
        cur = await conn.execute("SELECT last_seen_at, last_run_id FROM raw.record WHERE id = %s", (raw_id,))
        row = await cur.fetchone()
        if row is None:
            return state.now, None, False
        return row[0], row[1], False

    async def _newer_writes(
        self, conn: AsyncConnection, listing_id: int, raw_seen_at: datetime
    ) -> frozenset[str]:
        """Return the listing columns with a write after the last sighting of the raw record (merge rule 7).

        Each writer of core.listing adds one ops.audit_log row for each changed column.
        A write of a pull run has the time of its data transaction.
        The raw record of that run has the same time.
        """
        cur = await conn.execute(
            """
            SELECT DISTINCT field FROM ops.audit_log
             WHERE table_name = %s AND row_id = %s AND at > %s AND field IS NOT NULL
            """,
            (TABLE, str(listing_id), raw_seen_at),
        )
        return frozenset(str(r[0]) for r in await cur.fetchall())

    async def _mark_sighting(
        self,
        conn: AsyncConnection,
        listing_id: int,
        stored: Mapping[str, Any],
        seen_at: datetime,
        seen_run: int | None,
        *,
        sighting: bool,
    ) -> None:
        if sighting:
            await conn.execute(
                "UPDATE core.listing SET last_seen_at = %s, last_run_id = %s, miss_count = 0 WHERE id = %s",
                (seen_at, seen_run, listing_id),
            )
            return
        if stored["last_seen_at"] is None or seen_at > stored["last_seen_at"]:
            # A reprocess run: the raw record is newer than the last sighting of the row.
            await conn.execute(
                """
                UPDATE core.listing
                   SET last_seen_at = %s, last_run_id = coalesce(%s, last_run_id), miss_count = 0
                 WHERE id = %s
                """,
                (seen_at, seen_run, listing_id),
            )

    # -- writes

    async def _create(
        self,
        conn: AsyncConnection,
        ctx: RunContext,
        data: Mapping[str, Any],
        raw_id: int,
        source: SourceInfo,
        actor: str,
        seen_at: datetime,
        seen_run: int | None,
    ) -> int:
        field_source = {col: source.id for col in MERGE_COLUMNS if candidate_value(data, col) is not None}
        values = {col: data.get(col) for col in MERGE_COLUMNS if col != "geom"}
        lon, lat = _point(data)
        cur = await conn.execute(
            """
            INSERT INTO core.listing (
              address_line, unit, address_key, geom, city_area_id, zip_area_id, city, state, postal_code,
              county, status, status_detail, list_price, list_date, beds, baths, sqft, lot_sqft, year_built,
              property_type, hoa_fee_monthly, mls_number, listing_agent, listing_office, open_house_at,
              photo_count, listing_kind, is_builder_plan, in_band,
              source_id, first_seen_at, last_seen_at, last_run_id, created_by, updated_by, field_source)
            VALUES (
              %(address_line)s, %(unit)s, %(address_key)s,
              ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography, %(city_area_id)s, %(zip_area_id)s,
              %(city)s, %(state)s, %(postal_code)s, %(county)s, %(status)s, %(status_detail)s, %(list_price)s,
              %(list_date)s, %(beds)s, %(baths)s, %(sqft)s, %(lot_sqft)s, %(year_built)s, %(property_type)s,
              %(hoa_fee_monthly)s, %(mls_number)s, %(listing_agent)s, %(listing_office)s, %(open_house_at)s,
              coalesce(%(photo_count)s, 0), %(listing_kind)s, coalesce(%(is_builder_plan)s, false),
              %(in_band)s, %(source_id)s, %(seen_at)s, %(seen_at)s, %(run_id)s, %(actor)s, %(actor)s,
              %(field_source)s)
            RETURNING id
            """,
            {
                **values,
                "lon": lon,
                "lat": lat,
                "in_band": bool(data.get("in_band", True)),
                "source_id": source.id,
                "seen_at": seen_at,
                "run_id": seen_run,
                "actor": actor,
                "field_source": Jsonb(field_source),
            },
        )
        row = await cur.fetchone()
        assert row is not None
        listing_id = int(row[0])
        await conn.execute(
            """
            INSERT INTO core.listing_external_id (scheme, external_id, listing_id, listing_ref, portal_path)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (
                str(data["id_scheme"]),
                str(data["scheme_external_id"]),
                listing_id,
                data.get("listing_ref"),
                data.get("portal_path"),
            ),
        )
        await self._audit_row(conn, ctx, listing_id, actor, action="insert")
        listed = EventPlan("listed", data.get("list_price"), str(data["status"]))
        await self._event(conn, ctx, listing_id, listed, seen_at, raw_id, source.id)
        await self._open_house_events(conn, ctx, listing_id, data, raw_id, source.id, str(data["status"]))
        await self._photos(conn, listing_id, data, source.id, seen_run, actor, seen_at)
        return listing_id

    async def _write_external_id(
        self,
        conn: AsyncConnection,
        data: Mapping[str, Any],
        scheme: str,
        ext_id: str,
        listing_id: int,
        ext: Sequence[Any] | None,
    ) -> None:
        ref = data.get("listing_ref")
        path = data.get("portal_path")
        if ext is None:
            await conn.execute(
                """
                INSERT INTO core.listing_external_id
                       (scheme, external_id, listing_id, listing_ref, portal_path)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (scheme, ext_id, listing_id, ref, path),
            )
            return
        new_ref = ref if ref else ext[1]
        new_path = path if path else ext[2]
        if (new_ref, new_path) != (ext[1], ext[2]):
            await conn.execute(
                """
                UPDATE core.listing_external_id SET listing_ref = %s, portal_path = %s
                 WHERE scheme = %s AND external_id = %s
                """,
                (new_ref, new_path, scheme, ext_id),
            )

    async def _update(
        self,
        conn: AsyncConnection,
        listing_id: int,
        changes: Mapping[str, tuple[Any, Any]],
        source_id: int,
        actor: str,
    ) -> None:
        sets: list[sql.Composable] = []
        params: list[Any] = []
        for column, (_, new) in changes.items():
            if column == "geom":
                sets.append(sql.SQL("geom = ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography"))
                params.extend(new)
            else:
                sets.append(sql.SQL("{} = %s").format(sql.Identifier(column)))
                params.append(new)
        written = {col: source_id for col in changes if col in MERGE_COLUMNS}
        sets.append(sql.SQL("field_source = field_source || %s"))
        params.append(Jsonb(written))
        sets.append(sql.SQL("updated_at = now(), updated_by = %s"))
        params.append(actor)
        query = sql.SQL("UPDATE core.listing SET {} WHERE id = %s").format(sql.SQL(", ").join(sets))
        await conn.execute(query, (*params, listing_id))

    async def _audit(
        self,
        conn: AsyncConnection,
        ctx: RunContext,
        listing_id: int,
        changes: Mapping[str, tuple[Any, Any]],
        actor: str,
    ) -> None:
        rows = [
            (
                actor,
                AUDIT_CHANNEL,
                ctx.connector_key,
                TABLE,
                str(listing_id),
                "update",
                column,
                Jsonb(json_value(old)),
                Jsonb(json_value(new)),
            )
            for column, (old, new) in changes.items()
        ]
        async with conn.cursor() as cur:
            await cur.executemany(
                """
                INSERT INTO ops.audit_log (actor, channel, route, table_name, row_id, action, field,
                                           old_value, new_value)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                rows,
            )

    async def _audit_row(
        self, conn: AsyncConnection, ctx: RunContext, listing_id: int, actor: str, *, action: str
    ) -> None:
        await conn.execute(
            """
            INSERT INTO ops.audit_log (actor, channel, route, table_name, row_id, action)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (actor, AUDIT_CHANNEL, ctx.connector_key, TABLE, str(listing_id), action),
        )

    async def _event(
        self,
        conn: AsyncConnection,
        ctx: RunContext,
        listing_id: int,
        event: EventPlan,
        at: datetime,
        raw_id: int,
        source_id: int,
    ) -> None:
        detail = None
        if event.detail:
            detail = Jsonb({k: json_value(v) for k, v in event.detail.items()})
        await conn.execute(
            """
            INSERT INTO core.listing_event (listing_id, at, kind, price, status, detail, source_id, run_id,
                                            raw_record_id)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (listing_id, at, event.kind, event.price, event.status, detail, source_id, ctx.run_id, raw_id),
        )

    async def _open_house_events(
        self,
        conn: AsyncConnection,
        ctx: RunContext,
        listing_id: int,
        data: Mapping[str, Any],
        raw_id: int,
        source_id: int,
        status: str | None,
    ) -> int:
        """Write one open_house event for each open-house start that the listing has no event for."""
        times: dict[datetime, datetime | None] = {}
        for pair in data.get("open_houses") or ():
            start, end = pair
            if isinstance(start, datetime) and start not in times:
                times[start] = end if isinstance(end, datetime) else None
        if not times:
            return 0
        cur = await conn.execute(
            """
            SELECT at FROM core.listing_event
             WHERE listing_id = %s AND kind = 'open_house' AND at = ANY(%s)
            """,
            (listing_id, list(times)),
        )
        known = {r[0] for r in await cur.fetchall()}
        written = 0
        for start, end in sorted(times.items()):
            if start in known:
                continue
            detail = {"end": end} if end is not None else None
            event = EventPlan("open_house", None, status, detail)
            await self._event(conn, ctx, listing_id, event, start, raw_id, source_id)
            written += 1
        return written

    async def _photos(
        self,
        conn: AsyncConnection,
        listing_id: int,
        data: Mapping[str, Any],
        source_id: int,
        run_id: int | None,
        actor: str,
        seen_at: datetime,
    ) -> photo_rows.PhotoResult:
        result = await photo_rows.upsert_photos(
            conn,
            listing_id=listing_id,
            pairs=tuple(data.get("photos") or ()),
            source_id=source_id,
            run_id=run_id,
            actor=actor,
            seen_at=seen_at,
            complete=True,
        )
        if result.rejected_urls:
            self.stats["rejected_photo_urls"] += result.rejected_urls
            self.stats["rejected_photo_listings"] += 1
        return result

    def run_stats(self, run_id: int) -> Counter[str]:
        """Return the counts of the run. Return an empty counter if the sink saw no candidate of the run."""
        if self._state is not None and self._state.run_id == run_id:
            return self.stats
        return Counter()


#: The one listing sink. Importing this module registers it.
LISTING_SINK = ListingSink()
register_sink(ENTITY_TYPE, LISTING_SINK)
