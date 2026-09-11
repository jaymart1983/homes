"""Declarative scraper registry API + run endpoints (the n8n scraper-runner calls run-due)."""
from __future__ import annotations


from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from ..permissions import need
from ..services import scrapers as S

router = APIRouter(prefix="/scrapers", tags=["scrapers"])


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


@router.get("", dependencies=[need("scrapers:view")])
async def list_scrapers(request: Request):
    return {"scrapers": await S.list_scrapers()}


@router.post("", dependencies=[need("scrapers:edit")])
async def upsert(body: ScraperBody, request: Request):
    try:
        return await S.upsert_scraper(body.name, body.label, body.url, body.row_selector,
                                      body.fields, body.wait_ms, body.target_collection,
                                      body.schedule_seconds, body.enabled)
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.delete("/{name}", dependencies=[need("scrapers:delete")])
async def delete(name: str, request: Request):
    await S.delete_scraper(name)
    return {"ok": True}


@router.post("/{name}/run", dependencies=[need("scrapers:run")])
async def run(name: str, request: Request):
    try:
        return await S.run_scraper(name)
    except ValueError as e:
        raise HTTPException(404, str(e))
    except RuntimeError as e:
        raise HTTPException(502, str(e))


@router.post("/run-due", dependencies=[need("scrapers:run")])
async def run_due(request: Request):
    return {"ran": await S.run_due()}
