"""Threads API of the shared chat (work package CH-2).

Design: subsystem-shared-chat.md sections 4.2 to 4.4, 5.1, 7.1, 7.2 and 11 (row CH-2).

- GET   /api/threads                              Threads, the newest activity first, with the unread count.
- POST  /api/threads                              Create a thread (title, optional subject, answer rule).
- GET   /api/threads/{id}                         One thread with the read marks ("Seen by").
- PATCH /api/threads/{id}                         Change the title, the answer rule or the archive state.
- GET   /api/threads/{id}/messages                One page of messages, oldest first.
- POST  /api/threads/{id}/messages                Post a message. "@scout" or ask_scout can queue an AI turn.
- PATCH /api/threads/{id}/messages/{mid}          Edit an own message. Another author gives 403.
- POST  /api/threads/{id}/messages/{mid}/hide     Hide an own message. The row stays.
- POST  /api/threads/{id}/read                    Move the read mark of the person forward.
- POST  /api/threads/{id}/messages/{mid}/stop     Stop the AI reply that Scout writes now (CH-8).
- GET   /api/threads/{id}/streaming               The text and next_seq of each reply in progress (CH-8).
- GET   /api/threads/{id}/chips                   The record chips of the thread with their map points (CH-8).

The pin route is POST /api/plan/pins (scout/api/plan.py), because a pin writes a Scouting note.

Rules:
- Each route needs a full session of a person (role admin or member). An agent session gets 403.
- Each change request needs the Origin header and the CSRF token (check_change).
- The server sets the author from the session. The request cannot set it.
- The service (scout.core.chat.threads) writes each change and its ops.audit_log row.
- Each response goes through the output filter (E-8). Message text is data. The web app shows it as text.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response, status
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, Field

from scout.api.output_filter import scrub
from scout.api.plan import require_person
from scout.auth.deps import check_change, get_pools
from scout.auth.sessions import SessionInfo
from scout.core.chat import thread_view as tv
from scout.core.chat import threads as th

_STATUS = {
    "invalid": status.HTTP_400_BAD_REQUEST,
    "ref_not_found": status.HTTP_400_BAD_REQUEST,
    "not_author": status.HTTP_403_FORBIDDEN,
    "not_a_reply": status.HTTP_409_CONFLICT,
    "thread_not_found": status.HTTP_404_NOT_FOUND,
    "message_not_found": status.HTTP_404_NOT_FOUND,
    "read_only": status.HTTP_409_CONFLICT,
    "archived": status.HTTP_409_CONFLICT,
    "message_hidden": status.HTTP_409_CONFLICT,
    "message_not_done": status.HTTP_409_CONFLICT,
    "not_pinnable": status.HTTP_409_CONFLICT,
    "client_msg_id_used": status.HTTP_409_CONFLICT,
}

router = APIRouter(
    prefix="/api/threads",
    tags=["threads"],
    dependencies=[Depends(require_person), Depends(check_change)],
)

Person = Annotated[SessionInfo, Depends(require_person)]
ThreadId = Annotated[int, Path(ge=1)]
MessageId = Annotated[int, Path(ge=1)]


def chat_http(exc: th.ChatError) -> HTTPException:
    """Return the HTTP error of a refused chat change. The stable code goes in a header."""
    return HTTPException(
        _STATUS.get(exc.code, status.HTTP_400_BAD_REQUEST), exc.message, headers={"X-Scout-Error": exc.code}
    )


def _out(value: Any) -> Any:
    return scrub(jsonable_encoder(value))


def _with_viewer(msg: dict[str, Any], viewer_id: int) -> dict[str, Any]:
    msg["can_edit"] = (
        msg["author_kind"] == "person" and msg["author_user_id"] == viewer_id and not msg["hidden"]
    )
    return msg


# Models -----------------------------------------------------------------------------------------


class RefIn(BaseModel):
    entity_type: Literal["area", "listing", "place", "event"]
    entity_id: int = Field(ge=1)


class ThreadIn(BaseModel):
    title: str = Field(min_length=1, max_length=th.THREAD_TITLE_MAX)
    ai_mode: Literal["mention", "every", "off"] = "mention"
    subject: RefIn | None = None


class ThreadPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=th.THREAD_TITLE_MAX)
    ai_mode: Literal["mention", "every", "off"] | None = None
    archived: bool | None = None


class MessageIn(BaseModel):
    """A person message. The server sets the author, the kind and the time."""

    body: str = Field(min_length=1, max_length=th.PERSON_BODY_MAX)
    ask_scout: bool = False
    think_harder: bool = False
    reply_to_id: int | None = Field(default=None, ge=1)
    refs: list[RefIn] = Field(default_factory=list, max_length=th.MAX_REFS)
    client_msg_id: uuid.UUID | None = None


class MessagePatch(BaseModel):
    body: str = Field(min_length=1, max_length=th.PERSON_BODY_MAX)


class ReadIn(BaseModel):
    last_read_id: int = Field(ge=1)


# Threads ----------------------------------------------------------------------------------------


@router.get("")
async def list_threads(
    request: Request,
    session: Person,
    kind: Annotated[Literal["chat", "journal"], Query()] = "chat",
    archived: Annotated[bool, Query()] = False,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=th.PAGE_LIMIT)] = th.PAGE_LIMIT,
) -> dict:
    """Return the threads, the newest activity first. Each row has the unread count of the viewer."""
    async with get_pools(request).app.connection() as conn:
        try:
            result = await th.list_threads(
                conn, session.user_id, kind=kind, archived=archived, cursor=cursor, limit=limit
            )
        except th.ChatError as exc:
            raise chat_http(exc) from None
    return _out(result)


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_thread(request: Request, session: Person, body: ThreadIn) -> dict:
    """Create a chat thread. The person of the session is the creator."""
    subject = (body.subject.entity_type, body.subject.entity_id) if body.subject else None
    async with get_pools(request).app.connection() as conn:
        try:
            thread = await th.create_thread(
                conn,
                session.user_id,
                body.title,
                ai_mode=body.ai_mode,
                subject=subject,
                route="POST /api/threads",
            )
        except th.ChatError as exc:
            raise chat_http(exc) from None
    return _out({"thread": thread})


@router.get("/{thread_id}")
async def get_thread(request: Request, session: Person, thread_id: ThreadId) -> dict:
    """Return one thread with the read marks of both persons."""
    async with get_pools(request).app.connection() as conn:
        try:
            thread = await th.get_thread(conn, session.user_id, thread_id)
        except th.ChatError as exc:
            raise chat_http(exc) from None
    return _out({"thread": thread})


@router.patch("/{thread_id}")
async def update_thread(request: Request, session: Person, thread_id: ThreadId, body: ThreadPatch) -> dict:
    """Change the title, the answer rule or the archive state of a chat thread."""
    async with get_pools(request).app.connection() as conn:
        try:
            thread = await th.update_thread(
                conn,
                session.user_id,
                thread_id,
                title=body.title,
                ai_mode=body.ai_mode,
                archived=body.archived,
                route="PATCH /api/threads/{id}",
            )
        except th.ChatError as exc:
            raise chat_http(exc) from None
    return _out({"thread": thread})


# Messages ---------------------------------------------------------------------------------------


@router.get("/{thread_id}/messages")
async def list_messages(
    request: Request,
    session: Person,
    thread_id: ThreadId,
    before_id: Annotated[int | None, Query(ge=1)] = None,
    after_id: Annotated[int | None, Query(ge=0)] = None,
    limit: Annotated[int, Query(ge=1, le=th.PAGE_LIMIT)] = th.PAGE_LIMIT,
) -> dict:
    """Return one page of messages, oldest first. Without a cursor, the newest page."""
    async with get_pools(request).app.connection() as conn:
        try:
            result = await th.list_messages(
                conn, thread_id, before_id=before_id, after_id=after_id, limit=limit
            )
        except th.ChatError as exc:
            raise chat_http(exc) from None
    result["messages"] = [_with_viewer(m, session.user_id) for m in result["messages"]]
    return _out(result)


@router.post("/{thread_id}/messages", status_code=status.HTTP_201_CREATED)
async def post_message(
    request: Request, response: Response, session: Person, thread_id: ThreadId, body: MessageIn
) -> dict:
    """Post a person message. A repeat of the same client_msg_id returns the first message with 200."""
    async with get_pools(request).app.connection() as conn:
        try:
            res = await th.post_message(
                conn,
                session.user_id,
                thread_id,
                body.body,
                ask_scout=body.ask_scout,
                think_harder=body.think_harder,
                reply_to_id=body.reply_to_id,
                refs=[r.model_dump() for r in body.refs],
                client_msg_id=body.client_msg_id,
                route="POST /api/threads/{id}/messages",
            )
        except th.ChatError as exc:
            raise chat_http(exc) from None
    if res.duplicate:
        response.status_code = status.HTTP_200_OK
    return _out(
        {
            "message": _with_viewer(res.message, session.user_id),
            "duplicate": res.duplicate,
            "ai_turn": {"queued": res.ai_turn, "job_id": res.ai_job_id, "joined": res.ai_job_joined},
        }
    )


@router.patch("/{thread_id}/messages/{message_id}")
async def edit_message(
    request: Request, session: Person, thread_id: ThreadId, message_id: MessageId, body: MessagePatch
) -> dict:
    """Edit the text of an own message. The message of another author gives 403."""
    async with get_pools(request).app.connection() as conn:
        try:
            msg = await th.edit_message(
                conn,
                session.user_id,
                thread_id,
                message_id,
                body.body,
                route="PATCH /api/threads/{id}/messages/{mid}",
            )
        except th.ChatError as exc:
            raise chat_http(exc) from None
    return _out({"message": _with_viewer(msg, session.user_id)})


@router.post("/{thread_id}/messages/{message_id}/hide")
async def hide_message(request: Request, session: Person, thread_id: ThreadId, message_id: MessageId) -> dict:
    """Hide an own message. The message of another author gives 403."""
    async with get_pools(request).app.connection() as conn:
        try:
            msg = await th.hide_message(
                conn,
                session.user_id,
                thread_id,
                message_id,
                route="POST /api/threads/{id}/messages/{mid}/hide",
            )
        except th.ChatError as exc:
            raise chat_http(exc) from None
    return _out({"message": _with_viewer(msg, session.user_id)})


@router.post("/{thread_id}/read")
async def mark_read(request: Request, session: Person, thread_id: ThreadId, body: ReadIn) -> dict:
    """Move the read mark of the person forward. A lower id keeps the current mark."""
    async with get_pools(request).app.connection() as conn:
        try:
            mark = await th.mark_read(
                conn, session.user_id, thread_id, body.last_read_id, route="POST /api/threads/{id}/read"
            )
        except th.ChatError as exc:
            raise chat_http(exc) from None
    return _out({"read": mark})


# Threads UI (CH-8) --------------------------------------------------------------------------------


@router.post("/{thread_id}/messages/{message_id}/stop")
async def stop_reply(request: Request, session: Person, thread_id: ThreadId, message_id: MessageId) -> dict:
    """Stop the AI reply that Scout writes now. The partial text stays. A finished reply does not change."""
    async with get_pools(request).app.connection() as conn:
        try:
            msg = await tv.stop_reply(
                conn,
                session.user_id,
                thread_id,
                message_id,
                route="POST /api/threads/{id}/messages/{mid}/stop",
            )
        except th.ChatError as exc:
            raise chat_http(exc) from None
    return _out({"message": _with_viewer(msg, session.user_id)})


@router.get("/{thread_id}/streaming")
async def streaming_replies(request: Request, session: Person, thread_id: ThreadId) -> dict:
    """Return each reply in progress with its text and next_seq. The client aligns the chat.delta events."""
    async with get_pools(request).app.connection() as conn:
        try:
            replies = await tv.streaming_replies(conn, thread_id)
        except th.ChatError as exc:
            raise chat_http(exc) from None
    return _out({"thread_id": thread_id, "replies": replies})


@router.get("/{thread_id}/chips")
async def thread_chips(request: Request, session: Person, thread_id: ThreadId) -> dict:
    """Return the record chips of the thread, each one time, with the name and the map point."""
    async with get_pools(request).app.connection() as conn:
        try:
            result = await tv.thread_chips(conn, thread_id)
        except th.ChatError as exc:
            raise chat_http(exc) from None
    return _out(result)
