"""L11 tests that need no database: the output filter (E-8), the explorer text form (E-9),
the API output guard middleware, the MCP output filter and the CSP cross-checks (E-7).

No test sends a request. The portal URLs in this file are test text only.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse, PlainTextResponse, Response, StreamingResponse
from fastapi.testclient import TestClient

from scout.api import output_filter as of
from scout.api import photos
from scout.mcp import output_filter as mcp_filter
from scout.web import security
from tests.app.test_photos_unit import CONTRACT, KEY

R = of.REPLACEMENT
REDFIN_PHOTO = "https://ssl.cdn-redfin.com/photo/48/islphoto/123/genIslnoResize.12345678_0_1.jpg"
REDFIN_PAGE = "https://www.redfin.com/UT/Salt-Lake-City/1-Test-St-84101/home/1234567"
ZILLOW_PHOTO = "https://photos.zillowstatic.com/fp/abc123-p_e.jpg"
RDC_PHOTO = "https://ap.rdcpix.com/abc/def-m0xd-w1020_h770_q80.jpg"
EXPIRY = 1767312000


def _signer(url: str) -> str | None:
    assert KEY is not None
    return photos.proxy_url(KEY, "m", url, EXPIRY)


# Detection ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        REDFIN_PHOTO,
        ZILLOW_PHOTO,
        RDC_PHOTO,
        "http://ssl.cdn-redfin.com/photo/1/2.jpg",
        "//ssl.cdn-redfin.com/photo/1/2.jpg",
        "ssl.cdn-redfin.com/photo/1/2.jpg",
        "HTTPS://SSL.CDN-REDFIN.COM/PHOTO/1/2.JPG",
        "https://ssl.cdn-redfin.com:443/photo/1/2.jpg",
        "https://user@ssl.cdn-redfin.com/photo/1/2.jpg",
        "https:\\/\\/ssl.cdn-redfin.com\\/photo\\/1\\/2.jpg",
        "https%3A%2F%2Fssl.cdn-redfin.com%2Fphoto%2F1%2F2.jpg",
        "https://images.truliacdn.com/x.jpg",
        "https://www.zillow.com/homedetails/1_zpid/photo.webp?x=1",
        "https://www.redfin.com/photo/1/2.jpg",
        "https://www.homes.com/image/123",
        "photos.zillowstatic.com",
    ],
)
def test_each_form_of_a_portal_image_url_is_found_and_removed(text: str) -> None:
    sentence = f"See {text} now."
    assert of.find_portal_image_urls(sentence), text
    out = of.scrub_text(sentence)
    assert R in out
    low = out.lower()
    for marker in ("cdn-redfin.com", "zillowstatic.com", "rdcpix.com", "truliacdn.com"):
        assert marker not in low
    assert of.find_portal_image_urls(out) == []
    assert out.startswith("See ") and out.endswith(" now.")


@pytest.mark.parametrize(
    "text",
    [
        REDFIN_PAGE,
        "https://www.realtor.com/realestateandhomes-detail/1-Test-St_Salt-Lake-City_UT_84101_M12345-67890",
        "https://www.zillow.com/homedetails/1-Test-St/123_zpid/",
        "https://example.org/photo/1.jpg",
        "https://img.scoutguide.net/r/m/photo/48/x.jpg?e=1&s=abc",
        "https://notredfin.com/photo/1.jpg",
        "https://redfin.com.example.org/photo/1.jpg",
        "https://notcdn-redfin.com/a.jpg",
        "Open on Redfin",
        "hxxps://ssl.cdn-redfin[.]com/photo/1/2.jpg",
        "",
    ],
)
def test_other_text_is_kept(text: str) -> None:
    assert of.find_portal_image_urls(text) == []
    assert of.scrub_text(text) == text


def test_scrub_walks_values_and_keys() -> None:
    data = {
        "a": REDFIN_PHOTO,
        "b": [f"see {ZILLOW_PHOTO} now", (RDC_PHOTO, 3)],
        "c": REDFIN_PAGE,
        ZILLOW_PHOTO: "key",
        "n": 5,
        "f": 1.5,
        "t": True,
        "none": None,
    }
    out = of.scrub(data)
    assert out["a"] == R
    assert out["b"] == [f"see {R} now", [R, 3]]
    assert out["c"] == REDFIN_PAGE
    assert out[R] == "key"
    assert (out["n"], out["f"], out["t"], out["none"]) == (5, 1.5, True, None)
    assert of.find_portal_image_urls(out) == []
    # The input stays unchanged.
    assert data["a"] == REDFIN_PHOTO


@pytest.mark.parametrize(
    "text",
    ["redfin.com." * 50_000, "a." * 200_000, ("a" * 60 + ".") * 10_000 + "zillowstatic.com", "x@" * 100_000],
)
def test_long_or_odd_text_is_fast(text: str) -> None:
    start = time.perf_counter()
    of.scrub_text(text + " " + REDFIN_PHOTO)
    assert time.perf_counter() - start < 5.0


def test_trailing_punctuation_stays_outside_the_url() -> None:
    assert of.scrub_text(f"({REDFIN_PHOTO}).") == f"({R})."
    assert of.scrub_text(f"{REDFIN_PHOTO}, {ZILLOW_PHOTO};") == f"{R}, {R};"


# Signing rewrite ----------------------------------------------------------------------------------


def test_signer_rewrites_a_redfin_photo_url_to_the_proxy() -> None:
    out = of.scrub_text(f"Cover: {REDFIN_PHOTO}", signer=_signer)
    expected = _signer(REDFIN_PHOTO)
    assert expected and expected.startswith("https://img.scoutguide.net/r/m/photo/48/")
    assert out == f"Cover: {expected}"
    assert of.find_portal_image_urls(out) == []


def test_signer_never_gets_other_portal_image_urls() -> None:
    seen: list[str] = []

    def spy(url: str) -> str | None:
        seen.append(url)
        return _signer(url)

    out = of.scrub([ZILLOW_PHOTO, RDC_PHOTO, "//ssl.cdn-redfin.com/photo/1/2.jpg"], signer=spy)
    assert out == [R, R, R]
    # Only a full https URL on ssl.cdn-redfin.com goes to the signer. The signer refuses a bad form.
    assert all("ssl.cdn-redfin.com" in u for u in seen)


def test_signer_none_result_gives_the_replacement() -> None:
    assert of.scrub_text(REDFIN_PHOTO, signer=lambda _u: None) == R
    # A path that fails the photo path rule gets no signature.
    bad = "https://ssl.cdn-redfin.com/photo/../etc/x.jpg"
    assert of.scrub_text(bad, signer=_signer) == R


# Explorer text form (E-9) -------------------------------------------------------------------------


def test_defang_keeps_the_stored_text_readable_but_not_a_url() -> None:
    out = of.defang_text(f"url_medium: {REDFIN_PHOTO}")
    assert (
        out
        == "url_medium: hxxps://ssl.cdn-redfin[.]com/photo/48/islphoto/123/genIslnoResize.12345678_0_1.jpg"
    )
    assert of.find_portal_image_urls(out) == []
    assert "cdn-redfin.com" not in out
    # A portal page URL stays as it is. The explorer shows it as plain text with no link.
    assert of.defang_text(REDFIN_PAGE) == REDFIN_PAGE
    data = of.defang({"payload": {"photos": [ZILLOW_PHOTO]}, "page": REDFIN_PAGE})
    assert data["payload"]["photos"] == ["hxxps://photos.zillowstatic[.]com/fp/abc123-p_e.jpg"]
    assert of.find_portal_image_urls(data) == []
    # A second pass changes nothing.
    assert of.defang(data) == data


# Payload guard for push and mail ------------------------------------------------------------------


def test_guard_payload_removes_and_logs(caplog: pytest.LogCaptureFixture) -> None:
    payload = {"title": "New listing", "body": f"Photo {REDFIN_PHOTO}", "url": "/listing/1"}
    with caplog.at_level(logging.WARNING, logger="scout.output_filter"):
        out = of.guard_payload(payload, channel="push")
    assert out["body"] == f"Photo {R}"
    assert "push" in caplog.text and "cdn-redfin" not in caplog.text
    clean = {"title": "New listing", "body": "3 beds"}
    assert of.guard_payload(clean, channel="mail") == clean


# API output guard middleware ----------------------------------------------------------------------


def _leaky_app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(of.OutputGuardMiddleware)

    @app.get("/api/leak")
    def leak() -> dict:
        return {"photo": REDFIN_PHOTO, "page": REDFIN_PAGE, "note": "café"}

    @app.get("/api/clean")
    def clean() -> JSONResponse:
        return JSONResponse({"page": REDFIN_PAGE}, headers={"ETag": '"abc"'})

    @app.get("/api/geo")
    def geo() -> Response:
        body = json.dumps({"type": "FeatureCollection", "x": ZILLOW_PHOTO})
        return Response(body, media_type="application/geo+json", headers={"ETag": '"e1"'})

    @app.get("/api/text")
    def text() -> PlainTextResponse:
        return PlainTextResponse(f"see {RDC_PHOTO}")

    @app.get("/api/bad-json")
    def bad_json() -> Response:
        return Response(f"{{not json {REDFIN_PHOTO}", media_type="application/json")

    @app.get("/static.js")
    def static() -> PlainTextResponse:
        return PlainTextResponse("const host = 'redfin.com';")

    @app.get("/api/stream")
    def stream() -> StreamingResponse:
        def events():
            yield "data: first\n\n"
            yield f"data: {ZILLOW_PHOTO}\n\n"
            yield "data: last\n\n"

        return StreamingResponse(events(), media_type="text/event-stream")

    return app


def test_middleware_filters_an_event_stream_chunk_by_chunk() -> None:
    client = TestClient(_leaky_app())
    with client.stream("GET", "/api/stream") as r:
        chunks = list(r.iter_text())
    text = "".join(chunks)
    assert text == f"data: first\n\ndata: {R}\n\ndata: last\n\n"


def test_middleware_removes_a_leaked_portal_image_url(caplog: pytest.LogCaptureFixture) -> None:
    client = TestClient(_leaky_app())
    with caplog.at_level(logging.WARNING, logger="scout.output_filter"):
        r = client.get("/api/leak")
    assert r.status_code == 200
    assert r.json() == {"photo": R, "page": REDFIN_PAGE, "note": "café"}
    assert int(r.headers["content-length"]) == len(r.content)
    assert "/api/leak" in caplog.text


def test_middleware_keeps_a_clean_body_and_its_etag() -> None:
    client = TestClient(_leaky_app())
    r = client.get("/api/clean")
    assert r.json() == {"page": REDFIN_PAGE}
    assert r.headers["etag"] == '"abc"'


def test_middleware_covers_geojson_text_and_bad_json() -> None:
    client = TestClient(_leaky_app())
    r = client.get("/api/geo")
    assert r.json()["x"] == R and "etag" not in r.headers
    r = client.get("/api/text")
    assert r.text == f"see {R}"
    r = client.get("/api/bad-json")
    assert "cdn-redfin.com" not in r.text and R in r.text
    # A file outside /api/ passes unchanged.
    assert client.get("/static.js").text == "const host = 'redfin.com';"


# MCP output filter --------------------------------------------------------------------------------


def _proxy(seq: int) -> dict:
    assert KEY is not None
    medium = photos.proxy_url(KEY, "m", REDFIN_PHOTO.replace("_0_", f"_{seq}_"), EXPIRY)
    return {"seq": seq, "medium": medium, "large": None}


def test_mcp_result_has_no_photo_unless_asked() -> None:
    record = {
        "id": 1,
        "address": "1 Test St",
        "photos": [_proxy(i) for i in range(3)],
        "cover_photo": _proxy(0),
        "note": f"see {_proxy(1)['medium']} and {REDFIN_PHOTO}",
        "scout_url": "https://app.scoutguide.net/listing/1",
    }
    out = mcp_filter.filter_result(record)
    assert "photos" not in out and "cover_photo" not in out
    assert "img.scoutguide.net" not in json.dumps(out)
    assert out["note"] == f"see {mcp_filter.PHOTO_OMITTED} and {R}"
    assert out["scout_url"] == record["scout_url"]


def test_mcp_result_with_photos_keeps_six_or_fewer() -> None:
    record = {"rows": [{"id": 1, "photos": [_proxy(i) for i in range(10)]}]}
    out = mcp_filter.filter_result(record, include_photos=True)
    assert [p["seq"] for p in out["rows"][0]["photos"]] == [0, 1, 2, 3, 4, 5]
    assert all(p["medium"].startswith("https://img.scoutguide.net/r/m/") for p in out["rows"][0]["photos"])


def test_mcp_result_removes_portal_image_urls_in_rows() -> None:
    # query_data and get_record return raw rows. The filter removes each portal image URL.
    rows = {"columns": ["url_medium", "payload"], "rows": [[REDFIN_PHOTO, {"img": ZILLOW_PHOTO}]]}
    out = mcp_filter.filter_result(rows, include_photos=True)
    assert out["rows"] == [[R, {"img": R}]]
    assert of.find_portal_image_urls(out) == []


def test_mcp_check_refuses_a_result_that_still_holds_a_portal_host() -> None:
    with pytest.raises(mcp_filter.OutputFilterError):
        mcp_filter.check_clean({"x": "photos.zillowstatic.com"})
    # MCP-02: no portal URL in any MCP result, also no portal page URL. The filter replaces it.
    with pytest.raises(mcp_filter.OutputFilterError):
        mcp_filter.check_clean({"x": REDFIN_PAGE})
    assert mcp_filter.filter_result({"x": REDFIN_PAGE}) == {"x": mcp_filter.PORTAL_OMITTED}


def test_mcp_photo_limit_matches_the_plan() -> None:
    assert mcp_filter.MAX_PHOTOS == 6


# CSP cross-checks (E-7) ---------------------------------------------------------------------------


def test_csp_img_src_holds_the_photo_proxy_origin_only() -> None:
    sources = security.IMG_SRC.split()[1:]
    assert sources == ["'self'", "https://img.scoutguide.net", "data:", "blob:"]
    assert photos.DEFAULT_PROXY_ORIGIN in sources
    assert CONTRACT["proxy_origin"] in sources
    assert of.find_portal_image_urls(security.CONTENT_SECURITY_POLICY) == []
    for directive in security.CONTENT_SECURITY_POLICY.split(";"):
        for portal in ("redfin", "zillow", "realtor", "rdcpix", "homes.com", "trulia"):
            assert portal not in directive


def test_signed_proxy_url_is_allowed_by_the_csp_and_kept_by_the_filter() -> None:
    assert KEY is not None
    url = photos.proxy_url(KEY, "l", REDFIN_PHOTO, photos.expiry_for(datetime.now(UTC)))
    assert url is not None
    assert url.startswith(security.IMG_SRC.split()[2] + "/")
    assert of.scrub_text(url) == url
