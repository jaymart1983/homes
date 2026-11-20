"""Mortgage payment calculator (owner, 2026-11-18). Pure functions: no database and no network.

Each result is an estimate. The real numbers come from a lender.

Parts:
- monthly_pi() and amortization(): principal and interest of a fixed-rate loan.
- pmi_annual_pct(), fha_mip_annual_pct(), va_funding_fee_pct(): mortgage insurance and fees.
- dti(): debt-to-income ratios (front end and back end).
- buydown_schedule() and points_rate(): temporary and permanent buydowns, seller credits.
- derive_terms(): the payment inputs of the household profile. The result holds no income, no credit score
  and no debt. Only a 20-point credit band (fico_band) for the rate query and the PMI table.
- estimate(): the full monthly breakdown of one listing at the market rate, at each lender offer and with
  each known buydown. ai_view() removes each value that comes from private data.
- conforming_view(): jumbo or conforming (FHFA limit). For a jumbo loan also the payment with the extra down
  payment that brings the loan to the limit.

Rules for the AI (owner): an AI tool gets only ai_view() of an estimate. It never gets the profile.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

LABEL = "Estimate"
LOAN_TYPES = ("conventional", "fha", "va")
TERMS = (15, 30)
#: FHFA baseline conforming loan limit of each year (one unit). FHFA announces the next year in late November.
#: Add the new year here then.
FHFA_BASELINE = {2025: 806_500, 2026: 832_750}
#: Keep the 2026 limit until FHFA announces the 2027 limit (owner, 2026-11-20).
#: The setting mortgage.conforming_limit wins.
CONFORMING_LIMIT = FHFA_BASELINE[2026]
#: Typical effective property tax rate in percent of the market value each year (primary residence).
#: Utah taxes 55 % of the value of a primary residence. These are county-typical values, not a bill.
COUNTY_TAX_PCT = {"slco": 0.56, "utah": 0.50, "ada": 0.53}
OTHER_TAX_PCT = 0.55
#: Homeowners insurance each year in percent of the price when the listing has no estimate.
INSURANCE_PCT = 0.35
DEFAULT_DOWN_PCT = 20.0
DEFAULT_FICO_BAND = 740
DEFAULT_CLOSING_PCT = 3.0
#: A rule of thumb: one discount point (1 % of the loan) lowers the rate by 0.25 percentage points.
RATE_CUT_PER_POINT = 0.25
#: CFPB credit bands start at 620 and have a width of 20 points. The last band is 840 to 850.
FICO_FLOOR = 620
FICO_TOP_BAND = 840
#: Borrower-paid monthly PMI in percent of the loan each year, by credit band floor and LTV band.
#: LTV bands: above 95, above 90, above 85, above 80. Typical rate cards. An estimate.
PMI_TABLE: dict[int, tuple[float, float, float, float]] = {
    760: (0.58, 0.41, 0.30, 0.19),
    740: (0.70, 0.51, 0.38, 0.23),
    720: (0.87, 0.62, 0.46, 0.27),
    700: (0.99, 0.73, 0.55, 0.32),
    680: (1.21, 0.89, 0.67, 0.39),
    660: (1.54, 1.10, 0.84, 0.50),
    640: (1.86, 1.33, 1.00, 0.62),
    620: (1.97, 1.43, 1.10, 0.69),
}
FHA_UPFRONT_PCT = 1.75
#: The least down payment of each loan type in percent of the price (owner, 2026-11-18).
MIN_DOWN_PCT = {"conventional": 3.0, "fha": 3.5, "va": 0.0}
#: Escrow funding at closing: months of property tax. The first year of insurance is paid at closing too.
ESCROW_TAX_MONTHS = 3
FHA_MIN_DOWN_PCT = 3.5
CONVENTIONAL_MIN_DOWN_PCT = 3.0
SCHEDULE_RE = re.compile(r"^[0-9](\.[0-9]{1,2})?(-[0-9](\.[0-9]{1,2})?){1,3}$")


# ---------------------------------------------------------------- basic math


def monthly_pi(principal: float, rate_pct: float, years: int) -> float:
    """Return the monthly principal and interest of a fixed-rate loan. A rate of 0 divides evenly."""
    n = int(years) * 12
    if principal <= 0 or n <= 0:
        return 0.0
    r = rate_pct / 100 / 12
    if r <= 0:
        return principal / n
    return principal * r / (1 - (1 + r) ** -n)


def amortization(principal: float, rate_pct: float, years: int) -> list[dict[str, float]]:
    """Return one row for each year: interest paid, principal paid and the balance at the end."""
    payment = monthly_pi(principal, rate_pct, years)
    r = rate_pct / 100 / 12
    balance = principal
    rows: list[dict[str, float]] = []
    for year in range(1, int(years) + 1):
        interest_sum = principal_sum = 0.0
        for _ in range(12):
            interest = balance * r
            paid = min(balance, payment - interest)
            balance -= paid
            interest_sum += interest
            principal_sum += paid
        rows.append(
            {
                "year": year,
                "interest": round(interest_sum, 2),
                "principal": round(principal_sum, 2),
                "balance": round(max(balance, 0.0), 2),
            }
        )
    return rows


def fico_band(*scores: int | None) -> int | None:
    """Return the floor of the CFPB credit band of the lower score. None when no score is given.

    Lenders use the lower score of two borrowers. A score below 620 gives the band 620 (the lowest band).
    """
    known = [int(s) for s in scores if isinstance(s, int) and not isinstance(s, bool) and 300 <= s <= 850]
    if not known:
        return None
    low = min(known)
    band = FICO_FLOOR + ((max(low, FICO_FLOOR) - FICO_FLOOR) // 20) * 20
    return min(band, FICO_TOP_BAND)


def band_range(band: int) -> tuple[int, int]:
    """Return (minfico, maxfico) of a band floor for the CFPB query."""
    return (band, 850) if band >= FICO_TOP_BAND else (band, band + 19)


def pmi_annual_pct(ltv_pct: float, band: int | None, override: float | None = None) -> float:
    """Return the PMI rate of a conventional loan in percent of the loan each year. 0 at 80 % LTV or less."""
    if ltv_pct <= 80:
        return 0.0
    if override is not None:
        return float(override)
    floor = max(k for k in PMI_TABLE if k <= max(band or DEFAULT_FICO_BAND, FICO_FLOOR))
    rates = PMI_TABLE[floor]
    if ltv_pct > 95:
        return rates[0]
    if ltv_pct > 90:
        return rates[1]
    if ltv_pct > 85:
        return rates[2]
    return rates[3]


def fha_mip_annual_pct(ltv_pct: float, years: int) -> float:
    """Return the annual FHA mortgage insurance premium in percent (HUD rates from 2023-03-20)."""
    if years > 15:
        return 0.55 if ltv_pct > 95 else 0.50
    return 0.40 if ltv_pct > 90 else 0.15


def va_funding_fee_pct(down_pct: float) -> float:
    """Return the VA funding fee of a first use in percent of the loan."""
    if down_pct >= 10:
        return 1.25
    if down_pct >= 5:
        return 1.5
    return 2.15


def dti(
    income_monthly: float | None, debts_monthly: float | None, housing_monthly: float | None = None
) -> dict[str, float | None]:
    """Return the ratios in percent: dti (debts only), front_end (housing) and back_end (housing + debts)."""
    if not income_monthly or income_monthly <= 0:
        return {"dti": None, "front_end": None, "back_end": None}
    debts = float(debts_monthly or 0)
    out: dict[str, float | None] = {"dti": round(debts / income_monthly * 100, 1)}
    if housing_monthly is None:
        out["front_end"] = out["back_end"] = None
    else:
        out["front_end"] = round(housing_monthly / income_monthly * 100, 1)
        out["back_end"] = round((housing_monthly + debts) / income_monthly * 100, 1)
    return out


def income_monthly(amount: float | None, period: str) -> float | None:
    if amount is None:
        return None
    return float(amount) / 12 if period == "annual" else float(amount)


# ---------------------------------------------------------------- buydowns


def parse_schedule(schedule: str) -> list[float]:
    """Return the rate cuts of a temporary buydown by year, for example "2-1" gives [2.0, 1.0]."""
    if not isinstance(schedule, str) or not SCHEDULE_RE.match(schedule.strip()):
        raise ValueError("The schedule must look like 2-1, 1-0 or 3-2-1.")
    return [float(p) for p in schedule.strip().split("-")]


def buydown_schedule(note_rate: float, schedule: str) -> list[dict[str, Any]]:
    """Return the rate of each buydown year, then the note rate ("year": "4+" style label in the last row).

    A cut of 0 (for example the 0 of "1-0") gives a year at the note rate. Each rate is 0 or more.
    """
    cuts = [c for c in parse_schedule(schedule)]
    while cuts and cuts[-1] == 0:
        cuts.pop()
    rows = [{"year": str(i + 1), "rate": round(max(note_rate - cut, 0.0), 3)} for i, cut in enumerate(cuts)]
    rows.append({"year": f"{len(cuts) + 1}+", "rate": round(note_rate, 3)})
    return rows


def points_rate(rate: float, points: float, per_point: float = RATE_CUT_PER_POINT) -> float:
    """Return the rate after discount points (rule of thumb). Never below 0."""
    return round(max(rate - points * per_point, 0.0), 3)


def credit_points(credit_usd: float, loan_amount: float) -> float:
    """Return the discount points that a credit can buy (1 point = 1 % of the loan)."""
    if loan_amount <= 0:
        return 0.0
    return round(credit_usd / loan_amount * 100, 3)


def steps_of(value: Any) -> list[float]:
    """Return the yearly steps (points below the base rate) of a relative buydown, at most 3, no 0 at the end.

    value: a list such as [2, 1] or a schedule text such as "2-1". A bad value gives [].
    """
    if isinstance(value, str):
        try:
            raw: list[Any] = parse_schedule(value)
        except ValueError:
            return []
    elif isinstance(value, list | tuple):
        raw = list(value)
    else:
        return []
    steps = [_num(v, 0, 5) for v in raw[:3]]
    if any(s is None for s in steps):
        return []
    out = [float(s) for s in steps if s is not None]
    while out and out[-1] == 0:
        out.pop()
    return out


def schedule_text(steps: Sequence[float]) -> str:
    """Return "2-1" for [2, 1]."""
    return "-".join(f"{s:g}" for s in steps)


def relative_years(base_rate: float, steps: Sequence[float]) -> list[dict[str, Any]]:
    """Return the rate of each discounted year, then the base rate from the next year on ("3+")."""
    rows = [{"year": str(i + 1), "rate": round(max(base_rate - s, 0.0), 3)} for i, s in enumerate(steps)]
    rows.append({"year": f"{len(steps) + 1}+", "rate": round(base_rate, 3)})
    return rows


def _points(n: float) -> str:
    return f"{n:g} point" + ("" if n == 1 else "s")


def explain_relative(base_rate: float, steps: Sequence[float], source: str) -> str:
    """Return the tooltip text of a relative temporary buydown."""
    parts = [
        f"{_points(s)} below the estimated market rate ({base_rate:g}%) in year {i + 1}"
        if i == 0
        else f"{_points(s)} below in year {i + 1}"
        for i, s in enumerate(steps)
    ]
    return (
        f"Temporary discounted rate: {', '.join(parts)}, then {base_rate:g}% from year {len(steps) + 1}. "
        f"Source: {source}."
    )


def explain_teaser(rate: float, base_rate: float | None, source: str) -> str:
    """Return the tooltip text of an absolute advertised (teaser) rate."""
    base = f" The estimated market rate is {base_rate:g}%." if base_rate is not None else ""
    return (
        f"Advertised teaser rate {rate:g}%. Its length and terms are not known.{base} The total uses the "
        f"market rate. Source: {source}."
    )


_TOKEN_BAD = re.compile(r"[\[\]|\n\r]+")


def rate_token(text: str, tip: str) -> str:
    """Return a rich-text token [[temp:<text>|<tip>]]. The web shows the text with a marker and the tip."""
    return f"[[temp:{_TOKEN_BAD.sub(' ', text)[:40]}|{_TOKEN_BAD.sub(' ', tip)[:400]}]]"


# ---------------------------------------------------------------- terms


def _num(value: Any, low: float, high: float) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) and low <= n <= high else None


def derive_terms(
    profile: Mapping[str, Any] | None, offers: Sequence[Mapping[str, Any]] = ()
) -> dict[str, Any]:
    """Return the payment inputs of the household. No income, no score, no debt, no reserve.

    The app writes the result to core.mortgage_terms at each save. The worker reads it.
    """
    p = profile or {}
    band = fico_band(p.get("borrower1_score"), p.get("borrower2_score"))
    loan_type = p.get("loan_type") if p.get("loan_type") in LOAN_TYPES else "conventional"
    term = int(p.get("term_years")) if p.get("term_years") in TERMS else 30
    down_pct = _num(p.get("down_pct"), 0, 100)
    down_cash = _num(p.get("down_cash"), 0, 1e9)
    return {
        "profile_set": bool(profile),
        "down_pct": down_pct if down_pct is not None or down_cash is not None else DEFAULT_DOWN_PCT,
        "down_cash": down_cash,
        "loan_type": loan_type,
        "jumbo_aware": p.get("jumbo_aware") is not False,
        "term_years": term,
        "points_max": _num(p.get("points_max"), 0, 4) or 0.0,
        "pmi_rate_pct": _num(p.get("pmi_rate_pct"), 0, 5),
        "fico_band": band,
        "tax_rate_pct": {
            "slco": _num(p.get("tax_rate_slco_pct"), 0, 5),
            "utah": _num(p.get("tax_rate_utah_pct"), 0, 5),
            "other": _num(p.get("tax_rate_other_pct"), 0, 5),
        },
        "insurance_annual": _num(p.get("insurance_annual"), 0, 1e6),
        "closing_cost_pct": _num(p.get("closing_cost_pct"), 0, 10)
        if p.get("closing_cost_pct") is not None
        else DEFAULT_CLOSING_PCT,
        "offers": [_offer_terms(n, o) for n, o in enumerate(offers) if _offer_ok(o)],
    }


OFFER_KINDS = ("fixed", "relative_buydown")


def _offer_ok(o: Mapping[str, Any]) -> bool:
    if (o.get("kind") or "fixed") == "relative_buydown":
        return bool(steps_of(o.get("steps")))
    return _num(o.get("rate_pct"), 0.001, 19.999) is not None


def _offer_terms(n: int, o: Mapping[str, Any]) -> dict[str, Any]:
    kind = "relative_buydown" if o.get("kind") == "relative_buydown" else "fixed"
    return {
        "id": int(o["id"]) if o.get("id") is not None else n + 1,
        "kind": kind,
        "lender": str(o.get("lender") or f"Offer {n + 1}")[:80],
        "rate_pct": float(o["rate_pct"]) if kind == "fixed" else None,
        "steps": steps_of(o.get("steps")) if kind == "relative_buydown" else [],
        "points": _num(o.get("points"), 0, 5) or 0.0,
        "lender_credits": _num(o.get("lender_credits"), 0, 1e7) or 0.0,
        "fees": _num(o.get("fees"), 0, 1e7) or 0.0,
        "lock_expires": str(o["lock_expires"]) if o.get("lock_expires") else None,
    }


def default_terms() -> dict[str, Any]:
    """Return the terms with no profile: 20 % down, conventional, 30 years, credit band 740."""
    return derive_terms(None)


def county_key(county: str | None) -> str:
    """Return slco, utah, ada or other for a county name of core.listing."""
    name = (county or "").lower().replace("county", "").strip()
    if name.startswith("salt lake"):
        return "slco"
    if name == "utah":
        return "utah"
    if name == "ada":
        return "ada"
    return "other"


def tax_rate(terms: Mapping[str, Any], county: str | None) -> tuple[float, str]:
    """Return (rate in percent each year, source label) for the county of a listing."""
    key = county_key(county)
    overrides = terms.get("tax_rate_pct") or {}
    slot = key if key in ("slco", "utah") else "other"
    if overrides.get(slot) is not None:
        return float(overrides[slot]), "profile"
    return COUNTY_TAX_PCT.get(key, OTHER_TAX_PCT), "county typical"


#: Plausible values (owner, 2026-11-18). A value outside the range falls back to the next source.
TAX_PCT_RANGE = (0.1, 3.0)
INSURANCE_RANGE = (300.0, 15_000.0)


def listing_tax_rate_pct(value: Any) -> float | None:
    """Return the listing tax rate in percent, or None when it is not plausible.

    core.listing_detail.property_tax_rate is a percent (0.48 means 0.48 %). On prod 740 rows hold 0.0001 to
    0.0004, which is not a rate. Each value outside 0.1 to 3 is refused (owner, 2026-11-18).
    """
    n = _num(value, 0, 100)
    low, high = TAX_PCT_RANGE
    return n if n is not None and low <= n <= high else None


#: Meridian, Kuna and Eagle rows hold exactly 1.11: a state-level placeholder, not a parcel rate.
STATE_PLACEHOLDER_PCT = 1.11


def latest_tax_bill(history: Any) -> tuple[float, int | None] | None:
    """Return (taxes_due, year) of the newest row of core.listing_detail.tax_history, or None."""
    if not isinstance(history, list):
        return None
    best: tuple[float, int | None] | None = None
    best_year = -1
    for row in history:
        if not isinstance(row, Mapping):
            continue
        due = _num(row.get("taxes_due"), 1, 1e7)
        year = row.get("year")
        year_n = int(year) if isinstance(year, int) and not isinstance(year, bool) else 0
        if due is not None and year_n > best_year:
            best, best_year = (due, year_n or None), year_n
    return best


def choose_tax(terms: Mapping[str, Any], facts: Mapping[str, Any], price: float) -> tuple[float, float, str]:
    """Return (annual tax, rate in percent, source label). Order (owner, 2026-11-18):
    1. a real annual tax amount: the tax bill of the listing (core.tax_history, else the detail JSON),
    2. the Scout parcel estimate for a new owner (scout.records.tax_estimate, the parcel value x the rate),
    3. the listing tax rate x the price (1.11 is a state placeholder and has its own label),
    4. the profile default, 5. the county typical rate.
    Each value must give a rate of 0.1 % to 3 % of the price, else the next source applies.
    """
    low, high = TAX_PCT_RANGE

    def plausible(amount: Any) -> bool:
        n = _num(amount, 1, 1e7)
        return n is not None and price > 0 and low <= n / price * 100 <= high

    paid = facts.get("tax_paid")
    bill = (
        (float(paid["amount"]), paid.get("year"))
        if isinstance(paid, Mapping) and _num(paid.get("amount"), 1, 1e7) is not None
        else latest_tax_bill(facts.get("tax_history"))
    )
    if bill is not None and plausible(bill[0]):
        label = f"listing tax bill {bill[1]}" if bill[1] else "listing tax bill"
        return bill[0], bill[0] / price * 100, label
    parcel = facts.get("tax_parcel")
    if plausible(parcel):
        return float(parcel), float(parcel) / price * 100, "parcel estimate"
    listing_rate = listing_tax_rate_pct(facts.get("property_tax_rate"))
    if listing_rate is not None:
        label = "listing (state estimate)" if listing_rate == STATE_PLACEHOLDER_PCT else "listing tax rate"
        return price * listing_rate / 100, listing_rate, label
    rate, source = tax_rate(terms, facts.get("county"))
    return price * rate / 100, rate, "your default" if source == "profile" else source


def choose_insurance(terms: Mapping[str, Any], facts: Mapping[str, Any], price: float) -> tuple[float, str]:
    """Return (annual insurance, source label). Order (owner, 2026-11-18): the Redfin estimate of the listing,
    then the Scout model estimate of the listing, then the profile default, then 0.35 % of the price.
    A value outside 300 to 15,000 USD falls back to the next source.
    """
    low, high = INSURANCE_RANGE
    for key, label in (
        ("redfin_insurance", "listing (Redfin)"),
        ("insurance_estimate", "listing (Scout model)"),
    ):
        value = _num(facts.get(key), low, high)
        if value is not None:
            return value, label
    if terms.get("insurance_annual") is not None:
        return float(terms["insurance_annual"]), "your default"
    return price * INSURANCE_PCT / 100, "typical"


# ---------------------------------------------------------------- one payment


@dataclass(frozen=True)
class Basis:
    """Loan basis of one listing: everything except the rate."""

    price: float
    down_payment: float
    down_pct: float
    base_loan: float
    loan_amount: float
    loan_type: str
    rate_type: str
    term_years: int
    ltv_pct: float
    tax_annual: float
    tax_rate_pct: float
    tax_source: str
    insurance_annual: float
    insurance_source: str
    hoa_monthly: float
    hoa_known: bool
    upfront_fee: float
    notes: tuple[str, ...]
    #: The cash plan of cash_plan() when the profile gives the cash to close. Else None.
    cash: dict[str, float] | None = None


def prepaids(tax_annual: float, insurance_annual: float) -> float:
    """Return the prepaids and the escrow funding at closing: one year of insurance and 3 months of tax."""
    return insurance_annual + tax_annual * ESCROW_TAX_MONTHS / 12


def cash_plan(
    cash: float,
    price: float,
    *,
    closing_pct: float,
    tax_annual: float,
    insurance_annual: float,
    loan_type: str = "conventional",
    points: float = 0.0,
    credits: float = 0.0,
    fees: float = 0.0,
) -> dict[str, float]:
    """Return the down payment that the cash to close (all in) pays for (owner, 2026-11-18).

    down = cash - closing costs - prepaids and escrow - points + lender and seller credits.
    Points are a percent of the loan, so: down x (1 - p) = cash - closing - prepaids - p x price + credits.
    The down payment is at least the least down payment of the loan type. short_usd is the missing cash.
    """
    closing = price * closing_pct / 100 + fees
    pre = prepaids(tax_annual, insurance_annual)
    p = points / 100
    raw = (cash - closing - pre - p * price + credits) / (1 - p) if p < 1 else 0.0
    least = price * MIN_DOWN_PCT.get(loan_type, 3.0) / 100
    down = min(max(raw, 0.0), price)
    short = max(least - raw, 0.0)
    down = max(down, least)
    return {
        "cash": round(cash, 2),
        "closing_costs": round(closing, 2),
        "prepaids": round(pre, 2),
        "points_cost": round(p * (price - down), 2),
        "credits": round(credits, 2),
        "down_payment": round(down, 2),
        "least_down": round(least, 2),
        "short_usd": round(short, 2),
    }


def basis(
    terms: Mapping[str, Any],
    facts: Mapping[str, Any],
    overrides: Mapping[str, Any] | None = None,
    *,
    conforming_limit: int = CONFORMING_LIMIT,
    points: float = 0.0,
    credits: float = 0.0,
    fees: float = 0.0,
) -> Basis:
    """Return the loan basis of a listing. facts: list_price, county, HOA, insurance and tax values.

    The down payment (owner, 2026-11-18): the profile cash (down_cash) is the cash to close, all in. The down
    payment is what is left after the closing costs, the prepaids, the points and the credits (cash_plan()).
    A down percent of the profile caps it. With no cash, the down percent applies. With neither, 20 %.
    points, credits and fees are those of an incentive or an offer.
    overrides (temporary, never stored): down_pct, down_payment (USD), term_years.
    """
    o = overrides or {}
    price = float(facts.get("list_price") or 0)
    if price <= 0:
        raise ValueError("The listing has no price.")
    notes: list[str] = []
    term = int(o["term_years"]) if o.get("term_years") in TERMS else int(terms.get("term_years") or 30)
    loan_type = str(terms.get("loan_type") or "conventional")
    tax_annual, rate_pct, tax_source = choose_tax(terms, facts, price)
    if o.get("tax_rate_pct") is not None and _num(o.get("tax_rate_pct"), 0, 5) is not None:
        rate_pct, tax_source = float(o["tax_rate_pct"]), "override"
        tax_annual = price * rate_pct / 100
    insurance, ins_source = choose_insurance(terms, facts, price)
    plan: dict[str, float] | None = None
    if _num(o.get("down_payment"), 0, price) is not None:
        down = float(o["down_payment"])
    elif _num(o.get("down_pct"), 0, 100) is not None:
        down = price * float(o["down_pct"]) / 100
    else:
        pct = terms.get("down_pct")
        cash = terms.get("down_cash")
        if cash is not None:
            plan = cash_plan(
                float(cash),
                price,
                closing_pct=float(terms.get("closing_cost_pct") or DEFAULT_CLOSING_PCT),
                tax_annual=tax_annual,
                insurance_annual=insurance,
                loan_type=loan_type,
                points=points,
                credits=credits,
                fees=fees,
            )
            down = plan["down_payment"]
            if pct is not None and price * float(pct) / 100 < down:
                down = price * float(pct) / 100
            if plan["short_usd"] > 0:
                notes.append(f"Cash to close is short ${plan['short_usd']:,.0f} for the least down payment.")
        else:
            down = price * float(pct if pct is not None else DEFAULT_DOWN_PCT) / 100
    down = min(max(down, 0.0), price)
    down_pct = down / price * 100
    base_loan = price - down
    if loan_type == "fha" and down_pct < FHA_MIN_DOWN_PCT:
        notes.append("FHA needs 3.5 % down or more.")
    if loan_type == "conventional" and down_pct < CONVENTIONAL_MIN_DOWN_PCT:
        notes.append("A conventional loan needs 3 % down or more.")
    rate_type = loan_type
    if loan_type == "conventional" and base_loan > conforming_limit:
        if terms.get("jumbo_aware", True):
            rate_type = "jumbo"
            notes.append("Loan above the conforming limit: jumbo rate.")
    upfront = 0.0
    if loan_type == "fha":
        upfront = base_loan * FHA_UPFRONT_PCT / 100
    elif loan_type == "va":
        upfront = base_loan * va_funding_fee_pct(down_pct) / 100
    loan_amount = base_loan + upfront
    hoa = facts.get("hoa_fee_monthly")
    return Basis(
        price=price,
        down_payment=round(down, 2),
        down_pct=round(down_pct, 2),
        base_loan=round(base_loan, 2),
        loan_amount=round(loan_amount, 2),
        loan_type=loan_type,
        rate_type=rate_type,
        term_years=term,
        ltv_pct=round(base_loan / price * 100, 2),
        tax_annual=round(tax_annual, 2),
        tax_rate_pct=round(rate_pct, 3),
        tax_source=tax_source,
        insurance_annual=round(insurance, 2),
        insurance_source=ins_source,
        hoa_monthly=float(hoa or 0),
        hoa_known=hoa is not None,
        upfront_fee=round(upfront, 2),
        notes=tuple(notes),
        cash=plan,
    )


def limit_year(limit: float) -> int | None:
    """Return the newest FHFA year of a conforming limit. None: a custom limit."""
    years = [year for year, value in FHFA_BASELINE.items() if value == limit]
    return max(years) if years else None


def conforming_basis(
    terms: Mapping[str, Any],
    facts: Mapping[str, Any],
    b: Basis,
    overrides: Mapping[str, Any] | None = None,
    *,
    conforming_limit: int = CONFORMING_LIMIT,
) -> Basis:
    """Return the basis with the down payment that brings the loan to the conforming limit.

    The other overrides (term, tax rate) stay. The down percent of the overrides does not apply.
    """
    o = {k: v for k, v in (overrides or {}).items() if k not in ("down_pct", "down_payment")}
    o["down_payment"] = max(b.price - conforming_limit, 0.0)
    return basis(terms, facts, o, conforming_limit=conforming_limit)


def _rate_of(market: Mapping[str, Any] | None) -> float | None:
    return float(market["rate_pct"]) if market and market.get("rate_pct") else None


def conforming_view(
    terms: Mapping[str, Any],
    facts: Mapping[str, Any],
    b: Basis,
    note_rate: float | None,
    market: Mapping[str, Any] | None,
    other_market: Mapping[str, Any] | None,
    overrides: Mapping[str, Any] | None = None,
    *,
    conforming_limit: int = CONFORMING_LIMIT,
) -> dict[str, Any] | None:
    """Return the jumbo or conforming status of a conventional loan (owner, 2026-11-20).

    None: another loan type. market: the market rate of the basis (jumbo when b.rate_type is jumbo).
    other_market: the market rate of the other rate type, or None.
    status uses the loan size, also when the profile turns jumbo rates off.
    compare (a jumbo loan only): the payment now and the payment with the extra down payment that brings the
    loan to the limit, at the conforming rate. The block uses only the price, the down payment, the loan, the
    rates and the public limit. It holds no income, no credit, no debt and no cash of the profile.
    """
    if b.loan_type != "conventional":
        return None
    limit = conforming_limit
    jumbo = b.base_loan > limit
    if b.rate_type == "jumbo":
        jumbo_market, conf_market = _rate_of(market), _rate_of(other_market)
    else:
        conf_market, jumbo_market = _rate_of(market), _rate_of(other_market)
    spread = jumbo_market - conf_market if jumbo_market is not None and conf_market is not None else 0.0
    extra = max(b.base_loan - limit, 0.0)
    out: dict[str, Any] = {
        "limit": limit,
        "limit_year": limit_year(limit),
        "status": "jumbo" if jumbo else "conforming",
        "headroom": round(max(limit - b.base_loan, 0.0), 2),
        "extra_down": round(extra, 2),
        "spread_pct": round(spread, 3),
        "compare": None,
    }
    if not jumbo or note_rate is None:
        return out
    o = overrides or {}
    alt = conforming_basis(terms, facts, b, o, conforming_limit=limit)
    custom = _num(o.get("rate_pct"), 0.001, 19.999) is not None
    if custom:
        alt_rate = max(note_rate - spread, 0.0)
        rate_note = "Your rate minus the jumbo spread" if spread else "Your rate"
    elif b.rate_type == "jumbo" and conf_market is not None:
        alt_rate = conf_market
        rate_note = str((other_market or {}).get("label") or "Conforming market estimate")
    else:
        alt_rate = note_rate
        rate_note = "Same rate: no conforming rate yet" if b.rate_type == "jumbo" else "Same rate"
    jumbo_lines = lines(b, note_rate, terms)
    conf_lines = lines(alt, alt_rate, terms)
    out["compare"] = {
        "jumbo": {
            "rate_pct": round(note_rate, 3),
            "monthly": jumbo_lines,
            "down_payment": b.down_payment,
            "down_pct": b.down_pct,
            "loan_amount": b.loan_amount,
        },
        "conforming": {
            "rate_pct": round(alt_rate, 3),
            "rate_note": rate_note,
            "monthly": conf_lines,
            "down_payment": alt.down_payment,
            "down_pct": alt.down_pct,
            "loan_amount": alt.loan_amount,
            "ltv_pct": alt.ltv_pct,
        },
        "extra_down": round(alt.down_payment - b.down_payment, 2),
        "diff_monthly": round(jumbo_lines["total"] - conf_lines["total"], 2),
        "rate_same": round(alt_rate, 3) == round(note_rate, 3),
    }
    return out


def pmi_steps(terms: Mapping[str, Any], loan_type: str, term_years: int) -> list[list[float]]:
    """Return the mortgage insurance steps [[ltv_above, annual_pct], ...] for the web calculator.

    The first step whose ltv_above is below the LTV applies. No step applies: no insurance.
    """
    if loan_type == "va":
        return []
    if loan_type == "fha":
        return [[95, 0.55], [0, 0.50]] if term_years > 15 else [[90, 0.40], [0, 0.15]]
    band, override = terms.get("fico_band"), terms.get("pmi_rate_pct")
    return [[floor, pmi_annual_pct(floor + 1, band, override)] for floor in (95, 90, 85, 80)]


def mortgage_insurance(b: Basis, terms: Mapping[str, Any]) -> float:
    """Return the monthly mortgage insurance of the basis."""
    if b.loan_type == "fha":
        return b.base_loan * fha_mip_annual_pct(b.ltv_pct, b.term_years) / 100 / 12
    if b.loan_type == "va":
        return 0.0
    return (
        b.base_loan * pmi_annual_pct(b.ltv_pct, terms.get("fico_band"), terms.get("pmi_rate_pct")) / 100 / 12
    )


def lines(b: Basis, rate_pct: float, terms: Mapping[str, Any]) -> dict[str, float]:
    """Return the monthly lines at a rate: principal_interest, tax, insurance, hoa, pmi and total (USD)."""
    pi = monthly_pi(b.loan_amount, rate_pct, b.term_years)
    out = {
        "principal_interest": round(pi, 2),
        "tax": round(b.tax_annual / 12, 2),
        "insurance": round(b.insurance_annual / 12, 2),
        "hoa": round(b.hoa_monthly, 2),
        "pmi": round(mortgage_insurance(b, terms), 2),
    }
    out["total"] = round(sum(out.values()), 2)
    return out


def cash_to_close(
    b: Basis,
    terms: Mapping[str, Any],
    *,
    points: float = 0.0,
    lender_credits: float = 0.0,
    fees: float = 0.0,
    seller_credit: float = 0.0,
) -> dict[str, float]:
    """Return the cash to close: down payment, closing costs, prepaids and escrow, points, minus credits."""
    closing = b.price * float(terms.get("closing_cost_pct") or DEFAULT_CLOSING_PCT) / 100 + fees
    pre = prepaids(b.tax_annual, b.insurance_annual)
    points_cost = b.base_loan * points / 100
    credits = lender_credits + min(seller_credit, closing + pre + points_cost)
    total = b.down_payment + closing + pre + points_cost - credits
    return {
        "down_payment": round(b.down_payment, 2),
        "closing_costs": round(closing, 2),
        "prepaids": round(pre, 2),
        "points_cost": round(points_cost, 2),
        "credits": round(credits, 2),
        "total": round(max(total, b.down_payment), 2),
        "short_usd": round(b.cash["short_usd"], 2) if b.cash else 0.0,
    }


# ---------------------------------------------------------------- full estimate


def _scenario(
    key: str, label: str, rate: float, b: Basis, terms: Mapping[str, Any], **extra: Any
) -> dict[str, Any]:
    return {"key": key, "label": label, "rate_pct": round(rate, 3), "monthly": lines(b, rate, terms), **extra}


RELATIVE_KINDS = ("relative_buydown", "temporary_buydown")


def temporary_view(
    base_rate: float, steps: Sequence[float], b: Basis, terms: Mapping[str, Any], source: str
) -> dict[str, Any]:
    """Return the years of a relative buydown with their lines, the tooltip and the rich-text token.

    The headline payment of a relative buydown is the long-term payment (the last row, at the base rate).
    """
    years = [{**r, "monthly": lines(b, r["rate"], terms)} for r in relative_years(base_rate, steps)]
    explain = explain_relative(base_rate, steps, source)
    first = years[0]
    return {
        "steps": list(steps),
        "base_rate_pct": round(base_rate, 3),
        "years": years,
        "explain": explain,
        "token": rate_token(f"{first['rate']:g}% year 1", explain),
        # The seller or the lender pays the difference to the full payment in the discounted years.
        "subsidy_usd": round(
            sum(
                (years[-1]["monthly"]["principal_interest"] - y["monthly"]["principal_interest"]) * 12
                for y in years[:-1]
            ),
            2,
        ),
    }


def _source_text(inc: Mapping[str, Any]) -> str:
    where = str(inc.get("source") or "research")
    ref = str(inc.get("source_ref") or "")
    who = str(inc.get("lender") or "")
    return ", ".join(p for p in (f"listing {where}", ref, who) if p)


def incentive_view(
    inc: Mapping[str, Any], note_rate: float | None, b: Basis, terms: Mapping[str, Any]
) -> dict[str, Any]:
    """Return one incentive with its second payment line. note_rate: the market estimate (or None).

    monthly is the payment that a person can count on: the long-term payment of a relative buydown,
    the payment at the effective rate of a permanent buydown or a seller credit. A teaser rate gives
    teaser_monthly only.
    """
    kind = str(inc.get("kind") or "other")
    if kind == "temporary_buydown":
        kind = "relative_buydown"
    out: dict[str, Any] = {
        "id": inc.get("id"),
        "kind": kind,
        "schedule": inc.get("schedule"),
        "steps": steps_of(inc.get("schedule")) if kind == "relative_buydown" else [],
        "rate_pct": float(inc["rate_pct"]) if inc.get("rate_pct") is not None else None,
        "credit_usd": float(inc["credit_usd"]) if inc.get("credit_usd") is not None else None,
        "points": float(inc["points"]) if inc.get("points") is not None else None,
        "fees_usd": float(inc["fees_usd"]) if inc.get("fees_usd") is not None else None,
        "conditions": inc.get("conditions") or "",
        "lender": inc.get("lender") or "",
        "expires_on": str(inc["expires_on"]) if inc.get("expires_on") else None,
        "source": inc.get("source"),
        "source_ref": inc.get("source_ref") or "",
        "found_at": str(inc["found_at"]) if inc.get("found_at") else None,
        "label": incentive_label({**inc, "kind": kind}),
        "temporary": kind in ("relative_buydown", "advertised_rate"),
        "years": [],
        "effective_rate_pct": None,
        "monthly": None,
        "explain": None,
        "token": None,
    }
    if kind == "relative_buydown" and note_rate is not None and out["steps"]:
        temp = temporary_view(note_rate, out["steps"], b, terms, _source_text(inc))
        out.update({k: temp[k] for k in ("years", "explain", "token", "subsidy_usd", "base_rate_pct")})
        out["monthly"] = temp["years"][-1]["monthly"]
    elif kind == "advertised_rate" and out["rate_pct"] is not None:
        rate = out["rate_pct"]
        out["explain"] = explain_teaser(rate, note_rate, _source_text(inc))
        out["token"] = rate_token(f"{rate:g}% teaser", out["explain"])
        out["teaser_monthly"] = lines(b, rate, terms)
        if note_rate is not None:
            out["monthly"] = lines(b, note_rate, terms)
    elif kind == "permanent_buydown" and out["rate_pct"] is not None:
        out["effective_rate_pct"] = out["rate_pct"]
        out["monthly"] = lines(b, out["rate_pct"], terms)
    elif kind == "seller_credit" and out["credit_usd"] and note_rate is not None:
        pts = credit_points(out["credit_usd"], b.base_loan)
        rate = points_rate(note_rate, pts)
        out["effective_rate_pct"] = rate
        out["points_bought"] = pts
        out["monthly"] = lines(b, rate, terms)
    return out


def incentive_label(inc: Mapping[str, Any]) -> str:
    kind = inc.get("kind")
    if kind in RELATIVE_KINDS:
        steps = steps_of(inc.get("schedule"))
        who = f" ({inc['lender']})" if inc.get("lender") else ""
        return f"{schedule_text(steps) or inc.get('schedule')} temporary buydown{who}"
    if kind == "permanent_buydown":
        return f"Permanent buydown to {float(inc['rate_pct']):g}%"
    if kind == "advertised_rate":
        return f"Advertised teaser rate {float(inc['rate_pct']):g}%"
    if kind == "seller_credit":
        return f"Seller credit ${float(inc['credit_usd']):,.0f}"
    return "Financing incentive"


def estimate(
    terms: Mapping[str, Any],
    facts: Mapping[str, Any],
    market: Mapping[str, Any] | None,
    incentives: Sequence[Mapping[str, Any]] = (),
    overrides: Mapping[str, Any] | None = None,
    *,
    conforming_limit: int = CONFORMING_LIMIT,
    other_market: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return the payment estimate of one listing.

    market: {rate_pct, source, as_of, label} of the matching cached rate, or None.
    other_market: the market rate of the other rate type (conforming or jumbo) for conforming_view(), or None.
    overrides: down_pct, down_payment, rate_pct, term_years (temporary, never stored).
    A relative buydown offer uses the market estimate as its base rate. Its monthly is the long-term payment.
    """
    o = overrides or {}
    b = basis(terms, facts, o, conforming_limit=conforming_limit)
    scenarios: list[dict[str, Any]] = []
    notes = list(b.notes)
    note_rate: float | None = None
    if _num(o.get("rate_pct"), 0.001, 19.999) is not None:
        note_rate = float(o["rate_pct"])
        scenarios.append(_scenario("custom", "Your rate", note_rate, b, terms))
    if market and market.get("rate_pct"):
        rate = float(market["rate_pct"])
        if note_rate is None:
            note_rate = rate
        scenarios.append(
            _scenario(
                "market",
                "Market estimate",
                rate,
                b,
                terms,
                source=market.get("source"),
                as_of=market.get("as_of"),
            )
        )
        points = float(terms.get("points_max") or 0)
        if points > 0:
            scenarios.append(
                _scenario(
                    "points",
                    f"Market with {points:g} points",
                    points_rate(rate, points),
                    b,
                    terms,
                    points=points,
                )
            )
    offers = list(terms.get("offers") or [])
    for offer in offers:
        if offer.get("kind") == "relative_buydown" or offer.get("rate_pct") is None:
            continue
        if note_rate is None:
            note_rate = float(offer["rate_pct"])
    for offer in offers:
        key, label = f"offer:{offer['id']}", str(offer.get("lender") or "Lender offer")
        cash = cash_to_close(
            b,
            terms,
            points=float(offer.get("points") or 0),
            lender_credits=float(offer.get("lender_credits") or 0),
            fees=float(offer.get("fees") or 0),
        )
        extra = {
            "points": offer.get("points") or 0,
            "lock_expires": offer.get("lock_expires"),
            "cash_to_close": cash,
        }
        if offer.get("kind") == "relative_buydown":
            steps = steps_of(offer.get("steps"))
            if note_rate is None or not steps:
                notes.append(f"{label}: no market rate yet for the buydown base.")
                continue
            temp = temporary_view(note_rate, steps, b, terms, f"lender offer, {label}")
            scenarios.append(
                _scenario(key, label, note_rate, b, terms, kind="relative_buydown", temporary=temp, **extra)
            )
        else:
            scenarios.append(_scenario(key, label, float(offer["rate_pct"]), b, terms, kind="fixed", **extra))
    views = [incentive_view(i, note_rate, b, terms) for i in incentives]
    seller = sum(v["credit_usd"] or 0 for v in views if v["kind"] == "seller_credit")
    conventional = None
    if note_rate is not None:
        source = (
            "Your rate"
            if "custom" in {s["key"] for s in scenarios}
            else (market or {}).get("label") or "offer"
        )
        conventional = _column(b, terms, note_rate, f"{note_rate:g}%, {source}")
    chosen = choose_incentive(terms, facts, o, incentives, note_rate, conforming_limit)
    conforming = conforming_view(
        terms, facts, b, note_rate, market, other_market, o, conforming_limit=conforming_limit
    )
    return {
        "conventional": conventional,
        "incentive": chosen,
        "conforming": conforming,
        "label": LABEL,
        "listing_id": facts.get("id"),
        "price": b.price,
        "down_payment": b.down_payment,
        "down_pct": b.down_pct,
        "loan_amount": b.loan_amount,
        "base_loan": b.base_loan,
        "upfront_fee": b.upfront_fee,
        "ltv_pct": b.ltv_pct,
        "loan_type": b.loan_type,
        "rate_type": b.rate_type,
        "term_years": b.term_years,
        "tax": {"annual": b.tax_annual, "rate_pct": b.tax_rate_pct, "source": b.tax_source},
        "insurance": {"annual": b.insurance_annual, "source": b.insurance_source},
        "hoa": {"monthly": b.hoa_monthly, "known": b.hoa_known},
        "pmi_rate_pct": round(mortgage_insurance(b, terms) * 12 / b.base_loan * 100, 3)
        if b.base_loan
        else 0.0,
        "market": dict(market) if market else None,
        "note_rate_pct": note_rate,
        "scenarios": scenarios,
        "incentives": views,
        "cash_to_close": cash_to_close(b, terms, seller_credit=seller),
        "notes": notes,
        "profile_set": bool(terms.get("profile_set")),
    }


def _column(b: Basis, terms: Mapping[str, Any], rate: float, rate_note: str, **cash: float) -> dict[str, Any]:
    """Return one column of the listing view: the rate, the monthly lines, the loan and the cash to close."""
    return {
        "rate_pct": round(rate, 3),
        "rate_note": rate_note,
        "monthly": lines(b, rate, terms),
        "down_payment": b.down_payment,
        "down_pct": b.down_pct,
        "loan_amount": b.loan_amount,
        "ltv_pct": b.ltv_pct,
        "cash_to_close": cash_to_close(b, terms, **cash),
        "cash_plan": dict(b.cash) if b.cash else None,
        # The inputs of the web calculator (cashPlan() of lib/mortgage/calc.ts) for a cash tweak.
        "plan_inputs": {
            "points": float(cash.get("points") or 0),
            "credits": float(cash.get("lender_credits") or 0) + float(cash.get("seller_credit") or 0),
            "fees": float(cash.get("fees") or 0),
        },
    }


INCENTIVE_ORDER = ("relative_buydown", "permanent_buydown", "seller_credit", "advertised_rate")


def choose_incentive(
    terms: Mapping[str, Any],
    facts: Mapping[str, Any],
    overrides: Mapping[str, Any],
    incentives: Sequence[Mapping[str, Any]],
    note_rate: float | None,
    conforming_limit: int = CONFORMING_LIMIT,
) -> dict[str, Any] | None:
    """Return the "with incentive" column (owner, 2026-11-18): the detected incentive of the listing first,
    else our best lender offer (a temporary buydown offer first, else the lowest fixed rate below the market
    estimate).

    monthly is the payment of the headline: year 1 of a temporary buydown, the effective rate otherwise.
    long_monthly is the real cost: year 3+ of a buydown, the market rate after a teaser rate.
    The column has its own loan: the points and the credits change the cash plan and so the down payment.
    """
    ranked = sorted(
        (i for i in incentives if (i.get("kind") or "") in (*INCENTIVE_ORDER, "temporary_buydown")),
        key=lambda i: INCENTIVE_ORDER.index(
            "relative_buydown" if i["kind"] == "temporary_buydown" else i["kind"]
        ),
    )
    for inc in ranked:
        credit = float(inc.get("credit_usd") or 0) if inc.get("kind") == "seller_credit" else 0.0
        bi = basis(
            terms,
            facts,
            overrides,
            conforming_limit=conforming_limit,
            points=float(inc.get("points") or 0),
            credits=credit,
            fees=float(inc.get("fees_usd") or 0),
        )
        view = incentive_view(inc, note_rate, bi, terms)
        cash = {
            "points": float(inc.get("points") or 0),
            "seller_credit": credit,
            "fees": float(inc.get("fees_usd") or 0),
        }
        source = _source_text(inc)
        if view["kind"] == "relative_buydown" and view["years"]:
            first, last = view["years"][0], view["years"][-1]
            col = _column(bi, terms, first["rate"], view["explain"], **cash)
            return {
                **col,
                "from": "listing",
                "kind": "relative_buydown",
                "label": view["label"],
                "source": source,
                "steps": view["steps"],
                "years": view["years"],
                "explain": view["explain"],
                "temporary": True,
                "long_rate_pct": last["rate"],
                "long_monthly": last["monthly"],
                "long_from": last["year"].rstrip("+"),
            }
        if view["kind"] == "advertised_rate" and view.get("teaser_monthly"):
            col = _column(bi, terms, float(view["rate_pct"]), view["explain"], **cash)
            long_rate = note_rate if note_rate is not None else float(view["rate_pct"])
            return {
                **col,
                "from": "listing",
                "kind": "advertised_rate",
                "label": view["label"],
                "source": source,
                "steps": [],
                "years": [],
                "explain": view["explain"],
                "temporary": True,
                "long_rate_pct": long_rate,
                "long_monthly": lines(bi, long_rate, terms),
                "long_from": None,
            }
        if view.get("effective_rate_pct") is not None:
            rate = float(view["effective_rate_pct"])
            note = f"{rate:g}%, {view['label']}, source: {source}"
            col = _column(bi, terms, rate, note, **cash)
            return {
                **col,
                "from": "listing",
                "kind": view["kind"],
                "label": view["label"],
                "source": source,
                "steps": [],
                "years": [],
                "explain": None,
                "temporary": False,
                "long_rate_pct": rate,
                "long_monthly": col["monthly"],
                "long_from": None,
            }
    offers = list(terms.get("offers") or [])
    relative = [o for o in offers if o.get("kind") == "relative_buydown" and steps_of(o.get("steps"))]
    fixed = sorted(
        (o for o in offers if o.get("kind") != "relative_buydown" and o.get("rate_pct")),
        key=lambda o: float(o["rate_pct"]),
    )
    pick = relative[0] if relative and note_rate is not None else None
    if pick is None and fixed and (note_rate is None or float(fixed[0]["rate_pct"]) < note_rate):
        pick = fixed[0]
    if pick is None:
        return None
    label = str(pick.get("lender") or "Lender offer")
    cash = {
        "points": float(pick.get("points") or 0),
        "lender_credits": float(pick.get("lender_credits") or 0),
        "fees": float(pick.get("fees") or 0),
    }
    bo = basis(
        terms,
        facts,
        overrides,
        conforming_limit=conforming_limit,
        points=cash["points"],
        credits=cash["lender_credits"],
        fees=cash["fees"],
    )
    if pick in relative and note_rate is not None:
        steps = steps_of(pick.get("steps"))
        temp = temporary_view(note_rate, steps, bo, terms, f"lender offer, {label}")
        first, last = temp["years"][0], temp["years"][-1]
        col = _column(bo, terms, first["rate"], temp["explain"], **cash)
        return {
            **col,
            "from": "offer",
            "kind": "relative_buydown",
            "label": f"{label} {schedule_text(steps)} buydown",
            "source": f"lender offer, {label}",
            "steps": steps,
            "years": temp["years"],
            "explain": temp["explain"],
            "temporary": True,
            "long_rate_pct": last["rate"],
            "long_monthly": last["monthly"],
            "long_from": last["year"].rstrip("+"),
        }
    rate = float(pick["rate_pct"])
    col = _column(bo, terms, rate, f"{rate:g}%, lender offer, {label}", **cash)
    return {
        **col,
        "from": "offer",
        "kind": "fixed",
        "label": label,
        "source": f"lender offer, {label}",
        "steps": [],
        "years": [],
        "explain": None,
        "temporary": False,
        "long_rate_pct": rate,
        "long_monthly": col["monthly"],
        "long_from": None,
    }


#: Keys of an estimate that an AI tool can get. Each one is a computed output.
AI_KEYS = (
    "label",
    "conventional",
    "incentive",
    "conforming",
    "listing_id",
    "price",
    "down_payment",
    "down_pct",
    "loan_amount",
    "ltv_pct",
    "loan_type",
    "rate_type",
    "term_years",
    "tax",
    "insurance",
    "hoa",
    "pmi_rate_pct",
    "market",
    "note_rate_pct",
    "scenarios",
    "incentives",
    "cash_to_close",
    "notes",
)


def ai_view(est: Mapping[str, Any]) -> dict[str, Any]:
    """Return the part of an estimate that an AI can see: computed outputs only, no private input."""
    out = {k: est[k] for k in AI_KEYS if k in est}
    out["note"] = (
        "Estimate from the household defaults and the market rate. Not a loan offer. "
        "The household profile (income, credit, debts) is private and not available."
    )
    return out
