"""P0-06 tests against a real database (set SCOUT_TEST_PG_URL, see conftest.py).

Covered checks: Argon2 login, TOTP enroll with recovery codes, encrypted TOTP secret, cookie flags,
CSRF and Origin checks, login rate limit, explorer catalog and keyset paging, the auth schema refusal
for scout_explorer, listing GeoJSON with ETag, and E-8 on the legacy test rows.
"""

from __future__ import annotations

import base64
import json
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from fastapi.testclient import TestClient

from scout.api.app import create_app
from scout.api.config import Settings
from scout.auth import totp
from scout.auth.crypto import SecretBox
from scout.auth.routes import totp_context
from scout.auth.sessions import CSRF_COOKIE, CSRF_HEADER, SESSION_COOKIE
from tests.app.conftest import ORIGIN, PASSWORD, PORTAL_PAGE, ROLE_PASSWORD, make_user

PORTAL_IMAGE_MARKERS = ("cdn-redfin.com", "zillowstatic.com", "rdcpix.com")


@pytest.fixture(scope="module")
def client(db_settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(db_settings), base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        yield c


def _new_client(db_settings: Settings) -> TestClient:
    return TestClient(create_app(db_settings), base_url=ORIGIN, headers={"Origin": ORIGIN})


def _csrf(c: TestClient) -> dict[str, str]:
    return {CSRF_HEADER: c.cookies.get(CSRF_COOKIE) or ""}


def _code(secret_b32: str, offset: int = 0) -> str:
    secret = base64.b32decode(secret_b32 + "=" * (-len(secret_b32) % 8))
    return totp.code_at(secret, int(time.time() // totp.STEP_SECONDS) + offset)


def _enroll(c: TestClient, username: str) -> tuple[str, list[str]]:
    """Log in a new user, enroll TOTP and return the base32 secret and the recovery codes."""
    r = c.post("/api/auth/login", json={"username": username, "password": PASSWORD, "device_label": "test"})
    assert r.status_code == 200, r.text
    assert r.json()["next"] == "enroll"
    r = c.post("/api/auth/totp/enroll/start", json={"password": PASSWORD}, headers=_csrf(c))
    assert r.status_code == 200, r.text
    start = r.json()
    r = c.post(
        "/api/auth/totp/enroll/confirm",
        json={"enroll_token": start["enroll_token"], "code": _code(start["secret"])},
        headers=_csrf(c),
    )
    assert r.status_code == 200, r.text
    return start["secret"], r.json()["recovery_codes"]


@pytest.fixture(scope="module")
def full_client(db_settings: Settings, database: dict) -> Iterator[TestClient]:
    """A client with a full session of a member."""
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        username = make_user(conn, "member")
    with _new_client(db_settings) as c:
        _enroll(c, username)
        yield c


# Login, TOTP, recovery codes ------------------------------------------------------------------------


def test_login_enroll_and_totp_flow(db_settings: Settings, superuser: psycopg.Connection) -> None:
    username = make_user(superuser, "admin")
    with _new_client(db_settings) as c:
        r = c.post("/api/auth/login", json={"username": username, "password": PASSWORD})
        assert r.status_code == 200
        pending_token = c.cookies.get(SESSION_COOKIE)
        # A pending session cannot read data.
        assert c.get("/api/auth/me").status_code == 401
        assert c.get("/api/listings.geojson").status_code == 401
        # The enroll needs the password.
        r = c.post("/api/auth/totp/enroll/start", json={"password": "wrong password!"}, headers=_csrf(c))
        assert r.status_code == 401
        r = c.post("/api/auth/totp/enroll/start", json={"password": PASSWORD}, headers=_csrf(c))
        start = r.json()
        assert start["otpauth_uri"].startswith("otpauth://totp/")
        r = c.post(
            "/api/auth/totp/enroll/confirm",
            json={
                "enroll_token": start["enroll_token"],
                "code": "000000" if _code(start["secret"]) != "000000" else "111111",
            },
            headers=_csrf(c),
        )
        assert r.status_code == 401
        r = c.post(
            "/api/auth/totp/enroll/confirm",
            json={"enroll_token": start["enroll_token"], "code": _code(start["secret"])},
            headers=_csrf(c),
        )
        assert r.status_code == 200, r.text
        codes = r.json()["recovery_codes"]
        assert len(codes) == 10
        # The full session has a new token (no session fixation).
        assert c.cookies.get(SESSION_COOKIE) != pending_token
        me = c.get("/api/auth/me").json()
        assert me["username"] == username and me["role"] == "admin" and me["totp_enrolled"]

    # The TOTP secret is encrypted with the secret store key. Recovery codes are Argon2 hashes.
    row = superuser.execute(
        "SELECT id, pw_hash, totp_secret_enc FROM auth.app_user WHERE username = %s", (username,)
    ).fetchone()
    assert row is not None
    user_id, pw_hash, enc = row
    assert pw_hash.startswith("$argon2id$")
    secret = base64.b32decode(start["secret"] + "=" * (-len(start["secret"]) % 8))
    assert secret not in bytes(enc)
    assert SecretBox(db_settings.secret_store_key).decrypt(bytes(enc), totp_context(user_id)) == secret
    hashes = [
        h
        for (h,) in superuser.execute(
            "SELECT code_hash FROM auth.recovery_code WHERE user_id = %s", (user_id,)
        )
    ]
    assert len(hashes) == 10 and all(h.startswith("$argon2id$") for h in hashes)
    assert not any(code in h for h in hashes for code in codes)

    # Second login with TOTP.
    with _new_client(db_settings) as c:
        r = c.post("/api/auth/login", json={"username": username, "password": PASSWORD})
        assert r.json()["next"] == "totp"
        assert c.post("/api/auth/totp", json={"code": "12345"}, headers=_csrf(c)).status_code == 401
        r = c.post("/api/auth/totp", json={"code": _code(start["secret"])}, headers=_csrf(c))
        assert r.status_code == 200, r.text
        assert c.get("/api/auth/me").status_code == 200
        # A full session cannot replace TOTP without the password.
        r = c.post("/api/auth/totp/enroll/start", json={"password": "wrong password!"}, headers=_csrf(c))
        assert r.status_code == 401
        assert c.post("/api/auth/logout", headers=_csrf(c)).status_code == 200
        assert c.get("/api/auth/me").status_code == 401

    # Login with a recovery code. Each code works one time.
    for expected in (200, 401):
        with _new_client(db_settings) as c:
            c.post("/api/auth/login", json={"username": username, "password": PASSWORD})
            # A pending session of an enrolled user cannot start a new enroll.
            r = c.post("/api/auth/totp/enroll/start", json={"password": PASSWORD}, headers=_csrf(c))
            assert r.status_code == 401
            r = c.post("/api/auth/recovery", json={"code": codes[0].upper()}, headers=_csrf(c))
            assert r.status_code == expected, r.text


def test_cookie_flags(db_settings: Settings, superuser: psycopg.Connection) -> None:
    username = make_user(superuser)
    with _new_client(db_settings) as c:
        r = c.post("/api/auth/login", json={"username": username, "password": PASSWORD})
    cookies = r.headers.get_list("set-cookie")
    session = next(h for h in cookies if h.startswith(SESSION_COOKIE + "="))
    parts = [p.strip().lower() for p in session.split(";")]
    assert "httponly" in parts and "secure" in parts and "path=/" in parts and "samesite=lax" in parts
    assert not any(p.startswith("domain=") for p in parts)
    csrf = next(h for h in cookies if h.startswith(CSRF_COOKIE + "="))
    csrf_parts = [p.strip().lower() for p in csrf.split(";")]
    assert "secure" in csrf_parts and "httponly" not in csrf_parts and "samesite=lax" in csrf_parts


def test_wrong_password_and_unknown_user(client: TestClient, superuser: psycopg.Connection) -> None:
    username = make_user(superuser)
    assert (
        client.post("/api/auth/login", json={"username": username, "password": "bad password"}).status_code
        == 401
    )
    assert (
        client.post("/api/auth/login", json={"username": "nobody", "password": PASSWORD}).status_code == 401
    )


def test_agent_and_disabled_users_cannot_log_in(client: TestClient, superuser: psycopg.Connection) -> None:
    agent = make_user(superuser, "agent")
    disabled = make_user(superuser)
    superuser.execute("UPDATE auth.app_user SET disabled_at = now() WHERE username = %s", (disabled,))
    for name in (agent, disabled):
        assert (
            client.post("/api/auth/login", json={"username": name, "password": PASSWORD}).status_code == 401
        )


def test_login_rate_limit_stops_attempt_six(db_settings: Settings, superuser: psycopg.Connection) -> None:
    username = make_user(superuser)
    with _new_client(db_settings) as c:
        for _ in range(5):
            r = c.post("/api/auth/login", json={"username": username, "password": "wrong password"})
            assert r.status_code == 401
        # Attempt 6 in 15 minutes is refused, also with the correct password.
        r = c.post("/api/auth/login", json={"username": username, "password": PASSWORD})
        assert r.status_code == 429
        assert r.headers["retry-after"] == "900"
    # After the window, the user can log in again.
    superuser.execute(
        "UPDATE auth.login_attempt SET at = at - interval '16 minutes' WHERE name_hash IS NOT NULL"
        " AND user_id = (SELECT id FROM auth.app_user WHERE username = %s)",
        (username,),
    )
    with _new_client(db_settings) as c:
        assert c.post("/api/auth/login", json={"username": username, "password": PASSWORD}).status_code == 200


def test_login_rate_limit_holds_for_parallel_requests(
    db_settings: Settings, superuser: psycopg.Connection
) -> None:
    username = make_user(superuser)
    with _new_client(db_settings) as c:

        def attempt(_: int) -> int:
            body = {"username": username, "password": "wrong password"}
            return c.post("/api/auth/login", json=body).status_code

        # Ten parallel requests share the event loop and the pool. Each check must see the earlier failures.
        with ThreadPoolExecutor(max_workers=10) as pool:
            codes = list(pool.map(attempt, range(10)))
    assert set(codes) <= {401, 429}, codes
    assert codes.count(401) <= 5, codes
    assert codes.count(429) >= 5, codes
    count = superuser.execute(
        "SELECT count(*) FROM auth.login_attempt"
        " WHERE NOT success AND user_id = (SELECT id FROM auth.app_user WHERE username = %s)",
        (username,),
    ).fetchone()
    assert count is not None and count[0] <= 5


def test_bad_session_cookie_gives_401(db_settings: Settings) -> None:
    with _new_client(db_settings) as c:
        c.cookies.set(SESSION_COOKIE, "not-a-real-token")
        assert c.get("/api/auth/me").status_code == 401
        assert c.get("/api/explorer/catalog").status_code == 401


# CSRF and Origin -------------------------------------------------------------------------------------


def test_csrf_and_origin_on_each_change(full_client: TestClient) -> None:
    c = full_client
    url = "/api/auth/sessions/999999999/revoke"
    assert c.post(url).status_code == 403  # No CSRF token.
    assert c.post(url, headers={CSRF_HEADER: "wrong"}).status_code == 403
    assert c.post(url, headers={**_csrf(c), "Origin": "https://content.scoutguide.net"}).status_code == 403
    assert c.post(url, headers={**_csrf(c), "Origin": "https://evil.example"}).status_code == 403
    c.headers.pop("Origin")
    try:
        assert c.post(url, headers=_csrf(c)).status_code == 403  # No Origin header.
    finally:
        c.headers["Origin"] = ORIGIN
    assert c.post(url, headers=_csrf(c)).status_code == 404  # Both checks pass. The session does not exist.
    assert c.post("/api/explorer/sql", json={"sql": "SELECT 1"}).status_code == 403


def test_login_needs_app_origin(db_settings: Settings) -> None:
    with _new_client(db_settings) as c:
        r = c.post(
            "/api/auth/login",
            json={"username": "x", "password": "y"},
            headers={"Origin": "https://evil.example"},
        )
        assert r.status_code == 403


def test_sessions_list(full_client: TestClient) -> None:
    sessions = full_client.get("/api/auth/sessions").json()["sessions"]
    assert len(sessions) == 1 and sessions[0]["current"] and sessions[0]["device_label"] == "test"


# Read API, GeoJSON, ETag and E-8 ------------------------------------------------------------------------


def _assert_no_portal_image(text: str) -> None:
    for marker in PORTAL_IMAGE_MARKERS:
        assert marker not in text, f"The response holds a portal image URL ({marker})."


def test_listing_geojson_with_etag(full_client: TestClient) -> None:
    r = full_client.get("/api/listings.geojson")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/geo+json")
    etag = r.headers["etag"]
    data = r.json()
    assert data["type"] == "FeatureCollection"
    assert len(data["features"]) == 249  # 250 rows, 1 hidden.
    feature = data["features"][0]
    assert feature["geometry"]["type"] == "Point"
    props = feature["properties"]
    assert props["legacy"] is True and props["data_note"] == "data from before 2026-11-03"
    assert "in_band" in props and "price_known" in props
    keys = {k for f in data["features"] for k in f["properties"]}
    # L11: photo_count is a number. No GeoJSON field holds a photo URL or a portal URL.
    assert {k for k in keys if any(w in k for w in ("photo", "image", "thumb", "url"))} == {"photo_count"}
    _assert_no_portal_image(r.text)
    r2 = full_client.get("/api/listings.geojson", headers={"If-None-Match": etag})
    assert r2.status_code == 304 and r2.headers["etag"] == etag
    r3 = full_client.get("/api/listings.geojson", params={"bbox": "-116.2,43.6,-116.19,43.61"})
    assert r3.status_code == 200 and r3.headers["etag"] != etag
    assert 0 < len(r3.json()["features"]) < 249


def test_listing_detail_has_no_source_photo_url(full_client: TestClient) -> None:
    r = full_client.get("/api/listings/1")
    assert r.status_code == 200
    body = r.json()
    assert body["events"][0]["kind"] == "listed"
    # L11: the photo summary counts the photo of listing 1. This app has no proxy key, so no cover URL.
    assert body["photos"]["count"] == 1 and body["photos"]["cover"] is None
    assert body["photos"]["proxy_ready"] is False
    photo_keys = {k for k in body if any(w in k for w in ("photo", "image", "thumb", "url"))}
    assert photo_keys == {"photos", "photo_count"}
    _assert_no_portal_image(r.text)
    assert full_client.get("/api/listings/7").status_code == 404  # Hidden row.


def test_places_geojson_campground_layer(full_client: TestClient) -> None:
    r = full_client.get("/api/places.geojson", params={"category": "campground"})
    assert r.status_code == 200 and "etag" in r.headers
    assert [f["properties"]["name"] for f in r.json()["features"]] == ["Test Campground"]


# Explorer -----------------------------------------------------------------------------------------------


def test_explorer_catalog_hides_auth(full_client: TestClient) -> None:
    r = full_client.get("/api/explorer/catalog")
    assert r.status_code == 200
    tables = {(t["schema"], t["name"]) for t in r.json()["tables"]}
    assert ("core", "listing") in tables and ("raw", "record") in tables and ("ops", "audit_log") in tables
    assert not [t for t in tables if t[0] in ("auth", "public", "legacy")]
    info = full_client.get("/api/explorer/tables/core/listing").json()
    assert info["primary_key"] == ["id"]
    assert any(fk["ref_table"] == "source" for fk in info["foreign_keys"])
    assert next(col for col in info["columns"] if col["name"] == "list_price")["comment"]
    assert full_client.get("/api/explorer/tables/auth/app_user").status_code == 404
    assert full_client.get("/api/explorer/tables/auth/app_user/rows").status_code == 404
    assert full_client.get("/api/explorer/tables/public/spatial_ref_sys/rows").status_code == 404


def test_explorer_role_cannot_read_auth(database: dict) -> None:
    dsn = psycopg.conninfo.make_conninfo(database["dsn"], user="scout_explorer", password=ROLE_PASSWORD)
    with psycopg.connect(dsn) as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute("SELECT * FROM auth.app_user")
    dsn = psycopg.conninfo.make_conninfo(database["dsn"], user="scout_readonly", password=ROLE_PASSWORD)
    with psycopg.connect(dsn) as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute("SELECT * FROM auth.app_user")


def _all_pages(c: TestClient, **params) -> list[dict]:
    rows: list[dict] = []
    cursor = None
    for _ in range(20):
        p = {**params, "limit": 100}
        if cursor:
            p["cursor"] = cursor
        r = c.get("/api/explorer/tables/core/listing/rows", params=p)
        assert r.status_code == 200, r.text
        page = r.json()
        assert len(page["rows"]) <= 100
        rows.extend(page["rows"])
        cursor = page["next_cursor"]
        if not cursor:
            return rows
    raise AssertionError("Paging did not end.")


def test_explorer_keyset_paging(full_client: TestClient, superuser: psycopg.Connection) -> None:
    ids = [r["id"] for r in _all_pages(full_client)]
    assert ids == sorted(ids) and len(ids) == 250  # The explorer shows hidden rows too.

    rows = _all_pages(full_client, sort="list_price", desc="true")
    got = [r["id"] for r in rows]
    expected = [
        i
        for (i,) in superuser.execute(
            "SELECT id FROM core.listing ORDER BY list_price DESC NULLS LAST, id DESC"
        )
    ]
    assert got == expected
    assert rows[0]["geom"]["type"] == "Point"

    boise = _all_pages(full_client, f="city:eq:Boise", sort="list_price")
    assert len(boise) == 125 and {r["city"] for r in boise} == {"Boise"}
    nulls = _all_pages(full_client, f="list_price:null")
    assert len(nulls) == 25
    assert len(_all_pages(full_client, q="17 test")) >= 1

    bad = full_client.get("/api/explorer/tables/core/listing/rows", params={"sort": "geom"})
    assert bad.status_code == 400
    bad = full_client.get("/api/explorer/tables/core/listing/rows", params={"f": "list_price:gt:abc"})
    assert bad.status_code == 400
    bad = full_client.get("/api/explorer/tables/core/listing/rows", params={"f": "nope:eq:1"})
    assert bad.status_code == 400


def test_explorer_rows_have_no_portal_image(full_client: TestClient) -> None:
    r = full_client.get("/api/explorer/tables/raw/record/rows")
    assert r.status_code == 200
    _assert_no_portal_image(r.text)
    # A portal page URL stays as plain text (E-9 shows it with no link).
    assert PORTAL_PAGE in json.dumps(r.json())
    r = full_client.get("/api/explorer/tables/core/listing_photo/rows")
    if r.status_code == 200:
        assert len(r.json()["rows"]) == 1
        _assert_no_portal_image(r.text)


def test_sql_console(full_client: TestClient) -> None:
    def run(query: str, limit: int = 200):
        return full_client.post(
            "/api/explorer/sql", json={"sql": query, "limit": limit}, headers=_csrf(full_client)
        )

    r = run("SELECT count(*) AS n FROM core.listing")
    assert r.status_code == 200 and r.json()["rows"] == [[250]]
    assert run("SELECT * FROM auth.app_user").status_code == 403
    assert run("SELECT * FROM raw.record").status_code == 403
    assert run("SELECT 1; SELECT 2").status_code == 400
    assert run("DELETE FROM core.listing").status_code == 400
    r = run("SELECT generate_series(1, 5000)", limit=1000)
    assert r.status_code == 200 and len(r.json()["rows"]) == 1000 and r.json()["truncated"]
    assert run("SELECT pg_sleep(6)").status_code == 504
