"""Scouting journal: inputs, request, output schema and validation (PLAN.md section 8.2, JRN-01).

Inputs (owner MCP decision of 2026-11-14, PLAN.md 8.2 step 2). Only these records enter the input:
1. the conversation summaries of the send_to_scout submissions, with the result of each submission,
2. the new and changed Scouting notes (session summaries, notes of Scout AI and pinned replies included),
3. the favorite and "not for us" marks that each person made in the Scout app (via = ui),
4. the current preference profile (the journal must know the items that it can change).
The weekly entry reads the daily entries of the week instead of 1 to 3.

The input never holds a row of ops.mcp_call, raw.record or a mail table. INPUT_QUERIES lists each
query of the input. A unit test checks the tables that these queries read.

Untrusted text: the input is one JSON document in one <journal_input> block. The JSON text escapes each
"<", ">" and "&" as \\u003c, \\u003e and \\u0026. So a text cannot close the block or open a new tag.

Output: one request with a strict JSON schema (output_config.format). Code validates the output:
- each summary item and each preference update needs evidence ids from the input,
- unknown ids are removed. An item or an update with no id left is dropped,
- texts, persons, topics and polarities must be valid. Lists are cut to their limits.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from importlib import resources
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import dict_row

from scout.core.preferences import ACTIONS, MAX_STATEMENT, POLARITIES, PreferenceUpdate, load_active

MODEL = "claude-sonnet-5-5"
EFFORT = "low"
MAX_TOKENS = 8000
# A refusal of Sonnet 5.5 runs again on a fallback model that the API picks (claude-api reference).
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# The estimate of the cap check uses the most expensive model that can serve the request.
ESTIMATE_MODELS = (MODEL, "claude-opus-5-5")

MODES = ("daily", "weekly")
SUMMARY_LISTS = ("likes", "dislikes", "signals", "open_questions")
MAX_INPUT_ITEMS = 300
MAX_ITEMS_PER_LIST = 8
MAX_ITEM_TEXT = 300
MAX_UPDATES = 8
MAX_EVIDENCE_PER_ITEM = 12
PINNED_TEXT_CHARS = 4000
MAX_MESSAGE_CHARS = 15000
MAX_CHIPS = 20
CHIP_TYPES = frozenset({"listing", "place", "event", "area"})

EVIDENCE_RE = re.compile(r"^(submission|note|mark|entry):([1-9][0-9]{0,18})$")
_CONTROL_RE = re.compile(r"[\u0000-\u0008\u000b-\u001f\u007f-\u009f  ]")


class JournalOutputError(Exception):
    """The response is not a usable journal output. The message holds no response text."""


# Queries of the input -----------------------------------------------------------------------------------
# Each query reads a window [since, until) and returns its rows oldest first.

SUBMISSIONS_SQL = """
SELECT s.id, s.author_user_id, s.client, s.untrusted_text, s.state, s.processed_at AS t,
       (SELECT coalesce(jsonb_object_agg(d.decision, d.n), '{}'::jsonb)
          FROM (SELECT i.decision, count(*) AS n FROM core.submission_item i
                 WHERE i.submission_id = s.id GROUP BY i.decision) d) AS decisions,
       (SELECT coalesce(jsonb_agg(DISTINCT i.action), '[]'::jsonb)
          FROM core.submission_item i WHERE i.submission_id = s.id) AS actions
  FROM core.submission s
 WHERE s.processed_at IS NOT NULL AND s.processed_at >= %(since)s AND s.processed_at < %(until)s
 ORDER BY s.processed_at, s.id
 LIMIT %(limit)s
"""

NOTES_SQL = """
SELECT n.id, n.author_user_id, n.client, n.origin, n.kind, n.stance, n.title, n.body,
       left(n.pinned_text, %(pin_chars)s) AS pinned_text, length(n.pinned_text) > %(pin_chars)s AS pinned_cut,
       n.topics, n.subject_kind, n.subject_name, n.submission_id, n.created_at, n.updated_at AS t,
       (SELECT coalesce(jsonb_agg(jsonb_build_object('type', k.entity_type, 'id', k.entity_id)
                                  ORDER BY k.entity_type, k.entity_id), '[]'::jsonb)
          FROM core.scouting_note_link k WHERE k.note_id = n.id) AS links
  FROM core.scouting_note n
 WHERE n.status = 'active' AND n.updated_at >= %(since)s AND n.updated_at < %(until)s
 ORDER BY n.updated_at, n.id
 LIMIT %(limit)s
"""

MARKS_SQL = """
SELECT m.id, m.entity_type, m.entity_id, m.author_user_id, m.is_favorite, m.dismissed, m.updated_at AS t,
       CASE m.entity_type
         WHEN 'listing' THEN (SELECT jsonb_build_object('address', l.address_line, 'city', l.city,
                                     'price', l.list_price, 'beds', l.beds, 'baths', l.baths, 'sqft', l.sqft)
                                FROM core.listing l WHERE l.id = m.entity_id)
         WHEN 'place' THEN (SELECT jsonb_build_object('name', p.name, 'category', p.category, 'city', p.city)
                              FROM core.place p WHERE p.id = m.entity_id)
         WHEN 'event' THEN (SELECT jsonb_build_object('title', e.title, 'starts_at', e.starts_at)
                              FROM core.event e WHERE e.id = m.entity_id)
         WHEN 'area' THEN (SELECT jsonb_build_object('name', a.name, 'kind', a.kind)
                             FROM core.area a WHERE a.id = m.entity_id)
         WHEN 'news_item' THEN (SELECT jsonb_build_object('title', x.title)
                                  FROM core.news_item x WHERE x.id = m.entity_id)
       END AS target
  FROM core.note m
 WHERE m.via = 'ui' AND m.deleted_at IS NULL AND (m.is_favorite OR m.dismissed)
   AND m.updated_at >= %(since)s AND m.updated_at < %(until)s
 ORDER BY m.updated_at, m.id
 LIMIT %(limit)s
"""

PERSONS_SQL = "SELECT id, display_name FROM core.plan_person WHERE active ORDER BY id"
TOPICS_SQL = "SELECT key FROM core.note_topic ORDER BY sort, key"

WEEK_ENTRIES_SQL = """
SELECT e.id, e.period_key, e.summary
  FROM core.journal_entry e
 WHERE e.kind = 'daily' AND e.state = 'done' AND e.period_key >= %(first)s AND e.period_key <= %(last)s
 ORDER BY e.period_key
"""

HAS_INPUT_SQL = """
SELECT EXISTS (SELECT 1 FROM core.submission s
                WHERE s.processed_at >= %(since)s AND s.processed_at < %(until)s)
    OR EXISTS (SELECT 1 FROM core.scouting_note n
                WHERE n.status = 'active' AND n.updated_at >= %(since)s AND n.updated_at < %(until)s)
    OR EXISTS (SELECT 1 FROM core.note m
                WHERE m.via = 'ui' AND m.deleted_at IS NULL AND (m.is_favorite OR m.dismissed)
                  AND m.updated_at >= %(since)s AND m.updated_at < %(until)s)
"""

# The profile query is in scout/scout/core/preferences.py (load_active). It reads core.preference_item.
INPUT_QUERIES: tuple[str, ...] = (
    SUBMISSIONS_SQL,
    NOTES_SQL,
    MARKS_SQL,
    PERSONS_SQL,
    TOPICS_SQL,
    WEEK_ENTRIES_SQL,
    HAS_INPUT_SQL,
)


# Input ----------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Person:
    id: int
    name: str

    @property
    def key(self) -> str:
        return f"user:{self.id}"


@dataclass
class JournalInput:
    """The input of one journal request."""

    mode: str
    period_start: datetime
    period_end: datetime
    persons: list[Person]
    topics: list[str]
    submissions: list[dict[str, Any]] = field(default_factory=list)
    notes: list[dict[str, Any]] = field(default_factory=list)
    marks: list[dict[str, Any]] = field(default_factory=list)
    entries: list[dict[str, Any]] = field(default_factory=list)
    profile: list[dict[str, Any]] = field(default_factory=list)
    truncated: bool = False
    # Evidence ids that the entries of a weekly input cite.
    nested_evidence: set[str] = field(default_factory=set)

    @property
    def is_empty(self) -> bool:
        if self.mode == "weekly":
            return not self.entries
        return not (self.submissions or self.notes or self.marks)

    def evidence_ids(self) -> set[str]:
        ids = {r["evidence_id"] for r in (*self.submissions, *self.notes, *self.marks, *self.entries)}
        return ids | self.nested_evidence

    def profile_ids(self) -> set[int]:
        return {int(p["id"]) for p in self.profile}

    def person_ids(self) -> dict[str, int | None]:
        out: dict[str, int | None] = {p.key: p.id for p in self.persons}
        out["both"] = None
        return out

    def counts(self) -> dict[str, int]:
        return {
            "submissions": len(self.submissions),
            "notes": len(self.notes),
            "marks": len(self.marks),
            "entries": len(self.entries),
            "profile": len(self.profile),
        }

    def summary_of_inputs(self) -> dict[str, Any]:
        """Return the evidence ids and counts for core.journal_entry.inputs. No text."""
        return {
            "counts": self.counts(),
            "evidence": sorted(
                (r["evidence_id"] for r in (*self.submissions, *self.notes, *self.marks, *self.entries)),
                key=_evidence_sort_key,
            ),
            "truncated": self.truncated,
        }

    def chip_of(self, evidence_id: str) -> dict[str, Any] | None:
        """Return the record chip of a mark evidence id, or None."""
        for m in self.marks:
            if m["evidence_id"] == evidence_id and m["target_type"] in CHIP_TYPES:
                return {"entity_type": m["target_type"], "entity_id": m["target_id"]}
        return None


def _evidence_sort_key(ev: str) -> tuple[str, int]:
    kind, _, num = ev.partition(":")
    return kind, int(num) if num.isdigit() else 0


def _iso(value: Any) -> Any:
    return value.isoformat() if isinstance(value, datetime | date) else value


async def _rows(conn: AsyncConnection, query: str, params: Mapping[str, Any]) -> list[dict[str, Any]]:
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(query, params)  # type: ignore[arg-type]
        return list(await cur.fetchall())


async def load_persons(conn: AsyncConnection) -> list[Person]:
    return [Person(int(r["id"]), str(r["display_name"])) for r in await _rows(conn, PERSONS_SQL, {})]


async def load_topics(conn: AsyncConnection) -> list[str]:
    return [str(r["key"]) for r in await _rows(conn, TOPICS_SQL, {})]


async def has_new_inputs(conn: AsyncConnection, since: datetime, until: datetime) -> bool:
    """Return True when a submission, a note or a mark of the window exists. A cheap check for the tick."""
    rows = await _rows(conn, HAS_INPUT_SQL, {"since": since, "until": until})
    return bool(rows and next(iter(rows[0].values())))


def _submission(r: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "evidence_id": f"submission:{r['id']}",
        "person": f"user:{r['author_user_id']}",
        "client": r["client"],
        "time": _iso(r["t"]),
        "result": r["state"],
        "item_decisions": r["decisions"] or {},
        "item_actions": r["actions"] or [],
        "summary": r["untrusted_text"],
        "_t": r["t"],
    }


def _note(r: Mapping[str, Any], submission_ids: set[int]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "evidence_id": f"note:{r['id']}",
        "person": f"user:{r['author_user_id']}",
        "client": r["client"],
        "origin": r["origin"],
        "kind": r["kind"],
        "stance": r["stance"],
        "title": r["title"],
        "topics": list(r["topics"] or []),
        "links": r["links"] or [],
        "time": _iso(r["t"]),
        "changed": r["t"] != r["created_at"],
        "_t": r["t"],
    }
    if r["subject_name"]:
        out["subject"] = {"kind": r["subject_kind"], "name": r["subject_name"]}
    sub = r["submission_id"]
    if r["kind"] == "session_summary" and sub is not None and int(sub) in submission_ids:
        # The same text is in the submission. Send it one time only.
        out["body_same_as"] = f"submission:{sub}"
    elif r["body"]:
        out["body"] = r["body"]
    if r["pinned_text"] is not None:
        out["pinned_text"] = r["pinned_text"]
        if r["pinned_cut"]:
            out["pinned_text_cut"] = True
    return out


def _mark(r: Mapping[str, Any]) -> dict[str, Any]:
    # jsonb_build_object gives JSON values only (text, numbers, booleans).
    target = dict(r["target"] or {})
    return {
        "evidence_id": f"mark:{r['id']}",
        "person": f"user:{r['author_user_id']}",
        "mark": "favorite" if r["is_favorite"] else "not_for_us",
        "target_type": r["entity_type"],
        "target_id": int(r["entity_id"]),
        "target": target,
        "time": _iso(r["t"]),
        "_t": r["t"],
    }


async def collect_daily(
    conn: AsyncConnection, since: datetime, until: datetime, *, max_items: int = MAX_INPUT_ITEMS
) -> JournalInput:
    """Collect the inputs of the window [since, until).

    With more than max_items records, the input keeps the oldest max_items. period_end then moves back to
    the time of the first record that did not fit, so the next run reads it.
    """
    params = {"since": since, "until": until, "limit": max_items + 1, "pin_chars": PINNED_TEXT_CHARS}
    subs = [_submission(r) for r in await _rows(conn, SUBMISSIONS_SQL, params)]
    sub_ids = {int(s["evidence_id"].split(":")[1]) for s in subs}
    notes = [_note(r, sub_ids) for r in await _rows(conn, NOTES_SQL, params)]
    marks = [_mark(r) for r in await _rows(conn, MARKS_SQL, params)]
    period_end = until
    truncated = False
    merged = sorted((*subs, *notes, *marks), key=lambda x: (x["_t"], x["evidence_id"]))
    if len(merged) > max_items:
        truncated = True
        cut = merged[max_items]["_t"]
        if any(x["_t"] < cut for x in merged):
            period_end = cut
            keep = {x["evidence_id"] for x in merged if x["_t"] < cut}
        else:
            # Each fetched record has the same time. Keep them all and move on by one microsecond.
            period_end = cut + timedelta(microseconds=1)
            keep = {x["evidence_id"] for x in merged}
        subs = [s for s in subs if s["evidence_id"] in keep]
        notes = [n for n in notes if n["evidence_id"] in keep]
        marks = [m for m in marks if m["evidence_id"] in keep]
        kept_subs = {f"submission:{i}" for i in sub_ids} & keep
        for n in notes:
            ref = n.get("body_same_as")
            if ref and ref not in kept_subs:
                n.pop("body_same_as")
    profile = [i.as_input() for i in await load_active(conn)]
    return JournalInput(
        mode="daily",
        period_start=since,
        period_end=period_end,
        persons=await load_persons(conn),
        topics=await load_topics(conn),
        submissions=subs,
        notes=notes,
        marks=marks,
        profile=profile,
        truncated=truncated,
    )


def week_bounds(day: date) -> tuple[date, date]:
    """Return the Monday and the Sunday of the ISO week of day."""
    monday = day - timedelta(days=day.weekday())
    return monday, monday + timedelta(days=6)


async def collect_weekly(
    conn: AsyncConnection, day: date, period_start: datetime, period_end: datetime
) -> JournalInput:
    """Collect the done daily entries of the ISO week of day."""
    first, last = week_bounds(day)
    rows = await _rows(conn, WEEK_ENTRIES_SQL, {"first": first.isoformat(), "last": last.isoformat()})
    entries = []
    nested: set[str] = set()
    for r in rows:
        summary = r["summary"] or {}
        for name in SUMMARY_LISTS:
            for item in summary.get(name) or []:
                for ev in item.get("evidence") or []:
                    if isinstance(ev, str) and EVIDENCE_RE.match(ev):
                        nested.add(ev)
        entries.append({"evidence_id": f"entry:{r['id']}", "day": r["period_key"], "summary": summary})
    return JournalInput(
        mode="weekly",
        period_start=period_start,
        period_end=period_end,
        persons=await load_persons(conn),
        topics=await load_topics(conn),
        entries=entries,
        nested_evidence=nested,
    )


# Request --------------------------------------------------------------------------------------------------


def escape_json(value: Any) -> str:
    """Return JSON text with each "<", ">" and "&" escaped. The text cannot close or open a tag."""
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def _public(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [{k: v for k, v in r.items() if not k.startswith("_")} for r in rows]


def input_document(inp: JournalInput) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "mode": inp.mode,
        "period": {"start": _iso(inp.period_start), "end": _iso(inp.period_end)},
        "persons": [{"key": p.key, "name": p.name} for p in inp.persons],
    }
    if inp.mode == "weekly":
        doc["entries"] = _public(inp.entries)
    else:
        doc["submissions"] = _public(inp.submissions)
        doc["notes"] = _public(inp.notes)
        doc["marks"] = [{k: v for k, v in m.items() if not k.startswith("_")} for m in inp.marks]
        doc["profile"] = inp.profile
        doc["input_cut"] = inp.truncated
    return doc


def render_input(inp: JournalInput) -> str:
    """Return the user turn: one <journal_input> block with the escaped JSON document."""
    return "<journal_input>\n" + escape_json(input_document(inp)) + "\n</journal_input>"


def output_schema(inp: JournalInput) -> dict[str, Any]:
    """Return the strict JSON schema of the output. The person and topic lists come from the input."""
    person_enum = [p.key for p in inp.persons] + ["both"]
    evidence = {"type": "array", "items": {"type": "string"}}
    item = {
        "type": "object",
        "properties": {
            "person": {"type": "string", "enum": person_enum},
            "text": {"type": "string"},
            "evidence": evidence,
        },
        "required": ["person", "text", "evidence"],
        "additionalProperties": False,
    }
    props: dict[str, Any] = {name: {"type": "array", "items": item} for name in SUMMARY_LISTS}
    required = list(SUMMARY_LISTS)
    if inp.mode == "daily":
        props["preference_updates"] = {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": list(ACTIONS)},
                    "item_id": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
                    "person": {"type": "string", "enum": person_enum},
                    "topic": {"type": "string", "enum": list(inp.topics) or ["other"]},
                    "statement": {"type": "string"},
                    "polarity": {"type": "string", "enum": list(POLARITIES)},
                    "evidence": evidence,
                },
                "required": ["action", "item_id", "person", "topic", "statement", "polarity", "evidence"],
                "additionalProperties": False,
            },
        }
        required.append("preference_updates")
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


def load_system_prompt() -> str:
    return resources.files("scout.ai").joinpath("prompts/journal_system.md").read_text(encoding="utf-8")


def build_request(inp: JournalInput, system_prompt: str | None = None) -> dict[str, Any]:
    """Return the keyword arguments of client.beta.messages.create() for one journal request."""
    return {
        "model": MODEL,
        "max_tokens": MAX_TOKENS,
        "system": system_prompt if system_prompt is not None else load_system_prompt(),
        "messages": [{"role": "user", "content": render_input(inp)}],
        "output_config": {"effort": EFFORT, "format": {"type": "json_schema", "schema": output_schema(inp)}},
        "betas": [FALLBACK_BETA],
        "fallbacks": "default",
    }


def request_chars(request: Mapping[str, Any]) -> int:
    """Return the character count of the request text, for the cost estimate."""
    return len(json.dumps(request, ensure_ascii=False, default=str))


# Response -------------------------------------------------------------------------------------------------


def _get(obj: Any, name: str) -> Any:
    return obj.get(name) if isinstance(obj, Mapping) else getattr(obj, name, None)


def response_model(message: Any) -> str:
    return str(_get(message, "model") or MODEL)[:120]


def parse_response(message: Any) -> dict[str, Any]:
    """Return the JSON object of the response. Raise JournalOutputError when the response is not usable."""
    stop = _get(message, "stop_reason")
    if stop == "refusal":
        raise JournalOutputError("The model refused the journal request (stop_reason refusal).")
    if stop == "max_tokens":
        raise JournalOutputError("The journal output is not complete (stop_reason max_tokens).")
    for block in _get(message, "content") or []:
        if _get(block, "type") == "text":
            try:
                data = json.loads(_get(block, "text") or "")
            except ValueError:
                raise JournalOutputError("The journal output is not valid JSON.") from None
            if not isinstance(data, dict):
                raise JournalOutputError("The journal output is not a JSON object.")
            return data
    raise JournalOutputError("The response has no text block.")


def clean_text(value: Any, limit: int) -> str | None:
    """Return the text with control characters removed and single spaces. None when empty or too long."""
    if not isinstance(value, str):
        return None
    text = unicodedata.normalize("NFC", value)
    text = _CONTROL_RE.sub(" ", text.replace("\n", " ").replace("\r", " ").replace("\t", " "))
    text = re.sub(r" {2,}", " ", text).strip()
    if not text or len(text) > limit:
        return None
    return text


@dataclass
class ValidatedOutput:
    summary: dict[str, list[dict[str, Any]]]
    updates: list[PreferenceUpdate]
    dropped: dict[str, int] = field(default_factory=dict)

    def drop(self, reason: str, n: int = 1) -> None:
        self.dropped[reason] = self.dropped.get(reason, 0) + n


def _evidence(value: Any, allowed: set[str]) -> list[str]:
    out: list[str] = []
    if not isinstance(value, list):
        return out
    for ev in value:
        if isinstance(ev, str) and ev in allowed and ev not in out:
            out.append(ev)
    return out[:MAX_EVIDENCE_PER_ITEM]


def validate_output(raw: Mapping[str, Any], inp: JournalInput) -> ValidatedOutput:
    """Check the output against the input. Keep only the valid items and updates."""
    allowed = inp.evidence_ids()
    persons = inp.person_ids()
    topics = set(inp.topics)
    out = ValidatedOutput({name: [] for name in SUMMARY_LISTS}, [])
    for name in SUMMARY_LISTS:
        items = raw.get(name)
        if not isinstance(items, list):
            out.drop("bad_list")
            continue
        if len(items) > MAX_ITEMS_PER_LIST:
            out.drop("too_many", len(items) - MAX_ITEMS_PER_LIST)
        for item in items[:MAX_ITEMS_PER_LIST]:
            if not isinstance(item, Mapping):
                out.drop("bad_item")
                continue
            person = item.get("person")
            if person not in persons:
                out.drop("bad_person")
                continue
            text = clean_text(item.get("text"), MAX_ITEM_TEXT)
            if text is None:
                out.drop("bad_text")
                continue
            ev = _evidence(item.get("evidence"), allowed)
            if not ev:
                out.drop("no_evidence")
                continue
            out.summary[name].append({"person_user_id": persons[person], "text": text, "evidence": ev})
    if inp.mode != "daily":
        return out
    updates = raw.get("preference_updates")
    if not isinstance(updates, list):
        out.drop("bad_list")
        return out
    if len(updates) > MAX_UPDATES:
        out.drop("too_many_updates", len(updates) - MAX_UPDATES)
    profile_ids = inp.profile_ids()
    for upd in updates[:MAX_UPDATES]:
        if not isinstance(upd, Mapping):
            out.drop("bad_update")
            continue
        ev = _evidence(upd.get("evidence"), allowed)
        if not ev:
            out.drop("update_no_evidence")
            continue
        action = upd.get("action")
        polarity = upd.get("polarity")
        topic = upd.get("topic")
        person = upd.get("person")
        statement = clean_text(upd.get("statement"), MAX_STATEMENT)
        if action not in ACTIONS or polarity not in POLARITIES or person not in persons:
            out.drop("bad_update")
            continue
        if topic not in topics:
            out.drop("bad_topic")
            continue
        if statement is None:
            out.drop("bad_statement")
            continue
        item_id = upd.get("item_id")
        if action == "add":
            item_id = None
        elif not isinstance(item_id, int) or isinstance(item_id, bool) or item_id not in profile_ids:
            out.drop("unknown_item")
            continue
        out.updates.append(
            PreferenceUpdate(
                action=str(action),
                item_id=item_id,
                person_user_id=persons[person],
                topic=str(topic),
                statement=statement,
                polarity=str(polarity),
                evidence=tuple(ev),
            )
        )
    return out


# Journal message ------------------------------------------------------------------------------------------

_HEADINGS = {
    "likes": "Likes",
    "dislikes": "Dislikes",
    "signals": "Signals",
    "open_questions": "Open questions",
}


def _evidence_label(ev: str) -> str:
    kind, _, num = ev.partition(":")
    return f"{kind} {num}"


def render_message(
    summary: Mapping[str, Sequence[Mapping[str, Any]]], inp: JournalInput, title: str
) -> tuple[str, list[dict[str, Any]]]:
    """Return the body and the record chips of the journal post.

    Code writes the frame. The items are AI text.
    """
    names = {p.id: p.name for p in inp.persons}
    lines = [f"**{title}**"]
    chips: list[dict[str, Any]] = []
    empty = True
    for key in SUMMARY_LISTS:
        items = summary.get(key) or []
        if not items:
            continue
        empty = False
        lines += ["", f"**{_HEADINGS[key]}**"]
        for item in items:
            who = names.get(item["person_user_id"], "Both") if item["person_user_id"] else "Both"
            refs = ", ".join(_evidence_label(e) for e in item["evidence"])
            lines.append(f"- {who}: {item['text']} (evidence: {refs})")
            for ev in item["evidence"]:
                chip = inp.chip_of(ev)
                if chip and chip not in chips and len(chips) < MAX_CHIPS:
                    chips.append(chip)
    if empty:
        lines += ["", "No new likes, dislikes, signals or open questions."]
    body = "\n".join(lines)
    if len(body) > MAX_MESSAGE_CHARS:
        body = body[: MAX_MESSAGE_CHARS - 20].rstrip() + "\n\n(The post is cut.)"
    return body, chips
