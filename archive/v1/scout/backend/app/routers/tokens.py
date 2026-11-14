"""API tokens for machine access (MCP / n8n). Admin-only; minting requires a logged-in
admin user session. The plaintext secret is returned once at creation."""
from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from ..permissions import need
from ..services import auth as A

router = APIRouter(prefix="/tokens", tags=["tokens"])

VALID_SCOPES = {"read", "write", "admin", "n8n", "mcp"}


def _actor(request: Request) -> str:
    """Who is acting. Access itself is enforced by need("admin:tokens") on each route."""
    return getattr(request.state, "principal", None) or "unknown"


class NewToken(BaseModel):
    name: str
    scopes: list[str] = ["mcp"]
    expires_days: int | None = None


@router.post("", dependencies=[need("admin:tokens")])
async def create(body: NewToken, request: Request):
    admin = _actor(request)
    bad = [s for s in body.scopes if s not in VALID_SCOPES]
    if bad:
        raise HTTPException(400, f"invalid scopes: {bad}; valid={sorted(VALID_SCOPES)}")
    exp = None
    if body.expires_days:
        exp = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=int(body.expires_days))
    tid, secret = await A.mint_api_token(body.name.strip() or "token", body.scopes, admin, exp)
    return {"id": tid, "token": secret, "note": "Copy this now — it is not shown again."}


@router.get("", dependencies=[need("admin:tokens")])
async def lst(request: Request):
    return {"tokens": await A.list_api_tokens()}


@router.delete("/{tid}", dependencies=[need("admin:tokens")])
async def revoke(tid: int, request: Request):
    await A.revoke_api_token(int(tid))
    return {"ok": True}
