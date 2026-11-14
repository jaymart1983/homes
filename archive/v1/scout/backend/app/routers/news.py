"""Real-estate news feed endpoints. A recurring `news_scan` job fills news_items
from Google News RSS per saved Location; this exposes the feed + an on-demand scan."""
from __future__ import annotations


from fastapi import APIRouter, HTTPException, Request

from .. import db
from ..permissions import need
from ..services import news as N

router = APIRouter(prefix="/news", tags=["news"])


@router.get("", dependencies=[need("news:view")])
async def feed(request: Request, area: str | None = None, limit: int = 100):
    return {"items": await N.list_news(area=area, limit=min(limit, 300)),
            "areas": await N.areas()}


@router.post("/scan", dependencies=[need("news:scan")])
async def scan(request: Request):
    async with db.pool().acquire() as conn:
        return await N.run_scan(conn)
