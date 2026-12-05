"""Market rate estimate (scout.core.mortgage_rates): CFPB fixture, weighted median, PMMS file, queries and the
choice of the rate of a listing. A fake http object stands in for the egress chain. No network.

Fixtures (tests/fixtures/mortgage):
- cfpb_rate_checker.json: the documented CFPB answer shape (the real endpoint answered 404 on 2026-11-18).
- PMMS_history_tail.csv: the header and the last rows of the real Freddie Mac file of 2026-11-18.
"""

from __future__ import annotations

import asyncio
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest

from scout.core import mortgage as m
from scout.core import mortgage_rates as mr

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "mortgage"
TODAY = date(2026, 11, 18)


class FakeHttp:
    def __init__(self, *responses: httpx.Response) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        self.calls.append({"method": method, "url": url, **kwargs})
        return self.responses.pop(0)


def test_cfpb_fixture_gives_the_weighted_median() -> None:
    dist, as_of, median = mr.parse_cfpb((FIXTURES / "cfpb_rate_checker.json").read_bytes(), today=TODAY)
    assert dist == {"6.250": 2, "6.375": 5, "6.500": 9, "6.625": 4, "6.750": 1}
    assert as_of == date(2026, 11, 17) and median == 6.5


def test_weighted_median_edges() -> None:
    assert mr.weighted_median({"6.0": 1, "7.0": 1}) == 6.5
    assert mr.weighted_median({"6.0": 3}) == 6.0
    with pytest.raises(mr.RateSourceError):
        mr.weighted_median({"6.0": 0})


def test_bad_cfpb_answers_are_refused() -> None:
    for raw in (
        b"<!DOCTYPE html><html>Not found</html>",
        b"{}",
        b'{"data": {"x": 3, "30": 2, "6.5": -1}}',
        b"[]",
    ):
        with pytest.raises(mr.RateSourceError):
            mr.parse_cfpb(raw, today=TODAY)
    _, as_of, _ = mr.parse_cfpb(b'{"data": {"6.5": 2}, "timestamp": "soon"}', today=TODAY)
    assert as_of == TODAY


def test_pmms_file_gives_the_newest_row_of_each_term() -> None:
    rows = mr.parse_pmms((FIXTURES / "PMMS_history_tail.csv").read_bytes())
    assert rows == [
        {"term_years": 15, "rate_pct": 6.45, "as_of": date(2026, 11, 12)},
        {"term_years": 30, "rate_pct": 7.11, "as_of": date(2026, 11, 12)},
    ]
    with pytest.raises(mr.RateSourceError):
        mr.parse_pmms(b"<html>error</html>")
    with pytest.raises(mr.RateSourceError):
        mr.parse_pmms(b"date,pmms30,pmms15\nx,y,z\n")


def test_query_specs_of_the_defaults_and_a_profile() -> None:
    specs = mr.query_specs(m.default_terms())
    assert [s.key for s in specs] == ["cfpb:conventional:30:740:80", "cfpb:jumbo:30:740:80"]
    assert specs[0].loan_amount == 440_000 and specs[1].price == mr.JUMBO_REFERENCE_PRICE
    fha = m.derive_terms({"loan_type": "fha", "down_pct": 3.5, "borrower1_score": 690, "term_years": 15}, [])
    assert [s.key for s in mr.query_specs(fha)] == ["cfpb:fha:15:680:96"]
    params = dict(mr.cfpb_params(specs[0]))
    assert params == {
        "price": "550000",
        "loan_amount": "440000",
        "minfico": "740",
        "maxfico": "759",
        "state": "UT",
        "rate_structure": "fixed",
        "loan_term": "30",
        "loan_type": "conf",
        "arm_type": "5-1",
    }
    assert mr.terms_ltv({"down_pct": None, "down_cash": 55_000}) == 90


def test_fetch_sends_one_request_through_the_given_http() -> None:
    http = FakeHttp(httpx.Response(200, content=(FIXTURES / "cfpb_rate_checker.json").read_bytes()))
    spec = mr.query_specs(m.default_terms())[0]
    _, _, median = asyncio.run(mr.fetch_cfpb(http, spec, today=TODAY))
    assert median == 6.5
    call = http.calls[0]
    assert call["method"] == "GET" and call["url"] == mr.CFPB_URL and call["params"] == mr.cfpb_params(spec)
    assert call["max_bytes"] == mr.MAX_JSON_BYTES
    http = FakeHttp(httpx.Response(404, text="<html>Not found</html>"))
    with pytest.raises(mr.RateSourceError):
        asyncio.run(mr.fetch_cfpb(http, spec, today=TODAY))
    http = FakeHttp(httpx.Response(200, content=(FIXTURES / "PMMS_history_tail.csv").read_bytes()))
    assert len(asyncio.run(mr.fetch_pmms(http))) == 2
    assert http.calls[0]["url"] == mr.PMMS_URL and "params" not in http.calls[0]


ROWS = [
    {
        "source": "cfpb",
        "loan_type": "conventional",
        "term_years": 30,
        "ltv_pct": 80,
        "query": {"band": 740},
        "as_of": date(2026, 11, 17),
        "median_rate": 6.5,
    },
    {
        "source": "cfpb",
        "loan_type": "conventional",
        "term_years": 30,
        "ltv_pct": 95,
        "query": {"band": 740},
        "as_of": date(2026, 11, 17),
        "median_rate": 6.625,
    },
    {
        "source": "cfpb",
        "loan_type": "conventional",
        "term_years": 30,
        "ltv_pct": 80,
        "query": {"band": 740},
        "as_of": date(2026, 11, 10),
        "median_rate": 7.0,
    },
    {
        "source": "cfpb",
        "loan_type": "jumbo",
        "term_years": 30,
        "ltv_pct": 80,
        "query": {"band": 740},
        "as_of": date(2026, 11, 17),
        "median_rate": 6.75,
    },
    {
        "source": "pmms",
        "loan_type": "any",
        "term_years": 30,
        "ltv_pct": None,
        "query": {},
        "as_of": date(2026, 11, 12),
        "median_rate": 7.11,
    },
    {
        "source": "pmms",
        "loan_type": "any",
        "term_years": 15,
        "ltv_pct": None,
        "query": {},
        "as_of": date(2026, 10, 29),
        "median_rate": 6.6,
    },
]


def test_pick_market_prefers_cfpb_then_pmms() -> None:
    def pick(**kw: Any) -> dict[str, Any] | None:
        args = {"rate_type": "conventional", "term_years": 30, "band": 740, "ltv_pct": 80.0, "today": TODAY}
        return mr.pick_market(ROWS, **{**args, **kw})

    best = pick()
    assert (
        best is not None
        and best["rate_pct"] == 6.5
        and best["source"] == "cfpb"
        and best["as_of"] == "2026-11-17"
    )
    assert pick(ltv_pct=93)["rate_pct"] == 6.625  # type: ignore[index]
    assert pick(rate_type="jumbo")["rate_pct"] == 6.75  # type: ignore[index]
    fallback = pick(band=700)
    # PMMS 7.11 plus 0.375 for the credit band 700.
    assert fallback is not None and fallback["source"] == "pmms" and fallback["rate_pct"] == 7.485
    assert fallback["national_pct"] == 7.11 and fallback["adjust_pct"] == 0.375
    assert "adjusted for our profile" in fallback["label"] and fallback["stale"] is False
    assert mr.pmms_adjust("conventional", 780, 80) == 0 and mr.pmms_adjust("jumbo", 740, 96) == 0.5
    assert mr.pmms_adjust("fha", 640, 96.5) == 0.75 and mr.pmms_adjust("conventional", 760, 55) == -0.125
    old = pick(term_years=15, band=700)
    assert old is not None and old["stale"] is True
    assert mr.pick_market([], rate_type="va", term_years=30, band=None, ltv_pct=100, today=TODAY) is None
