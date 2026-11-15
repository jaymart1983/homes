"""MOB-01 API tests against a real database (set SCOUT_TEST_PG_URL, see conftest.py).

Checks:
- /api/push/config gives the VAPID public key and the provider state.
- A subscription on web.push.apple.com or fcm.googleapis.com is stored for the caller. A subscription on a
  host outside the provider row web-push, on a portal host or with bad keys is refused.
- The list of push devices holds no endpoint and no key. A person removes only his or her own devices.
- The daily renew (renew true) updates only an enabled device of the caller. It never adds a device and
  never turns on a disabled device.
- The test push queues one ops.outbox row for each device of the caller. The app sends no request.
- /api/drive/marks gives the "new" and the "price change" ids. It writes no jobs.request_log row
  (the drive mode makes 0 data-source requests).
"""

from __future__ import annotations

import os
import secrets
from collections.abc import Iterator

import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from scout.api.app import create_app
from scout.api.config import load_settings
from scout.auth.deps import check_change, require_any_session, require_user
from scout.auth.sessions import SessionInfo
from scout.jobs import push
from tests.app.conftest import ORIGIN, ROLE_PASSWORD, apply_migrations, make_env

IPHONE = "https://web.push.apple.com/QGmob01-api-iphone"
ANDROID = "https://fcm.googleapis.com/fcm/send/mob01-api-android:APA91b"
ANDROID_WP = "https://fcm.googleapis.com/wp/mob01-api-android-2"

SEED = """
INSERT INTO core.source (slug, name, kind) VALUES ('realtyapi-redfin', 'RealtyAPI Redfin (test)', 'api')
  ON CONFLICT (slug) DO NOTHING;
INSERT INTO auth.app_user (username, display_name, role)
VALUES ('anna', 'Anna', 'admin'), ('ben', 'Ben', 'member');
INSERT INTO core.listing (id, address_line, city, state, postal_code, address_key, geom, status, list_price,
                          beds, baths, sqft, list_date, source_id, created_by, updated_by, first_seen_at,
                          hidden_at, hidden_by)
OVERRIDING SYSTEM VALUE
SELECT v.id, v.id || ' Test St', 'Sandy', 'UT', '84070', v.id || ' test st 84070',
       ST_SetSRID(ST_MakePoint(-111.86, 40.57), 4326)::geography, 'active', 600000, 4, 2.0, 2600,
       current_date - v.age, s.id, 'test', 'test', now() - make_interval(days => v.age),
       CASE WHEN v.hidden THEN now() END, CASE WHEN v.hidden THEN 'user:1' END
  FROM (VALUES (1, 1, false), (2, 60, false), (3, 2, true), (4, 90, false)) AS v(id, age, hidden),
       core.source s
 WHERE s.slug = 'realtyapi-redfin';
INSERT INTO core.listing_event (listing_id, at, kind, price, source_id)
SELECT 2, now() - interval '2 days', 'price_change', 580000, id
  FROM core.source WHERE slug = 'realtyapi-redfin'
UNION ALL
SELECT 4, now() - interval '20 days', 'price_change', 580000, id
  FROM core.source WHERE slug = 'realtyapi-redfin';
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
def mob_db() -> Iterator[str]:
    url = os.environ.get("SCOUT_TEST_PG_URL")
    if not url:
        if os.environ.get("SCOUT_TEST_REQUIRE_DB") == "1":
            pytest.fail("SCOUT_TEST_REQUIRE_DB is 1, but SCOUT_TEST_PG_URL is not set.")
        pytest.skip("SCOUT_TEST_PG_URL is not set. The database tests do not run.")
    name = "mob01_" + secrets.token_hex(4)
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
def vapid_public() -> str:
    return push.generate_vapid_keys()[1]


@pytest.fixture(scope="module")
def client(mob_db: str, who: Who, vapid_public: str) -> Iterator[TestClient]:
    params = conninfo_to_dict(mob_db)
    settings = load_settings(
        make_env(
            SCOUT_DB_HOST=str(params.get("host", "127.0.0.1")),
            SCOUT_DB_PORT=str(params.get("port", "5432")),
            SCOUT_DB_NAME=str(params["dbname"]),
        )
    )
    app = create_app(settings)
    app.dependency_overrides[require_any_session] = who.session
    app.dependency_overrides[require_user] = who.session
    app.dependency_overrides[check_change] = lambda: None
    old = os.environ.get("SCOUT_VAPID_PUBLIC_KEY")
    os.environ["SCOUT_VAPID_PUBLIC_KEY"] = vapid_public
    try:
        with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
            yield c
    finally:
        if old is None:
            os.environ.pop("SCOUT_VAPID_PUBLIC_KEY", None)
        else:
            os.environ["SCOUT_VAPID_PUBLIC_KEY"] = old


@pytest.fixture
def db(mob_db: str) -> Iterator[psycopg.Connection]:
    with psycopg.connect(mob_db, autocommit=True) as conn:
        conn.execute("DELETE FROM ops.outbox")
        conn.execute("DELETE FROM ops.push_subscription")
        yield conn


@pytest.fixture(autouse=True)
def as_anna(who: Who) -> Iterator[None]:
    who.user_id, who.name = 1, "anna"
    yield
    who.user_id, who.name = 1, "anna"


def browser_keys() -> dict[str, str]:
    key = ec.generate_private_key(ec.SECP256R1())
    return {
        "p256dh": push.b64u(push.public_raw(key.public_key())),
        "auth": push.b64u(secrets.token_bytes(16)),
    }


def sub(endpoint: str, **extra: object) -> dict:
    return {"endpoint": endpoint, "keys": browser_keys(), "expirationTime": None, **extra}


def test_config_gives_the_public_key(client: TestClient, db: psycopg.Connection, vapid_public: str) -> None:
    r = client.get("/api/push/config")
    assert r.status_code == 200
    assert r.json() == {"public_key": vapid_public, "provider_enabled": False}


def test_subscribe_list_and_delete(client: TestClient, db: psycopg.Connection, who: Who) -> None:
    r = client.post("/api/push/subscriptions", json=sub(IPHONE, device_label="  Anna   iPhone "))
    assert r.status_code == 201, r.text
    first = r.json()["subscription"]
    assert first["device_label"] == "Anna iPhone" and first["service_host"] == "web.push.apple.com"
    # The same endpoint again renews the row. It makes no second row.
    again = client.post("/api/push/subscriptions", json=sub(IPHONE))
    assert again.status_code == 201 and again.json()["subscription"]["id"] == first["id"]
    assert again.json()["subscription"]["device_label"] == "Anna iPhone"
    assert client.post("/api/push/subscriptions", json=sub(ANDROID_WP)).status_code == 201

    listed = client.get("/api/push/subscriptions")
    assert listed.status_code == 200
    text = listed.text
    assert "QGmob01" not in text and "p256dh" not in text and "auth_secret" not in text
    assert [s["service_host"] for s in listed.json()["subscriptions"]] == [
        "web.push.apple.com",
        "fcm.googleapis.com",
    ]

    # Ben adds his phone. Ben does not see or remove Anna's devices.
    who.user_id, who.name = 2, "ben"
    assert client.post("/api/push/subscriptions", json=sub(ANDROID)).status_code == 201
    assert len(client.get("/api/push/subscriptions").json()["subscriptions"]) == 1
    assert client.delete(f"/api/push/subscriptions/{first['id']}").status_code == 404
    who.user_id, who.name = 1, "anna"
    assert client.delete(f"/api/push/subscriptions/{first['id']}").status_code == 204
    rows = db.execute("SELECT user_id, platform FROM ops.push_subscription ORDER BY id").fetchall()
    assert rows == [(1, "web"), (2, "web")]


def test_daily_renew_never_adds_or_revives_a_device(
    client: TestClient, db: psycopg.Connection, who: Who
) -> None:
    """The daily sync of the app (renew true) updates only an enabled device of the caller.

    Only the tap "Turn on push" (renew false) can add a device or turn on a disabled device.
    """
    first = client.post("/api/push/subscriptions", json=sub(IPHONE, device_label="Anna iPhone"))
    assert first.status_code == 201
    target_id = first.json()["subscription"]["id"]

    # Renew of an enabled device of the caller: new keys, the same row.
    body = sub(IPHONE, renew=True)
    r = client.post("/api/push/subscriptions", json=body)
    assert r.status_code == 200, r.text
    assert r.json()["subscription"]["id"] == target_id
    assert r.json()["subscription"]["device_label"] == "Anna iPhone"
    row = db.execute("SELECT p256dh FROM ops.push_subscription WHERE id = %s", (target_id,)).fetchone()
    assert row == (body["keys"]["p256dh"],)

    # The worker disabled the device (for example after HTTP 403). Renew does not turn it on again.
    db.execute(
        "UPDATE ops.push_subscription SET disabled_at = now(), failure_count = 2 WHERE id = %s", (target_id,)
    )
    r = client.post("/api/push/subscriptions", json=sub(IPHONE, renew=True))
    assert r.status_code == 404
    row = db.execute(
        "SELECT disabled_at IS NOT NULL, failure_count FROM ops.push_subscription WHERE id = %s", (target_id,)
    ).fetchone()
    assert row == (True, 2)

    # The tap "Turn on push" turns it on again.
    r = client.post("/api/push/subscriptions", json=sub(IPHONE))
    assert r.status_code == 201 and r.json()["subscription"]["disabled_at"] is None

    # An other person removed the device in Settings. Renew does not add it back.
    assert client.delete(f"/api/push/subscriptions/{target_id}").status_code == 204
    assert client.post("/api/push/subscriptions", json=sub(IPHONE, renew=True)).status_code == 404
    assert db.execute("SELECT count(*) FROM ops.push_subscription").fetchone() == (0,)

    # Renew never moves a device of an other person to the caller.
    client.post("/api/push/subscriptions", json=sub(ANDROID))
    who.user_id, who.name = 2, "ben"
    assert client.post("/api/push/subscriptions", json=sub(ANDROID, renew=True)).status_code == 404
    assert db.execute("SELECT user_id FROM ops.push_subscription").fetchall() == [(1,)]


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://push.example.invalid/send/abc",
        "http://fcm.googleapis.com/fcm/send/abc",
        "https://fcm.googleapis.com/other/abc",
        "https://fcm.googleapis.com:8443/fcm/send/abc",
        "https://www.redfin.com/fcm/send/abc",
        "https://fcm.googleapis.com/fcm/send/../x",
        "not a url",
    ],
)
def test_endpoint_outside_the_allowlist_is_refused(
    client: TestClient, db: psycopg.Connection, endpoint: str
) -> None:
    r = client.post("/api/push/subscriptions", json=sub(endpoint))
    assert r.status_code == 422
    assert db.execute("SELECT count(*) FROM ops.push_subscription").fetchone() == (0,)


def test_bad_keys_are_refused(client: TestClient, db: psycopg.Connection) -> None:
    bad_point = push.b64u(b"\x04" + b"\x01" * 64)
    r = client.post(
        "/api/push/subscriptions",
        json={"endpoint": IPHONE, "keys": {"p256dh": bad_point, "auth": push.b64u(b"x" * 16)}},
    )
    assert r.status_code == 422
    r = client.post(
        "/api/push/subscriptions",
        json={"endpoint": IPHONE, "keys": {**browser_keys(), "auth": push.b64u(b"x" * 15)}},
    )
    assert r.status_code == 422


def test_test_push_queues_one_row_for_each_own_device(
    client: TestClient, db: psycopg.Connection, who: Who
) -> None:
    client.post("/api/push/subscriptions", json=sub(IPHONE))
    client.post("/api/push/subscriptions", json=sub(ANDROID_WP))
    who.user_id, who.name = 2, "ben"
    client.post("/api/push/subscriptions", json=sub(ANDROID))
    who.user_id, who.name = 1, "anna"
    r = client.post("/api/push/test")
    assert r.status_code == 200 and r.json() == {"queued": 2}
    # A second test in the same minute queues nothing more.
    assert client.post("/api/push/test").json() == {"queued": 0}
    rows = db.execute("SELECT channel, user_id, state, payload FROM ops.outbox ORDER BY id").fetchall()
    assert [(c, u, s) for c, u, s, _ in rows] == [("push", 1, "pending"), ("push", 1, "pending")]
    assert rows[0][3]["url"] == "/settings"
    assert db.execute("SELECT count(*) FROM jobs.request_log").fetchone() == (0,)


def test_drive_marks(client: TestClient, db: psycopg.Connection) -> None:
    before = db.execute("SELECT count(*) FROM jobs.request_log").fetchone()
    r = client.get("/api/drive/marks")
    assert r.status_code == 200
    assert r.json() == {"days": 7, "new": [1], "price_change": [2]}
    assert client.get("/api/drive/marks?days=30").json() == {"days": 30, "new": [1], "price_change": [2, 4]}
    assert client.get("/api/drive/marks?days=31").status_code == 422
    # The drive mode makes no data-source request.
    assert db.execute("SELECT count(*) FROM jobs.request_log").fetchone() == before == (0,)
