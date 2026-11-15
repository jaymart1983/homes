"""Shared rules for the agent tools (design/subsystem-ai-agents.md sections 4.3 and 10).

This module uses only the standard library. The scripts in tools/ import it.
Each outbound request of the tools goes through http_get(). It refuses redirects.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

# Hosts that the tools can contact.
APP_HOST = "app.scoutguide.net"
PHOTO_HOST = "img.scoutguide.net"
# Photo path P-B only (design section 4.3). The script needs the --p-b flag for this host.
PB_HOST = "ssl.cdn-redfin.com"

# Listing portals and their image hosts. Each subdomain is also a portal host.
PORTAL_DOMAINS = (
    "redfin.com",
    "cdn-redfin.com",
    "zillow.com",
    "zillowstatic.com",
    "realtor.com",
    "rdcpix.com",
    "homes.com",
    "trulia.com",
)

CONTRACT_VERSION = 1
MANIFEST_PATH_RE = re.compile(r"^/agent/m/[A-Za-z0-9_-]{20,200}$")
PHOTO_KEY_RE = re.compile(r"^[A-Za-z0-9-]{1,40}_[0-9]{1,4}_[0-9]{1,4}$")
# Same rule as the photo Worker (scout/ops/cloudflare/img-proxy/lib/route.js).
SOURCE_PATH_RE = re.compile(r"^/photo(?:/[A-Za-z0-9._~-]+)+$")
PROXY_PATH_RE = re.compile(r"^/r/(m|l)(/photo(?:/[A-Za-z0-9._~-]+)+)$")
MAX_SOURCE_PATH = 300

# Design values of section 4.3 and 6.3.
DOWNLOAD_WORKERS = 4
REQUEST_TIMEOUT_S = 20.0
PHOTO_DEADLINE_S = 9 * 60
MAX_PHOTO_BYTES = 8 * 1024 * 1024
MAX_MANIFEST_BYTES = 4 * 1024 * 1024
USER_AGENT = "scout-agent-tools/1"

IMAGE_TYPES = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
}


class RefusedError(Exception):
    """The tools refuse a URL, a host or an input."""


class DownloadError(Exception):
    """A download did not give a usable result."""


@dataclass(frozen=True)
class Response:
    status: int
    content_type: str
    body: bytes


# A fetcher takes (url, timeout_s, max_bytes, deadline) and gives a Response.
# The deadline is a time.monotonic() value or None. Tests replace the fetcher with a fake.
Fetcher = Callable[[str, float, int, "float | None"], Response]


def _host(parsed: urllib.parse.SplitResult) -> str:
    host = (parsed.hostname or "").lower()
    return host[:-1] if host.endswith(".") else host


def is_portal_host(host: str) -> bool:
    """Return True when the host is a listing portal, a portal image host or a subdomain of one."""
    host = host.lower().rstrip(".")
    return any(host == d or host.endswith("." + d) for d in PORTAL_DOMAINS)


def _split_https(url: str) -> urllib.parse.SplitResult:
    if not isinstance(url, str) or len(url) > 2000 or any(c.isspace() for c in url):
        raise RefusedError("The URL is not a single https URL.")
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https":
        raise RefusedError("The URL does not use https.")
    if parsed.username is not None or parsed.password is not None:
        raise RefusedError("The URL has user information.")
    try:
        port = parsed.port
    except ValueError as exc:
        raise RefusedError("The URL has a bad port.") from exc
    if port not in (None, 443):
        raise RefusedError("The URL uses a port other than 443.")
    return parsed


def check_manifest_url(url: str) -> str:
    """Return the URL when it is a Scout manifest URL. Raise RefusedError for each other URL."""
    parsed = _split_https(url)
    if _host(parsed) != APP_HOST:
        raise RefusedError(f"The manifest host must be {APP_HOST}.")
    if parsed.query or parsed.fragment or not MANIFEST_PATH_RE.match(parsed.path):
        raise RefusedError("The manifest URL must have the form https://app.scoutguide.net/agent/m/<token>.")
    return url


def check_photo_url(url: str, p_b: bool = False) -> str:
    """Return the URL to download for one manifest photo URL.

    The manifest URL must be on img.scoutguide.net with the path /r/<m|l>/photo/...
    With p_b = True (photo path P-B), the result is the source URL on ssl.cdn-redfin.com.
    The function never gives a URL on another host.
    """
    parsed = _split_https(url)
    host = _host(parsed)
    if host != PHOTO_HOST:
        raise RefusedError(f"The photo host must be {PHOTO_HOST}. The tools refuse the host.")
    match = PROXY_PATH_RE.match(parsed.path)
    if not match:
        raise RefusedError("The photo URL path must start with /r/m/photo/ or /r/l/photo/.")
    if not p_b:
        return url
    source_path = match.group(2)
    if len(source_path) > MAX_SOURCE_PATH or not SOURCE_PATH_RE.match(source_path):
        raise RefusedError("The photo source path is not safe.")
    if any(seg in (".", "..") for seg in source_path.split("/")):
        raise RefusedError("The photo source path is not safe.")
    return f"https://{PB_HOST}{source_path}"


def check_fetch_host(url: str, p_b: bool = False) -> None:
    """Refuse each URL that is not on img.scoutguide.net, or on ssl.cdn-redfin.com with the P-B flag."""
    parsed = _split_https(url)
    host = _host(parsed)
    if host == PHOTO_HOST:
        return
    if host == PB_HOST and p_b:
        return
    raise RefusedError("The tools download photos only from img.scoutguide.net.")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        raise DownloadError(f"The server sent a redirect (HTTP {code}). The tools do not follow redirects.")


_OPENER = urllib.request.build_opener(_NoRedirect())


def http_get(url: str, timeout_s: float, max_bytes: int, deadline: float | None = None) -> Response:
    """Send one GET request and give the response. Refuse a redirect and a body over max_bytes."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})  # noqa: S310
    started = time.monotonic()
    try:
        with _OPENER.open(request, timeout=timeout_s) as resp:  # noqa: S310 - the caller checks the host
            status = resp.status
            content_type = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            chunks: list[bytes] = []
            size = 0
            while True:
                now = time.monotonic()
                if now - started > timeout_s or (deadline is not None and now > deadline):
                    raise DownloadError("The download took too long.")
                chunk = resp.read(65536)
                if not chunk:
                    break
                size += len(chunk)
                if size > max_bytes:
                    raise DownloadError("The response is too large.")
                chunks.append(chunk)
            return Response(status, content_type, b"".join(chunks))
    except urllib.error.HTTPError as exc:
        return Response(exc.code, "", b"")
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise DownloadError(f"The request failed: {type(exc).__name__}.") from exc


def image_extension(content_type: str, body: bytes) -> str | None:
    """Give the file extension of an image body, or None when the body is not a known image."""
    if body.startswith(b"\xff\xd8\xff"):
        kind = "image/jpeg"
    elif body.startswith(b"\x89PNG\r\n\x1a\n"):
        kind = "image/png"
    elif body[:4] == b"RIFF" and body[8:12] == b"WEBP":
        kind = "image/webp"
    elif body[:6] in (b"GIF87a", b"GIF89a"):
        kind = "image/gif"
    else:
        return None
    if content_type and content_type != kind and content_type not in ("application/octet-stream",):
        return None
    return IMAGE_TYPES[kind]


def write_json(path: Path, data: object) -> None:
    """Write JSON to a temporary file, then rename it. A reader never sees a partial file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False, sort_keys=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def read_json(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def listing_dir(work: Path, listing_id: int) -> Path:
    """Give the work folder of one listing. The ID must be a positive integer."""
    if not isinstance(listing_id, int) or isinstance(listing_id, bool) or listing_id < 1:
        raise RefusedError("A listing ID must be a positive integer.")
    return work / str(listing_id)


def photo_stem(seq: int, photo_key: str) -> str:
    """Give the file name stem of a photo. The seq and the key are checked first."""
    if not isinstance(seq, int) or isinstance(seq, bool) or not 0 <= seq <= 999:
        raise RefusedError("A photo seq must be an integer from 0 to 999.")
    if not isinstance(photo_key, str) or not PHOTO_KEY_RE.match(photo_key):
        raise RefusedError("A photo key does not have the form <mlsId>_<n>_<version>.")
    return f"{seq:03d}_{photo_key}"


def parse_photo_stem(name: str) -> tuple[int, str] | None:
    """Give (seq, photo_key) from a photo file name, or None when the name is not a photo name."""
    stem = name.rsplit(".", 1)[0]
    seq_text, _, key = stem.partition("_")
    if not seq_text.isdigit() or len(seq_text) != 3 or not PHOTO_KEY_RE.match(key):
        return None
    return int(seq_text), key


def agent_model(repo: Path, agent_name: str) -> str:
    """Give the model field of a subagent file in .claude/agents/."""
    text = (repo / ".claude" / "agents" / f"{agent_name}.md").read_text(encoding="utf-8")
    if not text.startswith("---\n"):
        raise RefusedError(f"The subagent file {agent_name}.md has no front matter.")
    front = text.split("\n---", 1)[0]
    for line in front.splitlines()[1:]:
        key, _, value = line.partition(":")
        if key.strip() == "model":
            return value.strip()
    raise RefusedError(f"The subagent file {agent_name}.md has no model field.")


REPO_DIR = Path(__file__).resolve().parents[1]
