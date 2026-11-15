"""Review list: create, accept and reject review items, with a handler registry.

PLAN.md sections 4.4 and 7.4.

A review item holds a change that a person must decide. The code that creates the item puts the data
of the change into refs. The handler of the item applies the change when a person accepts it.

Handler lookup:
1. refs["handler"], when it is a text. Example: "submission_item" (SUB-01).
2. Else the kind of the item. Example: "unreviewed_record".

Rules:
1. Only an open item can be accepted or rejected. A second decision is refused.
2. Accept runs the handler in one transaction with the state change. The handler writes through one change
   set with the actor user:<id> and the origin ui. An error in the handler rolls back the full accept.
3. A handler can offer more than one choice, for example "Start house research" and
   "Request area report" (PLAN.md section 7.4). The person picks one choice.
4. An item with no handler cannot be accepted. A person can still reject it.
5. The summary is text that code writes from typed values. It is never text from an AI client.

SUB-01 registers the handlers for each submission item kind. This module registers one built-in
handler: "unreviewed_record" sets review_state to accepted on a row that the parser added.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from scout.core import changesets
from scout.core.changesets import ChangeSet

KINDS = frozenset(
    {
        "conflict",
        "important_change",
        "needs_research",
        "unreviewed_record",
        "preference_conflict",
        "criterion_suggestion",
    }
)
STATES = frozenset({"open", "accepted", "rejected", "expired"})
MAX_SUMMARY = 2000
_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
_CHOICE_RE = re.compile(r"^[a-z][a-z0-9_]{0,40}$")


class ReviewError(Exception):
    """Base class of the review errors. The message is safe to show to a person."""


class ReviewItemNotFound(ReviewError):
    """The review item does not exist."""


class ReviewItemClosed(ReviewError):
    """The review item is not open."""


class NoHandler(ReviewError):
    """No handler exists for the review item."""


class UnknownChoice(ReviewError):
    """The handler does not offer the choice."""


class ReviewInputError(ReviewError):
    """A value for a new review item is not valid."""


@dataclass(frozen=True)
class Choice:
    """One accept button of a review item."""

    id: str
    label: str

    def __post_init__(self) -> None:
        if not _CHOICE_RE.match(self.id):
            raise ValueError("A choice id must be lower case letters, digits and underscores.")


ACCEPT = Choice("accept", "Accept")


@dataclass
class ReviewItem:
    id: int
    kind: str
    refs: dict[str, Any]
    summary: str
    state: str
    created_at: datetime
    decided_by: str | None = None
    decided_at: datetime | None = None

    @property
    def handler_key(self) -> str:
        key = self.refs.get("handler") if isinstance(self.refs, dict) else None
        return key if isinstance(key, str) and key else self.kind


ApplyFn = Callable[[ChangeSet, ReviewItem, str], Awaitable[None]]
RejectFn = Callable[[AsyncConnection, ReviewItem, str], Awaitable[None]]


@dataclass(frozen=True)
class ReviewHandler:
    """The accept logic of one kind of review item.

    apply(cs, item, choice) writes the change through the change set cs. It can also queue a job.
    on_reject(conn, item, actor) runs in the reject transaction. It is optional.
    """

    apply: ApplyFn
    choices: tuple[Choice, ...] = (ACCEPT,)
    on_reject: RejectFn | None = None
    description: str = ""

    def choice_ids(self) -> list[str]:
        return [c.id for c in self.choices]


_HANDLERS: dict[str, ReviewHandler] = {}


def register_handler(key: str, handler: ReviewHandler) -> None:
    """Register the handler of a key. A second handler for one key is an error."""
    if not _KEY_RE.match(key):
        raise ValueError("A handler key must be lower case letters, digits and underscores.")
    if not handler.choices:
        raise ValueError("A handler must offer at least one choice.")
    if key in _HANDLERS and _HANDLERS[key] is not handler:
        raise ValueError(f"A handler for the key {key!r} exists already.")
    _HANDLERS[key] = handler


def unregister_handler(key: str) -> None:
    """Remove the handler of a key. Tests use this function."""
    _HANDLERS.pop(key, None)


def get_handler(item: ReviewItem) -> ReviewHandler | None:
    """Return the handler of an item, or None."""
    return _HANDLERS.get(item.handler_key)


def handler_keys() -> list[str]:
    return sorted(_HANDLERS)


# Create and read --------------------------------------------------------------------------------


async def create(
    conn: AsyncConnection, kind: str, summary: str, refs: Mapping[str, Any] | None = None
) -> int:
    """Add an open review item. Return its id."""
    if kind not in KINDS:
        raise ReviewInputError(f"The review kind {kind!r} is not known.")
    text = (summary or "").strip()
    if not text or len(text) > MAX_SUMMARY:
        raise ReviewInputError(f"The summary must have 1 to {MAX_SUMMARY} characters.")
    data = dict(refs or {})
    handler = data.get("handler")
    if handler is not None and (not isinstance(handler, str) or not _KEY_RE.match(handler)):
        raise ReviewInputError("refs.handler must be a handler key.")
    cur = await conn.execute(
        "INSERT INTO ops.review_item (kind, refs, summary) VALUES (%s, %s, %s) RETURNING id",
        (kind, Jsonb(data), text),
    )
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


_SELECT = "SELECT id, kind, refs, summary, state, created_at, decided_by, decided_at FROM ops.review_item"


async def get(conn: AsyncConnection, item_id: int, *, for_update: bool = False) -> ReviewItem | None:
    """Return one review item, or None."""
    q = _SELECT + " WHERE id = %s" + (" FOR UPDATE" if for_update else "")
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(q, (item_id,))  # type: ignore[arg-type]
        row = await cur.fetchone()
    return ReviewItem(**row) if row else None


async def list_items(
    conn: AsyncConnection, *, state: str = "open", limit: int = 100, before: int | None = None
) -> list[ReviewItem]:
    """Return review items of one state, newest first."""
    if state not in STATES:
        raise ReviewInputError(f"The state {state!r} is not known.")
    limit = max(1, min(int(limit), 200))
    q = _SELECT + " WHERE state = %s AND (%s::bigint IS NULL OR id < %s::bigint) ORDER BY id DESC LIMIT %s"
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(q, (state, before, before, limit))  # type: ignore[arg-type]
        rows = await cur.fetchall()
    return [ReviewItem(**r) for r in rows]


def describe(item: ReviewItem) -> dict[str, Any]:
    """Return the item as a dict for the API, with the choices of its handler."""
    handler = get_handler(item)
    return {
        "id": item.id,
        "kind": item.kind,
        "refs": item.refs,
        "summary": item.summary,
        "state": item.state,
        "created_at": item.created_at,
        "decided_by": item.decided_by,
        "decided_at": item.decided_at,
        "has_handler": handler is not None,
        "choices": [{"id": c.id, "label": c.label} for c in handler.choices] if handler else [],
    }


# Decide -----------------------------------------------------------------------------------------


@dataclass
class Decision:
    item_id: int
    state: str
    choice: str | None = None
    change_set_id: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)


async def accept(conn: AsyncConnection, item_id: int, user_id: int, choice: str | None = None) -> Decision:
    """Accept an open item. The handler applies the change as one change set with the actor user:<id>."""
    actor = changesets.user_actor(user_id)
    async with conn.transaction():
        item = await get(conn, item_id, for_update=True)
        if item is None:
            raise ReviewItemNotFound(f"The review item {item_id} does not exist.")
        if item.state != "open":
            raise ReviewItemClosed(
                f"The review item {item_id} is {item.state}. Only an open item can change."
            )
        handler = get_handler(item)
        if handler is None:
            raise NoHandler(
                f"No handler exists for the review item {item_id} ({item.handler_key}). "
                "Reject it or wait for an update."
            )
        picked = choice or handler.choices[0].id
        if picked not in handler.choice_ids():
            raise UnknownChoice(f"The choice {picked!r} is not available for this item.")
        cs = changesets.create(conn, actor, "ui", route=f"review.accept:{item.handler_key}")
        await handler.apply(cs, item, picked)
        refs = dict(item.refs)
        refs["accepted_choice"] = picked
        if cs.id is not None:
            refs["change_set_id"] = cs.id
        await conn.execute(
            "UPDATE ops.review_item SET state = 'accepted', decided_by = %s, decided_at = now(), refs = %s"
            " WHERE id = %s",
            (actor, Jsonb(refs), item_id),
        )
    return Decision(item_id, "accepted", picked, cs.id)


async def reject(conn: AsyncConnection, item_id: int, user_id: int) -> Decision:
    """Reject an open item. The data does not change. The optional reject hook of the handler runs."""
    actor = changesets.user_actor(user_id)
    async with conn.transaction():
        item = await get(conn, item_id, for_update=True)
        if item is None:
            raise ReviewItemNotFound(f"The review item {item_id} does not exist.")
        if item.state != "open":
            raise ReviewItemClosed(
                f"The review item {item_id} is {item.state}. Only an open item can change."
            )
        handler = get_handler(item)
        if handler is not None and handler.on_reject is not None:
            await handler.on_reject(conn, item, actor)
        await conn.execute(
            "UPDATE ops.review_item SET state = 'rejected', decided_by = %s, decided_at = now()"
            " WHERE id = %s",
            (actor, item_id),
        )
    return Decision(item_id, "rejected")


# Built-in handler: unreviewed_record --------------------------------------------------------------

UNREVIEWED_TABLES = frozenset({"core.event", "core.place"})


async def _accept_unreviewed(cs: ChangeSet, item: ReviewItem, choice: str) -> None:
    """Set review_state to accepted on the row of refs {"table": ..., "id": ...}."""
    table = item.refs.get("table")
    row_id = item.refs.get("id")
    if table not in UNREVIEWED_TABLES or not isinstance(row_id, int) or isinstance(row_id, bool):
        raise ReviewInputError("The item refs must have a table core.event or core.place and an integer id.")
    await cs.update(table, {"id": row_id}, {"review_state": "accepted"}, lock=False)


register_handler(
    "unreviewed_record",
    ReviewHandler(
        apply=_accept_unreviewed,
        choices=(ACCEPT,),
        description="Accept a row that Scout AI added. The row gets review_state accepted.",
    ),
)
