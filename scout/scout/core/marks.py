"""Marks of one person on one record (work package UI-01, PLAN.md section 9.4).

A mark is a favorite, "not for us" (dismissed), visited, want to go or a rating.
A rating is allowed on a listing only (owner, 2026-11-18): 1 to 5 is a thumb up (level 1 mild to 5 strong),
-1 to -5 is a thumb down. On a listing the favorite and "not for us" follow the rating (rule 2).
The table core.note holds one row for each person and record. A connector never writes it.

Two write paths share the rules of this module (planned_values() and revive_values()):
- set_mark(): the listing panel and the place card through the API (scout/scout/api/listing_ui.py).
  Use it with the role scout_app only. Its last SELECT reads auth.app_user for the display name.
  It writes its own audit rows. A change_set_id from the caller links them to that change set.
- write_mark_in_change_set(): the "mark" item of the Scout AI submission processing (SUB-01) and the
  Scout chat card. It writes through a ChangeSet (scout.core.changesets) and does not read the schema
  auth, so the role scout_worker can use it. One AUD-01 undo reverses the change.

Rules:
1. A rating is allowed on a listing only. A rating on a place, an event, an area or a news item is
   refused (owner decision: no place ratings). The table check note_rating_listing_only is a second guard.
2. A favorite clears "not for us". "Not for us" clears the favorite. A change cannot set both.
   On a listing the trigger core.note_rating_sync (migration 1310) keeps is_favorite = (rating > 0) and
   dismissed = (rating < 0). A rating change sets the two flags here too, so that each one gets its audit row.
   A change of only the old flags sets the rating in the trigger: a favorite gives up 3, "not for us" down 3.
   A change cannot send a rating together with is_favorite or dismissed.
3. A person changes only his or her own mark row.
4. Each changed field gets one ops.audit_log row with the old and the new value.
5. A mark on a record that does not exist is refused (trigger core.note_target_check).
6. A hidden mark row (deleted_at is set, for example by an AUD-01 undo) comes back with no old mark.
   Each mark field starts from the clear state. Then the new values apply. The unhide gets one audit row
   (action unhide), and each field that changes from its stored value gets one audit row.
7. Favorite hook (work package AI-8a, later AG-12): a new favorite in the Scout app (set_mark() with
   via "ui") runs each hook of FAVORITE_HOOKS inside the transaction of the change. A favorite is new when
   the row was not a favorite before, or when the row was hidden. The AI-8a hook queues the small
   house-permit report of a listing (scout.core.area_reports). Each hook runs in its own savepoint.
   A failed hook is logged and does not stop the mark change.
   A favorite from a send_to_scout mark item does not use this path. It queues no job
   (scout.core.submission_handlers adds one needs_research review item).
8. AI favorites (round 4, owner 2026-11-17): AiR and AiF favorite listings with set_ai_favorite().
   Each one has its own row (actor air or aif, no person). A person's row is never changed by it.
   It runs no favorite hook. The role scout_worker can use it. list_marks() returns the actor of each row.
   Since 2026-11-18 AiR and AiF set a rating with set_ai_rating(). An up rating is their favorite.
9. "Visited" is not a listing mark (owner, 2026-11-18). The File has visited_at. A visited mark on a listing
   is refused. The table check note_visited_not_listing is a second guard.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Annotated, Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

from scout.core.changesets import ChangeSet

log = logging.getLogger(__name__)

ENTITY_TYPES = ("listing", "place", "event", "area", "news_item")
RATING_ENTITY_TYPES = frozenset({"listing"})
FLAG_FIELDS = ("is_favorite", "dismissed", "visited", "want_to_go")
MARK_FIELDS = (*FLAG_FIELDS, "rating")
# The value of each mark field on a row with no mark (rule 6).
CLEAR_STATE: dict[str, Any] = {
    "is_favorite": False,
    "dismissed": False,
    "visited": False,
    "want_to_go": False,
    "rating": None,
}
#: The owners of a mark row: a person (user), AiR or AiF.
AI_ACTORS = ("air", "aif")
AI_NAMES = {"air": "AiR", "aif": "AiF"}
# Value of core.note.via, and the audit channel of each value.
VIA_CHANNEL = {
    "air": "agent",
    "ui": "ui",
    "claude": "mcp",
    "gemini": "mcp",
    "mcp_other": "mcp",
    "scout_parser": "parser",
    "migration": "migration",
}

RATING_REFUSED = "A rating is allowed on a listing only. The mark is refused."
VISITED_REFUSED = "Visited is not a listing mark. Mark the File of the listing as visited."
#: The rating level of a favorite or a "not for us" that comes through the old flags (rule 2).
DEFAULT_LEVEL = 3


@dataclass(frozen=True)
class FavoriteEvent:
    """A new favorite of one person on one record in the Scout app (rule 7)."""

    user_id: int
    entity_type: str
    entity_id: int
    via: str


FavoriteHook = Callable[[psycopg.AsyncConnection, FavoriteEvent], Awaitable[None]]


async def _area_report_hook(conn: psycopg.AsyncConnection, event: FavoriteEvent) -> None:
    """AI-8a: queue the small house-permit report of a new favorite listing."""
    # The import is late. The other mark functions do not need the report module.
    from scout.core import area_reports

    await area_reports.on_ui_favorite(
        conn, user_id=event.user_id, entity_type=event.entity_type, entity_id=event.entity_id
    )


# Hooks of a new favorite in the Scout app (rule 7). AG-12 adds the research job hook here.
FAVORITE_HOOKS: list[FavoriteHook] = [_area_report_hook]


async def _run_favorite_hooks(conn: psycopg.AsyncConnection, event: FavoriteEvent) -> None:
    for hook in list(FAVORITE_HOOKS):
        try:
            async with conn.transaction():
                await hook(conn, event)
        except Exception:  # noqa: BLE001 - a failed hook must not stop the mark change (rule 7).
            log.exception(
                "A favorite hook failed for %s %s. The mark change stays.", event.entity_type, event.entity_id
            )


class MarkError(ValueError):
    """Base class of the mark errors. The message is safe to show to the person."""


class MarkRefused(MarkError):
    """The change breaks a mark rule."""


class MarkTargetMissing(MarkError):
    """The marked record does not exist."""


#: 1 to 5: thumb up with that level. -1 to -5: thumb down. 0 is refused.
Rating = Annotated[int, Field(ge=-5, le=5, strict=True)]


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
        if self.rating == 0:
            raise ValueError("The rating must be 1 to 5 (up) or -1 to -5 (down). Send clear_rating to clear.")
        if (self.rating is not None or self.clear_rating) and (
            self.is_favorite is not None or self.dismissed is not None
        ):
            raise ValueError("Send a rating or the favorite flags, not both.")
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
    if change.visited is not None and entity_type == "listing":
        raise MarkRefused(VISITED_REFUSED)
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
        values["is_favorite"] = change.rating > 0
        values["dismissed"] = change.rating < 0
    elif change.clear_rating:
        values["rating"] = None
        values["is_favorite"] = False
        values["dismissed"] = False
    return values


def revive_values(values: Mapping[str, Any]) -> dict[str, Any]:
    """Return the values for a hidden mark row that comes back (rule 6).

    Each mark field starts from CLEAR_STATE. Then the planned values apply.
    """
    unknown = set(values) - set(MARK_FIELDS)
    if unknown:
        raise MarkRefused("The values hold a field that is not a mark: " + ", ".join(sorted(unknown)) + ".")
    return {**CLEAR_STATE, **values}


def with_rating(entity_type: str, values: Mapping[str, Any], old_rating: int | None) -> dict[str, Any]:
    """Rule 2 on a listing: add the rating that a change of only the old flags gives.

    old_rating: the stored rating, or None for a new or a hidden row.
    A favorite keeps an up rating, else it gives up DEFAULT_LEVEL. "Not for us" keeps a down rating,
    else it gives down DEFAULT_LEVEL. Clearing the flag of the stored rating clears the rating.
    The trigger core.note_rating_sync applies the same rule. This function gives the audit row.
    """
    out = dict(values)
    if entity_type != "listing" or "rating" in values:
        return out
    up = old_rating is not None and old_rating > 0
    down = old_rating is not None and old_rating < 0
    if values.get("is_favorite") is True:
        out["rating"] = old_rating if up else DEFAULT_LEVEL
    elif values.get("dismissed") is True:
        out["rating"] = old_rating if down else -DEFAULT_LEVEL
    elif (values.get("is_favorite") is False and up) or (values.get("dismissed") is False and down):
        out["rating"] = None
    if out.get("rating") == old_rating and old_rating is not None:
        del out["rating"]
    return out


_SELECT = """
    SELECT n.id, n.entity_type, n.entity_id, n.author_user_id AS user_id,
           coalesce(u.display_name,
                    CASE n.actor WHEN 'air' THEN 'AiR' WHEN 'aif' THEN 'AiF' END) AS user_name,
           n.actor, n.is_favorite, n.dismissed, n.visited, n.want_to_go, n.rating, n.via, n.updated_at
      FROM core.note n
      LEFT JOIN auth.app_user u ON u.id = n.author_user_id
"""


def _check_text(exc: psycopg.errors.CheckViolation) -> str:
    name = getattr(exc.diag, "constraint_name", None) or ""
    return VISITED_REFUSED if name == "note_visited_not_listing" else RATING_REFUSED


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

    Use this function with the role scout_app only (see the module text).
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
                SELECT id, is_favorite, dismissed, visited, want_to_go, rating, deleted_at,
                       to_jsonb(deleted_at) AS deleted_at_json
                  FROM core.note
                 WHERE entity_type = %s AND entity_id = %s AND author_user_id = %s
                   FOR UPDATE
                """,
                (entity_type, entity_id, user_id),
            )
            old = await cur.fetchone()
            if old is None:  # pragma: no cover - the insert or the conflict row always exists.
                raise MarkError("The mark row is missing after the insert.")
            hidden = old["deleted_at"] is not None
            # Rule 6: a hidden row starts from the clear state, not from its old marks.
            # Rule 2: a change of the old flags on a listing also sets the rating.
            target = with_rating(entity_type, values, None if hidden else old["rating"])
            target = revive_values(target) if hidden else target
            changed = {k: v for k, v in target.items() if old[k] != v}
            if changed or hidden:
                sets = ", ".join(f"{name} = %({name})s" for name in changed)
                sets = (sets + ", " if sets else "") + "via = %(via)s, updated_at = now(), deleted_at = NULL"
                await cur.execute(
                    f"UPDATE core.note SET {sets} WHERE id = %(id)s",  # noqa: S608 - names come from MARK_FIELDS.
                    {**changed, "via": via, "id": old["id"]},
                )
            if inserted is not None:
                await _audit(cur, actor, channel, route, old["id"], "insert", None, None, None, change_set_id)
            if hidden:
                # The same audit form as ChangeSet.unhide(). An AUD-01 undo hides the row again.
                await _audit(
                    cur,
                    actor,
                    channel,
                    route,
                    old["id"],
                    "unhide",
                    None,
                    {"deleted_at": old["deleted_at_json"]},
                    {"deleted_at": None},
                    change_set_id,
                )
            for name, new in changed.items():
                await _audit(
                    cur, actor, channel, route, old["id"], "update", name, old[name], new, change_set_id
                )
            if (
                via == "ui"
                and target.get("is_favorite") is True
                and (hidden or old["is_favorite"] is not True)
            ):
                await _run_favorite_hooks(conn, FavoriteEvent(user_id, entity_type, entity_id, via))
            await cur.execute(_SELECT + " WHERE n.id = %s", (old["id"],))
            row = await cur.fetchone()
    except psycopg.errors.ForeignKeyViolation:
        raise MarkTargetMissing(f"The {entity_type} with id {entity_id} does not exist.") from None
    except psycopg.errors.CheckViolation as exc:
        # The table checks note_rating_listing_only and note_visited_not_listing are the second guards.
        raise MarkRefused(_check_text(exc)) from None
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
            None if field is None and old is None else Jsonb(old),
            None if field is None and new is None else Jsonb(new),
            change_set_id,
        ),
    )


async def write_mark_in_change_set(
    cs: ChangeSet,
    *,
    user_id: int,
    entity_type: str,
    entity_id: int,
    change: MarkChange,
    via: str,
) -> dict[str, Any]:
    """Apply a mark change for one person through a change set. Return the planned values.

    The function does not read the schema auth. The role scout_worker can use it.
    The caller owns the transaction. After MarkTargetMissing or MarkRefused, roll back the transaction.
    The caller must make sure that user_id is the person that asked for the change (rule 3).
    """
    values = planned_values(entity_type, change)
    if via not in VIA_CHANNEL:
        raise MarkRefused(f"The channel {via!r} is not known.")
    try:
        cur = await cs.conn.execute(
            "SELECT id, deleted_at, rating FROM core.note"
            " WHERE entity_type = %s AND entity_id = %s AND author_user_id = %s FOR UPDATE",
            (entity_type, entity_id, user_id),
        )
        row = await cur.fetchone()
        if row is None:
            values = with_rating(entity_type, values, None)
            await cs.insert(
                "core.note",
                {
                    "entity_type": entity_type,
                    "entity_id": entity_id,
                    "author_user_id": user_id,
                    "via": via,
                    **values,
                },
            )
            return values
        key = {"id": int(row[0])}
        hidden = row[1] is not None
        # Rule 2: a change of the old flags on a listing also sets the rating.
        values = with_rating(entity_type, values, None if hidden else row[2])
        target = values
        if hidden:
            # Rule 6: the unhide gets its own audit row. The update starts from the clear state.
            await cs.unhide("core.note", key)
            target = revive_values(values)
        await cs.update("core.note", key, {**target, "via": via}, lock=False)
    except psycopg.errors.ForeignKeyViolation:
        raise MarkTargetMissing(f"The {entity_type} with id {entity_id} does not exist.") from None
    except psycopg.errors.CheckViolation as exc:
        raise MarkRefused(_check_text(exc)) from None
    return values


async def list_marks(
    conn: psycopg.AsyncConnection,
    *,
    entity_type: str,
    entity_ids: list[int] | None = None,
    viewer_user_id: int | None = None,
    scope: str = "all",
) -> list[dict[str, Any]]:
    """Return visible marks on records of one type. A row with no mark set is not returned.

    When viewer_user_id is set, rows are filtered to the caller's own marks, AI marks (actor air/aif),
    and marks from owners who granted core.account_share or core.item_share('listing_mark', entity_id).
    """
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
        await cur.execute(
            _SELECT + where + " ORDER BY n.entity_id, n.author_user_id NULLS LAST, n.actor", params
        )
        rows = await cur.fetchall()
    if viewer_user_id is None:
        return [_public(r) for r in rows]

    from scout.core import sharing

    norm_scope = sharing.normalize_scope(scope)
    acct_shares = await sharing.account_shares_incoming(conn, viewer_user_id)
    mark_shares: dict[tuple[int, int], sharing.Permission] = {}
    if entity_type == "listing":
        single_id = entity_ids[0] if entity_ids and len(entity_ids) == 1 else None
        mark_shares = await sharing.listing_mark_shares_incoming(conn, viewer_user_id, single_id)

    visible: list[dict[str, Any]] = []
    for raw in rows:
        author = raw.get("user_id")
        if author is None:
            # AI rating/favorite row (AiR / AiF)
            if norm_scope == "mine":
                continue
            item = _public(raw)
            item["mine"] = False
            visible.append(item)
            continue
        author_id = int(author)
        is_mine = author_id == viewer_user_id
        if not is_mine:
            eid = int(raw["entity_id"])
            if author_id not in acct_shares and (eid, author_id) not in mark_shares:
                continue
        if not sharing.matches_scope(norm_scope, is_mine=is_mine):
            continue
        item = _public(raw)
        item["mine"] = is_mine
        visible.append(item)
    return visible


def valid_rating(rating: object) -> bool:
    """True for 1 to 5 (up) and -1 to -5 (down). A bool is not a rating."""
    return isinstance(rating, int) and not isinstance(rating, bool) and rating != 0 and -5 <= rating <= 5


async def set_ai_rating(
    conn: psycopg.AsyncConnection, *, actor: str, listing_id: int, rating: int | None
) -> dict[str, Any]:
    """Set or clear the rating of AiR or AiF on one listing (rule 8). Return the row as list_marks has it.

    rating: 1 to 5 (up), -1 to -5 (down) or None (clear). The trigger sets is_favorite and dismissed.
    Raise MarkRefused for an unknown actor or a bad rating, and MarkTargetMissing for a listing that does
    not exist. The function does not read the schema auth, so the role scout_worker can use it.
    """
    if actor not in AI_ACTORS:
        raise MarkRefused(f"The AI actor {actor!r} is not known.")
    if rating is not None and not valid_rating(rating):
        raise MarkRefused("The rating must be 1 to 5 (up) or -1 to -5 (down).")
    try:
        async with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                INSERT INTO core.note (entity_type, entity_id, author_user_id, actor, via)
                VALUES ('listing', %s, NULL, %s, 'air')
                ON CONFLICT (entity_type, entity_id, actor) WHERE author_user_id IS NULL DO NOTHING
                """,
                (listing_id, actor),
            )
            await cur.execute(
                "SELECT id, rating, deleted_at FROM core.note"
                " WHERE entity_type = 'listing' AND entity_id = %s AND actor = %s AND author_user_id IS NULL"
                " FOR UPDATE",
                (listing_id, actor),
            )
            old = await cur.fetchone()
            assert old is not None
            was = old["rating"] if old["deleted_at"] is None else None
            if was != rating or old["deleted_at"] is not None:
                await cur.execute(
                    "UPDATE core.note SET rating = %s, via = 'air', updated_at = now(), deleted_at = NULL"
                    " WHERE id = %s",
                    (rating, old["id"]),
                )
                await _audit(
                    cur,
                    f"ai:{actor}",
                    VIA_CHANNEL["air"],
                    None,
                    old["id"],
                    "update",
                    "rating",
                    was,
                    rating,
                    None,
                )
            await cur.execute(
                """
                SELECT n.entity_type, n.entity_id, NULL::int AS user_id, %s AS user_name, n.actor,
                       n.is_favorite, n.dismissed, n.visited, n.want_to_go, n.rating, n.via, n.updated_at
                  FROM core.note n WHERE n.id = %s
                """,
                (AI_NAMES[actor], old["id"]),
            )
            row = await cur.fetchone()
    except psycopg.errors.ForeignKeyViolation:
        raise MarkTargetMissing(f"The listing with id {listing_id} does not exist.") from None
    assert row is not None
    return dict(row)
