"""Submissions of the MCP tool send_to_scout (PLAN.md sections 4.4 and 7.3, work package SUB-01).

The app side. submit() runs in the app container with the role scout_app:
1. It checks the input: summary 1 to 4,000 characters, 10 sources or fewer (https only), 12 record links
   or fewer, an optional location and an optional kind hint.
2. The server sets the person and the client from the token. The caller cannot set them.
3. Duplicate check: the same person sent the same text in the last 7 days. Scout returns the earlier
   submission and stores nothing new.
4. Limits for each person: 20 submissions each day (America/Denver day) and 10 in each hour.
5. It writes one ops.mcp_call row, one core.submission row (state queued), one raw.record row with the tool
   arguments, and one queue job "scout:submissions.parse". All in one transaction.
6. It never applies data. The worker parses the submission (scout.jobs.submission_parse).

The submission text is untrusted data. No function of this module interprets it.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from scout.mail.ai_policy import MAIL_READ_SQL

MAX_TEXT = 4000
MAX_SOURCES = 10
MAX_ABOUT = 12
MAX_TITLE = 200
DAILY_LIMIT = 20
HOURLY_LIMIT = 10
DUPLICATE_DAYS = 7
MAX_RADIUS_M = 50_000
DEFAULT_RADIUS_M = 2_000
CLIENTS = frozenset({"claude", "gemini", "mcp_other"})
KIND_HINTS = frozenset({"periodic", "data_change"})
ABOUT_TYPES = frozenset({"listing", "place", "event", "area", "note"})
PARSE_TASK = "scout:submissions.parse"
PARSE_QUEUE = "default"
# Advisory lock namespace of the per-person limit check. The text "SUBM" in ASCII.
LIMIT_LOCK_NS = 0x5355424D
RESULT_TEXT = "Scout reviews this submission. Do not tell the user that data changed."

# Deep link paths of PLAN.md section 7.5.
_URL_TYPES = {"l": "listing", "p": "place", "e": "event", "n": "note"}
_URL_RE = re.compile(r"^https://[^/]+/(?P<kind>[lpena])/(?P<ref>[A-Za-z0-9_-]{1,80})/?$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")
_SOURCE_ID_SLUG = {"claude": "ai-claude", "gemini": "ai-gemini", "mcp_other": "ai-mcp-other"}


class SubmissionInputError(ValueError):
    """The input of send_to_scout is not valid. The message is safe to show to the caller."""


@dataclass
class SubmitResult:
    """Result of submit(). status: queued, duplicate or refused."""

    status: str
    submission_id: int | None = None
    code: str | None = None
    message: str = RESULT_TEXT
    ignored_about: int = 0
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Submitter:
    """The person and the client of the token."""

    user_id: int
    client_kind: str
    oauth_client_id: int | None = None


# ---------------------------------------------------------------- input checks


def clean_text(summary: Any) -> str:
    if not isinstance(summary, str):
        raise SubmissionInputError("The summary must be text.")
    text = summary.strip()
    if not text:
        raise SubmissionInputError("The summary is empty.")
    if len(text) > MAX_TEXT:
        raise SubmissionInputError(f"The summary must have {MAX_TEXT} characters or fewer.")
    return text


def clean_sources(sources: Any) -> list[dict[str, Any]]:
    """Return the sources as [{url, title, accessed}]. Each url must start with https://."""
    if sources is None:
        return []
    if not isinstance(sources, list):
        raise SubmissionInputError("sources must be a list.")
    if len(sources) > MAX_SOURCES:
        raise SubmissionInputError(f"A submission has {MAX_SOURCES} sources or fewer.")
    out: list[dict[str, Any]] = []
    for s in sources:
        if isinstance(s, str):
            s = {"url": s}
        if not isinstance(s, dict):
            raise SubmissionInputError("Each source must be an object with a url.")
        url = s.get("url")
        if not isinstance(url, str) or not url.startswith("https://") or len(url) > 2000 or " " in url:
            raise SubmissionInputError("Each source needs an https url.")
        title = s.get("title")
        accessed = s.get("accessed") or s.get("access_date") or s.get("accessed_at")
        item: dict[str, Any] = {"url": url}
        if isinstance(title, str) and title.strip():
            item["title"] = title.strip()[:MAX_TITLE]
        if isinstance(accessed, str) and _DATE_RE.match(accessed):
            try:
                date.fromisoformat(accessed[:10])
                item["accessed"] = accessed[:10]
            except ValueError:
                pass
        out.append(item)
    return out


def parse_about(about: Any) -> list[dict[str, Any]]:
    """Return the record links as [{type, id}] or [{type: "area", slug}].

    A link is an object {type, id} or a Scout deep link (/l/<id>, /p/<id>, /e/<id>, /a/<slug>, /n/<id>).
    """
    if about is None:
        return []
    if not isinstance(about, list):
        raise SubmissionInputError("about must be a list.")
    if len(about) > MAX_ABOUT:
        raise SubmissionInputError(f"A submission has {MAX_ABOUT} record links or fewer.")
    out: list[dict[str, Any]] = []
    for a in about:
        if isinstance(a, str):
            m = _URL_RE.match(a.strip())
            if not m:
                raise SubmissionInputError("Each record link must be a Scout link or an object {type, id}.")
            kind, ref = m.group("kind"), m.group("ref")
            if kind == "a":
                out.append({"type": "area", "slug": ref.lower()})
            elif ref.isdigit():
                out.append({"type": _URL_TYPES[kind], "id": int(ref)})
            else:
                raise SubmissionInputError("The id of a record link must be a number.")
            continue
        if not isinstance(a, dict):
            raise SubmissionInputError("Each record link must be a Scout link or an object {type, id}.")
        typ = a.get("type")
        rid = a.get("id")
        if typ not in ABOUT_TYPES:
            raise SubmissionInputError(f"The record type must be one of: {', '.join(sorted(ABOUT_TYPES))}.")
        if isinstance(rid, bool) or not isinstance(rid, int) or rid <= 0:
            if typ == "area" and isinstance(a.get("slug"), str):
                out.append({"type": "area", "slug": a["slug"].strip().lower()[:80]})
                continue
            raise SubmissionInputError("Each record link needs a positive integer id.")
        out.append({"type": typ, "id": rid})
    return out


def clean_location(location: Any) -> dict[str, Any] | None:
    """Return {lat, lon, radius_m} or {area}. None when the caller gives no location."""
    if location is None:
        return None
    if not isinstance(location, dict):
        raise SubmissionInputError("location must be an object.")
    area = location.get("area")
    if isinstance(area, str) and area.strip():
        return {"area": area.strip()[:120]}
    lat, lon = location.get("lat"), location.get("lon")
    if (
        isinstance(lat, bool)
        or isinstance(lon, bool)
        or not isinstance(lat, int | float)
        or not isinstance(lon, int | float)
    ):
        raise SubmissionInputError("location needs lat and lon, or an area name.")
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise SubmissionInputError("location has a latitude from -90 to 90 and a longitude from -180 to 180.")
    radius = location.get("radius_m", DEFAULT_RADIUS_M)
    if isinstance(radius, bool) or not isinstance(radius, int | float) or not 0 < radius <= MAX_RADIUS_M:
        raise SubmissionInputError(f"radius_m must be from 1 to {MAX_RADIUS_M}.")
    return {"lat": float(lat), "lon": float(lon), "radius_m": int(radius)}


def clean_kind_hint(kind_hint: Any) -> str | None:
    if kind_hint in (None, ""):
        return None
    if kind_hint not in KIND_HINTS:
        raise SubmissionInputError("kind_hint must be periodic or data_change.")
    return str(kind_hint)


def normalized_text(text: str) -> str:
    """Return the text for the duplicate check: lower case with single spaces."""
    return " ".join(text.lower().split())


# ---------------------------------------------------------------- database


async def _resolve_about(
    conn: AsyncConnection, about: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], int]:
    """Keep the links whose record exists. Return the links as [{type, id}] and the count of dropped links."""
    out: list[dict[str, Any]] = []
    dropped = 0
    tables = {
        "listing": "core.listing",
        "place": "core.place",
        "event": "core.event",
        "area": "core.area",
        "note": "core.scouting_note",
    }
    for link in about:
        if link["type"] == "area" and "slug" in link:
            cur = await conn.execute("SELECT id FROM core.area WHERE slug = %s", (link["slug"],))
        else:
            # The table name comes from the constant map above, never from the input.
            cur = await conn.execute(
                f"SELECT id FROM {tables[link['type']]} WHERE id = %s",  # noqa: S608
                (link["id"],),
            )
        row = await cur.fetchone()
        if row is None:
            dropped += 1
            continue
        item = {"type": link["type"], "id": int(row[0])}
        if item not in out:
            out.append(item)
    return out, dropped


async def _mcp_call(
    conn: AsyncConnection, who: Submitter, status: str, error_code: str | None, result_bytes: int = 0
) -> int:
    cur = await conn.execute(
        """
        INSERT INTO ops.mcp_call (user_id, oauth_client_id, client_kind, endpoint, tool, status, error_code,
                                  result_bytes, result_rows)
        VALUES (%s, %s, %s, 'mcp', 'send_to_scout', %s, %s, %s, 1)
        RETURNING id
        """,
        (who.user_id, who.oauth_client_id, who.client_kind, status, error_code, result_bytes),
    )
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def counts(conn: AsyncConnection, user_id: int) -> tuple[int, int]:
    """Return the submissions of the person today (America/Denver) and in the last hour."""
    cur = await conn.execute(
        """
        SELECT count(*) FILTER (WHERE created_at >= date_trunc('day', now() AT TIME ZONE 'America/Denver')
                                                     AT TIME ZONE 'America/Denver'),
               count(*) FILTER (WHERE created_at >= now() - interval '1 hour')
          FROM core.submission
         WHERE author_user_id = %s AND created_at >= now() - interval '2 days'
        """,
        (user_id,),
    )
    row = await cur.fetchone()
    assert row is not None
    return int(row[0]), int(row[1])


def defer_sql() -> str:
    """SQL that adds one parse job. scout_app may call this Procrastinate function (0011 grants)."""
    return (
        "SELECT jobs.procrastinate_defer_jobs_v1(ARRAY[ROW(%s, %s, 0, %s, %s, %s::jsonb, NULL)"
        "::jobs.procrastinate_job_to_defer_v1])"
    )


async def defer_parse(conn: AsyncConnection, submission_id: int) -> int:
    """Queue the parse job of one submission. Return the job id."""
    key = f"submission:{submission_id}"
    cur = await conn.execute(
        defer_sql(), (PARSE_QUEUE, PARSE_TASK, key, key, json.dumps({"submission_id": submission_id}))
    )
    row = await cur.fetchone()
    assert row is not None and row[0]
    return int(row[0][0])


async def submit(
    conn: AsyncConnection,
    who: Submitter,
    *,
    summary: Any,
    sources: Any = None,
    about: Any = None,
    location: Any = None,
    kind_hint: Any = None,
) -> SubmitResult:
    """Store one submission and queue its parse. Never apply data. See the module text for the rules.

    The function runs in one transaction (a savepoint when the caller has a transaction).
    A refusal also commits its ops.mcp_call row.
    """
    async with conn.transaction():
        if who.client_kind not in CLIENTS:
            await _mcp_call(conn, who, "forbidden", "client_kind")
            return SubmitResult("refused", code="client_kind", message="This client cannot send to Scout.")
        try:
            text = clean_text(summary)
            srcs = clean_sources(sources)
            links = parse_about(about)
            loc = clean_location(location)
            hint = clean_kind_hint(kind_hint)
        except SubmissionInputError as exc:
            await _mcp_call(conn, who, "error", "invalid_input")
            return SubmitResult("refused", code="invalid_input", message=str(exc))

        # One lock for each person makes the limit check safe for two calls at the same time.
        await conn.execute("SELECT pg_advisory_xact_lock(%s, %s)", (LIMIT_LOCK_NS, who.user_id))
        cur = await conn.execute(
            """
            SELECT id, state FROM core.submission
             WHERE author_user_id = %s AND md5(untrusted_text) = md5(%s)
               AND created_at >= now() - make_interval(days => %s)
             ORDER BY id DESC LIMIT 1
            """,
            (who.user_id, text, DUPLICATE_DAYS),
        )
        dup = await cur.fetchone()
        if dup is None:
            # A second check with the normalized text (case and spaces).
            cur = await conn.execute(
                """
                SELECT id, state FROM core.submission
                 WHERE author_user_id = %s AND created_at >= now() - make_interval(days => %s)
                   AND lower(regexp_replace(btrim(untrusted_text), '\\s+', ' ', 'g')) = %s
                 ORDER BY id DESC LIMIT 1
                """,
                (who.user_id, DUPLICATE_DAYS, normalized_text(text)),
            )
            dup = await cur.fetchone()
        if dup is not None:
            await _mcp_call(conn, who, "refused", "duplicate")
            return SubmitResult(
                "duplicate",
                submission_id=int(dup[0]),
                code="duplicate",
                message="Scout has this summary already. Scout stored nothing new.",
                extra={"state": dup[1]},
            )
        today, hour = await counts(conn, who.user_id)
        if today >= DAILY_LIMIT:
            await _mcp_call(conn, who, "rate_limited", "daily_limit")
            return SubmitResult(
                "refused",
                code="daily_limit",
                message=f"The limit is {DAILY_LIMIT} submissions each day. Send it again tomorrow.",
            )
        if hour >= HOURLY_LIMIT:
            await _mcp_call(conn, who, "rate_limited", "hourly_limit")
            return SubmitResult(
                "refused",
                code="hourly_limit",
                message=f"The limit is {HOURLY_LIMIT} submissions each hour. Send it again later.",
            )

        resolved, dropped = await _resolve_about(conn, links)
        call_id = await _mcp_call(conn, who, "ok", None)
        cur = await conn.execute(
            f"""
            INSERT INTO core.submission (author_user_id, client, mcp_call_id, untrusted_text, sources, about,
                                         location, kind_hint, source_tags)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s,
                    CASE WHEN {MAIL_READ_SQL} THEN ARRAY['mail'] ELSE '{{}}'::text[] END)
            RETURNING id
            """,  # noqa: S608 - MAIL_READ_SQL is a constant. Values are bound.
            (
                who.user_id,
                who.client_kind,
                call_id,
                text,
                Jsonb(srcs),
                Jsonb(resolved),
                Jsonb(loc) if loc is not None else None,
                hint,
                who.user_id,
                who.oauth_client_id,
            ),
        )
        row = await cur.fetchone()
        assert row is not None
        submission_id = int(row[0])
        payload = {
            "tool": "send_to_scout",
            "summary": text,
            "sources": srcs,
            "about": about if isinstance(about, list) else [],
            "location": loc,
            "kind_hint": hint,
        }
        body = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
        await conn.execute(
            """
            INSERT INTO raw.record (source_id, external_id, content_hash, payload, mcp_call_id, entity_type,
                                    entity_id)
            SELECT s.id, %s, %s, %s, %s, 'submission', %s FROM core.source s WHERE s.slug = %s
            """,
            (
                f"submission:{submission_id}",
                hashlib.sha256(body.encode("utf-8")).digest(),
                Jsonb(payload),
                call_id,
                submission_id,
                _SOURCE_ID_SLUG[who.client_kind],
            ),
        )
        await defer_parse(conn, submission_id)
    return SubmitResult("queued", submission_id=submission_id, ignored_about=dropped)


# ---------------------------------------------------------------- state


async def refresh_state(conn: AsyncConnection, submission_id: int) -> str:
    """Set the state of a parsed submission from the results of its items. Return the state.

    - an open review item and an applied item: partly_applied
    - an open review item and no applied item: in_review
    - no open review item and an applied or accepted item: applied
    - else: rejected
    """
    cur = await conn.execute(
        """
        SELECT count(*) FILTER (WHERE i.result IN ('applied', 'accepted')),
               count(*) FILTER (WHERE i.result = 'review' AND r.state = 'open')
          FROM core.submission_item i
          LEFT JOIN ops.review_item r ON r.id = i.review_item_id
         WHERE i.submission_id = %s
        """,
        (submission_id,),
    )
    row = await cur.fetchone()
    applied, open_review = (int(row[0]), int(row[1])) if row else (0, 0)
    cur = await conn.execute(
        "SELECT state, EXISTS (SELECT 1 FROM core.scouting_note n WHERE n.submission_id = s.id)"
        " FROM core.submission s WHERE s.id = %s FOR UPDATE",
        (submission_id,),
    )
    srow = await cur.fetchone()
    if srow is None:
        return "failed"
    if srow[0] == "failed":
        return "failed"
    has_note = bool(srow[1])
    if open_review:
        state = "partly_applied" if (applied or has_note) else "in_review"
    elif applied or has_note:
        state = "applied"
    else:
        state = "rejected"
    await conn.execute("UPDATE core.submission SET state = %s WHERE id = %s", (state, submission_id))
    return state


async def list_for_person(conn: AsyncConnection, user_id: int, *, limit: int = 20) -> list[dict[str, Any]]:
    """Return the newest submissions of one person with state and item results (get_submission_status)."""
    limit = max(1, min(int(limit), 50))
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT s.id, s.client, s.state, s.outcome_code, s.kind_hint, s.created_at, s.processed_at,
                   coalesce(jsonb_agg(jsonb_build_object('seq', i.seq, 'action', i.action,
                                                         'decision', i.decision, 'result', i.result)
                                      ORDER BY i.seq) FILTER (WHERE i.seq IS NOT NULL), '[]') AS items
              FROM core.submission s
              LEFT JOIN core.submission_item i ON i.submission_id = s.id
             WHERE s.author_user_id = %s
             GROUP BY s.id
             ORDER BY s.id DESC
             LIMIT %s
            """,
            (user_id, limit),
        )
        return await cur.fetchall()
