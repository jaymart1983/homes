"""Recent changes, undo and the review list (PLAN.md sections 4.4 and 9.4, work package AUD-01).

- GET  /api/changes                      The newest change sets with actor and change count.
- GET  /api/changes/{id}                 One change set with its audit rows.
- POST /api/changes/{id}/undo            Undo one change set (role scout_explorer).
- GET  /api/changes/row?table=&row_id=   The change history of one row (provenance drawer).
- GET  /api/review?state=open            Review items with the choices of their handlers.
- POST /api/review/{id}/accept           Accept an item. The handler applies it as one change set.
- POST /api/review/{id}/reject           Reject an item.

Reads and review decisions use the role scout_app. The undo uses the role scout_explorer, the same role as
the explorer edit. Each response goes through the output filter (E-8).
"""

from __future__ import annotations

import re
from typing import Annotated, Any

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, status
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, Field

from scout.api.output_filter import scrub
from scout.auth.deps import check_change, get_pools, require_user
from scout.auth.sessions import SessionInfo
from scout.core import changesets, review

router = APIRouter(tags=["changes"], dependencies=[Depends(require_user), Depends(check_change)])

_ACTOR_USER = re.compile(r"^(?:user|ai):([1-9][0-9]{0,9})(?::(.+))?$")
_CLIENT_LABEL = {
    "claude": "Claude",
    "gemini": "Gemini",
    "mcp_other": "AI app",
    "scout_chat": "Homes chat",
    "scout_parser": "Homes AI",
    "claude-task": "Homes agent",
}


async def _user_names(conn: psycopg.AsyncConnection, actors: list[str | None]) -> dict[int, str]:
    ids = sorted({int(m.group(1)) for a in actors if a and (m := _ACTOR_USER.match(a))})
    if not ids:
        return {}
    cur = await conn.execute(
        "SELECT id, coalesce(nullif(display_name, ''), username) FROM auth.app_user WHERE id = ANY(%s)",
        (ids,),
    )
    return {int(r[0]): str(r[1]) for r in await cur.fetchall()}


def actor_label(actor: str | None, names: dict[int, str]) -> str | None:
    """Return a short text for an actor: the person, the AI client for the person, or the connector."""
    if not actor:
        return None
    m = _ACTOR_USER.match(actor)
    if m:
        person = names.get(int(m.group(1)), f"user {m.group(1)}")
        if actor.startswith("ai:"):
            client = _CLIENT_LABEL.get(m.group(2) or "", m.group(2) or "AI")
            return f"{client} for {person}"
        return person
    if actor.startswith("connector:"):
        return "Connector " + actor.split(":", 1)[1]
    return actor


def _out(value: Any) -> Any:
    return scrub(jsonable_encoder(value))


# Recent changes ---------------------------------------------------------------------------------


@router.get("/api/changes")
async def recent_changes(
    request: Request,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    before: Annotated[int | None, Query(ge=1)] = None,
) -> dict:
    """Return the newest change sets. Use next_before for the next page."""
    async with get_pools(request).app.connection() as conn:
        rows = await changesets.list_recent(conn, limit=limit, before=before)
        names = await _user_names(conn, [r["actor"] for r in rows] + [r["undone_by"] for r in rows])
    for r in rows:
        r["actor_label"] = actor_label(r["actor"], names)
        r["undone_by_label"] = actor_label(r["undone_by"], names)
        r["can_undo"] = r["undone_at"] is None and r["change_count"] > 0
    next_before = rows[-1]["id"] if len(rows) == limit else None
    return _out({"change_sets": rows, "next_before": next_before})


@router.get("/api/changes/row")
async def row_changes(
    request: Request,
    table: Annotated[str, Query(pattern=r"^[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*$", max_length=127)],
    row_id: Annotated[str, Query(min_length=1, max_length=500)],
) -> dict:
    """Return the change history of one row, newest first."""
    if table.split(".", 1)[0] == "auth":
        raise HTTPException(status.HTTP_404_NOT_FOUND, "The table does not exist or is not visible.")
    async with get_pools(request).app.connection() as conn:
        rows = await changesets.row_history(conn, table, row_id)
        names = await _user_names(conn, [r["actor"] for r in rows])
    for r in rows:
        r["actor_label"] = actor_label(r["actor"], names)
        r["ai"] = changesets.is_ai_actor(r["actor"])
    return _out({"changes": rows})


@router.get("/api/changes/{change_set_id}")
async def change_set(request: Request, change_set_id: Annotated[int, Path(ge=1)]) -> dict:
    """Return one change set with its audit rows."""
    async with get_pools(request).app.connection() as conn:
        cs = await changesets.get_change_set(conn, change_set_id)
        if cs is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "The change set does not exist.")
        rows = await changesets.get_changes(conn, change_set_id)
        names = await _user_names(conn, [cs["actor"], cs["undone_by"]] + [r["actor"] for r in rows])
    cs["actor_label"] = actor_label(cs["actor"], names)
    cs["undone_by_label"] = actor_label(cs["undone_by"], names)
    for r in rows:
        r["actor_label"] = actor_label(r["actor"], names)
    return _out({"change_set": cs, "changes": rows})


@router.post("/api/changes/{change_set_id}/undo")
async def undo_change_set(
    request: Request,
    session: Annotated[SessionInfo, Depends(require_user)],
    change_set_id: Annotated[int, Path(ge=1)],
) -> dict:
    """Undo one change set. A later change of the same value stops the undo with 409.

    A change set that changes a row of the other person (a mark, a note, a saved search) gives 403.
    """
    actor = changesets.user_actor(session.user_id)
    async with get_pools(request).explorer.connection() as conn:
        try:
            result = await changesets.undo(conn, change_set_id, actor, channel="ui", user_id=session.user_id)
        except changesets.NotOwner as exc:
            raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc)) from None
        except changesets.ChangeSetNotFound as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from None
        except changesets.AlreadyUndone as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
        except changesets.UndoConflict as exc:
            fields = sorted({f"{c['table']}.{c['field'] or 'row'}" for c in exc.conflicts})
            raise HTTPException(
                status.HTTP_409_CONFLICT, f"{exc} Changed later: {', '.join(fields)}."
            ) from None
        except changesets.ChangeSetError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
        except psycopg.errors.InsufficientPrivilege:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN, "The undo cannot change a table of this change set."
            ) from None
        except psycopg.errors.IntegrityError as exc:
            name = getattr(exc.diag, "constraint_name", None)
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "The old value breaks a rule of the table now." + (f" Rule: {name}." if name else ""),
            ) from None
    return _out(
        {"change_set_id": result.change_set_id, "restored": result.restored, "undone_at": result.undone_at}
    )


# Review list ------------------------------------------------------------------------------------


class AcceptBody(BaseModel):
    choice: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]{0,40}$")


@router.get("/api/review")
async def review_items(
    request: Request,
    state: Annotated[str, Query(pattern=r"^(open|accepted|rejected|expired)$")] = "open",
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
    before: Annotated[int | None, Query(ge=1)] = None,
) -> dict:
    """Return review items of one state, newest first, with the choices of each handler."""
    async with get_pools(request).app.connection() as conn:
        items = await review.list_items(conn, state=state, limit=limit, before=before)
        counts_cur = await conn.execute("SELECT count(*) FROM ops.review_item WHERE state = 'open'")
        open_count = (await counts_cur.fetchone() or (0,))[0]
        names = await _user_names(conn, [i.decided_by for i in items])
    out = []
    for i in items:
        d = review.describe(i)
        d["decided_by_label"] = actor_label(i.decided_by, names)
        out.append(d)
    next_before = items[-1].id if len(items) == limit else None
    return _out({"items": out, "open_count": open_count, "next_before": next_before})


def _review_error(exc: Exception) -> HTTPException:
    if isinstance(exc, review.ReviewItemNotFound):
        return HTTPException(status.HTTP_404_NOT_FOUND, str(exc))
    if isinstance(exc, (review.ReviewItemClosed, changesets.ValueConflict)):
        return HTTPException(status.HTTP_409_CONFLICT, str(exc))
    if isinstance(exc, review.NoHandler):
        return HTTPException(status.HTTP_409_CONFLICT, str(exc))
    if isinstance(exc, changesets.RowNotFound):
        return HTTPException(status.HTTP_409_CONFLICT, "The record of this item does not exist now.")
    if isinstance(exc, (review.ReviewError, changesets.ChangeSetError)):
        return HTTPException(status.HTTP_400_BAD_REQUEST, str(exc))
    if isinstance(exc, psycopg.errors.IntegrityError):
        name = getattr(exc.diag, "constraint_name", None)
        return HTTPException(
            status.HTTP_409_CONFLICT,
            "The change breaks a rule of the table." + (f" Rule: {name}." if name else ""),
        )
    raise exc


_REVIEW_ERRORS = (review.ReviewError, changesets.ChangeSetError, psycopg.errors.IntegrityError)


@router.post("/api/review/{item_id}/accept")
async def accept_item(
    request: Request,
    session: Annotated[SessionInfo, Depends(require_user)],
    item_id: Annotated[int, Path(ge=1)],
    body: AcceptBody | None = None,
) -> dict:
    """Accept an open review item. The handler applies it as one change set with the actor user:<id>."""
    async with get_pools(request).app.connection() as conn:
        try:
            d = await review.accept(conn, item_id, session.user_id, body.choice if body else None)
        except _REVIEW_ERRORS as exc:
            raise _review_error(exc) from None
    return _out(
        {"item_id": d.item_id, "state": d.state, "choice": d.choice, "change_set_id": d.change_set_id}
    )


@router.post("/api/review/{item_id}/reject")
async def reject_item(
    request: Request,
    session: Annotated[SessionInfo, Depends(require_user)],
    item_id: Annotated[int, Path(ge=1)],
) -> dict:
    """Reject an open review item. The data does not change."""
    async with get_pools(request).app.connection() as conn:
        try:
            d = await review.reject(conn, item_id, session.user_id)
        except _REVIEW_ERRORS as exc:
            raise _review_error(exc) from None
    return _out({"item_id": d.item_id, "state": d.state})
