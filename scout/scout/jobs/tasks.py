"""Scout queue tasks of the connector framework.

A task gets its database pool and its egress client from the worker (WorkerDeps in the job context).
The app container only defers jobs. It never runs a task.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import procrastinate
from procrastinate.exceptions import AlreadyEnqueued
from psycopg_pool import AsyncConnectionPool

from scout.ingest.connector import TransientError
from scout.ingest.gate import EgressClient
from scout.ingest.registry import get_connector
from scout.ingest.runner import RunError, execute_run

DEPS_KEY = "scout_deps"
RUN_TASK = "scout:connector.run"
REPROCESS_TASK = "scout:connector.reprocess"
# A transient error gets 2 more attempts, 5 minutes apart. Each other error ends the job as "failed".
MAX_TRANSIENT_ATTEMPTS = 2
TRANSIENT_WAIT_S = 300


@dataclass(frozen=True)
class WorkerDeps:
    """Objects that the worker gives to each task."""

    pool: AsyncConnectionPool
    egress: EgressClient | None = None


class TransientRunError(RunError):
    """A run ended with an error from a TransientError. The queue can retry the job."""


def _deps(context: procrastinate.JobContext) -> WorkerDeps:
    deps = (context.additional_context or {}).get(DEPS_KEY)
    if not isinstance(deps, WorkerDeps):
        raise RuntimeError(
            "The job context has no worker dependencies. Only the Scout worker can run this task."
        )
    return deps


def _summary(result: Any) -> dict[str, Any]:
    return {
        "run_id": result.run_id,
        "outcome": result.outcome,
        "records_seen": result.counters.records_seen,
        "requests_made": result.requests_made,
    }


async def connector_run(
    context: procrastinate.JobContext,
    *,
    connector: str,
    area_id: int | None = None,
    schedule_id: int | None = None,
    requested_by: str = "schedule",
    params: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Run one connector pull. A refused run ("blocked") ends the job as succeeded with no retry."""
    deps = _deps(context)
    try:
        result = await execute_run(
            deps.pool,
            get_connector(connector),
            area_id=area_id,
            schedule_id=schedule_id,
            requested_by=requested_by,
            params=params,
            egress=deps.egress,
        )
    except RunError as exc:
        if isinstance(exc.__cause__, TransientError):
            raise TransientRunError(exc.result) from exc.__cause__
        raise
    return _summary(result)


async def connector_reprocess(
    context: procrastinate.JobContext, *, connector: str, requested_by: str = "schedule"
) -> dict[str, Any]:
    """Run normalize() again on the stored raw records of the connector source. It sends 0 requests."""
    deps = _deps(context)
    result = await execute_run(deps.pool, get_connector(connector), reprocess=True, requested_by=requested_by)
    return _summary(result)


def build_blueprint() -> procrastinate.Blueprint:
    """Return a new blueprint with the Scout tasks.

    App.add_tasks_from() changes the blueprint that it gets. Thus each app gets a new blueprint.
    """
    bp = procrastinate.Blueprint()
    bp.task(
        name="connector.run",
        pass_context=True,
        retry=procrastinate.RetryStrategy(
            max_attempts=MAX_TRANSIENT_ATTEMPTS, wait=TRANSIENT_WAIT_S, retry_exceptions={TransientRunError}
        ),
    )(connector_run)
    bp.task(name="connector.reprocess", pass_context=True)(connector_reprocess)
    # JRN-01: the Scouting journal task. The import is here because journal.py imports this module.
    from scout.jobs.journal import register_journal_tasks

    register_journal_tasks(bp)

    # SUB-01: the parse job of the send_to_scout submissions. The import is late to avoid an import cycle.
    from scout.jobs.submission_parse import add_tasks as add_submission_tasks

    add_submission_tasks(bp)

    # CH-4: the AI turn of the shared chat. The import is late to avoid an import cycle.
    from scout.jobs.chat_turn import add_tasks as add_chat_tasks

    add_chat_tasks(bp)

    # Work package AI-4: the area report task (queue "interactive"). The import is here, because
    # scout.jobs.area_report reads the worker dependencies of this module.
    from scout.jobs.area_report import register_tasks

    register_tasks(bp)
    # Work package AI-5: the parcel handler and the parcel post step of the area report.
    from scout.records.parcel_context import install as install_parcel_context

    install_parcel_context()
    # Work package AI-6: the house permit handler and its steps. It runs after the parcel step.
    from scout.records.house_permits import install as install_house_permits

    install_house_permits()
    # AIR-PLAN 3.1: the tasks of the optional extension modules (notify, AiR).
    from scout.jobs.extensions import register_extension_tasks

    register_extension_tasks(bp)
    return bp


async def defer_connector_run(
    app: procrastinate.App,
    connector: str,
    *,
    area_id: int | None = None,
    schedule_id: int | None = None,
    requested_by: str = "schedule",
    params: Mapping[str, Any] | None = None,
    reprocess: bool = False,
) -> int | None:
    """Queue one run of a connector. Return the job id, or None when the same job waits in the queue already.

    The job goes to the queue of the connector. Two runs of one connector never run at the same time (lock).
    """
    conn_cls = get_connector(connector)
    lock = f"connector:{connector}"
    if reprocess:
        task = app.configure_task(
            REPROCESS_TASK, queue=conn_cls.queue, lock=lock, queueing_lock=f"reprocess:{connector}"
        )
        kwargs: dict[str, Any] = {"connector": connector, "requested_by": requested_by}
    else:
        task = app.configure_task(
            RUN_TASK,
            queue=conn_cls.queue,
            lock=lock,
            queueing_lock=f"run:{connector}:{area_id if area_id is not None else '-'}",
        )
        kwargs = {
            "connector": connector,
            "area_id": area_id,
            "schedule_id": schedule_id,
            "requested_by": requested_by,
            "params": dict(params or {}),
        }
    try:
        return await task.defer_async(**kwargs)
    except AlreadyEnqueued:
        return None
