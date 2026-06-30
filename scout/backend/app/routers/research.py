"""Research / feasibility tracker endpoints. Items link the user's notes to an
address/listing + area; a recurring watch emits change events + notifications."""
from __future__ import annotations

import os

from fastapi import APIRouter, HTTPException, Request

from .. import db
from ..services import research as R

router = APIRouter(prefix="/research", tags=["research"])


def _check(request: Request, scope: str = "read") -> None:
    if os.environ.get("SCOUT_AUTH_REQUIRED", "false").lower() not in ("1", "true", "yes"):
        return
    scopes = getattr(request.state, "scopes", []) or []
    if "user" in scopes or "admin" in scopes or scope in scopes:
        return
    raise HTTPException(403, f"requires '{scope}' scope")


@router.get("")
async def list_items(request: Request):
    _check(request, "read")
    return {"items": await R.list_items()}


@router.post("")
async def create_item(body: dict, request: Request):
    _check(request, "write")
    if not body.get("title"):
        raise HTTPException(400, "title is required")
    return await R.create_item(body)


@router.get("/search")
async def search(request: Request, q: str):
    _check(request, "read")
    return {"results": await R.search_listings(q)}


@router.get("/{item_id}")
async def get_item(item_id: int, request: Request):
    _check(request, "read")
    item = await R.get_item(item_id)
    if not item:
        raise HTTPException(404, "not found")
    return item


@router.patch("/{item_id}")
async def update_item(item_id: int, body: dict, request: Request):
    _check(request, "write")
    item = await R.update_item(item_id, body)
    if not item:
        raise HTTPException(404, "not found")
    return item


@router.delete("/{item_id}")
async def delete_item(item_id: int, request: Request):
    _check(request, "write")
    await R.delete_item(item_id)
    return {"ok": True}


@router.post("/{item_id}/link")
async def link(item_id: int, body: dict, request: Request):
    _check(request, "write")
    item = await R.link_listing(item_id, body.get("listing_id"))
    if not item:
        raise HTTPException(404, "item or listing not found")
    return item


@router.post("/{item_id}/seen")
async def seen(item_id: int, request: Request):
    _check(request, "write")
    await R.mark_seen(item_id)
    return {"ok": True}


@router.post("/{item_id}/run")
async def run(item_id: int, request: Request):
    _check(request, "write")
    async with db.pool().acquire() as conn:
        return await R.run_watch(conn, item_id=item_id)
