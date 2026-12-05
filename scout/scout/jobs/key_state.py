"""Key presence for the Jobs page (work package L12, subsystem-listings.md section 10.1 step 7).

The RealtyAPI key is a file secret of the worker container only. The app container does not get it.
The worker thus reads the key file and writes the result to jobs.provider (migration 0180):
- key_state: present, missing or invalid.
- key_last4: the last 4 characters of a present key. Never more.
- key_checked_at: the time of the read.

The worker runs KeyStateTick in its maintenance loop. The tick reads the key file at the first step after
the start and then one time each hour. A key change thus shows on the Jobs page within one hour,
or at once after a worker restart.

The module never logs the key or its last 4 characters. It sends no request.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from psycopg_pool import AsyncConnectionPool

from scout.connectors.realtyapi_redfin_client import (
    DEFAULT_KEY_FILE,
    KEY_ENV,
    KEY_FILE_ENV,
    ApiKey,
    RealtyApiKeyError,
)

log = logging.getLogger("scout.key_state")

#: Providers that use the RealtyAPI key file. One key serves both endpoints.
KEYED_PROVIDERS: tuple[str, ...] = ("realtyapi-redfin", "realtyapi-realtor")
KEY_STATE_INTERVAL_S = 3600.0


@dataclass(frozen=True)
class KeyReport:
    """The state of the key file. last4 is set only for a present key."""

    state: str
    last4: str | None = field(default=None, repr=False)


def read_key_state(env: Mapping[str, str] | None = None) -> KeyReport:
    """Read the key as the RealtyAPI client reads it. Return the state and the last 4 characters.

    A key value in the environment or a key file that exists with a bad value gives "invalid".
    No value and no file gives "missing".
    """
    env = os.environ if env is None else env
    try:
        key = ApiKey.from_env(env)
    except RealtyApiKeyError:
        value = env.get(KEY_ENV)
        if value and value.strip():
            return KeyReport("invalid")
        path = Path(env.get(KEY_FILE_ENV) or DEFAULT_KEY_FILE)
        return KeyReport("invalid" if path.exists() else "missing")
    return KeyReport("present", key.last4())


async def publish_key_state(pool: AsyncConnectionPool, env: Mapping[str, str] | None = None) -> KeyReport:
    """Read the key file and write the result to each keyed provider row. Return the report."""
    report = read_key_state(env)
    async with pool.connection() as conn:
        cur = await conn.execute(
            """
            UPDATE jobs.provider
               SET key_state = %s, key_last4 = %s, key_checked_at = now()
             WHERE key = ANY(%s)
            RETURNING key
            """,
            (report.state, report.last4, list(KEYED_PROVIDERS)),
        )
        rows = await cur.fetchall()
    if report.state == "present":
        log.info(
            "The RealtyAPI key is present. The worker wrote the key state to %s provider rows.", len(rows)
        )
    else:
        log.warning(
            "The RealtyAPI key is %s. Read the runbook scout/ops/runbooks/jobs-page.md, section 3.",
            report.state,
        )
    return report


@dataclass
class KeyStateTick:
    """Maintenance step of the worker: publish the key state at the first call and then each interval."""

    interval_s: float = KEY_STATE_INTERVAL_S
    env: Mapping[str, str] | None = None
    _last: float = field(default=0.0, repr=False)

    async def __call__(self, pool: AsyncConnectionPool) -> KeyReport | None:
        now = time.monotonic()
        if self._last != 0.0 and now - self._last < self.interval_s:
            return None
        self._last = now
        return await publish_key_state(pool, self.env)
