"""Worker process tests (work package W-01): queues, reserved slot, heartbeat, scheduler, recovery.

The tests start the real WorkerRuntime against the test database as scout_worker, with short intervals.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import procrastinate
import psycopg
import pytest

from scout.ingest.provider_state import GLOBAL_PAUSE_KEY
from scout.jobs import health
from scout.jobs.kinds import register_schedule_kind, unregister_schedule_kind
from scout.jobs.queue import make_app
from scout.jobs.runtime import RuntimeOptions, WorkerRuntime
from scout.jobs.scheduler import schedule_tick
from scout.jobs.tasks import defer_connector_run
from tests.jobs import fakes


async def long_job(seconds: float) -> None:
    await asyncio.sleep(seconds)


async def report_job() -> str:
    return "done"


def make_test_blueprint() -> procrastinate.Blueprint:
    """Test tasks. The runtime adds them with the namespace "test0"."""
    bp = procrastinate.Blueprint()
    bp.task(name="long_job")(long_job)
    bp.task(name="report_job")(report_job)
    return bp


def one(conn: psycopg.Connection, query: str, *args: object) -> Any:
    row = conn.execute(query, args).fetchone()  # type: ignore[arg-type]
    assert row is not None
    return row[0]


async def run_worker(
    dsn: str,
    body: Callable[[WorkerRuntime], Awaitable[Any]],
    *,
    egress_responses: list[fakes.FakeResponse] | None = None,
    **options: Any,
) -> Any:
    """Start a WorkerRuntime, run body, then stop the runtime and wait for the end."""
    opts = RuntimeOptions(blueprints=[make_test_blueprint], shutdown_grace_s=1.0, **options)
    egress_pool = fakes.worker_pool(dsn, max_size=2)
    await egress_pool.open(wait=True)
    runtime = WorkerRuntime(dsn, egress=fakes.FakeEgress(egress_pool, egress_responses), options=opts)
    stop = asyncio.Event()
    task = asyncio.create_task(runtime.run(stop))
    try:
        await asyncio.wait_for(runtime.ready.wait(), timeout=60)
        return await body(runtime)
    finally:
        stop.set()
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=60)
        await egress_pool.close()


async def wait_until(check: Callable[[], bool], timeout: float = 30.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not check():
        assert asyncio.get_running_loop().time() < deadline, "The condition did not become true in time."
        await asyncio.sleep(0.1)


def status_counts(conn: psycopg.Connection, task: str) -> dict[str, int]:
    rows = conn.execute(
        "SELECT status::text, count(*) FROM jobs.procrastinate_jobs WHERE task_name = %s GROUP BY 1", (task,)
    ).fetchall()
    return {s: int(n) for s, n in rows}


def test_report_job_starts_within_5_s_while_long_jobs_run(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    """The queue "interactive" has its reserved slots. A long job never takes one."""

    async def body(rt: WorkerRuntime) -> float:
        assert rt.app is not None
        long_task = rt.app.configure_task("test0:long_job", queue="default")
        # Three long jobs for two default slots. The third waits. It does not take an interactive slot.
        for _ in range(3):
            await long_task.defer_async(seconds=30)
        await wait_until(lambda: status_counts(superuser, "test0:long_job").get("doing", 0) == 2)
        await asyncio.sleep(1.5)
        assert status_counts(superuser, "test0:long_job") == {"doing": 2, "todo": 1}
        job_id = await rt.app.configure_task("test0:report_job", queue="interactive").defer_async()
        await wait_until(
            lambda: status_counts(superuser, "test0:report_job").get("succeeded", 0) == 1, timeout=10
        )
        delay = one(
            superuser,
            """
            SELECT extract(epoch FROM s.at - d.at)
              FROM jobs.procrastinate_events d JOIN jobs.procrastinate_events s USING (job_id)
             WHERE job_id = %s AND d.type = 'deferred' AND s.type = 'started'
            """,
            job_id,
        )
        assert status_counts(superuser, "test0:long_job") == {"doing": 2, "todo": 1}
        return float(delay)

    delay = asyncio.run(run_worker(db["worker"], body, default_concurrency=2))
    assert delay < 5.0, f"The report job started after {delay:.2f} s."


def test_heartbeat_row_each_interval(
    db: dict[str, str], superuser: psycopg.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    alive = tmp_path / "alive"
    monkeypatch.setenv("SCOUT_WORKER_ALIVE_FILE", str(alive))

    async def body(rt: WorkerRuntime) -> str:
        # The first heartbeat is written before the queues start.
        assert one(superuser, "SELECT count(*) FROM jobs.worker_heartbeat") >= 1
        await asyncio.sleep(2.2)
        return rt.ident.instance

    instance = asyncio.run(run_worker(db["worker"], body, heartbeat_interval_s=0.5))
    rows = superuser.execute(
        "SELECT instance, global_pause, version, pid FROM jobs.worker_heartbeat ORDER BY at"
    ).fetchall()
    assert len(rows) >= 4
    assert {r[0] for r in rows} == {instance}
    assert all(r[1] is True for r in rows)
    gaps = superuser.execute(
        "SELECT extract(epoch FROM at - lag(at) OVER (ORDER BY at)) "
        "FROM jobs.worker_heartbeat ORDER BY at OFFSET 1"
    ).fetchall()
    # The heartbeat keeps a fixed time grid. After a slow step the next beat comes sooner, so one gap can
    # be short.
    # Each gap is under 1.5 s, and the mean gap stays near the interval.
    values = [float(g[0]) for g in gaps]
    assert all(0.05 < v < 1.5 for v in values), gaps
    assert 0.35 < sum(values) / len(values) < 0.8, gaps
    assert alive.exists()
    assert health.check()[0] is True
    # Old rows go away. Rows of the last 7 days stay.
    superuser.execute(
        "UPDATE jobs.worker_heartbeat SET at = now() - interval '8 days' "
        "WHERE id = (SELECT min(id) FROM jobs.worker_heartbeat)"
    )
    n = one(superuser, "SELECT count(*) FROM jobs.worker_heartbeat")
    asyncio.run(run_worker(db["worker"], lambda rt: asyncio.sleep(0), heartbeat_interval_s=60))
    assert (
        one(superuser, "SELECT count(*) FROM jobs.worker_heartbeat") == n
    )  # one old row out, one new row in


def test_connector_job_through_the_queue(db: dict[str, str], superuser: psycopg.Connection) -> None:
    """A deferred connector run runs in the worker with the egress client and writes its run row."""
    superuser.execute("UPDATE jobs.provider SET enabled = true WHERE key = %s", (fakes.PROVIDER,))
    superuser.execute("UPDATE ops.setting SET value = 'false' WHERE key = %s", (GLOBAL_PAUSE_KEY,))

    async def body(rt: WorkerRuntime) -> None:
        assert rt.app is not None
        job = await defer_connector_run(rt.app, "w01-pages", requested_by="user:1", params={"pages": 1})
        assert job is not None
        await wait_until(lambda: status_counts(superuser, "scout:connector.run").get("succeeded", 0) == 1)
        job = await defer_connector_run(rt.app, "w01-pages", reprocess=True, requested_by="user:1")
        await wait_until(
            lambda: status_counts(superuser, "scout:connector.reprocess").get("succeeded", 0) == 1
        )

    asyncio.run(
        run_worker(db["worker"], body, egress_responses=[fakes.page({"id": "q", "value": 1}, complete=True)])
    )
    runs = superuser.execute(
        "SELECT kind, outcome, requested_by, requests_made FROM jobs.run ORDER BY id"
    ).fetchall()
    assert runs == [("pull", "ok", "user:1", 1), ("reprocess", "ok", "user:1", 0)]
    assert (
        one(
            superuser,
            "SELECT queue_name FROM jobs.procrastinate_jobs WHERE task_name = 'scout:connector.run'",
        )
        == "default"
    )


def test_scheduler(db: dict[str, str], superuser: psycopg.Connection) -> None:
    superuser.execute("UPDATE ops.setting SET value = 'false' WHERE key = %s", (GLOBAL_PAUSE_KEY,))
    register_schedule_kind("w01.pages", "w01-pages")
    try:
        ids = {}
        for kind, enabled in (("w01.pages", True), ("w01.unknown", True)):
            ids[kind] = one(
                superuser,
                "INSERT INTO jobs.schedule (kind, provider_key, run_interval, enabled, next_due_at) "
                "VALUES (%s, %s, '1 day', %s, now() - interval '3 days') RETURNING id",
                kind,
                fakes.PROVIDER,
                enabled,
            )

        async def ticks() -> list:
            app = make_app(db["worker"])
            pool = fakes.worker_pool(db["worker"])
            await pool.open(wait=True)
            try:
                async with app.open_async():
                    out = [await schedule_tick(pool, app)]  # provider disabled: the row waits
                    superuser.execute(
                        "UPDATE jobs.provider SET enabled = true WHERE key = %s", (fakes.PROVIDER,)
                    )
                    out.append(await schedule_tick(pool, app))  # queued one time
                    out.append(await schedule_tick(pool, app))  # not due now
                    return out
            finally:
                await pool.close()

        first, second, third = asyncio.run(ticks())
        sid = ids["w01.pages"]
        assert first.queued == [] and first.skipped[sid] == "ProviderDisabled"
        assert first.skipped[ids["w01.unknown"]] == "unknown_kind"
        assert second.queued == [sid] and third.queued == []
        due, last = superuser.execute(
            "SELECT next_due_at - now(), now() - last_run_at FROM jobs.schedule WHERE id = %s", (sid,)
        ).fetchone()  # type: ignore[misc]
        # A late row gets now + run_interval. It does not start 3 jobs to catch up.
        assert timedelta(hours=23, minutes=59) < due <= timedelta(days=1)
        assert last < timedelta(minutes=1)
        jobs = superuser.execute("SELECT task_name, queue_name, args FROM jobs.procrastinate_jobs").fetchall()
        assert len(jobs) == 1
        assert jobs[0][0] == "scout:connector.run" and jobs[0][1] == "default"
        assert jobs[0][2]["schedule_id"] == sid and jobs[0][2]["connector"] == "w01-pages"
    finally:
        unregister_schedule_kind("w01.pages")


def test_stalled_queue_job_is_failed_and_its_run_ends_error(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    """A job in state "doing" of a dead worker becomes "failed". The worker does not start it again."""
    worker_id = one(
        superuser,
        "INSERT INTO jobs.procrastinate_workers (last_heartbeat) "
        "VALUES (now() - interval '1 hour') RETURNING id",
    )
    job_id = one(
        superuser,
        "INSERT INTO jobs.procrastinate_jobs (queue_name, task_name, args, status, worker_id) "
        "VALUES ('default', 'scout:connector.run', '{}', 'doing', %s) RETURNING id",
        worker_id,
    )
    run_id = one(
        superuser, "INSERT INTO jobs.run (kind, requested_by) VALUES ('pull', 'schedule') RETURNING id"
    )

    asyncio.run(run_worker(db["worker"], lambda rt: asyncio.sleep(0.5)))
    assert (
        one(superuser, "SELECT status::text FROM jobs.procrastinate_jobs WHERE id = %s", job_id) == "failed"
    )
    assert one(superuser, "SELECT outcome FROM jobs.run WHERE id = %s", run_id) == "error"
