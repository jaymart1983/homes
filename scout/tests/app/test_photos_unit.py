"""L10 tests that need no database: URL signing contract, path rules, expiry, detail filter, alert refusal."""

from __future__ import annotations

import asyncio
import base64
import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from scout.api import photos
from scout.api.app import create_app
from scout.api.config import load_settings
from scout.api.output_filter import is_portal_image_url
from tests.app.conftest import ORIGIN, make_env

CONTRACT = json.loads(
    (Path(__file__).resolve().parents[2] / "contracts" / "img-proxy-signing.json").read_text(encoding="utf-8")
)
KEY_BASE64 = base64.b64encode(bytes.fromhex(CONTRACT["test_hmac_hex"])).decode()
KEY = photos.decode_key(KEY_BASE64)
MEDIUM = "https://ssl.cdn-redfin.com/photo/48/islphoto/123/genIslnoResize.12345678_0_1.jpg"


# Signing contract ---------------------------------------------------------------------------------


def test_key_decodes_to_32_bytes() -> None:
    assert KEY is not None and len(KEY) == 32
    assert photos.decode_key("") is None
    assert photos.decode_key("c2hvcnQ=") is None  # 5 bytes
    assert photos.decode_key("not base64 !") is None


@pytest.mark.parametrize("vector", CONTRACT["vectors"], ids=lambda v: f"{v['purpose']}-{v['size']}")
def test_url_signature_matches_contract(vector: dict) -> None:
    assert KEY is not None
    sig = photos.url_signature(KEY, vector["purpose"], vector["size"], vector["path"], vector["expiry"])
    assert sig == vector["signature"]


@pytest.mark.parametrize("vector", CONTRACT["alert_vectors"])
def test_alert_signature_matches_contract(vector: dict) -> None:
    assert KEY is not None
    sig = photos.alert_signature(KEY, str(vector["timestamp"]), vector["body"].encode())
    assert sig == vector["signature"]


@pytest.mark.parametrize("path", CONTRACT["valid_paths"])
def test_valid_photo_paths(path: str) -> None:
    assert photos.is_photo_path(path)


@pytest.mark.parametrize("path", CONTRACT["invalid_paths"])
def test_invalid_photo_paths(path: str) -> None:
    assert not photos.is_photo_path(path)


@pytest.mark.parametrize(
    "url",
    [
        "http://ssl.cdn-redfin.com/photo/48/a.jpg",
        "https://ssl.cdn-redfin.com:8443/photo/48/a.jpg",
        "https://user@ssl.cdn-redfin.com/photo/48/a.jpg",
        "https://ssl.cdn-redfin.com.evil.example/photo/48/a.jpg",
        "https://other.cdn-redfin.com/photo/48/a.jpg",
        "https://photos.zillowstatic.com/photo/48/a.jpg",
        "https://ssl.cdn-redfin.com/photo/48/a.jpg?x=1",
        "https://ssl.cdn-redfin.com/photo/48/a.jpg#x",
        "https://ssl.cdn-redfin.com/other/48/a.jpg",
        "https://ssl.cdn-redfin.com/photo/../48/a.jpg",
        "",
        None,
    ],
)
def test_source_path_refuses_other_urls(url: str | None) -> None:
    assert photos.source_path(url) is None


def test_source_path_accepts_redfin_photo_url() -> None:
    assert photos.source_path(MEDIUM) == "/photo/48/islphoto/123/genIslnoResize.12345678_0_1.jpg"


def test_proxy_url_form_and_signature() -> None:
    assert KEY is not None
    expiry = 1767312000
    url = photos.proxy_url(KEY, "m", MEDIUM, expiry)
    assert url is not None
    parts = urlsplit(url)
    assert parts.scheme == "https" and parts.hostname == "img.scoutguide.net"
    assert parts.path == "/r/m/photo/48/islphoto/123/genIslnoResize.12345678_0_1.jpg"
    query = parse_qs(parts.query)
    assert query["e"] == [str(expiry)]
    assert query["s"] == [CONTRACT["vectors"][0]["signature"]]
    # The proxy URL is not a portal image URL. The output filter keeps it (E-8).
    assert not is_portal_image_url(url)
    assert photos.proxy_url(KEY, "x", MEDIUM, expiry) is None
    assert photos.proxy_url(KEY, "m", "https://photos.zillowstatic.com/fp/a.jpg", expiry) is None


def test_expiry_is_7_to_8_days_ahead_at_utc_midnight() -> None:
    for now in (
        datetime(2026, 11, 14, 0, 0, tzinfo=UTC),
        datetime(2026, 11, 14, 23, 59, 59, tzinfo=UTC),
        datetime(2026, 11, 14, 12, 30, tzinfo=UTC),
    ):
        expiry = photos.expiry_for(now)
        ahead = expiry - now.timestamp()
        assert timedelta(days=7).total_seconds() <= ahead <= timedelta(days=8).total_seconds()
        assert expiry % 86400 == 0
    # The Worker refuses an expiry more than 9 days ahead.
    assert photos.URL_TTL + timedelta(days=1) <= timedelta(days=9)


def test_one_day_gives_one_url() -> None:
    a = photos.expiry_for(datetime(2026, 11, 14, 1, 0, tzinfo=UTC))
    b = photos.expiry_for(datetime(2026, 11, 14, 22, 0, tzinfo=UTC))
    assert a == b


# Detail filter ------------------------------------------------------------------------------------


def facts(**kw: object) -> photos.ListingFacts:
    base: dict = {"in_band": True, "sqft": 2000, "beds": 3, "baths": 2.0}
    base.update(kw)
    return photos.ListingFacts(**base)


def test_default_filter_is_the_price_band_only() -> None:
    flt = photos.DetailFilter()
    assert photos.check_filter(facts(), flt) is None
    assert photos.check_filter(facts(sqft=None, beds=None, baths=None), flt) is None
    assert photos.check_filter(facts(in_band=False), flt) == "outside_price_band"


def test_listing_below_the_square_feet_minimum_fails() -> None:
    flt = photos.DetailFilter(min_sqft=1500)
    assert photos.check_filter(facts(sqft=1499), flt) == "below_min_sqft"
    assert photos.check_filter(facts(sqft=1500), flt) is None
    # A listing with no square feet value cannot show that it passes.
    assert photos.check_filter(facts(sqft=None), flt) == "below_min_sqft"


def test_beds_and_baths_minimums() -> None:
    flt = photos.DetailFilter(min_beds=3, min_baths=2)
    assert photos.check_filter(facts(beds=2), flt) == "below_min_beds"
    assert photos.check_filter(facts(baths=1.5), flt) == "below_min_baths"
    assert photos.check_filter(facts(beds=3, baths=2.0), flt) is None
    # The price band goes first.
    assert photos.check_filter(facts(in_band=False, beds=1), flt) == "outside_price_band"


@pytest.mark.parametrize(
    "value",
    [{"min_sqft": -1}, {"min_beds": 50}, {"price_max": 2000000}, {"min_baths": "a lot"}, {"min_sqft": 1.5}],
)
def test_filter_setting_refuses_bad_values(value: dict) -> None:
    with pytest.raises(ValidationError):
        photos.DetailFilter.model_validate(value)


# Alert route without a database ------------------------------------------------------------------


def _client() -> TestClient:
    app = create_app(load_settings(make_env()))
    app.state.img_proxy = photos.ProxyConfig(key=KEY, origin=photos.DEFAULT_PROXY_ORIGIN)
    return TestClient(app, base_url=ORIGIN)


def _signed(body: bytes, ts: int | None = None) -> dict[str, str]:
    assert KEY is not None
    stamp = str(int(time.time()) if ts is None else ts)
    return {
        "Content-Type": "application/json",
        photos.TIMESTAMP_HEADER: stamp,
        photos.SIGNATURE_HEADER: photos.alert_signature(KEY, stamp, body),
    }


def test_alert_without_signature_gives_401() -> None:
    client = _client()
    assert client.post("/api/photo-proxy/alert", json={}).status_code == 401
    body = b'{"kind":"photo_proxy.test","trip_id":"test-1"}'
    headers = _signed(body)
    headers[photos.SIGNATURE_HEADER] = "A" * 43
    assert client.post("/api/photo-proxy/alert", content=body, headers=headers).status_code == 401


def test_alert_with_old_timestamp_gives_401() -> None:
    client = _client()
    body = b'{"kind":"photo_proxy.test","trip_id":"test-1"}'
    old = _signed(body, int(time.time()) - 600)
    assert client.post("/api/photo-proxy/alert", content=body, headers=old).status_code == 401
    future = _signed(body, int(time.time()) + 600)
    assert client.post("/api/photo-proxy/alert", content=body, headers=future).status_code == 401


def test_alert_without_proxy_key_gives_401() -> None:
    app = create_app(load_settings(make_env()))
    app.state.img_proxy = photos.ProxyConfig(key=None, origin=photos.DEFAULT_PROXY_ORIGIN)
    client = TestClient(app, base_url=ORIGIN)
    body = b'{"kind":"photo_proxy.test","trip_id":"test-1"}'
    assert client.post("/api/photo-proxy/alert", content=body, headers=_signed(body)).status_code == 401


def test_alert_with_large_body_is_refused() -> None:
    client = _client()
    body = b'{"kind":"photo_proxy.test","pad":"' + b"x" * 5000 + b'"}'
    assert client.post("/api/photo-proxy/alert", content=body, headers=_signed(body)).status_code == 413


def test_alert_with_large_chunked_body_is_refused() -> None:
    client = _client()
    headers = _signed(b"{}")
    headers[photos.SIGNATURE_HEADER] = "A" * 43

    def chunks():
        for _ in range(64):
            yield b"x" * 65536

    resp = client.post("/api/photo-proxy/alert", content=chunks(), headers=headers)
    assert resp.status_code == 413


class _FakeRequest:
    """Give a request with a counted body stream and no Content-Length."""

    def __init__(self, chunk: bytes, count: int) -> None:
        self.headers: dict[str, str] = {"transfer-encoding": "chunked"}
        self.chunk = chunk
        self.count = count
        self.sent = 0

    async def stream(self):
        for _ in range(self.count):
            self.sent += 1
            yield self.chunk


def test_alert_body_read_stops_at_the_limit() -> None:
    fake = _FakeRequest(b"x" * 1024, 4096)
    with pytest.raises(photos.HTTPException) as err:
        asyncio.run(photos.read_alert_body(fake))  # type: ignore[arg-type]
    assert err.value.status_code == 413
    assert fake.sent == photos.ALERT_MAX_BYTES // 1024 + 1


def test_alert_body_read_keeps_a_small_chunked_body() -> None:
    fake = _FakeRequest(b'{"a":1}', 3)
    assert asyncio.run(photos.read_alert_body(fake)) == b'{"a":1}' * 3  # type: ignore[arg-type]


def test_proxy_config_from_env(tmp_path: Path) -> None:
    key_file = tmp_path / "img_key"
    key_file.write_text(KEY_BASE64 + "\n")
    config = photos.load_proxy_config({"SCOUT_IMG_PROXY_KEY_FILE": str(key_file)})
    assert config.key == KEY and config.origin == "https://img.scoutguide.net"
    assert photos.load_proxy_config({}).key is None
    assert photos.load_proxy_config({"SCOUT_IMG_PROXY_KEY": "c2hvcnQ="}).key is None
    # A portal host, a plain http origin, a custom port, or a path is never a proxy origin.
    for origin in (
        "https://ssl.cdn-redfin.com",
        "https://photos.zillowstatic.com",
        "http://img.scoutguide.net",
        "https://img.scoutguide.net/x",
        "https://img.scoutguide.net:8443",
    ):
        env = {"SCOUT_IMG_PROXY_KEY": KEY_BASE64, "SCOUT_IMG_PROXY_ORIGIN": origin}
        config = photos.load_proxy_config(env)
        assert config.key is None and config.origin == photos.DEFAULT_PROXY_ORIGIN
    # Any valid self-hosted https:// origin (no port, no path, not a portal host) is accepted and normalized.
    for raw, expected in (
        ("https://IMG.scoutguide.net/", photos.DEFAULT_PROXY_ORIGIN),
        ("https://photos.example.org", "https://photos.example.org"),
        ("https://IMG.Example.COM/", "https://img.example.com"),
    ):
        env = {"SCOUT_IMG_PROXY_KEY": KEY_BASE64, "SCOUT_IMG_PROXY_ORIGIN": raw}
        assert photos.load_proxy_config(env) == photos.ProxyConfig(key=KEY, origin=expected)
    # The repr of the settings never shows the key.
    assert repr(KEY) not in repr(photos.ProxyConfig(key=KEY, origin="https://img.scoutguide.net"))


def test_signed_url_host_is_the_csp_image_host() -> None:
    from scout.web import security

    config = photos.load_proxy_config({"SCOUT_IMG_PROXY_KEY": KEY_BASE64})
    assert config.key is not None
    assert config.origin in security.IMG_SRC.split()[1:]
