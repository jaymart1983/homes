"""Declarative scraper registry API + run endpoints (the n8n scraper-runner calls run-due)."""
from __future__ import annotations

import os

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from ..services import scrapers as S

router = APIRouter(prefix="/scrapers", tags=["scrapers"])


def _check(request: Request, scope: str) -> None:
    if os.environ.get("SCOUT_AUTH_REQUIRED", "false").lower() not in ("1", "true", "yes"):
        return
    scopes = getattr(request.state, "scopes", []) or []
    if "user" in scopes or "admin" in scopes or scope in scopes:
        return
    raise HTTPException(403, f"requires '{scope}' scope")


class ScraperBody(BaseModel):
    name: str
    label: str = ""
    url: str
    row_selector: str | None = None
    fields: list = []
    wait_ms: int = 0
    target_collection: str | None = None
    schedule_seconds: int | None = None
    enabled: bool = True


@router.get("")
async def list_scrapers(request: Request):
    _check(request, "read")
    return {"scrapers": await S.list_scrapers()}


@router.post("")
async def upsert(body: ScraperBody, request: Request):
    _check(request, "write")
    try:
        return await S.upsert_scraper(body.name, body.label, body.url, body.row_selector,
                                      body.fields, body.wait_ms, body.target_collection,
                                      body.schedule_seconds, body.enabled)
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.delete("/{name}")
async def delete(name: str, request: Request):
    _check(request, "write")
    await S.delete_scraper(name)
    return {"ok": True}


@router.post("/{name}/run")
async def run(name: str, request: Request):
    _check(request, "write")
    try:
        return await S.run_scraper(name)
    except ValueError as e:
        raise HTTPException(404, str(e))
    except RuntimeError as e:
        raise HTTPException(502, str(e))


@router.post("/run-due")
async def run_due(request: Request):
    _check(request, "n8n")
    return {"ran": await S.run_due()}
