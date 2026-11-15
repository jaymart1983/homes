"""Fixtures for the app tests of work package P0-06.

Tests that need a database run only when SCOUT_TEST_PG_URL is set. The value is a superuser URL of an
empty postgis/postgis:16-3.6 server, for example postgresql://postgres:PASSWORD@127.0.0.1:55461/postgres.
scout/ops/ci/app-db-tests.sh starts such a server and sets the variable.

The fixture makes a new database, applies each migration in scout/db/migrations (the up part, one
transaction for each file, as dbmate does), gives the roles a test password and loads test rows.
"""

from __future__ import annotations

import base64
import os
import re
import secrets
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from scout.api.config import Settings, load_settings
from scout.auth.passwords import hash_password

MIGRATIONS = Path(__file__).resolve().parents[2] / "db" / "migrations"
ORIGIN = "https://testserver"
PASSWORD = "correct horse battery staple"
ROLE_PASSWORD = "p006-role-" + secrets.token_hex(8)

# Portal image URLs in the legacy test rows (E-8). No test sends a request to these URLs.
PORTAL_PHOTO = "https://ssl.cdn-redfin.com/photo/92/bigphoto/123/1234567_0.jpg"
PORTAL_ZILLOW_PHOTO = "https://photos.zillowstatic.com/fp/abc123-p_e.jpg"
PORTAL_PAGE = "https://www.redfin.com/ID/Boise/1-Test-St-83702/home/1234567"


def make_env(**extra: str) -> dict[str, str]:
    """Return a complete test environment with new random keys."""
    env = {
        "SCOUT_SESSION_KEY": base64.b64encode(secrets.token_bytes(32)).decode(),
        "SCOUT_SECRET_STORE_KEY": base64.b64encode(secrets.token_bytes(32)).decode(),
        "SCOUT_AI_KEY_STORE_KEY": base64.b64encode(secrets.token_bytes(32)).decode(),
        "SCOUT_DB_APP_PASSWORD": ROLE_PASSWORD,
        "SCOUT_DB_EXPLORER_PASSWORD": ROLE_PASSWORD,
        "SCOUT_DB_READONLY_PASSWORD": ROLE_PASSWORD,
        "SCOUT_PUBLIC_ORIGIN": ORIGIN,
        "SCOUT_WEB_DIR": "/nonexistent",
    }
    env.update(extra)
    return env


@pytest.fixture
def settings() -> Settings:
    return load_settings(make_env())


def _up_part(text: str) -> str:
    match = re.search(r"--\s*migrate:up\b(.*?)(?:--\s*migrate:down\b|\Z)", text, re.S)
    assert match, "A migration file has no migrate:up part."
    return match.group(1)


def apply_migrations(dsn: str) -> None:
    """Apply the up part of each migration file in order, one transaction for each file."""
    for path in sorted(MIGRATIONS.glob("*.sql")):
        with psycopg.connect(dsn) as conn:
            conn.execute(_up_part(path.read_text(encoding="utf-8")))  # type: ignore[arg-type]


SEED_SQL = """
INSERT INTO core.source (slug, name, kind) VALUES ('legacy-redfin', 'Legacy Redfin rows', 'import')
  ON CONFLICT (slug) DO NOTHING;
INSERT INTO core.source (slug, name, kind) VALUES ('user', 'Scout users', 'user')
  ON CONFLICT (slug) DO NOTHING;

-- 250 legacy listings in Boise. Each tenth row has no price. Row 7 is hidden.
INSERT INTO core.listing (address_line, city, state, postal_code, county, address_key, geom, status,
                          list_price, beds, baths, sqft, property_type, source_id, created_by, updated_by,
                          hidden_at, hidden_by)
SELECT g || ' Test St', CASE WHEN mod(g, 2) = 0 THEN 'Boise' ELSE 'Meridian' END, 'ID', '83702', 'Ada',
       g || ' test st 83702',
       ST_SetSRID(ST_MakePoint(-116.2 + g * 0.0001, 43.6 + g * 0.0001), 4326)::geography,
       'unknown',
       CASE WHEN mod(g, 10) = 0 THEN NULL ELSE 300000 + mod(g, 37) * 10000 END,
       3, 2.0, 1800, 'single_family',
       (SELECT id FROM core.source WHERE slug = 'legacy-redfin'), 'migration:legacy', 'migration:legacy',
       CASE WHEN g = 7 THEN now() END, CASE WHEN g = 7 THEN 'user:1' END
  FROM generate_series(1, 250) g;

INSERT INTO core.listing_event (listing_id, at, kind, price, source_id)
SELECT 1, now() - interval '3 days', 'listed', 450000, id FROM core.source WHERE slug = 'legacy-redfin';

INSERT INTO core.place (category, name, geom, city, state, website, source_id, created_by, updated_by)
SELECT 'campground', 'Test Campground', ST_SetSRID(ST_MakePoint(-116.1, 43.7), 4326)::geography,
       'Boise', 'ID', 'https://example.org/camp', id, 'migration:legacy', 'migration:legacy'
  FROM core.source WHERE slug = 'legacy-redfin';

-- A legacy raw record with portal image URLs in the payload (E-8 on the legacy data).
INSERT INTO raw.record (source_id, external_id, content_hash, payload, source_url, entity_type, entity_id)
SELECT id, 'redfin:1234567', '\\x00'::bytea,
       jsonb_build_object('thumbnail_url', %(photo)s::text,
                          'details', jsonb_build_object('photos', jsonb_build_array(%(zphoto)s::text)),
                          'url', %(page)s::text),
       %(page)s, 'listing', 1
  FROM core.source WHERE slug = 'legacy-redfin';
"""


@pytest.fixture(scope="session")
def database() -> Iterator[dict]:
    """Make a new database with all migrations and test rows. Yield its connection data."""
    url = os.environ.get("SCOUT_TEST_PG_URL")
    if not url:
        if os.environ.get("SCOUT_TEST_REQUIRE_DB") == "1":
            pytest.fail("SCOUT_TEST_REQUIRE_DB is 1, but SCOUT_TEST_PG_URL is not set.")
        pytest.skip("SCOUT_TEST_PG_URL is not set. The database tests do not run.")
    name = "p006_" + secrets.token_hex(4)
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name)))
    params = conninfo_to_dict(url)
    params["dbname"] = name
    dsn = make_conninfo(**params)
    try:
        apply_migrations(dsn)
        with psycopg.connect(dsn, autocommit=True) as conn:
            for role in ("scout_app", "scout_explorer", "scout_readonly"):
                conn.execute(
                    sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
                        sql.Identifier(role), sql.Literal(ROLE_PASSWORD)
                    )
                )
            with conn.transaction():
                # A client-side cursor accepts many statements with parameters.
                psycopg.ClientCursor(conn).execute(
                    SEED_SQL,  # type: ignore[arg-type]
                    {"photo": PORTAL_PHOTO, "zphoto": PORTAL_ZILLOW_PHOTO, "page": PORTAL_PAGE},
                )
                has_photo = conn.execute("SELECT to_regclass('core.listing_photo') IS NOT NULL").fetchone()
                if has_photo and has_photo[0]:
                    conn.execute(
                        """
                        INSERT INTO core.listing_photo
                               (listing_id, seq, url_medium, source_id, created_by, updated_by)
                        SELECT 1, 0, %s, id, 'migration:legacy', 'migration:legacy'
                          FROM core.source WHERE slug = 'legacy-redfin'
                        """,
                        (PORTAL_PHOTO,),
                    )
        yield {
            "dsn": dsn,
            "host": params.get("host", "127.0.0.1"),
            "port": params.get("port", "5432"),
            "name": name,
        }
    finally:
        with psycopg.connect(url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture(scope="session")
def db_settings(database: dict) -> Settings:
    return load_settings(
        make_env(
            SCOUT_DB_HOST=database["host"],
            SCOUT_DB_PORT=str(database["port"]),
            SCOUT_DB_NAME=database["name"],
        )
    )


@pytest.fixture
def superuser(database: dict) -> Iterator[psycopg.Connection]:
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        yield conn


def make_user(conn: psycopg.Connection, role: str = "member", password: str = PASSWORD) -> str:
    """Insert a user with a password and no TOTP. Return the user name."""
    username = f"u{secrets.token_hex(4)}"
    conn.execute(
        "INSERT INTO auth.app_user (username, display_name, role, pw_hash) VALUES (%s, %s, %s, %s)",
        (username, username.upper(), role, hash_password(password)),
    )
    return username
