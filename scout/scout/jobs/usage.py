"""Usage rules of the Jobs page (work package L12).

Sources: subsystem-listings.md sections 5.5, 8.4 and 11 (row L12), PLAN.md section 5,
subsystem-property-context.md section 6.3 (floodInfo rule).

The module has no database step and no network step. scout.api.jobs reads the counters and uses these rules.

Rules:
1. Forecast for the month end. The listing part is the run rate of the month:
   (credits this month - floodInfo credits this month) x days of the month / day of the month.
2. PLAN.md section 5 (L12 delta): the forecast of realtyapi-redfin includes the floodInfo credits.
   The daily floodInfo batch stops at FLOOD_INFO_MONTHLY_CAP calls each month, and each call costs 1 credit.
   The floodInfo part is thus the cap, or the real use when the use is higher. The batch can use all of
   the cap in a few days during the backfill, so the run rate does not apply to it.
3. The forecast cost uses the month spend formula of the budget module (subsystem-listings.md 5.5).
4. The enable switch refuses a provider when the budget module refuses its settings (compute_limits).
   The budget module refuses a RealtyAPI provider in billing mode "free", because that mode has no monthly
   credit cap. reserve() and check_provider_start() use the same rule, so an enable by SQL cannot pass it.
5. The enable switch also refuses a paid provider with no daily credit limit (design 5.5: 300 credits in the
   steady state, 1,500 in the first load).
6. Purchase advice applies to billing mode "credits" only. The need is the forecast, cut to the monthly
   credit cap, minus the credits of this month and the vendor balance. The budget refuses each credit above
   the cap, so a purchase above the cap has no use. In billing mode "pro" the plan includes the credits.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from scout.egress.budget import (
    PAID_PREFIX,
    BudgetSettings,
    ProviderSettingsInvalid,
    compute_limits,
    month_spend_usd,
    needs_billing,
)

__all__ = [
    "FLOOD_INFO_MONTHLY_CAP",
    "FLOOD_INFO_PROVIDER",
    "FLOOD_INFO_SOURCE",
    "PAID_PREFIX",
    "PLAN_CREDITS_HIGH",
    "PLAN_CREDITS_LOW",
    "RUNWAY_SAMPLE_DAYS",
    "CreditForecast",
    "days_in_month",
    "enable_refusal",
    "forecast_month",
    "forecast_spend_usd",
    "needs_billing",
    "purchase_need",
    "runway_days",
]

#: The floodInfo calls use this provider (same key, same host and same counter as the listing requests).
FLOOD_INFO_PROVIDER = "realtyapi-redfin"
#: Monthly cap of floodInfo calls (subsystem-property-context.md 6.3, floodInfo rule 3). 1 credit each call.
FLOOD_INFO_MONTHLY_CAP = 200
#: Source slug of the runs of the daily floodInfo batch (work package PC-7). jobs.run.requests_made of these
#: runs gives the floodInfo credits of the month.
FLOOD_INFO_SOURCE = "realtyapi-floodinfo"
#: Steady-state plan range of RealtyAPI credits each month, floodInfo included (PLAN.md section 5, estimate).
PLAN_CREDITS_LOW = 2_190
PLAN_CREDITS_HIGH = 3_080
#: Days of use for the balance runway (the same sample as the runway alert of work package L8).
RUNWAY_SAMPLE_DAYS = 7


@dataclass(frozen=True)
class CreditForecast:
    """Credit forecast for the month end of one provider."""

    credits: int
    listing_credits: int
    flood_info_credits: int
    flood_info_used: int
    credits_month: int
    remaining_credits: int
    day_of_month: int
    days_in_month: int


def days_in_month(day: date) -> int:
    """Return the count of days of the month of the day."""
    return calendar.monthrange(day.year, day.month)[1]


def forecast_month(
    *,
    credits_month: int,
    flood_info_used: int,
    day_of_month: int,
    days_in_month: int,
    include_flood_info: bool,
) -> CreditForecast:
    """Return the credit forecast for the month end (rules 1 and 2)."""
    if not 28 <= days_in_month <= 31:
        raise ValueError("days_in_month must be 28 to 31.")
    if not 1 <= day_of_month <= days_in_month:
        raise ValueError("day_of_month must be 1 to days_in_month.")
    if credits_month < 0 or flood_info_used < 0:
        raise ValueError("A credit count must not be negative.")
    flood_used = min(flood_info_used, credits_month)
    listing_used = credits_month - flood_used
    listing = round(listing_used * days_in_month / day_of_month)
    flood = max(flood_used, FLOOD_INFO_MONTHLY_CAP) if include_flood_info else flood_used
    total = listing + flood
    return CreditForecast(
        credits=total,
        listing_credits=listing,
        flood_info_credits=flood,
        flood_info_used=flood_used,
        credits_month=credits_month,
        remaining_credits=max(0, total - credits_month),
        day_of_month=day_of_month,
        days_in_month=days_in_month,
    )


def forecast_spend_usd(settings: BudgetSettings, credits: int) -> Decimal:
    """Return the month spend in USD for the credit count (rule 3)."""
    return month_spend_usd(settings, credits)


def purchase_need(
    *,
    forecast_credits: int,
    credits_month: int,
    vendor_balance: int | None,
    monthly_credit_cap: int | None,
    billing_mode: str,
) -> int | None:
    """Return the credits to buy before the month end (rule 6), or None for no purchase advice.

    None: the billing mode is not "credits", or the vendor balance is not known.
    """
    if billing_mode != "credits" or vendor_balance is None:
        return None
    usable = forecast_credits if monthly_credit_cap is None else min(forecast_credits, monthly_credit_cap)
    return max(0, usable - credits_month - vendor_balance)


def runway_days(*, vendor_balance: int | None, credits_sample: int, sample_days: int) -> float | None:
    """Return the days of use that the vendor balance covers, or None with no balance or no use."""
    if vendor_balance is None or credits_sample <= 0 or sample_days <= 0:
        return None
    return round(vendor_balance / (credits_sample / sample_days), 1)


def enable_refusal(settings: BudgetSettings) -> str | None:
    """Return the reason that the enable switch refuses the provider, or None (rules 4 and 5)."""
    try:
        compute_limits(settings)
    except ProviderSettingsInvalid as exc:
        return exc.reason
    if needs_billing(settings.key) and settings.daily_credit_limit is None:
        return (
            f"The provider {settings.key} uses paid credits, but it has no daily credit limit. "
            "Set daily_credit_limit (300), first_load_daily_credit_limit (1500) and "
            "alert_target_credits (4000) first (runbook jobs-page.md, section 4.1)."
        )
    return None
