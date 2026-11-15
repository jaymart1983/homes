"""L10b tests of the photo API against a real database (set SCOUT_TEST_PG_URL, see conftest.py).

Acceptance check (PLAN.md row L10b): the server signs keep URLs only for a favorite or a core.candidate
row. OWNER-DECISIONS.md adds the photo filter set of the setting photos.keep. Each other listing gets view
URLs. A listing that fails listings.detail_filter gets no URL (row L10).
"""

from __future__ import annotations

import json
import secrets
from collections.abc import Iterator
from urllib.parse import parse_qs, urlsplit

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from scout.api import photos
from scout.api.app import create_app
from scout.api.config import load_settings
from scout.auth.deps import require_any_session, require_user
from scout.auth.sessions import SessionInfo
from tests.app.conftest import ORIGIN, ROLE_PASSWORD, apply_migrations, make_env
from tests.jobs.test_photo_keep_db import OWNER_FILTER, SEED, _photo_rows

KEY = bytes(range(32))


@pytest.fixture(scope="module")
def api_db() -> Iterator[str]:
    import os

    url = os.environ.get("SCOUT_TEST_PG_URL")
    if not url:
        if os.environ.get("SCOUT_TEST_REQUIRE_DB") == "1":
            pytest.fail("SCOUT_TEST_REQUIRE_DB is 1, but SCOUT_TEST_PG_URL is not set.")
        pytest.skip("SCOUT_TEST_PG_URL is not set. The database tests do not run.")
    name = "l10b_api_" + secrets.token_hex(4)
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
                conn.execute(SEED)  # type: ignore[arg-type]
                with conn.cursor() as cur:
                    cur.executemany(
                        """
                        INSERT INTO core.listing_photo (listing_id, seq, url_medium, url_large, gone_at,
                                                        source_id, created_by, updated_by)
                        SELECT %s, %s, %s, %s, CASE WHEN %s THEN now() END, id, 'test', 'test'
                          FROM core.source WHERE slug = 'l10b-test'
                        """,
                        _photo_rows(),
                    )
        yield dsn
    finally:
        with psycopg.connect(url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


def _session() -> SessionInfo:
    return SessionInfo(
        id=1,
        user_id=1,
        username="anna",
        display_name="Anna",
        role="admin",
        mfa_passed=True,
        totp_enrolled=True,
        csrf_token_hash=None,
    )


@pytest.fixture(scope="module")
def client(api_db: str) -> Iterator[TestClient]:
    params = conninfo_to_dict(api_db)
    settings = load_settings(
        make_env(
            SCOUT_DB_HOST=str(params.get("host", "127.0.0.1")),
            SCOUT_DB_PORT=str(params.get("port", "5432")),
            SCOUT_DB_NAME=str(params["dbname"]),
        )
    )
    app = create_app(settings)
    app.dependency_overrides[require_any_session] = _session
    app.dependency_overrides[require_user] = _session
    with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        app.state.img_proxy = photos.ProxyConfig(key=KEY, origin=photos.DEFAULT_PROXY_ORIGIN)
        yield c


@pytest.fixture
def su(api_db: str) -> Iterator[psycopg.Connection]:
    with psycopg.connect(api_db, autocommit=True) as conn:
        conn.execute(
            """
            DELETE FROM core.note;
            DROP TABLE IF EXISTS core.candidate;
            DELETE FROM ops.setting WHERE key = 'listings.detail_filter';
            UPDATE ops.setting SET value = '{"filter_set": false}' WHERE key = 'photos.keep';
            """
        )
        yield conn


def favorite(conn: psycopg.Connection, listing_id: int) -> None:
    conn.execute(
        """
        INSERT INTO core.note (entity_type, entity_id, author_user_id, via, is_favorite)
        SELECT 'listing', %s, id, 'ui', true FROM auth.app_user WHERE username = 'anna'
        """,
        (listing_id,),
    )


def purposes(body: dict) -> list[tuple[int, str, str]]:
    """Return (seq, size, purpose) for each photo URL. The purpose comes from the signature check."""
    found = []
    for photo in body["photos"]:
        for size, field in (("m", "medium"), ("l", "large")):
            parts = urlsplit(photo[field])
            assert parts.hostname == "img.scoutguide.net"
            path = parts.path[len(f"/r/{size}") :]
            query = parse_qs(parts.query)
            e, s = int(query["e"][0]), query["s"][0]
            match = [p for p in ("view", "keep") if photos.url_signature(KEY, p, size, path, e) == s]
            assert len(match) == 1
            found.append((photo["seq"], size, match[0]))
    return found


def test_a_listing_that_the_app_does_not_keep_gets_view_urls(client: TestClient, su) -> None:
    body = client.get("/api/listings/1/photos").json()
    assert body["keep"] is None
    assert {p for _s, _z, p in purposes(body)} == {"view"}


def test_a_favorite_gets_keep_urls_for_both_sizes(client: TestClient, su) -> None:
    favorite(su, 1)
    body = client.get("/api/listings/1/photos").json()
    assert body["keep"] == "favorite"
    assert purposes(body) == [(0, "m", "keep"), (0, "l", "keep"), (2, "m", "keep"), (2, "l", "keep")]
    assert "cdn-redfin.com" not in json.dumps(body)


def test_the_filter_set_gets_keep_urls_for_the_large_photos_only(client: TestClient, su) -> None:
    su.execute("UPDATE ops.setting SET value = %s WHERE key = 'photos.keep'", (json.dumps(OWNER_FILTER),))
    body = client.get("/api/listings/2/photos").json()
    assert body["keep"] == "filter_set"
    assert purposes(body) == [(0, "m", "view"), (0, "l", "keep"), (1, "m", "view"), (1, "l", "keep")]
    # Listing 5 is below the filter price.
    assert client.get("/api/listings/5/photos").json()["keep"] is None


def test_an_off_market_listing_leaves_the_filter_set(client: TestClient, su) -> None:
    """Review finding: a closed listing in the filter values gets view URLs. A favorite keeps its copy."""
    su.execute("UPDATE ops.setting SET value = %s WHERE key = 'photos.keep'", (json.dumps(OWNER_FILTER),))
    try:
        for status in ("off_market", "sold"):
            su.execute("UPDATE core.listing SET status = %s WHERE id = 2", (status,))
            body = client.get("/api/listings/2/photos").json()
            assert body["keep"] is None
            assert {p for _s, _z, p in purposes(body)} == {"view"}
        favorite(su, 2)
        body = client.get("/api/listings/2/photos").json()
        assert body["keep"] == "favorite"
        assert {p for _s, _z, p in purposes(body)} == {"keep"}
    finally:
        su.execute("UPDATE core.listing SET status = 'active' WHERE id = 2")


def test_a_candidate_row_gets_keep_urls(client: TestClient, su) -> None:
    su.execute(
        """
        CREATE TABLE core.candidate (
          id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
          listing_id bigint NOT NULL REFERENCES core.listing(id),
          state text NOT NULL DEFAULT 'new'
        );
        GRANT SELECT ON core.candidate TO scout_app;
        INSERT INTO core.candidate (listing_id, state) VALUES (5, 'new'), (1, 'not_for_us');
        """
    )
    assert client.get("/api/listings/5/photos").json()["keep"] == "candidate"
    # A candidate that a person marked "not for us" gets view URLs.
    assert client.get("/api/listings/1/photos").json()["keep"] is None


def test_a_favorite_outside_the_detail_filter_gets_no_url(client: TestClient, su) -> None:
    favorite(su, 3)  # Outside the price band.
    body = client.get("/api/listings/3/photos").json()
    assert body["photos"] == [] and body["keep"] is None
    su.execute(
        "INSERT INTO ops.setting (key, value, updated_by) VALUES ('listings.detail_filter', %s, 'test')",
        (json.dumps({"min_sqft": 2500}),),
    )
    favorite(su, 1)  # 2,000 sqft
    body = client.get("/api/listings/1/photos").json()
    assert body["photos"] == [] and body["filter"]["reason"] == "below_min_sqft"


def test_a_bad_keep_setting_keeps_favorites_only(client: TestClient, su) -> None:
    su.execute("UPDATE ops.setting SET value = '{\"filter_set\": true}' WHERE key = 'photos.keep'")
    assert client.get("/api/listings/2/photos").json()["keep"] is None
    favorite(su, 2)
    assert client.get("/api/listings/2/photos").json()["keep"] == "favorite"
