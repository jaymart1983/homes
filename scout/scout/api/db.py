"""Database pools. Each pool uses one database role (proposal-data-first.md section 3.2).

- app: role scout_app. Auth, read API and settings.
- explorer: role scout_explorer. Explorer rows. This role has no right on the schema auth.
- readonly: role scout_readonly. The SQL console. Explicit table list, 5 second limit.
"""

from __future__ import annotations

from dataclasses import dataclass

from psycopg.conninfo import make_conninfo
from psycopg_pool import AsyncConnectionPool

from scout.api.config import Settings


def conninfo(settings: Settings, user: str, password: str, app_name: str) -> str:
    """Return a connection string for one role. Values are quoted by libpq rules."""
    return make_conninfo(
        host=settings.db_host,
        port=settings.db_port,
        dbname=settings.db_name,
        user=user,
        password=password,
        application_name=app_name,
        connect_timeout=10,
    )


@dataclass
class Pools:
    """The three connection pools of the app."""

    app: AsyncConnectionPool
    explorer: AsyncConnectionPool
    readonly: AsyncConnectionPool

    async def open(self) -> None:
        """Open each pool. The pools connect in the background and retry on failure."""
        for pool in (self.app, self.explorer, self.readonly):
            await pool.open(wait=False)

    async def close(self) -> None:
        """Close each pool."""
        for pool in (self.app, self.explorer, self.readonly):
            await pool.close()


def make_pools(settings: Settings) -> Pools:
    """Make the three pools. The pools do not connect before open()."""
    return Pools(
        app=AsyncConnectionPool(
            conninfo(settings, settings.db_app_user, settings.db_app_password, "scout-app"),
            min_size=1,
            max_size=8,
            open=False,
            name="app",
        ),
        explorer=AsyncConnectionPool(
            conninfo(settings, settings.db_explorer_user, settings.db_explorer_password, "scout-explorer"),
            min_size=0,
            max_size=4,
            open=False,
            name="explorer",
            # Autocommit: each explorer query opens its own read-only transaction.
            kwargs={"autocommit": True},
        ),
        readonly=AsyncConnectionPool(
            conninfo(settings, settings.db_readonly_user, settings.db_readonly_password, "scout-readonly"),
            min_size=0,
            max_size=2,
            open=False,
            name="readonly",
            kwargs={"autocommit": True},
        ),
    )
