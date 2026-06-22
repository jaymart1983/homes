"""Dynamic collections — runtime-defined data types stored as JSONB records (no dynamic
DDL). A `collections` registry holds the field schema; `collection_records` holds rows with
an optional geography point for spatial queries."""
from __future__ import annotations

import json

from .. import db

_TYPES = {"string", "number", "bool", "date", "text", "select", "geo", "ref"}


def _j(v):
    return json.loads(v) if isinstance(v, str) else v


def _norm(n: str) -> str:
    return (n or "").strip().lower()


# ---------------- collections (schema) ----------------
async def list_collections() -> list[dict]:
    async with db.pool().acquire() as c:
        rows = await c.fetch(
            "SELECT name, label, fields, has_geom, created_at, updated_at, "
            "(SELECT count(*) FROM collection_records r WHERE r.collection=collections.name) AS records "
            "FROM collections ORDER BY name")
    return [{**dict(r), "fields": _j(r["fields"])} for r in rows]


async def get_collection(name: str) -> dict | None:
    async with db.pool().acquire() as c:
        r = await c.fetchrow("SELECT * FROM collections WHERE name=$1", _norm(name))
    if not r:
        return None
    d = dict(r)
    d["fields"] = _j(d["fields"])
    return d


async def create_collection(name: str, label: str = "", fields: list | None = None) -> dict:
    name = _norm(name)
    if not name or not name.replace("_", "").isalnum() or len(name) > 50:
        raise ValueError("collection name must be alphanumeric/underscore, ≤50 chars")
    fields = fields or []
    for f in fields:
        if not isinstance(f, dict) or "key" not in f or f.get("type") not in _TYPES:
            raise ValueError(f"each field needs key + type in {sorted(_TYPES)}: {f}")
    has_geom = any(f.get("type") == "geo" for f in fields)
    async with db.pool().acquire() as c:
        await c.execute(
            "INSERT INTO collections(name,label,fields,has_geom) VALUES($1,$2,$3::jsonb,$4) "
            "ON CONFLICT(name) DO UPDATE SET label=EXCLUDED.label, fields=EXCLUDED.fields, "
            "has_geom=EXCLUDED.has_geom, updated_at=now()",
            name, label or name, json.dumps(fields), has_geom)
    return await get_collection(name)


async def delete_collection(name: str) -> None:
    async with db.pool().acquire() as c:
        await c.execute("DELETE FROM collections WHERE name=$1", _norm(name))


# ---------------- records ----------------
def _validate(coll: dict, data: dict) -> tuple[dict, list]:
    fields = coll["fields"]
    out = dict(data or {})
    for f in fields:
        k, t = f["key"], f["type"]
        if f.get("required") and (k not in out or out[k] in (None, "")):
            raise ValueError(f"missing required field: {k}")
        if k in out and out[k] is not None:
            v = out[k]
            if t == "number":
                try:
                    out[k] = float(v)
                except (TypeError, ValueError):
                    raise ValueError(f"field {k} must be a number")
            elif t == "bool":
                out[k] = bool(v)
            elif t == "select" and f.get("options") and v not in f["options"]:
                raise ValueError(f"field {k} must be one of {f['options']}")
    return out, fields


def _geo(fields: list, data: dict):
    for f in fields:
        if f["type"] == "geo" and f["key"] in (data or {}):
            g = data[f["key"]]
            if isinstance(g, dict) and "lat" in g and "lng" in g:
                return float(g["lng"]), float(g["lat"])
            if isinstance(g, (list, tuple)) and len(g) == 2:
                return float(g[1]), float(g[0])  # [lat, lng]
    return None


def _rec(r) -> dict:
    d = dict(r)
    d["data"] = _j(d["data"])
    return d


async def create_record(name: str, data: dict) -> dict:
    coll = await get_collection(name)
    if not coll:
        raise ValueError("unknown collection")
    clean, fields = _validate(coll, data)
    geo = _geo(fields, clean)
    async with db.pool().acquire() as c:
        if geo:
            r = await c.fetchrow(
                "INSERT INTO collection_records(collection,data,geom) "
                "VALUES($1,$2::jsonb, ST_SetSRID(ST_MakePoint($3,$4),4326)::geography) "
                "RETURNING id,data,created_at,updated_at", name, json.dumps(clean), geo[0], geo[1])
        else:
            r = await c.fetchrow(
                "INSERT INTO collection_records(collection,data) VALUES($1,$2::jsonb) "
                "RETURNING id,data,created_at,updated_at", name, json.dumps(clean))
    return _rec(r)


async def query_records(name: str, filters: dict | None = None, near: tuple | None = None,
                        limit: int = 100, offset: int = 0) -> list[dict]:
    where = ["collection=$1"]
    args: list = [_norm(name)]
    if filters:
        args.append(json.dumps(filters))
        where.append(f"data @> ${len(args)}::jsonb")
    order = "updated_at DESC"
    if near:
        lat, lng, radius_m = near
        args.append(float(lng)); xi = len(args)
        args.append(float(lat)); yi = len(args)
        args.append(float(radius_m)); ri = len(args)
        pt = f"ST_SetSRID(ST_MakePoint(${xi},${yi}),4326)::geography"
        where.append(f"geom IS NOT NULL AND ST_DWithin(geom, {pt}, ${ri})")
        order = f"geom <-> {pt}"
    args.append(int(limit)); li = len(args)
    args.append(int(offset)); oi = len(args)
    sql = (f"SELECT id,data,created_at,updated_at FROM collection_records "
           f"WHERE {' AND '.join(where)} ORDER BY {order} LIMIT ${li} OFFSET ${oi}")
    async with db.pool().acquire() as c:
        rows = await c.fetch(sql, *args)
    return [_rec(r) for r in rows]


async def get_record(name: str, rid: int) -> dict | None:
    async with db.pool().acquire() as c:
        r = await c.fetchrow(
            "SELECT id,data,created_at,updated_at FROM collection_records "
            "WHERE collection=$1 AND id=$2", _norm(name), int(rid))
    return _rec(r) if r else None


async def update_record(name: str, rid: int, data: dict) -> dict | None:
    coll = await get_collection(name)
    if not coll:
        raise ValueError("unknown collection")
    clean, fields = _validate(coll, data)
    geo = _geo(fields, clean)
    async with db.pool().acquire() as c:
        if geo:
            r = await c.fetchrow(
                "UPDATE collection_records SET data=$3::jsonb, "
                "geom=ST_SetSRID(ST_MakePoint($4,$5),4326)::geography, updated_at=now() "
                "WHERE collection=$1 AND id=$2 RETURNING id,data,created_at,updated_at",
                _norm(name), int(rid), json.dumps(clean), geo[0], geo[1])
        else:
            r = await c.fetchrow(
                "UPDATE collection_records SET data=$3::jsonb, updated_at=now() "
                "WHERE collection=$1 AND id=$2 RETURNING id,data,created_at,updated_at",
                _norm(name), int(rid), json.dumps(clean))
    return _rec(r) if r else None


async def delete_record(name: str, rid: int) -> None:
    async with db.pool().acquire() as c:
        await c.execute("DELETE FROM collection_records WHERE collection=$1 AND id=$2",
                        _norm(name), int(rid))
