"""Declarative scraper registry + runner. A scraper spec (url + extraction rules) is run
by the scraper service's generic /fetch_extract endpoint; results land in a collection."""
from __future__ import annotations

import json

import httpx

from .. import db
from ..config import settings
from . import collections as C


def _j(v):
    return json.loads(v) if isinstance(v, str) else v


def _norm(n: str) -> str:
    return (n or "").strip().lower()


async def list_scrapers() -> list[dict]:
    async with db.pool().acquire() as c:
        rows = await c.fetch(
            "SELECT name,label,url,row_selector,fields,wait_ms,target_collection,"
            "schedule_seconds,enabled,last_run,last_status,last_count FROM scrapers ORDER BY name")
    return [{**dict(r), "fields": _j(r["fields"])} for r in rows]


async def get_scraper(name: str) -> dict | None:
    async with db.pool().acquire() as c:
        r = await c.fetchrow("SELECT * FROM scrapers WHERE name=$1", _norm(name))
    if not r:
        return None
    d = dict(r)
    d["fields"] = _j(d["fields"])
    return d


async def upsert_scraper(name: str, label: str = "", url: str = "", row_selector: str | None = None,
                         fields: list | None = None, wait_ms: int = 0,
                         target_collection: str | None = None, schedule_seconds: int | None = None,
                         enabled: bool = True) -> dict:
    name = _norm(name)
    if not name or not name.replace("_", "").replace("-", "").isalnum():
        raise ValueError("scraper name must be alphanumeric/-/_")
    if not url:
        raise ValueError("url is required")
    async with db.pool().acquire() as c:
        await c.execute(
            "INSERT INTO scrapers(name,label,url,row_selector,fields,wait_ms,target_collection,"
            "schedule_seconds,enabled) VALUES($1,$2,$3,$4,$5::jsonb,$6,$7,$8,$9) "
            "ON CONFLICT(name) DO UPDATE SET label=EXCLUDED.label,url=EXCLUDED.url,"
            "row_selector=EXCLUDED.row_selector,fields=EXCLUDED.fields,wait_ms=EXCLUDED.wait_ms,"
            "target_collection=EXCLUDED.target_collection,schedule_seconds=EXCLUDED.schedule_seconds,"
            "enabled=EXCLUDED.enabled,updated_at=now()",
            name, label or name, url, row_selector, json.dumps(fields or []), int(wait_ms or 0),
            target_collection, schedule_seconds, enabled)
    return await get_scraper(name)


async def delete_scraper(name: str) -> None:
    async with db.pool().acquire() as c:
        await c.execute("DELETE FROM scrapers WHERE name=$1", _norm(name))


async def _mark(name: str, status: str, count: int) -> None:
    async with db.pool().acquire() as c:
        await c.execute("UPDATE scrapers SET last_run=now(), last_status=$2, last_count=$3 "
                        "WHERE name=$1", _norm(name), status, count)


async def run_scraper(name: str) -> dict:
    s = await get_scraper(name)
    if not s:
        raise ValueError("unknown scraper")
    payload = {"url": s["url"], "row_selector": s["row_selector"],
               "fields": s["fields"], "wait_ms": s.get("wait_ms", 0)}
    try:
        async with httpx.AsyncClient(timeout=120) as c:
            r = await c.post(f"{settings.scraper_base_url}/fetch_extract", json=payload)
            r.raise_for_status()
            rows = r.json().get("rows", [])
    except Exception as e:  # noqa: BLE001
        await _mark(name, "error", 0)
        raise RuntimeError(f"fetch_extract failed: {e}")
    written = 0
    tc = s.get("target_collection")
    if tc:
        if not await C.get_collection(tc):
            await C.create_collection(tc, tc, [{"key": f["key"], "type": "string"}
                                               for f in s["fields"] if f.get("key")])
        for row in rows:
            try:
                await C.create_record(tc, row)
                written += 1
            except Exception:  # noqa: BLE001
                pass
    await _mark(name, "ok", written)
    return {"fetched": len(rows), "written": written, "collection": tc}


async def run_due() -> list[dict]:
    async with db.pool().acquire() as c:
        rows = await c.fetch(
            "SELECT name FROM scrapers WHERE enabled AND schedule_seconds IS NOT NULL "
            "AND (last_run IS NULL OR last_run < now() - (schedule_seconds || ' seconds')::interval)")
    out = []
    for r in rows:
        try:
            out.append({"name": r["name"], **(await run_scraper(r["name"]))})
        except Exception as e:  # noqa: BLE001
            out.append({"name": r["name"], "error": str(e)[:160]})
    return out
