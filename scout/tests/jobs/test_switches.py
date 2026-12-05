"""Install defaults, global pause (E-10) and block rule (E-12) of work package W-01.

Each test connects as scout_worker. No test sends a network request: FakeEgress answers each request.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest

from scout.ingest.provider_state import GLOBAL_PAUSE_KEY, read_global_pause, set_global_pause
from scout.ingest.registry import get_connector
from scout.ingest.runner import execute_run
from scout.jobs.kinds import register_schedule_kind, unregister_schedule_kind
from scout.jobs.queue import make_app
from scout.jobs.scheduler import schedule_tick
from tests.jobs import fakes

SCOUT_DIR = Path(__file__).resolve().parents[2]


def one(conn: psycopg.Connection, query: str, *args: object) -> object:
    row = conn.execute(query, args).fetchone()  # type: ignore[arg-type]
    assert row is not None
    return row[0]


def ledger_rows(conn: psycopg.Connection) -> int:
    return int(one(conn, "SELECT count(*) FROM jobs.request_log"))  # type: ignore[arg-type]


def enable(conn: psycopg.Connection, *, pause_off: bool = True) -> None:
    conn.execute("UPDATE jobs.provider SET enabled = true WHERE key = %s", (fakes.PROVIDER,))
    if pause_off:
        conn.execute("UPDATE ops.setting SET value = 'false' WHERE key = %s", (GLOBAL_PAUSE_KEY,))


async def _run_pages(dsn: str, responses: list[fakes.FakeResponse], pages: int = 1, **kw: object):
    pool = fakes.worker_pool(dsn)
    await pool.open(wait=True)
    try:
        egress = fakes.FakeEgress(pool, responses, **kw)  # type: ignore[arg-type]
        result = await execute_run(pool, get_connector("w01-pages"), params={"pages": pages}, egress=egress)
        return result, egress
    finally:
        await pool.close()


# ---------------------------------------------------------------- install defaults


def test_install_defaults(db: dict[str, str], superuser: psycopg.Connection) -> None:
    """Each provider is disabled after install. The global pause is on. Each schedule is off."""
    with psycopg.connect(db["dsn"]) as fresh:
        # A new database from the migrations alone: the session fixture added one test provider.
        assert one(fresh, "SELECT count(*) FROM jobs.provider WHERE enabled") == 0
        assert one(fresh, "SELECT value FROM ops.setting WHERE key = %s", GLOBAL_PAUSE_KEY) is True
        assert (
            one(
                fresh,
                "SELECT column_default FROM information_schema.columns "
                "WHERE table_schema = 'jobs' AND table_name = 'provider' AND column_name = 'enabled'",
            )
            == "false"
        )
        assert (
            one(
                fresh,
                "SELECT column_default FROM information_schema.columns "
                "WHERE table_schema = 'jobs' AND table_name = 'schedule' AND column_name = 'enabled'",
            )
            == "false"
        )
    superuser.execute("INSERT INTO jobs.provider (key, name) VALUES ('w01-new', 'New provider')")
    try:
        assert one(superuser, "SELECT enabled FROM jobs.provider WHERE key = 'w01-new'") is False
    finally:
        superuser.execute("DELETE FROM jobs.provider WHERE key = 'w01-new'")


def test_no_migration_enables_a_provider() -> None:
    """No migration file sets enabled = true on a provider or a schedule, or turns the global pause off."""
    for path in sorted((SCOUT_DIR / "db" / "migrations").glob("*.sql")):
        text = path.read_text().lower()
        if "jobs.provider" in text or "jobs.schedule" in text:
            assert "enabled = true" not in text and "enabled=true" not in text, path.name
        if "egress.global_pause" in text:
            assert "'false'" not in text, path.name


def test_global_pause_fails_closed(db: dict[str, str], superuser: psycopg.Connection) -> None:
    async def check() -> list[bool]:
        async with await psycopg.AsyncConnection.connect(db["worker"], autocommit=True) as conn:
            out = [await read_global_pause(conn)]
            superuser.execute("UPDATE ops.setting SET value = '\"no\"' WHERE key = %s", (GLOBAL_PAUSE_KEY,))
            out.append(await read_global_pause(conn))
            superuser.execute("DELETE FROM ops.setting WHERE key = %s", (GLOBAL_PAUSE_KEY,))
            out.append(await read_global_pause(conn))
            superuser.execute(
                "INSERT INTO ops.setting (key, value, updated_by) VALUES (%s, 'false', 'test')",
                (GLOBAL_PAUSE_KEY,),
            )
            out.append(await read_global_pause(conn))
            return out

    assert asyncio.run(check()) == [True, True, True, False]


def test_worker_role_cannot_change_the_global_pause(db: dict[str, str]) -> None:
    async def attempt() -> None:
        async with await psycopg.AsyncConnection.connect(db["worker"], autocommit=True) as conn:
            await set_global_pause(conn, False, "worker")

    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        asyncio.run(attempt())


# ---------------------------------------------------------------- E-10 global pause


def test_e10_global_pause_gives_zero_ledger_rows_in_24_hours(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    """E-10: with the pause on, 24 hours of scheduler ticks and manual runs give 0 new ledger rows."""
    enable(superuser, pause_off=False)
    register_schedule_kind("w01.pages", "w01-pages")
    superuser.execute(
        "INSERT INTO jobs.schedule (kind, provider_key, run_interval, enabled) "
        "VALUES ('w01.pages', %s, '1 minute', true)",
        (fakes.PROVIDER,),
    )
    try:

        async def day() -> tuple[int, list]:
            pool = fakes.worker_pool(db["worker"])
            await pool.open(wait=True)
            app = make_app(db["worker"])
            queued = 0
            results = []
            try:
                async with app.open_async():
                    start = datetime.now(UTC)
                    for minute in range(24 * 60):
                        tick = await schedule_tick(pool, app, now=start + timedelta(minutes=minute))
                        queued += len(tick.queued)
                    egress = fakes.FakeEgress(pool, [fakes.page({"id": "x", "value": 1})])
                    for _ in range(5):
                        results.append(
                            await execute_run(
                                pool, get_connector("w01-pages"), requested_by="user:1", egress=egress
                            )
                        )
                    assert egress.calls == []
            finally:
                await pool.close()
            return queued, results

        before = ledger_rows(superuser)
        queued, results = asyncio.run(day())
        assert queued == 0
        assert one(superuser, "SELECT count(*) FROM jobs.procrastinate_jobs") == 0
        assert [r.outcome for r in results] == ["blocked"] * 5
        assert all("global pause" in (r.error or "") for r in results)
        assert all(r.requests_made == 0 for r in results)
        assert ledger_rows(superuser) == before == 0
        assert one(superuser, "SELECT count(*) FROM raw.record") == 0

        # Control: with the pause off, the same tick queues the job and a run writes ledger rows.
        superuser.execute("UPDATE ops.setting SET value = 'false' WHERE key = %s", (GLOBAL_PAUSE_KEY,))

        async def control() -> int:
            pool = fakes.worker_pool(db["worker"])
            await pool.open(wait=True)
            app = make_app(db["worker"])
            try:
                async with app.open_async():
                    tick = await schedule_tick(pool, app)
                    await execute_run(
                        pool,
                        get_connector("w01-pages"),
                        egress=fakes.FakeEgress(pool, [fakes.page({"id": "x", "value": 1})]),
                    )
                    return len(tick.queued)
            finally:
                await pool.close()

        assert asyncio.run(control()) == 1
        assert ledger_rows(superuser) == 1
    finally:
        unregister_schedule_kind("w01.pages")


def test_e10_pause_during_a_run_stops_the_next_request(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    """The gate reads the pause before each request. A pause set during a run stops the run at once."""
    enable(superuser)

    async def pause_after_first(n: int) -> None:
        if n == 1:
            superuser.execute("UPDATE ops.setting SET value = 'true' WHERE key = %s", (GLOBAL_PAUSE_KEY,))

    result, egress = asyncio.run(
        _run_pages(db["worker"], [fakes.page({"id": "a", "value": 1})], pages=3, on_request=pause_after_first)
    )
    assert result.outcome == "blocked"
    assert len(egress.calls) == 1
    assert ledger_rows(superuser) == 1
    # The raw record of page 0 stays. The data transaction of the run rolled back, so no canonical row exists.
    assert one(superuser, "SELECT count(*) FROM raw.record") == 1
    assert one(superuser, "SELECT count(*) FROM public.w01_entity") == 0
    assert one(superuser, "SELECT requests_made FROM jobs.run WHERE id = %s", result.run_id) == 1


def test_disabled_or_paused_provider_sends_nothing(db: dict[str, str], superuser: psycopg.Connection) -> None:
    superuser.execute("UPDATE ops.setting SET value = 'false' WHERE key = %s", (GLOBAL_PAUSE_KEY,))
    result, egress = asyncio.run(_run_pages(db["worker"], [fakes.page()]))
    assert (result.outcome, egress.calls) == ("blocked", [])
    assert "disabled" in (result.error or "")
    superuser.execute(
        "UPDATE jobs.provider SET enabled = true, paused_until = now() + interval '10 minutes' "
        "WHERE key = %s",
        (fakes.PROVIDER,),
    )
    result, egress = asyncio.run(_run_pages(db["worker"], [fakes.page()]))
    assert (result.outcome, egress.calls) == ("blocked", [])
    assert "paused until" in (result.error or "")
    assert ledger_rows(superuser) == 0


# ---------------------------------------------------------------- E-12 block rule


def test_e12_simulated_429_pauses_the_provider_and_survives_a_restart(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    """E-12: a 429 pauses the provider. A new worker process reads the pause and sends no request."""
    enable(superuser)
    result, egress = asyncio.run(_run_pages(db["worker"], [fakes.page(status=429)], pages=2))
    assert result.outcome == "blocked"
    assert len(egress.calls) == 1
    row = superuser.execute(
        "SELECT enabled, block_count, paused_until - now(), pause_reason FROM jobs.provider WHERE key = %s",
        (fakes.PROVIDER,),
    ).fetchone()
    assert row is not None
    enabled, blocks, left, reason = row
    assert enabled is True and blocks == 1
    assert timedelta(minutes=59) < left <= timedelta(hours=1)
    assert "HTTP 429" in reason
    run = superuser.execute(
        "SELECT outcome, error, finished_at FROM jobs.run WHERE id = %s", (result.run_id,)
    ).fetchone()
    assert run is not None and run[0] == "blocked" and run[2] is not None
    assert ledger_rows(superuser) == 1

    # Restart: a new process with new connections. It reads the pause from Postgres.
    env = dict(os.environ, W01_CHILD_DSN=db["worker"])
    out = subprocess.run(
        [sys.executable, "-m", "tests.jobs.child", "probe"],
        cwd=SCOUT_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    probe = json.loads(out.stdout.strip().splitlines()[-1])
    assert probe["outcome"] == "blocked"
    assert probe["calls"] == 0
    assert ledger_rows(superuser) == 1

    # After the pause time, the provider sends again. A success ends the block sequence.
    superuser.execute(
        "UPDATE jobs.provider SET paused_until = now() - interval '1 second' WHERE key = %s",
        (fakes.PROVIDER,),
    )
    out = subprocess.run(
        [sys.executable, "-m", "tests.jobs.child", "probe"],
        cwd=SCOUT_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    assert json.loads(out.stdout.strip().splitlines()[-1])["outcome"] == "ok"
    assert one(superuser, "SELECT block_count FROM jobs.provider WHERE key = %s", fakes.PROVIDER) == 0


def test_retry_after_sets_a_longer_pause(db: dict[str, str], superuser: psycopg.Connection) -> None:
    enable(superuser)
    asyncio.run(_run_pages(db["worker"], [fakes.page(status=429, Retry_After="7200")]))
    left = one(superuser, "SELECT paused_until - now() FROM jobs.provider WHERE key = %s", fakes.PROVIDER)
    assert timedelta(hours=1, minutes=59) < left <= timedelta(hours=2)  # type: ignore[operator]


@pytest.mark.parametrize(
    ("header", "low", "high"),
    [
        ("inf", timedelta(minutes=59), timedelta(hours=1)),
        ("nan", timedelta(minutes=59), timedelta(hours=1)),
        ("-5", timedelta(minutes=59), timedelta(hours=1)),
        ("1e14", timedelta(days=6, hours=23), timedelta(days=7)),
    ],
)
def test_a_bad_retry_after_still_pauses_the_provider(
    db: dict[str, str], superuser: psycopg.Connection, header: str, low: timedelta, high: timedelta
) -> None:
    """A bad Retry-After header must not stop the block rule. The run ends "blocked", not "error"."""
    enable(superuser)
    result, egress = asyncio.run(
        _run_pages(db["worker"], [fakes.page(status=429, Retry_After=header)], pages=2)
    )
    assert result.outcome == "blocked"
    assert len(egress.calls) == 1
    blocks, left = superuser.execute(
        "SELECT block_count, paused_until - now() FROM jobs.provider WHERE key = %s", (fakes.PROVIDER,)
    ).fetchone()  # type: ignore[misc]
    assert blocks == 1
    assert low < left <= high


def test_three_blocks_in_sequence_disable_the_provider(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    enable(superuser)
    for n in (1, 2, 3):
        superuser.execute("UPDATE jobs.provider SET paused_until = NULL WHERE key = %s", (fakes.PROVIDER,))
        result, _ = asyncio.run(_run_pages(db["worker"], [fakes.page(status=403)]))
        assert result.outcome == "blocked"
        enabled, blocks = superuser.execute(
            "SELECT enabled, block_count FROM jobs.provider WHERE key = %s", (fakes.PROVIDER,)
        ).fetchone()  # type: ignore[misc]
        assert blocks == n
        assert enabled is (n < 3)
    note = superuser.execute(
        "SELECT kind, severity, user_id, refs FROM ops.notification WHERE kind = 'provider.disabled'"
    ).fetchall()
    assert len(note) == 1
    assert note[0][1] == "alert" and note[0][2] is None and note[0][3]["provider"] == fakes.PROVIDER
    assert "disabled" in str(
        one(superuser, "SELECT pause_reason FROM jobs.provider WHERE key = %s", fakes.PROVIDER)
    )
    # A disabled provider sends no request, also after the pause time.
    superuser.execute("UPDATE jobs.provider SET paused_until = NULL WHERE key = %s", (fakes.PROVIDER,))
    result, egress = asyncio.run(_run_pages(db["worker"], [fakes.page()]))
    assert (result.outcome, egress.calls) == ("blocked", [])


def test_a_success_ends_the_block_sequence(db: dict[str, str], superuser: psycopg.Connection) -> None:
    enable(superuser)
    asyncio.run(_run_pages(db["worker"], [fakes.page(status=429)]))
    superuser.execute("UPDATE jobs.provider SET paused_until = NULL WHERE key = %s", (fakes.PROVIDER,))
    asyncio.run(_run_pages(db["worker"], [fakes.page({"id": "a", "value": 1})]))
    assert one(superuser, "SELECT block_count FROM jobs.provider WHERE key = %s", fakes.PROVIDER) == 0
    for _ in range(2):
        superuser.execute("UPDATE jobs.provider SET paused_until = NULL WHERE key = %s", (fakes.PROVIDER,))
        asyncio.run(_run_pages(db["worker"], [fakes.page(status=429)]))
    assert one(superuser, "SELECT enabled FROM jobs.provider WHERE key = %s", fakes.PROVIDER) is True
