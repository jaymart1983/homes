"""Database tests of Web Push for saved searches (work package MOB-01). Run with scout/ops/ci/egress.sh.

Acceptance checks (PLAN.md section 13.3 row MOB-01):
- A saved search with push sends one Web Push to both phones. The test inserts a synthetic match.
  The iPhone target is on web.push.apple.com. The Android target is on fcm.googleapis.com.
- Push requests go through scout.egress: each push has one jobs.request_log row (provider web-push).
- A second tick sends no second push for the same match.
- The global pause and a disabled provider give 0 requests and 0 ledger rows (E-10).
- HTTP 410 removes the target. HTTP 429 pauses the provider (block rule). A host outside the allowlist
  is refused before the request leaves.
- HTTP 401 or 403 is a fault of one target (a stale VAPID key). It does not pause the provider. The good
  phone still gets its push. The second 401 or 403 in sequence disables the target.
- The push payload holds no portal URL (E-8).

Rules of these tests:
- No test sends a real push. A mock push service (httpx.MockTransport) checks the VAPID JWT and
  decrypts each body with the browser key of the target.
- Each test connects as scout_worker, so the tests also prove the grants of the worker role.
"""

from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import http_ece
import httpx
import psycopg
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from scout.egress.http import EgressHttpClient
from scout.jobs import push

IPHONE = "https://web.push.apple.com/QGmob01-iphone-token"
ANDROID = "https://fcm.googleapis.com/fcm/send/mob01-android-token:APA91bTest"
OUTSIDE = "https://push.mob01.invalid/send/abc"

SEED_SQL = """
DELETE FROM ops.outbox;
DELETE FROM ops.push_match;
DELETE FROM ops.push_subscription;
DELETE FROM core.saved_search;
DELETE FROM core.listing_event
 WHERE listing_id IN (SELECT id FROM core.listing WHERE address_key LIKE 'mob01 %%');
DELETE FROM core.listing WHERE address_key LIKE 'mob01 %%';
DELETE FROM jobs.egress_host;
INSERT INTO core.source (slug, name, kind) VALUES ('mob01-test', 'MOB-01 test source', 'api')
  ON CONFLICT (slug) DO NOTHING;
INSERT INTO auth.app_user (username, display_name, role)
VALUES ('mob01-anna', 'Anna', 'admin'), ('mob01-ben', 'Ben', 'member')
ON CONFLICT (username) DO NOTHING;
INSERT INTO core.account_share (owner_user_id, shared_with_user_id, permission)
SELECT a.id, b.id, 'edit'
  FROM auth.app_user a, auth.app_user b
 WHERE a.username = 'mob01-anna' AND b.username = 'mob01-ben'
ON CONFLICT (owner_user_id, shared_with_user_id) DO NOTHING;
UPDATE ops.setting SET value = 'false', updated_by = 'mob01-test' WHERE key = 'egress.global_pause';
UPDATE jobs.provider SET enabled = true, min_gap_ms = 0, paused_until = NULL, block_count = 0
 WHERE key = 'web-push';
-- An old listing that matches the filters. It is not new, so it gives no push.
INSERT INTO core.listing (address_line, city, state, postal_code, address_key, geom, status, list_price,
                          beds, baths, sqft, list_date, source_id, created_by, updated_by, first_seen_at)
SELECT '1 Old St', 'Sandy', 'UT', '84070', 'mob01 1 old st', ST_SetSRID(ST_MakePoint(-111.86, 40.57), 4326),
       'active', 650000, 4, 2.5, 2800, current_date - 40, s.id, 'test', 'test', now() - interval '40 days'
  FROM core.source s WHERE s.slug = 'mob01-test';
INSERT INTO core.saved_search (user_id, name, filters, notify, created_via, created_at)
SELECT u.id, 'East bench', '{"price_min": 500000, "beds_min": 3}', 'push', 'ui', now() - interval '1 hour'
  FROM auth.app_user u WHERE u.username = 'mob01-anna';
-- A saved search with notify feed. It never gives a push.
INSERT INTO core.saved_search (user_id, name, filters, notify, created_via, created_at)
SELECT u.id, 'Feed only', '{}', 'feed', 'ui', now() - interval '1 hour'
  FROM auth.app_user u WHERE u.username = 'mob01-ben';
"""

NEW_LISTING_SQL = """
INSERT INTO core.listing (address_line, city, state, postal_code, address_key, geom, status, list_price,
                          beds, baths, sqft, list_date, source_id, created_by, updated_by, first_seen_at)
SELECT %(addr)s, 'Sandy', 'UT', '84070', 'mob01 ' || lower(%(addr)s),
       ST_SetSRID(ST_MakePoint(-111.85, 40.57), 4326),
       'active', %(price)s, 4, 2.5, 2900, current_date, s.id, 'connector:test', 'connector:test', now()
  FROM core.source s WHERE s.slug = 'mob01-test'
RETURNING id
"""


@dataclass
class Browser:
    """One phone: its push endpoint and its browser key pair."""

    endpoint: str
    key: ec.EllipticCurvePrivateKey = field(default_factory=lambda: ec.generate_private_key(ec.SECP256R1()))
    auth: bytes = field(default_factory=lambda: os.urandom(16))

    @property
    def p256dh(self) -> str:
        return push.b64u(push.public_raw(self.key.public_key()))


@dataclass
class PushService:
    """Mock push service. It checks each request like a real service and records the clear text."""

    vapid_public: ec.EllipticCurvePublicKey
    browsers: dict[str, Browser]
    status: int = 201
    headers: dict[str, str] = field(default_factory=dict)
    received: list[dict[str, Any]] = field(default_factory=list)
    # A status for one endpoint. It replaces "status" for that endpoint.
    status_by_endpoint: dict[str, int] = field(default_factory=dict)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        browser = self.browsers[url]
        auth = request.headers["authorization"]
        assert auth.startswith("vapid t=")
        token, key = auth[len("vapid t=") :].split(", k=")
        assert key == push.b64u(push.public_raw(self.vapid_public))
        header, claims, sig = token.split(".")
        raw = push.b64u_decode(sig)
        der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
        self.vapid_public.verify(der, f"{header}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))
        parts = urlsplit(url)
        assert json.loads(push.b64u_decode(claims))["aud"] == f"{parts.scheme}://{parts.netloc}"
        assert request.headers["content-encoding"] == "aes128gcm"
        assert int(request.headers["ttl"]) > 0
        assert "cookie" not in request.headers
        clear = http_ece.decrypt(
            request.content, private_key=browser.key, auth_secret=browser.auth, version="aes128gcm"
        )
        self.received.append({"endpoint": url, "host": parts.hostname, "payload": json.loads(clear)})
        return httpx.Response(self.status_by_endpoint.get(url, self.status), headers=self.headers)


@pytest.fixture
def mob(db: dict[str, str]) -> Iterator[dict[str, str]]:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        conn.execute(SEED_SQL)  # type: ignore[arg-type]
    yield db


@pytest.fixture
def vapid() -> push.Vapid:
    return push.Vapid(
        private_key=push.load_private_key(push.generate_vapid_keys()[0]), subject="mailto:t@example.org"
    )


def subscribe(dsn: str, username: str, browser: Browser, label: str) -> int:
    with psycopg.connect(dsn, autocommit=True) as conn:
        row = conn.execute(
            """
            INSERT INTO ops.push_subscription (user_id, platform, endpoint, p256dh, auth_secret, device_label)
            SELECT id, 'web', %s, %s, %s, %s FROM auth.app_user WHERE username = %s RETURNING id
            """,
            (browser.endpoint, browser.p256dh, push.b64u(browser.auth), label, username),
        ).fetchone()
    assert row is not None
    return int(row[0])


def phones(dsn: str) -> dict[str, Browser]:
    iphone, android = Browser(IPHONE), Browser(ANDROID)
    subscribe(dsn, "mob01-anna", iphone, "Anna iPhone")
    subscribe(dsn, "mob01-ben", android, "Ben Android")
    return {IPHONE: iphone, ANDROID: android}


def new_listing(dsn: str, addr: str = "9 New St", price: int = 700000) -> int:
    with psycopg.connect(dsn, autocommit=True) as conn:
        row = conn.execute(NEW_LISTING_SQL, {"addr": addr, "price": price}).fetchone()  # type: ignore[arg-type]
    assert row is not None
    return int(row[0])


def query(dsn: str, sql: str, *args: object) -> list[dict[str, Any]]:
    with psycopg.connect(dsn, autocommit=True) as conn:
        cur = conn.cursor(row_factory=dict_row)
        cur.execute(sql, args)  # type: ignore[arg-type]
        return cur.fetchall()


def ledger(dsn: str) -> list[dict[str, Any]]:
    return query(dsn, "SELECT * FROM jobs.request_log ORDER BY id")


@asynccontextmanager
async def worker(
    dsn: str, service: PushService | None
) -> AsyncIterator[tuple[AsyncConnectionPool, EgressHttpClient]]:
    pool = AsyncConnectionPool(dsn, kwargs={"autocommit": True}, min_size=1, max_size=4, open=False)
    await pool.open(wait=True, timeout=30)
    transport = httpx.MockTransport(service) if service is not None else None
    client = EgressHttpClient(pool, container="worker", transport=transport)
    try:
        yield pool, client
    finally:
        await client.aclose()
        await pool.close()


# ---------------------------------------------------------------- the acceptance check


async def test_a_synthetic_match_sends_one_push_to_both_phones(
    mob: dict[str, str], vapid: push.Vapid
) -> None:
    browsers = phones(mob["dsn"])
    service = PushService(vapid.private_key.public_key(), browsers)
    async with worker(mob["worker"], service) as (pool, client):
        tick = push.PushTick(vapid=vapid)
        # No new listing: no push.
        first = await tick(pool, client)
        assert first.sent == 0 and service.received == [] and ledger(mob["dsn"]) == []
        listing_id = new_listing(mob["dsn"])
        result = await tick(pool, client)
        assert result.sent == 2
        # A second and a third tick send nothing more.
        await tick(pool, client)
        await tick(pool, client)

    assert sorted(r["host"] for r in service.received) == ["fcm.googleapis.com", "web.push.apple.com"]
    for r in service.received:
        assert r["payload"] == {
            "title": "New match: East bench",
            "body": "9 New St, Sandy: $700,000, 4 bd, 2.5 ba, 2,900 sq ft",
            "url": f"/l/{listing_id}",  # DL-01: the deep link form of section 7.5.
            "tag": f"ss-{_search_id(mob['dsn'])}",
        }
    log = ledger(mob["dsn"])
    assert [(r["provider_key"], r["host"], r["outcome"], r["status_code"], r["container"]) for r in log] == [
        ("web-push", "web.push.apple.com", "ok", 201, "worker"),
        ("web-push", "fcm.googleapis.com", "ok", 201, "worker"),
    ]
    out = query(mob["dsn"], "SELECT state, attempts, sent_at FROM ops.outbox ORDER BY id")
    assert [(r["state"], r["attempts"]) for r in out] == [("sent", 1), ("sent", 1)]
    subs = query(mob["dsn"], "SELECT last_success_at, failure_count FROM ops.push_subscription")
    assert all(s["last_success_at"] is not None and s["failure_count"] == 0 for s in subs)
    assert query(mob["dsn"], "SELECT listing_id FROM ops.push_match") == [{"listing_id": listing_id}]


def _search_id(dsn: str) -> int:
    return int(query(dsn, "SELECT id FROM core.saved_search WHERE name = 'East bench'")[0]["id"])


async def test_two_matches_in_one_tick_give_one_push_to_each_phone(
    mob: dict[str, str], vapid: push.Vapid
) -> None:
    browsers = phones(mob["dsn"])
    service = PushService(vapid.private_key.public_key(), browsers)
    new_listing(mob["dsn"], "9 New St")
    new_listing(mob["dsn"], "11 New St", 800000)
    new_listing(mob["dsn"], "13 Cheap St", 300000)  # Below price_min. No match.
    async with worker(mob["worker"], service) as (pool, client):
        await push.PushTick(vapid=vapid)(pool, client)
    assert len(service.received) == 2
    assert {r["payload"]["title"] for r in service.received} == {"2 new matches: East bench"}
    assert {r["payload"]["url"] for r in service.received} == {"/feed"}


async def test_global_pause_and_disabled_provider_send_nothing_and_write_no_ledger_row(
    mob: dict[str, str], vapid: push.Vapid, superuser: psycopg.Connection
) -> None:
    browsers = phones(mob["dsn"])
    service = PushService(vapid.private_key.public_key(), browsers)
    new_listing(mob["dsn"])
    superuser.execute("UPDATE ops.setting SET value = 'true' WHERE key = 'egress.global_pause'")
    async with worker(mob["worker"], service) as (pool, client):
        tick = push.PushTick(vapid=vapid)
        result = await tick(pool, client)
        assert result.sent == 0 and "global pause" in (result.waiting or "")
        superuser.execute("UPDATE ops.setting SET value = 'false' WHERE key = 'egress.global_pause'")
        superuser.execute("UPDATE jobs.provider SET enabled = false WHERE key = 'web-push'")
        result = await tick(pool, client)
        assert result.sent == 0 and "disabled" in (result.waiting or "")
        assert service.received == [] and ledger(mob["dsn"]) == []
        # The queued rows wait. They leave when the provider is on again.
        assert [r["state"] for r in query(mob["dsn"], "SELECT state FROM ops.outbox")] == [
            "pending",
            "pending",
        ]
        superuser.execute("UPDATE jobs.provider SET enabled = true WHERE key = 'web-push'")
        result = await tick(pool, client)
    assert result.sent == 2 and len(service.received) == 2


async def test_no_vapid_key_sends_nothing(mob: dict[str, str], vapid: push.Vapid) -> None:
    browsers = phones(mob["dsn"])
    service = PushService(vapid.private_key.public_key(), browsers)
    new_listing(mob["dsn"])
    async with worker(mob["worker"], service) as (pool, client):
        result = await push.PushTick(vapid=None)(pool, client)
    assert result.waiting == "no VAPID key" and service.received == [] and ledger(mob["dsn"]) == []


async def test_gone_target_is_removed(mob: dict[str, str], vapid: push.Vapid) -> None:
    browsers = phones(mob["dsn"])
    service = PushService(vapid.private_key.public_key(), browsers, status=410)
    new_listing(mob["dsn"])
    async with worker(mob["worker"], service) as (pool, client):
        result = await push.PushTick(vapid=vapid)(pool, client)
    assert result.dead == 2
    subs = query(mob["dsn"], "SELECT disabled_at FROM ops.push_subscription")
    assert all(s["disabled_at"] is not None for s in subs)
    assert {r["outcome"] for r in ledger(mob["dsn"])} == {"http_error"}
    # A new match queues nothing for a removed target.
    new_listing(mob["dsn"], "15 New St")
    async with worker(mob["worker"], service) as (pool, client):
        await push.PushTick(vapid=vapid)(pool, client)
    assert len(query(mob["dsn"], "SELECT id FROM ops.outbox")) == 2


async def test_429_pauses_the_provider_and_the_row_waits(mob: dict[str, str], vapid: push.Vapid) -> None:
    browsers = phones(mob["dsn"])
    service = PushService(
        vapid.private_key.public_key(), browsers, status=429, headers={"retry-after": "7200"}
    )
    new_listing(mob["dsn"])
    async with worker(mob["worker"], service) as (pool, client):
        result = await push.PushTick(vapid=vapid)(pool, client)
        # The provider is paused. The next tick sends nothing.
        again = await push.PushTick(vapid=vapid)(pool, client)
    assert len(service.received) == 1
    assert result.waiting is not None and again.sent == 0 and "paused" in (again.waiting or "")
    provider = query(
        mob["dsn"],
        "SELECT block_count, paused_until > now() + interval '1 hour' AS long"
        " FROM jobs.provider WHERE key = 'web-push'",
    )[0]
    assert provider == {"block_count": 1, "long": True}
    rows = query(
        mob["dsn"],
        "SELECT state, attempts, next_attempt_at > now() AS later,"
        " next_attempt_at > now() + interval '1 hour' AS after_pause FROM ops.outbox ORDER BY id",
    )
    assert [r["state"] for r in rows] == ["failed", "pending"]
    assert all(r["later"] for r in rows)
    # The blocked row waits for the pause (Retry-After 7200 s). The other row waits for the claim lease only.
    assert [r["after_pause"] for r in rows] == [True, False]


@pytest.mark.parametrize("auth_status", [401, 403])
async def test_403_is_a_fault_of_one_target_and_does_not_pause_the_provider(
    mob: dict[str, str], vapid: push.Vapid, auth_status: int
) -> None:
    """A stale subscription (for example one made before a key rotation) gets 401 or 403.

    The stale iPhone target is the oldest row, so it goes first in each tick. The good Android phone
    still gets each push. The provider gets no pause and no block. The second 401 or 403 in sequence
    disables the stale target.
    """
    browsers = phones(mob["dsn"])
    service = PushService(vapid.private_key.public_key(), browsers, status_by_endpoint={IPHONE: auth_status})
    new_listing(mob["dsn"], "9 New St")
    async with worker(mob["worker"], service) as (pool, client):
        first = await push.PushTick(vapid=vapid)(pool, client)
        assert (first.sent, first.dead, first.failed, first.waiting) == (1, 1, 0, None)
        # The first 401 or 403 does not disable the target. The second one in sequence does.
        subs = query(
            mob["dsn"], "SELECT endpoint, failure_count, disabled_at FROM ops.push_subscription ORDER BY id"
        )
        assert [(s["failure_count"], s["disabled_at"] is None) for s in subs] == [(1, True), (0, True)]
        new_listing(mob["dsn"], "11 New St", 800000)
        second = await push.PushTick(vapid=vapid)(pool, client)
        assert (second.sent, second.dead, second.waiting) == (1, 1, None)
        # A third match queues a push for the good phone only.
        new_listing(mob["dsn"], "13 New St", 900000)
        third = await push.PushTick(vapid=vapid)(pool, client)
        assert (third.sent, third.dead) == (1, 0)

    android = [r for r in service.received if r["endpoint"] == ANDROID]
    assert len(android) == 3
    assert len([r for r in service.received if r["endpoint"] == IPHONE]) == 2
    provider = query(
        mob["dsn"],
        "SELECT enabled, block_count, paused_until FROM jobs.provider WHERE key = 'web-push'",
    )[0]
    assert provider == {"enabled": True, "block_count": 0, "paused_until": None}
    assert query(
        mob["dsn"], "SELECT count(*) AS n FROM ops.notification WHERE kind = 'provider.disabled'"
    ) == [{"n": 0}]
    subs = query(
        mob["dsn"], "SELECT endpoint, disabled_at IS NOT NULL AS off FROM ops.push_subscription ORDER BY id"
    )
    assert [(s["endpoint"], s["off"]) for s in subs] == [(IPHONE, True), (ANDROID, False)]
    dead = query(
        mob["dsn"],
        "SELECT o.state, o.attempts, o.last_error FROM ops.outbox o"
        " WHERE (o.payload->>'subscription_id')::bigint = (SELECT id FROM ops.push_subscription"
        "  WHERE endpoint = %s) ORDER BY o.id",
        IPHONE,
    )
    assert [(r["state"], r["attempts"]) for r in dead] == [("dead", 1), ("dead", 1)]
    assert all(str(auth_status) in r["last_error"] for r in dead)


async def test_server_error_retries_later(mob: dict[str, str], vapid: push.Vapid) -> None:
    browsers = phones(mob["dsn"])
    service = PushService(vapid.private_key.public_key(), browsers, status=503)
    new_listing(mob["dsn"])
    async with worker(mob["worker"], service) as (pool, client):
        result = await push.PushTick(vapid=vapid)(pool, client)
        assert result.failed == 2
        # The rows wait for the backoff. The next tick sends nothing.
        await push.PushTick(vapid=vapid)(pool, client)
    assert len(service.received) == 2
    rows = query(mob["dsn"], "SELECT state, attempts, last_error FROM ops.outbox")
    assert {(r["state"], r["attempts"], r["last_error"]) for r in rows} == {("failed", 1, "HTTP 503.")}


async def test_target_outside_the_allowlist_is_refused_before_the_request(
    mob: dict[str, str], vapid: push.Vapid
) -> None:
    outside = Browser(OUTSIDE)
    subscribe(mob["dsn"], "mob01-anna", outside, "Unknown service")
    service = PushService(vapid.private_key.public_key(), {OUTSIDE: outside})
    new_listing(mob["dsn"])
    async with worker(mob["worker"], service) as (pool, client):
        result = await push.PushTick(vapid=vapid)(pool, client)
    assert result.dead == 1 and service.received == []
    assert [(r["host"], r["outcome"]) for r in ledger(mob["dsn"])] == [("push.mob01.invalid", "denied")]
    assert query(mob["dsn"], "SELECT disabled_at IS NOT NULL AS off FROM ops.push_subscription") == [
        {"off": True}
    ]


async def test_payload_holds_no_portal_url(mob: dict[str, str], vapid: push.Vapid) -> None:
    browsers = phones(mob["dsn"])
    service = PushService(vapid.private_key.public_key(), browsers)
    new_listing(mob["dsn"], "See photos.zillowstatic.com/fp/a.jpg")
    async with worker(mob["worker"], service) as (pool, client):
        await push.PushTick(vapid=vapid)(pool, client)
    assert len(service.received) == 2
    for r in service.received:
        text = json.dumps(r["payload"]).lower()
        for marker in ("zillowstatic.com", "cdn-redfin.com", "redfin.com", "zillow.com", "rdcpix.com"):
            assert marker not in text
        assert r["payload"]["body"] == push.GENERIC_BODY


async def test_old_push_is_not_sent(
    mob: dict[str, str], vapid: push.Vapid, superuser: psycopg.Connection
) -> None:
    browsers = phones(mob["dsn"])
    service = PushService(vapid.private_key.public_key(), browsers)
    new_listing(mob["dsn"])
    superuser.execute("UPDATE ops.setting SET value = 'true' WHERE key = 'egress.global_pause'")
    async with worker(mob["worker"], service) as (pool, client):
        await push.PushTick(vapid=vapid)(pool, client)
        superuser.execute("UPDATE ops.outbox SET created_at = now() - interval '25 hours'")
        superuser.execute("UPDATE ops.setting SET value = 'false' WHERE key = 'egress.global_pause'")
        result = await push.PushTick(vapid=vapid)(pool, client)
    assert result.dead == 2 and service.received == [] and ledger(mob["dsn"]) == []
