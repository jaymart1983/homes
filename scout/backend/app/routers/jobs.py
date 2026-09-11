"""
Job status API for the Web UI activity view.

  GET /jobs            registered scrape jobs + their last run
  GET /jobs/runs       recent run history (incl. captcha-paused runs)
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from ..db import is_up, pool
from ..permissions import need

router = APIRouter(prefix="/jobs", tags=["jobs"])


@router.get("", dependencies=[need("queue:view")])
async def jobs():
    if not is_up():
        raise HTTPException(503, "database unavailable")
    async with pool().acquire() as conn:
        rows = await conn.fetch(
            """SELECT j.id, j.kind, j.target, j.enabled,
                      r.status AS last_status, r.started_at AS last_started,
                      r.finished_at AS last_finished, r.rows_written, r.error
               FROM scrape_jobs j
               LEFT JOIN LATERAL (
                   SELECT * FROM job_runs WHERE job_id = j.id
                   ORDER BY started_at DESC LIMIT 1
               ) r ON TRUE
               ORDER BY j.id""")
    return [dict(r) for r in rows]


@router.get("/runs", dependencies=[need("queue:view")])
async def runs(limit: int = Query(50, ge=1, le=500)):
    if not is_up():
        raise HTTPException(503, "database unavailable")
    async with pool().acquire() as conn:
        rows = await conn.fetch(
            """SELECT id, job_id, status, started_at, finished_at, rows_written, error
               FROM job_runs ORDER BY started_at DESC LIMIT $1""", limit)
    return [dict(r) for r in rows]
