"""Decisions and handlers of the submission items (PLAN.md sections 4.4 and 7.4, work package SUB-01).

Code, not the model, decides each item (decision table of PLAN.md section 7.4):

| Item | Decision |
|---|---|
| note (the summary and each note item) | auto: a Scouting note of the submitter |
| note_correction of the submitter's own note | auto: replace the note (the old note becomes superseded) |
| note_correction of a note of the other person | review |
| mark (favorite, not for us, visited, want to go, rating) | auto on the own mark row of the submitter only. |
| mark rating on a place or an event | refused |
| note of kind feedback | auto: the note only (AG-12 adds core.finding_feedback through FEEDBACK_HOOKS) |
| add_event: future date, source, point inside a collection area | auto, review_state unreviewed |
| add_event with an address and no point | review |
| add_place with a point inside a collection area | auto, review_state unreviewed |
| field_correction of an important field (setting submissions.important_fields) | review |
| field_correction of another field, with a source and confidence medium or high | auto |
| place_status_vote | review. Accept writes the status vote of the person who accepts. |
| a conflict with a newer source value or a locked field | review |
| confidence low, or more than 5 data items in one submission | review |
| needs_research | review with "Start house research" and "Request area report" for a listing |
| any delete, hide, merge, auth, ops or setting change | refused. The schema has no such action. |

Each target must be one of the candidate records (or candidate notes) that code gave to the parser.
A target that the parser invents is refused.

Each applied item writes through one change set (scout.core.changesets). A review item stores the item.
Its accept applies the item through the change set of the accept (actor user:<id>, origin ui).
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

import psycopg
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from pydantic import ValidationError

from scout.ai import parser as P
from scout.core import changesets, marks, plan_notes, review
from scout.core.changesets import ChangeSet, ChangeSetError
from scout.core.plan_notes import PlanNoteError

LOCAL_TZ = ZoneInfo("America/Denver")
DATA_ACTIONS = frozenset({"add_event", "add_place", "place_status_vote", "field_correction"})
MAX_DATA_ITEMS = 5
MAX_CANDIDATES = 10
MAX_CANDIDATE_NOTES = 10
MAX_NOTE_LINKS = plan_notes.MAX_LINKS
DEFAULT_IMPORTANT_FIELDS = ("price", "status")
SETTING_IMPORTANT = "submissions.important_fields"
CLIENT_LABEL = {"claude": "Claude", "gemini": "Gemini", "mcp_other": "an AI app"}
MARK_TARGETS = frozenset({"listing", "place", "event", "area"})
RESEARCH_TARGETS = frozenset({"listing", "place", "event", "area"})
PLACE_CATEGORIES = (
    "restaurant",
    "fast_food",
    "coffee",
    "bar",
    "wine_bar",
    "brewery",
    "winery",
    "distillery",
    "grocery",
    "shopping",
    "entertainment",
    "park",
    "campground",
    "venue",
    "other",
)
EVENT_CATEGORIES = (
    "music",
    "sports",
    "theatre",
    "arts",
    "festival",
    "market",
    "family",
    "community",
    "other",
)
TABLES = {"listing": "core.listing", "place": "core.place", "event": "core.event", "area": "core.area"}

# Handler keys of the review list (scout.core.review).
HANDLER_ITEM = "submission_item"
HANDLER_RESEARCH = "submission_research"
HANDLER_RESEARCH_MANUAL = "submission_research_manual"
CHOICE_HOUSE = review.Choice("start_house_research", "Start house research")
CHOICE_AREA = review.Choice("request_area_report", "Request area report")
CHOICE_DONE = review.Choice("done", "Mark as done")


# ---------------------------------------------------------------- field corrections


@dataclass(frozen=True)
class FieldSpec:
    """One field that a correction can change. kind: int, numeric, text, url, ts or enum."""

    logical: str
    column: str
    kind: str
    choices: tuple[str, ...] = ()
    max_len: int = 200
    low: int | None = None
    high: int | None = None


def _spec(logical: str, column: str, kind: str, **kw: Any) -> FieldSpec:
    return FieldSpec(logical, column, kind, **kw)


FIELD_SPECS: dict[str, dict[str, FieldSpec]] = {
    "listing": {
        "price": _spec("price", "list_price", "int", low=1, high=100_000_000),
        "status": _spec("status", "status", "enum", choices=("active", "pending", "off_market", "sold")),
        "beds": _spec("beds", "beds", "int", low=0, high=50),
        "baths": _spec("baths", "baths", "numeric", low=0, high=50),
        "sqft": _spec("sqft", "sqft", "int", low=100, high=100_000),
        "lot_sqft": _spec("lot_sqft", "lot_sqft", "int", low=0, high=50_000_000),
        "year_built": _spec("year_built", "year_built", "int", low=1800, high=2100),
        "property_type": _spec(
            "property_type",
            "property_type",
            "enum",
            choices=("single_family", "condo", "townhouse", "multi_family", "manufactured", "land", "other"),
        ),
        "hoa_fee": _spec("hoa_fee", "hoa_fee_monthly", "int", low=0, high=100_000),
        "open_house_at": _spec("open_house_at", "open_house_at", "ts"),
    },
    "place": {
        "name": _spec("name", "name", "text", max_len=200),
        "website": _spec("website", "website", "url"),
        "phone": _spec("phone", "phone", "text", max_len=40),
        "opening_hours": _spec("opening_hours", "opening_hours", "text", max_len=300),
        "address": _spec("address", "address_line", "text", max_len=200),
        "category": _spec("category", "category", "enum", choices=PLACE_CATEGORIES),
    },
    "event": {
        "title": _spec("title", "title", "text", max_len=200),
        "starts_at": _spec("starts_at", "starts_at", "ts"),
        "ends_at": _spec("ends_at", "ends_at", "ts"),
        "url": _spec("url", "url", "url"),
        "venue": _spec("venue", "venue_text", "text", max_len=200),
        "status": _spec("status", "status", "enum", choices=("scheduled", "cancelled", "postponed")),
    },
}

_NUM_RE = re.compile(r"[\s,$]")


def parse_time(text: str | None) -> datetime | None:
    """Return an aware time. A time with no zone is America/Denver time. Bad text gives None."""
    if not text or not isinstance(text, str):
        return None
    try:
        value = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=LOCAL_TZ)
    return value


def convert_value(spec: FieldSpec, text: str | None) -> Any:
    """Return the JSON value of a field correction. Raise ValueError for a bad value."""
    if text is None:
        raise ValueError("The value is missing.")
    raw = str(text).strip()
    if not raw:
        raise ValueError("The value is empty.")
    if spec.kind in ("int", "numeric"):
        cleaned = _NUM_RE.sub("", raw)
        try:
            number = Decimal(cleaned)
        except InvalidOperation:
            raise ValueError("The value is not a number.") from None
        if spec.low is not None and number < spec.low or spec.high is not None and number > spec.high:
            raise ValueError("The number is out of range.")
        if spec.kind == "int":
            if number != number.to_integral_value():
                raise ValueError("The value must be a whole number.")
            return int(number)
        return float(number)
    if spec.kind == "enum":
        value = raw.lower().replace(" ", "_").replace("-", "_")
        if value not in spec.choices:
            raise ValueError("The value is not one of the permitted values.")
        return value
    if spec.kind == "url":
        if not raw.startswith("https://") or len(raw) > 2000 or " " in raw:
            raise ValueError("The value must be an https url.")
        return raw
    if spec.kind == "ts":
        value_t = parse_time(raw)
        if value_t is None:
            raise ValueError("The value is not an ISO 8601 time.")
        return value_t.isoformat()
    if len(raw) > spec.max_len:
        raise ValueError("The text is too long.")
    return raw


# ---------------------------------------------------------------- decision (pure)


@dataclass(frozen=True)
class Decision:
    """decision: auto, review or refused. code: the result code. review_kind: the ops.review_item kind."""

    decision: str
    code: str
    review_kind: str | None = None


def _auto(code: str = "applied") -> Decision:
    return Decision("auto", code)


def _review(kind: str, code: str = "review") -> Decision:
    return Decision("review", code, kind)


def _refused(code: str) -> Decision:
    return Decision("refused", code)


@dataclass
class Facts:
    """What code knows about one item before the decision. Code reads it from the database."""

    submitter_id: int
    now: datetime
    data_items: int = 0
    important_fields: frozenset[str] = frozenset(DEFAULT_IMPORTANT_FIELDS)
    target_known: bool = False
    target: dict[str, Any] | None = None
    note_author_id: int | None = None
    note_active: bool = False
    source_ok: bool = False
    in_collection_area: bool | None = None
    conflict: bool = False
    current_value: Any = None
    value: Any = None
    value_error: str | None = None
    # The submission has the tag "mail": the person and the client read mail before the submission (M10).
    from_mail: bool = False


def _point_of(item: P.ParsedItem) -> tuple[float, float] | None:
    if item.lat is None or item.lon is None:
        return None
    if not (-90 <= item.lat <= 90 and -180 <= item.lon <= 180):
        return None
    return (float(item.lat), float(item.lon))


def _location_decision(item: P.ParsedItem, f: Facts) -> Decision | None:
    """Shared rule of add_event and add_place: a point inside a collection area, or an address."""
    if _point_of(item) is not None:
        if f.in_collection_area is False:
            return _refused("outside_area")
        return None
    if item.address and item.address.strip():
        return _review("unreviewed_record", "no_point")
    return _refused("no_location")


def _risk_review(item: P.ParsedItem, f: Facts) -> Decision | None:
    """Confidence low, or more than 5 data items: review."""
    if item.confidence not in ("medium", "high"):
        return _review("important_change", "low_confidence")
    if f.data_items > MAX_DATA_ITEMS:
        return _review("important_change", "too_many_items")
    return None


def decide(item: P.ParsedItem | None, f: Facts) -> Decision:
    """Return the decision of one item. The function reads no database and never trusts the item.

    Mail rule (M10, mail design 10.3 control 10): mail text can instruct the AI client. An item of a
    submission with the tag "mail" never applies with no review. A person accepts it on the review list.
    """
    d = _decide(item, f)
    if f.from_mail and item is not None and d == _auto():
        kind = "unreviewed_record" if item.action in ("add_event", "add_place") else "important_change"
        return _review(kind, "mail_source")
    return d


def _decide(item: P.ParsedItem | None, f: Facts) -> Decision:
    if item is None or item.action not in P.ACTIONS:
        return _refused("unknown_action")
    action = item.action

    if action == "no_change":
        return _auto("no_change")

    if action == "note":
        if not (item.title or "").strip():
            return _refused("invalid_note")
        return _auto()

    if action == "note_correction":
        if item.target_type != "note" or not f.target_known or f.note_author_id is None:
            return _refused("unknown_target")
        if not f.note_active:
            return _refused("note_not_active")
        if not (item.title or "").strip():
            return _refused("invalid_note")
        if f.note_author_id == f.submitter_id:
            return _auto()
        return _review("conflict", "other_person_note")

    if action == "mark":
        if item.target_type not in MARK_TARGETS or not f.target_known:
            return _refused("unknown_target")
        if item.mark not in P.MARKS:
            return _refused("invalid_mark")
        if item.mark == "rating":
            if item.target_type != "listing":
                return _refused("rating_not_allowed")
            if item.rating is None or not 1 <= item.rating <= 5:
                return _refused("invalid_mark")
        return _auto()

    if action == "needs_research":
        if item.target_type not in RESEARCH_TARGETS or not f.target_known:
            return _refused("unknown_target")
        return _review("needs_research", "needs_research")

    if action == "place_status_vote":
        if item.target_type != "place" or not f.target_known:
            return _refused("unknown_target")
        if item.status not in P.STATUS_VALUES:
            return _refused("invalid_value")
        return _review("important_change", "status_vote")

    if action == "field_correction":
        if item.target_type not in FIELD_SPECS or not f.target_known:
            return _refused("unknown_target")
        if item.field_name not in FIELD_SPECS[item.target_type]:
            return _refused("invalid_field")
        if f.value_error is not None:
            return _refused("invalid_value")
        if f.current_value == f.value:
            return _auto("no_change")
        if item.field_name in f.important_fields:
            return _review("important_change", "important_field")
        if f.conflict:
            return _review("conflict", "conflict")
        risk = _risk_review(item, f)
        if risk is not None:
            return risk
        if not f.source_ok:
            return _review("important_change", "no_source")
        return _auto()

    if action == "add_event":
        if not (item.title or "").strip():
            return _refused("invalid_event")
        starts = parse_time(item.starts_at)
        if starts is None:
            return _refused("invalid_event")
        if starts <= f.now:
            return _refused("past_event")
        located = _location_decision(item, f)
        if located is not None:
            return located
        if not f.source_ok:
            return _review("unreviewed_record", "no_source")
        return _risk_review(item, f) or _auto()

    if action == "add_place":
        if not (item.title or "").strip():
            return _refused("invalid_place")
        located = _location_decision(item, f)
        if located is not None:
            return located
        return _risk_review(item, f) or _auto()

    return _refused("unknown_action")  # pragma: no cover - each action has a branch above.


# ---------------------------------------------------------------- submission view


@dataclass
class Submission:
    id: int
    author_user_id: int
    client: str
    text: str
    sources: list[dict[str, Any]]
    about: list[dict[str, Any]]
    location: dict[str, Any] | None
    kind_hint: str | None
    created_at: datetime
    state: str
    person: str = ""
    source_tags: tuple[str, ...] = ()

    @property
    def parser_actor(self) -> str:
        return f"ai:{self.author_user_id}:scout_parser"

    @property
    def client_label(self) -> str:
        return CLIENT_LABEL.get(self.client, self.client)


async def load_submission(
    conn: AsyncConnection, submission_id: int, *, for_update: bool = False
) -> Submission | None:
    q = (
        "SELECT s.id, s.author_user_id, s.client, s.untrusted_text, s.sources, s.about, s.location,"
        " s.kind_hint, s.created_at, s.state, coalesce(p.display_name, 'user ' || s.author_user_id) AS person"
        ", s.source_tags"
        " FROM core.submission s LEFT JOIN core.plan_person p ON p.id = s.author_user_id WHERE s.id = %s"
    )
    if for_update:
        q += " FOR UPDATE OF s"
    cur = await conn.execute(q, (submission_id,))  # type: ignore[arg-type]
    row = await cur.fetchone()
    if row is None:
        return None
    return Submission(
        id=int(row[0]),
        author_user_id=int(row[1]),
        client=row[2],
        text=row[3],
        sources=list(row[4] or []),
        about=list(row[5] or []),
        location=row[6],
        kind_hint=row[7],
        created_at=row[8],
        state=row[9],
        person=row[10],
        source_tags=tuple(row[11] or ()),
    )


# ---------------------------------------------------------------- candidates


_URL_ID_RE = re.compile(r"https?://[^\s/]+/(?P<kind>[lpen])/(?P<id>\d{1,12})\b")
_URL_AREA_RE = re.compile(r"https?://[^\s/]+/a/(?P<slug>[a-z0-9][a-z0-9-]{0,79})\b")
_ADDRESS_RE = re.compile(
    r"\b\d{1,6}\s+(?:[NSEW]\.?\s+)?(?:[A-Za-z0-9]+\.?\s+){0,4}?"
    r"(?:St|Street|Ave|Avenue|Rd|Road|Dr|Drive|Ln|Lane|Way|Blvd|Boulevard|Ct|Court|Cir|Circle|Pl|Place|"
    r"Ter|Terrace|Pkwy|Parkway|Hwy|Highway|Loop|Trl|Trail)\b\.?",
)
_URL_KIND = {"l": "listing", "p": "place", "e": "event", "n": "note"}


@dataclass
class Candidates:
    """The records and the notes that the parser may use as targets."""

    records: list[dict[str, Any]] = field(default_factory=list)
    notes: list[dict[str, Any]] = field(default_factory=list)

    def has_record(self, etype: str | None, eid: int | None) -> bool:
        return any(r["type"] == etype and r["id"] == eid for r in self.records)

    def note(self, note_id: int | None) -> dict[str, Any] | None:
        return next((n for n in self.notes if n["id"] == note_id), None)


async def _record(conn: AsyncConnection, etype: str, eid: int) -> dict[str, Any] | None:
    async with conn.cursor(row_factory=dict_row) as cur:
        if etype == "listing":
            await cur.execute(
                "SELECT id, address_line AS name, city, status, list_price AS price, beds, baths, sqft"
                " FROM core.listing WHERE id = %s AND hidden_at IS NULL",
                (eid,),
            )
        elif etype == "place":
            await cur.execute(
                "SELECT id, name, category, status, address_line AS address FROM core.place"
                " WHERE id = %s AND hidden_at IS NULL",
                (eid,),
            )
        elif etype == "event":
            await cur.execute(
                "SELECT id, title AS name, starts_at, venue_text AS venue FROM core.event"
                " WHERE id = %s AND hidden_at IS NULL",
                (eid,),
            )
        elif etype == "area":
            await cur.execute("SELECT id, name, kind FROM core.area WHERE id = %s", (eid,))
        else:
            return None
        row = await cur.fetchone()
    if row is None:
        return None
    return {"type": etype, **{k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in row.items()}}


_NOTE_SELECT = (
    "SELECT n.id, n.author_user_id, coalesce(p.display_name, 'user ' || n.author_user_id) AS person,"
    " n.kind, n.stance, n.title, n.status, n.created_at"
    " FROM core.scouting_note n LEFT JOIN core.plan_person p ON p.id = n.author_user_id"
)


async def _note_rows(conn: AsyncConnection, where: str, params: Sequence[Any]) -> list[dict[str, Any]]:
    async with conn.cursor(row_factory=dict_row) as cur:
        # The where text is a constant of this module. Values are bound.
        query = _NOTE_SELECT + " WHERE " + where
        await cur.execute(query, params)  # type: ignore[arg-type]
        return await cur.fetchall()


async def resolve_candidates(conn: AsyncConnection, sub: Submission) -> Candidates:
    """Find 10 or fewer candidate records and 10 or fewer candidate notes in code (PLAN.md 7.4, step 1).

    Order: the about links, the Scout links in the text, the location area, street addresses, area names,
    place names and event titles that the text names. Notes: the about notes, the notes on the candidate
    records and the newest notes of the submitter.
    """
    out = Candidates()
    refs: list[tuple[str, int]] = []
    note_ids: list[int] = []

    def add(etype: str, eid: int) -> None:
        if (etype, eid) not in refs:
            refs.append((etype, eid))

    for link in sub.about:
        if link.get("type") == "note":
            note_ids.append(int(link["id"]))
        elif link.get("type") in TABLES and isinstance(link.get("id"), int):
            add(link["type"], int(link["id"]))
    text = sub.text
    for m in _URL_ID_RE.finditer(text):
        kind, eid = _URL_KIND[m.group("kind")], int(m.group("id"))
        if kind == "note":
            note_ids.append(eid)
        else:
            add(kind, eid)
    slugs = [m.group("slug") for m in _URL_AREA_RE.finditer(text)]
    if sub.location and isinstance(sub.location.get("area"), str):
        res = await plan_notes.resolve_record(conn, "area", sub.location["area"])
        if res.record is not None:
            add("area", int(res.record["id"]))
    if slugs:
        cur = await conn.execute("SELECT id FROM core.area WHERE slug = ANY(%s) ORDER BY id", (slugs,))
        for (aid,) in await cur.fetchall():
            add("area", int(aid))
    for m in _ADDRESS_RE.finditer(text):
        if len(refs) >= MAX_CANDIDATES:
            break
        res = await plan_notes.resolve_record(conn, "listing", m.group(0).strip().rstrip("."))
        if res.record is not None:
            add("listing", int(res.record["id"]))
    lowered = text.lower()
    cur = await conn.execute(
        "SELECT id FROM core.area WHERE NOT is_rule_area AND length(name) >= 4"
        " AND strpos(%s, lower(name)) > 0 ORDER BY length(name) DESC, id LIMIT 5",
        (lowered,),
    )
    for (aid,) in await cur.fetchall():
        add("area", int(aid))
    cur = await conn.execute(
        "SELECT id FROM core.place WHERE hidden_at IS NULL AND length(name) >= 5"
        " AND strpos(%s, lower(name)) > 0 ORDER BY length(name) DESC, id LIMIT 5",
        (lowered,),
    )
    for (pid,) in await cur.fetchall():
        add("place", int(pid))
    cur = await conn.execute(
        "SELECT id FROM core.event WHERE hidden_at IS NULL AND length(title) >= 6 AND starts_at > now()"
        " AND strpos(%s, lower(title)) > 0 ORDER BY starts_at, id LIMIT 3",
        (lowered,),
    )
    for (eid,) in await cur.fetchall():
        add("event", int(eid))

    for etype, eid in refs:
        if len(out.records) >= MAX_CANDIDATES:
            break
        rec = await _record(conn, etype, eid)
        if rec is not None:
            out.records.append(rec)

    keys = [f"{r['type']}:{r['id']}" for r in out.records]
    rows: list[dict[str, Any]] = []
    if note_ids:
        rows += await _note_rows(conn, "n.id = ANY(%s) AND n.status = 'active'", (note_ids,))
    if keys:
        rows += await _note_rows(
            conn,
            "n.status = 'active' AND n.kind <> 'session_summary'"
            " AND EXISTS (SELECT 1 FROM core.scouting_note_link l WHERE l.note_id = n.id"
            " AND l.entity_type || ':' || l.entity_id = ANY(%s))"
            " ORDER BY n.created_at DESC LIMIT 5",
            (keys,),
        )
    rows += await _note_rows(
        conn,
        "n.author_user_id = %s AND n.status = 'active' AND n.kind <> 'session_summary'"
        " ORDER BY n.created_at DESC LIMIT 5",
        (sub.author_user_id,),
    )
    seen: set[int] = set()
    for r in rows:
        if r["id"] in seen or len(out.notes) >= MAX_CANDIDATE_NOTES:
            continue
        seen.add(r["id"])
        out.notes.append(
            {
                "id": int(r["id"]),
                "author_user_id": int(r["author_user_id"]),
                "person": r["person"],
                "is_submitter": int(r["author_user_id"]) == sub.author_user_id,
                "kind": r["kind"],
                "stance": r["stance"],
                "title": r["title"],
                "created_at": r["created_at"].isoformat(),
            }
        )
    return out


def parser_view_notes(c: Candidates) -> list[dict[str, Any]]:
    """The notes as the parser sees them: no user id."""
    return [{k: v for k, v in n.items() if k != "author_user_id"} for n in c.notes]


# ---------------------------------------------------------------- facts


async def important_fields(conn: AsyncConnection) -> frozenset[str]:
    cur = await conn.execute("SELECT value FROM ops.setting WHERE key = %s", (SETTING_IMPORTANT,))
    row = await cur.fetchone()
    value = row[0] if row else None
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return frozenset(value)
    return frozenset(DEFAULT_IMPORTANT_FIELDS)


def source_ok(item: P.ParsedItem, sub: Submission) -> bool:
    return item.source_index is not None and 0 <= item.source_index < len(sub.sources)


def source_time(item: P.ParsedItem, sub: Submission) -> datetime:
    """Return the access time of the item source, or the submission time."""
    if source_ok(item, sub):
        accessed = sub.sources[item.source_index].get("accessed")  # type: ignore[index]
        if isinstance(accessed, str):
            try:
                return datetime.fromisoformat(accessed[:10]).replace(tzinfo=LOCAL_TZ)
            except ValueError:
                pass
    return sub.created_at


async def in_collection_area(conn: AsyncConnection, point: tuple[float, float]) -> bool:
    lat, lon = point
    cur = await conn.execute(
        "SELECT EXISTS (SELECT 1 FROM core.area WHERE collect"
        " AND ST_Covers(geom, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography))",
        (lon, lat),
    )
    row = await cur.fetchone()
    return bool(row and row[0])


async def gather_facts(
    conn: AsyncConnection,
    sub: Submission,
    item: P.ParsedItem | None,
    cands: Candidates,
    *,
    now: datetime,
    data_items: int,
    important: frozenset[str],
) -> Facts:
    f = Facts(submitter_id=sub.author_user_id, now=now, data_items=data_items, important_fields=important)
    f.from_mail = "mail" in sub.source_tags
    if item is None:
        return f
    f.source_ok = source_ok(item, sub)
    if item.target_type == "note":
        note = cands.note(item.target_id)
        if note is not None:
            f.target_known = True
            f.note_author_id = note["author_user_id"]
            cur = await conn.execute("SELECT status FROM core.scouting_note WHERE id = %s", (note["id"],))
            row = await cur.fetchone()
            f.note_active = bool(row and row[0] == "active")
    elif item.target_type in TABLES and cands.has_record(item.target_type, item.target_id):
        f.target_known = True
    point = _point_of(item)
    if point is not None and item.action in ("add_event", "add_place"):
        f.in_collection_area = await in_collection_area(conn, point)
    if item.action == "field_correction" and f.target_known and item.target_type in FIELD_SPECS:
        spec = FIELD_SPECS[item.target_type].get(item.field_name or "")
        if spec is not None:
            try:
                f.value = convert_value(spec, item.field_value)
            except ValueError as exc:
                f.value_error = str(exc)
            meta = await changesets.load_table_meta(conn, TABLES[item.target_type])
            cur = await conn.execute(
                f"SELECT to_jsonb(t) FROM {TABLES[item.target_type]} AS t WHERE id = %s",  # noqa: S608 - constant map.
                (item.target_id,),
            )
            row = await cur.fetchone()
            current = row[0] if row else {}
            if f.value_error is None:
                normalized = await _normalize(conn, meta, spec.column, f.value)
                f.value = normalized
            f.current_value = current.get(spec.column)
            locked = spec.column in (current.get("locked_fields") or [])
            newer = False
            if spec.column in (current.get("field_source") or {}) and current.get("updated_at"):
                updated = datetime.fromisoformat(str(current["updated_at"]))
                newer = updated > source_time(item, sub)
            f.conflict = locked or newer
    return f


async def _normalize(conn: AsyncConnection, meta: changesets.TableMeta, column: str, value: Any) -> Any:
    """Return the value in the to_jsonb form of the column, so that a compare with the row is exact."""
    from psycopg import sql
    from psycopg.types.json import Jsonb

    q = sql.SQL("SELECT to_jsonb(r) -> %s FROM jsonb_populate_record(NULL::{}, %s) AS r").format(meta.ident)
    try:
        async with conn.transaction():
            cur = await conn.execute(q, (column, Jsonb({column: value})))
            row = await cur.fetchone()
    except psycopg.Error:
        return value
    return row[0] if row else value


# ---------------------------------------------------------------- hooks


# Favorite hook of a send_to_scout mark item (PLAN.md 7.4, work package AI-8a). A favorite from a
# submission queues no job (owner decision: no area report and no cloud job through MCP). The hook
# favorite_review() adds one needs_research review item for a listing. That item has the buttons
# "Start house research" (AG-12) and "Request area report" (AI-8a). AG-12 uses the same item.
FavoriteHook = Callable[[ChangeSet, Submission, str, int], Awaitable[None]]

# Feedback hook of a note of kind feedback. AG-12 registers the writer of core.finding_feedback here.
FeedbackHook = Callable[[ChangeSet, Submission, int, P.ParsedItem], Awaitable[None]]
FEEDBACK_HOOKS: list[FeedbackHook] = []

# Actions of the needs_research buttons. AG-12 registers "start_house_research". AI-8a registers
# "request_area_report" (below). Each action queues one job. An accept of a button with no action is refused.
ResearchAction = Callable[[ChangeSet, review.ReviewItem], Awaitable[None]]
RESEARCH_ACTIONS: dict[str, ResearchAction] = {}


async def favorite_review(cs: ChangeSet, sub: Submission, etype: str, eid: int) -> None:
    """Add one needs_research review item for a new favorite listing from a submission. Queue no job.

    An open research item of the same listing stops a second item.
    """
    if etype != "listing":
        return
    cur = await cs.conn.execute(
        "SELECT 1 FROM ops.review_item WHERE state = 'open' AND kind = 'needs_research'"
        " AND refs ->> 'handler' = %s AND refs -> 'target' = %s::jsonb LIMIT 1",
        (HANDLER_RESEARCH, json.dumps({"type": "listing", "id": int(eid)})),
    )
    if await cur.fetchone() is not None:
        return
    target = await _record_name(cs.conn, etype, eid)
    refs: dict[str, Any] = {
        "handler": HANDLER_RESEARCH,
        "submission_id": sub.id,
        "action": "mark",
        "author_user_id": sub.author_user_id,
        "client": sub.client,
        "code": "favorite",
        "target": {"type": "listing", "id": int(eid)},
    }
    summary = f"{sub.person} ({sub.client_label}) marked {target} as a favorite."
    await review.create(cs.conn, "needs_research", summary, refs)


FAVORITE_HOOKS: list[FavoriteHook] = [favorite_review]


async def request_area_report(cs: ChangeSet, ritem: review.ReviewItem) -> None:
    """The "Request area report" button: queue one full report with the button limits (AI-8a)."""
    from scout.core import area_reports

    try:
        await area_reports.request_from_review(cs.conn, actor=cs.actor, target=ritem.refs.get("target"))
    except area_reports.AreaReportError as exc:
        raise review.ReviewInputError(str(exc)) from exc


RESEARCH_ACTIONS[CHOICE_AREA.id] = request_area_report


# ---------------------------------------------------------------- apply


def _note_actor(sub: Submission, cs: ChangeSet, author_id: int | None = None) -> plan_notes.Actor:
    channel = "parser" if cs.origin == "parser" else "ui"
    return plan_notes.Actor(
        user_id=author_id or sub.author_user_id, client=sub.client, ai=True, channel=channel
    )


def _links(item_links: Sequence[Any], cands: Candidates) -> list[plan_notes.LinkRef]:
    out: list[plan_notes.LinkRef] = []
    for link in item_links:
        etype = link.type if hasattr(link, "type") else link.get("type")
        eid = link.id if hasattr(link, "id") else link.get("id")
        if etype in P.LINK_TYPES and cands.has_record(etype, eid):
            ref = plan_notes.LinkRef(etype, id=int(eid))
            if ref not in out:
                out.append(ref)
    return out[:MAX_NOTE_LINKS]


def _item_sources(item: P.ParsedItem, sub: Submission) -> list[dict[str, Any]]:
    return [sub.sources[item.source_index]] if source_ok(item, sub) else []  # type: ignore[index]


def _topics(values: Sequence[str]) -> list[str]:
    return [t for t in dict.fromkeys(values) if t in P.TOPICS][:10]


class ItemRefused(Exception):
    """The item cannot be applied. code is the result code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


async def write_summary_note(
    cs: ChangeSet,
    sub: Submission,
    cands: Candidates,
    output: P.ParserOutput | None,
) -> int | None:
    """Write the session_summary note of the submitter. Return the note id, or None after a limit."""
    title = (
        output.summary_title.strip() if output else ""
    ) or f"Conversation summary from {sub.client_label}"
    links = _links(output.summary_links if output else [], cands)
    for link in sub.about:
        if link.get("type") in P.LINK_TYPES and cands.has_record(link["type"], link.get("id")):
            ref = plan_notes.LinkRef(link["type"], id=int(link["id"]))
            if ref not in links:
                links.append(ref)
    point = None
    if sub.location and "lat" in sub.location:
        point = (float(sub.location["lat"]), float(sub.location["lon"]))
    stance = output.summary_stance if output and output.summary_stance in P.STANCES else None
    note = plan_notes.NoteInput(
        title=title[:120],
        body=sub.text,
        kind="session_summary",
        stance=stance,
        topics=_topics(output.summary_topics if output else []),
        links=links[:MAX_NOTE_LINKS],
        point=point,
        sources=sub.sources,
    )
    res = await plan_notes.create_note(
        cs.conn,
        _note_actor(sub, cs),
        note,
        submission_id=sub.id,
        change_set_id=await cs.ensure(),
        route="submissions.summary",
        check_duplicate=False,
    )
    return res.note_id


async def _apply_note(cs: ChangeSet, sub: Submission, item: P.ParsedItem, cands: Candidates) -> int:
    kind = item.note_kind if item.note_kind in P.NOTE_KINDS else "opinion"
    note = plan_notes.NoteInput(
        title=(item.title or "").strip()[:120],
        body=(item.body or "")[:1000],
        kind=kind,
        stance=item.stance if item.stance in P.STANCES else None,
        topics=_topics(item.topics),
        links=_links(item.links, cands),
        sources=_item_sources(item, sub),
    )
    res = await plan_notes.create_note(
        cs.conn,
        _note_actor(sub, cs),
        note,
        submission_id=sub.id,
        change_set_id=await cs.ensure(),
        route="submissions.note",
    )
    if res.status != "saved" or res.note_id is None:
        raise ItemRefused("duplicate")
    if kind == "feedback":
        for hook in FEEDBACK_HOOKS:
            await hook(cs, sub, res.note_id, item)
    return res.note_id


async def _apply_note_correction(
    cs: ChangeSet, sub: Submission, item: P.ParsedItem, cands: Candidates, *, author_id: int | None = None
) -> int:
    kind = item.note_kind if item.note_kind in P.NOTE_KINDS else "opinion"
    note = plan_notes.NoteInput(
        title=(item.title or "").strip()[:120],
        body=(item.body or "")[:1000],
        kind=kind,
        stance=item.stance if item.stance in P.STANCES else None,
        topics=_topics(item.topics),
        links=_links(item.links, cands),
        sources=_item_sources(item, sub),
        replaces_note_id=item.target_id,
    )
    res = await plan_notes.create_note(
        cs.conn,
        _note_actor(sub, cs, author_id),
        note,
        submission_id=sub.id,
        change_set_id=await cs.ensure(),
        route="submissions.note_correction",
        check_duplicate=False,
    )
    assert res.note_id is not None
    return res.note_id


def _mark_values(item: P.ParsedItem) -> dict[str, Any]:
    value = True if item.mark_value is None else bool(item.mark_value)
    if item.mark == "favorite":
        return {"is_favorite": value, **({"dismissed": False} if value else {})}
    if item.mark == "not_for_us":
        return {"dismissed": value, **({"is_favorite": False} if value else {})}
    if item.mark == "visited":
        return {"visited": value}
    if item.mark == "want_to_go":
        return {"want_to_go": value}
    if item.mark == "rating":
        return {"rating": int(item.rating)} if item.rating is not None else {}
    raise ItemRefused("invalid_mark")


async def _apply_mark(cs: ChangeSet, sub: Submission, item: P.ParsedItem) -> None:
    """Change only the submitter's own mark row.

    The mark rules come from core/marks.py (planned_values). The write goes through the change set of
    the parse, so the audit rows, the change set count and undo stay in one place.
    Do not call marks.set_mark() here. Its last SELECT reads auth.app_user, and scout_worker has no
    privilege on the schema auth.
    """
    etype, eid = str(item.target_type), int(item.target_id)  # type: ignore[arg-type]
    if item.mark == "rating" and etype != "listing":
        raise ItemRefused("rating_not_allowed")
    try:
        change = marks.MarkChange(**_mark_values(item))
        # write_mark_in_change_set() applies rule 6 of core/marks.py: a hidden mark row comes back
        # with no old mark. The caller holds a savepoint, so a refused item rolls back.
        values = await marks.write_mark_in_change_set(
            cs,
            user_id=sub.author_user_id,
            entity_type=etype,
            entity_id=eid,
            change=change,
            via="scout_parser",
        )
    except marks.MarkTargetMissing as exc:
        raise ItemRefused("unknown_target") from exc
    except marks.MarkError as exc:
        raise ItemRefused("mark_refused") from exc
    except ValidationError:
        raise ItemRefused("invalid_mark") from None
    if values.get("is_favorite") is True:
        for hook in FAVORITE_HOOKS:
            await hook(cs, sub, etype, eid)


async def _apply_field(cs: ChangeSet, item: P.ParsedItem) -> None:
    spec = FIELD_SPECS[str(item.target_type)][str(item.field_name)]
    try:
        value = convert_value(spec, item.field_value)
    except ValueError:
        raise ItemRefused("invalid_value") from None
    await cs.update(
        TABLES[str(item.target_type)], {"id": int(item.target_id)}, {spec.column: value}, lock=True
    )  # type: ignore[arg-type]


def _ewkt(point: tuple[float, float] | None) -> str | None:
    if point is None:
        return None
    lat, lon = point
    return f"SRID=4326;POINT({lon} {lat})"


async def _apply_event(cs: ChangeSet, sub: Submission, item: P.ParsedItem, *, accepted: bool) -> int:
    starts = parse_time(item.starts_at)
    if starts is None:
        raise ItemRefused("invalid_event")
    ends = parse_time(item.ends_at)
    url = item.url if item.url and item.url.startswith("https://") and len(item.url) <= 2000 else None
    if url is None and source_ok(item, sub):
        url = sub.sources[item.source_index]["url"]  # type: ignore[index]
    values: dict[str, Any] = {
        "title": (item.title or "").strip()[:200],
        "category": item.category if item.category in EVENT_CATEGORIES else "other",
        "starts_at": starts.isoformat(),
        "ends_at": ends.isoformat() if ends and ends >= starts else None,
        "venue_text": ((item.venue or item.address or "").strip()[:200]) or None,
        "url": url,
        "review_state": "accepted" if accepted else "unreviewed",
    }
    point = _ewkt(_point_of(item))
    if point:
        values["geom"] = point
    key = await cs.insert("core.event", values)
    return int(key["id"])


async def _apply_place(cs: ChangeSet, item: P.ParsedItem, *, accepted: bool) -> int:
    website = item.url if item.url and item.url.startswith("https://") and len(item.url) <= 2000 else None
    values: dict[str, Any] = {
        "name": (item.title or "").strip()[:200],
        "category": item.category if item.category in PLACE_CATEGORIES else "other",
        "address_line": ((item.address or "").strip()[:200]) or None,
        "website": website,
        "review_state": "accepted" if accepted else "unreviewed",
    }
    point = _ewkt(_point_of(item))
    if point:
        values["geom"] = point
    key = await cs.insert("core.place", values)
    return int(key["id"])


async def apply_auto(cs: ChangeSet, sub: Submission, item: P.ParsedItem, cands: Candidates) -> None:
    """Apply one item with the decision auto, inside the change set of the parse."""
    action = item.action
    if action == "note":
        await _apply_note(cs, sub, item, cands)
    elif action == "note_correction":
        await _apply_note_correction(cs, sub, item, cands)
    elif action == "mark":
        await _apply_mark(cs, sub, item)
    elif action == "field_correction":
        await _apply_field(cs, item)
    elif action == "add_event":
        await _apply_event(cs, sub, item, accepted=False)
    elif action == "add_place":
        await _apply_place(cs, item, accepted=False)
    elif action == "no_change":
        return
    else:
        raise ItemRefused("not_auto")


# ---------------------------------------------------------------- review items


async def _record_name(conn: AsyncConnection, etype: str | None, eid: int | None) -> str:
    if etype in plan_notes.ENTITY_TYPES and eid is not None:
        names = await plan_notes.record_names(conn, [(etype, int(eid))])
        name = names.get((etype, int(eid)))
        if name:
            return f"{etype} {name}"
    if etype == "note" and eid is not None:
        return f"note {eid}"
    return "a new record"


async def review_summary(conn: AsyncConnection, sub: Submission, item: P.ParsedItem, d: Decision) -> str:
    """Write the review text from typed values. It holds no free text of the AI client."""
    who = f"{sub.person} ({sub.client_label})"
    target = await _record_name(conn, item.target_type, item.target_id)
    if item.action == "field_correction":
        spec = FIELD_SPECS[str(item.target_type)][str(item.field_name)]
        try:
            value = convert_value(spec, item.field_value)
            shown = json.dumps(value)[:80]
        except ValueError:
            shown = "a new value"
        reason = {"important_field": "important field", "conflict": "conflict with newer or locked data"}.get(
            d.code, d.code.replace("_", " ")
        )
        return f"{who} proposes {spec.logical} = {shown} for {target}. Reason for review: {reason}."
    if item.action == "place_status_vote":
        return f"{who} reports that {target} is {item.status}. Accept writes your own status vote."
    if item.action == "note_correction":
        return f"{who} proposes a correction of {target} of the other person."
    if item.action == "needs_research":
        return f"{who} asks for more research on {target}."
    if item.action == "add_event":
        starts = parse_time(item.starts_at)
        day = starts.date().isoformat() if starts else "an unknown date"
        return f"{who} proposes a new event on {day}. Reason for review: {d.code.replace('_', ' ')}."
    if item.action == "add_place":
        return f"{who} proposes a new place. Reason for review: {d.code.replace('_', ' ')}."
    if item.action == "mark" and item.mark in P.MARKS:
        return (
            f"{who} proposes the mark {item.mark} on {target}. Reason for review: {d.code.replace('_', ' ')}."
        )
    return f"{who} proposes a {item.action.replace('_', ' ')}. Reason for review: {d.code.replace('_', ' ')}."


async def create_review(
    conn: AsyncConnection, sub: Submission, seq: int, item: P.ParsedItem, d: Decision
) -> int:
    handler = HANDLER_ITEM
    if item.action == "needs_research":
        handler = HANDLER_RESEARCH if item.target_type == "listing" else HANDLER_RESEARCH_MANUAL
    refs: dict[str, Any] = {
        "handler": handler,
        "submission_id": sub.id,
        "seq": seq,
        "action": item.action,
        "author_user_id": sub.author_user_id,
        "client": sub.client,
        "code": d.code,
    }
    if item.target_type and item.target_id is not None:
        refs["target"] = {"type": item.target_type, "id": item.target_id}
    if item.action == "field_correction":
        spec = FIELD_SPECS[str(item.target_type)][str(item.field_name)]
        refs["table"] = TABLES[str(item.target_type)]
        refs["column"] = spec.column
    summary = await review_summary(conn, sub, item, d)
    return await review.create(conn, str(d.review_kind), summary, refs)


# ---------------------------------------------------------------- review handlers (accept and reject)


async def _load_item(conn: AsyncConnection, ritem: review.ReviewItem) -> tuple[Submission, P.ParsedItem, int]:
    sid, seq = ritem.refs.get("submission_id"), ritem.refs.get("seq")
    if not isinstance(sid, int) or not isinstance(seq, int):
        raise review.ReviewInputError("The review item has no submission item.")
    sub = await load_submission(conn, sid)
    if sub is None:
        raise review.ReviewInputError(f"The submission {sid} does not exist.")
    cur = await conn.execute(
        "SELECT fields FROM core.submission_item WHERE submission_id = %s AND seq = %s FOR UPDATE", (sid, seq)
    )
    row = await cur.fetchone()
    if row is None:
        raise review.ReviewInputError("The submission item does not exist.")
    return sub, P.ParsedItem.model_validate(row[0]), seq


async def _finish_item(conn: AsyncConnection, sub_id: int, seq: int, result: str, cs_id: int | None) -> None:
    from scout.core import submissions

    await conn.execute(
        "UPDATE core.submission_item SET result = %s, change_set_id = coalesce(%s, change_set_id)"
        " WHERE submission_id = %s AND seq = %s",
        (result, cs_id, sub_id, seq),
    )
    await submissions.refresh_state(conn, sub_id)


def _user_id(actor: str) -> int:
    return int(actor.split(":")[1])


async def accept_item(cs: ChangeSet, ritem: review.ReviewItem, choice: str) -> None:
    """Apply one reviewed item in the change set of the accept (actor user:<id>, origin ui)."""
    sub, item, seq = await _load_item(cs.conn, ritem)
    cands = Candidates()
    # The person accepts the links that the parser checked at parse time. Each link must still exist.
    for link in item.links:
        if await _record(cs.conn, link.type, link.id) is not None:
            cands.records.append({"type": link.type, "id": link.id})
    action = item.action
    try:
        if action == "field_correction":
            await _apply_field(cs, item)
        elif action == "add_event":
            await _apply_event(cs, sub, item, accepted=True)
        elif action == "add_place":
            await _apply_place(cs, item, accepted=True)
        elif action == "place_status_vote":
            if item.status not in P.STATUS_VALUES:
                raise ItemRefused("invalid_value")
            await cs.update(
                "core.place",
                {"id": int(item.target_id)},  # type: ignore[arg-type]
                {
                    "status_user": item.status,
                    "status_user_by": cs.actor,
                    "status_user_at": datetime.now(LOCAL_TZ).isoformat(),
                },
                lock=True,
            )
        elif action == "note_correction":
            cur = await cs.conn.execute(
                "SELECT author_user_id FROM core.scouting_note WHERE id = %s", (item.target_id,)
            )
            row = await cur.fetchone()
            if row is None:
                raise ItemRefused("unknown_target")
            if int(row[0]) != _user_id(cs.actor):
                # The new note gets the author of the old note. Only that person can approve the text.
                raise review.ReviewInputError("Only the author of the note can accept this correction.")
            await _apply_note_correction(cs, sub, item, cands, author_id=int(row[0]))
        elif action == "note":
            # Only an item of a submission with the tag "mail" comes here (code mail_source).
            await _apply_note(cs, sub, item, cands)
        elif action == "mark":
            await _apply_mark(cs, sub, item)
        else:
            raise ItemRefused("not_reviewable")
    except ItemRefused as exc:
        raise review.ReviewInputError(f"The item cannot be applied: {exc.code}.") from exc
    except (PlanNoteError, ChangeSetError) as exc:
        raise review.ReviewInputError(f"The item cannot be applied: {exc}") from exc
    await _finish_item(cs.conn, sub.id, seq, "accepted", await cs.ensure())


async def accept_research(cs: ChangeSet, ritem: review.ReviewItem, choice: str) -> None:
    """Run the action of a research button. AG-12 and AI-8a register the actions."""
    action = RESEARCH_ACTIONS.get(choice)
    if choice != CHOICE_DONE.id and action is None:
        raise review.ReviewInputError(
            "This research action is not available yet. Work packages AG-12 and AI-8a add it."
        )
    if action is not None:
        await action(cs, ritem)
    sid, seq = ritem.refs.get("submission_id"), ritem.refs.get("seq")
    if isinstance(sid, int) and isinstance(seq, int):
        await _finish_item(cs.conn, sid, seq, "accepted", cs.id)


async def reject_item(conn: AsyncConnection, ritem: review.ReviewItem, actor: str) -> None:
    sid, seq = ritem.refs.get("submission_id"), ritem.refs.get("seq")
    if isinstance(sid, int) and isinstance(seq, int):
        await _finish_item(conn, sid, seq, "rejected", None)


def register_handlers() -> None:
    """Register the review handlers of the submission items. A second call does nothing."""
    for key, handler in _HANDLERS.items():
        review.register_handler(key, handler)


_HANDLERS: Mapping[str, review.ReviewHandler] = {
    HANDLER_ITEM: review.ReviewHandler(
        apply=accept_item,
        choices=(review.ACCEPT,),
        on_reject=reject_item,
        description="Apply a reviewed item of a send_to_scout submission as one change set.",
    ),
    HANDLER_RESEARCH: review.ReviewHandler(
        apply=accept_research,
        choices=(CHOICE_HOUSE, CHOICE_AREA),
        on_reject=reject_item,
        description="Research request on a listing. The cloud agent runs only after a person taps.",
    ),
    HANDLER_RESEARCH_MANUAL: review.ReviewHandler(
        apply=accept_research,
        choices=(CHOICE_DONE,),
        on_reject=reject_item,
        description="Research request on a place, an event or an area. It stays manual in release 1.",
    ),
}

register_handlers()
