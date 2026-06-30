"""Dynamic collections API. Scope-gated when SCOUT_AUTH_REQUIRED is on:
GET needs `read`, mutations need `write` (a cookie user session implies both)."""
from __future__ import annotations

import json
import os

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from ..services import collections as C

router = APIRouter(prefix="/collections", tags=["collections"])


def _check(request: Request, scope: str) -> None:
    if os.environ.get("SCOUT_AUTH_REQUIRED", "false").lower() not in ("1", "true", "yes"):
        return  # auth disabled → open (mirrors the rest of the app)
    scopes = getattr(request.state, "scopes", []) or []
    if "user" in scopes or "admin" in scopes or scope in scopes:
        return
    raise HTTPException(403, f"requires '{scope}' scope")


class CollBody(BaseModel):
    name: str
    label: str = ""
    fields: list = []


class RecBody(BaseModel):
    data: dict


@router.get("")
async def list_colls(request: Request):
    _check(request, "read")
    return {"collections": await C.list_collections()}


@router.post("")
async def create_coll(body: CollBody, request: Request):
    _check(request, "write")
    try:
        return await C.create_collection(body.name, body.label, body.fields)
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.get("/{name}")
async def get_coll(name: str, request: Request):
    _check(request, "read")
    c = await C.get_collection(name)
    if not c:
        raise HTTPException(404, "collection not found")
    return c


@router.delete("/{name}")
async def del_coll(name: str, request: Request):
    _check(request, "write")
    await C.delete_collection(name)
    return {"ok": True}


@router.get("/{name}/records")
async def list_records(name: str, request: Request, filter: str | None = None,
                       near: str | None = None, limit: int = 100, offset: int = 0):
    _check(request, "read")
    filters = None
    if filter:
        try:
            filters = json.loads(filter)
        except Exception:
            raise HTTPException(400, "filter must be JSON")
    near_t = None
    if near:
        try:
            lat, lng, rad = [float(x) for x in near.split(",")]
            near_t = (lat, lng, rad)
        except Exception:
            raise HTTPException(400, "near must be 'lat,lng,radius_m'")
    return {"records": await C.query_records(name, filters, near_t, limit, offset)}


@router.post("/{name}/records")
async def create_record(name: str, body: RecBody, request: Request):
    _check(request, "write")
    try:
        return await C.create_record(name, body.data)
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.get("/{name}/records/{rid}")
async def get_record(name: str, rid: int, request: Request):
    _check(request, "read")
    r = await C.get_record(name, rid)
    if not r:
        raise HTTPException(404, "record not found")
    return r


@router.put("/{name}/records/{rid}")
async def update_record(name: str, rid: int, body: RecBody, request: Request):
    _check(request, "write")
    try:
        r = await C.update_record(name, rid, body.data)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not r:
        raise HTTPException(404, "record not found")
    return r


@router.delete("/{name}/records/{rid}")
async def delete_record(name: str, rid: int, request: Request):
    _check(request, "write")
    await C.delete_record(name, rid)
    return {"ok": True}
