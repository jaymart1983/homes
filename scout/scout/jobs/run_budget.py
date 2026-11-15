"""Budget layer of the worker egress client: one BudgetedClient for each run (work package L9b).

Sources: subsystem-listings.md sections 5.5 and 8.1, scout.egress.budget (work package L2).

The order of a request in a run is GatedHttp (switches) -> BudgetedClient (budget) -> EgressHttpClient
(deny list, allowlist, gap, ledger). scout.jobs.runtime builds the worker egress client with
budgeted_worker_egress(). Thus each run of the worker reserves its credits before each request.

Rules:
1. A request with a run id goes through the BudgetedClient of that run. The client counts the credits
   of the run (run_credits) and the balance difference of the run (L8 balance rule).
2. A connector can set a credit limit for its run with set_run_credit_limit() before its first request.
   The search refresh sets "number of parts x 1.5, plus 2" (design section 5.5). At the limit, the next
   request raises RunCreditLimitExceeded and does not leave.
3. A request with no run id (Web Push of MOB-01, photo keep fetches of L10b) goes to the egress client with
   no budget step, as before. These providers have no credit cost. A paid provider sends only in a run.
4. One request is free: GET https://redfin.realtyapi.io/openapi.json with no query (provider
   realtyapi-redfin). RealtyAPI charges no credit for this file (research/realtyapi-source.md). The counter
   thus counts no credit for it. The egress client still writes its ledger row.
5. The worker keeps the state of at most MAX_TRACKED_RUNS runs. The oldest state goes first.
"""

from __future__ import annotations

import logging
from collections import OrderedDict
from typing import Any
from urllib.parse import urlsplit

from psycopg_pool import AsyncConnectionPool

from scout.egress.budget import BudgetedClient
from scout.egress.http import worker_egress
from scout.ingest.gate import EgressClient, EgressResponse

log = logging.getLogger(__name__)

#: The worker keeps the budget state of this many runs. A run of the worker lasts at most a few hours.
MAX_TRACKED_RUNS = 256

#: Requests with no credit cost: (provider key, host, path). Only GET with no query and the default port.
FREE_REQUESTS = frozenset({("realtyapi-redfin", "redfin.realtyapi.io", "/openapi.json")})

_RUN_LIMITS: OrderedDict[int, int] = OrderedDict()


def is_free_request(method: str, url: str, provider_key: str) -> bool:
    """Return True for a request in FREE_REQUESTS. The check is exact: scheme, host, port, path and query."""
    if method.upper() != "GET":
        return False
    parts = urlsplit(url)
    try:
        port = parts.port
    except ValueError:
        return False
    if parts.scheme != "https" or port not in (None, 443) or parts.query or parts.fragment:
        return False
    host = (parts.hostname or "").lower()
    return (provider_key, host, parts.path) in FREE_REQUESTS


def set_run_credit_limit(run_id: int, limit: int) -> None:
    """Set the credit limit of one run. Call it before the first request of the run."""
    if limit < 1:
        raise ValueError("A run credit limit must be 1 or more.")
    _RUN_LIMITS[run_id] = limit
    _RUN_LIMITS.move_to_end(run_id)
    while len(_RUN_LIMITS) > MAX_TRACKED_RUNS:
        _RUN_LIMITS.popitem(last=False)


def run_credit_limit(run_id: int) -> int | None:
    """Return the credit limit of the run, or None when the run has no limit."""
    return _RUN_LIMITS.get(run_id)


def clear_run_limits() -> None:
    """Remove each run limit. Tests use this function."""
    _RUN_LIMITS.clear()


class RunBudgetEgress:
    """Egress client of the worker: a BudgetedClient for each run in front of the egress client."""

    def __init__(self, pool: AsyncConnectionPool, inner: EgressClient, *, container: str = "worker") -> None:
        self._pool = pool
        self._inner = inner
        self._container = container
        self._runs: OrderedDict[int, BudgetedClient] = OrderedDict()

    def run_client(self, run_id: int) -> BudgetedClient:
        """Return the BudgetedClient of the run. Make it at the first request of the run."""
        client = self._runs.get(run_id)
        if client is None:
            client = BudgetedClient(
                self._pool,
                self._inner,
                run_credit_limit=run_credit_limit(run_id),
                container=self._container,
            )
            self._runs[run_id] = client
            while len(self._runs) > MAX_TRACKED_RUNS:
                self._runs.popitem(last=False)
        else:
            self._runs.move_to_end(run_id)
        return client

    async def request(
        self, method: str, url: str, *, provider_key: str, run_id: int | None, **kwargs: Any
    ) -> EgressResponse:
        if run_id is None:
            return await self._inner.request(method, url, provider_key=provider_key, run_id=None, **kwargs)
        if is_free_request(method, url, provider_key):
            log.debug(
                "Run %s: the request to %s has no credit cost. The counter counts no credit.", run_id, url
            )
            return await self._inner.request(method, url, provider_key=provider_key, run_id=run_id, **kwargs)
        client = self.run_client(run_id)
        return await client.request(method, url, provider_key=provider_key, run_id=run_id, **kwargs)

    async def aclose(self) -> None:
        aclose = getattr(self._inner, "aclose", None)
        if aclose is not None:
            await aclose()


def budgeted_worker_egress(pool: AsyncConnectionPool) -> RunBudgetEgress:
    """Return the worker egress client with the budget of each run. scout.jobs.runtime uses this factory."""
    return RunBudgetEgress(pool, worker_egress(pool), container="worker")
