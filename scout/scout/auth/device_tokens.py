"""Device tokens of the Android Auto app (work package AA-01, PLAN.md section 10 item 5).

The car app has no login session. A person makes a device token in Settings. Settings shows the token one
time as a QR code. The car app sends it as "Authorization: Bearer <token>".

Rules:
- A device token has the single scope near:read. It works only on GET /api/near.
- A request with a device token gets 403 on each other route. DeviceTokenGate enforces this rule for the
  full app: API routes, OAuth routes, /mcp and the web app files. The gate looks only at the form of the
  credential (the prefix sgd_). It does not examine if the token is valid.
- The gate only refuses requests. It never accepts one. GET /api/near checks the token itself.
- The table auth.device_token holds only a keyed hash of the token (HMAC-SHA256 with the session key).
- A token stops after one year. A person can have 5 active tokens at most and can revoke each one.
- The token is never in a query string. The pair links carry it in the URL fragment only.
"""

from __future__ import annotations

import json
import re
import time
from collections import deque
from dataclasses import dataclass
from datetime import timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Request, Response, status
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.types import ASGIApp, Receive, Scope, Send

from scout.auth.crypto import keyed_hash, new_token
from scout.auth.deps import check_change, get_pools, get_settings, require_user
from scout.auth.sessions import SessionInfo

SCOPE_NEAR_READ = "near:read"
NEAR_PATH = "/api/near"
TOKEN_PREFIX = "sgd_"  # noqa: S105 - a public prefix, not a secret.
TOKEN_RE = re.compile(r"sgd_[A-Za-z0-9_-]{43}")
TOKEN_LIFETIME = timedelta(days=365)
MAX_TOKENS_PER_USER = 5
LAST_USED_UPDATE_SECONDS = 60
# The Android app handles this scheme (scout/mobile/android/car, PairActivity).
PHONE_PAIR_SCHEME = "net.scoutguide.app.car"
PAIR_PATH = "/car/pair"
GATE_MESSAGE = "A device token can use only GET /api/near."
_NO_TOKEN = "Send a valid device token."  # noqa: S105 - an error text, not a secret.


@dataclass(frozen=True)
class DeviceToken:
    """A valid device token and its user."""

    id: int
    user_id: int
    scope: str


def new_device_token() -> str:
    """Return a new random device token with 256 random bits."""
    return TOKEN_PREFIX + new_token(32)


def device_token_hash(key: bytes, token: str) -> bytes:
    """Return the stored hash of a device token."""
    return keyed_hash(key, "device-token", token)


def bearer_value(header: str | None) -> str | None:
    """Return the credential of an "Authorization: Bearer" header, or None."""
    if not header:
        return None
    parts = header.split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    return parts[1]


def looks_like_device_token(value: str | None) -> bool:
    """True if the credential has the device token prefix. Upper case and lower case are the same."""
    return value is not None and value[: len(TOKEN_PREFIX)].lower() == TOKEN_PREFIX


def pair_links(public_origin: str, token: str) -> dict[str, str]:
    """Return the two pair links. Each link has the token in the fragment only.

    qr_url: an App Link for the QR code. The phone camera opens it in the Scout app.
    phone_url: a link for a tap on the phone that has the Scout app.
    """
    return {
        "qr_url": f"{public_origin.rstrip('/')}{PAIR_PATH}#{token}",
        "phone_url": f"{PHONE_PAIR_SCHEME}://pair#{token}",
    }


# The gate ------------------------------------------------------------------------------------------


class DeviceTokenGate:
    """ASGI middleware. It answers 403 when a device token is sent to a route other than GET /api/near."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket") or not self._has_device_token(scope):
            await self.app(scope, receive, send)
            return
        if scope["type"] == "http" and scope.get("method") == "GET" and scope.get("path") == NEAR_PATH:
            await self.app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        body = json.dumps({"detail": GATE_MESSAGE}).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 403,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                    (b"cache-control", b"no-store"),
                    (b"x-content-type-options", b"nosniff"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": b"" if scope.get("method") == "HEAD" else body})

    @staticmethod
    def _has_device_token(scope: Scope) -> bool:
        for name, value in scope.get("headers") or ():
            if name.lower() == b"authorization" and looks_like_device_token(
                bearer_value(value.decode("latin-1"))
            ):
                return True
        return False


# Request limit -------------------------------------------------------------------------------------


class RequestLimit:
    """A sliding-window request count for each key, in the memory of the app process.

    The app runs as one process. A restart clears the counts, which is acceptable for this limit.
    """

    def __init__(self, max_requests: int, window_seconds: float, max_keys: int = 1000) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self.max_keys = max_keys
        self._hits: dict[int, deque[float]] = {}

    def allow(self, key: int, now: float | None = None) -> int:
        """Count one request. Return 0 when it is permitted, else the wait time in seconds (1 or more)."""
        now = time.monotonic() if now is None else now
        start = now - self.window_seconds
        hits = self._hits.get(key)
        if hits is None:
            if len(self._hits) >= self.max_keys:
                self._drop_old(start)
            hits = self._hits.setdefault(key, deque())
        while hits and hits[0] <= start:
            hits.popleft()
        if len(hits) >= self.max_requests:
            return max(1, int(hits[0] + self.window_seconds - now))
        hits.append(now)
        return 0

    def _drop_old(self, start: float) -> None:
        for key in [k for k, hits in self._hits.items() if not hits or hits[-1] <= start]:
            del self._hits[key]
        if len(self._hits) >= self.max_keys:
            # Each key is active. Remove the key with the oldest last request.
            del self._hits[min(self._hits, key=lambda k: self._hits[k][-1])]

    def size(self) -> int:
        return len(self._hits)

    def clear(self) -> None:
        self._hits.clear()


# Store ---------------------------------------------------------------------------------------------


async def create_token(conn: AsyncConnection, key: bytes, user_id: int, label: str) -> dict[str, Any] | None:
    """Insert a new token for the user. Return the row and the plain token, or None at the token limit.

    The caller must use a transaction. A lock for the user makes the count and the insert one step.
    """
    await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"device-token:{user_id}",))
    cur = await conn.execute(
        """
        SELECT count(*) FROM auth.device_token
         WHERE user_id = %s AND revoked_at IS NULL AND expires_at > now()
        """,
        (user_id,),
    )
    row = await cur.fetchone()
    if row and row[0] >= MAX_TOKENS_PER_USER:
        return None
    token = new_device_token()
    async with conn.cursor(row_factory=dict_row) as dcur:
        await dcur.execute(
            """
            INSERT INTO auth.device_token (user_id, token_hash, scope, label, expires_at)
            VALUES (%s, %s, %s, %s, now() + %s)
            RETURNING id, label, scope, created_at, last_used_at, expires_at
            """,
            (user_id, device_token_hash(key, token), SCOPE_NEAR_READ, label, TOKEN_LIFETIME),
        )
        made = await dcur.fetchone()
    assert made is not None
    return {**made, "token": token}


async def list_tokens(conn: AsyncConnection, user_id: int) -> list[dict[str, Any]]:
    """Return the active tokens of the user. No row holds the token or its hash."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT id, label, scope, created_at, last_used_at, expires_at
              FROM auth.device_token
             WHERE user_id = %s AND revoked_at IS NULL AND expires_at > now()
             ORDER BY created_at DESC, id DESC
            """,
            (user_id,),
        )
        return await cur.fetchall()


async def revoke_token(conn: AsyncConnection, user_id: int, token_id: int) -> bool:
    """Revoke one token of the user. Return False when the user has no such active token."""
    cur = await conn.execute(
        """
        UPDATE auth.device_token SET revoked_at = now()
         WHERE id = %s AND user_id = %s AND revoked_at IS NULL
        """,
        (token_id, user_id),
    )
    return cur.rowcount == 1


async def lookup_token(conn: AsyncConnection, key: bytes, token: str) -> DeviceToken | None:
    """Return the token row for a plain token. Return None when it is unknown, expired or revoked."""
    if not TOKEN_RE.fullmatch(token):
        return None
    cur = await conn.execute(
        """
        SELECT t.id, t.user_id, t.scope,
               (t.last_used_at IS NULL OR t.last_used_at < now() - make_interval(secs => %s)) AS stale
          FROM auth.device_token t
          JOIN auth.app_user u ON u.id = t.user_id
         WHERE t.token_hash = %s
           AND t.revoked_at IS NULL
           AND t.expires_at > now()
           AND u.disabled_at IS NULL
           AND u.role IN ('admin', 'member')
        """,
        (LAST_USED_UPDATE_SECONDS, device_token_hash(key, token)),
    )
    row = await cur.fetchone()
    if row is None:
        return None
    if row[3]:
        await conn.execute("UPDATE auth.device_token SET last_used_at = now() WHERE id = %s", (row[0],))
    return DeviceToken(id=row[0], user_id=row[1], scope=row[2])


async def require_near_token(request: Request) -> DeviceToken:
    """Return the device token of the request. Raise 401 when it is missing or not valid.

    Only the Authorization header counts. A login session or a query value does not open the route.
    """
    token = bearer_value(request.headers.get("authorization"))
    found = None
    if token is not None and TOKEN_RE.fullmatch(token):
        settings = get_settings(request)
        async with get_pools(request).app.connection() as conn:
            found = await lookup_token(conn, settings.session_key, token)
    if found is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, _NO_TOKEN, headers={"WWW-Authenticate": "Bearer"})
    if found.scope != SCOPE_NEAR_READ:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "The token does not have the scope near:read.")
    return found


# Settings routes -----------------------------------------------------------------------------------

router = APIRouter(
    prefix="/api/auth/device-tokens",
    tags=["auth"],
    dependencies=[Depends(require_user), Depends(check_change)],
)
User = Annotated[SessionInfo, Depends(require_user)]


class TokenIn(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    label: Annotated[str, Field(max_length=200)] = "Car"

    @field_validator("label")
    @classmethod
    def _label(cls, value: str) -> str:
        value = " ".join(value.split())
        if not 1 <= len(value) <= 80:
            raise ValueError("The label must have 1 to 80 characters.")
        return value


@router.get("")
async def list_device_tokens(request: Request, user: User) -> dict:
    """Return the active device tokens of the caller."""
    async with get_pools(request).app.connection() as conn:
        return {"tokens": await list_tokens(conn, user.user_id), "max": MAX_TOKENS_PER_USER}


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_device_token(body: TokenIn, request: Request, response: Response, user: User) -> dict:
    """Make one device token for the caller. The response shows the token one time."""
    settings = get_settings(request)
    async with get_pools(request).app.connection() as conn, conn.transaction():
        made = await create_token(conn, settings.session_key, user.user_id, body.label)
    if made is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"You have {MAX_TOKENS_PER_USER} car tokens. Remove one first.",
        )
    response.headers["Cache-Control"] = "no-store"
    return {**made, **pair_links(settings.public_origin, made["token"])}


@router.post("/{token_id}/revoke", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_device_token(
    token_id: Annotated[int, Path(ge=1, le=2**63 - 1)], request: Request, user: User
) -> Response:
    """Revoke one device token of the caller."""
    async with get_pools(request).app.connection() as conn:
        if not await revoke_token(conn, user.user_id, token_id):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "The car token does not exist.")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
