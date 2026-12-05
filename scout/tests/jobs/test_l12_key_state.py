"""Key presence of the Jobs page (work package L12, subsystem-listings.md section 10.1 step 7).

The key is a file secret of the worker only. The worker reads the key file and writes the state and the
last 4 characters to jobs.provider. The app shows them. No test uses a real key. The keys are fake values.

Unit checks (no database):
- A valid key in the environment or in the key file gives "present" and the last 4 characters.
- A missing key file gives "missing". A key file with a bad value gives "invalid".
- The report never holds more than the last 4 characters.

Database checks (SCOUT_TEST_PG_URL, connection as scout_worker):
- publish_key_state() writes the state of each RealtyAPI provider row.
- A key that goes away clears the last 4 characters.
- The hourly tick writes one time in each interval.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import psycopg
import pytest

from scout.connectors.realtyapi_redfin_client import KEY_ENV, KEY_FILE_ENV
from scout.jobs import key_state
from tests.jobs import fakes

FAKE_KEY = "fake-l12-key-0000-WXyz"


def test_present_from_the_environment() -> None:
    report = key_state.read_key_state({KEY_ENV: FAKE_KEY})
    assert report.state == "present"
    assert report.last4 == "WXyz"
    assert FAKE_KEY not in repr(report)


def test_present_from_the_key_file(tmp_path: Path) -> None:
    path = tmp_path / "realtyapi_key"
    path.write_text(FAKE_KEY + "\n", encoding="utf-8")
    report = key_state.read_key_state({KEY_FILE_ENV: str(path)})
    assert (report.state, report.last4) == ("present", "WXyz")


def test_missing_key_file(tmp_path: Path) -> None:
    report = key_state.read_key_state({KEY_FILE_ENV: str(tmp_path / "nothing")})
    assert (report.state, report.last4) == ("missing", None)


def test_empty_environment_value_and_missing_file(tmp_path: Path) -> None:
    report = key_state.read_key_state({KEY_ENV: "  ", KEY_FILE_ENV: str(tmp_path / "nothing")})
    assert report.state == "missing"


def test_invalid_key_file(tmp_path: Path) -> None:
    path = tmp_path / "realtyapi_key"
    path.write_text("bad key with spaces", encoding="utf-8")
    report = key_state.read_key_state({KEY_FILE_ENV: str(path)})
    assert (report.state, report.last4) == ("invalid", None)


def test_invalid_environment_value() -> None:
    report = key_state.read_key_state({KEY_ENV: "short"})
    assert (report.state, report.last4) == ("invalid", None)


def test_keyed_providers() -> None:
    assert key_state.KEYED_PROVIDERS == ("realtyapi-redfin", "realtyapi-realtor")


# ---------------------------------------------------------------- database


def _state(conn: psycopg.Connection, key: str) -> tuple:
    row = conn.execute(
        "SELECT key_state, key_last4, key_checked_at IS NOT NULL FROM jobs.provider WHERE key = %s", (key,)
    ).fetchone()
    assert row is not None
    return tuple(row)


async def _publish(dsn: str, env: dict[str, str]) -> key_state.KeyReport:
    pool = fakes.worker_pool(dsn)
    await pool.open(wait=True)
    try:
        return await key_state.publish_key_state(pool, env)
    finally:
        await pool.close()


def test_publish_writes_each_realtyapi_row(db: dict[str, str], tmp_path: Path) -> None:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        conn.execute("UPDATE jobs.provider SET key_state = NULL, key_last4 = NULL, key_checked_at = NULL")
        report = asyncio.run(_publish(db["worker"], {KEY_ENV: FAKE_KEY}))
        assert report.state == "present"
        assert _state(conn, "realtyapi-redfin") == ("present", "WXyz", True)
        assert _state(conn, "realtyapi-realtor") == ("present", "WXyz", True)
        # A provider with no key gets no key state.
        assert _state(conn, "w01-test") == (None, None, False)

        # The key goes away. The last 4 characters go away too.
        asyncio.run(_publish(db["worker"], {KEY_FILE_ENV: str(tmp_path / "nothing")}))
        assert _state(conn, "realtyapi-redfin") == ("missing", None, True)


def test_the_column_refuses_more_than_4_characters(db: dict[str, str]) -> None:
    with psycopg.connect(db["dsn"], autocommit=True) as conn, pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            "UPDATE jobs.provider SET key_state = 'present', key_last4 = 'abcde', key_checked_at = now() "
            "WHERE key = 'realtyapi-redfin'"
        )


def test_tick_writes_once_each_interval(db: dict[str, str]) -> None:
    async def run() -> int:
        pool = fakes.worker_pool(db["worker"])
        await pool.open(wait=True)
        calls = 0
        tick = key_state.KeyStateTick(interval_s=3600.0, env={KEY_ENV: FAKE_KEY})
        try:
            for _ in range(3):
                if await tick(pool) is not None:
                    calls += 1
        finally:
            await pool.close()
        return calls

    assert asyncio.run(run()) == 1
