"""Unit tests of the RealtyAPI Redfin client (work package L4).

The client sends each request through an HTTP object of scout.egress. These tests give it a fake sender
that records each request and returns a synthetic fixture. No test sends a request to the network.
The database test with the real egress client is tests/egress/test_realtyapi_client_db.py.
"""

from __future__ import annotations

import asyncio
import json
import logging
import pickle
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from scout.connectors import realtyapi_redfin_client as c
from scout.connectors.models_redfin import SearchSchemaFailure
from scout.connectors.search_parts import SearchPart, SearchRequest

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "redfin_synthetic"
FAKE_KEY = "fake-realtyapi-key-L4-" + "3b9d7e1a"
RING = [[-111.95, 40.40], [-111.80, 40.40], [-111.80, 40.50], [-111.95, 40.50], [-111.95, 40.40]]


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


@dataclass
class FakeResponse:
    status_code: int
    headers: Mapping[str, str]
    content: bytes


@dataclass
class FakeHttp:
    """A sender with the interface of GatedHttp. It records each request and returns one response."""

    body: bytes = b"{}"
    status: int = 200
    headers: dict[str, str] = field(
        default_factory=lambda: {"X-Credits-Limit": "20000", "x-credits-remaining": "19876"}
    )
    calls: list[dict[str, Any]] = field(default_factory=list)

    async def request(self, method: str, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append({"method": method, "url": url, **kwargs})
        return FakeResponse(self.status, self.headers, self.body)


def client(http: FakeHttp) -> c.RealtyApiRedfinClient:
    return c.RealtyApiRedfinClient(http, c.ApiKey(FAKE_KEY))


def polygon_part() -> SearchPart:
    return SearchPart(7, "realtyapi-redfin", 3, "polygon", {"polygon": RING}, label="ut-lehi-1")


def location_part() -> SearchPart:
    return SearchPart(8, "realtyapi-redfin", 3, "location", {"locationName": "Lehi, UT"})


def run(coro: Any) -> Any:
    return asyncio.run(coro)


# ---------------------------------------------------------------- requests


def test_a_polygon_search_sends_one_get_to_the_bypolygon_endpoint() -> None:
    http = FakeHttp(body=fixture_bytes("search_page.json"))
    page = run(client(http).search(polygon_part()))
    assert len(http.calls) == 1
    call = http.calls[0]
    assert call["method"] == "GET"
    assert call["url"] == "https://redfin.realtyapi.io/search/bypolygon"
    assert call["params"] == {
        "searchType": "For_Sale",
        "status": "Active_ComingSoon_UnderContract",
        "resultCount": 1000,
        "page": 1,
        "polygon": "-111.95 40.4,-111.8 40.4,-111.8 40.5,-111.95 40.5,-111.95 40.4",
    }
    assert call["headers"] == {"accept": "application/json", "x-realtyapi-key": FAKE_KEY}
    assert set(call) == {"method", "url", "params", "headers"}
    assert FAKE_KEY not in call["url"] and FAKE_KEY not in json.dumps(call["params"])
    assert page.part_id == 7 and page.page == 1
    assert len(page.rows) == 12 and page.row_count == 12 and page.next_page is False
    assert page.usage == c.UsageInfo(credits_limit=20000, credits_remaining=19876)
    assert page.warnings == {"status_unknown_code": 1, "status_null": 2}


def test_a_location_search_sends_the_location_name_and_the_page() -> None:
    http = FakeHttp(body=fixture_bytes("search_page_empty.json"))
    page = run(client(http).search(location_part(), page=2))
    call = http.calls[0]
    assert call["url"] == "https://redfin.realtyapi.io/search/bylocation"
    assert call["params"] == {
        "searchType": "For_Sale",
        "status": "Active_ComingSoon_UnderContract",
        "resultCount": 1000,
        "page": 2,
        "locationName": "Lehi, UT",
    }
    assert page.page == 2 and page.rows == ()


def test_a_prepared_search_request_keeps_its_search_type() -> None:
    http = FakeHttp(body=fixture_bytes("search_page_empty.json"))
    req = SearchRequest("/search/bylocation", {"locationName": "Lehi, UT", "searchType": "Sold", "page": 1})
    run(client(http).search_request(req))
    assert http.calls[0]["params"]["searchType"] == "Sold"


def test_a_part_of_another_provider_is_refused() -> None:
    http = FakeHttp()
    part = SearchPart(9, "realtyapi-realtor", 3, "location", {"locationName": "Lehi, UT"})
    with pytest.raises(ValueError, match="another provider"):
        run(client(http).search(part))
    assert http.calls == []


def test_a_detail_request_sends_the_two_ids() -> None:
    http = FakeHttp(body=fixture_bytes("detail.json"))
    record = run(client(http).detail(c.ListingRef("990000001", "880000001")))
    call = http.calls[0]
    assert call["url"] == "https://redfin.realtyapi.io/detailsbyid"
    assert call["params"] == {"property_id": "990000001", "listing_id": "880000001"}
    assert call["headers"]["x-realtyapi-key"] == FAKE_KEY
    assert record.ref == c.ListingRef("990000001", "880000001")
    assert record.details.insurance_estimate == 1200
    assert record.details.listing_office == "Example Realty"
    assert record.warnings == ()
    assert "avm" not in record.payload and "aboveTheFold" in record.payload
    assert record.usage.credits_remaining == 19876


def test_a_detail_for_other_ids_gives_a_warning() -> None:
    http = FakeHttp(body=fixture_bytes("detail.json"))
    record = run(client(http).detail(c.ListingRef("990000002", "880000002")))
    assert record.warnings == ("detail_listing_id_differs", "detail_property_id_differs")


@pytest.mark.parametrize(("pid", "lid"), [("", "1"), ("1", "x"), ("12 3", "1"), (1, "1")])
def test_a_listing_ref_needs_digit_strings(pid: Any, lid: Any) -> None:
    with pytest.raises(ValueError):
        c.ListingRef(pid, lid)


# ---------------------------------------------------------------- polygon parameter


def test_the_polygon_parameter_is_longitude_first_and_closed() -> None:
    assert c.polygon_param([(-111.9, 40.4), (-111.8, 40.4), (-111.8, 40.5), (-111.9, 40.4)]) == (
        "-111.9 40.4,-111.8 40.4,-111.8 40.5,-111.9 40.4"
    )
    assert c.polygon_param([(-1.0, 0.0), (1.1234567, 0.0), (1.0, 1.0), (-1.0, 0.0)]).split(",")[1] == (
        "1.123457 0"
    )
    with pytest.raises(ValueError, match="closed"):
        c.polygon_param([(-111.9, 40.4), (-111.8, 40.4), (-111.8, 40.5), (-111.9, 40.5)])
    with pytest.raises(ValueError):
        c.polygon_param([(40.4, -111.9), (40.4, -111.8), (40.5, -111.8), (40.4, -111.9)])


# ---------------------------------------------------------------- usage headers


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"x-credits-limit": "250", "x-credits-remaining": "233"}, c.UsageInfo(250, 233)),
        ({"X-Credits-Remaining": "0"}, c.UsageInfo(None, 0)),
        ({"x-credits-limit": "", "x-credits-remaining": "-1"}, c.UsageInfo(None, None)),
        ({"x-credits-remaining": "12.5"}, c.UsageInfo(None, None)),
        ({}, c.UsageInfo(None, None)),
    ],
)
def test_usage_reads_the_two_credit_headers(headers: dict[str, str], expected: c.UsageInfo) -> None:
    assert c.parse_usage(headers) == expected
    assert client(FakeHttp()).usage(headers) == expected


# ---------------------------------------------------------------- errors


@pytest.mark.parametrize(
    ("status", "category"),
    [
        (401, "auth"),
        (403, "auth"),
        (402, "no_credits"),
        (400, "bad_request"),
        (404, "bad_request"),
        (429, "rate_limit"),
        (500, "server"),
        (502, "server"),
        (503, "server"),
        (504, "server"),
        (418, "other"),
        (201, "other"),
    ],
)
def test_a_status_other_than_200_raises_with_its_category(status: int, category: str) -> None:
    http = FakeHttp(
        status=status,
        body=b'{"message": "error"}',
        headers={"Retry-After": "30", "x-credits-remaining": "100"},
    )
    with pytest.raises(c.RealtyApiHttpError) as info:
        run(client(http).search(location_part()))
    err = info.value
    assert err.status_code == status and err.category == category
    assert err.retry_after_s == 30.0
    assert err.usage.credits_remaining == 100
    assert FAKE_KEY not in str(err) and "Lehi" not in str(err)
    assert len(http.calls) == 1  # The client does not retry. Work package L8 holds the stop rules.


def test_a_body_that_is_not_json_raises() -> None:
    for body in (b"<html>busy</html>", b"", b"\xff\xfe"):
        with pytest.raises(c.RealtyApiResponseError):
            run(client(FakeHttp(body=body)).search(location_part()))
        with pytest.raises(c.RealtyApiResponseError):
            run(client(FakeHttp(body=body)).detail(c.ListingRef("1", "2")))


def test_a_page_with_3_percent_bad_rows_gives_no_page_and_keeps_the_raw_response() -> None:
    http = FakeHttp(body=fixture_bytes("search_page_3pct_bad.json"))
    with pytest.raises(SearchSchemaFailure) as info:
        run(client(http).search(polygon_part()))
    failure = info.value
    assert failure.row_count == 100 and len(failure.rejects) == 3
    assert isinstance(failure.raw, dict) and len(failure.raw["searchResults"]) == 100
    assert failure.usage == c.UsageInfo(20000, 19876)


def test_a_page_with_2_percent_bad_rows_gives_the_good_rows() -> None:
    page = run(client(FakeHttp(body=fixture_bytes("search_page_2pct_bad.json"))).search(polygon_part()))
    assert len(page.rows) == 98 and len(page.rejects) == 2
    assert page.next_page is False


def test_a_bad_detail_raises_a_detail_schema_error() -> None:
    data = json.loads(fixture_bytes("detail.json"))
    data["details"]["belowTheFold"]["publicRecordsInfo"]["basicInfo"]["numStories"] = "two"
    http = FakeHttp(body=json.dumps(data).encode())
    with pytest.raises(c.DetailSchemaError, match="numStories"):
        run(client(http).detail(c.ListingRef("990000001", "880000001")))


# ---------------------------------------------------------------- key


def test_the_key_is_hidden_in_repr_str_and_pickle() -> None:
    key = c.ApiKey(f"  {FAKE_KEY}\n")
    assert FAKE_KEY not in repr(key) and FAKE_KEY not in str(key) and FAKE_KEY not in f"{key}"
    assert key.header() == {"x-realtyapi-key": FAKE_KEY}
    assert key.last4() == FAKE_KEY[-4:]
    with pytest.raises(TypeError):
        pickle.dumps(key)
    cl = client(FakeHttp())
    assert FAKE_KEY not in repr(cl) and FAKE_KEY not in repr(vars(cl))


@pytest.mark.parametrize(
    "value", ["", "   ", "short", "has space inside", "line\r\nX-Evil: 1", "x" * 513, None]
)
def test_a_bad_key_is_refused(value: Any) -> None:
    with pytest.raises(c.RealtyApiKeyError) as info:
        c.ApiKey(value)
    if value and value.strip():
        assert value.strip() not in str(info.value)


def test_the_client_needs_an_api_key_object() -> None:
    with pytest.raises(c.RealtyApiKeyError):
        c.RealtyApiRedfinClient(FakeHttp(), FAKE_KEY)  # type: ignore[arg-type]


def test_the_key_comes_from_the_variable_or_the_file(tmp_path: Path) -> None:
    assert c.ApiKey.from_env({"SCOUT_REALTYAPI_KEY": FAKE_KEY}).header()["x-realtyapi-key"] == FAKE_KEY
    path = tmp_path / "realtyapi_key"
    path.write_text(FAKE_KEY + "\n", encoding="utf-8")
    key = c.ApiKey.from_env({"SCOUT_REALTYAPI_KEY_FILE": str(path)})
    assert key.header()["x-realtyapi-key"] == FAKE_KEY
    missing = tmp_path / "missing"
    with pytest.raises(c.RealtyApiKeyError) as info:
        c.ApiKey.from_env({"SCOUT_REALTYAPI_KEY_FILE": str(missing)})
    assert str(missing) in str(info.value)
    assert c.DEFAULT_KEY_FILE == "/run/secrets/realtyapi_key"


def test_no_log_line_holds_the_key_or_a_listing_value(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    data = json.loads(fixture_bytes("search_page_2pct_bad.json"))
    run(client(FakeHttp(body=json.dumps(data).encode())).search(polygon_part()))
    with pytest.raises(SearchSchemaFailure):
        run(client(FakeHttp(body=fixture_bytes("search_page_3pct_bad.json"))).search(polygon_part()))
    with pytest.raises(c.RealtyApiHttpError):
        run(client(FakeHttp(status=401)).detail(c.ListingRef("990000001", "880000001")))
    bad = json.loads(fixture_bytes("detail.json"))
    bad["details"]["belowTheFold"]["publicRecordsInfo"]["basicInfo"]["numStories"] = "Example Way"
    with pytest.raises(c.DetailSchemaError):
        run(client(FakeHttp(body=json.dumps(bad).encode())).detail(c.ListingRef("990000001", "880000001")))
    assert caplog.records
    text = caplog.text
    for value in (FAKE_KEY, "Call for price", "Example Way", "Testville", "990000200", "SYN00", "Test Agent"):
        assert value not in text


# ---------------------------------------------------------------- egress rule (E-2)


def test_the_client_modules_import_no_http_library() -> None:
    import ast

    root = Path(c.__file__).parent
    banned = {"httpx", "requests", "urllib.request", "socket", "aiohttp", "urllib3", "http.client"}
    for name in ("realtyapi_redfin_client.py", "models_redfin.py"):
        tree = ast.parse((root / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert not {a.name for a in node.names} & banned
            elif isinstance(node, ast.ImportFrom):
                assert (node.module or "") not in banned
