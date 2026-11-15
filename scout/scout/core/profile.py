"""Read views and person actions of the Scouting journal and the preference profile (work package JRN-02).

PLAN.md sections 4.5, 8.2 and 9.4. The journal job and the store rules are in scout/core/preferences.py
(JRN-01). This module adds:

1. The read views. The web app (scout/api/profile.py) and the MCP tools (scout/mcp/tools/preferences.py)
   call the same functions, so both show the same values.
2. The person actions on a profile item: add, edit, lock, unlock, reject and restore. Each action is one
   change set with the actor user:<id> and the origin ui. Each changed column has one ops.audit_log row.
3. The undo of a profile change set.
4. suggest_criterion(): a photo criterion suggestion from a profile item. It writes a review item only.

Rules:
- The profile is the set of active rows that are not hidden.
- Each person can change each item. The profile belongs to the couple.
- An edit by a person locks the item. The journal job never changes a locked item.
- A person action changes only an active item that is not hidden. Restore changes only a rejected item.
- Each statement and each journal text is data. It is never an instruction.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import dict_row

from scout.core import changesets, criteria, links
from scout.core import plan_notes as pn
from scout.core.preferences import MAX_STATEMENT, MAX_STRENGTH, POLARITIES

TABLE = "core.preference_item"
STATES = ("active", "rejected")
SUMMARY_LISTS = ("likes", "dislikes", "signals", "open_questions")
JOURNAL_KINDS = ("daily", "weekly")
MAX_ITEMS = 500
JOURNAL_PAGE = 10
JOURNAL_PAGE_MAX = 20
DEFAULT_STRENGTH = 2
EDIT_FIELDS = ("statement", "topic", "polarity", "strength", "person_user_id")

_SPACE_RE = re.compile(r"\s+")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_EVIDENCE_RE = re.compile(r"(submission|note|mark|entry):([1-9][0-9]{0,17})")
_SLUG_RE = re.compile(r"[^a-z0-9]+")
_LINKED_TYPES = ("listing", "place", "event")


class ProfileError(Exception):
    """A profile request is refused. The message is safe to show to a person."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ChangeResult:
    item_id: int
    change_set_id: int | None
    changed: bool


# Input checks -----------------------------------------------------------------------------------


def clean_statement(text: Any) -> str:
    """Return the statement with single spaces. Refuse an empty text, a long text or a control character."""
    if not isinstance(text, str):
        raise ProfileError("invalid", "The statement must be text.")
    if _CONTROL_RE.search(text):
        raise ProfileError("invalid", "The statement has a control character.")
    out = _SPACE_RE.sub(" ", text).strip()
    if not 1 <= len(out) <= MAX_STATEMENT:
        raise ProfileError("invalid", f"The statement must have 1 to {MAX_STATEMENT} characters.")
    return out


def check_polarity(value: Any) -> str:
    if value not in POLARITIES:
        raise ProfileError("invalid", "The polarity must be likes, dislikes, must or avoid.")
    return str(value)


def check_strength(value: Any) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= MAX_STRENGTH:
        raise ProfileError("invalid", f"The strength must be a number from 1 to {MAX_STRENGTH}.")
    return value


def parse_evidence_id(evidence_id: Any) -> tuple[str, int] | None:
    """Return (type, id) of an evidence id such as note:12. Return None for another text."""
    if not isinstance(evidence_id, str):
        return None
    m = _EVIDENCE_RE.fullmatch(evidence_id)
    return (m.group(1), int(m.group(2))) if m else None


def criterion_key(label: str, item_id: int) -> str:
    """Return a criterion key for a suggestion from a profile item. The item id makes the key unique."""
    slug = _SLUG_RE.sub("_", label.lower()).strip("_")[:40].strip("_")
    if not slug or not slug[0].isalpha():
        slug = f"pref_{slug}".strip("_")
    return f"{slug}_p{item_id}"[:60]


# Lookups ----------------------------------------------------------------------------------------


async def persons(conn: AsyncConnection) -> list[dict[str, Any]]:
    """Return the two persons: id and name."""
    rows = await pn.fetch_dicts(conn, "SELECT id, display_name FROM core.plan_person ORDER BY id", ())
    return [{"id": int(r["id"]), "name": r["display_name"]} for r in rows]


async def topics(conn: AsyncConnection) -> list[dict[str, Any]]:
    """Return the topic keys with their labels, in the UI order."""
    return await pn.fetch_dicts(conn, "SELECT key, label FROM core.note_topic ORDER BY sort, key", ())


def _actor_label(actor: str | None, names: Mapping[int, str]) -> str | None:
    if not actor:
        return None
    kind, _, rest = actor.partition(":")
    if kind == "journal":
        return "Scouting journal"
    if kind == "user" and rest.isdigit():
        return names.get(int(rest), "Person")
    if kind == "migration":
        return "Scout"
    return "Scout AI" if kind == "ai" else actor


# Evidence ---------------------------------------------------------------------------------------


async def resolve_evidence(
    conn: AsyncConnection, origin: str, evidence_ids: Iterable[Any]
) -> dict[str, dict[str, Any]]:
    """Return the view of each evidence id: type, record id, label and scout_url.

    A record that does not exist has no scout_url. A text that is not an evidence id has the type unknown.
    """
    out: dict[str, dict[str, Any]] = {}
    by_type: dict[str, set[int]] = {}
    for ev in evidence_ids:
        key = ev if isinstance(ev, str) else str(ev)
        if key in out:
            continue
        parsed = parse_evidence_id(ev)
        if parsed is None:
            out[key] = {"id": key, "type": "unknown", "record_id": None, "label": key[:80], "scout_url": None}
            continue
        etype, rid = parsed
        by_type.setdefault(etype, set()).add(rid)
        out[key] = {
            "id": key,
            "type": etype,
            "record_id": rid,
            "label": f"{_TYPE_LABEL[etype]} {rid} (not found)",
            "scout_url": None,
        }

    def ids(etype: str) -> list[int]:
        return sorted(by_type.get(etype, ()))

    if ids("note"):
        rows = await pn.fetch_dicts(
            conn, "SELECT id, title FROM core.scouting_note WHERE id = ANY(%s)", (ids("note"),)
        )
        for r in rows:
            view = out[f"note:{r['id']}"]
            view["label"] = r["title"] or f"Note {r['id']}"
            view["scout_url"] = links.note_url(int(r["id"]), origin)
    if ids("submission"):
        rows = await pn.fetch_dicts(
            conn, "SELECT id FROM core.submission WHERE id = ANY(%s)", (ids("submission"),)
        )
        for r in rows:
            view = out[f"submission:{r['id']}"]
            view["label"] = f"Conversation summary {r['id']}"
            view["scout_url"] = links.submission_url(int(r["id"]), origin)
    if ids("entry"):
        rows = await pn.fetch_dicts(
            conn, "SELECT id, period_key FROM core.journal_entry WHERE id = ANY(%s)", (ids("entry"),)
        )
        for r in rows:
            view = out[f"entry:{r['id']}"]
            view["label"] = f"Journal {r['period_key']}"
            view["scout_url"] = links.journal_url(int(r["id"]), origin)
    if ids("mark"):
        rows = await pn.fetch_dicts(
            conn,
            "SELECT id, entity_type, entity_id, is_favorite, dismissed FROM core.note WHERE id = ANY(%s)",
            (ids("mark"),),
        )
        pairs = [(r["entity_type"], int(r["entity_id"])) for r in rows if r["entity_type"] in _NAMED_TYPES]
        names = await pn.record_names(conn, pairs) if pairs else {}
        for r in rows:
            view = out[f"mark:{r['id']}"]
            etype, eid = r["entity_type"], int(r["entity_id"])
            what = "Favorite" if r["is_favorite"] else "Not for us" if r["dismissed"] else "Mark"
            view["label"] = f"{what}: {names.get((etype, eid)) or f'{etype} {eid}'}"
            if etype in _LINKED_TYPES:
                view["scout_url"] = links.record_url(etype, eid, origin)
    return out


_TYPE_LABEL = {"note": "Note", "submission": "Conversation summary", "mark": "Mark", "entry": "Journal entry"}
_NAMED_TYPES = ("area", "listing", "place", "event")


# Profile views ----------------------------------------------------------------------------------

_ITEM_SQL = """
SELECT i.id, i.person_user_id, i.topic, t.label AS topic_label, i.statement, i.polarity, i.strength,
       i.evidence, i.status, i.locked_by_person, i.journal_entry_id, i.first_seen_at, i.last_seen_at,
       i.updated_at, i.updated_by, i.created_by
  FROM core.preference_item i
  JOIN core.note_topic t ON t.key = i.topic
 WHERE i.hidden_at IS NULL
   AND {where}
 ORDER BY (i.person_user_id IS NOT NULL), i.person_user_id, t.sort, i.topic, i.strength DESC, i.id
 LIMIT %(limit)s OFFSET %(offset)s
"""


async def _item_views(conn: AsyncConnection, origin: str, rows: Sequence[Mapping[str, Any]]) -> list[dict]:
    names = {p["id"]: p["name"] for p in await persons(conn)}
    evidence = await resolve_evidence(conn, origin, [e for r in rows for e in (r["evidence"] or [])])
    out = []
    for r in rows:
        person = r["person_user_id"]
        out.append(
            {
                "preference_id": int(r["id"]),
                "person_user_id": person,
                "person": names.get(person, "Person") if person is not None else "both",
                "topic": r["topic"],
                "topic_label": r["topic_label"],
                "statement": r["statement"],
                "polarity": r["polarity"],
                "strength": int(r["strength"]),
                "locked": bool(r["locked_by_person"]),
                "status": r["status"],
                "source": "person" if str(r["created_by"] or "").startswith("user:") else "journal",
                "journal_entry_id": r["journal_entry_id"],
                "evidence": [evidence[e if isinstance(e, str) else str(e)] for e in (r["evidence"] or [])],
                "first_seen_at": r["first_seen_at"].isoformat(),
                "last_seen_at": r["last_seen_at"].isoformat(),
                "updated_at": r["updated_at"].isoformat(),
                "changed_by": _actor_label(r["updated_by"], names),
            }
        )
    return out


async def list_items(
    conn: AsyncConnection,
    origin: str,
    *,
    state: str = "active",
    person_ids: Sequence[int] | None = None,
    shared: bool = True,
    topic_keys: Sequence[str] | None = None,
    limit: int = MAX_ITEMS,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], bool]:
    """Return one page of profile items and True when more items exist.

    The order is: the shared items, then the items of each person. Inside a person: topic, then strength.
    person_ids None gives the items of each person. shared False leaves out the items of both persons.
    """
    if state not in STATES:
        raise ProfileError("invalid", "The state must be active or rejected.")
    limit = max(1, min(int(limit), MAX_ITEMS))
    where = ["i.status = %(state)s"]
    params: dict[str, Any] = {"state": state, "limit": limit + 1, "offset": max(0, int(offset))}
    if person_ids is not None:
        params["pids"] = [int(p) for p in person_ids]
        clause = "i.person_user_id = ANY(%(pids)s)"
        where.append(f"({clause} OR i.person_user_id IS NULL)" if shared else clause)
    elif not shared:
        where.append("i.person_user_id IS NOT NULL")
    if topic_keys:
        params["topics"] = list(topic_keys)
        where.append("i.topic = ANY(%(topics)s)")
    # Each part of where is a constant of this function. Values are bound.
    query = _ITEM_SQL.format(where=" AND ".join(where))
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(query, params)  # type: ignore[arg-type]
        rows = await cur.fetchall()
    more = len(rows) > limit
    return await _item_views(conn, origin, rows[:limit]), more


async def get_items(conn: AsyncConnection, origin: str, item_ids: Sequence[int]) -> list[dict[str, Any]]:
    """Return the views of the given items that are not hidden, in each state."""
    if not item_ids:
        return []
    query = _ITEM_SQL.format(where="i.id = ANY(%(ids)s)")
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(  # type: ignore[arg-type]
            query, {"ids": [int(i) for i in item_ids], "limit": MAX_ITEMS, "offset": 0}
        )
        rows = await cur.fetchall()
    return await _item_views(conn, origin, rows)


async def get_item(conn: AsyncConnection, origin: str, item_id: int) -> dict[str, Any]:
    found = await get_items(conn, origin, [item_id])
    if not found:
        raise ProfileError("item_not_found", f"The profile item {item_id} does not exist.")
    return found[0]


# Journal views ----------------------------------------------------------------------------------

_ENTRY_SQL = """
SELECT e.id, e.kind, e.period_key, e.period_start, e.period_end, e.model, e.summary, e.stats,
       e.message_id, m.thread_id, e.created_at
  FROM core.journal_entry e
  LEFT JOIN core.chat_message m ON m.id = e.message_id
 WHERE e.state = 'done' AND (%(kind)s::text IS NULL OR e.kind = %(kind)s)
 ORDER BY e.period_end DESC, e.id DESC
 LIMIT %(limit)s OFFSET %(offset)s
"""
_CHANGE_KEYS = ("added", "strengthened", "weakened", "superseded", "conflicts")


def _summary_items(summary: Any, name: str) -> list[Mapping[str, Any]]:
    items = summary.get(name) if isinstance(summary, Mapping) else None
    return [i for i in items if isinstance(i, Mapping)] if isinstance(items, list) else []


def _profile_changes(stats: Any) -> dict[str, int]:
    applied = stats.get("profile") if isinstance(stats, Mapping) else None
    out = {}
    for key in _CHANGE_KEYS:
        value = applied.get(key) if isinstance(applied, Mapping) else None
        out[key] = len(value) if isinstance(value, list) else 0
    return out


async def list_entries(
    conn: AsyncConnection, origin: str, *, kind: str | None = None, limit: int = JOURNAL_PAGE, offset: int = 0
) -> tuple[list[dict[str, Any]], bool]:
    """Return one page of done journal entries, newest first, and True when more entries exist.

    Each summary item has the person, the text and the evidence with links. A failed entry is not returned.
    """
    if kind is not None and kind not in JOURNAL_KINDS:
        raise ProfileError("invalid", "The kind must be daily or weekly.")
    limit = max(1, min(int(limit), JOURNAL_PAGE_MAX))
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(_ENTRY_SQL, {"kind": kind, "limit": limit + 1, "offset": max(0, int(offset))})
        rows = await cur.fetchall()
    more = len(rows) > limit
    rows = rows[:limit]
    names = {p["id"]: p["name"] for p in await persons(conn)}
    wanted = [
        e
        for r in rows
        for name in SUMMARY_LISTS
        for item in _summary_items(r["summary"], name)
        for e in (item.get("evidence") if isinstance(item.get("evidence"), list) else [])
    ]
    evidence = await resolve_evidence(conn, origin, wanted)
    out = []
    for r in rows:
        view: dict[str, Any] = {
            "entry_id": int(r["id"]),
            "kind": r["kind"],
            "period_key": r["period_key"],
            "period_start": r["period_start"].isoformat(),
            "period_end": r["period_end"].isoformat(),
            "created_at": r["created_at"].isoformat(),
            "model": r["model"],
            "message_id": r["message_id"],
            "thread_id": r["thread_id"],
        }
        for name in SUMMARY_LISTS:
            view[name] = []
            for item in _summary_items(r["summary"], name):
                person = item.get("person_user_id")
                ids = item.get("evidence") if isinstance(item.get("evidence"), list) else []
                view[name].append(
                    {
                        "person_user_id": person,
                        "person": names.get(person, "Person") if person is not None else "both",
                        "text": str(item.get("text") or ""),
                        "evidence": [evidence[e if isinstance(e, str) else str(e)] for e in ids],
                    }
                )
        view["profile_changes"] = _profile_changes(r["stats"])
        view["scout_url"] = links.journal_url(int(r["id"]), origin)
        out.append(view)
    return out, more


async def journal_thread_id(conn: AsyncConnection) -> int | None:
    cur = await conn.execute("SELECT id FROM core.chat_thread WHERE kind = 'journal' ORDER BY id LIMIT 1")
    row = await cur.fetchone()
    return int(row[0]) if row else None


# Person actions ---------------------------------------------------------------------------------


async def _check_topic(conn: AsyncConnection, topic: Any) -> str:
    if isinstance(topic, str):
        cur = await conn.execute("SELECT 1 FROM core.note_topic WHERE key = %s", (topic,))
        if await cur.fetchone() is not None:
            return topic
    raise ProfileError("invalid", "The topic is not a known topic key.")


async def _check_person(conn: AsyncConnection, person_user_id: Any) -> int | None:
    if person_user_id is None:
        return None
    if isinstance(person_user_id, int) and not isinstance(person_user_id, bool):
        cur = await conn.execute("SELECT 1 FROM core.plan_person WHERE id = %s", (person_user_id,))
        if await cur.fetchone() is not None:
            return person_user_id
    raise ProfileError("invalid", "The person must be one of the two persons, or empty for both.")


async def _lock_item(conn: AsyncConnection, item_id: int, *, want: str = "active") -> None:
    """Lock the row of the item. Refuse a hidden item and an item with another state."""
    cur = await conn.execute(
        "SELECT status FROM core.preference_item WHERE id = %s AND hidden_at IS NULL FOR UPDATE", (item_id,)
    )
    row = await cur.fetchone()
    if row is None:
        raise ProfileError("item_not_found", f"The profile item {item_id} does not exist.")
    if row[0] != want:
        code = "not_active" if want == "active" else "not_rejected"
        raise ProfileError(
            code, f"The profile item {item_id} is {row[0]}. Only a {want} item can change here."
        )


async def _update(
    conn: AsyncConnection,
    user_id: int,
    item_id: int,
    values: Mapping[str, Any],
    *,
    route: str,
    want: str = "active",
) -> ChangeResult:
    async with conn.transaction():
        await _lock_item(conn, item_id, want=want)
        cs = changesets.create(conn, changesets.user_actor(user_id), "ui", route=route)
        changed = await cs.update(TABLE, {"id": item_id}, values, lock=False)
    return ChangeResult(item_id, cs.id, bool(changed))


async def add_item(
    conn: AsyncConnection,
    user_id: int,
    *,
    statement: Any,
    topic: Any,
    polarity: Any,
    strength: Any = DEFAULT_STRENGTH,
    person_user_id: Any = None,
    route: str = "profile.add",
) -> ChangeResult:
    """Add a profile item that a person wrote. The item is locked, so the journal job cannot change it."""
    values = {
        "statement": clean_statement(statement),
        "polarity": check_polarity(polarity),
        "strength": check_strength(strength),
        "locked_by_person": True,
    }
    async with conn.transaction():
        values["topic"] = await _check_topic(conn, topic)
        values["person_user_id"] = await _check_person(conn, person_user_id)
        cs = changesets.create(conn, changesets.user_actor(user_id), "ui", route=route)
        key = await cs.insert(TABLE, values)
    return ChangeResult(int(key["id"]), cs.id, True)


async def edit_item(
    conn: AsyncConnection,
    user_id: int,
    item_id: int,
    changes: Mapping[str, Any],
    *,
    route: str = "profile.edit",
) -> ChangeResult:
    """Change fields of an active item. A real change also locks the item."""
    unknown = sorted(set(changes) - set(EDIT_FIELDS))
    if unknown or not changes:
        raise ProfileError("invalid", "Give one or more of: " + ", ".join(EDIT_FIELDS) + ".")
    values: dict[str, Any] = {}
    if "statement" in changes:
        values["statement"] = clean_statement(changes["statement"])
    if "polarity" in changes:
        values["polarity"] = check_polarity(changes["polarity"])
    if "strength" in changes:
        values["strength"] = check_strength(changes["strength"])
    async with conn.transaction():
        await _lock_item(conn, item_id)
        if "topic" in changes:
            values["topic"] = await _check_topic(conn, changes["topic"])
        if "person_user_id" in changes:
            values["person_user_id"] = await _check_person(conn, changes["person_user_id"])
        cs = changesets.create(conn, changesets.user_actor(user_id), "ui", route=route)
        changed = await cs.update(TABLE, {"id": item_id}, values, lock=False)
        if changed:
            # The lock is in the same change set. One undo restores the values and the lock state.
            await cs.update(TABLE, {"id": item_id}, {"locked_by_person": True}, lock=False)
    return ChangeResult(item_id, cs.id, bool(changed))


async def set_locked(
    conn: AsyncConnection, user_id: int, item_id: int, locked: bool, *, route: str = "profile.lock"
) -> ChangeResult:
    """Lock or unlock an active item."""
    return await _update(conn, user_id, item_id, {"locked_by_person": bool(locked)}, route=route)


async def reject_item(
    conn: AsyncConnection, user_id: int, item_id: int, *, route: str = "profile.reject"
) -> ChangeResult:
    """Reject an active item. The item leaves the profile. The row stays."""
    return await _update(conn, user_id, item_id, {"status": "rejected"}, route=route)


async def restore_item(
    conn: AsyncConnection, user_id: int, item_id: int, *, route: str = "profile.restore"
) -> ChangeResult:
    """Make a rejected item active again."""
    return await _update(conn, user_id, item_id, {"status": "active"}, route=route, want="rejected")


async def undo_change(
    conn: AsyncConnection, user_id: int, change_set_id: int
) -> tuple[changesets.UndoResult, list[int]]:
    """Undo one change set of the profile. Return the undo result and the ids of the changed items.

    The function refuses a change set that changed another table. The general undo route handles those.
    Each person can undo each profile change, because the profile belongs to the couple.
    """
    async with conn.transaction():
        cur = await conn.execute(
            "SELECT DISTINCT table_name, row_id FROM ops.audit_log"
            " WHERE change_set_id = %s AND action IN ('insert', 'update', 'hide', 'unhide')",
            (change_set_id,),
        )
        rows = await cur.fetchall()
        if not rows:
            if await changesets.get_change_set(conn, change_set_id) is None:
                raise changesets.ChangeSetNotFound(f"The change set {change_set_id} does not exist.")
            raise ProfileError("change_not_profile", "This change set has no profile change.")
        if any(r[0] != TABLE for r in rows):
            raise ProfileError(
                "change_not_profile",
                "This change set changes other data. Use Data, Recent changes for the undo.",
            )
        result = await changesets.undo(
            conn, change_set_id, changesets.user_actor(user_id), channel="ui", route="profile.undo"
        )
    return result, sorted({int(r[1]) for r in rows})


# Criterion suggestion ---------------------------------------------------------------------------


async def suggest_criterion(
    conn: AsyncConnection,
    user_id: int,
    item_id: int,
    search_id: int,
    *,
    where_visible: str,
    label: str | None = None,
    definition: str | None = None,
    importance: str | None = None,
) -> tuple[int, bool]:
    """Suggest a photo criterion from a profile item. Return the review item id and True when it is new.

    The function writes one open criterion_suggestion review item. It never changes core.photo_criterion.
    Only an accept in the review list adds the criterion, through the criteria service (AG-2).
    """
    async with conn.transaction():
        cur = await conn.execute(
            "SELECT statement, polarity, status FROM core.preference_item"
            " WHERE id = %s AND hidden_at IS NULL FOR SHARE",
            (item_id,),
        )
        row = await cur.fetchone()
        if row is None:
            raise ProfileError("item_not_found", f"The profile item {item_id} does not exist.")
        if row[2] != "active":
            raise ProfileError("not_active", f"The profile item {item_id} is {row[2]}.")
        statement, polarity = str(row[0]), str(row[1])
        cur = await conn.execute("SELECT 1 FROM core.saved_search WHERE id = %s", (search_id,))
        if await cur.fetchone() is None:
            raise ProfileError("search_not_found", f"The saved search {search_id} does not exist.")
        cur = await conn.execute(
            "SELECT id FROM ops.review_item WHERE kind = %s AND state = 'open'"
            " AND refs->>'preference_item_id' = %s AND refs->>'saved_search_id' = %s ORDER BY id LIMIT 1",
            (criteria.SUGGESTION_KIND, str(item_id), str(search_id)),
        )
        found = await cur.fetchone()
        if found is not None:
            return int(found[0]), False
        text = (label or "").strip() or statement[:60].strip()
        criterion = {
            "key": criterion_key(text, item_id),
            "label": text,
            "definition": (definition or "").strip() or statement,
            "importance": importance or ("must" if polarity in ("must", "avoid") else "nice"),
            "where_visible": where_visible,
        }
        review_id = await criteria.suggest(
            conn,
            search_id,
            "add",
            criterion=criterion,
            extra_refs={"preference_item_id": item_id, "requested_by": changesets.user_actor(user_id)},
        )
    return review_id, True
