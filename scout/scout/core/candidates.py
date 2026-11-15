"""Candidate inbox, decisions, research view and agent status for the web app (work package AG-9).

Sources: PLAN.md section 13.7 (row AG-9), subsystem-ai-agents.md sections 6.5, 7.2, 8 and 10.

Rules:
1. The AI never rejects a listing. A person decides each candidate. No function deletes a candidate.
2. "Favorite" and "Not for us" on a card write two things in one transaction: the state of the candidate
   row (with decided_by and decided_at) and the mark of the person (core.note, through core/marks.py).
   A new favorite mark runs the favorite hook of AG-12, which queues the research job.
3. "New" on a decided candidate clears decided_by and decided_at. It also clears the mark of the person
   that agrees with the old state. Then the agent tools can update the flags again.
4. A weak match has no candidate row. A decision on a weak match creates the row with that state.
5. "Wrong" writes one core.finding_feedback row of the person. "Wrong" off deletes that row.
6. An evidence photo is found by photo_key, not by position. A gone or unknown photo gives "removed".
7. A report source is a link only when the stored flag unverified_source is false, the URL passes the
   source rules and the host is on the research allowlist of today. Each other source is plain text.
   A URL on a listing portal is not returned.
8. No function returns a source photo URL. The caller gives a signer for the cover photo.
"""

from __future__ import annotations

import base64
import json
import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import date, datetime
from typing import Any
from urllib.parse import urlsplit

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from scout.core import agent_rules as rules
from scout.core import criteria, favorites
from scout.core import marks as marks_core
from scout.ingest.photo_keys import photo_set_hash, photo_set_member
from scout.jobs import agents_fire

log = logging.getLogger(__name__)

LISTS = ("new", "weak", "favorite", "not_for_us")
NEW_FILTERS = ("all", "verified", "screen_only", "not_shown")
STATES = ("new", "favorite", "not_for_us")
WEAK_RESULTS = ("weak", "low_score")
CARD_LABEL = "AI finding. Check the photo."
REPORT_LABEL = rules.REPORT_LABEL
DEFAULT_ROWS = 30
MAX_ROWS = 50
MAX_REPORT_VERSIONS = 10
DOMAINS_KEY = "agents.research_domains"
SESSION_HOST = "claude.ai"

# The five status texts of section 8.3.
RESEARCH_TEXT = {
    "queued": "Research queued",
    "running": "Research running",
    "ready": "Research ready",
    "weekly_limit": "Research waits for the weekly limit",
    "failed": "Research failed",
}

# Report sections of section 7.2 in the fixed order. The header (section 1) comes from the report row.
SECTION_TITLES: tuple[tuple[str, str], ...] = (
    ("summary", "Summary"),
    ("photos", "What the photos show"),
    ("listing_text", "What the listing text says and does not say"),
    ("street", "Street and surroundings"),
    ("news", "News and planned changes"),
    ("hoa", "HOA"),
    ("schools", "Schools: changes only"),
    ("noise", "Noise and nuisance"),
    ("questions", "Questions for the agent, the showing and the inspection"),
    ("gaps", "What the agent could not check"),
    ("sources", "Sources"),
)

# Panel of each context key group (the first part of a refs key).
PANEL_LABELS = {
    "flood": "Flood",
    "wildfire": "Wildfire",
    "quake": "Earthquake",
    "transit": "Transit",
    "schools": "Schools",
    "places": "Places",
    "parcel": "Parcel",
    "tax": "Taxes",
    "insurance": "Insurance",
    "activity": "Nearby activity",
    "permits": "Permits",
}


class CandidateError(Exception):
    """Base class of the candidate errors. The message is safe to show to the person."""


class CandidateNotFound(CandidateError):
    """The listing, the candidate, the report or the finding does not exist."""


class CandidateRefused(CandidateError):
    """The request breaks a candidate rule."""


# Pure rules ---------------------------------------------------------------------------------------


def research_status(
    job: Mapping[str, Any] | None, *, has_report: bool, now: datetime
) -> dict[str, Any] | None:
    """Return the status line of the research of one listing, or None when there is nothing to show.

    job is the newest favorite_research job of the listing (id, state, not_before).
    The weekly limit gate of AG-6 moves a job to the next Monday 00:00 local time. Only that exact start
    time gives the weekly limit text.
    """

    def out(code: str, job_id: int | None, not_before: datetime | None = None) -> dict[str, Any]:
        return {
            "code": code,
            "text": RESEARCH_TEXT[code],
            "job_id": job_id,
            "not_before": not_before.isoformat() if not_before else None,
            "report_ready": has_report,
        }

    if job is None:
        return out("ready", None) if has_report else None
    job_id = int(job["id"])
    state = job["state"]
    if state == "queued":
        not_before = job.get("not_before")
        if isinstance(not_before, datetime) and not_before == agents_fire.next_monday(now):
            return out("weekly_limit", job_id, not_before)
        return out("queued", job_id, not_before if isinstance(not_before, datetime) else None)
    if state in ("fired", "claimed"):
        return out("running", job_id)
    if state == "done":
        return out("ready", job_id)
    if state == "failed":
        return out("failed", job_id)
    return out("ready", None) if has_report else None


PhotoMap = Mapping[str, tuple[int, bool]]


def _box(value: Any) -> dict[str, float] | None:
    if not isinstance(value, Mapping):
        return None
    try:
        box = rules.Box.model_validate(dict(value))
    except ValueError:
        return None
    return {"x": box.x, "y": box.y, "w": box.w, "h": box.h}


def evidence_view(evidence: Any, photos: PhotoMap) -> list[dict[str, Any]]:
    """Return the evidence photos of one finding for the gallery.

    photos maps each photo_key of the listing to (position now, gone). The position comes from the key,
    so a reorder does not break the link. A gone or unknown photo gets the status "removed".
    """
    out: list[dict[str, Any]] = []
    if not isinstance(evidence, list):
        return out
    for item in evidence:
        if not isinstance(item, Mapping) or not isinstance(item.get("photo_key"), str):
            continue
        key = item["photo_key"]
        found = photos.get(key)
        ok = found is not None and not found[1]
        region = item.get("region")
        seq_then = item.get("seq")
        out.append(
            {
                "photo_key": key,
                "status": "ok" if ok else "removed",
                "seq": int(found[0]) if ok and found is not None else None,
                "seq_at_review": seq_then
                if isinstance(seq_then, int) and not isinstance(seq_then, bool)
                else None,
                "region": region[:60] if isinstance(region, str) else None,
                "box": _box(region),
            }
        )
    return out


def all_removed(evidence: Sequence[Mapping[str, Any]]) -> bool:
    """Return True when a finding has evidence photos and each one is removed."""
    return bool(evidence) and all(e["status"] == "removed" for e in evidence)


def source_view(item: Mapping[str, Any], domains: Iterable[str]) -> dict[str, Any] | None:
    """Return the source of a web item, or None when the item has no source that the UI can show.

    link is True only for a verified source on the allowlist of today (rule 7).
    """
    if item.get("type") != "web":
        return None
    url = item.get("url")
    if not isinstance(url, str) or not url:
        return None
    try:
        host = rules.source_host(url)
    except ValueError:
        # A portal URL or a URL with a bad form. The UI shows the item text with no source.
        return None
    verified = item.get("unverified_source") is False
    link = verified and rules.domain_allowed(host, domains)
    accessed = item.get("accessed")
    return {
        "url": url,
        "host": host,
        "accessed": accessed if isinstance(accessed, str) else None,
        "link": link,
        "unverified": not link,
    }


def ref_view(key: str) -> dict[str, str]:
    """Return the panel of one refs key. The UI shows a link to the panel, not the value."""
    panel = key.split(".", 1)[0]
    label = PANEL_LABELS.get(panel) or panel.replace("_", " ").capitalize()
    return {"key": key, "panel": panel, "label": label}


def report_sections(
    items: Any,
    *,
    feedback: Mapping[str, str],
    wrong_counts: Mapping[str, int],
    photos: PhotoMap,
    domains: Iterable[str],
) -> list[dict[str, Any]]:
    """Return the report sections in the fixed order. An empty section stays in the list."""
    domains = tuple(domains)
    grouped: dict[str, list[dict[str, Any]]] = {name: [] for name, _ in SECTION_TITLES}
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, Mapping) or item.get("section") not in grouped:
            continue
        key = str(item.get("key"))
        keys = [k for k in item.get("photo_keys") or [] if isinstance(k, str)]
        grouped[str(item["section"])].append(
            {
                "key": key,
                "type": item.get("type"),
                "text": item.get("text"),
                "photos": [
                    {
                        "photo_key": k,
                        "status": "ok" if k in photos and not photos[k][1] else "removed",
                        "seq": int(photos[k][0]) if k in photos and not photos[k][1] else None,
                    }
                    for k in keys
                ],
                "refs": [ref_view(r) for r in item.get("refs") or [] if isinstance(r, str)],
                "source": source_view(item, domains),
                "my_feedback": feedback.get(key),
                "wrong_count": int(wrong_counts.get(key, 0)),
            }
        )
    return [{"section": name, "title": title, "items": grouped[name]} for name, title in SECTION_TITLES]


def score_from(crit: Sequence[rules.RuleCriterion], verdicts: Mapping[int, rules.Verdict]) -> int:
    """Return the stored score of section 6.5 for the criteria that have a verdict."""
    known = [c for c in crit if c.id in verdicts]
    half = rules.score_half_points(known, verdicts)
    return (half + 1) // 2


def wrong_share(findings: int, wrong: int) -> float | None:
    """Return the share of findings that a person marked wrong. None when there is no finding."""
    if findings <= 0:
        return None
    return round(min(wrong, findings) / findings, 4)


def session_link(url: Any) -> bool:
    """Return True when the session URL is an https URL on claude.ai. Each other URL shows as text."""
    if not isinstance(url, str) or not url or any(ch.isspace() for ch in url):
        return False
    try:
        parts = urlsplit(url)
        _ = parts.port
    except ValueError:
        return False
    return parts.scheme == "https" and parts.netloc == SESSION_HOST


# Helpers ------------------------------------------------------------------------------------------


def _iso(value: Any) -> str | None:
    return value.isoformat() if isinstance(value, (datetime, date)) else None


def _check_id(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise CandidateRefused(f"The {name} must be a positive integer.")
    return value


async def _rows(conn: AsyncConnection, query: str, params: Any = None) -> list[dict[str, Any]]:
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(query, params)  # type: ignore[arg-type]
        return list(await cur.fetchall())


def _encode_cursor(data: Mapping[str, Any]) -> str:
    raw = json.dumps(data, separators=(",", ":"), default=str).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(cursor: str | None, kind: str) -> dict[str, Any] | None:
    if not cursor:
        return None
    try:
        data = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
    except (ValueError, TypeError):
        raise CandidateRefused("The cursor is not valid. Load the list again.") from None
    if not isinstance(data, dict) or data.get("k") != kind:
        raise CandidateRefused("The cursor is for another list. Load the list again.")
    return data


async def photo_map(
    conn: AsyncConnection, listing_ids: Sequence[int]
) -> dict[int, dict[str, tuple[int, bool]]]:
    """Return {listing id: {photo_key: (position now, gone)}} for the listings."""
    out: dict[int, dict[str, tuple[int, bool]]] = {}
    if not listing_ids:
        return out
    cur = await conn.execute(
        """
        SELECT listing_id, photo_key, seq, gone_at IS NOT NULL
          FROM core.listing_photo
         WHERE listing_id = ANY(%s) AND photo_key IS NOT NULL
         ORDER BY listing_id, (gone_at IS NULL), seq DESC
        """,
        (list(listing_ids),),
    )
    # A live row comes last for a key, so it replaces a gone row with the same key.
    for lid, key, seq, gone in await cur.fetchall():
        out.setdefault(int(lid), {})[str(key)] = (int(seq), bool(gone))
    return out


async def photo_keys(conn: AsyncConnection, listing_id: int) -> dict[str, Any] | None:
    """Return the photo keys of one visible listing with the position now. None when no listing."""
    cur = await conn.execute("SELECT 1 FROM core.listing WHERE id = %s AND hidden_at IS NULL", (listing_id,))
    if await cur.fetchone() is None:
        return None
    found = (await photo_map(conn, [listing_id])).get(listing_id, {})
    return {
        "listing_id": listing_id,
        "keys": {
            k: {"seq": None if gone else seq, "status": "removed" if gone else "ok"}
            for k, (seq, gone) in found.items()
        },
    }


async def _research_jobs(
    conn: AsyncConnection, listing_ids: Sequence[int], now: datetime
) -> dict[int, dict[str, Any]]:
    """Return the research status of each listing that has a job or a report."""
    if not listing_ids:
        return {}
    ids = list(listing_ids)
    jobs = await _rows(
        conn,
        """
        SELECT DISTINCT ON (listing_id) listing_id, id, state, not_before, origin
          FROM jobs.agent_job
         WHERE kind = 'favorite_research' AND listing_id = ANY(%s)
         ORDER BY listing_id, created_at DESC, id DESC
        """,
        (ids,),
    )
    cur = await conn.execute(
        "SELECT DISTINCT listing_id FROM core.research_report WHERE listing_id = ANY(%s)", (ids,)
    )
    with_report = {int(r[0]) for r in await cur.fetchall()}
    by_listing = {int(j["listing_id"]): j for j in jobs}
    out: dict[int, dict[str, Any]] = {}
    for lid in ids:
        status = research_status(by_listing.get(lid), has_report=lid in with_report, now=now)
        if status is not None:
            out[lid] = status
    return out


# Marks with the favorite hook ---------------------------------------------------------------------

# A new automatic research job needs a changed photo set or a report older than this (design 3.2).
REPORT_FRESH_DAYS = 30
# Same photo query as the research manifest (scout.mcp.tools.agent_review.listing_photos).
MAX_REPORT_PHOTOS = 200


async def current_photo_set(conn: AsyncConnection, listing_id: int) -> str:
    """Return the photo set hash of the current photos of a listing, as the research manifest does."""
    cur = await conn.execute(
        """
        SELECT photo_key, url_medium FROM core.listing_photo
         WHERE listing_id = %s AND gone_at IS NULL AND hidden_at IS NULL
         ORDER BY seq LIMIT %s
        """,
        (listing_id, MAX_REPORT_PHOTOS),
    )
    members = [m for m in (photo_set_member(k, u) for k, u in await cur.fetchall()) if m]
    return photo_set_hash(members)


async def favorite_needs_no_job(conn: AsyncConnection, listing_id: int, user_id: int) -> str | None:
    """Return the reason why a new UI favorite must queue no research job, or None when it needs a job.

    Design 3.2:
    - A favorite from the second person adds no job.
    - A new automatic job needs a changed photo set or a report older than 30 days.
    "Research again" does not use this function.
    """
    cur = await conn.execute(
        """
        SELECT EXISTS (SELECT 1 FROM core.note
                        WHERE entity_type = 'listing' AND entity_id = %s AND author_user_id <> %s
                          AND is_favorite AND deleted_at IS NULL)
        """,
        (listing_id, user_id),
    )
    row = await cur.fetchone()
    if row and row[0]:
        return "other_favorite"
    cur = await conn.execute(
        """
        SELECT photo_set FROM core.research_report
         WHERE listing_id = %s AND created_at > now() - make_interval(days => %s)
        """,
        (listing_id, REPORT_FRESH_DAYS),
    )
    fresh = {str(r[0]) for r in await cur.fetchall()}
    if fresh and await current_photo_set(conn, listing_id) in fresh:
        return "fresh_report"
    return None


async def set_mark_with_hook(
    conn: AsyncConnection,
    *,
    user_id: int,
    entity_type: str,
    entity_id: int,
    change: marks_core.MarkChange,
    route: str | None = None,
) -> tuple[dict[str, Any], favorites.HookResult]:
    """Change the marks of a person from the Scout UI and run the favorite hook in one transaction.

    Use this function with the role scout_app only. Return the mark row and the hook result.
    """
    async with conn.transaction():
        cur = await conn.execute(
            """
            SELECT is_favorite AND deleted_at IS NULL FROM core.note
             WHERE entity_type = %s AND entity_id = %s AND author_user_id = %s
               FOR UPDATE
            """,
            (entity_type, entity_id, user_id),
        )
        old = await cur.fetchone()
        was_favorite = bool(old and old[0])
        row = await marks_core.set_mark(
            conn,
            user_id=user_id,
            entity_type=entity_type,
            entity_id=entity_id,
            change=change,
            via="ui",
            route=route,
        )
        is_favorite = bool(row["is_favorite"])
        skip = None
        if entity_type == "listing" and is_favorite and not was_favorite:
            skip = await favorite_needs_no_job(conn, entity_id, user_id)
        if skip is not None:
            # No job and no favorite listener: the listeners run only for a listing that gets a job.
            log.info("The favorite of person %s on listing %s queues no job (%s).", user_id, entity_id, skip)
            hook = favorites.NO_ACTION
        else:
            hook = await favorites.after_mark_change(
                conn,
                user_id=user_id,
                entity_type=entity_type,
                entity_id=entity_id,
                via=favorites.VIA_UI,
                was_favorite=was_favorite,
                is_favorite=is_favorite,
            )
    return row, hook


# Inbox --------------------------------------------------------------------------------------------

_LISTING = """
       l.address_line, l.unit, l.city, l.state AS us_state, l.postal_code, l.status AS listing_status,
       l.list_price, l.beds, l.baths, l.sqft, l.list_date, l.in_band,
       ST_Y(l.geom::geometry) AS lat, ST_X(l.geom::geometry) AS lon, a.name AS area_name
"""

# The newest screened item of each listing and search. A weak match is such an item with no candidate.
_WEAK_FROM = """
    FROM (SELECT DISTINCT ON (listing_id, saved_search_id)
                 id, listing_id, saved_search_id, result, reason, state, queued_at
            FROM core.screen_item
           WHERE state IN ('screened', 'verified')
           ORDER BY listing_id, saved_search_id, queued_at DESC, id DESC) s
    JOIN core.listing l ON l.id = s.listing_id AND l.hidden_at IS NULL
    LEFT JOIN core.area a ON a.id = l.city_area_id
   WHERE s.result IN ('weak', 'low_score')
     AND NOT EXISTS (SELECT 1 FROM core.candidate c
                      WHERE c.listing_id = s.listing_id AND c.saved_search_id = s.saved_search_id)
"""

CoverSigner = Callable[[Mapping[str, Any], str], str | None]


async def inbox_counts(conn: AsyncConnection) -> dict[str, int]:
    """Return the row count of each list. "new" is the badge of the Candidates tab."""
    out = dict.fromkeys(LISTS, 0)
    cur = await conn.execute(
        """
        SELECT c.state, count(*) FROM core.candidate c
          JOIN core.listing l ON l.id = c.listing_id AND l.hidden_at IS NULL
         GROUP BY c.state
        """
    )
    for state, n in await cur.fetchall():
        out[str(state)] = int(n)
    cur = await conn.execute("SELECT count(*) " + _WEAK_FROM)  # noqa: S608 - a module constant.
    row = await cur.fetchone()
    out["weak"] = int(row[0]) if row else 0
    return out


async def _chips(
    conn: AsyncConnection, pairs: Sequence[tuple[int, int]], user_id: int, photos: Mapping[int, PhotoMap]
) -> dict[tuple[int, int], list[dict[str, Any]]]:
    """Return the chips of each (listing, search): the newest finding of each live criterion.

    A verify finding comes before a screen finding.
    """
    if not pairs:
        return {}
    rows = await _rows(
        conn,
        """
        SELECT DISTINCT ON (f.listing_id, f.criterion_id)
               f.id, f.listing_id, pc.saved_search_id, f.criterion_id, pc.key, pc.label, pc.importance,
               pc.sort, f.stage, f.model, f.verdict, f.confidence, f.reason, f.evidence, f.source,
               f.created_at,
               (SELECT ff.verdict FROM core.finding_feedback ff
                 WHERE ff.finding_id = f.id AND ff.user_id = %s) AS my_feedback,
               (SELECT count(*) FROM core.finding_feedback ff
                 WHERE ff.finding_id = f.id AND ff.verdict = 'wrong') AS wrong_count
          FROM core.photo_finding f
          JOIN core.photo_criterion pc ON pc.id = f.criterion_id
         WHERE f.listing_id = ANY(%s) AND pc.saved_search_id = ANY(%s)
           AND pc.active AND pc.hidden_at IS NULL
         ORDER BY f.listing_id, f.criterion_id, (f.stage = 'verify') DESC, f.created_at DESC, f.id DESC
        """,
        (user_id, sorted({p[0] for p in pairs}), sorted({p[1] for p in pairs})),
    )
    out: dict[tuple[int, int], list[dict[str, Any]]] = {}
    for r in sorted(rows, key=lambda x: (x["sort"], x["criterion_id"])):
        lid = int(r["listing_id"])
        evidence = evidence_view(r["evidence"], photos.get(lid, {}))
        out.setdefault((lid, int(r["saved_search_id"])), []).append(
            {
                "finding_id": int(r["id"]),
                "criterion_id": int(r["criterion_id"]),
                "key": r["key"],
                "label": r["label"],
                "importance": r["importance"],
                "stage": r["stage"],
                "model": r["model"],
                "verdict": r["verdict"],
                "confidence": r["confidence"],
                "reason": r["reason"],
                "basis": r["source"],
                "created_at": _iso(r["created_at"]),
                "evidence": evidence,
                "photo_removed": all_removed(evidence),
                "my_feedback": r["my_feedback"],
                "wrong_count": int(r["wrong_count"]),
            }
        )
    return out


async def _covers(
    conn: AsyncConnection, rows: Sequence[Mapping[str, Any]], sign: CoverSigner | None
) -> dict[int, dict[str, Any]]:
    """Return the signed cover photo of each listing. The source URL does not leave this function."""
    if sign is None or not rows:
        return {}
    facts = {int(r["listing_id"]): r for r in rows}
    cur = await conn.execute(
        """
        SELECT DISTINCT ON (listing_id) listing_id, seq, url_medium
          FROM core.listing_photo
         WHERE listing_id = ANY(%s) AND gone_at IS NULL
         ORDER BY listing_id, seq
        """,
        (sorted(facts),),
    )
    out: dict[int, dict[str, Any]] = {}
    for lid, seq, medium in await cur.fetchall():
        url = sign(facts[int(lid)], medium)
        if url:
            out[int(lid)] = {"seq": int(seq), "medium": url}
    return out


def _listing_view(r: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": int(r["listing_id"]),
        "address_line": r["address_line"],
        "unit": r["unit"],
        "city": r["city"],
        "state": r["us_state"],
        "postal_code": r["postal_code"],
        "area": r["area_name"],
        "status": r["listing_status"],
        "list_price": r["list_price"],
        "beds": r["beds"],
        "baths": float(r["baths"]) if r["baths"] is not None else None,
        "sqft": r["sqft"],
        "list_date": _iso(r["list_date"]),
        "lat": r["lat"],
        "lon": r["lon"],
    }


async def list_inbox(
    conn: AsyncConnection,
    *,
    user_id: int,
    which: str = "new",
    flt: str = "all",
    search_id: int | None = None,
    cursor: str | None = None,
    limit: int = DEFAULT_ROWS,
    sign_cover: CoverSigner | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Return one list of the candidate inbox with the chips, the marks and the research status.

    which is new, weak, favorite or not_for_us. flt applies to the list "new" only.
    Sort of the candidate lists: score, then list date. Sort of the weak matches: screen time.
    """
    if which not in LISTS:
        raise CandidateRefused("The list must be new, weak, favorite or not_for_us.")
    if flt not in NEW_FILTERS:
        raise CandidateRefused("The filter must be all, verified, screen_only or not_shown.")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_ROWS:
        raise CandidateRefused(f"The limit must be 1 to {MAX_ROWS}.")
    if search_id is not None:
        _check_id(search_id, "search id")
    now = now or agents_fire.utcnow()
    params: dict[str, Any] = {"search": search_id, "limit": limit + 1}
    if which == "weak":
        cur = _decode_cursor(cursor, "w")
        params.update(ct=cur["t"] if cur else None, ci=cur["i"] if cur else None)
        rows = await _rows(
            conn,
            f"""
            SELECT s.id AS screen_item_id, s.listing_id, s.saved_search_id, s.result, s.reason,
                   s.state AS screen_state, s.queued_at, {_LISTING}
            {_WEAK_FROM}
               AND (%(search)s::bigint IS NULL OR s.saved_search_id = %(search)s::bigint)
               AND (%(ct)s::timestamptz IS NULL
                    OR (s.queued_at, s.id) < (%(ct)s::timestamptz, %(ci)s::bigint))
             ORDER BY s.queued_at DESC, s.id DESC
             LIMIT %(limit)s
            """,  # noqa: S608 - the inserted SQL parts are module constants. Values are bound.
            params,
        )
    else:
        cur = _decode_cursor(cursor, "c")
        params.update(
            state=which,
            flt=flt if which == "new" else "all",
            cs=cur["s"] if cur else None,
            cd=cur["d"] if cur else None,
            ci=cur["i"] if cur else None,
        )
        rows = await _rows(
            conn,
            f"""
            SELECT c.id AS candidate_id, c.listing_id, c.saved_search_id, c.state AS candidate_state,
                   c.verified, c.not_shown, c.score, c.first_reviewed_at, c.last_reviewed_at,
                   c.decided_at, du.display_name AS decided_by_name,
                   coalesce(l.list_date, DATE '0001-01-01') AS sort_date,
                   (SELECT s.reason FROM core.screen_item s
                     WHERE s.listing_id = c.listing_id AND s.saved_search_id = c.saved_search_id
                     ORDER BY s.queued_at DESC, s.id DESC LIMIT 1) AS reason,
                   {_LISTING}
              FROM core.candidate c
              JOIN core.listing l ON l.id = c.listing_id AND l.hidden_at IS NULL
              LEFT JOIN core.area a ON a.id = l.city_area_id
              LEFT JOIN auth.app_user du ON c.decided_by = 'user:' || du.id
             WHERE c.state = %(state)s::text
               AND (%(flt)s::text = 'all'
                    OR (%(flt)s::text = 'verified' AND c.verified)
                    OR (%(flt)s::text = 'screen_only' AND NOT c.verified)
                    OR (%(flt)s::text = 'not_shown' AND c.not_shown))
               AND (%(search)s::bigint IS NULL OR c.saved_search_id = %(search)s::bigint)
               AND (%(cs)s::int IS NULL
                    OR (c.score, coalesce(l.list_date, DATE '0001-01-01'), c.id)
                       < (%(cs)s::int, %(cd)s::date, %(ci)s::bigint))
             ORDER BY c.score DESC, coalesce(l.list_date, DATE '0001-01-01') DESC, c.id DESC
             LIMIT %(limit)s
            """,  # noqa: S608 - the inserted SQL parts are module constants. Values are bound.
            params,
        )
    more = len(rows) > limit
    rows = rows[:limit]
    listing_ids = sorted({int(r["listing_id"]) for r in rows})
    pairs = [(int(r["listing_id"]), int(r["saved_search_id"])) for r in rows]
    photos = await photo_map(conn, listing_ids)
    chips = await _chips(conn, pairs, user_id, photos)
    covers = await _covers(conn, rows, sign_cover)
    names = await criteria.search_names(conn, sorted({p[1] for p in pairs}))
    research = await _research_jobs(conn, listing_ids, now)
    marks: dict[int, list[dict[str, Any]]] = {}
    if listing_ids:
        for m in await marks_core.list_marks(conn, entity_type="listing", entity_ids=listing_ids):
            marks.setdefault(int(m["entity_id"]), []).append(
                {
                    "user_id": m["user_id"],
                    "user_name": m["user_name"],
                    "is_favorite": m["is_favorite"],
                    "dismissed": m["dismissed"],
                }
            )

    def record(r: Mapping[str, Any]) -> dict[str, Any]:
        lid, sid = int(r["listing_id"]), int(r["saved_search_id"])
        weak = which == "weak"
        return {
            "listing": _listing_view(r),
            "saved_search_id": sid,
            "saved_search_name": names.get(sid),
            "candidate_id": None if weak else int(r["candidate_id"]),
            "screen_item_id": int(r["screen_item_id"]) if weak else None,
            "state": None if weak else r["candidate_state"],
            "result": r["result"] if weak else None,
            "verified": (r["screen_state"] == "verified") if weak else bool(r["verified"]),
            "not_shown": False if weak else bool(r["not_shown"]),
            "score": None if weak else int(r["score"]),
            "reason": r["reason"],
            "reviewed_at": _iso(r["queued_at"] if weak else r["last_reviewed_at"]),
            "decided_by": None if weak else r["decided_by_name"],
            "decided_at": None if weak else _iso(r["decided_at"]),
            "cover": covers.get(lid),
            "chips": chips.get((lid, sid), []),
            "marks": marks.get(lid, []),
            "research": research.get(lid),
            "label": CARD_LABEL,
        }

    next_cursor = None
    if more and rows:
        last = rows[-1]
        if which == "weak":
            next_cursor = _encode_cursor(
                {"k": "w", "t": last["queued_at"].isoformat(), "i": int(last["screen_item_id"])}
            )
        else:
            next_cursor = _encode_cursor(
                {
                    "k": "c",
                    "s": int(last["score"]),
                    "d": last["sort_date"].isoformat(),
                    "i": int(last["candidate_id"]),
                }
            )
    return {
        "list": which,
        "filter": flt if which == "new" else None,
        "items": [record(r) for r in rows],
        "next_cursor": next_cursor,
        "counts": await inbox_counts(conn),
        "label": CARD_LABEL,
    }


# Decisions ----------------------------------------------------------------------------------------


async def _audit(
    conn: AsyncConnection, actor: str, route: str | None, row_id: int, action: str, field: str | None,
    old: Any, new: Any,
) -> None:  # fmt: skip
    await conn.execute(
        """
        INSERT INTO ops.audit_log (actor, channel, route, table_name, row_id, action, field,
                                   old_value, new_value)
        VALUES (%s, 'ui', %s, 'core.candidate', %s, %s, %s, %s, %s)
        """,
        (
            actor,
            route,
            str(row_id),
            action,
            field,
            None if field is None else Jsonb(old),
            None if field is None else Jsonb(new),
        ),
    )


async def _weak_item(conn: AsyncConnection, listing_id: int, search_id: int) -> dict[str, Any] | None:
    rows = await _rows(
        conn,
        """
        SELECT id, result, state, queued_at FROM core.screen_item
         WHERE listing_id = %s AND saved_search_id = %s AND state IN ('screened', 'verified')
         ORDER BY queued_at DESC, id DESC LIMIT 1
        """,
        (listing_id, search_id),
    )
    return rows[0] if rows and rows[0]["result"] in WEAK_RESULTS else None


async def _weak_score(conn: AsyncConnection, listing_id: int, search_id: int) -> tuple[int, datetime | None]:
    """Return the score of section 6.5 from the newest findings, and the time of the newest finding."""
    rows = await _rows(
        conn,
        """
        SELECT DISTINCT ON (f.criterion_id) f.criterion_id, pc.importance, pc.weight, f.verdict,
               f.confidence, f.created_at
          FROM core.photo_finding f
          JOIN core.photo_criterion pc ON pc.id = f.criterion_id
         WHERE f.listing_id = %s AND pc.saved_search_id = %s AND pc.active AND pc.hidden_at IS NULL
         ORDER BY f.criterion_id, (f.stage = 'verify') DESC, f.created_at DESC, f.id DESC
        """,
        (listing_id, search_id),
    )
    crit = [rules.RuleCriterion(int(r["criterion_id"]), r["importance"], int(r["weight"])) for r in rows]
    verdicts = {
        int(r["criterion_id"]): rules.Verdict(int(r["criterion_id"]), r["verdict"], r["confidence"])
        for r in rows
    }
    newest = max((r["created_at"] for r in rows), default=None)
    return score_from(crit, verdicts), newest


async def set_candidate_state(
    conn: AsyncConnection,
    *,
    user_id: int,
    listing_id: int,
    saved_search_id: int,
    state: str,
    route: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Write the decision of a person on one candidate or one weak match (rules 2 to 4).

    Use this function with the role scout_app only. The function runs in one transaction.
    """
    _check_id(user_id, "user id")
    _check_id(listing_id, "listing id")
    _check_id(saved_search_id, "search id")
    if state not in STATES:
        raise CandidateRefused("The state must be new, favorite or not_for_us.")
    now = now or agents_fire.utcnow()
    actor = f"user:{user_id}"
    hook = favorites.NO_ACTION
    created = False
    async with conn.transaction():
        cur = await conn.execute(
            "SELECT 1 FROM core.listing WHERE id = %s AND hidden_at IS NULL", (listing_id,)
        )
        if await cur.fetchone() is None:
            raise CandidateNotFound(f"The listing {listing_id} does not exist or is hidden.")
        found = await _rows(
            conn,
            "SELECT id, state FROM core.candidate WHERE listing_id = %s AND saved_search_id = %s FOR UPDATE",
            (listing_id, saved_search_id),
        )
        if found:
            cid, old_state = int(found[0]["id"]), str(found[0]["state"])
        else:
            item = await _weak_item(conn, listing_id, saved_search_id)
            if item is None:
                raise CandidateNotFound("This listing is not a candidate and not a weak match of the search.")
            if state == "new":
                raise CandidateRefused("A weak match has no candidate row. Choose Favorite or Not for us.")
            score, newest = await _weak_score(conn, listing_id, saved_search_id)
            reviewed = newest or item["queued_at"]
            cur = await conn.execute(
                """
                INSERT INTO core.candidate (listing_id, saved_search_id, state, verified, not_shown, score,
                                            first_reviewed_at, last_reviewed_at)
                VALUES (%s, %s, 'new', %s, false, %s, %s, %s)
                ON CONFLICT (listing_id, saved_search_id) DO NOTHING
                RETURNING id
                """,
                (listing_id, saved_search_id, item["state"] == "verified", score, reviewed, reviewed),
            )
            new_row = await cur.fetchone()
            if new_row is None:
                raise CandidateRefused("The candidate changed at the same time. Try again.")
            cid, old_state, created = int(new_row[0]), "new", True
            await _audit(conn, actor, route, cid, "insert", None, None, None)
        if state == "new":
            await conn.execute(
                "UPDATE core.candidate SET state = 'new', decided_by = NULL, decided_at = NULL WHERE id = %s",
                (cid,),
            )
        else:
            await conn.execute(
                "UPDATE core.candidate SET state = %s, decided_by = %s, decided_at = %s WHERE id = %s",
                (state, actor, now, cid),
            )
        if state != old_state:
            await _audit(conn, actor, route, cid, "update", "state", old_state, state)
        # The mark of the person (rule 2 and rule 3).
        change: marks_core.MarkChange | None = None
        if state == "favorite":
            change = marks_core.MarkChange(is_favorite=True)
        elif state == "not_for_us":
            change = marks_core.MarkChange(dismissed=True)
        else:
            cur = await conn.execute(
                """
                SELECT is_favorite, dismissed FROM core.note
                 WHERE entity_type = 'listing' AND entity_id = %s AND author_user_id = %s
                   AND deleted_at IS NULL
                """,
                (listing_id, user_id),
            )
            mine = await cur.fetchone()
            if mine and old_state == "favorite" and mine[0]:
                change = marks_core.MarkChange(is_favorite=False)
            elif mine and old_state == "not_for_us" and mine[1]:
                change = marks_core.MarkChange(dismissed=False)
        mark: dict[str, Any] | None = None
        if change is not None:
            try:
                mark, hook = await set_mark_with_hook(
                    conn,
                    user_id=user_id,
                    entity_type="listing",
                    entity_id=listing_id,
                    change=change,
                    route=route,
                )
            except marks_core.MarkTargetMissing as exc:
                raise CandidateNotFound(str(exc)) from None
        research = (await _research_jobs(conn, [listing_id], now)).get(listing_id)
        rows = await _rows(
            conn,
            "SELECT id, state, verified, not_shown, score, decided_at FROM core.candidate WHERE id = %s",
            (cid,),
        )
    row = rows[0]
    log.info("The person %s set the candidate %s to %s.", user_id, cid, state)
    return {
        "candidate": {
            "candidate_id": int(row["id"]),
            "listing_id": listing_id,
            "saved_search_id": saved_search_id,
            "state": row["state"],
            "verified": bool(row["verified"]),
            "not_shown": bool(row["not_shown"]),
            "score": int(row["score"]),
            "decided_at": _iso(row["decided_at"]),
            "created": created,
        },
        "mark": mark,
        "job": {"job_id": hook.job_id, "created": hook.job_created} if hook.action == "job" else None,
        "research": research,
    }


# Feedback -----------------------------------------------------------------------------------------


async def set_feedback(
    conn: AsyncConnection,
    *,
    user_id: int,
    wrong: bool,
    finding_id: int | None = None,
    report_id: int | None = None,
    item_key: str | None = None,
    note: Any = None,
) -> dict[str, Any]:
    """Write or remove the "Wrong" feedback of one person on one finding or one report item (rule 5)."""
    if wrong:
        try:
            result = await favorites.record_feedback(
                conn,
                user_id=user_id,
                verdict="wrong",
                via="ui",
                finding_id=finding_id,
                report_id=report_id,
                item_key=item_key,
                note=note,
            )
        except favorites.FeedbackTargetNotFound as exc:
            raise CandidateNotFound(str(exc)) from None
        except favorites.FavoriteError as exc:
            raise CandidateRefused(str(exc)) from None
        return {"my_feedback": "wrong", "feedback_id": result.feedback_id}
    if finding_id is not None:
        await conn.execute(
            "DELETE FROM core.finding_feedback WHERE finding_id = %s AND user_id = %s",
            (_check_id(finding_id, "finding id"), user_id),
        )
    elif report_id is not None and isinstance(item_key, str):
        await conn.execute(
            "DELETE FROM core.finding_feedback WHERE report_id = %s AND item_key = %s AND user_id = %s",
            (_check_id(report_id, "report id"), item_key, user_id),
        )
    else:
        raise CandidateRefused("Give a finding id, or a report id with an item key.")
    return {"my_feedback": None, "feedback_id": None}


# Research report ----------------------------------------------------------------------------------


async def _setting(conn: AsyncConnection, key: str) -> Any:
    cur = await conn.execute("SELECT value FROM ops.setting WHERE key = %s", (key,))
    row = await cur.fetchone()
    return row[0] if row else None


async def research_view(
    conn: AsyncConnection,
    *,
    user_id: int,
    listing_id: int,
    report_id: int | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Return the research report of a listing for the Research tab: header, sections, versions, status."""
    now = now or agents_fire.utcnow()
    cur = await conn.execute("SELECT 1 FROM core.listing WHERE id = %s AND hidden_at IS NULL", (listing_id,))
    if await cur.fetchone() is None:
        raise CandidateNotFound(f"The listing {listing_id} does not exist.")
    versions = await _rows(
        conn,
        """
        SELECT id, created_at, model FROM core.research_report
         WHERE listing_id = %s ORDER BY created_at DESC, id DESC LIMIT %s
        """,
        (listing_id, MAX_REPORT_VERSIONS),
    )
    columns = "id, job_id, created_at, model, photo_set, items, word_count, source_count"
    if report_id is not None:
        found = await _rows(
            conn,
            f"SELECT {columns} FROM core.research_report WHERE id = %s AND listing_id = %s",  # noqa: S608
            (report_id, listing_id),
        )
        if not found:
            raise CandidateNotFound(f"The listing {listing_id} has no report {report_id}.")
    else:
        found = await _rows(
            conn,
            f"SELECT {columns} FROM core.research_report WHERE listing_id = %s"  # noqa: S608
            " ORDER BY created_at DESC, id DESC LIMIT 1",
            (listing_id,),
        )
    out: dict[str, Any] = {
        "listing_id": listing_id,
        "label": REPORT_LABEL,
        "status": (await _research_jobs(conn, [listing_id], now)).get(listing_id),
        "agents_paused": await agents_fire.read_agents_paused(conn),
        "versions": [
            {"report_id": int(v["id"]), "created_at": _iso(v["created_at"]), "model": v["model"]}
            for v in versions
        ],
        "report": None,
    }
    if not found:
        return out
    rep = found[0]
    fb = await _rows(
        conn,
        """
        SELECT item_key, count(*) FILTER (WHERE verdict = 'wrong') AS wrong,
               max(verdict) FILTER (WHERE user_id = %s) AS mine
          FROM core.finding_feedback WHERE report_id = %s GROUP BY item_key
        """,
        (user_id, int(rep["id"])),
    )
    photos = (await photo_map(conn, [listing_id])).get(listing_id, {})
    domains = rules.research_domains(await _setting(conn, DOMAINS_KEY))
    out["report"] = {
        "report_id": int(rep["id"]),
        "job_id": int(rep["job_id"]),
        "created_at": _iso(rep["created_at"]),
        "model": rep["model"],
        "photo_set": rep["photo_set"],
        "word_count": int(rep["word_count"]),
        "source_count": int(rep["source_count"]),
        "sections": report_sections(
            rep["items"],
            feedback={str(r["item_key"]): str(r["mine"]) for r in fb if r["mine"]},
            wrong_counts={str(r["item_key"]): int(r["wrong"]) for r in fb},
            photos=photos,
            domains=domains,
        ),
    }
    return out


async def request_research(
    conn: AsyncConnection, *, user_id: int, listing_id: int, now: datetime | None = None
) -> dict[str, Any]:
    """Queue one research job for "Research again". The weekly limit applies at fire time.

    The listing must have a report or a live favorite. Each job starts a cloud session and uses a weekly slot.
    """
    now = now or agents_fire.utcnow()
    async with conn.transaction():
        cur = await conn.execute(
            """
            SELECT EXISTS (SELECT 1 FROM core.research_report r WHERE r.listing_id = l.id)
                OR EXISTS (SELECT 1 FROM core.note n
                            WHERE n.entity_type = 'listing' AND n.entity_id = l.id
                              AND n.is_favorite AND n.deleted_at IS NULL)
              FROM core.listing l WHERE l.id = %s AND l.hidden_at IS NULL
            """,
            (listing_id,),
        )
        found = await cur.fetchone()
        if found is None:
            raise CandidateNotFound(f"The listing {listing_id} does not exist.")
        if not found[0]:
            raise CandidateRefused("Research needs a favorite. Mark the listing as a favorite first.")
        queued = await agents_fire.queue_agent_job(
            conn,
            agents_fire.KIND_FAVORITE,
            requested_by=f"user:{user_id}",
            origin="button",
            listing_id=listing_id,
            now=now,
        )
        status = (await _research_jobs(conn, [listing_id], now)).get(listing_id)
    return {"job": {"job_id": queued.job_id, "created": queued.created}, "status": status}


# Settings > AI agents -----------------------------------------------------------------------------


async def agent_status(conn: AsyncConnection, now: datetime | None = None) -> dict[str, Any]:
    """Return the data of Settings > AI agents: queue, expired count, last runs and the wrong share."""
    now = now or agents_fire.utcnow()
    cur = await conn.execute("SELECT state, count(*) FROM core.screen_item GROUP BY state")
    pool = {str(s): int(n) for s, n in await cur.fetchall()}
    jobs = await _rows(
        conn,
        """
        SELECT j.id, j.kind, j.state, j.origin, j.listing_id, j.not_before, j.created_at, l.address_line
          FROM jobs.agent_job j LEFT JOIN core.listing l ON l.id = j.listing_id
         WHERE j.state IN ('queued', 'fired', 'claimed')
         ORDER BY j.not_before, j.id LIMIT 20
        """,
    )
    runs = await _rows(
        conn,
        """
        SELECT DISTINCT ON (r.task) r.id, r.task, r.job_id, r.started_at, r.finished_at, r.outcome,
               r.items_claimed, r.items_done, r.agent_note,
               coalesce(r.session_url, j.session_url) AS session_url
          FROM jobs.agent_run r JOIN jobs.agent_job j ON j.id = r.job_id
         ORDER BY r.task, r.started_at DESC, r.id DESC
        """,
    )
    cur = await conn.execute(
        "SELECT count(*) FROM jobs.agent_job WHERE kind = 'favorite_research' AND fired_at >= %s",
        (agents_fire.week_start(now),),
    )
    row = await cur.fetchone()
    used = int(row[0]) if row else 0
    caps = await agents_fire.read_caps(conn)
    share = await _rows(
        conn,
        """
        SELECT pc.id, pc.saved_search_id, pc.label, pc.importance, pc.active AND pc.hidden_at IS NULL AS live,
               count(f.id) AS findings,
               count(f.id) FILTER (WHERE EXISTS (
                 SELECT 1 FROM core.finding_feedback ff
                  WHERE ff.finding_id = f.id AND ff.verdict = 'wrong')) AS wrong
          FROM core.photo_criterion pc
          LEFT JOIN core.photo_finding f ON f.criterion_id = pc.id
         GROUP BY pc.id
        HAVING count(f.id) > 0 OR (pc.active AND pc.hidden_at IS NULL)
         ORDER BY pc.saved_search_id, pc.sort, pc.id
        """,
    )
    candidates_paused, _ = await agents_fire.read_candidates_paused(conn)
    return {
        "agents_paused": await agents_fire.read_agents_paused(conn),
        "candidates_paused": candidates_paused,
        "plan": caps.plan,
        "queue": {
            "pool": pool.get("pool", 0),
            "claimed": pool.get("claimed", 0),
            "expired": pool.get("expired", 0),
        },
        "research_week": {"used": used, "limit": caps.favorite_weekly},
        "open_jobs": [
            {
                "job_id": int(j["id"]),
                "kind": j["kind"],
                "state": j["state"],
                "origin": j["origin"],
                "listing_id": j["listing_id"],
                "address": j["address_line"],
                "not_before": _iso(j["not_before"]),
                "created_at": _iso(j["created_at"]),
            }
            for j in jobs
        ],
        "last_runs": [
            {
                "run_id": int(r["id"]),
                "task": r["task"],
                "job_id": int(r["job_id"]),
                "started_at": _iso(r["started_at"]),
                "finished_at": _iso(r["finished_at"]),
                "outcome": r["outcome"],
                "items_claimed": int(r["items_claimed"]),
                "items_done": int(r["items_done"]),
                "agent_note": r["agent_note"],
                "session_url": r["session_url"],
                "session_link": session_link(r["session_url"]),
            }
            for r in runs
        ],
        "criteria": [
            {
                "criterion_id": int(s["id"]),
                "saved_search_id": int(s["saved_search_id"]),
                "label": s["label"],
                "importance": s["importance"],
                "live": bool(s["live"]),
                "findings": int(s["findings"]),
                "wrong": int(s["wrong"]),
                "wrong_share": wrong_share(int(s["findings"]), int(s["wrong"])),
            }
            for s in share
        ],
    }
