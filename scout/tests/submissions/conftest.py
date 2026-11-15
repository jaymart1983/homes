"""Fixtures for the submission tests of work package SUB-01.

Tests that need a database run only when SCOUT_TEST_PG_URL is set. The value is a superuser URL of an
empty postgis/postgis:16-3.6 server. scout/ops/ci/submissions-db-tests.sh starts such a server.

The session fixture makes a template database with all migrations and the fixture rows. Each test gets a
new database copied from the template, because the parse job commits its own transactions.
The tests connect as scout_app (send_to_scout, review accept), scout_worker (the parse job) and
scout_explorer (undo), so the tests also prove the grants of these roles.
"""

from __future__ import annotations

import itertools
import os
import re
import secrets
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

MIGRATIONS = Path(__file__).resolve().parents[2] / "db" / "migrations"
ROLE_PASSWORD = "sub01-role-" + secrets.token_hex(8)
_COUNTER = itertools.count(1)

# Salt Lake County and Ada County are collection areas. Millcreek lies inside Salt Lake County.
# Listing "12 Test Way" is the target of the injection test.
SEED_SQL = """
INSERT INTO auth.app_user (username, display_name, role) VALUES
  ('jason', 'Jason', 'admin'), ('anna', 'Anna', 'member'), ('rate', 'Rate Test', 'member');
INSERT INTO core.source (slug, name, kind) VALUES ('sub01-test', 'SUB-01 test rows', 'import');

INSERT INTO core.area (slug, name, kind, region, geom, collect, source_id, created_by, updated_by)
SELECT v.slug, v.name, v.kind, v.region, ST_Multi(ST_MakeEnvelope(v.x1, v.y1, v.x2, v.y2, 4326))::geography,
       v.collect, s.id, 'test', 'test'
  FROM core.source s,
       (VALUES ('t-slco', 'Salt Lake County', 'county', 'utah', -112.20, 40.40, -111.50, 40.90, true),
               ('t-millcreek', 'Millcreek', 'city', 'utah', -111.90, 40.66, -111.80, 40.71, false),
               ('t-ada', 'Ada County', 'county', 'boise', -116.50, 43.40, -115.90, 43.80, true))
         AS v(slug, name, kind, region, x1, y1, x2, y2, collect)
 WHERE s.slug = 'sub01-test';

INSERT INTO core.listing (address_line, city, state, address_key, geom, status, list_price, beds, baths, sqft,
                          source_id, created_by, updated_by, updated_at)
SELECT v.addr, v.city, 'UT', lower(v.addr), ST_SetSRID(ST_MakePoint(v.x, v.y), 4326)::geography, 'active',
       v.price, 4, 2.5, 2400, s.id, 'test', 'test', now() - interval '30 days'
  FROM core.source s,
       (VALUES (1, '1234 E Example Ave', 'Millcreek', -111.85, 40.69, 689000),
               (2, '12 Test Way', 'Millcreek', -111.86, 40.68, 610000))
         AS v(n, addr, city, x, y, price)
 WHERE s.slug = 'sub01-test'
 ORDER BY v.n;

INSERT INTO core.place (category, name, geom, source_id, created_by, updated_by)
SELECT 'coffee', 'Millcreek Coffee Roasters', ST_SetSRID(ST_MakePoint(-111.852, 40.692), 4326)::geography,
       id, 'test', 'test'
  FROM core.source WHERE slug = 'sub01-test';

INSERT INTO core.scouting_note (author_user_id, client, origin, kind, stance, title, body,
                                created_at, updated_at)
SELECT u.id, 'claude', 'ai_saved', 'opinion', 'likes', 'Jason likes the Example Ave kitchen', 'Big island.',
       now() - interval '3 days', now() - interval '3 days'
  FROM auth.app_user u WHERE u.username = 'jason';
INSERT INTO core.scouting_note_link (note_id, entity_type, entity_id)
SELECT max(n.id), 'listing', (SELECT id FROM core.listing WHERE address_line = '1234 E Example Ave')
  FROM core.scouting_note n;

INSERT INTO core.scouting_note (author_user_id, client, origin, kind, stance, title, created_at, updated_at)
SELECT u.id, 'gemini', 'ai_saved', 'opinion', 'dislikes', 'Anna thinks Example Ave is too loud',
       now() - interval '2 days', now() - interval '2 days'
  FROM auth.app_user u WHERE u.username = 'anna';
INSERT INTO core.scouting_note_link (note_id, entity_type, entity_id)
SELECT max(n.id), 'listing', (SELECT id FROM core.listing WHERE address_line = '1234 E Example Ave')
  FROM core.scouting_note n;

-- The tests send through the egress client only with a mock transport. The pause is off for that test.
UPDATE ops.setting SET value = 'false' WHERE key = 'egress.global_pause';
UPDATE jobs.provider SET enabled = true WHERE key = 'anthropic';
"""


def _up_part(text: str) -> str:
    match = re.search(r"--\s*migrate:up\b(.*?)(?:--\s*migrate:down\b|\Z)", text, re.S)
    assert match, "A migration file has no migrate:up part."
    return match.group(1)


def _ids(conn: psycopg.Connection) -> dict[str, int]:
    def one(query: str) -> int:
        row = conn.execute(query).fetchone()  # type: ignore[arg-type]
        assert row is not None, query
        return int(row[0])

    return {
        "jason": one("SELECT id FROM auth.app_user WHERE username = 'jason'"),
        "anna": one("SELECT id FROM auth.app_user WHERE username = 'anna'"),
        "rate": one("SELECT id FROM auth.app_user WHERE username = 'rate'"),
        "slco": one("SELECT id FROM core.area WHERE slug = 't-slco'"),
        "millcreek": one("SELECT id FROM core.area WHERE slug = 't-millcreek'"),
        "listing": one("SELECT id FROM core.listing WHERE address_line = '1234 E Example Ave'"),
        "listing12": one("SELECT id FROM core.listing WHERE address_line = '12 Test Way'"),
        "place": one("SELECT id FROM core.place WHERE name = 'Millcreek Coffee Roasters'"),
        "note_jason": one("SELECT id FROM core.scouting_note WHERE title LIKE 'Jason likes%'"),
        "note_anna": one("SELECT id FROM core.scouting_note WHERE title LIKE 'Anna thinks%'"),
    }


@pytest.fixture(scope="session")
def template() -> Iterator[dict]:
    url = os.environ.get("SCOUT_TEST_PG_URL")
    if not url:
        if os.environ.get("SCOUT_TEST_REQUIRE_DB") == "1":
            pytest.fail("SCOUT_TEST_REQUIRE_DB is 1, but SCOUT_TEST_PG_URL is not set.")
        pytest.skip("SCOUT_TEST_PG_URL is not set. The database tests do not run.")
    name = "sub01_tpl_" + secrets.token_hex(4)
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name)))
    params = conninfo_to_dict(url)
    dsn = make_conninfo(**dict(params, dbname=name))
    try:
        for path in sorted(MIGRATIONS.glob("*.sql")):
            with psycopg.connect(dsn) as conn:
                conn.execute(_up_part(path.read_text(encoding="utf-8")))  # type: ignore[arg-type]
        with psycopg.connect(dsn, autocommit=True) as conn:
            for role in ("scout_app", "scout_worker", "scout_explorer"):
                conn.execute(
                    sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
                        sql.Identifier(role), sql.Literal(ROLE_PASSWORD)
                    )
                )
            with conn.transaction():
                conn.execute(SEED_SQL)  # type: ignore[arg-type]
            ids = _ids(conn)
        yield {"url": url, "name": name, "params": params, "ids": ids}
    finally:
        with psycopg.connect(url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture
def db(template: dict) -> Iterator[dict]:
    """A new database copied from the template. Yield the DSNs of the roles and the fixture ids."""
    name = f"{template['name']}_{next(_COUNTER)}"
    with psycopg.connect(template["url"], autocommit=True) as admin:
        admin.execute(
            sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(
                sql.Identifier(name), sql.Identifier(template["name"])
            )
        )
    params = template["params"]

    def role(user: str) -> str:
        return make_conninfo(**dict(params, dbname=name, user=user, password=ROLE_PASSWORD))

    try:
        yield {
            "dsn": make_conninfo(**dict(params, dbname=name)),
            "app": role("scout_app"),
            "worker": role("scout_worker"),
            "explorer": role("scout_explorer"),
            "ids": template["ids"],
        }
    finally:
        with psycopg.connect(template["url"], autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))
