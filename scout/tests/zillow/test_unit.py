"""Unit tests of the Zillow source (work package Z-01). No database, no network."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from scout.connectors.zillow import client as zclient
from scout.connectors.zillow.address import address_key, listing_unit_and_key, same_address
from scout.connectors.zillow.client import (
    SharedBalanceGuard,
    ZillowApiError,
    ZillowClient,
    ZillowKeyMissing,
    ZillowSchemaError,
    parse_page,
    read_key,
    search_params,
)
from scout.connectors.zillow.connector import FIRST_SWEEP_CREDITS, sweep_credit_limit
from scout.connectors.zillow.match import ListingCandidate, decide
from scout.connectors.zillow.rows import normalize, parse_property, raw_item, slim_payload
from scout.connectors.zillow.slices import (
    BAND,
    FIRST_PULL_BAND,
    MAX_REQUESTS_PER_AREA,
    Page,
    PriceSlice,
    covers_band,
    expected_requests,
    plan_slices,
    planned_rows,
    sweep,
)
from scout.egress.budget import search_run_credit_limit
from scout.ingest.connector import RejectRecord, TransientError
from scout.ingest.source_price import SourcePrice, choose_price, in_band
from tests.zillow.fixtures import make_page, make_property, ms

# ---------------------------------------------------------------- address


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("1234 East 5600 South", "1234 E 5600 S"),
        ("100 W Test Street #5", "100 W Test St Unit 5"),
        ("100 W Test St APT 05", "100 W Test St # 5"),
        ("77 N Main", "77 North Main St"),
        ("12 S Oak Dr", "12 S Oak Dr S"),
    ],
)
def test_same_address_forms(a: str, b: str) -> None:
    assert same_address(address_key(a, None, "84101"), address_key(b, None, "84101-1234"))


def test_different_unit_zip_or_street_is_not_the_same_address() -> None:
    base = address_key("100 W Test St #5", None, "84101")
    assert not same_address(base, address_key("100 W Test St #6", None, "84101"))
    assert not same_address(base, address_key("100 W Test St #5", None, "84102"))
    assert not same_address(base, address_key("102 W Test St #5", None, "84101"))


def test_unit_argument_and_house_number() -> None:
    key = address_key("1234 E 5600 S", "Unit 0B", "84121")
    assert (key.street, key.unit, key.house_number, key.postal_code) == (
        "1234 E 5600 S",
        "B",
        "1234",
        "84121",
    )
    assert key.key == "1234 e 5600 s|b|84121"


@pytest.mark.parametrize(
    ("street", "zipcode", "expected"),
    [
        # The same results as scout.connectors.realtyapi_redfin.split_unit() and address_key() of L5.
        ("100 W Test St #5", "84101-1234", ("5", "100 w test st|5|84101")),
        ("1234 E. 5600 S. Apt 4-b", "84121", ("4-B", "1234 e 5600 s|4-b|84121")),
        ("77 North Main Street", "84101", (None, "77 north main street||84101")),
        ("9 Oak Ln Unit B", None, ("B", "9 oak ln|b|")),
    ],
)
def test_listing_key_uses_the_redfin_formula(
    street: str, zipcode: str | None, expected: tuple[str | None, str]
) -> None:
    assert listing_unit_and_key(street, zipcode) == expected


# ---------------------------------------------------------------- rows


def test_parse_agent_row() -> None:
    row = parse_property(make_property(900000001, changed=ms(2026, 11, 1)))
    assert row.zpid == "900000001"
    assert row.subtype == "agent" and row.is_active
    assert row.price == 500_000
    assert row.lot_sqft == 10_890  # 0.25 acre
    assert row.price_changed_at == datetime(2026, 11, 1, 12, tzinfo=UTC)
    assert row.photo_count == 3
    assert row.portal_path == "/homedetails/900000001_zpid/"


@pytest.mark.parametrize(
    ("kwargs", "subtype"),
    [
        ({"sub": {"isFSBO": True}}, "fsbo"),
        ({"sub": {"isForAuction": True}}, "auction"),
        ({"isPreforeclosureAuction": True, "sub": {"isFSBA": True}}, "auction"),
        ({"sub": {"isBankOwned": True}}, "bank_owned"),
        ({"sub": {"isFSBA": True, "isNewConstruction": True}, "nc_type": "builderSpec"}, "new_construction"),
        ({"sub": {"isFSBA": True, "isNewConstruction": True}, "nc_type": "builderPlan"}, "builder_plan"),
        ({"sub": {"isFSBA": True, "isOpenHouse": True}}, "agent"),
    ],
)
def test_subtypes(kwargs: dict[str, Any], subtype: str) -> None:
    assert parse_property(make_property(900000002, **kwargs)).subtype == subtype


def test_off_market_row_is_not_active() -> None:
    row = parse_property(make_property(900000003, marketing="offMarket", listing_status="preForeclosure"))
    assert not row.is_active


def test_bad_rows_are_rejected() -> None:
    with pytest.raises(RejectRecord):
        parse_property(make_property(900000004) | {"zpid": None})
    with pytest.raises(RejectRecord):
        parse_property(make_property(900000004, street=""))


def test_price_zero_is_unknown_and_bad_point_is_dropped() -> None:
    row = parse_property(make_property(900000005, price=0, lat=95.0, lon=-111.0))
    assert row.price is None and not row.has_point


def test_slim_payload_has_no_portal_image_url_and_normalize_reads_it() -> None:
    prop = make_property(900000006, photos=4)
    prop["media"]["propertyPhotoLinks"]["highResolutionLink"] = "https://photos.zillowstatic.com/fp/x.jpg"
    # The first pull has a provider logo URL on a portal image host in each row.
    prop["propertyDisplayRules"]["providerLogo"] = "https://photos.zillowstatic.com/logo/x.png"
    prop["openHouseShowingList"] = [{"startTime": ms(2026, 11, 20), "link": "//www.zillow.com/x"}]
    prop["notes"] = ["plain text", "see www.zillow.com/homedetails/1_zpid/"]
    slim = slim_payload(prop)
    assert "zillowstatic" not in repr(slim) and "photos.example.invalid" not in repr(slim)
    assert "zillow.com" not in repr(slim) and "//" not in repr(slim)
    assert slim["notes"] == ["plain text"] and slim["openHouseShowingList"][0]["startTime"] == ms(
        2026, 11, 20
    )
    assert slim["propertyDisplayRules"]["mls"] == {"brokerName": "Test Realty"}
    assert "hdpView" not in slim and "daysOnZillow" not in slim
    item = raw_item(prop)
    assert item.external_id == "zillow:900000006"
    [candidate] = normalize(item)
    assert candidate.entity_type == "listing"
    assert candidate.data["photo_count"] == 4


def test_hash_ignores_daily_values() -> None:
    from scout.ingest.raw_store import content_hash

    a = make_property(900000007)
    b = make_property(900000007, daysOnZillow=99, estimates={"zestimate": 1})
    assert content_hash(raw_item(a)) == content_hash(raw_item(b))
    c = make_property(900000007, price=510_000)
    assert content_hash(raw_item(a)) != content_hash(raw_item(c))


# ---------------------------------------------------------------- slices


def test_the_band_has_no_price_limit() -> None:
    # Owner, 2026-11-20: no price band. The sweep reads each for-sale listing.
    assert BAND == PriceSlice(0, 100_000_000)
    assert BAND.split() == (PriceSlice(0, 50_000_000), PriceSlice(50_000_001, 100_000_000))
    assert FIRST_PULL_BAND == PriceSlice(225_000, 1_200_000)


def test_split_rule_gives_the_slices_of_the_first_pull() -> None:
    low, high = FIRST_PULL_BAND.split()
    assert (low, high) == (PriceSlice(225_000, 712_500), PriceSlice(712_501, 1_200_000))
    assert high.split() == (PriceSlice(712_501, 956_250), PriceSlice(956_251, 1_200_000))
    assert PriceSlice(346_876, 468_750).split()[0] == PriceSlice(346_876, 407_813)


LOW_EDGE = PriceSlice(0, 224_999)
HIGH_EDGE = PriceSlice(1_200_001, 100_000_000)


def test_plan_slices_merges_small_neighbors_and_adds_the_edge_slices() -> None:
    stored = [
        (PriceSlice(225_000, 400_000), 250),
        (PriceSlice(400_001, 600_000), 300),
        (PriceSlice(600_001, 1_200_000), 900),
    ]
    # The stored slices of the first pull get one edge slice below and one above. Edge slices do not merge.
    assert plan_slices(stored) == [
        LOW_EDGE,
        PriceSlice(225_000, 600_000),
        PriceSlice(600_001, 1_200_000),
        HIGH_EDGE,
    ]
    assert plan_slices(stored[:2]) == [
        LOW_EDGE,
        PriceSlice(225_000, 600_000),
        PriceSlice(600_001, 100_000_000),
    ]
    # A gap, an overlap or a slice outside the band gives the full band.
    assert plan_slices([stored[0], stored[2]]) == [BAND]
    assert plan_slices([*stored, (PriceSlice(1_000_000, 1_300_000), 10)]) == [BAND]
    assert plan_slices([(PriceSlice(0, 200_000_000), 5)]) == [BAND]
    assert plan_slices([]) == [BAND]


def test_plan_slices_extends_the_band_of_the_first_pull() -> None:
    # The stored slice 225,000 to 1,200,000 gives [0 to 224,999, the stored slice, 1,200,001 to 100,000,000].
    assert plan_slices([(FIRST_PULL_BAND, 10)]) == [LOW_EDGE, FIRST_PULL_BAND, HIGH_EDGE]
    full = [(LOW_EDGE, 300), (FIRST_PULL_BAND, 900), (HIGH_EDGE, 200)]
    assert plan_slices(full) == [LOW_EDGE, FIRST_PULL_BAND, HIGH_EDGE]
    assert plan_slices([(LOW_EDGE, 300), (FIRST_PULL_BAND, 100), (HIGH_EDGE, 250)]) == [
        PriceSlice(0, 1_200_000),
        HIGH_EDGE,
    ]


def test_covers_band_and_expected_requests() -> None:
    assert covers_band([PriceSlice(225_000, 700_000), PriceSlice(700_001, 1_200_000)], FIRST_PULL_BAND)
    assert not covers_band([PriceSlice(225_000, 700_000), PriceSlice(700_002, 1_200_000)], FIRST_PULL_BAND)
    # The first-pull slices do not cover the band of 2026-11-20.
    assert not covers_band([PriceSlice(225_000, 700_000), PriceSlice(700_001, 1_200_000)])
    assert covers_band([LOW_EDGE, FIRST_PULL_BAND, HIGH_EDGE])
    assert expected_requests([(BAND, 950), (BAND, None)]) == 6


def test_planned_rows_sums_the_stored_slices() -> None:
    stored = [
        (PriceSlice(225_000, 400_000), 250),
        (PriceSlice(400_001, 600_000), 300),
        (PriceSlice(600_001, 1_200_000), 900),
    ]
    assert planned_rows(plan_slices(stored), stored) == [
        (LOW_EDGE, None),
        (PriceSlice(225_000, 600_000), 550),
        (PriceSlice(600_001, 1_200_000), 900),
        (HIGH_EDGE, None),
    ]
    # A gap gives the full band with no row count.
    assert planned_rows([BAND], [stored[0], stored[2]]) == [(BAND, None)]
    assert planned_rows([BAND], [(BAND, 40)]) == [(BAND, 40)]
    assert planned_rows([BAND], []) == [(BAND, None)]


def test_the_run_limit_of_a_sweep() -> None:
    # A first sweep of the band (no stored slices, or stored slices with a gap) gets FIRST_SWEEP_CREDITS.
    assert sweep_credit_limit(planned_rows([BAND], [])) == FIRST_SWEEP_CREDITS
    assert FIRST_SWEEP_CREDITS < MAX_REQUESTS_PER_AREA
    # Stored slices with row counts get the search run limit of their pages: 2 + 3 + 5 pages.
    known = [(LOW_EDGE, 300), (PriceSlice(225_000, 600_000), 550), (PriceSlice(600_001, 100_000_000), 900)]
    assert sweep_credit_limit(planned_rows(plan_slices(known), known)) == search_run_credit_limit(2 + 3 + 5)
    assert sweep_credit_limit([(BAND, 40)]) == search_run_credit_limit(1) < FIRST_SWEEP_CREDITS
    # A new edge slice can split many times. The limit is at least FIRST_SWEEP_CREDITS.
    first_pull = [(FIRST_PULL_BAND, 900)]
    assert sweep_credit_limit(planned_rows(plan_slices(first_pull), first_pull)) == FIRST_SWEEP_CREDITS
    # A large known sweep keeps its own limit, also with an edge slice.
    many = [(PriceSlice(i * 100 + 1, (i + 1) * 100), 950) for i in range(80)]
    big = sweep_credit_limit(planned_rows(plan_slices(many), many))
    assert big == search_run_credit_limit(1 + 80 * 5 + 1) > FIRST_SWEEP_CREDITS


def _fake_market(counts: dict[int, int]) -> Any:
    """Return a page function over a synthetic market: price -> row count."""
    calls: list[tuple[PriceSlice, int]] = []

    async def fetch(s: PriceSlice, page: int) -> Page:
        calls.append((s, page))
        rows = [
            {"zpid": price * 10 + i}
            for price, n in sorted(counts.items())
            if s.low <= price <= s.high
            for i in range(n)
        ]
        total = len(rows)
        part = rows[(page - 1) * 200 : page * 200]
        return Page(total=total, total_pages=-(-total // 200), current_page=page, rows=part)

    return fetch, calls


def test_sweep_splits_until_each_slice_has_1000_rows_or_fewer() -> None:
    fetch, calls = _fake_market({300_000: 700, 500_000: 600, 900_000: 400})
    result = asyncio.run(sweep([FIRST_PULL_BAND], fetch))
    assert [r.slice for r in result.slices] == [
        PriceSlice(225_000, 468_750),
        PriceSlice(468_751, 712_500),
        PriceSlice(712_501, 1_200_000),
    ]
    assert all(r.total <= 1000 for r in result.slices)
    assert result.complete and len(result.rows()) == 1700
    # Probes: the band and [225,000, 712,500]. Pages: 4 + 3 + 2.
    assert result.probes == 2 and result.requests == 2 + 4 + 3 + 2
    assert len(calls) == result.requests


def test_a_first_sweep_of_the_band_reads_each_price() -> None:
    # Land at 40,000, homes at 300,000 and 500,000, and a home at 3,500,000 (no price band since 2026-11-20).
    fetch, calls = _fake_market({40_000: 5, 300_000: 700, 500_000: 600, 3_500_000: 3})
    result = asyncio.run(sweep([BAND], fetch))
    assert result.complete and len(result.rows()) == 1308
    assert covers_band([r.slice for r in result.slices])
    assert [r.slice for r in result.slices][:3] == [
        PriceSlice(0, 390_625),
        PriceSlice(390_626, 781_250),
        PriceSlice(781_251, 1_562_500),
    ]
    # Probes: 0 to 100,000,000 down to 0 to 781,250 (8 splits). Pages: 4 + 3 for the two slices with rows,
    # and 1 for each of the 7 other slices.
    assert result.probes == 8 and result.requests == 8 + 4 + 3 + 7
    assert result.requests < FIRST_SWEEP_CREDITS and len(calls) == result.requests


def test_sweep_with_one_price_over_1000_is_not_complete() -> None:
    fetch, _ = _fake_market({400_000: 1_200})
    result = asyncio.run(sweep([PriceSlice(400_000, 400_000)], fetch))
    assert not result.complete and result.slices[0].truncated and len(result.rows()) == 1000


def test_sweep_stops_at_the_request_limit() -> None:
    fetch, calls = _fake_market({300_000: 900})
    result = asyncio.run(sweep([BAND], fetch, max_requests=2))
    assert len(calls) == 2 and result.stopped and not result.complete


# ---------------------------------------------------------------- client


class _Resp:
    def __init__(self, status: int, body: Any = None, headers: dict[str, str] | None = None) -> None:
        self.status_code = status
        self._body = body
        self.headers = headers or {}

    def json(self) -> Any:
        if self._body is None:
            raise ValueError("no json")
        return self._body


class _Http:
    def __init__(self, resp: _Resp) -> None:
        self.resp = resp
        self.calls: list[dict[str, Any]] = []

    async def get(self, url: str, **kwargs: Any) -> _Resp:
        self.calls.append({"url": url, **kwargs})
        return self.resp


def test_search_params_and_key_header() -> None:
    assert search_params("Lehi, UT", PriceSlice(225_000, 346_875), 2) == {
        "location": "Lehi, UT",
        "listingStatus": "For_Sale",
        "listingType": "By_Owner_and_Other",
        "listPriceRange": "min:225000, max:346875",
        "page": 2,
    }
    http = _Http(_Resp(200, make_page([make_property(900000010)])))
    client = ZillowClient(http, key="fake-key-z01")
    page = asyncio.run(client.page("Lehi, UT", BAND, 1))
    assert page.total == 1 and len(page.rows) == 1
    assert http.calls[0]["url"] == "https://zillow.realtyapi.io/search/byaddress"
    assert http.calls[0]["headers"] == {"x-realtyapi-key": "fake-key-z01"}
    assert "fake-key-z01" not in http.calls[0]["url"] and "fake-key-z01" not in repr(http.calls[0]["params"])
    assert "fake-key-z01" not in repr(client)


@pytest.mark.parametrize(
    ("status", "error"),
    [(500, TransientError), (503, TransientError), (402, ZillowApiError), (404, ZillowApiError)],
)
def test_client_status_errors(status: int, error: type[Exception]) -> None:
    with pytest.raises(error):
        asyncio.run(ZillowClient(_Http(_Resp(status, {})), key="k").page("Lehi, UT", BAND, 1))


def test_schema_errors() -> None:
    with pytest.raises(ZillowSchemaError):
        parse_page({"searchResults": "x"})
    with pytest.raises(ZillowSchemaError):
        parse_page({"searchResults": [], "resultsCount": {}, "pagesInfo": {}})
    with pytest.raises(ZillowSchemaError):
        asyncio.run(ZillowClient(_Http(_Resp(200, None)), key="k").page("Lehi, UT", BAND, 1))
    wrong_page = make_page([make_property(900000011)], page=2)
    with pytest.raises(ZillowSchemaError):
        asyncio.run(ZillowClient(_Http(_Resp(200, wrong_page)), key="k").page("Lehi, UT", BAND, 1))


def test_read_key(tmp_path: Any) -> None:
    assert read_key({"SCOUT_REALTYAPI_KEY": " abc "}) == "abc"
    path = tmp_path / "key"
    path.write_text("from-file\n")
    assert read_key({"SCOUT_REALTYAPI_KEY_FILE": str(path)}) == "from-file"
    with pytest.raises(ZillowKeyMissing) as info:
        read_key({"SCOUT_REALTYAPI_KEY_FILE": str(tmp_path / "missing")})
    assert "from-file" not in str(info.value)


def test_shared_balance_guard_removes_the_balance_header() -> None:
    class Inner:
        async def request(self, method: str, url: str, **kwargs: Any) -> _Resp:
            return _Resp(200, {"a": 1}, {"X-Credits-Remaining": "19000", "content-type": "application/json"})

    resp = asyncio.run(
        SharedBalanceGuard(Inner()).request("GET", "https://x.invalid/", provider_key="p", run_id=None)
    )
    assert resp.headers == {"content-type": "application/json"} and resp.json() == {"a": 1}
    assert zclient.BALANCE_HEADER == "x-credits-remaining"


def test_shared_balance_guard_passes_each_other_provider_with_no_change() -> None:
    class Response:
        status_code = 200
        headers = {"x-credits-remaining": "15000"}

    response = Response()
    rebased: list[str] = []

    class Inner:
        async def request(self, *a: Any, **k: Any) -> Any:
            return response

    class Guard(SharedBalanceGuard):
        async def rebase_siblings(self, provider_key: str) -> None:
            rebased.append(provider_key)

    guard = Guard(Inner(), pool=object(), only_provider="realtyapi-zillow")  # type: ignore[arg-type]
    other = asyncio.run(guard.request("GET", "https://x.invalid/", provider_key="realtyapi-redfin", run_id=1))
    assert other is response and rebased == []
    own = asyncio.run(guard.request("GET", "https://x.invalid/", provider_key="realtyapi-zillow", run_id=1))
    assert "x-credits-remaining" not in own.headers and rebased == ["realtyapi-zillow"]


def test_install_budget_adds_no_second_budget_layer_to_the_worker_client() -> None:
    from types import SimpleNamespace

    from scout.connectors.zillow.connector import install_budget
    from scout.egress.budget import BudgetedClient
    from scout.jobs import run_budget

    run_budget.clear_run_limits()
    pool, plain = object(), object()
    worker = run_budget.RunBudgetEgress(pool, plain)  # type: ignore[arg-type]
    gate = SimpleNamespace(_client=worker, _pool=pool)
    install_budget(SimpleNamespace(http=gate, run_id=7), 12)  # type: ignore[arg-type]
    install_budget(SimpleNamespace(http=gate, run_id=8), 20)  # type: ignore[arg-type]
    # The gate still holds the worker client. The guard is below it, one time only.
    assert gate._client is worker
    assert isinstance(worker._inner, SharedBalanceGuard) and worker._inner.inner is plain
    assert worker._inner.only_provider == "realtyapi-zillow"
    assert run_budget.run_credit_limit(7) == 12 and run_budget.run_credit_limit(8) == 20
    client = worker.run_client(7)
    assert client._inner is worker._inner and client._run_credit_limit == 12

    # A plain egress client (tests, CLI) gets the budget layer and the guard above it.
    gate = SimpleNamespace(_client=plain, _pool=pool)
    install_budget(SimpleNamespace(http=gate, run_id=9), 5)  # type: ignore[arg-type]
    assert isinstance(gate._client, BudgetedClient) and isinstance(gate._client._inner, SharedBalanceGuard)
    assert gate._client._inner.only_provider is None
    run_budget.clear_run_limits()


def test_shared_balance_guard_rebases_siblings_only_after_http_200() -> None:
    class Inner:
        def __init__(self, status: int) -> None:
            self.status = status

        async def request(self, method: str, url: str, **kwargs: Any) -> _Resp:
            return _Resp(self.status, {})

    class Guard(SharedBalanceGuard):
        calls: list[str] = []

        async def rebase_siblings(self, provider_key: str) -> None:
            self.calls.append(provider_key)

    for status in (200, 500, 402):
        asyncio.run(
            Guard(Inner(status), pool=object()).request(  # type: ignore[arg-type]
                "GET", "https://x.invalid/", provider_key="realtyapi-zillow", run_id=None
            )
        )
    assert Guard.calls == ["realtyapi-zillow"]


# ---------------------------------------------------------------- match


def _cand(
    listing_id: int,
    street: str,
    dist: float | None,
    *,
    zipcode: str = "84101",
    unit: str | None = None,
    other: bool = False,
) -> ListingCandidate:
    return ListingCandidate(listing_id, address_key(street, unit, zipcode), dist, other)


def test_match_address_first() -> None:
    row = address_key("100 West Test Street", None, "84101")
    by_number = [_cand(1, "100 W Test St", 300.0), _cand(2, "100 W Other St", 5.0)]
    assert decide(row, by_number, []).method == "address"  # type: ignore[union-attr]
    assert decide(row, by_number, []).listing_id == 1  # type: ignore[union-attr]


def test_match_point_rules() -> None:
    row = address_key("100 W Test St", None, "84101")
    # A neighbor house with another number at 20 m is no point match.
    assert decide(row, [], [_cand(3, "104 W Test St", 20.0)]) is None
    # A listing with no house number at 20 m is a point match.
    assert decide(row, [], [_cand(4, "Lot 7 Test Subdivision", 20.0)]).method == "point"  # type: ignore[union-attr]
    # 40 m or more is no match.
    assert decide(row, [], [_cand(5, "Lot 7 Test Subdivision", 40.0)]) is None
    # A listing with an other zpid is no point match.
    assert decide(row, [], [_cand(6, "Lot 7 Test Subdivision", 5.0, other=True)]) is None
    # Two listings at the same distance: no match.
    assert decide(row, [], [_cand(7, "Lot 7 A", 10.0), _cand(8, "Lot 8 A", 10.3)]) is None


def test_match_loose_rule() -> None:
    row = address_key("100 W Test Street", None, "84101")
    one = [_cand(9, "100 S Test Ln #4", 60.0)]
    assert decide(row, one, []).method == "loose"  # type: ignore[union-attr]
    assert decide(row, [_cand(9, "100 S Test Ln", 200.0)], []) is None
    assert decide(row, [_cand(9, "100 S Test Ln", 60.0), _cand(10, "100 N Test Ln", 70.0)], []) is None


# ---------------------------------------------------------------- source price

NOW = datetime(2026, 11, 14, 12, tzinfo=UTC)


def _price(
    source: int,
    rank: int,
    price: int,
    *,
    changed: datetime | None = None,
    listed: datetime | None = None,
    active: bool = True,
    seen: datetime | None = NOW,
) -> SourcePrice:
    return SourcePrice(source, rank, price, changed, None, listed, active, seen)


def test_newer_price_is_shown() -> None:
    redfin = _price(1, 50, 500_000, listed=NOW - timedelta(days=30))
    zillow = _price(2, 60, 490_000, changed=NOW - timedelta(days=2))
    assert choose_price([redfin, zillow], now=NOW) is zillow
    old_change = _price(2, 60, 490_000, changed=NOW - timedelta(days=60))
    assert choose_price([redfin, old_change], now=NOW) is redfin


def test_no_change_time_on_either_side_gives_redfin() -> None:
    redfin = _price(1, 50, 500_000, listed=NOW - timedelta(days=30))
    zillow = _price(2, 60, 490_000, listed=NOW - timedelta(days=29))
    assert choose_price([redfin, zillow], now=NOW) is redfin


def test_an_old_zillow_price_does_not_override_a_fresher_redfin_price() -> None:
    """Owner, 2026-11-20: the owner-and-other sweep stops to refresh the Zillow price of a Redfin listing."""
    # The Zillow price changed 5 days ago. The sweep last saw it 3 days ago.
    zillow = _price(2, 60, 490_000, changed=NOW - timedelta(days=5), seen=NOW - timedelta(days=3))
    # Redfin refreshes each day. It changed its price today (an observed change).
    redfin_today = SourcePrice(1, 50, 480_000, None, NOW, NOW - timedelta(days=30), True, NOW)
    assert choose_price([redfin_today, zillow], now=NOW) is redfin_today
    # The same day as the Zillow change: Redfin wins (rule 5).
    redfin_same_day = SourcePrice(1, 50, 485_000, None, NOW - timedelta(days=5), None, True, NOW)
    assert choose_price([redfin_same_day, zillow], now=NOW) is redfin_same_day
    # No Redfin change: the newer Zillow change stays until STALE_AFTER after its last sighting.
    redfin_old = _price(1, 50, 500_000, listed=NOW - timedelta(days=30))
    assert choose_price([redfin_old, zillow], now=NOW) is zillow
    gone = _price(2, 60, 490_000, changed=NOW - timedelta(days=5), seen=NOW - timedelta(days=8))
    assert choose_price([redfin_old, gone], now=NOW) is redfin_old


def test_inactive_and_stale_prices_are_not_shown() -> None:
    redfin = _price(1, 50, 500_000)
    off = _price(2, 60, 400_000, changed=NOW, active=False)
    stale = _price(3, 60, 410_000, changed=NOW, seen=NOW - timedelta(days=10))
    assert choose_price([redfin, off, stale], now=NOW) is redfin
    assert choose_price([off], now=NOW) is None
    # Owner, 2026-11-20: no price band. Each price is in the band.
    assert in_band(None) and in_band(225_000) and in_band(1_200_001) and in_band(40_000)
