"""Fixtures for the worker tests of work package W-01.

Tests that need a database run only when SCOUT_TEST_PG_URL is set. The value is a superuser URL of an
empty postgis/postgis:16-3.6 server. scout/ops/ci/worker.sh starts such a server and sets the variable.

The session fixture makes a new database, applies each migration (the up part, one transaction for each
file, as dbmate does) and gives the role scout_worker a test password. Each test then connects as
scout_worker, so the tests also prove the grants of the worker role.
"""

from __future__ import annotations

import importlib
import os
import re
import secrets
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from scout.ingest import sinks
from scout.jobs import runtime
from tests.jobs import fakes

# Import each connector module of the worker now. A module registers its real sink at import.
# The test sink below then replaces the real sink. A later import in the worker does not register again.
for _module in runtime.CONNECTOR_MODULES:
    importlib.import_module(_module)

MIGRATIONS = Path(__file__).resolve().parents[2] / "db" / "migrations"
WORKER_PASSWORD = "w01-role-" + secrets.token_hex(8)

# Tables that the tests empty before each test. The order respects the foreign keys.
CLEAN_SQL = """
DELETE FROM jobs.procrastinate_events;
DELETE FROM jobs.procrastinate_periodic_defers;
DELETE FROM jobs.procrastinate_jobs;
DELETE FROM jobs.procrastinate_workers;
DELETE FROM jobs.request_log;
DELETE FROM raw.record;
DELETE FROM jobs.run;
DELETE FROM jobs.schedule;
DELETE FROM jobs.worker_heartbeat;
DELETE FROM ops.notification;
DELETE FROM public.w01_entity;
UPDATE ops.setting SET value = 'true', updated_by = 'test' WHERE key = 'egress.global_pause';
UPDATE jobs.provider SET enabled = false, paused_until = NULL, pause_reason = NULL, block_count = 0;
"""

# Test objects: one provider, one source and one canonical test table for the test sink.
SEED_SQL = """
INSERT INTO jobs.provider (key, name, hosts) VALUES ('w01-test', 'W-01 test provider', '{api.w01.invalid}');
INSERT INTO core.source (slug, name, kind, provider_key)
  VALUES ('w01-test', 'W-01 test source', 'api', 'w01-test');
CREATE TABLE public.w01_entity (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  external_id text NOT NULL UNIQUE,
  value       jsonb NOT NULL,
  run_id      bigint NOT NULL
);
GRANT SELECT, INSERT, UPDATE, DELETE ON public.w01_entity TO scout_worker;
"""


def _up_part(text: str) -> str:
    match = re.search(r"--\s*migrate:up\b(.*?)(?:--\s*migrate:down\b|\Z)", text, re.S)
    assert match, "A migration file has no migrate:up part."
    return match.group(1)


def apply_migrations(dsn: str) -> None:
    """Apply the up part of each migration file in order, one transaction for each file."""
    for path in sorted(MIGRATIONS.glob("*.sql")):
        with psycopg.connect(dsn) as conn:
            conn.execute(_up_part(path.read_text(encoding="utf-8")))  # type: ignore[arg-type]


@pytest.fixture(scope="session")
def database() -> Iterator[dict[str, str]]:
    """Make a new database with all migrations. Yield the superuser DSN and the worker DSN."""
    url = os.environ.get("SCOUT_TEST_PG_URL")
    if not url:
        if os.environ.get("SCOUT_TEST_REQUIRE_DB") == "1":
            pytest.fail("SCOUT_TEST_REQUIRE_DB is 1, but SCOUT_TEST_PG_URL is not set.")
        pytest.skip("SCOUT_TEST_PG_URL is not set. The database tests do not run.")
    name = "w01_" + secrets.token_hex(4)
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name)))
    params = conninfo_to_dict(url)
    params["dbname"] = name
    dsn = make_conninfo(**params)
    worker = dict(params, user="scout_worker", password=WORKER_PASSWORD, application_name="w01-test")
    try:
        apply_migrations(dsn)
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute(
                sql.SQL("ALTER ROLE scout_worker LOGIN PASSWORD {}").format(sql.Literal(WORKER_PASSWORD))
            )
            conn.execute(SEED_SQL)  # type: ignore[arg-type]
        yield {"dsn": dsn, "worker": make_conninfo(**worker), "name": name}
    finally:
        with psycopg.connect(url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture
def db(database: dict[str, str]) -> Iterator[dict[str, str]]:
    """Empty the test tables and yield the DSNs. Each test starts with the install defaults."""
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        conn.execute(CLEAN_SQL)  # type: ignore[arg-type]
    fakes.reset()
    yield database


@pytest.fixture
def superuser(db: dict[str, str]) -> Iterator[psycopg.Connection]:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        yield conn


@pytest.fixture(autouse=True)
def test_sink() -> Iterator[None]:
    """Use the test sink for the entity type ref_feature during each test. Restore the old sink at the end."""
    old = sinks._SINKS.get("ref_feature")
    sinks._SINKS["ref_feature"] = fakes.EntitySink()
    try:
        yield
    finally:
        if old is None:
            sinks._SINKS.pop("ref_feature", None)
        else:
            sinks._SINKS["ref_feature"] = old
