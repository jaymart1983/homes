"""Cloudflare Email Sending: the sender of the notification email (AIR-PLAN section 4 "S4", decision D5).

The REST endpoint (Cloudflare docs, Email Service > Send emails > REST API, checked on 2026-11-17):

    POST https://api.cloudflare.com/client/v4/accounts/{account_id}/email/sending/send
    Authorization: Bearer <API token with the permission Email Sending Write>
    Content-Type: application/json
    {"to": "...", "from": "...", "subject": "...", "text": "..."}

A success gives HTTP 200 with {"success": true, "result": {"message_id", "delivered", "queued",
"permanent_bounces", "suppressed_recipients"}}. A failure gives {"success": false, "errors": [{"code",
"message"}]}. Codes: 400 request or content errors (10001, 10200 to 10202), 401 token errors (10101, 10103),
403 permission or account errors (10102, 10105, 10203, 10207), 429 throttle (10004), 5xx server errors.

Rules:
- The request goes through the egress client (provider row cloudflare-email). This module opens no connection.
- No log line and no error text holds the token, the address or the message text.
- The worker reads the token from the file in SCOUT_CF_EMAIL_TOKEN_FILE (the compose secret cf_email_token).
  SCOUT_CF_ACCOUNT_ID names the account. SCOUT_MAIL_FROM is the sender address on the domain scoutguide.net.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PROVIDER_KEY = "cloudflare-email"
API_BASE = "https://api.cloudflare.com/client/v4"
SEND_PATH = "/accounts/{account_id}/email/sending/send"
TOKEN_FILE_ENV = "SCOUT_CF_EMAIL_TOKEN_FILE"  # noqa: S105 - an env name, not a secret.
TOKEN_ENV = "SCOUT_CF_EMAIL_TOKEN"  # noqa: S105 - an env name, not a secret.
ACCOUNT_ENV = "SCOUT_CF_ACCOUNT_ID"
FROM_ENV = "SCOUT_MAIL_FROM"
REQUEST_TIMEOUT_S = 20.0
MAX_SUBJECT = 200
MAX_TEXT = 20000
MAX_HTML = 60000

_ACCOUNT_RE = re.compile(r"^[0-9a-f]{32}$")
_ADDRESS_RE = re.compile(r"^[A-Za-z0-9_.+-]{1,64}@[A-Za-z0-9.-]{1,189}$")
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_.-]{20,200}$")
# HTTP status values that give the same answer on a retry.
PERMANENT_STATUSES = frozenset({400, 404, 413, 422})
# HTTP status values of a fault of the token or the account. A retry waits for the owner.
AUTH_STATUSES = frozenset({401, 403})


class CfEmailConfigError(ValueError):
    """The email settings are not complete or not valid. The text names the setting, never its value."""


@dataclass(frozen=True)
class CfEmailConfig:
    """The settings of the sender. repr() does not show the token."""

    account_id: str
    sender: str
    token: str = field(repr=False)


@dataclass
class CfEmailError(Exception):
    """Cloudflare refused the email.

    kind:
    - "permanent": the same request fails again (bad request, bad content). The row ends "dead".
    - "auth": the token or the account is at fault (HTTP 401 or 403). The row waits for the owner.
    - "throttled": HTTP 429. The provider gets a pause.
    - "retry": a server error. The row tries again later.
    """

    kind: str
    status: int
    codes: tuple[int, ...] = ()
    retry_after: float | None = None

    def __str__(self) -> str:
        codes = ", ".join(str(c) for c in self.codes) or "none"
        return f"Cloudflare Email Sending gave HTTP {self.status} ({self.kind}). Error codes: {codes}."


def load_config(env: Mapping[str, str] | None = None) -> CfEmailConfig | None:
    """Return the sender settings, or None when a setting is missing.

    Raise CfEmailConfigError when a setting is present but not valid.
    """
    env = os.environ if env is None else env
    token = (env.get(TOKEN_ENV) or "").strip()
    token_file = (env.get(TOKEN_FILE_ENV) or "").strip()
    if not token and token_file:
        try:
            token = Path(token_file).read_text(encoding="utf-8").strip()
        except OSError:
            token = ""
    account_id = (env.get(ACCOUNT_ENV) or "").strip().lower()
    sender = (env.get(FROM_ENV) or "").strip()
    if not token or not account_id or not sender:
        return None
    if not _TOKEN_RE.fullmatch(token):
        raise CfEmailConfigError("The Cloudflare email token has a form that is not valid.")
    if not _ACCOUNT_RE.fullmatch(account_id):
        raise CfEmailConfigError(f"{ACCOUNT_ENV} must be 32 hexadecimal characters.")
    if not _ADDRESS_RE.fullmatch(sender):
        raise CfEmailConfigError(f"{FROM_ENV} must be one email address.")
    return CfEmailConfig(account_id=account_id, sender=sender, token=token)


def send_url(account_id: str) -> str:
    """Return the URL of the send endpoint for the account."""
    if not _ACCOUNT_RE.fullmatch(account_id):
        raise CfEmailConfigError(f"{ACCOUNT_ENV} must be 32 hexadecimal characters.")
    return API_BASE + SEND_PATH.format(account_id=account_id)


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def request_body(*, sender: str, to: str, subject: str, text: str, html: str | None = None) -> dict[str, Any]:
    """Return the JSON body of one email (plain text, with optional HTML body)."""
    if not _ADDRESS_RE.fullmatch(to):
        raise ValueError("The recipient is not one email address.")
    if not _ADDRESS_RE.fullmatch(sender):
        raise ValueError("The sender is not one email address.")
    subject = " ".join(subject.split()) or "Scout Guide"
    body: dict[str, Any] = {
        "to": to,
        "from": sender,
        "subject": _clip(subject, MAX_SUBJECT),
        "text": _clip(text, MAX_TEXT),
    }
    if html:
        body["html"] = _clip(html, MAX_HTML)
    return body


def _error_codes(response: Any) -> tuple[int, ...]:
    try:
        body = response.json()
    except (ValueError, TypeError):
        return ()
    errors = body.get("errors") if isinstance(body, dict) else None
    if not isinstance(errors, list):
        return ()
    codes = [e.get("code") for e in errors if isinstance(e, dict)]
    return tuple(c for c in codes if isinstance(c, int) and not isinstance(c, bool))[:5]


def _retry_after(response: Any) -> float | None:
    try:
        value = response.headers.get("retry-after")
        return float(str(value).strip()) if value is not None else None
    except (AttributeError, ValueError):
        return None


async def send_email(
    egress: Any,
    *,
    token: str,
    account_id: str,
    sender: str,
    to: str,
    subject: str,
    text: str,
    html: str | None = None,
) -> None:
    """Send one email (plain text + optional HTML) through the egress client.

    egress: an object with the request() method of scout.ingest.gate.EgressClient.
    Raise CfEmailError when Cloudflare refuses the email. The egress client raises EgressDenied, SendRefused
    or EgressNetworkError. The caller handles them.
    """
    url = send_url(account_id)
    body = request_body(sender=sender, to=to, subject=subject, text=text, html=html)
    response = await egress.request(
        "POST",
        url,
        provider_key=PROVIDER_KEY,
        run_id=None,
        headers={"authorization": f"Bearer {token}", "content-type": "application/json"},
        json=body,
        timeout_s=REQUEST_TIMEOUT_S,
    )
    status = int(response.status_code)
    if 200 <= status < 300:
        codes = _error_codes(response)
        try:
            payload = response.json()
        except (ValueError, TypeError):
            payload = None
        if isinstance(payload, dict) and payload.get("success") is False:
            raise CfEmailError("permanent", status, codes)
        result = payload.get("result") if isinstance(payload, dict) else None
        bounced = result.get("permanent_bounces") if isinstance(result, dict) else None
        if isinstance(bounced, list) and bounced:
            raise CfEmailError("permanent", status, codes)
        return
    codes = _error_codes(response)
    if status == 429:
        raise CfEmailError("throttled", status, codes, _retry_after(response))
    if status in AUTH_STATUSES:
        raise CfEmailError("auth", status, codes)
    if status in PERMANENT_STATUSES:
        raise CfEmailError("permanent", status, codes)
    raise CfEmailError("retry", status, codes, _retry_after(response))
