"""Unit tests of the Jobs page usage rules (work package L12). No database.

Checks:
- The month-end forecast of realtyapi-redfin includes the floodInfo credits (PLAN.md section 5, L12 delta).
  The floodInfo part is the monthly floodInfo cap of 200 credits, or the real use when it is higher.
- The listing part of the forecast is the run rate of the month: credits / day of month x days of month.
- The plan range of PLAN.md section 5 (2,190 to 3,080 credits) includes the floodInfo cap.
- The forecast cost uses the month spend formula of the budget module.
- The purchase need and the balance runway. The purchase need is cut to the monthly credit cap and
  applies to billing mode "credits" only.
- The enable switch refuses a provider with budget settings that the code refuses, and a RealtyAPI
  provider in billing mode "free" (that mode has no monthly credit cap). The budget engine holds the
  free-mode rule. The switch also refuses a RealtyAPI provider with no daily credit limit.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from scout.egress.budget import BudgetSettings, ProviderSettingsInvalid, compute_limits
from scout.jobs import usage


def test_flood_info_cap_and_plan_range_values() -> None:
    assert usage.FLOOD_INFO_MONTHLY_CAP == 200
    assert usage.FLOOD_INFO_PROVIDER == "realtyapi-redfin"
    # PLAN.md section 5: about 2,190 to 2,880 credits for the listings, plus 0 to 200 for floodInfo.
    assert usage.PLAN_CREDITS_LOW == 2_190
    assert usage.PLAN_CREDITS_HIGH == 3_080
    assert usage.PLAN_CREDITS_HIGH - usage.FLOOD_INFO_MONTHLY_CAP == 2_880


def test_forecast_adds_the_flood_info_cap_when_no_flood_call_was_made() -> None:
    f = usage.forecast_month(
        credits_month=900, flood_info_used=0, day_of_month=10, days_in_month=30, include_flood_info=True
    )
    assert f.listing_credits == 2_700
    assert f.flood_info_credits == 200
    assert f.credits == 2_900
    assert f.remaining_credits == 2_000


def test_forecast_does_not_count_flood_info_calls_twice() -> None:
    # 50 of the 900 credits were floodInfo calls. The run rate uses the other 850 credits only.
    f = usage.forecast_month(
        credits_month=900, flood_info_used=50, day_of_month=10, days_in_month=30, include_flood_info=True
    )
    assert f.listing_credits == 2_550
    assert f.flood_info_used == 50
    assert f.flood_info_credits == 200
    assert f.credits == 2_750


def test_forecast_uses_the_real_flood_info_use_above_the_cap() -> None:
    f = usage.forecast_month(
        credits_month=600, flood_info_used=250, day_of_month=15, days_in_month=30, include_flood_info=True
    )
    assert f.listing_credits == 700
    assert f.flood_info_credits == 250
    assert f.credits == 950


def test_forecast_without_flood_info_for_other_providers() -> None:
    f = usage.forecast_month(
        credits_month=900, flood_info_used=0, day_of_month=10, days_in_month=30, include_flood_info=False
    )
    assert f.flood_info_credits == 0
    assert f.credits == 2_700


def test_forecast_on_the_first_day_with_no_use() -> None:
    f = usage.forecast_month(
        credits_month=0, flood_info_used=0, day_of_month=1, days_in_month=31, include_flood_info=True
    )
    assert f.listing_credits == 0
    assert f.credits == 200
    assert f.remaining_credits == 200


def test_forecast_clamps_a_flood_info_count_above_the_month_count() -> None:
    f = usage.forecast_month(
        credits_month=10, flood_info_used=40, day_of_month=5, days_in_month=30, include_flood_info=True
    )
    assert f.listing_credits == 0
    assert f.credits == 200
    assert f.remaining_credits == 190


@pytest.mark.parametrize(("day", "days"), [(0, 30), (31, 30), (1, 27), (1, 32)])
def test_forecast_refuses_a_bad_day(day: int, days: int) -> None:
    with pytest.raises(ValueError):
        usage.forecast_month(
            credits_month=1, flood_info_used=0, day_of_month=day, days_in_month=days, include_flood_info=True
        )


def test_forecast_refuses_negative_counts() -> None:
    with pytest.raises(ValueError):
        usage.forecast_month(
            credits_month=-1, flood_info_used=0, day_of_month=1, days_in_month=30, include_flood_info=True
        )
    with pytest.raises(ValueError):
        usage.forecast_month(
            credits_month=1, flood_info_used=-1, day_of_month=1, days_in_month=30, include_flood_info=True
        )


def test_days_in_month() -> None:
    assert usage.days_in_month(date(2026, 11, 14)) == 30
    assert usage.days_in_month(date(2026, 12, 31)) == 31
    assert usage.days_in_month(date(2027, 2, 1)) == 28
    assert usage.days_in_month(date(2028, 2, 29)) == 29


def test_forecast_spend_uses_the_month_spend_formula() -> None:
    credits = BudgetSettings(
        key="realtyapi-redfin", billing_mode="credits", credit_price_usd=Decimal("0.005")
    )
    assert usage.forecast_spend_usd(credits, 2_900) == Decimal("14.500")
    pro = BudgetSettings(
        key="realtyapi-redfin",
        billing_mode="pro",
        plan_fee_usd=Decimal("49"),
        plan_included=20_000,
        overage_price_usd=Decimal("0.004"),
    )
    assert usage.forecast_spend_usd(pro, 3_080) == Decimal("49")
    free = BudgetSettings(key="web-push")
    assert usage.forecast_spend_usd(free, 500) == Decimal("0")


def need(
    forecast: int,
    month: int,
    balance: int | None,
    cap: int | None = 10_000,
    mode: str = "credits",
) -> int | None:
    return usage.purchase_need(
        forecast_credits=forecast,
        credits_month=month,
        vendor_balance=balance,
        monthly_credit_cap=cap,
        billing_mode=mode,
    )


def test_purchase_need() -> None:
    assert need(2_900, 900, 1_500) == 500
    assert need(2_900, 900, 3_000) == 0
    assert need(2_900, 900, None) is None


def test_purchase_need_is_cut_to_the_monthly_credit_cap() -> None:
    # First load: 3,000 credits on day 2 of a 31-day month gives a forecast of about 46,700 credits.
    f = usage.forecast_month(
        credits_month=3_000, flood_info_used=0, day_of_month=2, days_in_month=31, include_flood_info=True
    )
    assert f.credits > 40_000
    # The budget refuses each credit above the cap of 10,000 (50 USD at 0.005 USD).
    assert need(f.credits, 3_000, 1_000) == 6_000
    assert need(f.credits, 3_000, 7_000) == 0
    # No cap known (settings refused): the forecast applies.
    assert need(5_000, 1_000, 1_000, cap=None) == 3_000


def test_purchase_need_gives_no_advice_outside_credits_mode() -> None:
    assert need(2_900, 900, 100, mode="pro") is None
    assert need(2_900, 900, 100, mode="free") is None


def test_runway_days() -> None:
    assert usage.runway_days(vendor_balance=700, credits_sample=700, sample_days=7) == 7.0
    assert usage.runway_days(vendor_balance=100, credits_sample=0, sample_days=7) is None
    assert usage.runway_days(vendor_balance=None, credits_sample=700, sample_days=7) is None


def test_needs_billing() -> None:
    assert usage.needs_billing("realtyapi-redfin")
    assert usage.needs_billing("realtyapi-realtor")
    assert not usage.needs_billing("web-push")
    assert not usage.needs_billing("img-proxy-keep")


def test_enable_is_refused_for_a_realtyapi_provider_in_free_mode() -> None:
    reason = usage.enable_refusal(BudgetSettings(key="realtyapi-redfin"))
    assert reason is not None and "billing mode" in reason


def test_free_mode_refusal_is_in_the_budget_engine() -> None:
    # The worker uses compute_limits() in reserve() and check_provider_start(). The rule must be there,
    # so an enable with SQL cannot pass it.
    with pytest.raises(ProviderSettingsInvalid) as info:
        compute_limits(BudgetSettings(key="realtyapi-redfin", daily_credit_limit=300))
    assert "billing mode is free" in info.value.reason


def test_enable_is_refused_for_a_price_below_the_floor() -> None:
    reason = usage.enable_refusal(
        BudgetSettings(
            key="realtyapi-redfin",
            billing_mode="credits",
            credit_price_usd=Decimal("0.001"),
            daily_credit_limit=300,
        )
    )
    assert reason is not None and "floor" in reason


def test_enable_is_refused_for_pro_mode_with_no_plan_values() -> None:
    reason = usage.enable_refusal(
        BudgetSettings(key="realtyapi-redfin", billing_mode="pro", daily_credit_limit=300)
    )
    assert reason is not None


def test_enable_is_refused_for_a_paid_provider_with_no_daily_limit() -> None:
    for settings in (
        BudgetSettings(key="realtyapi-redfin", billing_mode="credits", credit_price_usd=Decimal("0.005")),
        BudgetSettings(
            key="realtyapi-redfin",
            billing_mode="pro",
            plan_fee_usd=Decimal("49"),
            plan_included=20_000,
            overage_price_usd=Decimal("0.004"),
            first_load_daily_credit_limit=1_500,
            budget_phase="first_load",
        ),
    ):
        reason = usage.enable_refusal(settings)
        assert reason is not None and "daily credit limit" in reason


def test_enable_is_permitted_for_valid_settings() -> None:
    assert (
        usage.enable_refusal(
            BudgetSettings(
                key="realtyapi-redfin",
                billing_mode="credits",
                credit_price_usd=Decimal("0.005"),
                daily_credit_limit=300,
                first_load_daily_credit_limit=1_500,
                budget_phase="first_load",
                alert_target_credits=4_000,
            )
        )
        is None
    )
    # A free provider needs no daily limit.
    assert usage.enable_refusal(BudgetSettings(key="web-push")) is None
