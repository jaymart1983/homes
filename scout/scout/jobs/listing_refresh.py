"""Listing detail refresh runs (2026-11-18). The rules are in scout.core.listing_refresh.

Two connectors send the Redfin detail requests of the queued rows of jobs.listing_refresh. Both reuse the
detail job (scout.connectors.realtyapi_redfin_detail): the same L4 client, the same source
realtyapi-redfin-detail, the same provider lock and the same writes (detail row, history, tax rows, photos).
1. realtyapi-redfin-refresh-now (queue "interactive"): on-demand rows only (priority 0). A person waits for
   it. It waits up to LOCK_WAIT_S for the provider lock. It uses the provider limits only.
2. realtyapi-redfin-refresh (queue "default", schedule kind listings.detail_refresh, each hour):
   - It sends the one-off backfill that the migration 1380 queued: priority 1 for a listing with no detail
     row or no photo, priority 2 for 1 to 6 photos.
   - It queues the daily watched set: listings in a File, rated thumb up or a candidate, with a detail older
     than watched_days (priority 3).
   - It queues the weekly few-photos set: listings with fewer than min_photos photos and a detail older than
     weekly_days. A listing whose last refresh gave no new photo waits slow_days (priority 4).
   - Backfill and weekly rows need the detail filter (listings.detail_filter). The app shows no photo of a
     listing outside the filter, so a request for it gives nothing to see.
   - It sends requests in priority order inside the daily room. The daily room keeps the search reserve and
     daily_reserve credits. At the monthly guard (MONTH_STOP) it sends only on-demand rows.
   - It writes one alert each billing period at month_alert_credits and one at month_stop_credits.
A run takes the provider lock with no wait (the bulk run) and sends nothing when another run of the provider
is open. Each request goes through scout.egress with the budget of the provider row realtyapi-redfin.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from psycopg import sql
from psycopg.types.json import Jsonb

from scout.api import photos
from scout.connectors import realtyapi_redfin_detail as d
from scout.connectors.realtyapi_redfin_client import PROVIDER_KEY
from scout.core import listing_refresh as lr
from scout.egress import budget
from scout.ingest.connector import QUEUE_DEFAULT, QUEUE_INTERACTIVE
from scout.ingest.registry import register_connector
from scout.jobs.kinds import register_schedule_kind

if TYPE_CHECKING:
    from psycopg import AsyncConnection

    from scout.ingest.context import RunContext

log = logging.getLogger(__name__)

#: Longest wait of the on-demand run for the provider lock and for the end of another run of the provider.
LOCK_WAIT_S = 60.0
LOCK_POLL_S = 2.0


# ------------------------------------------------------------------------------------------ pure rules


def bulk_size(
    *,
    run_max: int,
    daily_limit: int | None,
    credits_today: int,
    search_reserve: int,
    daily_reserve: int,
    monthly_cap: int | None,
    credits_month: int,
    month_reserve: int,
    guard_room: int,
) -> int:
    """Return the requests of one bulk run.

    The daily room keeps the search reserve and daily_reserve. The month room keeps the search reserve of
    the other days. guard_room is the room below the monthly RealtyAPI stop threshold.
    """
    size = d.run_size(
        max_details=run_max,
        daily_limit=daily_limit,
        credits_today=credits_today,
        monthly_cap=monthly_cap,
        credits_month=credits_month,
        search_reserve=search_reserve + daily_reserve,
        month_reserve=month_reserve,
    )
    return max(0, min(size, guard_room))


# ------------------------------------------------------------------------------------------ database steps


async def realtyapi_month_total(conn: AsyncConnection, start: Any, end: Any) -> int:
    """Return the credits of each provider realtyapi-* from start (inclusive) to end (exclusive)."""
    cur = await conn.execute(
        """
        SELECT coalesce(sum(credits), 0) FROM jobs.provider_usage
         WHERE starts_with(provider_key, %s) AND day >= %s AND day < %s
        """,
        (lr.PAID_PREFIX, start, end),
    )
    row = await cur.fetchone()
    return int(row[0]) if row else 0


async def write_guard_alerts(conn: AsyncConnection, guard: lr.MonthGuard, period_start: Any) -> None:
    """Write the alert of each threshold that the month total passed. One alert for each period and level."""
    levels = [("alert", guard.alert), ("stop", guard.stop)]
    for level, passed in levels:
        if not passed:
            continue
        if level == "stop":
            title = "Listing refresh stopped for this month"
            body = (
                f"RealtyAPI used {guard.total} credits this period. The scheduled listing refresh and the "
                "backfill send no request until the next period. On-demand refreshes continue."
            )
        else:
            title = "RealtyAPI credits are high this month"
            body = (
                f"RealtyAPI used {guard.total} credits this period. Tell the owner before the total "
                "passes 30,000 credits."
            )
        refs = {"period": str(period_start), "level": level}
        await conn.execute(
            """
            INSERT INTO ops.notification (user_id, kind, severity, title, body, link, refs)
            SELECT NULL, %(kind)s, 'alert', %(title)s, %(body)s, '/jobs', %(refs)s
             WHERE NOT EXISTS (SELECT 1 FROM ops.notification WHERE kind = %(kind)s AND refs @> %(refs)s)
            """,
            {"kind": lr.ALERT_KIND, "title": title, "body": body, "refs": Jsonb(refs)},
        )


def _bulk_where(flt: photos.DetailFilter) -> sql.Composable:
    return sql.SQL("{} AND l.status IN ('active', 'pending', 'coming_soon') AND {}").format(
        lr.refreshable_sql("l"), photos.detail_filter_sql(flt, "l")
    )


_WATCHED_SQL = sql.SQL(
    """(EXISTS (SELECT 1 FROM core.file f WHERE f.listing_id = l.id AND f.deleted_at IS NULL
                AND f.status = 'active')
     OR EXISTS (SELECT 1 FROM core.note n WHERE n.entity_type = 'listing' AND n.entity_id = l.id
                AND n.rating > 0 AND n.deleted_at IS NULL)
     OR EXISTS (SELECT 1 FROM core.candidate c WHERE c.listing_id = l.id AND c.state <> 'not_for_us'))"""
)


async def queue_scheduled(
    conn: AsyncConnection, flt: photos.DetailFilter, s: lr.RefreshSettings
) -> tuple[int, int]:
    """Queue the daily watched set and the weekly few-photos set. Return the two counts."""
    watched = sql.SQL(
        """
        SELECT l.id, 'watched', 'scheduled', {prio}::smallint, 'schedule'
          FROM core.listing l LEFT JOIN core.listing_detail d ON d.listing_id = l.id
         WHERE {ok} AND l.status IN ('active', 'pending', 'coming_soon') AND {watched}
           AND (d.fetched_at IS NULL OR d.fetched_at < now() - make_interval(days => %(watched_d)s))
        """
    ).format(prio=sql.Literal(lr.PRIORITY_WATCHED), ok=lr.refreshable_sql("l"), watched=_WATCHED_SQL)
    weekly = sql.SQL(
        """
        SELECT l.id, 'few_photos', 'scheduled', {prio}::smallint, 'schedule'
          FROM core.listing l
          LEFT JOIN core.listing_detail d ON d.listing_id = l.id
          LEFT JOIN jobs.listing_refresh r0 ON r0.listing_id = l.id
         WHERE {where} AND {photos} < %(min_photos)s
           AND (d.fetched_at IS NULL OR d.fetched_at < now() - make_interval(days => %(weekly_d)s))
           AND (r0.listing_id IS NULL OR r0.state = 'queued'
                OR {last} < now() - make_interval(days => CASE
                     WHEN r0.state = 'done' AND coalesce(r0.photos_after, 0) <= coalesce(r0.photos_before, 0)
                     THEN %(slow_d)s ELSE %(weekly_d)s END))
        """
    ).format(
        prio=sql.Literal(lr.PRIORITY_WEEKLY),
        where=_bulk_where(flt),
        photos=lr.live_photos_sql("l"),
        last=lr.last_at_sql("r0"),
    )
    params = {
        "gap_h": s.min_gap_hours,
        "watched_d": s.watched_days,
        "weekly_d": s.weekly_days,
        "slow_d": s.slow_days,
        "min_photos": s.min_photos,
    }
    counts = []
    for select in (watched, weekly):
        cur = await conn.execute(lr.upsert_sql(select), params)
        counts.append(cur.rowcount)
    return counts[0], counts[1]


async def skip_closed(conn: AsyncConnection) -> int:
    """Mark each queued row of a listing that can no longer get a request as skipped."""
    cur = await conn.execute(
        sql.SQL(
            """
            UPDATE jobs.listing_refresh r SET state = 'skipped', finished_at = now(), updated_at = now()
              FROM core.listing l
             WHERE l.id = r.listing_id AND r.state = 'queued' AND NOT {ok}
            """
        ).format(ok=lr.refreshable_sql("l"))
    )
    return cur.rowcount


async def refresh_tasks(conn: AsyncConnection, limit: int, max_priority: int) -> list[d.DetailTask]:
    """Return up to limit queued rows with a priority up to max_priority: best priority first, then oldest."""
    if limit <= 0:
        return []
    query = sql.SQL(
        """
        SELECT l.id, x.external_id, x.listing_ref, {utah} AS utah
          FROM jobs.listing_refresh r
          JOIN core.listing l ON l.id = r.listing_id
          JOIN LATERAL (SELECT external_id, listing_ref FROM core.listing_external_id x
                         WHERE x.listing_id = l.id AND x.scheme = 'redfin'
                           AND x.external_id ~ '^[0-9]{{1,20}}$' AND x.listing_ref ~ '^[0-9]{{1,20}}$'
                         ORDER BY x.external_id LIMIT 1) x ON true
         WHERE r.state = 'queued' AND r.priority <= %s AND {ok}
         ORDER BY r.priority, r.requested_at, r.listing_id
         LIMIT %s
        """
    ).format(utah=d.UTAH_SQL, ok=lr.refreshable_sql("l"))
    cur = await conn.execute(query, (max_priority, limit))
    return [d.DetailTask(int(r[0]), str(r[1]), str(r[2]), bool(r[3])) for r in await cur.fetchall()]


async def live_photos(conn: AsyncConnection, ids: list[int]) -> dict[int, int]:
    if not ids:
        return {}
    cur = await conn.execute(
        """
        SELECT i, (SELECT count(*) FROM core.listing_photo p WHERE p.listing_id = i AND p.gone_at IS NULL)
          FROM unnest(%s::bigint[]) AS i
        """,
        (ids,),
    )
    return {int(r[0]): int(r[1]) for r in await cur.fetchall()}


# ------------------------------------------------------------------------------------------ connectors


class _RefreshConnector(d.RealtyApiRedfinDetailConnector):
    """Shared steps of the two refresh connectors."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._before: dict[int, int] = {}
        self.guard: lr.MonthGuard | None = None

    async def prepare(self, conn: AsyncConnection, ctx: RunContext) -> None:
        if ctx.run_kind == "reprocess":
            raise d.DetailReprocessRefused("The listing refresh has no reprocess run.")
        self._tasks, self._by_pid, self._fetched, self._errors = [], {}, [], []
        self.stats = d.DetailStats()
        self.queue = None
        self._before = {}
        self.guard = None
        self._conn = conn
        self._started = self._clock()
        settings = await lr.load_settings(conn)
        if settings is None:
            return
        flt = await photos.load_detail_filter(conn)
        await self.before_lock(conn, ctx, settings, flt)
        await skip_closed(conn)
        if not await self.take_lock(conn, ctx):
            log.warning(
                "Run %s: another run of %s is open. The refresh sends no request.", ctx.run_id, PROVIDER_KEY
            )
            return
        usage = await budget.read_usage(conn, PROVIDER_KEY)
        if usage.settings_error is not None:
            log.error("Run %s: the budget settings are not valid. The refresh sends no request.", ctx.run_id)
            return
        reserve = await d.search_reserve(conn)
        month_reserve = d.month_search_reserve(reserve, usage.day, usage.period_end)
        total = await realtyapi_month_total(conn, usage.period_start, usage.period_end)
        self.guard = lr.month_guard(total, settings)
        await write_guard_alerts(conn, self.guard, usage.period_start)
        size, max_priority = self.size(settings, usage, reserve, month_reserve, self.guard)
        self._tasks = await refresh_tasks(conn, size, max_priority)
        self._by_pid = {t.property_id: t for t in self._tasks}
        self._before = await live_photos(conn, [t.listing_id for t in self._tasks])
        self.stats.planned = len(self._tasks)
        log.info(
            "Run %s: %s refreshes planned (limit %s, priority up to %s). RealtyAPI credits this period %s, "
            "credits today %s of %s.",
            ctx.run_id,
            len(self._tasks),
            size,
            max_priority,
            total,
            usage.credits_today,
            usage.daily_credit_limit,
        )

    async def before_lock(
        self, conn: AsyncConnection, ctx: RunContext, s: lr.RefreshSettings, flt: photos.DetailFilter | None
    ) -> None:
        """Queue rows before the run reads the queue. The on-demand run queues nothing."""

    async def take_lock(self, conn: AsyncConnection, ctx: RunContext) -> bool:
        if not await d.take_provider_lock(conn, wait=False):
            return False
        return not await d.listing_run_open(conn, ctx.run_id)

    def size(
        self,
        s: lr.RefreshSettings,
        usage: budget.UsageSnapshot,
        reserve: int,
        month_reserve: int,
        guard: lr.MonthGuard,
    ) -> tuple[int, int]:
        """Return (request limit, highest priority) of an on-demand run. The guard does not apply."""
        size = d.run_size(
            max_details=s.now_run_max,
            daily_limit=usage.daily_credit_limit,
            credits_today=usage.credits_today,
            monthly_cap=usage.monthly_credit_cap,
            credits_month=usage.credits_month,
            search_reserve=reserve,
            month_reserve=month_reserve,
        )
        return size, lr.PRIORITY_ON_DEMAND

    async def finish(self, conn: AsyncConnection, ctx: RunContext) -> None:
        """Write the details (detail job finish()). Then write the result of each planned row."""
        await super().finish(conn, ctx)
        if not self._tasks:
            return
        ids = [t.listing_id for t in self._tasks]
        errors = {t.listing_id: reason for t, reason in self._errors}
        fetched = {t.listing_id for t, _record, _at in self._fetched}
        cur = await conn.execute(
            "SELECT listing_id FROM core.listing_detail WHERE listing_id = ANY(%s) AND last_run_id = %s",
            (ids, ctx.run_id),
        )
        written = {int(r[0]) for r in await cur.fetchall()}
        after = await live_photos(conn, ids)
        for lid in ids:
            if lid in written:
                state, error = "done", None
            elif lid in errors:
                state, error = "error", errors[lid]
            elif lid in fetched:
                state, error = "error", "write"
            else:
                continue  # The queue stopped before this row. It stays queued.
            await conn.execute(
                """
                UPDATE jobs.listing_refresh
                   SET state = %s, error = %s, finished_at = now(), photos_before = %s, photos_after = %s,
                       run_id = %s, updated_at = now()
                 WHERE listing_id = %s AND state = 'queued'
                """,
                (state, error, self._before.get(lid), after.get(lid), ctx.run_id, lid),
            )


class RefreshNowConnector(_RefreshConnector):
    """On-demand refreshes: a person opened a listing (queue "interactive")."""

    key = lr.NOW_CONNECTOR_KEY
    queue = QUEUE_INTERACTIVE
    max_duration_s = 600.0

    async def take_lock(self, conn: AsyncConnection, ctx: RunContext) -> bool:
        """Wait up to LOCK_WAIT_S for the provider lock and for the end of each other run of the provider."""
        waited = 0.0
        locked = False
        while True:
            if not locked:
                locked = await d.take_provider_lock(conn, wait=False)
            if locked and not await d.listing_run_open(conn, ctx.run_id):
                return True
            if waited >= LOCK_WAIT_S:
                return False
            await asyncio.sleep(LOCK_POLL_S)
            waited += LOCK_POLL_S


class RefreshBulkConnector(_RefreshConnector):
    """Scheduled refreshes and the backfill (schedule kind listings.detail_refresh, each hour)."""

    key = lr.BULK_CONNECTOR_KEY
    queue = QUEUE_DEFAULT

    async def before_lock(
        self, conn: AsyncConnection, ctx: RunContext, s: lr.RefreshSettings, flt: photos.DetailFilter | None
    ) -> None:
        if flt is None:
            log.error(
                "Run %s: the detail filter is not valid. The refresh queues no scheduled row.", ctx.run_id
            )
            return
        watched, weekly = await queue_scheduled(conn, flt, s)
        log.info("Run %s: refresh queue: %s watched, %s few photos added.", ctx.run_id, watched, weekly)

    def size(
        self,
        s: lr.RefreshSettings,
        usage: budget.UsageSnapshot,
        reserve: int,
        month_reserve: int,
        guard: lr.MonthGuard,
    ) -> tuple[int, int]:
        """Return (request limit, highest priority). At the monthly guard only on-demand rows run."""
        if guard.stop:
            log.warning(
                "The RealtyAPI total of this period is %s credits. The refresh runs on-demand rows only.",
                guard.total,
            )
            return super().size(s, usage, reserve, month_reserve, guard)
        size = bulk_size(
            run_max=s.run_max,
            daily_limit=usage.daily_credit_limit,
            credits_today=usage.credits_today,
            search_reserve=reserve,
            daily_reserve=s.daily_reserve,
            monthly_cap=usage.monthly_credit_cap,
            credits_month=usage.credits_month,
            month_reserve=month_reserve,
            guard_room=guard.room,
        )
        return size, lr.PRIORITY_WEEKLY


# ------------------------------------------------------------------------------------------ registration


def register_refresh_jobs() -> None:
    """Register the two connectors and the schedule kind. A second call changes nothing."""
    register_connector(RefreshNowConnector)
    register_connector(RefreshBulkConnector)
    register_schedule_kind(lr.SCHEDULE_KIND, lr.BULK_CONNECTOR_KEY)


register_refresh_jobs()
