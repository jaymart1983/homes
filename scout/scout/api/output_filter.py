"""Output filter for portal image URLs (PLAN.md section 6.3, test E-8).

No API response can hold a portal image URL. The filter replaces each such URL in each string
value with a fixed text. A portal page URL (for example a Redfin listing page) stays as plain text,
because the explorer shows it as text with no link (E-9).

A URL is a portal image URL when one of these conditions is true:
1. The host is a portal image host (for example ssl.cdn-redfin.com or photos.zillowstatic.com).
2. The host is a portal host and the path ends with an image file extension or holds "/photo/".
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

from scout.egress.deny import DENIED_DOMAINS, PORTAL_IMAGE_DOMAINS, matches_domain

REPLACEMENT = "[portal image URL removed]"

# Match a URL with a scheme, or a host-relative URL that starts with //.
_URL_RE = re.compile(r"(?i)(?:https?:)?//[^\s\"'<>()\[\]{}\\,]+")
_IMAGE_PATH_RE = re.compile(r"(?i)(\.(?:jpe?g|png|gif|webp|avif|bmp|heic|tiff?)(?:$|[?#])|/photos?/|/image/)")


def is_portal_image_url(url: str) -> bool:
    """Return True when the URL points to a portal image."""
    text = url if "://" in url else "https:" + url if url.startswith("//") else "https://" + url
    try:
        parts = urlsplit(text)
    except ValueError:
        return False
    host = parts.hostname or ""
    if matches_domain(host, PORTAL_IMAGE_DOMAINS):
        return True
    if matches_domain(host, DENIED_DOMAINS):
        return bool(_IMAGE_PATH_RE.search(parts.path + ("?" + parts.query if parts.query else "")))
    return False


def scrub_text(value: str) -> str:
    """Replace each portal image URL in the text."""
    if "//" not in value:
        return value
    return _URL_RE.sub(lambda m: REPLACEMENT if is_portal_image_url(m.group(0)) else m.group(0), value)


def scrub(value: Any) -> Any:
    """Return a copy of the value with each portal image URL replaced. Lists and dicts are walked."""
    if isinstance(value, str):
        return scrub_text(value)
    if isinstance(value, dict):
        return {k: scrub(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [scrub(v) for v in value]
    return value
