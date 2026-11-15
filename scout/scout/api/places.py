"""Place status API: "Mark closed" and "Mark open" (work package AI-10).

Routes:
- GET  /api/places/{id}/status   the status, its reason and each vote (place card).
- POST /api/places/{id}/status   body {"status": "open" | "closed" | null}. Writes the vote of the person.
  null clears the person vote. Then the source votes decide the status again.

Rules:
- Each route needs a full session. A change needs the CSRF token and the app origin.
- The vote of a person wins over each source. The next Overture or OSM load keeps it.
- Each vote writes one change set and one audit row for each changed column (scout.core.place_status).
- The MCP server has no tool for this. An AI client sends a place_status_vote item with send_to_scout,
  and the item goes to the review list (PLAN.md section 7.4).
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, status
from pydantic import BaseModel, ConfigDict

from scout.api.db import Pools
from scout.api.output_filter import scrub
from scout.auth.deps import check_change, get_pools, require_user
from scout.auth.sessions import SessionInfo
from scout.core import place_status

PoolsDep = Annotated[Pools, Depends(get_pools)]
SessionDep = Annotated[SessionInfo, Depends(require_user)]
PlaceId = Annotated[int, Path(ge=1, le=2**63 - 1)]

router = APIRouter(
    prefix="/api/places", tags=["places"], dependencies=[Depends(require_user), Depends(check_change)]
)


class StatusVote(BaseModel):
    """The body of a vote."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["open", "closed"] | None


@router.get("/{place_id}/status")
async def get_status(place_id: PlaceId, session: SessionDep, pools: PoolsDep) -> dict[str, Any]:
    """Return the open status of a place, the vote that decided it and each vote."""
    async with pools.app.connection() as conn:
        payload = await place_status.get_place_status(conn, place_id, viewer_user_id=session.user_id)
    if payload is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "The place does not exist.")
    return scrub(payload)


@router.post("/{place_id}/status")
async def set_status(
    place_id: PlaceId, body: StatusVote, session: SessionDep, pools: PoolsDep
) -> dict[str, Any]:
    """Write the vote of the person: "Mark closed", "Mark open", or null to clear the vote."""
    async with pools.app.connection() as conn:
        try:
            result = await place_status.set_place_status(
                conn,
                place_id,
                body.status,
                user_id=session.user_id,
                origin="ui",
                route=f"/api/places/{place_id}/status",
            )
        except place_status.PlaceNotFound:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "The place does not exist.") from None
        except place_status.InvalidVote as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
        # A vote on a duplicate row goes to the kept place. The payload names the kept place.
        payload = await place_status.get_place_status(conn, result.place_id, viewer_user_id=session.user_id)
    assert payload is not None
    payload["changed"] = result.changed
    payload["change_set_id"] = result.change_set_id
    return scrub(payload)
