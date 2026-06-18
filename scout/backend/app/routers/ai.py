"""Scout AI suggestions endpoint."""
from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from ..services import ai

router = APIRouter(prefix="/ai", tags=["ai"])


class SuggestBody(BaseModel):
    radius: int = 250


@router.post("/suggest")
async def suggest(body: SuggestBody | None = None):
    radius = (body.radius if body else 250)
    return await ai.suggest(int(radius))
