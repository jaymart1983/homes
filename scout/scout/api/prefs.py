"""Preferences of each person that follow the person to each device (owner, 2026-11-18). Table core.user_pref.

Routes (each needs a full session, a PUT also needs the CSRF token and the app origin):
- GET /api/prefs        {"prefs": {key: value}} of the person.
- PUT /api/prefs/{key}  body {"value": ...}. Each key has its own value rule (KEYS).

Keys:
- map.saved_area: the Saved Area of the map. An area id, or null for All.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Request, status
from psycopg.types.json import Jsonb
from pydantic import BaseModel

from scout.auth.deps import check_change, get_pools, require_user
from scout.auth.sessions import SessionInfo

router = APIRouter(
    prefix="/api/prefs", tags=["prefs"], dependencies=[Depends(require_user), Depends(check_change)]
)
User = Annotated[SessionInfo, Depends(require_user)]


def _area(value: Any) -> bool:
    return value is None or (isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 2**62)


#: Each known key and the rule of its value. A key that is not here gives HTTP 404.
KEYS: dict[str, Callable[[Any], bool]] = {"map.saved_area": _area}

PrefKey = Annotated[str, Path(min_length=1, max_length=64)]


class PrefBody(BaseModel):
    value: Any = None


@router.get("")
async def get_prefs(request: Request, user: User) -> dict[str, Any]:
    async with get_pools(request).app.connection() as conn:
        cur = await conn.execute("SELECT key, value FROM core.user_pref WHERE user_id = %s", (user.user_id,))
        rows = await cur.fetchall()
    return {"prefs": {str(k): v for k, v in rows if k in KEYS}}


@router.put("/{key}")
async def put_pref(key: PrefKey, body: PrefBody, request: Request, user: User) -> dict[str, Any]:
    rule = KEYS.get(key)
    if rule is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "The preference does not exist.")
    if not rule(body.value):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "The value is not valid for this preference."
        )
    async with get_pools(request).app.connection() as conn:
        await conn.execute(
            "INSERT INTO core.user_pref (user_id, key, value) VALUES (%s, %s, %s)"
            " ON CONFLICT (user_id, key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()",
            (user.user_id, key, Jsonb(body.value)),
        )
    return {"key": key, "value": body.value}
