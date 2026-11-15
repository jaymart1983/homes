"""Photo proxy URLs and the photo filter (subsystem-listings.md 7.1, PLAN.md section 5 rule 3, row L10).

Rules:
- The API never returns a source photo URL. It returns a signed proxy URL on img.scoutguide.net:
  https://img.scoutguide.net/r/<size><path>?e=<expiry>&s=<signature>
- <path> is the source path on ssl.cdn-redfin.com. It starts with /photo/. Other hosts get no URL.
- The signature is an HMAC-SHA256 of the purpose, the size, the path and the expiry, cut to 16 bytes.
  The contract with the Worker is in scout/contracts/img-proxy-signing.json.
- The server signs photo URLs only for a listing that passes the setting listings.detail_filter.
  The filter is the price band (always), plus an optional minimum of square feet, beds and baths.
- The app sends no request to the Worker and no request to the image host. It only signs URLs.
- The photo Worker sends its block alert to POST /api/photo-proxy/alert. The route checks a signature
  with the same key and writes one ops.notification row for each pause.

The key comes from SCOUT_IMG_PROXY_KEY or from the file in SCOUT_IMG_PROXY_KEY_FILE. The key is optional.
With no key, the app signs no photo URL and the listing shows no photo.

Command line (run in the app container, the key comes from the environment):
  python -m scout.api.photos sign-url --size m --source-url https://ssl.cdn-redfin.com/photo/...
  python -m scout.api.photos admin-url status|reset|test-alert
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import hmac
import json
import logging
import math
import os
import re
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request, status
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from scout.api.config import ConfigError, _read
from scout.api.output_filter import scrub
from scout.auth.deps import check_change, get_pools, require_user
from scout.egress.deny import is_denied_host

log = logging.getLogger("scout.photos")

DEFAULT_PROXY_ORIGIN = "https://img.scoutguide.net"
SOURCE_HOST = "ssl.cdn-redfin.com"
SIZES = ("m", "l")
SIGN_PREFIX = "scout-img-proxy/v1"
ALERT_PREFIX = "scout-img-alert/v1"
SIGNATURE_BYTES = 16
MIN_KEY_BYTES = 32
MAX_PATH_LENGTH = 300
# A proxy URL is valid for 7 days. The expiry goes up to the next UTC midnight, so that the URLs of one
# listing stay the same for one day. The phone can then use its HTTP cache.
# The Worker refuses an expiry more than 9 days ahead.
URL_TTL = timedelta(days=7)
MAX_PHOTOS = 200

# Price band of the owner (OWNER-DECISIONS.md, Listings). The normalize step writes core.listing.in_band.
PRICE_BAND_USD = (225_000, 1_200_000)
SETTING_KEY = "listings.detail_filter"
FILTER_MESSAGE = "Photos outside your filter"

TIMESTAMP_HEADER = "X-Scout-Timestamp"
SIGNATURE_HEADER = "X-Scout-Signature"
ALERT_MAX_BYTES = 4096
ALERT_MAX_SKEW_SECONDS = 300
ALERT_KINDS = {"photo_proxy.paused", "photo_proxy.test"}
_TRIP_ID_RE = re.compile(r"^(trip|test)-[0-9]{1,16}$")

# Each segment holds only unreserved URL characters. No percent sign, no space and no backslash.
_PATH_RE = re.compile(r"^/photo(?:/[A-Za-z0-9._~-]+)+$")


# Keys and signatures ------------------------------------------------------------------------------


def decode_key(text: str | None) -> bytes | None:
    """Decode a key in base64 or base64url form. Return None when the key is missing, bad or too short."""
    if not text:
        return None
    clean = text.strip().replace("-", "+").replace("_", "/")
    if not re.fullmatch(r"[A-Za-z0-9+/]+={0,2}", clean):
        return None
    try:
        raw = base64.b64decode(clean + "=" * (-len(clean) % 4), validate=True)
    except (binascii.Error, ValueError):
        return None
    return raw if len(raw) >= MIN_KEY_BYTES else None


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def url_signature(key: bytes, purpose: str, size: str, path: str, expiry: int) -> str:
    """Return the URL signature for one purpose, size, path and expiry (contract file)."""
    message = f"{SIGN_PREFIX}\n{purpose}\n{size}\n{path}\n{expiry}".encode()
    return _b64url(hmac.new(key, message, hashlib.sha256).digest()[:SIGNATURE_BYTES])


def alert_signature(key: bytes, timestamp: str, body: bytes) -> str:
    """Return the signature of one alert body (contract file)."""
    message = f"{ALERT_PREFIX}\n{timestamp}\n".encode() + body
    return _b64url(hmac.new(key, message, hashlib.sha256).digest())


@dataclass(frozen=True)
class ProxyConfig:
    """Photo proxy settings. key is None when the environment gives no valid key. Repr hides the key."""

    key: bytes | None = field(repr=False)
    origin: str = DEFAULT_PROXY_ORIGIN

    @property
    def ready(self) -> bool:
        return self.key is not None


def load_proxy_config(env: Mapping[str, str] | None = None) -> ProxyConfig:
    """Read the proxy key and origin. Log the problem and return a config with no key when a value is bad."""
    env = os.environ if env is None else env
    try:
        key_text = _read(env, "SCOUT_IMG_PROXY_KEY")
        origin = (_read(env, "SCOUT_IMG_PROXY_ORIGIN") or DEFAULT_PROXY_ORIGIN).rstrip("/")
    except ConfigError as exc:
        log.error("The photo proxy is off. %s", exc)
        return ProxyConfig(key=None)
    if key_text is None:
        log.warning("SCOUT_IMG_PROXY_KEY is not set. The app signs no photo URL.")
        return ProxyConfig(key=None, origin=origin)
    key = decode_key(key_text)
    if key is None:
        log.error("SCOUT_IMG_PROXY_KEY is not valid base64 or is shorter than %d bytes.", MIN_KEY_BYTES)
        return ProxyConfig(key=None, origin=origin)
    parts = urlsplit(origin)
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.path
        or parts.query
        or parts.username
        or is_denied_host(parts.hostname)
    ):
        log.error("SCOUT_IMG_PROXY_ORIGIN must be an https origin with no path, and not a portal host.")
        return ProxyConfig(key=None, origin=DEFAULT_PROXY_ORIGIN)
    return ProxyConfig(key=key, origin=origin)


def proxy_config(request: Request) -> ProxyConfig:
    """Return the proxy settings of the app. The first call reads them from the environment."""
    config = getattr(request.app.state, "img_proxy", None)
    if config is None:
        config = load_proxy_config()
        request.app.state.img_proxy = config
    return config


# Paths and URLs -----------------------------------------------------------------------------------


def is_photo_path(path: str | None) -> bool:
    """Return True when the path is a safe source photo path. The contract file lists test paths."""
    if not isinstance(path, str) or len(path) > MAX_PATH_LENGTH or not _PATH_RE.fullmatch(path):
        return False
    return all(segment not in (".", "..") for segment in path.split("/")[2:])


def source_path(url: str | None) -> str | None:
    """Return the photo path of a source URL on ssl.cdn-redfin.com. Return None for each other URL."""
    if not isinstance(url, str) or not url:
        return None
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if (
        parts.scheme != "https"
        or parts.hostname != SOURCE_HOST
        or parts.netloc != SOURCE_HOST
        or port is not None
        or parts.query
        or parts.fragment
    ):
        return None
    return parts.path if is_photo_path(parts.path) else None


def expiry_for(now: datetime) -> int:
    """Return the expiry for URLs signed at the time now: now + 7 days, up to the next UTC midnight."""
    target = (now + URL_TTL).timestamp()
    return int(math.ceil(target / 86400) * 86400)


def proxy_url(
    key: bytes,
    size: str,
    source_url: str | None,
    expiry: int,
    origin: str = DEFAULT_PROXY_ORIGIN,
    purpose: str = "view",
) -> str | None:
    """Return the signed proxy URL for one source URL. Return None when the size or the URL is not valid."""
    if size not in SIZES:
        return None
    path = source_path(source_url)
    if path is None:
        return None
    signature = url_signature(key, purpose, size, path, expiry)
    return f"{origin}/r/{size}{path}?e={expiry}&s={signature}"


def admin_url(key: bytes, action: str, now: float, origin: str = DEFAULT_PROXY_ORIGIN) -> str:
    """Return a signed admin URL of the Worker. It is valid for 10 minutes."""
    if action not in ("status", "reset", "test-alert"):
        raise ValueError("The action must be status, reset or test-alert.")
    expiry = int(now) + 600
    signature = url_signature(key, "admin", "-", f"/admin/{action}", expiry)
    return f"{origin}/admin/{action}?e={expiry}&s={signature}"


# Detail filter ------------------------------------------------------------------------------------


class DetailFilter(BaseModel):
    """Value of the setting listings.detail_filter. The price band always applies and is not a field."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    min_sqft: Annotated[int, Field(ge=0, le=50_000, strict=True)] | None = None
    min_beds: Annotated[int, Field(ge=0, le=20, strict=True)] | None = None
    min_baths: Annotated[float, Field(ge=0, le=20)] | None = None


@dataclass(frozen=True)
class ListingFacts:
    """The listing values that the filter reads."""

    in_band: bool
    sqft: int | None
    beds: int | None
    baths: float | Decimal | None


def check_filter(facts: ListingFacts, flt: DetailFilter) -> str | None:
    """Return None when the listing passes the filter. Else return the reason.

    A listing with no value for a set minimum fails, because it cannot show that it passes.
    """
    if not facts.in_band:
        return "outside_price_band"
    if flt.min_sqft is not None and (facts.sqft is None or facts.sqft < flt.min_sqft):
        return "below_min_sqft"
    if flt.min_beds is not None and (facts.beds is None or facts.beds < flt.min_beds):
        return "below_min_beds"
    if flt.min_baths is not None and (facts.baths is None or float(facts.baths) < flt.min_baths):
        return "below_min_baths"
    return None


async def load_detail_filter(conn: Any) -> DetailFilter | None:
    """Read the filter setting. Return the default when no row exists. Return None when the value is bad."""
    cur = await conn.execute("SELECT value FROM ops.setting WHERE key = %s", (SETTING_KEY,))
    row = await cur.fetchone()
    if row is None:
        return DetailFilter()
    try:
        return DetailFilter.model_validate(row[0])
    except ValidationError:
        log.error(
            "The setting %s is not valid. The app signs no photo URL until the owner corrects it.",
            SETTING_KEY,
        )
        return None


async def listing_photos(conn: Any, listing_id: int, config: ProxyConfig, now: datetime) -> dict | None:
    """Return the photo answer of one visible listing. Return None when the listing does not exist."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            "SELECT in_band, sqft, beds, baths FROM core.listing WHERE id = %s AND hidden_at IS NULL",
            (listing_id,),
        )
        row = await cur.fetchone()
    if row is None:
        return None
    flt = await load_detail_filter(conn)
    reason = "filter_not_valid" if flt is None else check_filter(ListingFacts(**row), flt)
    answer: dict[str, Any] = {
        "listing_id": listing_id,
        "filter": {
            "passes": reason is None,
            "reason": reason,
            "message": FILTER_MESSAGE if reason else None,
        },
        "proxy_ready": config.ready,
        "expires_at": None,
        "photos": [],
        "skipped": 0,
    }
    # No URL for a listing outside the filter, and no URL with no key.
    if reason is not None or config.key is None:
        return answer
    expiry = expiry_for(now)
    async with conn.cursor() as cur:
        await cur.execute(
            """
            SELECT seq, url_medium, url_large FROM core.listing_photo
             WHERE listing_id = %s AND gone_at IS NULL
             ORDER BY seq LIMIT %s
            """,
            (listing_id, MAX_PHOTOS),
        )
        rows = await cur.fetchall()
    for seq, medium, large in rows:
        medium_url = proxy_url(config.key, "m", medium, expiry, config.origin)
        if medium_url is None:
            answer["skipped"] += 1
            continue
        large_url = proxy_url(config.key, "l", large, expiry, config.origin) if large else None
        answer["photos"].append({"seq": seq, "medium": medium_url, "large": large_url})
    if answer["skipped"]:
        log.warning("Listing %d has %d photo URLs outside the source rule.", listing_id, answer["skipped"])
    answer["expires_at"] = datetime.fromtimestamp(expiry, UTC).isoformat()
    return answer


# Routes -------------------------------------------------------------------------------------------

router = APIRouter(
    prefix="/api", tags=["photos"], dependencies=[Depends(require_user), Depends(check_change)]
)


@router.get("/listings/{listing_id}/photos")
async def get_listing_photos(listing_id: int, request: Request) -> dict:
    """Return the signed photo URLs of one listing, or the reason that the listing gets no photo."""
    config = proxy_config(request)
    async with get_pools(request).app.connection() as conn:
        answer = await listing_photos(conn, listing_id, config, datetime.now(UTC))
    if answer is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "The listing does not exist.")
    return scrub(answer)


# The Worker has no session. The route checks the alert signature in place of a session.
alert_router = APIRouter(prefix="/api/photo-proxy", tags=["photos"])

_NO_SIGNATURE = "The alert signature is missing or not valid."


def _alert_text(alert: dict) -> tuple[str, str, str]:
    """Return the severity, the title and the body of the notification."""
    if alert["kind"] == "photo_proxy.test":
        return "info", "Photo proxy test alert", "The photo Worker can send alerts to the app."

    def number(name: str) -> int:
        value = alert.get(name)
        return value if isinstance(value, int) and not isinstance(value, bool) else 0

    rule = alert.get("rule") if alert.get("rule") in ("known_403", "bulk_403") else "unknown"
    until = str(alert.get("paused_until", ""))[:40]
    body = (
        f"The photo Worker stopped origin fetches for 1 hour. Rule: {rule}. "
        f"Block responses (403 or 429): {number('block_responses')} of {number('origin_responses')} "
        f"in 10 minutes, in {number('groups')} listings. Known URLs among them: {number('known_blocks')}. "
        f"Paused until: {until}. Pauses in sequence: {number('consecutive_trips')}. "
        "Cached photos still show. New photos do not load until the pause ends. "
        "Follow the block steps in scout/ops/runbooks/img-proxy.md."
    )
    return "alert", "Photo proxy paused origin fetches for 1 hour", body


@alert_router.post("/alert")
async def proxy_alert(request: Request) -> dict:
    """Store one signed alert of the photo Worker as an admin notification. A repeat writes no new row."""
    config = proxy_config(request)
    stamp = request.headers.get(TIMESTAMP_HEADER, "")
    sent = request.headers.get(SIGNATURE_HEADER, "")
    if config.key is None or not stamp.isdigit() or len(stamp) > 12 or not sent:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, _NO_SIGNATURE)
    length = request.headers.get("content-length", "0")
    if not length.isdigit() or int(length) > ALERT_MAX_BYTES:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "The alert body is too large.")
    body = await request.body()
    if len(body) > ALERT_MAX_BYTES:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "The alert body is too large.")
    if not hmac.compare_digest(alert_signature(config.key, stamp, body), sent):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, _NO_SIGNATURE)
    if abs(time.time() - int(stamp)) > ALERT_MAX_SKEW_SECONDS:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "The alert timestamp is too old or in the future.")
    try:
        alert = json.loads(body)
    except ValueError:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "The alert body is not JSON.") from None
    if (
        not isinstance(alert, dict)
        or alert.get("kind") not in ALERT_KINDS
        or not isinstance(alert.get("trip_id"), str)
        or not _TRIP_ID_RE.fullmatch(alert["trip_id"])
    ):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "The alert kind or trip_id is not valid.")
    severity, title, text = _alert_text(alert)
    refs = {"trip_id": alert["trip_id"], "source": "scout-img-proxy"}
    async with get_pools(request).app.connection() as conn:
        cur = await conn.execute(
            """
            INSERT INTO ops.notification (user_id, kind, severity, title, body, link, refs)
            SELECT NULL, %(kind)s, %(severity)s, %(title)s, %(body)s, '/jobs', %(refs)s
             WHERE NOT EXISTS (SELECT 1 FROM ops.notification
                                WHERE kind = %(kind)s AND refs->>'trip_id' = %(trip)s)
            """,
            {
                "kind": alert["kind"],
                "severity": severity,
                "title": title,
                "body": text,
                "refs": Jsonb(refs),
                "trip": alert["trip_id"],
            },
        )
        stored = cur.rowcount == 1
    if stored:
        log.warning("The photo Worker sent the alert %s (%s).", alert["kind"], alert["trip_id"])
    return {"status": "stored" if stored else "duplicate"}


# Command line -------------------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    """Print a signed proxy URL or a signed admin URL. The owner uses it in the runbook checks."""
    parser = argparse.ArgumentParser(prog="python -m scout.api.photos", description="Sign photo Worker URLs.")
    sub = parser.add_subparsers(dest="command", required=True)
    sign = sub.add_parser("sign-url", help="Print a signed proxy URL for one source photo URL.")
    sign.add_argument("--size", choices=SIZES, default="m")
    sign.add_argument("--source-url", required=True)
    admin = sub.add_parser("admin-url", help="Print a signed admin URL. It is valid for 10 minutes.")
    admin.add_argument("action", choices=("status", "reset", "test-alert"))
    args = parser.parse_args(argv)

    config = load_proxy_config()
    if config.key is None:
        print("Set SCOUT_IMG_PROXY_KEY or SCOUT_IMG_PROXY_KEY_FILE first.", file=sys.stderr)
        return 2
    if args.command == "sign-url":
        url = proxy_url(config.key, args.size, args.source_url, expiry_for(datetime.now(UTC)), config.origin)
        if url is None:
            print("The source URL is not an https://ssl.cdn-redfin.com/photo/ URL.", file=sys.stderr)
            return 2
        print(url)
        return 0
    print(admin_url(config.key, args.action, time.time(), config.origin))
    return 0


if __name__ == "__main__":
    sys.exit(main())
