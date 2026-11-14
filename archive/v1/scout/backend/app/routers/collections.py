"""Dynamic collections API. Scope-gated when SCOUT_AUTH_REQUIRED is on:
GET needs `read`, mutations need `write` (a cookie user session implies both)."""
from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from ..permissions import need
from ..services import collections as C

router = APIRouter(prefix="/collections", tags=["collections"])


class CollBody(BaseModel):
    name: str
    label: str = ""
    fields: list = []


class RecBody(BaseModel):
    data: dict


@router.get("", dependencies=[need("data:view")])
async def list_colls(request: Request):
    return {"collections": await C.list_collections()}


@router.post("", dependencies=[need("data:edit")])
async def create_coll(body: CollBody, request: Request):
    try:
        return await C.create_collection(body.name, body.label, body.fields)
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.get("/{name}", dependencies=[need("data:view")])
async def get_coll(name: str, request: Request):
    c = await C.get_collection(name)
    if not c:
        raise HTTPException(404, "collection not found")
    return c


@router.delete("/{name}", dependencies=[need("data:delete")])
async def del_coll(name: str, request: Request):
    await C.delete_collection(name)
    return {"ok": True}


@router.get("/{name}/records", dependencies=[need("data:view")])
async def list_records(name: str, request: Request, filter: str | None = None,
                       near: str | None = None, limit: int = 100, offset: int = 0):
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


@router.post("/{name}/records", dependencies=[need("data:edit")])
async def create_record(name: str, body: RecBody, request: Request):
    try:
        return await C.create_record(name, body.data)
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.get("/{name}/records/{rid}", dependencies=[need("data:view")])
async def get_record(name: str, rid: int, request: Request):
    r = await C.get_record(name, rid)
    if not r:
        raise HTTPException(404, "record not found")
    return r


@router.put("/{name}/records/{rid}", dependencies=[need("data:edit")])
async def update_record(name: str, rid: int, body: RecBody, request: Request):
    try:
        r = await C.update_record(name, rid, body.data)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not r:
        raise HTTPException(404, "record not found")
    return r


@router.delete("/{name}/records/{rid}", dependencies=[need("data:delete")])
async def delete_record(name: str, rid: int, request: Request):
    await C.delete_record(name, rid)
    return {"ok": True}
