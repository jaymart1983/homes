"""Mail API under /api/mail (work package M5a, design subsystem-mail.md section 9.2).

Rules:
- Each route needs a full session. Each change route also needs the CSRF token and the app Origin.
- The backend maps the session user to the rows of ops.mail_accounts. The browser never gives an
  account ID. The query value "account" is only "own" or "alerts".
- The shared alerts mailbox is read-only. Each change request on it gets 403.
- A mailbox, thread or message ID of another account gets 404.
- No GET route changes data. A thread view does not set $seen. The web app calls the seen route.
- No response and no log line holds a JMAP key. The output filter removes portal image URLs (E-8).

Routes:
  GET  /api/mail/mailboxes
  GET  /api/mail/threads?account=own|alerts&mailbox=ID&q=TEXT&position=N&limit=N
  GET  /api/mail/threads/{thread_id}?account=own|alerts
  POST /api/mail/threads/{thread_id}/seen        {"seen": true|false}
  POST /api/mail/threads/{thread_id}/move        {"to": TARGET, "from_mailbox": ID}
  POST /api/mail/messages/{email_id}/flags       {"seen": bool, "flagged": bool}
  POST /api/mail/messages/{email_id}/move        {"to": TARGET}
  TARGET is inbox, archive, junk, trash or a mailbox ID.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Awaitable, Callable
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field

from scout.api.output_filter import scrub
from scout.auth.crypto import SecretBox
from scout.auth.deps import check_change, get_pools, get_settings, require_user
from scout.auth.sessions import SessionInfo
from scout.egress.mail_jmap import (
    DEFAULT_API_URL,
    JmapTransport,
    MailAuthFailed,
    MailEndpointRefused,
    MailJmapError,
    MailRequestRefused,
    MailUnavailable,
)
from scout.mail import accounts as mail_accounts
from scout.mail.accounts import MailAccess, MailKeyUnreadable, MailNotSetUp
from scout.mail.jmap import JmapClient, JmapMethodError, JmapProtocolError
from scout.mail.service import MailBadRequest, MailError, MailNotFound, MailReadOnly, MailService

log = logging.getLogger("scout.api.mail")

ENV_JMAP_URL = "SCOUT_MAIL_JMAP_URL"
ID_PATTERN = r"^[A-Za-z0-9_-]{1,255}$"
TARGET_PATTERN = r"^(inbox|archive|junk|trash|[A-Za-z0-9_-]{1,255})$"

router = APIRouter(
    prefix="/api/mail", tags=["mail"], dependencies=[Depends(require_user), Depends(check_change)]
)

Scope = Literal["own", "alerts"]
AccountQuery = Annotated[Scope, Query(description="own or alerts")]
IdPath = Annotated[str, Path(pattern=ID_PATTERN)]


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SeenBody(_Body):
    seen: bool


class FlagsBody(_Body):
    seen: bool | None = None
    flagged: bool | None = None


class MoveBody(_Body):
    to: str = Field(pattern=TARGET_PATTERN)
    from_mailbox: str | None = Field(default=None, pattern=ID_PATTERN)


class MessageMoveBody(_Body):
    to: str = Field(pattern=TARGET_PATTERN)


def get_mail_service(request: Request) -> MailService:
    """Return the mail service of the app. Make it on the first use.

    A test can set app.state.mail_service before the first request.
    """
    service = getattr(request.app.state, "mail_service", None)
    if service is None:
        try:
            transport = JmapTransport(os.environ.get(ENV_JMAP_URL) or DEFAULT_API_URL)
        except MailEndpointRefused as exc:
            log.error("The mail API is off: %s", exc)
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE, "The mail server address is not valid."
            ) from None
        service = MailService(JmapClient(transport))
        request.app.state.mail_service = service
    return service


async def _access(request: Request, session: SessionInfo) -> MailAccess:
    settings = get_settings(request)
    box = SecretBox(settings.secret_store_key)
    async with get_pools(request).app.connection() as conn:
        try:
            return await mail_accounts.load_access(conn, box, session.user_id)
        except MailNotSetUp:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND, "No mail account is linked to this user."
            ) from None
        except MailKeyUnreadable as exc:
            log.error("Mail access failed: %s", exc)
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "The mail key cannot be read.") from None


async def _run(
    request: Request,
    session: SessionInfo,
    scope: str,
    fn: Callable[[MailService, MailAccess], Awaitable[dict[str, Any]]],
    soft_errors: dict[str, Exception] | None = None,
) -> dict[str, Any]:
    """Run one service call. Map each mail error to an HTTP error. Filter the output (E-8).

    scope is "own", "alerts" or "all" (both accounts, for the folder list).
    soft_errors is filled by fn. It holds the failure of the alerts account when the own account
    gave a result. Such a failure does not fail the request.
    """
    service = get_mail_service(request)
    access = await _access(request, session)
    used = [access.own.slot]
    if access.alerts is not None and scope in ("alerts", "all"):
        used = [access.alerts.slot] if scope == "alerts" else [*used, access.alerts.slot]
    slot = used[0]
    try:
        result = await fn(service, access)
    except MailReadOnly as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc)) from None
    except MailNotFound as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from None
    except MailBadRequest as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    except MailAuthFailed as exc:
        failed = getattr(exc, "account_slot", "") or slot
        log.error("The mail server refused the key of the mail account %s.", failed)
        async with get_pools(request).app.connection() as conn:
            await mail_accounts.mark_auth_failed(conn, failed)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "The mail server refused the app key.") from None
    except MailUnavailable as exc:
        log.warning("The mail server is not available: %s", exc)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "The mail server is not available."
        ) from None
    except MailRequestRefused as exc:
        log.warning("The mail server refused a request: %s", exc)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "The mail server refused the request.") from None
    except JmapMethodError as exc:
        if exc.error_type in ("invalidArguments", "anchorNotFound", "unsupportedFilter", "requestTooLarge"):
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, "The mail server refused the request values."
            ) from None
        if exc.error_type in ("accountNotFound", "forbidden", "accountNotSupportedByMethod"):
            log.error("The mail server refused the account %s: %s", exc.account_slot or slot, exc.error_type)
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, "The mail server refused the account.") from None
        log.warning("A JMAP method failed: %s", exc)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "The mail server returned an error.") from None
    except (JmapProtocolError, MailJmapError, MailError) as exc:
        log.warning("A mail request failed: %s", exc)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "The mail request failed.") from None
    alerts_error = (soft_errors or {}).get("alerts")
    async with get_pools(request).app.connection() as conn:
        if alerts_error is not None and access.alerts is not None:
            # The alerts account failed. Do not clear its mark. Set the mark when the key was refused.
            used = [name for name in used if name != access.alerts.slot]
            if isinstance(alerts_error, MailAuthFailed):
                log.error("The mail server refused the key of the mail account %s.", access.alerts.slot)
                await mail_accounts.mark_auth_failed(conn, access.alerts.slot)
            else:
                log.warning("The alerts mailbox is not available: %s", _safe_error_text(alerts_error))
        for name in used:
            await mail_accounts.clear_auth_failed(conn, name)
    return scrub(result)


def _safe_error_text(exc: Exception) -> str:
    """Return a short text for a log line. A JMAP method error gives only its type."""
    if isinstance(exc, JmapMethodError):
        return f"JMAP method error {exc.error_type}"
    return type(exc).__name__


@router.get("/mailboxes")
async def mailboxes(request: Request, session: Annotated[SessionInfo, Depends(require_user)]) -> dict:
    """Return the folders of the own mailbox and the shared alerts Inbox, with counts."""
    soft: dict[str, Exception] = {}
    return await _run(request, session, "all", lambda s, a: s.mailboxes(a, soft), soft)


@router.get("/threads")
async def threads(
    request: Request,
    session: Annotated[SessionInfo, Depends(require_user)],
    account: AccountQuery = "own",
    mailbox: Annotated[str | None, Query(pattern=ID_PATTERN)] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    position: Annotated[int, Query(ge=0, le=100_000)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> dict:
    """Return one page of threads, newest first. With q, search the text of each message."""
    return await _run(
        request, session, account, lambda s, a: s.threads(a, account, mailbox, q, position, limit)
    )


@router.get("/threads/{thread_id}")
async def thread(
    request: Request,
    session: Annotated[SessionInfo, Depends(require_user)],
    thread_id: IdPath,
    account: AccountQuery = "own",
) -> dict:
    """Return the messages of one thread with the plain-text bodies."""
    return await _run(request, session, account, lambda s, a: s.thread(a, account, thread_id))


@router.post("/threads/{thread_id}/seen")
async def thread_seen(
    request: Request,
    session: Annotated[SessionInfo, Depends(require_user)],
    thread_id: IdPath,
    body: SeenBody,
    account: AccountQuery = "own",
) -> dict:
    """Mark each message of the thread as read or unread."""
    return await _run(
        request, session, account, lambda s, a: s.set_thread_seen(a, account, thread_id, body.seen)
    )


@router.post("/threads/{thread_id}/move")
async def thread_move(
    request: Request,
    session: Annotated[SessionInfo, Depends(require_user)],
    thread_id: IdPath,
    body: MoveBody,
    account: AccountQuery = "own",
) -> dict:
    """Move the thread to Inbox, Archive, Junk, Trash or a folder."""
    return await _run(
        request,
        session,
        account,
        lambda s, a: s.move_thread(a, account, thread_id, body.to, body.from_mailbox),
    )


@router.post("/messages/{email_id}/flags")
async def message_flags(
    request: Request,
    session: Annotated[SessionInfo, Depends(require_user)],
    email_id: IdPath,
    body: FlagsBody,
    account: AccountQuery = "own",
) -> dict:
    """Set or clear the read mark and the flag of one message."""
    return await _run(
        request, session, account, lambda s, a: s.set_flags(a, account, email_id, body.seen, body.flagged)
    )


@router.post("/messages/{email_id}/move")
async def message_move(
    request: Request,
    session: Annotated[SessionInfo, Depends(require_user)],
    email_id: IdPath,
    body: MessageMoveBody,
    account: AccountQuery = "own",
) -> dict:
    """Move one message to Inbox, Archive, Junk, Trash or a folder."""
    return await _run(request, session, account, lambda s, a: s.move_messages(a, account, email_id, body.to))
