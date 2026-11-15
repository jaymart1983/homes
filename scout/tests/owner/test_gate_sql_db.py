"""Database tests for the gate SQL files in scout/ops/tests/owner/sql/.

The tests run only when SCOUT_TEST_PG_URL is set (see scout/tests/app/conftest.py and
scout/ops/ci/owner-sql.sh). They apply all migrations to a new database, load test rows and run
each SQL file. psql is not necessary: the test replaces the psql variables and skips the psql
meta-commands, as psql does.
"""

from __future__ import annotations

import os
import re
import secrets
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from tests.app.conftest import apply_migrations

SQL_DIR = Path(__file__).resolve().parents[2] / "ops" / "tests" / "owner" / "sql"


@pytest.fixture(scope="module")
def dsn() -> Iterator[str]:
    url = os.environ.get("SCOUT_TEST_PG_URL")
    if not url:
        if os.environ.get("SCOUT_TEST_REQUIRE_DB") == "1":
            pytest.fail("SCOUT_TEST_REQUIRE_DB is 1, but SCOUT_TEST_PG_URL is not set.")
        pytest.skip("SCOUT_TEST_PG_URL is not set. The database tests do not run.")
    name = "owner_" + secrets.token_hex(4)
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name)))
    params = conninfo_to_dict(url)
    params["dbname"] = name
    target = make_conninfo(**params)
    try:
        apply_migrations(target)
        yield target
    finally:
        with psycopg.connect(url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def run_psql_file(conn: psycopg.Connection, path: Path, variables: dict[str, str]) -> list[list[tuple]]:
    """Run a psql file. Return the rows of each statement. A COPY returns its CSV lines as 1-tuples."""
    vars_ = dict(variables)
    body: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        m = re.match(r"\\set\s+(\w+)\s+'(.*)'$", stripped)
        if m:
            vars_[m.group(1)] = m.group(2).replace("\\\\", "\\")
            continue
        if stripped.startswith("\\"):
            continue
        body.append(line)
    text = "\n".join(body)
    for name, value in vars_.items():
        text = text.replace(f":'{name}'", _literal(value))
        text = re.sub(rf"(?<![:\w]):{name}\b", value, text)
    results: list[list[tuple]] = []
    for stmt in [s.strip() for s in re.split(r";\s*(?:\n|$)", text) if s.strip()]:
        if stmt.startswith("--") and "\n" not in stmt:
            continue
        with conn.cursor() as cur:
            if re.search(r"^\s*COPY\b", re.sub(r"--[^\n]*", "", stmt), re.M):
                with cur.copy(stmt) as copy:
                    data = b"".join(bytes(chunk) for chunk in copy)
                results.append([(ln,) for ln in data.decode().splitlines()])
            else:
                cur.execute(stmt)  # type: ignore[arg-type]
                results.append(cur.fetchall() if cur.description else [])
    return results


def _verdicts(rows: list[tuple]) -> dict[str, str]:
    return {r[0]: r[2] for r in rows}


SEED = """
INSERT INTO core.area (slug, name, kind, region, geom, source_id, created_by, updated_by)
SELECT v.slug, v.name, 'county', v.region,
       ST_Multi(ST_MakeEnvelope(v.x0, v.y0, v.x1, v.y1, 4326))::geography,
       (SELECT id FROM core.source WHERE slug = 'user'), 'test', 'test'
  FROM (VALUES ('ut-salt-lake-county', 'Salt Lake County', 'utah', -112.3, 40.4, -111.5, 40.95),
               ('id-ada-county', 'Ada County', 'boise', -116.6, 43.0, -115.9, 43.8)) AS
       v(slug, name, region, x0, y0, x1, y1)
ON CONFLICT (slug) DO NOTHING;

INSERT INTO core.place (category, name, geom, status_overture, source_id, created_by, updated_by)
SELECT CASE WHEN mod(g, 2) = 0 THEN 'restaurant' ELSE 'coffee' END, 'Test place ' || g,
       ST_SetSRID(ST_MakePoint(CASE WHEN g <= 40 THEN -111.9 ELSE -116.2 END + g * 0.0001,
                               CASE WHEN g <= 40 THEN 40.7 ELSE 43.6 END), 4326)::geography,
       CASE WHEN mod(g, 10) = 0 THEN 'permanently_closed' ELSE 'open' END,
       (SELECT id FROM core.source WHERE slug = 'user'), 'test', 'test'
  FROM generate_series(1, 80) g;

INSERT INTO ops.backup_log (kind, target, started_at, finished_at, outcome)
VALUES ('dump', 'r2', now() - interval '3 hours', now() - interval '2 hours', 'ok'),
       ('restore_test', 'scratch', now() - interval '1 hour', now() - interval '50 minutes', 'ok');

INSERT INTO jobs.request_log (container, provider_key, host, method, status_code, outcome, at)
VALUES ('worker', 'realtyapi-redfin', 'redfin.realtyapi.io', 'GET', 200, 'ok', now() - interval '1 hour'),
       ('worker', NULL, 'www.redfin.com', 'GET', NULL, 'denied', now() - interval '1 hour'),
       ('worker', NULL, 'maps.slc.gov', 'GET', 429, 'http_error', now() - interval '2 hours');

INSERT INTO jobs.provider_usage
       (provider_key, day, requests, credits, cost_usd, vendor_balance, vendor_balance_at)
VALUES ('realtyapi-redfin', (now() AT TIME ZONE 'America/Denver')::date, 15, 15, 0.075, 19000, now());

INSERT INTO ops.ai_usage (feature, model, input_tokens, cache_write_tokens, cache_read_tokens, output_tokens,
                          first_token_ms, cost_usd, created_at)
VALUES ('chat', 'claude-sonnet-5-5', 1000, 0, 0, 200, 8000, 0.02, now()),
       ('journal', 'claude-sonnet-5-5', 1000, 0, 0, 200, NULL, 0.02, now());
"""


def test_p0_09_on_an_empty_ledger(dsn):
    with psycopg.connect(dsn, autocommit=True) as conn:
        rows = run_psql_file(conn, SQL_DIR / "p0-09.sql", {})[0]
        v = _verdicts(rows)
        assert v["jobs.request_log rows, all time (must be 0)"] == "PASS"
        assert v["Enabled providers (must be 0)"] == "PASS"
        assert v["Passed restore tests (1 or more)"] == "FAIL"


def test_gate_files_with_rows(dsn):
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(SEED)  # type: ignore[arg-type]

        v = _verdicts(run_psql_file(conn, SQL_DIR / "p0-09.sql", {})[0])
        assert v["jobs.request_log rows, all time (must be 0)"] == "FAIL"
        assert v["Newest good dump in R2 (must exist)"] == "PASS"
        assert v["Passed restore tests (1 or more)"] == "PASS"

        p1 = run_psql_file(conn, SQL_DIR / "p1-gate.sql", {})[0]
        v = _verdicts(p1)
        assert v["E-5 portal rows that were not denied (must be 0)"] == "PASS"
        assert v["Portal requests refused by the deny list (information)"] == "INFO"
        assert (
            v["E-6 sent hosts on no provider host list (must be 0)"] == "FAIL"
        )  # maps.slc.gov has no provider
        assert v["Linear month projection (USD, 50 or less)"] == "PASS"
        balance = {r[0]: r[1] for r in p1}["Newest vendor balance (x-credits-remaining) and time"]
        assert balance.startswith("19000 at ")

        conn.execute(
            "INSERT INTO jobs.request_log (container, host, method, status_code, outcome)"
            " VALUES ('worker', 'ssl.cdn-redfin.com', 'GET', 200, 'ok')"
        )
        v = _verdicts(run_psql_file(conn, SQL_DIR / "p1-gate.sql", {})[0])
        assert v["E-5 portal rows that were not denied (must be 0)"] == "FAIL"

        v = _verdicts(run_psql_file(conn, SQL_DIR / "p2-gate.sql", {"from": "2000-01-01"})[0])
        assert v["Agent token calls on /mcp that were not forbidden (must be 0)"] == "PASS"
        assert v["Most submissions of one person in one day (20 or less)"] == "PASS"

        p3 = run_psql_file(conn, SQL_DIR / "p3-gate.sql", {"days": "7"})
        assert _verdicts(p3[0])["Most requests on one day, all providers (fewer than 300)"] == "PASS"
        assert any(r[1] == "realtyapi-redfin" for r in p3[1])

        ta1 = run_psql_file(conn, SQL_DIR / "t-a1-export.sql", {"from": "2000-01-01", "to": "2100-01-01"})[0]
        assert ta1[0][0].startswith("at,host,status_code,outcome")
        assert len(ta1) == 2 and "maps.slc.gov" in ta1[1][0]

        to1 = run_psql_file(conn, SQL_DIR / "t-o1-sample.sql", {"seed": "1"})[0]
        lines = [r[0] for r in to1[1:]]
        assert len([ln for ln in lines if ln.startswith("salt_lake_county,")]) == 30
        assert len([ln for ln in lines if ln.startswith("boise_area,")]) == 30
        again = run_psql_file(conn, SQL_DIR / "t-o1-sample.sql", {"seed": "1"})[0]
        assert again == to1

        gs2 = run_psql_file(conn, SQL_DIR / "gs2-export.sql", {"from": "2000-01-01"})[0]
        assert len(gs2) == 2 and ",chat," in gs2[1][0]

        t6 = run_psql_file(conn, SQL_DIR / "t6-old-photos.sql", {})[0]
        assert t6 == []
