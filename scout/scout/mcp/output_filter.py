"""Output filter for MCP tool results (PLAN.md sections 6.3 E-8 and 7.5, subsystem-listings.md 6.6 P7).

Each MCP tool sends its result through filter_result() before the server returns it. The rules:
1. No result holds a portal image URL. This includes get_record, query_data and the row tools.
2. A result holds photo URLs only when the tool call asks for photos (include_photos).
   With no request, the filter removes the photo keys and replaces each proxy photo URL in text.
3. A result with photos holds MAX_PHOTOS or fewer in each photo list.
4. Photo URLs are signed proxy URLs only. listing_photo_links() makes them with the detail filter of L10.
   A listing that fails listings.detail_filter gets no photo URL.
5. check_clean() is the last check. It refuses a result that still names a portal image host.
   The tool then returns an error, not the result.

MCP results go to the servers of the AI vendor. A proxy URL works for anyone who has it, until its expiry.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

from scout.api import photos
from scout.api.output_filter import find_portal_image_urls, scrub
from scout.egress.deny import PORTAL_IMAGE_DOMAINS

MAX_PHOTOS = 6
PHOTO_OMITTED = "[photo URL omitted]"

# Keys that hold photo data in a record. The filter removes them when the call does not ask for photos.
PHOTO_KEYS = frozenset({"photos", "photo", "cover_photo", "photo_urls"})
# Keys that hold a list of photos. The filter keeps MAX_PHOTOS or fewer items.
PHOTO_LIST_KEYS = frozenset({"photos", "photo_urls"})


class OutputFilterError(RuntimeError):
    """The result still holds a portal image URL after the filter. The tool must not return it."""


def _proxy_url_re(origin: str) -> re.Pattern[str]:
    return re.compile(re.escape(origin.rstrip("/")) + r"/[^\s\"'<>()\[\]{}]*", re.IGNORECASE)


def _strip_photos(value: Any, proxy_re: re.Pattern[str]) -> Any:
    if isinstance(value, str):
        return proxy_re.sub(PHOTO_OMITTED, value)
    if isinstance(value, dict):
        return {k: _strip_photos(v, proxy_re) for k, v in value.items() if k not in PHOTO_KEYS}
    if isinstance(value, (list, tuple)):
        return [_strip_photos(v, proxy_re) for v in value]
    return value


def _limit_photos(value: Any) -> Any:
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if k in PHOTO_LIST_KEYS and isinstance(v, (list, tuple)):
                out[k] = [_limit_photos(x) for x in list(v)[:MAX_PHOTOS]]
            else:
                out[k] = _limit_photos(v)
        return out
    if isinstance(value, (list, tuple)):
        return [_limit_photos(v) for v in value]
    return value


def check_clean(result: Any) -> None:
    """Raise OutputFilterError when the result names a portal image host in any form."""
    if find_portal_image_urls(result):
        raise OutputFilterError("The MCP result holds a portal image URL. The tool does not return it.")
    text = json.dumps(result, ensure_ascii=False, default=str).lower()
    if any(domain in text for domain in PORTAL_IMAGE_DOMAINS):
        raise OutputFilterError("The MCP result names a portal image host. The tool does not return it.")


def filter_result(
    result: Any, *, include_photos: bool = False, proxy_origin: str = photos.DEFAULT_PROXY_ORIGIN
) -> Any:
    """Return a copy of an MCP tool result that obeys the rules of this module."""
    if include_photos:
        out = _limit_photos(result)
    else:
        out = _strip_photos(result, _proxy_url_re(proxy_origin))
    out = scrub(out)
    check_clean(out)
    return out


async def listing_photo_links(
    conn: Any, listing_id: int, config: photos.ProxyConfig, now: datetime, limit: int = MAX_PHOTOS
) -> dict | None:
    """Return the photo answer of one listing for an MCP result, with `limit` photos or fewer.

    The answer comes from scout.api.photos.listing_photos(). That function applies listings.detail_filter.
    Return None when the listing does not exist or is hidden.
    """
    answer = await photos.listing_photos(conn, listing_id, config, now)
    if answer is None:
        return None
    answer["photos"] = answer["photos"][: max(0, min(limit, MAX_PHOTOS))]
    return answer
