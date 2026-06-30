"""Page registry API + a server-side data proxy for webhook pages (avoids browser CORS
and keeps the n8n webhook URL private)."""
from __future__ import annotations

import os

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from ..services import pages as P

router = APIRouter(prefix="/pages", tags=["pages"])


def _check(request: Request, scope: str) -> None:
    if os.environ.get("SCOUT_AUTH_REQUIRED", "false").lower() not in ("1", "true", "yes"):
        return
    scopes = getattr(request.state, "scopes", []) or []
    if "user" in scopes or "admin" in scopes or scope in scopes:
        return
    raise HTTPException(403, f"requires '{scope}' scope")


class PageBody(BaseModel):
    slug: str
    title: str = ""
    icon: str = ""
    type: str = "collection"
    spec: dict = {}
    enabled: bool = True
    sort: int = 100


@router.get("")
async def list_pages(request: Request, all: bool = False):
    _check(request, "read")
    return {"pages": await P.list_pages(include_disabled=all)}


@router.get("/{slug}")
async def get_page(slug: str, request: Request):
    _check(request, "read")
    p = await P.get_page(slug)
    if not p:
        raise HTTPException(404, "page not found")
    return p


@router.post("")
async def upsert(body: PageBody, request: Request):
    _check(request, "write")
    try:
        return await P.upsert_page(body.slug, body.title, body.icon, body.type, body.spec,
                                   body.enabled, body.sort)
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.delete("/{slug}")
async def delete(slug: str, request: Request):
    _check(request, "write")
    await P.delete_page(slug)
    return {"ok": True}


@router.get("/{slug}/data")
async def page_data(slug: str, request: Request):
    """Fetch a webhook page's data server-side (n8n returns JSON rows or HTML)."""
    _check(request, "read")
    p = await P.get_page(slug)
    if not p:
        raise HTTPException(404, "page not found")
    if p["type"] != "webhook":
        raise HTTPException(400, "not a webhook page")
    spec = p["spec"] or {}
    url = spec.get("url")
    if not url:
        raise HTTPException(400, "webhook page has no url")
    try:
        async with httpx.AsyncClient(timeout=20) as c:
            r = await c.request(spec.get("method", "GET"), url)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"webhook fetch failed: {e}")
    if spec.get("mode") == "embed_html":
        return {"mode": "embed_html", "content": r.text[:500000]}
    try:
        return {"mode": "json", "json": r.json()}
    except Exception:  # noqa: BLE001
        return {"mode": "json", "json": []}
