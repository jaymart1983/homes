"""Google Places API (New): Text Search and Place Photos for the photos of the place card.

Endpoints (Google docs, Places API (New), checked on 2026-11-18):

    POST https://places.googleapis.com/v1/places:searchText
    X-Goog-Api-Key: <key>
    X-Goog-FieldMask: places.id,places.displayName,places.location,places.photos
    {"textQuery": "...", "pageSize": 5, "locationBias": {"circle": {"center": {...}, "radius": 150.0}}}

    GET https://places.googleapis.com/v1/{photo name}/media?maxWidthPx=800&skipHttpRedirect=true
    X-Goog-Api-Key: <key>
    -> {"name": "...", "photoUri": "https://lh3.googleusercontent.com/..."}

Google bills the Text Search request as "Text Search Pro" (5,000 free events each month) and the media
request as "Place Photos" (1,000 free events each month). The GET of the photoUri has no charge.
The money guard is in scout.core.place_photos. This module only builds the requests and reads the answers.

Rules:
- The requests go through the egress client (provider row google-places). This module opens no connection.
- The field mask is the constant FIELD_MASK. No param and no setting can change it.
  A place in the answer with another field means that the mask did not apply (FieldMaskError).
- The key goes only in the header X-Goog-Api-Key. The GET of the photoUri never gets the key.
- No log line and no error text holds the key, a URL, a photo name or a response body.
- Google terms: only the place ID can be stored with no time limit. Photo names expire and must not be
  cached. A photoUri and the photo bytes must not be stored. The caller keeps them for a short time only.
- With no key, load_key() gives None. The caller then sends no request.
"""

from __future__ import annotations

import logging
import math
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

log = logging.getLogger("scout.egress.google_places")

PROVIDER_KEY = "google-places"
API_HOST = "places.googleapis.com"
SEARCH_URL = f"https://{API_HOST}/v1/places:searchText"
#: The only field mask of each Text Search request. Each field is in the Text Search Pro SKU.
FIELD_MASK = "places.id,places.displayName,places.location,places.photos"
PLACE_FIELDS = frozenset({"id", "displayName", "location", "photos"})
#: Hosts of a photoUri. The provider row google-places has the same hosts.
#: A photoUri on another host is refused.
IMAGE_HOSTS = frozenset(
    {
        "lh3.googleusercontent.com",
        "lh4.googleusercontent.com",
        "lh5.googleusercontent.com",
        "lh6.googleusercontent.com",
    }
)
KEY_ENV = "SCOUT_GOOGLE_PLACES_API_KEY"
KEY_FILE_ENV = "SCOUT_GOOGLE_PLACES_API_KEY_FILE"
DEFAULT_KEY_FILE = "/run/secrets/google_places_key"
BIAS_RADIUS_M = 150.0
PAGE_SIZE = 5
MAX_PHOTOS = 5
MAX_WIDTH_PX = 800
MAX_QUERY_CHARS = 200
TIMEOUT_S = 15.0
MAX_JSON_BYTES = 512 * 1024
MAX_IMAGE_BYTES = 2 * 1024 * 1024
IMAGE_TYPES = frozenset({"image/jpeg", "image/png", "image/webp"})

_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{20,128}$")
_PLACE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{10,255}$")
_PHOTO_NAME_RE = re.compile(r"^places/[A-Za-z0-9_-]{10,300}/photos/[A-Za-z0-9_-]{10,1200}$")
_MAX_AUTHORS = 3
_MAX_AUTHOR_CHARS = 120


class GooglePlacesError(RuntimeError):
    """Google gave an answer that the code cannot use. The text names no key, URL or body.

    kind: "http" (an HTTP error status), "body" (a body that is not valid) or "field_mask".
    """

    def __init__(self, kind: str, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.status = status


class FieldMaskError(GooglePlacesError):
    """A place of the answer has a field that is not in FIELD_MASK. Such a request can have a higher price."""

    def __init__(self) -> None:
        super().__init__(
            "field_mask",
            "A place of the Google answer has a field outside the field mask. The mask did not apply.",
        )


@dataclass(frozen=True)
class Author:
    """One author attribution of a photo. Google requires its display."""

    name: str
    uri: str | None


@dataclass(frozen=True)
class PhotoRef:
    """One photo of a place. The name expires. Do not cache it for long."""

    name: str
    width: int
    height: int
    authors: tuple[Author, ...]


@dataclass(frozen=True)
class PlaceHit:
    """One place of a Text Search answer."""

    google_id: str
    name: str
    lat: float
    lon: float
    photos: tuple[PhotoRef, ...]


def load_key(env: Mapping[str, str] | None = None) -> str | None:
    """Return the API key, or None when no key is set. Never log the value.

    The key comes from SCOUT_GOOGLE_PLACES_API_KEY or from the file in SCOUT_GOOGLE_PLACES_API_KEY_FILE
    (default /run/secrets/google_places_key, the compose secret google_places_key). An empty file means
    "no key". A key with a bad form gives None and one warning.
    """
    env = os.environ if env is None else env
    value = (env.get(KEY_ENV) or "").strip()
    if not value:
        path = (env.get(KEY_FILE_ENV) or "").strip() or DEFAULT_KEY_FILE
        try:
            value = Path(path).read_text(encoding="utf-8").strip()
        except OSError:
            return None
    if not value:
        return None
    if not _KEY_RE.fullmatch(value):
        log.warning("The Google Places key has a form that is not valid. The place card shows no photo.")
        return None
    return value


def search_headers(key: str) -> dict[str, str]:
    """Return the headers of one Text Search request. The field mask is always FIELD_MASK."""
    return {"X-Goog-Api-Key": key, "X-Goog-FieldMask": FIELD_MASK, "Content-Type": "application/json"}


def search_body(name: str, lat: float, lon: float) -> dict[str, Any]:
    """Return the JSON body of one Text Search request: the name and a bias circle around the point."""
    text = " ".join(str(name).split())[:MAX_QUERY_CHARS]
    if not text:
        raise ValueError("The place has no name.")
    if not (math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("The place has no valid point.")
    return {
        "textQuery": text,
        "pageSize": PAGE_SIZE,
        "locationBias": {
            "circle": {
                "center": {"latitude": round(lat, 6), "longitude": round(lon, 6)},
                "radius": BIAS_RADIUS_M,
            }
        },
    }


def _https_uri(value: Any) -> str | None:
    if not isinstance(value, str) or len(value) > 500:
        return None
    parts = urlsplit(value)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        return None
    return value


def _authors(value: Any) -> tuple[Author, ...]:
    if not isinstance(value, list):
        return ()
    out: list[Author] = []
    for a in value[:_MAX_AUTHORS]:
        if not isinstance(a, Mapping):
            continue
        name = a.get("displayName")
        if not isinstance(name, str) or not name.strip():
            continue
        out.append(Author(" ".join(name.split())[:_MAX_AUTHOR_CHARS], _https_uri(a.get("uri"))))
    return tuple(out)


def _photos(value: Any) -> tuple[PhotoRef, ...]:
    if not isinstance(value, list):
        return ()
    out: list[PhotoRef] = []
    for p in value:
        if len(out) >= MAX_PHOTOS:
            break
        if not isinstance(p, Mapping):
            continue
        name = p.get("name")
        if not isinstance(name, str) or not _PHOTO_NAME_RE.fullmatch(name):
            continue
        w, h = p.get("widthPx"), p.get("heightPx")
        out.append(
            PhotoRef(
                name=name,
                width=w if isinstance(w, int) and not isinstance(w, bool) and w > 0 else 0,
                height=h if isinstance(h, int) and not isinstance(h, bool) and h > 0 else 0,
                authors=_authors(p.get("authorAttributions")),
            )
        )
    return tuple(out)


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def parse_search(body: Any) -> list[PlaceHit]:
    """Return the places of a Text Search answer. A place with no ID, name or point is skipped.

    Raise GooglePlacesError for a body that is not valid. Raise FieldMaskError for a field outside the mask.
    """
    if not isinstance(body, Mapping):
        raise GooglePlacesError("body", "The Google answer is not a JSON object.")
    places = body.get("places", [])
    if not isinstance(places, list):
        raise GooglePlacesError("body", "The value places of the Google answer is not a list.")
    hits: list[PlaceHit] = []
    for place in places:
        if not isinstance(place, Mapping):
            raise GooglePlacesError("body", "A place of the Google answer is not an object.")
        if set(place) - PLACE_FIELDS:
            raise FieldMaskError()
        gid = place.get("id")
        name = place.get("displayName")
        name = name.get("text") if isinstance(name, Mapping) else None
        loc = place.get("location")
        lat = _number(loc.get("latitude")) if isinstance(loc, Mapping) else None
        lon = _number(loc.get("longitude")) if isinstance(loc, Mapping) else None
        if not isinstance(gid, str) or not _PLACE_ID_RE.fullmatch(gid):
            continue
        if not isinstance(name, str) or not name.strip() or lat is None or lon is None:
            continue
        hits.append(PlaceHit(gid, name.strip(), lat, lon, _photos(place.get("photos"))))
    return hits


def media_url(photo_name: str) -> str:
    """Return the URL of the media request of one photo. The photo name must have the Google form."""
    if not isinstance(photo_name, str) or not _PHOTO_NAME_RE.fullmatch(photo_name):
        raise ValueError("The photo name has a form that is not valid.")
    return f"https://{API_HOST}/v1/{photo_name}/media"


def media_params() -> dict[str, str]:
    return {"maxWidthPx": str(MAX_WIDTH_PX), "skipHttpRedirect": "true"}


def parse_media(body: Any) -> str:
    """Return the photoUri of a media answer. The URI must be https on a host in IMAGE_HOSTS."""
    uri = body.get("photoUri") if isinstance(body, Mapping) else None
    if not isinstance(uri, str) or len(uri) > 4000:
        raise GooglePlacesError("body", "The Google media answer has no photoUri.")
    parts = urlsplit(uri)
    if parts.scheme != "https" or parts.port not in (None, 443) or parts.username or parts.password:
        raise GooglePlacesError("body", "The photoUri is not a plain https URL.")
    if (parts.hostname or "").lower() not in IMAGE_HOSTS:
        raise GooglePlacesError("body", "The photoUri is on a host outside the image host list.")
    return uri


def image_type(content_type: str | None) -> str | None:
    """Return the image type of a Content-Type header, or None when the type is not allowed."""
    value = (content_type or "").split(";", 1)[0].strip().lower()
    return value if value in IMAGE_TYPES else None


def _json(response: Any) -> Any:
    try:
        return response.json()
    except (ValueError, TypeError):
        raise GooglePlacesError("body", "The Google answer is not JSON.") from None


def _check_status(response: Any, what: str) -> None:
    status = int(response.status_code)
    if status != 200:
        raise GooglePlacesError("http", f"The Google {what} request returned HTTP {status}.", status)


async def search(egress: Any, key: str, name: str, lat: float, lon: float) -> list[PlaceHit]:
    """Send one Text Search request (one billable event). Return the places of the answer.

    egress: an object with the request() method of scout.egress.http.EgressHttpClient.
    The egress client raises EgressDenied, SendRefused or EgressNetworkError. The caller handles them.
    """
    response = await egress.request(
        "POST",
        SEARCH_URL,
        provider_key=PROVIDER_KEY,
        run_id=None,
        headers=search_headers(key),
        json=search_body(name, lat, lon),
        timeout_s=TIMEOUT_S,
        max_bytes=MAX_JSON_BYTES,
    )
    _check_status(response, "Text Search")
    return parse_search(_json(response))


async def photo_uri(egress: Any, key: str, photo_name: str) -> str:
    """Send one media request (one billable Place Photos event). Return the short-lived photoUri."""
    response = await egress.request(
        "GET",
        media_url(photo_name),
        provider_key=PROVIDER_KEY,
        run_id=None,
        params=media_params(),
        headers={"X-Goog-Api-Key": key},
        timeout_s=TIMEOUT_S,
        max_bytes=MAX_JSON_BYTES,
    )
    _check_status(response, "Place Photos")
    return parse_media(_json(response))


async def photo_bytes(egress: Any, uri: str) -> tuple[bytes, str]:
    """GET the image of a photoUri (no charge). Return (bytes, image type). The request has no key."""
    parse_media({"photoUri": uri})
    response = await egress.request(
        "GET",
        uri,
        provider_key=PROVIDER_KEY,
        run_id=None,
        timeout_s=TIMEOUT_S,
        max_bytes=MAX_IMAGE_BYTES,
    )
    _check_status(response, "photo image")
    kind = image_type(response.headers.get("content-type"))
    if kind is None:
        raise GooglePlacesError("body", "The photo image has a content type that is not allowed.")
    data = bytes(response.content)
    if not data or len(data) > MAX_IMAGE_BYTES:
        raise GooglePlacesError("body", "The photo image is empty or too large.")
    return data, kind
