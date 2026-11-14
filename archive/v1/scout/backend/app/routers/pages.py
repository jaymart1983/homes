"""Page registry API + a server-side data proxy for webhook pages (avoids browser CORS
and keeps the n8n webhook URL private)."""
from __future__ import annotations


import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from ..permissions import need
from ..services import pages as P

router = APIRouter(prefix="/pages", tags=["pages"])


class PageBody(BaseModel):
    slug: str
    title: str = ""
    icon: str = ""
    type: str = "collection"
    spec: dict = {}
    enabled: bool = True
    sort: int = 100


@router.get("", dependencies=[need("data:view")])
async def list_pages(request: Request, all: bool = False):
    return {"pages": await P.list_pages(include_disabled=all)}


@router.get("/{slug}", dependencies=[need("data:view")])
async def get_page(slug: str, request: Request):
    p = await P.get_page(slug)
    if not p:
        raise HTTPException(404, "page not found")
    return p


@router.post("", dependencies=[need("data:edit")])
async def upsert(body: PageBody, request: Request):
    try:
        return await P.upsert_page(body.slug, body.title, body.icon, body.type, body.spec,
                                   body.enabled, body.sort)
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.delete("/{slug}", dependencies=[need("data:delete")])
async def delete(slug: str, request: Request):
    await P.delete_page(slug)
    return {"ok": True}


@router.get("/{slug}/data", dependencies=[need("data:view")])
async def page_data(slug: str, request: Request):
    """Fetch a webhook page's data server-side (n8n returns JSON rows or HTML)."""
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
