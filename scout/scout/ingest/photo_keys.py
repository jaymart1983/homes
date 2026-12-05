"""Stable photo keys and photo set hashes (work package AG-3, subsystem-ai-agents.md sections 6.2 and 6.5).

A Redfin photo URL ends in a file name such as genMid.2196291_11_4.jpg or 2196291_11_4.jpg.
The photo key is "<mlsId>_<n>_<version>" from that file name, for example 2196291_11_4.
The key does not change when the listing agent reorders the photos. AI findings refer to the key.

Rules:
- The parser reads text only. It never sends a request.
- A file name with no key gives None. The caller then stores no photo_key for the photo.
- The photo set hash is the SHA-256 of the sorted, unique members. The order of the photos does not change it.

The listing photo sink calls parse_photo_key() when it writes core.listing_photo.photo_key.
The pool builder (scout.jobs.agents_pool) fills a missing photo_key with the same function.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from urllib.parse import urlsplit

# Same form as the agent contract (contracts/agent/manifest.schema.json, $defs.photo_key).
PHOTO_KEY_RE = re.compile(r"^[A-Za-z0-9-]{1,40}_[0-9]{1,4}_[0-9]{1,4}$")
_EXTENSION_RE = re.compile(r"\.(?:jpe?g|png|webp|gif|avif)$", re.I)
# A member without a key gets this prefix. A prefix with a colon never matches PHOTO_KEY_RE.
FILE_PREFIX = "file:"
MAX_FILE_NAME = 200


def file_stem(url: str | None) -> str | None:
    """Return the last path segment of a URL (the file name), or None when the path ends in a slash."""
    if not url:
        return None
    path = urlsplit(url).path
    name = path.rsplit("/", 1)[-1]
    if not name or len(name) > MAX_FILE_NAME:
        return None
    return name


def parse_photo_key(url: str | None) -> str | None:
    """Return the photo key of a photo URL, or None when the file name holds no key.

    Examples: .../genMid.2196291_11_4.jpg and .../2196291_11_4.jpg both give 2196291_11_4.
    """
    name = file_stem(url)
    if name is None:
        return None
    stem = _EXTENSION_RE.sub("", name)
    # A size prefix such as "genMid." or "genIslnoResize." comes before the last dot.
    candidate = stem.rsplit(".", 1)[-1]
    return candidate if PHOTO_KEY_RE.fullmatch(candidate) else None


def photo_set_member(photo_key: str | None, url: str | None) -> str | None:
    """Return the member of one photo in the photo set: the stored key, the parsed key or the file name."""
    if photo_key:
        return photo_key
    parsed = parse_photo_key(url)
    if parsed is not None:
        return parsed
    name = file_stem(url)
    return FILE_PREFIX + name if name is not None else None


def photo_set_hash(members: Iterable[str]) -> str:
    """Return the hash of the sorted, unique photo set members (64 hexadecimal characters)."""
    text = "\n".join(sorted(set(members)))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
