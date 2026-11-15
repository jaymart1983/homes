"""Database tests of the relay route with the full egress client (optional part OPT-RELAY).

The tests run only when SCOUT_TEST_PG_URL is set (scout/ops/ci/egress.sh sets it).
The relay is an httpx.MockTransport. No test sends a request to the network.

Checks:
- The client runs each check before the relay gets the request. A denied host or a host outside the
  allowlist never reaches the relay.
- The ledger row holds the target host, never the relay host (E-6).
- A relay refusal gives the outcome network_error and does not pause the provider.
- An upstream 429 passes through the relay. The outcome is http_error with status 429.
- A download streams through the relay.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from scout.egress.allowlist import EgressDenied
from scout.egress.http import EgressHttpClient, EgressNetworkError
from scout.egress.relay import RelaySettings, RelayTransport, sign
from tests.egress.test_egress_db import HOST, PROVIDER, dns_calls, l3, rows  # noqa: F401

CONTRACT = json.loads(
    (Path(__file__).resolve().parents[2] / "contracts" / "egress-relay.json").read_text(encoding="utf-8")
)
KEY = bytes.fromhex(CONTRACT["test_hmac_hex"])
RELAY_URL = "https://egress.relay.invalid"
RELAY_HOST = "egress.relay.invalid"
T0 = 1767225600


class MockRelay:
    """A mock relay Worker. It checks the signature like the real Worker and answers for the target."""

    def __init__(self, upstream_status: int = 200, body: bytes = b"data", refuse: str | None = None) -> None:
        self.calls: list[httpx.Request] = []
        self.upstream_status = upstream_status
        self.body = body
        self.refuse = refuse

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        assert str(request.url) == RELAY_URL + "/v1/fetch"
        target = request.headers["x-scout-relay-target"]
        at = request.headers["x-scout-relay-time"]
        expected = sign(KEY, request.method, target, at, request.read())
        assert request.headers["x-scout-relay-signature"] == expected
        if self.refuse:
            return httpx.Response(
                403, headers={"x-scout-relay": "refused", "x-scout-relay-reason": self.refuse}
            )
        return httpx.Response(self.upstream_status, headers={"x-scout-relay": "ok"}, content=self.body)


def _no_direct(request: httpx.Request) -> httpx.Response:
    raise AssertionError("The test expects no direct request.")


@asynccontextmanager
async def relayed(
    dsn: str, relay: MockRelay, *, direct_hosts: frozenset[str] = frozenset()
) -> AsyncIterator[EgressHttpClient]:
    pool = AsyncConnectionPool(dsn, kwargs={"autocommit": True}, min_size=1, max_size=4, open=False)
    await pool.open(wait=True, timeout=30)
    settings = RelaySettings(enabled=True, url=RELAY_URL, key=KEY, direct_hosts=direct_hosts)
    transport = RelayTransport(
        settings, inner=httpx.MockTransport(relay), direct=httpx.MockTransport(_no_direct), clock=lambda: T0
    )
    client = EgressHttpClient(pool, container="worker", transport=transport)
    try:
        yield client
    finally:
        await client.aclose()
        await pool.close()


async def test_allowed_request_goes_through_the_relay_and_the_ledger_keeps_the_target_host(
    l3: dict[str, str],  # noqa: F811
    dns_calls: list[str],  # noqa: F811
) -> None:
    relay = MockRelay(body=b'{"rows":2}')
    async with relayed(l3["worker"], relay) as client:
        response = await client.get(f"https://{HOST}/v1/rows?page=1", provider_key=PROVIDER)
    assert response.status_code == 200
    assert response.json() == {"rows": 2}
    assert len(relay.calls) == 1
    assert relay.calls[0].headers["x-scout-relay-target"] == f"https://{HOST}/v1/rows?page=1"
    assert dns_calls == []
    log = rows(l3["dsn"])
    assert [(r["host"], r["outcome"], r["status_code"]) for r in log] == [(HOST, "ok", 200)]
    assert RELAY_HOST not in {r["host"] for r in log}


async def test_denied_and_unlisted_hosts_never_reach_the_relay(
    l3: dict[str, str],  # noqa: F811
    dns_calls: list[str],  # noqa: F811
) -> None:
    relay = MockRelay()
    async with relayed(l3["worker"], relay) as client:
        for url in (
            "https://www.redfin.com/",
            "https://photos.zillowstatic.com/a.jpg",
            "https://other.l3.invalid/",
        ):
            with pytest.raises(EgressDenied):
                await client.get(url, provider_key=PROVIDER)
    assert relay.calls == []
    assert dns_calls == []
    assert {r["outcome"] for r in rows(l3["dsn"])} == {"denied"}


async def test_relay_refusal_is_a_network_error_and_does_not_pause_the_provider(
    l3: dict[str, str],  # noqa: F811
) -> None:
    relay = MockRelay(refuse="not_allowed")
    async with relayed(l3["worker"], relay) as client:
        with pytest.raises(EgressNetworkError):
            await client.get(f"https://{HOST}/x?key=fake-key-relay-db-01", provider_key=PROVIDER)
    log = rows(l3["dsn"])
    assert [(r["host"], r["outcome"], r["status_code"]) for r in log] == [(HOST, "network_error", None)]
    with psycopg.connect(l3["dsn"], autocommit=True) as conn:
        row = conn.execute("SELECT paused_until FROM jobs.provider WHERE key = %s", (PROVIDER,)).fetchone()
    assert row is not None and row[0] is None


async def test_upstream_429_passes_through_the_relay(l3: dict[str, str]) -> None:  # noqa: F811
    relay = MockRelay(upstream_status=429, body=b"slow down")
    async with relayed(l3["worker"], relay) as client:
        response = await client.get(f"https://{HOST}/x", provider_key=PROVIDER)
    assert response.status_code == 429
    assert [(r["outcome"], r["status_code"]) for r in rows(l3["dsn"])] == [("http_error", 429)]


async def test_download_streams_through_the_relay(l3: dict[str, str], tmp_path: Path) -> None:  # noqa: F811
    payload = bytes(range(256)) * 64
    relay = MockRelay(body=payload)
    dest = tmp_path / "file.bin"
    async with relayed(l3["worker"], relay) as client:
        result = await client.download(f"https://{HOST}/files/a.bin", dest, provider_key=PROVIDER)
    assert result.status_code == 200
    assert dest.read_bytes() == payload
    assert [(r["host"], r["outcome"], r["bytes"]) for r in rows(l3["dsn"])] == [(HOST, "ok", len(payload))]


# ---------------------------------------------------------------- review fix: class relay_only


def _relay_only(dsn: str) -> None:
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("UPDATE jobs.provider SET egress_class = 'relay_only' WHERE key = %s", (PROVIDER,))


async def test_relay_only_provider_is_refused_when_the_relay_is_off(
    l3: dict[str, str],  # noqa: F811
    dns_calls: list[str],  # noqa: F811
) -> None:
    _relay_only(l3["dsn"])
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, content=b"direct")

    pool = AsyncConnectionPool(l3["worker"], kwargs={"autocommit": True}, min_size=1, max_size=4, open=False)
    await pool.open(wait=True, timeout=30)
    # A client with no relay transport: the relay switch is off.
    client = EgressHttpClient(pool, container="worker", transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(EgressDenied, match="relay_only"):
            await client.get(f"https://{HOST}/v1/rows", provider_key=PROVIDER)
    finally:
        await client.aclose()
        await pool.close()
    assert sent == []
    assert dns_calls == []
    assert [(r["host"], r["outcome"]) for r in rows(l3["dsn"])] == [(HOST, "denied")]


async def test_relay_only_provider_is_refused_for_a_direct_host(
    l3: dict[str, str],  # noqa: F811
    dns_calls: list[str],  # noqa: F811
) -> None:
    _relay_only(l3["dsn"])
    relay = MockRelay()
    async with relayed(l3["worker"], relay, direct_hosts=frozenset({HOST})) as client:
        with pytest.raises(EgressDenied, match="relay_only"):
            await client.get(f"https://{HOST}/v1/rows", provider_key=PROVIDER)
    assert relay.calls == []
    assert dns_calls == []
    assert [(r["host"], r["outcome"]) for r in rows(l3["dsn"])] == [(HOST, "denied")]


async def test_relay_only_provider_goes_through_the_relay(
    l3: dict[str, str],  # noqa: F811
    dns_calls: list[str],  # noqa: F811
) -> None:
    _relay_only(l3["dsn"])
    relay = MockRelay(body=b"relayed")
    async with relayed(l3["worker"], relay) as client:
        response = await client.get(f"https://{HOST}/v1/rows", provider_key=PROVIDER)
    assert response.content == b"relayed"
    assert len(relay.calls) == 1
    assert dns_calls == []
    assert [(r["host"], r["outcome"]) for r in rows(l3["dsn"])] == [(HOST, "ok")]
