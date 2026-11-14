"""Real-estate news for each saved Location.

Primary path: **AI curation** — Claude with the web_search tool actively finds
substantive housing / land-use / policy / market news for an area (town halls,
zoning, development approvals, the federal land swap, regulations) and returns a
clean title + one-line "why it matters" + category + relevance. We then fetch each
article's og:image for the tiled view.

Fallback path: Google News RSS (used when no Anthropic key is configured, or AI
curation errors). RSS is a dumb firehose that skews to listing pages in small
markets — the AI path is the real fix the user asked for."""
from __future__ import annotations

import json
import re
from email.utils import parsedate_to_datetime
from urllib.parse import quote_plus
from xml.etree import ElementTree as ET

import httpx

from .. import db
from . import secrets

_UA = {"User-Agent": "Mozilla/5.0 (compatible; ScoutNews/1.0)"}

# ───────────────────────── AI curation (web_search) ─────────────────────────
_AI_MODEL = "claude-sonnet-4-6"
_AI_API = "https://api.anthropic.com/v1/messages"
_CATEGORIES = ("policy", "development", "market", "infrastructure", "community")

_SYS = (
    "You are a real-estate news curator for a property-research app. For the given "
    "place, use web search to find RECENT (last ~45 days) SUBSTANTIVE news about "
    "housing, real estate, land use, zoning, development approvals, construction, "
    "local-government decisions, public-land actions (e.g. federal land swaps), and "
    "market trends. STRICTLY EXCLUDE: individual property/MLS listings, real-estate "
    "agent or brokerage promos, and obituaries. Prefer local news outlets and "
    "government sources."
)


def _ask(area: str) -> str:
    return (
        f"Place: {area}. Find up to 6 substantive items. Return ONLY a JSON array "
        "(no prose, no markdown fences) where each element is "
        '{"title": str, "url": str, "source": str, "published": "YYYY-MM-DD"|null, '
        '"summary": one sentence on why it matters, '
        f'"category": one of {list(_CATEGORIES)}, "relevance": 0.0-1.0}}. '
        "Only include items with relevance >= 0.5. If nothing qualifies, return []."
    )


def _extract_json_array(text: str) -> list[dict]:
    if not text:
        return []
    # Strip code fences then grab the outermost [...] block.
    text = re.sub(r"```(?:json)?", "", text)
    start, depth = text.find("["), 0
    if start < 0:
        return []
    for i in range(start, len(text)):
        depth += (text[i] == "[") - (text[i] == "]")
        if depth == 0:
            try:
                arr = json.loads(text[start:i + 1])
                return arr if isinstance(arr, list) else []
            except Exception:  # noqa: BLE001
                return []
    return []


async def _curate_area(area: str, key: str, client: httpx.AsyncClient) -> list[dict]:
    """One web_search-backed Claude call → cleaned, relevant items for an area."""
    payload = {
        "model": _AI_MODEL, "max_tokens": 2000, "system": _SYS,
        "tools": [{"type": "web_search_20250305", "name": "web_search", "max_uses": 5}],
        "messages": [{"role": "user", "content": _ask(area)}],
    }
    r = await client.post(_AI_API, json=payload, headers={
        "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    r.raise_for_status()
    body = r.json()
    text = "".join(b.get("text", "") for b in body.get("content", []) if b.get("type") == "text")
    out = []
    for it in _extract_json_array(text):
        url, title = (it.get("url") or "").strip(), (it.get("title") or "").strip()
        if not url.startswith("http") or not title:
            continue
        try:
            rel = float(it.get("relevance", 0))
        except Exception:  # noqa: BLE001
            rel = 0.0
        if rel < 0.5:
            continue
        cat = (it.get("category") or "").strip().lower()
        out.append({
            "url": url, "title": title[:300], "source": (it.get("source") or "")[:120],
            "summary": (it.get("summary") or "")[:500], "area": area,
            "category": cat if cat in _CATEGORIES else "community",
            "relevance": round(rel, 2), "published": _parse_date(it.get("published")),
        })
    return out


# ───────────────────────── og:image (tiles) ─────────────────────────
_OG_RES = (
    re.compile(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)', re.I),
    re.compile(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']', re.I),
    re.compile(r'<meta[^>]+name=["\']twitter:image["\'][^>]+content=["\']([^"\']+)', re.I),
)


async def fetch_og_image(url: str, client: httpx.AsyncClient) -> str | None:
    try:
        r = await client.get(url, timeout=8, follow_redirects=True, headers=_UA)
        html = r.text[:200_000]
        for rx in _OG_RES:
            m = rx.search(html)
            if m and m.group(1).startswith("http"):
                return m.group(1)
    except Exception:  # noqa: BLE001
        pass
    return None


def _parse_date(s):
    if not s:
        return None
    try:
        from datetime import datetime
        return datetime.fromisoformat(str(s)[:10])
    except Exception:  # noqa: BLE001
        try:
            return parsedate_to_datetime(s)
        except Exception:  # noqa: BLE001
            return None


async def _store(conn, it: dict, ai: bool) -> bool:
    res = await conn.execute(
        """INSERT INTO news_items (url, url_key, title, source, summary, area, location_id,
               published, image_url, category, relevance, ai)
           VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12)
           ON CONFLICT (url_key) DO UPDATE SET
               image_url=COALESCE(EXCLUDED.image_url, news_items.image_url),
               summary=COALESCE(NULLIF(EXCLUDED.summary,''), news_items.summary),
               category=COALESCE(EXCLUDED.category, news_items.category),
               relevance=COALESCE(EXCLUDED.relevance, news_items.relevance),
               ai=news_items.ai OR EXCLUDED.ai""",
        it["url"], it["url"][:500], it["title"], it.get("source"), it.get("summary"),
        it["area"], it.get("location_id"), it.get("published"), it.get("image_url"),
        it.get("category"), it.get("relevance"), ai)
    return res.endswith(" 1")   # INSERT 0 1 → new row


async def ai_scan(conn, key: str, *, limit_per_area: int = 6) -> dict:
    locs = await conn.fetch("SELECT id, label FROM locations WHERE enabled=TRUE ORDER BY id")
    new = found = 0
    errors = []
    async with httpx.AsyncClient(timeout=120) as client:
        for loc in locs:
            try:
                items = (await _curate_area(loc["label"], key, client))[:limit_per_area]
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{loc['label']}: {str(exc)[:80]}")
                continue
            for it in items:
                it["location_id"] = loc["id"]
                it["image_url"] = await fetch_og_image(it["url"], client)
                found += 1
                if await _store(conn, it, ai=True):
                    new += 1
    out = {"mode": "ai", "areas": len(locs), "found": found, "new": new}
    if errors:
        out["ai_errors"] = errors[:6]
    return out


# ───────────────────────── RSS fallback ─────────────────────────
_RSS = "https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"


def _query(label: str) -> str:
    q = (f'"{label}" (real estate OR housing market OR development OR zoning OR construction) '
         f'-site:realtor.com -site:zillow.com -site:trulia.com -site:redfin.com -obituary')
    return quote_plus(q)


def _parse_rss(xml: str, area: str, location_id) -> list[dict]:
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
        out.append({
            "url": link, "title": title, "source": src_el.text.strip() if src_el is not None and src_el.text else "",
            "summary": re.sub("<[^>]+>", "", item.findtext("description") or "")[:500],
            "published": _parse_date(item.findtext("pubDate")), "area": area, "location_id": location_id,
        })
    return out


async def rss_scan(conn, *, limit_per_area: int = 30) -> dict:
    locs = await conn.fetch("SELECT id, label FROM locations WHERE enabled=TRUE ORDER BY id")
    new = found = 0
    async with httpx.AsyncClient(timeout=20, follow_redirects=True, headers=_UA) as client:
        for loc in locs:
            try:
                r = await client.get(_RSS.format(q=_query(loc["label"])))
                items = _parse_rss(r.text, loc["label"], loc["id"])[:limit_per_area]
            except Exception:  # noqa: BLE001
                continue
            for it in items:
                found += 1
                if await _store(conn, it, ai=False):
                    new += 1
    return {"mode": "rss", "areas": len(locs), "found": found, "new": new}


async def _ai_enabled() -> bool:
    """Honour the 'ai' feature switch — curation costs Claude credit."""
    async with db.pool().acquire() as c:
        row = await c.fetchval("SELECT value FROM app_settings WHERE key='features'")
    if not row:
        return True
    feats = json.loads(row) if isinstance(row, str) else row
    return (feats or {}).get("ai", True) is not False


async def run_scan(conn) -> dict:
    """AI curation when an Anthropic key is configured; RSS otherwise / on AI failure."""
    locs = await conn.fetchval("SELECT count(*) FROM locations WHERE enabled=TRUE")
    if not locs:
        return {"areas": 0, "found": 0, "new": 0, "note": "no enabled locations"}
    key = await secrets.get_secret("anthropic") if await _ai_enabled() else None
    if key:
        out = await ai_scan(conn, key)
        if out["new"] == 0 and out.get("ai_errors"):
            out["fallback"] = await rss_scan(conn)   # don't leave the feed empty
        return out
    out = await rss_scan(conn)
    out["note"] = ("AI features are off — using RSS" if not await _ai_enabled()
                   else "no Anthropic key — set one in Settings for AI-curated news")
    return out


# ───────────────────────── reads ─────────────────────────
async def list_news(area: str | None = None, limit: int = 100) -> list[dict]:
    async with db.pool().acquire() as c:
        if area:
            rows = await c.fetch(
                """SELECT * FROM news_items WHERE area=$1
                   ORDER BY ai DESC, relevance DESC NULLS LAST, COALESCE(published, created_at) DESC
                   LIMIT $2""", area, limit)
        else:
            rows = await c.fetch(
                """SELECT * FROM news_items
                   ORDER BY ai DESC, relevance DESC NULLS LAST, COALESCE(published, created_at) DESC
                   LIMIT $1""", limit)
    return [dict(r) for r in rows]


async def areas() -> list[str]:
    async with db.pool().acquire() as c:
        rows = await c.fetch("SELECT DISTINCT area FROM news_items WHERE area IS NOT NULL ORDER BY area")
    return [r["area"] for r in rows]
