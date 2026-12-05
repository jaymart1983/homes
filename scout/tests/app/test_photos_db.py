"""L10 tests against a real database (set SCOUT_TEST_PG_URL, see conftest.py).

The tests use their own database, so that the listing counts of the P0-06 tests do not change.
Checks: the server signs no proxy URL for a listing that fails listings.detail_filter (a listing below the
square-feet minimum), the price band, gone photos, hidden listings, and the signed alert route.
"""

from __future__ import annotations

import json
import secrets
import time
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
from tests.app.test_photos_unit import CONTRACT, KEY

PHOTO = "https://ssl.cdn-redfin.com/photo/48/islphoto/{n:03d}/genIslnoResize.{mls}_{seq}_1.jpg"
LARGE = "https://ssl.cdn-redfin.com/photo/48/bigphoto/{n:03d}/{mls}_{seq}_1.jpg"

SEED = """
INSERT INTO core.source (slug, name, kind) VALUES ('test-redfin', 'Test rows', 'import');
INSERT INTO core.listing (id, address_line, city, state, postal_code, county, address_key, geom, status,
                          list_price, in_band, beds, baths, sqft, property_type, source_id, created_by,
                          updated_by, hidden_at, hidden_by)
OVERRIDING SYSTEM VALUE
SELECT v.id, v.id || ' Photo St', 'Salt Lake City', 'UT', '84101', 'Salt Lake', v.id || ' photo st 84101',
       ST_SetSRID(ST_MakePoint(-111.9 + v.id * 0.001, 40.7), 4326)::geography, 'active',
       v.price, v.in_band, 3, 2.0, v.sqft, 'single_family', s.id, 'test', 'test',
       CASE WHEN v.hidden THEN now() END, CASE WHEN v.hidden THEN 'test' END
  FROM (VALUES (1, 450000, true, 2000, false),   -- passes each filter
               (2, 400000, true, 1200, false),   -- below a square-feet minimum of 1500
               (3, 1300000, false, 2500, false), -- outside the price band
               (4, 450000, true, 2000, true),    -- hidden
               (5, NULL, true, NULL, false)      -- no price and no square feet
       ) AS v(id, price, in_band, sqft, hidden),
       core.source s
 WHERE s.slug = 'test-redfin';
"""


def _photo_rows(listing_id: int, count: int, gone: set[int] | None = None) -> list[tuple]:
    mls = f"9{listing_id:07d}"
    rows = []
    for seq in range(count):
        rows.append(
            (
                listing_id,
                seq,
                PHOTO.format(n=listing_id, mls=mls, seq=seq),
                LARGE.format(n=listing_id, mls=mls, seq=seq),
                seq in (gone or set()),
            )
        )
    return rows


@pytest.fixture(scope="module")
def l10_db() -> Iterator[str]:
    """Make a new database with all migrations and the L10 test rows. Yield its name."""
    import os

    url = os.environ.get("SCOUT_TEST_PG_URL")
    if not url:
        if os.environ.get("SCOUT_TEST_REQUIRE_DB") == "1":
            pytest.fail("SCOUT_TEST_REQUIRE_DB is 1, but SCOUT_TEST_PG_URL is not set.")
        pytest.skip("SCOUT_TEST_PG_URL is not set. The database tests do not run.")
    name = "l10_" + secrets.token_hex(4)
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
                rows = (
                    _photo_rows(1, 4, gone={2})
                    + _photo_rows(2, 3)
                    + _photo_rows(3, 3)
                    + _photo_rows(4, 2)
                    + _photo_rows(5, 1)
                )
                with conn.cursor() as cur:
                    cur.executemany(
                        """
                        INSERT INTO core.listing_photo (listing_id, seq, url_medium, url_large, gone_at,
                                                        source_id, created_by, updated_by)
                        SELECT %s, %s, %s, %s, CASE WHEN %s THEN now() END, id, 'test', 'test'
                          FROM core.source WHERE slug = 'test-redfin'
                        """,
                        rows,
                    )
        yield dsn
    finally:
        with psycopg.connect(url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


def _session() -> SessionInfo:
    return SessionInfo(
        id=1,
        user_id=1,
        username="tester",
        display_name="Tester",
        role="member",
        mfa_passed=True,
        totp_enrolled=True,
        csrf_token_hash=None,
    )


@pytest.fixture(scope="module")
def client(l10_db: str) -> Iterator[TestClient]:
    params = conninfo_to_dict(l10_db)
    settings = load_settings(
        make_env(
            SCOUT_DB_HOST=str(params.get("host", "127.0.0.1")),
            SCOUT_DB_PORT=str(params.get("port", "5432")),
            SCOUT_DB_NAME=str(params["dbname"]),
        )
    )
    app = create_app(settings)
    # The session check has its own P0-06 tests. These tests check the photo rules only.
    app.dependency_overrides[require_any_session] = _session
    app.dependency_overrides[require_user] = _session
    with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        app.state.img_proxy = photos.ProxyConfig(key=KEY, origin=photos.DEFAULT_PROXY_ORIGIN)
        yield c


@pytest.fixture
def setting(l10_db: str) -> Iterator[psycopg.Connection]:
    """Yield a superuser connection. Remove the filter setting after the test."""
    with psycopg.connect(l10_db, autocommit=True) as conn:
        yield conn
        conn.execute("DELETE FROM ops.setting WHERE key = %s", (photos.SETTING_KEY,))


def _set_filter(conn: psycopg.Connection, value: dict) -> None:
    conn.execute(
        """
        INSERT INTO ops.setting (key, value, updated_by) VALUES (%s, %s, 'test')
        ON CONFLICT (key) DO UPDATE SET value = excluded.value
        """,
        (photos.SETTING_KEY, json.dumps(value)),
    )


def _assert_no_signed_url(text: str) -> None:
    assert "img.scoutguide.net" not in text
    assert "/r/m/" not in text and "/r/l/" not in text
    assert "cdn-redfin.com" not in text


# Photo URLs and the detail filter -----------------------------------------------------------------


def test_listing_in_the_filter_gets_signed_urls(client: TestClient) -> None:
    r = client.get("/api/listings/1/photos")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["filter"] == {"passes": True, "reason": None, "message": None}
    assert body["proxy_ready"] is True
    assert [p["seq"] for p in body["photos"]] == [0, 1, 3]  # seq 2 is gone.
    assert KEY is not None
    for photo in body["photos"]:
        for size, field in (("m", "medium"), ("l", "large")):
            parts = urlsplit(photo[field])
            assert parts.scheme == "https" and parts.hostname == "img.scoutguide.net"
            assert parts.path.startswith(f"/r/{size}/photo/48/")
            query = parse_qs(parts.query)
            path = parts.path[len(f"/r/{size}") :]
            expected = photos.url_signature(KEY, "view", size, path, int(query["e"][0]))
            assert query["s"] == [expected]
            assert int(query["e"][0]) - time.time() <= 8 * 86400
    assert "cdn-redfin.com" not in r.text


def test_listing_below_the_square_feet_minimum_gets_no_url(client: TestClient, setting) -> None:
    _set_filter(setting, {"min_sqft": 1500})
    r = client.get("/api/listings/2/photos")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["filter"] == {
        "passes": False,
        "reason": "below_min_sqft",
        "message": "Photos outside your filter",
    }
    assert body["photos"] == []
    _assert_no_signed_url(r.text)
    # Listing 1 has 2,000 square feet and still passes.
    assert client.get("/api/listings/1/photos").json()["filter"]["passes"] is True
    # A listing with no square feet value fails a set minimum.
    r5 = client.get("/api/listings/5/photos")
    assert r5.json()["filter"]["reason"] == "below_min_sqft"
    _assert_no_signed_url(r5.text)


def test_same_listing_passes_with_no_minimum(client: TestClient) -> None:
    body = client.get("/api/listings/2/photos").json()
    assert body["filter"]["passes"] is True and len(body["photos"]) == 3
    # No price is "in band" (L1 rule). With no minimum the listing gets its photos.
    assert client.get("/api/listings/5/photos").json()["filter"]["passes"] is True


def test_listing_outside_the_price_band_gets_no_url(client: TestClient) -> None:
    r = client.get("/api/listings/3/photos")
    assert r.status_code == 200
    assert r.json()["filter"]["reason"] == "outside_price_band"
    assert r.json()["photos"] == []
    _assert_no_signed_url(r.text)


def test_bad_filter_setting_signs_nothing(client: TestClient, setting) -> None:
    _set_filter(setting, {"min_sqft": "big"})
    r = client.get("/api/listings/1/photos")
    assert r.status_code == 200
    assert r.json()["filter"]["reason"] == "filter_not_valid"
    _assert_no_signed_url(r.text)


def test_hidden_and_unknown_listings_give_404(client: TestClient) -> None:
    assert client.get("/api/listings/4/photos").status_code == 404
    assert client.get("/api/listings/999999/photos").status_code == 404


def test_no_proxy_key_gives_no_url(client: TestClient) -> None:
    app = client.app
    saved = app.state.img_proxy  # type: ignore[attr-defined]
    app.state.img_proxy = photos.ProxyConfig(key=None, origin=photos.DEFAULT_PROXY_ORIGIN)  # type: ignore[attr-defined]
    try:
        r = client.get("/api/listings/1/photos")
        assert r.status_code == 200
        assert r.json()["proxy_ready"] is False and r.json()["photos"] == []
        _assert_no_signed_url(r.text)
    finally:
        app.state.img_proxy = saved  # type: ignore[attr-defined]


# Alert route --------------------------------------------------------------------------------------


def _post_alert(client: TestClient, payload: dict, ts: int | None = None, key: bytes | None = KEY) -> int:
    assert key is not None
    body = json.dumps(payload, separators=(",", ":")).encode()
    stamp = str(int(time.time()) if ts is None else ts)
    headers = {
        "Content-Type": "application/json",
        photos.TIMESTAMP_HEADER: stamp,
        photos.SIGNATURE_HEADER: photos.alert_signature(key, stamp, body),
    }
    return client.post("/api/photo-proxy/alert", content=body, headers=headers).status_code


def _notifications(dsn: str, trip_id: str) -> list[tuple]:
    with psycopg.connect(dsn) as conn:
        return conn.execute(
            "SELECT kind, severity, user_id, title, body FROM ops.notification WHERE refs->>'trip_id' = %s",
            (trip_id,),
        ).fetchall()


def test_signed_alert_writes_one_notification(client: TestClient, l10_db: str) -> None:
    trip = f"trip-{int(time.time() * 1000)}"
    payload = {
        "kind": "photo_proxy.paused",
        "trip_id": trip,
        "paused_at": "2026-11-14T10:00:00.000Z",
        "paused_until": "2026-11-14T11:00:00.000Z",
        "consecutive_trips": 1,
        "rule": "known_403",
        "origin_responses": 9,
        "known_blocks": 5,
        "block_responses": 5,
        "groups": 3,
    }
    assert _post_alert(client, payload) == 200
    rows = _notifications(l10_db, trip)
    assert len(rows) == 1
    kind, severity, user_id, title, text = rows[0]
    assert (kind, severity, user_id) == ("photo_proxy.paused", "alert", None)
    assert "1 hour" in title and "5" in text and "known_403" in text
    # A repeat of the same trip writes no second row.
    assert _post_alert(client, payload) == 200
    assert len(_notifications(l10_db, trip)) == 1


def test_test_alert_is_info(client: TestClient, l10_db: str) -> None:
    trip = f"test-{int(time.time() * 1000)}"
    assert (
        _post_alert(client, {"kind": "photo_proxy.test", "trip_id": trip, "sent_for": "runbook check"}) == 200
    )
    assert [r[:2] for r in _notifications(l10_db, trip)] == [("photo_proxy.test", "info")]


def test_bad_alerts_write_nothing(client: TestClient, l10_db: str) -> None:
    trip = f"trip-{int(time.time() * 1000) + 7}"
    payload = {"kind": "photo_proxy.paused", "trip_id": trip}
    assert _post_alert(client, payload, key=bytes(32)) == 401
    assert _post_alert(client, payload, ts=int(time.time()) - 3600) == 401
    assert _post_alert(client, {"kind": "other.kind", "trip_id": trip}) == 400
    assert _post_alert(client, {"kind": "photo_proxy.paused", "trip_id": "x' OR 1=1"}) == 400
    assert _notifications(l10_db, trip) == []


def test_contract_file_is_shared() -> None:
    assert CONTRACT["proxy_origin"] == photos.DEFAULT_PROXY_ORIGIN
    assert CONTRACT["signature"]["sizes"] == list(photos.SIZES)
