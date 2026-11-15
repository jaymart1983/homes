"""API of the Settings page "AI connections" (work package MCP-01, PLAN.md section 7.1).

Routes for each person (full session, CSRF check on each change):
- GET  /api/ai/connections: the AI apps that hold a token of the person.
- POST /api/ai/connections/{client}/revoke: delete each token of the person for that app.

Routes for the admin only:
- GET  /api/ai/clients: each OAuth client and the /register window.
- POST /api/ai/clients/gemini: make a manual Gemini client. The answer shows the secret one time.
- POST /api/ai/clients/{client}/rebind, /disable, /enable.
- POST /api/ai/register-window and /api/ai/register-window/close.
"""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field

from scout.auth import oauth_config as cfg
from scout.auth import oauth_register
from scout.auth.crypto import SecretBox
from scout.auth.deps import check_change, get_pools, get_settings, require_admin, require_user
from scout.auth.sessions import SessionInfo
from scout.mcp import clients

log = logging.getLogger("scout.oauth")

router = APIRouter(
    prefix="/api/ai", tags=["ai-connections"], dependencies=[Depends(require_user), Depends(check_change)]
)
admin_router = APIRouter(
    prefix="/api/ai", tags=["ai-connections"], dependencies=[Depends(require_admin), Depends(check_change)]
)


class GeminiBody(BaseModel):
    label: str = Field(min_length=1, max_length=40)
    bind_minutes: int = Field(default=15, ge=1, le=clients.MAX_BIND_MINUTES)


class RebindBody(BaseModel):
    bind_minutes: int = Field(default=15, ge=1, le=clients.MAX_BIND_MINUTES)


class WindowBody(BaseModel):
    minutes: int = Field(default=cfg.REGISTER_DEFAULT_MINUTES, ge=1, le=cfg.REGISTER_MAX_MINUTES)
    max_clients: int = Field(default=1, ge=1, le=3)


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


@router.get("/connections")
async def my_connections(
    request: Request, response: Response, session: Annotated[SessionInfo, Depends(require_user)]
) -> dict:
    """Return the AI apps that hold a live token of the person of this session."""
    _no_store(response)
    async with get_pools(request).app.connection() as conn:
        rows = await clients.list_connections(conn, session.user_id)
    return {"connections": rows}


@router.post("/connections/{client_row_id}/revoke")
async def revoke_connection(
    client_row_id: int, request: Request, session: Annotated[SessionInfo, Depends(require_user)]
) -> dict:
    """Delete each token and each unused code of the person for one AI app."""
    async with get_pools(request).app.connection() as conn:
        removed = await clients.revoke_connection(conn, session.user_id, client_row_id)
    if removed == 0:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "You have no token for this AI app.")
    log.info(
        "OAuth revoke: user %s removed %s token(s) of client %s.", session.user_id, removed, client_row_id
    )
    return {"status": "revoked", "removed_tokens": removed}


@admin_router.get("/clients")
async def all_clients(request: Request, response: Response) -> dict:
    """Return each OAuth client and the open /register window (admin only)."""
    _no_store(response)
    async with get_pools(request).app.connection() as conn:
        rows = await clients.list_clients(conn)
        window = await clients.register_window(conn)
    return {"clients": rows, "register_window": window}


@admin_router.post("/clients/gemini")
async def add_gemini(
    body: GeminiBody,
    request: Request,
    response: Response,
    session: Annotated[SessionInfo, Depends(require_admin)],
) -> dict:
    """Make a manual Gemini client. The answer holds the client secret. Scout shows it one time only."""
    _no_store(response)
    settings = get_settings(request)
    async with get_pools(request).app.connection() as conn:
        made = await clients.add_gemini(
            conn, SecretBox(settings.secret_store_key), body.label, body.bind_minutes
        )
    log.info("OAuth admin: user %s made Gemini client %s.", session.user_id, made["client_id"])
    return made


@admin_router.post("/clients/{client_row_id}/rebind")
async def rebind(
    client_row_id: int,
    body: RebindBody,
    request: Request,
    session: Annotated[SessionInfo, Depends(require_admin)],
) -> dict:
    """Open a new bind window for a Gemini client. Its old tokens are revoked."""
    async with get_pools(request).app.connection() as conn:
        done = await clients.rebind(conn, client_row_id, body.bind_minutes)
    if not done:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No active manual Gemini client has this ID.")
    log.info("OAuth admin: user %s opened a bind window for client %s.", session.user_id, client_row_id)
    return {"status": "bind_open"}


@admin_router.post("/clients/{client_row_id}/disable")
async def disable(
    client_row_id: int, request: Request, session: Annotated[SessionInfo, Depends(require_admin)]
) -> dict:
    """Disable a client and revoke each of its tokens."""
    async with get_pools(request).app.connection() as conn:
        done = await clients.disable(conn, client_row_id)
    if not done:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No active client has this ID.")
    log.info("OAuth admin: user %s disabled client %s.", session.user_id, client_row_id)
    return {"status": "disabled"}


@admin_router.post("/clients/{client_row_id}/enable")
async def enable(
    client_row_id: int, request: Request, session: Annotated[SessionInfo, Depends(require_admin)]
) -> dict:
    """Enable a disabled client. Its old tokens stay revoked."""
    async with get_pools(request).app.connection() as conn:
        done = await clients.enable(conn, client_row_id)
    if not done:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No disabled client has this ID.")
    log.info("OAuth admin: user %s enabled client %s.", session.user_id, client_row_id)
    return {"status": "enabled"}


@admin_router.post("/register-window")
async def open_register_window(
    body: WindowBody, request: Request, session: Annotated[SessionInfo, Depends(require_admin)]
) -> dict:
    """Open /register for a short time. An open window closes first."""
    async with get_pools(request).app.connection() as conn:
        window = await oauth_register.open_window(
            conn, f"user:{session.user_id}", body.minutes, body.max_clients
        )
    log.info("OAuth admin: user %s opened /register for %s minute(s).", session.user_id, body.minutes)
    return {
        "id": window.id,
        "open_until": window.open_until,
        "max_clients": window.max_clients,
        "registered": window.registered,
    }


@admin_router.post("/register-window/close")
async def close_register_window(
    request: Request, session: Annotated[SessionInfo, Depends(require_admin)]
) -> dict:
    """Close /register now."""
    async with get_pools(request).app.connection() as conn:
        closed = await oauth_register.close_windows(conn)
    log.info("OAuth admin: user %s closed %s registration window(s).", session.user_id, closed)
    return {"status": "closed", "closed": closed}
