"""Market mortgage rate estimate (owner, 2026-11-18). Request builders, parsers and the rate choice.

Sources:
1. CFPB "Explore interest rates" rate checker (provider cfpb-rates). Documented request:
       GET https://www.consumerfinance.gov/oah-api/rates/rate-checker/?price=550000&loan_amount=440000
           &minfico=740&maxfico=759&state=UT&rate_structure=fixed&loan_term=30&loan_type=conf&arm_type=5-1
   Documented answer: {"data": {"6.500": 3, "6.625": 9, ...}, "timestamp": "2026-11-17T...", "request": {}}.
   data maps a rate in percent to the count of lenders that offer it. The estimate is the weighted median.
   UNVERIFIED: on 2026-11-18 the path without a slash answered 301 to the path with a slash, and that path
   answered 404 (HTML). The parser follows the documented shape. A non-JSON answer raises RateSourceError.
2. Freddie Mac PMMS weekly national averages (provider freddie-pmms), the fallback:
       GET https://www.freddiemac.com/pmms/docs/PMMS_history.csv
   Verified on 2026-11-18: HTTP 200, text/csv, header "date,pmms30,pmms30p,pmms15,pmms15p,pmms51,...",
   dates as M/D/YYYY, rates in percent. The newest row was 11/12/2026, 7.11 (30 years), 6.45 (15 years).

Each value is an estimate. The page and the AI label it with the source and the date.
The functions send requests only through the http object of the caller (scout.egress via GatedHttp).
"""

from __future__ import annotations

import csv
import io
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from scout.core import mortgage as m

CFPB_PROVIDER = "cfpb-rates"
PMMS_PROVIDER = "freddie-pmms"
CFPB_URL = "https://www.consumerfinance.gov/oah-api/rates/rate-checker/"
PMMS_URL = "https://www.freddiemac.com/pmms/docs/PMMS_history.csv"
STATE = "UT"
#: Reference prices of the queries. The rate depends on the LTV, the band and the loan type, not on the price.
REFERENCE_PRICE = 550_000
JUMBO_REFERENCE_PRICE = 1_200_000
CFPB_TYPES = {"conventional": "conf", "fha": "fha", "va": "va", "jumbo": "jumbo"}
MAX_JSON_BYTES = 256 * 1024
MAX_CSV_BYTES = 2 * 1024 * 1024
TIMEOUT_S = 30.0
#: A market rate older than this many days is still shown, with its date, but marked stale.
STALE_DAYS = 10


class RateSourceError(RuntimeError):
    """The source gave no usable answer. The text holds no URL and no body."""


@dataclass(frozen=True)
class QuerySpec:
    """One CFPB query: rate type, term, credit band floor and LTV in whole percent."""

    rate_type: str
    term_years: int
    band: int
    ltv: int

    @property
    def key(self) -> str:
        return f"cfpb:{self.rate_type}:{self.term_years}:{self.band}:{self.ltv}"

    @property
    def price(self) -> int:
        return JUMBO_REFERENCE_PRICE if self.rate_type == "jumbo" else REFERENCE_PRICE

    @property
    def loan_amount(self) -> int:
        return round(self.price * self.ltv / 100)


def terms_ltv(terms: Mapping[str, Any]) -> int:
    """Return the LTV of the household defaults in whole percent (5 to 97)."""
    pct = terms.get("down_pct")
    if pct is None and terms.get("down_cash") is not None:
        pct = min(float(terms["down_cash"]) / REFERENCE_PRICE * 100, 100)
    if pct is None:
        pct = m.DEFAULT_DOWN_PCT
    return int(min(max(round(100 - float(pct)), 5), 97))


def query_specs(terms: Mapping[str, Any]) -> list[QuerySpec]:
    """Return the CFPB queries of the household defaults: the loan type, and jumbo when it can apply."""
    band = int(terms.get("fico_band") or m.DEFAULT_FICO_BAND)
    term = int(terms.get("term_years") or 30)
    ltv = terms_ltv(terms)
    loan_type = str(terms.get("loan_type") or "conventional")
    specs = [QuerySpec(loan_type, term, band, ltv)]
    if loan_type == "conventional" and terms.get("jumbo_aware", True):
        specs.append(QuerySpec("jumbo", term, band, ltv))
    return specs


def cfpb_params(spec: QuerySpec) -> list[tuple[str, str]]:
    low, high = m.band_range(spec.band)
    return [
        ("price", str(spec.price)),
        ("loan_amount", str(spec.loan_amount)),
        ("minfico", str(low)),
        ("maxfico", str(high)),
        ("state", STATE),
        ("rate_structure", "fixed"),
        ("loan_term", str(spec.term_years)),
        ("loan_type", CFPB_TYPES[spec.rate_type]),
        ("arm_type", "5-1"),
    ]


def weighted_median(distribution: Mapping[str, int]) -> float:
    """Return the weighted median rate of a CFPB distribution {rate: count}."""
    pairs = sorted((float(r), int(c)) for r, c in distribution.items() if int(c) > 0)
    total = sum(c for _, c in pairs)
    if total <= 0:
        raise RateSourceError("The rate distribution is empty.")
    half = total / 2
    seen = 0
    for i, (rate, count) in enumerate(pairs):
        seen += count
        if seen > half:
            return round(rate, 3)
        if seen == half:
            return round((rate + pairs[i + 1][0]) / 2, 3)
    return round(pairs[-1][0], 3)


def parse_cfpb(raw: bytes | str, *, today: date) -> tuple[dict[str, int], date, float]:
    """Return (distribution, as_of, median) of a CFPB answer. Raise RateSourceError on a bad answer."""
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise RateSourceError("The CFPB answer is not JSON.") from None
    if not isinstance(data, dict) or not isinstance(data.get("data"), dict):
        raise RateSourceError("The CFPB answer has no data object.")
    dist: dict[str, int] = {}
    for rate, count in data["data"].items():
        try:
            r = float(rate)
        except (TypeError, ValueError):
            continue
        if not (0 < r < 20) or not isinstance(count, int) or isinstance(count, bool) or count <= 0:
            continue
        dist[f"{r:.3f}"] = count
    if not dist:
        raise RateSourceError("The CFPB answer has no rate.")
    as_of = today
    stamp = data.get("timestamp")
    if isinstance(stamp, str) and len(stamp) >= 10:
        try:
            as_of = datetime.fromisoformat(stamp[:10]).date()
        except ValueError:
            as_of = today
    return dist, as_of, weighted_median(dist)


def parse_pmms(raw: bytes | str) -> list[dict[str, Any]]:
    """Return the newest PMMS row of each term: [{term_years, rate_pct, as_of}]. Raise RateSourceError."""
    text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames or not {"date", "pmms30", "pmms15"} <= {f.strip() for f in reader.fieldnames}:
        raise RateSourceError("The PMMS file has no date, pmms30 and pmms15 columns.")
    newest: dict[int, tuple[date, float]] = {}
    for row in reader:
        try:
            day = datetime.strptime((row.get("date") or "").strip(), "%m/%d/%Y").date()
        except ValueError:
            continue
        for term, col in ((30, "pmms30"), (15, "pmms15")):
            try:
                rate = float((row.get(col) or "").strip())
            except ValueError:
                continue
            if not (0 < rate < 20) or not math.isfinite(rate):
                continue
            if term not in newest or day > newest[term][0]:
                newest[term] = (day, rate)
    if not newest:
        raise RateSourceError("The PMMS file has no rate.")
    return [{"term_years": t, "rate_pct": r, "as_of": d} for t, (d, r) in sorted(newest.items())]


# ---------------------------------------------------------------- requests (through the caller's egress)


async def fetch_cfpb(http: Any, spec: QuerySpec, *, today: date) -> tuple[dict[str, int], date, float]:
    response = await http.request(
        "GET", CFPB_URL, params=cfpb_params(spec), timeout_s=TIMEOUT_S, max_bytes=MAX_JSON_BYTES
    )
    if response.status_code != 200:
        raise RateSourceError(f"The CFPB rate checker answered HTTP {response.status_code}.")
    return parse_cfpb(response.content, today=today)


async def fetch_pmms(http: Any) -> list[dict[str, Any]]:
    response = await http.request("GET", PMMS_URL, timeout_s=TIMEOUT_S, max_bytes=MAX_CSV_BYTES)
    if response.status_code != 200:
        raise RateSourceError(f"The PMMS file answered HTTP {response.status_code}.")
    return parse_pmms(response.content)


# ---------------------------------------------------------------- the rate of one listing


def _as_date(value: Any) -> date | None:
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def pick_market(
    rows: Sequence[Mapping[str, Any]],
    *,
    rate_type: str,
    term_years: int,
    band: int | None,
    ltv_pct: float,
    today: date,
) -> dict[str, Any] | None:
    """Return the market rate for a listing: the newest CFPB row of the type, term and band with the nearest
    LTV, else the newest PMMS row of the term. None when no row fits.
    """
    want_band = int(band or m.DEFAULT_FICO_BAND)
    cfpb = [
        r
        for r in rows
        if r.get("source") == "cfpb"
        and r.get("loan_type") == rate_type
        and int(r.get("term_years") or 0) == term_years
        and int((r.get("query") or {}).get("band") or 0) == want_band
    ]
    if cfpb:
        newest = max(_as_date(r["as_of"]) or date.min for r in cfpb)
        same_day = [r for r in cfpb if (_as_date(r["as_of"]) or date.min) == newest]
        best = min(same_day, key=lambda r: abs(float(r.get("ltv_pct") or 0) - ltv_pct))
        return _market(best, today, "CFPB rate checker, Utah, median of lenders")
    pmms = [r for r in rows if r.get("source") == "pmms" and int(r.get("term_years") or 0) == term_years]
    if pmms:
        best = max(pmms, key=lambda r: _as_date(r["as_of"]) or date.min)
        adjust = pmms_adjust(rate_type, want_band, ltv_pct)
        out = _market(best, today, f"Freddie Mac PMMS {term_years}-year average, adjusted for our profile")
        out["national_pct"] = out["rate_pct"]
        out["adjust_pct"] = adjust
        out["rate_pct"] = round(out["rate_pct"] + adjust, 3)
        return out
    return None


#: PMMS is the national average of strong conventional loans with about 20 % down. These rough steps move it
#: to our credit band, LTV and loan type (typical loan-level price adjustments as rate). An estimate.
PMMS_BAND_ADJUST = {760: 0.0, 740: 0.125, 720: 0.25, 700: 0.375, 680: 0.5, 660: 0.75, 640: 1.0, 620: 1.25}
PMMS_TYPE_ADJUST = {"conventional": 0.0, "jumbo": 0.125, "fha": -0.25, "va": -0.375}


def pmms_adjust(rate_type: str, band: int, ltv_pct: float) -> float:
    """Return the points to add to the PMMS average for our credit band, LTV and loan type."""
    floor = max(k for k in PMMS_BAND_ADJUST if k <= max(band, 620))
    adjust = PMMS_BAND_ADJUST[floor] + PMMS_TYPE_ADJUST.get(rate_type, 0.0)
    if rate_type in ("conventional", "jumbo"):
        if ltv_pct > 95:
            adjust += 0.25
        elif ltv_pct > 90:
            adjust += 0.125
        elif ltv_pct <= 60:
            adjust -= 0.125
    return round(adjust, 3)


def _market(row: Mapping[str, Any], today: date, label: str) -> dict[str, Any]:
    as_of = _as_date(row.get("as_of"))
    return {
        "rate_pct": round(float(row["median_rate"]), 3),
        "source": str(row["source"]),
        "label": label,
        "as_of": as_of.isoformat() if as_of else None,
        "stale": bool(as_of and (today - as_of).days > STALE_DAYS),
        "estimate": True,
    }
