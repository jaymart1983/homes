"""Estimated property tax for the couple as new owners (work package PC-11).

Source: subsystem-property-context.md section 5.4.

- Salt Lake County and Lehi: market_value x 0.55 x tax_rate. Utah exempts 45 % of the market value of a
  primary residence, so 55 % is taxed. ref.tax_rule gives the share.
- Ada County: (market_value - exemption) x TCA levy rate, with
  exemption = min(exemption_percent x eligible value, exemption_cap).
  ref.tax_rule gives the percent and the cap.

Rate sources:

- Salt Lake County: the county layer gives tax_rate on the parcel row. If the row has no rate (a fallback
  layer), the code uses ref.tax_rate.
- Lehi: ref.tax_rate. The join from the LIR tax district to the state file is not verified (test T3).
  The result is "rate not available" until the setting tax.join_check.49049 records a pass of T3.
- Ada County: ref.tax_rate. The Ada layer has no rate.

The result is an estimate. The real bill comes from the county Treasurer.
The functions in this module send no network request. estimate_for_listing reads the database only.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal, Protocol

from scout.records.tax_rates import COUNTY_STATE, normalize_district

LABEL = "Estimated tax for you (estimate)"
CURRENT_OWNER_LABEL = "Tax paid by the current owner"
RATE_NOT_AVAILABLE = "rate not available"

# Counties where the rate join needs a passed check before the estimate uses ref.tax_rate (section 5.4).
JOIN_CHECK_REQUIRED = {"49049": "T3"}
JOIN_CHECK_KEY = "tax.join_check.{county_fips}"
# The county layer gives the rate on the parcel row only in Salt Lake County.
PARCEL_RATE_COUNTIES = frozenset({"49035"})

Status = Literal["ok", "no_parcel", "value_not_available", "rule_not_available", "rate_not_available"]


@dataclass(frozen=True)
class TaxRule:
    """One row of ref.tax_rule."""

    state: str
    year: int
    residential_taxable_share: Decimal | None
    exemption_percent: Decimal | None
    exemption_cap: int | None
    exemption_land_acres: Decimal | None
    verified: bool
    source_url: str


@dataclass(frozen=True)
class RateRow:
    """One row of ref.tax_rate. district_code is the normalized code."""

    county_fips: str
    year: int
    district_code: str
    rate: Decimal
    source_url: str


@dataclass(frozen=True)
class ParcelTax:
    """The parcel values that the estimate needs (core.parcel)."""

    county_fips: str
    market_value: int | None
    tax_district: str | None
    tax_rate: Decimal | None
    tax_year: int | None
    parcel_match: str | None = None


@dataclass(frozen=True)
class JoinCheck:
    """Result of a join test such as T3, from the setting tax.join_check.<county_fips>."""

    status: str = "pending"
    checked_on: date | None = None
    note: str | None = None

    @property
    def passed(self) -> bool:
        return self.status == "passed" and self.checked_on is not None

    @classmethod
    def from_setting(cls, value: Any) -> JoinCheck:
        """Read the JSON value of the setting. A value that is not valid gives the status pending."""
        if not isinstance(value, Mapping):
            return cls()
        status = value.get("status")
        if status not in ("passed", "failed", "pending"):
            return cls()
        checked_on: date | None = None
        raw_date = value.get("checked_on")
        if isinstance(raw_date, str):
            try:
                checked_on = date.fromisoformat(raw_date)
            except ValueError:
                checked_on = None
        note = value.get("note")
        return cls(status=status, checked_on=checked_on, note=note if isinstance(note, str) else None)


@dataclass(frozen=True)
class TaxEstimate:
    """The new-owner tax line of the property context panel."""

    status: Status
    label: str = LABEL
    amount_usd: int | None = None
    amount_exact: Decimal | None = None
    market_value: int | None = None
    exemption: Decimal | None = None
    taxable_value: Decimal | None = None
    rate: Decimal | None = None
    rate_year: int | None = None
    rate_source: Literal["parcel_layer", "ref_tax_rate"] | None = None
    rate_source_url: str | None = None
    district_code: str | None = None
    rule_year: int | None = None
    rule_verified: bool | None = None
    formula: str | None = None
    message: str | None = None
    notes: tuple[str, ...] = field(default_factory=tuple)

    def as_dict(self) -> dict[str, Any]:
        """Return the values as JSON-ready types. Decimal values become text with no trailing zeros."""
        out: dict[str, Any] = {}
        for key, value in self.__dict__.items():
            if isinstance(value, Decimal):
                out[key] = format(value.normalize(), "f")
            elif isinstance(value, tuple):
                out[key] = list(value)
            else:
                out[key] = value
        return out


# Formulas --------------------------------------------------------------------------------------------------


def _dec(value: int | Decimal) -> Decimal:
    return value if isinstance(value, Decimal) else Decimal(value)


def utah_tax(market_value: int | Decimal, share: Decimal, rate: Decimal) -> Decimal:
    """Utah primary residence: market value x taxed share x rate."""
    if _dec(market_value) < 0 or not 0 < share <= 1 or rate < 0:
        raise ValueError("The market value, the share or the rate is not valid.")
    return _dec(market_value) * share * rate


def idaho_exemption(eligible_value: int | Decimal, percent: Decimal, cap: int) -> Decimal:
    """Idaho homeowner exemption: the lesser of percent x eligible value and the cap."""
    if _dec(eligible_value) < 0 or not 0 < percent <= 1 or cap < 0:
        raise ValueError("The eligible value, the percent or the cap is not valid.")
    return min(_dec(eligible_value) * percent, Decimal(cap))


def idaho_tax(market_value: int | Decimal, exemption: Decimal, rate: Decimal) -> Decimal:
    """Idaho: (market value - exemption) x levy rate. The taxable value is never below 0."""
    if rate < 0:
        raise ValueError("The rate is not valid.")
    return max(Decimal(0), _dec(market_value) - exemption) * rate


class _HasYear(Protocol):
    @property
    def year(self) -> int: ...


def choose_by_year[Y: _HasYear](rows: Iterable[Y], target_year: int) -> Y | None:
    """Return the row of the newest year at or before the target year.

    If no such row exists, return the row of the oldest later year.
    """
    rows = list(rows)
    before = [r for r in rows if r.year <= target_year]
    if before:
        return max(before, key=lambda r: r.year)
    return min(rows, key=lambda r: r.year) if rows else None


def _usd(value: Decimal) -> int:
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _money(value: int | Decimal) -> str:
    return f"{_dec(value).quantize(Decimal(1), rounding=ROUND_HALF_UP):,}"


def _rate_text(rate: Decimal) -> str:
    return format(rate.normalize(), "f")


# Estimate ---------------------------------------------------------------------------------------------------


def _choose_rate(
    parcel: ParcelTax, rates: Sequence[RateRow], target_year: int
) -> tuple[RateRow | None, str | None, Literal["parcel_layer", "ref_tax_rate"] | None]:
    """Return (rate row, normalized district code, source). The rate row is None if no rate exists."""
    code = normalize_district(parcel.county_fips, parcel.tax_district)
    if parcel.county_fips in PARCEL_RATE_COUNTIES and parcel.tax_rate is not None and parcel.tax_rate > 0:
        layer = RateRow(parcel.county_fips, parcel.tax_year or target_year, code or "", parcel.tax_rate, "")
        return layer, code, "parcel_layer"
    if code is None:
        return None, None, None
    same = [r for r in rates if r.county_fips == parcel.county_fips and r.district_code == code]
    chosen = choose_by_year(same, target_year)
    return chosen, code, ("ref_tax_rate" if chosen else None)


def estimate_new_owner_tax(
    parcel: ParcelTax | None,
    *,
    rules: Iterable[TaxRule],
    rates: Sequence[RateRow],
    join_checks: Mapping[str, JoinCheck] | None = None,
    today: date | None = None,
) -> TaxEstimate:
    """Return the estimated yearly tax of a new owner who uses the house as the primary residence."""
    if parcel is None:
        return TaxEstimate(status="no_parcel", message="No parcel matches the listing.")
    state = COUNTY_STATE.get(parcel.county_fips)
    if state is None:
        return TaxEstimate(status="rule_not_available", message="The county is not a county of the rebuild.")
    notes: list[str] = []
    if parcel.parcel_match in ("point", "buffer"):
        notes.append("The parcel is matched by location. It may be a neighbor parcel.")
    market = parcel.market_value
    if market is None or market <= 0:
        return TaxEstimate(
            status="value_not_available", message="The parcel has no market value.", notes=tuple(notes)
        )
    target_year = parcel.tax_year or (today or date.today()).year
    rule = choose_by_year([r for r in rules if r.state == state], target_year)
    if rule is None:
        return TaxEstimate(
            status="rule_not_available",
            market_value=market,
            message=f"No tax rule exists for the state {state}.",
            notes=tuple(notes),
        )
    if not rule.verified:
        notes.append(f"The {state} tax rule for {rule.year} is not verified.")
    if rule.year != target_year:
        notes.append(f"The tax rule is for {rule.year}. The parcel values are for {target_year}.")

    base = {
        "market_value": market,
        "rule_year": rule.year,
        "rule_verified": rule.verified,
    }
    test = JOIN_CHECK_REQUIRED.get(parcel.county_fips)
    if test is not None:
        check = (join_checks or {}).get(parcel.county_fips, JoinCheck())
        if not check.passed:
            notes.append(f"The tax-district join is not verified. Test {test} must pass first.")
            return TaxEstimate(
                status="rate_not_available", message=RATE_NOT_AVAILABLE, notes=tuple(notes), **base
            )

    chosen, code, source = _choose_rate(parcel, rates, target_year)
    if chosen is None:
        if code is None:
            notes.append("The parcel has no tax district.")
        return TaxEstimate(
            status="rate_not_available",
            message=RATE_NOT_AVAILABLE,
            district_code=code,
            notes=tuple(notes),
            **base,
        )
    if chosen.year != target_year:
        notes.append(f"The rate is for {chosen.year}. The rate for {target_year} is not loaded.")

    if state == "UT":
        share = rule.residential_taxable_share
        if share is None:
            return TaxEstimate(status="rule_not_available", message="The Utah rule has no share.", **base)
        taxable = _dec(market) * share
        exact = utah_tax(market, share, chosen.rate)
        exemption = _dec(market) - taxable
        formula = f"{_money(market)} x {_rate_text(share)} x {_rate_text(chosen.rate)}"
        notes.append("Utah taxes 55 % of the value of a primary residence. You must live in the house.")
    else:
        pct, cap = rule.exemption_percent, rule.exemption_cap
        if pct is None or cap is None:
            return TaxEstimate(
                status="rule_not_available", message="The Idaho rule has no percent or cap.", **base
            )
        exemption = idaho_exemption(market, pct, cap)
        taxable = max(Decimal(0), _dec(market) - exemption)
        exact = idaho_tax(market, exemption, chosen.rate)
        exempt_text = f"min({_rate_text(pct)} x {_money(market)}, {_money(cap)})"
        formula = f"({_money(market)} - {exempt_text}) x {_rate_text(chosen.rate)}"
        notes.append("The homeowner exemption needs an application to the county assessor.")
        notes.append(
            "The estimate uses the full market value as the eligible value. "
            "A lot of more than one acre gets a smaller exemption."
        )
    notes.append("The real tax bill comes from the county Treasurer.")
    return TaxEstimate(
        status="ok",
        amount_usd=_usd(exact),
        amount_exact=exact,
        exemption=exemption,
        taxable_value=taxable,
        rate=chosen.rate,
        rate_year=chosen.year,
        rate_source=source,
        rate_source_url=chosen.source_url or None,
        district_code=code,
        formula=formula,
        notes=tuple(notes),
        **base,
    )


# Database reader --------------------------------------------------------------------------------------------

_PARCEL_SQL = """
SELECT p.county_fips, p.market_value, p.tax_district, p.tax_rate, p.tax_year, c.parcel_match
FROM core.listing_context c JOIN core.parcel p ON p.id = c.parcel_id
WHERE c.listing_id = %s
"""
_RULES_SQL = """
SELECT state, year, residential_taxable_share, exemption_percent, exemption_cap, exemption_land_acres,
       verified, source_url
FROM ref.tax_rule WHERE state = %s
"""
_RATES_SQL = """
SELECT county_fips, year, district_code, rate, source_url
FROM ref.tax_rate WHERE state = %s AND county_fips = %s AND district_code = %s
"""
_SETTING_SQL = "SELECT value FROM ops.setting WHERE key = %s"
_PAID_SQL = """
SELECT roll_year, taxes_due FROM core.tax_history
WHERE listing_id = %s AND taxes_due IS NOT NULL
ORDER BY roll_year DESC LIMIT 1
"""


async def estimate_for_listing(conn: Any, listing_id: int, *, today: date | None = None) -> dict[str, Any]:
    """Return the two tax lines of the panel for one listing. Read the database only. Send no request.

    conn is a psycopg AsyncConnection of the role scout_app or scout_worker.
    """
    cur = await conn.execute(_PAID_SQL, (listing_id,))
    paid = await cur.fetchone()
    current_owner = (
        {"label": f"{CURRENT_OWNER_LABEL}, {paid[0]}", "year": int(paid[0]), "amount": format(paid[1], "f")}
        if paid
        else None
    )
    cur = await conn.execute(_PARCEL_SQL, (listing_id,))
    row = await cur.fetchone()
    parcel = None if row is None else ParcelTax(*row)
    rules: list[TaxRule] = []
    rates: list[RateRow] = []
    checks: dict[str, JoinCheck] = {}
    if parcel is not None and parcel.county_fips in COUNTY_STATE:
        state = COUNTY_STATE[parcel.county_fips]
        cur = await conn.execute(_RULES_SQL, (state,))
        rules = [TaxRule(*r) for r in await cur.fetchall()]
        code = normalize_district(parcel.county_fips, parcel.tax_district)
        if code is not None:
            cur = await conn.execute(_RATES_SQL, (state, parcel.county_fips, code))
            rates = [RateRow(*r) for r in await cur.fetchall()]
        if parcel.county_fips in JOIN_CHECK_REQUIRED:
            key = JOIN_CHECK_KEY.format(county_fips=parcel.county_fips)
            cur = await conn.execute(_SETTING_SQL, (key,))
            found = await cur.fetchone()
            checks[parcel.county_fips] = JoinCheck.from_setting(None if found is None else found[0])
    estimate = estimate_new_owner_tax(parcel, rules=rules, rates=rates, join_checks=checks, today=today)
    return {"current_owner": current_owner, "new_owner": estimate.as_dict()}
