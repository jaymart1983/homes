"""Integrations / API-key management. WRITE-ONLY: the UI can set or clear a key and
see whether one is set, but the plaintext value is never returned."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ..db import is_up
from ..permissions import need
from ..services import secrets

router = APIRouter(prefix="/secrets", tags=["secrets"])

# Known integrations surfaced in the Settings panel (free unless noted).
# `url` = where to request / manage the API key.
KNOWN = [
    {"name": "anthropic", "label": "Anthropic (Claude AI)", "note": "powers Scout AI suggestions",
     "url": "https://console.anthropic.com/settings/keys"},
    {"name": "census", "label": "US Census", "note": "demographics / permits (optional, raises rate limit)",
     "url": "https://api.census.gov/data/key_signup.html"},
    {"name": "walkscore", "label": "Walk Score", "note": "walk/bike/transit scores",
     "url": "https://www.walkscore.com/professional/api-sign-up.php"},
    {"name": "greatschools", "label": "GreatSchools", "note": "nearby school ratings",
     "url": "https://www.greatschools.org/api/"},
    {"name": "nps", "label": "National Park Service", "note": "parks/events near a location",
     "url": "https://www.nps.gov/subjects/developer/get-started.htm"},
    {"name": "ticketmaster", "label": "Ticketmaster", "note": "more events (optional)",
     "url": "https://developer.ticketmaster.com/products-and-docs/apis/getting-started/"},
    {"name": "seatgeek", "label": "SeatGeek", "note": "more events (optional)",
     "url": "https://seatgeek.com/account/develop"},
    {"name": "resend", "label": "Resend (send email)", "note": "lets the in-app Mail tab send mail; verify scoutguide.net in Resend first",
     "url": "https://resend.com/api-keys"},
]


class SecretBody(BaseModel):
    value: str
    part: str = "key"   # "key" (API key / client ID) or "secret" (token / client secret)


def _part(p: str) -> str:
    return "secret" if (p or "").lower() == "secret" else "key"


@router.get("", dependencies=[need("admin:secrets")])
async def list_secrets():
    if not is_up():
        raise HTTPException(503, "database unavailable")
    have = set(await secrets.list_names())

    async def flags(n: str) -> dict:
        # "set" only if the stored value actually DECRYPTS with the current key — a value
        # encrypted under an old/lost key reads as unset so it prompts a clean re-entry.
        key_set = (n in have) and (await secrets.get_part(n, "key")) is not None
        secret_set = (f"{n}__secret" in have) and (await secrets.get_part(n, "secret")) is not None
        return {"key_set": key_set, "secret_set": secret_set, "set": key_set or secret_set}

    out = [{**k, **(await flags(k["name"]))} for k in KNOWN]
    known = {k["name"] for k in KNOWN}
    # surface any stored bare names not in KNOWN (ignore their "__secret" companions)
    extras = [n for n in have if n not in known and not n.endswith("__secret")]
    out += [{"name": n, "label": n, "note": "", "url": None, **(await flags(n))} for n in extras]
    return out


@router.put("/{name}", dependencies=[need("admin:secrets")])
async def put_secret(name: str, body: SecretBody):
    if not is_up():
        raise HTTPException(503, "database unavailable")
    if not body.value.strip():
        raise HTTPException(400, "empty value")
    part = _part(body.part)
    await secrets.set_secret(name.strip().lower(), body.value.strip(), part)
    return {"ok": True, "name": name, "part": part, "set": True}


@router.delete("/{name}", dependencies=[need("admin:secrets")])
async def del_secret(name: str, part: str = "key"):
    if not is_up():
        raise HTTPException(503, "database unavailable")
    part = _part(part)
    await secrets.delete_secret(name.strip().lower(), part)
    return {"ok": True, "name": name, "part": part, "set": False}
