"""Notifications API (AIR-PLAN section 3.4): the in-app inbox of each person.

- GET  /api/notifications?unread=1   The newest notifications and the unread count.
- POST /api/notifications/read       {ids: [...]} or {all: true}. Returns the new unread count.

A person sees the rows with his or her user id. An admin also sees the rows with no user id (system alerts,
for example provider.disabled). scout.notify.send writes the rows.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.encoders import jsonable_encoder
from psycopg.rows import dict_row
from pydantic import BaseModel, Field

from scout.api.output_filter import scrub
from scout.auth.deps import check_change, get_pools, require_user
from scout.auth.sessions import SessionInfo

router = APIRouter(
    prefix="/api/notifications",
    tags=["notifications"],
    dependencies=[Depends(require_user), Depends(check_change)],
)

User = Annotated[SessionInfo, Depends(require_user)]
LIST_LIMIT = 50

# The rows that the person can see: own rows, and the rows with no user id for an admin.
_VISIBLE = "(user_id = %(me)s OR (user_id IS NULL AND %(admin)s))"


class ReadBody(BaseModel):
    ids: list[int] | None = Field(default=None, max_length=500)
    all: bool = False


def _params(user: SessionInfo) -> dict[str, Any]:
    return {"me": user.user_id, "admin": user.role == "admin"}


async def _unread_count(conn: Any, user: SessionInfo) -> int:
    cur = await conn.execute(
        f"SELECT count(*) FROM ops.notification WHERE {_VISIBLE} AND read_at IS NULL",  # noqa: S608
        _params(user),
    )
    row = await cur.fetchone()
    return int(row[0]) if row else 0


@router.get("")
async def list_notifications(
    request: Request, user: User, unread: Annotated[int, Query(ge=0, le=1)] = 0
) -> Any:
    """Return the newest notifications of the person, and the unread count."""
    async with get_pools(request).app.connection() as conn:
        cur = conn.cursor(row_factory=dict_row)
        await cur.execute(
            f"""
            SELECT id, kind, severity, title, body, link, created_at, read_at
              FROM ops.notification
             WHERE {_VISIBLE} AND (NOT %(unread)s OR read_at IS NULL)
             ORDER BY created_at DESC, id DESC
             LIMIT %(limit)s
            """,  # noqa: S608
            {**_params(user), "unread": bool(unread), "limit": LIST_LIMIT},
        )
        items = await cur.fetchall()
        count = await _unread_count(conn, user)
    return scrub(jsonable_encoder({"items": items, "unread_count": count}))


@router.post("/read")
async def mark_read(body: ReadBody, request: Request, user: User) -> Any:
    """Mark the given notifications, or all notifications, read."""
    if not body.all and not body.ids:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Give ids or all.")
    async with get_pools(request).app.connection() as conn:
        await conn.execute(
            f"""
            UPDATE ops.notification SET read_at = now()
             WHERE {_VISIBLE} AND read_at IS NULL AND (%(all)s OR id = ANY(%(ids)s))
            """,  # noqa: S608
            {**_params(user), "all": body.all, "ids": body.ids or []},
        )
        count = await _unread_count(conn, user)
    return {"unread_count": count}
