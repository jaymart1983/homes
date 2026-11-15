"""M8b API tests against a real database (set SCOUT_TEST_PG_URL, see conftest.py).

Checks:
- The provider rows apns and fcm are off after the migrations.
- The phone shell stores its device token: POST /api/push/subscriptions with platform "ios" or "android"
  and no keys (the contract in scout/mobile/src/push.ts).
- A token that has not the form of its platform is refused. A web subscription still needs its keys.
- The same token again makes no second row. A token moves to the person who signs in on the phone.
- The list of push devices shows the push service host. It never shows a device token.
- The test push queues one ops.outbox row for each device of the caller, native devices included.
- The app sends no request (jobs.request_log stays empty).
"""

# ruff: noqa: F811 - the tests take the imported pytest fixtures as arguments.
from __future__ import annotations

import psycopg
from fastapi.testclient import TestClient

from tests.app.test_mob01_db import (  # noqa: F401 - pytest fixtures of the MOB-01 API tests.
    IPHONE,
    Who,
    as_anna,
    client,
    db,
    mob_db,
    sub,
    vapid_public,
    who,
)

IOS_TOKEN = "a1b2c3d4" * 8
FCM_TOKEN = "fGm8b-android:APA91b" + "Z" * 130


def native(platform: str, token: object, **extra: object) -> dict:
    return {"platform": platform, "endpoint": token, "device_label": f"{platform} app 2.0.0 (1)", **extra}


def test_the_native_providers_are_off_after_install(client: TestClient, db: psycopg.Connection) -> None:
    rows = db.execute(
        "SELECT key, enabled, egress_class FROM jobs.provider WHERE key IN ('apns', 'fcm') ORDER BY key"
    ).fetchall()
    assert rows == [("apns", False, "push"), ("fcm", False, "push")]


def test_the_shell_stores_its_device_token(client: TestClient, db: psycopg.Connection, who: Who) -> None:
    r = client.post("/api/push/subscriptions", json=native("ios", IOS_TOKEN))
    assert r.status_code == 201, r.text
    first = r.json()["subscription"]
    assert first["platform"] == "ios" and first["service_host"] == "api.push.apple.com"
    assert first["device_label"] == "ios app 2.0.0 (1)"
    assert IOS_TOKEN not in r.text

    r = client.post("/api/push/subscriptions", json=native("android", FCM_TOKEN))
    assert r.status_code == 201, r.text
    assert r.json()["subscription"]["service_host"] == "fcm.googleapis.com"
    assert FCM_TOKEN not in r.text

    # The weekly upload of the same token makes no second row. It turns on a disabled target again.
    db.execute(
        "UPDATE ops.push_subscription SET disabled_at = now(), failure_count = 5 WHERE endpoint = %s",
        (IOS_TOKEN,),
    )
    again = client.post("/api/push/subscriptions", json=native("ios", IOS_TOKEN))
    assert again.status_code == 201 and again.json()["subscription"]["id"] == first["id"]
    rows = db.execute(
        "SELECT user_id, platform, endpoint, p256dh, auth_secret, failure_count, disabled_at"
        " FROM ops.push_subscription ORDER BY id"
    ).fetchall()
    assert rows == [
        (1, "ios", IOS_TOKEN, None, None, 0, None),
        (1, "android", FCM_TOKEN, None, None, 0, None),
    ]

    listed = client.get("/api/push/subscriptions")
    assert IOS_TOKEN not in listed.text and FCM_TOKEN not in listed.text
    assert [(s["platform"], s["service_host"]) for s in listed.json()["subscriptions"]] == [
        ("ios", "api.push.apple.com"),
        ("android", "fcm.googleapis.com"),
    ]

    # Ben signs in on the same phone. The token moves to Ben. Anna gets no push on that phone.
    who.user_id, who.name = 2, "ben"
    moved = client.post("/api/push/subscriptions", json=native("ios", IOS_TOKEN))
    assert moved.status_code == 201 and moved.json()["subscription"]["id"] == first["id"]
    owner = db.execute(
        "SELECT user_id FROM ops.push_subscription WHERE endpoint = %s", (IOS_TOKEN,)
    ).fetchone()
    assert owner == (2,)
    assert db.execute("SELECT count(*) FROM jobs.request_log").fetchone() == (0,)


def test_a_token_with_a_bad_form_is_refused(client: TestClient, db: psycopg.Connection) -> None:
    bad: list[dict] = [
        native("ios", FCM_TOKEN),
        native("ios", "ab" * 20),
        native("ios", "../" + "ab" * 32),
        native("android", "short"),
        native("android", "https://fcm.googleapis.com/fcm/send/" + "x" * 40),
        native("android", "x" * 1025),
        native("android", IPHONE),
        native("windows", IOS_TOKEN),
        # A web subscription needs its keys. A device token is not a web endpoint.
        {"platform": "web", "endpoint": IPHONE},
        {"endpoint": IOS_TOKEN},
    ]
    for body in bad:
        r = client.post("/api/push/subscriptions", json=body)
        assert r.status_code == 422, (body, r.text)
    assert db.execute("SELECT count(*) FROM ops.push_subscription").fetchone() == (0,)


def test_web_keys_in_a_native_request_are_not_stored(client: TestClient, db: psycopg.Connection) -> None:
    body = {**sub(IPHONE), **native("ios", IOS_TOKEN)}
    assert client.post("/api/push/subscriptions", json=body).status_code == 201
    assert db.execute("SELECT platform, p256dh, auth_secret FROM ops.push_subscription").fetchall() == [
        ("ios", None, None)
    ]


def test_the_test_push_goes_to_native_devices_too(client: TestClient, db: psycopg.Connection) -> None:
    assert client.post("/api/push/subscriptions", json=sub(IPHONE)).status_code == 201
    assert client.post("/api/push/subscriptions", json=native("ios", IOS_TOKEN)).status_code == 201
    assert client.post("/api/push/subscriptions", json=native("android", FCM_TOKEN)).status_code == 201
    r = client.post("/api/push/test")
    assert r.status_code == 200 and r.json() == {"queued": 3}
    rows = db.execute(
        "SELECT s.platform, o.channel, o.state FROM ops.outbox o JOIN ops.push_subscription s"
        " ON s.id = (o.payload->>'subscription_id')::bigint ORDER BY o.id"
    ).fetchall()
    assert rows == [("web", "push", "pending"), ("ios", "push", "pending"), ("android", "push", "pending")]
    assert db.execute("SELECT count(*) FROM jobs.request_log").fetchone() == (0,)
