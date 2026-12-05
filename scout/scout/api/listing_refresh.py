"""Listing refresh routes of the listing panel (2026-11-18). The rules are in scout.core.listing_refresh.

- POST /api/listings/{id}/refresh: the panel calls it when a person opens a listing. The server queues one
  on-demand detail refresh only when the listing needs it, at most one each 24 hours. It sends no request.
- GET /api/listings/{id}/refresh: the state of the refresh row. The panel polls it while the state is
  "queued". At "done" the panel loads the listing again and shows the new photos and facts.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Request, status

from scout.auth.deps import check_change, get_pools, require_user
from scout.auth.sessions import SessionInfo
from scout.core import listing_refresh as lr

router = APIRouter(
    prefix="/api", tags=["listings"], dependencies=[Depends(require_user), Depends(check_change)]
)

User = Annotated[SessionInfo, Depends(require_user)]
ListingId = Annotated[int, Path(ge=1, le=2**62)]


@router.post("/listings/{listing_id}/refresh")
async def post_refresh(listing_id: ListingId, request: Request, user: User) -> dict:
    """Queue one on-demand refresh when the listing needs it. Return the refresh state."""
    async with get_pools(request).app.connection() as conn:
        state = await lr.request_on_demand(conn, listing_id, f"user:{user.user_id}")
    if state is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "The listing does not exist.")
    return state


@router.get("/listings/{listing_id}/refresh")
async def get_refresh(listing_id: ListingId, request: Request) -> dict:
    """Return the refresh state of the listing. State null means no refresh row."""
    async with get_pools(request).app.connection() as conn:
        return await lr.read_state(conn, listing_id)
