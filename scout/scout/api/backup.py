"""Admin > Settings > Backups: the database backup job of the worker (work package DB-BACKUP).

Routes (admin only):
- GET  /api/settings/backup       The settings, the next run and the last 10 runs.
- PUT  /api/settings/backup       Save the settings. The schedule row ops.db_backup follows them.
- POST /api/settings/backup/run   Queue one backup now. A backup that waits or runs gives "already".

Rules:
- Each route needs a full session of the admin. Each change needs the Origin header and the CSRF token.
- The settings are rows of ops.setting (scout.jobs.db_backup). Each changed key writes one ops.audit_log row
  with no value (the table rule for ops.setting).
- The app writes the schedule row: enabled and the next due time from backup.time (America/Denver).
- The run route queues the connector job db-backup on the queue "default". The queueing lock lets one job
  wait at a time. The worker runs it. The app never runs pg_dump.
- The responses hold no path of the server and no secret.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StringConstraints

from scout.auth.deps import check_change, get_pools, require_admin
from scout.auth.sessions import SessionInfo
from scout.jobs import db_backup as job

router = APIRouter(
    prefix="/api/settings/backup",
    tags=["settings-backup"],
    dependencies=[Depends(require_admin), Depends(check_change)],
)

Admin = Annotated[SessionInfo, Depends(require_admin)]

ROUTE = "PUT /api/settings/backup"
RUNS_SHOWN = 10
# Procrastinate values of the connector job (scout.jobs.tasks.defer_connector_run).
RUN_TASK = "scout:connector.run"
RUN_QUEUE = "default"
RUN_LOCK = f"connector:{job.CONNECTOR_KEY}"
QUEUEING_LOCK = f"run:{job.CONNECTOR_KEY}:-"


class BackupSettingsBody(BaseModel):
    """Body of a settings change. Each field is required."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: StrictBool
    time: Annotated[str, StringConstraints(pattern=job.TIME_RE.pattern)]
    keep_daily: Annotated[
        StrictInt, Field(ge=job.KEEP_LIMITS["keep_daily"][0], le=job.KEEP_LIMITS["keep_daily"][1])
    ]
    keep_weekly: Annotated[
        StrictInt, Field(ge=job.KEEP_LIMITS["keep_weekly"][0], le=job.KEEP_LIMITS["keep_weekly"][1])
    ]
    keep_monthly: Annotated[
        StrictInt, Field(ge=job.KEEP_LIMITS["keep_monthly"][0], le=job.KEEP_LIMITS["keep_monthly"][1])
    ]


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


async def _job_state(conn: AsyncConnection) -> str | None:
    """Return "waiting" or "running" when a backup job is in the queue, else None."""
    cur = await conn.execute(
        """
        SELECT status FROM jobs.procrastinate_jobs
         WHERE lock = %s AND status IN ('todo', 'doing')
         ORDER BY status = 'doing' DESC LIMIT 1
        """,
        (RUN_LOCK,),
    )
    row = await cur.fetchone()
    if row is None:
        return None
    return "running" if row[0] == "doing" else "waiting"


async def _status(conn: AsyncConnection) -> dict[str, Any]:
    settings = await job.read_settings(conn)
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        "SELECT enabled, next_due_at FROM jobs.schedule WHERE kind = %s AND area_id IS NULL",
        (job.SCHEDULE_KIND,),
    )
    schedule = await cur.fetchone()
    await cur.execute(
        """
        SELECT id, started_at, finished_at, outcome, size_bytes, error
          FROM ops.backup_log
         WHERE kind = 'dump' AND target = %s
         ORDER BY started_at DESC, id DESC
         LIMIT %s
        """,
        (job.LOG_TARGET, RUNS_SHOWN),
    )
    runs = [
        {
            "id": r["id"],
            "started_at": _iso(r["started_at"]),
            "finished_at": _iso(r["finished_at"]),
            "result": r["outcome"] or "running",
            "size_bytes": r["size_bytes"],
            "error": r["error"],
        }
        for r in await cur.fetchall()
    ]
    next_run = schedule["next_due_at"] if schedule and schedule["enabled"] else None
    return {
        "settings": settings.as_dict(),
        "timezone": job.LOCAL_TZ,
        "limits": {k: {"min": low, "max": high} for k, (low, high) in job.KEEP_LIMITS.items()},
        "next_run_at": _iso(next_run),
        "job": await _job_state(conn),
        "runs": runs,
    }


async def _write(conn: AsyncConnection, key: str, value: Any, actor: str) -> bool:
    """Write one setting. Return True when the value changed. Write one audit row for a change."""
    cur = await conn.execute("SELECT value FROM ops.setting WHERE key = %s FOR UPDATE", (key,))
    row = await cur.fetchone()
    if row is not None and type(row[0]) is type(value) and row[0] == value:
        return False
    await conn.execute(
        """
        INSERT INTO ops.setting (key, value, updated_by) VALUES (%s, %s, %s)
        ON CONFLICT (key) DO UPDATE
           SET value = EXCLUDED.value, updated_by = EXCLUDED.updated_by, updated_at = now()
        """,
        (key, Jsonb(value), actor),
    )
    # The audit row of ops.setting holds no value (constraint audit_log_no_secret_value).
    await conn.execute(
        "INSERT INTO ops.audit_log (actor, channel, route, table_name, row_id, action, field)"
        " VALUES (%s, 'ui', %s, 'ops.setting', %s, %s, 'value')",
        (actor, ROUTE, key, "insert" if row is None else "update"),
    )
    return True


async def _ensure_schedule(conn: AsyncConnection) -> None:
    """Insert the schedule row when it is missing (the migration 1121 adds it)."""
    await conn.execute(
        """
        INSERT INTO jobs.schedule (kind, provider_key, area_id, params, run_interval, enabled)
        VALUES (%s, NULL, NULL, '{}', interval '1 day', false)
        ON CONFLICT (kind, area_id) DO NOTHING
        """,
        (job.SCHEDULE_KIND,),
    )


@router.get("")
async def get_backup(request: Request, response: Response, admin: Admin) -> dict:
    """Return the settings, the next run and the last runs."""
    response.headers["Cache-Control"] = "no-store"
    async with get_pools(request).app.connection() as conn:
        return await _status(conn)


@router.put("")
async def save_backup(body: BackupSettingsBody, request: Request, response: Response, admin: Admin) -> dict:
    """Save the settings. Set the schedule row from them. Return the new status and the changed keys."""
    response.headers["Cache-Control"] = "no-store"
    settings = job.BackupSettings(**body.model_dump())
    actor = f"user:{admin.user_id}"
    changed: list[str] = []
    async with get_pools(request).app.connection() as conn:
        async with conn.transaction():
            for key, value in settings.rows():
                if await _write(conn, key, value, actor):
                    changed.append(key)
            await _ensure_schedule(conn)
            await job.update_schedule(conn, settings, now=datetime.now(UTC))
        out = await _status(conn)
    out["changed"] = changed
    return out


@router.post("/run")
async def run_backup_now(request: Request, response: Response, admin: Admin) -> dict:
    """Queue one backup job. Return queued, or already when a backup job waits or runs."""
    response.headers["Cache-Control"] = "no-store"
    async with get_pools(request).app.connection() as conn:
        async with conn.transaction():
            state = await _job_state(conn)
            queued = False
            if state is None:
                cur = await conn.execute(
                    """
                    INSERT INTO jobs.procrastinate_jobs (queue_name, task_name, lock, queueing_lock, args)
                    VALUES (%s, %s, %s, %s, %s)
                    ON CONFLICT (queueing_lock) WHERE status = 'todo' DO NOTHING RETURNING id
                    """,
                    (
                        RUN_QUEUE,
                        RUN_TASK,
                        RUN_LOCK,
                        QUEUEING_LOCK,
                        Jsonb(
                            {
                                "connector": job.CONNECTOR_KEY,
                                "area_id": None,
                                "schedule_id": None,
                                "requested_by": f"user:{admin.user_id}",
                                "params": {},
                            }
                        ),
                    ),
                )
                queued = await cur.fetchone() is not None
        out = await _status(conn)
    out["queued"] = "queued" if queued else "already"
    return out
