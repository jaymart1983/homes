"""AG-5 unit tests: the agent photo URL and the size rule of the run manifest. No database.

Sources: subsystem-ai-agents.md section 4.3, PLAN.md section 13.7 row AG-5.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator

from scout.api import agent_manifest as am
from scout.api import photos
from scout.api.app import create_app
from scout.api.config import load_settings
from tests.app.conftest import ORIGIN, make_env

CONTRACT = json.loads(
    (Path(__file__).resolve().parents[2] / "contracts" / "img-proxy-signing.json").read_text()
)
KEY = bytes.fromhex(CONTRACT["test_hmac_hex"])
AGENT_CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "agent"
MANIFEST_V = Draft202012Validator(json.loads((AGENT_CONTRACT / "manifest.schema.json").read_text()))
MEDIUM = "https://ssl.cdn-redfin.com/photo/48/islphoto/123/genIslnoResize.12345678_0_1.jpg"


def test_agent_url_matches_the_contract_vector() -> None:
    vector = next(v for v in CONTRACT["vectors"] if v["purpose"] == "agent")
    assert "agent" in CONTRACT["signature"]["purposes"]
    source = CONTRACT["source_origin"] + vector["path"]
    url = photos.agent_proxy_url(KEY, vector["size"], source, vector["expiry"])
    assert url == (
        f"https://img.scoutguide.net/r/{vector['size']}{vector['path']}"
        f"?e={vector['expiry']}&s={vector['signature']}&a=1"
    )


def test_agent_url_is_not_a_view_url_and_not_a_keep_url() -> None:
    url = photos.agent_proxy_url(KEY, "m", MEDIUM, 1767312000)
    assert url is not None and url.endswith("&a=1")
    signature = url.split("&s=")[1].split("&")[0]
    path = photos.source_path(MEDIUM)
    assert path is not None
    assert signature == photos.url_signature(KEY, "agent", "m", path, 1767312000)
    for purpose in ("view", "keep"):
        assert signature != photos.url_signature(KEY, purpose, "m", path, 1767312000)
    # The UI signer does not make an agent URL.
    assert photos.proxy_url(KEY, "m", MEDIUM, 1767312000, purpose="agent") is None
    assert "agent" not in photos.PURPOSES


def test_agent_url_refuses_other_hosts_and_sizes() -> None:
    assert photos.agent_proxy_url(KEY, "x", MEDIUM, 1767312000) is None
    assert photos.agent_proxy_url(KEY, "m", None, 1767312000) is None
    for bad in (
        "https://photos.zillowstatic.com/fp/a.jpg",
        "http://ssl.cdn-redfin.com/photo/48/a.jpg",
        "https://ssl.cdn-redfin.com/other/48/a.jpg",
        "https://ssl.cdn-redfin.com/photo/48/a.jpg?x=1",
    ):
        assert photos.agent_proxy_url(KEY, "m", bad, 1767312000) is None


def test_manifest_token_form() -> None:
    assert am.MANIFEST_TOKEN_RE.fullmatch("A" * 43)
    for bad in ("", "A" * 42, "A" * 44, "A" * 42 + "/", "A" * 42 + "=", "A" * 42 + "\n"):
        assert not am.MANIFEST_TOKEN_RE.fullmatch(bad)


def _listing(lid: int, n_photos: int, text_chars: int = 6000) -> dict:
    url = "https://img.scoutguide.net/r/m/photo/48/islphoto/123/genIslnoResize.12345678_0_1.jpg"
    return {
        "listing_id": lid,
        "untrusted_listing_text": "x" * text_chars,
        "photos": [
            {
                "seq": i,
                "photo_key": f"12345678_{i}_1",
                "room_tag": None,
                "medium_url": f"{url}?e=1767312000&s=AAAAAAAAAAAAAAAAAAAAAA&a=1",
                "large_url": f"{url}?e=1767312000&s=AAAAAAAAAAAAAAAAAAAAAA&a=1",
            }
            for i in range(n_photos)
        ],
    }


def test_fit_keeps_a_small_manifest() -> None:
    manifest = {"listings": [_listing(i, 30) for i in range(1, 6)]}
    body, cap = am.fit_manifest(manifest)
    assert cap is None
    assert json.loads(body) == manifest


def test_fit_cuts_the_photo_lists_of_a_large_manifest() -> None:
    # 40 listings with 200 photos each are about 2.7 MB.
    manifest = {"listings": [_listing(i, 200) for i in range(1, 41)]}
    assert len(am.encode(manifest)) > 2 * am.MAX_MANIFEST_BYTES
    body, cap = am.fit_manifest(manifest)
    assert len(body) < am.MAX_MANIFEST_BYTES
    assert cap is not None and 20 <= cap < 200
    out = json.loads(body)
    assert len(out["listings"]) == 40
    for listing in out["listings"]:
        # Each listing keeps its first photos in seq order.
        assert [p["seq"] for p in listing["photos"]] == list(range(cap))
        assert len(listing["untrusted_listing_text"]) == 6000


def test_fit_cuts_only_the_long_photo_lists() -> None:
    listings = [_listing(i, 200) for i in range(1, 21)] + [_listing(i, 12) for i in range(21, 41)]
    body, cap = am.fit_manifest({"listings": listings})
    assert len(body) < am.MAX_MANIFEST_BYTES and cap is not None and cap > 12
    out = json.loads(body)
    assert all(len(x["photos"]) == cap for x in out["listings"][:20])
    assert all(len(x["photos"]) == 12 for x in out["listings"][20:])


def test_fit_keeps_the_full_photo_count() -> None:
    # A cut list must show the cut. photo_count keeps the count before the cut.
    listings = [{**_listing(i, 200), "photo_count": 200} for i in range(1, 41)]
    body, cap = am.fit_manifest({"listings": listings})
    assert cap is not None and cap < 200
    for listing in json.loads(body)["listings"]:
        assert listing["photo_count"] == 200
        assert len(listing["photos"]) == cap < listing["photo_count"]


@pytest.mark.parametrize(
    "count,ok", [(None, True), (0, True), (200, True), (-1, False), (201, False), ("3", False)]
)
def test_contract_photo_count(count: object, ok: bool) -> None:
    doc = copy.deepcopy(
        json.loads((AGENT_CONTRACT / "examples" / "manifest.candidates.example.json").read_text())
    )
    if count is not None:
        doc["listings"][0]["photo_count"] = count
    assert MANIFEST_V.is_valid(doc) is ok


def test_listing_part_form() -> None:
    assert am.parse_listing_part("1") == 1
    assert am.parse_listing_part("123456789012") == 123456789012
    for bad in ("", "0", "01", "-1", "1.0", "1e3", "x", "1234567890123", " 1"):
        assert am.parse_listing_part(bad) is None, bad


def test_refusal_body_is_a_contract_error_object() -> None:
    refusal = am.ManifestRefusal(403, "lease_expired", "The manifest token is not valid.")
    assert refusal.body() == {
        "error": {"code": "lease_expired", "message": "The manifest token is not valid."}
    }


def test_wrong_token_form_gets_403_with_no_database() -> None:
    # The app has no database pool here. The route refuses the token before each database read.
    client = TestClient(create_app(load_settings(make_env())), base_url=ORIGIN)
    for token in ("1", "short", "A" * 42, "A" * 44, "A" * 42 + "."):
        r = client.get(f"/agent/m/{token}")
        assert r.status_code == 403, token
        assert r.json()["error"]["code"] == "lease_expired"
        assert r.headers["cache-control"] == "no-store"
    assert client.post("/agent/m/" + "A" * 43).status_code == 405
    # The listing manifest route refuses a bad token and a bad listing ID before each database read.
    for path, code in (
        ("/agent/m/short/5", "lease_expired"),
        ("/agent/m/" + "A" * 43 + "/0", "not_in_claim"),
        ("/agent/m/" + "A" * 43 + "/x", "not_in_claim"),
    ):
        r = client.get(path)
        assert r.status_code == 403, path
        assert r.json()["error"]["code"] == code, path
        assert r.headers["cache-control"] == "no-store"
