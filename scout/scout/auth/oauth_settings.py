"""API of the Admin page, Settings tab: "OAuth Clients" and "Client registration" (MCP-01, OAUTH-UI).

Routes for each person (full session, CSRF check on each change):
- GET  /api/ai/connections: the AI apps that hold a token of the person.
- POST /api/ai/connections/{client}/revoke: delete each token of the person for that app.

Routes for the admin only:
- GET  /api/ai/clients: each OAuth client and the /register window.
- POST /api/ai/clients: make a client (generic, custom or public). The answer shows the secret one time.
  A generic client has a name only. Its first approval sets the redirect URI and the kind.
- POST /api/ai/clients/{client}/secret: give the client a new secret. The answer shows it one time.
- PATCH /api/ai/clients/{client}: change the display name of the client.
- DELETE /api/ai/clients/{client}: delete the client, its tokens and its codes.
- POST /api/ai/clients/{client}/revoke: delete each token of the client for each person.
- POST /api/ai/clients/{client}/disable, /enable.
- POST /api/ai/register-window and /api/ai/register-window/close.
- GET  /api/ai/registration: the state of "Client registration" and the pending clients.
- POST /api/ai/registration: turn the registration on (15 minutes, one client) or off.
- POST /api/ai/registration/{client}/approve and /deny: approve or deny a pending client.
- GET /api/ai/service: the state of the Claude API key (set, last 4 characters, time). Section "AI Service".
- PUT /api/ai/service/claude-key: store a new key (encrypted). DELETE: remove the key.
  No answer and no log line holds the full key.
"""

from __future__ import annotations

import json
import logging
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field

from scout.auth import ai_key, oauth_register
from scout.auth import oauth_config as cfg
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


class ClientBody(BaseModel):
    """A new client. generic: a name and a secret. The first approval sets the redirect URI and the kind.
    custom: one exact redirect URI and a secret. public: one exact redirect URI and no secret.
    With no kind: a redirect URI gives custom, and no redirect URI gives generic."""

    name: str = Field(min_length=1, max_length=60)
    kind: Literal["generic", "custom", "public"] | None = None
    redirect_uri: str | None = Field(default=None, max_length=cfg.MAX_REDIRECT_URI_LENGTH)


class RegistrationBody(BaseModel):
    on: bool


class RenameBody(BaseModel):
    name: str = Field(min_length=1, max_length=60)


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


@admin_router.post("/clients")
async def add_client(
    body: ClientBody,
    request: Request,
    response: Response,
    session: Annotated[SessionInfo, Depends(require_admin)],
) -> dict:
    """Make a client. The answer holds the client ID and, for a client with a secret, the secret.

    Scout shows the secret one time only.
    """
    _no_store(response)
    box = SecretBox(get_settings(request).secret_store_key)
    redirect_uri = (body.redirect_uri or "").strip()
    kind = body.kind or ("custom" if redirect_uri else "generic")
    if kind == "generic":
        if redirect_uri:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                "A generic client gets its redirect URI at the first connection. Remove the redirect URI.",
            )
    elif not redirect_uri:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "This client kind needs a redirect URI.")
    async with get_pools(request).app.connection() as conn:
        if kind == "generic":
            made = await clients.add_generic(conn, box, body.name)
        else:
            try:
                made = await clients.add_client(conn, box, body.name, redirect_uri, kind == "public")
            except ValueError as exc:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    log.info("OAuth admin: user %s made %s client %s.", session.user_id, kind, made["client_id"])
    return made


def _refused(exc: clients.ClientChangeRefused) -> HTTPException:
    codes = {"not_found": status.HTTP_404_NOT_FOUND, "name": status.HTTP_422_UNPROCESSABLE_ENTITY}
    return HTTPException(codes.get(exc.reason, status.HTTP_409_CONFLICT), exc.message)


@admin_router.patch("/clients/{client_row_id}")
async def rename_client(
    client_row_id: int,
    body: RenameBody,
    request: Request,
    session: Annotated[SessionInfo, Depends(require_admin)],
) -> dict:
    """Change the display name of a client."""
    async with get_pools(request).app.connection() as conn:
        try:
            name = await clients.rename(conn, client_row_id, body.name)
        except clients.ClientChangeRefused as exc:
            raise _refused(exc) from exc
    log.info("OAuth admin: user %s renamed client %s.", session.user_id, client_row_id)
    return {"status": "renamed", "client_name": name}


@admin_router.post("/clients/{client_row_id}/secret")
async def reset_secret(
    client_row_id: int,
    request: Request,
    response: Response,
    session: Annotated[SessionInfo, Depends(require_admin)],
) -> dict:
    """Give a client a new secret and revoke its tokens. The answer shows the new secret one time."""
    _no_store(response)
    box = SecretBox(get_settings(request).secret_store_key)
    async with get_pools(request).app.connection() as conn:
        try:
            done = await clients.reset_secret(conn, box, client_row_id)
        except clients.ClientChangeRefused as exc:
            raise _refused(exc) from exc
    log.info(
        "OAuth admin: user %s reset the secret of client %s. %s token(s) revoked.",
        session.user_id,
        client_row_id,
        done["revoked_tokens"],
    )
    return done


@admin_router.delete("/clients/{client_row_id}")
async def delete_client(
    client_row_id: int, request: Request, session: Annotated[SessionInfo, Depends(require_admin)]
) -> dict:
    """Delete a client, its tokens and its codes. The audit rows of the client stay."""
    async with get_pools(request).app.connection() as conn:
        try:
            done = await clients.delete_client(conn, client_row_id)
        except clients.ClientChangeRefused as exc:
            raise _refused(exc) from exc
    log.info(
        "OAuth admin: user %s deleted client %s. %s token(s) removed.",
        session.user_id,
        client_row_id,
        done["removed_tokens"],
    )
    return {"status": "deleted", "removed_tokens": done["removed_tokens"]}


@admin_router.post("/clients/{client_row_id}/revoke")
async def revoke_client(
    client_row_id: int, request: Request, session: Annotated[SessionInfo, Depends(require_admin)]
) -> dict:
    """Delete each token and each code of a client for each person. The client stays active."""
    async with get_pools(request).app.connection() as conn:
        try:
            removed = await clients.revoke_all(conn, client_row_id)
        except clients.ClientChangeRefused as exc:
            raise _refused(exc) from exc
    log.info(
        "OAuth admin: user %s revoked the access of client %s. %s token(s) removed.",
        session.user_id,
        client_row_id,
        removed,
    )
    return {"status": "revoked", "removed_tokens": removed}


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


@admin_router.get("/registration")
async def registration(request: Request, response: Response) -> dict:
    """Return the state of "Client registration" and the clients that wait for an approval."""
    _no_store(response)
    async with get_pools(request).app.connection() as conn:
        return await clients.registration_state(conn)


@admin_router.post("/registration")
async def set_registration(
    body: RegistrationBody,
    request: Request,
    response: Response,
    session: Annotated[SessionInfo, Depends(require_admin)],
) -> dict:
    """Turn "Client registration" on or off. On: /register accepts one client for 15 minutes or less."""
    _no_store(response)
    async with get_pools(request).app.connection() as conn:
        if body.on:
            await oauth_register.open_window(conn, f"user:{session.user_id}", cfg.REGISTER_DEFAULT_MINUTES, 1)
        else:
            await oauth_register.close_windows(conn)
        state = await clients.registration_state(conn)
    log.info(
        "OAuth registration audit: user %s turned the client registration %s.",
        session.user_id,
        "on" if body.on else "off",
    )
    return state


@admin_router.post("/registration/{client_row_id}/approve")
async def approve_registration(
    client_row_id: int,
    request: Request,
    response: Response,
    session: Annotated[SessionInfo, Depends(require_admin)],
) -> dict:
    """Make a pending client active. The client registration turns off at once."""
    _no_store(response)
    async with get_pools(request).app.connection() as conn:
        if not await oauth_register.approve_pending(conn, client_row_id):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "No pending client has this ID.")
        state = await clients.registration_state(conn)
    log.info(
        "OAuth registration audit: user %s approved pending client %s. Registration is off.",
        session.user_id,
        client_row_id,
    )
    return state


@admin_router.post("/registration/{client_row_id}/deny")
async def deny_registration(
    client_row_id: int,
    request: Request,
    response: Response,
    session: Annotated[SessionInfo, Depends(require_admin)],
) -> dict:
    """Delete a pending client. The client registration turns off at once."""
    _no_store(response)
    async with get_pools(request).app.connection() as conn:
        if not await oauth_register.deny_pending(conn, client_row_id):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "No pending client has this ID.")
        state = await clients.registration_state(conn)
    log.info(
        "OAuth registration audit: user %s denied pending client %s. Registration is off.",
        session.user_id,
        client_row_id,
    )
    return state


# AI Service: the Claude API key ---------------------------------------------------------------------

# A key body is small. A larger body is refused before the JSON parse.
MAX_KEY_BODY_BYTES = 2048


def _ai_box(request: Request) -> SecretBox | None:
    """Return the SecretBox of SCOUT_AI_KEY_STORE_KEY, or None when the app has no such key.

    The Claude API key never uses SCOUT_SECRET_STORE_KEY. The worker holds the AI key store key only.
    """
    key = get_settings(request).ai_key_store_key
    return None if key is None else SecretBox(key)


@admin_router.get("/service")
async def ai_service(request: Request, response: Response) -> dict:
    """Return the state of the Claude API key. The answer never holds the full key."""
    _no_store(response)
    box = _ai_box(request)
    async with get_pools(request).app.connection() as conn:
        return {"claude_key": await ai_key.status(conn, box)}


async def _key_from_body(request: Request) -> str:
    """Read {"key": "..."} from the body. Raise 422 or 413. The error text never holds the value."""
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_KEY_BODY_BYTES:
            raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "The request body is too large.")
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "The body is not valid JSON.") from None
    value = data.get("key") if isinstance(data, dict) else None
    if not isinstance(value, str):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "The body needs the text field key.")
    try:
        return ai_key.clean_key(value)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None


@admin_router.put("/service/claude-key")
async def set_claude_key(
    request: Request, response: Response, session: Annotated[SessionInfo, Depends(require_admin)]
) -> dict:
    """Store a new Claude API key, encrypted with the AI key store key. Replace the old key."""
    _no_store(response)
    key = await _key_from_body(request)
    box = _ai_box(request)
    if box is None:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "The app has no SCOUT_AI_KEY_STORE_KEY. The owner must set it in app.env and worker.env.",
        )
    async with get_pools(request).app.connection() as conn:
        state = await ai_key.store(conn, box, key, f"user:{session.user_id}")
    log.info("AI service audit: user %s set a new Claude API key.", session.user_id)
    return {"claude_key": state}


@admin_router.delete("/service/claude-key")
async def remove_claude_key(
    request: Request, response: Response, session: Annotated[SessionInfo, Depends(require_admin)]
) -> dict:
    """Remove the Claude API key. The worker then uses the key file, if it exists."""
    _no_store(response)
    box = _ai_box(request)
    async with get_pools(request).app.connection() as conn:
        if not await ai_key.remove(conn):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "No Claude API key is set.")
        state = await ai_key.status(conn, box)
    log.info("AI service audit: user %s removed the Claude API key.", session.user_id)
    return {"claude_key": state}
