"""Real-estate news scanner. Pulls Google News RSS once per enabled Location and
stores deduped items. No scraper/browser needed — RSS is a plain HTTP GET, so this
runs entirely in the backend (unlike the stealth scrapers)."""
from __future__ import annotations

from email.utils import parsedate_to_datetime
from urllib.parse import quote_plus
from xml.etree import ElementTree as ET

import httpx

from .. import db

_RSS = "https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"
_UA = {"User-Agent": "Mozilla/5.0 (compatible; ScoutNews/1.0)"}


def _query(label: str) -> str:
    # Quote the place so "Donnelly, ID" stays together; bias toward real-estate *news*
    # (market/development/zoning) and exclude listing aggregators + obituary noise that
    # otherwise dominate a bare "<place> real estate" query.
    q = (f'"{label}" (real estate OR housing market OR development OR zoning OR construction) '
         f'-site:realtor.com -site:zillow.com -site:trulia.com -site:redfin.com -obituary')
    return quote_plus(q)


def _parse(xml: str, area: str, location_id) -> list[dict]:
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return []
    out = []
    for item in root.iterfind(".//item"):
        link = (item.findtext("link") or "").strip()
        title = (item.findtext("title") or "").strip()
        if not link or not title:
            continue
        src_el = item.find("source")
        source = src_el.text.strip() if src_el is not None and src_el.text else ""
        published = None
        pub = item.findtext("pubDate")
        if pub:
            try:
                published = parsedate_to_datetime(pub)
            except Exception:  # noqa: BLE001
                published = None
        out.append({
            "url": link, "title": title, "source": source,
            "summary": (item.findtext("description") or "")[:1000],
            "published": published, "area": area, "location_id": location_id,
        })
    return out


async def fetch_area(label: str, location_id) -> list[dict]:
    async with httpx.AsyncClient(timeout=20, follow_redirects=True, headers=_UA) as c:
        r = await c.get(_RSS.format(q=_query(label)))
        r.raise_for_status()
        return _parse(r.text, label, location_id)


async def run_scan(conn, *, limit_per_area: int = 40) -> dict:
    """Scan every enabled Location once. Returns counts. Best-effort per area."""
    locs = await conn.fetch("SELECT id, label FROM locations WHERE enabled=TRUE ORDER BY id")
    if not locs:
        return {"areas": 0, "fetched": 0, "new": 0, "note": "no enabled locations"}
    fetched = new = 0
    errors = []
    for loc in locs:
        try:
            items = (await fetch_area(loc["label"], loc["id"]))[:limit_per_area]
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{loc['label']}: {exc}")
            continue
        fetched += len(items)
        for it in items:
            res = await conn.execute(
                """INSERT INTO news_items (url, url_key, title, source, summary, area,
                       location_id, published)
                   VALUES ($1,$2,$3,$4,$5,$6,$7,$8) ON CONFLICT (url_key) DO NOTHING""",
                it["url"], it["url"][:500], it["title"], it["source"], it["summary"],
                it["area"], it["location_id"], it["published"])
            if res.endswith(" 1"):
                new += 1
    out = {"areas": len(locs), "fetched": fetched, "new": new}
    if errors:
        out["errors"] = errors[:5]
    return out


async def list_news(area: str | None = None, limit: int = 100) -> list[dict]:
    async with db.pool().acquire() as c:
        if area:
            rows = await c.fetch(
                """SELECT * FROM news_items WHERE area=$1
                   ORDER BY COALESCE(published, created_at) DESC LIMIT $2""", area, limit)
        else:
            rows = await c.fetch(
                """SELECT * FROM news_items
                   ORDER BY COALESCE(published, created_at) DESC LIMIT $1""", limit)
    return [dict(r) for r in rows]


async def areas() -> list[str]:
    async with db.pool().acquire() as c:
        rows = await c.fetch("SELECT DISTINCT area FROM news_items WHERE area IS NOT NULL ORDER BY area")
    return [r["area"] for r in rows]
