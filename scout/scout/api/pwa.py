"""API of the installed web app: Web Push targets and the marks of "Drive with me" (work package MOB-01).

Routes:
- GET    /api/push/config             The VAPID public key for PushManager.subscribe() and the provider state.
- GET    /api/push/subscriptions      The push targets of the caller. The response has no endpoint and no key.
- POST   /api/push/subscriptions      Add one browser push subscription of the caller ("Turn on push").
                                      With "renew": true (the daily sync), update an enabled device only.
                                      With "platform": "ios" or "android" (M8b): store the device token of
                                      the phone app. The body then has no keys.
- DELETE /api/push/subscriptions/{id} Remove one push target of the caller.
- POST   /api/push/test               Queue one test push to each target of the caller.
- GET    /api/drive/marks             Ids of the listings with a "new" or a "price change" mark.

Rules:
- Each route needs a full session. Each change route needs the CSRF token and the app Origin.
- The app sends no push. It writes ops.outbox rows. The worker sends them through scout.egress.
- A subscription endpoint must be on a host and a path of the provider row web-push. The deny list wins.
- A device token of the phone app must have the form of its platform (scout.jobs.push_native). The worker
  builds the APNs URL from the token, so the form check is a security check.
- "Drive with me" calls /api/drive/marks one time when the mode starts. The mode sends no request for each
  position. No route of this module sends a request to a data source.
"""

from __future__ import annotations

import logging
import os
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response, status
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from pydantic import BaseModel, ConfigDict, Field

from scout.api.output_filter import scrub
from scout.auth.deps import check_change, get_pools, require_user
from scout.auth.sessions import SessionInfo
from scout.egress.deny import is_egress_denied_host
from scout.egress.http import normalize_host, path_allowed
from scout.jobs import push as push_core
from scout.jobs import push_native

log = logging.getLogger("scout.api.pwa")

router = APIRouter(prefix="/api", tags=["pwa"], dependencies=[Depends(require_user), Depends(check_change)])

User = Annotated[SessionInfo, Depends(require_user)]
MAX_TARGETS_PER_USER = 10
DRIVE_DAYS = 7
MAX_DRIVE_IDS = 20000


class SubscriptionKeys(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    p256dh: Annotated[str, Field(min_length=80, max_length=100, pattern=r"^[A-Za-z0-9_\-+/=]+$")]
    auth: Annotated[str, Field(min_length=16, max_length=32, pattern=r"^[A-Za-z0-9_\-+/=]+$")]


class SubscriptionIn(BaseModel):
    """The JSON form of a browser PushSubscription, plus a device label."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    # "web": a browser subscription with keys. "ios" or "android": the device token of the phone app (M8b).
    platform: Literal["web", "ios", "android"] = "web"
    endpoint: Annotated[str, Field(min_length=12, max_length=1024)]
    keys: SubscriptionKeys | None = None
    device_label: Annotated[str | None, Field(max_length=120)] = None
    # True for the daily sync of the app. It updates only an enabled device of the caller.
    renew: bool = False


def public_key() -> str | None:
    """Return the VAPID public key from SCOUT_VAPID_PUBLIC_KEY, or None when it is missing or not valid."""
    text = (os.environ.get("SCOUT_VAPID_PUBLIC_KEY") or "").strip()
    if not text:
        return None
    try:
        push_core.load_public_key(text)
    except push_core.PushConfigError:
        log.error("SCOUT_VAPID_PUBLIC_KEY is not a valid P-256 public key. The app offers no Web Push.")
        return None
    return push_core.b64u(push_core.b64u_decode(text))


async def _provider(conn: AsyncConnection) -> dict | None:
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        "SELECT enabled, hosts, path_prefixes FROM jobs.provider WHERE key = %s", (push_core.PROVIDER_KEY,)
    )
    return await cur.fetchone()


def endpoint_allowed(endpoint: str, provider: dict | None) -> bool:
    """Return True when the endpoint is an https URL on a host and a path of the provider row web-push."""
    if provider is None:
        return False
    try:
        parts = urlsplit(endpoint)
    except ValueError:
        return False
    host = normalize_host(parts.hostname or "")
    if (
        parts.scheme != "https"
        or not host
        or parts.username
        or parts.password
        or parts.port not in (None, 443)
    ):
        return False
    if is_egress_denied_host(host) or host not in {normalize_host(h) for h in provider["hosts"] or ()}:
        return False
    return path_allowed(tuple(provider["path_prefixes"] or ()), host, parts.path or "/")


def _host(endpoint: str) -> str:
    try:
        return normalize_host(urlsplit(endpoint).hostname or "")
    except ValueError:
        return ""


#: The push service host that the device list shows for a phone app target.
NATIVE_SERVICE_HOSTS = {"ios": push_native.APNS_HOSTS["production"], "android": "fcm.googleapis.com"}


def _service_host(platform: str, endpoint: str) -> str:
    return NATIVE_SERVICE_HOSTS.get(platform) or _host(endpoint)


# Push ----------------------------------------------------------------------------------------------


@router.get("/push/config")
async def push_config(request: Request) -> dict:
    """Return the VAPID public key and if the worker can send push messages now."""
    async with get_pools(request).app.connection() as conn:
        provider = await _provider(conn)
    return {
        "public_key": public_key(),
        "provider_enabled": bool(provider and provider["enabled"]),
    }


@router.get("/push/subscriptions")
async def list_subscriptions(request: Request, user: User) -> dict:
    """Return the push targets of the caller. Each row shows the push service host, not the endpoint."""
    async with get_pools(request).app.connection() as conn:
        cur = conn.cursor(row_factory=dict_row)
        await cur.execute(
            """
            SELECT id, platform, endpoint, device_label, created_at, last_success_at, failure_count,
                   disabled_at
              FROM ops.push_subscription WHERE user_id = %s ORDER BY id
            """,
            (user.user_id,),
        )
        rows = await cur.fetchall()
    for row in rows:
        row["service_host"] = _service_host(row["platform"], row.pop("endpoint"))
    return scrub({"subscriptions": rows})


@router.post("/push/subscriptions", status_code=status.HTTP_201_CREATED)
async def add_subscription(body: SubscriptionIn, request: Request, response: Response, user: User) -> dict:
    """Add or renew one browser subscription of the caller.

    renew false (the tap "Turn on push"): add the device, or turn it on again. A known endpoint moves to
    the caller. renew true (the daily sync): update the keys of an enabled device of the caller only.
    It adds no device and does not clear disabled_at. Without such a device, the answer is 404.
    """
    label = " ".join((body.device_label or "").split())[:120] or None
    if body.platform != "web":
        return await _add_native(body, request, user.user_id, label)
    try:
        if body.keys is None:
            raise push_core.PushConfigError("A browser subscription needs its keys.")
        push_core.load_public_key(body.keys.p256dh)
        if len(push_core.b64u_decode(body.keys.auth)) != 16:
            raise push_core.PushConfigError("The auth secret must hold 16 bytes.")
    except (push_core.PushConfigError, ValueError):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "The subscription keys are not valid."
        ) from None
    async with get_pools(request).app.connection() as conn:
        if not endpoint_allowed(body.endpoint, await _provider(conn)):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "Scout cannot send to this push service. Use Safari on the iPhone or Chrome on Android.",
            )
        if body.renew:
            row = await _renew(conn, body, user.user_id)
            if row is None:
                raise HTTPException(
                    status.HTTP_404_NOT_FOUND,
                    "Push is not on for this device. Tap 'Turn on push on this device' in Settings.",
                )
            response.status_code = status.HTTP_200_OK
            row["service_host"] = _host(body.endpoint)
            return scrub({"subscription": row})
        async with conn.transaction():
            cur = await conn.execute(
                """
                SELECT count(*) FROM ops.push_subscription
                 WHERE user_id = %s AND disabled_at IS NULL AND endpoint <> %s
                """,
                (user.user_id, body.endpoint),
            )
            count = await cur.fetchone()
            if count is not None and count[0] >= MAX_TARGETS_PER_USER:
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    f"You have {MAX_TARGETS_PER_USER} push devices. Remove one device first.",
                )
            dcur = conn.cursor(row_factory=dict_row)
            await dcur.execute(
                """
                INSERT INTO ops.push_subscription
                       (user_id, platform, endpoint, p256dh, auth_secret, device_label)
                VALUES (%s, 'web', %s, %s, %s, %s)
                ON CONFLICT (endpoint) DO UPDATE
                   SET user_id = EXCLUDED.user_id, p256dh = EXCLUDED.p256dh,
                       auth_secret = EXCLUDED.auth_secret,
                       device_label = coalesce(EXCLUDED.device_label, ops.push_subscription.device_label),
                       failure_count = 0, disabled_at = NULL
                RETURNING id, platform, device_label, created_at, last_success_at, failure_count, disabled_at
                """,
                (user.user_id, body.endpoint, body.keys.p256dh, body.keys.auth, label),
            )
            row = await dcur.fetchone()
    assert row is not None
    row["service_host"] = _host(body.endpoint)
    return scrub({"subscription": row})


async def _add_native(body: SubscriptionIn, request: Request, user_id: int, label: str | None) -> dict:
    """Store the device token of the phone app for the caller (M8b). The response holds no token.

    The shell sends the token at each start with the push permission, and again after 7 days. A known
    token moves to the caller and is on again. "renew" has no effect for a phone app.
    """
    if not push_native.valid_device_token(body.platform, body.endpoint):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "The device token is not valid.")
    async with get_pools(request).app.connection() as conn, conn.transaction():
        cur = await conn.execute(
            """
            SELECT count(*) FROM ops.push_subscription
             WHERE user_id = %s AND disabled_at IS NULL AND endpoint <> %s
            """,
            (user_id, body.endpoint),
        )
        count = await cur.fetchone()
        if count is not None and count[0] >= MAX_TARGETS_PER_USER:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"You have {MAX_TARGETS_PER_USER} push devices. Remove one device first.",
            )
        dcur = conn.cursor(row_factory=dict_row)
        await dcur.execute(
            """
            INSERT INTO ops.push_subscription (user_id, platform, endpoint, device_label)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (endpoint) DO UPDATE
               SET user_id = EXCLUDED.user_id, platform = EXCLUDED.platform,
                   p256dh = NULL, auth_secret = NULL,
                   device_label = coalesce(EXCLUDED.device_label, ops.push_subscription.device_label),
                   failure_count = 0, disabled_at = NULL
            RETURNING id, platform, device_label, created_at, last_success_at, failure_count, disabled_at
            """,
            (user_id, body.platform, body.endpoint, label),
        )
        row = await dcur.fetchone()
    assert row is not None
    row["service_host"] = _service_host(body.platform, body.endpoint)
    return scrub({"subscription": row})


async def _renew(conn: AsyncConnection, body: SubscriptionIn, user_id: int) -> dict | None:
    """Update the keys of an enabled web device of the user. Return the row, or None when there is no row."""
    assert body.keys is not None
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        """
        UPDATE ops.push_subscription
           SET p256dh = %s, auth_secret = %s
         WHERE endpoint = %s AND user_id = %s AND platform = 'web' AND disabled_at IS NULL
        RETURNING id, platform, device_label, created_at, last_success_at, failure_count, disabled_at
        """,
        (body.keys.p256dh, body.keys.auth, body.endpoint, user_id),
    )
    return await cur.fetchone()


@router.delete("/push/subscriptions/{target_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_subscription(
    target_id: Annotated[int, Path(ge=1)], request: Request, user: User
) -> Response:
    """Remove one push target of the caller."""
    async with get_pools(request).app.connection() as conn:
        cur = await conn.execute(
            "DELETE FROM ops.push_subscription WHERE id = %s AND user_id = %s", (target_id, user.user_id)
        )
        if cur.rowcount != 1:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "The push device does not exist.")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/push/test")
async def push_test(request: Request, user: User) -> dict:
    """Queue one test push to each enabled device of the caller. One test each minute at most."""
    payload = push_core.make_payload(
        "Scout Guide test", "Push messages work on this device.", "/settings", "scout-test"
    )
    minute = datetime.now(UTC).strftime("%Y%m%d%H%M")
    async with get_pools(request).app.connection() as conn, conn.transaction():
        count = await push_core.queue_messages(
            conn, payload, f"push:test:u:{user.user_id}:{minute}", user_id=user.user_id
        )
    return {"queued": count}


# Drive with me -------------------------------------------------------------------------------------


@router.get("/drive/marks")
async def drive_marks(request: Request, days: Annotated[int, Query(ge=1, le=30)] = DRIVE_DAYS) -> dict:
    """Return the ids of the visible listings that are new or that changed price in the last N days.

    "New": first seen or listed in the period. "Price change": a core.listing_event row of kind price_change.
    """
    since = datetime.now(UTC) - timedelta(days=days)
    async with get_pools(request).app.connection() as conn:
        cur = await conn.execute(
            """
            SELECT l.id FROM core.listing l
             WHERE l.hidden_at IS NULL
               AND (l.first_seen_at >= %(since)s
                    OR l.list_date >= (%(since)s AT TIME ZONE 'America/Denver')::date)
             ORDER BY l.id LIMIT %(limit)s
            """,
            {"since": since, "limit": MAX_DRIVE_IDS},
        )
        new_ids = [r[0] for r in await cur.fetchall()]
        cur = await conn.execute(
            """
            SELECT DISTINCT e.listing_id FROM core.listing_event e
              JOIN core.listing l ON l.id = e.listing_id
             WHERE e.kind = 'price_change' AND e.at >= %(since)s AND l.hidden_at IS NULL
             ORDER BY e.listing_id LIMIT %(limit)s
            """,
            {"since": since, "limit": MAX_DRIVE_IDS},
        )
        changed_ids = [r[0] for r in await cur.fetchall()]
    return {"days": days, "new": new_ids, "price_change": changed_ids}
