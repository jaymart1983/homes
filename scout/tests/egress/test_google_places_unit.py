"""Google Places API (New) egress module of the place card photos. No database, no real request.

A fake egress object stands in for scout.egress.http.EgressHttpClient. It records each request.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest

from scout.egress import google_places as gp

KEY = "AIza" + "x" * 35
GID = "ChIJ" + "a" * 23
PHOTO = f"places/{GID}/photos/AUc7tX" + "b" * 60


class FakeEgress:
    def __init__(self, *responses: httpx.Response) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        self.calls.append({"method": method, "url": url, **kwargs})
        return self.responses.pop(0)


def _json(status: int, body: Any) -> httpx.Response:
    return httpx.Response(status, json=body)


def search_answer(*places: dict[str, Any]) -> dict[str, Any]:
    return {"places": list(places)}


def place(
    gid: str = GID, name: str = "Liberty Park", lat: float = 40.745, lon: float = -111.874, photos: int = 2
) -> dict[str, Any]:
    return {
        "id": gid,
        "displayName": {"text": name, "languageCode": "en"},
        "location": {"latitude": lat, "longitude": lon},
        "photos": [
            {
                "name": f"places/{gid}/photos/AUc7tX{i}" + "b" * 60,
                "widthPx": 4032,
                "heightPx": 3024,
                "authorAttributions": [
                    {
                        "displayName": f"Author {i}",
                        "uri": "https://maps.google.com/maps/contrib/1",
                        "photoUri": "//lh3.x/a",
                    }
                ],
            }
            for i in range(photos)
        ],
    }


# ---------------------------------------------------------------- key


def test_no_key_gives_none(tmp_path: Path) -> None:
    assert gp.load_key({gp.KEY_FILE_ENV: str(tmp_path / "missing")}) is None
    empty = tmp_path / "empty"
    empty.write_text("\n", encoding="utf-8")
    assert gp.load_key({gp.KEY_FILE_ENV: str(empty)}) is None


def test_key_from_env_or_file(tmp_path: Path) -> None:
    assert gp.load_key({gp.KEY_ENV: KEY}) == KEY
    f = tmp_path / "google_places_key"
    f.write_text(KEY + "\n", encoding="utf-8")
    assert gp.load_key({gp.KEY_FILE_ENV: str(f)}) == KEY


def test_bad_key_gives_none_and_no_value_in_the_log(caplog: pytest.LogCaptureFixture) -> None:
    assert gp.load_key({gp.KEY_ENV: "bad key with spaces"}) is None
    assert "bad key" not in caplog.text


# ---------------------------------------------------------------- Text Search request


def test_field_mask_is_the_constant() -> None:
    headers = gp.search_headers(KEY)
    assert headers["X-Goog-FieldMask"] == "places.id,places.displayName,places.location,places.photos"
    assert headers["X-Goog-Api-Key"] == KEY


def test_search_body_has_name_and_bias_circle() -> None:
    body = gp.search_body("  Liberty   Park ", 40.7451234567, -111.8741234567)
    assert body == {
        "textQuery": "Liberty Park",
        "pageSize": 5,
        "locationBias": {
            "circle": {"center": {"latitude": 40.745123, "longitude": -111.874123}, "radius": 150.0}
        },
    }
    with pytest.raises(ValueError):
        gp.search_body("", 40.0, -111.0)
    with pytest.raises(ValueError):
        gp.search_body("x", float("nan"), -111.0)


def test_search_sends_one_post_through_egress() -> None:
    egress = FakeEgress(_json(200, search_answer(place())))
    hits = asyncio.run(gp.search(egress, KEY, "Liberty Park", 40.745, -111.874))
    assert len(egress.calls) == 1
    call = egress.calls[0]
    assert call["method"] == "POST" and call["url"] == gp.SEARCH_URL
    assert call["provider_key"] == "google-places" and call["run_id"] is None
    assert hits[0].google_id == GID and hits[0].name == "Liberty Park"
    assert len(hits[0].photos) == 2
    assert hits[0].photos[0].authors[0].name == "Author 0"
    assert hits[0].photos[0].authors[0].uri == "https://maps.google.com/maps/contrib/1"


def test_empty_answer_is_no_hit() -> None:
    assert gp.parse_search({}) == []


def test_at_most_five_photos() -> None:
    hits = gp.parse_search(search_answer(place(photos=9)))
    assert len(hits[0].photos) == 5


def test_field_outside_the_mask_is_refused() -> None:
    extra = {**place(), "rating": 4.5}
    with pytest.raises(gp.FieldMaskError):
        gp.parse_search(search_answer(extra))


def test_bad_places_are_skipped_or_refused() -> None:
    with pytest.raises(gp.GooglePlacesError):
        gp.parse_search([])
    with pytest.raises(gp.GooglePlacesError):
        gp.parse_search({"places": "x"})
    no_point = {"id": GID, "displayName": {"text": "X"}}
    bad_id = {**place(), "id": "bad id"}
    assert gp.parse_search(search_answer(no_point, bad_id)) == []


def test_http_error_is_an_error() -> None:
    egress = FakeEgress(_json(403, {"error": {"message": "secret detail"}}))
    with pytest.raises(gp.GooglePlacesError) as info:
        asyncio.run(gp.search(egress, KEY, "Liberty Park", 40.745, -111.874))
    assert info.value.status == 403
    assert "secret" not in str(info.value)


# ---------------------------------------------------------------- Place Photos


def test_media_request_and_photo_uri() -> None:
    uri = "https://lh3.googleusercontent.com/places/ANXAkq=s4800-w800"
    egress = FakeEgress(_json(200, {"name": PHOTO + "/media", "photoUri": uri}))
    assert asyncio.run(gp.photo_uri(egress, KEY, PHOTO)) == uri
    call = egress.calls[0]
    assert call["method"] == "GET"
    assert call["url"] == f"https://places.googleapis.com/v1/{PHOTO}/media"
    assert call["params"] == {"maxWidthPx": "800", "skipHttpRedirect": "true"}
    assert call["headers"] == {"X-Goog-Api-Key": KEY}


@pytest.mark.parametrize("name", ["places/x/photos/y", "../v1/places:searchText", PHOTO + "/../x", ""])
def test_bad_photo_name_is_refused(name: str) -> None:
    with pytest.raises(ValueError):
        gp.media_url(name)


@pytest.mark.parametrize(
    "uri",
    [
        "http://lh3.googleusercontent.com/p",
        "https://evil.example.org/p",
        "https://googleusercontent.com/p",
        "https://lh3.googleusercontent.com:8443/p",
        "https://user@lh3.googleusercontent.com/p",
    ],
)
def test_photo_uri_must_be_on_an_image_host(uri: str) -> None:
    with pytest.raises(gp.GooglePlacesError):
        gp.parse_media({"photoUri": uri})


def test_photo_bytes_has_no_key_and_checks_the_type() -> None:
    uri = "https://lh3.googleusercontent.com/places/ANXAkq=s4800-w800"
    egress = FakeEgress(httpx.Response(200, content=b"\xff\xd8jpeg", headers={"content-type": "image/jpeg"}))
    data, kind = asyncio.run(gp.photo_bytes(egress, uri))
    assert data == b"\xff\xd8jpeg" and kind == "image/jpeg"
    assert "headers" not in egress.calls[0] or not egress.calls[0]["headers"]
    egress = FakeEgress(httpx.Response(200, content=b"<html>", headers={"content-type": "text/html"}))
    with pytest.raises(gp.GooglePlacesError):
        asyncio.run(gp.photo_bytes(egress, uri))
