"""Photo criteria editor API (subsystem-ai-agents.md section 5.3, PLAN.md section 13.7 row AG-2).

- GET  /api/criteria                                     Saved searches with criteria, versions and limits.
- GET  /api/criteria/{search_id}                         Criteria, version and change history of one search.
- POST /api/criteria/{search_id}                         Add a criterion.
- POST /api/criteria/{search_id}/{criterion_id}          Change fields of a criterion.
- POST /api/criteria/{search_id}/{criterion_id}/remove   Remove a criterion (active false).
- GET  /api/criteria/{search_id}/{criterion_id}/recent   "Test this criterion": the last 20 verdicts.

The undo of a change uses POST /api/changes/{id}/undo (scout/scout/api/changes.py).
Each write goes through scout/scout/core/criteria.py with the actor user:<id> and the origin ui.
There is no MCP write tool for criteria. Each response goes through the output filter (E-8).
"""

from __future__ import annotations

from typing import Annotated, Any

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Path, Request, status
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, Field

from scout.api.changes import actor_label
from scout.api.output_filter import scrub
from scout.auth.deps import check_change, get_pools, require_user
from scout.auth.sessions import SessionInfo
from scout.core import changesets, criteria

router = APIRouter(tags=["criteria"], dependencies=[Depends(require_user), Depends(check_change)])

SearchId = Annotated[int, Path(ge=1, le=2**62)]
CriterionId = Annotated[int, Path(ge=1, le=2**62)]


class AddBody(BaseModel):
    criterion: dict[str, Any]
    expected_version: int | None = Field(default=None, ge=1)


class ChangeBody(BaseModel):
    changes: dict[str, Any]
    expected_version: int | None = Field(default=None, ge=1)


class RemoveBody(BaseModel):
    expected_version: int | None = Field(default=None, ge=1)


def _out(value: Any) -> Any:
    return scrub(jsonable_encoder(value))


def _error(exc: Exception) -> HTTPException:
    if isinstance(exc, criteria.CriterionNotFound):
        return HTTPException(status.HTTP_404_NOT_FOUND, str(exc))
    if isinstance(exc, (criteria.CriteriaLimit, criteria.VersionConflict)):
        return HTTPException(status.HTTP_409_CONFLICT, str(exc))
    if isinstance(exc, (criteria.CriteriaError, changesets.ChangeSetError)):
        return HTTPException(status.HTTP_400_BAD_REQUEST, str(exc))
    if isinstance(exc, psycopg.errors.IntegrityError):
        name = getattr(exc.diag, "constraint_name", None)
        return HTTPException(
            status.HTTP_409_CONFLICT,
            "The change breaks a rule of the criteria table." + (f" Rule: {name}." if name else ""),
        )
    raise exc


_ERRORS = (criteria.CriteriaError, changesets.ChangeSetError, psycopg.errors.IntegrityError)


async def _names(conn: psycopg.AsyncConnection, actors: list[str | None]) -> dict[int, str]:
    ids = sorted(
        {
            int(a.split(":")[1])
            for a in actors
            if a and a.split(":")[0] in ("user", "ai") and a.count(":") >= 1
        }
    )
    if not ids:
        return {}
    cur = await conn.execute(
        "SELECT id, coalesce(nullif(display_name, ''), username) FROM auth.app_user WHERE id = ANY(%s)",
        (ids,),
    )
    return {int(r[0]): str(r[1]) for r in await cur.fetchall()}


@router.get("/api/criteria")
async def searches(request: Request) -> dict:
    """Return each saved search with criteria, with the version and the counts."""
    async with get_pools(request).app.connection() as conn:
        rows = await criteria.list_searches(conn)
    return _out(
        {
            "searches": rows,
            "limits": {
                "max_active": criteria.MAX_ACTIVE,
                "max_searches": criteria.MAX_SCREENED_SEARCHES,
            },
        }
    )


@router.get("/api/criteria/{search_id}")
async def search_criteria(request: Request, search_id: SearchId) -> dict:
    """Return the criteria of one search (removed ones included), the version and the change history."""
    async with get_pools(request).app.connection() as conn:
        rows = await criteria.list_criteria(conn, search_id)
        version = await criteria.get_version(conn, search_id)
        hist = await criteria.history(conn, search_id)
        names = await _names(conn, [h["actor"] for h in hist] + [h["undone_by"] for h in hist])
        search_name = (await criteria.search_names(conn, [search_id])).get(search_id)
    for h in hist:
        h["actor_label"] = actor_label(h["actor"], names)
        h["undone_by_label"] = actor_label(h["undone_by"], names)
        h["ai"] = changesets.is_ai_actor(h["actor"])
    return _out(
        {
            "saved_search_id": search_id,
            "name": search_name,
            "criteria_version": version,
            "live_count": sum(1 for r in rows if r["live"]),
            "max_active": criteria.MAX_ACTIVE,
            "criteria": rows,
            "history": hist,
        }
    )


def _result(r: criteria.SaveResult) -> dict:
    return _out(
        {
            "criterion_id": r.criterion_id,
            "criteria_version": r.criteria_version,
            "change_set_id": r.change_set_id,
            "changed": r.changed,
            "created": r.created,
        }
    )


@router.post("/api/criteria/{search_id}")
async def add_criterion(
    request: Request,
    session: Annotated[SessionInfo, Depends(require_user)],
    search_id: SearchId,
    body: AddBody,
) -> dict:
    """Add a criterion. A removed criterion with the same key comes back with the new values."""
    async with get_pools(request).app.connection() as conn:
        cs = changesets.create(conn, changesets.user_actor(session.user_id), "ui", route="criteria.add")
        try:
            r = await criteria.add(cs, search_id, body.criterion, expected_version=body.expected_version)
        except _ERRORS as exc:
            raise _error(exc) from None
    return _result(r)


@router.post("/api/criteria/{search_id}/{criterion_id}")
async def change_criterion(
    request: Request,
    session: Annotated[SessionInfo, Depends(require_user)],
    search_id: SearchId,
    criterion_id: CriterionId,
    body: ChangeBody,
) -> dict:
    """Change fields of one criterion. The key cannot change."""
    async with get_pools(request).app.connection() as conn:
        cs = changesets.create(conn, changesets.user_actor(session.user_id), "ui", route="criteria.change")
        try:
            r = await criteria.change(
                cs, search_id, criterion_id, body.changes, expected_version=body.expected_version
            )
        except _ERRORS as exc:
            raise _error(exc) from None
    return _result(r)


@router.post("/api/criteria/{search_id}/{criterion_id}/remove")
async def remove_criterion(
    request: Request,
    session: Annotated[SessionInfo, Depends(require_user)],
    search_id: SearchId,
    criterion_id: CriterionId,
    body: RemoveBody | None = None,
) -> dict:
    """Remove a criterion: active becomes false. The row and its findings stay."""
    async with get_pools(request).app.connection() as conn:
        cs = changesets.create(conn, changesets.user_actor(session.user_id), "ui", route="criteria.remove")
        try:
            r = await criteria.remove(
                cs, search_id, criterion_id, expected_version=body.expected_version if body else None
            )
        except _ERRORS as exc:
            raise _error(exc) from None
    return _result(r)


@router.get("/api/criteria/{search_id}/{criterion_id}/recent")
async def recent_verdicts(request: Request, search_id: SearchId, criterion_id: CriterionId) -> dict:
    """Return the verdicts of the last 20 screened listings for one criterion. No AI request."""
    async with get_pools(request).app.connection() as conn:
        found = await criteria.get_criterion(conn, criterion_id)
        if found is None or int(found["saved_search_id"]) != search_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "The criterion does not exist in this search.")
        rows = await criteria.recent_findings(conn, criterion_id)
    return _out({"criterion_id": criterion_id, "label": found["label"], "verdicts": rows})
