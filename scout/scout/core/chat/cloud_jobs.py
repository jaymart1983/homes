"""Cloud job bridge of the shared chat (work package CH-7).

Design: subsystem-shared-chat.md sections 4.6 and 5b. PLAN.md sections 7.2, 8.4 and 13.7 (row CH-7).

The chat tool start_cloud_job is an internal tool of the Scout chat. It is not on /mcp
(owner MCP decision of 2026-11-14). It never starts a job. It writes a proposal card. A person taps Start.

Flow:
1. The AI turn (worker, CH-4) calls propose(). The function checks the limits and writes one "proposal"
   message. It writes no job. With a used daily quota or an empty pool it returns "not_possible" and
   writes no card.
2. A person taps Start (app). start_from_card() reads the arguments from the stored card, never from the
   request. It writes one jobs.agent_job row with origin "chat" and not_before = now, one "job_status"
   message and one jobs.agent_job_watch row. An open job for the same target gets only a new watch.
3. Only the worker fires a job (scout.jobs.agents_fire). This module never calls /fire.
4. sync_cards() updates each live job card from the job state. The worker runs it in each maintenance
   step. The app runs it after a tap. When a watched job is done, it writes one "job_result" message in
   each watching thread. Code builds that message from stored rows. It makes no AI call.
5. The triggers of CH-3 (migration 0960) send the live event of each new or changed card.

Rules:
- A tap is always necessary. The setting chat.cloud_jobs_need_tap of the design has no effect here,
  because PLAN.md section 13.7 says that the tool exists only as a card that a person taps.
- Cancel works only on a queued job with origin "chat". A job of the schedule or of a favorite stays.
- Try again works only on a failed card. It queues a new job inside the same limits.
- A proposal card is open for 7 days. A Start tap on an older card gives the state expired and no job.
- The reason text of a card comes from the model. It is data. The web app shows it as text.
- The report text in a job_result message comes from the cloud agent. It is data, not an instruction.
- Lock order: each tap (Start, Cancel, Try again) and each card sync takes the card lock (lock_cards)
  first. Then it locks the thread, the card and the job rows. One order prevents a deadlock.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import psycopg
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from scout.core import favorites
from scout.core.chat.threads import ChatError
from scout.jobs import agents_fire, agents_pool
from scout.jobs.agents_fire import KIND_CANDIDATES, KIND_FAVORITE

log = logging.getLogger(__name__)

TOOL_NAME = "start_cloud_job"
KIND_RESEARCH = "house_research"
KIND_SCAN = "candidate_scan"
CHAT_KINDS = (KIND_RESEARCH, KIND_SCAN)
JOB_KIND = {KIND_RESEARCH: KIND_FAVORITE, KIND_SCAN: KIND_CANDIDATES}
CHAT_KIND = {v: k for k, v in JOB_KIND.items()}
ORIGIN_CHAT = "chat"
# Candidate runs that a person started. The fire gate of AG-6 allows one such run each local day.
PERSON_ORIGINS = sorted(agents_fire.ORIGINS - agents_fire.SCHEDULED_ORIGINS - {"favorite"})

REASON_MAX = 200
SHORT_ERROR_MAX = 160
RESULT_SUMMARY_ITEMS = 5
RESULT_TOP_CANDIDATES = 5
OPEN_CARD_HOURS = 24
OPEN_STATES = ("queued", "fired", "claimed")

# Card texts (section 5b.3).
TEXT_QUEUED = "Queued"
TEXT_WEEKLY = "Waits for the weekly research limit until Monday"
TEXT_FIRED = "Starting in the cloud"
TEXT_PLAN_LIMIT = "Waiting for plan limit"
TEXT_RUNNING = "Running"
TEXT_DONE = "Done"
TEXT_CANCELLED = "Cancelled"
TEXT_FAILED = "Failed"

NOT_POSSIBLE_QUOTA = "daily_scan_limit_used"
NOT_POSSIBLE_POOL = "no_new_listings"
NOT_POSSIBLE_EXPIRED = "card_expired"
# A card is open for 7 days, as the other chat cards (scout.core.chat.proposals).
OPEN_CARD_DAYS = 7
TELL_USER = "Tell the person to tap Start on the card. Do not say that the action is done."

BUTTON_START = {"id": "start", "label": "Start"}
BUTTON_DISMISS = {"id": "dismiss", "label": "Not now"}
BUTTON_CANCEL = {"id": "cancel", "label": "Cancel"}
BUTTON_RETRY = {"id": "retry", "label": "Try again"}

_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")


# Pure helpers -----------------------------------------------------------------------------------------


def clean_reason(reason: object) -> str:
    """Return the reason of the model as one line of 200 characters or fewer."""
    text = _CONTROL.sub(" ", str(reason or "")).strip()
    return re.sub(r"\s+", " ", text)[:REASON_MAX]


def short_error(error: str | None) -> str:
    """Return the first sentence of a job error, 160 characters or fewer. Scout code writes each error."""
    text = re.sub(r"\s+", " ", _CONTROL.sub(" ", error or "")).strip()
    if not text:
        return "No reason is recorded."
    first = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0]
    return first[:SHORT_ERROR_MAX]


def card_text(job: Mapping[str, Any], *, weekly_limit_used: bool = False) -> str:
    """Return the text of a job_status card for a job row (section 5b.3)."""
    state = job["state"]
    if state == "queued":
        if int(job.get("attempts") or 0) >= 1:
            return TEXT_PLAN_LIMIT
        if job["kind"] == KIND_FAVORITE and weekly_limit_used:
            return TEXT_WEEKLY
        return TEXT_QUEUED
    if state == "fired":
        return TEXT_FIRED
    if state == "claimed":
        return TEXT_RUNNING
    if state == "done":
        return TEXT_DONE
    if state == "cancelled":
        return TEXT_CANCELLED
    return f"{TEXT_FAILED}: {short_error(job.get('error'))}"


def message_state(job_state: str) -> str:
    """Return the chat message state of a job card. "pending" marks a live card."""
    if job_state in OPEN_STATES:
        return "pending"
    return {"done": "done", "failed": "failed", "cancelled": "stopped"}[job_state]


def card_buttons(job: Mapping[str, Any], msg_state: str) -> list[dict[str, str]]:
    """Return the buttons of a job card. The service checks each tap again."""
    if job["state"] == "queued" and job["origin"] == ORIGIN_CHAT and int(job.get("attempts") or 0) == 0:
        return [BUTTON_CANCEL]
    if job["state"] == "failed" and msg_state == "failed":
        return [BUTTON_RETRY]
    return []


def research_card_text(address: str, owner: str, weekly_limit_used: bool) -> str:
    text = (
        f"Start house research for {address}? It runs in the cloud on {owner} Claude plan. "
        "Result in a few minutes to about 40 minutes (estimate)."
    )
    if weekly_limit_used:
        text += f" {TEXT_WEEKLY}."
    return text


def scan_card_text(count: int, search_name: str | None, owner: str) -> str:
    target = f"'{search_name}'" if search_name else "all AI-screened searches"
    noun = "listing" if count == 1 else "listings"
    return f"Scan up to {count} {noun} today for {target}? It runs in the cloud on {owner} Claude plan."


# Reads ------------------------------------------------------------------------------------------------


async def _one(conn: AsyncConnection, query: str, params: Any = ()) -> dict[str, Any] | None:
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(query, params)  # type: ignore[arg-type]
        return await cur.fetchone()


async def _all(conn: AsyncConnection, query: str, params: Any = ()) -> list[dict[str, Any]]:
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(query, params)  # type: ignore[arg-type]
        return list(await cur.fetchall())


async def _owner_phrase(conn: AsyncConnection) -> str:
    """Return "Jason's" for the admin with the display name Jason, or "the owner's"."""
    row = await _one(
        conn, "SELECT display_name FROM core.plan_person WHERE role = 'admin' AND active ORDER BY id LIMIT 1"
    )
    name = clean_reason(row["display_name"])[:40] if row and row["display_name"] else ""
    return f"{name}'s" if name else "the owner's"


async def _listing(conn: AsyncConnection, listing_id: int) -> dict[str, Any] | None:
    return await _one(
        conn,
        "SELECT id, address_line, city FROM core.listing WHERE id = %s AND hidden_at IS NULL",
        (listing_id,),
    )


def _address(listing: Mapping[str, Any]) -> str:
    parts = [p for p in (listing.get("address_line"), listing.get("city")) if p]
    return ", ".join(str(p) for p in parts) or f"listing {listing['id']}"


async def weekly_research_used(conn: AsyncConnection, now: datetime, *, except_job: int = 0) -> int:
    """Return the count of research jobs that fired in the week of now (the rule of the AG-6 fire gate)."""
    row = await _one(
        conn,
        "SELECT count(*) AS n FROM jobs.agent_job WHERE kind = %s AND id <> %s AND fired_at >= %s",
        (KIND_FAVORITE, except_job, agents_fire.week_start(now)),
    )
    return int(row["n"]) if row else 0


async def remaining_scan_quota(conn: AsyncConnection, now: datetime) -> int:
    """Return the daily listing quota that the runs of this local day left (main and backlog together)."""
    caps = await agents_fire.read_caps(conn)
    row = await _one(
        conn,
        """
        SELECT count(*) AS n FROM core.screen_item s
          JOIN jobs.agent_run r ON r.id = s.run_id
         WHERE r.started_at >= %s AND s.state IN ('claimed', 'screened', 'verified')
        """,
        (agents_fire.day_start(now),),
    )
    return max(0, caps.daily_listing_max - (int(row["n"]) if row else 0))


async def _open_job(conn: AsyncConnection, kind: str, listing_id: int | None) -> dict[str, Any] | None:
    return await _one(
        conn,
        """
        SELECT id, origin, state FROM jobs.agent_job
         WHERE kind = %s AND coalesce(listing_id, 0) = coalesce(%s::bigint, 0)
           AND state IN ('queued', 'fired', 'claimed')
        """,
        (kind, listing_id),
    )


async def _person_scan_today(conn: AsyncConnection, now: datetime) -> bool:
    """Return True when a candidate run that a person started fired on this local day."""
    row = await _one(
        conn,
        """
        SELECT EXISTS (SELECT 1 FROM jobs.agent_job
                        WHERE kind = %s AND origin = ANY(%s) AND fired_at >= %s) AS used
        """,
        (KIND_CANDIDATES, PERSON_ORIGINS, agents_fire.day_start(now)),
    )
    return bool(row and row["used"])


async def _ai_search(conn: AsyncConnection, search_id: int | None) -> agents_pool.PoolSearch | None:
    """Return the AI-screened search, or None for "all searches". Raise ChatError for another id."""
    if search_id is None:
        return None
    for search in await agents_pool.load_ai_searches(conn):
        if search.id == search_id:
            return search
    raise ChatError("invalid", f"The saved search {search_id} does not exist or is not AI-screened.")


async def _pool_size(conn: AsyncConnection, search_id: int | None, now: datetime, *, dry_run: bool) -> int:
    """Build the pool of the search and return its size. A dry run rolls back each change of the build."""
    size = 0
    async with conn.transaction():
        report = await agents_pool.build_pool(
            conn,
            now=now,
            requested_by="chat",
            origin=ORIGIN_CHAT,
            search_id=search_id,
            queue_job=False,
            record=False,
        )
        if report.outcome == "ok":
            size = sum(report.pool_by_search.values())
        if dry_run:
            raise psycopg.Rollback()
    return size


@dataclass(frozen=True)
class ScanCheck:
    """Result of the pre-check of a candidate scan (section 5b.2)."""

    not_possible: str | None = None
    open_job_id: int | None = None
    quota: int = 0
    pool: int = 0
    search_name: str | None = None

    @property
    def count(self) -> int:
        return min(self.quota, self.pool)


async def check_scan(
    conn: AsyncConnection, search_id: int | None, now: datetime, *, dry_run: bool = True
) -> ScanCheck:
    """Check the limits of a candidate scan. dry_run False keeps the new pool items (the Start tap)."""
    search = await _ai_search(conn, search_id)
    name = search.name if search else None
    open_job = await _open_job(conn, KIND_CANDIDATES, None)
    if open_job is not None:
        # An open candidate job takes the pool items. The thread only watches it.
        return ScanCheck(open_job_id=int(open_job["id"]), search_name=name)
    if await _person_scan_today(conn, now):
        return ScanCheck(not_possible=NOT_POSSIBLE_QUOTA, search_name=name)
    quota = await remaining_scan_quota(conn, now)
    if quota <= 0:
        return ScanCheck(not_possible=NOT_POSSIBLE_QUOTA, search_name=name)
    pool = await _pool_size(conn, search_id, now, dry_run=dry_run)
    if pool <= 0:
        return ScanCheck(not_possible=NOT_POSSIBLE_POOL, quota=quota, search_name=name)
    return ScanCheck(quota=quota, pool=pool, search_name=name)


# Step 1: the proposal card ----------------------------------------------------------------------------


def _check_args(kind: object, listing_id: object, search_id: object) -> tuple[str, int | None, int | None]:
    if kind not in CHAT_KINDS:
        raise ChatError("invalid", "The kind must be house_research or candidate_scan.")

    def as_id(value: object, name: str) -> int | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ChatError("invalid", f"The {name} must be a positive integer.")
        return value

    lid, sid = as_id(listing_id, "listing_id"), as_id(search_id, "search_id")
    if kind == KIND_RESEARCH:
        if lid is None:
            raise ChatError("invalid", "A house_research job needs a listing_id.")
        return KIND_RESEARCH, lid, None
    return KIND_SCAN, None, sid


async def _insert_message(
    conn: AsyncConnection,
    thread_id: int,
    *,
    author_kind: str,
    kind: str,
    body: str,
    refs: list[dict[str, Any]] | None = None,
    proposal: Mapping[str, Any] | None = None,
    job_id: int | None = None,
    state: str = "done",
) -> int:
    row = await _one(
        conn,
        """
        INSERT INTO core.chat_message (thread_id, author_kind, kind, body, refs, proposal, proposal_state,
                                       job_id, state)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING id, created_at
        """,
        (
            thread_id,
            author_kind,
            kind,
            body,
            Jsonb(refs or []),
            Jsonb(dict(proposal)) if proposal is not None else None,
            "open" if proposal is not None else None,
            job_id,
            state,
        ),
    )
    assert row is not None
    await conn.execute(
        "UPDATE core.chat_thread SET last_message_at = %s WHERE id = %s", (row["created_at"], thread_id)
    )
    return int(row["id"])


# One transaction lock for all job cards. Each tap (Start, Cancel, Try again) and each card sync takes it
# as its first lock, before a row lock. Thus no two of them take the row locks in opposite order.
# A second call in the same transaction has no effect.
CARDS_LOCK_KEY = "scout:chat.cloud_job_cards"


async def lock_cards(conn: AsyncConnection) -> None:
    """Take the card lock until the end of the transaction. Call it before a row lock."""
    await conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (CARDS_LOCK_KEY,))


_THREAD_SQL = "SELECT kind, archived_at FROM core.chat_thread WHERE id = %s"
# FOR UPDATE, as scout.core.chat.threads._lock_thread. A new message updates the thread row later in the
# same transaction. Two FOR SHARE holders that both update the row deadlock.
_THREAD_LOCK_SQL = _THREAD_SQL + " FOR UPDATE"
_JOB_SQL = (
    "SELECT id, kind, listing_id, origin, params, state, not_before, attempts, error, session_url,"
    " finished_at FROM jobs.agent_job WHERE id = %s"
)
_JOB_LOCK_SQL = _JOB_SQL + " FOR UPDATE"


async def _usable_thread(conn: AsyncConnection, thread_id: int, *, lock: bool = False) -> None:
    row = await _one(
        conn,
        _THREAD_LOCK_SQL if lock else _THREAD_SQL,
        (thread_id,),
    )
    if row is None:
        raise ChatError("thread_not_found", f"The thread {thread_id} does not exist.")
    if row["kind"] != "chat":
        raise ChatError("read_only", "The journal thread is read only. It has no job cards.")
    if row["archived_at"] is not None:
        raise ChatError("archived", "The thread is archived. Restore the thread first.")


async def propose(
    conn: AsyncConnection,
    *,
    thread_id: int,
    kind: object,
    listing_id: object = None,
    search_id: object = None,
    reason: object = "",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Run the chat tool start_cloud_job. Write one proposal card and no job. Return the tool result.

    The result is {"status": "proposed", ...} with the card, or {"status": "not_possible", "reason": ...}
    with no card. A bad argument raises ChatError. The AI turn returns its text to the model.
    """
    now = now or agents_fire.utcnow()
    chat_kind, lid, sid = _check_args(kind, listing_id, search_id)
    refs: list[dict[str, Any]] = []
    async with conn.transaction():
        await _usable_thread(conn, thread_id)
        owner = await _owner_phrase(conn)
        if chat_kind == KIND_RESEARCH:
            assert lid is not None
            listing = await _listing(conn, lid)
            if listing is None:
                raise ChatError("ref_not_found", f"The listing {lid} does not exist or is hidden.")
            limit_used = False
            if await _open_job(conn, KIND_FAVORITE, lid) is None:
                caps = await agents_fire.read_caps(conn)
                limit_used = await weekly_research_used(conn, now) >= caps.favorite_weekly
            text = research_card_text(_address(listing), owner, limit_used)
            refs = [{"entity_type": "listing", "entity_id": lid}]
        else:
            check = await check_scan(conn, sid, now, dry_run=True)
            if check.not_possible is not None:
                log.info(
                    "The chat scan proposal in thread %s is not possible: %s.", thread_id, check.not_possible
                )
                return {"status": "not_possible", "reason": check.not_possible}
            if check.open_job_id is not None:
                text = "A candidate scan is in the queue already. Show its status in this thread?"
            else:
                text = scan_card_text(check.count, check.search_name, owner)
        proposal = {
            "tool": TOOL_NAME,
            "args": {"kind": chat_kind, "listing_id": lid, "search_id": sid, "reason": clean_reason(reason)},
            "buttons": [BUTTON_START, BUTTON_DISMISS],
        }
        message_id = await _insert_message(
            conn, thread_id, author_kind="ai", kind="proposal", body=text, refs=refs, proposal=proposal
        )
    return {
        "status": "proposed",
        "proposal_message_id": message_id,
        "state": "waiting_for_tap",
        "tell_user": TELL_USER,
    }


# Step 2: the taps -------------------------------------------------------------------------------------


async def _audit(
    conn: AsyncConnection,
    user_id: int,
    table: str,
    row_id: int,
    action: str,
    *,
    route: str | None,
    field_name: str | None = None,
    old: Any = None,
    new: Any = None,
) -> None:
    """Write one ops.audit_log row of a tap. The values hold ids and states only, no chat text."""
    await conn.execute(
        "INSERT INTO ops.audit_log (actor, channel, route, table_name, row_id, action, field, old_value,"
        " new_value) VALUES (%s, 'ui', %s, %s, %s, %s, %s, %s, %s)",
        (
            f"user:{user_id}",
            route,
            table,
            str(row_id),
            action,
            field_name,
            None if old is None else Jsonb(old),
            None if new is None else Jsonb(new),
        ),
    )


async def _lock_message(conn: AsyncConnection, thread_id: int, message_id: int, kind: str) -> dict[str, Any]:
    row = await _one(
        conn,
        """
        SELECT id, kind, proposal, proposal_state, job_id, state, deleted_at, created_at
          FROM core.chat_message
         WHERE id = %s AND thread_id = %s FOR UPDATE
        """,
        (message_id, thread_id),
    )
    if row is None or row["deleted_at"] is not None:
        raise ChatError("message_not_found", "The card is not a message of this thread.")
    if row["kind"] != kind:
        raise ChatError("not_a_job_card", "This message is not a cloud job card of that kind.")
    if kind == "proposal" and (row["proposal"] or {}).get("tool") != TOOL_NAME:
        raise ChatError("not_a_job_card", "This card does not start a cloud job.")
    return row


async def _job(conn: AsyncConnection, job_id: int, *, lock: bool = False) -> dict[str, Any]:
    row = await _one(
        conn,
        _JOB_LOCK_SQL if lock else _JOB_SQL,
        (job_id,),
    )
    assert row is not None
    return row


@dataclass
class StartResult:
    """Result of a Start tap or a Try again tap."""

    status: str  # "queued", "watching" or "not_possible"
    job_id: int | None = None
    job_created: bool = False
    status_message_id: int | None = None
    reason: str | None = None
    notes: list[str] = field(default_factory=list)

    def as_json(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "job_id": self.job_id,
            "job_created": self.job_created,
            "status_message_id": self.status_message_id,
            "reason": self.reason,
            # The <open_cards> block of the next AI turn shows "code" (scout.core.chat.proposals).
            "code": self.reason,
        }


async def _watch(
    conn: AsyncConnection,
    user_id: int,
    thread_id: int,
    job_id: int,
    listing_id: int | None,
    route: str | None,
) -> int:
    """Attach the thread to the job. Return the id of the job_status message. One watch for each thread."""
    row = await _one(
        conn,
        "SELECT message_id FROM jobs.agent_job_watch WHERE job_id = %s AND thread_id = %s",
        (job_id, thread_id),
    )
    if row is not None:
        return int(row["message_id"])
    refs = [{"entity_type": "listing", "entity_id": listing_id}] if listing_id is not None else []
    message_id = await _insert_message(
        conn,
        thread_id,
        author_kind="system",
        kind="job_status",
        body=TEXT_QUEUED,
        refs=refs,
        job_id=job_id,
        state="pending",
    )
    await conn.execute(
        "INSERT INTO jobs.agent_job_watch (job_id, thread_id, message_id, created_by)"
        " VALUES (%s, %s, %s, %s)",
        (job_id, thread_id, message_id, user_id),
    )
    await _audit(
        conn,
        user_id,
        "jobs.agent_job_watch",
        job_id,
        "insert",
        route=route,
        new={"job_id": job_id, "thread_id": thread_id, "message_id": message_id},
    )
    return message_id


async def _start(
    conn: AsyncConnection,
    *,
    user_id: int,
    thread_id: int,
    chat_kind: str,
    listing_id: int | None,
    search_id: int | None,
    now: datetime,
    route: str | None,
) -> StartResult:
    """Queue the job of a tap, or attach the thread to the open job. The caller owns the transaction."""
    params: dict[str, Any] = {}
    if chat_kind == KIND_RESEARCH:
        assert listing_id is not None
        if await _listing(conn, listing_id) is None:
            raise ChatError("ref_not_found", f"The listing {listing_id} does not exist or is hidden.")
    else:
        check = await check_scan(conn, search_id, now, dry_run=False)
        if check.not_possible is not None:
            return StartResult("not_possible", reason=check.not_possible)
        if check.open_job_id is None:
            params = {"search_id": search_id, "reason": "manual"}
    queued = await agents_fire.queue_agent_job(
        conn,
        JOB_KIND[chat_kind],
        requested_by=f"user:{user_id}",
        origin=ORIGIN_CHAT,
        listing_id=listing_id,
        params=params,
        not_before=now,
        now=now,
    )
    if queued.created:
        await _audit(
            conn,
            user_id,
            "jobs.agent_job",
            queued.job_id,
            "insert",
            route=route,
            new={
                "kind": JOB_KIND[chat_kind],
                "origin": ORIGIN_CHAT,
                "listing_id": listing_id,
                "params": params,
                "thread_id": thread_id,
            },
        )
        if listing_id is not None:
            # The code collectors run before the research agent, as for a UI favorite (AG-12).
            await favorites.run_favorite_listeners(conn, listing_id, user_id)
    message_id = await _watch(conn, user_id, thread_id, queued.job_id, listing_id, route)
    await sync_cards(conn, now=now, job_id=queued.job_id)
    log.info(
        "A chat card tap of user %s gives the agent job %s (new: %s) in thread %s.",
        user_id,
        queued.job_id,
        queued.created,
        thread_id,
    )
    return StartResult(
        "queued" if queued.created else "watching",
        job_id=queued.job_id,
        job_created=queued.created,
        status_message_id=message_id,
    )


async def _close_card(
    conn: AsyncConnection,
    thread_id: int,
    card: Mapping[str, Any],
    state: str,
    user_id: int,
    result: Any,
    now: datetime,
) -> None:
    # The same keys as the other chat cards (scout.core.chat.proposals): result, tapped_by, tapped_at.
    proposal = dict(card["proposal"])
    proposal["tapped_by"] = user_id
    proposal["tapped_at"] = now.isoformat()
    proposal["result"] = result
    await conn.execute(
        "UPDATE core.chat_message SET proposal_state = %s, proposal = %s WHERE id = %s",
        (state, Jsonb(proposal), card["id"]),
    )


async def start_from_card(
    conn: AsyncConnection,
    *,
    user_id: int,
    thread_id: int,
    message_id: int,
    now: datetime | None = None,
    route: str | None = None,
) -> StartResult:
    """Handle a Start tap on a proposal card. The arguments come from the stored card."""
    now = now or agents_fire.utcnow()
    async with conn.transaction():
        await lock_cards(conn)
        await _usable_thread(conn, thread_id, lock=True)
        card = await _lock_message(conn, thread_id, message_id, "proposal")
        if card["proposal_state"] != "open":
            raise ChatError("card_closed", "This card is closed. Ask Scout again for a new card.")
        args = card["proposal"].get("args") or {}
        chat_kind, lid, sid = _check_args(args.get("kind"), args.get("listing_id"), args.get("search_id"))
        if now - card["created_at"] > timedelta(days=OPEN_CARD_DAYS):
            # An old card can show limits that are not true now. The person asks Scout again.
            result = StartResult("not_possible", reason=NOT_POSSIBLE_EXPIRED)
        else:
            result = await _start(
                conn,
                user_id=user_id,
                thread_id=thread_id,
                chat_kind=chat_kind,
                listing_id=lid,
                search_id=sid,
                now=now,
                route=route,
            )
        if result.status == "not_possible" and result.reason == NOT_POSSIBLE_EXPIRED:
            state = "expired"
        else:
            state = "failed" if result.status == "not_possible" else "done"
        await _close_card(conn, thread_id, card, state, user_id, result.as_json(), now)
        await _audit(
            conn,
            user_id,
            "core.chat_message",
            message_id,
            "update",
            route=route,
            field_name="proposal_state",
            old="open",
            new=state,
        )
    return result


async def dismiss_card(
    conn: AsyncConnection, *, user_id: int, thread_id: int, message_id: int, route: str | None = None
) -> None:
    """Handle a "Not now" tap on a proposal card. It writes no job."""
    async with conn.transaction():
        card = await _lock_message(conn, thread_id, message_id, "proposal")
        if card["proposal_state"] != "open":
            raise ChatError("card_closed", "This card is closed.")
        await _close_card(
            conn, thread_id, card, "dismissed", user_id, {"status": "dismissed"}, agents_fire.utcnow()
        )
        await _audit(
            conn,
            user_id,
            "core.chat_message",
            message_id,
            "update",
            route=route,
            field_name="proposal_state",
            old="open",
            new="dismissed",
        )


async def cancel_job(
    conn: AsyncConnection,
    *,
    user_id: int,
    thread_id: int,
    message_id: int,
    now: datetime | None = None,
    route: str | None = None,
) -> dict[str, Any]:
    """Handle a Cancel tap on a job card. Only a queued chat job that never fired can be cancelled."""
    now = now or agents_fire.utcnow()
    async with conn.transaction():
        await lock_cards(conn)
        card = await _lock_message(conn, thread_id, message_id, "job_status")
        job = await _job(conn, int(card["job_id"]), lock=True)
        if job["origin"] != ORIGIN_CHAT:
            raise ChatError(
                "not_chat_job", "A person did not start this job in the chat. It cannot be cancelled here."
            )
        if job["state"] != "queued" or int(job["attempts"]) > 0:
            raise ChatError("not_queued", "Only a queued job can be cancelled. This job started already.")
        await conn.execute(
            "UPDATE jobs.agent_job SET state = 'cancelled', finished_at = %s, error = %s WHERE id = %s",
            (now, "A person cancelled the job in the chat.", job["id"]),
        )
        await _audit(
            conn,
            user_id,
            "jobs.agent_job",
            int(job["id"]),
            "update",
            route=route,
            field_name="state",
            old="queued",
            new="cancelled",
        )
        await sync_cards(conn, now=now, job_id=int(job["id"]))
    return await card_view(conn, thread_id, message_id)


async def retry_job(
    conn: AsyncConnection,
    *,
    user_id: int,
    thread_id: int,
    message_id: int,
    now: datetime | None = None,
    route: str | None = None,
) -> StartResult:
    """Handle a Try again tap on a failed job card. Queue a new job inside the limits."""
    now = now or agents_fire.utcnow()
    async with conn.transaction():
        await lock_cards(conn)
        await _usable_thread(conn, thread_id, lock=True)
        card = await _lock_message(conn, thread_id, message_id, "job_status")
        job = await _job(conn, int(card["job_id"]))
        if job["state"] != "failed" or card["state"] != "failed":
            raise ChatError("not_failed", "Try again works only on a failed job card.")
        search_id = (job["params"] or {}).get("search_id")
        chat_kind, lid, sid = _check_args(CHAT_KIND[job["kind"]], job["listing_id"], search_id)
        result = await _start(
            conn,
            user_id=user_id,
            thread_id=thread_id,
            chat_kind=chat_kind,
            listing_id=lid,
            search_id=sid,
            now=now,
            route=route,
        )
        if result.status != "not_possible":
            # The old card keeps its text. It offers no second Try again.
            await conn.execute("UPDATE core.chat_message SET state = 'stopped' WHERE id = %s", (message_id,))
    return result


# Step 4: card updates and the result message ----------------------------------------------------------


@dataclass
class SyncReport:
    updated: list[int] = field(default_factory=list)
    results: list[int] = field(default_factory=list)


async def _research_result(conn: AsyncConnection, job: Mapping[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    listing = await _listing(conn, int(job["listing_id"]))
    address = _address(listing) if listing else f"listing {job['listing_id']}"
    report = await _one(conn, "SELECT id, items FROM core.research_report WHERE job_id = %s", (job["id"],))
    refs = [{"entity_type": "listing", "entity_id": int(job["listing_id"])}]
    if report is None:
        return f"House research done: {address}. No report is stored.", refs
    items = [i for i in report["items"] if isinstance(i, Mapping)]
    summary = [str(i.get("text") or "") for i in items if i.get("section") == "summary"]
    lines = [f"House research done: {address}."]
    lines += [f"- {clean_reason(t)}" for t in summary[:RESULT_SUMMARY_ITEMS] if t.strip()]
    questions = sum(1 for i in items if i.get("section") == "questions")
    gaps = sum(1 for i in items if i.get("section") == "gaps")
    lines.append(f"Questions: {questions}. Gaps: {gaps}. Open the report in the Research tab.")
    return "\n".join(lines), refs


async def _scan_result(conn: AsyncConnection, job: Mapping[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    row = await _one(
        conn,
        """
        SELECT count(*) FILTER (WHERE s.result = 'weak') AS weak
          FROM core.screen_item s JOIN jobs.agent_run r ON r.id = s.run_id
         WHERE r.job_id = %s
        """,
        (job["id"],),
    )
    weak = int(row["weak"]) if row else 0
    found = await _all(
        conn,
        """
        SELECT DISTINCT ON (c.id) c.id, c.listing_id, c.score
          FROM core.candidate c
          JOIN core.screen_item s ON s.listing_id = c.listing_id AND s.saved_search_id = c.saved_search_id
          JOIN jobs.agent_run r ON r.id = s.run_id
         WHERE r.job_id = %s AND c.first_reviewed_at >= r.started_at AND NOT c.not_shown
         ORDER BY c.id
        """,
        (job["id"],),
    )
    top = sorted(found, key=lambda c: (-int(c["score"]), int(c["id"])))[:RESULT_TOP_CANDIDATES]
    refs: list[dict[str, Any]] = []
    for c in top:
        ref = {"entity_type": "listing", "entity_id": int(c["listing_id"])}
        if ref not in refs:
            refs.append(ref)
    noun = "candidate" if len(found) == 1 else "candidates"
    weak_noun = "match" if weak == 1 else "matches"
    text = f"Scan done: {len(found)} new {noun}, {weak} weak {weak_noun}. Open the candidates in the Feed."
    return text, refs


async def sync_cards(
    conn: AsyncConnection, *, now: datetime | None = None, job_id: int | None = None
) -> SyncReport:
    """Bring each live job card to the state of its job. Write the result message of each done job.

    The function is idempotent. The card lock (lock_cards) lets one sync run at a time, so a done job gets
    one result message in each watching thread. The app role and the worker role can both run it.
    A caller that locks a row before this call must take the card lock first.
    """
    now = now or agents_fire.utcnow()
    report = SyncReport()
    async with conn.transaction():
        await lock_cards(conn)
        rows = await _all(
            conn,
            """
            SELECT w.job_id, w.thread_id, w.message_id, m.body, m.state AS msg_state,
                   j.kind, j.listing_id, j.origin, j.state, j.attempts, j.error
              FROM jobs.agent_job_watch w
              JOIN core.chat_message m ON m.id = w.message_id
              JOIN jobs.agent_job j ON j.id = w.job_id
             WHERE m.state = 'pending' AND (%(job)s::bigint IS NULL OR w.job_id = %(job)s::bigint)
             ORDER BY w.job_id, w.thread_id
               FOR UPDATE OF m
            """,
            {"job": job_id},
        )
        weekly: bool | None = None
        for row in rows:
            limit_used = False
            if row["state"] == "queued" and row["kind"] == KIND_FAVORITE and int(row["attempts"]) == 0:
                if weekly is None:
                    caps = await agents_fire.read_caps(conn)
                    weekly = await weekly_research_used(conn, now) >= caps.favorite_weekly
                limit_used = weekly
            text = card_text(row, weekly_limit_used=limit_used)
            state = message_state(row["state"])
            if text != row["body"] or state != row["msg_state"]:
                await conn.execute(
                    "UPDATE core.chat_message SET body = %s, state = %s WHERE id = %s",
                    (text, state, row["message_id"]),
                )
                report.updated.append(int(row["message_id"]))
            if row["state"] != "done":
                continue
            exists = await _one(
                conn,
                "SELECT 1 AS x FROM core.chat_message"
                " WHERE kind = 'job_result' AND job_id = %s AND thread_id = %s",
                (row["job_id"], row["thread_id"]),
            )
            if exists is not None:
                continue
            build = _research_result if row["kind"] == KIND_FAVORITE else _scan_result
            body, refs = await build(conn, {"id": row["job_id"], "listing_id": row["listing_id"]})
            result_id = await _insert_message(
                conn,
                int(row["thread_id"]),
                author_kind="system",
                kind="job_result",
                body=body,
                refs=refs,
                job_id=int(row["job_id"]),
            )
            report.results.append(result_id)
    if report.updated or report.results:
        log.info(
            "The chat job cards changed: %s card updates, %s result messages.",
            len(report.updated),
            len(report.results),
        )
    return report


async def cards_tick(pool: Any) -> SyncReport:
    """Entry point for the worker: one sync of the chat job cards on a connection of the pool."""
    async with pool.connection() as conn:
        return await sync_cards(conn)


# Views ------------------------------------------------------------------------------------------------


async def card_view(
    conn: AsyncConnection, thread_id: int, message_id: int, *, admin: bool = False
) -> dict[str, Any]:
    """Return the job card of a job_status message: the text, the job state and the buttons.

    Only the admin gets the cloud session URL. The session belongs to the claude.ai account of the owner.
    """
    row = await _one(
        conn,
        "SELECT id, kind, body, job_id, state, deleted_at FROM core.chat_message"
        " WHERE id = %s AND thread_id = %s",
        (message_id, thread_id),
    )
    if row is None or row["deleted_at"] is not None or row["kind"] != "job_status" or row["job_id"] is None:
        raise ChatError("message_not_found", "The job card is not a message of this thread.")
    job = await _job(conn, int(row["job_id"]))
    view: dict[str, Any] = {
        "message_id": message_id,
        "thread_id": thread_id,
        "job_id": int(job["id"]),
        "kind": CHAT_KIND[job["kind"]],
        "listing_id": job["listing_id"],
        "job_state": job["state"],
        "text": row["body"],
        "buttons": card_buttons(job, row["state"]),
    }
    if admin:
        view["session_url"] = job["session_url"]
    return view


async def open_cards(
    conn: AsyncConnection, thread_id: int, *, now: datetime | None = None
) -> list[dict[str, Any]]:
    """Return the cloud job cards of a thread for the <open_cards> block of the next AI turn (section 4.6).

    The list holds each open card and each card that changed in the last 24 hours. The model thus learns
    about a tap only from the server.
    """
    now = now or agents_fire.utcnow()
    rows = await _all(
        conn,
        """
        SELECT m.id, m.proposal_state, m.proposal -> 'result' ->> 'job_id' AS job_id
          FROM core.chat_message m
         WHERE m.thread_id = %s AND m.kind = 'proposal' AND m.deleted_at IS NULL
           AND m.proposal ->> 'tool' = %s
           AND (m.proposal_state = 'open' OR m.created_at >= %s - make_interval(hours => %s))
         ORDER BY m.id
        """,
        (thread_id, TOOL_NAME, now, OPEN_CARD_HOURS),
    )
    out: list[dict[str, Any]] = []
    for row in rows:
        card: dict[str, Any] = {
            "proposal_message_id": int(row["id"]),
            "tool": TOOL_NAME,
            "state": row["proposal_state"],
        }
        if row["job_id"] is not None:
            job = await _one(conn, "SELECT state FROM jobs.agent_job WHERE id = %s", (int(row["job_id"]),))
            if job is not None:
                card["job_state"] = job["state"]
        out.append(card)
    return out
