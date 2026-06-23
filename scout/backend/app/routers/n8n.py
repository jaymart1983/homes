"""n8n management endpoints for the in-app Automations tab (admin). Thin proxy over
services/n8n.py; the editor itself is embedded via an iframe to the n8n public URL."""
from __future__ import annotations

import os

from fastapi import APIRouter, HTTPException, Request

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
            "embed": bool(await _setting("n8n_embed", False))}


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
