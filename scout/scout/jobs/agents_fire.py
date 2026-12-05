"""Agent job queue and fire client (work package AG-6).

Sources: subsystem-ai-agents.md sections 3.1 to 3.3, 6.7, 6.8 and 9.3, subsystem-shared-chat.md 5b,
PLAN.md sections 8.3 and 13.7 (row AG-6).

The worker is the only process that calls the Anthropic /fire endpoint. The app writes job rows only.
The maintenance loop of the worker calls agents_tick() each minute. One tick does these steps:
1. Repair: a "fired" job without a claim after 30 minutes goes back to "queued". A "claimed" job with
   an expired lease goes back to "queued". Each repair adds 1 to attempts. Attempt 3 gives "failed".
2. Fire: each due "queued" job passes its checks. Then the worker sends one /fire request with the
   text "job:<id>". The request has no listing text.

Rules:
- The setting agents.paused stops all fires. A missing or bad value counts as "paused" (fail closed).
- The egress switches also apply: the global pause and the provider row anthropic-agents.
- A favorite job (origin "favorite") becomes "cancelled" when no favorite mark exists at its start time.
- Favorite research jobs: 10 or fewer fires each week. Job 11 waits until the next Monday 00:00 local time.
- Candidate runs: 1 scheduled run and 1 run from a person (chat, mcp or button) each local day.
- The setting agents.plan ("ultra" or "max") selects the caps. On "max" the reduced caps apply.
- A trigger token never goes to a log line, an error text, a notice or a NOTIFY payload.
- Daily fire limit: the worker counts today's ledger rows of the provider anthropic-agents before each fire.
  At jobs.provider.daily_request_budget (60 after install) the fires stop until the next local day.
  The worker checks this limit itself, because a fire has no run id and thus no BudgetedClient step.
- A fire with no clear answer (HTTP 5xx, a timeout or a network error) can have started a cloud session.
  It adds 1 to attempts and sets fired_at. Attempt 3 gives "failed" and a notice.
- A 2xx answer always sets fired_at, also when the session claimed the job first. The weekly and daily
  limits count fired_at.

The database trigger of migration 0820_ag_6_agents_fire.sql sends a NOTIFY on the channel "agent_job"
for each state change of jobs.agent_job. The worker code thus sends no NOTIFY itself.
"""

from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from scout.ingest.gate import EgressClient, EgressResponse
from scout.ingest.provider_state import SendRefused, check_can_send

log = logging.getLogger(__name__)

# Egress: the provider row of migration 0820 allows only this host and this path prefix.
PROVIDER_KEY = "anthropic-agents"
FIRE_HOST = "api.anthropic.com"
FIRE_PATH_PREFIX = "/v1/claude_code/routines/"
FIRE_URL = "https://" + FIRE_HOST + FIRE_PATH_PREFIX + "{trigger_id}/fire"
# Headers of each fire request (subsystem-ai-agents.md section 3.2 step 5, cloud-agents.md section 6).
ANTHROPIC_VERSION = "2026-10-21"
ANTHROPIC_BETA = "experimental-cc-routine-2026-04-01"

# NOTIFY channel of the database trigger. The app listens on it for the chat job cards.
NOTIFY_CHANNEL = "agent_job"

# Settings keys in ops.setting.
PAUSED_KEY = "agents.paused"
CANDIDATES_PAUSED_KEY = "agents.candidates_paused"
PLAN_KEY = "agents.plan"
TRIGGERS_KEY = "agents.triggers"
CAPS_KEY = "agents.caps"

LOCAL_TZ = ZoneInfo("America/Denver")

# Design values (subsystem-ai-agents.md sections 3.2, 6.7 and 6.8).
FAVORITE_DELAY = timedelta(minutes=10)
COLLECTOR_WAIT = timedelta(minutes=30)
CLAIM_TIMEOUT = timedelta(minutes=30)
MAX_ATTEMPTS = 3
FAILED_CANDIDATE_JOBS_TO_PAUSE = 3
DEFAULT_RETRY_AFTER = timedelta(minutes=5)
MAX_RETRY_AFTER = timedelta(hours=24)
NETWORK_RETRY = timedelta(minutes=5)
# The daily fire limit when jobs.provider.daily_request_budget is null (fail closed).
DEFAULT_DAILY_FIRE_LIMIT = 60
# Ledger outcomes of a request that did not leave. These rows do not count as fires.
NOT_SENT_OUTCOMES = ("denied", "budget", "paused")
# A tick sends 5 fires or fewer. The limits of Anthropic are 30 each hour for each task.
MAX_FIRES_PER_TICK = 5
# A tick reads 50 due jobs or fewer.
MAX_DUE_JOBS_PER_TICK = 50
MAX_SESSION_URL_CHARS = 500

KIND_FAVORITE = "favorite_research"
KIND_CANDIDATES = "candidate_screen"
# OPT-RESEARCH: free-text area research. The gate rules are in scout/jobs/agents_area.py.
KIND_AREA = "area_research"
# AiR cloud research: one AiR research run (core.air_run). The gate rules are in scout/jobs/agents_air.py.
KIND_AIR = "air_research"
# The task name of each job kind. The task name is also the name of the trigger and of the token file.
KIND_TASK = {KIND_FAVORITE: "favorite", KIND_CANDIDATES: "candidates", KIND_AREA: "area", KIND_AIR: "air"}
TASKS = ("favorite", "candidates", "area", "air")
ORIGINS = frozenset({"favorite", "schedule", "chat", "mcp", "button"})
# Candidate runs: one scheduled run and one run that a person started, each local day.
SCHEDULED_ORIGINS = frozenset({"schedule"})

TRIGGER_ID_RE = re.compile(r"^trig_[A-Za-z0-9_-]{1,128}$")
# A token is one line of URL-safe characters. A CR or LF would let a bad file inject a header.
TOKEN_RE = re.compile(r"^[A-Za-z0-9._~+/=-]{20,512}$")

NOTICE_LINK = "/settings/agents"
TRIGGER_INVALID_TITLE = "Trigger token invalid"


# ---------------------------------------------------------------- caps by plan


@dataclass(frozen=True)
class AgentCaps:
    """The caps of the agents for one Claude plan (subsystem-ai-agents.md sections 6.1, 6.8 and 9.3).

    main_daily and backlog_daily limit the screen items of each local day for all candidate runs together.
    verify_max limits the listings in the verify list of one run.
    favorite_weekly limits the favorite research fires of each week.
    orchestrator is the model alias that the candidate task must use. The owner sets it in the cloud task.
    candidate_earliest is the earliest local time for a scheduled candidate fire. None means no limit.
    """

    plan: str
    main_daily: int
    backlog_daily: int
    verify_max: int
    favorite_weekly: int
    orchestrator: str
    candidate_earliest: time | None = None

    @property
    def daily_listing_max(self) -> int:
        return self.main_daily + self.backlog_daily


PLAN_CAPS: Mapping[str, AgentCaps] = {
    # Ultra: the design values of section 6.8.
    "ultra": AgentCaps(
        "ultra", main_daily=30, backlog_daily=10, verify_max=8, favorite_weekly=10, orchestrator="opus"
    ),
    # Max: the reduced caps of PLAN.md section 8.3. The candidate run fires at 05:30 or later.
    "max": AgentCaps(
        "max",
        main_daily=15,
        backlog_daily=0,
        verify_max=6,
        favorite_weekly=10,
        orchestrator="sonnet",
        candidate_earliest=time(5, 30),
    ),
}
# A missing or bad plan value selects the lower caps (fail closed).
FALLBACK_PLAN = "max"
_CAP_FIELDS = ("main_daily", "backlog_daily", "verify_max", "favorite_weekly")


def caps_for(plan: object, overrides: object = None) -> AgentCaps:
    """Return the caps of the plan. The overrides can lower a cap. They can never raise a cap.

    An unknown plan gives the caps of FALLBACK_PLAN. A bad override value is ignored.
    """
    if isinstance(plan, str) and plan in PLAN_CAPS:
        caps = PLAN_CAPS[plan]
    else:
        caps = PLAN_CAPS[FALLBACK_PLAN]
    if isinstance(overrides, Mapping):
        lower: dict[str, int] = {}
        for name in _CAP_FIELDS:
            value = overrides.get(name)
            if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < getattr(caps, name):
                lower[name] = value
        if lower:
            caps = replace(caps, **lower)
    return caps


# ---------------------------------------------------------------- settings


async def _setting(conn: AsyncConnection, key: str) -> tuple[bool, Any, datetime | None]:
    """Return (found, value, updated_at) of one ops.setting row."""
    cur = await conn.execute("SELECT value, updated_at FROM ops.setting WHERE key = %s", (key,))
    row = await cur.fetchone()
    if row is None:
        return False, None, None
    return True, row[0], row[1]


def _is_off(value: object) -> bool:
    """Return True only for an explicit "off" value: false or {"paused": false}."""
    if value is False:
        return True
    if isinstance(value, Mapping):
        return value.get("paused") is False
    return False


async def read_agents_paused(conn: AsyncConnection) -> bool:
    """Return True when the agents are paused. A missing row or a bad value counts as "paused"."""
    found, value, _ = await _setting(conn, PAUSED_KEY)
    return not found or not _is_off(value)


async def read_candidates_paused(conn: AsyncConnection) -> tuple[bool, datetime | None]:
    """Return (paused, reset_at) of the candidate fires.

    A missing row means "not paused". An explicit "off" value gives reset_at = the time of that change.
    The rule of 3 failed candidate jobs counts only jobs that ended after reset_at. Each other value
    counts as "paused" (fail closed).
    """
    found, value, updated_at = await _setting(conn, CANDIDATES_PAUSED_KEY)
    if not found:
        return False, None
    if _is_off(value):
        return False, updated_at
    return True, updated_at


async def read_caps(conn: AsyncConnection) -> AgentCaps:
    """Return the caps of the plan in the setting agents.plan, lowered by the setting agents.caps."""
    found, plan, _ = await _setting(conn, PLAN_KEY)
    if not found or plan not in PLAN_CAPS:
        log.warning(
            "The setting %s is missing or not valid. The agents use the caps of the plan %s.",
            PLAN_KEY,
            FALLBACK_PLAN,
        )
    _, overrides, _ = await _setting(conn, CAPS_KEY)
    return caps_for(plan, overrides)


async def read_triggers(conn: AsyncConnection) -> dict[str, str]:
    """Return the valid trigger ids of the setting agents.triggers, for example {"favorite": "trig_..."}."""
    _, value, _ = await _setting(conn, TRIGGERS_KEY)
    out: dict[str, str] = {}
    if isinstance(value, Mapping):
        for task in TASKS:
            trig = value.get(task)
            if isinstance(trig, str) and TRIGGER_ID_RE.fullmatch(trig):
                out[task] = trig
    return out


async def pause_agents(conn: AsyncConnection, key: str = PAUSED_KEY) -> None:
    """Turn on agents.paused or agents.candidates_paused.

    The role scout_worker cannot write ops.setting. The function jobs.agents_set_pause of migration 0820
    can set only these two keys, and only to "paused". Only a person can turn a pause off.
    """
    await conn.execute("SELECT jobs.agents_set_pause(%s)", (key,))


# ---------------------------------------------------------------- trigger tokens


class TriggerTokens(Protocol):
    """Source of the per-task trigger tokens. The worker reads a token just before each fire."""

    def token_for(self, task: str) -> str | None: ...


class FileTriggerTokens:
    """Read each trigger token from a file secret: <directory>/agent_trigger_<task>.

    The default directory is /run/secrets (Docker file secrets of the worker). The variable
    SCOUT_AGENT_SECRETS_DIR can give another directory. The worker reads the file at each fire,
    so a new token works without a restart. Repr shows no token.
    """

    def __init__(self, directory: str | os.PathLike[str] | None = None) -> None:
        self.directory = Path(directory or os.environ.get("SCOUT_AGENT_SECRETS_DIR") or "/run/secrets")

    def __repr__(self) -> str:
        return f"FileTriggerTokens(directory={str(self.directory)!r})"

    def token_for(self, task: str) -> str | None:
        if task not in TASKS:
            return None
        path = self.directory / f"agent_trigger_{task}"
        try:
            text = path.read_text(encoding="utf-8").strip()
        except OSError as exc:
            # Log the path and the error type only. Never log the content of the file.
            _warn_once(
                f"token_file:{path}",
                "The worker cannot read the token file %s (%s). Check that the file exists, that uid 10001 "
                "owns it and that its mode is 0400.",
                path,
                type(exc).__name__,
            )
            return None
        return text or None


def _valid_token(token: str | None) -> str | None:
    if token and TOKEN_RE.fullmatch(token):
        return token
    return None


# ---------------------------------------------------------------- collector readiness

# A collector check returns True when the code collectors of the listing finished.
# The packages of the collectors (activity report, flood, parcel) register their check here.
# With no registered check, a favorite job does not wait. A check that returns False makes the job
# wait, but never longer than COLLECTOR_WAIT after the job was created.
CollectorCheck = Callable[[AsyncConnection, int, datetime], Awaitable[bool]]
_COLLECTOR_CHECKS: dict[str, CollectorCheck] = {}


def register_collector_check(name: str, check: CollectorCheck) -> None:
    """Register one collector check. The arguments of a check: connection, listing id, job creation time."""
    _COLLECTOR_CHECKS[name] = check


def unregister_collector_check(name: str) -> None:
    """Remove one collector check. Tests use this function."""
    _COLLECTOR_CHECKS.pop(name, None)


async def _collectors_ready(conn: AsyncConnection, listing_id: int, created_at: datetime) -> bool:
    for name, check in list(_COLLECTOR_CHECKS.items()):
        try:
            if not await check(conn, listing_id, created_at):
                return False
        except Exception:  # noqa: BLE001 - a bad check must not stop the queue.
            log.exception("The collector check %r failed. The job does not wait for it.", name)
    return True


# ---------------------------------------------------------------- time helpers


def utcnow() -> datetime:
    return datetime.now(UTC)


def week_start(now: datetime) -> datetime:
    """Return Monday 00:00 local time of the week of now, as an aware time."""
    local = now.astimezone(LOCAL_TZ)
    monday = local.date() - timedelta(days=local.weekday())
    return datetime.combine(monday, time(0), LOCAL_TZ)


def next_monday(now: datetime) -> datetime:
    """Return the next Monday 00:00 local time after now."""
    start = week_start(now)
    return datetime.combine(start.date() + timedelta(days=7), time(0), LOCAL_TZ)


def day_start(now: datetime) -> datetime:
    """Return 00:00 local time of the day of now."""
    return datetime.combine(now.astimezone(LOCAL_TZ).date(), time(0), LOCAL_TZ)


def _at_local(day: datetime, at: time | None) -> datetime:
    return datetime.combine(day.astimezone(LOCAL_TZ).date(), at or time(0), LOCAL_TZ)


def retry_after_delay(headers: Mapping[str, str]) -> timedelta:
    """Return the wait of a 429 or 503 response: the Retry-After seconds, or 5 minutes.

    A value below 1 second or a bad value gives the default. The upper limit is 24 hours.
    """
    for name, value in headers.items():
        if name.lower() == "retry-after":
            try:
                seconds = float(str(value).strip())
            except ValueError:
                return DEFAULT_RETRY_AFTER
            if seconds != seconds or seconds < 1:  # NaN or too small
                return DEFAULT_RETRY_AFTER
            return min(timedelta(seconds=seconds), MAX_RETRY_AFTER)
    return DEFAULT_RETRY_AFTER


# ---------------------------------------------------------------- queue


@dataclass(frozen=True)
class QueueResult:
    """Result of queue_agent_job. created is False when an open job for the same target exists."""

    job_id: int
    created: bool


async def queue_agent_job(
    conn: AsyncConnection,
    kind: str,
    *,
    requested_by: str,
    origin: str,
    listing_id: int | None = None,
    params: Mapping[str, Any] | None = None,
    not_before: datetime | None = None,
    now: datetime | None = None,
    air_run_id: int | None = None,
) -> QueueResult:
    """Write one "queued" agent job, or return the open job for the same kind and listing (or AiR run).

    - A favorite job (origin "favorite") gets not_before = now + 10 minutes.
    - Each other origin gets not_before = now, because a person or the schedule asked.
    - The unique index agent_job_open_ux allows one open job for each kind, listing and AiR run.
    - An air_research job needs air_run_id. The other kinds have no air_run_id.
      For a candidate job, an open job gives the log key "candidate_job_open" and no error.
    The caller owns the transaction.
    """
    if kind not in KIND_TASK:
        raise ValueError(f"The agent job kind {kind!r} is not known.")
    if origin not in ORIGINS:
        raise ValueError(f"The agent job origin {origin!r} is not known.")
    if kind == KIND_FAVORITE and listing_id is None:
        raise ValueError("A favorite_research job needs a listing id.")
    if kind != KIND_FAVORITE and listing_id is not None:
        raise ValueError(f"A {kind} job has no listing id.")
    if (kind == KIND_AIR) != (air_run_id is not None):
        raise ValueError("Only an air_research job has an AiR run id, and it needs one.")
    now = now or utcnow()
    if not_before is None:
        not_before = now + FAVORITE_DELAY if origin == "favorite" else now
    # The two unique indexes of migration 1291: agent_job_air_open_ux for an AiR run, agent_job_open_ux
    # for each other kind. The conflict target must repeat the index predicate.
    if kind == KIND_AIR:
        target = "(air_run_id) WHERE state IN ('queued', 'fired', 'claimed') AND kind = 'air_research'"
    else:
        target = (
            "(kind, coalesce(listing_id, 0)) WHERE state IN ('queued', 'fired', 'claimed')"
            " AND kind <> 'air_research'"
        )
    cur = await conn.execute(
        f"""
        INSERT INTO jobs.agent_job (kind, listing_id, air_run_id, requested_by, origin, params, not_before,
                                    created_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT {target}
        DO NOTHING
        RETURNING id
        """,  # noqa: S608 - target is one of two constant texts.
        (kind, listing_id, air_run_id, requested_by, origin, Jsonb(dict(params or {})), not_before, now),
    )
    row = await cur.fetchone()
    if row is not None:
        log.info("The agent job %s (%s, origin %s) is queued.", row[0], kind, origin)
        return QueueResult(int(row[0]), True)
    cur = await conn.execute(
        """
        SELECT id FROM jobs.agent_job
         WHERE kind = %s AND coalesce(listing_id, 0) = coalesce(%s::bigint, 0)
           AND coalesce(air_run_id, 0) = coalesce(%s::bigint, 0)
           AND state IN ('queued', 'fired', 'claimed')
        """,
        (kind, listing_id, air_run_id),
    )
    open_row = await cur.fetchone()
    if open_row is None:
        raise RuntimeError("The open agent job changed during the insert. Try again.")
    if kind == KIND_CANDIDATES:
        log.info("candidate_job_open: the open candidate job %s takes the new pool items.", open_row[0])
    else:
        log.info("The open agent job %s exists already. The worker adds no job.", open_row[0])
    return QueueResult(int(open_row[0]), False)


# ---------------------------------------------------------------- notices


async def _notice(
    conn: AsyncConnection, kind: str, severity: str, title: str, body: str, refs: Mapping[str, Any]
) -> None:
    """Write one notice to each admin (ops.notification with user_id null)."""
    await conn.execute(
        """
        INSERT INTO ops.notification (user_id, kind, severity, title, body, link, refs)
        VALUES (NULL, %s, %s, %s, %s, %s, %s)
        """,
        (kind, severity, title[:200], body[:4000], NOTICE_LINK, Jsonb(dict(refs))),
    )


# ---------------------------------------------------------------- tick


@dataclass
class TickReport:
    """Result of one agents_tick() call. Each list holds job ids."""

    requeued: list[int] = field(default_factory=list)
    failed: list[int] = field(default_factory=list)
    cancelled: list[int] = field(default_factory=list)
    fired: list[int] = field(default_factory=list)
    deferred: dict[int, str] = field(default_factory=dict)
    skipped: str | None = None


_warned: set[str] = set()


def _warn_once(key: str, message: str, *args: object) -> None:
    if key not in _warned:
        _warned.add(key)
        log.warning(message, *args)


def reset_warnings() -> None:
    """Forget the warnings that were logged one time. Tests use this function."""
    _warned.clear()


_FAIL_TEXT_CLAIM = (
    "The cloud session did not claim the job {n} times. The plan limit or the session limit can cause this."
)
_FAIL_TEXT_LEASE = "The cloud session did not finish the job {n} times. The lease ended each time."


async def repair_jobs(conn: AsyncConnection, now: datetime, report: TickReport) -> None:
    """Apply the repair rules of subsystem-ai-agents.md section 3.2. The caller owns the transaction."""
    cur = conn.cursor(row_factory=dict_row)
    # A fired job without a claim after 30 minutes.
    await cur.execute(
        """
        UPDATE jobs.agent_job
           SET attempts    = attempts + 1,
               state       = CASE WHEN attempts + 1 >= %(max)s THEN 'failed' ELSE 'queued' END,
               not_before  = CASE WHEN attempts + 1 >= %(max)s THEN not_before ELSE %(now)s END,
               finished_at = CASE WHEN attempts + 1 >= %(max)s THEN %(now)s END,
               error       = CASE WHEN attempts + 1 >= %(max)s THEN %(text)s ELSE error END
         WHERE state = 'fired' AND fired_at <= %(cutoff)s
        RETURNING id, kind, state, attempts, session_url, listing_id
        """,
        {
            "max": MAX_ATTEMPTS,
            "now": now,
            "cutoff": now - CLAIM_TIMEOUT,
            "text": _FAIL_TEXT_CLAIM.format(n=MAX_ATTEMPTS),
        },
    )
    rows = list(await cur.fetchall())
    # A claimed job whose lease ended. The old claim token stops working.
    await cur.execute(
        """
        UPDATE jobs.agent_job
           SET attempts         = attempts + 1,
               state            = CASE WHEN attempts + 1 >= %(max)s THEN 'failed' ELSE 'queued' END,
               not_before       = CASE WHEN attempts + 1 >= %(max)s THEN not_before ELSE %(now)s END,
               finished_at      = CASE WHEN attempts + 1 >= %(max)s THEN %(now)s END,
               error            = CASE WHEN attempts + 1 >= %(max)s THEN %(text)s ELSE error END,
               claimed_at       = NULL,
               lease_until      = NULL,
               claim_token_hash = NULL
         WHERE state = 'claimed' AND lease_until <= %(now)s
        RETURNING id, kind, state, attempts, session_url, listing_id
        """,
        {"max": MAX_ATTEMPTS, "now": now, "text": _FAIL_TEXT_LEASE.format(n=MAX_ATTEMPTS)},
    )
    leased = list(await cur.fetchall())
    if leased:
        # The open run of the job ends with the outcome lease_expired.
        await conn.execute(
            """
            UPDATE jobs.agent_run SET outcome = 'lease_expired', finished_at = %s
             WHERE job_id = ANY(%s) AND finished_at IS NULL
            """,
            (now, [r["id"] for r in leased]),
        )
    # A queued job that reached the attempt limit in another way.
    await cur.execute(
        """
        UPDATE jobs.agent_job
           SET state = 'failed', finished_at = %(now)s,
               error = coalesce(error, %(text)s)
         WHERE state = 'queued' AND attempts >= %(max)s
        RETURNING id, kind, state, attempts, session_url, listing_id
        """,
        {"max": MAX_ATTEMPTS, "now": now, "text": f"The job reached {MAX_ATTEMPTS} attempts."},
    )
    rows += leased + list(await cur.fetchall())
    for row in rows:
        if row["state"] == "queued":
            report.requeued.append(int(row["id"]))
            log.info("The agent job %s goes back to the queue. Attempt %s.", row["id"], row["attempts"])
            continue
        report.failed.append(int(row["id"]))
        log.warning("The agent job %s failed after %s attempts.", row["id"], row["attempts"])
        await _job_failed_notice(conn, row)


async def _job_failed_notice(conn: AsyncConnection, row: Mapping[str, Any]) -> None:
    """Write the notice agents.job_failed. row has id, kind, attempts, session_url and listing_id."""
    session = row["session_url"] or "none"
    await _notice(
        conn,
        "agents.job_failed",
        "warning",
        f"Agent job {row['id']} failed",
        f"The {row['kind']} job {row['id']} failed after {row['attempts']} attempts. "
        f"Last cloud session: {session}. "
        "Read the session in claude.ai. Then queue the job again if necessary.",
        {
            "job_id": row["id"],
            "kind": row["kind"],
            "listing_id": row["listing_id"],
            "session_url": session,
        },
    )


async def _check_candidate_failures(conn: AsyncConnection, report: TickReport) -> bool:
    """Pause the candidate fires after 3 failed candidate jobs in sequence. Return True when paused."""
    paused, reset_at = await read_candidates_paused(conn)
    if paused:
        return True
    cur = await conn.execute(
        """
        SELECT state FROM jobs.agent_job
         WHERE kind = %s AND state IN ('done', 'failed')
           AND coalesce(finished_at, created_at) > coalesce(%s::timestamptz, '-infinity')
         ORDER BY coalesce(finished_at, created_at) DESC, id DESC
         LIMIT %s
        """,
        (KIND_CANDIDATES, reset_at, FAILED_CANDIDATE_JOBS_TO_PAUSE),
    )
    states = [r[0] for r in await cur.fetchall()]
    if len(states) < FAILED_CANDIDATE_JOBS_TO_PAUSE or any(s != "failed" for s in states):
        return False
    await pause_agents(conn, CANDIDATES_PAUSED_KEY)
    await _notice(
        conn,
        "agents.candidates_paused",
        "alert",
        "Candidate search paused",
        f"The last {FAILED_CANDIDATE_JOBS_TO_PAUSE} candidate jobs failed. The worker paused the candidate "
        "fires. Find the cause. Then turn the candidate pause off in Settings > AI agents.",
        {"failed_in_sequence": FAILED_CANDIDATE_JOBS_TO_PAUSE},
    )
    log.error("%s candidate jobs failed in sequence. The worker paused the candidate fires.", len(states))
    return True


@dataclass(frozen=True)
class _Due:
    id: int
    kind: str
    listing_id: int | None
    origin: str
    created_at: datetime


async def _gate_job(
    conn: AsyncConnection, job: _Due, now: datetime, caps: AgentCaps, report: TickReport
) -> bool:
    """Check one due job. Return True when the job can fire now. Write the cancel or the new start time."""
    if job.kind == KIND_AREA:
        # The import is local, because agents_area imports this module.
        from scout.jobs import agents_area

        return await agents_area.gate_area_job(conn, job, now, report)
    if job.kind == KIND_AIR:
        # The import is local, because agents_air imports this module.
        from scout.jobs import agents_air

        return await agents_air.gate_air_job(conn, job, now, report)
    if job.kind == KIND_FAVORITE:
        assert job.listing_id is not None
        if job.origin == "favorite":
            cur = await conn.execute(
                """
                SELECT EXISTS (SELECT 1 FROM core.note
                                WHERE entity_type = 'listing' AND entity_id = %s
                                  AND is_favorite AND deleted_at IS NULL)
                """,
                (job.listing_id,),
            )
            row = await cur.fetchone()
            if not (row and row[0]):
                await conn.execute(
                    """
                    UPDATE jobs.agent_job SET state = 'cancelled', finished_at = %s,
                           error = 'Nobody marks the listing as a favorite now.'
                     WHERE id = %s
                    """,
                    (now, job.id),
                )
                report.cancelled.append(job.id)
                log.info("The agent job %s is cancelled. The listing has no favorite mark now.", job.id)
                return False
        if job.created_at + COLLECTOR_WAIT > now and not await _collectors_ready(
            conn, job.listing_id, job.created_at
        ):
            report.deferred[job.id] = "collectors"
            return False
        start = week_start(now)
        cur = await conn.execute(
            """
            SELECT count(*) FROM jobs.agent_job
             WHERE kind = %s AND id <> %s AND fired_at >= %s
            """,
            (KIND_FAVORITE, job.id, start),
        )
        row = await cur.fetchone()
        used = int(row[0]) if row else 0
        if used >= caps.favorite_weekly:
            monday = next_monday(now)
            await conn.execute("UPDATE jobs.agent_job SET not_before = %s WHERE id = %s", (monday, job.id))
            report.deferred[job.id] = "weekly_limit"
            log.info(
                "The weekly limit of %s research jobs is used. The agent job %s waits until %s.",
                caps.favorite_weekly,
                job.id,
                monday.isoformat(),
            )
            return False
        return True

    # candidate_screen
    scheduled = job.origin in SCHEDULED_ORIGINS
    if scheduled and caps.candidate_earliest is not None:
        earliest = _at_local(now, caps.candidate_earliest)
        if now < earliest:
            await conn.execute("UPDATE jobs.agent_job SET not_before = %s WHERE id = %s", (earliest, job.id))
            report.deferred[job.id] = "plan_start_time"
            return False
    origins = sorted(SCHEDULED_ORIGINS) if scheduled else sorted(ORIGINS - SCHEDULED_ORIGINS)
    cur = await conn.execute(
        """
        SELECT count(*) FROM jobs.agent_job
         WHERE kind = %s AND id <> %s AND fired_at >= %s AND origin = ANY(%s)
        """,
        (KIND_CANDIDATES, job.id, day_start(now), origins),
    )
    row = await cur.fetchone()
    if row and int(row[0]) >= 1:
        # Aware arithmetic in one zone adds wall time. The result is the next local day.
        tomorrow = day_start(now) + timedelta(days=1)
        nxt = _at_local(tomorrow, caps.candidate_earliest if scheduled else None)
        await conn.execute("UPDATE jobs.agent_job SET not_before = %s WHERE id = %s", (nxt, job.id))
        report.deferred[job.id] = "daily_run_limit"
        log.info("A candidate run of this kind fired today. The agent job %s waits until %s.", job.id, nxt)
        return False
    return True


def _response_json(response: EgressResponse) -> Mapping[str, Any]:
    """Return the JSON object of a response body, or an empty mapping."""
    try:
        reader = getattr(response, "json", None)
        if callable(reader):
            data = reader()
        else:
            raw = getattr(response, "content", None) or getattr(response, "body", None) or b""
            data = json.loads(raw[:65536]) if raw else {}
    except (ValueError, TypeError):
        return {}
    return data if isinstance(data, Mapping) else {}


def _session_url(body: Mapping[str, Any]) -> str | None:
    url = body.get("claude_code_session_url")
    if isinstance(url, str) and url.startswith("https://") and len(url) <= MAX_SESSION_URL_CHARS:
        if not any(ch.isspace() for ch in url):
            return url
    return None


async def _send_fire(egress: EgressClient, trigger_id: str, token: str, job_id: int) -> EgressResponse:
    headers = {
        "Authorization": f"Bearer {token}",
        "anthropic-version": ANTHROPIC_VERSION,
        "anthropic-beta": ANTHROPIC_BETA,
        "content-type": "application/json",
    }
    return await egress.request(
        "POST",
        FIRE_URL.format(trigger_id=trigger_id),
        provider_key=PROVIDER_KEY,
        run_id=None,
        headers=headers,
        json={"text": f"job:{job_id}"},
    )


_FAIL_TEXT_UNCLEAR = (
    "The fire request got no clear answer {n} times. The last cause: {cause}. "
    "A cloud session can have started each time."
)


async def _record_unclear_fire(
    conn: AsyncConnection, job: _Due, now: datetime, wait: timedelta, cause: str, report: TickReport
) -> None:
    """Record a fire with no clear answer: HTTP 5xx, a timeout or a network error.

    The caller owns the transaction.

    The request can have started a cloud session. Thus the fire adds 1 to attempts and sets fired_at.
    Attempt MAX_ATTEMPTS gives "failed" and a notice. Else the job waits and fires again.
    """
    # The session claimed the job while the request ran. The fire started that session.
    await conn.execute(
        "UPDATE jobs.agent_job SET fired_at = %s WHERE id = %s AND state = 'claimed'", (now, job.id)
    )
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        """
        UPDATE jobs.agent_job
           SET attempts    = attempts + 1,
               fired_at    = %(now)s,
               state       = CASE WHEN attempts + 1 >= %(max)s THEN 'failed' ELSE 'queued' END,
               not_before  = CASE WHEN attempts + 1 >= %(max)s THEN not_before ELSE %(next)s END,
               finished_at = CASE WHEN attempts + 1 >= %(max)s THEN %(now)s END,
               error       = CASE WHEN attempts + 1 >= %(max)s THEN %(text)s ELSE error END
         WHERE id = %(id)s AND state = 'queued'
        RETURNING id, kind, state, attempts, session_url, listing_id
        """,
        {
            "now": now,
            "max": MAX_ATTEMPTS,
            "next": now + wait,
            "text": _FAIL_TEXT_UNCLEAR.format(n=MAX_ATTEMPTS, cause=cause),
            "id": job.id,
        },
    )
    row = await cur.fetchone()
    if row is None:
        log.info(
            "The fire of the agent job %s got %s. The job is not queued now. The state stays.", job.id, cause
        )
        return
    if row["state"] == "failed":
        report.failed.append(job.id)
        report.deferred.pop(job.id, None)
        log.warning(
            "The fire of the agent job %s got %s. The job failed after %s attempts.",
            job.id,
            cause,
            row["attempts"],
        )
        await _job_failed_notice(conn, row)
        return
    log.warning(
        "The fire of the agent job %s got %s. Attempt %s. The job waits %s seconds.",
        job.id,
        cause,
        row["attempts"],
        int(wait.total_seconds()),
    )


async def _daily_fire_limit(conn: AsyncConnection) -> int:
    """Return the daily fire limit: jobs.provider.daily_request_budget of anthropic-agents, or the default."""
    cur = await conn.execute("SELECT daily_request_budget FROM jobs.provider WHERE key = %s", (PROVIDER_KEY,))
    row = await cur.fetchone()
    if row is None or row[0] is None:
        return DEFAULT_DAILY_FIRE_LIMIT
    return int(row[0])


async def _fires_today(conn: AsyncConnection, now: datetime) -> int:
    """Return the ledger rows of anthropic-agents since 00:00 local time. A refused request does not count."""
    cur = await conn.execute(
        """
        SELECT count(*) FROM jobs.request_log
         WHERE provider_key = %s AND at >= %s AND at < %s AND outcome <> ALL(%s)
        """,
        (PROVIDER_KEY, day_start(now), day_start(now) + timedelta(days=1), list(NOT_SENT_OUTCOMES)),
    )
    row = await cur.fetchone()
    return int(row[0]) if row else 0


async def _daily_limit_notice(conn: AsyncConnection, now: datetime, limit: int) -> None:
    """Write the notice agents.daily_fire_limit one time for each local day."""
    day = day_start(now).date().isoformat()
    cur = await conn.execute(
        "SELECT EXISTS (SELECT 1 FROM ops.notification WHERE kind = %s AND refs->>'day' = %s)",
        ("agents.daily_fire_limit", day),
    )
    row = await cur.fetchone()
    if row and row[0]:
        return
    await _notice(
        conn,
        "agents.daily_fire_limit",
        "alert",
        "Agent fire limit reached",
        f"The worker sent {limit} agent fires today. That is the daily limit of the provider {PROVIDER_KEY}. "
        "The jobs wait until 00:00 local time. A fire loop can cause this. "
        "Read the agent jobs and the worker log.",
        {"day": day, "limit": limit},
    )
    log.error("The worker sent %s agent fires today. The fires stop until the next local day.", limit)


async def _apply_response(
    conn: AsyncConnection, job: _Due, task: str, response: EgressResponse, now: datetime, report: TickReport
) -> bool:
    """Write the result of one fire. Return False when the worker must stop the fires of this tick."""
    status = int(response.status_code)
    if 200 <= status < 300:
        session = _session_url(_response_json(response))
        # The fire started a session. Record fired_at in each state, because the weekly and daily limits
        # count fired_at. The cloud session can claim the job before this answer arrives.
        cur = await conn.execute(
            """
            UPDATE jobs.agent_job
               SET fired_at = %s, session_url = coalesce(%s, session_url),
                   state = CASE WHEN state = 'queued' THEN 'fired' ELSE state END
             WHERE id = %s
            RETURNING state
            """,
            (now, session, job.id),
        )
        row = await cur.fetchone()
        report.fired.append(job.id)
        if row is not None and row[0] == "fired":
            log.info("The worker fired the agent job %s (%s). HTTP %s.", job.id, job.kind, status)
        else:
            log.info(
                "The worker fired the agent job %s (%s). HTTP %s. The job was not queued at the answer. "
                "The state stays %s. The worker recorded the fire time.",
                job.id,
                job.kind,
                status,
                row[0] if row is not None else "unknown",
            )
        return True
    if status == 429:
        # Anthropic refused the fire because of its rate limit. No session started. No attempt counts.
        wait = retry_after_delay(response.headers)
        await conn.execute(
            "UPDATE jobs.agent_job SET not_before = %s WHERE id = %s AND state = 'queued'",
            (now + wait, job.id),
        )
        report.deferred[job.id] = f"http_{status}"
        log.warning(
            "The fire of the agent job %s got HTTP %s. The job waits %s seconds.",
            job.id,
            status,
            int(wait.total_seconds()),
        )
        # The other jobs wait for the next tick.
        return False
    if status >= 500:
        wait = retry_after_delay(response.headers) if status == 503 else NETWORK_RETRY
        report.deferred[job.id] = f"http_{status}"
        await _record_unclear_fire(conn, job, now, wait, f"HTTP {status}", report)
        # Anthropic has a fault or is overloaded. The other jobs wait for the next tick.
        return False
    if status in (401, 403, 404):
        await conn.execute(
            """
            UPDATE jobs.agent_job SET state = 'failed', finished_at = %s, error = %s
             WHERE id = %s AND state = 'queued'
            """,
            (now, f"{TRIGGER_INVALID_TITLE} (HTTP {status}).", job.id),
        )
        await pause_agents(conn, PAUSED_KEY)
        await _notice(
            conn,
            "agents.trigger_invalid",
            "alert",
            TRIGGER_INVALID_TITLE,
            f"The fire request of the {task} task got HTTP {status}. The trigger token is not valid, or the "
            "task was deleted. The worker paused the agents. Make a new token for the task. Put it in the "
            "token file of the task. Then turn the agent pause off in Settings > AI agents.",
            {"job_id": job.id, "task": task, "status_code": status},
        )
        report.failed.append(job.id)
        log.error(
            "The fire of the agent job %s got HTTP %s. The trigger token of the task %s is not valid. "
            "The worker paused the agents.",
            job.id,
            status,
            task,
        )
        return False
    # 400 and each other 4xx: the task is probably paused, or the request is not valid.
    await conn.execute(
        """
        UPDATE jobs.agent_job SET state = 'failed', finished_at = %s, error = %s
         WHERE id = %s AND state = 'queued'
        """,
        (now, f"The fire request got HTTP {status}. The cloud task is probably paused.", job.id),
    )
    await _notice(
        conn,
        "agents.fire_refused",
        "warning",
        f"Agent task {task} refused a fire",
        f"The fire request of the agent job {job.id} got HTTP {status}. The {task} task is probably paused "
        "in claude.ai. Turn the task on. Then queue the job again.",
        {"job_id": job.id, "task": task, "status_code": status},
    )
    report.failed.append(job.id)
    log.error("The fire of the agent job %s got HTTP %s. The job failed.", job.id, status)
    return True


async def fire_due_jobs(
    pool: AsyncConnectionPool,
    *,
    egress: EgressClient | None,
    tokens: TriggerTokens,
    now: datetime,
    report: TickReport,
) -> None:
    """Fire the due queued jobs. The function opens its own transactions."""
    async with pool.connection() as conn:
        if await read_agents_paused(conn):
            report.skipped = "paused"
            log.debug("The agents are paused. The worker fires no job.")
            return
        cur = conn.cursor(row_factory=dict_row)
        await cur.execute(
            """
            SELECT id FROM jobs.agent_job
             WHERE state = 'queued' AND not_before <= %s
             ORDER BY not_before, id
             LIMIT %s
            """,
            (now, MAX_DUE_JOBS_PER_TICK),
        )
        due_ids = [int(r["id"]) for r in await cur.fetchall()]
    if not due_ids:
        return
    if egress is None:
        report.skipped = "no_egress"
        _warn_once(
            "no_egress", "The worker has no egress client. Work package L3 supplies it. No agent job fires."
        )
        return
    async with pool.connection() as conn:
        try:
            await check_can_send(conn, PROVIDER_KEY)
        except SendRefused as exc:
            report.skipped = "egress_refused"
            log.debug("The egress switches refuse the agent fires: %s", exc.reason)
            return
        caps = await read_caps(conn)
        triggers = await read_triggers(conn)
        fire_limit = await _daily_fire_limit(conn)
        fired_before = await _fires_today(conn, now)
        async with conn.transaction():
            candidates_paused = await _check_candidate_failures(conn, report)

    fires = 0
    for job_id in due_ids:
        if fires >= MAX_FIRES_PER_TICK:
            break
        async with pool.connection() as conn:
            async with conn.transaction():
                cur = conn.cursor(row_factory=dict_row)
                await cur.execute(
                    """
                    SELECT id, kind, listing_id, origin, created_at FROM jobs.agent_job
                     WHERE id = %s AND state = 'queued' AND not_before <= %s
                       FOR UPDATE SKIP LOCKED
                    """,
                    (job_id, now),
                )
                row = await cur.fetchone()
                if row is None:
                    continue
                job = _Due(**row)
                if job.kind == KIND_CANDIDATES and candidates_paused:
                    report.deferred[job.id] = "candidates_paused"
                    continue
                if not await _gate_job(conn, job, now, caps, report):
                    continue
            # The row lock ends here. The cloud session can claim the job while the request runs.
            # The 2xx update then keeps the state "claimed" and records fired_at only.
            task = KIND_TASK[job.kind]
            trigger_id = triggers.get(task)
            token = _valid_token(tokens.token_for(task))
            if trigger_id is None or token is None:
                report.deferred[job.id] = "no_trigger"
                _warn_once(
                    f"no_trigger:{task}",
                    "The %s task has no valid trigger id in the setting %s or no valid token file. "
                    "Its jobs wait in the queue.",
                    task,
                    TRIGGERS_KEY,
                )
                continue
            # Read the pause again just before the request. A person can turn it on at any time.
            if await read_agents_paused(conn):
                report.skipped = "paused"
                return
            # The daily fire limit. The ledger of scout.egress has a row for each request that left.
            # The count of this tick also applies, in case the ledger has no row.
            used = max(await _fires_today(conn, now), fired_before + fires)
            if used >= fire_limit:
                report.skipped = "daily_budget"
                report.deferred[job.id] = "daily_budget"
                async with conn.transaction():
                    await _daily_limit_notice(conn, now, fire_limit)
                return
            fires += 1
            try:
                response = await _send_fire(egress, trigger_id, token, job.id)
            except SendRefused as exc:
                report.deferred[job.id] = "egress_refused"
                log.warning("The egress module refused the fire of the agent job %s: %s", job.id, exc.reason)
                return
            except Exception as exc:  # noqa: BLE001 - a network error must not stop the worker.
                report.deferred[job.id] = "network_error"
                # Log only the error type. An error text can hold request details.
                async with conn.transaction():
                    await _record_unclear_fire(conn, job, now, NETWORK_RETRY, type(exc).__name__, report)
                continue
            async with conn.transaction():
                go_on = await _apply_response(conn, job, task, response, now, report)
            if not go_on:
                return


async def agents_tick(
    pool: AsyncConnectionPool,
    *,
    egress: EgressClient | None,
    tokens: TriggerTokens | None = None,
    now: datetime | None = None,
) -> TickReport:
    """Run one tick of the agent queue: the repair rules, then the fires. now replaces the clock (tests)."""
    now = now or utcnow()
    report = TickReport()
    async with pool.connection() as conn, conn.transaction():
        await repair_jobs(conn, now, report)
    await fire_due_jobs(pool, egress=egress, tokens=tokens or FileTriggerTokens(), now=now, report=report)
    return report
