"""Run lifecycle of the connector framework (proposal-data-first.md section 3.6).

Rules:
1. The framework creates the jobs.run row and takes a session advisory lock on the run in one transaction.
   The lock lives as long as the database session of the run. A crash of the worker ends the session.
2. The framework checks the global pause and the provider switches before the first request.
   A refused run ends with outcome "blocked" and sends 0 requests.
3. A pull run has two phases. First it fetches each request of the plan. It writes the raw records of
   each page in a short transaction of its own on a second pool connection. A request costs credits,
   so a run that stops later keeps these raw records (proposal section 3.4 rule 4).
   Then normalize, the sinks, the parse results and the final "ok" row are one data transaction.
   A run that stops before the end (block, error, timeout, worker stop, crash) keeps no canonical row.
   A raw record that normalize() did not read has parse_status 'skipped' and raw_store.NOT_PARSED_TEXT.
4. recover_interrupted_runs() finds each unfinished run with no lock holder. It sets outcome "error".
   A new run of the same connector starts from the plan again. It never continues an old run.
   It finds the kept raw records with the same hash, adds no raw row and runs normalize() on them.
5. A reprocess run reads the stored raw records and runs normalize again. It sends 0 requests.
6. Connector.prepare() runs first in the data transaction of each run. It reads the state for normalize().
   The data transaction writes no raw.record row until each fetch is done. Thus the raw writes on the
   second connection never wait for a row lock of the data transaction of the same run.
   The raw writes use ctx.seen_at, the now() of the data transaction, as the sighting time.
   Thus a reprocess run finds the same sighting time as the pull run and moves no last_seen_at.
7. normalize() raises SkipRecord for a valid record that the connector does not keep.
   The raw record then gets parse_status 'skipped' and the reason in parse_error.
8. Connector.finish() runs after the last item of a pull run, in the same data transaction (L7 reconcile).
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from scout.ingest.connector import AreaRef, Connector, RawItem, RejectRecord, SkipRecord
from scout.ingest.context import RunContext, RunCounters
from scout.ingest.gate import EgressClient, GatedHttp
from scout.ingest.provider_state import SendRefused, check_can_send
from scout.ingest.raw_store import set_parse_result, store_raw
from scout.ingest.sinks import get_sink

log = logging.getLogger(__name__)

# First key of the two-key advisory lock of a run. The text "SCR1" as a 32-bit number.
# Work package L3 uses one-key advisory locks for the hosts. One-key and two-key locks never collide.
RUN_LOCK_NS = 0x53435231
NOTIFY_CHANNEL = "scout_jobs"
MAX_ERROR_TEXT = 500
INTERRUPTED_TEXT = (
    "The run stopped before the end (worker stop or crash). The run kept the raw records of the fetched "
    "pages and no canonical row. The next run starts from the plan again."
)
NO_CANONICAL_TEXT = "The run kept the raw records of the fetched pages and no canonical row."


def run_lock_key(run_id: int) -> int:
    """Return the second key of the advisory lock of a run (a positive 32-bit number)."""
    return run_id % 2147483647


@dataclass(frozen=True)
class RunResult:
    """Result of one run."""

    run_id: int
    outcome: str
    error: str | None
    counters: RunCounters
    complete_pull: bool
    requests_made: int


class RunError(RuntimeError):
    """The run ended with outcome "error" or "timeout". The jobs.run row holds the reason."""

    def __init__(self, result: RunResult) -> None:
        super().__init__(f"Run {result.run_id} ended with outcome {result.outcome}: {result.error}")
        self.result = result


def _error_text(exc: BaseException) -> str:
    text = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
    return text[:MAX_ERROR_TEXT]


async def _source_id(conn: AsyncConnection, slug: str) -> int | None:
    cur = await conn.execute("SELECT id FROM core.source WHERE slug = %s", (slug,))
    row = await cur.fetchone()
    return None if row is None else int(row[0])


async def _area(conn: AsyncConnection, area_id: int) -> AreaRef | None:
    cur = await conn.execute("SELECT id, slug, name, region FROM core.area WHERE id = %s", (area_id,))
    row = await cur.fetchone()
    return None if row is None else AreaRef(id=row[0], slug=row[1], name=row[2], region=row[3])


async def _finish(
    conn: AsyncConnection, ctx: RunContext, outcome: str, error: str | None, *, keep_counts: bool
) -> None:
    """Write the end of the run and send a NOTIFY. Inside a transaction, the NOTIFY leaves at the commit.

    keep_counts=False writes only the raw counts of the committed pages (ctx.raw_counts).
    """
    c = ctx.counters if keep_counts else ctx.raw_counts
    await conn.execute(
        """
        UPDATE jobs.run
           SET finished_at = now(), outcome = %s, error = %s, complete_pull = %s,
               records_seen = %s, records_changed = %s, rows_created = %s, rows_updated = %s, rejects = %s
         WHERE id = %s
        """,
        (
            outcome,
            error,
            ctx.complete_pull and outcome == "ok",
            c.records_seen,
            c.records_changed,
            c.rows_created,
            c.rows_updated,
            c.rejects,
            ctx.run_id,
        ),
    )
    payload = json.dumps({"type": "run_finished", "run_id": ctx.run_id, "outcome": outcome})
    await conn.execute("SELECT pg_notify(%s, %s)", (NOTIFY_CHANNEL, payload))


async def _apply_item(
    conn: AsyncConnection, connector: Connector, ctx: RunContext, item: RawItem, raw_id: int
) -> None:
    """Run normalize() on one item and give each candidate to its sink."""
    try:
        candidates = list(connector.normalize(item))
    except RejectRecord as exc:
        ctx.counters.rejects += 1
        await set_parse_result(conn, raw_id, status="reject", error=exc.reason[:MAX_ERROR_TEXT])
        return
    except SkipRecord as exc:
        await set_parse_result(conn, raw_id, status="skipped", error=exc.reason[:MAX_ERROR_TEXT])
        return
    first: tuple[str, int] | None = None
    for candidate in candidates:
        result = await get_sink(candidate.entity_type, ctx.connector_key).apply(conn, ctx, candidate, raw_id)
        ctx.counters.rows_created += int(result.created)
        ctx.counters.rows_updated += int(result.updated)
        if first is None and result.entity_id is not None:
            first = (candidate.entity_type, result.entity_id)
    await set_parse_result(
        conn,
        raw_id,
        status="ok" if candidates else "skipped",
        entity_type=first[0] if first else None,
        entity_id=first[1] if first else None,
    )


async def _store_page(
    pool: AsyncConnectionPool, ctx: RunContext, items: Iterable[RawItem]
) -> list[tuple[RawItem, int]]:
    """Write the raw records of one fetched page in one short transaction. Return each item with its id.

    The function uses a second pool connection. The commit keeps the records also when the run stops later.
    """
    stored_items: list[tuple[RawItem, int]] = []
    seen = changed = 0
    async with pool.connection() as raw_conn, raw_conn.transaction():
        for item in items:
            stored = await store_raw(
                raw_conn, source_id=ctx.source_id, run_id=ctx.run_id, item=item, seen_at=ctx.seen_at
            )
            seen += 1
            changed += int(stored.created or stored.changed)
            stored_items.append((item, stored.id))
    # Count only after the commit. A rolled back page adds no count.
    for counters in (ctx.counters, ctx.raw_counts):
        counters.records_seen += seen
        counters.records_changed += changed
    return stored_items


async def _pull(
    conn: AsyncConnection, pool: AsyncConnectionPool, connector: Connector, ctx: RunContext
) -> None:
    """Phase 1: fetch each request and commit its raw records. Phase 2: normalize in the data transaction.

    The run keeps each fetched item in memory until phase 2.
    """
    fetched: list[tuple[RawItem, int]] = []
    for request in connector.plan(ctx.area, ctx.params):
        items = list(await connector.fetch(ctx, request))
        fetched.extend(await _store_page(pool, ctx, items))
    for item, raw_id in fetched:
        await _apply_item(conn, connector, ctx, item, raw_id)


async def _reprocess(conn: AsyncConnection, connector: Connector, ctx: RunContext) -> None:
    async with conn.cursor(name=f"reprocess_{ctx.run_id}") as cur:
        await cur.execute(
            """
            SELECT id, external_id, payload, payload_text, source_url FROM raw.record
             WHERE source_id = %s AND is_current ORDER BY id
            """,
            (ctx.source_id,),
        )
        async for raw_id, external_id, payload, payload_text, source_url in cur:
            ctx.counters.records_seen += 1
            item = RawItem(
                external_id=external_id, payload=payload, payload_text=payload_text, source_url=source_url
            )
            await _apply_item(conn, connector, ctx, item, raw_id)


async def execute_run(
    pool: AsyncConnectionPool,
    connector: Connector,
    *,
    reprocess: bool = False,
    area_id: int | None = None,
    schedule_id: int | None = None,
    requested_by: str = "schedule",
    params: Mapping[str, Any] | None = None,
    egress: EgressClient | None = None,
) -> RunResult:
    """Run one connector. Return the result. Raise RunError for outcome "error" or "timeout".

    The pool must give autocommit connections. A refused run (global pause, disabled, paused, blocked)
    returns outcome "blocked" and does not raise.
    """
    kind = "reprocess" if reprocess else connector.run_kind
    async with pool.connection() as conn:
        source_id = await _source_id(conn, connector.source_slug)
        area = await _area(conn, area_id) if area_id is not None else None
        async with conn.transaction():
            cur = await conn.execute(
                """
                INSERT INTO jobs.run (source_id, schedule_id, area_id, kind, requested_by)
                VALUES (%s, %s, %s, %s, %s) RETURNING id
                """,
                (source_id, schedule_id, area_id, kind, requested_by),
            )
            row = await cur.fetchone()
            assert row is not None
            run_id = int(row[0])
            await conn.execute("SELECT pg_advisory_lock(%s, %s)", (RUN_LOCK_NS, run_lock_key(run_id)))
        ctx = RunContext(
            run_id=run_id,
            run_kind=kind,
            source_id=source_id or 0,
            connector_key=connector.key,
            provider_key=connector.provider_key,
            area=area,
            params=dict(params or {}),
            http=GatedHttp(
                pool,
                provider_key=connector.provider_key,
                run_id=run_id,
                client=egress,
                network_allowed=not reprocess and connector.provider_key is not None,
            ),
        )
        try:
            return await _run_body(conn, pool, connector, ctx, reprocess=reprocess, area_id=area_id)
        finally:
            try:
                await asyncio.shield(
                    conn.execute("SELECT pg_advisory_unlock(%s, %s)", (RUN_LOCK_NS, run_lock_key(run_id)))
                )
            except Exception:  # noqa: BLE001 - a broken session ends the lock too.
                log.warning(
                    "The worker could not release the lock of run %s. The session end releases it.", run_id
                )


async def _run_body(
    conn: AsyncConnection,
    pool: AsyncConnectionPool,
    connector: Connector,
    ctx: RunContext,
    *,
    reprocess: bool,
    area_id: int | None,
) -> RunResult:
    def result(outcome: str, error: str | None) -> RunResult:
        return RunResult(
            run_id=ctx.run_id,
            outcome=outcome,
            error=error,
            counters=ctx.counters,
            complete_pull=ctx.complete_pull and outcome == "ok",
            requests_made=ctx.http.requests_made,
        )

    timeout = asyncio.timeout(connector.max_duration_s)
    try:
        if ctx.source_id == 0:
            raise LookupError(f"The source {connector.source_slug!r} does not exist in core.source.")
        if area_id is not None and ctx.area is None:
            raise LookupError(f"The area {area_id} does not exist in core.area.")
        if not reprocess and connector.provider_key is not None:
            await check_can_send(conn, connector.provider_key)
        async with timeout:
            async with conn.transaction():
                # The raw writes on the second connection use this time, not the later now() of their
                # own transaction. Else a reprocess run sees a raw record that is newer than the sighting.
                cur = await conn.execute("SELECT now()")
                now_row = await cur.fetchone()
                ctx.seen_at = now_row[0] if now_row else None
                await connector.prepare(conn, ctx)
                if reprocess:
                    await _reprocess(conn, connector, ctx)
                else:
                    await _pull(conn, pool, connector, ctx)
                    await connector.finish(conn, ctx)
                await _finish(conn, ctx, "ok", None, keep_counts=True)
        log.info(
            "Run %s of %s ended ok: %s records, %s changed, %s rejects, %s requests.",
            ctx.run_id,
            connector.key,
            ctx.counters.records_seen,
            ctx.counters.records_changed,
            ctx.counters.rejects,
            ctx.http.requests_made,
        )
        return result("ok", None)
    except SendRefused as exc:
        await asyncio.shield(_finish(conn, ctx, exc.outcome, exc.reason[:MAX_ERROR_TEXT], keep_counts=False))
        log.warning("Run %s of %s stopped: %s", ctx.run_id, connector.key, exc.reason)
        return result(exc.outcome, exc.reason)
    except TimeoutError as exc:
        if not timeout.expired():
            text = _error_text(exc)
            await asyncio.shield(_finish(conn, ctx, "error", text, keep_counts=False))
            raise RunError(result("error", text)) from exc
        text = f"The run took more than {connector.max_duration_s:.0f} s. {NO_CANONICAL_TEXT}"
        await asyncio.shield(_finish(conn, ctx, "timeout", text, keep_counts=False))
        log.error("Run %s of %s: %s", ctx.run_id, connector.key, text)
        raise RunError(result("timeout", text)) from exc
    except asyncio.CancelledError:
        await asyncio.shield(_finish(conn, ctx, "error", INTERRUPTED_TEXT, keep_counts=False))
        log.error("Run %s of %s: %s", ctx.run_id, connector.key, INTERRUPTED_TEXT)
        raise
    except Exception as exc:
        text = _error_text(exc)
        await asyncio.shield(_finish(conn, ctx, "error", text, keep_counts=False))
        log.exception("Run %s of %s ended with an error. %s", ctx.run_id, connector.key, NO_CANONICAL_TEXT)
        raise RunError(result("error", text)) from exc


async def recover_interrupted_runs(pool: AsyncConnectionPool) -> list[int]:
    """Set outcome "error" on each unfinished run that no live session holds. Return the run ids.

    A live run holds its advisory lock.
    pg_try_advisory_lock() succeeds only when the session of the run ended.
    """
    recovered: list[int] = []
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT id FROM jobs.run WHERE finished_at IS NULL ORDER BY id")
        run_ids = [int(r[0]) for r in await cur.fetchall()]
        for run_id in run_ids:
            key = run_lock_key(run_id)
            cur = await conn.execute("SELECT pg_try_advisory_lock(%s, %s)", (RUN_LOCK_NS, key))
            got = await cur.fetchone()
            if not got or not got[0]:
                continue
            try:
                cur = await conn.execute(
                    """
                    UPDATE jobs.run
                       SET finished_at = now(), outcome = 'error', error = %s, complete_pull = false
                     WHERE id = %s AND finished_at IS NULL
                    RETURNING id
                    """,
                    (INTERRUPTED_TEXT, run_id),
                )
                if await cur.fetchone():
                    recovered.append(run_id)
                    payload = json.dumps({"type": "run_finished", "run_id": run_id, "outcome": "error"})
                    await conn.execute("SELECT pg_notify(%s, %s)", (NOTIFY_CHANNEL, payload))
            finally:
                await conn.execute("SELECT pg_advisory_unlock(%s, %s)", (RUN_LOCK_NS, key))
    if recovered:
        log.warning("The worker set outcome error on %s interrupted runs: %s", len(recovered), recovered)
    return recovered
