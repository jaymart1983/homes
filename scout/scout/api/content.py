"""Mail HTML view, image consent and the second origin for attachments (work package M6).

Design: subsystem-mail.md sections 9.3, 9.4 and 11.

App origin routes (session, CSRF token and Origin check on each change):
  GET    /api/mail/messages/{email_id}/html?account=own|alerts&images=0|1
  POST   /api/mail/messages/{email_id}/images/always?account=own|alerts     {"allow": true|false}
  POST   /api/mail/messages/{email_id}/attachments/{part_id}/link?account=   {"inline": true|false}

Content origin route (no session, no cookie):
  GET    /content/{token}

Rules:
- The HTML is sanitized by scout.mail.sanitize. The web app sanitizes it again and shows it in a
  sandboxed frame.
- Remote images are blocked by default. The app signs image proxy URLs only when the person asks
  (images=1) or when the sender is in ops.mail_image_sender for this user and the message has a DMARC
  pass in its X-Scout-Edge header. The From address alone is not proof of the sender.
  A Junk message never gets a proxy URL and never gets a link address.
- The app never requests an image. The browser loads it from the image proxy on img.scoutguide.net.
- An attachment link holds an encrypted token that is valid for 5 minutes. The token names the user,
  the account scope and the blob. The browser never gives a blob ID.
- The content origin serves only /content/*. scout.web.security keeps the two origins apart and sets
  the sandbox policy. Only PDF and JPEG, PNG, GIF and WebP files can open in the browser. Each other
  type is a download with the type application/octet-stream.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import math
import os
import re
import time
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from typing import Annotated, Any, Literal
from urllib.parse import quote, urlsplit

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, status
from pydantic import BaseModel, ConfigDict
from starlette.responses import StreamingResponse

from scout.api import mail as mail_api
from scout.api.photos import proxy_config, url_signature
from scout.auth.crypto import DecryptError, SecretBox
from scout.auth.deps import check_change, get_pools, get_settings, require_user
from scout.auth.sessions import SessionInfo
from scout.egress.mail_jmap import MailJmapError, MailRequestRefused
from scout.mail import accounts as mail_accounts
from scout.mail.accounts import MailKeyUnreadable, MailNotSetUp
from scout.mail.jmap import is_id
from scout.mail.sanitize import image_target
from scout.mail.view import INLINE_TYPES, MAX_ATTACHMENT_BYTES, PART_ID_RE, AttachmentRef, MailView

log = logging.getLogger("scout.api.content")

ENV_CONTENT_ORIGIN = "SCOUT_CONTENT_ORIGIN"
DEFAULT_CONTENT_ORIGIN = "https://content.scoutguide.net"
TOKEN_CONTEXT = "scout-content-token/v1"  # noqa: S105 - a context label, not a secret.
TOKEN_TTL_S = 300
MAX_TOKEN_CHARS = 2000
MAIL_IMAGE_PURPOSE = "mail"
MAIL_IMAGE_PREFIX = "/m/"
# A signed mail image URL is valid until the next full hour plus one hour.
MAIL_IMAGE_TTL_S = 3600
MAX_IMAGE_SENDERS = 500
_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{40,2000}")

Scope = Literal["own", "alerts"]
AccountQuery = Annotated[Scope, Query(description="own or alerts")]
IdPath = Annotated[str, Path(pattern=mail_api.ID_PATTERN)]
PartPath = Annotated[str, Path(pattern=PART_ID_RE.pattern)]

mail_router = APIRouter(
    prefix="/api/mail", tags=["mail"], dependencies=[Depends(require_user), Depends(check_change)]
)
content_router = APIRouter(tags=["content"])


# The content origin ------------------------------------------------------------------------------


@dataclass(frozen=True)
class ContentConfig:
    """The second origin. origin is None when the setting is not valid. Then the app makes no link."""

    origin: str | None

    @property
    def host(self) -> str | None:
        return urlsplit(self.origin).hostname if self.origin else None


def load_content_config(public_origin: str, env: Mapping[str, str] | None = None) -> ContentConfig:
    """Read the content origin. It must be an https origin with a host that is not the app host."""
    env = os.environ if env is None else env
    origin = (env.get(ENV_CONTENT_ORIGIN) or DEFAULT_CONTENT_ORIGIN).strip().rstrip("/")
    try:
        parts = urlsplit(origin)
        port = parts.port
    except ValueError:
        parts, port = None, None
    app_host = urlsplit(public_origin).hostname
    if (
        parts is None
        or parts.scheme != "https"
        or not parts.hostname
        or parts.path
        or parts.query
        or parts.fragment
        or parts.username is not None
        or port is not None
        or parts.hostname == app_host
    ):
        log.error(
            "%s must be an https origin with no port and no path, on a host that is not the app host. "
            "Attachment links are off.",
            ENV_CONTENT_ORIGIN,
        )
        return ContentConfig(origin=None)
    return ContentConfig(origin=f"https://{parts.hostname.lower()}")


def content_config(request: Request) -> ContentConfig:
    config = getattr(request.app.state, "content", None)
    if config is None:
        config = load_content_config(get_settings(request).public_origin)
        request.app.state.content = config
    return config


# Tokens ------------------------------------------------------------------------------------------


def make_token(box: SecretBox, user_id: int, scope: str, ref: AttachmentRef, inline: bool, now: float) -> str:
    """Return an encrypted download token for one attachment."""
    claims = {
        "u": user_id,
        "a": scope,
        "b": ref.blob_id,
        "n": ref.name,
        "t": ref.media_type,
        "i": bool(inline),
        "x": int(now) + TOKEN_TTL_S,
    }
    data = json.dumps(claims, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return base64.urlsafe_b64encode(box.encrypt(data, TOKEN_CONTEXT)).rstrip(b"=").decode("ascii")


def read_token(box: SecretBox, token: str, now: float) -> dict[str, Any] | None:
    """Return the claims of a valid token. Return None for a bad, changed or expired token."""
    if not isinstance(token, str) or not _TOKEN_RE.fullmatch(token):
        return None
    try:
        blob = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
        claims = json.loads(box.decrypt(blob, TOKEN_CONTEXT))
    except (binascii.Error, ValueError, DecryptError):
        return None
    if not isinstance(claims, dict):
        return None
    ok = (
        isinstance(claims.get("u"), int)
        and claims.get("a") in ("own", "alerts")
        and is_id(claims.get("b"))
        and isinstance(claims.get("n"), str)
        and isinstance(claims.get("t"), str)
        and isinstance(claims.get("i"), bool)
        and isinstance(claims.get("x"), int)
    )
    if not ok or claims["x"] <= now or claims["x"] > now + TOKEN_TTL_S + 5:
        return None
    return claims


def content_disposition(name: str, inline: bool) -> str:
    """Return the Content-Disposition value (RFC 6266). The value holds no CR, no LF and no raw quote."""
    name = re.sub(r"[\x00-\x1f\x7f]", "", name).replace("/", "_").replace("\\", "_").strip() or "attachment"
    name = name[:200]
    fallback = re.sub(r"[^A-Za-z0-9 ._()\[\]-]", "_", name).strip() or "attachment"
    kind = "inline" if inline else "attachment"
    return f"{kind}; filename=\"{fallback}\"; filename*=UTF-8''{quote(name, safe='')}"


# Mail image proxy URLs ---------------------------------------------------------------------------


def mail_image_expiry(now: float) -> int:
    return int(math.ceil(now / 3600) * 3600) + MAIL_IMAGE_TTL_S


def mail_image_url(key: bytes, target: str, expiry: int, origin: str) -> str | None:
    """Return the signed proxy URL of one remote image, or None when the proxy must not fetch it.

    The path is /m/<base64url of the image address>. The signature has the purpose "mail"
    (scout/contracts/img-proxy-signing.json).
    """
    if image_target(target) != target:
        return None
    path = MAIL_IMAGE_PREFIX + base64.urlsafe_b64encode(target.encode("utf-8")).rstrip(b"=").decode("ascii")
    return f"{origin}{path}?e={expiry}&s={url_signature(key, MAIL_IMAGE_PURPOSE, '-', path, expiry)}"


# App origin routes -------------------------------------------------------------------------------


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AlwaysBody(_Body):
    allow: bool


class LinkBody(_Body):
    inline: bool = False


def _view(request: Request) -> MailView:
    return MailView(mail_api.get_mail_service(request))


async def _sender_allowed(request: Request, user_id: int, sender: str | None, dmarc_pass: bool) -> bool:
    """Return True when the user approved the sender and the message passed DMARC at the edge.

    A sender can forge the From address. Without a DMARC pass, the images stay blocked until the person
    asks for them.
    """
    if not sender or dmarc_pass is not True:
        return False
    async with get_pools(request).app.connection() as conn:
        cur = await conn.execute(
            "SELECT 1 FROM ops.mail_image_sender WHERE user_id = %s AND sender = %s", (user_id, sender)
        )
        return await cur.fetchone() is not None


@mail_router.get("/messages/{email_id}/html")
async def message_html(
    request: Request,
    session: Annotated[SessionInfo, Depends(require_user)],
    email_id: IdPath,
    account: AccountQuery = "own",
    images: Annotated[int, Query(ge=0, le=1)] = 0,
) -> dict:
    """Return the safe HTML of one message. Remote images are blocked unless the person allowed them."""
    proxy = proxy_config(request)
    view = _view(request)
    expiry = mail_image_expiry(time.time())

    def signer(target: str) -> str | None:
        return mail_image_url(proxy.key, target, expiry, proxy.origin) if proxy.key else None

    always = False
    show = bool(images)
    if not show:
        # The sender address comes from the mail server. One more read decides the image rule.
        try:
            sender = await mail_api._run(
                request, session, account, lambda s, a: _sender_of(view, a, account, email_id)
            )
        except HTTPException as exc:
            if exc.status_code != status.HTTP_400_BAD_REQUEST:
                raise
            sender = {"sender": None, "dmarc_pass": False}
        always = await _sender_allowed(request, session.user_id, sender["sender"], sender["dmarc_pass"])
        show = always
    out = await mail_api._run(
        request,
        session,
        account,
        lambda s, a: view.message_html(a, account, email_id, signer=signer if show else None),
    )
    if images and not always:
        always = await _sender_allowed(request, session.user_id, out["sender"], out["dmarc_pass"])
    shown = show and proxy.ready and not out["junk"]
    return {
        "id": out["id"],
        "html": out["html"],
        "css": out["css"],
        "truncated": out["truncated"],
        "images": {
            "shown": shown,
            "blocked": out["blocked_images"],
            "proxied": out["proxied_images"],
            "always": always,
            "can_show": proxy.ready and not out["junk"],
            "proxy_origin": proxy.origin if shown else None,
        },
    }


async def _sender_of(view: MailView, access: Any, account: str, email_id: str) -> dict[str, Any]:
    sender, passed = await view.sender_info(access, account, email_id)
    return {"sender": sender, "dmarc_pass": passed}


@mail_router.post("/messages/{email_id}/images/always")
async def images_always(
    request: Request,
    session: Annotated[SessionInfo, Depends(require_user)],
    email_id: IdPath,
    body: AlwaysBody,
    account: AccountQuery = "own",
) -> dict:
    """Always show, or stop to show, remote images for the sender of this message."""
    view = _view(request)
    found = await mail_api._run(
        request, session, account, lambda s, a: _sender_of(view, a, account, email_id)
    )
    sender = found["sender"]
    async with get_pools(request).app.connection() as conn:
        if body.allow:
            cur = await conn.execute(
                "SELECT count(*) FROM ops.mail_image_sender WHERE user_id = %s", (session.user_id,)
            )
            if (await cur.fetchone())[0] >= MAX_IMAGE_SENDERS:
                raise HTTPException(status.HTTP_409_CONFLICT, "The sender list is full.")
            await conn.execute(
                "INSERT INTO ops.mail_image_sender (user_id, sender) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                (session.user_id, sender),
            )
        else:
            await conn.execute(
                "DELETE FROM ops.mail_image_sender WHERE user_id = %s AND sender = %s",
                (session.user_id, sender),
            )
    return {"sender": sender, "always": body.allow}


@mail_router.post("/messages/{email_id}/attachments/{part_id}/link")
async def attachment_link(
    request: Request,
    session: Annotated[SessionInfo, Depends(require_user)],
    email_id: IdPath,
    part_id: PartPath,
    body: LinkBody,
    account: AccountQuery = "own",
) -> dict:
    """Return a short-lived URL on the content origin for one attachment."""
    config = content_config(request)
    if config.origin is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "The content origin is not set up.")
    view = _view(request)
    holder: dict[str, AttachmentRef] = {}

    async def find(_service: Any, access: Any) -> dict[str, Any]:
        holder["ref"] = await view.attachment(access, account, email_id, part_id)
        return {}

    await mail_api._run(request, session, account, find)
    ref = holder["ref"]
    inline = body.inline and ref.media_type in INLINE_TYPES
    box = SecretBox(get_settings(request).secret_store_key)
    token = make_token(box, session.user_id, account, ref, inline, time.time())
    return {"url": f"{config.origin}/content/{token}", "inline": inline, "expires_in": TOKEN_TTL_S}


# Content origin route ----------------------------------------------------------------------------


@content_router.get("/content/{token}")
async def content(
    request: Request, token: Annotated[str, Path(max_length=MAX_TOKEN_CHARS)]
) -> StreamingResponse:
    """Send the bytes of one attachment. The token is the only credential. The route reads no cookie."""
    config = content_config(request)
    not_found = HTTPException(status.HTTP_404_NOT_FOUND, "Not found.")
    if config.origin is None:
        raise not_found
    box = SecretBox(get_settings(request).secret_store_key)
    claims = read_token(box, token, time.time())
    if claims is None:
        raise not_found
    async with get_pools(request).app.connection() as conn:
        cur = await conn.execute(
            "SELECT 1 FROM auth.app_user WHERE id = %s AND disabled_at IS NULL", (claims["u"],)
        )
        if await cur.fetchone() is None:
            raise not_found
        try:
            access = await mail_accounts.load_access(conn, box, claims["u"])
        except (MailNotSetUp, MailKeyUnreadable):
            raise not_found from None
    account = access.own if claims["a"] == "own" else access.alerts
    if account is None:
        raise not_found
    service = mail_api.get_mail_service(request)
    stream = service.client.download(account, claims["b"], MAX_ATTACHMENT_BYTES)
    try:
        first = await anext(stream)
    except StopAsyncIteration:
        first = b""
    except MailRequestRefused:
        raise not_found from None
    except MailJmapError as exc:
        log.warning("An attachment read failed: %s", exc)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "The mail server did not send the file.") from None

    async def body() -> AsyncIterator[bytes]:
        try:
            if first:
                yield first
            async for chunk in stream:
                yield chunk
        finally:
            await stream.aclose()

    inline = claims["i"] and claims["t"] in INLINE_TYPES
    headers = {
        "Content-Disposition": content_disposition(claims["n"], inline),
        "Cache-Control": "private, no-store",
    }
    media_type = claims["t"] if inline else "application/octet-stream"
    return StreamingResponse(body(), media_type=media_type, headers=headers)
