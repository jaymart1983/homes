"""n8n management endpoints for the in-app Automations tab (admin). Thin proxy over
services/n8n.py; the editor itself is embedded via an iframe to the n8n public URL."""
from __future__ import annotations

import os

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse

from ..services import n8n as N

router = APIRouter(prefix="/n8n", tags=["n8n"])


def _check(request: Request, scope: str = "admin") -> None:
    if os.environ.get("SCOUT_AUTH_REQUIRED", "false").lower() not in ("1", "true", "yes"):
        return
    scopes = getattr(request.state, "scopes", []) or []
    if "user" in scopes or "admin" in scopes or scope in scopes:
        return
    raise HTTPException(403, f"requires '{scope}' scope")


@router.get("/status")
async def status(request: Request):
    _check(request, "read")
    return {"configured": await N.is_configured(),
            "url": await _setting("n8n_url", ""),
            "embed": bool(await _setting("n8n_embed", False)),
            "sso_url": await _setting("n8n_sso_url", "")}


@router.get("/sso")
async def sso(request: Request):
    """SSO into n8n: verify the Scout admin session (cookie shared across *.scoutguide.net),
    log into n8n server-side with the owner creds, set the n8n session cookie, and redirect
    into the editor. Reached via Caddy at n8n.scoutguide.net/scout-sso → backend."""
    principal = getattr(request.state, "principal", None)
    scopes = getattr(request.state, "scopes", []) or []
    is_admin = False
    if principal and "user" in scopes:
        from ..services import auth as A
        is_admin = await A.is_admin(principal)
    if not is_admin:
        return RedirectResponse(await _setting("app_url", "https://app.scoutguide.net:8443/ui/"))
    from ..services import secrets as S
    owner_email = await S.get_secret("n8n_owner_email")
    owner_pw = await S.get_secret("n8n_owner_pw")
    if not (owner_email and owner_pw):
        raise HTTPException(503, "n8n owner credentials not configured (secrets n8n_owner_email/pw)")
    base = os.environ.get("N8N_BASE_URL", "http://n8n:5678")
    try:
        async with httpx.AsyncClient(timeout=20) as c:
            r = await c.post(f"{base}/rest/login",
                             json={"emailOrLdapLoginId": owner_email, "password": owner_pw})
        cookie = r.cookies.get("n8n-auth")
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"n8n login failed: {e}")
    if not cookie:
        raise HTTPException(502, "n8n login returned no session")
    editor = await _setting("n8n_url", "") or "https://n8n.scoutguide.net:8443/"
    resp = RedirectResponse(editor)
    resp.set_cookie("n8n-auth", cookie, httponly=True, secure=True, samesite="lax")
    return resp


async def _setting(key: str, default):
    """Read an app_settings value (handles bare or {url:...} JSONB shapes)."""
    from .. import db
    if not db.is_up():
        return default
    import json
    async with db.pool().acquire() as c:
        v = await c.fetchval("SELECT value FROM app_settings WHERE key=$1", key)
    if v is None:
        return default
    v = json.loads(v) if isinstance(v, str) else v
    if key == "n8n_url" and isinstance(v, dict):
        return v.get("url", "")
    return v


@router.get("/workflows")
async def workflows(request: Request):
    _check(request, "read")
    if not await N.is_configured():
        return {"configured": False, "workflows": []}
    try:
        return {"configured": True, "workflows": await N.list_workflows()}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"n8n API error: {e}")


@router.post("/workflows/{wid}/activate")
async def activate(wid: str, request: Request, active: bool = True):
    _check(request, "write")
    try:
        await N.set_active(wid, active)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"n8n API error: {e}")
    return {"ok": True}
