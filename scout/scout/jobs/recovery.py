"""Recovery after a worker stop or crash.

1. Each unfinished jobs.run row with no live session gets outcome "error" (scout.ingest.runner).
2. Each queue job in state "doing" whose worker sent no heartbeat for STALLED_AFTER_S gets state "failed".
   The queue does not start it again. The next schedule tick or a person starts a new job.
   A new job starts a new run from the plan. It never continues the old run.
3. Each submission in the state queued or parsing that has no queue job gets a new parse job
   (scout.jobs.submission_parse.recover_submissions). This is the exception to rule 2: a person waits for
   the result of a submission and no schedule starts it again. After 3 ended jobs with no result, the
   submission gets the state failed with the code interrupted.
4. Each area report in state "running" whose run ended gets state "error" (scout.jobs.area_report).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

import procrastinate
from procrastinate.jobs import Status
from psycopg_pool import AsyncConnectionPool

from scout.ingest.runner import recover_interrupted_runs
from scout.jobs.submission_parse import recover_submissions

log = logging.getLogger(__name__)

# A Procrastinate worker updates its heartbeat each 10 s. A job is stalled after 5 minutes with no heartbeat.
STALLED_AFTER_S = 300.0


@dataclass
class RecoveryResult:
    runs: list[int] = field(default_factory=list)
    jobs: list[int] = field(default_factory=list)
    submissions_queued: list[int] = field(default_factory=list)
    submissions_failed: list[int] = field(default_factory=list)
    reports: list[int] = field(default_factory=list)


async def recover(
    pool: AsyncConnectionPool, app: procrastinate.App, *, stalled_after_s: float = STALLED_AFTER_S
) -> RecoveryResult:
    """End interrupted runs and stalled queue jobs. Start interrupted submissions again. Return the ids."""
    result = RecoveryResult(runs=await recover_interrupted_runs(pool))
    # Work package AI-4: a report whose run ended in a worker stop gets the state "error".
    from scout.jobs.area_report import recover_reports

    result.reports = await recover_reports(pool)
    for job in await app.job_manager.get_stalled_jobs(seconds_since_heartbeat=stalled_after_s):
        if job.id is None:
            continue
        await app.job_manager.finish_job(job, status=Status.FAILED, delete_job=False)
        result.jobs.append(job.id)
        log.warning(
            "The queue job %s (%s) stalled. Its worker stopped. "
            "The job is now failed. It does not start again.",
            job.id,
            job.task_name,
        )
    # After the stalled jobs, so that a submission of a stalled job has no queue job in this step.
    subs = await recover_submissions(pool)
    result.submissions_queued, result.submissions_failed = subs.queued, subs.failed
    return result
