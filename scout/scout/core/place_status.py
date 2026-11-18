"""Open-status votes of a place (work package AI-10).

Sources: subsystem-area-intel.md sections 6.6 and 7.1, PLAN.md sections 4.3, 4.4 and 7.4.

A place has four status votes. PostgreSQL calculates core.place.status from them (generated column of
P0-03, tested by AI-1). The order of the votes:
1. The person vote (status_user). "Mark closed" and "Mark open" on the place card write it.
   It wins over each other vote. No connector writes it, so the next load keeps it.
2. An OpenStreetMap lifecycle tag (status_osm = 'closed').
3. A Foursquare closed date (fsq_date_closed). Only when test T-O1 enables Foursquare.
4. Overture permanently_closed.
5. Overture open or temporarily_closed, or an OpenStreetMap current tag (status_osm = 'open'): open.
6. Else unknown. An Overture 'gone' vote alone gives unknown.

status_reason() repeats this order in Python, so that the place card can show the reason of the status.
A database test compares it with the generated column for each combination of votes.

set_place_status() writes or clears the person vote:
- One ops.change_set row (actor user:<id>, origin ui) and one ops.audit_log row for each changed column.
- A vote puts status_user, status_user_by and status_user_at into locked_fields and sets their
  field_source to the source "user". A clear removes the three columns from locked_fields.
  These meta changes also get audit rows. The format is the same as the change sets of AUD-01
  (scout.core.changesets), so that the undo of AUD-01 can reverse a vote or a clear. The undo writes
  the columns of one row in one UPDATE, because a table check links status_user and status_user_by.
- status_user_by is free actor text. A value that is not user:<id> gives no person name (by_name null).
- A vote with the same status by the same person changes nothing and writes no row.
- A vote on a duplicate row (duplicate_of set) goes to the kept place. VoteResult.place_id names it.
  The duplicate merge then keeps that place, because it ranks a place with a person vote first.

The MCP path is not here. An AI client sends a place_status_vote item with send_to_scout. That item goes
to the review list (SUB-01). A person's accept writes the vote of that person.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

STATUS_VALUES = ("open", "closed")
VOTE_COLUMNS = ("status_user", "status_user_by", "status_user_at")
LOCK_COLUMN = "locked_fields"
SOURCE_COLUMN = "field_source"
USER_SOURCE_SLUG = "user"
ORIGINS = frozenset({"ui", "explorer"})
DEFAULT_ROUTE = "places.status"
_USER_ACTOR_RE = re.compile(r"^user:([1-9][0-9]{0,9})$")

#: Reason codes of status_reason(), in the order of the generated column.
REASON_TEXT: Mapping[str, str] = {
    "person": "A person marked the place {status}. This vote wins over each source.",
    "osm_closed": "OpenStreetMap marks the place as closed.",
    "foursquare_closed": "Foursquare gives a closed date for the place.",
    "overture_closed": "Overture marks the place as permanently closed.",
    "overture_open": "Overture marks the place as open.",
    "overture_temporarily_closed": "Overture marks the place as temporarily closed. Scout shows it as open.",
    "osm_open": "OpenStreetMap marks the place as open.",
    "overture_gone": "Overture does not list the place now. No other source gives a status.",
    "no_vote": "No source gives a status for the place.",
}


class PlaceStatusError(Exception):
    """Base class of the place status errors. The message is safe to show to a person."""


class PlaceNotFound(PlaceStatusError):
    """The place does not exist."""


class InvalidVote(PlaceStatusError):
    """The status, the person or the origin is not valid."""


@dataclass(frozen=True)
class StatusReason:
    """The status of a place and the vote that decided it."""

    status: str
    reason: str
    text: str


@dataclass(frozen=True)
class VoteResult:
    """The result of set_place_status()."""

    place_id: int
    status: str
    changed: bool
    change_set_id: int | None
    audit_rows: int


def status_reason(votes: Mapping[str, Any]) -> StatusReason:
    """Return the status and its reason. A pure function with the order of the generated column."""
    user = votes.get("status_user")
    osm = votes.get("status_osm")
    overture = votes.get("status_overture")
    if user is not None:
        return StatusReason(str(user), "person", REASON_TEXT["person"].format(status=user))
    if osm == "closed":
        return StatusReason("closed", "osm_closed", REASON_TEXT["osm_closed"])
    if votes.get("fsq_date_closed") is not None:
        return StatusReason("closed", "foursquare_closed", REASON_TEXT["foursquare_closed"])
    if overture == "permanently_closed":
        return StatusReason("closed", "overture_closed", REASON_TEXT["overture_closed"])
    if overture == "open":
        return StatusReason("open", "overture_open", REASON_TEXT["overture_open"])
    if overture == "temporarily_closed":
        return StatusReason("open", "overture_temporarily_closed", REASON_TEXT["overture_temporarily_closed"])
    if osm == "open":
        return StatusReason("open", "osm_open", REASON_TEXT["osm_open"])
    if overture == "gone":
        return StatusReason("unknown", "overture_gone", REASON_TEXT["overture_gone"])
    return StatusReason("unknown", "no_vote", REASON_TEXT["no_vote"])


def user_actor(user_id: int) -> str:
    """Return the actor text of a person (PLAN.md section 4.3)."""
    if not isinstance(user_id, int) or isinstance(user_id, bool) or user_id <= 0:
        raise InvalidVote("The user id is not valid.")
    return f"user:{user_id}"


def actor_user_id(actor: str | None) -> int | None:
    """Return the user id of an actor text user:<id>, else None."""
    m = _USER_ACTOR_RE.match(actor or "")
    return int(m.group(1)) if m else None


def _iso(value: Any) -> Any:
    if isinstance(value, datetime | date):
        return value.isoformat()
    return value


# The CASE guards the cast. PostgreSQL can evaluate the two sides of an AND in each order, so a
# regex test and a cast in one AND fail for an actor text that is not user:<digits>.
_STATUS_SQL = """
SELECT p.id, p.status, p.status_user, p.status_user_by, p.status_user_at, p.status_osm, p.status_osm_at,
       p.fsq_date_closed, p.status_overture, p.status_overture_src, p.status_overture_at,
       p.location_class, p.location_reason, p.hidden_at,
       u.display_name AS status_user_name
  FROM core.place p
  LEFT JOIN auth.app_user u
    ON u.id = CASE WHEN p.status_user_by ~ '^user:[1-9][0-9]{0,9}$'
                   THEN substr(p.status_user_by, 6)::bigint END
 WHERE p.id = %s
"""


def status_payload(row: Mapping[str, Any], *, viewer_user_id: int | None = None) -> dict[str, Any]:
    """Return the status, the reason and each vote of a place row (the place card)."""
    reason = status_reason(row)
    person = None
    if row.get("status_user") is not None:
        by = row.get("status_user_by")
        uid = actor_user_id(by)
        person = {
            "status": row["status_user"],
            "by": by,
            "by_name": row.get("status_user_name"),
            "by_me": uid is not None and uid == viewer_user_id,
            "at": _iso(row.get("status_user_at")),
        }
    osm = None
    if row.get("status_osm") is not None:
        osm = {"status": row["status_osm"], "at": _iso(row.get("status_osm_at"))}
    overture = None
    if row.get("status_overture") is not None:
        overture = {
            "status": row["status_overture"],
            "source": row.get("status_overture_src"),
            "at": _iso(row.get("status_overture_at")),
        }
    foursquare = None
    if row.get("fsq_date_closed") is not None:
        foursquare = {"date_closed": _iso(row["fsq_date_closed"])}
    return {
        "place_id": int(row["id"]),
        # The database value is the truth. status_reason() gives the same value (test).
        "status": row.get("status", reason.status),
        "reason": reason.reason,
        "reason_text": reason.text,
        "votes": {"person": person, "osm": osm, "foursquare": foursquare, "overture": overture},
        # The location check (scout.core.location_check). The card shows "Location unverified" for suspect.
        "location": {
            "class": row.get("location_class"),
            "reason": row.get("location_reason"),
            "hidden": row.get("hidden_at") is not None,
            "report_change_set_id": row.get("report_change_set_id"),
        },
    }


async def get_place_status(
    conn: AsyncConnection, place_id: int, *, viewer_user_id: int | None = None
) -> dict[str, Any] | None:
    """Return the status payload of a place, or None when the place does not exist."""
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(_STATUS_SQL, (place_id,))
    row = await cur.fetchone()
    if row is None:
        return None
    from scout.core import location_check

    row["report_change_set_id"] = await location_check.last_report(conn, place_id)
    return status_payload(row, viewer_user_id=viewer_user_id)


async def _user_source_id(conn: AsyncConnection) -> int:
    cur = await conn.execute("SELECT id FROM core.source WHERE slug = %s", (USER_SOURCE_SLUG,))
    row = await cur.fetchone()
    if row is None:
        raise PlaceStatusError("The source 'user' does not exist in core.source.")
    return int(row[0])


async def set_place_status(
    conn: AsyncConnection,
    place_id: int,
    status: str | None,
    *,
    user_id: int,
    origin: str = "ui",
    route: str = DEFAULT_ROUTE,
) -> VoteResult:
    """Write the vote of a person on a place: "Mark closed", "Mark open", or None to clear the vote.

    The function opens a transaction (or a savepoint in the transaction of the caller).
    """
    if status is not None and status not in STATUS_VALUES:
        raise InvalidVote("The status must be open, closed or null.")
    if origin not in ORIGINS:
        raise InvalidVote("The origin must be ui or explorer.")
    if not isinstance(place_id, int) or isinstance(place_id, bool) or place_id <= 0:
        raise PlaceNotFound("The place does not exist.")
    actor = user_actor(user_id)
    async with conn.transaction():
        cur = await conn.execute(
            "SELECT to_jsonb(p) FROM core.place p WHERE p.id = %s FOR UPDATE", (place_id,)
        )
        found = await cur.fetchone()
        if found is None:
            raise PlaceNotFound("The place does not exist.")
        old: dict[str, Any] = found[0]
        if old.get("duplicate_of") is not None:
            # The vote goes to the kept place of the duplicate group. The duplicate merge sets
            # duplicate_of to the kept place directly, so one step is enough.
            place_id = int(old["duplicate_of"])
            cur = await conn.execute(
                "SELECT to_jsonb(p) FROM core.place p WHERE p.id = %s FOR UPDATE", (place_id,)
            )
            found = await cur.fetchone()
            if found is None:
                raise PlaceNotFound("The place does not exist.")
            old = found[0]
        if status is None and old.get("status_user") is None:
            return VoteResult(place_id, str(old["status"]), False, None, 0)
        if status is not None and old.get("status_user") == status and old.get("status_user_by") == actor:
            return VoteResult(place_id, str(old["status"]), False, None, 0)

        old_locks = list(old.get(LOCK_COLUMN) or [])
        old_src = dict(old.get(SOURCE_COLUMN) or {})
        if status is None:
            new_locks = [c for c in old_locks if c not in VOTE_COLUMNS]
            new_src = {k: v for k, v in old_src.items() if k not in VOTE_COLUMNS}
        else:
            src = await _user_source_id(conn)
            new_locks = sorted(set(old_locks) | set(VOTE_COLUMNS))
            new_src = {**old_src, **{c: src for c in VOTE_COLUMNS}}
        cur = await conn.execute(
            """
            UPDATE core.place AS p
               SET status_user = %(status)s,
                   status_user_by = CASE WHEN %(status)s::text IS NULL THEN NULL ELSE %(actor)s END,
                   status_user_at = CASE WHEN %(status)s::text IS NULL THEN NULL ELSE now() END,
                   locked_fields = %(locks)s::text[], field_source = %(src)s,
                   updated_at = now(), updated_by = %(actor)s
             WHERE p.id = %(id)s
            RETURNING to_jsonb(p)
            """,
            {"status": status, "actor": actor, "locks": new_locks, "src": Jsonb(new_src), "id": place_id},
        )
        updated = await cur.fetchone()
        assert updated is not None
        new: dict[str, Any] = updated[0]

        rows: list[tuple[str, Any, Any]] = [
            (c, old.get(c), new.get(c)) for c in VOTE_COLUMNS if old.get(c) != new.get(c)
        ]
        if new_locks != old_locks:
            rows.append((LOCK_COLUMN, old_locks, new_locks))
        if new_src != old_src:
            rows.append((SOURCE_COLUMN, old_src, new_src))

        cur = await conn.execute(
            "INSERT INTO ops.change_set (actor, origin) VALUES (%s, %s) RETURNING id", (actor, origin)
        )
        cs = await cur.fetchone()
        assert cs is not None
        change_set_id = int(cs[0])
        async with conn.cursor() as acur:
            await acur.executemany(
                "INSERT INTO ops.audit_log (actor, channel, route, table_name, row_id, action, field,"
                " old_value, new_value, change_set_id)"
                " VALUES (%s, %s, %s, 'core.place', %s, 'update', %s, %s, %s, %s)",
                [
                    (
                        actor,
                        origin,
                        route,
                        str(place_id),
                        col,
                        None if o is None else Jsonb(o),
                        None if n is None else Jsonb(n),
                        change_set_id,
                    )
                    for col, o, n in rows
                ],
            )
    return VoteResult(place_id, str(new["status"]), True, change_set_id, len(rows))
