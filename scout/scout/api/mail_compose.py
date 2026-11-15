"""Compose and send routes of the mail API under /api/mail (work package M7a, design section 9.2).

Rules:
- Each route needs a full session. Each change route also needs the CSRF token and the app Origin.
- Each route uses the own mailbox of the session user. The shared alerts mailbox never sends.
  A reply can name a message of the alerts Inbox as its source.
- The browser gives recipients, subject, text and attachment IDs only. The backend sets the sender,
  the Message-ID and the reply headers.
- POST /api/mail/send with the same draft ID gives one message, also for two fast requests.
- No response and no log line holds a JMAP key.

Routes:
  GET    /api/mail/compose/limits
  POST   /api/mail/uploads            Body: the file bytes. Content-Type: the media type of the file.
  POST   /api/mail/drafts             {"to": [...], "cc": [...], "bcc": [...], "subject": TEXT, "body": TEXT,
                                       "attachments": [{"blob_id": ID, "name": TEXT, "type": TYPE}],
                                       "reply": {"account": "own"|"alerts", "email_id": ID},
                                       "replace_id": ID}
  GET    /api/mail/drafts/{draft_id}
  DELETE /api/mail/drafts/{draft_id}
  POST   /api/mail/send               {"draft_id": ID}
  DELETE /api/mail/messages/{email_id}   Removes a message that is in Trash.

Status codes of the send route: 200 sent or sending, 400 bad draft, 404 no draft, 409 the draft is in
the send step, 413 too large, 422 the mail server refused the message, 429 daily limit.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field

from scout.api.mail import ID_PATTERN, IdPath, _run, get_mail_service
from scout.auth.deps import check_change, get_pools, require_user
from scout.auth.sessions import SessionInfo
from scout.mail import compose
from scout.mail.accounts import MailAccess
from scout.mail.compose import (
    Address,
    AttachmentRef,
    ComposeService,
    ComposeTooLarge,
    DraftInput,
    ReplySource,
    SendConflict,
    SendRateLimited,
    SendRejected,
)
from scout.mail.outbox import PgSendLedger

router = APIRouter(
    prefix="/api/mail", tags=["mail"], dependencies=[Depends(require_user), Depends(check_change)]
)

Session = Annotated[SessionInfo, Depends(require_user)]


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AddressBody(_Body):
    email: str = Field(max_length=254)
    name: str | None = Field(default=None, max_length=compose.MAX_NAME_CHARS)


class AttachmentBody(_Body):
    blob_id: str = Field(pattern=ID_PATTERN)
    name: str = Field(max_length=compose.MAX_FILE_NAME_CHARS)
    type: str = Field(default="application/octet-stream", max_length=255)


class ReplyBody(_Body):
    account: Literal["own", "alerts"] = "own"
    email_id: str = Field(pattern=ID_PATTERN)


class DraftBody(_Body):
    # The list limits are above the service limits. The service gives the clear error text.
    to: list[AddressBody] = Field(default_factory=list, max_length=200)
    cc: list[AddressBody] = Field(default_factory=list, max_length=200)
    bcc: list[AddressBody] = Field(default_factory=list, max_length=200)
    subject: str = Field(default="", max_length=4000)
    body: str = Field(default="", max_length=4 * compose.MAX_BODY_BYTES)
    attachments: list[AttachmentBody] = Field(default_factory=list, max_length=100)
    reply: ReplyBody | None = None
    replace_id: str | None = Field(default=None, pattern=ID_PATTERN)


class SendBody(_Body):
    draft_id: str = Field(pattern=ID_PATTERN)


def get_compose_service(request: Request) -> ComposeService:
    """Return the send service of the app. Make it on the first use from the mail service client."""
    service = getattr(request.app.state, "mail_compose", None)
    if service is None:
        service = ComposeService(get_mail_service(request).client, PgSendLedger(get_pools(request).app))
        request.app.state.mail_compose = service
    return service


async def _compose(
    request: Request,
    session: SessionInfo,
    fn: Callable[[ComposeService, MailAccess], Awaitable[dict[str, Any]]],
) -> dict[str, Any]:
    """Run one call of the send service on the own mailbox. Map each compose error to an HTTP error."""
    service = get_compose_service(request)

    async def call(_mail: Any, access: MailAccess) -> dict[str, Any]:
        try:
            return await fn(service, access)
        except ComposeTooLarge as exc:
            raise HTTPException(413, str(exc)) from None
        except SendConflict as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
        except SendRateLimited as exc:
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, str(exc)) from None
        except SendRejected as exc:
            raise HTTPException(422, str(exc)) from None

    return await _run(request, session, "own", call)


def _addresses(items: list[AddressBody]) -> tuple[Address, ...]:
    return tuple(Address(a.email.strip(), a.name) for a in items)


@router.get("/compose/limits")
async def compose_limits() -> dict:
    """Return the compose limits (sizes, recipient count, daily send limit)."""
    return compose.limits()


@router.post("/uploads")
async def upload(request: Request, session: Session) -> dict:
    """Store the request body as one attachment file of the own mailbox. Return its blob ID."""
    limit = compose.MAX_ATTACHMENTS_BYTES
    too_large = HTTPException(
        413,
        f"The file is larger than the limit of {limit} bytes for the attachments of one message.",
    )
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limit:
        raise too_large
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > limit:
            raise too_large
    content_type = request.headers.get("content-type", "application/octet-stream").split(";")[0].strip()
    return await _compose(request, session, lambda s, a: s.upload(a, bytes(data), content_type))


@router.post("/drafts")
async def save_draft(request: Request, session: Session, body: DraftBody) -> dict:
    """Save a draft. With replace_id, the new draft replaces that earlier draft."""
    draft = DraftInput(
        to=_addresses(body.to),
        cc=_addresses(body.cc),
        bcc=_addresses(body.bcc),
        subject=body.subject,
        body=body.body,
        attachments=tuple(AttachmentRef(a.blob_id, a.name, a.type) for a in body.attachments),
        reply=ReplySource(body.reply.account, body.reply.email_id) if body.reply else None,
        replace_id=body.replace_id,
    )
    return await _compose(request, session, lambda s, a: s.save_draft(a, draft, session.display_name))


@router.get("/drafts/{draft_id}")
async def get_draft(request: Request, session: Session, draft_id: IdPath) -> dict:
    """Return one draft for the compose screen."""
    return await _compose(request, session, lambda s, a: s.get_draft(a, draft_id))


@router.delete("/drafts/{draft_id}")
async def delete_draft(request: Request, session: Session, draft_id: IdPath) -> dict:
    """Remove one draft."""
    return await _compose(request, session, lambda s, a: s.delete_draft(a, draft_id))


@router.post("/send")
async def send(request: Request, session: Session, body: SendBody) -> dict:
    """Send one draft one time. A repeated request with the same draft sends nothing more."""
    return await _compose(request, session, lambda s, a: s.send(a, body.draft_id))


@router.delete("/messages/{email_id}")
async def delete_message(request: Request, session: Session, email_id: IdPath) -> dict:
    """Remove one message for all time. The message must be in Trash."""
    return await _compose(request, session, lambda s, a: s.destroy_trashed(a, email_id))
