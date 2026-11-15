"""Reconcile of a listing pull run (work package L7).

Sources: subsystem-listings.md section 6.5 (rules 1 to 7), section 5.1 (rule 2), section 4.6 (rule 5) and
section 11 (row L7). PLAN.md section 13.3, row L7: an out-of-band listing seen in the search counts no miss.

The connector calls reconcile_run() from Connector.finish(). The framework calls finish() after the last
item of a pull run, inside the data transaction of the run. An error thus stops the run, and the run keeps
no partial data. A reprocess run sends no request and does not reconcile.

Rules for each collection area of the run (design section 6.5):

1. The area is complete only if each enabled search part of the area was read (part_missing),
   no part was full (part_full) and the schema check passed. A schema failure stops the run before this step.
2. Compare the row count of each part with jobs.search_part.last_rows, and the unique row count of the
   area with the last complete run of the area (jobs.run_area). A change of more than 30 percent makes the
   area incomplete (part_count_change, area_count_change) and sends an alert.
   The area check needs a baseline for each part. A part with no last_rows (new, or reset by the owner)
   gives the area no baseline for this run. An area with a missing part has no comparable count.
3. The unique row count of the area must equal the sum of the part counts minus the duplicates between
   tiles. The ids of a part are the ids of the valid rows and the ids of the rows that failed the schema
   check of the page (PartRead.reject_ids). Only a reject with no property id makes this difference
   (count_mismatch). A reject with a property id keeps the area complete (design 8.3, rule 5, permits
   up to 2 percent rejects). A warning alert (listings.row_rejects) gives the reject count.
4. Duplicate rows inside one part (for example between page 1 and page 2) make the area incomplete
   (repeated_rows). An area with zero unique rows is never complete (no_rows).
5. Only a complete area counts a miss. A miss is counted only for a listing of the same source and the
   same area: a listing with an id of the scheme of the connector (for example redfin) whose point is inside
   the area polygon, with a status other than off_market or sold.
6. A listing is seen when the listing sink saw it in this run (last_run_id), when a raw record of one of
   its ids was seen in this run, or when its id is a reject id of the run. A row that normalize() skipped
   (for example out_of_band or outside_area) or rejected is thus seen and counts no miss.
   Each sighting resets miss_count to 0 (design 4.3), also when the listing sink did not see the row.
   The reconcile does this reset for each run, before it counts a miss. Thus the miss limit counts
   only misses in sequence (design 6.5, rule 5).
7. At the miss limit (setting listing_miss_limit, 2 or 3, default 2), the status becomes off_market and one
   off_market event is written. The status does not change on a hidden row, on a row with a locked status,
   or on a status that a source with a better trust rank wrote. Such a row is "held". It changes when the
   lock or the hide goes away and the next complete run counts a miss.
8. A row that comes back writes a relisted event. The listing sink (scout.ingest.merge) does this.
9. sold comes only from the weekly Ada County sold search (design section 4.6, rule 8). This module never
   sets sold.

A complete area writes the part counts to jobs.search_part.last_rows. Each area of the run writes one
jobs.run_area row. jobs.run.complete_pull is true only if each area of the run is complete.

The owner can accept a real count change: the runbook scout/ops/runbooks/listing-reconcile.md
tells how to clear last_rows of the parts of an area.

No log line, no alert and no error of this module holds a listing value.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from psycopg.types.json import Jsonb

from scout.ingest import merge

if TYPE_CHECKING:
    from psycopg import AsyncConnection

    from scout.ingest.context import RunContext

log = logging.getLogger(__name__)

#: A change of more than this share of the last complete count makes an area incomplete (design 6.5, rule 2).
CHANGE_LIMIT_PERCENT = 30
CHANGE_LIMIT = CHANGE_LIMIT_PERCENT / 100

#: The setting of the miss limit (design 6.5, rule 5). The default is 2. The setting can change it to 3.
MISS_LIMIT_SETTING = "listing_miss_limit"
DEFAULT_MISS_LIMIT = 2
ALLOWED_MISS_LIMITS = frozenset({2, 3})

SMALLINT_MAX = 32_767
OFF_MARKET_STATUSES = ("off_market", "sold")
AUDIT_CHANNEL = "connector"
TABLE = "core.listing"
NOTIFY_LINK = "/jobs"
RUNBOOK = "scout/ops/runbooks/listing-reconcile.md"

# Reason codes of jobs.run_area.reasons. The migration 0140_l7_reconcile.sql has the same list.
REASON_PART_MISSING = "part_missing"
REASON_PART_FULL = "part_full"
REASON_REPEATED_ROWS = "repeated_rows"
REASON_COUNT_MISMATCH = "count_mismatch"
REASON_PART_COUNT_CHANGE = "part_count_change"
REASON_AREA_COUNT_CHANGE = "area_count_change"
REASON_NO_ROWS = "no_rows"
REASONS = (
    REASON_PART_MISSING,
    REASON_PART_FULL,
    REASON_REPEATED_ROWS,
    REASON_COUNT_MISMATCH,
    REASON_PART_COUNT_CHANGE,
    REASON_AREA_COUNT_CHANGE,
    REASON_NO_ROWS,
)

# Notification kinds (ops.notification.kind).
KIND_COUNT_CHANGE = "listings.count_change"
KIND_PART_FULL = "listings.part_full"
KIND_COUNT_MISMATCH = "listings.count_mismatch"
KIND_ROW_REJECTS = "listings.row_rejects"
KIND_PHOTO_URL_REJECTS = "listings.photo_url_rejects"


# ------------------------------------------------------------------------------------------ pure rules


@dataclass(frozen=True)
class PartRead:
    """The result of one search part in one run. It holds ids and counts, no listing value.

    source_rows is the count of rows that the source returned on all pages of the part, with the rows
    that failed the schema check. property_ids holds the ids of the rows in source order. An id can repeat.
    reject_ids holds the property ids of the rows that failed the schema check of the page.
    property_ids can also hold these ids. check_area() then counts each reject id one time only.
    A reject with no property id is in source_rows only.
    """

    part_id: int
    area_id: int
    source_rows: int
    property_ids: tuple[str, ...]
    full: bool = False
    pages: int = 1
    reject_ids: tuple[str, ...] = ()

    def row_ids(self) -> tuple[str, ...]:
        """Return the ids of each row with an id: property_ids, then each reject id not in property_ids."""
        if not self.reject_ids:
            return self.property_ids
        known = set(self.property_ids)
        return self.property_ids + tuple(rid for rid in self.reject_ids if rid not in known)


@dataclass(frozen=True)
class PartBaseline:
    """One enabled search part of an area with the row count of the last complete run."""

    part_id: int
    label: str | None
    last_rows: int | None


@dataclass(frozen=True)
class AreaCheck:
    """The result of the checks of one collection area (design 6.5, rules 1 to 4)."""

    area_id: int
    reasons: tuple[str, ...]
    parts_enabled: int
    parts_read: int
    parts_full: int
    source_rows: int
    unique_rows: int
    duplicate_rows: int
    repeated_rows: int
    previous_rows: int | None
    area_change: float | None
    changed_parts: tuple[int, ...]
    full_parts: tuple[int, ...]
    part_rows: Mapping[int, int]
    #: The count of rows with a property id that failed the schema check of the page.
    reject_rows: int = 0

    @property
    def complete(self) -> bool:
        return not self.reasons


def count_change(previous: int | None, current: int) -> float | None:
    """Return the change as a share of the previous count. Return None when no baseline exists.

    A previous count of 0 is no baseline: a share of 0 has no meaning.
    """
    if previous is None or previous <= 0:
        return None
    return abs(current - previous) / previous


def exceeds_limit(previous: int | None, current: int) -> bool:
    """Return True if the count changed by more than 30 percent. The test uses integers only."""
    if previous is None or previous <= 0:
        return False
    return abs(current - previous) * 100 > CHANGE_LIMIT_PERCENT * previous


def check_area(
    area_id: int,
    enabled: Sequence[PartBaseline],
    reads: Iterable[PartRead],
    *,
    previous_unique: int | None,
) -> AreaCheck:
    """Apply the rules 1 to 4 of design section 6.5 to one area. Return the result with the reasons."""
    mine = {r.part_id: r for r in reads if r.area_id == area_id}
    baselines = {p.part_id: p for p in enabled}
    reasons: list[str] = []

    if set(baselines) - set(mine):
        reasons.append(REASON_PART_MISSING)
    full_parts = tuple(sorted(pid for pid, r in mine.items() if r.full))
    if full_parts:
        reasons.append(REASON_PART_FULL)

    # The ids of the valid rows and of the rejects with a property id (rule 3).
    row_ids = {pid: r.row_ids() for pid, r in mine.items()}
    repeated = sum(len(ids) - len(set(ids)) for ids in row_ids.values())
    if repeated:
        reasons.append(REASON_REPEATED_ROWS)

    union: set[str] = set()
    per_part_unique = 0
    for ids in row_ids.values():
        part_ids = set(ids)
        per_part_unique += len(part_ids)
        union |= part_ids
    unique = len(union)
    between = per_part_unique - unique
    source_rows = sum(r.source_rows for r in mine.values())
    # Only a row with no property id makes this difference. A reject with an id is in the union.
    if unique != source_rows - between - repeated:
        reasons.append(REASON_COUNT_MISMATCH)
    reject_rows = len({rid for r in mine.values() for rid in r.reject_ids})

    changed = tuple(
        sorted(
            pid
            for pid, r in mine.items()
            if pid in baselines and exceeds_limit(baselines[pid].last_rows, r.source_rows)
        )
    )
    if changed:
        reasons.append(REASON_PART_COUNT_CHANGE)

    area_change: float | None = None
    # A missing part makes the area count partial. The area then has no comparable count.
    has_baseline = (
        bool(baselines)
        and REASON_PART_MISSING not in reasons
        and all(p.last_rows is not None for p in baselines.values())
    )
    if has_baseline:
        area_change = count_change(previous_unique, unique)
        if exceeds_limit(previous_unique, unique):
            reasons.append(REASON_AREA_COUNT_CHANGE)

    if unique == 0:
        reasons.append(REASON_NO_ROWS)

    return AreaCheck(
        area_id=area_id,
        reasons=tuple(reasons),
        parts_enabled=len(baselines),
        parts_read=len(mine),
        parts_full=len(full_parts),
        source_rows=source_rows,
        unique_rows=unique,
        duplicate_rows=between,
        repeated_rows=repeated,
        previous_rows=previous_unique,
        area_change=area_change,
        changed_parts=changed,
        full_parts=full_parts,
        part_rows={pid: r.source_rows for pid, r in sorted(mine.items())},
        reject_rows=reject_rows,
    )


def miss_limit(value: Any) -> int:
    """Return the miss limit from the setting value. A value other than 2 or 3 gives the default 2."""
    if value is None:
        return DEFAULT_MISS_LIMIT
    if isinstance(value, bool) or not isinstance(value, int | float):
        log.warning(
            "The setting %s is not a number. The reconcile uses %s.", MISS_LIMIT_SETTING, DEFAULT_MISS_LIMIT
        )
        return DEFAULT_MISS_LIMIT
    if value != int(value) or int(value) not in ALLOWED_MISS_LIMITS:
        log.warning(
            "The setting %s must be 2 or 3. The reconcile uses %s.", MISS_LIMIT_SETTING, DEFAULT_MISS_LIMIT
        )
        return DEFAULT_MISS_LIMIT
    return int(value)


def _json_value(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime | date):
        return value.isoformat()
    return value


# ------------------------------------------------------------------------------------------ results


@dataclass
class AreaOutcome:
    """The result of one area: the checks and the miss counts. It holds no listing value."""

    check: AreaCheck
    slug: str
    name: str
    misses: int = 0
    off_market: int = 0
    held: int = 0
    off_market_ids: list[int] = field(default_factory=list)


@dataclass
class ReconcileResult:
    """The result of the reconcile of one run."""

    run_id: int
    miss_limit: int
    areas: list[AreaOutcome] = field(default_factory=list)
    #: The count of listings with a miss_count reset to 0 by the reconcile (rule 6).
    reset: int = 0

    @property
    def complete(self) -> bool:
        return bool(self.areas) and all(a.check.complete for a in self.areas)

    def area(self, area_id: int) -> AreaOutcome:
        return next(a for a in self.areas if a.check.area_id == area_id)


# ------------------------------------------------------------------------------------------ database steps


async def read_miss_limit(conn: AsyncConnection) -> int:
    cur = await conn.execute("SELECT value FROM ops.setting WHERE key = %s", (MISS_LIMIT_SETTING,))
    row = await cur.fetchone()
    return miss_limit(None if row is None else row[0])


async def _baselines(conn: AsyncConnection, provider_key: str, area_id: int) -> list[PartBaseline]:
    cur = await conn.execute(
        """
        SELECT id, label, last_rows FROM jobs.search_part
         WHERE provider_key = %s AND area_id = %s AND enabled
         ORDER BY id
           FOR UPDATE
        """,
        (provider_key, area_id),
    )
    return [PartBaseline(int(r[0]), r[1], r[2]) for r in await cur.fetchall()]


async def _previous_unique(conn: AsyncConnection, source_id: int, area_id: int, run_id: int) -> int | None:
    cur = await conn.execute(
        """
        SELECT unique_rows FROM jobs.run_area
         WHERE source_id = %s AND area_id = %s AND complete AND run_id <> %s
         ORDER BY run_id DESC
         LIMIT 1
        """,
        (source_id, area_id, run_id),
    )
    row = await cur.fetchone()
    return None if row is None else int(row[0])


async def _reset_seen(
    conn: AsyncConnection, ctx: RunContext, *, id_scheme: str, raw_prefix: str, reject_ids: Sequence[str]
) -> int:
    """Set miss_count to 0 on each listing that the run saw but the listing sink did not see (rule 6).

    The listing sink resets miss_count only for a row that reaches it. A row that normalize() skipped or
    rejected, or a row that failed the schema check of the page, does not reach it. Design 4.3 resets
    miss_count on each sighting. Return the count of listings with a reset.
    """
    cur = await conn.execute(
        """
        UPDATE core.listing l
           SET miss_count = 0
         WHERE l.miss_count > 0
           AND l.status NOT IN ('off_market', 'sold')
           AND l.last_run_id IS DISTINCT FROM %(run)s
           AND EXISTS (SELECT 1
                         FROM core.listing_external_id x
                        WHERE x.listing_id = l.id AND x.scheme = %(scheme)s
                          AND (x.external_id = ANY(%(rejects)s::text[])
                               OR EXISTS (SELECT 1 FROM raw.record r
                                           WHERE r.source_id = %(source)s AND r.is_current
                                             AND r.external_id = %(prefix)s || x.external_id
                                             AND r.last_run_id = %(run)s)))
        """,
        {
            "run": ctx.run_id,
            "scheme": id_scheme,
            "source": ctx.source_id,
            "prefix": raw_prefix,
            "rejects": list(reject_ids),
        },
    )
    return max(cur.rowcount, 0)


async def _count_misses(
    conn: AsyncConnection,
    ctx: RunContext,
    area_id: int,
    *,
    id_scheme: str,
    raw_prefix: str,
    reject_ids: Sequence[str],
) -> list[tuple[int, int]]:
    """Add one miss to each listing of the area that the run did not see (rules 5 and 6).

    A listing with a reject id of the run (a row that failed the schema check of the page) gets no miss.
    Return (listing id, new miss count) for each listing with a miss.
    """
    cur = await conn.execute(
        """
        UPDATE core.listing l
           SET miss_count = least(l.miss_count + 1, %(max)s)
          FROM core.area a
         WHERE a.id = %(area)s
           AND ST_Intersects(a.geom, l.geom)
           AND l.status NOT IN ('off_market', 'sold')
           AND l.last_run_id IS DISTINCT FROM %(run)s
           AND EXISTS (SELECT 1 FROM core.listing_external_id x
                        WHERE x.listing_id = l.id AND x.scheme = %(scheme)s)
           AND NOT EXISTS (SELECT 1
                             FROM core.listing_external_id x
                             JOIN raw.record r ON r.source_id = %(source)s AND r.is_current
                                              AND r.external_id = %(prefix)s || x.external_id
                            WHERE x.listing_id = l.id AND x.scheme = %(scheme)s AND r.last_run_id = %(run)s)
           AND NOT EXISTS (SELECT 1 FROM core.listing_external_id x
                            WHERE x.listing_id = l.id AND x.scheme = %(scheme)s
                              AND x.external_id = ANY(%(rejects)s::text[]))
        RETURNING l.id, l.miss_count
        """,
        {
            "max": SMALLINT_MAX,
            "area": area_id,
            "run": ctx.run_id,
            "scheme": id_scheme,
            "source": ctx.source_id,
            "prefix": raw_prefix,
            "rejects": list(reject_ids),
        },
    )
    return [(int(r[0]), int(r[1])) for r in await cur.fetchall()]


async def _source_ranks(conn: AsyncConnection) -> tuple[dict[int, int], dict[int, str]]:
    cur = await conn.execute("SELECT id, trust_rank, slug FROM core.source")
    rows = await cur.fetchall()
    return {int(r[0]): int(r[1]) for r in rows}, {int(r[0]): str(r[2]) for r in rows}


def _better_owner(field_source: Mapping[str, Any], ranks: Mapping[int, int], my_rank: int) -> bool:
    owner = field_source.get("status")
    if owner is None:
        return False
    try:
        rank = ranks.get(int(owner))
    except (TypeError, ValueError):
        return False
    return rank is not None and rank < my_rank


async def _set_off_market(
    conn: AsyncConnection,
    ctx: RunContext,
    outcome: AreaOutcome,
    listing_ids: Collection[int],
    *,
    limit: int,
    id_scheme: str,
    raw_prefix: str,
) -> None:
    """Set off_market on each listing at the miss limit (rule 7). Write the audit rows and the event."""
    if not listing_ids:
        return
    ranks, slugs = await _source_ranks(conn)
    my_rank = ranks.get(ctx.source_id)
    if my_rank is None:
        raise LookupError(f"The source {ctx.source_id} does not exist in core.source.")
    actor = f"connector:{slugs[ctx.source_id]}"
    cur = await conn.execute(
        """
        SELECT l.id, l.status, l.status_detail, l.off_market_date, l.list_price, l.miss_count,
               l.hidden_at IS NOT NULL, l.locked_fields, l.field_source,
               (now() AT TIME ZONE a.tz)::date
          FROM core.listing l
          JOIN core.area a ON a.id = %s
         WHERE l.id = ANY(%s) AND l.miss_count >= %s AND l.status NOT IN ('off_market', 'sold')
         ORDER BY l.id
           FOR UPDATE OF l
        """,
        (outcome.check.area_id, sorted(listing_ids), limit),
    )
    rows = await cur.fetchall()
    for lid, status, detail, old_date, price, misses, hidden, locked, field_source, today in rows:
        locked = tuple(locked or ())
        if hidden or "status" in locked or _better_owner(field_source or {}, ranks, my_rank):
            outcome.held += 1
            continue
        changes: dict[str, tuple[Any, Any]] = {"status": (status, "off_market")}
        if detail is not None and "status_detail" not in locked:
            changes["status_detail"] = (detail, None)
        if old_date != today and "off_market_date" not in locked:
            changes["off_market_date"] = (old_date, today)
        await conn.execute(
            """
            UPDATE core.listing
               SET status = 'off_market',
                   status_detail = CASE WHEN %(clear_detail)s THEN NULL ELSE status_detail END,
                   off_market_date = CASE WHEN %(set_date)s THEN %(today)s ELSE off_market_date END,
                   field_source = field_source || %(fs)s,
                   updated_at = now(), updated_by = %(actor)s
             WHERE id = %(id)s
            """,
            {
                "clear_detail": "status_detail" in changes,
                "set_date": "off_market_date" in changes,
                "today": today,
                "fs": Jsonb({col: ctx.source_id for col in changes}),
                "actor": actor,
                "id": lid,
            },
        )
        async with conn.cursor() as acur:
            await acur.executemany(
                """
                INSERT INTO ops.audit_log (actor, channel, route, table_name, row_id, action, field,
                                           old_value, new_value)
                VALUES (%s, %s, %s, %s, %s, 'update', %s, %s, %s)
                """,
                [
                    (
                        actor,
                        AUDIT_CHANNEL,
                        ctx.connector_key,
                        TABLE,
                        str(lid),
                        col,
                        Jsonb(_json_value(old)),
                        Jsonb(_json_value(new)),
                    )
                    for col, (old, new) in changes.items()
                ],
            )
        await conn.execute(
            """
            INSERT INTO core.listing_event (listing_id, at, kind, price, status, detail, source_id, run_id,
                                            raw_record_id)
            SELECT %(id)s, now(), 'off_market', %(price)s, 'off_market', %(detail)s, %(source)s, %(run)s,
                   (SELECT max(r.id)
                      FROM core.listing_external_id x
                      JOIN raw.record r ON r.source_id = %(source)s AND r.is_current
                                       AND r.external_id = %(prefix)s || x.external_id
                     WHERE x.listing_id = %(id)s AND x.scheme = %(scheme)s)
            """,
            {
                "id": lid,
                "price": price,
                "detail": Jsonb({"previous_status": status, "misses": int(misses)}),
                "source": ctx.source_id,
                "run": ctx.run_id,
                "prefix": raw_prefix,
                "scheme": id_scheme,
            },
        )
        outcome.off_market += 1
        outcome.off_market_ids.append(int(lid))


async def _write_run_area(conn: AsyncConnection, ctx: RunContext, outcome: AreaOutcome) -> None:
    c = outcome.check
    await conn.execute(
        """
        INSERT INTO jobs.run_area (run_id, area_id, source_id, complete, reasons, parts_enabled, parts_read,
                                   parts_full, source_rows, unique_rows, duplicate_rows, repeated_rows,
                                   previous_rows, area_change, part_rows, misses, off_market, held)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            ctx.run_id,
            c.area_id,
            ctx.source_id,
            c.complete,
            list(c.reasons),
            c.parts_enabled,
            c.parts_read,
            c.parts_full,
            c.source_rows,
            c.unique_rows,
            c.duplicate_rows,
            c.repeated_rows,
            c.previous_rows,
            None if c.area_change is None else round(c.area_change, 4),
            Jsonb({str(k): v for k, v in c.part_rows.items()}),
            outcome.misses,
            outcome.off_market,
            outcome.held,
        ),
    )


async def _notify(
    conn: AsyncConnection, kind: str, severity: str, title: str, body: str, refs: Mapping[str, Any]
) -> None:
    await conn.execute(
        """
        INSERT INTO ops.notification (user_id, kind, severity, title, body, link, refs)
        VALUES (NULL, %s, %s, %s, %s, %s, %s)
        """,
        (kind, severity, title[:200], body[:4000], NOTIFY_LINK, Jsonb(dict(refs))),
    )


async def _alerts(
    conn: AsyncConnection, ctx: RunContext, outcome: AreaOutcome, labels: Mapping[int, str | None]
) -> None:
    """Send the alerts of design section 8.4 for one area. The text holds counts and labels only."""
    c = outcome.check
    refs = {"run_id": ctx.run_id, "area_id": c.area_id, "provider_key": ctx.provider_key}

    def names(part_ids: Iterable[int]) -> str:
        return ", ".join(labels.get(pid) or f"part {pid}" for pid in part_ids)

    if REASON_PART_COUNT_CHANGE in c.reasons or REASON_AREA_COUNT_CHANGE in c.reasons:
        lines = [
            f"Run {ctx.run_id}: the listing count of {outcome.name} changed by more than "
            f"{CHANGE_LIMIT_PERCENT} percent. The run counts no miss for this area.",
            f"Unique rows: {c.unique_rows}. Last complete run: "
            f"{'none' if c.previous_rows is None else c.previous_rows}.",
        ]
        if c.changed_parts:
            lines.append(f"Parts with a change: {names(c.changed_parts)}.")
        lines.append(f"Check the source. If the new count is correct, follow the runbook {RUNBOOK}.")
        await _notify(
            conn,
            KIND_COUNT_CHANGE,
            "alert",
            f"Listing count changed by more than {CHANGE_LIMIT_PERCENT} percent in {outcome.name}",
            "\n".join(lines),
            refs,
        )
    if REASON_PART_FULL in c.reasons:
        await _notify(
            conn,
            KIND_PART_FULL,
            "warning",
            f"A search part of {outcome.name} is full",
            f"Run {ctx.run_id}: these parts are full and need a split: {names(c.full_parts)}. "
            "The run counts no miss for this area. Split the parts before the next run "
            "(runbook scout/ops/runbooks/search-parts.md).",
            refs,
        )
    if REASON_COUNT_MISMATCH in c.reasons or REASON_REPEATED_ROWS in c.reasons:
        await _notify(
            conn,
            KIND_COUNT_MISMATCH,
            "warning",
            f"Listing counts of {outcome.name} do not agree",
            f"Run {ctx.run_id}: the source returned {c.source_rows} rows. "
            f"The run kept {c.unique_rows} unique rows, with {c.duplicate_rows} duplicates between parts "
            f"and {c.repeated_rows} repeated rows inside a part. "
            f"{c.reject_rows} rows with a property id failed the schema check. "
            f"The run counts no miss for this area. Follow the runbook {RUNBOOK}.",
            refs,
        )
    elif c.reject_rows:
        await _notify(
            conn,
            KIND_ROW_REJECTS,
            "warning",
            f"Listing rows of {outcome.name} failed the schema check",
            f"Run {ctx.run_id}: {c.reject_rows} of {c.source_rows} rows failed the schema check. "
            "The run counts no miss for these listings. The rows do not make the area incomplete. "
            f"Follow the runbook {RUNBOOK}.",
            refs,
        )


async def _photo_alert(conn: AsyncConnection, ctx: RunContext) -> None:
    """Send one warning when the listing sink rejected photo URLs in this run. The text holds counts only."""
    stats = merge.LISTING_SINK.run_stats(ctx.run_id)
    urls = stats["rejected_photo_urls"]
    if not urls:
        return
    listings = stats["rejected_photo_listings"]
    log.warning("Run %s: the listing sink rejected %s photo URLs of %s listings.", ctx.run_id, urls, listings)
    await _notify(
        conn,
        KIND_PHOTO_URL_REJECTS,
        "warning",
        "Photo URLs of listings failed the host check",
        f"Run {ctx.run_id}: the listing sink rejected {urls} photo URLs of {listings} listings. "
        "The sink accepts only a photo URL of the known photo host. It kept the stored photo rows of "
        "these listings. If the same count comes each day, the source can have a new photo host. "
        "Contact the lead agent with the run id.",
        {"run_id": ctx.run_id, "provider_key": ctx.provider_key},
    )


async def reconcile_run(
    conn: AsyncConnection,
    ctx: RunContext,
    *,
    id_scheme: str,
    raw_prefix: str,
    area_ids: Iterable[int],
    reads: Iterable[PartRead],
) -> ReconcileResult:
    """Reconcile one pull run. Call it inside the data transaction of the run, after the last item.

    id_scheme is the id scheme of the connector in core.listing_external_id (for example "redfin").
    raw_prefix is the prefix of raw.record.external_id before that id (for example "redfin:").
    area_ids are the collection areas of the planned parts. reads holds one PartRead for each part read.
    The function sets ctx.complete_pull to false when an area is not complete.
    """
    if ctx.provider_key is None:
        raise ValueError("The reconcile needs a provider key. The search parts belong to a provider.")
    all_reads = list(reads)
    reject_ids = sorted({rid for r in all_reads for rid in r.reject_ids})
    limit = await read_miss_limit(conn)
    result = ReconcileResult(run_id=ctx.run_id, miss_limit=limit)
    # Rule 6: reset the misses of each listing that the run saw. Do this before an area counts a miss.
    result.reset = await _reset_seen(
        conn, ctx, id_scheme=id_scheme, raw_prefix=raw_prefix, reject_ids=reject_ids
    )

    for area_id in sorted(set(area_ids)):
        cur = await conn.execute("SELECT slug, name FROM core.area WHERE id = %s", (area_id,))
        area_row = await cur.fetchone()
        if area_row is None:
            raise LookupError(f"The area {area_id} of a search part does not exist in core.area.")
        enabled = await _baselines(conn, ctx.provider_key, area_id)
        previous = await _previous_unique(conn, ctx.source_id, area_id, ctx.run_id)
        check = check_area(area_id, enabled, all_reads, previous_unique=previous)
        outcome = AreaOutcome(check=check, slug=str(area_row[0]), name=str(area_row[1]))

        if check.complete:
            misses = await _count_misses(
                conn, ctx, area_id, id_scheme=id_scheme, raw_prefix=raw_prefix, reject_ids=reject_ids
            )
            outcome.misses = len(misses)
            at_limit = [lid for lid, count in misses if count >= limit]
            await _set_off_market(
                conn, ctx, outcome, at_limit, limit=limit, id_scheme=id_scheme, raw_prefix=raw_prefix
            )
            async with conn.cursor() as pcur:
                await pcur.executemany(
                    "UPDATE jobs.search_part SET last_rows = %s WHERE id = %s",
                    [(rows, pid) for pid, rows in check.part_rows.items()],
                )
        await _write_run_area(conn, ctx, outcome)
        await _alerts(conn, ctx, outcome, {p.part_id: p.label for p in enabled})
        result.areas.append(outcome)

        if check.complete:
            log.info(
                "Run %s, area %s: complete. %s unique rows, %s rejects, %s misses, %s off market, %s held.",
                ctx.run_id,
                outcome.slug,
                check.unique_rows,
                check.reject_rows,
                outcome.misses,
                outcome.off_market,
                outcome.held,
            )
        else:
            log.warning(
                "Run %s, area %s: not complete (%s). The run counts no miss for this area.",
                ctx.run_id,
                outcome.slug,
                ", ".join(check.reasons),
            )

    if result.reset:
        log.info(
            "Run %s: the run saw %s listings with a miss. Their miss count is now 0.",
            ctx.run_id,
            result.reset,
        )
    await _photo_alert(conn, ctx)
    ctx.complete_pull = ctx.complete_pull and result.complete
    return result
