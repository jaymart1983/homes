"""Fixtures for the Scouting plan tests of work package CH-0.

Tests that need a database run only when SCOUT_TEST_PG_URL is set. The value is a superuser URL of an
empty postgis/postgis:16-3.6 server. scout/ops/ci/plan-db-tests.sh starts such a server and sets the variable.

The session fixture makes a new database, applies each migration (the up part, one transaction for each
file, as dbmate does), gives scout_app and scout_worker a test password and loads the fixture rows.
Each test connects as scout_app or scout_worker. Each test rolls back its changes at the end.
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

MIGRATIONS = Path(__file__).resolve().parents[2] / "db" / "migrations"
ROLE_PASSWORD = "ch0-role-" + secrets.token_hex(8)

# Test areas are squares. Salt Lake County holds Millcreek. Ada County holds Boise.
# The Millcreek listing 1 has the school "Oakwood Elementary" in its detail data. Listing 2 has no detail.
# Note 311 is the note of the owner example (subsystem-shared-chat.md 5a.6): Anna, Gemini, on Millcreek.
SEED_SQL = """
INSERT INTO auth.app_user (username, display_name, role) VALUES
  ('jason', 'Jason', 'admin'), ('anna', 'Anna', 'member'), ('agent', 'Agent', 'agent');
INSERT INTO core.source (slug, name, kind) VALUES ('ch0-test', 'CH-0 test rows', 'import');

INSERT INTO core.area (slug, name, kind, region, geom, source_id, created_by, updated_by)
SELECT v.slug, v.name, v.kind, v.region, ST_Multi(ST_MakeEnvelope(v.x1, v.y1, v.x2, v.y2, 4326))::geography,
       s.id, 'test', 'test'
  FROM core.source s,
       (VALUES ('t-slco', 'Salt Lake County', 'county', 'utah', -112.20, 40.40, -111.50, 40.90),
               ('t-millcreek', 'Millcreek', 'city', 'utah', -111.90, 40.66, -111.80, 40.71),
               ('t-sandy', 'Sandy', 'city', 'utah', -111.90, 40.52, -111.80, 40.60),
               ('t-ada', 'Ada County', 'county', 'boise', -116.50, 43.40, -115.90, 43.80),
               ('t-boise', 'Boise', 'city', 'boise', -116.30, 43.55, -116.10, 43.70))
         AS v(slug, name, kind, region, x1, y1, x2, y2)
 WHERE s.slug = 'ch0-test';

INSERT INTO core.listing (address_line, city, state, address_key, geom, status, list_price, beds, baths, sqft,
                          source_id, created_by, updated_by)
SELECT v.addr, v.city, v.st, lower(v.addr), ST_SetSRID(ST_MakePoint(v.x, v.y), 4326)::geography, 'active',
       v.price, 4, 2.5, 2400, s.id, 'test', 'test'
  FROM core.source s,
       (VALUES (1, '1234 E Example Ave', 'Millcreek', 'UT', -111.85, 40.69, 689000),
               (2, '2200 E Other Rd', 'Millcreek', 'UT', -111.86, 40.68, 610000),
               (3, '400 N Boise St', 'Boise', 'ID', -116.20, 43.62, 550000),
               (4, '1250 E Example Ave', 'Millcreek', 'UT', -111.851, 40.691, 700000))
         AS v(n, addr, city, st, x, y, price)
 WHERE s.slug = 'ch0-test'
 ORDER BY v.n;

INSERT INTO core.listing_detail (listing_id, schools, fetched_at, source_id, created_by, updated_by)
SELECT l.id, '[{"name": "Oakwood Elementary", "grades": "K-6"}, {"name": "Example Jr High"}]'::jsonb, now(),
       l.source_id, 'test', 'test'
  FROM core.listing l WHERE l.address_line = '1234 E Example Ave';

INSERT INTO core.place (category, name, geom, source_id, created_by, updated_by)
SELECT 'other', 'Millcreek Coffee', ST_SetSRID(ST_MakePoint(-111.852, 40.692), 4326)::geography,
       id, 'test', 'test'
  FROM core.source WHERE slug = 'ch0-test';
"""

NOTES_SQL = """
-- Note A: the owner example. Anna, Gemini, on area Millcreek, about Oakwood Elementary. Three days old.
INSERT INTO core.scouting_note (author_user_id, client, origin, kind, stance, title, body, topics,
                                subject_kind, subject_name, created_at, updated_at)
SELECT u.id, 'gemini', 'ai_saved', 'opinion', 'likes', 'Oakwood Elementary is very good',
       'We read the school pages together.', '{schools}', 'school', 'Oakwood Elementary',
       now() - interval '3 days', now() - interval '3 days'
  FROM auth.app_user u WHERE u.username = 'anna';
INSERT INTO core.scouting_note_link (note_id, entity_type, entity_id)
SELECT max(n.id), 'area', (SELECT id FROM core.area WHERE slug = 't-millcreek') FROM core.scouting_note n;

-- Note B: Anna on Boise schools. One day old.
INSERT INTO core.scouting_note (author_user_id, client, origin, kind, stance, title, topics,
                                created_at, updated_at)
SELECT u.id, 'claude', 'ai_saved', 'opinion', 'likes', 'Boise schools look fine', '{schools}',
       now() - interval '1 day', now() - interval '1 day'
  FROM auth.app_user u WHERE u.username = 'anna';
INSERT INTO core.scouting_note_link (note_id, entity_type, entity_id)
SELECT max(n.id), 'area', (SELECT id FROM core.area WHERE slug = 't-boise') FROM core.scouting_note n;

-- Note C: Jason on Millcreek, no topic. Two days old.
INSERT INTO core.scouting_note (author_user_id, client, origin, kind, stance, title, created_at, updated_at)
SELECT u.id, 'ui', 'typed', 'opinion', 'dislikes', 'Millcreek traffic is bad',
       now() - interval '2 days', now() - interval '2 days'
  FROM auth.app_user u WHERE u.username = 'jason';
INSERT INTO core.scouting_note_link (note_id, entity_type, entity_id)
SELECT max(n.id), 'area', (SELECT id FROM core.area WHERE slug = 't-millcreek') FROM core.scouting_note n;

-- Note D: Jason, a school note with no link. Ten hours old. The newest school note.
INSERT INTO core.scouting_note (author_user_id, client, origin, kind, title, topics, created_at, updated_at)
SELECT u.id, 'claude', 'ai_saved', 'question', 'Ask about the school boundaries', '{schools}',
       now() - interval '10 hours', now() - interval '10 hours'
  FROM auth.app_user u WHERE u.username = 'jason';

-- Note E: Jason, a household criterion with no link.
INSERT INTO core.scouting_note (author_user_id, client, origin, kind, title, created_at, updated_at)
SELECT u.id, 'scout_chat', 'ai_saved', 'criterion', 'a basement for the workshop',
       now() - interval '4 days', now() - interval '4 days'
  FROM auth.app_user u WHERE u.username = 'jason';

-- Note F: Anna likes Millcreek. Opposite stance to note C on the same link.
INSERT INTO core.scouting_note (author_user_id, client, origin, kind, stance, title, created_at, updated_at)
SELECT u.id, 'ui', 'typed', 'opinion', 'likes', 'Millcreek has great parks',
       now() - interval '5 days', now() - interval '5 days'
  FROM auth.app_user u WHERE u.username = 'anna';
INSERT INTO core.scouting_note_link (note_id, entity_type, entity_id)
SELECT max(n.id), 'area', (SELECT id FROM core.area WHERE slug = 't-millcreek') FROM core.scouting_note n;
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
def database() -> Iterator[dict]:
    """Make a new database with all migrations and the fixture rows. Yield the DSNs and the fixture ids."""
    url = os.environ.get("SCOUT_TEST_PG_URL")
    if not url:
        if os.environ.get("SCOUT_TEST_REQUIRE_DB") == "1":
            pytest.fail("SCOUT_TEST_REQUIRE_DB is 1, but SCOUT_TEST_PG_URL is not set.")
        pytest.skip("SCOUT_TEST_PG_URL is not set. The database tests do not run.")
    name = "ch0_" + secrets.token_hex(4)
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name)))
    params = conninfo_to_dict(url)
    params["dbname"] = name
    dsn = make_conninfo(**params)
    try:
        apply_migrations(dsn)
        with psycopg.connect(dsn, autocommit=True) as conn:
            for role in ("scout_app", "scout_worker"):
                conn.execute(
                    sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
                        sql.Identifier(role), sql.Literal(ROLE_PASSWORD)
                    )
                )
            with conn.transaction():
                conn.execute(SEED_SQL)  # type: ignore[arg-type]
                conn.execute(NOTES_SQL)  # type: ignore[arg-type]
            ids = _fixture_ids(conn)
        yield {
            "dsn": dsn,
            "app": make_conninfo(**dict(params, user="scout_app", password=ROLE_PASSWORD)),
            "worker": make_conninfo(**dict(params, user="scout_worker", password=ROLE_PASSWORD)),
            "ids": ids,
        }
    finally:
        with psycopg.connect(url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


def _fixture_ids(conn: psycopg.Connection) -> dict[str, int]:
    def one(query: str) -> int:
        row = conn.execute(query).fetchone()  # type: ignore[arg-type]
        assert row is not None, query
        return int(row[0])

    return {
        "jason": one("SELECT id FROM auth.app_user WHERE username = 'jason'"),
        "anna": one("SELECT id FROM auth.app_user WHERE username = 'anna'"),
        "millcreek": one("SELECT id FROM core.area WHERE slug = 't-millcreek'"),
        "sandy": one("SELECT id FROM core.area WHERE slug = 't-sandy'"),
        "boise": one("SELECT id FROM core.area WHERE slug = 't-boise'"),
        "slco": one("SELECT id FROM core.area WHERE slug = 't-slco'"),
        "listing_school": one("SELECT id FROM core.listing WHERE address_line = '1234 E Example Ave'"),
        "listing_plain": one("SELECT id FROM core.listing WHERE address_line = '2200 E Other Rd'"),
        "listing_boise": one("SELECT id FROM core.listing WHERE address_line = '400 N Boise St'"),
        "listing_near": one("SELECT id FROM core.listing WHERE address_line = '1250 E Example Ave'"),
        "place": one("SELECT id FROM core.place WHERE name = 'Millcreek Coffee'"),
        "note_oakwood": one(
            "SELECT id FROM core.scouting_note WHERE title = 'Oakwood Elementary is very good'"
        ),
        "note_boise": one("SELECT id FROM core.scouting_note WHERE title = 'Boise schools look fine'"),
        "note_traffic": one("SELECT id FROM core.scouting_note WHERE title = 'Millcreek traffic is bad'"),
        "note_question": one(
            "SELECT id FROM core.scouting_note WHERE title = 'Ask about the school boundaries'"
        ),
        "note_criterion": one(
            "SELECT id FROM core.scouting_note WHERE title = 'a basement for the workshop'"
        ),
        "note_parks": one("SELECT id FROM core.scouting_note WHERE title = 'Millcreek has great parks'"),
    }
