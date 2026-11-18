"""Fire gate of the AiR cloud research jobs (kind air_research, owner request 2026-11-17).

agents_fire.fire_due_jobs() calls gate_air_job() for each due job of the kind air_research, inside the
transaction that holds the row lock of the job. The other rules of the queue apply without change:
the pause agents.paused, the egress switches, the repair rules, the retry rules and the fire limit of a tick.

Rules of the gate:
1. The job has no AiR run, or the run is not open (cancelled, failed or done): the job becomes "cancelled".
2. DAILY_RUNS air jobs fired this local day (or the lower value of agents.caps.air_daily): the job waits
   until the next day 00:00 local time.
3. WEEKLY_RUNS air jobs fired this week (or the lower value of agents.caps.air_weekly): the job waits until
   the next Monday 00:00 local time.
The fire text is job:<id>. The task text of the person never goes into the request.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from psycopg import AsyncConnection

from scout.air import cloud
from scout.jobs import agents_fire as af

log = logging.getLogger(__name__)


async def gate_air_job(conn: AsyncConnection, job: Any, now: datetime, report: af.TickReport) -> bool:
    """Check one due AiR cloud research job. Return True when the job can fire now."""
    cur = await conn.execute(
        """
        SELECT r.state FROM jobs.agent_job j JOIN core.air_run r ON r.id = j.air_run_id WHERE j.id = %s
        """,
        (job.id,),
    )
    row = await cur.fetchone()
    if row is None or row[0] not in cloud.OPEN_RUN_STATES:
        await conn.execute(
            """
            UPDATE jobs.agent_job SET state = 'cancelled', finished_at = %s,
                   error = 'The AiR run is not open now.'
             WHERE id = %s
            """,
            (now, job.id),
        )
        report.cancelled.append(job.id)
        log.info("The agent job %s is cancelled. Its AiR run is not open.", job.id)
        return False
    if await cloud.active_runs(conn, exclude_job=job.id) >= cloud.PARALLEL_RUNS:
        # Round 4: 3 or fewer cloud runs at the same time. The job fires on a later tick.
        report.deferred[job.id] = "parallel_limit"
        log.info("%s AiR cloud runs are active. The agent job %s waits.", cloud.PARALLEL_RUNS, job.id)
        return False
    daily, weekly = await cloud.read_caps(conn)
    if await cloud.runs_since(conn, af.day_start(now), fired=True, exclude_job=job.id) >= daily:
        nxt = af.day_start(now) + timedelta(days=1)
        await conn.execute("UPDATE jobs.agent_job SET not_before = %s WHERE id = %s", (nxt, job.id))
        report.deferred[job.id] = "daily_limit"
        log.info("The daily limit of %s AiR cloud runs is used. The agent job %s waits.", daily, job.id)
        return False
    if await cloud.runs_since(conn, af.week_start(now), fired=True, exclude_job=job.id) >= weekly:
        monday = af.next_monday(now)
        await conn.execute("UPDATE jobs.agent_job SET not_before = %s WHERE id = %s", (monday, job.id))
        report.deferred[job.id] = "weekly_limit"
        log.info("The weekly limit of %s AiR cloud runs is used. The agent job %s waits.", weekly, job.id)
        return False
    return True
