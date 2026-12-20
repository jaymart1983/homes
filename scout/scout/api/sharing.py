"""Sharing and collaboration API routes (whole-account and granular item sharing)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from scout.auth.deps import check_change, get_pools, require_user
from scout.auth.sessions import SessionInfo
from scout.core import sharing

router = APIRouter(
    prefix="/api/sharing",
    tags=["sharing"],
    dependencies=[Depends(require_user), Depends(check_change)],
)


class AccountShareBody(BaseModel):
    user_id: int = Field(ge=1)
    permission: sharing.Permission = "edit"


class ItemShareBody(BaseModel):
    user_id: int = Field(ge=1)
    item_type: sharing.ItemType
    item_id: int = Field(ge=1)
    permission: sharing.Permission = "view"


async def _ensure_active_target(conn, target_user_id: int, caller_id: int) -> None:
    if target_user_id == caller_id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "You cannot share with yourself.")
    cur = await conn.execute(
        """
        SELECT 1 FROM auth.app_user
         WHERE id = %s AND disabled_at IS NULL AND role IN ('admin', 'member')
        """,
        (target_user_id,),
    )
    if await cur.fetchone() is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found.")


@router.get("/people")
async def list_people(
    request: Request,
    session: Annotated[SessionInfo, Depends(require_user)],
) -> dict[str, Any]:
    """List active users available to share with."""
    async with get_pools(request).app.connection() as conn:
        people = await sharing.list_shareable_people(conn, session.user_id)
    return {"people": people}


@router.get("/account")
async def get_account_shares(
    request: Request,
    session: Annotated[SessionInfo, Depends(require_user)],
) -> dict[str, Any]:
    """List whole-account shares (outgoing and incoming)."""
    async with get_pools(request).app.connection() as conn:
        return await sharing.list_account_shares(conn, session.user_id)


@router.post("/account", status_code=status.HTTP_201_CREATED)
async def create_or_update_account_share(
    body: AccountShareBody,
    request: Request,
    session: Annotated[SessionInfo, Depends(require_user)],
) -> dict[str, Any]:
    """Share caller's entire account data with another user (view or edit)."""
    async with get_pools(request).app.connection() as conn:
        await _ensure_active_target(conn, body.user_id, session.user_id)
        share = await sharing.upsert_account_share(
            conn,
            owner_user_id=session.user_id,
            shared_with_user_id=body.user_id,
            permission=body.permission,
        )
    return {"share": share}


@router.delete("/account/{target_user_id}")
async def revoke_outgoing_account_share(
    target_user_id: int,
    request: Request,
    session: Annotated[SessionInfo, Depends(require_user)],
) -> dict[str, str]:
    """Stop sharing caller's account with target_user_id."""
    async with get_pools(request).app.connection() as conn:
        removed = await sharing.delete_account_share(
            conn, owner_user_id=session.user_id, shared_with_user_id=target_user_id
        )
    if not removed:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Share not found.")
    return {"status": "removed"}


@router.delete("/account/incoming/{owner_user_id}")
async def leave_incoming_account_share(
    owner_user_id: int,
    request: Request,
    session: Annotated[SessionInfo, Depends(require_user)],
) -> dict[str, str]:
    """Leave an account share that owner_user_id granted to the caller."""
    async with get_pools(request).app.connection() as conn:
        removed = await sharing.delete_account_share(
            conn, owner_user_id=owner_user_id, shared_with_user_id=session.user_id
        )
    if not removed:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Share not found.")
    return {"status": "removed"}


@router.get("/items")
async def get_item_shares(
    request: Request,
    session: Annotated[SessionInfo, Depends(require_user)],
    item_type: Annotated[sharing.ItemType | None, Query()] = None,
    item_id: Annotated[int | None, Query(ge=1)] = None,
) -> dict[str, Any]:
    """List outgoing and incoming item shares, optionally filtered by item_type and item_id."""
    async with get_pools(request).app.connection() as conn:
        return await sharing.list_item_shares(conn, session.user_id, item_type=item_type, item_id=item_id)


@router.post("/items", status_code=status.HTTP_201_CREATED)
async def create_or_update_item_share(
    body: ItemShareBody,
    request: Request,
    session: Annotated[SessionInfo, Depends(require_user)],
) -> dict[str, Any]:
    """Share a specific File, Saved Search, Saved Area, Listing mark, or Mortgage profile."""
    async with get_pools(request).app.connection() as conn:
        await _ensure_active_target(conn, body.user_id, session.user_id)
        owns = await sharing.verify_item_ownership(
            conn,
            owner_user_id=session.user_id,
            item_type=body.item_type,
            item_id=body.item_id,
        )
        if not owns:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                "You can only share items that you own.",
            )
        share = await sharing.upsert_item_share(
            conn,
            owner_user_id=session.user_id,
            shared_with_user_id=body.user_id,
            item_type=body.item_type,
            item_id=body.item_id,
            permission=body.permission,
        )
    return {"share": share}


@router.delete("/items/{share_id}")
async def remove_item_share(
    share_id: int,
    request: Request,
    session: Annotated[SessionInfo, Depends(require_user)],
) -> dict[str, str]:
    """Revoke or leave an item-level share."""
    async with get_pools(request).app.connection() as conn:
        removed = await sharing.delete_item_share(conn, user_id=session.user_id, share_id=share_id)
    if not removed:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Share not found.")
    return {"status": "removed"}
