"""Ingest job tests (work package M3, design subsystem-mail.md section 13, row M3).

The tests run the real run_ingest() as the role scout_worker on the test database. The R2 side is the
real R2Store on a fake S3 API. The mail server is a fake that keeps each stored message, so each test
counts the copies of each message. Each acceptance check of the M3 row has one test with its text.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import psycopg
import pytest

from scout.egress.mail_jmap import MAX_IMPORT_UPLOAD_BYTES, JmapTransport
from scout.mail.ingest import IngestConfig, IngestResult, JmapMailbox, run_ingest
from scout.mail.jmap import JmapAccount, JmapClient
from scout.mail.r2 import R2Store
from tests.jobs.fakes import worker_pool
from tests.mail.ingest_fakes import ACCOUNT_ID, BUCKET, FakeMailServer, FakeR2, make_key, make_message
from tests.mail.test_ingest_jmap import MiniJmap

T0 = datetime(2026, 11, 14, 19, 0, 0, tzinfo=UTC)
OWNER = "owner@scoutguide.net"
ALERTS = "alerts@scoutguide.net"
CF_FAIL = (
    "mx.cloudflare.net; dkim=fail; dmarc=fail header.from=example.org; spf=fail smtp.mailfrom=example.org"
)
CF_PORTAL = "mx.cloudflare.net; dkim=pass; dmarc=pass header.from=portal.example; spf=pass"


class Kill(BaseException):
    """A forced stop of the worker process. No handler of the run catches it."""


class Env:
    """One test setup: the bucket, the mail server, a clock and the database."""

    def __init__(self, db: dict[str, str]) -> None:
        self.db = db
        self.r2 = FakeR2()
        self.mail = FakeMailServer()
        # A test can give the real JmapMailbox here. The default is the fake mail server.
        self.mailbox: Any = None
        self.clock = T0
        self.store = R2Store(
            self.r2,
            account_id=ACCOUNT_ID,
            bucket=BUCKET,
            access_key_id="testaccesskeyid0123",
            secret_access_key="test-secret-not-real",
            now=lambda: self.clock,
        )
        with psycopg.connect(db["dsn"], autocommit=True) as conn:
            conn.execute("DELETE FROM ops.mail_ingest")
            conn.execute("DELETE FROM ops.mail_alert_sender")
            conn.execute("DELETE FROM ops.mail_accounts")
            conn.execute(
                "UPDATE ops.mail_ingest_state SET last_run_at = NULL, last_list_ok_at = NULL,"
                " objects_listed = NULL, last_error = NULL, last_daily_check_on = NULL,"
                " list_fail_since = NULL"
            )

    def put(self, n: int, *, to: str = OWNER, mail_from: str = "pat@example.org", **kw: Any) -> str:
        key = make_key(n)
        self.r2.put(key, make_message(n, to=to, **kw), mail_from=mail_from, rcpt_to=to)
        return key

    def sql(self, query: str, *args: Any) -> list[tuple]:
        with psycopg.connect(self.db["dsn"], autocommit=True) as conn:
            return conn.execute(query, args).fetchall()  # type: ignore[arg-type]

    def statuses(self) -> dict[str, int]:
        return dict(self.sql("SELECT status, count(*) FROM ops.mail_ingest GROUP BY status"))

    def advance(self, seconds: float) -> None:
        self.clock += timedelta(seconds=seconds)

    async def arun(
        self, pool: Any, hook: Callable[[str, str], Awaitable[None]] | None = None, **cfg: Any
    ) -> IngestResult:
        return await run_ingest(
            pool,
            self.store,
            self.mail,
            self.mailbox or self.mail,
            config=IngestConfig(**cfg),
            now=lambda: self.clock,
            hook=hook,
        )

    def run(self, hook: Callable[[str, str], Awaitable[None]] | None = None, **cfg: Any) -> IngestResult:
        async def go() -> IngestResult:
            async with worker_pool(self.db["worker"]) as pool:
                return await self.arun(pool, hook, **cfg)

        return asyncio.run(go())


@pytest.fixture
def env(db: dict[str, str]) -> Env:
    return Env(db)


# Acceptance checks of the M3 row -------------------------------------------------------------------


def test_100_messages_give_100_delivered_and_0_duplicates_after_two_runs(env: Env) -> None:
    keys = [env.put(n) for n in range(100)]
    first = env.run()
    second = env.run()
    assert first.delivered == 100 and first.listed == 100
    assert (second.delivered, second.listed, second.found) == (0, 0, 0)
    assert env.mail.copies() == {key: 1 for key in keys}
    assert env.statuses() == {"delivered": 100}
    assert env.r2.objects == {}
    assert env.sql("SELECT count(*) FROM ops.mail_ingest WHERE object_deleted_at IS NULL") == [(0,)]


def test_two_runs_at_the_same_time_give_0_duplicates_and_the_second_stops_at_the_lock(env: Env) -> None:
    keys = [env.put(n) for n in range(30)]

    async def go() -> tuple[IngestResult, IngestResult]:
        async with worker_pool(env.db["worker"]) as pool:
            inside = asyncio.Event()
            release = asyncio.Event()

            async def hook(point: str, key: str) -> None:
                if point == "before_delivery" and not inside.is_set():
                    inside.set()
                    await release.wait()

            first = asyncio.create_task(env.arun(pool, hook))
            await inside.wait()
            second = await env.arun(pool)
            release.set()
            return await first, second

    first, second = asyncio.run(go())
    assert second.locked_out and second.delivered == 0
    assert not first.locked_out and first.delivered == 30
    assert env.mail.copies() == {key: 1 for key in keys}
    # The lock is free after the run.
    assert env.run().locked_out is False


def test_forced_stop_after_the_250_reply_and_before_the_status_write_gives_0_duplicates(env: Env) -> None:
    keys = [env.put(n) for n in range(3)]

    async def hook(point: str, key: str) -> None:
        if point == "after_delivery" and key == keys[1]:
            raise Kill

    with pytest.raises(Kill):
        env.run(hook)
    # The server has the second message, but the row still says delivering. The object is in R2.
    assert env.sql("SELECT status FROM ops.mail_ingest WHERE r2_key = %s", keys[1]) == [("delivering",)]
    assert keys[1] in env.r2.objects and env.mail.copies()[keys[1]] == 1

    # A run inside the grace time does not touch the message.
    env.advance(10)
    early = env.run()
    assert early.waiting == 1 and early.delivered == 1
    env.advance(200)
    late = env.run()
    assert late.found == 1 and late.delivered == 0
    assert env.mail.copies() == {key: 1 for key in keys}
    assert env.statuses() == {"delivered": 3}
    assert env.sql("SELECT delivery FROM ops.mail_ingest WHERE r2_key = %s", keys[1]) == [("found",)]
    assert env.r2.objects == {}


def test_forced_stop_before_the_delivery_delivers_one_copy_on_a_later_run(env: Env) -> None:
    key = env.put(1)

    async def hook(point: str, key_: str) -> None:
        if point == "before_delivery":
            raise Kill

    with pytest.raises(Kill):
        env.run(hook)
    assert env.mail.messages == []
    env.advance(200)
    assert env.run().delivered == 1
    assert env.mail.copies() == {key: 1}


def test_1200_objects_in_more_than_one_list_page_all_arrive(env: Env) -> None:
    keys = [env.put(n) for n in range(1200)]
    result = env.run()
    assert env.r2.list_pages == 2
    assert result.listed == 1200 and result.delivered == 1200 and not result.stopped_early
    assert env.mail.copies() == {key: 1 for key in keys}
    assert env.r2.objects == {}


def test_5xx_reply_puts_the_message_into_held_with_a_push_alert_and_no_second_delivery(env: Env) -> None:
    key = env.put(1)
    env.mail.mode = "reject"
    result = env.run()
    assert result.held == 1 and result.delivered == 0
    (stored,) = env.mail.messages
    assert stored.mailbox == "Held" and stored.recipient == "owner"
    assert stored.header("X-Scout-R2-Key") == [key]
    assert env.sql("SELECT status, delivery, last_error FROM ops.mail_ingest") == [
        ("held", "import", "permanent at rcpt: 550 no such user")
    ]
    # The alert goes to the admin users. scout.jobs.alerts.push_alerts() sends each alert as a push.
    assert env.sql("SELECT user_id, kind, severity, title, link FROM ops.notification") == [
        (None, "mail.held", "alert", "1 message held. Open Held.", "/mail")
    ]
    assert env.r2.objects == {}

    env.mail.mode = "ok"
    calls = env.mail.smtp_calls
    again = env.run()
    assert (again.delivered, again.held, again.listed) == (0, 0, 0)
    assert env.mail.smtp_calls == calls and len(env.mail.messages) == 1
    assert env.sql("SELECT count(*) FROM ops.notification") == [(1,)]


def test_held_alert_becomes_a_push_message(env: Env, superuser_user: int) -> None:
    from scout.jobs.alerts import push_alerts

    env.put(1)
    env.mail.mode = "reject"
    env.run()

    async def go() -> int:
        async with worker_pool(env.db["worker"]) as pool:
            return await push_alerts(pool)

    assert asyncio.run(go()) == 1
    assert env.sql("SELECT payload->>'title' FROM ops.outbox WHERE channel = 'push'") == [
        ("1 message held. Open Held.",)
    ]


def test_mail_stopped_for_2_hours_then_20_messages_arrive_and_no_object_remains(env: Env) -> None:
    keys = [env.put(n) for n in range(20)]
    env.mail.mode = "down"
    for _ in range(240):  # 2 hours, one run each 30 seconds
        result = env.run()
        env.advance(30)
        assert result.delivered == 0 and result.pending == 20
    assert env.mail.messages == [] and len(env.r2.objects) == 20
    assert env.statuses() == {"pending": 20}
    env.mail.mode = "ok"
    result = env.run()
    assert result.delivered == 20
    assert env.mail.copies() == {key: 1 for key in keys}
    assert env.r2.objects == {}
    assert env.sql("SELECT min(attempts), max(attempts) FROM ops.mail_ingest") == [(241, 241)]
    assert env.sql("SELECT count(*) FROM ops.notification") == [(0,)]


def test_forged_edge_header_with_a_real_dmarc_failure_goes_to_junk(env: Env) -> None:
    # The mail server files a message with dmarc=fail into Junk (spam rule LOCAL_SCOUT_EDGE of M1, CI check
    # M-R of scout/ops/ci/mail.sh). This test proves that the delivered message has only the true verdict.
    env.put(
        1,
        auth=CF_FAIL,
        extra_headers=(
            "X-Scout-Edge: spf=pass; dkim=pass; dmarc=pass; alert=none",
            "x-scout-edge: dmarc=pass",
        ),
    )
    env.run()
    (stored,) = env.mail.messages
    assert stored.header("X-Scout-Edge") == ["spf=fail; dkim=fail; dmarc=fail; alert=none"]
    assert b"dmarc=pass" not in stored.data
    assert env.sql("SELECT edge_verdict FROM ops.mail_ingest") == [
        ("spf=fail; dkim=fail; dmarc=fail; alert=none",)
    ]


def test_second_authentication_results_header_from_the_sender_changes_no_verdict(env: Env) -> None:
    env.put(
        1,
        auth=CF_FAIL,
        extra_headers=("Authentication-Results: mx.cloudflare.net; dmarc=pass; spf=pass; dkim=pass",),
    )
    env.put(2, auth=None, extra_headers=("Authentication-Results: mx.example.org; dmarc=pass",))
    env.run()
    first, second = env.mail.messages
    assert first.header("X-Scout-Edge") == ["spf=fail; dkim=fail; dmarc=fail; alert=none"]
    assert second.header("X-Scout-Edge") == ["verdict=none; alert=none"]


def test_forged_alert_from_a_non_portal_sender_goes_to_quarantine(env: Env) -> None:
    # The Sieve script scout-quarantine of alerts@ files alert=quarantine into Quarantine (M1).
    env.sql(
        "INSERT INTO ops.mail_alert_sender (domain, portal)"
        " VALUES ('portal.example', 'Test portal') RETURNING 1"
    )
    env.put(1, to=ALERTS, sender="news@portal.example", auth=CF_PORTAL)
    env.put(
        2, to=ALERTS, sender="news@evil.example", auth=CF_PORTAL.replace("portal.example", "evil.example")
    )
    env.put(3, to=ALERTS, sender="news@portal.example", auth=CF_FAIL)
    env.put(4, to=ALERTS, sender="news@portal.example", auth=None)
    env.put(5, to="Alerts+zip84101@ScoutGuide.net", sender="news@evil.example", auth=CF_PORTAL)
    env.put(6, to=OWNER, sender="news@evil.example", auth=CF_PORTAL)
    env.run()
    alerts = [m.header("X-Scout-Edge")[0].rsplit("alert=", 1)[1] for m in env.mail.messages]
    assert alerts == ["allowed", "quarantine", "quarantine", "quarantine", "quarantine", "none"]
    assert env.mail.messages[4].recipient == "Alerts+zip84101@ScoutGuide.net"


# More rules -----------------------------------------------------------------------------------------


def test_envelope_comes_from_the_object_metadata(env: Env) -> None:
    env.r2.put(make_key(1), make_message(1), mail_from="<>", rcpt_to="Owner+Tag@scoutguide.net")
    env.run()
    (stored,) = env.mail.messages
    assert (stored.sender, stored.recipient) == ("<>", "Owner+Tag@scoutguide.net")
    assert env.sql(
        "SELECT envelope_sender, envelope_recipient, message_id, size_bytes > 0 FROM ops.mail_ingest"
    ) == [("<>", "Owner+Tag@scoutguide.net", "<m3-1@example.org>", True)]


def test_lost_reply_keeps_delivering_and_the_dedupe_check_finds_the_message(env: Env) -> None:
    key = env.put(1)
    env.mail.mode = "lost"
    assert env.run().waiting == 1
    assert env.statuses() == {"delivering": 1} and key in env.r2.objects
    env.mail.mode = "ok"
    env.advance(30)
    assert env.run().waiting == 1 and env.mail.find_calls == 0
    env.advance(120)
    assert env.run().found == 1
    assert env.mail.copies() == {key: 1} and env.r2.objects == {}


def test_dropped_message_is_delivered_again_after_the_dedupe_check(env: Env) -> None:
    key = env.put(1)
    env.mail.mode = "drop"
    env.run()
    env.mail.mode = "ok"
    env.advance(120)
    result = env.run()
    assert result.delivered == 1 and env.mail.find_calls == 1
    assert env.mail.copies() == {key: 1}


def test_failed_dedupe_check_stops_the_work_on_that_message_only(env: Env) -> None:
    first = env.put(1)
    env.mail.mode = "lost"
    env.run()
    env.mail.mode = "ok"
    env.mail.find_fails = True
    second = env.put(2)
    env.advance(120)
    result = env.run()
    assert result.failed == 1 and result.delivered == 1
    assert env.mail.copies() == {first: 1, second: 1}
    assert env.sql("SELECT status, last_error FROM ops.mail_ingest WHERE r2_key = %s", first) == [
        ("delivering", "error: RuntimeError")
    ]
    env.mail.find_fails = False
    assert env.run().found == 1


def test_failed_held_import_keeps_the_object_and_tries_the_import_again_each_hour(env: Env) -> None:
    key = env.put(1)
    env.mail.mode = "reject"
    env.mail.import_fails = True
    assert env.run().held_failed == 1
    assert env.statuses() == {"held_failed": 1} and key in env.r2.objects
    assert env.sql("SELECT kind FROM ops.notification") == [("mail.held_failed",)]
    # Inside the hour: no SMTP and no import.
    env.mail.mode = "ok"
    env.mail.import_fails = False
    calls = env.mail.smtp_calls
    env.advance(600)
    env.run()
    assert env.mail.messages == [] and env.mail.smtp_calls == calls
    # After the hour: the import only. SMTP is never tried again after a 5xx reply.
    env.advance(3600)
    result = env.run()
    assert result.held == 1 and env.mail.smtp_calls == calls
    assert [m.mailbox for m in env.mail.messages] == ["Held"]
    assert env.statuses() == {"held": 1} and env.r2.objects == {}
    assert sorted(k for (k,) in env.sql("SELECT kind FROM ops.notification")) == [
        "mail.held",
        "mail.held_failed",
    ]


def test_25_mib_message_with_a_5xx_reply_ends_in_status_held(env: Env) -> None:
    # Review finding: Cloudflare accepts 25 MiB. The Held import uses the real JmapMailbox and the real
    # JmapTransport here, so the upload limit of the transport is part of the test.
    server = MiniJmap()
    key_of = {f"API_testkey_{slot}_0123": f"key-a-{slot}" for slot in ("owner", "wife", "alerts", "scout")}

    async def handler(request: httpx.Request) -> httpx.Response:
        key = key_of[request.headers["authorization"].removeprefix("Bearer ")]
        if request.url.path.startswith("/jmap/upload/"):
            account = request.url.path.split("/")[3]
            return httpx.Response(
                200,
                json=await server.upload(
                    key,
                    account,
                    request.headers["content-type"],
                    request.content,
                    max_bytes=MAX_IMPORT_UPLOAD_BYTES,
                ),
            )
        assert request.url.path == "/jmap/"
        return httpx.Response(200, json=await server.post(key, json.loads(request.content)))

    transport = JmapTransport("http://172.30.240.18:8080/jmap/", transport=httpx.MockTransport(handler))
    accounts = {
        slot: JmapAccount(account_id=f"a-{slot}", key=f"API_testkey_{slot}_0123", slot=slot)
        for slot in ("owner", "wife", "alerts", "scout")
    }
    env.mailbox = JmapMailbox(JmapClient(transport), accounts)
    size = 25 * 1024 * 1024
    message = make_message(1, body=b"x" * (size - len(make_message(1, body=b""))))
    assert len(message) == size
    env.r2.put(make_key(1), message, rcpt_to=OWNER)
    env.mail.mode = "reject"
    result = env.run()
    assert (result.held, result.held_failed) == (1, 0)
    assert env.sql("SELECT status, delivery, size_bytes FROM ops.mail_ingest") == [("held", "import", size)]
    assert env.r2.objects == {}
    (held,) = server.emails["a-owner"]
    assert held["data"].endswith(message) and len(held["data"]) > size
    assert server.mailboxes["a-owner"][held["mb"]] == "Held"
    assert env.sql("SELECT kind FROM ops.notification") == [("mail.held",)]


def test_object_with_no_valid_recipient_goes_to_held_of_the_owner(env: Env) -> None:
    env.r2.put(make_key(1), make_message(1), rcpt_to="owner@scoutguide.net")
    data, meta = env.r2.objects[make_key(1)]
    env.r2.objects[make_key(1)] = (data, {k: v for k, v in meta.items() if k != "rcpt-to"})
    result = env.run()
    assert result.held == 1 and env.mail.smtp_calls == 0
    assert (env.mail.messages[0].mailbox, env.mail.messages[0].recipient) == ("Held", "owner")


def test_held_message_goes_to_the_account_of_the_recipient(env: Env) -> None:
    env.sql(
        """
        INSERT INTO ops.mail_accounts (account_slot, kind, user_id, address, jmap_account_id, app_secret_key)
        VALUES ('alerts', 'shared_alerts', NULL, 'alerts@scoutguide.net', 'c', 'mail.jmap.app.alerts')
        RETURNING 1
        """
    )
    env.put(1, to="alerts+x@scoutguide.net")
    env.put(2, to="postmaster@scoutguide.net")
    env.mail.mode = "reject"
    env.run()
    assert [m.recipient for m in env.mail.messages] == ["alerts", "owner"]


def test_failed_object_delete_is_done_at_the_next_run_with_no_second_delivery(env: Env) -> None:
    key = env.put(1)
    env.r2.fail_delete = True
    assert env.run().delivered == 1
    assert key in env.r2.objects
    assert env.sql("SELECT status, object_deleted_at FROM ops.mail_ingest") == [("delivered", None)]
    env.r2.fail_delete = False
    result = env.run()
    assert (result.cleaned, result.delivered) == (1, 0)
    assert env.r2.objects == {} and env.mail.copies() == {key: 1}


def test_temporary_refusal_keeps_the_object(env: Env) -> None:
    key = env.put(1)
    env.mail.mode = "tempfail"
    assert env.run().pending == 1
    assert env.sql("SELECT status, last_error FROM ops.mail_ingest") == [
        ("pending", "temporary at end: 451 try again later")
    ]
    assert key in env.r2.objects


def test_r2_outage_writes_the_state_and_an_alert_after_one_hour(env: Env) -> None:
    env.put(1)
    env.run()
    env.put(2)
    env.r2.down = True
    result = env.run()
    assert result.error and result.delivered == 0
    assert env.sql("SELECT last_error IS NOT NULL, last_list_ok_at FROM ops.mail_ingest_state") == [
        (True, T0)
    ]
    assert env.sql("SELECT count(*) FROM ops.notification") == [(0,)]
    env.advance(3700)
    env.run()
    env.run()
    assert env.sql("SELECT kind FROM ops.notification") == [("mail.ingest_stalled",)]
    env.r2.down = False
    assert env.run().delivered == 1
    assert env.sql("SELECT last_error, objects_listed FROM ops.mail_ingest_state") == [(None, 1)]


def test_job_that_never_listed_r2_writes_the_stalled_alert_after_one_hour(env: Env) -> None:
    # Review finding: last_list_ok_at is NULL for a job with a wrong host, a provider that is off or a
    # pause. The time of the first failed run then counts.
    env.put(1)
    env.r2.down = True
    assert env.run().error
    assert env.sql("SELECT last_list_ok_at, list_fail_since FROM ops.mail_ingest_state") == [(None, T0)]
    env.advance(3500)
    env.run()
    assert env.sql("SELECT count(*) FROM ops.notification") == [(0,)]
    assert env.sql("SELECT list_fail_since FROM ops.mail_ingest_state") == [(T0,)]
    env.advance(200)
    env.run()
    env.run()
    assert env.sql("SELECT kind, severity FROM ops.notification") == [("mail.ingest_stalled", "alert")]
    env.r2.down = False
    assert env.run().delivered == 1
    assert env.sql("SELECT list_fail_since, last_error FROM ops.mail_ingest_state") == [(None, None)]


def test_refused_r2_token_writes_one_alert_each_day(env: Env) -> None:
    env.r2.status = 403
    env.run()
    env.run()
    assert env.sql("SELECT kind, severity FROM ops.notification") == [("mail.ingest_auth", "alert")]
    text = str(env.sql("SELECT last_error FROM ops.mail_ingest_state"))
    assert "403" in text and "test-secret" not in text


def test_object_that_differs_from_its_listed_size_is_not_delivered(env: Env) -> None:
    key = env.put(1)
    data, meta = env.r2.objects[key]
    env.r2.objects[key] = (data, dict(meta, **{"raw-size": str(len(data) + 5)}))
    result = env.run()
    assert result.error and env.mail.messages == [] and key in env.r2.objects


def test_foreign_key_in_the_bucket_is_not_delivered_and_not_deleted(env: Env) -> None:
    env.r2.objects["inbound/readme.txt"] = (b"x", {})
    env.put(1)
    result = env.run()
    assert (result.foreign, result.delivered) == (1, 1)
    assert list(env.r2.objects) == ["inbound/readme.txt"]


def test_daily_check_writes_one_alert_for_old_objects(env: Env) -> None:
    env.put(1)
    env.mail.mode = "down"
    env.run()
    assert env.sql("SELECT count(*) FROM ops.notification") == [(0,)]
    env.advance(3 * 86400)
    env.run()
    env.run()
    assert env.sql("SELECT kind, title FROM ops.notification") == [
        ("mail.object_old", "1 mail objects wait in R2 for more than 2 days")
    ]
    env.advance(86400)
    env.run()
    assert env.sql("SELECT count(*) FROM ops.notification") == [(2,)]


def test_run_budget_stops_the_run_and_the_next_run_continues(env: Env) -> None:
    keys = [env.put(n) for n in range(5)]
    first = env.run(run_budget_s=-1.0)
    assert first.stopped_early and first.delivered == 0
    assert env.run().delivered == 5
    assert env.mail.copies() == {key: 1 for key in keys}


def test_the_explorer_reads_the_tables_and_query_data_does_not(env: Env) -> None:
    rows = env.sql(
        """
        SELECT t, has_table_privilege('scout_explorer', t, 'SELECT'),
               has_table_privilege('scout_readonly', t, 'SELECT'),
               has_table_privilege('scout_explorer', t, 'INSERT, UPDATE, DELETE')
          FROM unnest(ARRAY['ops.mail_ingest', 'ops.mail_alert_sender', 'ops.mail_ingest_state']) AS t
         ORDER BY t
        """
    )
    assert rows == [
        ("ops.mail_alert_sender", True, False, False),
        ("ops.mail_ingest", True, False, False),
        ("ops.mail_ingest_state", True, False, False),
    ]
    assert env.sql(
        "SELECT enabled, hosts, egress_class FROM jobs.provider WHERE key = 'r2-mail-inbound'"
    ) == [(False, [], "mail")]


@pytest.fixture
def superuser_user(db: dict[str, str]) -> int:
    """One admin user with one web push target."""
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        conn.execute("DELETE FROM ops.outbox")
        conn.execute("DELETE FROM ops.push_subscription")
        row = conn.execute(
            """
            INSERT INTO auth.app_user (username, display_name, role)
            VALUES ('m3-admin', 'M3 admin', 'admin')
            ON CONFLICT (username) DO UPDATE SET role = 'admin' RETURNING id
            """
        ).fetchone()
        assert row is not None
        conn.execute(
            """
            INSERT INTO ops.push_subscription (user_id, platform, endpoint, p256dh, auth_secret)
            VALUES (%s, 'web', 'https://web.push.apple.com/m3-test', 'k', 'a')
            """,
            (row[0],),
        )
        return int(row[0])
