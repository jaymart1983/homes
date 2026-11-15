"""REST taps of the proposal cards of the Scout chat tools (work package CH-4).

Design: subsystem-shared-chat.md sections 4.6 and 9.2. Service: scout.core.chat.proposals.

Routes (session cookie, role admin or member, CSRF header on each change):
- POST /api/threads/{thread_id}/messages/{message_id}/card/accept   run the action of the card
- POST /api/threads/{thread_id}/messages/{message_id}/card/dismiss  close the card with "Not now"

The request has no body. The service reads the tool and the arguments from the stored card.
The action runs as the person who taps. The cards of start_cloud_job have their own routes (CH-7).
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Request, status
from fastapi.encoders import jsonable_encoder

from scout.api.output_filter import scrub
from scout.api.plan import require_person
from scout.auth.deps import check_change, get_pools
from scout.auth.sessions import SessionInfo
from scout.core.chat import proposals
from scout.core.chat import threads as th

_STATUS = {
    "invalid": status.HTTP_400_BAD_REQUEST,
    "message_not_found": status.HTTP_404_NOT_FOUND,
    "not_a_card": status.HTTP_409_CONFLICT,
    "other_card": status.HTTP_409_CONFLICT,
    "not_open": status.HTTP_409_CONFLICT,
}

router = APIRouter(
    prefix="/api/threads/{thread_id}/messages/{message_id}/card",
    tags=["threads"],
    dependencies=[Depends(require_person), Depends(check_change)],
)

Person = Annotated[SessionInfo, Depends(require_person)]
ThreadId = Annotated[int, Path(ge=1)]
MessageId = Annotated[int, Path(ge=1)]
_ROUTE = "POST /api/threads/{id}/messages/{mid}/card/"


async def _tap(request: Request, session: SessionInfo, thread_id: int, message_id: int, action: str) -> Any:
    async with get_pools(request).app.connection() as conn:
        try:
            message = await proposals.tap(
                conn, session.user_id, thread_id, message_id, action, route=_ROUTE + action
            )
        except th.ChatError as exc:
            raise HTTPException(
                _STATUS.get(exc.code, status.HTTP_400_BAD_REQUEST),
                exc.message,
                headers={"X-Scout-Error": exc.code},
            ) from None
    return scrub(jsonable_encoder({"message": message}))


@router.post("/accept")
async def accept(request: Request, session: Person, thread_id: ThreadId, message_id: MessageId) -> dict:
    """Run the action of a proposal card as the person who taps. The card gets the state done or failed."""
    return await _tap(request, session, thread_id, message_id, "accept")


@router.post("/dismiss")
async def dismiss(request: Request, session: Person, thread_id: ThreadId, message_id: MessageId) -> dict:
    """Close a proposal card with "Not now". No data changes."""
    return await _tap(request, session, thread_id, message_id, "dismiss")
