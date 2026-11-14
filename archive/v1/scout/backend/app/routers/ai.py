"""Scout AI: weekend-planner suggestions + in-context helpers (mail, listings)."""
from __future__ import annotations

import re

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import db
from ..permissions import need
from ..services import ai

router = APIRouter(prefix="/ai", tags=["ai"])


class SuggestBody(BaseModel):
    radius: int = 250


async def _ai_enabled() -> bool:
    """The 'ai' feature flag gates every Claude-backed endpoint.

    Enforced server-side, not just by hiding buttons: these calls cost real money,
    so a disabled switch must make them impossible even from a stale page, the API,
    or MCP."""
    from .. import db
    if not db.is_up():
        return True
    import json as _json
    async with db.pool().acquire() as c:
        row = await c.fetchval("SELECT value FROM app_settings WHERE key='features'")
    if not row:
        return True
    feats = _json.loads(row) if isinstance(row, str) else row
    return (feats or {}).get("ai", True) is not False


def _ai_off():
    raise HTTPException(503, "AI features are turned off (Settings → Features → AI)")


@router.post("/suggest", dependencies=[need("ai:use", "dashboard:view")])
async def suggest(body: SuggestBody | None = None):
    if not await _ai_enabled():
        _ai_off()
    radius = (body.radius if body else 250)
    return await ai.suggest(int(radius))


# ---------- in-context helpers ----------
def _strip(html: str) -> str:
    t = re.sub(r"(?is)<(script|style|head)[^>]*>.*?</\1>", " ", html or "")
    return re.sub(r"\s+", " ", re.sub(r"(?s)<[^>]+>", " ", t)).strip()


async def _mail_text(mid: int) -> tuple[str, dict]:
    from ..services import mail as M
    msg = await M.get_message(mid)
    if not msg:
        raise HTTPException(404, "message not found")
    text = (msg.get("body") or "").strip() or _strip(msg.get("html") or "")
    return text[:9000], msg


class MailAIBody(BaseModel):
    id: int
    intent: str = ""


@router.post("/mail/summarize", dependencies=[need("ai:use", "mail:view")])
async def mail_summarize(body: MailAIBody):
    if not await _ai_enabled():
        _ai_off()
    text, msg = await _mail_text(body.id)
    if not text:
        return {"error": "empty"}
    r = await ai.complete(
        f"Subject: {msg.get('subject','')}\nFrom: {msg.get('sender','')}\n\n{text}",
        system="Summarize this email in 2–3 tight bullet points, then a one-line 'Action:' if any "
               "action is needed (else omit). Plain text, no preamble.",
        max_tokens=300)
    return r


@router.post("/mail/reply", dependencies=[need("ai:use", "mail:view")])
async def mail_reply(body: MailAIBody):
    if not await _ai_enabled():
        _ai_off()
    text, msg = await _mail_text(body.id)
    intent = body.intent.strip() or "a brief, friendly, professional reply"
    r = await ai.complete(
        f"Original email from {msg.get('sender','')}:\nSubject: {msg.get('subject','')}\n\n{text}\n\n"
        f"Write {intent}. Return ONLY the reply body text (no subject line, no signature block, no preamble).",
        system="You draft email replies for the user. Match a natural, concise tone. Plain text only.",
        max_tokens=500)
    return r


class ListingAIBody(BaseModel):
    id: str


@router.post("/listing/take", dependencies=[need("ai:use", any_of=("listings:view", "map:view", "dashboard:view", "invest:view", "route:view"))])
async def listing_take(body: ListingAIBody):
    if not await _ai_enabled():
        _ai_off()
    if not db.is_up():
        raise HTTPException(503, "db down")
    async with db.pool().acquire() as conn:
        row = await conn.fetchrow(
            "SELECT address, price, beds, baths, sqft, status, "
            "round(price/NULLIF(sqft,0)) AS ppsf FROM listings WHERE id=$1", body.id)
        if not row:
            raise HTTPException(404, "listing not found")
        area = (row["address"] or "").split(",")
        area = area[1].strip() if len(area) > 1 else ""
        comp = await conn.fetchrow(
            "SELECT round(percentile_cont(0.5) WITHIN GROUP (ORDER BY price/NULLIF(sqft,0))) AS med_ppsf, "
            "count(*) AS n FROM listings WHERE address ILIKE $1 AND sqft>400 "
            "AND COALESCE(status,'') NOT IN ('off_market','sold')", f"%{area}%")
    d = dict(row)
    d["area_median_ppsf"] = comp["med_ppsf"] if comp else None
    d["area_listings"] = comp["n"] if comp else 0
    r = await ai.complete(
        f"Listing data (JSON): {d}",
        system="You are a pragmatic real-estate investor analyzing a single listing for a flip/value "
               "buyer in the Treasure Valley. In 3–4 sentences give a candid 'take': is the $/sqft above "
               "or below the area median, what the beds/baths/size/status suggest about value, and one "
               "concrete thing to check before offering. Plain text, no preamble, no markdown headers.",
        max_tokens=320)
    return r
