"""The request gate of a run: ctx.http (proposal-data-first.md section 6.2, controls 6 and 9).

The gate checks the provider switches before each request and applies the block rule after each response.
It does not open a connection. It gives each request to an egress client from scout.egress.
Work package L3 supplies that client (allowlist, deny list, per-host gap, ledger).
Work package L2 adds the budget.

Rules for the egress client:
- It writes one jobs.request_log row for each request that it sends.
- It writes one row with outcome "paused", "denied" or "budget" for each request that it refuses.
  Such a request did not leave. Check E-10 counts only the rows of requests that left.
- It writes the ledger row in its own transaction, so a rollback of the run data keeps the row.

The gate checks the switches before the client. Thus a request that the gate refuses writes no row.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable

from psycopg_pool import AsyncConnectionPool

from scout.ingest.provider_state import (
    BLOCK_STATUSES,
    NetworkNotAllowed,
    ProviderBlocked,
    check_can_send,
    record_block,
    record_success,
)

log = logging.getLogger(__name__)


@runtime_checkable
class EgressResponse(Protocol):
    """The response fields that the gate reads."""

    status_code: int
    headers: Mapping[str, str]


class EgressClient(Protocol):
    """The interface of the egress client (work package L3). Only scout.egress opens a connection."""

    async def request(
        self, method: str, url: str, *, provider_key: str, run_id: int | None, **kwargs: Any
    ) -> EgressResponse: ...


class EgressUnavailable(RuntimeError):
    """The worker has no egress client. Work package L3 supplies it."""


def _retry_after_seconds(headers: Mapping[str, str]) -> float | None:
    """Return the Retry-After value in seconds, or None.

    An HTTP date form gives None. A value that is not finite ("inf", "nan") also gives None.
    _pause_length() applies the lower and the upper limit.
    """
    for name, value in headers.items():
        if name.lower() == "retry-after":
            try:
                seconds = float(value.strip())
            except ValueError:
                return None
            return seconds if math.isfinite(seconds) else None
    return None


class GatedHttp:
    """ctx.http of a run. Each request passes the provider switches first.

    The gate counts each response in jobs.run.requests_made in its own transaction.
    """

    def __init__(
        self,
        pool: AsyncConnectionPool,
        *,
        provider_key: str | None,
        run_id: int | None,
        client: EgressClient | None,
        network_allowed: bool = True,
    ) -> None:
        self._pool = pool
        self._provider_key = provider_key
        self._run_id = run_id
        self._client = client
        self._network_allowed = network_allowed
        self.requests_made = 0

    async def request(self, method: str, url: str, **kwargs: Any) -> EgressResponse:
        """Send one request through the egress client. Raise SendRefused when a switch refuses it."""
        if not self._network_allowed:
            raise NetworkNotAllowed(self._provider_key, "This job must send no request.")
        async with self._pool.connection() as conn:
            await check_can_send(conn, self._provider_key)
        assert self._provider_key is not None
        if self._client is None:
            raise EgressUnavailable(
                "The worker has no egress client. Work package L3 supplies it. The request did not leave."
            )
        response = await self._client.request(
            method, url, provider_key=self._provider_key, run_id=self._run_id, **kwargs
        )
        self.requests_made += 1
        async with self._pool.connection() as conn:
            if self._run_id is not None:
                await conn.execute(
                    "UPDATE jobs.run SET requests_made = requests_made + 1 WHERE id = %s", (self._run_id,)
                )
            if response.status_code in BLOCK_STATUSES:
                state = await record_block(
                    conn,
                    self._provider_key,
                    response.status_code,
                    _retry_after_seconds(response.headers),
                )
                raise ProviderBlocked(self._provider_key, state.pause_reason or "Blocked.")
            if response.status_code < 400:
                await record_success(conn, self._provider_key)
        return response

    async def get(self, url: str, **kwargs: Any) -> EgressResponse:
        return await self.request("GET", url, **kwargs)

    async def post(self, url: str, **kwargs: Any) -> EgressResponse:
        return await self.request("POST", url, **kwargs)
