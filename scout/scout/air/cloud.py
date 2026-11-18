"""AiR cloud research: a researcher run in a Claude Code cloud task (owner request 2026-11-17).

A large AiR research run (photo review, listing review, area research) can run in the cloud task
"Scout AiR research" on the Claude plan of the owner, instead of per-token API requests. The AiR chat stays
on the API. The runbook is scout/ops/runbooks/air-cloud-agent.md.

Entry point of the research start: dispatch(conn, run_id).
- It returns True when the run goes to the cloud task. The caller then queues no API research job.
- It returns False when the cloud path is not available. The caller then queues the API runner
  (scout.air.store.queue_research).

The setting air.research_backend selects the backend:
- "api": each run uses the API runner. dispatch() always returns False.
- "auto" (install value): a run goes to the cloud when the cloud path is ready (cloud_status() is "ok").
  Else the run uses the API runner.
- "cloud": each run goes to the cloud. A run that is not ready waits in the agent queue until the owner
  turns the agents on, or until the cap allows the next fire. No run uses the API runner.
A missing or bad value counts as "auto".

The cloud path is ready when each check passes (cloud_status):
1. agents.paused is off (a missing or bad value counts as paused).
2. The egress switches allow the provider anthropic-agents (global pause, provider row, provider pause).
3. agents.triggers has a valid trigger id for the task "air".
4. The worker can read a valid token in the file secret agent_trigger_air.
5. Fewer than DAILY_RUNS air jobs started this local day, and fewer than WEEKLY_RUNS this week.
   The setting agents.caps can lower each limit ({"air_daily": n, "air_weekly": n}). It cannot raise it.
6. The worker sent fewer fires today than the daily fire limit of the provider anthropic-agents.

dispatch() creates the result File at once. The cloud session appends its sections to this File while it
works (agent tools of scout/mcp/tools/agent_air.py). The worker fires the job with the text job:<id> only
(scout/jobs/agents_fire.py and scout/jobs/agents_air.py).

The functions run in the transaction of the caller. They do not commit.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from psycopg import AsyncConnection, Error
from psycopg.rows import dict_row

from scout.air import events, store
from scout.jobs import agents_fire as af

log = logging.getLogger("scout.air.cloud")

BACKEND_KEY = "air.research_backend"
BACKENDS = ("auto", "cloud", "api")
DEFAULT_BACKEND = "auto"
TASK = "air"
KIND = af.KIND_AIR
ORIGIN = "chat"
# Cloud runs that can start each local day and each week (America/Denver). agents.caps can lower them.
DAILY_RUNS = 10
#: Round 4: cloud runs that can run at the same time (fired or claimed). A new run waits in the queue.
PARALLEL_RUNS = 3
WEEKLY_RUNS = 40
DAILY_CAP_KEY = "air_daily"
WEEKLY_CAP_KEY = "air_weekly"
# Each progress write of the session renews the lease to now + LEASE_STEP, but never past
# claimed_at + LEASE_MAX. A run with no write for LEASE_STEP goes back to the queue (repair rule of AG-6).
LEASE_STEP = timedelta(hours=2)
LEASE_MAX = timedelta(hours=10)
OPEN_RUN_STATES = ("queued", "running")
OPEN_JOB_STATES = ("queued", "fired", "claimed")
RUN_LABEL = {
    "photo_review": "Photo review",
    "listing_eval": "Listing review",
    "area_research": "Area research",
    "data_review": "Full review",
}
PLACEHOLDER = "AiR is working on this research in a cloud session. The sections appear here as it works."

READY = "ok"


@dataclass(frozen=True)
class Decision:
    """The backend of a new run. reason is "ok" or the first check of cloud_status() that failed."""

    backend: str
    reason: str


# ---------------------------------------------------------------- settings and checks


async def _setting(conn: AsyncConnection, key: str) -> Any:
    cur = await conn.execute("SELECT value FROM ops.setting WHERE key = %s", (key,))
    row = await cur.fetchone()
    return row[0] if row else None


async def read_backend(conn: AsyncConnection) -> str:
    """Return the value of air.research_backend. A missing or bad value gives "auto"."""
    value = await _setting(conn, BACKEND_KEY)
    return value if value in BACKENDS else DEFAULT_BACKEND


def _lower(value: object, limit: int) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < limit:
        return value
    return limit


async def read_caps(conn: AsyncConnection) -> tuple[int, int]:
    """Return (daily, weekly) cloud run limits. agents.caps can lower each limit."""
    caps = await _setting(conn, af.CAPS_KEY)
    caps = caps if isinstance(caps, Mapping) else {}
    return _lower(caps.get(DAILY_CAP_KEY), DAILY_RUNS), _lower(caps.get(WEEKLY_CAP_KEY), WEEKLY_RUNS)


async def runs_since(conn: AsyncConnection, start: datetime, *, fired: bool, exclude_job: int = 0) -> int:
    """Return the count of air jobs since start.

    fired=False counts the jobs that were created and not cancelled (a queued job fires soon).
    fired=True counts the jobs that fired (the gate uses it).
    """
    if fired:
        query = "SELECT count(*) FROM jobs.agent_job WHERE kind = %s AND id <> %s AND fired_at >= %s"
    else:
        query = (
            "SELECT count(*) FROM jobs.agent_job WHERE kind = %s AND id <> %s AND created_at >= %s"
            " AND state <> 'cancelled'"
        )
    cur = await conn.execute(query, (KIND, exclude_job, start))
    row = await cur.fetchone()
    return int(row[0]) if row else 0


async def active_runs(conn: AsyncConnection, *, exclude_job: int = 0) -> int:
    """Return the count of air jobs that run now (fired or claimed)."""
    cur = await conn.execute(
        "SELECT count(*) FROM jobs.agent_job WHERE kind = %s AND id <> %s AND state IN ('fired', 'claimed')",
        (KIND, exclude_job),
    )
    row = await cur.fetchone()
    return int(row[0]) if row else 0


async def _egress_ok(conn: AsyncConnection) -> bool:
    """Return True when the egress switches allow the provider anthropic-agents.

    A savepoint keeps the transaction of the caller usable when the role cannot read a table.
    """
    try:
        async with conn.transaction():
            await af.check_can_send(conn, af.PROVIDER_KEY)
    except af.SendRefused:
        return False
    except Error as exc:
        log.warning("The AiR cloud check cannot read the provider state (%s).", type(exc).__name__)
        return False
    return True


async def cloud_status(
    conn: AsyncConnection, *, tokens: af.TriggerTokens | None = None, now: datetime | None = None
) -> str:
    """Return "ok" when a cloud run can fire now. Else return the reason of the first failed check.

    Reasons: paused, egress_off, no_trigger, no_token, daily_cap, weekly_cap, fire_limit.
    The function never reads or logs the token value beyond the format check.
    """
    now = now or af.utcnow()
    if await af.read_agents_paused(conn):
        return "paused"
    if not await _egress_ok(conn):
        return "egress_off"
    if TASK not in await af.read_triggers(conn):
        return "no_trigger"
    if af._valid_token((tokens or af.FileTriggerTokens()).token_for(TASK)) is None:
        return "no_token"
    daily, weekly = await read_caps(conn)
    if await runs_since(conn, af.day_start(now), fired=False) >= daily:
        return "daily_cap"
    if await runs_since(conn, af.week_start(now), fired=False) >= weekly:
        return "weekly_cap"
    if await af._fires_today(conn, now) >= await af._daily_fire_limit(conn):
        return "fire_limit"
    return READY


async def decide(
    conn: AsyncConnection, *, tokens: af.TriggerTokens | None = None, now: datetime | None = None
) -> Decision:
    """Return the backend of a new run. Use it before the run row exists, for example for the run size."""
    backend = await read_backend(conn)
    if backend == "api":
        return Decision("api", "backend_api")
    status = await cloud_status(conn, tokens=tokens, now=now)
    if status == READY:
        return Decision("cloud", READY)
    if backend == "cloud":
        # The run waits in the agent queue. No API request is sent.
        return Decision("cloud", status)
    return Decision("api", status)


# ---------------------------------------------------------------- dispatch


def default_title(run: Mapping[str, Any]) -> str:
    """Return the File title of a run (the rule of scout.air.research.default_title)."""
    title = " ".join(str(run.get("file_title") or "").split())
    if title:
        return title[:120]
    return f"{RUN_LABEL.get(str(run['kind']), 'Research')}: {' '.join(str(run['task']).split())}"[:120]


async def _create_file(conn: AsyncConnection, run: Mapping[str, Any], title: str) -> int | None:
    try:
        from scout.core import files
    except ImportError:
        log.error("Run %s: scout.core.files is missing. The cloud run has no File.", run["id"])
        return None
    body = f"**Task:** {' '.join(str(run['task']).split())}\n\n_{PLACEHOLDER}_"
    return int(
        await files.create_file(
            conn, title=title, kind="research", body_md=body, actor="air", source_run_id=int(run["id"])
        )
    )


async def dispatch(
    conn: AsyncConnection,
    run_id: int,
    *,
    tokens: af.TriggerTokens | None = None,
    now: datetime | None = None,
    decision: Decision | None = None,
) -> bool:
    """Send a new research run to the cloud task. Return False when the caller must use the API runner.

    On True: the run has backend "cloud", a File and one queued air_research job. The caller must not call
    scout.air.store.queue_research for the run. The caller owns the transaction.
    decision: the result of decide() that the caller read in the same transaction before it wrote the run
    (for example to size the run). Without it, dispatch() calls decide().
    """
    decision = decision or await decide(conn, tokens=tokens, now=now)
    if decision.backend != "cloud":
        log.info("Run %s uses the API runner (%s).", run_id, decision.reason)
        return False
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            "SELECT id, thread_id, kind, task, file_title, state, file_id, requested_by_user_id,"
            " (SELECT count(*) FROM core.air_run_item i WHERE i.run_id = r.id) AS items"
            " FROM core.air_run r WHERE id = %s FOR UPDATE",
            (run_id,),
        )
        run = await cur.fetchone()
    if run is None or run["state"] not in OPEN_RUN_STATES:
        log.warning("Run %s is not open. It does not go to the cloud.", run_id)
        return False
    title = default_title(run)
    file_id = run["file_id"] or await _create_file(conn, run, title)
    await conn.execute(
        "UPDATE core.air_run SET backend = 'cloud', file_id = %s,"
        " progress_total = CASE WHEN %s > 0 THEN %s ELSE 0 END, updated_at = now() WHERE id = %s",
        (file_id, int(run["items"]), int(run["items"]), run_id),
    )
    user = run["requested_by_user_id"]
    queued = await af.queue_agent_job(
        conn,
        KIND,
        requested_by=f"user:{user}" if user else "air",
        origin=ORIGIN,
        air_run_id=run_id,
        now=now,
    )
    await events.emit_run(conn, run_id)
    log.info(
        "Run %s goes to the cloud task (agent job %s, %s). The File is %s.",
        run_id,
        queued.job_id,
        decision.reason,
        file_id,
    )
    return True


# ---------------------------------------------------------------- run end


async def finish_run(
    conn: AsyncConnection, run_id: int, state: str, *, error: str | None = None
) -> dict[str, Any] | None:
    """End an open cloud run: state done, failed or cancelled. Write the event message and the run events.

    Return the run row, or None when the run was not open. The notification of the requester follows.
    """
    if state not in ("done", "failed", "cancelled"):
        raise ValueError(f"The end state {state!r} is not valid.")
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            "UPDATE core.air_run SET state = %s, error = %s, finished_at = now(), updated_at = now()"
            " WHERE id = %s AND state = ANY(%s)"
            " RETURNING id, thread_id, kind, task, file_title, file_id, requested_by_user_id",
            (state, (error or None) and error[:1000], run_id, list(OPEN_RUN_STATES)),
        )
        run = await cur.fetchone()
    if run is None:
        return None
    title = default_title(run)
    file_id = run["file_id"]
    if state == "done":
        text = f"Research done: {title}"
    elif state == "cancelled":
        text = f"Research cancelled: {title}" + (" The File has the results so far." if file_id else "")
    else:
        text = f"Research failed: {title}. {error or ''}".strip()
    refs: list[dict[str, Any]] = [{"type": "file", "id": file_id, "label": title}] if file_id else []
    refs.append({"type": "run", "id": run_id, "label": title})
    message_id = await store.insert_message(
        conn, int(run["thread_id"]), role="event", body=text, refs=refs, run_id=run_id
    )
    await events.emit_message(conn, message_id)
    await events.emit_run(conn, run_id)
    if file_id:
        await events.emit(conn, int(run["thread_id"]), "file", {"file_id": file_id, "title": title})
        await _notify(conn, run, title, state)
    return dict(run)


async def _notify(conn: AsyncConnection, run: Mapping[str, Any], title: str, state: str) -> None:
    user_id = run.get("requested_by_user_id")
    if not user_id:
        return
    try:
        from scout import notify
    except ImportError:
        return
    body = title if state == "done" else f"{title} ({state})"
    try:
        async with conn.transaction():
            await notify.send(
                conn,
                user_id=int(user_id),
                kind="air.run_done",
                title="AiR research is ready",
                body=body,
                link=f"/?file={run['file_id']}",
                dedupe_key=f"air.run_done:{run['id']}",
            )
    except Exception:  # noqa: BLE001 - the File exists. A failed notification must not fail the run.
        log.exception("Run %s: the notification failed.", run["id"])


# ---------------------------------------------------------------- maintenance


_JOB_FAILED_TEXT = "The cloud session did not finish the research. Ask AiR again."


async def sync(conn: AsyncConnection) -> dict[str, int]:
    """Keep the cloud runs and their agent jobs in step. The worker tick calls it.

    1. A cancelled run with a job that did not fire yet (queued): the job becomes cancelled. A fired or
       claimed job sees the stop at its next progress write.
    2. An open cloud run whose last job failed or was cancelled, with no open job: the run fails.
    3. An open cloud run with no job at all (for example after a restore): the run fails.
    """
    out = {"jobs_cancelled": 0, "runs_failed": 0}
    cur = await conn.execute(
        """
        UPDATE jobs.agent_job j SET state = 'cancelled', finished_at = now(),
               error = 'The AiR run is not open now.'
          FROM core.air_run r
         WHERE j.kind = %s AND j.state = 'queued' AND r.id = j.air_run_id AND r.state <> ALL(%s)
        RETURNING j.id
        """,
        (KIND, list(OPEN_RUN_STATES)),
    )
    out["jobs_cancelled"] = len(await cur.fetchall())
    cur = await conn.execute(
        """
        SELECT r.id,
               (SELECT j.error FROM jobs.agent_job j WHERE j.air_run_id = r.id ORDER BY j.id DESC LIMIT 1)
          FROM core.air_run r
         WHERE r.backend = 'cloud' AND r.state = ANY(%s)
           AND NOT EXISTS (SELECT 1 FROM jobs.agent_job j WHERE j.air_run_id = r.id AND j.state = ANY(%s))
         ORDER BY r.id
         LIMIT 50
        """,
        (list(OPEN_RUN_STATES), list(OPEN_JOB_STATES)),
    )
    for run_id, job_error in await cur.fetchall():
        error = _JOB_FAILED_TEXT
        if job_error:
            error = f"{_JOB_FAILED_TEXT} Cause: {str(job_error)[:300]}"
        if await finish_run(conn, int(run_id), "failed", error=error):
            out["runs_failed"] += 1
            log.warning("Cloud run %s failed. Its agent job ended without a result.", run_id)
    return out
