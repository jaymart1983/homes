"""Central location management. A location = a place to keep fresh + which sources to
pull there (listings / campgrounds / events). Mutations re-sync the recurring scrape
jobs (scheduler.sync_locations), so the queue always matches this table."""
from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import scheduler
from ..db import is_up, pool
from ..permissions import need, need_any

router = APIRouter(prefix="/locations", tags=["locations"])


def _db():
    if not is_up():
        raise HTTPException(503, "database unavailable")


class LocationBody(BaseModel):
    label: str
    lat: float | None = None
    lng: float | None = None
    radius_mi: int = 25
    sources: list[str] = []          # subset of listings|campgrounds|events
    enabled: bool = True


def _row(r) -> dict:
    d = dict(r)
    d["sources"] = d["sources"] if isinstance(d["sources"], list) else json.loads(d["sources"] or "[]")
    for k in ("created_at", "updated_at"):
        if d.get(k) is not None:
            d[k] = d[k].isoformat()
    return d


@router.get("", dependencies=[need_any("locations:view", "dashboard:view", "news:view", "settings:view")])
async def list_locations():
    _db()
    async with pool().acquire() as conn:
        rows = await conn.fetch("SELECT * FROM locations ORDER BY label")
    return [_row(r) for r in rows]


@router.post("", dependencies=[need("locations:edit")])
async def create_location(body: LocationBody):
    _db()
    async with pool().acquire() as conn:
        row = await conn.fetchrow(
            """INSERT INTO locations (label, lat, lng, radius_mi, sources, enabled)
               VALUES ($1,$2,$3,$4,$5::jsonb,$6) RETURNING id""",
            body.label, body.lat, body.lng, body.radius_mi, json.dumps(body.sources), body.enabled)
        sync = await scheduler.sync_locations(conn)
    return {"id": row["id"], "sync": sync}


@router.put("/{loc_id}", dependencies=[need("locations:edit")])
async def update_location(loc_id: int, body: LocationBody):
    _db()
    async with pool().acquire() as conn:
        await conn.execute(
            """UPDATE locations SET label=$2, lat=$3, lng=$4, radius_mi=$5,
                   sources=$6::jsonb, enabled=$7, updated_at=now() WHERE id=$1""",
            loc_id, body.label, body.lat, body.lng, body.radius_mi,
            json.dumps(body.sources), body.enabled)
        sync = await scheduler.sync_locations(conn)
    return {"updated": loc_id, "sync": sync}


@router.delete("/{loc_id}", dependencies=[need("locations:edit")])
async def delete_location(loc_id: int):
    _db()
    async with pool().acquire() as conn:
        await conn.execute("DELETE FROM locations WHERE id=$1", loc_id)
        sync = await scheduler.sync_locations(conn)
    return {"deleted": loc_id, "sync": sync}


@router.post("/sync", dependencies=[need("locations:edit")])
async def sync_now():
    _db()
    async with pool().acquire() as conn:
        return await scheduler.sync_locations(conn)
