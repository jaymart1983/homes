"""Address point lookups of the location check as a worker job (scout.core.location_check).

Task (registered through scout.jobs.extensions), queue "default", lock place-lookups:
- scout:place_lookups.run  no args. One run: up to places.lookup_run_cap lookups through scout.egress
  (providers arcgis-services1 and arcgis-services2, gap 2 s each), never more than places.lookup_daily_cap in
  24 hours. Then the check writes the class of each looked-up place (scout.core.location_check.apply).
  Each result is stored at once, so a stopped run loses nothing. The next run goes on (resumable).

Tick (each maintenance step of the worker, about each minute). It queues one run when all are true:
- The global pause is off and one of the two providers is on and not paused.
- No run waits or runs.
- The last run started places.lookup_interval_min (60) minutes ago or more, or an Overture load finished
  after the last run started (new or changed addresses).

Order of the lookups: places with no lookup first (oldest place first), then changed addresses, then the
oldest lookup (180 days). A refusal (provider off, pause, budget, block) stops the lookups of that
provider only.

Each run writes one jobs.run row (source location-check, requested_by tick:place-lookups):
records_seen = lookups sent, rows_updated = classes written, error = the stop reason.
When no place needs a lookup, the run posts the ops alert "Place lookups complete" one time.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import procrastinate
from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from scout.core import location_check as lc
from scout.ingest.provider_state import read_global_pause

log = logging.getLogger("scout.jobs.place_lookups")

DEPS_KEY = "scout_deps"
QUEUE = "default"
TASK_NAME = "place_lookups.run"
TASK = f"scout:{TASK_NAME}"
LOCK = "place-lookups"
REQUESTED_BY = "tick:place-lookups"
PROVIDERS = ("arcgis-services1", "arcgis-services2")
ALERT_KIND = "places.lookups_complete"
ALERT_TITLE = "Place lookups complete"

SETTING_RUN_CAP = "places.lookup_run_cap"
SETTING_DAILY_CAP = "places.lookup_daily_cap"
SETTING_INTERVAL = "places.lookup_interval_min"
#: (default, minimum, maximum) of each setting. A bad value gives the default.
LIMITS = {
    SETTING_RUN_CAP: (300, 0, 2000),
    SETTING_DAILY_CAP: (1500, 0, 20000),
    SETTING_INTERVAL: (60, 5, 1440),
}


@dataclass(frozen=True)
class JobSettings:
    run_cap: int
    daily_cap: int
    interval_min: int


def _int(value: Any, key: str) -> int:
    default, low, high = LIMITS[key]
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        return default
    return value


def settings_from(values: Mapping[str, Any]) -> JobSettings:
    """Return the job settings. A bad or missing value gives the default. A pure function."""
    return JobSettings(
        run_cap=_int(values.get(SETTING_RUN_CAP), SETTING_RUN_CAP),
        daily_cap=_int(values.get(SETTING_DAILY_CAP), SETTING_DAILY_CAP),
        interval_min=_int(values.get(SETTING_INTERVAL), SETTING_INTERVAL),
    )


def run_limit(s: JobSettings, last_24h: int) -> int:
    """Return the lookups that one run can send. A pure function."""
    return max(0, min(s.run_cap, s.daily_cap - last_24h))


def is_due(now: datetime, last_start: datetime | None, last_load: datetime | None, interval_min: int) -> bool:
    """Return True when the tick must queue a run. A pure function."""
    if last_start is None:
        return True
    if last_load is not None and last_load > last_start:
        return True
    return now - last_start >= timedelta(minutes=interval_min)


async def read_settings(conn: AsyncConnection) -> JobSettings:
    cur = await conn.execute("SELECT key, value FROM ops.setting WHERE key = ANY(%s)", (list(LIMITS),))
    return settings_from({str(k): v for k, v in await cur.fetchall()})


async def providers_ready(conn: AsyncConnection) -> bool:
    """Return True when the global pause is off and one lookup provider is on and not paused."""
    if await read_global_pause(conn):
        return False
    cur = await conn.execute(
        "SELECT coalesce(bool_or(enabled AND (paused_until IS NULL OR paused_until <= now())), false)"
        " FROM jobs.provider WHERE key = ANY(%s)",
        (list(PROVIDERS),),
    )
    row = await cur.fetchone()
    return bool(row and row[0])


_LAST_RUN_SQL = """
SELECT max(r.started_at) FROM jobs.run r JOIN core.source s ON s.id = r.source_id
 WHERE s.slug = %s AND r.requested_by = %s
"""


async def tick(pool: AsyncConnectionPool, app: Any = None, egress: Any = None) -> bool:
    """Queue one run when it is due. Return True when it queued a run. A failure is logged."""
    try:
        async with pool.connection() as conn:
            if not await providers_ready(conn):
                return False
            cur = await conn.execute(
                "SELECT 1 FROM jobs.procrastinate_jobs WHERE task_name = %s AND status IN ('todo', 'doing')",
                (TASK,),
            )
            if await cur.fetchone() is not None:
                return False
            cur = await conn.execute(_LAST_RUN_SQL, (lc.SOURCE_SLUG, REQUESTED_BY))
            last_start = (await cur.fetchone() or (None,))[0]
            cur = await conn.execute("SELECT max(loaded_at), now() FROM jobs.overture_load")
            row = await cur.fetchone()
            last_load, now = (row[0], row[1]) if row else (None, None)
            settings = await read_settings(conn)
            if now is None or not is_due(now, last_start, last_load, settings.interval_min):
                return False
            await conn.execute(
                "INSERT INTO jobs.procrastinate_jobs (queue_name, task_name, lock, args)"
                " VALUES (%s, %s, %s, %s)",
                (QUEUE, TASK, LOCK, Jsonb({})),
            )
        log.info("The place lookup tick queued a run.")
        return True
    except Exception:  # noqa: BLE001 - the other ticks still run.
        log.exception("The place lookup tick failed.")
        return False


# ---------------------------------------------------------------- run


@dataclass
class JobResult:
    run_id: int
    limit: int
    sent: int
    pending: int
    classes_written: int
    stopped: str | None
    alert: bool


async def _start_run(conn: AsyncConnection) -> int:
    cur = await conn.execute(
        "INSERT INTO jobs.run (source_id, kind, requested_by)"
        " SELECT id, 'enrich', %s FROM core.source WHERE slug = %s RETURNING id",
        (REQUESTED_BY, lc.SOURCE_SLUG),
    )
    row = await cur.fetchone()
    if row is None:
        raise RuntimeError("The source location-check does not exist. Apply migration 1350 first.")
    return int(row[0])


async def _alert_once(conn: AsyncConnection) -> bool:
    cur = await conn.execute(
        """
        INSERT INTO ops.notification (user_id, kind, severity, title, body, link, refs)
        SELECT NULL, %(kind)s, 'info', %(title)s, %(body)s, '/jobs', %(refs)s
         WHERE NOT EXISTS (SELECT 1 FROM ops.notification WHERE kind = %(kind)s)
        """,
        {
            "kind": ALERT_KIND,
            "title": ALERT_TITLE,
            "body": "Each place with a street address has an address point lookup. "
            "You can now set places.show_unverified to false.",
            "refs": Jsonb({"setting": "places.show_unverified"}),
        },
    )
    return bool(cur.rowcount)


async def run_job(pool: AsyncConnectionPool, client: Any, *, run_id: int) -> JobResult:
    """One run of the job. client is an ArcgisClient over scout.egress, or None with no egress."""
    async with pool.connection() as conn:
        settings = await read_settings(conn)
        cur = await conn.execute(
            "SELECT count(*) FROM core.place_address_check WHERE checked_at > now() - interval '24 hours'"
        )
        last_24h = int((await cur.fetchone() or (0,))[0])
    limit = run_limit(settings, last_24h)
    stopped: str | None = None
    if client is None:
        res = await lc.lookup_addresses(pool, None, limit=limit, dry_run=True)
        stopped = "no egress"
    else:
        res = await lc.lookup_addresses(pool, client, limit=limit)
        stopped = res.stopped
    written = 0
    if res.ids:
        async with pool.connection() as conn, conn.transaction():
            written = (await lc.apply(conn, ids=res.ids, run_id=run_id)).classes_written
    alert = False
    async with pool.connection() as conn:
        if res.pending == 0:
            alert = await _alert_once(conn)
        await conn.execute(
            "UPDATE jobs.run SET finished_at = now(), outcome = %s, complete_pull = %s, records_seen = %s,"
            " requests_made = %s, rows_updated = %s, error = %s WHERE id = %s",
            (
                "blocked" if stopped and res.sent == 0 and limit > 0 else "ok",
                res.pending <= res.sent,
                res.sent,
                res.sent,
                written,
                None if stopped is None else f"Stopped: {stopped}."[:300],
                run_id,
            ),
        )
    log.info(
        "Place lookups: %s sent of %s pending (limit %s), %s classes written. Stopped: %s.",
        res.sent,
        res.pending,
        limit,
        written,
        stopped or "no",
    )
    return JobResult(run_id, limit, res.sent, res.pending, written, stopped, alert)


def _deps(context: procrastinate.JobContext) -> tuple[AsyncConnectionPool, Any]:
    deps = (context.additional_context or {}).get(DEPS_KEY)
    pool = getattr(deps, "pool", None)
    if pool is None:
        raise RuntimeError(
            "The job context has no worker dependencies. Only the Scout worker can run this task."
        )
    return pool, getattr(deps, "egress", None)


async def run_task(context: procrastinate.JobContext) -> dict[str, Any]:
    pool, egress = _deps(context)
    from scout.connectors.arcgis import ArcgisClient, EgressArcgisHttp
    from scout.egress.budget import BudgetedClient

    async with pool.connection() as conn:
        run_id = await _start_run(conn)
    client = None
    if egress is not None:
        http = EgressArcgisHttp(pool, BudgetedClient(pool, egress), run_id=run_id)
        client = ArcgisClient(http, max_pages=1)
    try:
        res = await run_job(pool, client, run_id=run_id)
    except Exception as exc:
        async with pool.connection() as conn:
            await conn.execute(
                "UPDATE jobs.run SET finished_at = now(), outcome = 'error', error = %s WHERE id = %s",
                (type(exc).__name__, run_id),
            )
        raise
    return {"sent": res.sent, "pending": res.pending, "classes": res.classes_written, "stopped": res.stopped}


def register_tasks(bp: procrastinate.Blueprint) -> None:
    """Add the task to the blueprint of scout.jobs.tasks (namespace "scout")."""
    bp.task(name=TASK_NAME, pass_context=True, queue=QUEUE)(run_task)
