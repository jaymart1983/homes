"""Agent job tools start_agent_job, claim_screen_batch and finish_agent_run (work package AG-4b).

Sources: subsystem-ai-agents.md sections 3.1 to 3.3, 4.3, 4.4, 6.7 and 6.8, PLAN.md section 13.7.

Rules:
- start_agent_job claims only a job in state queued or fired. It refuses a job with a live lease
  (lease_active), a kind that does not match the task (wrong_kind) and all jobs while agents.paused is on
  (paused). The claim gives a new claim token. Scout stores only its hash. The lease is 2 hours for a
  favorite job and 3 hours for a candidate job.
- claim_screen_batch gives pool items of the AI-screened searches: the main queue first (new, price_band,
  new_photos, new_text, criteria_change, manual), then the backlog. The daily caps of the plan apply
  (scout.jobs.agents_fire.read_caps). The backlog gets its quota plus the unused part of the main cap.
  The searches share the caps equally: the claim takes the items of the searches in turn.
  The claim stores the criteria of each claimed search in jobs.agent_run.criteria.
- finish_agent_run closes the run. It returns the unfinished items to the pool and ends the lease.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from scout.core import agent_rules as rules
from scout.core import area_research
from scout.core.agent_rules import AgentError
from scout.jobs.agents_fire import day_start, read_caps
from scout.mcp.agent_server import AgentContext
from scout.mcp.tools import agent_air
from scout.mcp.tools.agent_common import (
    AuditRow,
    Claim,
    ToolOutput,
    check_not_paused,
    load_claim,
    manifest_link,
    run_tool,
    write_candidate,
)

MAIN_REASONS: tuple[str, ...] = ("new", "price_band", "new_photos", "new_text", "criteria_change", "manual")
BACKLOG_REASON = "backlog"
# A pool read takes this many rows or fewer for each search. The daily cap is 40 or fewer.
POOL_READ_LIMIT = 400
ACTIVE_STATUSES = ("active", "coming_soon")
MAX_UNFINISHED_IDS = 200


# ---------------------------------------------------------------- snapshot of the criteria


async def _search_names(conn: AsyncConnection, ids: Sequence[int]) -> dict[int, str]:
    """Return the names of the saved searches. core.saved_search belongs to UI-01 and can be missing."""
    cur = await conn.execute(
        """
        SELECT to_regclass('core.saved_search') IS NOT NULL
               AND has_table_privilege(current_user, 'core.saved_search', 'SELECT')
        """
    )
    row = await cur.fetchone()
    if not (row and row[0]) or not ids:
        return {}
    cur = await conn.execute("SELECT id, name FROM core.saved_search WHERE id = ANY(%s)", (list(ids),))
    return {int(r[0]): str(r[1]) for r in await cur.fetchall() if r[1]}


async def live_searches(conn: AsyncConnection) -> list[int]:
    """Return the ids of the saved searches with one or more live criteria (AI-screened searches)."""
    cur = await conn.execute(
        """
        SELECT DISTINCT saved_search_id FROM core.photo_criterion
         WHERE active AND hidden_at IS NULL ORDER BY saved_search_id
        """
    )
    return [int(r[0]) for r in await cur.fetchall()]


async def criteria_versions(conn: AsyncConnection, ids: Sequence[int]) -> dict[int, int]:
    """Return the criteria version of each search. A search with no version row has version 1."""
    out = {int(i): 1 for i in ids}
    if ids:
        cur = await conn.execute(
            "SELECT saved_search_id, version FROM core.criteria_version WHERE saved_search_id = ANY(%s)",
            (list(ids),),
        )
        for sid, version in await cur.fetchall():
            out[int(sid)] = int(version)
    return out


async def criteria_snapshot(conn: AsyncConnection, ids: Sequence[int]) -> dict[str, Any]:
    """Return the claimed searches with their live criteria, in the form of the manifest "searches".

    The values are cut to the limits of the manifest schema (AG-0).
    """
    names = await _search_names(conn, ids)
    versions = await criteria_versions(conn, ids)
    searches: list[dict[str, Any]] = []
    async with conn.cursor(row_factory=dict_row) as cur:
        for sid in sorted(set(ids)):
            await cur.execute(
                """
                SELECT id, key, label, definition, importance, weight, where_visible, not_evidence,
                       keywords, photo_tags
                  FROM core.photo_criterion
                 WHERE saved_search_id = %s AND active AND hidden_at IS NULL
                 ORDER BY sort, id
                 LIMIT 8
                """,
                (sid,),
            )
            rows = await cur.fetchall()
            if not rows:
                continue
            searches.append(
                {
                    "saved_search_id": sid,
                    "name": names.get(sid, f"Search {sid}")[:80],
                    "criteria_version": versions[sid],
                    "criteria": [
                        {
                            "id": int(r["id"]),
                            "key": r["key"],
                            "label": r["label"],
                            "definition": r["definition"],
                            "importance": r["importance"],
                            "weight": int(r["weight"]),
                            "where_visible": r["where_visible"],
                            "not_evidence": r["not_evidence"],
                            "keywords": [k for k in r["keywords"] if 0 < len(k) <= 60][:20],
                            "photo_tags": [t for t in r["photo_tags"] if 0 < len(t) <= 40][:20],
                        }
                        for r in rows
                    ],
                }
            )
    return {"searches": searches}


# ---------------------------------------------------------------- start_agent_job


async def start_agent_job(job_id: int, task: str) -> Any:
    """Claim one queued or fired job for this session (section 4.4)."""

    async def body(ctx: AgentContext, conn: AsyncConnection, now: datetime) -> ToolOutput:
        if task not in rules.TASK_KIND:
            raise AgentError(
                "validation_failed", "task must be favorite, candidates, area or air.", details=["task"]
            )
        if not isinstance(job_id, int) or isinstance(job_id, bool) or job_id < 1:
            raise AgentError("validation_failed", "job_id must be a positive integer.", details=["job_id"])
        await check_not_paused(conn)
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                SELECT id, kind, state, listing_id, lease_until, session_url FROM jobs.agent_job
                 WHERE id = %s FOR UPDATE
                """,
                (job_id,),
            )
            job = await cur.fetchone()
        if job is None:
            raise AgentError("not_claimable", "The job does not exist.")
        kind = rules.TASK_KIND[task]
        if job["kind"] != kind:
            raise AgentError(
                "wrong_kind", f"The job is a {job['kind']} job. The task {task} needs a {kind} job."
            )
        if kind == area_research.KIND and not await area_research.read_switch(conn):
            # OPT-RESEARCH: the switch optional.area_research is off. The job stays in its state.
            raise AgentError("paused", "The area research is off. The server refuses area research jobs.")
        if job["state"] == "claimed" and job["lease_until"] is not None and job["lease_until"] > now:
            raise AgentError("lease_active", "Another session holds a live lease on this job.")
        if job["state"] not in ("queued", "fired"):
            raise AgentError(
                "not_claimable", f"The job is in the state {job['state']}. It cannot be claimed."
            )
        air_run_id = None
        if kind == agent_air.KIND:
            # AiR cloud research: the AiR run must be open. The run state becomes "running".
            air_run_id = await agent_air.on_claim(conn, job_id)
        token = rules.new_claim_token()
        lease_until = now + rules.LEASE[task]
        await conn.execute(
            """
            UPDATE jobs.agent_job
               SET state = 'claimed', claimed_at = %s, lease_until = %s, claim_token_hash = %s
             WHERE id = %s
            """,
            (now, lease_until, rules.token_hash(token), job_id),
        )
        # An old open run of the job ends here. Its token stopped working at the repair.
        await conn.execute(
            """
            UPDATE jobs.agent_run SET outcome = 'lease_expired', finished_at = %s
             WHERE job_id = %s AND finished_at IS NULL
            """,
            (now, job_id),
        )
        mtoken = rules.manifest_token(ctx.settings.session_key, token)
        cur = await conn.execute(
            """
            INSERT INTO jobs.agent_run (job_id, task, started_at, session_url, manifest_token_hash)
            VALUES (%s, %s, %s, %s, %s) RETURNING id
            """,
            (job_id, task, now, job["session_url"], rules.token_hash(mtoken)),
        )
        row = await cur.fetchone()
        assert row is not None
        run_id = int(row[0])
        result: dict[str, Any] = {
            "claim_token": token,
            "job_id": job_id,
            "run_id": run_id,
            "kind": kind,
            "lease_until": lease_until.isoformat(),
        }
        if kind == "favorite_research":
            result["listing_id"] = int(job["listing_id"])
            result["criteria_versions"] = []
            result["manifest_url"] = manifest_link(ctx, token)
        elif kind == area_research.KIND:
            # An area research run has no listing, no criteria and no manifest.
            result["criteria_versions"] = []
        elif kind == agent_air.KIND:
            # An AiR run has no criteria and no manifest. get_air_research_run gives the run spec.
            result["criteria_versions"] = []
            result["air_run_id"] = air_run_id
        else:
            ids = await live_searches(conn)
            versions = await criteria_versions(conn, ids)
            result["criteria_versions"] = [
                {"saved_search_id": sid, "criteria_version": versions[sid]} for sid in ids
            ]
        record = {"job_id": job_id, "run_id": run_id, "arguments": {"job_id": job_id, "task": task}}
        audits = [AuditRow("jobs.agent_job", job_id, "update", {"state": "claimed"})]
        return ToolOutput(result, record=record, audits=audits)

    return await run_tool("start_agent_job", body, write=True)


# ---------------------------------------------------------------- claim_screen_batch


def round_robin(queues: Mapping[int, list[Mapping[str, Any]]], limit: int) -> list[Mapping[str, Any]]:
    """Take items from the queue of each search in turn, until the limit (equal share of the caps)."""
    out: list[Mapping[str, Any]] = []
    pos = {sid: 0 for sid in queues}
    while len(out) < limit:
        took = False
        for sid in sorted(queues):
            q = queues[sid]
            if pos[sid] < len(q) and len(out) < limit:
                out.append(q[pos[sid]])
                pos[sid] += 1
                took = True
        if not took:
            break
    return out


async def _used_today(conn: AsyncConnection, now: datetime) -> tuple[int, int]:
    """Return (main items, backlog items) that runs of this local day claimed or finished."""
    cur = await conn.execute(
        """
        SELECT count(*) FILTER (WHERE s.reason <> 'backlog'), count(*) FILTER (WHERE s.reason = 'backlog')
          FROM core.screen_item s
          JOIN jobs.agent_run r ON r.id = s.run_id
         WHERE r.started_at >= %s AND s.state IN ('claimed', 'screened', 'verified')
        """,
        (day_start(now),),
    )
    row = await cur.fetchone()
    return (int(row[0]), int(row[1])) if row else (0, 0)


async def _job_scope(conn: AsyncConnection, job_id: int) -> tuple[int | None, bool]:
    """Return (search id, manual) from jobs.agent_job.params of the claimed job.

    A job with no valid search_id has no search limit. manual is True for the reason "manual".
    """
    cur = await conn.execute("SELECT params FROM jobs.agent_job WHERE id = %s", (job_id,))
    row = await cur.fetchone()
    params = row[0] if row and isinstance(row[0], Mapping) else {}
    sid = params.get("search_id")
    if isinstance(sid, bool) or not isinstance(sid, int) or sid < 1:
        sid = None
    return sid, params.get("reason") == "manual"


async def _run_items(conn: AsyncConnection, run_id: int) -> list[dict[str, Any]]:
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            "SELECT id, listing_id FROM core.screen_item WHERE run_id = %s ORDER BY id", (run_id,)
        )
        return list(await cur.fetchall())


async def claim_screen_batch(claim_token: str, max_items: int) -> Any:
    """Claim pool items for the candidate run (section 4.4). Return the item ids and the manifest URL."""

    async def body(ctx: AgentContext, conn: AsyncConnection, now: datetime) -> ToolOutput:
        if (
            not isinstance(max_items, int)
            or isinstance(max_items, bool)
            or not 1 <= max_items <= rules.MAX_CLAIM_ITEMS
        ):
            raise AgentError("validation_failed", "max_items must be from 1 to 40.", details=["max_items"])
        claim = await load_claim(conn, claim_token, now, kind="candidate_screen")
        await check_not_paused(conn)
        caps = await read_caps(conn)
        main_used, backlog_used = await _used_today(conn, now)
        total_room = max(0, caps.daily_listing_max - main_used - backlog_used)
        existing = await _run_items(conn, claim.run_id)
        if existing:
            # A second call gives the same claim. It claims no new item.
            items = [{"item_id": int(r["id"]), "listing_id": int(r["listing_id"])} for r in existing]
            result = {
                "run_id": claim.run_id,
                "items": items,
                "manifest_url": manifest_link(ctx, claim_token),
                "remaining_today": total_room,
            }
            return ToolOutput(
                result, rows=len(items), record={"job_id": claim.job_id, "run_id": claim.run_id}
            )
        # Items of closed runs that stayed "claimed" go back to the pool.
        await conn.execute(
            """
            UPDATE core.screen_item s SET state = 'pool', run_id = NULL
              FROM jobs.agent_run r
             WHERE s.run_id = r.id AND s.state = 'claimed' AND r.finished_at IS NOT NULL
            """
        )
        search_ids = await live_searches(conn)
        main_room = max(0, min(caps.main_daily - main_used, total_room))
        # CH-7: a scan that a person started in the chat names its search in the job row. The session
        # passes no input for it. Such a scan uses the full room that the other runs of the day left.
        only_search, manual = await _job_scope(conn, claim.job_id)
        if only_search is not None:
            search_ids = [sid for sid in search_ids if sid == only_search]
        if manual:
            main_room = total_room
        queues_main: dict[int, list[Mapping[str, Any]]] = {}
        queues_backlog: dict[int, list[Mapping[str, Any]]] = {}
        async with conn.cursor(row_factory=dict_row) as cur:
            for sid in search_ids:
                await cur.execute(
                    """
                    SELECT s.id, s.listing_id, s.saved_search_id, s.reason
                      FROM core.screen_item s
                      JOIN core.listing l ON l.id = s.listing_id
                     WHERE s.state = 'pool' AND s.saved_search_id = %s
                       AND l.hidden_at IS NULL AND l.status = ANY(%s)
                     ORDER BY array_position(%s::text[], s.reason), s.queued_at, s.id
                     LIMIT %s
                       FOR UPDATE OF s SKIP LOCKED
                    """,
                    (sid, list(ACTIVE_STATUSES), [*MAIN_REASONS, BACKLOG_REASON], POOL_READ_LIMIT),
                )
                for r in await cur.fetchall():
                    target = queues_backlog if r["reason"] == BACKLOG_REASON else queues_main
                    target.setdefault(sid, []).append(r)
        main = round_robin(queues_main, min(max_items, main_room))
        backlog = round_robin(queues_backlog, max(0, min(max_items - len(main), total_room - len(main))))
        chosen = main + backlog
        result: dict[str, Any] = {"run_id": claim.run_id, "items": [], "manifest_url": None}
        if chosen:
            ids = [int(r["id"]) for r in chosen]
            await conn.execute(
                "UPDATE core.screen_item SET state = 'claimed', run_id = %s WHERE id = ANY(%s)",
                (claim.run_id, ids),
            )
            snapshot = await criteria_snapshot(conn, sorted({int(r["saved_search_id"]) for r in chosen}))
            await conn.execute(
                "UPDATE jobs.agent_run SET criteria = %s, items_claimed = %s WHERE id = %s",
                (Jsonb(snapshot), len(ids), claim.run_id),
            )
            result["items"] = [{"item_id": int(r["id"]), "listing_id": int(r["listing_id"])} for r in chosen]
            result["manifest_url"] = manifest_link(ctx, claim_token)
        result["remaining_today"] = max(0, total_room - len(chosen))
        record = {
            "job_id": claim.job_id,
            "run_id": claim.run_id,
            "arguments": {"max_items": max_items},
            "item_ids": [i["item_id"] for i in result["items"]],
        }
        return ToolOutput(result, rows=len(chosen), record=record)

    return await run_tool("claim_screen_batch", body, write=True)


# ---------------------------------------------------------------- finish_agent_run


async def _screen_only_candidates(
    conn: AsyncConnection, claim: Claim, now: datetime, audits: list[AuditRow]
) -> int:
    """Write a "Screen only" candidate for each verify item that the run did not verify.

    The AI never rejects a listing. A listing of the verify list thus stays visible when the verify step
    did not run.
    """
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT s.listing_id, s.saved_search_id
              FROM core.screen_item s
             WHERE s.run_id = %s AND s.verify AND s.state = 'screened'
            """,
            (claim.run_id,),
        )
        rows = await cur.fetchall()
    n = 0
    for r in rows:
        score = await _screen_score(conn, claim, int(r["listing_id"]), int(r["saved_search_id"]))
        done = await write_candidate(
            conn,
            listing_id=int(r["listing_id"]),
            search_id=int(r["saved_search_id"]),
            score=score,
            verified=False,
            not_shown=False,
            create=True,
            now=now,
            audits=audits,
        )
        n += done == "new"
    return n


async def _screen_score(conn: AsyncConnection, claim: Claim, listing_id: int, search_id: int) -> int:
    """Return the screen score of one listing and search of the run, from the stored findings."""
    snap = claim.searches.get(search_id)
    if snap is None:
        return 0
    cur = await conn.execute(
        """
        SELECT criterion_id, verdict, confidence FROM core.photo_finding
         WHERE run_id = %s AND listing_id = %s AND stage = 'screen' AND criterion_id = ANY(%s)
        """,
        (claim.run_id, listing_id, sorted(snap.criterion_ids)),
    )
    verdicts = {int(c): rules.Verdict(int(c), v, conf) for c, v, conf in await cur.fetchall()}
    crit = [c for c in snap.rule_criteria if c.id in verdicts]
    return (rules.score_half_points(crit, verdicts) + 1) // 2 if crit else 0


async def finish_agent_run(
    claim_token: str, outcome: str, note: str = "", unfinished_item_ids: list[int] | None = None
) -> Any:
    """Close the run, return the unfinished items to the pool and end the lease (section 4.4)."""

    async def body(ctx: AgentContext, conn: AsyncConnection, now: datetime) -> ToolOutput:
        ids = list(unfinished_item_ids or [])
        if outcome not in rules.FINISH_OUTCOMES:
            raise AgentError(
                "validation_failed",
                "outcome must be ok, partial, photo_error, stopped or error.",
                details=["outcome"],
            )
        if not isinstance(note, str) or len(note) > rules.MAX_NOTE_CHARS:
            raise AgentError("validation_failed", "note must have 500 characters or fewer.", details=["note"])
        if len(ids) > MAX_UNFINISHED_IDS or any(not isinstance(i, int) or isinstance(i, bool) for i in ids):
            raise AgentError(
                "validation_failed",
                "unfinished_item_ids must be a list of item ids.",
                details=["unfinished_item_ids"],
            )
        claim = await load_claim(conn, claim_token, now, allow_done=True)
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                "SELECT id, state FROM core.screen_item WHERE run_id = %s FOR UPDATE", (claim.run_id,)
            )
            items = {int(r["id"]): r["state"] for r in await cur.fetchall()}
        outside = sorted(set(ids) - set(items))
        if outside:
            raise AgentError(
                "not_in_claim",
                "An unfinished item id is not an item of this run.",
                details=[str(i) for i in outside],
            )
        audits: list[AuditRow] = []
        # Each item that is still claimed goes back to the pool, also an item that the list does not name.
        cur = await conn.execute(
            """
            UPDATE core.screen_item SET state = 'pool', run_id = NULL
             WHERE run_id = %s AND state = 'claimed'
            """,
            (claim.run_id,),
        )
        returned = cur.rowcount or 0
        screen_only = (
            await _screen_only_candidates(conn, claim, now, audits) if claim.kind == "candidate_screen" else 0
        )
        done = sum(1 for s in items.values() if s in ("screened", "verified"))
        await conn.execute(
            """
            UPDATE jobs.agent_run
               SET finished_at = %s, outcome = %s, agent_note = %s, items_done = least(%s, items_claimed)
             WHERE id = %s
            """,
            (now, outcome, note or None, done, claim.run_id),
        )
        job_state = claim.state
        if claim.state == "claimed":
            error = None
            job_state = "done" if outcome in rules.DONE_OUTCOMES else "failed"
            if claim.kind in rules.REPORT_KINDS and job_state == "done":
                # A research job is done only with a report. The report tool sets "done".
                job_state = "failed"
                error = "The research run ended without a report."
            if job_state == "failed" and error is None:
                error = f"The agent run ended with the outcome {outcome}."
            await conn.execute(
                """
                UPDATE jobs.agent_job
                   SET state = %s, finished_at = %s, error = %s, lease_until = %s, claim_token_hash = NULL
                 WHERE id = %s
                """,
                (job_state, now, error, now, claim.job_id),
            )
        else:
            await conn.execute(
                "UPDATE jobs.agent_job SET lease_until = %s, claim_token_hash = NULL WHERE id = %s",
                (now, claim.job_id),
            )
        audits.append(AuditRow("jobs.agent_job", claim.job_id, "update", {"state": job_state}))
        result = {
            "ok": True,
            "run_id": claim.run_id,
            "job_state": job_state,
            "returned_to_pool": returned,
            "screen_only_candidates": screen_only,
        }
        record = {
            "job_id": claim.job_id,
            "run_id": claim.run_id,
            "arguments": {"outcome": outcome, "note": note, "unfinished_item_ids": ids},
        }
        return ToolOutput(result, record=record, audits=audits)

    return await run_tool("finish_agent_run", body, write=True)
