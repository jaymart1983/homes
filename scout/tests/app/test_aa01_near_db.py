"""AA-01 API tests against a real database (set SCOUT_TEST_PG_URL, see conftest.py).

Checks:
- Settings makes a device token. The response shows the token one time. The database holds only a hash.
- GET /api/near with the token returns the nearest visible rows of one layer, nearest first, with an
  explicit field list. A hidden row, a row outside the radius and a builder plan are not in the result.
- The near:read token gets 403 on each other route of the app (acceptance check of row AA-01).
  The test reads the route list of the app, so a new route is covered with no change to this file.
- A request with no token, an unknown token, a revoked token, an expired token or the token of a disabled
  user gets 401 on /api/near. A login session without a token gets 401 on /api/near.
- A person can have 5 active tokens at most. A person revokes only his or her own tokens.
- /api/near writes no jobs.request_log row (0 requests to a data source).
"""

from __future__ import annotations

import os
import re
import secrets
from collections.abc import Iterator

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from starlette.routing import Mount, Route

from scout.api import near
from scout.api.app import create_app
from scout.api.config import Settings, load_settings
from scout.auth import device_tokens as dt
from scout.auth.deps import check_change, require_any_session, require_user
from scout.auth.sessions import SessionInfo
from tests.app.conftest import ORIGIN, ROLE_PASSWORD, apply_migrations, make_env

# The car is at this point in Sandy, Utah.
LAT, LON = 40.5700, -111.8600

SEED = """
INSERT INTO core.source (slug, name, kind) VALUES ('realtyapi-redfin', 'RealtyAPI Redfin (test)', 'api')
  ON CONFLICT (slug) DO NOTHING;
INSERT INTO auth.app_user (username, display_name, role)
VALUES ('anna', 'Anna', 'admin'), ('ben', 'Ben', 'member');

-- Listings north of the car. Row n is about n * 111 m away. Row 3 is hidden. Row 4 is a builder plan.
-- Row 9 is 20 km away. Row 2 is new (2 days). Row 5 had a price change 1 day ago.
INSERT INTO core.listing (id, address_line, unit, city, state, postal_code, address_key, geom, status,
                          list_price, beds, baths, sqft, list_date, source_id, created_by, updated_by,
                          first_seen_at, hidden_at, hidden_by, is_builder_plan)
OVERRIDING SYSTEM VALUE
SELECT v.id, v.id || ' Car St', CASE WHEN v.id = 1 THEN 'B' END, 'Sandy', 'UT', '84070',
       v.id || ' car st 84070',
       ST_SetSRID(ST_MakePoint(-111.86, 40.57 + v.north), 4326)::geography, 'active',
       600000 + v.id * 1000, 4, 2.5, 2600,
       current_date - v.age, s.id, 'test', 'test', now() - make_interval(days => v.age),
       CASE WHEN v.id = 3 THEN now() END, CASE WHEN v.id = 3 THEN 'user:1' END, v.id = 4
  FROM (VALUES (1, 0.001, 60), (2, 0.002, 2), (3, 0.003, 60), (4, 0.004, 60), (5, 0.005, 60),
               (6, 0.006, 60), (7, 0.007, 60), (8, 0.008, 60), (9, 0.18, 60), (10, 0.010, 60),
               (11, 0.011, 60)) AS v(id, north, age),
       core.source s
 WHERE s.slug = 'realtyapi-redfin';
INSERT INTO core.listing_event (listing_id, at, kind, price, source_id)
SELECT 5, now() - interval '1 day', 'price_change', 590000, id
  FROM core.source WHERE slug = 'realtyapi-redfin';

-- Anna has one saved search with notify. Listing 2 is new and matches it.
INSERT INTO core.saved_search (user_id, name, filters, notify, created_via)
VALUES (1, 'Sandy', '{"price_min": 500000, "price_max": 700000}', 'push', 'ui');

INSERT INTO core.place (id, category, name, geom, city, state, source_id, created_by, updated_by,
                        status_osm, hidden_at, hidden_by)
OVERRIDING SYSTEM VALUE
SELECT v.id, v.category, v.name, ST_SetSRID(ST_MakePoint(-111.86, 40.57 + v.north), 4326)::geography,
       'Sandy', 'UT', s.id, 'test', 'test', v.status_osm,
       CASE WHEN v.hidden THEN now() END, CASE WHEN v.hidden THEN 'user:1' END
  FROM (VALUES (101, 'campground', 'Near Camp', 0.002, NULL, false),
               (102, 'campground', 'Closed Camp', 0.001, 'closed', false),
               (103, 'campground', 'Hidden Camp', 0.001, NULL, true),
               (104, 'coffee', 'Near Coffee', 0.003, 'open', false),
               (105, 'grocery', 'Near Grocery', 0.001, 'open', false),
               (106, 'brewery', 'Near Brewery', 0.004, NULL, false),
               -- About 30 km and 15 km north of the car.
               (107, 'campground', 'Far Camp', 0.27, NULL, false),
               (108, 'coffee', 'Far Coffee', 0.135, 'open', false))
       AS v(id, category, name, north, status_osm, hidden),
       core.source s
 WHERE s.slug = 'realtyapi-redfin';

INSERT INTO core.event (id, title, category, starts_at, venue_text, geom, status, review_state,
                        source_id, created_by, updated_by)
OVERRIDING SYSTEM VALUE
SELECT v.id, v.title, 'music', now() + v.starts, 'Test Hall',
       ST_SetSRID(ST_MakePoint(-111.86, 40.57 + v.north), 4326)::geography, v.status, 'accepted',
       s.id, 'test', 'test'
  FROM (VALUES (201, 'Soon Show', interval '1 day', 0.002, 'scheduled'),
               (202, 'Past Show', interval '-3 days', 0.001, 'scheduled'),
               (203, 'Cancelled Show', interval '1 day', 0.001, 'cancelled'),
               (204, 'Far Future Show', interval '60 days', 0.001, 'scheduled'),
               -- About 15 km and 40 km north of the car.
               (205, 'Far Show', interval '1 day', 0.135, 'scheduled'),
               (206, 'Too Far Show', interval '1 day', 0.36, 'scheduled'))
       AS v(id, title, starts, north, status),
       core.source s
 WHERE s.slug = 'realtyapi-redfin';
"""


class Who:
    def __init__(self) -> None:
        self.user_id = 1
        self.name = "anna"

    def session(self) -> SessionInfo:
        return SessionInfo(
            id=1,
            user_id=self.user_id,
            username=self.name,
            display_name=self.name.title(),
            role="member",
            mfa_passed=True,
            totp_enrolled=True,
            csrf_token_hash=None,
        )


@pytest.fixture(scope="module")
def aa_db() -> Iterator[str]:
    url = os.environ.get("SCOUT_TEST_PG_URL")
    if not url:
        if os.environ.get("SCOUT_TEST_REQUIRE_DB") == "1":
            pytest.fail("SCOUT_TEST_REQUIRE_DB is 1, but SCOUT_TEST_PG_URL is not set.")
        pytest.skip("SCOUT_TEST_PG_URL is not set. The database tests do not run.")
    name = "aa01_" + secrets.token_hex(4)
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
            conn.execute(SEED)  # type: ignore[arg-type]
        yield dsn
    finally:
        with psycopg.connect(url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture(scope="module")
def who() -> Who:
    return Who()


@pytest.fixture(scope="module")
def app_settings(aa_db: str) -> Settings:
    """One settings value for both apps. They share the session key, so a token works in both."""
    params = conninfo_to_dict(aa_db)
    return load_settings(
        make_env(
            SCOUT_DB_HOST=str(params.get("host", "127.0.0.1")),
            SCOUT_DB_PORT=str(params.get("port", "5432")),
            SCOUT_DB_NAME=str(params["dbname"]),
        )
    )


@pytest.fixture(scope="module")
def client(app_settings: Settings, who: Who) -> Iterator[TestClient]:
    """The app with a fixed login session for the Settings routes. /api/near has no override."""
    app = create_app(app_settings)
    app.dependency_overrides[require_any_session] = who.session
    app.dependency_overrides[require_user] = who.session
    app.dependency_overrides[check_change] = lambda: None
    with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        yield c


@pytest.fixture(scope="module")
def plain_client(app_settings: Settings) -> Iterator[TestClient]:
    """The app with no override at all. Each route uses its real guard."""
    app = create_app(app_settings)
    with TestClient(app, base_url=ORIGIN, follow_redirects=False) as c:
        yield c


@pytest.fixture
def db(aa_db: str, who: Who) -> Iterator[psycopg.Connection]:
    with psycopg.connect(aa_db, autocommit=True) as conn:
        conn.execute("DELETE FROM auth.device_token")
        conn.execute("UPDATE auth.app_user SET disabled_at = NULL")
        who.user_id, who.name = 1, "anna"
        near.LIMIT.clear()
        yield conn


def _make_token(client: TestClient, label: str = "Car") -> dict:
    response = client.post("/api/auth/device-tokens", json={"label": label})
    assert response.status_code == 201, response.text
    return response.json()


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _near(client: TestClient, token: str, **params) -> dict:
    query = {"lat": LAT, "lon": LON, **params}
    response = client.get("/api/near", params=query, headers=_bearer(token))
    assert response.status_code == 200, response.text
    return response.json()


# Token create, list and revoke ---------------------------------------------------------------------


def test_create_shows_the_token_one_time(client: TestClient, db: psycopg.Connection) -> None:
    made = _make_token(client, "  Pixel   car ")
    token = made["token"]
    assert dt.TOKEN_RE.fullmatch(token)
    assert made["scope"] == "near:read"
    assert made["label"] == "Pixel car"
    assert made["qr_url"] == f"{ORIGIN}/car/pair#{token}"
    assert made["phone_url"] == f"net.scoutguide.app.car://pair#{token}"
    row = db.execute(
        "SELECT user_id, token_hash, scope, label, expires_at - created_at FROM auth.device_token"
    ).fetchone()
    assert row is not None
    assert row[0] == 1 and row[2] == "near:read" and row[3] == "Pixel car"
    assert bytes(row[1]) != token.encode() and len(bytes(row[1])) == 32
    assert 364 <= row[4].days <= 366
    # No text column of the row holds the token.
    dump = db.execute("SELECT row_to_json(t)::text FROM auth.device_token t").fetchone()
    assert dump is not None and token not in dump[0] and token[4:] not in dump[0]

    listed = client.get("/api/auth/device-tokens").json()["tokens"]
    assert [t["id"] for t in listed] == [made["id"]]
    assert set(listed[0]) == {"id", "label", "scope", "created_at", "last_used_at", "expires_at"}
    assert token not in client.get("/api/auth/device-tokens").text


def test_create_refuses_a_bad_label(client: TestClient, db: psycopg.Connection) -> None:
    assert client.post("/api/auth/device-tokens", json={"label": "   "}).status_code == 422
    assert client.post("/api/auth/device-tokens", json={"label": "x" * 81}).status_code == 422
    assert client.post("/api/auth/device-tokens", json={"label": "a", "scope": "all"}).status_code == 422


def test_five_active_tokens_at_most(client: TestClient, db: psycopg.Connection) -> None:
    ids = [_make_token(client, f"Car {i}")["id"] for i in range(dt.MAX_TOKENS_PER_USER)]
    response = client.post("/api/auth/device-tokens", json={"label": "One more"})
    assert response.status_code == 409
    assert client.post(f"/api/auth/device-tokens/{ids[0]}/revoke").status_code == 204
    _make_token(client, "After revoke")


def test_a_person_revokes_only_own_tokens(client: TestClient, db: psycopg.Connection, who: Who) -> None:
    made = _make_token(client)
    who.user_id, who.name = 2, "ben"
    assert client.get("/api/auth/device-tokens").json()["tokens"] == []
    assert client.post(f"/api/auth/device-tokens/{made['id']}/revoke").status_code == 404
    who.user_id, who.name = 1, "anna"
    assert client.post(f"/api/auth/device-tokens/{made['id']}/revoke").status_code == 204
    assert client.post(f"/api/auth/device-tokens/{made['id']}/revoke").status_code == 404
    assert (
        client.get("/api/near", params={"lat": LAT, "lon": LON}, headers=_bearer(made["token"])).status_code
        == 401
    )


def test_token_routes_need_a_session(plain_client: TestClient, db: psycopg.Connection) -> None:
    assert plain_client.get("/api/auth/device-tokens").status_code == 401
    assert plain_client.post("/api/auth/device-tokens", json={"label": "Car"}).status_code == 401
    assert plain_client.post("/api/auth/device-tokens/1/revoke").status_code == 401


# GET /api/near -------------------------------------------------------------------------------------


def test_near_listings_nearest_first(client: TestClient, db: psycopg.Connection) -> None:
    token = _make_token(client)["token"]
    body = _near(client, token)
    assert body["layer"] == "listings"
    ids = [item["id"] for item in body["items"]]
    # 3 is hidden. 4 is a builder plan. 9 is outside the radius. The default limit is 6.
    assert ids == [1, 2, 5, 6, 7, 8]
    first = body["items"][0]
    assert set(first) == set(near.LISTING_ITEM_FIELDS)
    assert first["kind"] == "listing"
    assert first["address"] == "1 Car St B"
    assert first["city"] == "Sandy"
    assert first["price"] == 601000 and first["beds"] == 4 and first["baths"] == 2.5 and first["sqft"] == 2600
    assert first["status"] == "active"
    assert 105 <= first["distance_m"] <= 117
    assert abs(first["lat"] - 40.571) < 1e-6 and abs(first["lon"] - LON) < 1e-6
    distances = [item["distance_m"] for item in body["items"]]
    assert distances == sorted(distances)
    by_id = {item["id"]: item for item in body["items"]}
    assert by_id[2]["is_new"] is True and by_id[1]["is_new"] is False
    assert by_id[5]["price_changed"] is True and by_id[1]["price_changed"] is False
    # Listing 2 is new and matches the saved search of Anna. Listing 5 is not new.
    assert by_id[2]["alert"] is True
    assert by_id[5]["alert"] is False and by_id[1]["alert"] is False


def test_near_alert_uses_the_saved_searches_of_the_token_owner(
    client: TestClient, db: psycopg.Connection, who: Who
) -> None:
    who.user_id, who.name = 2, "ben"
    token = _make_token(client)["token"]
    body = _near(client, token)
    # Ben has no saved search with notify. No row gets the alert mark.
    assert not any(item["alert"] for item in body["items"])
    assert {item["id"]: item["is_new"] for item in body["items"]}[2] is True


def test_near_limit_and_radius(client: TestClient, db: psycopg.Connection) -> None:
    token = _make_token(client)["token"]
    assert [i["id"] for i in _near(client, token, limit=2)["items"]] == [1, 2]
    assert [i["id"] for i in _near(client, token, radius_m=300)["items"]] == [1, 2]
    far = _near(client, token, radius_m=50000, limit=12)
    assert 9 in [i["id"] for i in far["items"]]
    assert len(far["items"]) == 9


def test_near_other_layers(client: TestClient, db: psycopg.Connection) -> None:
    token = _make_token(client)["token"]
    camps = _near(client, token, layer="campgrounds")
    # The car app sends no radius. A campground is far from a city, so its layer looks 100 km around the car.
    assert [(i["id"], i["title"]) for i in camps["items"]] == [(101, "Near Camp"), (107, "Far Camp")]
    near_camps = _near(client, token, layer="campgrounds", radius_m=5000)
    assert [i["id"] for i in near_camps["items"]] == [101]
    assert set(camps["items"][0]) == set(near.PLACE_ITEM_FIELDS)
    assert camps["items"][0]["kind"] == "place" and camps["items"][0]["category"] == "campground"

    places = _near(client, token, layer="places")
    # A grocery is not in the places layer of the car. A campground has its own layer.
    # The places layer looks 5 km around the car. Far Coffee is 15 km away.
    assert [i["id"] for i in places["items"]] == [104, 106]

    events = _near(client, token, layer="events")
    # The events layer looks 25 km around the car. Too Far Show is 40 km away.
    assert [(i["id"], i["title"]) for i in events["items"]] == [(201, "Soon Show"), (205, "Far Show")]
    assert [i["id"] for i in _near(client, token, layer="events", radius_m=5000)["items"]] == [201]
    assert set(events["items"][0]) == set(near.EVENT_ITEM_FIELDS)
    assert events["items"][0]["venue"] == "Test Hall"


@pytest.mark.parametrize(
    "params",
    [
        {"lat": 91, "lon": LON},
        {"lat": LAT, "lon": 181},
        {"lat": "x", "lon": LON},
        {"lon": LON},
        {"lat": LAT, "lon": LON, "layer": "mail"},
        {"lat": LAT, "lon": LON, "limit": 0},
        {"lat": LAT, "lon": LON, "limit": 13},
        {"lat": LAT, "lon": LON, "radius_m": 50},
        {"lat": LAT, "lon": LON, "radius_m": 500000},
        {"lat": "nan", "lon": LON},
    ],
)
def test_near_refuses_bad_input(client: TestClient, db: psycopg.Connection, params: dict) -> None:
    token = _make_token(client)["token"]
    assert client.get("/api/near", params=params, headers=_bearer(token)).status_code == 422


def test_near_has_no_portal_url_and_no_store(client: TestClient, db: psycopg.Connection) -> None:
    token = _make_token(client)["token"]
    response = client.get("/api/near", params={"lat": LAT, "lon": LON}, headers=_bearer(token))
    assert response.headers["cache-control"] == "no-store"
    text = response.text.lower()
    for host in ("redfin", "zillow", "realtor.com", "rdcpix", "http://", "https://"):
        assert host not in text, host


def test_near_writes_no_request_log_and_updates_last_use(client: TestClient, db: psycopg.Connection) -> None:
    made = _make_token(client)
    before = db.execute("SELECT count(*) FROM jobs.request_log").fetchone()
    assert db.execute("SELECT last_used_at FROM auth.device_token").fetchone() == (None,)
    _near(client, made["token"])
    _near(client, made["token"], layer="events")
    assert db.execute("SELECT count(*) FROM jobs.request_log").fetchone() == before
    assert db.execute("SELECT last_used_at IS NOT NULL FROM auth.device_token").fetchone() == (True,)


def test_near_rate_limit(client: TestClient, db: psycopg.Connection, monkeypatch: pytest.MonkeyPatch) -> None:
    token = _make_token(client)["token"]
    monkeypatch.setattr(near, "LIMIT", dt.RequestLimit(max_requests=2, window_seconds=60))
    _near(client, token)
    _near(client, token)
    response = client.get("/api/near", params={"lat": LAT, "lon": LON}, headers=_bearer(token))
    assert response.status_code == 429
    assert int(response.headers["retry-after"]) >= 1


# 401 cases -----------------------------------------------------------------------------------------


def test_near_needs_a_valid_token(
    client: TestClient, plain_client: TestClient, db: psycopg.Connection
) -> None:
    params = {"lat": LAT, "lon": LON}
    made = _make_token(client)
    token = made["token"]
    assert plain_client.get("/api/near", params=params, headers=_bearer(token)).status_code == 200

    # No token. The login session of the test client does not open /api/near.
    assert client.get("/api/near", params=params).status_code == 401
    assert plain_client.get("/api/near", params=params).status_code == 401
    # Unknown token, and a token that is not a device token.
    unknown = plain_client.get("/api/near", params=params, headers=_bearer(dt.new_device_token()))
    assert unknown.status_code == 401
    assert unknown.headers["www-authenticate"].startswith("Bearer")
    assert plain_client.get("/api/near", params=params, headers=_bearer("abc")).status_code == 401
    assert plain_client.get("/api/near", params=params, headers=_bearer("sgd_" + "!" * 43)).status_code == 401
    assert (
        plain_client.get("/api/near", params=params, headers=_bearer("sgd_" + "a" * 500)).status_code == 401
    )
    # A token in the query string does not work.
    assert plain_client.get("/api/near", params={**params, "token": token}).status_code == 401
    assert plain_client.get("/api/near", params={**params, "access_token": token}).status_code == 401

    # Expired.
    db.execute(
        "UPDATE auth.device_token SET created_at = now() - interval '2 years',"
        " expires_at = now() - interval '1 second'"
    )
    assert plain_client.get("/api/near", params=params, headers=_bearer(token)).status_code == 401
    db.execute("UPDATE auth.device_token SET expires_at = now() + interval '1 day'")
    assert plain_client.get("/api/near", params=params, headers=_bearer(token)).status_code == 200

    # Disabled user.
    db.execute("UPDATE auth.app_user SET disabled_at = now() WHERE id = 1")
    assert plain_client.get("/api/near", params=params, headers=_bearer(token)).status_code == 401
    db.execute("UPDATE auth.app_user SET disabled_at = NULL")

    # Revoked.
    assert client.post(f"/api/auth/device-tokens/{made['id']}/revoke").status_code == 204
    assert plain_client.get("/api/near", params=params, headers=_bearer(token)).status_code == 401


def test_agent_user_token_does_not_work(
    client: TestClient, plain_client: TestClient, db: psycopg.Connection
) -> None:
    token = _make_token(client)["token"]
    db.execute("UPDATE auth.app_user SET role = 'agent' WHERE id = 1")
    try:
        response = plain_client.get("/api/near", params={"lat": LAT, "lon": LON}, headers=_bearer(token))
        assert response.status_code == 401
    finally:
        db.execute("UPDATE auth.app_user SET role = 'admin' WHERE id = 1")


# 403 on each other route ---------------------------------------------------------------------------


def _fill(path: str) -> str:
    """Replace each path parameter with a plain value."""
    return re.sub(r"\{[^}]+\}", "1", path)


def _all_routes(app) -> list[tuple[str, str]]:
    """Return each (method, path) of the app. FastAPI keeps the routes of an included router inside it."""
    found: list[tuple[str, str]] = []
    for route in app.routes:
        if isinstance(route, Mount):
            found.append(("GET", (route.path or "") + "/"))
        elif hasattr(route, "effective_route_contexts"):
            for context in route.effective_route_contexts():
                found.extend((method, _fill(context.path)) for method in sorted(context.methods or {"GET"}))
        else:
            assert isinstance(route, Route), f"Unknown route type: {type(route).__name__}"
            found.extend((method, _fill(route.path)) for method in sorted(route.methods or {"GET"}))
    return found


def test_near_token_gets_403_on_each_other_route(
    client: TestClient, plain_client: TestClient, db: psycopg.Connection
) -> None:
    token = _make_token(client)["token"]
    routes = _all_routes(plain_client.app)
    assert len(routes) > 100, "The route list of the app is too short. The test did not read it."
    assert ("GET", "/api/near") in routes
    checked = 0
    for method, path in routes:
        if (method, path) == ("GET", "/api/near"):
            continue
        response = plain_client.request(method, path, headers={**_bearer(token), "Origin": ORIGIN})
        assert response.status_code == 403, f"{method} {path} gave {response.status_code}"
        checked += 1
    assert checked >= 100
    # Paths with no route, the web app paths and a path close to /api/near.
    for path in (
        "/",
        "/settings",
        "/api/nothing",
        "/api/near/",
        "/api/near/1",
        "/car/pair",
        "/mcp",
        "/healthz",
    ):
        assert plain_client.get(path, headers=_bearer(token)).status_code == 403, path
    for method in ("POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"):
        response = plain_client.request(method, "/api/near", headers=_bearer(token))
        assert response.status_code == 403, method


def test_near_token_cannot_use_the_login_session_of_the_same_request(
    client: TestClient, db: psycopg.Connection
) -> None:
    """A request with a login session and a device token is refused on each other route."""
    token = _make_token(client)["token"]
    assert client.get("/api/auth/device-tokens").status_code == 200
    assert client.get("/api/auth/device-tokens", headers=_bearer(token)).status_code == 403
    assert (
        client.post("/api/auth/device-tokens", json={"label": "x"}, headers=_bearer(token)).status_code == 403
    )
    assert client.get("/api/drive/marks", headers=_bearer(token)).status_code == 403
    # The 403 answer keeps the security headers of the app.
    response = client.get("/api/drive/marks", headers=_bearer(token))
    assert response.headers.get("x-content-type-options") == "nosniff"


def test_migration_rights(db: psycopg.Connection) -> None:
    rows = db.execute(
        """
        SELECT r.rolname, has_table_privilege(r.oid, 'auth.device_token', 'SELECT')
          FROM pg_roles r WHERE r.rolname IN ('scout_app', 'scout_worker', 'scout_explorer', 'scout_readonly')
        """
    ).fetchall()
    assert dict(rows) == {
        "scout_app": True,
        "scout_worker": False,
        "scout_explorer": False,
        "scout_readonly": False,
    }
    owner = db.execute(
        "SELECT pg_get_userbyid(relowner) FROM pg_class WHERE oid = 'auth.device_token'::regclass"
    ).fetchone()
    assert owner == ("scout_owner",)
