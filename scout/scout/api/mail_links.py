"""Mail link API under /api/mail/links (work package M9, design subsystem-mail.md section 10.1).

Rules:
- Each route needs a full session. Each change route also needs the CSRF token and the app Origin.
- Before a link is made, the mail server must show the thread to the session user. Thus a user cannot
  link a thread of another mailbox or a thread in the Quarantine folder.
- A link of a personal mailbox shows only for its user. A link of the alerts mailbox shows for each
  user that has a mail account.

Routes:
  GET    /api/mail/links?entity_type=listing|place|event&entity_id=N
  GET    /api/mail/links/thread/{thread_id}?account=own|alerts
  POST   /api/mail/links        {"account": "own"|"alerts", "thread_id": ID, "entity_type": T, "entity_id": N}
  DELETE /api/mail/links/{link_id}
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from scout.api import mail as mail_api
from scout.api.output_filter import scrub
from scout.auth.deps import check_change, get_pools, require_user
from scout.auth.sessions import SessionInfo
from scout.mail import links

router = APIRouter(
    prefix="/api/mail/links", tags=["mail"], dependencies=[Depends(require_user), Depends(check_change)]
)

EntityType = Literal["listing", "place", "event"]
EntityId = Annotated[int, Query(ge=1, le=2**62)]


class LinkBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account: mail_api.Scope
    thread_id: str = Field(pattern=mail_api.ID_PATTERN)
    entity_type: EntityType
    entity_id: int = Field(ge=1, le=2**62)


@router.get("")
async def entity_links(
    request: Request,
    session: Annotated[SessionInfo, Depends(require_user)],
    entity_type: Annotated[EntityType, Query()],
    entity_id: EntityId,
) -> dict:
    """Return the mail threads that are linked to one listing, place or event."""
    async with get_pools(request).app.connection() as conn:
        rows = await links.links_for_entity(conn, entity_type, entity_id, session.user_id)
    return scrub({"links": rows})


@router.get("/thread/{thread_id}")
async def thread_links(
    request: Request,
    session: Annotated[SessionInfo, Depends(require_user)],
    thread_id: mail_api.IdPath,
    account: mail_api.AccountQuery = "own",
) -> dict:
    """Return the rows that are linked to one thread."""
    async with get_pools(request).app.connection() as conn:
        rows = await links.links_for_thread(conn, account, thread_id, session.user_id)
    return scrub({"links": rows})


@router.post("")
async def add_link(
    request: Request, session: Annotated[SessionInfo, Depends(require_user)], body: LinkBody
) -> JSONResponse:
    """Link one thread to one listing, place or event. An equal link gets 200 and the old row."""
    # This call gives 404 when the session user cannot read the thread in that mailbox.
    thread = await mail_api._run(
        request, session, body.account, lambda s, a: s.thread(a, body.account, body.thread_id)
    )
    first = thread["messages"][0]
    message_ids = first.get("message_id") or []
    async with get_pools(request).app.connection() as conn:
        try:
            link, created = await links.add_link(
                conn,
                scope=body.account,
                user_id=session.user_id,
                thread_id=body.thread_id,
                entity_type=body.entity_type,
                entity_id=body.entity_id,
                message_id=message_ids[0] if message_ids else None,
                subject=first.get("subject"),
            )
        except links.LinkNotFound as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from None
        except links.LinkError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    return JSONResponse(
        scrub({"link": link}), status_code=status.HTTP_201_CREATED if created else status.HTTP_200_OK
    )


@router.delete("/{link_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_link(
    request: Request,
    session: Annotated[SessionInfo, Depends(require_user)],
    link_id: Annotated[int, Path(ge=1, le=2**62)],
) -> Response:
    """Remove one link. A link that the user cannot see gets 404."""
    async with get_pools(request).app.connection() as conn:
        removed = await links.remove_link(conn, link_id, session.user_id)
    if not removed:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "The link does not exist.")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
