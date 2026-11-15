"""The request gate of a run: ctx.http (proposal-data-first.md section 6.2, controls 6 and 9).

The gate checks the provider switches before each request and applies the error rules after each response.
It does not open a connection. It gives each request to an egress client from scout.egress.
Work package L3 supplies that client (allowlist, deny list, per-host gap, ledger).
Work package L2 adds the budget.

Error rules:
- A provider with an error policy (scout.ingest.errors, work package L8) gets the stop rules of
  subsystem-listings.md section 8.2: stop, retry, pause and the failure counts of the run.
- A provider with no error policy gets the block rule of work package W-01: an HTTP 403 or 429 response
  pauses the provider (scout.ingest.provider_state.record_block).

Rules for the egress client:
- It writes one jobs.request_log row for each request that it sends.
- It writes one row with outcome "paused", "denied" or "budget" for each request that it refuses.
  Such a request did not leave. Check E-10 counts only the rows of requests that left.
- It writes the ledger row in its own transaction, so a rollback of the run data keeps the row.

The gate checks the switches before the client. Thus a request that the gate refuses writes no row.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable

from psycopg_pool import AsyncConnectionPool

from scout.ingest import errors as _errors
from scout.ingest.errors import ErrorPolicy, RunGuard, is_network_error, policy_for
from scout.ingest.provider_state import (
    BLOCK_STATUSES,
    NetworkNotAllowed,
    ProviderBlocked,
    SendRefused,
    check_can_send,
    record_block,
    record_success,
)

log = logging.getLogger(__name__)

#: Default of GatedHttp(policy=...): read the policy of the provider from the registry of scout.ingest.errors.
FROM_REGISTRY: Any = object()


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
    return _errors.retry_after_seconds(headers)


class GatedHttp:
    """ctx.http of a run. Each request passes the provider switches first.

    The gate counts each response in jobs.run.requests_made in its own transaction.
    policy: the error policy of the provider. The default reads it from scout.ingest.errors.
    None gives the W-01 block rule.
    """

    def __init__(
        self,
        pool: AsyncConnectionPool,
        *,
        provider_key: str | None,
        run_id: int | None,
        client: EgressClient | None,
        network_allowed: bool = True,
        policy: ErrorPolicy | None = FROM_REGISTRY,
    ) -> None:
        self._pool = pool
        self._provider_key = provider_key
        self._run_id = run_id
        self._client = client
        self._network_allowed = network_allowed
        self.requests_made = 0
        chosen = policy_for(provider_key) if policy is FROM_REGISTRY else policy
        self.guard: RunGuard | None = None
        if chosen is not None and provider_key is not None:
            self.guard = RunGuard(pool, provider_key=provider_key, run_id=run_id, policy=chosen)

    @property
    def pool(self) -> AsyncConnectionPool:
        """The database pool of the run. A connector can read its request counts with it (PLC-02)."""
        return self._pool

    async def _count_request(self) -> None:
        self.requests_made += 1
        if self._run_id is not None:
            async with self._pool.connection() as conn:
                await conn.execute(
                    "UPDATE jobs.run SET requests_made = requests_made + 1 WHERE id = %s", (self._run_id,)
                )

    async def _send(self, method: str, url: str, kwargs: dict[str, Any]) -> EgressResponse:
        async with self._pool.connection() as conn:
            await check_can_send(conn, self._provider_key)
        assert self._provider_key is not None
        if self._client is None:
            raise EgressUnavailable(
                "The worker has no egress client. Work package L3 supplies it. The request did not leave."
            )
        return await self._client.request(
            method, url, provider_key=self._provider_key, run_id=self._run_id, **kwargs
        )

    async def request(self, method: str, url: str, **kwargs: Any) -> EgressResponse:
        """Send one request through the egress client. Raise SendRefused when a switch refuses it.

        With an error policy, the gate also retries, stops or pauses by the rules of scout.ingest.errors.
        """
        if not self._network_allowed:
            raise NetworkNotAllowed(self._provider_key, "This job must send no request.")
        if self.guard is None:
            return await self._request_w01(method, url, kwargs)
        guard = self.guard
        attempt = 0
        while True:
            try:
                response = await self._send(method, url, kwargs)
            except SendRefused:
                raise
            except Exception as exc:
                if not is_network_error(exc):
                    raise
                # The request left, but no response arrived. It counts as a request of the run.
                await self._count_request()
                delay = await guard.on_network_error(exc, attempt, method=method, url=url)
                if delay is None:
                    raise
                await _errors.sleep(delay)
                attempt += 1
                continue
            await self._count_request()
            delay = await guard.on_response(
                response.status_code,
                response.headers,
                attempt,
                method=method,
                url=url,
                params=kwargs.get("params"),
            )
            if delay is None:
                if response.status_code < 400:
                    async with self._pool.connection() as conn:
                        await record_success(conn, guard.provider_key)
                return response
            await _errors.sleep(delay)
            attempt += 1

    async def _request_w01(self, method: str, url: str, kwargs: dict[str, Any]) -> EgressResponse:
        """The W-01 block rule: an HTTP 403 or 429 response pauses the provider. No retry."""
        response = await self._send(method, url, kwargs)
        assert self._provider_key is not None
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

    async def note_failure(self, reason_code: str, detail: Mapping[str, Any] | None = None) -> None:
        """Count one failure that the connector found in a valid response (design section 8.2).

        Examples: "empty_part" (200 with zero rows for a part that had rows), "schema_failure".
        A provider with no error policy only logs the failure.
        """
        if self.guard is None:
            log.warning("The provider %s gave a failure: %s.", self._provider_key, reason_code)
            return
        await self.guard.note_failure(reason_code, detail)

    async def get(self, url: str, **kwargs: Any) -> EgressResponse:
        return await self.request("GET", url, **kwargs)

    async def post(self, url: str, **kwargs: Any) -> EgressResponse:
        return await self.request("POST", url, **kwargs)
