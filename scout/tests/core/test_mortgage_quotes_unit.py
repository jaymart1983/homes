"""Public rate sources of "Get rates" (scout.core.mortgage_quotes): the parsers on trimmed copies of the real
pages of 2026-11-18, the FRED series ids, the product rules and the matched median. No network.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from scout.core import mortgage_quotes as mq

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "mortgage"
TODAY = date(2026, 11, 18)


def _read(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_macu_purchase_table() -> None:
    rows = mq.parse_macu(_read("macu_rates_home.html"), today=TODAY)
    by = {(q.loan_type, q.term_years): q for q in rows}
    q30 = by[("conventional", 30)]
    assert (q30.rate_pct, q30.apr_pct, q30.product) == (6.875, 7.011, "30-year fixed mortgage")
    assert q30.assumptions.startswith("Credit 740") and q30.as_of == "2026-11-18"
    assert by[("conventional", 15)].rate_pct == 6.25 and ("fha", 30) in by
    assert not [q for q in rows if "first-time" in q.product.lower() or "construction" in q.product.lower()]
    with pytest.raises(mq.QuoteError):
        mq.parse_macu("<html>maintenance</html>", today=TODAY)


def test_pennymac_advertised_rates() -> None:
    rows = mq.parse_pennymac(_read("pennymac_conventional.html"))
    assert [(q.term_years, q.rate_pct) for q in rows][:2] == [(15, 6.75), (20, 7.499)]
    q30 = next(q for q in rows if q.term_years == 30)
    assert q30.loan_type == "conventional" and q30.points is not None and q30.apr_pct is not None
    assert q30.as_of == "2026-11-10" and "Credit 740" in q30.assumptions and "80 % LTV" in q30.assumptions
    assert len(rows) == 3
    with pytest.raises(mq.QuoteError):
        mq.parse_pennymac("<html></html>")


def test_afcu_current_and_government_tables() -> None:
    rows = mq.parse_afcu(_read("afcu_loan_rates.html"), today=TODAY)
    by = {(q.loan_type, q.term_years): q for q in rows}
    assert (
        by[("conventional", 30)].rate_pct,
        by[("conventional", 30)].points,
        by[("conventional", 30)].apr_pct,
    ) == (
        7.125,
        0.25,
        7.248,
    )
    assert by[("fha", 30)].rate_pct == 6.875 and by[("va", 30)].rate_pct == 7.0
    assert not [q for q in rows if "Utah Housing" in q.product]


def test_fred_series_and_answer() -> None:
    assert mq.fred_series("conventional", 30, 740, 80) == "OBMMIC30YFLVLE80FGE740"
    assert mq.fred_series("conventional", 30, 720, 90) == "OBMMIC30YFLVGT80FB720A739"
    assert mq.fred_series("conventional", 30, 640, 80) == "OBMMIC30YFLVLE80FLT680"
    assert mq.fred_series("conventional", 30, 840, 80) == "OBMMIC30YFLVLE80FGE740"
    assert mq.fred_series("conventional", 15, 740, 80) == "OBMMIC15YF"
    assert mq.fred_series("fha", 30, 700, 96) == "OBMMIFHA30YF"
    q = mq.parse_fred(_read("fred_observations.json"), "OBMMIC30YFLVLE80FGE740", "conventional", 30)
    assert (q.rate_pct, q.as_of, q.loan_type, q.term_years) == (7.227, "2026-11-17", "conventional", 30)
    assert mq.load_fred_key({}) is None and mq.load_fred_key({mq.FRED_KEY_ENV: "a" * 32}) == "a" * 32
    assert mq.load_fred_key({mq.FRED_KEY_ENV: "not a key"}) is None


def test_product_rules_and_matched_median() -> None:
    assert mq.product_kind("Conventional 30 Year Fixed") == ("conventional", 30)
    assert mq.product_kind("7/1 ARM") == (None, None)
    assert mq.product_kind("40-year first-time homebuyer with 15-year balloon") == (None, None)
    quotes = [
        {"id": 1, "source": "macu", "loan_type": "conventional", "term_years": 30, "rate_pct": 6.875},
        {"id": 2, "source": "macu", "loan_type": "conventional", "term_years": 15, "rate_pct": 6.25},
        {"id": 3, "source": "pennymac", "loan_type": "conventional", "term_years": 30, "rate_pct": 7.125},
        {"id": 4, "source": "afcu", "loan_type": "conventional", "term_years": 30, "rate_pct": 7.125},
        {"id": 5, "source": "afcu", "loan_type": "fha", "term_years": 30, "rate_pct": 6.875},
        {"id": 6, "source": "pmms", "loan_type": "conventional", "term_years": 30, "rate_pct": 7.125},
    ]
    median, picked = mq.matched_median(quotes, "conventional", 30)
    assert median == 7.125 and sorted(q["id"] for q in picked) == [1, 3, 4, 6]
    assert mq.matched_median(quotes, "va", 30) == (None, [])
