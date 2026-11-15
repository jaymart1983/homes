"""One builder for each Scout deep link (PLAN.md section 7.5).

MCP results, push payloads, mail templates and chat chips get each Scout URL from this module.
Do not write a Scout URL by hand in another module. DL-01 checks this rule with a grep test.

URL forms. Each URL is on the public origin of the app (default https://app.scoutguide.net):
- /l/<listing id>, /l/<listing id>?view=photos (the photo gallery of the listing)
- /p/<place id>, /e/<event id>, /a/<area slug>
- /n/<note id> (a Scouting plan note), /s/<submission id> (a send_to_scout submission)
- /map?c=<lat>,<lon>,<zoom>&layers=<list>&sel=<type>:<id>
- /plan/journal, /plan/journal?entry=<journal entry id>, /plan/profile (JRN-02)
- /plan (the Scouting plan notes), /plan/threads/<thread id> (one chat thread, CH-8 and CH-10)

The functions do not read the database. The caller gives the id or the slug.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from urllib.parse import quote, urlencode, urlsplit

DEFAULT_ORIGIN = "https://app.scoutguide.net"

# Record types with a short path. The value is the path prefix.
RECORD_PATHS = {
    "listing": "/l/",
    "place": "/p/",
    "event": "/e/",
    "area": "/a/",
    "note": "/n/",
    "submission": "/s/",
}
# Record types that the map can select with sel=<type>:<id>.
MAP_SELECT_TYPES = frozenset({"listing", "place", "event", "area", "note", "news_item"})
MAP_LAYERS = frozenset({"listings", "places", "events", "notes", "areas", "clusters", "campgrounds"})

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}$")
_LAYER_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")


class LinkError(ValueError):
    """The link input is not valid. The builder makes no URL from it."""


def clean_origin(origin: str | None) -> str:
    """Return the origin with no slash at the end. Refuse an origin that is not http(s) with no path."""
    value = (origin or DEFAULT_ORIGIN).rstrip("/")
    parts = urlsplit(value)
    if parts.scheme not in ("https", "http") or not parts.netloc or parts.path or parts.query:
        raise LinkError("The origin must be an http or https origin with no path.")
    return value


def _positive_id(value: int | str) -> int:
    if isinstance(value, bool):
        raise LinkError("The record id must be a positive integer.")
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise LinkError("The record id must be a positive integer.") from None
    if number <= 0:
        raise LinkError("The record id must be a positive integer.")
    return number


def record_url(record_type: str, key: int | str, origin: str | None = None) -> str:
    """Return the Scout URL of one record. An area takes its slug. Each other type takes its id."""
    base = clean_origin(origin)
    if record_type == "area":
        slug = str(key)
        if not _SLUG_RE.fullmatch(slug):
            raise LinkError("The area slug is not valid.")
        return f"{base}/a/{slug}"
    if record_type == "news_item":
        # News has no short path in section 7.5. The map selects the item.
        return map_url(sel=("news_item", key), origin=base)
    prefix = RECORD_PATHS.get(record_type)
    if prefix is None:
        raise LinkError(f"The record type {record_type!r} has no Scout URL.")
    return f"{base}{prefix}{_positive_id(key)}"


def listing_url(listing_id: int, origin: str | None = None) -> str:
    """Return the URL of the listing view."""
    return record_url("listing", listing_id, origin)


def listing_gallery_url(listing_id: int, origin: str | None = None) -> str:
    """Return the URL of the photo gallery of one listing."""
    return f"{record_url('listing', listing_id, origin)}?view=photos"


def place_url(place_id: int, origin: str | None = None) -> str:
    return record_url("place", place_id, origin)


def event_url(event_id: int, origin: str | None = None) -> str:
    return record_url("event", event_id, origin)


def area_url(slug: str, origin: str | None = None) -> str:
    return record_url("area", slug, origin)


def note_url(note_id: int, origin: str | None = None) -> str:
    return record_url("note", note_id, origin)


def submission_url(submission_id: int, origin: str | None = None) -> str:
    return record_url("submission", submission_id, origin)


def home_url(origin: str | None = None) -> str:
    """Return the start page of the app."""
    return clean_origin(origin) + "/"


def feed_url(origin: str | None = None) -> str:
    """Return the URL of the Feed page (the new listings of the saved searches)."""
    return clean_origin(origin) + "/feed"


def journal_url(entry_id: int | None = None, origin: str | None = None) -> str:
    """Return the URL of Plan > Journal. With an entry id, the page opens at that entry."""
    base = clean_origin(origin) + "/plan/journal"
    return base if entry_id is None else f"{base}?entry={_positive_id(entry_id)}"


def profile_url(origin: str | None = None) -> str:
    """Return the URL of Plan > Profile (the preference profile)."""
    return clean_origin(origin) + "/plan/profile"


def plan_url(origin: str | None = None) -> str:
    """Return the URL of Plan > Notes (the Scouting plan)."""
    return clean_origin(origin) + "/plan"


def thread_url(thread_id: int, origin: str | None = None) -> str:
    """Return the URL of one chat thread in Plan > Threads (CH-10). The page opens at that thread."""
    return f"{clean_origin(origin)}/plan/threads/{_positive_id(thread_id)}"


def app_path(url: str) -> str:
    """Return the path and the query of a Scout URL from this module, for a push payload.

    A push payload holds an app path, not a full URL. The service worker opens the path on the app origin.
    """
    parts = urlsplit(url)
    if parts.scheme not in ("https", "http") or not parts.netloc:
        raise LinkError("The value is not a full Scout URL.")
    path = parts.path or "/"
    if not path.startswith("/") or path.startswith("//"):
        raise LinkError("The URL path is not an app path.")
    return path + (f"?{parts.query}" if parts.query else "")


def map_url(
    *,
    center: tuple[float, float] | None = None,
    zoom: float | None = None,
    layers: Iterable[str] = (),
    sel: tuple[str, int | str] | None = None,
    origin: str | None = None,
) -> str:
    """Return a map URL. center is (lat, lon). sel is (record type, id). Each part is optional."""
    base = clean_origin(origin)
    params: list[tuple[str, str]] = []
    if center is not None:
        lat, lon = float(center[0]), float(center[1])
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            raise LinkError("The map center is outside the valid latitude and longitude range.")
        z = 14.0 if zoom is None else float(zoom)
        if not 0.0 <= z <= 22.0:
            raise LinkError("The map zoom must be from 0 to 22.")
        params.append(("c", f"{lat:.5f},{lon:.5f},{z:g}"))
    layer_list = [str(layer) for layer in layers]
    for layer in layer_list:
        if not _LAYER_RE.fullmatch(layer):
            raise LinkError("A map layer name is not valid.")
    if layer_list:
        params.append(("layers", ",".join(layer_list)))
    if sel is not None:
        kind, key = sel
        if kind not in MAP_SELECT_TYPES:
            raise LinkError(f"The map cannot select the record type {kind!r}.")
        if kind == "area":
            if not _SLUG_RE.fullmatch(str(key)):
                raise LinkError("The area slug is not valid.")
            params.append(("sel", f"area:{key}"))
        else:
            params.append(("sel", f"{kind}:{_positive_id(key)}"))
    if not params:
        return f"{base}/map"
    return f"{base}/map?" + urlencode(params, safe=",:", quote_via=quote)


def zoom_for_radius(radius_m: float) -> float:
    """Return a map zoom that shows a circle with this radius on a phone screen."""
    if radius_m <= 500:
        return 16
    if radius_m <= 1500:
        return 15
    if radius_m <= 4000:
        return 14
    if radius_m <= 10000:
        return 12
    if radius_m <= 25000:
        return 11
    return 10


__all__ = [
    "DEFAULT_ORIGIN",
    "LinkError",
    "app_path",
    "area_url",
    "clean_origin",
    "event_url",
    "feed_url",
    "home_url",
    "journal_url",
    "listing_gallery_url",
    "listing_url",
    "map_url",
    "note_url",
    "place_url",
    "profile_url",
    "record_url",
    "submission_url",
    "zoom_for_radius",
]
