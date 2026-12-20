"""The notification email tick against a real database (AIR-PLAN S4, scout.notify.jobs). Run with worker.sh.

Checks:
- scout.notify.send (as scout_worker) queues one mail row. The tick sends it through the egress client to the
  Cloudflare send endpoint. The row ends "sent". The ledger has one row (provider cloudflare-email).
- No settings: the tick holds the rows and sends no request.
- The global pause or a provider that is off: no request and no ledger row (E-10).
- HTTP 5xx: retry with back-off. The last attempt ends "dead". HTTP 400: "dead" at once.
- HTTP 429 pauses the provider. HTTP 401 stops the tick.
- A row older than 24 hours ends "dead" with no request. A person with no address: "dead".
- The token and the address are not in a log line or in last_error.
No test sends a real request. httpx.MockTransport is the Cloudflare API.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
from collections.abc import Iterator
from typing import Any

import httpx
import psycopg
import pytest
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from scout import notify
from scout.egress import cf_email
from scout.egress.http import EgressHttpClient
from scout.notify import jobs as notify_jobs

ACCOUNT = "fedcba9876543210fedcba9876543210"
TOKEN = "cfWorkerTestToken_abcdefghij0123456789"
SENDER = "notify@scoutguide.net"
CONFIG = cf_email.CfEmailConfig(account_id=ACCOUNT, sender=SENDER, token=TOKEN)
ORIGIN = "https://app.scoutguide.net"
TAG = secrets.token_hex(3)
ADDRESS = f"reader{TAG}@example.org"

SETUP_SQL = """
DELETE FROM ops.outbox WHERE channel = 'mail';
DELETE FROM jobs.egress_host;
UPDATE ops.setting SET value = 'false', updated_by = 'notify-test' WHERE key = 'egress.global_pause';
UPDATE jobs.provider SET enabled = true, min_gap_ms = 0, paused_until = NULL, block_count = 0
 WHERE key = 'cloudflare-email';
"""


class CloudflareMock:
    """Answers each send request with the next status of the list. Records each request."""

    def __init__(self, *statuses: int) -> None:
        self.statuses = list(statuses) or [200]
        self.received: list[dict[str, Any]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.received.append(
            {
                "url": str(request.url),
                "auth": request.headers.get("authorization"),
                "body": json.loads(request.content),
            }
        )
        status = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
        if status == 200:
            body = {
                "success": True,
                "errors": [],
                "messages": [],
                "result": {"delivered": ["x"], "queued": []},
            }
        else:
            body = {"success": False, "errors": [{"code": 10000 + status, "message": "test"}], "result": None}
        return httpx.Response(status, json=body, headers={"retry-after": "60"} if status == 429 else {})


@pytest.fixture
def mail(db: dict[str, str]) -> Iterator[dict[str, Any]]:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        conn.execute(SETUP_SQL)  # type: ignore[arg-type]
        ids = {}
        for name, username in (("reader", ADDRESS), ("plain", f"plain{TAG}")):
            row = conn.execute(
                """
                INSERT INTO auth.app_user (username, display_name, role) VALUES (%s, %s, 'member')
                ON CONFLICT (username) DO UPDATE SET display_name = EXCLUDED.display_name RETURNING id
                """,
                (username, name.title()),
            ).fetchone()
            assert row is not None
            ids[name] = int(row[0])
    yield {**db, "ids": ids}


def query(dsn: str, sql: str, *args: object) -> list[dict[str, Any]]:
    with psycopg.connect(dsn, autocommit=True) as conn:
        cur = conn.cursor(row_factory=dict_row)
        cur.execute(sql, args)  # type: ignore[arg-type]
        return cur.fetchall()


def rows(dsn: str) -> list[dict[str, Any]]:
    return query(dsn, "SELECT * FROM ops.outbox WHERE channel = 'mail' ORDER BY id")


def ledger(dsn: str) -> list[dict[str, Any]]:
    return query(dsn, "SELECT provider_key, host, outcome, status_code FROM jobs.request_log ORDER BY id")


async def _queue(dsn: str, user_id: int, key: str) -> None:
    pool = AsyncConnectionPool(dsn, kwargs={"autocommit": True}, min_size=1, max_size=1, open=False)
    await pool.open(wait=True, timeout=30)
    try:
        async with pool.connection() as conn:
            await notify.send(
                conn,
                user_id=user_id,
                kind="file.review_requested",
                title="Review: Boise house",
                body="Anna asks you to review this File.",
                link="/?file=12",
                dedupe_key=key,
            )
    finally:
        await pool.close()


def queue(mail: dict[str, Any], who: str = "reader", key: str | None = None) -> None:
    asyncio.run(_queue(mail["worker"], mail["ids"][who], key or f"k-{secrets.token_hex(4)}"))


def tick(
    mail: dict[str, Any], service: CloudflareMock | None, config: cf_email.CfEmailConfig | None = CONFIG
):
    async def run() -> notify_jobs.EmailResult:
        pool = AsyncConnectionPool(
            mail["worker"], kwargs={"autocommit": True}, min_size=1, max_size=4, open=False
        )
        await pool.open(wait=True, timeout=30)
        client = EgressHttpClient(
            pool, container="worker", transport=httpx.MockTransport(service or CloudflareMock())
        )
        try:
            return await notify_jobs.send_pending(pool, client, config, origin=ORIGIN)
        finally:
            await client.aclose()
            await pool.close()

    return asyncio.run(run())


def test_one_email_goes_to_the_send_endpoint(mail: dict[str, Any], caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    queue(mail)
    queue(mail, key="same")
    queue(mail, key="same")
    assert len(rows(mail["dsn"])) == 2
    assert all("@" not in json.dumps(r["payload"]) for r in rows(mail["dsn"]))
    service = CloudflareMock(200)
    result = tick(mail, service)
    assert result.sent == 2 and result.failed == 0 and result.dead == 0
    first = service.received[0]
    assert first["url"] == f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT}/email/sending/send"
    assert first["auth"] == f"Bearer {TOKEN}"
    assert first["body"] == {
        "to": ADDRESS,
        "from": SENDER,
        "subject": "Review: Boise house",
        "text": f"Anna asks you to review this File.\n\nOpen in Homes: {ORIGIN}/?file=12\n",
    }
    assert [(r["state"], r["attempts"]) for r in rows(mail["dsn"])] == [("sent", 1), ("sent", 1)]
    assert (
        ledger(mail["dsn"])
        == [
            {
                "provider_key": "cloudflare-email",
                "host": "api.cloudflare.com",
                "outcome": "ok",
                "status_code": 200,
            }
        ]
        * 2
    )
    # A second tick sends nothing.
    assert tick(mail, service).sent == 0 and len(service.received) == 2
    assert TOKEN not in caplog.text and ADDRESS not in caplog.text


def test_no_settings_hold_the_rows(mail: dict[str, Any]) -> None:
    queue(mail)
    service = CloudflareMock(200)
    result = tick(mail, service, config=None)
    assert result.waiting == "no email settings" and service.received == []
    assert [(r["state"], r["attempts"]) for r in rows(mail["dsn"])] == [("pending", 0)]


@pytest.mark.parametrize("switch", ["pause", "off"])
def test_pause_or_off_sends_nothing_and_writes_no_ledger_row(mail: dict[str, Any], switch: str) -> None:
    with psycopg.connect(mail["dsn"], autocommit=True) as conn:
        if switch == "pause":
            conn.execute("UPDATE ops.setting SET value = 'true' WHERE key = 'egress.global_pause'")
        else:
            conn.execute("UPDATE jobs.provider SET enabled = false WHERE key = 'cloudflare-email'")
    queue(mail)
    service = CloudflareMock(200)
    result = tick(mail, service)
    assert result.sent == 0 and result.waiting and service.received == []
    assert ledger(mail["dsn"]) == []
    assert rows(mail["dsn"])[0]["state"] == "pending"


def test_server_errors_retry_then_end_dead(mail: dict[str, Any]) -> None:
    queue(mail)
    result = tick(mail, CloudflareMock(500))
    assert result.failed == 1
    row = rows(mail["dsn"])[0]
    assert row["state"] == "failed" and row["attempts"] == 1 and "HTTP 500" in row["last_error"]
    assert TOKEN not in row["last_error"] and ADDRESS not in row["last_error"]
    # The back-off holds the row.
    assert tick(mail, CloudflareMock(500)).failed == 0
    with psycopg.connect(mail["dsn"], autocommit=True) as conn:
        conn.execute(
            "UPDATE ops.outbox SET attempts = %s, next_attempt_at = now() WHERE channel = 'mail'",
            (notify_jobs.MAX_ATTEMPTS - 1,),
        )
    assert tick(mail, CloudflareMock(503)).dead == 1
    assert rows(mail["dsn"])[0]["state"] == "dead"


def test_a_bad_request_ends_dead_at_once(mail: dict[str, Any]) -> None:
    queue(mail)
    assert tick(mail, CloudflareMock(400)).dead == 1
    assert rows(mail["dsn"])[0]["state"] == "dead"


def test_throttle_pauses_the_provider(mail: dict[str, Any]) -> None:
    queue(mail)
    queue(mail)
    service = CloudflareMock(429)
    result = tick(mail, service)
    assert result.failed == 1 and len(service.received) == 1
    provider = query(
        mail["dsn"], "SELECT paused_until > now() AS paused FROM jobs.provider WHERE key = 'cloudflare-email'"
    )
    assert provider == [{"paused": True}]
    assert [r["state"] for r in rows(mail["dsn"])] == ["failed", "pending"]


def test_a_refused_token_stops_the_tick(mail: dict[str, Any], caplog: pytest.LogCaptureFixture) -> None:
    queue(mail)
    queue(mail)
    service = CloudflareMock(401)
    result = tick(mail, service)
    assert len(service.received) == 1 and result.failed == 1
    assert "HTTP 401" in caplog.text and TOKEN not in caplog.text


def test_old_rows_and_rows_with_no_address_end_dead(mail: dict[str, Any]) -> None:
    queue(mail)
    with psycopg.connect(mail["dsn"], autocommit=True) as conn:
        conn.execute("UPDATE ops.outbox SET created_at = now() - interval '25 hours' WHERE channel = 'mail'")
        # A mail row for the person with no address (the address was removed after the queue step).
        conn.execute(
            """
            INSERT INTO ops.outbox (channel, user_id, payload, dedupe_key)
            VALUES ('mail', %s, '{"source": "notify", "subject": "S", "body": "B", "link": "/"}', %s)
            """,
            (mail["ids"]["plain"], f"noaddr-{TAG}-{secrets.token_hex(3)}"),
        )
    service = CloudflareMock(200)
    result = tick(mail, service)
    assert result.dead == 2 and service.received == []
    errors = sorted(r["last_error"] for r in rows(mail["dsn"]))
    assert errors == ["The email is older than 24 hours.", "The person has no email address."]


def test_notify_send_skips_email_with_no_address(mail: dict[str, Any]) -> None:
    queue(mail, who="plain")
    assert rows(mail["dsn"]) == []
