"""Real-estate news feed endpoints. A recurring `news_scan` job fills news_items
from Google News RSS per saved Location; this exposes the feed + an on-demand scan."""
from __future__ import annotations

import os

from fastapi import APIRouter, HTTPException, Request

from .. import db
from ..services import news as N

router = APIRouter(prefix="/news", tags=["news"])


def _check(request: Request, scope: str = "read") -> None:
    if os.environ.get("SCOUT_AUTH_REQUIRED", "false").lower() not in ("1", "true", "yes"):
        return
    scopes = getattr(request.state, "scopes", []) or []
    if "user" in scopes or "admin" in scopes or scope in scopes:
        return
    raise HTTPException(403, f"requires '{scope}' scope")


@router.get("")
async def feed(request: Request, area: str | None = None, limit: int = 100):
    _check(request, "read")
    return {"items": await N.list_news(area=area, limit=min(limit, 300)),
            "areas": await N.areas()}


@router.post("/scan")
async def scan(request: Request):
    _check(request, "write")
    async with db.pool().acquire() as conn:
        return await N.run_scan(conn)
