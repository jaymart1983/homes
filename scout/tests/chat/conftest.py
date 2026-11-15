"""Fixtures for the AI turn tests of work package CH-4.

Tests that need a database run only when SCOUT_TEST_PG_URL is set. The value is a superuser URL of an
empty postgis/postgis:16-3.6 server. scout/ops/ci/chat-db-tests.sh starts such a server and sets the variable.

The session fixture makes a new database with each migration and the fixture rows of the Scouting plan
tests (tests/plan/conftest.py): Jason and Anna, the areas, the listings and the notes of the owner example.
The AI turn commits its changes, so these tests have their own database. Each test makes its own thread.
The worker code connects as scout_worker. The tap of a card connects as scout_app. The tests thus also
prove the grants of both roles.
"""

from __future__ import annotations

import os
import secrets
from collections.abc import Iterator

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from tests.plan import conftest as plan_fixtures

ROLE_PASSWORD = "ch4-role-" + secrets.token_hex(8)


@pytest.fixture(scope="session")
def chat_db() -> Iterator[dict]:
    """Make a new database with all migrations and the fixture rows. Yield the DSNs and the fixture ids."""
    url = os.environ.get("SCOUT_TEST_PG_URL")
    if not url:
        if os.environ.get("SCOUT_TEST_REQUIRE_DB") == "1":
            pytest.fail("SCOUT_TEST_REQUIRE_DB is 1, but SCOUT_TEST_PG_URL is not set.")
        pytest.skip("SCOUT_TEST_PG_URL is not set. The database tests do not run.")
    name = "ch4_" + secrets.token_hex(4)
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name)))
    params = conninfo_to_dict(url)
    params["dbname"] = name
    dsn = make_conninfo(**params)
    try:
        plan_fixtures.apply_migrations(dsn)
        with psycopg.connect(dsn, autocommit=True) as conn:
            for role in ("scout_app", "scout_worker"):
                conn.execute(
                    sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
                        sql.Identifier(role), sql.Literal(ROLE_PASSWORD)
                    )
                )
            with conn.transaction():
                conn.execute(plan_fixtures.SEED_SQL)  # type: ignore[arg-type]
                conn.execute(plan_fixtures.NOTES_SQL)  # type: ignore[arg-type]
            ids = plan_fixtures._fixture_ids(conn)
        yield {
            "dsn": dsn,
            "app": make_conninfo(**dict(params, user="scout_app", password=ROLE_PASSWORD)),
            "worker": make_conninfo(**dict(params, user="scout_worker", password=ROLE_PASSWORD)),
            "ids": ids,
        }
    finally:
        with psycopg.connect(url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))
