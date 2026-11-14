"""Research / feasibility tracker endpoints. Items link the user's notes to an
address/listing + area; a recurring watch emits change events + notifications."""
from __future__ import annotations


from fastapi import APIRouter, HTTPException, Request

from .. import db
from ..permissions import need
from ..services import research as R

router = APIRouter(prefix="/research", tags=["research"])


@router.get("", dependencies=[need("research:view")])
async def list_items(request: Request):
    return {"items": await R.list_items()}


@router.post("", dependencies=[need("research:edit")])
async def create_item(body: dict, request: Request):
    if not body.get("title"):
        raise HTTPException(400, "title is required")
    return await R.create_item(body)


@router.get("/search", dependencies=[need("research:view")])
async def search(request: Request, q: str):
    return {"results": await R.search_listings(q)}


@router.get("/{item_id}", dependencies=[need("research:view")])
async def get_item(item_id: int, request: Request):
    item = await R.get_item(item_id)
    if not item:
        raise HTTPException(404, "not found")
    return item


@router.patch("/{item_id}", dependencies=[need("research:edit")])
async def update_item(item_id: int, body: dict, request: Request):
    item = await R.update_item(item_id, body)
    if not item:
        raise HTTPException(404, "not found")
    return item


@router.delete("/{item_id}", dependencies=[need("research:delete")])
async def delete_item(item_id: int, request: Request):
    await R.delete_item(item_id)
    return {"ok": True}


@router.post("/{item_id}/link", dependencies=[need("research:edit")])
async def link(item_id: int, body: dict, request: Request):
    item = await R.link_listing(item_id, body.get("listing_id"))
    if not item:
        raise HTTPException(404, "item or listing not found")
    return item


@router.post("/{item_id}/seen", dependencies=[need("research:view")])
async def seen(item_id: int, request: Request):
    await R.mark_seen(item_id)
    return {"ok": True}


@router.post("/{item_id}/run", dependencies=[need("research:edit")])
async def run(item_id: int, request: Request):
    async with db.pool().acquire() as conn:
        return await R.run_watch(conn, item_id=item_id)
