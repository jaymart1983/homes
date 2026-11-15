"""Free-text area research: the third cloud task (work package OPT-RESEARCH).

Sources: PLAN.md section 13.9 (optional parts), Appendix A row C21, subsystem-ai-agents.md sections 3, 4,
7 and 10 (the same cloud agent design as the favorite research), OWNER-DECISIONS.md (MCP section).

A person writes one question about an area, for example "What road work is planned near 9th and 9th?".
The app writes one jobs.agent_job row (kind area_research) and one core.area_research_request row.
The worker fires the cloud task "Scout area research" with the text job:<id>. The session reads the
question through the agent tool get_area_research_request and saves one report with
save_area_research_report.

Rules:
1. The part is off after install. The setting optional.area_research turns it on. Only the JSON value
   true means on. With the switch off, the app queues no job, the worker fires no area job and
   start_agent_job refuses the task area.
2. Only a person in the Scout app starts a job. No tool on /mcp starts one (owner MCP decision of 2026-11-14).
3. One open area research job at a time (the unique index agent_job_open_ux of AG-1).
4. A person can queue REQUESTS_PER_USER_DAY requests each local day. The worker starts WEEKLY_FIRES cloud
   sessions for area jobs each week or fewer. Each fire of a job counts, also a second fire after a
   repair. The next fire waits until the next Monday 00:00 local time.
5. The fire payload holds only job:<id>. The question never goes into the payload.
6. The question is data for the agent. It cannot name a listing portal host.
7. The report has no photo and no listing data. Each note item refers to one web item or more of the
   same report. A source outside the research allowlist is stored with unverified_source = true.
   The UI shows it as plain text.

This module holds the rules and the database service. It sends no request.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime, timedelta
from typing import Annotated, Any, Literal

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from scout.core import agent_rules as rules
from scout.core.agent_rules import AgentError
from scout.egress.deny import is_denied_host
from scout.jobs import agents_fire

# ---------------------------------------------------------------- design values

SWITCH_KEY = "optional.area_research"
CAPS_KEY = "agents.caps"
DOMAINS_KEY = "agents.research_domains"
KIND = "area_research"
TASK = "area"
# Lease of an area research claim. The run has no photo step. Design value.
LEASE = timedelta(minutes=90)
QUESTION_MIN_CHARS = 10
QUESTION_MAX_CHARS = 1000
# Requests of one person each local day. Design value.
REQUESTS_PER_USER_DAY = 3
# Area research fires (cloud sessions) each week. Each fire of a job counts.
# The override agents.caps.area_weekly can lower the value. Design value.
WEEKLY_FIRES = 3
# Area reports each local day for the agent user. Design value.
REPORTS_PER_DAY = 5
MAX_ITEMS = 120
MAX_WEB_ITEMS = 40
MAX_SUMMARY_ITEMS = 5
MAX_ITEM_WORDS = rules.MAX_ITEM_WORDS
# The prompt asks for 1,000 words or fewer. The server refuses more than HARD_WORDS.
SOFT_WORDS = 1000
HARD_WORDS = 1200
MAX_REFS = 10
LIST_LIMIT = 50
REPORT_LABEL = "AI research. Check each source before you act."

SECTIONS: tuple[str, ...] = ("summary", "findings", "news", "plans", "questions", "gaps", "sources")
SECTION_TITLES: Mapping[str, str] = {
    "summary": "Summary",
    "findings": "Answer",
    "news": "News",
    "plans": "Planned changes",
    "questions": "Questions to ask",
    "gaps": "Not checked",
    "sources": "Sources",
}
ITEM_TYPES: tuple[str, ...] = ("web", "note", "question", "gap")
# The item types that each section accepts.
SECTION_TYPES: Mapping[str, frozenset[str]] = {
    "summary": frozenset({"note", "gap"}),
    "findings": frozenset({"note", "web"}),
    "news": frozenset({"note", "web"}),
    "plans": frozenset({"note", "web"}),
    "questions": frozenset({"question"}),
    "gaps": frozenset({"gap"}),
    "sources": frozenset({"web"}),
}

OPEN_STATES = ("queued", "fired", "claimed")
OFF_TEXT = "The area research is off. The admin can turn it on in Settings > AI agents > Area research."


class AreaResearchError(Exception):
    """A refusal of the area research service. code is one of ERROR_CODES."""

    ERROR_CODES = ("off", "busy", "not_found", "validation", "limit", "not_cancellable")

    def __init__(self, code: str, message: str) -> None:
        if code not in self.ERROR_CODES:
            raise ValueError(f"The error code {code!r} is not known.")
        super().__init__(message)
        self.code = code
        self.message = message


# ---------------------------------------------------------------- switch and limits


def switch_on(value: object) -> bool:
    """Only the JSON value true turns the part on. Each other value means off."""
    return value is True


def weekly_limit(caps_value: object) -> int:
    """Return the weekly fire limit. The key area_weekly of the setting agents.caps can only lower it."""
    if isinstance(caps_value, Mapping):
        value = caps_value.get("area_weekly")
        if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < WEEKLY_FIRES:
            return value
    return WEEKLY_FIRES


async def _setting(conn: AsyncConnection, key: str) -> Any:
    cur = await conn.execute("SELECT value FROM ops.setting WHERE key = %s", (key,))
    row = await cur.fetchone()
    return row[0] if row else None


async def read_switch(conn: AsyncConnection) -> bool:
    """Return True when the area research is on. A missing row or a bad value means off."""
    return switch_on(await _setting(conn, SWITCH_KEY))


async def read_weekly_limit(conn: AsyncConnection) -> int:
    return weekly_limit(await _setting(conn, CAPS_KEY))


async def fires_this_week(conn: AsyncConnection, week_start: datetime) -> int:
    """Return the count of cloud sessions that the worker started for area research jobs since week_start.

    The count is a count of fires, not of jobs. Each fire starts one cloud session, and each session
    uses the Claude plan limit. The table has no row for each fire. The count comes from these facts:
    - Each repair (a missed claim or an ended lease) follows one fire and adds 1 to attempts.
    - A job that is fired, claimed or done has one more fire than attempts.
    - A failed job below the attempt limit ended in a run without a report: one more fire than attempts.
      A refused fire request of a second fire gives the same row. The count is then 1 too high.
      The error is on the safe side.
    - A job without fired_at had no fire.
    A job counts for the week of its last fire. Its earlier fires count for the same week.
    """
    cur = await conn.execute(
        """
        SELECT coalesce(sum(
                   attempts
                   + CASE WHEN state IN ('fired', 'claimed', 'done') THEN 1
                          WHEN state = 'failed' AND attempts < %s THEN 1
                          ELSE 0 END), 0)
          FROM jobs.agent_job
         WHERE kind = %s AND fired_at >= %s
        """,
        (agents_fire.MAX_ATTEMPTS, KIND, week_start),
    )
    row = await cur.fetchone()
    return int(row[0]) if row else 0


# ---------------------------------------------------------------- question rules

_HOST_RE = re.compile(r"(?<![a-z0-9-])((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63})(?![a-z0-9-])")
_SPACE_RE = re.compile(r"\s+")


def clean_question(value: object) -> str:
    """Return the question with single spaces. Raise AreaResearchError when the question is not permitted.

    Rules: text only, QUESTION_MIN_CHARS to QUESTION_MAX_CHARS characters, no control character, no
    invisible format character, and no name of a listing portal or a portal image host.
    The error text never holds the question.
    """
    if not isinstance(value, str):
        raise AreaResearchError("validation", "The question must be text.")
    text = _SPACE_RE.sub(" ", value).strip()
    if any(unicodedata.category(ch) in ("Cc", "Cf", "Co", "Cs", "Cn") for ch in text):
        raise AreaResearchError("validation", "The question has a character that is not permitted.")
    if not QUESTION_MIN_CHARS <= len(text) <= QUESTION_MAX_CHARS:
        raise AreaResearchError(
            "validation",
            f"The question must have {QUESTION_MIN_CHARS} to {QUESTION_MAX_CHARS} characters.",
        )
    if any(is_denied_host(host) for host in _HOST_RE.findall(text.lower())):
        raise AreaResearchError(
            "validation", "The question names a listing portal. The agent never uses a listing portal."
        )
    return text


# ---------------------------------------------------------------- report rules

ItemKey = Annotated[str, Field(pattern=rules.ITEM_KEY_PATTERN)]
AreaSection = Literal["summary", "findings", "news", "plans", "questions", "gaps", "sources"]
AreaItemType = Literal["web", "note", "question", "gap"]


class AreaReportItem(BaseModel):
    """One item of an area research report as the agent sends it. The agent never sets unverified_source."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    key: ItemKey
    section: AreaSection
    type: AreaItemType
    text: Annotated[str, Field(max_length=400)]
    refs: Annotated[list[ItemKey], Field(min_length=1, max_length=MAX_REFS)] | None = None
    url: Annotated[str, Field(max_length=2000)] | None = None
    accessed: date | None = None

    @field_validator("text")
    @classmethod
    def _text(cls, value: str) -> str:
        if value != value.strip() or not value:
            raise ValueError("The text must not be empty or start or end with a space.")
        if rules.word_count(value) > MAX_ITEM_WORDS:
            raise ValueError(f"The text has more than {MAX_ITEM_WORDS} words.")
        return value

    @field_validator("accessed", mode="before")
    @classmethod
    def _accessed(cls, value: object) -> object:
        if value is not None and not (
            isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value)
        ):
            raise ValueError("accessed must be a date in the form YYYY-MM-DD.")
        return value

    @model_validator(mode="after")
    def _rules(self) -> AreaReportItem:
        if self.type not in SECTION_TYPES[self.section]:
            permitted = " or ".join(sorted(SECTION_TYPES[self.section]))
            raise ValueError(f"An item of the section {self.section} must have the type {permitted}.")
        if self.type == "web":
            if self.url is None or self.accessed is None:
                raise ValueError("A web item needs url and accessed.")
        elif self.url is not None or self.accessed is not None:
            raise ValueError("Only a web item can have url or accessed.")
        if self.type == "note":
            if not self.refs:
                raise ValueError("A note item needs one refs key or more.")
            if len(set(self.refs)) != len(self.refs):
                raise ValueError("refs has a value two times.")
        elif self.refs is not None:
            raise ValueError("Only a note item can have refs.")
        return self


class AreaReportInput(BaseModel):
    """The report of save_area_research_report."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    model: Annotated[str, Field(pattern=rules.MODEL_PATTERN)]
    items: Annotated[list[AreaReportItem], Field(min_length=1, max_length=MAX_ITEMS)]

    @model_validator(mode="after")
    def _rules(self) -> AreaReportInput:
        keys = [i.key for i in self.items]
        if len(set(keys)) != len(keys):
            raise ValueError("Each item key must be unique in the report.")
        summary = sum(1 for i in self.items if i.section == "summary")
        if not 1 <= summary <= MAX_SUMMARY_ITEMS:
            raise ValueError(f"The report needs 1 to {MAX_SUMMARY_ITEMS} summary items.")
        if sum(1 for i in self.items if i.type == "web") > MAX_WEB_ITEMS:
            raise ValueError(f"The report can have {MAX_WEB_ITEMS} web items or fewer.")
        if sum(rules.word_count(i.text) for i in self.items) > HARD_WORDS:
            raise ValueError(f"The report body has more than {HARD_WORDS} words.")
        web = {i.key for i in self.items if i.type == "web"}
        for item in self.items:
            for ref in item.refs or ():
                if ref not in web:
                    raise ValueError(
                        f"The refs key {ref} of the item {item.key} is not a web item of the report."
                    )
        return self


def check_area_report(report: AreaReportInput, domains: Iterable[str]) -> list[dict[str, Any]]:
    """Check each source URL. Return the stored items with unverified_source on each web item.

    Raise AgentError validation_failed when a URL is not https, has a user name or is on a portal host.
    """
    allow = tuple(domains)
    errors: list[str] = []
    stored: list[dict[str, Any]] = []
    for n, item in enumerate(report.items):
        out: dict[str, Any] = {"key": item.key, "section": item.section, "type": item.type, "text": item.text}
        if item.refs:
            out["refs"] = list(item.refs)
        if item.type == "web":
            assert item.url is not None and item.accessed is not None
            try:
                host = rules.source_host(item.url)
            except ValueError as exc:
                errors.append(f"report.items.{n}.url: {exc}")
                continue
            out["url"] = item.url
            out["accessed"] = item.accessed.isoformat()
            out["unverified_source"] = not rules.domain_allowed(host, allow)
        stored.append(out)
    if errors:
        raise AgentError(
            "validation_failed", "The report does not agree with the server rules.", details=errors
        )
    return stored


def source_count(items: Iterable[Mapping[str, Any]]) -> int:
    """Return the count of distinct source URLs of the stored items."""
    return rules.source_count(items)


# ---------------------------------------------------------------- views


def _source_view(item: Mapping[str, Any], domains: Sequence[str]) -> dict[str, Any] | None:
    """Return the source of a stored web item, or None when the UI must not show the URL.

    link is True only for a source that was verified at the save and is on the allowlist of today.
    """
    url = item.get("url")
    if item.get("type") != "web" or not isinstance(url, str):
        return None
    try:
        host = rules.source_host(url)
    except ValueError:
        return None
    link = item.get("unverified_source") is False and rules.domain_allowed(host, domains)
    accessed = item.get("accessed")
    return {
        "url": url,
        "host": host,
        "accessed": accessed if isinstance(accessed, str) else None,
        "link": link,
        "unverified": not link,
    }


def report_view(items: Sequence[Mapping[str, Any]], domains: Sequence[str]) -> list[dict[str, Any]]:
    """Return the sections of a stored report in the fixed order, for the UI.

    Each ref of a note gives the key and the number n of its web item in the report (1 for the first).
    """
    numbers: dict[str, int] = {}
    for item in items:
        if item.get("type") == "web" and isinstance(item.get("key"), str):
            numbers.setdefault(item["key"], len(numbers) + 1)
    out: list[dict[str, Any]] = []
    for section in SECTIONS:
        rows: list[dict[str, Any]] = []
        for item in items:
            if item.get("section") != section:
                continue
            key = str(item.get("key", ""))
            rows.append(
                {
                    "key": key,
                    "type": str(item.get("type", "")),
                    "text": str(item.get("text", "")),
                    "n": numbers.get(key),
                    "refs": [{"key": r, "n": numbers[r]} for r in item.get("refs") or () if r in numbers],
                    "source": _source_view(item, domains),
                }
            )
        out.append({"section": section, "title": SECTION_TITLES[section], "items": rows})
    return out


_STATUS_TEXT: Mapping[str, str] = {
    "queued": "Waiting to start",
    "waiting_week": "Waiting for next week",
    "running": "In progress",
    "ready": "Ready",
    "failed": "Failed",
    "cancelled": "Cancelled",
}


def status_view(state: str, *, has_report: bool, waits_for_week: bool) -> dict[str, str]:
    """Return {code, text} of one request from the state of its job."""
    if state == "queued":
        code = "waiting_week" if waits_for_week else "queued"
    elif state in ("fired", "claimed"):
        code = "running"
    elif state == "done":
        code = "ready" if has_report else "failed"
    elif state == "cancelled":
        code = "cancelled"
    else:
        code = "failed"
    return {"code": code, "text": _STATUS_TEXT[code]}


# ---------------------------------------------------------------- database service


def _utcnow() -> datetime:
    return agents_fire.utcnow()


async def _audit(
    conn: AsyncConnection, actor: str, table: str, row_id: int, action: str, new: Mapping[str, Any]
) -> None:
    await conn.execute(
        """
        INSERT INTO ops.audit_log (actor, channel, route, table_name, row_id, action, new_value)
        VALUES (%s, 'ui', 'api/area-research', %s, %s, %s, %s)
        """,
        (actor, table, str(row_id), action, Jsonb(dict(new))),
    )


async def set_switch(conn: AsyncConnection, *, user_id: int, enabled: bool) -> bool:
    """Turn the area research on or off. The API permits only the admin to call this function."""
    async with conn.transaction():
        await conn.execute(
            """
            INSERT INTO ops.setting (key, value, updated_at, updated_by) VALUES (%s, %s, now(), %s)
            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now(),
                                            updated_by = EXCLUDED.updated_by
            """,
            (SWITCH_KEY, Jsonb(bool(enabled)), f"user:{user_id}"),
        )
    return bool(enabled)


async def list_areas(conn: AsyncConnection) -> list[dict[str, Any]]:
    """Return the areas that a request can name: each area that is not hidden and not a rule area."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT id, name, kind, region FROM core.area
             WHERE hidden_at IS NULL AND NOT is_rule_area
             ORDER BY region DESC, name, id LIMIT 500
            """
        )
        return [dict(r) for r in await cur.fetchall()]


async def config(conn: AsyncConnection, now: datetime | None = None) -> dict[str, Any]:
    """Return the switch, the limits and the area list for the UI."""
    now = now or _utcnow()
    limit = await read_weekly_limit(conn)
    used = await fires_this_week(conn, agents_fire.week_start(now))
    return {
        "enabled": await read_switch(conn),
        "agents_paused": await agents_fire.read_agents_paused(conn),
        "week": {"used": used, "limit": limit},
        "daily_requests": REQUESTS_PER_USER_DAY,
        "question": {"min_chars": QUESTION_MIN_CHARS, "max_chars": QUESTION_MAX_CHARS},
        "label": REPORT_LABEL,
        "areas": await list_areas(conn),
    }


async def request_area_research(
    conn: AsyncConnection,
    *,
    user_id: int,
    question: object,
    area_id: int | None = None,
    origin: str = "button",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Queue one area research job and write its request row. Return the request view.

    Refusals: off (the switch), validation (the question or the area), limit (requests of the person
    today) and busy (another area research job is open).
    """
    now = now or _utcnow()
    text = clean_question(question)
    async with conn.transaction():
        # The lock makes the checks and the insert one step for all persons.
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext('scout.area_research.request'))")
        if not await read_switch(conn):
            raise AreaResearchError("off", OFF_TEXT)
        if area_id is not None:
            cur = await conn.execute(
                "SELECT 1 FROM core.area WHERE id = %s AND hidden_at IS NULL AND NOT is_rule_area", (area_id,)
            )
            if await cur.fetchone() is None:
                raise AreaResearchError("validation", "The area does not exist.")
        cur = await conn.execute(
            "SELECT count(*) FROM core.area_research_request WHERE requested_by = %s AND created_at >= %s",
            (user_id, agents_fire.day_start(now)),
        )
        row = await cur.fetchone()
        if row and int(row[0]) >= REQUESTS_PER_USER_DAY:
            raise AreaResearchError(
                "limit", f"You asked {REQUESTS_PER_USER_DAY} research questions today. Try again tomorrow."
            )
        queued = await agents_fire.queue_agent_job(
            conn, KIND, requested_by=f"user:{user_id}", origin=origin, now=now
        )
        if not queued.created:
            raise AreaResearchError(
                "busy", "Another area research is open. Wait until it is ready, or cancel it."
            )
        cur = await conn.execute(
            """
            INSERT INTO core.area_research_request (job_id, area_id, question, requested_by, created_at)
            VALUES (%s, %s, %s, %s, %s) RETURNING id
            """,
            (queued.job_id, area_id, text, user_id, now),
        )
        new = await cur.fetchone()
        assert new is not None
        request_id = int(new[0])
        await _audit(
            conn,
            f"user:{user_id}",
            "core.area_research_request",
            request_id,
            "insert",
            {"job_id": queued.job_id, "area_id": area_id},
        )
        return await get_request(conn, request_id, now=now)


_REQUEST_SQL = """
SELECT q.id AS request_id, q.job_id, q.area_id, a.name AS area_name, q.question, q.requested_by,
       u.display_name AS requested_by_name, q.created_at,
       j.state, j.not_before, j.finished_at, j.error,
       r.id AS report_id, r.model, r.items, r.word_count, r.source_count, r.created_at AS report_created_at
  FROM core.area_research_request q
  JOIN jobs.agent_job j ON j.id = q.job_id
  JOIN auth.app_user u ON u.id = q.requested_by
  LEFT JOIN core.area a ON a.id = q.area_id
  LEFT JOIN core.area_research_report r ON r.request_id = q.id
"""


def _request_view(
    row: Mapping[str, Any], now: datetime, domains: Sequence[str] | None, *, user_id: int | None
) -> dict[str, Any]:
    has_report = row["report_id"] is not None
    waits = (
        row["state"] == "queued"
        and row["not_before"] is not None
        and row["not_before"] > now + timedelta(hours=1)
    )
    out: dict[str, Any] = {
        "request_id": int(row["request_id"]),
        "job_id": int(row["job_id"]),
        "area": {"id": int(row["area_id"]), "name": row["area_name"]} if row["area_id"] is not None else None,
        "question": row["question"],
        "requested_by": row["requested_by_name"],
        "mine": user_id is not None and int(row["requested_by"]) == user_id,
        "created_at": row["created_at"],
        "status": status_view(str(row["state"]), has_report=has_report, waits_for_week=waits),
        "starts_at": row["not_before"] if row["state"] == "queued" else None,
        "can_cancel": row["state"] == "queued",
        "report": None,
    }
    if has_report:
        report: dict[str, Any] = {
            "report_id": int(row["report_id"]),
            "model": row["model"],
            "word_count": int(row["word_count"]),
            "source_count": int(row["source_count"]),
            "created_at": row["report_created_at"],
        }
        if domains is not None:
            report["sections"] = report_view(row["items"] or [], domains)
        out["report"] = report
    return out


async def list_requests(
    conn: AsyncConnection, *, user_id: int | None = None, limit: int = LIST_LIMIT, now: datetime | None = None
) -> list[dict[str, Any]]:
    """Return the newest requests of both persons, without the report items."""
    now = now or _utcnow()
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            _REQUEST_SQL + " ORDER BY q.created_at DESC, q.id DESC LIMIT %s",
            (max(1, min(limit, LIST_LIMIT)),),
        )
        rows = await cur.fetchall()
    return [_request_view(r, now, None, user_id=user_id) for r in rows]


async def get_request(
    conn: AsyncConnection, request_id: int, *, user_id: int | None = None, now: datetime | None = None
) -> dict[str, Any]:
    """Return one request with its status and its report. Raise not_found for an unknown id."""
    now = now or _utcnow()
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(_REQUEST_SQL + " WHERE q.id = %s", (request_id,))
        row = await cur.fetchone()
    if row is None:
        raise AreaResearchError("not_found", "The area research request does not exist.")
    domains = rules.research_domains(await _setting(conn, DOMAINS_KEY))
    out = _request_view(row, now, domains, user_id=user_id)
    out["label"] = REPORT_LABEL
    return out


async def cancel_request(
    conn: AsyncConnection, *, user_id: int, request_id: int, now: datetime | None = None
) -> dict[str, Any]:
    """Cancel a request whose job is still queued. A fired or claimed job cannot be cancelled."""
    now = now or _utcnow()
    async with conn.transaction():
        cur = await conn.execute(
            """
            SELECT j.id, j.state FROM core.area_research_request q
              JOIN jobs.agent_job j ON j.id = q.job_id
             WHERE q.id = %s FOR UPDATE OF j
            """,
            (request_id,),
        )
        row = await cur.fetchone()
        if row is None:
            raise AreaResearchError("not_found", "The area research request does not exist.")
        if row[1] != "queued":
            raise AreaResearchError(
                "not_cancellable", "The research started already, or it ended. It cannot be cancelled."
            )
        await conn.execute(
            """
            UPDATE jobs.agent_job
               SET state = 'cancelled', finished_at = %s, error = 'A person cancelled the request.'
             WHERE id = %s AND state = 'queued'
            """,
            (now, row[0]),
        )
        await _audit(conn, f"user:{user_id}", "jobs.agent_job", int(row[0]), "update", {"state": "cancelled"})
        return await get_request(conn, request_id, user_id=user_id, now=now)
