"""Shared request rules of the event connectors (work package EVT-01).

1. Daily limit. Before each request, the connector counts the requests of the provider today
   (America/Denver day) in the ledger jobs.request_log. The limit is the code limit of the connector,
   or a lower jobs.provider.daily_request_budget. A setting can lower the limit only.
2. Stop rule (proposal-data-first.md section 7.3). An HTTP 403 or 429 response stops the feed for 24 hours.
   The gate (scout.ingest.gate) records the block and pauses the provider. Then extend_pause() makes
   the pause 24 hours long. The run ends with outcome "blocked". The connector does not retry in a loop.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from psycopg_pool import AsyncConnectionPool

from scout.ingest.provider_state import SendRefused

log = logging.getLogger(__name__)

DAY_TIMEZONE = "America/Denver"
STOP_PAUSE = timedelta(hours=24)
#: Outcomes of jobs.request_log that mean "the request left the process".
SENT_OUTCOMES = ("sent", "ok", "http_error", "network_error", "timeout")


class DailyLimitReached(SendRefused):
    """The provider reached its request limit of the day. The request did not leave.

    The run outcome is "budget".
    """

    outcome = "budget"


_DAY_COUNT_SQL = """
SELECT (SELECT count(*) FROM jobs.request_log
         WHERE provider_key = %(key)s
           AND outcome = ANY(%(outcomes)s)
           AND at >= (date_trunc('day', now() AT TIME ZONE %(tz)s) AT TIME ZONE %(tz)s)),
       (SELECT daily_request_budget FROM jobs.provider WHERE key = %(key)s)
"""


def daily_limit(code_limit: int, budget: int | None) -> int:
    """Return the limit of the day: the code limit, or a lower provider setting."""
    return code_limit if budget is None else max(0, min(code_limit, budget))


async def requests_left_today(
    pool: AsyncConnectionPool, provider_key: str, code_limit: int
) -> tuple[int, int]:
    """Return (requests left today, limit of the day) of a provider."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            _DAY_COUNT_SQL, {"key": provider_key, "outcomes": list(SENT_OUTCOMES), "tz": DAY_TIMEZONE}
        )
        row = await cur.fetchone()
    sent, budget = (int(row[0]), row[1]) if row else (0, None)
    limit = daily_limit(code_limit, budget)
    return max(0, limit - sent), limit


async def check_daily_limit(pool: AsyncConnectionPool, provider_key: str, code_limit: int) -> int:
    """Raise DailyLimitReached when no request is left today. Return the count of requests left."""
    left, limit = await requests_left_today(pool, provider_key, code_limit)
    if left <= 0:
        raise DailyLimitReached(
            provider_key,
            f"The provider {provider_key} sent {limit} requests today. The limit is {limit}. "
            "The request did not leave.",
        )
    return left


async def extend_pause(pool: AsyncConnectionPool, provider_key: str) -> None:
    """Make the pause of a blocked provider 24 hours long (the stop rule of section 7.3)."""
    async with pool.connection() as conn:
        await conn.execute(
            """
            UPDATE jobs.provider
               SET paused_until = greatest(coalesce(paused_until, now()), now() + %s),
                   pause_reason = left(coalesce(pause_reason, '')
                                       || ' The event stop rule pauses the provider for 24 hours.', 500),
                   updated_at = now()
             WHERE key = %s
            """,
            (STOP_PAUSE, provider_key),
        )
    log.warning("The stop rule paused the provider %s for 24 hours after a block response.", provider_key)
