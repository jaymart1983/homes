"""Integrations / API-key management. WRITE-ONLY: the UI can set or clear a key and
see whether one is set, but the plaintext value is never returned."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ..db import is_up
from ..services import secrets

router = APIRouter(prefix="/secrets", tags=["secrets"])

# Known integrations surfaced in the Settings panel (free unless noted).
KNOWN = [
    {"name": "anthropic", "label": "Anthropic (Claude AI)", "note": "powers Scout AI suggestions"},
    {"name": "census", "label": "US Census", "note": "demographics / permits (optional, raises rate limit)"},
    {"name": "walkscore", "label": "Walk Score", "note": "walk/bike/transit scores"},
    {"name": "greatschools", "label": "GreatSchools", "note": "nearby school ratings"},
    {"name": "nps", "label": "National Park Service", "note": "parks/events near a location"},
    {"name": "ticketmaster", "label": "Ticketmaster", "note": "more events (optional)"},
    {"name": "seatgeek", "label": "SeatGeek", "note": "more events (optional)"},
    {"name": "shovels", "label": "Shovels.ai", "note": "address-level building permits (paid)"},
]


class SecretBody(BaseModel):
    value: str


@router.get("")
async def list_secrets():
    if not is_up():
        raise HTTPException(503, "database unavailable")
    have = set(await secrets.list_names())
    out = [{**k, "set": k["name"] in have} for k in KNOWN]
    known_names = {k["name"] for k in KNOWN}
    out += [{"name": n, "label": n, "note": "", "set": True} for n in have if n not in known_names]
    return out


@router.put("/{name}")
async def put_secret(name: str, body: SecretBody):
    if not is_up():
        raise HTTPException(503, "database unavailable")
    if not body.value.strip():
        raise HTTPException(400, "empty value")
    await secrets.set_secret(name.strip().lower(), body.value.strip())
    return {"ok": True, "name": name, "set": True}


@router.delete("/{name}")
async def del_secret(name: str):
    if not is_up():
        raise HTTPException(503, "database unavailable")
    await secrets.delete_secret(name.strip().lower())
    return {"ok": True, "name": name, "set": False}
