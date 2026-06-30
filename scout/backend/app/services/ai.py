"""Scout AI — synthesizes live data (market areas, value listings, available campgrounds,
family events, weather) into (1) listing hotspots to scout and (2) family weekend trips.
Uses the Anthropic API with a key from the encrypted key store; degrades to {error:'no_key'}."""
from __future__ import annotations

import json

import httpx

from .. import db
from . import secrets
from . import weather as wx

_MODEL = "claude-sonnet-4-6"
_API = "https://api.anthropic.com/v1/messages"


async def complete(prompt: str, system: str = "", max_tokens: int = 700,
                   model: str | None = None) -> dict:
    """Generic single-shot completion. Returns {'text': ...} or {'error': ...}."""
    key = await secrets.get_secret("anthropic")
    if not key:
        return {"error": "no_key"}
    payload = {"model": model or _MODEL, "max_tokens": max_tokens,
               "messages": [{"role": "user", "content": prompt[:16000]}]}
    if system:
        payload["system"] = system
    try:
        async with httpx.AsyncClient(timeout=45.0) as c:
            r = await c.post(_API, json=payload, headers={
                "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
            r.raise_for_status()
            return {"text": r.json()["content"][0]["text"].strip()}
    except Exception as exc:  # noqa: BLE001
        return {"error": "ai_failed", "detail": str(exc)[:200]}


async def _gather_context() -> dict:
    ctx: dict = {}
    if not db.is_up():
        return ctx
    async with db.pool().acquire() as conn:
        areas = await conn.fetch(
            """SELECT trim(split_part(address,',',2)) AS area, count(*) AS active,
                      round(percentile_cont(0.5) WITHIN GROUP (ORDER BY price)) AS median_price
               FROM listings WHERE source_site='redfin'
                 AND COALESCE(status,'') NOT IN ('off_market','sold') AND address IS NOT NULL
               GROUP BY 1 HAVING count(*) > 2 ORDER BY active DESC LIMIT 8""")
        ctx["market_areas"] = [dict(a) for a in areas]
        deals = await conn.fetch(
            """SELECT split_part(address,',',1) AS addr, price, beds, baths, sqft,
                      round(price / NULLIF(sqft,0)) AS price_per_sqft,
                      trim(split_part(address,',',2)) AS area
               FROM listings WHERE source_site='redfin'
                 AND COALESCE(status,'') NOT IN ('off_market','sold')
                 AND price > 50000 AND sqft > 600
               ORDER BY price::float / NULLIF(sqft,0) ASC LIMIT 8""")
        ctx["value_listings"] = [dict(d) for d in deals]
        camps = await conn.fetch(
            """SELECT DISTINCT c.name, c.id FROM availability_snapshots s
               JOIN campgrounds c ON c.id = s.campground_id
               WHERE s.status='available' AND s.night >= CURRENT_DATE
                 AND s.observed_at > now() - interval '4 days' LIMIT 12""")
        ctx["available_campgrounds"] = [dict(c) for c in camps]
        evs = await conn.fetch(
            """SELECT title, venue, area, category, starts_at FROM events
               WHERE starts_at >= now() AND starts_at < now() + interval '21 days'
               ORDER BY starts_at LIMIT 18""")
        ctx["upcoming_events"] = [dict(e) for e in evs]
        loc = await conn.fetchrow(
            "SELECT label, lat, lng FROM locations WHERE lat IS NOT NULL ORDER BY id LIMIT 1")
    if loc:
        ctx["home"] = {"label": loc["label"], "lat": loc["lat"], "lng": loc["lng"]}
        try:
            w = await wx.forecast(loc["lat"], loc["lng"], 7)
            ctx["weather"] = {"current": w.get("current"), "days": w.get("days")}
        except Exception:  # noqa: BLE001
            pass
    return ctx


async def suggest(radius_mi: int = 250) -> dict:
    key = await secrets.get_secret("anthropic")
    if not key:
        return {"error": "no_key"}
    ctx = await _gather_context()
    system = (
        "You are Scout, an assistant for a family in the Treasure Valley, Idaho who wants to "
        "(a) spot real-estate areas worth scouting for flips/value, and (b) plan family weekend "
        "adventures (travel-trailer camping, truck off-roading, unique places) with a toddler + 2 dogs. "
        "Use ONLY the provided JSON data. Respond with STRICT JSON (no prose, no markdown) shaped: "
        '{"listing_hotspots":[{"area":str,"why":str}],'
        '"trips":[{"title":str,"drive":str,"campground":str,"event":str,"weather":str,"why":str}]}. '
        f"Trips should be within ~{radius_mi} miles and combine an AVAILABLE campground + a family-friendly "
        "event + favorable weather when possible. Max 4 of each. Be concrete and cite the data.")
    payload = {"model": _MODEL, "max_tokens": 1300, "system": system,
               "messages": [{"role": "user", "content": json.dumps(ctx, default=str)[:14000]}]}
    try:
        async with httpx.AsyncClient(timeout=45.0) as c:
            r = await c.post(_API, json=payload, headers={
                "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
            r.raise_for_status()
            txt = r.json()["content"][0]["text"]
    except Exception as exc:  # noqa: BLE001
        return {"error": "ai_failed", "detail": str(exc)[:200]}
    s = txt.strip()
    i, j = s.find("{"), s.rfind("}")
    try:
        parsed = json.loads(s[i:j + 1]) if i >= 0 else {}
    except Exception:  # noqa: BLE001
        parsed = {}
    return {
        "hotspots": parsed.get("listing_hotspots", [])[:4],
        "trips": parsed.get("trips", [])[:4],
        "based_on": {k: len(v) for k, v in ctx.items() if isinstance(v, list)},
    }
