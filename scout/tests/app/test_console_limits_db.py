"""Review tests of the SQL console (scout.explorer.console): session advisory locks and the size limit.

The tests need a database (set SCOUT_TEST_PG_URL, see conftest.py). Each test connects with the role
scout_readonly, as the readonly pool does.
"""

from __future__ import annotations

import asyncio
from typing import Any

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from scout.explorer import console
from tests.app.conftest import ROLE_PASSWORD


def _readonly_dsn(database: dict) -> str:
    params = conninfo_to_dict(database["dsn"])
    params["user"] = "scout_readonly"
    params["password"] = ROLE_PASSWORD
    return make_conninfo(**params)


def _run(database: dict, text: str, **kwargs: Any) -> dict[str, Any]:
    """Run one console query on a new autocommit connection of scout_readonly."""

    async def go() -> dict[str, Any]:
        async with await psycopg.AsyncConnection.connect(_readonly_dsn(database), autocommit=True) as conn:
            return await console.run_query(conn, text, **kwargs)

    return asyncio.run(go())


def test_console_keeps_no_session_advisory_lock(database: dict, superuser: psycopg.Connection) -> None:
    async def go() -> tuple[int, bool]:
        async with await psycopg.AsyncConnection.connect(_readonly_dsn(database), autocommit=True) as conn:
            result = await console.run_query(
                conn, "SELECT pg_advisory_lock(4242, 7), pg_advisory_lock_shared(4243)"
            )
            assert len(result["rows"]) == 1
            # The console connection is open, as a pooled connection is. A second session takes the lock.
            held = superuser.execute(
                "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND pid = %s",
                (conn.info.backend_pid,),
            ).fetchone()
            with superuser.transaction():
                free = superuser.execute("SELECT pg_try_advisory_xact_lock(4242, 7)").fetchone()
            assert held is not None and free is not None
            return held[0], free[0]

    held, free = asyncio.run(go())
    assert held == 0
    assert free is True


def test_console_releases_locks_after_a_failed_query(database: dict, superuser: psycopg.Connection) -> None:
    async def go() -> int:
        async with await psycopg.AsyncConnection.connect(_readonly_dsn(database), autocommit=True) as conn:
            with pytest.raises(psycopg.errors.DivisionByZero):
                await console.run_query(
                    conn, "SELECT pg_advisory_lock(4244), 1 / (g - 2) FROM generate_series(1, 3) g"
                )
            held = superuser.execute(
                "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND pid = %s",
                (conn.info.backend_pid,),
            ).fetchone()
            assert held is not None
            return held[0]

    assert asyncio.run(go()) == 0


def test_console_stops_at_the_size_limit(database: dict) -> None:
    # Each row has 100,000 characters. The limit is 1 MB, so the console keeps 10 rows or fewer.
    result = _run(
        database,
        "SELECT g, repeat('x', 100000) FROM generate_series(1, 200) g",
        limit=200,
        max_bytes=1_000_000,
    )
    assert result["truncated"] is True
    assert 1 <= len(result["rows"]) <= 10
    for row in result["rows"]:
        assert len(row[1]) < console.MAX_CELL_CHARS + 100
        assert "[cut: the value has 100000 characters]" in row[1]


def test_console_keeps_one_cut_row_when_the_first_row_is_too_large(database: dict) -> None:
    result = _run(database, "SELECT repeat('x', 3000000) FROM generate_series(1, 5)", max_bytes=1_000_000)
    assert result["truncated"] is True
    assert len(result["rows"]) == 1
    assert len(result["rows"][0][0]) < console.MAX_CELL_CHARS + 100


def test_console_cuts_a_large_json_cell_and_keeps_small_results(database: dict) -> None:
    result = _run(database, "SELECT jsonb_build_object('k', repeat('y', 50000)), ARRAY[1, 2, 3], 'ok'")
    row = result["rows"][0]
    assert isinstance(row[0], str) and "[cut:" in row[0] and len(row[0]) < console.MAX_CELL_CHARS + 100
    assert row[1] == [1, 2, 3] and row[2] == "ok"
    assert result["truncated"] is False
    # The row limit works as before.
    result = _run(database, "SELECT g FROM generate_series(1, 500) g", limit=120)
    assert [r[0] for r in result["rows"]] == list(range(1, 121)) and result["truncated"] is True
    result = _run(database, "SELECT g FROM generate_series(1, 120) g", limit=120)
    assert len(result["rows"]) == 120 and result["truncated"] is False


def test_value_size_and_cut_cell_unit() -> None:
    assert console.value_size("abc") == 3
    assert console.value_size({"a": ["bc", 1]}) > 3
    assert console.cut_cell("abc", 10) == "abc"
    assert console.cut_cell("a" * 30, 10).startswith("a" * 10 + "…")
    assert console.cut_cell(b"a" * 30, 10) == "[cut: binary value of 30 bytes]"
    assert console.cut_cell(12345, 1) == 12345
