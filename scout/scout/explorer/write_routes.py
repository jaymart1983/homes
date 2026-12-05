"""Explorer write API (proposal-data-first.md section 9.4 write path, work package AUD-01).

The routes use the role scout_explorer. Each change needs a full session, the app Origin and the CSRF token.
The admin and the member can both edit core tables.
"""

from __future__ import annotations

from typing import Annotated, Any

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Path, Request, status
from pydantic import BaseModel, Field

from scout.auth.deps import check_change, get_pools, require_user
from scout.auth.sessions import SessionInfo
from scout.core import changesets
from scout.explorer import write
from scout.explorer.catalog import Table, load_catalog

router = APIRouter(
    prefix="/api/explorer", tags=["explorer"], dependencies=[Depends(require_user), Depends(check_change)]
)

_NAME = r"^[a-z_][a-z0-9_]{0,62}$"


class EditBody(BaseModel):
    key: dict[str, str | int] = Field(min_length=1, max_length=8)
    values: dict[str, Any] = Field(min_length=1, max_length=write.MAX_VALUES)
    expected: dict[str, Any] | None = Field(default=None, max_length=write.MAX_VALUES)


class KeyBody(BaseModel):
    key: dict[str, str | int] = Field(min_length=1, max_length=8)


async def _table(conn: psycopg.AsyncConnection, schema: str, table: str) -> Table:
    found = await load_catalog(conn, schema, table)
    if not found:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "The table does not exist or is not visible.")
    return found[0]


def _error(exc: Exception) -> HTTPException:
    """Map a write error to an HTTP error. The text names no secret value."""
    if isinstance(exc, (write.EditConflict, changesets.ValueConflict)):
        return HTTPException(status.HTTP_409_CONFLICT, str(exc))
    if isinstance(exc, changesets.RowNotFound):
        return HTTPException(status.HTTP_404_NOT_FOUND, str(exc))
    if isinstance(exc, (write.EditRefused, changesets.ChangeRefused)):
        return HTTPException(status.HTTP_400_BAD_REQUEST, str(exc))
    if isinstance(exc, psycopg.errors.InsufficientPrivilege):
        return HTTPException(
            status.HTTP_403_FORBIDDEN, "The explorer role cannot change this table or column."
        )
    if isinstance(exc, psycopg.errors.IntegrityError):
        name = getattr(exc.diag, "constraint_name", None)
        detail = f" Rule: {name}." if name else ""
        return HTTPException(status.HTTP_400_BAD_REQUEST, "The value breaks a rule of the table." + detail)
    if isinstance(exc, psycopg.errors.DataError):
        return HTTPException(status.HTTP_400_BAD_REQUEST, "A value does not fit the column type.")
    if isinstance(exc, psycopg.errors.QueryCanceled):
        return HTTPException(status.HTTP_504_GATEWAY_TIMEOUT, "The change took too long.")
    raise exc


_HANDLED = (
    write.EditConflict,
    write.EditRefused,
    changesets.ChangeSetError,
    psycopg.errors.InsufficientPrivilege,
    psycopg.errors.IntegrityError,
    psycopg.errors.DataError,
    psycopg.errors.QueryCanceled,
)


@router.get("/tables/{schema}/{table}/edit-info")
async def edit_info(
    request: Request,
    schema: Annotated[str, Path(pattern=_NAME)],
    table: Annotated[str, Path(pattern=_NAME)],
) -> dict:
    """Return the editable columns, the selection lists and the hide option of one table."""
    async with get_pools(request).explorer.connection() as conn:
        t = await _table(conn, schema, table)
        return await write.edit_info(conn, t)


@router.post("/tables/{schema}/{table}/edit")
async def edit_row(
    body: EditBody,
    request: Request,
    session: Annotated[SessionInfo, Depends(require_user)],
    schema: Annotated[str, Path(pattern=_NAME)],
    table: Annotated[str, Path(pattern=_NAME)],
) -> dict:
    """Change columns of one row. The change is one change set with audit rows and locks."""
    async with get_pools(request).explorer.connection() as conn:
        t = await _table(conn, schema, table)
        try:
            return await write.edit_row(conn, t, body.key, body.values, session.user_id, body.expected)
        except _HANDLED as exc:
            raise _error(exc) from None


@router.post("/tables/{schema}/{table}/hide")
async def hide_row(
    body: KeyBody,
    request: Request,
    session: Annotated[SessionInfo, Depends(require_user)],
    schema: Annotated[str, Path(pattern=_NAME)],
    table: Annotated[str, Path(pattern=_NAME)],
) -> dict:
    """Hide one row. A hidden row stays hidden after the next pull."""
    async with get_pools(request).explorer.connection() as conn:
        t = await _table(conn, schema, table)
        try:
            return await write.set_hidden(conn, t, body.key, session.user_id, True)
        except _HANDLED as exc:
            raise _error(exc) from None


@router.post("/tables/{schema}/{table}/unhide")
async def unhide_row(
    body: KeyBody,
    request: Request,
    session: Annotated[SessionInfo, Depends(require_user)],
    schema: Annotated[str, Path(pattern=_NAME)],
    table: Annotated[str, Path(pattern=_NAME)],
) -> dict:
    """Show a hidden row again."""
    async with get_pools(request).explorer.connection() as conn:
        t = await _table(conn, schema, table)
        try:
            return await write.set_hidden(conn, t, body.key, session.user_id, False)
        except _HANDLED as exc:
            raise _error(exc) from None
