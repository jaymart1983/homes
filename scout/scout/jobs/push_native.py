"""Native push senders: APNs for the iPhone app and FCM for the Android app (work package M8b).

Design: subsystem-mail.md section 9.6 and row M8b. Message form of FCM: mob-03-android.md step 7
(docs/rebuild/runbooks). The push sender of scout.jobs.push calls these senders for the targets with
platform "ios" or "android" (ops.push_subscription, endpoint = device token). Each request goes through
the egress client.

APNs (provider row apns):
- POST https://api.push.apple.com/3/device/<device token>. APNs accepts HTTP/2 only. The egress client
  uses HTTP/2 for the two APNs hosts.
- Sender identity: a provider token (JWT with ES256) from the APNs auth key (.p8), the Key ID and the Team ID.
  The worker uses one token for 40 minutes. APNs refuses a token that is older than 60 minutes. APNs also
  refuses more than one new token in 20 minutes.
- A TestFlight build and an App Store build use the host api.push.apple.com (SCOUT_APNS_ENV=production).
  A build that Xcode installs directly uses api.sandbox.push.apple.com (SCOUT_APNS_ENV=sandbox).

FCM (provider row fcm):
- The worker signs an assertion (JWT with RS256) with the service-account key. It sends the assertion to
  https://oauth2.googleapis.com/token and gets an access token for about 1 hour.
- POST https://fcm.googleapis.com/v1/projects/<project id>/messages:send with the access token.

Rules:
- A message holds a title, a short text, an app path and the badge count. It never holds an image, a portal
  URL or message text of a mail (design section 9.6, CLAUDE.md section 8).
- No log line, error text or repr holds a key, a provider token, an access token or a device token.
- A refused key (APNs 403, FCM 401 or 403) is not a fault of the phone. The target stays enabled.
- A token that the service does not know (APNs 410 or BadDeviceToken, FCM UNREGISTERED) disables the target.

Environment of the worker (scout/ops/env/worker.env.example):
- SCOUT_APNS_KEY_FILE (default /run/secrets/apns_key), SCOUT_APNS_KEY_ID, SCOUT_APNS_TEAM_ID,
  SCOUT_APNS_TOPIC (default net.scoutguide.app), SCOUT_APNS_ENV (production or sandbox).
- SCOUT_FCM_SERVICE_ACCOUNT_FILE (default /run/secrets/fcm_service_account).
An empty or missing key file means that the worker sends no push of that type.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

from scout.ingest.gate import EgressClient
from scout.jobs.push import (
    MAX_BADGE,
    REQUEST_TIMEOUT_S,
    TTL_S,
    PushConfigError,
    Verdict,
    _read,
    b64u,
    load_private_key,
)

log = logging.getLogger("scout.push")

APNS_PROVIDER = "apns"
FCM_PROVIDER = "fcm"
APP_ID = "net.scoutguide.app"
APNS_HOSTS = {"production": "api.push.apple.com", "sandbox": "api.sandbox.push.apple.com"}
APNS_TOKEN_LIFETIME_S = 40 * 60
APNS_COLLAPSE_MAX_BYTES = 64
DEFAULT_APNS_KEY_FILE = "/run/secrets/apns_key"
DEFAULT_FCM_KEY_FILE = "/run/secrets/fcm_service_account"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 - a public address, not a secret.
FCM_SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
FCM_ASSERTION_LIFETIME_S = 3600
# The worker gets a new access token this long before the old one ends.
FCM_TOKEN_MARGIN_S = 300
FCM_MAX_RESPONSE_BYTES = 64 * 1024
# Notification channels of the Android app (scout/mobile/android, PushChannels.java).
CHANNEL_FILES = "scout_files"
CHANNEL_ALERTS = "scout_alerts"
# The kinds of scout.notify are the push tags. File kinds start with "file.", AiR kinds with "air.".
FILES_TAG_PREFIXES = ("file.", "air.")

_IOS_TOKEN = re.compile(r"^[0-9A-Fa-f]{64,200}$")
_ANDROID_TOKEN = re.compile(r"^[A-Za-z0-9_:.\-]{32,1024}$")
_APPLE_ID = re.compile(r"^[A-Z0-9]{10}$")
_TOPIC = re.compile(r"^[A-Za-z0-9.\-]{3,155}$")
_PROJECT_ID = re.compile(r"^[a-z][a-z0-9\-]{4,28}[a-z0-9]$")
_CLIENT_EMAIL = re.compile(r"^[a-z0-9\-]{1,64}@[a-z0-9\-]{1,64}\.iam\.gserviceaccount\.com$")
_KEY_ID = re.compile(r"^[A-Za-z0-9]{1,64}$")
_ACCESS_TOKEN = re.compile(r"^[A-Za-z0-9._~+/=\-]{8,4096}$")
_APNS_REASON = re.compile(r"^[A-Za-z]{1,64}$")
_FCM_CODE = re.compile(r"^[A-Z_]{1,64}$")
# APNs reasons that mean: this device token is not valid for this app.
# BadDeviceToken is not in this list. A wrong SCOUT_APNS_ENV gives BadDeviceToken for each valid token, so
# that answer counts as one failure of the target. Five failures in sequence disable the target.
_APNS_GONE = frozenset({"DeviceTokenNotForTopic", "Unregistered", "ExpiredToken"})


def valid_device_token(platform: object, token: object) -> bool:
    """Return True when the token has the form of a device token of the platform ("ios" or "android")."""
    if not isinstance(token, str):
        return False
    if platform == "ios":
        return _IOS_TOKEN.fullmatch(token) is not None
    if platform == "android":
        return _ANDROID_TOKEN.fullmatch(token) is not None
    return False


def _read_secret(env: Mapping[str, str], name: str, default_file: str) -> str | None:
    """Read the value from <name> or from the file in <name>_FILE. Without both, read the default file."""
    if not env.get(name) and not env.get(f"{name}_FILE"):
        if not Path(default_file).is_file():
            return None
        env = {f"{name}_FILE": default_file}
    return _read(env, name)


def _badge(message: Mapping[str, Any]) -> int | None:
    badge = message.get("badge")
    if isinstance(badge, int) and not isinstance(badge, bool) and 0 <= badge <= MAX_BADGE:
        return badge
    return None


def _json(body: bytes) -> Any:
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None


# ---------------------------------------------------------------- APNs


@dataclass
class Apns:
    """The APNs identity of the worker. Repr hides the key and the provider token."""

    private_key: ec.EllipticCurvePrivateKey = field(repr=False)
    key_id: str
    team_id: str
    topic: str = APP_ID
    environment: str = "production"
    _token: str | None = field(default=None, repr=False)
    _token_at: float = field(default=0.0, repr=False)

    @property
    def host(self) -> str:
        return APNS_HOSTS[self.environment]

    def url(self, device_token: str) -> str:
        """Return the request URL for one device. Raise PushConfigError when the token is not valid."""
        if not valid_device_token("ios", device_token):
            raise PushConfigError("The APNs device token is not valid.")
        return f"https://{self.host}/3/device/{device_token}"

    def token(self, *, now: float | None = None) -> str:
        """Return the provider token. Make a new one when the current one is 40 minutes old."""
        at = time.time() if now is None else now
        if self._token is not None and 0 <= at - self._token_at < APNS_TOKEN_LIFETIME_S:
            return self._token
        header = b64u(json.dumps({"alg": "ES256", "kid": self.key_id}, separators=(",", ":")).encode())
        claims = b64u(json.dumps({"iss": self.team_id, "iat": int(at)}, separators=(",", ":")).encode())
        der = self.private_key.sign(f"{header}.{claims}".encode("ascii"), ec.ECDSA(hashes.SHA256()))
        r, s = decode_dss_signature(der)
        self._token = f"{header}.{claims}.{b64u(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"
        self._token_at = at
        return self._token

    def reset_token(self) -> None:
        """Forget the provider token. The next request makes a new one."""
        self._token = None

    def headers(self, tag: str, *, now: float | None = None) -> list[tuple[str, str]]:
        """Return the request headers of one notification."""
        at = time.time() if now is None else now
        headers = [
            ("authorization", f"bearer {self.token(now=at)}"),
            ("apns-topic", self.topic),
            ("apns-push-type", "alert"),
            ("apns-priority", "10"),
            ("apns-expiration", str(int(at) + TTL_S)),
            ("content-type", "application/json"),
        ]
        collapse = "".join(ch for ch in tag if ch.isascii() and (ch.isalnum() or ch in "-_"))
        if collapse:
            # The phone keeps only the newest notification with the same collapse ID.
            headers.append(("apns-collapse-id", collapse[:APNS_COLLAPSE_MAX_BYTES]))
        return headers


def apns_body(message: Mapping[str, Any]) -> dict[str, Any]:
    """Return the APNs payload of one push message (the output of scout.jobs.push.make_payload).

    The shell reads the app path from "link" (scout/mobile/src/push.ts). "badge" sets the number on the
    app icon. Without a badge value, the phone keeps its number.
    """
    alert: dict[str, str] = {"title": str(message.get("title") or "Scout Guide")}
    if message.get("body"):
        alert["body"] = str(message["body"])
    aps: dict[str, Any] = {"alert": alert, "sound": "default"}
    if message.get("tag"):
        aps["thread-id"] = str(message["tag"])
    badge = _badge(message)
    if badge is not None:
        aps["badge"] = badge
    return {"aps": aps, "link": str(message.get("url") or "/")}


def apns_verdict(status: int, body: bytes) -> Verdict:
    """Map one APNs response to a verdict. The error text holds only a reason name from the APNs list."""
    data = _json(body)
    reason = data.get("reason") if isinstance(data, dict) else None
    if not isinstance(reason, str) or _APNS_REASON.fullmatch(reason) is None:
        reason = ""
    text = f"HTTP {status}." + (f" APNs reason: {reason}." if reason else "")
    if 200 <= status < 300:
        return Verdict("sent", status=status)
    if status == 410 or (status == 400 and reason in _APNS_GONE):
        return Verdict("gone", text + " The target is gone.", status)
    if status == 403:
        return Verdict("provider_auth", text + " APNs refused the key.", status)
    if status in (429, 500, 503) or status >= 500:
        # 429 is the limit of one device token or of the provider token. It is not a block of the provider.
        return Verdict("retry", text, status)
    return Verdict("refused", text + " APNs refused the notification.", status)


def load_apns(env: Mapping[str, str]) -> Apns | None:
    """Return the APNs identity from the environment, or None when no key is set.

    Raise PushConfigError when a value is not valid. The message holds no key value.
    """
    text = _read_secret(env, "SCOUT_APNS_KEY", DEFAULT_APNS_KEY_FILE)
    if not text:
        return None
    key_id = (env.get("SCOUT_APNS_KEY_ID") or "").strip()
    team_id = (env.get("SCOUT_APNS_TEAM_ID") or "").strip()
    topic = (env.get("SCOUT_APNS_TOPIC") or "").strip() or APP_ID
    environment = (env.get("SCOUT_APNS_ENV") or "").strip().lower() or "production"
    if _APPLE_ID.fullmatch(key_id) is None:
        raise PushConfigError("SCOUT_APNS_KEY_ID must be the Key ID of the APNs key: 10 letters and digits.")
    if _APPLE_ID.fullmatch(team_id) is None:
        raise PushConfigError("SCOUT_APNS_TEAM_ID must be the Apple Team ID: 10 letters and digits.")
    if _TOPIC.fullmatch(topic) is None:
        raise PushConfigError("SCOUT_APNS_TOPIC must be the bundle ID of the iPhone app.")
    if environment not in APNS_HOSTS:
        raise PushConfigError("SCOUT_APNS_ENV must be production or sandbox.")
    if not text.startswith("-----BEGIN"):
        raise PushConfigError("The APNs key must be the text of the .p8 file (a PEM key).")
    try:
        key = load_private_key(text)
    except PushConfigError:
        raise PushConfigError("The APNs key is not a valid P-256 key in PEM form.") from None
    return Apns(private_key=key, key_id=key_id, team_id=team_id, topic=topic, environment=environment)


@dataclass
class ApnsSender:
    """Sends the push rows of the iPhone app targets."""

    apns: Apns
    provider_key: str = APNS_PROVIDER
    platforms: tuple[str, ...] = ("ios",)
    # A refused host is a fault of the provider row, not of the phone.
    denied_is_target_fault: bool = False

    async def deliver(
        self, egress: EgressClient, target: Mapping[str, Any], message: Mapping[str, Any]
    ) -> Verdict:
        try:
            url = self.apns.url(str(target["endpoint"]))
        except PushConfigError as exc:
            return Verdict("gone", str(exc))
        response = await egress.request(
            "POST",
            url,
            provider_key=self.provider_key,
            run_id=None,
            headers=self.apns.headers(str(message.get("tag") or "")),
            content=json.dumps(apns_body(message), separators=(",", ":")).encode("utf-8"),
            timeout_s=REQUEST_TIMEOUT_S,
        )
        verdict = apns_verdict(int(response.status_code), _content(response))
        if verdict.kind == "provider_auth":
            self.apns.reset_token()
            log.error(
                "APNs refused the key of the worker (%s). Check SCOUT_APNS_KEY_ID, SCOUT_APNS_TEAM_ID, "
                "SCOUT_APNS_ENV and the key file. The worker sends no APNs push until the next try.",
                verdict.error,
            )
        return verdict


# ---------------------------------------------------------------- FCM


@dataclass
class Fcm:
    """The FCM identity of the worker. Repr hides the key and the access token."""

    private_key: rsa.RSAPrivateKey = field(repr=False)
    client_email: str
    project_id: str
    private_key_id: str | None = None
    _access_token: str | None = field(default=None, repr=False)
    _expires_at: float = field(default=0.0, repr=False)

    @property
    def send_url(self) -> str:
        return f"https://fcm.googleapis.com/v1/projects/{self.project_id}/messages:send"

    def assertion(self, *, now: float | None = None) -> str:
        """Return the signed assertion (JWT with RS256) for the Google token host."""
        at = int(time.time() if now is None else now)
        head: dict[str, str] = {"alg": "RS256", "typ": "JWT"}
        if self.private_key_id:
            head["kid"] = self.private_key_id
        claims = {
            "iss": self.client_email,
            "scope": FCM_SCOPE,
            "aud": GOOGLE_TOKEN_URL,
            "iat": at,
            "exp": at + FCM_ASSERTION_LIFETIME_S,
        }
        header = b64u(json.dumps(head, separators=(",", ":")).encode())
        body = b64u(json.dumps(claims, separators=(",", ":")).encode())
        signature = self.private_key.sign(
            f"{header}.{body}".encode("ascii"), padding.PKCS1v15(), hashes.SHA256()
        )
        return f"{header}.{body}.{b64u(signature)}"

    def access_token(self, *, now: float | None = None) -> str | None:
        """Return the stored access token, or None when there is none or it ends in 5 minutes or less."""
        at = time.time() if now is None else now
        if self._access_token is None or at >= self._expires_at - FCM_TOKEN_MARGIN_S:
            return None
        return self._access_token

    def store_token(self, answer: object, *, now: float | None = None) -> None:
        """Store the access token of a token response. Raise PushConfigError for a bad response."""
        at = time.time() if now is None else now
        if not isinstance(answer, dict):
            raise PushConfigError("The Google token host gave an answer that is not a JSON object.")
        token, expires = answer.get("access_token"), answer.get("expires_in")
        kind = answer.get("token_type", "Bearer")
        if not isinstance(token, str) or _ACCESS_TOKEN.fullmatch(token) is None:
            raise PushConfigError("The Google token host gave no valid access token.")
        if not isinstance(expires, int) or isinstance(expires, bool) or not 0 < expires <= 24 * 3600:
            raise PushConfigError("The Google token host gave no valid token lifetime.")
        if not isinstance(kind, str) or kind.lower() != "bearer":
            raise PushConfigError("The Google token host gave a token type that is not Bearer.")
        self._access_token = token
        self._expires_at = at + expires

    def reset_token(self) -> None:
        """Forget the access token. The next request asks for a new one."""
        self._access_token = None


def fcm_body(message: Mapping[str, Any], device_token: str) -> dict[str, Any]:
    """Return the FCM HTTP v1 message of one push message (mob-03-android.md step 7).

    A File or AiR notification of scout.notify (tag "file.*" or "air.*") uses the channel
    scout_files. Each other tag uses scout_alerts.
    notification_count is the number that the launcher shows for the notification.
    """
    notification: dict[str, str] = {"title": str(message.get("title") or "Scout Guide")}
    if message.get("body"):
        notification["body"] = str(message["body"])
    tag = str(message.get("tag") or "scout")
    android: dict[str, Any] = {
        "channel_id": CHANNEL_FILES if tag.startswith(FILES_TAG_PREFIXES) else CHANNEL_ALERTS,
        "tag": tag,
    }
    badge = _badge(message)
    if badge:
        android["notification_count"] = badge
    return {
        "message": {
            "token": device_token,
            "notification": notification,
            "data": {"link": str(message.get("url") or "/")},
            "android": {"priority": "high", "ttl": f"{TTL_S}s", "notification": android},
        }
    }


def _fcm_codes(body: bytes) -> tuple[str, str]:
    """Return (error status, FCM error code) of an error response. Each value is a known form or empty."""
    data = _json(body)
    error = data.get("error") if isinstance(data, dict) else None
    if not isinstance(error, dict):
        return "", ""
    status = error.get("status")
    status = status if isinstance(status, str) and _FCM_CODE.fullmatch(status) else ""
    code = ""
    details = error.get("details")
    for item in details if isinstance(details, list) else ():
        value = item.get("errorCode") if isinstance(item, dict) else None
        if isinstance(value, str) and _FCM_CODE.fullmatch(value):
            code = value
            break
    return status, code


def fcm_verdict(status: int, body: bytes) -> Verdict:
    """Map one FCM response to a verdict. The error text holds only code names from the FCM list."""
    if 200 <= status < 300:
        return Verdict("sent", status=status)
    name, code = _fcm_codes(body)
    text = f"HTTP {status}." + (f" FCM error: {code or name}." if code or name else "")
    if code == "UNREGISTERED":
        return Verdict("gone", text + " The target is gone.", status)
    if status == 404 or code == "SENDER_ID_MISMATCH":
        # A 404 without UNREGISTERED comes from a wrong project_id. SENDER_ID_MISMATCH means that the service
        # account and the google-services.json of the app are from different Firebase projects.
        # Each is a fault of the worker setting. The target stays on and the row tries again.
        return Verdict(
            "provider_auth", text + " The Firebase project of the worker does not agree with the app.", status
        )
    if status in (401, 403):
        return Verdict("provider_auth", text + " FCM refused the access token.", status)
    if status == 429:
        return Verdict("blocked", text + " Block of the provider.", status, target_fault=False)
    if status >= 500:
        return Verdict("retry", text, status)
    return Verdict("refused", text + " FCM refused the message.", status)


def load_fcm(env: Mapping[str, str]) -> Fcm | None:
    """Return the FCM identity from the service-account JSON, or None when no key is set.

    Raise PushConfigError when a value is not valid. The message holds no key value.
    """
    text = _read_secret(env, "SCOUT_FCM_SERVICE_ACCOUNT", DEFAULT_FCM_KEY_FILE)
    if not text:
        return None
    try:
        data = json.loads(text)
    except ValueError:
        raise PushConfigError("The FCM service-account file is not valid JSON.") from None
    if not isinstance(data, dict) or data.get("type") != "service_account":
        raise PushConfigError('The FCM key file must be a service-account key (type "service_account").')
    project_id, email = data.get("project_id"), data.get("client_email")
    if not isinstance(project_id, str) or _PROJECT_ID.fullmatch(project_id) is None:
        raise PushConfigError("The FCM service-account file has no valid project_id.")
    if not isinstance(email, str) or _CLIENT_EMAIL.fullmatch(email) is None:
        raise PushConfigError("The FCM service-account file has no valid client_email.")
    # The worker sends the assertion only to the Google token host. The file cannot name an other host.
    if data.get("token_uri", GOOGLE_TOKEN_URL) != GOOGLE_TOKEN_URL:
        raise PushConfigError(f"The token_uri of the FCM service-account file must be {GOOGLE_TOKEN_URL}.")
    pem = data.get("private_key")
    try:
        if not isinstance(pem, str):
            raise ValueError
        key = serialization.load_pem_private_key(pem.encode("ascii"), password=None)
    except (ValueError, TypeError, UnicodeEncodeError):
        raise PushConfigError(
            "The private_key of the FCM service-account file is not a valid PEM key."
        ) from None
    if not isinstance(key, rsa.RSAPrivateKey) or key.key_size < 2048:
        raise PushConfigError("The private_key of the FCM service-account file must be an RSA key.")
    key_id = data.get("private_key_id")
    key_id = key_id if isinstance(key_id, str) and _KEY_ID.fullmatch(key_id) else None
    return Fcm(private_key=key, client_email=email, project_id=project_id, private_key_id=key_id)


def _content(response: Any) -> bytes:
    content = getattr(response, "content", b"")
    return content if isinstance(content, bytes | bytearray) else b""


@dataclass
class FcmSender:
    """Sends the push rows of the Android app targets."""

    fcm: Fcm
    provider_key: str = FCM_PROVIDER
    platforms: tuple[str, ...] = ("android",)
    denied_is_target_fault: bool = False

    async def _token(self, egress: EgressClient) -> str | Verdict:
        """Return the access token. Ask the Google token host when the worker has none."""
        token = self.fcm.access_token()
        if token is not None:
            return token
        form = urlencode(
            {"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": self.fcm.assertion()}
        )
        response = await egress.request(
            "POST",
            GOOGLE_TOKEN_URL,
            provider_key=self.provider_key,
            run_id=None,
            headers=[("content-type", "application/x-www-form-urlencoded"), ("accept", "application/json")],
            content=form.encode("ascii"),
            timeout_s=REQUEST_TIMEOUT_S,
            max_bytes=FCM_MAX_RESPONSE_BYTES,
        )
        status = int(response.status_code)
        if status >= 500 or status == 429:
            return Verdict("retry", f"HTTP {status} from the Google token host.", status)
        if not 200 <= status < 300:
            log.error(
                "The Google token host refused the FCM service account (HTTP %s). Check the key file "
                "fcm_service_account and the clock of the server. "
                "The worker sends no FCM push until the next try.",
                status,
            )
            return Verdict(
                "provider_auth", f"HTTP {status}. The Google token host refused the service account.", status
            )
        try:
            self.fcm.store_token(_json(_content(response)))
        except PushConfigError as exc:
            log.error("The worker cannot use the answer of the Google token host. %s", exc)
            return Verdict("provider_auth", str(exc), status)
        token = self.fcm.access_token()
        if token is None:
            return Verdict("retry", "The access token of the Google token host is too short-lived.", status)
        return token

    async def deliver(
        self, egress: EgressClient, target: Mapping[str, Any], message: Mapping[str, Any]
    ) -> Verdict:
        device_token = str(target["endpoint"])
        if not valid_device_token("android", device_token):
            return Verdict("gone", "The FCM device token is not valid.")
        token = await self._token(egress)
        if isinstance(token, Verdict):
            return token
        response = await egress.request(
            "POST",
            self.fcm.send_url,
            provider_key=self.provider_key,
            run_id=None,
            headers=[("authorization", f"Bearer {token}"), ("content-type", "application/json")],
            content=json.dumps(fcm_body(message, device_token), separators=(",", ":")).encode("utf-8"),
            timeout_s=REQUEST_TIMEOUT_S,
            max_bytes=FCM_MAX_RESPONSE_BYTES,
        )
        verdict = fcm_verdict(int(response.status_code), _content(response))
        if verdict.kind == "provider_auth":
            self.fcm.reset_token()
            log.error(
                "FCM refused the access token or the project of the worker (%s). Check that the service "
                "account can use Firebase Cloud Messaging. Check that the service account and the file "
                "google-services.json of the app are from the same Firebase project. "
                "The worker sends no FCM push until the next try.",
                verdict.error,
            )
        return verdict


def load_senders(env: Mapping[str, str]) -> tuple[ApnsSender | FcmSender, ...]:
    """Return the native senders that have a valid key. A bad setting stops only its sender."""
    senders: list[ApnsSender | FcmSender] = []
    try:
        apns = load_apns(env)
        if apns is not None:
            senders.append(ApnsSender(apns))
    except PushConfigError as exc:
        log.error("The worker sends no APNs push. %s", exc)
    try:
        fcm = load_fcm(env)
        if fcm is not None:
            senders.append(FcmSender(fcm))
    except PushConfigError as exc:
        log.error("The worker sends no FCM push. %s", exc)
    return tuple(senders)
