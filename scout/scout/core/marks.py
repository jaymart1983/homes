"""Marks of one person on one record (work package UI-01, PLAN.md section 9.4).

A mark is a favorite, "not for us" (dismissed), visited, want to go or a rating from 1 to 5.
The table core.note holds one row for each person and record. A connector never writes it.

Callers:
- The listing panel and the place card through the API (scout/scout/api/listing_ui.py).
- The "mark" item of the Scout AI submission processing (SUB-01) and the Scout chat card.
  They call set_mark() with their own "via" value and their change set id.

Rules:
1. A rating is allowed on a listing only. A rating on a place, an event, an area or a news item is
   refused (owner decision: no place ratings). The table check note_rating_listing_only is a second guard.
2. A favorite clears "not for us". "Not for us" clears the favorite. A change cannot set both.
3. A person changes only his or her own mark row.
4. Each changed field gets one ops.audit_log row with the old and the new value.
5. A mark on a record that does not exist is refused (trigger core.note_target_check).
"""

from __future__ import annotations

from typing import Annotated, Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

ENTITY_TYPES = ("listing", "place", "event", "area", "news_item")
RATING_ENTITY_TYPES = frozenset({"listing"})
FLAG_FIELDS = ("is_favorite", "dismissed", "visited", "want_to_go")
MARK_FIELDS = (*FLAG_FIELDS, "rating")
# Value of core.note.via, and the audit channel of each value.
VIA_CHANNEL = {
    "ui": "ui",
    "claude": "mcp",
    "gemini": "mcp",
    "mcp_other": "mcp",
    "scout_parser": "parser",
    "migration": "migration",
}

RATING_REFUSED = "A rating is allowed on a listing only. The mark is refused."


class MarkError(ValueError):
    """Base class of the mark errors. The message is safe to show to the person."""


class MarkRefused(MarkError):
    """The change breaks a mark rule."""


class MarkTargetMissing(MarkError):
    """The marked record does not exist."""


Rating = Annotated[int, Field(ge=1, le=5, strict=True)]


class MarkChange(BaseModel):
    """A change of the marks of one person on one record. A field that is not set does not change."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    is_favorite: StrictBool | None = None
    dismissed: StrictBool | None = None
    visited: StrictBool | None = None
    want_to_go: StrictBool | None = None
    rating: Rating | None = None
    clear_rating: StrictBool = False

    @model_validator(mode="after")
    def _check(self) -> MarkChange:
        if self.rating is not None and self.clear_rating:
            raise ValueError("Send rating or clear_rating, not both.")
        if self.is_favorite is True and self.dismissed is True:
            raise ValueError("A record cannot be a favorite and 'not for us' at the same time.")
        if all(getattr(self, f) is None for f in MARK_FIELDS) and not self.clear_rating:
            raise ValueError("The change has no mark.")
        return self


def actor_text(user_id: int, via: str) -> str:
    """Return the actor text of a change: user:<id> for the UI, ai:<id>:<client> for an AI channel."""
    if via not in VIA_CHANNEL:
        raise MarkRefused(f"The channel {via!r} is not known.")
    if via == "ui":
        return f"user:{user_id}"
    if via == "migration":
        return "migration:legacy"
    return f"ai:{user_id}:{via}"


def planned_values(entity_type: str, change: MarkChange) -> dict[str, Any]:
    """Return the new value of each field that the change sets. Raise MarkRefused for a broken rule."""
    if entity_type not in ENTITY_TYPES:
        raise MarkRefused(f"The record type {entity_type!r} cannot get a mark.")
    if (change.rating is not None or change.clear_rating) and entity_type not in RATING_ENTITY_TYPES:
        raise MarkRefused(RATING_REFUSED)
    values: dict[str, Any] = {}
    for name in FLAG_FIELDS:
        value = getattr(change, name)
        if value is not None:
            values[name] = value
    if change.is_favorite is True:
        values["dismissed"] = False
    if change.dismissed is True:
        values["is_favorite"] = False
    if change.rating is not None:
        values["rating"] = change.rating
    elif change.clear_rating:
        values["rating"] = None
    return values


_SELECT = """
    SELECT n.id, n.entity_type, n.entity_id, n.author_user_id AS user_id, u.display_name AS user_name,
           n.is_favorite, n.dismissed, n.visited, n.want_to_go, n.rating, n.via, n.updated_at
      FROM core.note n
      JOIN auth.app_user u ON u.id = n.author_user_id
"""


def _public(row: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in row.items() if k != "id"}


async def set_mark(
    conn: psycopg.AsyncConnection,
    *,
    user_id: int,
    entity_type: str,
    entity_id: int,
    change: MarkChange,
    via: str = "ui",
    route: str | None = None,
    change_set_id: int | None = None,
) -> dict[str, Any]:
    """Apply a mark change for one person. Return the mark row after the change.

    The function runs in one transaction (a savepoint when the caller has a transaction).
    """
    values = planned_values(entity_type, change)
    actor = actor_text(user_id, via)
    channel = VIA_CHANNEL[via]
    try:
        async with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                INSERT INTO core.note (entity_type, entity_id, author_user_id, via)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT ON CONSTRAINT note_one_row_per_person DO NOTHING
                RETURNING id
                """,
                (entity_type, entity_id, user_id, via),
            )
            inserted = await cur.fetchone()
            await cur.execute(
                """
                SELECT id, is_favorite, dismissed, visited, want_to_go, rating, deleted_at
                  FROM core.note
                 WHERE entity_type = %s AND entity_id = %s AND author_user_id = %s
                   FOR UPDATE
                """,
                (entity_type, entity_id, user_id),
            )
            old = await cur.fetchone()
            if old is None:  # pragma: no cover - the insert or the conflict row always exists.
                raise MarkError("The mark row is missing after the insert.")
            changed = {k: v for k, v in values.items() if old[k] != v}
            if changed or old["deleted_at"] is not None:
                sets = ", ".join(f"{name} = %({name})s" for name in changed)
                sets = (sets + ", " if sets else "") + "via = %(via)s, updated_at = now(), deleted_at = NULL"
                await cur.execute(
                    f"UPDATE core.note SET {sets} WHERE id = %(id)s",  # noqa: S608 - names come from MARK_FIELDS.
                    {**changed, "via": via, "id": old["id"]},
                )
            if inserted is not None:
                await _audit(cur, actor, channel, route, old["id"], "insert", None, None, None, change_set_id)
            for name, new in changed.items():
                await _audit(
                    cur, actor, channel, route, old["id"], "update", name, old[name], new, change_set_id
                )
            await cur.execute(_SELECT + " WHERE n.id = %s", (old["id"],))
            row = await cur.fetchone()
    except psycopg.errors.ForeignKeyViolation:
        raise MarkTargetMissing(f"The {entity_type} with id {entity_id} does not exist.") from None
    except psycopg.errors.CheckViolation:
        # The table check note_rating_listing_only is the second guard of rule 1.
        raise MarkRefused(RATING_REFUSED) from None
    assert row is not None
    return _public(row)


async def _audit(
    cur: psycopg.AsyncCursor[Any],
    actor: str,
    channel: str,
    route: str | None,
    row_id: int,
    action: str,
    field: str | None,
    old: Any,
    new: Any,
    change_set_id: int | None,
) -> None:
    await cur.execute(
        """
        INSERT INTO ops.audit_log (actor, channel, route, table_name, row_id, action, field,
                                   old_value, new_value, change_set_id)
        VALUES (%s, %s, %s, 'core.note', %s, %s, %s, %s, %s, %s)
        """,
        (
            actor,
            channel,
            route,
            str(row_id),
            action,
            field,
            None if field is None else Jsonb(old),
            None if field is None else Jsonb(new),
            change_set_id,
        ),
    )


async def list_marks(
    conn: psycopg.AsyncConnection,
    *,
    entity_type: str,
    entity_ids: list[int] | None = None,
) -> list[dict[str, Any]]:
    """Return the marks of both persons on records of one type. A row with no mark set is not returned."""
    if entity_type not in ENTITY_TYPES:
        raise MarkRefused(f"The record type {entity_type!r} cannot get a mark.")
    where = (
        " WHERE n.entity_type = %s AND n.deleted_at IS NULL"
        " AND (n.is_favorite OR n.dismissed OR n.visited OR n.want_to_go OR n.rating IS NOT NULL)"
    )
    params: list[Any] = [entity_type]
    if entity_ids is not None:
        where += " AND n.entity_id = ANY(%s)"
        params.append(entity_ids)
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(_SELECT + where + " ORDER BY n.entity_id, n.author_user_id", params)
        rows = await cur.fetchall()
    return [_public(r) for r in rows]
