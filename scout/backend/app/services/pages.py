"""Page registry — server-defined pages the SPA renders as native tabs. A page's data
source is a collection (table/cards) or an n8n webhook (json table / embedded HTML)."""
from __future__ import annotations

import json

from .. import db


def _j(v):
    return json.loads(v) if isinstance(v, str) else v


def _norm(s: str) -> str:
    return (s or "").strip().lower()


async def list_pages(include_disabled: bool = False) -> list[dict]:
    where = "" if include_disabled else "WHERE enabled "
    async with db.pool().acquire() as c:
        rows = await c.fetch(
            f"SELECT slug,title,icon,type,spec,enabled,sort FROM pages {where}ORDER BY sort, title")
    return [{**dict(r), "spec": _j(r["spec"])} for r in rows]


async def get_page(slug: str) -> dict | None:
    async with db.pool().acquire() as c:
        r = await c.fetchrow("SELECT * FROM pages WHERE slug=$1", _norm(slug))
    if not r:
        return None
    d = dict(r)
    d["spec"] = _j(d["spec"])
    return d


async def upsert_page(slug: str, title: str = "", icon: str = "", type: str = "collection",
                      spec: dict | None = None, enabled: bool = True, sort: int = 100) -> dict:
    slug = _norm(slug)
    if not slug or not slug.replace("-", "").replace("_", "").isalnum() or len(slug) > 50:
        raise ValueError("slug must be alphanumeric/-/_ , ≤50 chars")
    if type not in ("collection", "webhook"):
        raise ValueError("type must be 'collection' or 'webhook'")
    async with db.pool().acquire() as c:
        await c.execute(
            "INSERT INTO pages(slug,title,icon,type,spec,enabled,sort) "
            "VALUES($1,$2,$3,$4,$5::jsonb,$6,$7) ON CONFLICT(slug) DO UPDATE SET "
            "title=EXCLUDED.title, icon=EXCLUDED.icon, type=EXCLUDED.type, spec=EXCLUDED.spec, "
            "enabled=EXCLUDED.enabled, sort=EXCLUDED.sort, updated_at=now()",
            slug, title or slug, icon, type, json.dumps(spec or {}), enabled, int(sort))
    return await get_page(slug)


async def delete_page(slug: str) -> None:
    async with db.pool().acquire() as c:
        await c.execute("DELETE FROM pages WHERE slug=$1", _norm(slug))
