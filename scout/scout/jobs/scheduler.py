"""Scheduler: queue the due rows of jobs.schedule (proposal-data-first.md section 1.5).

Rules:
1. Only a row with enabled = true and a due time in the past starts a job.
2. A row whose provider cannot send (global pause on, provider disabled or paused) starts no job.
   The row stays due. The scheduler checks it again at the next tick. Thus the global pause gives 0 runs
   and 0 ledger rows (check E-10).
3. A row with an unknown kind starts no job. The scheduler logs one warning for each kind.
4. After a job is queued, next_due_at moves forward by run_interval. A late row gets now + run_interval.
5. FOR UPDATE SKIP LOCKED lets two ticks at the same time queue each row one time only.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime

import procrastinate
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from scout.ingest.provider_state import SendRefused, check_can_send
from scout.ingest.registry import UnknownConnectorError, get_connector
from scout.jobs.kinds import get_schedule_kind
from scout.jobs.tasks import defer_connector_run

log = logging.getLogger(__name__)
_warned_kinds: set[str] = set()


@dataclass
class TickResult:
    """Result of one scheduler tick."""

    queued: list[int] = field(default_factory=list)
    skipped: dict[int, str] = field(default_factory=dict)


async def schedule_tick(
    pool: AsyncConnectionPool, app: procrastinate.App, *, now: datetime | None = None
) -> TickResult:
    """Queue each due schedule row. now replaces the database time (tests only)."""
    result = TickResult()
    async with pool.connection() as conn, conn.transaction():
        cur = conn.cursor(row_factory=dict_row)
        await cur.execute(
            """
            SELECT id, kind, provider_key, area_id, params, run_interval, next_due_at,
                   coalesce(%(now)s::timestamptz, now()) AS now
              FROM jobs.schedule
             WHERE enabled
               AND (next_due_at IS NULL OR next_due_at <= coalesce(%(now)s::timestamptz, now()))
             ORDER BY next_due_at NULLS FIRST, id
               FOR UPDATE SKIP LOCKED
            """,
            {"now": now},
        )
        rows = await cur.fetchall()
        for row in rows:
            sid = int(row["id"])
            entry = get_schedule_kind(row["kind"])
            if entry is None:
                if row["kind"] not in _warned_kinds:
                    _warned_kinds.add(row["kind"])
                    log.warning(
                        "The schedule %s has the unknown kind %r. It starts no job.", sid, row["kind"]
                    )
                result.skipped[sid] = "unknown_kind"
                continue
            try:
                connector = get_connector(entry.connector)
            except UnknownConnectorError:
                result.skipped[sid] = "unknown_connector"
                continue
            provider = row["provider_key"] or connector.provider_key
            if not entry.reprocess and provider is not None:
                try:
                    await check_can_send(conn, provider)
                except SendRefused as exc:
                    log.debug("The schedule %s waits: %s", sid, exc.reason)
                    result.skipped[sid] = type(exc).__name__
                    continue
            await defer_connector_run(
                app,
                entry.connector,
                area_id=row["area_id"],
                schedule_id=sid,
                requested_by="schedule",
                params=row["params"],
                reprocess=entry.reprocess,
            )
            now_value = row["now"]
            due = (row["next_due_at"] or now_value) + row["run_interval"]
            if due <= now_value:
                due = now_value + row["run_interval"]
            await conn.execute(
                """
                UPDATE jobs.schedule SET last_run_at = %s, next_due_at = %s, updated_at = now()
                 WHERE id = %s
                """,
                (now_value, due, sid),
            )
            result.queued.append(sid)
    return result
