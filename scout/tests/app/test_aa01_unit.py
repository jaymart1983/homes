"""AA-01 unit tests: the device token form, the device token gate and the request limit. No database.

Rules under test (PLAN.md section 10 item 5, row AA-01):
- A device token has the prefix sgd_ and 256 random bits.
- A request with a device token gets 403 on each route other than GET /api/near. The gate does not
  examine if the token is valid. The form of the credential decides.
- A request with no device token passes the gate with no change.
- The pair links carry the token only in the URL fragment.
- One token gets a limited number of /api/near answers each minute.
"""

from __future__ import annotations

import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from scout.auth import device_tokens as dt


def test_new_token_form() -> None:
    a, b = dt.new_device_token(), dt.new_device_token()
    assert a != b
    assert a.startswith("sgd_")
    assert dt.TOKEN_RE.fullmatch(a)
    # 32 random bytes give 43 URL-safe characters.
    assert len(a) == len("sgd_") + 43


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("Bearer sgd_abc", "sgd_abc"),
        ("bearer sgd_abc", "sgd_abc"),
        ("BEARER   sgd_abc  ", "sgd_abc"),
        ("Bearer", None),
        ("Bearer ", None),
        ("Basic sgd_abc", None),
        ("", None),
        (None, None),
        ("Bearer a b", None),
    ],
)
def test_bearer_value(header: str | None, expected: str | None) -> None:
    assert dt.bearer_value(header) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("sgd_abc", True),
        ("SGD_abc", True),
        ("sgd_", True),
        ("sgdabc", False),
        ("eyJhbGciOi", False),
        (None, False),
    ],
)
def test_looks_like_device_token(value: str | None, expected: bool) -> None:
    assert dt.looks_like_device_token(value) is expected


def test_token_hash_is_keyed_and_separate_from_the_session_hash() -> None:
    from scout.auth.sessions import token_hash as session_hash

    key = b"k" * 32
    token = dt.new_device_token()
    assert dt.device_token_hash(key, token) != dt.device_token_hash(b"x" * 32, token)
    assert dt.device_token_hash(key, token) != session_hash(key, token)
    assert len(dt.device_token_hash(key, token)) == 32


def test_pair_links_hold_the_token_in_the_fragment_only() -> None:
    token = dt.new_device_token()
    links = dt.pair_links("https://app.scoutguide.net", token)
    assert links["qr_url"] == f"https://app.scoutguide.net/car/pair#{token}"
    assert links["phone_url"] == f"net.scoutguide.app.car://pair#{token}"
    for url in links.values():
        before, _, after = url.partition("#")
        assert token not in before
        assert after == token


def _gate_client() -> TestClient:
    async def ok(request: Request) -> PlainTextResponse:
        return PlainTextResponse("ok")

    methods = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"]
    app = Starlette(
        routes=[
            Route("/api/near", ok, methods=methods),
            Route("/{rest:path}", ok, methods=methods),
        ]
    )
    app.add_middleware(dt.DeviceTokenGate)
    return TestClient(app)


DEVICE = {"Authorization": "Bearer sgd_" + "a" * 43}


def test_gate_passes_get_near() -> None:
    client = _gate_client()
    assert client.get("/api/near", headers=DEVICE).status_code == 200
    assert client.get("/api/near?lat=1&lon=2", headers=DEVICE).status_code == 200


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"])
def test_gate_refuses_each_other_method_on_near(method: str) -> None:
    assert _gate_client().request(method, "/api/near", headers=DEVICE).status_code == 403


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/api/near/",
        "/api/near/1",
        "/api/nearby",
        "/API/NEAR",
        "/api//near",
        "/api/near%2F",
        "/api/listings.geojson",
        "/api/auth/me",
        "/api/auth/device-tokens",
        "/mcp",
        "/oauth/token",
        "/healthz",
    ],
)
def test_gate_refuses_each_other_path(path: str) -> None:
    response = _gate_client().get(path, headers=DEVICE)
    assert response.status_code == 403, path
    assert response.json() == {"detail": dt.GATE_MESSAGE}
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    "headers",
    [
        {"Authorization": "bearer SGD_abc"},
        {"Authorization": "Bearer sgd_"},
        {"Authorization": "Bearer   sgd_abc"},
    ],
)
def test_gate_matches_the_token_form_in_each_case(headers: dict[str, str]) -> None:
    assert _gate_client().get("/api/listings.geojson", headers=headers).status_code == 403


def test_gate_refuses_when_one_of_two_authorization_headers_is_a_device_token() -> None:
    client = _gate_client()
    response = client.get(
        "/api/listings.geojson",
        headers=[("Authorization", "Bearer other"), ("Authorization", "Bearer sgd_abc")],
    )
    assert response.status_code == 403


@pytest.mark.parametrize(
    "headers", [{}, {"Authorization": "Bearer eyJhbGciOi"}, {"Authorization": "Basic c2dkXzE6eA=="}]
)
def test_gate_does_not_change_other_requests(headers: dict[str, str]) -> None:
    client = _gate_client()
    assert client.get("/api/listings.geojson", headers=headers).status_code == 200
    assert client.post("/mcp", headers=headers).status_code == 200


def test_rate_limit_window() -> None:
    limit = dt.RequestLimit(max_requests=3, window_seconds=60)
    assert [limit.allow(1, now=t) for t in (0.0, 1.0, 2.0)] == [0, 0, 0]
    # The fourth request in the window is refused. The value is the wait in seconds.
    assert limit.allow(1, now=3.0) == 57
    # Another token has its own count.
    assert limit.allow(2, now=3.0) == 0
    # The first request leaves the window after 60 seconds.
    assert limit.allow(1, now=60.5) == 0
    assert limit.allow(1, now=60.6) > 0


def test_rate_limit_drops_old_keys() -> None:
    limit = dt.RequestLimit(max_requests=1, window_seconds=10, max_keys=2)
    limit.allow(1, now=0.0)
    limit.allow(2, now=1.0)
    limit.allow(3, now=20.0)
    assert limit.size() <= 2


def test_marker_and_row_text_have_no_part_here() -> None:
    """The server sends plain fields. The car app makes the row text. The scope name is fixed."""
    assert dt.SCOPE_NEAR_READ == "near:read"
    assert dt.NEAR_PATH == "/api/near"
