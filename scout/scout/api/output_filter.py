"""Output filter for portal image URLs (PLAN.md section 6.3 E-8, subsystem-listings.md 6.6 P7 and P8).

No API response, MCP result, mail template or push payload can hold a portal image URL.

A text holds a portal image URL when one of these conditions is true:
1. It names a portal image host (for example ssl.cdn-redfin.com or photos.zillowstatic.com).
   The form does not matter: with a scheme, with //, with no scheme, with JSON escapes or percent-encoded.
2. It names a portal host (for example www.redfin.com) and the path has an image file extension,
   /photo/, /photos/ or /image/.

The filter has three modes:
- scrub: replace each portal image URL with REPLACEMENT. With a signer, a URL on ssl.cdn-redfin.com goes
  to the signer first. The signer returns a signed proxy URL, or None. None gives REPLACEMENT.
  Only a caller that applied listings.detail_filter to the listing can give a signer.
- defang: the explorer form (E-9). The explorer shows the stored text, but never as a URL.
  The filter writes "hxxp" for "http" and "[.]" for the last dot of the host.
- find: return the portal image URLs in a value. The guards and the tests use it.

A portal page URL (for example a Redfin listing page) stays as plain text. The web app shows it as text.

OutputGuardMiddleware is the last guard for each /api/ response. Each route filters its own output.
The middleware finds a route that does not, removes the URL and logs a warning.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from typing import Any
from urllib.parse import unquote

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from scout.egress.deny import DENIED_DOMAINS, PORTAL_IMAGE_DOMAINS

log = logging.getLogger("scout.output_filter")

REPLACEMENT = "[portal image URL removed]"
SIGNABLE_HOST = "ssl.cdn-redfin.com"

Signer = Callable[[str], str | None]

# Each portal host and each portal image host. The deny list in scout.egress.deny is the source.
_ALL_DOMAINS = sorted(DENIED_DOMAINS | PORTAL_IMAGE_DOMAINS, key=len, reverse=True)

# One token: an optional scheme, an optional //, a portal host and the rest of the URL.
# - The host must not follow a letter, a digit, a dot or a hyphen. Exception: an encoded "/", ":" or "@".
# - The host must not continue with more name characters (for example redfin.com.example.org).
# - The rest can hold "\/" (a JSON escape). It stops at space, quotes, brackets, a comma or a backslash.
_TOKEN_RE = re.compile(
    r"(?i)"
    r"(?P<prefix>(?:[a-z][a-z0-9+.-]{0,15}:|[a-z][a-z0-9+.-]{0,15}%3a)?(?:\\?/\\?/|%2f%2f)?"
    r"(?:[^\s/@\"'<>]{1,64}@)?)"
    r"(?:(?<![a-z0-9.\-])|(?<=%2f)|(?<=%3a)|(?<=%40))"
    r"(?P<host>(?:[a-z0-9-]{1,63}\.)*(?:" + "|".join(re.escape(d) for d in _ALL_DOMAINS) + r"))"
    r"(?![a-z0-9-]|\.[a-z0-9])"
    r"(?P<rest>(?::[0-9]{1,5})?(?:(?:/|\\/|%2f|\?|#)(?:[^\s\"'<>(){}\[\]\\,`^|]|\\/)*)?)"
)
_IMAGE_PATH_RE = re.compile(
    r"(?i)(\.(?:jpe?g|png|gif|webp|avif|bmp|heic|tiff?|svg)(?:$|[?#&;])|/photos?/|/image/|/images/)"
)
_TRAILING = ".;:!?"
_FAST_MARKERS = tuple(d.encode() for d in _ALL_DOMAINS)


_MAX_LABELS = max(d.count(".") + 1 for d in _ALL_DOMAINS)


def _in_domains(host: str, domains: frozenset[str]) -> bool:
    """Return True when the host is one of the domains or a subdomain of one.

    The check reads only the last labels of the host. A very long host text then costs no extra time.
    """
    labels = host.lower().rstrip(".").rsplit(".", _MAX_LABELS)
    return any(".".join(labels[i:]) in domains for i in range(len(labels)))


def _is_image_token(host: str, rest: str) -> bool:
    """Return True when the host and the rest of a portal token make a portal image URL."""
    if _in_domains(host, PORTAL_IMAGE_DOMAINS):
        return True
    path = unquote(rest.replace("\\/", "/"))
    return bool(_IMAGE_PATH_RE.search(path))


def _split_trailing(token: str) -> tuple[str, str]:
    """Split sentence punctuation from the end of a token."""
    end = len(token)
    while end > 0 and token[end - 1] in _TRAILING:
        end -= 1
    return token[:end], token[end:]


def _image_matches(text: str) -> list[re.Match[str]]:
    if not text or "." not in text:
        return []
    return [m for m in _TOKEN_RE.finditer(text) if _is_image_token(m.group("host"), m.group("rest"))]


def is_portal_image_url(url: str) -> bool:
    """Return True when the text holds a portal image URL."""
    return bool(_image_matches(url))


def portal_image_urls(text: str) -> list[str]:
    """Return each portal image URL in one text."""
    return [_split_trailing(m.group(0))[0] for m in _image_matches(text)]


def scrub_text(value: str, signer: Signer | None = None) -> str:
    """Replace each portal image URL in the text. See the module text for the signer rule."""
    if not value or "." not in value:
        return value

    def replace(m: re.Match[str]) -> str:
        if not _is_image_token(m.group("host"), m.group("rest")):
            return m.group(0)
        token, tail = _split_trailing(m.group(0))
        if signer is not None and m.group("host").lower() == SIGNABLE_HOST:
            signed = signer(token)
            if signed:
                return signed + tail
        return REPLACEMENT + tail

    return _TOKEN_RE.sub(replace, value)


def defang_text(value: str) -> str:
    """Return the explorer form of the text. Each portal image URL stays readable but is not a URL."""
    if not value or "." not in value:
        return value

    def replace(m: re.Match[str]) -> str:
        if not _is_image_token(m.group("host"), m.group("rest")):
            return m.group(0)
        prefix = re.sub(r"(?i)^http", lambda h: "hxxp" if h.group(0).islower() else "HXXP", m.group("prefix"))
        host = m.group("host")
        dot = host.rfind(".")
        return prefix + host[:dot] + "[.]" + host[dot + 1 :] + m.group("rest")

    return _TOKEN_RE.sub(replace, value)


def _walk(value: Any, fn: Callable[[str], str]) -> Any:
    if isinstance(value, str):
        return fn(value)
    if isinstance(value, dict):
        return {(fn(k) if isinstance(k, str) else k): _walk(v, fn) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_walk(v, fn) for v in value]
    return value


def scrub(value: Any, signer: Signer | None = None) -> Any:
    """Return a copy with each portal image URL replaced. Dicts, lists and tuples are walked. Keys too."""
    return _walk(value, lambda s: scrub_text(s, signer))


def defang(value: Any) -> Any:
    """Return a copy in the explorer form (E-9). Dicts, lists and tuples are walked. Keys too."""
    return _walk(value, defang_text)


def find_portal_image_urls(value: Any) -> list[str]:
    """Return each portal image URL in the value. Dicts, lists and tuples are walked. Keys too."""
    found: list[str] = []

    def collect(text: str) -> str:
        found.extend(portal_image_urls(text))
        return text

    _walk(value, collect)
    return found


def guard_payload(value: Any, *, channel: str) -> Any:
    """Return a copy of a push payload or a mail template value with no portal image URL.

    The push sender and the mail sender call this function on each payload before they send it.
    """
    found = find_portal_image_urls(value)
    if not found:
        return value
    log.warning(
        "The %s payload held %d portal image URLs. The guard removed them. Fix the caller.",
        channel,
        len(found),
    )
    return scrub(value)


# Middleware ---------------------------------------------------------------------------------------


def _filtered_type(content_type: str) -> bool:
    kind = content_type.split(";", 1)[0].strip().lower()
    return kind.startswith("text/") or kind == "application/json" or kind.endswith("+json")


def filter_body(body: bytes, content_type: str) -> bytes | None:
    """Return the body with each portal image URL removed. Return None when the body has none."""
    low = body.lower()
    if not any(marker in low for marker in _FAST_MARKERS):
        return None
    text = body.decode("utf-8", errors="replace")
    kind = content_type.split(";", 1)[0].strip().lower()
    if kind == "application/json" or kind.endswith("+json"):
        try:
            data = json.loads(text)
        except ValueError:
            data = None
        else:
            if not find_portal_image_urls(data):
                return None
            return json.dumps(scrub(data), separators=(",", ":"), ensure_ascii=False).encode()
    if not portal_image_urls(text):
        return None
    return scrub_text(text).encode()


class OutputGuardMiddleware:
    """Remove each portal image URL from each text or JSON response under /api/ (E-8, last guard)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope.get("path", "").startswith("/api/"):
            await self.app(scope, receive, send)
            return
        start: Message | None = None
        chunks: list[bytes] = []
        content_type = ""

        stream = False

        async def guarded_send(message: Message) -> None:
            nonlocal start, content_type, stream
            if message["type"] == "http.response.start":
                content_type = MutableHeaders(scope=message).get("content-type", "")
                stream = content_type.split(";", 1)[0].strip().lower() == "text/event-stream"
                if stream or not _filtered_type(content_type):
                    await send(message)
                    return
                start = message
                return
            if stream and message["type"] == "http.response.body":
                # An event stream cannot wait for its end. The guard filters each chunk.
                new_chunk = filter_body(message.get("body", b""), "text/plain")
                if new_chunk is not None:
                    log.warning(
                        "The output guard removed a portal image URL from the stream of %s. Fix the route.",
                        scope.get("path", ""),
                    )
                    message = {**message, "body": new_chunk}
                await send(message)
                return
            if message["type"] != "http.response.body" or start is None:
                await send(message)
                return
            chunks.append(message.get("body", b""))
            if message.get("more_body", False):
                return
            body = b"".join(chunks)
            new_body = filter_body(body, content_type)
            if new_body is not None:
                log.warning(
                    "The output guard removed a portal image URL from the response of %s. Fix the route.",
                    scope.get("path", ""),
                )
                headers = MutableHeaders(scope=start)
                headers["content-length"] = str(len(new_body))
                if "etag" in headers:
                    del headers["etag"]
                body = new_body
            await send(start)
            await send({"type": "http.response.body", "body": body, "more_body": False})

        await self.app(scope, receive, guarded_send)
