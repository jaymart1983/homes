"""Database tests of native push (work package M8b). Run with scout/ops/ci/egress.sh.

Acceptance checks (design subsystem-mail.md, row M8b and section 9.6):
- A notification goes to the iPhone app through APNs and to the Android app through FCM.
  The test queues a payload with a badge count and runs the push sender. The mail is gone (AIR-PLAN S1).
- The badge is aps.badge for APNs and notification_count for FCM.
- Each request goes through scout.egress: one jobs.request_log row for each push (provider apns or fcm)
  and one row for the FCM access token.

Rules:
- The provider rows apns and fcm are off after the migration. A disabled provider or the global pause
  gives 0 requests and 0 ledger rows (E-10). The other providers still send.
- Mail of one user goes only to the phones of that user.
- An APNs answer 410 or DeviceTokenNotForTopic, and an FCM answer UNREGISTERED, disable the target.
- An APNs answer BadDeviceToken is one failure of the target. A wrong SCOUT_APNS_ENV gives it for each
  valid token. Five failures in sequence disable the target.
- An FCM answer 404 without UNREGISTERED, and SENDER_ID_MISMATCH, are faults of the worker setting.
  The target stays. The row tries again.
- A refused APNs key or FCM token is not a fault of the phone. The target stays. The row tries again.
- The worker asks for one FCM access token and uses it for each message.
- Without the APNs key or the FCM key, the native rows wait and the Web Push rows still leave.
- A push older than 24 hours ends "dead" for each target type, with or without a sender.
  A push for a target type with no sender (no key, or the provider row is off) ends after 1 hour.
  A key that arrives later sends only the new rows.

No test sends a real push. A mock of the three services (httpx.MockTransport) checks each request.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs

import httpx
import psycopg
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from scout.egress.http import EgressHttpClient
from scout.jobs import push
from scout.jobs import push_native as native
from tests.egress.test_mob01_push_db import Browser, PushService, subscribe

KEY_ID = "ABC123DEFG"
TEAM_ID = "TEAM456XYZ"
PROJECT = "scout-test-1234"
IOS_ANNA = "a1" * 32
IOS_BEN = "b2" * 32
FCM_ANNA = "anna-m8b:APA91b" + "A" * 120
FCM_BEN = "ben-m8b:APA91b" + "B" * 120
WEB_ANNA = "https://web.push.apple.com/QGm8b-anna-pwa"
ACCESS_TOKEN = "ya29.m8b-test-access-token"

SEED_SQL = """
DELETE FROM ops.outbox;
DELETE FROM ops.push_subscription;
DELETE FROM jobs.egress_host;
INSERT INTO auth.app_user (username, display_name, role)
VALUES ('m8b-anna', 'Anna', 'admin'), ('m8b-ben', 'Ben', 'member')
ON CONFLICT (username) DO NOTHING;
UPDATE ops.setting SET value = 'false', updated_by = 'm8b-test' WHERE key = 'egress.global_pause';
UPDATE jobs.provider SET enabled = true, min_gap_ms = 0, paused_until = NULL, block_count = 0
 WHERE key IN ('web-push', 'apns', 'fcm');
"""


@dataclass
class NativeServices:
    """Mock of APNs, the Google token host and FCM. It checks each request like the real service."""

    apns_public: ec.EllipticCurvePublicKey
    fcm_public: rsa.RSAPublicKey
    apns_status: dict[str, tuple[int, str]] = field(default_factory=dict)
    fcm_status: dict[str, tuple[int, dict[str, Any]]] = field(default_factory=dict)
    token_status: int = 200
    apns: list[dict[str, Any]] = field(default_factory=list)
    fcm: list[dict[str, Any]] = field(default_factory=list)
    token_requests: int = 0
    web: PushService | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert "cookie" not in request.headers
        host = request.url.host
        if host in ("api.push.apple.com", "api.sandbox.push.apple.com"):
            return self._apns(request)
        if host == "oauth2.googleapis.com":
            return self._token(request)
        if host == "fcm.googleapis.com" and request.url.path.startswith("/v1/"):
            return self._fcm(request)
        assert self.web is not None, f"The test got a request to {host}."
        return self.web(request)

    def _apns(self, request: httpx.Request) -> httpx.Response:
        assert request.method == "POST" and request.url.path.startswith("/3/device/")
        device = request.url.path.rsplit("/", 1)[1]
        scheme, token = request.headers["authorization"].split(" ", 1)
        assert scheme == "bearer"
        header, claims, sig = token.split(".")
        assert json.loads(push.b64u_decode(header)) == {"alg": "ES256", "kid": KEY_ID}
        assert json.loads(push.b64u_decode(claims))["iss"] == TEAM_ID
        raw = push.b64u_decode(sig)
        der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
        self.apns_public.verify(der, f"{header}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))
        assert request.headers["apns-topic"] == "net.scoutguide.app"
        assert request.headers["apns-push-type"] == "alert"
        self.apns.append({"host": request.url.host, "device": device, "body": json.loads(request.content)})
        status, reason = self.apns_status.get(device, (200, ""))
        return httpx.Response(status, content=json.dumps({"reason": reason}).encode() if reason else b"")

    def _token(self, request: httpx.Request) -> httpx.Response:
        assert request.method == "POST" and request.url.path == "/token"
        assert request.headers["content-type"] == "application/x-www-form-urlencoded"
        form = parse_qs(request.content.decode("ascii"))
        assert form["grant_type"] == ["urn:ietf:params:oauth:grant-type:jwt-bearer"]
        header, claims, sig = form["assertion"][0].split(".")
        self.fcm_public.verify(
            push.b64u_decode(sig), f"{header}.{claims}".encode(), padding.PKCS1v15(), hashes.SHA256()
        )
        assert json.loads(push.b64u_decode(claims))["aud"] == "https://oauth2.googleapis.com/token"
        self.token_requests += 1
        if self.token_status != 200:
            return httpx.Response(self.token_status, json={"error": "invalid_grant"})
        return httpx.Response(
            200, json={"access_token": ACCESS_TOKEN, "expires_in": 3599, "token_type": "Bearer"}
        )

    def _fcm(self, request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == f"/v1/projects/{PROJECT}/messages:send"
        assert request.headers["authorization"] == f"Bearer {ACCESS_TOKEN}"
        body = json.loads(request.content)
        device = body["message"]["token"]
        self.fcm.append({"device": device, "body": body})
        status, error = self.fcm_status.get(device, (200, {}))
        if status == 200:
            return httpx.Response(200, json={"name": f"projects/{PROJECT}/messages/0:1"})
        return httpx.Response(status, json={"error": error})


@dataclass
class Keys:
    apns: native.Apns
    fcm: native.Fcm
    services: NativeServices

    def tick(self, vapid: push.Vapid | None = None, *, apns: bool = True, fcm: bool = True) -> push.PushTick:
        senders: list[push.Sender] = []
        if apns:
            senders.append(native.ApnsSender(self.apns))
        if fcm:
            senders.append(native.FcmSender(self.fcm))
        return push.PushTick(vapid=vapid, native=tuple(senders))


@pytest.fixture
def m8b(db: dict[str, str]) -> Iterator[dict[str, str]]:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        conn.execute(SEED_SQL)  # type: ignore[arg-type]
    yield db


@pytest.fixture(scope="module")
def rsa_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def keys(rsa_key: rsa.RSAPrivateKey) -> Keys:
    apns_key = ec.generate_private_key(ec.SECP256R1())
    apns = native.Apns(private_key=apns_key, key_id=KEY_ID, team_id=TEAM_ID)
    fcm = native.Fcm(
        private_key=rsa_key,
        client_email=f"firebase-adminsdk@{PROJECT}.iam.gserviceaccount.com",
        project_id=PROJECT,
    )
    return Keys(apns, fcm, NativeServices(apns_key.public_key(), rsa_key.public_key()))


def query(dsn: str, sql: str, *args: object) -> list[dict[str, Any]]:
    with psycopg.connect(dsn, autocommit=True) as conn:
        cur = conn.cursor(row_factory=dict_row)
        cur.execute(sql, args)  # type: ignore[arg-type]
        return cur.fetchall()


def ledger(dsn: str) -> list[tuple[str, str, str]]:
    rows = query(dsn, "SELECT provider_key, host, outcome FROM jobs.request_log ORDER BY id")
    return [(r["provider_key"], r["host"], r["outcome"]) for r in rows]


def user_id(dsn: str, username: str) -> int:
    return int(query(dsn, "SELECT id FROM auth.app_user WHERE username = %s", username)[0]["id"])


def add_device(dsn: str, username: str, platform: str, token: str) -> int:
    row = query(
        dsn,
        """
        INSERT INTO ops.push_subscription (user_id, platform, endpoint, device_label)
        SELECT id, %s, %s, %s FROM auth.app_user WHERE username = %s RETURNING id
        """,
        platform,
        token,
        f"{username} {platform}",
        username,
    )
    return int(row[0]["id"])


def app_phones(dsn: str) -> None:
    add_device(dsn, "m8b-anna", "ios", IOS_ANNA)
    add_device(dsn, "m8b-anna", "android", FCM_ANNA)
    add_device(dsn, "m8b-ben", "ios", IOS_BEN)
    add_device(dsn, "m8b-ben", "android", FCM_BEN)


async def queue_mail(
    pool: AsyncConnectionPool, dsn: str, username: str, *, badge: int = 3, n: int = 1
) -> int:
    """Queue the pushes of one notification with a badge count, as a notification sender does."""
    payload = push._with_badge(
        push.make_payload("Carla Agent", "Offer for 9 New St", f"/?file={n}", f"file-{n}"), badge
    )
    async with pool.connection() as conn:
        return await push.queue_messages(
            conn, payload, f"push:mail:test:n:{n}", user_id=user_id(dsn, username)
        )


@asynccontextmanager
async def worker(
    dsn: str, services: NativeServices
) -> AsyncIterator[tuple[AsyncConnectionPool, EgressHttpClient]]:
    pool = AsyncConnectionPool(dsn, kwargs={"autocommit": True}, min_size=1, max_size=4, open=False)
    await pool.open(wait=True, timeout=30)
    client = EgressHttpClient(pool, container="worker", transport=httpx.MockTransport(services))
    try:
        yield pool, client
    finally:
        await client.aclose()
        await pool.close()


# ---------------------------------------------------------------- the migration


def test_the_migration_adds_two_provider_rows_that_are_off(database: dict[str, str]) -> None:
    # CLEAN_SQL of the worker tests does not change these columns.
    rows = query(
        database["dsn"],
        "SELECT key, egress_class, hosts, path_prefixes FROM jobs.provider"
        " WHERE key IN ('apns', 'fcm') ORDER BY key",
    )
    assert rows == [
        {
            "key": "apns",
            "egress_class": "push",
            "hosts": ["api.push.apple.com", "api.sandbox.push.apple.com"],
            "path_prefixes": ["/3/device/"],
        },
        {
            "key": "fcm",
            "egress_class": "push",
            "hosts": ["fcm.googleapis.com", "oauth2.googleapis.com"],
            "path_prefixes": ["fcm.googleapis.com/v1/projects/", "oauth2.googleapis.com/token"],
        },
    ]


# ---------------------------------------------------------------- the acceptance checks


async def test_mail_goes_to_the_iphone_app_and_the_android_app_with_the_badge(
    m8b: dict[str, str], keys: Keys
) -> None:
    app_phones(m8b["dsn"])
    async with worker(m8b["worker"], keys.services) as (pool, client):
        assert await queue_mail(pool, m8b["dsn"], "m8b-anna", badge=3) == 2
        result = await keys.tick().send(pool, client)
        # This tick has no Web Push key. That is the only thing that waits.
        assert (result.sent, result.failed, result.dead, result.waiting) == (2, 0, 0, "no VAPID key")
        # A second run sends nothing more.
        again = await keys.tick().send(pool, client)
        assert again.sent == 0

    # Only the phones of Anna. Ben gets no mail of Anna.
    assert keys.services.apns == [
        {
            "host": "api.push.apple.com",
            "device": IOS_ANNA,
            "body": {
                "aps": {
                    "alert": {"title": "Carla Agent", "body": "Offer for 9 New St"},
                    "sound": "default",
                    "thread-id": "file-1",
                    "badge": 3,
                },
                "link": "/?file=1",
            },
        }
    ]
    assert len(keys.services.fcm) == 1
    message = keys.services.fcm[0]["body"]["message"]
    assert message["token"] == FCM_ANNA
    assert message["notification"] == {"title": "Carla Agent", "body": "Offer for 9 New St"}
    assert message["data"] == {"link": "/?file=1"}
    assert message["android"]["notification"] == {
        "channel_id": "scout_alerts",
        "tag": "file-1",
        "notification_count": 3,
    }
    assert ledger(m8b["dsn"]) == [
        ("apns", "api.push.apple.com", "ok"),
        ("fcm", "oauth2.googleapis.com", "ok"),
        ("fcm", "fcm.googleapis.com", "ok"),
    ]
    out = query(m8b["dsn"], "SELECT state, attempts FROM ops.outbox ORDER BY id")
    assert [(r["state"], r["attempts"]) for r in out] == [("sent", 1), ("sent", 1)]
    subs = query(
        m8b["dsn"],
        "SELECT endpoint, last_success_at IS NOT NULL AS ok FROM ops.push_subscription ORDER BY id",
    )
    assert [(s["endpoint"], s["ok"]) for s in subs] == [
        (IOS_ANNA, True),
        (FCM_ANNA, True),
        (IOS_BEN, False),
        (FCM_BEN, False),
    ]


async def test_the_worker_uses_one_fcm_access_token_for_each_message(m8b: dict[str, str], keys: Keys) -> None:
    add_device(m8b["dsn"], "m8b-anna", "android", FCM_ANNA)
    async with worker(m8b["worker"], keys.services) as (pool, client):
        tick = keys.tick()
        for n in (1, 2, 3):
            await queue_mail(pool, m8b["dsn"], "m8b-anna", n=n, badge=n)
        result = await tick.send(pool, client)
        await queue_mail(pool, m8b["dsn"], "m8b-anna", n=4, badge=4)
        result2 = await tick.send(pool, client)
    assert (result.sent, result2.sent) == (3, 1)
    assert keys.services.token_requests == 1
    assert [
        m["body"]["message"]["android"]["notification"]["notification_count"] for m in keys.services.fcm
    ] == [
        1,
        2,
        3,
        4,
    ]


async def test_web_and_native_targets_each_use_their_provider(m8b: dict[str, str], keys: Keys) -> None:
    vapid = push.Vapid(private_key=push.load_private_key(push.generate_vapid_keys()[0]))
    pwa = Browser(WEB_ANNA)
    subscribe(m8b["dsn"], "m8b-anna", pwa, "Anna PWA")
    add_device(m8b["dsn"], "m8b-anna", "ios", IOS_ANNA)
    keys.services.web = PushService(vapid.private_key.public_key(), {WEB_ANNA: pwa})
    async with worker(m8b["worker"], keys.services) as (pool, client):
        assert await queue_mail(pool, m8b["dsn"], "m8b-anna", badge=5) == 2
        result = await keys.tick(vapid).send(pool, client)
    assert result.sent == 2
    assert keys.services.web.received[0]["payload"]["badge"] == 5
    assert keys.services.apns[0]["body"]["aps"]["badge"] == 5
    assert sorted(ledger(m8b["dsn"])) == [
        ("apns", "api.push.apple.com", "ok"),
        ("web-push", "web.push.apple.com", "ok"),
    ]


# ---------------------------------------------------------------- switches and keys


async def test_a_disabled_native_provider_sends_nothing_and_writes_no_ledger_row(
    m8b: dict[str, str], keys: Keys, superuser: psycopg.Connection
) -> None:
    app_phones(m8b["dsn"])
    superuser.execute("UPDATE jobs.provider SET enabled = false WHERE key = 'apns'")
    async with worker(m8b["worker"], keys.services) as (pool, client):
        await queue_mail(pool, m8b["dsn"], "m8b-anna")
        result = await keys.tick().send(pool, client)
        # FCM still sends. The APNs row waits.
        assert result.sent == 1 and "disabled" in (result.waiting or "")
        assert keys.services.apns == [] and len(keys.services.fcm) == 1
        assert all(row[0] == "fcm" for row in ledger(m8b["dsn"]))
        states = query(
            m8b["dsn"],
            "SELECT s.platform, o.state FROM ops.outbox o JOIN ops.push_subscription s"
            " ON s.id = (o.payload->>'subscription_id')::bigint ORDER BY o.id",
        )
        assert [(r["platform"], r["state"]) for r in states] == [("ios", "pending"), ("android", "sent")]
        superuser.execute("UPDATE jobs.provider SET enabled = true WHERE key = 'apns'")
        result = await keys.tick().send(pool, client)
    assert result.sent == 1 and len(keys.services.apns) == 1


async def test_the_global_pause_sends_nothing(
    m8b: dict[str, str], keys: Keys, superuser: psycopg.Connection
) -> None:
    app_phones(m8b["dsn"])
    superuser.execute("UPDATE ops.setting SET value = 'true' WHERE key = 'egress.global_pause'")
    async with worker(m8b["worker"], keys.services) as (pool, client):
        await queue_mail(pool, m8b["dsn"], "m8b-anna")
        result = await keys.tick().send(pool, client)
    assert result.sent == 0 and "global pause" in (result.waiting or "")
    assert keys.services.apns == [] and keys.services.fcm == [] and keys.services.token_requests == 0
    assert ledger(m8b["dsn"]) == []


async def test_without_the_native_keys_the_native_rows_wait_and_web_push_still_leaves(
    m8b: dict[str, str], keys: Keys
) -> None:
    vapid = push.Vapid(private_key=push.load_private_key(push.generate_vapid_keys()[0]))
    pwa = Browser(WEB_ANNA)
    subscribe(m8b["dsn"], "m8b-anna", pwa, "Anna PWA")
    add_device(m8b["dsn"], "m8b-anna", "ios", IOS_ANNA)
    add_device(m8b["dsn"], "m8b-anna", "android", FCM_ANNA)
    keys.services.web = PushService(vapid.private_key.public_key(), {WEB_ANNA: pwa})
    async with worker(m8b["worker"], keys.services) as (pool, client):
        assert await queue_mail(pool, m8b["dsn"], "m8b-anna") == 3
        result = await push.PushTick(vapid=vapid).send(pool, client)
        assert result.sent == 1
        assert keys.services.apns == [] and keys.services.fcm == []
        states = query(m8b["dsn"], "SELECT state, attempts FROM ops.outbox ORDER BY id")
        assert [(r["state"], r["attempts"]) for r in states] == [("sent", 1), ("pending", 0), ("pending", 0)]
        # The keys arrive. The waiting rows leave.
        result = await keys.tick(vapid).send(pool, client)
    assert result.sent == 2


# ---------------------------------------------------------------- answers of the services


@pytest.mark.parametrize(("status", "reason"), [(410, "Unregistered"), (400, "DeviceTokenNotForTopic")])
async def test_apns_removes_a_token_that_is_not_valid(
    m8b: dict[str, str], keys: Keys, status: int, reason: str
) -> None:
    app_phones(m8b["dsn"])
    keys.services.apns_status[IOS_ANNA] = (status, reason)
    async with worker(m8b["worker"], keys.services) as (pool, client):
        await queue_mail(pool, m8b["dsn"], "m8b-anna")
        result = await keys.tick(fcm=False).send(pool, client)
        assert (result.sent, result.dead) == (0, 1)
        # The next message queues no push for the removed target.
        assert await queue_mail(pool, m8b["dsn"], "m8b-anna", n=2) == 1
    subs = query(m8b["dsn"], "SELECT endpoint FROM ops.push_subscription WHERE disabled_at IS NOT NULL")
    assert subs == [{"endpoint": IOS_ANNA}]
    row = query(m8b["dsn"], "SELECT state, last_error FROM ops.outbox ORDER BY id LIMIT 1")[0]
    assert row["state"] == "dead" and reason in row["last_error"]
    provider = query(m8b["dsn"], "SELECT block_count, paused_until FROM jobs.provider WHERE key = 'apns'")
    assert provider == [{"block_count": 0, "paused_until": None}]


async def test_apns_bad_device_token_disables_the_phone_only_after_five_failures(
    m8b: dict[str, str], keys: Keys
) -> None:
    # A wrong SCOUT_APNS_ENV gives BadDeviceToken for each valid token. One answer must not disable the phone.
    add_device(m8b["dsn"], "m8b-anna", "ios", IOS_ANNA)
    keys.services.apns_status[IOS_ANNA] = (400, "BadDeviceToken")
    state = "SELECT failure_count, disabled_at IS NOT NULL AS off FROM ops.push_subscription"
    async with worker(m8b["worker"], keys.services) as (pool, client):
        tick = keys.tick(fcm=False)
        for n in range(1, 5):
            assert await queue_mail(pool, m8b["dsn"], "m8b-anna", n=n) == 1
            result = await tick.send(pool, client)
            assert (result.sent, result.dead) == (0, 1)
            assert query(m8b["dsn"], state) == [{"failure_count": n, "off": False}]
        # The owner corrects the setting. The next push arrives and the count starts again.
        del keys.services.apns_status[IOS_ANNA]
        await queue_mail(pool, m8b["dsn"], "m8b-anna", n=5)
        assert (await tick.send(pool, client)).sent == 1
        assert query(m8b["dsn"], state) == [{"failure_count": 0, "off": False}]
        # Five failures in sequence disable the phone.
        keys.services.apns_status[IOS_ANNA] = (400, "BadDeviceToken")
        for n in range(6, 11):
            await queue_mail(pool, m8b["dsn"], "m8b-anna", n=n)
            await tick.send(pool, client)
    assert query(m8b["dsn"], state) == [{"failure_count": 5, "off": True}]
    row = query(m8b["dsn"], "SELECT state, last_error FROM ops.outbox ORDER BY id LIMIT 1")[0]
    assert row["state"] == "dead" and "BadDeviceToken" in row["last_error"]


async def test_a_refused_apns_key_is_not_a_fault_of_the_phone(
    m8b: dict[str, str], keys: Keys, caplog: pytest.LogCaptureFixture
) -> None:
    add_device(m8b["dsn"], "m8b-anna", "ios", IOS_ANNA)
    add_device(m8b["dsn"], "m8b-ben", "ios", IOS_BEN)
    keys.services.apns_status[IOS_ANNA] = (403, "InvalidProviderToken")
    keys.services.apns_status[IOS_BEN] = (403, "InvalidProviderToken")
    async with worker(m8b["worker"], keys.services) as (pool, client):
        await queue_mail(pool, m8b["dsn"], "m8b-anna")
        await queue_mail(pool, m8b["dsn"], "m8b-ben", n=2)
        tick = keys.tick(fcm=False)
        first_token = keys.apns.token()
        result = await tick.send(pool, client)
        # The run stops after the first refusal. It does not try each row with a bad key.
        assert (result.sent, result.failed, result.dead) == (0, 1, 0) and result.waiting is not None
        assert len(keys.services.apns) == 1
        # The worker makes a new provider token for the next try.
        assert keys.apns.token() != first_token
    subs = query(m8b["dsn"], "SELECT failure_count, disabled_at FROM ops.push_subscription ORDER BY id")
    assert subs == [{"failure_count": 0, "disabled_at": None}, {"failure_count": 0, "disabled_at": None}]
    rows = query(
        m8b["dsn"], "SELECT state, attempts, next_attempt_at > now() AS later FROM ops.outbox ORDER BY id"
    )
    assert [(r["state"], r["attempts"], r["later"]) for r in rows] == [
        ("failed", 1, True),
        ("pending", 0, True),
    ]
    provider = query(m8b["dsn"], "SELECT enabled, block_count FROM jobs.provider WHERE key = 'apns'")
    assert provider == [{"enabled": True, "block_count": 0}]
    assert "InvalidProviderToken" in caplog.text and keys.apns.token() not in caplog.text


async def test_fcm_removes_an_unregistered_token(m8b: dict[str, str], keys: Keys) -> None:
    app_phones(m8b["dsn"])
    keys.services.fcm_status[FCM_ANNA] = (
        404,
        {
            "code": 404,
            "status": "NOT_FOUND",
            "details": [
                {"@type": "type.googleapis.com/google.firebase.fcm.v1.FcmError", "errorCode": "UNREGISTERED"}
            ],
        },
    )
    async with worker(m8b["worker"], keys.services) as (pool, client):
        await queue_mail(pool, m8b["dsn"], "m8b-anna")
        result = await keys.tick(apns=False).send(pool, client)
    assert (result.sent, result.dead) == (0, 1)
    subs = query(m8b["dsn"], "SELECT endpoint FROM ops.push_subscription WHERE disabled_at IS NOT NULL")
    assert subs == [{"endpoint": FCM_ANNA}]


FCM_ERROR_TYPE = "type.googleapis.com/google.firebase.fcm.v1.FcmError"


@pytest.mark.parametrize(
    ("status", "error"),
    [
        # A wrong project_id in the service-account file.
        (404, {"code": 404, "status": "NOT_FOUND"}),
        # The service account and google-services.json are from different Firebase projects.
        (
            403,
            {
                "code": 403,
                "status": "PERMISSION_DENIED",
                "details": [{"@type": FCM_ERROR_TYPE, "errorCode": "SENDER_ID_MISMATCH"}],
            },
        ),
    ],
)
async def test_a_wrong_firebase_project_is_not_a_fault_of_the_phone(
    m8b: dict[str, str], keys: Keys, caplog: pytest.LogCaptureFixture, status: int, error: dict[str, Any]
) -> None:
    add_device(m8b["dsn"], "m8b-anna", "android", FCM_ANNA)
    add_device(m8b["dsn"], "m8b-ben", "android", FCM_BEN)
    keys.services.fcm_status[FCM_ANNA] = (status, error)
    keys.services.fcm_status[FCM_BEN] = (status, error)
    async with worker(m8b["worker"], keys.services) as (pool, client):
        await queue_mail(pool, m8b["dsn"], "m8b-anna")
        await queue_mail(pool, m8b["dsn"], "m8b-ben", n=2)
        tick = keys.tick(apns=False)
        result = await tick.send(pool, client)
        # The run stops after the first refusal.
        assert (result.sent, result.failed, result.dead) == (0, 1, 0) and len(keys.services.fcm) == 1
        subs = query(m8b["dsn"], "SELECT failure_count, disabled_at FROM ops.push_subscription ORDER BY id")
        assert subs == [{"failure_count": 0, "disabled_at": None}] * 2
        assert "Firebase project" in caplog.text
        # The owner corrects the setting. The two phones get their push with no new registration.
        keys.services.fcm_status.clear()
        async with pool.connection() as conn:
            await conn.execute("UPDATE ops.outbox SET next_attempt_at = now()")
        result = await tick.send(pool, client)
    assert result.sent == 2
    provider = query(m8b["dsn"], "SELECT enabled, block_count FROM jobs.provider WHERE key = 'fcm'")
    assert provider == [{"enabled": True, "block_count": 0}]


# ---------------------------------------------------------------- old rows


def age_rows(dsn: str, age: str, where: str = "true") -> None:
    """Make the push rows older. The test database role can change created_at."""
    query(
        dsn,
        f"UPDATE ops.outbox SET created_at = now() - %s::interval WHERE {where} RETURNING id",  # noqa: S608
        age,
    )


def outbox(dsn: str) -> list[tuple[str, str, str | None]]:
    """Return (platform, state, last_error) of each push row in the sequence of the row id."""
    rows = query(
        dsn,
        """
        SELECT s.platform, o.state, o.last_error
          FROM ops.outbox o
          LEFT JOIN ops.push_subscription s ON s.id = (o.payload->>'subscription_id')::bigint
         ORDER BY o.id
        """,
    )
    return [(r["platform"], r["state"], r["last_error"]) for r in rows]


async def test_rows_with_no_sender_end_after_1_hour_and_a_late_key_sends_only_new_rows(
    m8b: dict[str, str], keys: Keys
) -> None:
    add_device(m8b["dsn"], "m8b-anna", "ios", IOS_ANNA)
    add_device(m8b["dsn"], "m8b-anna", "android", FCM_ANNA)
    async with worker(m8b["worker"], keys.services) as (pool, client):
        assert await queue_mail(pool, m8b["dsn"], "m8b-anna", n=1) == 2
        age_rows(m8b["dsn"], "2 hours")
        assert await queue_mail(pool, m8b["dsn"], "m8b-anna", n=2) == 2
        age_rows(m8b["dsn"], "50 minutes", "created_at > now() - interval '1 hour'")
        # The state after the install: no APNs key and no FCM key.
        result = await push.PushTick().send(pool, client)
        assert (result.sent, result.dead) == (0, 2)
        no_sender = "The worker had no sender for this target type for 1 hour."
        assert outbox(m8b["dsn"]) == [
            ("ios", "dead", no_sender),
            ("android", "dead", no_sender),
            ("ios", "pending", None),
            ("android", "pending", None),
        ]
        # The owner adds the keys. Only the new rows leave.
        result = await keys.tick().send(pool, client)
    assert (result.sent, result.dead) == (2, 0)
    assert len(keys.services.apns) == 1 and len(keys.services.fcm) == 1
    assert [state for _, state, _ in outbox(m8b["dsn"])] == ["dead", "dead", "sent", "sent"]


async def test_a_provider_row_that_is_off_ends_its_rows_after_1_hour_and_a_pause_does_not(
    m8b: dict[str, str], keys: Keys
) -> None:
    add_device(m8b["dsn"], "m8b-anna", "ios", IOS_ANNA)
    add_device(m8b["dsn"], "m8b-anna", "android", FCM_ANNA)
    query(m8b["dsn"], "UPDATE jobs.provider SET enabled = false WHERE key = 'apns' RETURNING key")
    query(
        m8b["dsn"],
        "UPDATE jobs.provider SET paused_until = now() + interval '30 minutes'"
        " WHERE key = 'fcm' RETURNING key",
    )
    async with worker(m8b["worker"], keys.services) as (pool, client):
        await queue_mail(pool, m8b["dsn"], "m8b-anna")
        age_rows(m8b["dsn"], "2 hours")
        result = await keys.tick().send(pool, client)
        assert (result.sent, result.dead) == (0, 1)
        assert [(p, state) for p, state, _ in outbox(m8b["dsn"])] == [("ios", "dead"), ("android", "pending")]
        # A paused provider keeps its rows until the 24-hour limit.
        age_rows(m8b["dsn"], "25 hours")
        result = await keys.tick().send(pool, client)
    assert (result.sent, result.dead) == (0, 1)
    assert outbox(m8b["dsn"])[1] == ("android", "dead", "The push is older than 24 hours.")
    assert keys.services.apns == [] and keys.services.fcm == [] and ledger(m8b["dsn"]) == []


async def test_old_rows_and_rows_of_a_removed_target_end_without_a_sender(
    m8b: dict[str, str], keys: Keys
) -> None:
    vapid = push.Vapid(private_key=push.load_private_key(push.generate_vapid_keys()[0]))
    pwa = Browser(WEB_ANNA)
    subscribe(m8b["dsn"], "m8b-anna", pwa, "Anna PWA")
    add_device(m8b["dsn"], "m8b-anna", "ios", IOS_ANNA)
    gone = add_device(m8b["dsn"], "m8b-anna", "android", FCM_ANNA)
    keys.services.web = PushService(vapid.private_key.public_key(), {WEB_ANNA: pwa})
    async with worker(m8b["worker"], keys.services) as (pool, client):
        assert await queue_mail(pool, m8b["dsn"], "m8b-anna") == 3
        age_rows(m8b["dsn"], "25 hours")
        assert await queue_mail(pool, m8b["dsn"], "m8b-anna", n=2) == 3
        # The person removes the Android phone in Settings.
        query(m8b["dsn"], "DELETE FROM ops.push_subscription WHERE id = %s RETURNING id", gone)
        # A claimed row is not due. The step does not touch it.
        query(
            m8b["dsn"],
            "UPDATE ops.outbox SET next_attempt_at = now() + interval '5 minutes'"
            " WHERE id = (SELECT min(id) FROM ops.outbox) RETURNING id",
        )
        # No sender at all, and also no egress client: the rows end.
        result = await push.send_pending(pool, None, None)
        assert (result.sent, result.dead) == (0, 3) and result.waiting == "no egress client"
        states = query(m8b["dsn"], "SELECT state, last_error FROM ops.outbox ORDER BY id")
        old, removed = "The push is older than 24 hours.", "The push target is removed."
        assert [(r["state"], r["last_error"]) for r in states] == [
            ("pending", None),
            ("dead", old),
            ("dead", old),
            ("pending", None),
            ("pending", None),
            ("dead", removed),
        ]
        # The senders arrive. Only the new rows of the two targets that remain leave.
        result = await keys.tick(vapid).send(pool, client)
    assert (result.sent, result.dead) == (2, 0)
    assert len(keys.services.apns) == 1 and keys.services.fcm == []


async def test_a_refused_fcm_access_token_is_replaced(m8b: dict[str, str], keys: Keys) -> None:
    add_device(m8b["dsn"], "m8b-anna", "android", FCM_ANNA)
    keys.services.fcm_status[FCM_ANNA] = (401, {"code": 401, "status": "UNAUTHENTICATED"})
    async with worker(m8b["worker"], keys.services) as (pool, client):
        await queue_mail(pool, m8b["dsn"], "m8b-anna")
        tick = keys.tick(apns=False)
        result = await tick.send(pool, client)
        assert (result.sent, result.failed) == (0, 1)
        assert keys.fcm.access_token() is None
        # The service accepts the next try. The worker asks for a new access token.
        del keys.services.fcm_status[FCM_ANNA]
        async with pool.connection() as conn:
            await conn.execute("UPDATE ops.outbox SET next_attempt_at = now()")
        result = await tick.send(pool, client)
    assert result.sent == 1 and keys.services.token_requests == 2
    subs = query(m8b["dsn"], "SELECT failure_count, disabled_at FROM ops.push_subscription")
    assert subs == [{"failure_count": 0, "disabled_at": None}]


async def test_a_refused_service_account_sends_no_message(
    m8b: dict[str, str], keys: Keys, caplog: pytest.LogCaptureFixture
) -> None:
    add_device(m8b["dsn"], "m8b-anna", "android", FCM_ANNA)
    keys.services.token_status = 400
    async with worker(m8b["worker"], keys.services) as (pool, client):
        await queue_mail(pool, m8b["dsn"], "m8b-anna")
        result = await keys.tick(apns=False).send(pool, client)
    assert (result.sent, result.failed) == (0, 1) and keys.services.fcm == []
    assert ledger(m8b["dsn"]) == [("fcm", "oauth2.googleapis.com", "http_error")]
    subs = query(m8b["dsn"], "SELECT failure_count, disabled_at FROM ops.push_subscription")
    assert subs == [{"failure_count": 0, "disabled_at": None}]
    assert "service account" in caplog.text


async def test_fcm_429_pauses_the_provider_fcm_only(m8b: dict[str, str], keys: Keys) -> None:
    app_phones(m8b["dsn"])
    keys.services.fcm_status[FCM_ANNA] = (429, {"code": 429, "status": "RESOURCE_EXHAUSTED"})
    async with worker(m8b["worker"], keys.services) as (pool, client):
        await queue_mail(pool, m8b["dsn"], "m8b-anna")
        result = await keys.tick().send(pool, client)
        again = await keys.tick().send(pool, client)
    assert result.sent == 1 and len(keys.services.apns) == 1
    assert "paused" in (again.waiting or "")
    providers = query(
        m8b["dsn"],
        "SELECT key, block_count, paused_until IS NOT NULL AS paused FROM jobs.provider"
        " WHERE key IN ('apns', 'fcm') ORDER BY key",
    )
    assert providers == [
        {"key": "apns", "block_count": 0, "paused": False},
        {"key": "fcm", "block_count": 1, "paused": True},
    ]
    # A quota answer is not a fault of the phone.
    subs = query(m8b["dsn"], "SELECT failure_count FROM ops.push_subscription WHERE endpoint = %s", FCM_ANNA)
    assert subs == [{"failure_count": 0}]


async def test_a_bad_token_in_the_table_never_leaves(m8b: dict[str, str], keys: Keys) -> None:
    # An old or damaged row. The sender must not build a URL from it.
    add_device(m8b["dsn"], "m8b-anna", "ios", "x/../../3/device/" + "c" * 64)
    async with worker(m8b["worker"], keys.services) as (pool, client):
        await queue_mail(pool, m8b["dsn"], "m8b-anna")
        result = await keys.tick().send(pool, client)
    assert result.dead == 1 and keys.services.apns == [] and ledger(m8b["dsn"]) == []
    assert query(m8b["dsn"], "SELECT disabled_at IS NOT NULL AS off FROM ops.push_subscription") == [
        {"off": True}
    ]


async def test_the_sandbox_environment_uses_the_sandbox_host(m8b: dict[str, str], keys: Keys) -> None:
    add_device(m8b["dsn"], "m8b-anna", "ios", IOS_ANNA)
    keys.apns.environment = "sandbox"
    async with worker(m8b["worker"], keys.services) as (pool, client):
        await queue_mail(pool, m8b["dsn"], "m8b-anna")
        result = await keys.tick(fcm=False).send(pool, client)
    assert result.sent == 1
    assert ledger(m8b["dsn"]) == [("apns", "api.sandbox.push.apple.com", "ok")]


async def test_the_egress_client_uses_http2_for_the_apns_hosts_only(m8b: dict[str, str]) -> None:
    """APNs accepts HTTP/2 only. Each other host keeps HTTP/1.1."""
    pool = AsyncConnectionPool(m8b["worker"], kwargs={"autocommit": True}, min_size=0, max_size=1, open=False)
    client = EgressHttpClient(pool, container="worker")
    try:
        http = client._http  # noqa: SLF001 - the test reads the transport choice.
        for host, expected in [
            ("api.push.apple.com", True),
            ("api.sandbox.push.apple.com", True),
            ("fcm.googleapis.com", False),
            ("web.push.apple.com", False),
            ("redfin.realtyapi.io", False),
        ]:
            transport = http._transport_for_url(httpx.URL(f"https://{host}/3/device/x"))  # noqa: SLF001
            assert transport._pool._http2 is expected, host  # type: ignore[attr-defined]  # noqa: SLF001
    finally:
        await client.aclose()
