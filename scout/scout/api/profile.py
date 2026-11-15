"""Journal and Profile API of the Plan destination (work package JRN-02, PLAN.md sections 4.5, 8.2 and 9.4).

- GET   /api/journal                                  Done journal entries, newest first, with evidence links.
- GET   /api/profile                                  Profile items by person and topic, persons and topics.
- POST  /api/profile/items                            Add an item that a person wrote.
- PATCH /api/profile/items/{id}                       Edit an item. The edit also locks the item.
- POST  /api/profile/items/{id}/lock                  Lock an item. The journal job then cannot change it.
- POST  /api/profile/items/{id}/unlock                Remove the lock.
- POST  /api/profile/items/{id}/reject                Reject an item. It leaves the profile.
- POST  /api/profile/items/{id}/restore               Make a rejected item active again.
- POST  /api/profile/changes/{change_set_id}/undo     Undo one profile change set.
- POST  /api/profile/items/{id}/criterion-suggestion  Add a criterion_suggestion review item.

"Pin" on a journal entry uses POST /api/plan/pins (scout/api/plan.py) with the message id of the entry.

Rules:
- Each route needs a full session of a person (role admin or member). An agent session gets 403.
- Each change request needs the Origin header and the CSRF token (check_change).
- The service (scout.core.profile) writes each change as one change set with its ops.audit_log rows.
- The undo uses the role scout_app, because scout_explorer cannot change core.preference_item.
- Each response goes through the output filter (E-8). Each text is data. The web app shows it as text.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response, status
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, ConfigDict, Field

from scout.api.output_filter import scrub
from scout.api.plan import require_person
from scout.auth import oauth_config as cfg
from scout.auth.deps import check_change, get_pools
from scout.auth.sessions import SessionInfo
from scout.core import changesets, criteria, profile

_STATUS = {
    "invalid": status.HTTP_400_BAD_REQUEST,
    "change_not_profile": status.HTTP_400_BAD_REQUEST,
    "item_not_found": status.HTTP_404_NOT_FOUND,
    "search_not_found": status.HTTP_404_NOT_FOUND,
    "not_active": status.HTTP_409_CONFLICT,
    "not_rejected": status.HTTP_409_CONFLICT,
}

router = APIRouter(tags=["profile"], dependencies=[Depends(require_person), Depends(check_change)])

Person = Annotated[SessionInfo, Depends(require_person)]
ItemId = Annotated[int, Path(ge=1, le=2**62)]
Polarity = Literal["likes", "dislikes", "must", "avoid"]
Statement = Annotated[str, Field(min_length=1, max_length=profile.MAX_STATEMENT)]
Strength = Annotated[int, Field(ge=1, le=profile.MAX_STRENGTH, strict=True)]
TopicKey = Annotated[str, Field(min_length=1, max_length=32)]


class ItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    statement: Statement
    topic: TopicKey
    polarity: Polarity
    strength: Strength = profile.DEFAULT_STRENGTH
    person_user_id: int | None = Field(default=None, ge=1)


class ItemPatch(BaseModel):
    """The changed fields of an item. Only the given fields change."""

    model_config = ConfigDict(extra="forbid")

    statement: Statement | None = None
    topic: TopicKey | None = None
    polarity: Polarity | None = None
    strength: Strength | None = None
    person_user_id: int | None = Field(default=None, ge=1)


class SuggestionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    saved_search_id: int = Field(ge=1, le=2**62)
    where_visible: Literal["interior", "exterior", "view", "any"]
    label: str | None = Field(default=None, max_length=60)
    definition: str | None = Field(default=None, max_length=400)
    importance: Literal["must", "nice"] | None = None


def _out(value: Any) -> Any:
    return scrub(jsonable_encoder(value))


def _origin(request: Request) -> str:
    return cfg.issuer(request.app.state.settings.public_origin)


def _http(exc: profile.ProfileError) -> HTTPException:
    # The web app shows detail as text. The stable code goes in a header.
    return HTTPException(
        _STATUS.get(exc.code, status.HTTP_400_BAD_REQUEST), exc.message, headers={"X-Scout-Error": exc.code}
    )


def _db_error(exc: psycopg.errors.IntegrityError) -> HTTPException:
    name = getattr(exc.diag, "constraint_name", None)
    return HTTPException(
        status.HTTP_409_CONFLICT,
        "The change breaks a rule of the profile table." + (f" Rule: {name}." if name else ""),
    )


_ERRORS = (profile.ProfileError, changesets.ChangeSetError, psycopg.errors.IntegrityError)


def _error(exc: Exception) -> HTTPException:
    if isinstance(exc, profile.ProfileError):
        return _http(exc)
    if isinstance(exc, changesets.ChangeSetNotFound):
        return HTTPException(status.HTTP_404_NOT_FOUND, str(exc))
    if isinstance(exc, changesets.AlreadyUndone):
        return HTTPException(status.HTTP_409_CONFLICT, str(exc))
    if isinstance(exc, changesets.UndoConflict):
        fields = sorted({str(c.get("field") or "row") for c in exc.conflicts})
        return HTTPException(status.HTTP_409_CONFLICT, f"{exc} Changed later: {', '.join(fields)}.")
    if isinstance(exc, changesets.RowNotFound):
        return HTTPException(status.HTTP_404_NOT_FOUND, "The profile item does not exist.")
    if isinstance(exc, changesets.ChangeSetError):
        return HTTPException(status.HTTP_400_BAD_REQUEST, str(exc))
    if isinstance(exc, psycopg.errors.IntegrityError):
        return _db_error(exc)
    raise exc


# Read -------------------------------------------------------------------------------------------


@router.get("/api/journal")
async def journal(
    request: Request,
    kind: Annotated[Literal["daily", "weekly"] | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=profile.JOURNAL_PAGE_MAX)] = profile.JOURNAL_PAGE,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
) -> dict:
    """Return one page of journal entries, newest first. Each summary item has its evidence links."""
    async with get_pools(request).app.connection() as conn:
        entries, more = await profile.list_entries(
            conn, _origin(request), kind=kind, limit=limit, offset=offset
        )
        thread_id = await profile.journal_thread_id(conn)
    return _out(
        {"entries": entries, "next_offset": offset + len(entries) if more else None, "thread_id": thread_id}
    )


@router.get("/api/profile")
async def get_profile(
    request: Request, session: Person, state: Annotated[Literal["active", "rejected"], Query()] = "active"
) -> dict:
    """Return the profile items by person and topic, with the persons and the topics for the forms."""
    async with get_pools(request).app.connection() as conn:
        items, more = await profile.list_items(conn, _origin(request), state=state)
        persons = await profile.persons(conn)
        topics = await profile.topics(conn)
    return _out(
        {
            "items": items,
            "truncated": more,
            "persons": persons,
            "topics": topics,
            "viewer_id": session.user_id,
        }
    )


# Change -----------------------------------------------------------------------------------------


async def _result(request: Request, conn: psycopg.AsyncConnection, res: profile.ChangeResult) -> dict:
    item = await profile.get_item(conn, _origin(request), res.item_id)
    return _out({"item": item, "change_set_id": res.change_set_id, "changed": res.changed})


@router.post("/api/profile/items", status_code=status.HTTP_201_CREATED)
async def add_item(request: Request, session: Person, body: ItemIn) -> dict:
    """Add an item that a person wrote. The item is locked."""
    async with get_pools(request).app.connection() as conn:
        try:
            res = await profile.add_item(conn, session.user_id, **body.model_dump())
        except _ERRORS as exc:
            raise _error(exc) from None
        return await _result(request, conn, res)


@router.patch("/api/profile/items/{item_id}")
async def edit_item(request: Request, session: Person, item_id: ItemId, body: ItemPatch) -> dict:
    """Change fields of an active item. A real change also locks the item."""
    changes = body.model_dump(exclude_unset=True)
    for name in ("statement", "topic", "polarity", "strength"):
        if name in changes and changes[name] is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"The field {name} cannot be empty.")
    if not changes:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "The change has no field.")
    async with get_pools(request).app.connection() as conn:
        try:
            res = await profile.edit_item(conn, session.user_id, item_id, changes)
            return await _result(request, conn, res)
        except _ERRORS as exc:
            raise _error(exc) from None


def _action(name: str) -> Any:
    async def run(request: Request, session: Person, item_id: ItemId) -> dict:
        async with get_pools(request).app.connection() as conn:
            try:
                if name == "lock":
                    res = await profile.set_locked(conn, session.user_id, item_id, True)
                elif name == "unlock":
                    res = await profile.set_locked(
                        conn, session.user_id, item_id, False, route="profile.unlock"
                    )
                elif name == "reject":
                    res = await profile.reject_item(conn, session.user_id, item_id)
                else:
                    res = await profile.restore_item(conn, session.user_id, item_id)
                return await _result(request, conn, res)
            except _ERRORS as exc:
                raise _error(exc) from None

    run.__name__ = f"{name}_item"
    run.__doc__ = f"Apply the action {name} to one profile item. Return the item and the change set id."
    return run


for _name in ("lock", "unlock", "reject", "restore"):
    router.post(f"/api/profile/items/{{item_id}}/{_name}")(_action(_name))


@router.post("/api/profile/changes/{change_set_id}/undo")
async def undo_change(
    request: Request, session: Person, change_set_id: Annotated[int, Path(ge=1, le=2**62)]
) -> dict:
    """Undo one profile change set. A later change of the same value stops the undo with 409."""
    async with get_pools(request).app.connection() as conn:
        try:
            result, item_ids = await profile.undo_change(conn, session.user_id, change_set_id)
        except _ERRORS as exc:
            raise _error(exc) from None
        items = await profile.get_items(conn, _origin(request), item_ids)
    return _out(
        {
            "change_set_id": result.change_set_id,
            "restored": result.restored,
            "undone_at": result.undone_at,
            "items": items,
        }
    )


@router.post("/api/profile/items/{item_id}/criterion-suggestion", status_code=status.HTTP_201_CREATED)
async def suggest_criterion(
    request: Request, response: Response, session: Person, item_id: ItemId, body: SuggestionIn
) -> dict:
    """Add one criterion_suggestion review item from a profile item. The photo criteria do not change."""
    async with get_pools(request).app.connection() as conn:
        try:
            review_id, created = await profile.suggest_criterion(
                conn,
                session.user_id,
                item_id,
                body.saved_search_id,
                where_visible=body.where_visible,
                label=body.label,
                definition=body.definition,
                importance=body.importance,
            )
        except profile.ProfileError as exc:
            raise _http(exc) from None
        except criteria.CriteriaError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    if not created:
        response.status_code = status.HTTP_200_OK
    return _out({"review_item_id": review_id, "created": created})
