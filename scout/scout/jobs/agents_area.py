"""Fire gate of the area research jobs (work package OPT-RESEARCH).

Sources: PLAN.md section 13.9 (optional parts), subsystem-ai-agents.md sections 3.2 and 6.8.

agents_fire.fire_due_jobs() calls gate_area_job() for each due job of the kind area_research, inside the
transaction that holds the row lock of the job. The other rules of the queue apply without change:
the pause agents.paused, the egress switches, the repair rules, the retry rules and the fire limit of a tick.

Rules of the gate:
1. The setting optional.area_research is off: the job waits. The worker sends no fire.
2. The job has no request row: the job becomes "cancelled". The session has no question to read.
3. The worker started WEEKLY_FIRES cloud sessions for area jobs this week (or the lower value of
   agents.caps.area_weekly): the job waits until the next Monday 00:00 local time.
   The limit counts fires, not jobs. The earlier fires of this job count also. Thus a job that the
   repair rules put back in the queue does not fire again when the limit is used.
The fire text is job:<id>. The question of the person never goes into the request.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from psycopg import AsyncConnection

from scout.core import area_research
from scout.jobs import agents_fire as af

log = logging.getLogger(__name__)


async def gate_area_job(conn: AsyncConnection, job: Any, now: datetime, report: af.TickReport) -> bool:
    """Check one due area research job. Return True when the job can fire now."""
    if not await area_research.read_switch(conn):
        report.deferred[job.id] = "switch_off"
        af._warn_once(
            "area_switch_off",
            "The setting %s is off. The area research jobs wait in the queue.",
            area_research.SWITCH_KEY,
        )
        return False
    cur = await conn.execute("SELECT 1 FROM core.area_research_request WHERE job_id = %s", (job.id,))
    if await cur.fetchone() is None:
        await conn.execute(
            """
            UPDATE jobs.agent_job SET state = 'cancelled', finished_at = %s,
                   error = 'The job has no area research request.'
             WHERE id = %s
            """,
            (now, job.id),
        )
        report.cancelled.append(job.id)
        log.warning("The agent job %s is cancelled. It has no area research request.", job.id)
        return False
    limit = await area_research.read_weekly_limit(conn)
    # The count includes the earlier fires of this job. Each fire started one cloud session.
    used = await area_research.fires_this_week(conn, af.week_start(now))
    if used >= limit:
        monday = af.next_monday(now)
        await conn.execute("UPDATE jobs.agent_job SET not_before = %s WHERE id = %s", (monday, job.id))
        report.deferred[job.id] = "weekly_limit"
        log.info(
            "The weekly limit of %s area research sessions is used. The agent job %s waits until %s.",
            limit,
            job.id,
            monday.isoformat(),
        )
        return False
    return True
