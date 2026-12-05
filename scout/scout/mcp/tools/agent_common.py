"""Shared parts of the agent tools on /mcp/agent (work package AG-4b).

Sources: subsystem-ai-agents.md sections 4.1 to 4.4, PLAN.md section 13.7 row AG-4b.

- run_tool() runs one tool call: the scope check, the write limit, one database transaction, the output
  filter, the size rule and one ops.mcp_call row. A refusal gives the error object of the contract
  (scout/contracts/agent/error_codes.json) as a tool error. A refused write changes no row.
- Each successful write also writes one raw.record row with the source ai-agent. The row holds the
  tool arguments without the claim token. Changes of candidates and reports write ops.audit_log rows
  with the actor ai:<agent user id>:claude-task and the channel agent.
- load_claim() finds the job of a claim token. The token binds the job kind, the run, the item IDs, the
  listing IDs and the criterion IDs of the claimed searches. A wrong token or a token after the lease end
  gives lease_expired.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from mcp_types import CallToolResult, TextContent
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from scout.api.output_filter import scrub
from scout.core import agent_rules as rules
from scout.core.agent_rules import AgentError
from scout.egress.deny import PORTAL_IMAGE_DOMAINS
from scout.jobs.agents_fire import read_agents_paused
from scout.mcp.agent_server import AgentContext, audit, current_agent
from scout.mcp.output_filter import OutputFilterError, check_clean

log = logging.getLogger("scout.mcp.agent")

WRITE_TOOLS: tuple[str, ...] = (
    "start_agent_job",
    "claim_screen_batch",
    "submit_screen_results",
    "submit_verified_findings",
    "save_research_report",
    "finish_agent_run",
    # OPT-RESEARCH
    "save_area_research_report",
    # AiR cloud research
    "save_air_research_progress",
    "finish_air_research",
)
READ_TOOLS: tuple[str, ...] = (
    "get_listing_for_review",
    "get_listing_photos",
    "get_area_research_request",
    "get_air_research_run",
    "get_air_run_listings",
)
SOURCE_SLUG = "ai-agent"
PHOTO_PATH_KEY = "agents.photo_path"
PHOTO_PATHS = ("P-A", "P-B", "P-D", "P-C")
DEFAULT_PHOTO_PATH = "P-A"
DOMAINS_KEY = "agents.research_domains"
PORTAL_HOST_TEXT = "[portal image host]"
_PORTAL_HOST_RE = re.compile(
    "|".join(re.escape(d) for d in sorted(PORTAL_IMAGE_DOMAINS, key=len, reverse=True)), re.IGNORECASE
)


def utcnow() -> datetime:
    """Return the current time. Tests replace this function."""
    return datetime.now(UTC)


# ---------------------------------------------------------------- output


def _strip_portal_hosts(value: Any) -> Any:
    if isinstance(value, str):
        return _PORTAL_HOST_RE.sub(PORTAL_HOST_TEXT, value)
    if isinstance(value, dict):
        return {k: _strip_portal_hosts(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_strip_portal_hosts(v) for v in value]
    return value


def clean_output(value: Any) -> Any:
    """Return a copy of a result with no portal image URL and no portal image host name (L11 filter).

    A listing description can name a portal image host in plain text. The filter replaces the name.
    check_clean() is the last check. A result that still names a host raises OutputFilterError.
    """
    out = _strip_portal_hosts(scrub(value))
    check_clean(out)
    return out


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def result_text(value: Any) -> str:
    """Return the JSON text of a clean result. Raise AgentError when the text is too long."""
    text = dumps(clean_output(value))
    if len(text) >= rules.MAX_RESULT_CHARS:
        raise AgentError("limit_reached", "The result is larger than the size limit of 40,000 characters.")
    return text


def tool_result(text: str, *, is_error: bool = False) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=text)], is_error=is_error)


# ---------------------------------------------------------------- tool runner


@dataclass(frozen=True)
class AuditRow:
    """One ops.audit_log row of an agent write."""

    table_name: str
    row_id: int
    action: str
    new_value: Mapping[str, Any] | None = None


@dataclass
class ToolOutput:
    """The result of one tool body.

    record is the raw.record payload of a write (the arguments without the claim token).
    entity is the entity of the raw.record row, for example ("listing", 42).
    """

    result: Any
    rows: int = 1
    record: Mapping[str, Any] | None = None
    entity: tuple[str, int] | None = None
    audits: list[AuditRow] = field(default_factory=list)


Body = Callable[[AgentContext, AsyncConnection, datetime], Awaitable[ToolOutput]]


async def _check_write_limit(conn: AsyncConnection, ctx: AgentContext, now: datetime) -> None:
    """Refuse the call when the agent user made 60 write calls in the last hour (section 4.4)."""
    cur = await conn.execute(
        """
        SELECT count(*), min(at) FROM ops.mcp_call
         WHERE user_id = %s AND endpoint = 'mcp_agent' AND tool = ANY(%s)
           AND status <> 'rate_limited' AND at > %s - interval '1 hour'
        """,
        (ctx.caller.user_id, list(WRITE_TOOLS), now),
    )
    row = await cur.fetchone()
    count = int(row[0]) if row else 0
    if count >= rules.WRITE_CALLS_PER_HOUR:
        oldest = row[1] if row and row[1] else now
        wait = int((oldest - now).total_seconds()) + 3600 + 1
        raise AgentError(
            "rate_limited",
            f"The agent user made {rules.WRITE_CALLS_PER_HOUR} write calls in the last hour. "
            "Wait, then try again.",
            retry_after_s=max(1, min(3600, wait)),
        )


async def _write_provenance(
    conn: AsyncConnection, ctx: AgentContext, tool: str, call_id: int, out: ToolOutput
) -> None:
    """Write the raw.record row and the ops.audit_log rows of one successful write call."""
    payload = {"tool": tool, "actor": ctx.actor, **dict(out.record or {})}
    text = dumps(payload)
    entity_type, entity_id = out.entity if out.entity else (None, None)
    await conn.execute(
        """
        INSERT INTO raw.record (source_id, external_id, content_hash, payload, mcp_call_id,
                                entity_type, entity_id)
        SELECT id, %s, %s, %s, %s, %s, %s FROM core.source WHERE slug = %s
        """,
        (
            f"mcp_call:{call_id}",
            hashlib.sha256(text.encode("utf-8")).digest(),
            Jsonb(json.loads(text)),
            call_id,
            entity_type,
            entity_id,
            SOURCE_SLUG,
        ),
    )
    for a in out.audits:
        await conn.execute(
            """
            INSERT INTO ops.audit_log (actor, channel, route, table_name, row_id, action, new_value,
                                       mcp_call_id)
            VALUES (%s, 'agent', %s, %s, %s, %s, %s, %s)
            """,
            (
                ctx.actor,
                f"mcp_agent/{tool}",
                a.table_name,
                str(a.row_id),
                a.action,
                Jsonb(dict(a.new_value)) if a.new_value is not None else None,
                call_id,
            ),
        )


async def run_tool(tool: str, body: Body, *, write: bool) -> CallToolResult:
    """Run one agent tool call. Return the JSON result, or the error object as a tool error."""
    ctx = current_agent()
    started = time.monotonic()
    now = utcnow()
    async with ctx.pools.app.connection() as conn:
        try:
            if write and not ctx.can_write:
                raise AgentError(
                    "not_claimable",
                    "The connector grant has no write scope. Connect Scout Agent again with write access.",
                )
            if write:
                await _check_write_limit(conn, ctx, now)
            async with conn.transaction():
                out = await body(ctx, conn, now)
                text = result_text(out.result)
                call_id = await audit(conn, ctx, tool, "ok", started=started, result=text, rows=out.rows)
                if write:
                    await _write_provenance(conn, ctx, tool, call_id, out)
            return tool_result(text)
        except AgentError as err:
            text = dumps(err.as_object())
            status = "rate_limited" if err.code == "rate_limited" else "refused"
            await audit(conn, ctx, tool, status, started=started, result=text, rows=0, error_code=err.code)
            log.info("The agent tool %s refused the call with the code %s.", tool, err.code)
            return tool_result(text, is_error=True)
        except OutputFilterError:
            text = dumps(rules.error_object("validation_failed", "The result failed the output filter."))
            await audit(
                conn, ctx, tool, "error", started=started, result=text, rows=0, error_code="output_filter"
            )
            log.error("The agent tool %s made a result that failed the output filter.", tool)
            return tool_result(text, is_error=True)
        except Exception:
            log.exception("The agent tool %s failed.", tool)
            try:
                await conn.rollback()
                await audit(
                    conn, ctx, tool, "error", started=started, result="", rows=0, error_code="internal"
                )
                await conn.commit()
            except Exception:  # noqa: BLE001
                log.warning("The agent tool %s could not write its audit row.", tool)
            raise


# ---------------------------------------------------------------- settings


async def read_setting(conn: AsyncConnection, key: str) -> Any:
    cur = await conn.execute("SELECT value FROM ops.setting WHERE key = %s", (key,))
    row = await cur.fetchone()
    return row[0] if row else None


async def read_photo_path(conn: AsyncConnection) -> str:
    """Return the photo path of the agents (section 4.3). A missing or bad value gives P-A."""
    value = await read_setting(conn, PHOTO_PATH_KEY)
    return value if value in PHOTO_PATHS else DEFAULT_PHOTO_PATH


async def check_not_paused(conn: AsyncConnection) -> None:
    if await read_agents_paused(conn):
        raise AgentError("paused", "The owner paused the agents. The server refuses all jobs.")


# ---------------------------------------------------------------- claim


@dataclass(frozen=True)
class SearchSnap:
    """One claimed search with the criteria that the run uses (from jobs.agent_run.criteria)."""

    saved_search_id: int
    name: str
    criteria_version: int
    criteria: tuple[Mapping[str, Any], ...]

    @property
    def rule_criteria(self) -> list[rules.RuleCriterion]:
        return [
            rules.RuleCriterion(int(c["id"]), str(c["importance"]), int(c["weight"])) for c in self.criteria
        ]

    @property
    def criterion_ids(self) -> frozenset[int]:
        return frozenset(int(c["id"]) for c in self.criteria)


@dataclass
class Claim:
    """The job and the open run of one claim token."""

    job_id: int
    kind: str
    state: str
    listing_id: int | None
    lease_until: datetime
    run_id: int
    task: str
    searches: dict[int, SearchSnap]

    @property
    def criterion_search(self) -> dict[int, int]:
        """Return the search id of each criterion of the claim."""
        return {cid: s.saved_search_id for s in self.searches.values() for cid in s.criterion_ids}


def parse_snapshot(value: object) -> dict[int, SearchSnap]:
    """Read the claimed searches from jobs.agent_run.criteria."""
    out: dict[int, SearchSnap] = {}
    if not isinstance(value, Mapping):
        return out
    for s in value.get("searches") or ():
        if not isinstance(s, Mapping):
            continue
        sid = int(s["saved_search_id"])
        out[sid] = SearchSnap(
            saved_search_id=sid,
            name=str(s.get("name") or f"Search {sid}"),
            criteria_version=int(s.get("criteria_version") or 1),
            criteria=tuple(c for c in s.get("criteria") or () if isinstance(c, Mapping)),
        )
    return out


_EXPIRED = "The claim token is not valid, or the lease ended. Stop the session."


async def load_claim(
    conn: AsyncConnection,
    token: object,
    now: datetime,
    *,
    kind: str | None = None,
    allow_done: bool = False,
) -> Claim:
    """Return the claim of a token and lock its job row. Raise AgentError for a wrong or old token.

    - A wrong token, a token of a repaired job and a token after lease_until give lease_expired.
    - kind: the job kind that the tool needs. Another kind gives wrong_kind.
    - allow_done: a favorite job is done after save_research_report. finish_agent_run still accepts it.
    """
    if not isinstance(token, str) or not rules.CLAIM_TOKEN_RE.fullmatch(token):
        raise AgentError("lease_expired", _EXPIRED)
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT id, kind, state, listing_id, lease_until FROM jobs.agent_job
             WHERE claim_token_hash = %s
               FOR UPDATE
            """,
            (rules.token_hash(token),),
        )
        job = await cur.fetchone()
        if job is None or job["lease_until"] is None or job["lease_until"] <= now:
            raise AgentError("lease_expired", _EXPIRED)
        if job["state"] != "claimed" and not (allow_done and job["state"] == "done"):
            raise AgentError("lease_expired", _EXPIRED)
        await cur.execute(
            """
            SELECT id, task, criteria FROM jobs.agent_run
             WHERE job_id = %s AND finished_at IS NULL
             ORDER BY id DESC LIMIT 1
               FOR UPDATE
            """,
            (job["id"],),
        )
        run = await cur.fetchone()
    if run is None:
        raise AgentError("lease_expired", _EXPIRED)
    if kind is not None and job["kind"] != kind:
        raise AgentError(
            "wrong_kind", f"This tool needs a {kind} claim. The claimed job is a {job['kind']} job."
        )
    return Claim(
        job_id=int(job["id"]),
        kind=str(job["kind"]),
        state=str(job["state"]),
        listing_id=int(job["listing_id"]) if job["listing_id"] is not None else None,
        lease_until=job["lease_until"],
        run_id=int(run["id"]),
        task=str(run["task"]),
        searches=parse_snapshot(run["criteria"]),
    )


async def claim_listing_ids(conn: AsyncConnection, claim: Claim) -> set[int]:
    """Return the listing ids of the claim: the job listing, or the listings of the claimed items."""
    if claim.kind == "favorite_research":
        return {claim.listing_id} if claim.listing_id is not None else set()
    if claim.kind == "air_research":
        # The import is local, because agent_air imports this module.
        from scout.mcp.tools import agent_air

        return await agent_air.run_listing_ids(conn, claim.job_id)
    cur = await conn.execute(
        "SELECT DISTINCT listing_id FROM core.screen_item WHERE run_id = %s", (claim.run_id,)
    )
    return {int(r[0]) for r in await cur.fetchall()}


def manifest_link(ctx: AgentContext, claim_token: str) -> str:
    """Return the manifest URL of a claim (section 4.3). The same claim always gives the same URL."""
    from scout.auth import oauth_config as cfg

    token = rules.manifest_token(ctx.settings.session_key, claim_token)
    return rules.manifest_url(cfg.issuer(ctx.settings.public_origin), token)


# ---------------------------------------------------------------- photos


async def current_photo_keys(conn: AsyncConnection, listing_ids: Iterable[int]) -> dict[int, set[str]]:
    """Return the photo keys of the current photo set of each listing (no gone or hidden photo)."""
    ids = sorted(set(listing_ids))
    out: dict[int, set[str]] = {i: set() for i in ids}
    if not ids:
        return out
    cur = await conn.execute(
        """
        SELECT listing_id, photo_key FROM core.listing_photo
         WHERE listing_id = ANY(%s) AND gone_at IS NULL AND hidden_at IS NULL AND photo_key IS NOT NULL
        """,
        (ids,),
    )
    for lid, key in await cur.fetchall():
        out.setdefault(int(lid), set()).add(str(key))
    return out


def unknown_photo_keys(findings: Sequence[rules.Finding], keys: set[str]) -> list[str]:
    return [e.photo_key for f in findings for e in f.evidence if e.photo_key not in keys]


# ---------------------------------------------------------------- candidates


async def write_candidate(
    conn: AsyncConnection,
    *,
    listing_id: int,
    search_id: int,
    score: int,
    verified: bool,
    not_shown: bool,
    create: bool,
    now: datetime,
    audits: list[AuditRow],
) -> str:
    """Write the candidate row of one listing and one search by the rule of section 6.5.

    - A decided candidate (decided_by set): only score and last_reviewed_at change. The state and the
      flags never change.
    - An undecided candidate: the flags, the score and last_reviewed_at change. The state stays.
    - No candidate and create: a new candidate with the state "new".
    - No candidate and not create: no row (weak and low_score results add no candidate).
    Return "new", "updated" or "none". The tools never delete a candidate.
    """
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT id, decided_by FROM core.candidate
             WHERE listing_id = %s AND saved_search_id = %s
               FOR UPDATE
            """,
            (listing_id, search_id),
        )
        row = await cur.fetchone()
        if row is not None:
            if row["decided_by"] is not None:
                await cur.execute(
                    """
                    UPDATE core.candidate
                       SET score = %s, last_reviewed_at = greatest(last_reviewed_at, %s)
                     WHERE id = %s
                    """,
                    (score, now, row["id"]),
                )
                value: dict[str, Any] = {"score": score}
            else:
                await cur.execute(
                    """
                    UPDATE core.candidate
                       SET score = %s, verified = %s, not_shown = %s,
                           last_reviewed_at = greatest(last_reviewed_at, %s)
                     WHERE id = %s
                    """,
                    (score, verified, not_shown, now, row["id"]),
                )
                value = {"score": score, "verified": verified, "not_shown": not_shown}
            audits.append(AuditRow("core.candidate", int(row["id"]), "update", value))
            return "updated"
        if not create:
            return "none"
        await cur.execute(
            """
            INSERT INTO core.candidate (listing_id, saved_search_id, state, verified, not_shown, score,
                                        first_reviewed_at, last_reviewed_at)
            VALUES (%s, %s, 'new', %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (listing_id, search_id, verified, not_shown, score, now, now),
        )
        new = await cur.fetchone()
        assert new is not None
        audits.append(
            AuditRow(
                "core.candidate",
                int(new["id"]),
                "insert",
                {"state": "new", "score": score, "verified": verified, "not_shown": not_shown},
            )
        )
        return "new"


async def insert_findings(
    conn: AsyncConnection,
    *,
    listing_id: int,
    run_id: int,
    criteria_version: int,
    photo_set: str,
    findings: Sequence[rules.Finding],
) -> int:
    """Append the findings of one listing and one search (core.photo_finding). Return the row count."""
    for f in findings:
        await conn.execute(
            """
            INSERT INTO core.photo_finding (listing_id, criterion_id, run_id, stage, model, criteria_version,
                                            photo_set, verdict, confidence, evidence, reason, source)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                listing_id,
                f.criterion_id,
                run_id,
                f.stage,
                f.model,
                criteria_version,
                photo_set,
                f.verdict,
                f.confidence,
                Jsonb([e.model_dump(exclude_none=True) for e in f.evidence]),
                f.reason,
                f.source,
            ),
        )
    return len(findings)
