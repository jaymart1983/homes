"""Provider switches: global pause, enable switch, pause and block rule (proposal-data-first.md section 6.2).

Rules:
1. One setting (ops.setting key egress.global_pause) stops all providers.
   A missing or bad value means "paused".
2. A provider sends a request only when its row exists, enabled is true and paused_until is not in the future.
3. An HTTP 403 or 429 response is a block. A block pauses the full provider. The pause is in Postgres,
   so it survives a worker restart (check E-12).
4. Three blocks in sequence disable the provider and send a notification to the owner.
   A successful response ends the sequence.

Each function writes in its own short transaction. A rollback of the run data does not remove a pause.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from datetime import datetime, timedelta

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

log = logging.getLogger(__name__)

GLOBAL_PAUSE_KEY = "egress.global_pause"
BLOCK_STATUSES = frozenset({403, 429})
# Design value. Work package L8 can set a longer pause for each response type.
BLOCK_PAUSE = timedelta(hours=1)
# Upper limit for a Retry-After value. A bad header must not pause a provider for years.
MAX_BLOCK_PAUSE = timedelta(days=7)
BLOCKS_TO_DISABLE = 3


class SendRefused(Exception):
    """The provider switches refuse the request. The request did not leave the process."""

    outcome = "blocked"

    def __init__(self, provider_key: str | None, reason: str) -> None:
        super().__init__(reason)
        self.provider_key = provider_key
        self.reason = reason


class GlobalPauseOn(SendRefused):
    """The global pause is on. No provider sends a request."""


class ProviderDisabled(SendRefused):
    """The provider row does not exist or its enable switch is off."""


class ProviderPaused(SendRefused):
    """The provider is paused until a later time."""


class ProviderBlocked(SendRefused):
    """The provider answered with HTTP 403 or 429. The framework paused the provider."""


class NetworkNotAllowed(SendRefused):
    """The job must send no request, for example a reprocess job."""


@dataclass(frozen=True)
class ProviderState:
    """The switches of one jobs.provider row."""

    key: str
    enabled: bool
    paused_until: datetime | None
    pause_reason: str | None
    block_count: int
    now: datetime

    @property
    def paused(self) -> bool:
        return self.paused_until is not None and self.paused_until > self.now


def _pause_value_is_off(value: object) -> bool:
    """Return True only for an explicit "off" value. Each other value keeps the pause on (fail closed)."""
    if value is False:
        return True
    if isinstance(value, dict):
        return value.get("paused") is False
    return False


async def read_global_pause(conn: AsyncConnection) -> bool:
    """Return True when the global pause is on. A missing row or a bad value counts as "on"."""
    cur = await conn.execute("SELECT value FROM ops.setting WHERE key = %s", (GLOBAL_PAUSE_KEY,))
    row = await cur.fetchone()
    if row is None:
        return True
    return not _pause_value_is_off(row[0])


async def set_global_pause(conn: AsyncConnection, paused: bool, actor: str) -> None:
    """Set the global pause.

    The worker role cannot write ops.setting. The app and the owner use this function.
    """
    await conn.execute(
        """
        INSERT INTO ops.setting (key, value, updated_by) VALUES (%s, %s, %s)
        ON CONFLICT (key) DO UPDATE
           SET value = EXCLUDED.value, updated_by = EXCLUDED.updated_by, updated_at = now()
        """,
        (GLOBAL_PAUSE_KEY, Jsonb(paused), actor),
    )


async def read_provider(conn: AsyncConnection, key: str) -> ProviderState | None:
    """Return the switches of the provider, or None when the row does not exist."""
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        """
        SELECT key, enabled, paused_until, pause_reason, block_count, now() AS now
          FROM jobs.provider WHERE key = %s
        """,
        (key,),
    )
    row = await cur.fetchone()
    return None if row is None else ProviderState(**row)


async def check_can_send(conn: AsyncConnection, key: str | None) -> ProviderState:
    """Raise SendRefused unless the provider can send a request now.

    The order of the checks: global pause, provider row, enable switch, pause time.
    """
    if key is None:
        raise ProviderDisabled(None, "The job has no provider. It must send no request.")
    if await read_global_pause(conn):
        raise GlobalPauseOn(key, "The global pause is on. No provider sends a request.")
    state = await read_provider(conn, key)
    if state is None:
        raise ProviderDisabled(key, f"The provider {key} does not exist in jobs.provider.")
    if not state.enabled:
        reason = f"The provider {key} is disabled."
        if state.pause_reason:
            reason += f" Reason: {state.pause_reason}"
        raise ProviderDisabled(key, reason)
    if state.paused:
        assert state.paused_until is not None
        raise ProviderPaused(
            key,
            f"The provider {key} is paused until {state.paused_until.isoformat()}. "
            f"Reason: {state.pause_reason}",
        )
    return state


def _pause_length(retry_after_s: float | None) -> timedelta:
    """Return the pause length: the design value, or a longer Retry-After value up to the upper limit.

    The function never raises. A value that is not finite gives the design value.
    The function clamps a large value before timedelta(), so timedelta() cannot raise OverflowError.
    """
    pause = BLOCK_PAUSE
    if retry_after_s is not None and math.isfinite(retry_after_s) and retry_after_s > 0:
        seconds = min(float(retry_after_s), MAX_BLOCK_PAUSE.total_seconds())
        pause = max(pause, timedelta(seconds=seconds))
    return min(pause, MAX_BLOCK_PAUSE)


async def record_block(
    conn: AsyncConnection, key: str, status_code: int, retry_after_s: float | None = None
) -> ProviderState:
    """Pause the provider after an HTTP 403 or 429 response. Disable it at the third block in sequence.

    The function commits its own transaction. It returns the new provider state.
    """
    pause = _pause_length(retry_after_s)
    async with conn.transaction():
        cur = conn.cursor(row_factory=dict_row)
        await cur.execute(
            """
            UPDATE jobs.provider
               SET block_count  = block_count + 1,
                   paused_until = greatest(coalesce(paused_until, now()), now() + %(pause)s),
                   enabled      = CASE WHEN block_count + 1 >= %(limit)s THEN false ELSE enabled END,
                   pause_reason = format('HTTP %%s. Block %%s in sequence.', %(status)s::int, block_count + 1)
                                  || CASE WHEN block_count + 1 >= %(limit)s
                                          THEN ' The worker disabled the provider.' ELSE '' END,
                   updated_at   = now()
             WHERE key = %(key)s
            RETURNING key, enabled, paused_until, pause_reason, block_count, now() AS now
            """,
            {"pause": pause, "limit": BLOCKS_TO_DISABLE, "status": status_code, "key": key},
        )
        row = await cur.fetchone()
        if row is None:
            raise ProviderDisabled(key, f"The provider {key} does not exist in jobs.provider.")
        state = ProviderState(**row)
        if state.block_count >= BLOCKS_TO_DISABLE and not state.enabled:
            await conn.execute(
                """
                INSERT INTO ops.notification (user_id, kind, severity, title, body, link, refs)
                VALUES (NULL, 'provider.disabled', 'alert', %s, %s, '/jobs', %s)
                """,
                (
                    f"Provider {key} is disabled",
                    f"The provider {key} answered with HTTP {status_code} "
                    f"{state.block_count} times in sequence. The worker disabled it. "
                    "Find the cause. Then enable the provider again on the Jobs page.",
                    Jsonb({"provider": key, "status_code": status_code, "block_count": state.block_count}),
                ),
            )
    if state.enabled:
        log.warning(
            "The provider %s answered with HTTP %s. The worker paused the provider until %s.",
            key,
            status_code,
            state.paused_until.isoformat() if state.paused_until else "unknown",
        )
    else:
        log.error(
            "The provider %s answered with HTTP %s %s times in sequence. The worker disabled the provider.",
            key,
            status_code,
            state.block_count,
        )
    return state


async def record_success(conn: AsyncConnection, key: str) -> None:
    """End a block sequence after a successful response. The function writes only when the count is not 0."""
    await conn.execute(
        "UPDATE jobs.provider SET block_count = 0, updated_at = now() WHERE key = %s AND block_count <> 0",
        (key,),
    )
