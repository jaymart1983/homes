"""Journal job "journal.daily" (PLAN.md section 8.2, work package JRN-01).

Schedule: the maintenance loop of the worker calls journal_tick() each minute. From 21:30 America/Denver
the tick queues the task "journal.run" when these conditions are true:
1. The setting journal.paused is not true.
2. No done entry exists for the period (the local date, or the ISO week for the weekly entry).
3. New conversation summaries, notes or marks exist since the end of the last daily entry.
   For the weekly entry (Sunday only): one or more daily entries of the week exist, and no daily entry
   of today waits.
4. The period has fewer than 3 failed attempts, and the last failed attempt is 15 minutes old or more.

run_journal() does one run:
1. It takes the advisory lock of the journal. A second run at the same time stops with "busy".
2. It collects the inputs. No inputs: no request and no entry ("no_input").
3. The journal cap of scout/scout/ai/budget.py must allow the request estimate. Else a failed entry.
4. It sends one Messages API request through the egress client (provider anthropic-api).
5. It writes one ops.ai_usage row for each billed attempt (feature journal) at once.
6. It validates the output. Then one transaction writes the entry, the profile changes, the review items
   and one AI message in the thread "Scouting journal". An AI message never starts an AI turn.

Owner commands (scout/ops/runbooks/journal.md), in the worker container:
    python -m scout.jobs.journal inputs           Show the input counts and the cost estimate. No request.
    python -m scout.jobs.journal run [--weekly]   Run the journal now. This sends one paid request.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import procrastinate
from procrastinate.exceptions import AlreadyEnqueued
from psycopg import AsyncConnection, errors
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from scout.ai import journal as jr
from scout.ai import journal_budget as budget
from scout.ai.client import ClaudeCall, ClaudeKeyMissing, egress_call, read_api_key
from scout.core import preferences
from scout.ingest.connector import QUEUE_DEFAULT

log = logging.getLogger(__name__)

LOCAL_TZ = ZoneInfo("America/Denver")
RUN_AT = time(21, 30)
# The first daily entry reads the last 14 days (design value).
FIRST_LOOKBACK = timedelta(days=14)
MAX_FAILED_PER_PERIOD = 3
RETRY_WAIT = timedelta(minutes=15)
PAUSED_KEY = "journal.paused"
CAP_KEY = "journal"
FEATURE = "journal"
TASK_NAME = "journal.run"
TASK = "scout:" + TASK_NAME
# Session advisory lock of the journal: the bytes of "JRN01".
LOCK_ID = 0x4A524E3031
KINDS = ("daily", "weekly")


@dataclass
class JournalReport:
    kind: str
    period_key: str
    status: str
    entry_id: int | None = None
    message_id: int | None = None
    usage_ids: list[int] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)
    error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


# Periods -------------------------------------------------------------------------------------------------


def local_now(now: datetime | None = None) -> datetime:
    return (now or datetime.now(UTC)).astimezone(LOCAL_TZ)


def daily_key(day: date) -> str:
    return day.isoformat()


def weekly_key(day: date) -> str:
    iso = day.isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def period_key(kind: str, day: date) -> str:
    if kind not in KINDS:
        raise ValueError(f"The journal kind {kind!r} is not known.")
    return daily_key(day) if kind == "daily" else weekly_key(day)


def entry_title(kind: str, day: date) -> str:
    if kind == "weekly":
        monday, sunday = jr.week_bounds(day)
        return f"Week in review, {monday:%b} {monday.day} to {sunday:%b} {sunday.day}"
    return f"Scouting journal, {day:%a} {day:%b} {day.day}"


# Database helpers ----------------------------------------------------------------------------------------


async def is_paused(conn: AsyncConnection) -> bool:
    """Return True when journal.paused is true. A bad value counts as paused (fail closed)."""
    cur = await conn.execute("SELECT value FROM ops.setting WHERE key = %s", (PAUSED_KEY,))
    row = await cur.fetchone()
    if row is None:
        return False
    value = row[0]
    if isinstance(value, bool):
        return value
    log.warning("The setting %s is not true or false. The journal stays paused.", PAUSED_KEY)
    return True


async def done_exists(conn: AsyncConnection, kind: str, key: str) -> bool:
    cur = await conn.execute(
        "SELECT 1 FROM core.journal_entry WHERE kind = %s AND period_key = %s AND state = 'done'", (kind, key)
    )
    return await cur.fetchone() is not None


async def last_daily_end(conn: AsyncConnection) -> datetime | None:
    cur = await conn.execute(
        "SELECT max(period_end) FROM core.journal_entry WHERE kind = 'daily' AND state = 'done'"
    )
    row = await cur.fetchone()
    return row[0] if row else None


async def daily_since(conn: AsyncConnection, now: datetime) -> datetime:
    return await last_daily_end(conn) or (now - FIRST_LOOKBACK)


async def failed_attempts(conn: AsyncConnection, kind: str, key: str) -> tuple[int, datetime | None]:
    cur = await conn.execute(
        "SELECT count(*), max(created_at) FROM core.journal_entry"
        " WHERE kind = %s AND period_key = %s AND state = 'failed'",
        (kind, key),
    )
    row = await cur.fetchone()
    return (int(row[0]), row[1]) if row else (0, None)


async def write_failed(
    conn: AsyncConnection,
    kind: str,
    key: str,
    start: datetime,
    end: datetime,
    error: str,
    *,
    inputs: dict[str, Any] | None = None,
    model: str | None = None,
    usage_id: int | None = None,
    stats: dict[str, Any] | None = None,
) -> int:
    cur = await conn.execute(
        """
        INSERT INTO core.journal_entry (kind, period_key, period_start, period_end, state, model, inputs,
                                        stats, usage_id, error)
        VALUES (%s, %s, %s, %s, 'failed', %s, %s, %s, %s, %s)
        RETURNING id
        """,
        (kind, key, start, end, model, Jsonb(inputs or {}), Jsonb(stats or {}), usage_id, error[:1000]),
    )
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def journal_thread_id(conn: AsyncConnection) -> int:
    cur = await conn.execute("SELECT id FROM core.chat_thread WHERE kind = 'journal'")
    row = await cur.fetchone()
    if row is None:
        raise RuntimeError("The thread 'Scouting journal' does not exist. Apply the CH-1 migration.")
    return int(row[0])


def _safe_error(exc: BaseException) -> str:
    """Return an error text for the entry. Only Scout error types give their message."""
    from scout.egress.anthropic_sdk import ClaudeApiError

    if isinstance(exc, ClaudeApiError | budget.CapReached | jr.JournalOutputError | ClaudeKeyMissing):
        return str(exc)
    module = type(exc).__module__
    if module.startswith("scout."):
        return f"{type(exc).__name__}: {exc}"[:500]
    return f"The request failed with {type(exc).__name__}."


# One run -------------------------------------------------------------------------------------------------


async def run_journal(
    pool: AsyncConnectionPool,
    call: ClaudeCall,
    *,
    kind: str = "daily",
    now: datetime | None = None,
    system_prompt: str | None = None,
) -> JournalReport:
    """Run the journal of one period. Return the report. The pool must give autocommit connections."""
    now = now or datetime.now(UTC)
    today = local_now(now).date()
    key = period_key(kind, today)
    async with pool.connection() as lock_conn:
        cur = await lock_conn.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_ID,))
        row = await cur.fetchone()
        if not (row and row[0]):
            return JournalReport(kind, key, "busy")
        try:
            return await _run_locked(pool, call, kind, key, today, now, system_prompt)
        finally:
            await lock_conn.execute("SELECT pg_advisory_unlock(%s)", (LOCK_ID,))


async def _run_locked(
    pool: AsyncConnectionPool,
    call: ClaudeCall,
    kind: str,
    key: str,
    today: date,
    now: datetime,
    system_prompt: str | None,
) -> JournalReport:
    async with pool.connection() as conn:
        if await is_paused(conn):
            return JournalReport(kind, key, "paused")
        if await done_exists(conn, kind, key):
            return JournalReport(kind, key, "duplicate")
        if kind == "daily":
            inp = await jr.collect_daily(conn, await daily_since(conn, now), now)
        else:
            monday, _ = jr.week_bounds(today)
            start = datetime.combine(monday, time(0), LOCAL_TZ)
            inp = await jr.collect_weekly(conn, today, start, now)
        if inp.is_empty:
            return JournalReport(kind, key, "no_input")
        request = jr.build_request(inp, system_prompt)
        estimate = budget.estimate_usd(jr.ESTIMATE_MODELS, jr.request_chars(request), jr.MAX_TOKENS)
        inputs = inp.summary_of_inputs()
        try:
            await budget.require_room(conn, CAP_KEY, estimate, now=now)
        except budget.CapReached as exc:
            log.warning("The journal did not run: %s", exc)
            eid = await write_failed(
                conn, kind, key, inp.period_start, inp.period_end, str(exc), inputs=inputs
            )
            return JournalReport(kind, key, "cap_reached", entry_id=eid, error=str(exc))

    log.info("The journal %s %s sends one request with %s.", kind, key, inp.counts())
    try:
        message = await call(request)
    except Exception as exc:  # noqa: BLE001 - each failure becomes a failed entry.
        error = _safe_error(exc)
        log.warning("The journal request of %s %s failed: %s", kind, key, error)
        async with pool.connection() as conn:
            eid = await write_failed(conn, kind, key, inp.period_start, inp.period_end, error, inputs=inputs)
        return JournalReport(kind, key, "failed", entry_id=eid, error=error)

    async with pool.connection() as conn:
        # The usage rows commit at once. The cost counts also when a later step fails.
        usage = await budget.record_message_usage(conn, FEATURE, message, effort=jr.EFFORT)
        usage_ids = [u.id for u in usage]
        model = jr.response_model(message)
        stats: dict[str, Any] = {"usage_ids": usage_ids, "cost_usd": str(sum(u.cost_usd for u in usage))}
        try:
            out = jr.validate_output(jr.parse_response(message), inp)
        except jr.JournalOutputError as exc:
            eid = await write_failed(
                conn,
                kind,
                key,
                inp.period_start,
                inp.period_end,
                str(exc),
                inputs=inputs,
                model=model,
                usage_id=usage_ids[-1],
                stats=stats,
            )
            log.warning("The journal output of %s %s is not usable: %s", kind, key, exc)
            return JournalReport(kind, key, "failed", entry_id=eid, usage_ids=usage_ids, error=str(exc))
        stats["dropped"] = out.dropped
        try:
            async with conn.transaction():
                report = await _write_entry(conn, kind, key, today, inp, out, model, usage_ids, stats)
        except errors.UniqueViolation:
            # Another run wrote the entry of this period first. This run adds nothing.
            return JournalReport(kind, key, "duplicate", usage_ids=usage_ids)
    log.info("The journal %s %s is done: entry %s, stats %s.", kind, key, report.entry_id, report.stats)
    return report


async def _write_entry(
    conn: AsyncConnection,
    kind: str,
    key: str,
    today: date,
    inp: jr.JournalInput,
    out: jr.ValidatedOutput,
    model: str,
    usage_ids: list[int],
    stats: dict[str, Any],
) -> JournalReport:
    cur = await conn.execute(
        """
        INSERT INTO core.journal_entry (kind, period_key, period_start, period_end, state, model, summary,
                                        inputs, stats, usage_id)
        VALUES (%s, %s, %s, %s, 'done', %s, %s, %s, %s, %s)
        RETURNING id
        """,
        (
            kind,
            key,
            inp.period_start,
            inp.period_end,
            model,
            Jsonb(out.summary),
            Jsonb(inp.summary_of_inputs()),
            Jsonb(stats),
            usage_ids[-1],
        ),
    )
    row = await cur.fetchone()
    assert row is not None
    entry_id = int(row[0])
    if kind == "daily":
        applied = await preferences.apply_updates(
            conn, out.updates, journal_entry_id=entry_id, actor=f"journal:{entry_id}"
        )
        stats["profile"] = applied.as_dict()
    body, chips = jr.render_message(out.summary, inp, entry_title(kind, today))
    thread_id = await journal_thread_id(conn)
    cur = await conn.execute(
        """
        INSERT INTO core.chat_message (thread_id, author_kind, kind, body, refs, state, model)
        VALUES (%s, 'ai', 'text', %s, %s, 'done', %s)
        RETURNING id, created_at
        """,
        (thread_id, body, Jsonb(chips), model),
    )
    msg = await cur.fetchone()
    assert msg is not None
    message_id = int(msg[0])
    await conn.execute("UPDATE core.chat_thread SET last_message_at = %s WHERE id = %s", (msg[1], thread_id))
    await conn.execute(
        "UPDATE core.journal_entry SET message_id = %s, stats = %s WHERE id = %s",
        (message_id, Jsonb(stats), entry_id),
    )
    return JournalReport(
        kind, key, "done", entry_id=entry_id, message_id=message_id, usage_ids=usage_ids, stats=stats
    )


# Schedule ------------------------------------------------------------------------------------------------


async def _may_retry(conn: AsyncConnection, kind: str, key: str, now: datetime) -> bool:
    count, last = await failed_attempts(conn, kind, key)
    if count >= MAX_FAILED_PER_PERIOD:
        return False
    return last is None or now - last >= RETRY_WAIT


async def due_kinds(conn: AsyncConnection, now: datetime) -> list[str]:
    """Return the journal kinds that the tick must queue now."""
    local = local_now(now)
    if local.time() < RUN_AT or await is_paused(conn):
        return []
    today = local.date()
    out: list[str] = []
    daily_waits = False
    dkey = daily_key(today)
    if not await done_exists(conn, "daily", dkey):
        if await jr.has_new_inputs(conn, await daily_since(conn, now), now):
            daily_waits = True
            if await _may_retry(conn, "daily", dkey, now):
                out.append("daily")
    if local.weekday() == 6 and not daily_waits:
        wkey = weekly_key(today)
        if not await done_exists(conn, "weekly", wkey) and await _may_retry(conn, "weekly", wkey, now):
            first, last = jr.week_bounds(today)
            cur = await conn.execute(
                "SELECT 1 FROM core.journal_entry WHERE kind = 'daily' AND state = 'done'"
                " AND period_key >= %s AND period_key <= %s LIMIT 1",
                (first.isoformat(), last.isoformat()),
            )
            if await cur.fetchone() is not None:
                out.append("weekly")
    return out


async def defer_journal(app: procrastinate.App, kind: str) -> int | None:
    """Queue one journal run. Return the job id, or None when the same run waits in the queue."""
    task = app.configure_task(TASK, queue=QUEUE_DEFAULT, lock="journal", queueing_lock=f"journal:{kind}")
    try:
        return await task.defer_async(kind=kind)
    except AlreadyEnqueued:
        return None


async def journal_tick(
    pool: AsyncConnectionPool, app: procrastinate.App, *, now: datetime | None = None
) -> list[str]:
    """Queue the due journal runs. Return the queued kinds."""
    now = now or datetime.now(UTC)
    async with pool.connection() as conn:
        kinds = await due_kinds(conn, now)
    queued = []
    for kind in kinds:
        if await defer_journal(app, kind) is not None:
            queued.append(kind)
            log.info("The journal tick queued the %s run.", kind)
    return queued


# Task ----------------------------------------------------------------------------------------------------


async def journal_task(context: procrastinate.JobContext, *, kind: str = "daily") -> dict[str, Any]:
    """Run the journal in the worker. The egress client and the key file come from the worker."""
    from scout.jobs.tasks import DEPS_KEY, WorkerDeps

    deps = (context.additional_context or {}).get(DEPS_KEY)
    if not isinstance(deps, WorkerDeps):
        raise RuntimeError(
            "The job context has no worker dependencies. Only the Scout worker can run this task."
        )
    now = datetime.now(UTC)
    try:
        if deps.egress is None:
            raise ClaudeKeyMissing("The worker has no egress client. The journal cannot send its request.")
        api_key = read_api_key()
    except ClaudeKeyMissing as exc:
        key = period_key(kind, local_now(now).date())
        log.error("The journal did not run: %s", exc)
        async with deps.pool.connection() as conn:
            await write_failed(conn, kind, key, now, now, str(exc))
        return JournalReport(kind, key, "failed", error=str(exc)).as_dict()
    report = await run_journal(deps.pool, egress_call(deps.egress, api_key=api_key), kind=kind, now=now)
    return report.as_dict()


def register_journal_tasks(bp: procrastinate.Blueprint) -> None:
    """Add the journal task to the blueprint of the Scout tasks (scout/scout/jobs/tasks.py)."""
    bp.task(name=TASK_NAME, pass_context=True, queue=QUEUE_DEFAULT)(journal_task)


# Owner commands ------------------------------------------------------------------------------------------


async def _cli(args: argparse.Namespace) -> int:
    from scout.egress.http import worker_egress
    from scout.jobs.config import load_worker_settings

    settings = load_worker_settings()
    pool = AsyncConnectionPool(
        settings.conninfo("scout-journal-cli"),
        kwargs={"autocommit": True},
        min_size=1,
        max_size=3,
        open=False,
    )
    await pool.open(wait=True, timeout=30)
    kind = "weekly" if args.weekly else "daily"
    try:
        now = datetime.now(UTC)
        if args.command == "inputs":
            async with pool.connection() as conn:
                if kind == "daily":
                    inp = await jr.collect_daily(conn, await daily_since(conn, now), now)
                else:
                    today = local_now(now).date()
                    inp = await jr.collect_weekly(conn, today, now, now)
                request = jr.build_request(inp)
                estimate = budget.estimate_usd(jr.ESTIMATE_MODELS, jr.request_chars(request), jr.MAX_TOKENS)
                status = await budget.cap_status(conn, CAP_KEY, now=now)
            print(
                json.dumps(
                    {
                        "kind": kind,
                        "counts": inp.counts(),
                        "truncated": inp.truncated,
                        "estimate_usd": str(estimate),
                        "cap_usd": str(status.limit),
                        "spent_usd": str(status.spent),
                    },
                    indent=2,
                )
            )
            return 0
        egress = worker_egress(pool)
        try:
            call = egress_call(egress, api_key=read_api_key())
            report = await run_journal(pool, call, kind=kind, now=now)
        finally:
            await egress.aclose()
        print(json.dumps(report.as_dict(), indent=2, default=str))
        return 0 if report.status in ("done", "no_input", "duplicate") else 1
    finally:
        await pool.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m scout.jobs.journal", description="Scouting journal job.")
    parser.add_argument(
        "command", choices=("inputs", "run"), help="inputs: counts only. run: one paid request."
    )
    parser.add_argument("--weekly", action="store_true", help="Use the week in review instead of the day.")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return asyncio.run(_cli(args))


if __name__ == "__main__":
    sys.exit(main())
