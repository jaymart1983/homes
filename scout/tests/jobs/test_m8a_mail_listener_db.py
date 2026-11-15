"""M8a database tests of the mail push listener. Run with scout/ops/ci/worker.sh (SCOUT_TEST_PG_URL).

Each test connects as scout_worker, so the tests also prove the grants of the worker role.
The mail server is the fake of tests/mail/test_m8a_listener_unit.py. No test sends a real push.

Covered checks of subsystem-mail.md M8a:
- A new message gives one push to each phone of the mailbox user, and to no phone of the other user.
  The push leaves at once, not at the next maintenance step.
- The open mail screen gets one event through NOTIFY on the channel scout_mail (no poll).
- "Hide sender and subject" gives only "New mail".
- A revoked key and a listener that is down give one admin alert each.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from typing import Any

import http_ece
import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from scout.api.mail_events import MailEventHub
from scout.jobs import push
from scout.mail import listener as ls
from scout.mail.health import KIND_DOWN, KIND_KEY, ListenerHealth
from scout.mail.jmap import JmapAccount, JmapClient
from tests.jobs.fakes import FakeResponse, worker_pool
from tests.mail.test_m8a_listener_unit import KEY, FakeMail

OWNER = JmapAccount(account_id="accowner", key=KEY, slot="owner")
WIFE = JmapAccount(account_id="accwife", key=KEY, slot="wife")
AUTH = b"0123456789abcdef"

SEED_SQL = """
DELETE FROM ops.outbox;
DELETE FROM ops.push_subscription;
DELETE FROM ops.mail_accounts;
DELETE FROM ops.setting WHERE key LIKE 'mail.push.hide.%%';
DELETE FROM auth.app_user WHERE username LIKE 'm8a-%%';
INSERT INTO auth.app_user (username, display_name, role)
VALUES ('m8a-owner', 'Owner', 'admin'), ('m8a-wife', 'Wife', 'member');
INSERT INTO ops.mail_accounts (account_slot, kind, user_id, address, jmap_account_id, app_secret_key)
SELECT 'owner', 'personal', id, 'owner@scoutguide.net', 'accowner', 'mail.jmap.app.owner'
  FROM auth.app_user WHERE username = 'm8a-owner';
INSERT INTO ops.mail_accounts (account_slot, kind, user_id, address, jmap_account_id, app_secret_key)
SELECT 'wife', 'personal', id, 'wife@scoutguide.net', 'accwife', 'mail.jmap.app.wife'
  FROM auth.app_user WHERE username = 'm8a-wife';
UPDATE ops.setting SET value = 'false', updated_by = 'm8a-test' WHERE key = 'egress.global_pause';
UPDATE jobs.provider SET enabled = true WHERE key = 'web-push';
"""


class Phone:
    """One browser push target with its keys."""

    def __init__(self, endpoint: str) -> None:
        self.endpoint = endpoint
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.p256dh = push.b64u(push.public_raw(self.key.public_key()))
        self.auth = push.b64u(AUTH)

    def read(self, body: bytes) -> dict[str, Any]:
        return json.loads(http_ece.decrypt(body, private_key=self.key, auth_secret=AUTH, version="aes128gcm"))


class PushService:
    """An egress fake that keeps each push body."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, bytes]] = []

    async def request(self, method: str, url: str, **kwargs: Any) -> FakeResponse:
        assert method == "POST" and kwargs["provider_key"] == "web-push"
        self.sent.append((url, kwargs["content"]))
        return FakeResponse(201)


@pytest.fixture
def world(db: dict[str, str]) -> Iterator[dict[str, Any]]:
    phones = {
        "owner": Phone("https://fcm.googleapis.com/fcm/send/m8a-owner-android"),
        "wife": Phone("https://web.push.apple.com/QGm8a-wife-iphone"),
    }
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        conn.execute(SEED_SQL)  # type: ignore[arg-type]
        ids = {}
        for slot, phone in phones.items():
            ids[slot] = conn.execute(
                "SELECT id FROM auth.app_user WHERE username = %s", (f"m8a-{slot}",)
            ).fetchone()[0]  # type: ignore[index]
            conn.execute(
                "INSERT INTO ops.push_subscription (user_id, platform, endpoint, p256dh, auth_secret)"
                " VALUES (%s, 'web', %s, %s, %s)",
                (ids[slot], phone.endpoint, phone.p256dh, phone.auth),
            )
        yield {"db": db, "ids": ids, "phones": phones, "su": conn}


def _vapid() -> push.Vapid:
    return push.Vapid(private_key=ec.generate_private_key(ec.SECP256R1()))


def test_new_mail_gives_one_push_to_the_phone_of_the_mailbox_user_at_once(world: dict[str, Any]) -> None:
    mail = FakeMail()
    service = PushService()
    wife_id = world["ids"]["wife"]

    async def run() -> list[str]:
        events: list[str] = []
        async with worker_pool(world["db"]["worker"]) as pool:
            store = ls.PgStore(pool)

            async def send_now() -> None:
                await push.send_pending(pool, service, _vapid())  # type: ignore[arg-type]

            account = ls.AccountListener(
                WIFE,
                wife_id,
                JmapClient(mail),
                None,
                store,
                ListenerHealth(store),
                send_now,  # type: ignore[arg-type]
            )
            assert (await account.step()).first
            listen = await psycopg.AsyncConnection.connect(world["db"]["worker"], autocommit=True)
            await listen.execute(f"LISTEN {ls.CHANNEL}")
            mail.deliver("Offer accepted", sender="Ann Agent")
            result = await account.step()
            assert (result.created, result.notices, result.queued) == (1, 1, 1)
            async for note in listen.notifies(timeout=5, stop_after=1):
                events.append(note.payload)
            await listen.close()
            # The same step again sends no second push.
            assert (await account.step()).queued == 0
            assert await store.load_state("wife") == mail.state
        return events

    events = asyncio.run(run())
    assert events == [str(wife_id)]
    assert [url for url, _ in service.sent] == [world["phones"]["wife"].endpoint]
    payload = world["phones"]["wife"].read(service.sent[0][1])
    assert payload == {
        "title": "Ann Agent",
        "body": "Offer accepted",
        "url": "/mail/te1",
        "tag": "mail-te1",
        "badge": 1,
    }
    rows = world["su"].execute("SELECT state, dedupe_key, user_id FROM ops.outbox").fetchall()
    assert len(rows) == 1 and rows[0][0] == "sent" and rows[0][2] == wife_id
    assert rows[0][1].startswith("push:mail:wife:m:e1:s:")


def test_hide_setting_gives_only_new_mail(world: dict[str, Any]) -> None:
    mail = FakeMail()
    service = PushService()
    wife_id = world["ids"]["wife"]
    world["su"].execute(
        "INSERT INTO ops.setting (key, value, updated_by) VALUES (%s, 'true', 'm8a-test')",
        (ls.hide_setting_key(wife_id),),
    )

    async def run() -> None:
        async with worker_pool(world["db"]["worker"]) as pool:
            store = ls.PgStore(pool)
            assert await store.hide_content(wife_id)
            assert not await store.hide_content(world["ids"]["owner"])
            client = JmapClient(mail)  # type: ignore[arg-type]
            await ls.sync_account(client, store, WIFE, wife_id)
            mail.deliver("Offer accepted", sender="Ann Agent")
            await ls.sync_account(client, store, WIFE, wife_id)
            await push.send_pending(pool, service, _vapid())  # type: ignore[arg-type]

    asyncio.run(run())
    payload = world["phones"]["wife"].read(service.sent[0][1])
    assert payload["title"] == "New mail" and payload["body"] == ""
    assert "Ann" not in json.dumps(payload) and "Offer" not in json.dumps(payload)
    stored = world["su"].execute("SELECT payload::text FROM ops.outbox").fetchone()[0]
    assert "Ann" not in stored and "Offer" not in stored


def test_admin_rule_and_health_alerts_use_the_worker_grants(world: dict[str, Any]) -> None:
    async def run() -> None:
        async with worker_pool(world["db"]["worker"]) as pool:
            store = ls.PgStore(pool)
            assert await store.is_admin(world["ids"]["owner"])
            assert not await store.is_admin(world["ids"]["wife"])
            assert await store.personal_accounts() == {
                "owner": (world["ids"]["owner"], "accowner"),
                "wife": (world["ids"]["wife"], "accwife"),
            }
            now = [0.0]
            health = ListenerHealth(store, clock=lambda: now[0], started_at="2026-11-15T00:00:00Z")
            await health.auth_failed("owner")
            await health.auth_failed("owner")
            assert [slot for slot, _ in await store.auth_marks()] == ["owner"]
            await health.failed("wife", "down")
            now[0] = 301.0
            await health.check()
            await health.check()
            await health.connected("owner")
            assert await store.auth_marks() == []

    asyncio.run(run())
    rows = (
        world["su"]
        .execute(
            "SELECT kind, severity, user_id, refs->>'slot' FROM ops.notification"
            " WHERE kind LIKE 'mail.%%' ORDER BY id"
        )
        .fetchall()
    )
    assert rows == [(KIND_KEY, "alert", None, "owner"), (KIND_DOWN, "alert", None, "wife")]


def test_build_listener_skips_an_account_with_a_different_account_id(world: dict[str, Any]) -> None:
    async def run() -> tuple[Any, Any]:
        async with worker_pool(world["db"]["worker"]) as pool:
            good = await ls.build_listener(pool, ls.ListenerSettings({"owner": OWNER, "wife": WIFE}), None)
            other = JmapAccount(account_id="accother", key=KEY, slot="owner")
            bad = await ls.build_listener(pool, ls.ListenerSettings({"owner": other}), None)
            return good, bad

    good, bad = asyncio.run(run())
    assert [a.account.slot for a in good.accounts] == ["owner", "wife"]
    assert [a.user_id for a in good.accounts] == [world["ids"]["owner"], world["ids"]["wife"]]
    assert bad is None


def test_event_hub_gives_a_notify_only_to_the_streams_of_that_user(world: dict[str, Any]) -> None:
    dsn = world["db"]["worker"]

    async def run() -> tuple[bool, bool]:
        async def connect() -> Any:
            return await psycopg.AsyncConnection.connect(dsn, autocommit=True)

        hub = MailEventHub(connect)
        mine, other = hub.subscribe(1), hub.subscribe(2)
        await asyncio.wait_for(hub.listening.wait(), 10)
        # The hub tells each stream to load one time after it connects.
        await asyncio.wait_for(mine.get(), 5)
        await asyncio.wait_for(other.get(), 5)
        async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as conn:
            await conn.execute("SELECT pg_notify(%s, '1')", (ls.CHANNEL,))
            await conn.execute("SELECT pg_notify(%s, 'not a number')", (ls.CHANNEL,))
        await asyncio.wait_for(mine.get(), 5)
        await asyncio.sleep(0.2)
        got_other = not other.empty()
        hub.unsubscribe(1, mine)
        hub.unsubscribe(2, other)
        return got_other, hub._task is None

    got_other, stopped = asyncio.run(run())
    assert not got_other and stopped
