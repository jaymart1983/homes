"""Worker heartbeat: one jobs.worker_heartbeat row each minute (PLAN.md section 13.3, row W-01).

After each row, the worker touches the alive file. The container health check reads the age of that file
(scout.jobs.health). Thus the health check needs no database password.
"""

from __future__ import annotations

import os
import platform
import secrets
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path

from psycopg_pool import AsyncConnectionPool

from scout.ingest.provider_state import read_global_pause

HEARTBEAT_INTERVAL_S = 60.0
# The worker deletes heartbeat rows older than this number of days.
HEARTBEAT_KEEP_DAYS = 7


def alive_file() -> Path:
    """Return the path of the alive file. The worker container has a tmpfs on /tmp."""
    return Path(
        os.environ.get("SCOUT_WORKER_ALIVE_FILE") or Path(tempfile.gettempdir()) / "scout-worker.alive"
    )


def _version() -> str:
    try:
        return metadata.version("scout")[:64]
    except metadata.PackageNotFoundError:
        return "unknown"


@dataclass(frozen=True)
class WorkerIdentity:
    """Identity of one worker process. A restart gives a new instance id."""

    instance: str = field(default_factory=lambda: secrets.token_hex(6))
    hostname: str = field(default_factory=lambda: platform.node()[:255] or "unknown")
    pid: int = field(default_factory=os.getpid)
    started_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    version: str = field(default_factory=_version)


async def write_heartbeat(pool: AsyncConnectionPool, ident: WorkerIdentity, path: Path | None = None) -> int:
    """Insert one heartbeat row, delete old rows and touch the alive file. Return the row id."""
    async with pool.connection() as conn, conn.transaction():
        paused = await read_global_pause(conn)
        cur = await conn.execute("SELECT count(*) FROM jobs.procrastinate_jobs WHERE status = 'doing'")
        running = await cur.fetchone()
        cur = await conn.execute(
            """
            INSERT INTO jobs.worker_heartbeat
                   (instance, hostname, pid, started_at, version, running_jobs, global_pause)
            VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id
            """,
            (
                ident.instance,
                ident.hostname,
                ident.pid,
                ident.started_at,
                ident.version,
                int(running[0]) if running else 0,
                paused,
            ),
        )
        row = await cur.fetchone()
        await conn.execute(
            "DELETE FROM jobs.worker_heartbeat WHERE at < now() - make_interval(days => %s)",
            (HEARTBEAT_KEEP_DAYS,),
        )
    target = path or alive_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.touch()
    os.utime(target)
    assert row is not None
    return int(row[0])
