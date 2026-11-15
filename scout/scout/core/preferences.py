"""Preference profile store (PLAN.md sections 4.5 and 8.2, work package JRN-01).

The profile is the set of active core.preference_item rows that are not hidden.
The journal job changes the profile with apply_updates(). JRN-02 adds the person actions (edit, lock,
reject, undo) in the UI.

Rules of apply_updates():
1. An update needs one or more evidence ids. The caller validates the ids against the journal input.
2. "add" of a statement that an active item has already (same person, topic, polarity and text)
   strengthens that item. No second item starts.
3. "strengthen" adds 1 to the strength (3 at most) and merges the evidence.
4. "weaken" removes 1 from the strength. At strength 1 the item becomes superseded.
5. "supersede" adds the new item and marks the old item superseded by it.
6. The job never changes a locked item. "weaken" or "supersede" of a locked item, or an "add" with the
   opposite polarity on the topic of a locked item, gives one open preference_conflict review item.
   "strengthen" of a locked item changes nothing. A second equal conflict adds no second review item.
7. The database trigger of migration 0890 also refuses each change of a locked item by scout_worker.

The review handler "preference_conflict" applies the proposal when a person accepts the review item.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from scout.core import review
from scout.core.changesets import ChangeSet

POLARITIES = ("likes", "dislikes", "must", "avoid")
ACTIONS = ("add", "strengthen", "weaken", "supersede")
POSITIVE = frozenset({"likes", "must"})
NEGATIVE = frozenset({"dislikes", "avoid"})
MAX_STATEMENT = 200
MAX_EVIDENCE = 50
MAX_STRENGTH = 3
CONFLICT_KIND = "preference_conflict"
CONFLICT_HANDLER = "preference_conflict"
APPLY_CHOICE = review.Choice("apply", "Apply the change")

_SPACE_RE = re.compile(r"\s+")


@dataclass
class PreferenceItem:
    id: int
    person_user_id: int | None
    topic: str
    statement: str
    polarity: str
    strength: int
    evidence: list[str]
    status: str
    locked_by_person: bool

    def as_input(self) -> dict[str, Any]:
        """Return the item for the journal input (no time stamps)."""
        return {
            "id": self.id,
            "person": f"user:{self.person_user_id}" if self.person_user_id else "both",
            "topic": self.topic,
            "statement": self.statement,
            "polarity": self.polarity,
            "strength": self.strength,
            "locked": self.locked_by_person,
        }


@dataclass(frozen=True)
class PreferenceUpdate:
    """One validated update of the journal output."""

    action: str
    item_id: int | None
    person_user_id: int | None
    topic: str
    statement: str
    polarity: str
    evidence: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "item_id": self.item_id,
            "person_user_id": self.person_user_id,
            "topic": self.topic,
            "statement": self.statement,
            "polarity": self.polarity,
            "evidence": list(self.evidence),
        }


@dataclass
class ApplyReport:
    added: list[int] = field(default_factory=list)
    strengthened: list[int] = field(default_factory=list)
    weakened: list[int] = field(default_factory=list)
    superseded: list[int] = field(default_factory=list)
    conflicts: list[int] = field(default_factory=list)
    skipped: dict[str, int] = field(default_factory=dict)

    def skip(self, reason: str) -> None:
        self.skipped[reason] = self.skipped.get(reason, 0) + 1

    def as_dict(self) -> dict[str, Any]:
        return {
            "added": self.added,
            "strengthened": self.strengthened,
            "weakened": self.weakened,
            "superseded": self.superseded,
            "conflicts": self.conflicts,
            "skipped": self.skipped,
        }


def normalize(text: str) -> str:
    """Return the text in lower case with single spaces and no end punctuation. For the duplicate check."""
    return _SPACE_RE.sub(" ", text).strip().rstrip(".!").lower()


def opposite(a: str, b: str) -> bool:
    """Return True when one polarity is positive and the other is negative."""
    return (a in POSITIVE and b in NEGATIVE) or (a in NEGATIVE and b in POSITIVE)


def merge_evidence(old: Iterable[str], new: Iterable[str]) -> list[str]:
    """Return the old ids plus the new ids, without repeats, newest last, 50 or fewer."""
    out: list[str] = []
    for ev in [*old, *new]:
        if ev in out:
            out.remove(ev)
        out.append(ev)
    return out[-MAX_EVIDENCE:]


_ACTIVE_SQL = """
SELECT id, person_user_id, topic, statement, polarity, strength, evidence, status, locked_by_person
  FROM core.preference_item
 WHERE status = 'active' AND hidden_at IS NULL
 ORDER BY id
"""


async def load_active(conn: AsyncConnection, *, for_update: bool = False) -> list[PreferenceItem]:
    """Return the active items of the profile that are not hidden, oldest first."""
    q = _ACTIVE_SQL + (" FOR UPDATE" if for_update else "")
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(q)  # type: ignore[arg-type]
        rows = await cur.fetchall()
    return [PreferenceItem(**{**r, "evidence": list(r["evidence"] or [])}) for r in rows]


def _same_person(a: int | None, b: int | None) -> bool:
    # An item of both persons (null) touches the items of each person.
    return a is None or b is None or a == b


async def _open_conflict_exists(conn: AsyncConnection, item_id: int, upd: PreferenceUpdate) -> bool:
    cur = await conn.execute(
        """
        SELECT 1 FROM ops.review_item
         WHERE kind = %s AND state = 'open' AND refs->>'item_id' = %s
           AND refs->'proposal'->>'action' = %s AND refs->'proposal'->>'statement' = %s
         LIMIT 1
        """,
        (CONFLICT_KIND, str(item_id), upd.action, upd.statement),
    )
    return await cur.fetchone() is not None


async def _conflict(
    conn: AsyncConnection,
    item: PreferenceItem,
    upd: PreferenceUpdate,
    journal_entry_id: int,
    report: ApplyReport,
) -> None:
    if await _open_conflict_exists(conn, item.id, upd):
        report.skip("conflict_open")
        return
    proposal = upd.as_dict()
    proposal["item_id"] = item.id
    # The summary holds only typed values. The AI statement stays in refs (core/review.py rule 5).
    summary = (
        f"The Scouting journal suggests a change ({upd.action}) to the locked profile item {item.id} "
        f"(topic {item.topic}). Compare the texts. Accept applies the change. Reject keeps the item."
    )
    rid = await review.create(
        conn,
        CONFLICT_KIND,
        summary,
        {
            "handler": CONFLICT_HANDLER,
            "item_id": item.id,
            "journal_entry_id": journal_entry_id,
            "current": {"statement": item.statement, "polarity": item.polarity, "strength": item.strength},
            "proposal": proposal,
        },
    )
    report.conflicts.append(rid)


async def _insert(
    conn: AsyncConnection, upd: PreferenceUpdate, strength: int, journal_entry_id: int, actor: str
) -> int:
    cur = await conn.execute(
        """
        INSERT INTO core.preference_item (person_user_id, topic, statement, polarity, strength, evidence,
                                          journal_entry_id, created_by, updated_by)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING id
        """,
        (
            upd.person_user_id,
            upd.topic,
            upd.statement,
            upd.polarity,
            strength,
            Jsonb(merge_evidence([], upd.evidence)),
            journal_entry_id,
            actor,
            actor,
        ),
    )
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def _strengthen(
    conn: AsyncConnection, item: PreferenceItem, evidence: Sequence[str], actor: str
) -> None:
    item.strength = min(MAX_STRENGTH, item.strength + 1)
    item.evidence = merge_evidence(item.evidence, evidence)
    await conn.execute(
        """
        UPDATE core.preference_item
           SET strength = %s, evidence = %s, last_seen_at = greatest(now(), first_seen_at), updated_by = %s
         WHERE id = %s
        """,
        (item.strength, Jsonb(item.evidence), actor, item.id),
    )


async def apply_updates(
    conn: AsyncConnection, updates: Sequence[PreferenceUpdate], *, journal_entry_id: int, actor: str
) -> ApplyReport:
    """Apply the updates of one journal entry. Use the transaction of the caller."""
    report = ApplyReport()
    items = {i.id: i for i in await load_active(conn, for_update=True)}
    for upd in updates:
        if not upd.evidence:
            report.skip("no_evidence")
            continue
        if upd.action not in ACTIONS or upd.polarity not in POLARITIES:
            report.skip("bad_update")
            continue
        if upd.action == "add":
            await _apply_add(conn, items, upd, journal_entry_id, actor, report)
            continue
        item = items.get(upd.item_id or 0)
        if item is None or item.status != "active":
            report.skip("unknown_item")
            continue
        if item.locked_by_person:
            if upd.action == "strengthen":
                report.skip("locked")
            else:
                await _conflict(conn, item, upd, journal_entry_id, report)
            continue
        if upd.action == "strengthen":
            await _strengthen(conn, item, upd.evidence, actor)
            report.strengthened.append(item.id)
        elif upd.action == "weaken":
            if item.strength > 1:
                item.strength -= 1
                await conn.execute(
                    "UPDATE core.preference_item SET strength = %s, updated_by = %s WHERE id = %s",
                    (item.strength, actor, item.id),
                )
            else:
                item.status = "superseded"
                await conn.execute(
                    "UPDATE core.preference_item SET status = 'superseded', updated_by = %s WHERE id = %s",
                    (actor, item.id),
                )
                del items[item.id]
            report.weakened.append(item.id)
        else:
            new_id = await _insert(conn, upd, item.strength, journal_entry_id, actor)
            await conn.execute(
                """
                UPDATE core.preference_item SET status = 'superseded', superseded_by_id = %s, updated_by = %s
                 WHERE id = %s
                """,
                (new_id, actor, item.id),
            )
            del items[item.id]
            items[new_id] = PreferenceItem(
                new_id,
                upd.person_user_id,
                upd.topic,
                upd.statement,
                upd.polarity,
                item.strength,
                list(upd.evidence),
                "active",
                False,
            )
            report.superseded.append(item.id)
            report.added.append(new_id)
    return report


async def _apply_add(
    conn: AsyncConnection,
    items: dict[int, PreferenceItem],
    upd: PreferenceUpdate,
    journal_entry_id: int,
    actor: str,
    report: ApplyReport,
) -> None:
    key = normalize(upd.statement)
    for item in items.values():
        if (
            item.person_user_id == upd.person_user_id
            and item.topic == upd.topic
            and item.polarity == upd.polarity
            and normalize(item.statement) == key
        ):
            if item.locked_by_person:
                report.skip("locked")
            else:
                await _strengthen(conn, item, upd.evidence, actor)
                report.strengthened.append(item.id)
            return
    for item in items.values():
        if (
            item.locked_by_person
            and item.topic == upd.topic
            and _same_person(item.person_user_id, upd.person_user_id)
            and opposite(item.polarity, upd.polarity)
        ):
            await _conflict(conn, item, upd, journal_entry_id, report)
            return
    new_id = await _insert(conn, upd, 1, journal_entry_id, actor)
    items[new_id] = PreferenceItem(
        new_id,
        upd.person_user_id,
        upd.topic,
        upd.statement,
        upd.polarity,
        1,
        list(upd.evidence),
        "active",
        False,
    )
    report.added.append(new_id)


# Review handler: preference_conflict ---------------------------------------------------------------------


async def _accept_conflict(cs: ChangeSet, item: review.ReviewItem, choice: str) -> None:
    """Apply the proposal of a preference_conflict item.

    A person accepted the item. So the lock of the profile item does not stop the change.
    """
    refs = item.refs if isinstance(item.refs, dict) else {}
    target = refs.get("item_id")
    proposal = refs.get("proposal")
    if not isinstance(target, int) or isinstance(target, bool) or not isinstance(proposal, dict):
        raise review.ReviewInputError("The review item has no valid profile item and proposal.")
    action = proposal.get("action")
    cur = await cs.conn.execute(
        "SELECT status, strength FROM core.preference_item WHERE id = %s AND hidden_at IS NULL FOR UPDATE",
        (target,),
    )
    row = await cur.fetchone()
    if row is None or row[0] != "active":
        raise review.ReviewInputError(
            f"The profile item {target} is not active now. Reject this review item."
        )
    strength = int(row[1])
    if action == "weaken":
        if strength > 1:
            await cs.update("core.preference_item", {"id": target}, {"strength": strength - 1}, lock=False)
        else:
            await cs.update("core.preference_item", {"id": target}, {"status": "superseded"}, lock=False)
        return
    if action not in ("supersede", "add"):
        raise review.ReviewInputError("The proposal of the review item has no known action.")
    statement = proposal.get("statement")
    polarity = proposal.get("polarity")
    topic = proposal.get("topic")
    evidence = proposal.get("evidence")
    person = proposal.get("person_user_id")
    if (
        not isinstance(statement, str)
        or not 1 <= len(statement.strip()) <= MAX_STATEMENT
        or polarity not in POLARITIES
        or not isinstance(topic, str)
        or not isinstance(evidence, list)
        or not (person is None or (isinstance(person, int) and not isinstance(person, bool)))
    ):
        raise review.ReviewInputError("The proposal of the review item is not valid.")
    new = await cs.insert(
        "core.preference_item",
        {
            "person_user_id": person,
            "topic": topic,
            "statement": statement.strip(),
            "polarity": polarity,
            "strength": strength,
            "evidence": merge_evidence([], [str(e) for e in evidence]),
            "journal_entry_id": refs.get("journal_entry_id"),
        },
    )
    await cs.update(
        "core.preference_item",
        {"id": target},
        {"status": "superseded", "superseded_by_id": new["id"]},
        lock=False,
    )


review.register_handler(
    CONFLICT_HANDLER,
    review.ReviewHandler(
        apply=_accept_conflict,
        choices=(APPLY_CHOICE,),
        description="Apply the journal proposal to a locked profile item. Reject keeps the item.",
    ),
)
