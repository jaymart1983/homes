"""Cloud job cards API of the shared chat (work package CH-7).

Design: subsystem-shared-chat.md sections 4.6, 5b.2 and 5b.3.

- POST /api/threads/{id}/messages/{mid}/cloud-job/start     Tap Start on a proposal card.
- POST /api/threads/{id}/messages/{mid}/cloud-job/dismiss   Tap "Not now" on a proposal card.
- GET  /api/threads/{id}/messages/{mid}/cloud-job           The job card: text, job state and buttons.
- POST /api/threads/{id}/messages/{mid}/cloud-job/cancel    Tap Cancel on a queued job card.
- POST /api/threads/{id}/messages/{mid}/cloud-job/retry     Tap "Try again" on a failed job card.

Rules:
- Each route needs a full session of a person (role admin or member). An agent session gets 403.
- Each change request needs the Origin header and the CSRF token (check_change).
- A request has no body. The service reads the job arguments from the stored card. A client thus
  cannot start a job that the card does not show.
- A tap writes job rows only. It never calls the fire endpoint. Only the worker fires a job.
- Only the admin gets the cloud session URL.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Request, status
from fastapi.encoders import jsonable_encoder

from scout.api.output_filter import scrub
from scout.api.plan import require_person
from scout.auth.deps import check_change, get_pools
from scout.auth.sessions import SessionInfo
from scout.core.chat import cloud_jobs as cj
from scout.core.chat import threads as th

_STATUS = {
    "invalid": status.HTTP_400_BAD_REQUEST,
    "ref_not_found": status.HTTP_409_CONFLICT,
    "thread_not_found": status.HTTP_404_NOT_FOUND,
    "message_not_found": status.HTTP_404_NOT_FOUND,
    "not_a_job_card": status.HTTP_409_CONFLICT,
    "card_closed": status.HTTP_409_CONFLICT,
    "not_chat_job": status.HTTP_409_CONFLICT,
    "not_queued": status.HTTP_409_CONFLICT,
    "not_failed": status.HTTP_409_CONFLICT,
    "read_only": status.HTTP_409_CONFLICT,
    "archived": status.HTTP_409_CONFLICT,
}

router = APIRouter(
    prefix="/api/threads/{thread_id}/messages/{message_id}/cloud-job",
    tags=["threads"],
    dependencies=[Depends(require_person), Depends(check_change)],
)

Person = Annotated[SessionInfo, Depends(require_person)]
ThreadId = Annotated[int, Path(ge=1)]
MessageId = Annotated[int, Path(ge=1)]
_ROUTE = "POST /api/threads/{id}/messages/{mid}/cloud-job/"


def _http(exc: th.ChatError) -> HTTPException:
    return HTTPException(
        _STATUS.get(exc.code, status.HTTP_400_BAD_REQUEST), exc.message, headers={"X-Scout-Error": exc.code}
    )


def _out(value: Any) -> Any:
    return scrub(jsonable_encoder(value))


@router.post("/start")
async def start(request: Request, session: Person, thread_id: ThreadId, message_id: MessageId) -> dict:
    """Start the job of a proposal card. The result status is queued, watching or not_possible."""
    async with get_pools(request).app.connection() as conn:
        try:
            result = await cj.start_from_card(
                conn,
                user_id=session.user_id,
                thread_id=thread_id,
                message_id=message_id,
                route=_ROUTE + "start",
            )
        except th.ChatError as exc:
            raise _http(exc) from None
    return _out(result.as_json())


@router.post("/dismiss")
async def dismiss(request: Request, session: Person, thread_id: ThreadId, message_id: MessageId) -> dict:
    """Close a proposal card with "Not now". No job is written."""
    async with get_pools(request).app.connection() as conn:
        try:
            await cj.dismiss_card(
                conn,
                user_id=session.user_id,
                thread_id=thread_id,
                message_id=message_id,
                route=_ROUTE + "dismiss",
            )
        except th.ChatError as exc:
            raise _http(exc) from None
    return {"status": "dismissed"}


@router.get("")
async def card(request: Request, session: Person, thread_id: ThreadId, message_id: MessageId) -> dict:
    """Return the job card of a job_status message."""
    async with get_pools(request).app.connection() as conn:
        try:
            view = await cj.card_view(conn, thread_id, message_id, admin=session.role == "admin")
        except th.ChatError as exc:
            raise _http(exc) from None
    return _out({"card": view})


@router.post("/cancel")
async def cancel(request: Request, session: Person, thread_id: ThreadId, message_id: MessageId) -> dict:
    """Cancel the queued chat job of a job card."""
    async with get_pools(request).app.connection() as conn:
        try:
            view = await cj.cancel_job(
                conn,
                user_id=session.user_id,
                thread_id=thread_id,
                message_id=message_id,
                route=_ROUTE + "cancel",
            )
        except th.ChatError as exc:
            raise _http(exc) from None
    return _out({"card": view})


@router.post("/retry")
async def retry(request: Request, session: Person, thread_id: ThreadId, message_id: MessageId) -> dict:
    """Queue a new job for a failed job card, inside the same limits."""
    async with get_pools(request).app.connection() as conn:
        try:
            result = await cj.retry_job(
                conn,
                user_id=session.user_id,
                thread_id=thread_id,
                message_id=message_id,
                route=_ROUTE + "retry",
            )
        except th.ChatError as exc:
            raise _http(exc) from None
    return _out(result.as_json())
