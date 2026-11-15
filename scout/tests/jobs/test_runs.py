"""Run lifecycle of the connector framework (work package W-01).

- Raw store hash rules (proposal-data-first.md section 3.4).
- The data steps of a run are one transaction: an interrupted run ends "error" and resumes no partial state.
- The raw record of each fetched page stays (design 3.4 rule 4). Canonical rows are all or nothing.
- reprocess sends 0 requests.
"""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import psycopg
import pytest

from scout.ingest.provider_state import GLOBAL_PAUSE_KEY
from scout.ingest.raw_store import NOT_PARSED_TEXT
from scout.ingest.registry import get_connector
from scout.ingest.runner import INTERRUPTED_TEXT, RunError, execute_run, recover_interrupted_runs
from tests.jobs import fakes

SCOUT_DIR = Path(__file__).resolve().parents[2]


def one(conn: psycopg.Connection, query: str, *args: object) -> object:
    row = conn.execute(query, args).fetchone()  # type: ignore[arg-type]
    assert row is not None
    return row[0]


@pytest.fixture
def live(superuser: psycopg.Connection) -> psycopg.Connection:
    """Provider enabled and global pause off."""
    superuser.execute("UPDATE jobs.provider SET enabled = true WHERE key = %s", (fakes.PROVIDER,))
    superuser.execute("UPDATE ops.setting SET value = 'false' WHERE key = %s", (GLOBAL_PAUSE_KEY,))
    return superuser


async def _with_pool(dsn: str, fn):  # type: ignore[no-untyped-def]
    pool = fakes.worker_pool(dsn)
    await pool.open(wait=True)
    try:
        return await fn(pool)
    finally:
        await pool.close()


def run_pages(dsn: str, responses: list[fakes.FakeResponse], *, pages: int = 1, connector: str = "w01-pages"):
    async def go(pool):  # type: ignore[no-untyped-def]
        egress = fakes.FakeEgress(pool, responses)
        return await execute_run(
            pool, get_connector(connector), params={"pages": pages}, egress=egress
        ), egress

    return asyncio.run(_with_pool(dsn, go))


def test_pull_stores_raw_records_and_counts(db: dict[str, str], live: psycopg.Connection) -> None:
    items = [
        {"id": "a", "value": 1},
        {"id": "b", "value": 2},
        {"id": "c", "bad": True},
        {"id": "d", "skip": True},
    ]
    result, egress = run_pages(db["worker"], [fakes.page(*items, complete=True)])
    assert result.outcome == "ok" and result.complete_pull
    assert (result.counters.records_seen, result.counters.records_changed) == (4, 4)
    assert (result.counters.rows_created, result.counters.rejects) == (2, 1)
    run = live.execute(
        "SELECT kind, outcome, complete_pull, requests_made, records_seen, rejects, rows_created, "
        "finished_at "
        "FROM jobs.run WHERE id = %s",
        (result.run_id,),
    ).fetchone()
    assert run is not None and run[:7] == ("pull", "ok", True, 1, 4, 1, 2) and run[7] is not None
    rows = dict(
        live.execute(
            "SELECT external_id, parse_status FROM raw.record WHERE first_run_id = %s", (result.run_id,)
        ).fetchall()
    )
    assert rows == {"a": "ok", "b": "ok", "c": "reject", "d": "skipped"}
    assert one(live, "SELECT parse_error FROM raw.record WHERE external_id = 'c'") == "The test item is bad."
    assert (
        one(
            live,
            "SELECT count(*) FROM raw.record WHERE entity_type = 'ref_feature' AND entity_id IS NOT NULL",
        )
        == 2
    )


def test_raw_hash_rules(db: dict[str, str], live: psycopg.Connection) -> None:
    first, _ = run_pages(db["worker"], [fakes.page({"id": "a", "value": 1, "basis": {"v": 1}})])
    # Same hash: no new row. last_run_id moves to the new run.
    second, _ = run_pages(db["worker"], [fakes.page({"id": "a", "value": 1, "basis": {"v": 1}})])
    assert second.counters.records_changed == 0
    assert one(live, "SELECT count(*) FROM raw.record") == 1
    assert one(live, "SELECT last_run_id FROM raw.record WHERE is_current") == second.run_id
    # Other payload, same hash basis (for example a day count): no new row.
    third, _ = run_pages(db["worker"], [fakes.page({"id": "a", "value": 1, "days": 9, "basis": {"v": 1}})])
    assert third.counters.records_changed == 0 and one(live, "SELECT count(*) FROM raw.record") == 1
    # Changed hash: the old row is not current and a new row exists.
    fourth, _ = run_pages(db["worker"], [fakes.page({"id": "a", "value": 2, "basis": {"v": 2}})])
    assert fourth.counters.records_changed == 1
    rows = live.execute("SELECT first_run_id, is_current FROM raw.record ORDER BY id").fetchall()
    assert rows == [(first.run_id, False), (fourth.run_id, True)]


def test_reprocess_sends_zero_requests(db: dict[str, str], live: psycopg.Connection) -> None:
    run_pages(
        db["worker"], [fakes.page({"id": "a", "value": 1}, {"id": "b", "value": 2}, {"id": "c", "bad": True})]
    )
    ledger = one(live, "SELECT count(*) FROM jobs.request_log")
    live.execute("DELETE FROM public.w01_entity")
    # The global pause is on: reprocess reads only the database, so it still runs.
    live.execute("UPDATE ops.setting SET value = 'true' WHERE key = %s", (GLOBAL_PAUSE_KEY,))

    async def go(pool):  # type: ignore[no-untyped-def]
        egress = fakes.FakeEgress(pool, [fakes.page()])
        result = await execute_run(pool, get_connector("w01-pages"), reprocess=True, egress=egress)
        return result, egress

    result, egress = asyncio.run(_with_pool(db["worker"], go))
    assert result.outcome == "ok"
    assert egress.calls == []
    assert result.requests_made == 0
    assert one(live, "SELECT count(*) FROM jobs.request_log") == ledger
    assert one(live, "SELECT kind FROM jobs.run WHERE id = %s", result.run_id) == "reprocess"
    assert one(live, "SELECT requests_made FROM jobs.run WHERE id = %s", result.run_id) == 0
    assert (result.counters.records_seen, result.counters.rows_created, result.counters.rejects) == (3, 2, 1)
    assert one(live, "SELECT count(*) FROM public.w01_entity") == 2
    assert one(live, "SELECT count(*) FROM raw.record") == 3


def test_a_reprocess_cannot_use_the_network(db: dict[str, str], live: psycopg.Connection) -> None:
    """ctx.http of a reprocess run refuses each request before the provider check."""
    from scout.ingest.gate import GatedHttp
    from scout.ingest.provider_state import NetworkNotAllowed

    async def go(pool):  # type: ignore[no-untyped-def]
        egress = fakes.FakeEgress(pool, [fakes.page()])
        http = GatedHttp(pool, provider_key=fakes.PROVIDER, run_id=None, client=egress, network_allowed=False)
        with pytest.raises(NetworkNotAllowed):
            await http.get("https://api.w01.invalid/x")
        return egress

    assert asyncio.run(_with_pool(db["worker"], go)).calls == []


def not_parsed(conn: psycopg.Connection, run_id: object) -> list[tuple[object, ...]]:
    return conn.execute(
        "SELECT external_id, parse_status, parse_error, entity_id FROM raw.record "
        "WHERE first_run_id = %s ORDER BY external_id",
        (run_id,),
    ).fetchall()


def test_a_failed_run_keeps_raw_records_and_no_canonical_rows(
    db: dict[str, str], live: psycopg.Connection
) -> None:
    """The raw record of a fetched page cost a request. It stays. The canonical rows of the run do not."""
    fakes.STATE["fail_on_request"] = 1
    with pytest.raises(RunError) as exc:
        run_pages(db["worker"], [fakes.page({"id": "a", "value": 1})], pages=2)
    run_id = exc.value.result.run_id
    outcome, error, complete, seen, changed, created = live.execute(
        "SELECT outcome, error, complete_pull, records_seen, records_changed, rows_created "
        "FROM jobs.run WHERE id = %s",
        (run_id,),
    ).fetchone()  # type: ignore[misc]
    assert outcome == "error" and "Test failure in fetch" in error and complete is False
    assert (seen, changed, created) == (1, 1, 0)
    assert not_parsed(live, run_id) == [("a", "skipped", NOT_PARSED_TEXT, None)]
    assert one(live, "SELECT count(*) FROM public.w01_entity") == 0
    # The ledger row of the sent request stays. It is in its own transaction.
    assert one(live, "SELECT count(*) FROM jobs.request_log WHERE run_id = %s", run_id) == 1

    # The next run starts from the plan again. The same hash adds no raw row. normalize() runs on it.
    fakes.STATE["fail_on_request"] = None
    result, egress = run_pages(db["worker"], [fakes.page({"id": "a", "value": 1})], pages=2)
    assert result.outcome == "ok" and len(egress.calls) == 2
    assert result.counters.records_changed == 0
    assert one(live, "SELECT count(*) FROM raw.record") == 1
    row = live.execute("SELECT parse_status, parse_error, last_run_id FROM raw.record").fetchone()
    assert row == ("ok", None, result.run_id)
    assert one(live, "SELECT count(*) FROM public.w01_entity") == 1


def test_a_record_in_two_pages_with_a_new_hash(db: dict[str, str], live: psycopg.Connection) -> None:
    """Page 1 changes the hash of a record of page 0. The run does not wait on its own row lock."""
    result, _ = run_pages(
        db["worker"], [fakes.page({"id": "a", "value": 1}), fakes.page({"id": "a", "value": 2})], pages=2
    )
    assert result.outcome == "ok"
    assert (result.counters.records_seen, result.counters.records_changed) == (2, 2)
    rows = live.execute("SELECT is_current, parse_status FROM raw.record ORDER BY id").fetchall()
    assert rows == [(False, "ok"), (True, "ok")]
    assert one(live, "SELECT value FROM public.w01_entity WHERE external_id = 'a'") == 2


def test_timeout(db: dict[str, str], live: psycopg.Connection) -> None:
    with pytest.raises(RunError) as exc:
        run_pages(db["worker"], [fakes.page()], connector="w01-slow")
    assert exc.value.result.outcome == "timeout"
    assert one(live, "SELECT outcome FROM jobs.run WHERE id = %s", exc.value.result.run_id) == "timeout"


def test_a_cancelled_run_ends_error(db: dict[str, str], live: psycopg.Connection) -> None:
    """A worker stop cancels the job task. The run ends "error". Only the raw record of page 0 stays."""

    async def go(pool):  # type: ignore[no-untyped-def]
        started = asyncio.Event()

        async def hang() -> None:
            started.set()
            await asyncio.Event().wait()

        fakes.STATE["hang"] = hang
        egress = fakes.FakeEgress(pool, [fakes.page({"id": "a", "value": 1})])
        task = asyncio.create_task(
            execute_run(pool, get_connector("w01-pages"), params={"pages": 2}, egress=egress)
        )
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(_with_pool(db["worker"], go))
    run_id, outcome, error = live.execute("SELECT id, outcome, error FROM jobs.run").fetchone()  # type: ignore[misc]
    assert outcome == "error" and error == INTERRUPTED_TEXT
    assert not_parsed(live, run_id) == [("a", "skipped", NOT_PARSED_TEXT, None)]
    assert one(live, "SELECT count(*) FROM public.w01_entity") == 0


def test_interrupted_run_after_a_crash(db: dict[str, str], live: psycopg.Connection, tmp_path: Path) -> None:
    """A SIGKILL during a run: the run ends "error", no canonical row stays, the next run starts again."""
    ready = tmp_path / "ready"
    env = dict(os.environ, W01_CHILD_DSN=db["worker"], W01_READY_FILE=str(ready))
    child = subprocess.Popen([sys.executable, "-m", "tests.jobs.child", "hang"], cwd=SCOUT_DIR, env=env)
    try:
        deadline = time.monotonic() + 60
        while not ready.exists():
            assert child.poll() is None, "The child process stopped early."
            assert time.monotonic() < deadline, "The child process did not start the run."
            time.sleep(0.1)
        run_id = one(live, "SELECT id FROM jobs.run WHERE finished_at IS NULL")
        # A live run holds its lock. Recovery does not touch it.
        assert asyncio.run(_with_pool(db["worker"], recover_interrupted_runs)) == []
        # The raw records of page 0 are committed. The canonical rows wait for the data transaction.
        assert one(live, "SELECT count(*) FROM raw.record") == 2
        assert one(live, "SELECT count(*) FROM public.w01_entity") == 0
        child.send_signal(signal.SIGKILL)
        child.wait(timeout=30)
    finally:
        if child.poll() is None:
            child.kill()
    # The server ends the session of the killed process. Wait until the lock is free.
    deadline = time.monotonic() + 30
    recovered: list[int] = []
    while not recovered and time.monotonic() < deadline:
        recovered = asyncio.run(_with_pool(db["worker"], recover_interrupted_runs))
        time.sleep(0.2)
    assert recovered == [run_id]
    row = live.execute(
        "SELECT outcome, error, complete_pull, finished_at FROM jobs.run WHERE id = %s", (run_id,)
    )
    outcome, error, complete, finished = row.fetchone()  # type: ignore[misc]
    assert outcome == "error" and error == INTERRUPTED_TEXT and complete is False and finished is not None
    assert [r[:3] for r in not_parsed(live, run_id)] == [
        ("a", "skipped", NOT_PARSED_TEXT),
        ("b", "skipped", NOT_PARSED_TEXT),
    ]
    assert one(live, "SELECT count(*) FROM public.w01_entity") == 0
    # The next run starts from the plan again with a new run row. It does not continue the old run.
    result, egress = run_pages(
        db["worker"], [fakes.page({"id": "a", "value": 1}, {"id": "b", "value": 2})], pages=2
    )
    assert result.outcome == "ok" and result.run_id != run_id
    assert len(egress.calls) == 2
    # The kept raw records have the same hash. The new run adds no raw row and parses each one.
    assert result.counters.records_changed == 0
    rows = live.execute("SELECT first_run_id, last_run_id, parse_status FROM raw.record").fetchall()
    assert rows == [(run_id, result.run_id, "ok")] * 2
    assert one(live, "SELECT count(*) FROM public.w01_entity") == 2
    # A second recovery finds nothing.
    assert asyncio.run(_with_pool(db["worker"], recover_interrupted_runs)) == []
