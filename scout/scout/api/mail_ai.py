"""Settings API of the MCP mail tools under /api/mail/ai (work package M10).

The person selects here which mail folders an AI client can read, and sets the filter keywords.
The API also shows what the AI clients did with mail ("AI activity", design subsystem-mail.md 10.3).

Rules:
- Each route needs a full session. Each change route also needs the CSRF token and the app Origin.
- A person changes only the own rows. The browser never gives a user ID or a JMAP account ID.
- Junk, Trash, Drafts, Quarantine and Held cannot become visible. The alerts account offers its Inbox only.

Routes:
  GET /api/mail/ai                 Folders with the AI state, keywords, the daily limit and the call count.
  PUT /api/mail/ai/folders         {"account": "own"|"alerts", "mailbox_id": ID, "ai_visible": bool}
  PUT /api/mail/ai/keywords        {"keywords": [TEXT, ...]}
  GET /api/mail/ai/activity        The newest mail tool calls and the submissions with the tag "mail".
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field

from scout.api import mail as mail_api
from scout.auth.deps import check_change, get_pools, require_user
from scout.auth.sessions import SessionInfo
from scout.mail import ai_policy
from scout.mail.accounts import MailAccess
from scout.mail.ai_text import clean_text
from scout.mail.service import MailBadRequest, MailNotFound, MailService

router = APIRouter(
    prefix="/api/mail/ai", tags=["mail"], dependencies=[Depends(require_user), Depends(check_change)]
)

ACTIVITY_ROWS = 50


class FolderBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account: Literal["own", "alerts"]
    mailbox_id: str = Field(pattern=mail_api.ID_PATTERN)
    ai_visible: bool


class KeywordsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    keywords: list[Annotated[str, Field(max_length=200)]] = Field(max_length=100)


async def _boxes(service: MailService, access: MailAccess) -> dict[str, list[dict[str, Any]]]:
    out = {"own": await service._mailboxes(access.own)}  # noqa: SLF001 - The same package family.
    if access.alerts is not None:
        out["alerts"] = await service._mailboxes(access.alerts)  # noqa: SLF001
    return out


@router.get("")
async def get_policy(request: Request, session: Annotated[SessionInfo, Depends(require_user)]) -> dict:
    """Return each folder that can be visible to AI tools, with its state and its default."""
    async with get_pools(request).app.connection() as conn:
        rows = await ai_policy.load_policy(conn, session.user_id)
        keywords = await ai_policy.load_keywords(conn, session.user_id)
        calls = await ai_policy.calls_today(conn, session.user_id)

    async def fn(service: MailService, access: MailAccess) -> dict[str, Any]:
        folders = []
        for scope, boxes in (await _boxes(service, access)).items():
            visible = {m["id"] for m in ai_policy.visible_mailboxes(scope, boxes, rows)}
            for box in boxes:
                if not ai_policy.can_be_visible(scope, box):
                    continue
                folders.append(
                    {
                        "account": scope,
                        "mailbox_id": box["id"],
                        "name": clean_text(box.get("name"), 100),
                        "role": box.get("role") if isinstance(box.get("role"), str) else None,
                        "ai_visible": box["id"] in visible,
                        "default": ai_policy.default_visible(scope, box),
                    }
                )
        return {
            "folders": folders,
            "keywords": keywords,
            "daily_limit": ai_policy.DAILY_CALL_LIMIT,
            "calls_24h": calls,
        }

    return await mail_api._run(request, session, "all", fn)  # noqa: SLF001


@router.put("/folders")
async def put_folder(
    request: Request, body: FolderBody, session: Annotated[SessionInfo, Depends(require_user)]
) -> dict:
    """Make one folder visible or not visible to the AI tools of the session user."""

    async def fn(service: MailService, access: MailAccess) -> dict[str, Any]:
        boxes = (await _boxes(service, access)).get(body.account)
        box = next((m for m in boxes or [] if m["id"] == body.mailbox_id), None)
        if box is None:
            raise MailNotFound("The mailbox does not exist in this account.")
        if body.ai_visible and not ai_policy.can_be_visible(body.account, box):
            raise MailBadRequest("This folder cannot be visible to AI tools.")
        return {"account": body.account, "mailbox_id": body.mailbox_id, "ai_visible": body.ai_visible}

    result = await mail_api._run(request, session, "all", fn)  # noqa: SLF001
    async with get_pools(request).app.connection() as conn:
        await ai_policy.set_folder(conn, session.user_id, body.account, body.mailbox_id, body.ai_visible)
    return result


@router.put("/keywords")
async def put_keywords(
    request: Request, body: KeywordsBody, session: Annotated[SessionInfo, Depends(require_user)]
) -> dict:
    """Replace the filter keywords of the session user."""
    async with get_pools(request).app.connection() as conn:
        try:
            words = await ai_policy.replace_keywords(conn, session.user_id, body.keywords)
        except ValueError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    return {"keywords": words}


@router.get("/activity")
async def activity(request: Request, session: Annotated[SessionInfo, Depends(require_user)]) -> dict:
    """Return the newest mail tool calls of the session user and the submissions with the tag mail."""
    async with get_pools(request).app.connection() as conn:
        cur = await conn.execute(
            "SELECT id, at, tool, client_kind, status, result_rows FROM ops.mcp_call"
            " WHERE user_id = %s AND tool = ANY(%s) ORDER BY id DESC LIMIT %s",
            (session.user_id, list(ai_policy.MAIL_TOOLS), ACTIVITY_ROWS),
        )
        calls = [
            {"id": r[0], "at": r[1], "tool": r[2], "client": r[3], "status": r[4], "rows": r[5]}
            for r in await cur.fetchall()
        ]
        cur = await conn.execute(
            "SELECT id, created_at, client, state FROM core.submission"
            " WHERE author_user_id = %s AND 'mail' = ANY(source_tags) ORDER BY id DESC LIMIT %s",
            (session.user_id, ACTIVITY_ROWS),
        )
        writes = [
            {"submission_id": r[0], "at": r[1], "client": r[2], "state": r[3], "tag": "source: mail"}
            for r in await cur.fetchall()
        ]
    return {"calls": calls, "writes_after_mail": writes}
