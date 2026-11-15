"""Transport for the JMAP API of the Stalwart mail server (work package M5a).

Design: subsystem-mail.md sections 8 and 9.2. The app container calls Stalwart through JMAP on the
internal Docker network mail-app. That network has no internet route. The fixed address of Stalwart on it
is 172.30.240.2 (scout/ops/mail/stalwart/README.md, "Fixed addresses").

This is not an internet request, so the provider allowlist and the request ledger of http.py do not apply.
This module has its own narrow rules instead. The transport refuses the endpoint before any connection
when one of these conditions is true:
1. The scheme is not http or https, or the URL has a user name, a password, a query or a fragment.
2. The host is not an IP address. A name needs a DNS query, and DNS could point it to the internet.
3. The address is not private (RFC 1918, unique local IPv6 or loopback). A link-local address (for
   example the cloud metadata address 169.254.169.254), a multicast address and 0.0.0.0 are refused.

Other rules:
- The transport sends only POST to the configured API URL, GET to the session URL of the same server and
  POST to the upload path /jmap/upload/<account id>/ of the same server (work package M7a).
  The upload path comes from this module, not from the session object of the server.
  GET to the download path /jmap/download/<account id>/<blob id>/blob of the same server (work package M6).
  The account ID and the blob ID must have the JMAP Id form. No value from a message goes into the URL.
- It follows no redirect, sends no cookie, reads no proxy variable and stores no response header.
- It allows at most 4 requests at the same time for each key (the Stalwart default for each account).
- It refuses a request body above 10 MB (the Stalwart default) and stops a response read at 16 MB.
- It refuses an upload above 18 MiB. The compose limit of scout.mail.compose is below this value.
  Only the Held import of the ingest job (work package M3) gives a larger limit: MAX_IMPORT_UPLOAD_BYTES.
  No caller can give a limit above that value.
- The API key goes only into the Authorization header. No log line, no error and no repr holds the key,
  a URL path, a header or a body.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import logging
import re
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

log = logging.getLogger("scout.egress.mail_jmap")

DEFAULT_API_URL = "http://172.30.240.2:8080/jmap/"
SESSION_PATH = "/jmap/session"
MAX_REQUEST_BYTES = 10 * 1024 * 1024
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
UPLOAD_PATH = "/jmap/upload/{account}/"
MAX_UPLOAD_BYTES = 18 * 1024 * 1024
# The Held import of the ingest job uploads one complete inbound message. Cloudflare accepts 25 MiB.
# The margin holds the two headers that the job adds.
MAX_IMPORT_UPLOAD_BYTES = 26 * 1024 * 1024 + 64 * 1024
UPLOAD_TIMEOUT_S = 120.0
DOWNLOAD_PATH = "/jmap/download/{account}/{blob}/blob"
# Cloudflare accepts an inbound message of 25 MiB at most. One part cannot be larger.
MAX_DOWNLOAD_BYTES = 26 * 1024 * 1024
MAX_CONCURRENT_PER_KEY = 4
DEFAULT_TIMEOUT_S = 20.0
# A Stalwart API key has the form "API_" plus base64url text. Accept each printable token form.
# CR, LF, space and other control characters are refused, so the key cannot change the header block.
_KEY_RE = re.compile(r"^[A-Za-z0-9._~+/=-]{8,1024}$")
# The JMAP Id syntax (RFC 8620 section 1.2). The account ID goes into the upload path.
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,255}$")
# A media type with no parameter, for example "application/pdf".
_TYPE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]{0,126}/[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]{0,126}$")


class MailJmapError(RuntimeError):
    """Base error of the JMAP transport. The text holds no key, no URL path and no body."""


class MailEndpointRefused(MailJmapError):
    """The configured endpoint breaks a transport rule. No connection was opened."""


class MailUnavailable(MailJmapError):
    """The mail server did not answer, answered too late, or answered with a server error."""


class MailAuthFailed(MailJmapError):
    """The mail server refused the API key (HTTP 401 or 403)."""


class MailRequestRefused(MailJmapError):
    """The mail server refused the request (HTTP 4xx other than 401 and 403), or the request is too large."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


def check_endpoint(url: str) -> str:
    """Return the API URL in normal form. Raise MailEndpointRefused when it breaks a rule."""
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:
        raise MailEndpointRefused("The JMAP URL is not a valid URL.") from None
    if parts.scheme not in {"http", "https"}:
        raise MailEndpointRefused("The JMAP URL must use http or https.")
    if parts.username is not None or parts.password is not None:
        raise MailEndpointRefused("The JMAP URL must not hold a user name or a password.")
    if parts.query or parts.fragment:
        raise MailEndpointRefused("The JMAP URL must not hold a query or a fragment.")
    host = parts.hostname or ""
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        raise MailEndpointRefused(
            "The JMAP host must be an IP address on a private network, for example 172.30.240.2."
        ) from None
    if (
        address.is_link_local
        or address.is_multicast
        or address.is_unspecified
        or not (address.is_private or address.is_loopback)
    ):
        raise MailEndpointRefused("The JMAP host must be a private or loopback address.")
    path = parts.path or "/"
    netloc = f"[{address}]" if address.version == 6 else str(address)
    if port is not None:
        netloc += f":{port}"
    return urlunsplit((parts.scheme, netloc, path, "", ""))


def check_key(key: str) -> None:
    """Raise MailAuthFailed when the key text cannot be a valid API key. The error does not show the key."""
    if not isinstance(key, str) or not _KEY_RE.fullmatch(key):
        raise MailAuthFailed("The stored JMAP key has a form that is not valid.")


def key_fingerprint(key: str) -> str:
    """Return a short hash of the key for the concurrency gate. The hash does not show the key."""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


class JmapTransport:
    """Send JMAP requests to one Stalwart server on a private network."""

    def __init__(
        self,
        api_url: str = DEFAULT_API_URL,
        *,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        max_response_bytes: int = MAX_RESPONSE_BYTES,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.api_url = check_endpoint(api_url)
        parts = urlsplit(self.api_url)
        self.session_url = urlunsplit((parts.scheme, parts.netloc, SESSION_PATH, "", ""))
        self._timeout = httpx.Timeout(timeout_s)
        self._max_response = max_response_bytes
        self._transport = transport
        self._gates: dict[str, asyncio.Semaphore] = {}  # gate name -> semaphore

    def __repr__(self) -> str:
        return f"JmapTransport(host={urlsplit(self.api_url).netloc!r})"

    def _gate(self, key: str) -> asyncio.Semaphore:
        # A semaphore belongs to one event loop. The gate name holds the loop, so a second loop (a test or
        # a command) gets its own gate.
        fp = f"{id(asyncio.get_running_loop())}:{key_fingerprint(key)}"
        gate = self._gates.get(fp)
        if gate is None:
            if len(self._gates) > 256:
                self._gates.clear()
            gate = asyncio.Semaphore(MAX_CONCURRENT_PER_KEY)
            self._gates[fp] = gate
        return gate

    async def post(self, key: str, payload: dict[str, Any]) -> dict[str, Any]:
        """POST one JMAP request object. Return the decoded response object."""
        body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        if len(body) > MAX_REQUEST_BYTES:
            raise MailRequestRefused("The JMAP request is larger than 10 MB. The request did not leave.")
        return await self._send("POST", self.api_url, key, body)

    async def session(self, key: str) -> dict[str, Any]:
        """GET the JMAP session object of the key."""
        return await self._send("GET", self.session_url, key, None)

    async def upload(
        self,
        key: str,
        account_id: str,
        content_type: str,
        data: bytes,
        *,
        max_bytes: int = MAX_UPLOAD_BYTES,
    ) -> dict[str, Any]:
        """POST one file to the upload path of the account. Return the answer (blobId, type, size).

        max_bytes: the size limit of this upload. The default is 18 MiB. The largest permitted value is
        MAX_IMPORT_UPLOAD_BYTES.
        """
        if not isinstance(account_id, str) or not _ID_RE.fullmatch(account_id):
            raise MailRequestRefused(
                "The JMAP account ID has a form that is not valid. The upload did not leave."
            )
        if not 0 < max_bytes <= MAX_IMPORT_UPLOAD_BYTES:
            raise MailRequestRefused("The upload limit is not valid. The upload did not leave.")
        if len(data) > max_bytes:
            raise MailRequestRefused(
                f"The upload is larger than {max_bytes // (1024 * 1024)} MiB. The upload did not leave."
            )
        if not isinstance(content_type, str) or not _TYPE_RE.fullmatch(content_type):
            content_type = "application/octet-stream"
        parts = urlsplit(self.api_url)
        url = urlunsplit((parts.scheme, parts.netloc, UPLOAD_PATH.format(account=account_id), "", ""))
        return await self._send(
            "POST", url, key, data, content_type=content_type, timeout=httpx.Timeout(UPLOAD_TIMEOUT_S)
        )

    async def download(
        self, key: str, account_id: str, blob_id: str, *, max_bytes: int = MAX_DOWNLOAD_BYTES
    ) -> AsyncIterator[bytes]:
        """GET one blob of the account. Give the bytes in chunks.

        The first chunk comes only after the server answered with HTTP 200. An error before that point
        raises the same errors as post(). The read stops with MailUnavailable above max_bytes.
        """
        check_key(key)
        if not (
            isinstance(account_id, str)
            and _ID_RE.fullmatch(account_id)
            and isinstance(blob_id, str)
            and _ID_RE.fullmatch(blob_id)
        ):
            raise MailRequestRefused("The blob ID has a form that is not valid. The request did not leave.")
        parts = urlsplit(self.api_url)
        path = DOWNLOAD_PATH.format(account=account_id, blob=blob_id)
        url = urlunsplit((parts.scheme, parts.netloc, path, "", ""))
        headers = {"Authorization": f"Bearer {key}", "Accept": "*/*"}
        async with self._gate(key):
            try:
                async with (
                    httpx.AsyncClient(
                        transport=self._transport,
                        timeout=httpx.Timeout(UPLOAD_TIMEOUT_S),
                        follow_redirects=False,
                        trust_env=False,
                    ) as client,
                    client.stream("GET", url, headers=headers) as response,
                ):
                    code = response.status_code
                    if code in (401, 403):
                        raise MailAuthFailed(f"The mail server refused the API key (HTTP {code}).")
                    if code == 404:
                        raise MailRequestRefused("The mail server has no blob with this ID.", 404)
                    if code != 200:
                        raise MailUnavailable(f"The mail server did not send the blob (HTTP {code}).")
                    total = 0
                    async for chunk in response.aiter_bytes():
                        total += len(chunk)
                        if total > max_bytes:
                            raise MailUnavailable("The blob is larger than the limit. The read stopped.")
                        yield chunk
            except httpx.TimeoutException:
                raise MailUnavailable("The mail server did not answer in time.") from None
            except httpx.HTTPError as exc:
                raise MailUnavailable(f"The mail server cannot be reached ({type(exc).__name__}).") from None

    async def _send(
        self,
        method: str,
        url: str,
        key: str,
        body: bytes | None,
        *,
        content_type: str = "application/json",
        timeout: httpx.Timeout | None = None,
    ) -> dict[str, Any]:
        check_key(key)
        headers = {"Authorization": f"Bearer {key}", "Accept": "application/json"}
        if body is not None:
            headers["Content-Type"] = content_type
        async with self._gate(key):
            try:
                async with (
                    httpx.AsyncClient(
                        transport=self._transport,
                        timeout=timeout or self._timeout,
                        follow_redirects=False,
                        trust_env=False,
                    ) as client,
                    client.stream(method, url, headers=headers, content=body) as response,
                ):
                    status_code = response.status_code
                    data = bytearray()
                    async for chunk in response.aiter_bytes():
                        data.extend(chunk)
                        if len(data) > self._max_response:
                            raise MailUnavailable(
                                "The JMAP response is larger than the limit. The read stopped."
                            )
            except httpx.TimeoutException:
                raise MailUnavailable("The mail server did not answer in time.") from None
            except httpx.HTTPError as exc:
                raise MailUnavailable(f"The mail server cannot be reached ({type(exc).__name__}).") from None
        if status_code in (401, 403):
            raise MailAuthFailed(f"The mail server refused the API key (HTTP {status_code}).")
        if 300 <= status_code < 400:
            raise MailUnavailable(
                f"The mail server sent a redirect (HTTP {status_code}). The app follows none."
            )
        if status_code >= 500:
            raise MailUnavailable(f"The mail server sent a server error (HTTP {status_code}).")
        if status_code >= 400:
            raise MailRequestRefused(
                f"The mail server refused the request (HTTP {status_code}).", status_code
            )
        try:
            decoded = json.loads(bytes(data))
        except ValueError:
            raise MailUnavailable("The mail server sent a response that is not JSON.") from None
        if not isinstance(decoded, dict):
            raise MailUnavailable("The mail server sent a JSON value that is not an object.")
        return decoded
