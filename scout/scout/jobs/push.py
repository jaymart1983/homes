"""The push sender of the worker: Web Push (MOB-01), APNs and FCM (M8b).

Sources: PLAN.md section 10 item 1, design subsystem-mail.md section 9.6.

The worker runs push_tick() in its maintenance loop, one time each minute. One tick does two steps:

1. queue_matches(): for each saved search with notify "push", find the new listings that match
   (scout.core.saved_search.new_matches). Each listing counts one time for one search (ops.push_match).
   The step writes one ops.outbox row for each enabled push target of the household.
   One batch of matches thus gives one push to each phone.
2. send_pending(): send the due push rows of ops.outbox. Each request goes through the egress client
   (class push). The egress client checks the deny list, the allowlist, the path prefixes and the
   per-host gap, and it writes the jobs.request_log row.

Targets and providers (ops.push_subscription.platform):
- "web": a browser or an installed web app. Provider row web-push. Sender WebSender in this module.
- "ios": the iPhone app. Provider row apns. Sender ApnsSender in scout.jobs.push_native.
- "android": the Android app. Provider row fcm. Sender FcmSender in scout.jobs.push_native.
Each provider has its own switch, pause and key. A provider that cannot send does not stop the others.
The rows of a target type with no key wait. A row older than 24 hours ends "dead".

Rules:
- The step 2 sends nothing for a provider when the global pause is on or the provider is off. It then
  writes no ledger row (check E-10).
- The worker needs the VAPID private key (SCOUT_VAPID_PRIVATE_KEY or SCOUT_VAPID_PRIVATE_KEY_FILE).
  Without the key, the worker sends no Web Push and logs one warning.
- worker.env also holds the public key (SCOUT_VAPID_PUBLIC_KEY), the same value as in app.env. When it does
  not belong to the private key, the worker sends no Web Push and logs an error.
- The payload holds a title, a short text and an app path. It never holds a photo URL or a portal URL (E-8).
- HTTP 404 or 410 from the push service removes the target (disabled_at).
- Web Push: HTTP 401 or 403 is a fault of one target. An example is a subscription made with an old VAPID
  key. The row ends "dead". The second 401 or 403 in sequence disables the target. The provider gets no pause.
- HTTP 429 is a block of the provider (scout.ingest.provider_state.record_block).

Encryption: RFC 8291 (aes128gcm, one record). Sender identity: RFC 8292 (VAPID, JWT with ES256).
The module uses the primitives of the package cryptography only. Tests decrypt each body with the
reference library http_ece and check each JWT with the public key.

Command line (run in the worker container or on the Mac):
    python -m scout.jobs.push keys    Print a new VAPID key pair. The output holds a secret.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import struct
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from scout.core import links
from scout.core import saved_search as ss
from scout.egress.allowlist import EgressDenied
from scout.egress.deny import portal_hosts_in_text
from scout.egress.http import EgressNetworkError
from scout.ingest.gate import EgressClient
from scout.ingest.provider_state import (
    ProviderDisabled,
    SendRefused,
    check_can_send,
    record_block,
    record_success,
)

log = logging.getLogger("scout.push")

PROVIDER_KEY = "web-push"
DEFAULT_SUBJECT = links.DEFAULT_ORIGIN
# A listing is new for a saved search when it is new since the search was made, and at most this old.
LOOKBACK = timedelta(days=2)
# Rows that one tick sends at most. The worker sends the rest at the next tick.
MAX_SEND_PER_TICK = 20
# A claimed row waits this long before an other tick can take it again (a crash during the send).
CLAIM_LEASE = timedelta(minutes=10)
# A push older than this is not sent. Its news is old. The row ends "dead".
MAX_AGE = timedelta(hours=24)
# A push for a target type that the worker cannot send (no key, or the provider row is off) ends "dead"
# after this time. Thus a key that arrives later does not send a group of old notifications.
NO_SENDER_MAX_AGE = timedelta(hours=1)
MAX_ATTEMPTS = 6
# Each target type of ops.push_subscription.platform.
ALL_PLATFORMS = ("web", "ios", "android")
BACKOFF_BASE = timedelta(minutes=1)
BACKOFF_MAX = timedelta(hours=6)
# A target with this count of failed pushes in sequence is disabled.
TARGET_FAILURES_TO_DISABLE = 5
# A target with this count of failed pushes in sequence is disabled when the last failure is HTTP 401 or 403.
TARGET_AUTH_FAILURES_TO_DISABLE = 2
# Statuses that the push service gives for a VAPID key that does not agree with the subscription.
TARGET_AUTH_STATUSES = (401, 403)
# Statuses that are a block of the provider.
BLOCK_STATUSES = (429,)
# Push service values (RFC 8030).
TTL_S = 12 * 3600
JWT_LIFETIME_S = 12 * 3600
RECORD_SIZE = 4096
MAX_PAYLOAD_BYTES = 3000
REQUEST_TIMEOUT_S = 15.0
MAX_TITLE = 120
MAX_BODY = 300
GENERIC_BODY = "Open Scout to see the new listing."


class PushConfigError(ValueError):
    """The VAPID key or a subscription key is not valid. The message holds no key value."""


# ---------------------------------------------------------------- base64url and keys


def b64u(data: bytes) -> str:
    """Return base64url text with no padding."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64u_decode(text: str) -> bytes:
    """Decode base64url or base64 text, with or without padding."""
    clean = text.strip().replace("+", "-").replace("/", "_")
    return base64.urlsafe_b64decode(clean + "=" * (-len(clean) % 4))


def public_raw(key: ec.EllipticCurvePublicKey) -> bytes:
    """Return the public key as 65 bytes (uncompressed point)."""
    return key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def load_public_key(text: str) -> ec.EllipticCurvePublicKey:
    """Load a P-256 public key from base64url text of 65 bytes. Raise PushConfigError when it is not valid."""
    try:
        raw = b64u_decode(text)
    except ValueError:
        raise PushConfigError("The public key is not valid base64url.") from None
    if len(raw) != 65 or raw[0] != 4:
        raise PushConfigError("The public key must be an uncompressed P-256 point of 65 bytes.")
    try:
        return ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw)
    except ValueError:
        raise PushConfigError("The public key is not a point on the P-256 curve.") from None


def load_private_key(text: str) -> ec.EllipticCurvePrivateKey:
    """Load the VAPID private key: base64url of the 32-byte private value, or a PEM text."""
    value = text.strip()
    if value.startswith("-----BEGIN"):
        try:
            key = serialization.load_pem_private_key(value.encode("ascii"), password=None)
        except (ValueError, TypeError):
            raise PushConfigError("The VAPID private key is not a valid PEM key.") from None
        if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
            raise PushConfigError("The VAPID private key must be a P-256 key.")
        return key
    try:
        raw = b64u_decode(value)
    except ValueError:
        raise PushConfigError("The VAPID private key is not valid base64url.") from None
    if len(raw) != 32:
        raise PushConfigError("The VAPID private key must hold 32 bytes.")
    try:
        return ec.derive_private_key(int.from_bytes(raw, "big"), ec.SECP256R1())
    except ValueError:
        raise PushConfigError("The VAPID private key is not a valid P-256 value.") from None


def generate_vapid_keys() -> tuple[str, str]:
    """Return a new key pair as base64url text: (private value of 32 bytes, public point of 65 bytes)."""
    key = ec.generate_private_key(ec.SECP256R1())
    private = key.private_numbers().private_value.to_bytes(32, "big")
    return b64u(private), b64u(public_raw(key.public_key()))


@dataclass(frozen=True)
class Vapid:
    """The VAPID identity of the worker. Repr hides the private key."""

    private_key: ec.EllipticCurvePrivateKey = field(repr=False)
    subject: str = DEFAULT_SUBJECT

    @property
    def public_key_b64(self) -> str:
        return b64u(public_raw(self.private_key.public_key()))

    def jwt(self, audience: str, *, now: float | None = None) -> str:
        """Return a signed JWT (ES256) for the origin of the push service."""
        issued = int(time.time() if now is None else now)
        header = b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
        claims = {"aud": audience, "exp": issued + JWT_LIFETIME_S, "sub": self.subject}
        body = b64u(json.dumps(claims, separators=(",", ":")).encode())
        signing_input = f"{header}.{body}".encode("ascii")
        der = self.private_key.sign(signing_input, ec.ECDSA(hashes.SHA256()))
        r, s = decode_dss_signature(der)
        return f"{header}.{body}.{b64u(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"

    def authorization(self, endpoint: str, *, now: float | None = None) -> str:
        """Return the value of the Authorization header for the endpoint (RFC 8292 section 3)."""
        parts = urlsplit(endpoint)
        return f"vapid t={self.jwt(f'{parts.scheme}://{parts.netloc}', now=now)}, k={self.public_key_b64}"


def _read(env: Mapping[str, str], name: str) -> str | None:
    value = env.get(name)
    if value:
        return value.strip()
    path = env.get(f"{name}_FILE")
    if path:
        try:
            text = Path(path).read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise PushConfigError(f"Cannot read the file in {name}_FILE: {exc.strerror}.") from None
        return text or None
    return None


def load_vapid(env: Mapping[str, str] | None = None) -> Vapid | None:
    """Return the VAPID identity from the environment, or None when no key is set.

    Raise PushConfigError when the key or the subject is not valid.
    """
    env = os.environ if env is None else env
    text = _read(env, "SCOUT_VAPID_PRIVATE_KEY")
    if not text:
        return None
    subject = _read(env, "SCOUT_VAPID_SUBJECT") or DEFAULT_SUBJECT
    if not (subject.startswith("mailto:") or subject.startswith("https://")):
        raise PushConfigError("SCOUT_VAPID_SUBJECT must start with mailto: or https://.")
    return Vapid(private_key=load_private_key(text), subject=subject)


def check_public_key(vapid: Vapid, env: Mapping[str, str]) -> None:
    """Check SCOUT_VAPID_PUBLIC_KEY (or SCOUT_VAPID_PUBLIC_KEY_FILE) against the VAPID private key.

    Raise PushConfigError when the public key is not valid or does not belong to the private key.
    Log a warning when the public key is not set. The message holds no key value.
    """
    text = _read(env, "SCOUT_VAPID_PUBLIC_KEY")
    if not text:
        log.warning(
            "SCOUT_VAPID_PUBLIC_KEY is not set in worker.env. The worker cannot check the VAPID key pair. "
            "Write the public key of app.env to worker.env."
        )
        return
    try:
        given = public_raw(load_public_key(text))
    except PushConfigError as exc:
        raise PushConfigError(f"SCOUT_VAPID_PUBLIC_KEY in worker.env is not valid. {exc}") from None
    if given != public_raw(vapid.private_key.public_key()):
        raise PushConfigError(
            "SCOUT_VAPID_PUBLIC_KEY and SCOUT_VAPID_PRIVATE_KEY do not match. "
            "Write the public key of the same pair to app.env and worker.env."
        )


# ---------------------------------------------------------------- encryption (RFC 8291)


def _hkdf(salt: bytes, info: bytes, length: int, ikm: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=info).derive(ikm)


def encrypt(
    payload: bytes,
    p256dh: str,
    auth: str,
    *,
    salt: bytes | None = None,
    sender_key: ec.EllipticCurvePrivateKey | None = None,
) -> bytes:
    """Encrypt the payload for one browser subscription. Return the aes128gcm body (one record).

    p256dh and auth are the base64url keys of the subscription. salt and sender_key are for tests only.
    """
    if len(payload) > MAX_PAYLOAD_BYTES:
        raise PushConfigError(f"The push payload is larger than {MAX_PAYLOAD_BYTES} bytes.")
    ua_key = load_public_key(p256dh)
    try:
        auth_secret = b64u_decode(auth)
    except ValueError:
        raise PushConfigError("The auth secret of the subscription is not valid base64url.") from None
    if len(auth_secret) != 16:
        raise PushConfigError("The auth secret of the subscription must hold 16 bytes.")
    salt = os.urandom(16) if salt is None else salt
    if len(salt) != 16:
        raise PushConfigError("The salt must hold 16 bytes.")
    as_key = sender_key or ec.generate_private_key(ec.SECP256R1())
    ua_raw, as_raw = public_raw(ua_key), public_raw(as_key.public_key())
    shared = as_key.exchange(ec.ECDH(), ua_key)
    ikm = _hkdf(auth_secret, b"WebPush: info\x00" + ua_raw + as_raw, 32, shared)
    cek = _hkdf(salt, b"Content-Encoding: aes128gcm\x00", 16, ikm)
    nonce = _hkdf(salt, b"Content-Encoding: nonce\x00", 12, ikm)
    # One record: the payload, then the delimiter 0x02 of the last record. No padding.
    record = AESGCM(cek).encrypt(nonce, payload + b"\x02", None)
    header = salt + struct.pack("!IB", RECORD_SIZE, len(as_raw)) + as_raw
    return header + record


# ---------------------------------------------------------------- payload


def _clip(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def make_payload(title: str, body: str, path: str, tag: str) -> dict[str, Any]:
    """Return a safe push payload. The path must be an app path. A portal host name in a text removes it."""
    if not path.startswith("/") or path.startswith("//"):
        path = "/"
    if portal_hosts_in_text(title):
        title = "Scout Guide"
    if portal_hosts_in_text(body):
        body = GENERIC_BODY
    if portal_hosts_in_text(path):
        path = "/"
    return {"title": _clip(title, MAX_TITLE), "body": _clip(body, MAX_BODY), "url": path, "tag": tag[:64]}


def _money(value: Any) -> str | None:
    return None if value is None else f"${int(value):,}"


def _listing_line(row: Mapping[str, Any]) -> str:
    place = ", ".join(str(p) for p in (row.get("address_line"), row.get("city")) if p) or "A listing"
    facts = []
    if (price := _money(row.get("list_price"))) is not None:
        facts.append(price)
    if row.get("beds") is not None:
        facts.append(f"{row['beds']} bd")
    if row.get("baths") is not None:
        facts.append(f"{float(row['baths']):g} ba")
    if row.get("sqft") is not None:
        facts.append(f"{int(row['sqft']):,} sq ft")
    return place + (": " + ", ".join(facts) if facts else "")


def match_payload(search_name: str, rows: list[Mapping[str, Any]], search_id: int) -> dict[str, Any]:
    """Return the payload for one batch of new matches of one saved search."""
    if len(rows) == 1:
        row = rows[0]
        return make_payload(
            f"New match: {search_name}",
            _listing_line(row),
            links.app_path(links.listing_url(int(row["id"]))),
            f"ss-{search_id}",
        )
    return make_payload(
        f"{len(rows)} new matches: {search_name}",
        f"First: {_listing_line(rows[0])}",
        links.app_path(links.feed_url()),
        f"ss-{search_id}",
    )


# ---------------------------------------------------------------- mail alert type (M8a)

MAIL_TITLE = "New mail"
MAIL_NO_SUBJECT = "(no subject)"
MAIL_HELD_TITLE = "1 message held"
MAIL_HELD_BODY = "Open Held."
MAX_BADGE = 9999


def _plain(text: object) -> str:
    """Return the text with no control character and no format character (for example a bidi mark)."""
    if not isinstance(text, str):
        return ""
    return "".join(ch if ch.isprintable() or ch in "\t\n\r" else " " for ch in text)


def _with_badge(payload: dict[str, Any], badge: int | None) -> dict[str, Any]:
    if isinstance(badge, int) and not isinstance(badge, bool) and 0 <= badge <= MAX_BADGE:
        payload["badge"] = badge
    return payload


def mail_payload(
    sender: str, subject: str, thread_id: str, *, hide: bool, badge: int | None = None
) -> dict[str, Any]:
    """Return the payload for one new message (design subsystem-mail.md section 9.6).

    Title: the sender name. Body: the subject. With hide ("Hide sender and subject"), the payload holds
    only "New mail". The payload never holds message text. A portal host name in a text removes that text.
    """
    path = f"/mail/{thread_id}"
    tag = f"mail-{thread_id}"
    if hide:
        return _with_badge(make_payload(MAIL_TITLE, "", path, tag), badge)
    title = _plain(sender).strip() or MAIL_TITLE
    body = _plain(subject).strip() or MAIL_NO_SUBJECT
    if portal_hosts_in_text(title):
        title = MAIL_TITLE
    if portal_hosts_in_text(body):
        body = MAIL_TITLE
    return _with_badge(make_payload(title, body, path, tag), badge)


def mail_summary_payload(count: int, *, badge: int | None = None) -> dict[str, Any]:
    """Return one payload for many new messages. It names no sender and no subject."""
    return _with_badge(make_payload(MAIL_TITLE, f"{int(count)} new messages", "/mail", "mail-summary"), badge)


def mail_held_payload(mailbox_id: str | None) -> dict[str, Any]:
    """Return the payload for one held message (design section 5.2). It names no sender and no subject."""
    path = f"/mail?box={mailbox_id}" if mailbox_id else "/mail"
    return make_payload(MAIL_HELD_TITLE, MAIL_HELD_BODY, path, "mail-held")


# ---------------------------------------------------------------- step 1: queue matches


@dataclass
class QueueResult:
    """Result of queue_matches()."""

    searches: int = 0
    matches: int = 0
    messages: int = 0
    skipped: list[int] = field(default_factory=list)


async def _targets(conn: AsyncConnection) -> list[dict[str, Any]]:
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        """
        SELECT id, user_id FROM ops.push_subscription
         WHERE disabled_at IS NULL
         ORDER BY id
        """
    )
    return await cur.fetchall()


async def queue_messages(
    conn: AsyncConnection, payload: Mapping[str, Any], dedupe_prefix: str, *, user_id: int | None = None
) -> int:
    """Write one ops.outbox push row for each enabled target (of one user, or of each user).

    A target is a browser (Web Push), the iPhone app (APNs) or the Android app (FCM).

    Return the count of new rows. The dedupe key "<prefix>:s:<target id>" stops a second copy.
    """
    targets = await _targets(conn)
    count = 0
    for target in targets:
        if user_id is not None and target["user_id"] != user_id:
            continue
        cur = await conn.execute(
            """
            INSERT INTO ops.outbox (channel, user_id, payload, dedupe_key)
            VALUES ('push', %s, %s, %s)
            ON CONFLICT (dedupe_key) DO NOTHING
            """,
            (
                target["user_id"],
                Jsonb({**payload, "subscription_id": target["id"]}),
                f"{dedupe_prefix}:s:{target['id']}",
            ),
        )
        count += cur.rowcount
    return count


async def queue_matches(pool: AsyncConnectionPool, *, now: datetime | None = None) -> QueueResult:
    """Find the new matches of each saved search with notify push. Queue one push for each batch and phone."""
    result = QueueResult()
    async with pool.connection() as conn:
        cur = conn.cursor(row_factory=dict_row)
        await cur.execute(
            """
            SELECT id, name, filters, created_at, coalesce(%s::timestamptz, now()) AS now
              FROM core.saved_search
             WHERE notify = 'push' AND entity_type = 'listing'
             ORDER BY id
            """,
            (now,),
        )
        searches = await cur.fetchall()
        for search in searches:
            sid = int(search["id"])
            result.searches += 1
            try:
                filters = ss.parse_filters(search["filters"])
            except ss.SavedSearchError:
                log.warning("The saved search %s has filters that are not valid. It sends no push.", sid)
                result.skipped.append(sid)
                continue
            since = max(search["created_at"], search["now"] - LOOKBACK)
            rows = await ss.new_matches(conn, filters, since)
            if not rows:
                continue
            async with conn.transaction():
                cur = await conn.execute(
                    """
                    INSERT INTO ops.push_match (saved_search_id, listing_id)
                    SELECT %s, unnest(%s::bigint[])
                    ON CONFLICT (saved_search_id, listing_id) DO NOTHING
                    RETURNING id, listing_id
                    """,
                    (sid, [int(r["id"]) for r in rows]),
                )
                added = await cur.fetchall()
                if not added:
                    continue
                new_ids = {int(listing_id) for _, listing_id in added}
                fresh = [r for r in rows if int(r["id"]) in new_ids]
                batch = min(int(row_id) for row_id, _ in added)
                payload = match_payload(str(search["name"]), fresh, sid)
                result.matches += len(fresh)
                result.messages += await queue_messages(conn, payload, f"push:ss:{sid}:m:{batch}")
    if result.messages:
        log.info("The push job queued %s push messages for %s new matches.", result.messages, result.matches)
    return result


# ---------------------------------------------------------------- step 2: send


@dataclass
class SendResult:
    """Result of send_pending()."""

    sent: int = 0
    failed: int = 0
    dead: int = 0
    waiting: str | None = None


def _backoff(attempts: int) -> timedelta:
    return min(BACKOFF_MAX, BACKOFF_BASE * (2 ** max(0, attempts - 1)))


def _retry_after(headers: Any) -> float | None:
    try:
        value = headers.get("retry-after")
    except AttributeError:
        return None
    if value is None:
        return None
    try:
        return float(str(value).strip())
    except ValueError:
        return None


async def _claim(
    conn: AsyncConnection, limit: int, platforms: Sequence[str] = ("web",), *, orphans: bool = True
) -> list[dict[str, Any]]:
    """Take the due push rows of the targets with one of the platforms.

    A claimed row gets a lease, so that an other tick does not take it. With orphans, the step also takes
    the rows that have no target row. The sender then ends them as "dead".
    """
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        """
        UPDATE ops.outbox o
           SET next_attempt_at = now() + %(lease)s
         WHERE o.id IN (SELECT x.id FROM ops.outbox x
                          LEFT JOIN ops.push_subscription s
                            ON s.id = CASE WHEN x.payload->>'subscription_id' ~ '^[0-9]{1,18}$'
                                           THEN (x.payload->>'subscription_id')::bigint END
                         WHERE x.channel = 'push' AND x.state IN ('pending', 'failed')
                           AND x.next_attempt_at <= now()
                           -- CH-10: a row with no phone waits for the push rules (scout.jobs.push_rules).
                           AND jsonb_exists(x.payload, 'subscription_id')
                           AND (s.platform = ANY(%(platforms)s) OR (s.id IS NULL AND %(orphans)s))
                         ORDER BY x.id
                         LIMIT %(limit)s
                           FOR UPDATE OF x SKIP LOCKED)
        RETURNING o.id, o.payload, o.attempts, o.created_at, now() AS now
        """,
        {"lease": CLAIM_LEASE, "limit": limit, "platforms": list(platforms), "orphans": orphans},
    )
    rows = await cur.fetchall()
    return sorted(rows, key=lambda r: r["id"])


async def _end_old(conn: AsyncConnection, platforms: Sequence[str]) -> int:
    """End the due push rows that the worker must not send. Return the count of ended rows.

    platforms: the target types that have a sender with a key and a provider row that is on.
    One UPDATE ends each due row with one of these conditions:
    - The row is older than MAX_AGE.
    - The target of the row is removed.
    - The target type is not in platforms and the row is older than NO_SENDER_MAX_AGE.
    A claimed row is not due, so this step does not touch a row that an other tick sends.
    """
    cur = await conn.execute(
        """
        UPDATE ops.outbox o
           SET state = 'dead', last_error = d.reason
          FROM (SELECT x.id,
                       CASE WHEN now() - x.created_at > %(max_age)s THEN 'The push is older than 24 hours.'
                            WHEN s.id IS NULL THEN 'The push target is removed.'
                            ELSE 'The worker had no sender for this target type for 1 hour.' END AS reason
                  FROM ops.outbox x
                  LEFT JOIN ops.push_subscription s
                    ON s.id = CASE WHEN x.payload->>'subscription_id' ~ '^[0-9]{1,18}$'
                                   THEN (x.payload->>'subscription_id')::bigint END
                 WHERE x.channel = 'push' AND x.state IN ('pending', 'failed')
                   AND x.next_attempt_at <= now()
                   -- CH-10: a row with no phone waits for the push rules. This step does not end it.
                   AND jsonb_exists(x.payload, 'subscription_id')
                   AND (now() - x.created_at > %(max_age)s
                        OR s.id IS NULL
                        OR (NOT s.platform = ANY(%(platforms)s)
                            AND now() - x.created_at > %(no_sender_age)s))
                   FOR UPDATE OF x SKIP LOCKED) d
         WHERE o.id = d.id
        """,
        {"max_age": MAX_AGE, "no_sender_age": NO_SENDER_MAX_AGE, "platforms": list(platforms)},
    )
    return max(cur.rowcount, 0)


async def _finish(
    conn: AsyncConnection,
    row_id: int,
    state: str,
    *,
    attempts: int,
    error: str | None = None,
    retry_in: timedelta | None = None,
) -> None:
    await conn.execute(
        """
        UPDATE ops.outbox
           SET state = %(state)s, attempts = %(attempts)s, last_error = %(error)s,
               sent_at = CASE WHEN %(state)s = 'sent' THEN now() ELSE sent_at END,
               next_attempt_at = CASE WHEN %(retry)s::interval IS NULL THEN next_attempt_at
                                      ELSE now() + %(retry)s::interval END
         WHERE id = %(id)s
        """,
        {"state": state, "attempts": attempts, "error": error, "retry": retry_in, "id": row_id},
    )


async def _release(conn: AsyncConnection, row_ids: list[int], wait: timedelta) -> None:
    """Give claimed rows back with no attempt counted. The next try comes after the wait."""
    if row_ids:
        await conn.execute(
            "UPDATE ops.outbox SET next_attempt_at = now() + %s WHERE id = ANY(%s)", (wait, row_ids)
        )


async def _target_result(
    conn: AsyncConnection,
    target_id: int,
    *,
    ok: bool,
    gone: bool = False,
    limit: int = TARGET_FAILURES_TO_DISABLE,
) -> None:
    """Record the result of one push for the target. Disable the target when it is gone or at the limit."""
    if ok:
        await conn.execute(
            "UPDATE ops.push_subscription SET last_success_at = now(), failure_count = 0 WHERE id = %s",
            (target_id,),
        )
        return
    await conn.execute(
        """
        UPDATE ops.push_subscription
           SET failure_count = least(failure_count + 1, 32000),
               disabled_at = CASE WHEN %(gone)s OR failure_count + 1 >= %(limit)s
                                  THEN coalesce(disabled_at, now()) ELSE disabled_at END
         WHERE id = %(id)s
        """,
        {"gone": gone, "limit": limit, "id": target_id},
    )


def push_headers(vapid: Vapid, endpoint: str, *, tag: str | None = None) -> list[tuple[str, str]]:
    """Return the request headers of one push (RFC 8030 and RFC 8292)."""
    headers = [
        ("authorization", vapid.authorization(endpoint)),
        ("content-encoding", "aes128gcm"),
        ("content-type", "application/octet-stream"),
        ("ttl", str(TTL_S)),
        ("urgency", "normal"),
    ]
    if tag:
        # Topic: the push service keeps only the newest message with the same topic for a phone that is off.
        topic = "".join(ch for ch in tag if ch.isalnum() or ch in "-_")[:32]
        if topic:
            headers.append(("topic", topic))
    return headers


@dataclass(frozen=True)
class Verdict:
    """The result of one push request.

    kind:
    - "sent": the push service accepted the message.
    - "gone": the target is not valid. The row ends "dead". The worker disables the target.
    - "refused": the service refused this message. The row ends "dead". The target gets one failure.
    - "target_auth": the service refused the sender key for this one target (Web Push 401 or 403).
      The row ends "dead". The second such answer in sequence disables the target.
    - "provider_auth": the service refused the key of the worker (APNs, FCM). It is not a fault of the
      target. The row tries again later. The tick stops for this provider.
    - "blocked": a block of the provider (HTTP 429). The provider gets a pause. The row tries again.
    - "retry": the row tries again later.
    """

    kind: str
    error: str | None = None
    status: int | None = None
    retry_after: float | None = None
    # False when a "blocked" answer is not a fault of the target.
    target_fault: bool = True


class Sender(Protocol):
    """One push service type: Web Push, APNs or FCM. deliver() sends through the egress client."""

    provider_key: str
    platforms: tuple[str, ...]
    # True when a host that the egress client refuses is a fault of the target (a Web Push endpoint).
    denied_is_target_fault: bool

    async def deliver(
        self, egress: EgressClient, target: Mapping[str, Any], message: Mapping[str, Any]
    ) -> Verdict: ...


@dataclass
class WebSender:
    """Sends the push rows of the browser targets (RFC 8030, RFC 8291, RFC 8292)."""

    vapid: Vapid
    provider_key: str = PROVIDER_KEY
    platforms: tuple[str, ...] = ("web",)
    denied_is_target_fault: bool = True

    async def deliver(
        self, egress: EgressClient, target: Mapping[str, Any], message: Mapping[str, Any]
    ) -> Verdict:
        try:
            body = encrypt(
                json.dumps(message, separators=(",", ":")).encode("utf-8"),
                target["p256dh"],
                target["auth_secret"],
            )
        except PushConfigError as exc:
            return Verdict("gone", str(exc))
        response = await egress.request(
            "POST",
            target["endpoint"],
            provider_key=self.provider_key,
            run_id=None,
            headers=push_headers(self.vapid, target["endpoint"], tag=message["tag"]),
            content=body,
            timeout_s=REQUEST_TIMEOUT_S,
        )
        status = int(response.status_code)
        if 200 <= status < 300:
            return Verdict("sent", status=status)
        if status in (404, 410):
            return Verdict("gone", f"HTTP {status}. The target is gone.", status)
        if status in (400, 413):
            return Verdict("refused", f"HTTP {status}. The push service refused it.", status)
        if status in TARGET_AUTH_STATUSES:
            # The push service refused the VAPID key for this one subscription. A retry gives the same answer.
            # The other targets and the provider are not at fault, so the provider gets no pause.
            return Verdict(
                "target_auth",
                f"HTTP {status}. The push service refused the VAPID key for this target.",
                status,
            )
        if status in BLOCK_STATUSES:
            return Verdict(
                "blocked", f"HTTP {status}. Block of the provider.", status, _retry_after(response.headers)
            )
        return Verdict("retry", f"HTTP {status}.", status)


async def send_pending(
    pool: AsyncConnectionPool,
    egress: EgressClient | None,
    vapid: Vapid | None,
    *,
    limit: int = MAX_SEND_PER_TICK,
    native: Sequence[Sender] = (),
) -> SendResult:
    """Send the due push rows of ops.outbox through the egress client.

    vapid: the Web Push identity. native: the senders for the iPhone app and the Android app (M8b).
    Each sender has its own provider row. A provider that cannot send does not stop the other providers.
    The rows of a target type with no sender wait for NO_SENDER_MAX_AGE at most. Then they end "dead".
    A row older than MAX_AGE and a row of a removed target end "dead" before each send, for each target
    type. This step does not depend on the senders.
    """
    result = SendResult()
    senders: list[Sender] = ([WebSender(vapid)] if vapid is not None else []) + list(native)
    reasons: list[str] = []
    if egress is None:
        # The worker has no egress client. That is not a missing key, so only the 24-hour limit applies.
        async with pool.connection() as conn:
            result.dead += await _end_old(conn, ALL_PLATFORMS)
        result.waiting = "no egress client"
        return result
    if vapid is None:
        reasons.append("no VAPID key")
    left = limit
    async with pool.connection() as conn:
        ready: list[Sender] = []
        # The target types that can get a sender soon: a pause ends without an action of the owner.
        kept: set[str] = set()
        for sender in senders:
            try:
                await check_can_send(conn, sender.provider_key)
            except ProviderDisabled as exc:
                # The provider row is off. Its rows end after NO_SENDER_MAX_AGE, as with no key.
                reasons.append(exc.reason)
                continue
            except SendRefused as exc:
                # No request and no ledger row while the provider cannot send (check E-10).
                reasons.append(exc.reason)
                kept.update(sender.platforms)
                continue
            ready.append(sender)
            kept.update(sender.platforms)
        result.dead += await _end_old(conn, sorted(kept))
        for position, sender in enumerate(ready):
            if left <= 0:
                break
            rows = await _claim(conn, left, sender.platforms, orphans=position == 0)
            left -= len(rows)
            for index, row in enumerate(rows):
                outcome = await _send_one(conn, egress, sender, row)
                if outcome in ("stop", "blocked"):
                    # "stop": the current row did not leave. "blocked": the current row has its retry time.
                    rest = rows[index:] if outcome == "stop" else rows[index + 1 :]
                    await _release(conn, [r["id"] for r in rest], CLAIM_LEASE)
                    if outcome == "blocked":
                        result.failed += 1
                    reasons.append(f"The provider {sender.provider_key} stopped during the tick.")
                    break
                setattr(result, outcome, getattr(result, outcome) + 1)
    result.waiting = " ".join(reasons) if reasons else None
    return result


async def _send_one(
    conn: AsyncConnection, egress: EgressClient, sender: Sender, row: Mapping[str, Any]
) -> str:
    """Send one outbox row. Return "sent", "failed", "dead", "blocked" or "stop".

    "blocked" means that the provider stopped after this row (HTTP 429 or a refused key). The row has its
    retry time. "stop" means that the provider cannot send now. The row did not leave.
    """
    row_id = int(row["id"])
    attempts = int(row["attempts"]) + 1
    payload = row["payload"] if isinstance(row["payload"], dict) else {}
    if row["now"] - row["created_at"] > MAX_AGE:
        await _finish(conn, row_id, "dead", attempts=attempts - 1, error="The push is older than 24 hours.")
        return "dead"
    target_id = payload.get("subscription_id")
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        """
        SELECT id, platform, endpoint, p256dh, auth_secret, disabled_at FROM ops.push_subscription
         WHERE id = %s AND platform = ANY(%s)
        """,
        (
            target_id if isinstance(target_id, int) and not isinstance(target_id, bool) else None,
            list(sender.platforms),
        ),
    )
    target = await cur.fetchone()
    if target is None or target["disabled_at"] is not None:
        await _finish(conn, row_id, "dead", attempts=attempts - 1, error="The push target is removed.")
        return "dead"
    message = make_payload(
        str(payload.get("title") or "Scout Guide"),
        str(payload.get("body") or ""),
        str(payload.get("url") or "/"),
        str(payload.get("tag") or "scout"),
    )
    # The mail alert type (M8a) adds the count of unread Inbox threads for the app badge.
    _with_badge(message, payload.get("badge"))
    provider = sender.provider_key
    try:
        verdict = await sender.deliver(egress, target, message)
    except EgressDenied:
        await _finish(
            conn, row_id, "dead", attempts=attempts, error="The egress client refused the push service host."
        )
        if sender.denied_is_target_fault:
            await _target_result(conn, target["id"], ok=False, gone=True)
        else:
            log.error(
                "The egress client refused a host of the provider %s. Check its row in jobs.provider.",
                provider,
            )
        return "dead"
    except SendRefused:
        return "stop"
    except EgressNetworkError as exc:
        return await _retry_or_dead(conn, row_id, attempts, f"Network error: {type(exc).__name__}.")
    kind, error, status = verdict.kind, verdict.error, verdict.status
    if kind == "sent":
        await _finish(conn, row_id, "sent", attempts=attempts)
        await _target_result(conn, target["id"], ok=True)
        await record_success(conn, provider)
        return "sent"
    if kind == "gone":
        await _finish(conn, row_id, "dead", attempts=attempts, error=error)
        await _target_result(conn, target["id"], ok=False, gone=True)
        log.info("The push service removed the push target %s (HTTP %s).", target["id"], status)
        return "dead"
    if kind == "refused":
        await _finish(conn, row_id, "dead", attempts=attempts, error=error)
        await _target_result(conn, target["id"], ok=False)
        return "dead"
    if kind == "target_auth":
        await _finish(conn, row_id, "dead", attempts=attempts, error=error)
        await _target_result(conn, target["id"], ok=False, limit=TARGET_AUTH_FAILURES_TO_DISABLE)
        log.warning(
            "The push service refused the VAPID key for the push target %s (HTTP %s).", target["id"], status
        )
        return "dead"
    if kind == "blocked":
        if verdict.target_fault:
            await _target_result(conn, target["id"], ok=False)
        state = await record_block(conn, provider, status or 429, verdict.retry_after)
        wait = (state.paused_until - state.now) if state.paused_until else _backoff(attempts)
        outcome = await _retry_or_dead(conn, row_id, attempts, error or "Block of the provider.", wait)
        return "blocked" if outcome == "failed" else outcome
    if kind == "provider_auth":
        # The key of the worker is at fault. The other rows of this provider get the same answer, so the
        # tick stops for this provider. The provider gets no pause: the next tick tries one row again.
        outcome = await _retry_or_dead(conn, row_id, attempts, error or "The service refused the key.")
        return "blocked" if outcome == "failed" else outcome
    return await _retry_or_dead(conn, row_id, attempts, error or "The push service gave an error.")


async def _retry_or_dead(
    conn: AsyncConnection, row_id: int, attempts: int, error: str, wait: timedelta | None = None
) -> str:
    if attempts >= MAX_ATTEMPTS:
        await _finish(conn, row_id, "dead", attempts=attempts, error=error)
        return "dead"
    await _finish(conn, row_id, "failed", attempts=attempts, error=error, retry_in=wait or _backoff(attempts))
    return "failed"


# ---------------------------------------------------------------- tick


@dataclass
class PushTick:
    """The push step of the worker maintenance loop. It loads the VAPID key and the native keys one time."""

    vapid: Vapid | None = None
    # M8b: the senders for the iPhone app (APNs) and the Android app (FCM). Empty without their keys.
    native: tuple[Sender, ...] = ()
    _warned: bool = False

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> PushTick:
        """Load the VAPID key. Check that SCOUT_VAPID_PUBLIC_KEY of worker.env belongs to it.

        The phones subscribe with the public key of app.env. A private key of an other pair makes each
        push fail with HTTP 403. Thus on a mismatch the worker sends no push.
        The step also loads the APNs key and the FCM key (scout.jobs.push_native). A bad native setting
        stops only its sender.
        """
        # The import is here because push_native imports this module.
        from scout.jobs import push_native

        env = os.environ if env is None else env
        try:
            vapid = load_vapid(env)
            if vapid is not None:
                check_public_key(vapid, env)
        except PushConfigError as exc:
            log.error("The worker sends no Web Push. %s", exc)
            vapid = None
        return cls(vapid=vapid, native=push_native.load_senders(env))

    async def send(self, pool: AsyncConnectionPool, egress: EgressClient | None) -> SendResult:
        """Send the due push rows with each sender that has a key."""
        return await send_pending(pool, egress, self.vapid, native=self.native)

    async def __call__(self, pool: AsyncConnectionPool, egress: EgressClient | None) -> SendResult:
        await queue_matches(pool)
        if self.vapid is None and not self._warned:
            self._warned = True
            log.warning(
                "SCOUT_VAPID_PRIVATE_KEY is not set. The worker queues push messages but sends no Web Push."
            )
        return await self.send(pool, egress)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args != ["keys"]:
        print("Usage: python -m scout.jobs.push keys", file=sys.stderr)
        return 2
    private, public = generate_vapid_keys()
    print("# Keep the private key secret. Write it to worker.env only.")
    print(f"SCOUT_VAPID_PRIVATE_KEY={private}")
    print("# Write the public key to app.env and to worker.env.")
    print(f"SCOUT_VAPID_PUBLIC_KEY={public}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
