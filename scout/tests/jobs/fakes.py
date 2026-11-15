"""Test doubles of the worker tests: an egress client with a ledger, test connectors and a test sink.

FakeEgress sends no network request. It returns scripted responses. Like the real egress client of
work package L3, it writes one jobs.request_log row for each request in its own transaction.
The host is a .invalid name. No test sends a request to a real host.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from scout.ingest.connector import Candidate, Connector, RawItem, RejectRecord
from scout.ingest.context import RunContext
from scout.ingest.registry import register_connector
from scout.ingest.sinks import SinkResult

TEST_HOST = "api.w01.invalid"
PROVIDER = "w01-test"
SOURCE = "w01-test"


@dataclass
class FakeResponse:
    status_code: int = 200
    headers: Mapping[str, str] = field(default_factory=dict)
    body: Any = None

    def json(self) -> Any:
        return self.body


class FakeEgress:
    """Scripted egress client.

    responses is a list. Each request takes the next item. The last item repeats.
    """

    def __init__(
        self,
        pool: AsyncConnectionPool,
        responses: Sequence[FakeResponse] | None = None,
        on_request: Callable[[int], Awaitable[None]] | None = None,
    ) -> None:
        self.pool = pool
        self.responses = list(responses or [FakeResponse(200, body={"items": []})])
        self.calls: list[tuple[str, str]] = []
        self.on_request = on_request

    async def request(
        self, method: str, url: str, *, provider_key: str, run_id: int | None, **kwargs: Any
    ) -> FakeResponse:
        self.calls.append((method, url))
        response = self.responses[min(len(self.calls), len(self.responses)) - 1]
        async with self.pool.connection() as conn:
            await conn.execute(
                """
                INSERT INTO jobs.request_log (container, provider_key, run_id, host, method, status_code,
                                              bytes, duration_ms, outcome)
                VALUES ('worker', %s, %s, %s, %s, %s, %s, 1, %s)
                """,
                (
                    provider_key,
                    run_id,
                    urlsplit(url).hostname,
                    method,
                    response.status_code,
                    len(json.dumps(response.body)),
                    "ok" if response.status_code < 400 else "http_error",
                ),
            )
        if self.on_request is not None:
            await self.on_request(len(self.calls))
        return response


# Shared state of the test connectors. reset() clears it before each test.
STATE: dict[str, Any] = {}


def reset() -> None:
    STATE.clear()
    STATE["hang"] = None
    STATE["fail_on_request"] = None


@register_connector
class PageConnector(Connector):
    """Test connector. Each request gets one page of items from the egress client.

    params: {"pages": n} sets the number of requests. Each item is {"id": ..., "value": ...}.
    An item with "bad": true gives a RejectRecord.
    """

    key = "w01-pages"
    source_slug = SOURCE
    provider_key = PROVIDER

    def plan(self, area: Any, params: Mapping[str, Any]) -> Sequence[Any]:
        return [{"page": n} for n in range(int(params.get("pages", 1)))]

    async def fetch(self, ctx: RunContext, request: Any) -> Iterable[RawItem]:
        hang = STATE.get("hang")
        if hang is not None and request["page"] >= 1:
            await hang()
        if STATE.get("fail_on_request") == request["page"]:
            raise RuntimeError("Test failure in fetch.")
        response = await ctx.http.get(f"https://{TEST_HOST}/items?page={request['page']}")
        body = response.json()  # type: ignore[attr-defined]
        if body.get("complete"):
            ctx.mark_complete()
        return [
            RawItem(external_id=str(item["id"]), payload=item, hash_basis=item.get("basis"))
            for item in body.get("items", [])
        ]

    def normalize(self, raw: RawItem) -> Sequence[Candidate]:
        if raw.payload.get("bad"):
            raise RejectRecord("The test item is bad.")
        if raw.payload.get("skip"):
            return []
        return [Candidate("ref_feature", {"external_id": raw.external_id, "value": raw.payload.get("value")})]


@register_connector
class SlowConnector(PageConnector):
    """Test connector with a short time limit."""

    key = "w01-slow"
    max_duration_s = 0.5

    async def fetch(self, ctx: RunContext, request: Any) -> Iterable[RawItem]:
        await asyncio.sleep(5)
        return []


class EntitySink:
    """Test sink: upsert into public.w01_entity."""

    async def apply(
        self, conn: AsyncConnection, ctx: RunContext, candidate: Candidate, raw_id: int
    ) -> SinkResult:
        cur = await conn.execute(
            """
            INSERT INTO public.w01_entity (external_id, value, run_id) VALUES (%s, %s, %s)
            ON CONFLICT (external_id) DO UPDATE SET value = EXCLUDED.value, run_id = EXCLUDED.run_id
            RETURNING id, (xmax = 0) AS inserted
            """,
            (candidate.data["external_id"], Jsonb(candidate.data["value"]), ctx.run_id),
        )
        row = await cur.fetchone()
        assert row is not None
        return SinkResult(entity_id=row[0], created=bool(row[1]), updated=not row[1])


def page(*items: dict[str, Any], complete: bool = False, status: int = 200, **headers: str) -> FakeResponse:
    return FakeResponse(
        status,
        headers={k.replace("_", "-"): v for k, v in headers.items()},
        body={"items": list(items), "complete": complete},
    )


def worker_pool(conninfo: str, max_size: int = 6) -> AsyncConnectionPool:
    """Return a closed pool with autocommit connections, as the worker uses."""
    return AsyncConnectionPool(
        conninfo, min_size=1, max_size=max_size, kwargs={"autocommit": True}, open=False
    )
