"""Database tests of the egress client (work package L3).

Acceptance checks (PLAN.md section 13.3 row L3, subsystem-listings.md section 11 row L3):
- E-1 and P1: a request to each denied domain fails before DNS and writes a "denied" row.
  A host outside the allowlist fails. The allowlist test uses neutral .invalid hosts.
- Path-prefix refusal (subsystem-property-context.md PC-4).
- Per-host advisory lock and gap: two processes keep the gap for one host.
- SDK transport test (PLAN.md section 6.2): the Anthropic SDK, the Web Push library and the S3 client
  each write one jobs.request_log row for each call.
- The key does not appear in any log line or ledger row (test with a fake key).
- The allowlist has img.scoutguide.net (class photo, signed path only) and the Web Push hosts.
- Class licensed_api sends one request at a time to a host: the next request starts after the response.
- The money guard: a paid provider sends no request with no run id, except the free openapi.json.
- GuardedExchange: the budget and the block rule for an SDK adapter.

Rules of these tests:
- No test sends a request to the network. Allowed requests go to an httpx.MockTransport.
- The denied-domain test uses the real transport. A patched getaddrinfo proves that no DNS query occurs.
- Each test connects as scout_worker, so the tests also prove the grants of the worker role.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import os
import socket
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from scout.egress.allowlist import EgressDenied
from scout.egress.budget import BudgetedClient, BudgetExceeded
from scout.egress.deny import EGRESS_DENIED_DOMAINS
from scout.egress.http import (
    GAP_LOCK_NS,
    EgressBusy,
    EgressHttpClient,
    EgressNetworkError,
    EgressTimeout,
)
from scout.egress.sdk import GuardedExchange, SyncEgress, async_transport, attach_botocore, requests_session
from scout.ingest.provider_state import GlobalPauseOn, ProviderDisabled, ProviderPaused

PROVIDER = "l3-test"
HOST = "neutral.l3.invalid"
HOST2 = "neutral2.l3.invalid"
# The provider row of class licensed_api (SQL parameter, not a literal in the SQL text).
LICENSED = "l3-anthropic"
FAKE_KEY = "fake-key-L3-" + "7f3a9c1e5b"
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}

L3_SQL = f"""
DELETE FROM jobs.egress_host;
DELETE FROM jobs.provider_usage;
UPDATE ops.setting SET value = 'false', updated_by = 'l3-test' WHERE key = 'egress.global_pause';
INSERT INTO jobs.provider (key, name) VALUES
  ('{PROVIDER}', 'L3 test provider'),
  ('l3-arcgis', 'L3 path prefix provider'),
  ('l3-anthropic', 'L3 SDK test, Anthropic'),
  ('l3-r2', 'L3 SDK test, S3 client')
ON CONFLICT (key) DO NOTHING;
UPDATE jobs.provider SET enabled = true, egress_class = 'open_data', hosts = '{{{HOST},{HOST2}}}',
       path_prefixes = '{{}}', min_gap_ms = 0, paused_until = NULL
 WHERE key = '{PROVIDER}';
UPDATE jobs.provider SET enabled = true, egress_class = 'open_data', hosts = '{{services1.l3.invalid}}',
       path_prefixes = '{{/99lidPhWCzftIe9K/,/WHM6qC35aMtyAAlN/}}', min_gap_ms = 0
 WHERE key = 'l3-arcgis';
UPDATE jobs.provider SET enabled = true, egress_class = 'licensed_api', hosts = '{{api.l3.invalid}}',
       min_gap_ms = 0
 WHERE key = 'l3-anthropic';
UPDATE jobs.provider SET enabled = true, egress_class = 'mail', hosts = '{{r2.l3.invalid}}',
       path_prefixes = '{{/scout-mail-inbound/}}', min_gap_ms = 0
 WHERE key = 'l3-r2';
UPDATE jobs.provider SET enabled = true, min_gap_ms = 0 WHERE key IN ('web-push', 'img-proxy-keep');
"""

Handler = Callable[[httpx.Request], Awaitable[httpx.Response] | httpx.Response]


@pytest.fixture
def l3(db: dict[str, str]) -> Iterator[dict[str, str]]:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        conn.execute(L3_SQL)  # type: ignore[arg-type]
    yield db


@pytest.fixture
def dns_calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record each DNS query of Python code. A query for a host other than the local database fails."""
    calls: list[str] = []
    real = socket.getaddrinfo

    def guarded(host: Any, *args: Any, **kwargs: Any) -> Any:
        name = host.decode() if isinstance(host, bytes) else str(host)
        if name in LOCAL_HOSTS:
            return real(host, *args, **kwargs)
        calls.append(name)
        raise OSError(f"The test refuses the DNS query for {name}.")

    monkeypatch.setattr(socket, "getaddrinfo", guarded)
    return calls


@asynccontextmanager
async def egress(
    dsn: str, handler: Handler | None = None, *, container: str = "worker", **kwargs: Any
) -> AsyncIterator[EgressHttpClient]:
    pool = AsyncConnectionPool(dsn, kwargs={"autocommit": True}, min_size=1, max_size=6, open=False)
    await pool.open(wait=True, timeout=30)
    transport = httpx.MockTransport(handler) if handler is not None else None
    client = EgressHttpClient(pool, container=container, transport=transport, **kwargs)
    try:
        yield client
    finally:
        await client.aclose()
        await pool.close()


def rows(dsn: str, where: str = "true", *args: object) -> list[dict[str, Any]]:
    with psycopg.connect(dsn, autocommit=True) as conn:
        cur = conn.cursor(row_factory=psycopg.rows.dict_row)
        cur.execute(f"SELECT * FROM jobs.request_log WHERE {where} ORDER BY id", args)  # type: ignore[arg-type]
        return cur.fetchall()


def ok(body: bytes = b"ok", status: int = 200, **headers: str) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, content=body, headers=headers)

    return handler


# ---------------------------------------------------------------- E-1, P1


async def test_e1_each_denied_domain_fails_before_dns_and_writes_a_denied_row(
    l3: dict[str, str], dns_calls: list[str], superuser: psycopg.Connection
) -> None:
    # The deny list wins over a provider row that lists a portal host.
    superuser.execute(
        "UPDATE jobs.provider SET hosts = hosts || '{www.redfin.com,zillow.com}' WHERE key = %s", (PROVIDER,)
    )
    domains = sorted(EGRESS_DENIED_DOMAINS)
    async with egress(l3["worker"]) as client:  # The real transport. No mock.
        for domain in domains:
            for url in (f"https://{domain}/", f"https://www.{domain}/x?y=1", f"http://img.{domain}/a.jpg"):
                with pytest.raises(EgressDenied, match="deny list"):
                    await client.get(url, provider_key=PROVIDER)
    assert dns_calls == []
    log = rows(l3["dsn"])
    assert len(log) == 3 * len(domains)
    assert {r["outcome"] for r in log} == {"denied"}
    assert {r["provider_key"] for r in log} == {PROVIDER}
    assert {r["container"] for r in log} == {"worker"}
    assert {r["host"] for r in log} == {h for d in domains for h in (d, f"www.{d}", f"img.{d}")}
    assert all(r["status_code"] is None and r["bytes"] is None for r in log)


async def test_host_outside_the_allowlist_fails(l3: dict[str, str], dns_calls: list[str]) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200)

    async with egress(l3["worker"], handler) as client:
        for host in ("other.l3.invalid", f"sub.{HOST}"):
            with pytest.raises(EgressDenied, match="not in the allowlist"):
                await client.get(f"https://{host}/x", provider_key=PROVIDER)
        with pytest.raises(EgressDenied, match="does not exist"):
            await client.get(f"https://{HOST}/x", provider_key="l3-missing")
        response = await client.get(f"https://{HOST}/x", provider_key=PROVIDER)
    assert response.status_code == 200
    assert len(calls) == 1 and dns_calls == []
    log = rows(l3["dsn"])
    assert [(r["host"], r["outcome"], r["provider_key"]) for r in log] == [
        ("other.l3.invalid", "denied", PROVIDER),
        (f"sub.{HOST}", "denied", PROVIDER),
        (HOST, "denied", None),
        (HOST, "ok", PROVIDER),
    ]


async def test_app_container_refuses_each_host(l3: dict[str, str]) -> None:
    async with egress(l3["worker"], ok(), container="app") as client:
        with pytest.raises(EgressDenied, match="empty allowlist"):
            await client.get(f"https://{HOST}/", provider_key=PROVIDER)
    assert [(r["container"], r["outcome"]) for r in rows(l3["dsn"])] == [("app", "denied")]


async def test_allowed_request_writes_a_sent_row_first_then_the_result(l3: dict[str, str]) -> None:
    seen: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        # The "sent" row exists before the request leaves.
        seen.extend(r["outcome"] for r in rows(l3["dsn"]))
        assert request.headers["user-agent"].startswith("ScoutGuide/")
        return httpx.Response(200, content=b"0123456789", headers={"content-type": "text/plain"})

    async with egress(l3["worker"], handler) as client:
        response = await client.get(f"https://{HOST}/data/path?q=secret-query", provider_key=PROVIDER)
    assert response.text == "0123456789"
    assert seen == ["sent"]
    (row,) = rows(l3["dsn"])
    assert (row["outcome"], row["status_code"], row["bytes"], row["host"], row["method"]) == (
        "ok",
        200,
        10,
        HOST,
        "GET",
    )
    assert row["duration_ms"] is not None
    assert "secret-query" not in repr(row) and "/data/path" not in repr(row)


async def test_result_outcomes(l3: dict[str, str]) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        mode = request.url.path
        if mode == "/timeout":
            raise httpx.ReadTimeout("timeout", request=request)
        if mode == "/broken":
            raise httpx.ConnectError("refused", request=request)
        if mode == "/big":
            return httpx.Response(200, content=b"x" * 2048)
        return httpx.Response(503)

    async with egress(l3["worker"], handler, max_bytes=1024) as client:
        assert (await client.get(f"https://{HOST}/error", provider_key=PROVIDER)).status_code == 503
        with pytest.raises(EgressTimeout):
            await client.get(f"https://{HOST}/timeout", provider_key=PROVIDER)
        with pytest.raises(EgressNetworkError):
            await client.get(f"https://{HOST}/broken", provider_key=PROVIDER)
        with pytest.raises(EgressNetworkError, match="larger than 1024"):
            await client.get(f"https://{HOST}/big", provider_key=PROVIDER)
    assert [(r["outcome"], r["status_code"]) for r in rows(l3["dsn"])] == [
        ("http_error", 503),
        ("timeout", None),
        ("network_error", None),
        ("network_error", 200),
    ]


async def test_no_redirect_and_no_cookie(l3: dict[str, str]) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            302, headers={"location": "https://www.redfin.com/", "set-cookie": "sid=abc; Path=/"}
        )

    async with egress(l3["worker"], handler) as client:
        first = await client.get(f"https://{HOST}/a", provider_key=PROVIDER)
        await client.get(f"https://{HOST}/b", provider_key=PROVIDER)
        with pytest.raises(EgressDenied, match="no cookie"):
            await client.get(f"https://{HOST}/c", provider_key=PROVIDER, headers={"Cookie": "sid=abc"})
    assert first.status_code == 302
    assert len(calls) == 2
    assert all("cookie" not in r.headers for r in calls)


# ---------------------------------------------------------------- path prefixes and classes


async def test_path_prefix_refusal(l3: dict[str, str], dns_calls: list[str]) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(200, json={"features": []})

    base = "https://services1.l3.invalid"
    async with egress(l3["worker"], handler) as client:
        good = await client.get(
            f"{base}/99lidPhWCzftIe9K/arcgis/rest/services/LIR/FeatureServer/0/query",
            provider_key="l3-arcgis",
            params={"where": "1=1", "f": "json"},
        )
        assert good.json() == {"features": []}
        for path in (
            "/OtherOrgId/arcgis/rest/services/x/query",
            "/99lidPhWCzftIe9K/../OtherOrgId/arcgis/rest/services/x",
            "/99lidPhWCzftIe9K/%2e%2e/OtherOrgId/x",
            "/99lidphwczftie9k/arcgis",
        ):
            with pytest.raises(EgressDenied, match="path-prefix"):
                await client.get(base + path, provider_key="l3-arcgis")
    assert calls == ["/99lidPhWCzftIe9K/arcgis/rest/services/LIR/FeatureServer/0/query"]
    assert [r["outcome"] for r in rows(l3["dsn"])] == ["ok", "denied", "denied", "denied", "denied"]
    assert dns_calls == []


async def test_phase1_allowlist_rows(l3: dict[str, str]) -> None:
    with psycopg.connect(l3["dsn"], autocommit=True) as conn:
        found = {
            r[0]: r[1:]
            for r in conn.execute(
                "SELECT key, egress_class, hosts, path_prefixes FROM jobs.provider "
                "WHERE key IN ('realtyapi-redfin', 'realtyapi-realtor', 'img-proxy-keep', 'web-push')"
            )
        }
    assert found["realtyapi-redfin"] == ("licensed_api", ["redfin.realtyapi.io"], [])
    assert found["realtyapi-realtor"] == ("licensed_api", ["realtor.realtyapi.io"], [])
    assert found["img-proxy-keep"] == ("photo", ["img.scoutguide.net"], ["/r/m/photo/", "/r/l/photo/"])
    klass, hosts, prefixes = found["web-push"]
    assert klass == "push"
    assert set(hosts) == {"web.push.apple.com", "fcm.googleapis.com", "updates.push.services.mozilla.com"}
    assert "fcm.googleapis.com/fcm/send/" in prefixes


async def test_photo_provider_needs_the_signed_path(l3: dict[str, str]) -> None:
    async with egress(l3["worker"], ok(b"jpeg")) as client:
        base = "https://img.scoutguide.net"
        signed = (
            f"{base}/r/l/photo/48/bigphoto/123/12345678_0_1.jpg?e=1767312000&s=QbMFgcs75Ha8Mhfoy33UtQ&k=1"
        )
        assert (await client.get(signed, provider_key="img-proxy-keep")).status_code == 200
        for url in (
            f"{base}/r/l/photo/48/bigphoto/123/12345678_0_1.jpg",
            f"{base}/admin/status?e=1767225900&s=LdWsZXxu_6cI6XmxvA1EXQ",
            f"{base}/r/x/photo/48/a.jpg?e=1&s=2",
        ):
            with pytest.raises(EgressDenied):
                await client.get(url, provider_key="img-proxy-keep")
    assert [r["outcome"] for r in rows(l3["dsn"])] == ["ok", "denied", "denied", "denied"]


# ---------------------------------------------------------------- switches


async def test_switches_refuse_and_write_paused_rows(
    l3: dict[str, str], superuser: psycopg.Connection
) -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200)

    url = f"https://{HOST}/"
    async with egress(l3["worker"], handler) as client:
        superuser.execute("UPDATE ops.setting SET value = 'true' WHERE key = 'egress.global_pause'")
        with pytest.raises(GlobalPauseOn):
            await client.get(url, provider_key=PROVIDER)
        superuser.execute("DELETE FROM ops.setting WHERE key = 'egress.global_pause'")
        with pytest.raises(GlobalPauseOn):  # A missing row means "paused".
            await client.get(url, provider_key=PROVIDER)
        superuser.execute(
            "INSERT INTO ops.setting (key, value, updated_by) VALUES ('egress.global_pause', 'false', 'l3')"
        )
        superuser.execute("UPDATE jobs.provider SET enabled = false WHERE key = %s", (PROVIDER,))
        with pytest.raises(ProviderDisabled):
            await client.get(url, provider_key=PROVIDER)
        superuser.execute(
            "UPDATE jobs.provider SET enabled = true, paused_until = now() + interval '1 hour' "
            "WHERE key = %s",
            (PROVIDER,),
        )
        with pytest.raises(ProviderPaused):
            await client.get(url, provider_key=PROVIDER)
    assert calls == []
    assert [r["outcome"] for r in rows(l3["dsn"])] == ["paused"] * 4


async def test_budget_wrapper_returns_the_credits_of_a_denied_request(l3: dict[str, str]) -> None:
    pool = AsyncConnectionPool(l3["worker"], kwargs={"autocommit": True}, min_size=1, max_size=4, open=False)
    await pool.open(wait=True)
    try:
        inner = EgressHttpClient(pool, transport=httpx.MockTransport(ok()))
        client = BudgetedClient(pool, inner)
        with pytest.raises(EgressDenied):
            await client.request("GET", "https://www.zillow.com/", provider_key=PROVIDER, run_id=None)
        response = await client.request("GET", f"https://{HOST}/", provider_key=PROVIDER, run_id=None)
        assert response.status_code == 200
        await inner.aclose()
    finally:
        await pool.close()
    with psycopg.connect(l3["dsn"], autocommit=True) as conn:
        usage = conn.execute(
            "SELECT sum(requests), sum(credits) FROM jobs.provider_usage WHERE provider_key = %s", (PROVIDER,)
        ).fetchone()
    assert usage == (1, 1)
    assert [r["outcome"] for r in rows(l3["dsn"])] == ["denied", "ok"]


# ---------------------------------------------------------------- key in logs


async def test_the_key_appears_in_no_log_line_and_no_ledger_row(
    l3: dict[str, str], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    for name in ("httpx", "httpcore", "scout", "scout.egress"):
        caplog.set_level(logging.DEBUG, logger=name)
    received: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        received.append(request.headers.get("x-realtyapi-key", ""))
        if request.url.path == "/timeout":
            raise httpx.ReadTimeout(f"read timeout for {request.url}", request=request)
        if request.url.path == "/broken":
            raise httpx.ConnectError(f"cannot connect to {request.url}", request=request)
        return httpx.Response(500 if request.url.path == "/error" else 200, json={"echo": "x"})

    headers = {"x-realtyapi-key": FAKE_KEY}
    errors: list[str] = []
    async with egress(l3["worker"], handler) as client:
        for path in ("/ok", "/error", "/timeout", "/broken"):
            try:
                await client.get(
                    f"https://{HOST}{path}",
                    provider_key=PROVIDER,
                    headers=headers,
                    params={"apikey": FAKE_KEY},
                )
            except Exception as exc:  # noqa: BLE001 - the test reads each error text.
                errors.append(f"{exc!r} {exc!s} {exc.__cause__!s}")
        for url in (
            f"https://www.redfin.com/?apikey={FAKE_KEY}",
            f"https://other.l3.invalid/?apikey={FAKE_KEY}",
        ):
            try:
                await client.get(url, provider_key=PROVIDER, headers=headers)
            except EgressDenied as exc:
                errors.append(str(exc))
    assert received == [FAKE_KEY] * 4
    assert len(errors) == 4
    for err in errors:
        assert FAKE_KEY not in err
    text = caplog.text + "\n".join(r.getMessage() for r in caplog.records)
    assert caplog.records, "The egress client wrote no log line."
    assert FAKE_KEY not in text
    assert "apikey" not in text
    for row in rows(l3["dsn"]):
        assert FAKE_KEY not in repr(row)


# ---------------------------------------------------------------- per-host gap and advisory lock


async def test_gap_is_global_for_two_processes(l3: dict[str, str], superuser: psycopg.Connection) -> None:
    superuser.execute("UPDATE jobs.provider SET min_gap_ms = 300 WHERE key = %s", (PROVIDER,))
    starts: dict[str, list[float]] = {HOST: [], HOST2: []}

    def handler(request: httpx.Request) -> httpx.Response:
        starts[request.url.host].append(time.monotonic())
        return httpx.Response(200)

    # Two clients with two pools act as two worker processes.
    async with egress(l3["worker"], handler) as a, egress(l3["worker"], handler) as b:
        began = time.monotonic()
        await asyncio.gather(
            *(c.get(f"https://{HOST}/{i}", provider_key=PROVIDER) for i, c in enumerate([a, b] * 3))
        )
        first_other = time.monotonic()
        await a.get(f"https://{HOST2}/x", provider_key=PROVIDER)
        other_wait = time.monotonic() - first_other
    times = sorted(starts[HOST])
    assert len(times) == 6
    gaps = [later - earlier for earlier, later in zip(times, times[1:], strict=False)]
    assert min(gaps) >= 0.27, gaps
    assert times[-1] - began >= 5 * 0.27
    # An other host has its own gap. It does not wait for the queue of the first host.
    assert other_wait < 0.25
    with psycopg.connect(l3["dsn"], autocommit=True) as conn:
        hosts = dict(conn.execute("SELECT host, next_at > now() - interval '1 minute' FROM jobs.egress_host"))
    assert hosts == {HOST: True, HOST2: True}


async def test_advisory_lock_of_the_host_holds_the_request(
    l3: dict[str, str], superuser: psycopg.Connection
) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.host)
        return httpx.Response(200)

    superuser.execute("SELECT pg_advisory_lock(%s, hashtext(%s))", (GAP_LOCK_NS, HOST))
    try:
        async with egress(l3["worker"], handler) as client:
            task = asyncio.create_task(client.get(f"https://{HOST}/", provider_key=PROVIDER))
            other = await client.get(f"https://{HOST2}/", provider_key=PROVIDER)
            assert other.status_code == 200
            await asyncio.sleep(0.6)
            assert calls == [HOST2]
            assert not task.done()
            superuser.execute("SELECT pg_advisory_unlock(%s, hashtext(%s))", (GAP_LOCK_NS, HOST))
            response = await asyncio.wait_for(task, 10)
    finally:
        superuser.execute("SELECT pg_advisory_unlock_all()")
    assert response.status_code == 200
    assert calls == [HOST2, HOST]


async def test_a_long_gap_queue_refuses_the_request(
    l3: dict[str, str], superuser: psycopg.Connection
) -> None:
    # A next free time far after the gap means a held host. The request checks it again until the limit.
    superuser.execute(
        "INSERT INTO jobs.egress_host (host, next_at) VALUES (%s, now() + interval '1 hour')", (HOST,)
    )
    async with egress(l3["worker"], ok(), max_gap_wait_s=1) as client:
        began = time.monotonic()
        with pytest.raises(EgressBusy):
            await client.get(f"https://{HOST}/", provider_key=PROVIDER)
        assert 0.9 <= time.monotonic() - began < 5
    assert [r["outcome"] for r in rows(l3["dsn"])] == ["paused"]


async def test_a_gap_longer_than_the_wait_limit_refuses_at_once(
    l3: dict[str, str], superuser: psycopg.Connection
) -> None:
    superuser.execute("UPDATE jobs.provider SET min_gap_ms = 3600000 WHERE key = %s", (PROVIDER,))
    superuser.execute(
        "INSERT INTO jobs.egress_host (host, next_at) VALUES (%s, now() + interval '10 minutes')", (HOST,)
    )
    async with egress(l3["worker"], ok(), max_gap_wait_s=5) as client:
        began = time.monotonic()
        with pytest.raises(EgressBusy):
            await client.get(f"https://{HOST}/", provider_key=PROVIDER)
        assert time.monotonic() - began < 1
    assert [r["outcome"] for r in rows(l3["dsn"])] == ["paused"]


# ---------------------------------------------------------------- one request at a time (licensed_api)


async def test_licensed_api_sends_one_request_at_a_time(
    l3: dict[str, str], superuser: psycopg.Connection
) -> None:
    """The mock response takes longer than min_gap_ms. The second request starts after the first ends."""
    superuser.execute("UPDATE jobs.provider SET min_gap_ms = 200 WHERE key = %s", (LICENSED,))
    spans: list[tuple[float, float]] = []
    holds: list[float] = []

    async def slow(request: httpx.Request) -> httpx.Response:
        start = time.monotonic()
        with psycopg.connect(l3["dsn"], autocommit=True) as conn:
            row = conn.execute(
                "SELECT extract(epoch FROM next_at - clock_timestamp())::float8 FROM jobs.egress_host "
                "WHERE host = 'api.l3.invalid'"
            ).fetchone()
        holds.append(float(row[0]) if row else 0.0)
        await asyncio.sleep(0.8)
        spans.append((start, time.monotonic()))
        return httpx.Response(200)

    # Two clients with two pools act as two worker processes.
    async with (
        egress(l3["worker"], slow, timeout_s=10) as a,
        egress(l3["worker"], slow, timeout_s=10) as b,
    ):
        results = await asyncio.gather(
            a.post("https://api.l3.invalid/v1/messages", provider_key=LICENSED),
            b.post("https://api.l3.invalid/v1/messages", provider_key=LICENSED),
        )
    assert [r.status_code for r in results] == [200, 200]
    spans.sort()
    (_, first_end), (second_start, _) = spans
    assert second_start >= first_end + 0.18, spans
    # While a request is in flight, the host is held for about timeout + gap + margin.
    assert all(hold > 10 for hold in holds), holds
    with psycopg.connect(l3["dsn"], autocommit=True) as conn:
        left = conn.execute(
            "SELECT extract(epoch FROM next_at - clock_timestamp())::float8 FROM jobs.egress_host "
            "WHERE host = 'api.l3.invalid'"
        ).fetchone()
    # After the last response, only the gap stays.
    assert left is not None and left[0] <= 0.2
    assert [r["outcome"] for r in rows(l3["dsn"])] == ["ok", "ok"]


async def test_other_classes_keep_the_gap_between_request_starts(
    l3: dict[str, str], superuser: psycopg.Connection
) -> None:
    superuser.execute("UPDATE jobs.provider SET min_gap_ms = 200 WHERE key = %s", (PROVIDER,))
    spans: list[tuple[float, float]] = []

    async def slow(request: httpx.Request) -> httpx.Response:
        start = time.monotonic()
        await asyncio.sleep(0.8)
        spans.append((start, time.monotonic()))
        return httpx.Response(200)

    async with egress(l3["worker"], slow) as a, egress(l3["worker"], slow) as b:
        await asyncio.gather(
            a.get(f"https://{HOST}/1", provider_key=PROVIDER),
            b.get(f"https://{HOST}/2", provider_key=PROVIDER),
        )
    spans.sort()
    (first_start, first_end), (second_start, _) = spans
    assert second_start - first_start >= 0.18
    assert second_start < first_end


# ---------------------------------------------------------------- money guard


async def test_paid_provider_with_no_run_id_writes_a_budget_row(
    l3: dict[str, str], superuser: psycopg.Connection
) -> None:
    """The worker egress client (scout.jobs.run_budget) refuses a paid request with no run id."""
    from scout.jobs.run_budget import RunBudgetEgress

    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(200, json={})

    superuser.execute(
        "UPDATE jobs.provider SET billing_mode = 'credits', credit_price_usd = 0.01 WHERE key = %s",
        (LICENSED,),
    )
    saved = superuser.execute(
        "SELECT enabled, min_gap_ms, path_prefixes, paused_until FROM jobs.provider "
        "WHERE key = 'realtyapi-redfin'"
    ).fetchone()
    assert saved is not None
    superuser.execute(
        "UPDATE jobs.provider SET enabled = true, min_gap_ms = 0, path_prefixes = '{}', paused_until = NULL "
        "WHERE key = 'realtyapi-redfin'"
    )
    try:
        async with egress(l3["worker"], handler) as inner:
            client = RunBudgetEgress(inner._pool, inner)  # noqa: SLF001 - the test reuses the pool.
            with pytest.raises(BudgetExceeded) as caught:
                await client.request(
                    "POST", "https://api.l3.invalid/v1/messages", provider_key=LICENSED, run_id=None
                )
            assert caught.value.limit == "no_run"
            # The billing mode of realtyapi-redfin is free in this test. The key prefix still marks it paid.
            with pytest.raises(BudgetExceeded):
                await client.request(
                    "GET",
                    "https://redfin.realtyapi.io/search/bylocation",
                    provider_key="realtyapi-redfin",
                    run_id=None,
                )
            # The free file needs no run.
            spec = await client.request(
                "GET",
                "https://redfin.realtyapi.io/openapi.json",
                provider_key="realtyapi-redfin",
                run_id=None,
            )
            assert spec.status_code == 200
            # A provider with no billing settings sends with no run id.
            other = await client.request("GET", f"https://{HOST}/x", provider_key=PROVIDER, run_id=None)
            assert other.status_code == 200
    finally:
        superuser.execute(
            "UPDATE jobs.provider SET enabled = %s, min_gap_ms = %s, path_prefixes = %s, paused_until = %s "
            "WHERE key = 'realtyapi-redfin'",
            saved,
        )
    assert calls == ["/openapi.json", "/x"]
    assert [(r["provider_key"], r["host"], r["outcome"]) for r in rows(l3["dsn"])] == [
        (LICENSED, "api.l3.invalid", "budget"),
        ("realtyapi-redfin", "redfin.realtyapi.io", "budget"),
        ("realtyapi-redfin", "redfin.realtyapi.io", "ok"),
        (PROVIDER, HOST, "ok"),
    ]


# ---------------------------------------------------------------- SDK budget and block hook


async def test_guarded_exchange_reserves_settles_and_applies_the_block_rule(
    l3: dict[str, str], superuser: psycopg.Connection
) -> None:
    superuser.execute("UPDATE jobs.provider SET daily_request_budget = 3 WHERE key = %s", (LICENSED,))
    statuses = [200, 429, 200]
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(statuses.pop(0), headers={"retry-after": "120"})

    async with egress(l3["worker"], handler) as client:
        pool = client._pool  # noqa: SLF001 - the test reuses the pool of the client.
        guarded = GuardedExchange(pool, client)
        transport = async_transport(guarded, provider_key=LICENSED)
        async with httpx.AsyncClient(transport=transport) as http:
            first = await http.post("https://api.l3.invalid/v1/messages", content=b"{}")
            blocked = await http.post("https://api.l3.invalid/v1/messages", content=b"{}")
            # The block rule paused the provider. The egress client refuses and the credits come back.
            with pytest.raises(ProviderPaused):
                await http.post("https://api.l3.invalid/v1/messages", content=b"{}")
            with psycopg.connect(l3["dsn"], autocommit=True) as conn:
                count = conn.execute(
                    "SELECT block_count FROM jobs.provider WHERE key = %s", (LICENSED,)
                ).fetchone()
            assert count == (1,)
            superuser.execute("UPDATE jobs.provider SET paused_until = NULL WHERE key = %s", (LICENSED,))
            again = await http.post("https://api.l3.invalid/v1/messages", content=b"{}")
            # The daily request budget of 3 is used. The budget refuses before the egress client.
            with pytest.raises(BudgetExceeded):
                await http.post("https://api.l3.invalid/v1/messages", content=b"{}")
    assert (first.status_code, blocked.status_code, again.status_code) == (200, 429, 200)
    assert calls == ["/v1/messages"] * 3
    with psycopg.connect(l3["dsn"], autocommit=True) as conn:
        usage = conn.execute(
            "SELECT sum(requests), sum(refused) FROM jobs.provider_usage WHERE provider_key = %s", (LICENSED,)
        ).fetchone()
        block = conn.execute("SELECT block_count FROM jobs.provider WHERE key = %s", (LICENSED,)).fetchone()
    # The paused request got its credits back. The budget refusal counts as refused.
    assert usage == (3, 1)
    # A response below 400 ends the block sequence.
    assert block == (0,)
    assert [r["outcome"] for r in rows(l3["dsn"], "provider_key = %s", LICENSED)] == [
        "ok",
        "http_error",
        "paused",
        "ok",
        "budget",
    ]


# ---------------------------------------------------------------- download


async def test_download_streams_to_a_file(l3: dict[str, str], tmp_path: Path) -> None:
    body = os.urandom(5000)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/missing":
            return httpx.Response(404)
        return httpx.Response(200, content=body)

    async with egress(l3["worker"], handler) as client:
        base = f"https://{HOST}"
        result = await client.download(f"{base}/r/a.parquet", tmp_path / "a.parquet", provider_key=PROVIDER)
        missing = await client.download(f"{base}/missing", tmp_path / "b.parquet", provider_key=PROVIDER)
        with pytest.raises(EgressNetworkError):
            await client.download(f"{base}/c", tmp_path / "c.parquet", provider_key=PROVIDER, max_bytes=100)
    assert result.path is not None and result.path.read_bytes() == body and result.bytes == 5000
    assert missing.path is None and not (tmp_path / "b.parquet").exists()
    assert not (tmp_path / "c.parquet").exists() and not (tmp_path / "c.parquet.part").exists()
    assert [r["outcome"] for r in rows(l3["dsn"])] == ["ok", "http_error", "network_error"]


# ---------------------------------------------------------------- SDK transport test (PLAN.md 6.2)


def _count(dsn: str, provider: str) -> list[tuple[str, str, int | None]]:
    return [(r["host"], r["outcome"], r["status_code"]) for r in rows(dsn, "provider_key = %s", provider)]


async def test_sdk_anthropic(l3: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    import anthropic
    import httpx2

    for name in list(os.environ):
        if name.startswith("ANTHROPIC_"):
            monkeypatch.delenv(name)
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "id": "msg_l3",
                "type": "message",
                "role": "assistant",
                "model": "claude-l3-test",
                "content": [{"type": "text", "text": "pong"}],
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {"input_tokens": 3, "output_tokens": 1},
            },
        )

    async with egress(l3["worker"], handler) as client:
        transport = async_transport(client, provider_key="l3-anthropic", module=httpx2)
        sdk = anthropic.AsyncAnthropic(
            api_key=FAKE_KEY,
            base_url="https://api.l3.invalid",
            max_retries=0,
            http_client=httpx2.AsyncClient(transport=transport),
        )
        message = await sdk.messages.create(
            model="claude-l3-test", max_tokens=5, messages=[{"role": "user", "content": "ping"}]
        )
        await sdk.close()
    assert message.content[0].text == "pong"
    assert len(seen) == 1 and seen[0].url.path == "/v1/messages"
    assert _count(l3["dsn"], "l3-anthropic") == [("api.l3.invalid", "ok", 200)]


async def test_sdk_web_push(l3: dict[str, str]) -> None:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from py_vapid import Vapid01
    from pywebpush import webpush

    def b64(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

    browser_key = ec.generate_private_key(ec.SECP256R1())
    public = browser_key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    subscription = {
        "endpoint": "https://fcm.googleapis.com/fcm/send/l3-test-token",
        "keys": {"p256dh": b64(public), "auth": b64(os.urandom(16))},
    }
    vapid = Vapid01()
    vapid.generate_keys()
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(201)

    async with egress(l3["worker"], handler) as client:
        session = requests_session(SyncEgress(client), provider_key="web-push")
        await asyncio.to_thread(
            webpush,
            subscription,
            data="L3 test",
            vapid_private_key=vapid,
            vapid_claims={"sub": "mailto:owner@example.invalid"},
            requests_session=session,
        )
        with pytest.raises(EgressDenied):
            bad = dict(subscription, endpoint="https://fcm.googleapis.com/v1/projects/x/messages:send")
            await asyncio.to_thread(
                webpush,
                bad,
                data="L3 test",
                vapid_private_key=vapid,
                vapid_claims={"sub": "mailto:owner@example.invalid"},
                requests_session=session,
            )
    assert len(seen) == 1
    assert seen[0].headers["content-encoding"] == "aes128gcm"
    # VAPID draft 01 uses the scheme "WebPush". RFC 8292 uses "vapid".
    assert seen[0].headers["authorization"].split()[0].lower() in {"webpush", "vapid"}
    assert _count(l3["dsn"], "web-push") == [
        ("fcm.googleapis.com", "ok", 201),
        ("fcm.googleapis.com", "denied", None),
    ]


async def test_sdk_s3_client(l3: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in list(os.environ):
        if name.startswith("AWS_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "none"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "none"))
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    import boto3
    from botocore.config import Config

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, headers={"etag": '"l3etag"'})

    async with egress(l3["worker"], handler) as client:
        s3 = boto3.client(
            "s3",
            endpoint_url="https://r2.l3.invalid",
            aws_access_key_id="l3testkey",
            aws_secret_access_key="l3-test-secret",
            region_name="auto",
            config=Config(s3={"addressing_style": "path"}, retries={"max_attempts": 1, "mode": "standard"}),
        )
        attach_botocore(s3, SyncEgress(client), provider_key="l3-r2")
        put = s3.put_object
        result = await asyncio.to_thread(put, Bucket="scout-mail-inbound", Key="m/1.eml", Body=b"hi")
        with pytest.raises(EgressDenied):
            await asyncio.to_thread(s3.put_object, Bucket="other-bucket", Key="m/1.eml", Body=b"hi")
    assert result["ETag"] == '"l3etag"'
    assert len(seen) == 1 and seen[0].url.path == "/scout-mail-inbound/m/1.eml"
    assert _count(l3["dsn"], "l3-r2") == [("r2.l3.invalid", "ok", 200), ("r2.l3.invalid", "denied", None)]


async def test_sync_bridge_refuses_the_loop_thread(l3: dict[str, str]) -> None:
    async with egress(l3["worker"], ok()) as client:
        bridge = SyncEgress(client)
        with pytest.raises(RuntimeError, match="asyncio.to_thread"):
            bridge.exchange("GET", f"https://{HOST}/", provider_key=PROVIDER)
