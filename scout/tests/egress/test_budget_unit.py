"""Unit tests of the budget rules of work package L2 (subsystem-listings.md sections 5.5 and 8.1).

These tests need no database. They check the limit calculation, the code ceiling and the price floors.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from scout.egress import budget
from scout.egress.budget import BudgetSettings, ProviderSettingsInvalid, compute_limits, month_spend_usd


def credits_mode(price: str = "0.005", cap: str | None = "50", **kw: object) -> BudgetSettings:
    values: dict[str, object] = {
        "key": "l2-unit",
        "billing_mode": "credits",
        "credit_price_usd": Decimal(price),
        "monthly_cap_usd": None if cap is None else Decimal(cap),
    }
    values.update(kw)
    return BudgetSettings(**values)  # type: ignore[arg-type]


def pro_mode(**kw: object) -> BudgetSettings:
    values: dict[str, object] = {
        "key": "l2-unit",
        "billing_mode": "pro",
        "plan_fee_usd": Decimal("49"),
        "plan_included": 20_000,
        "overage_price_usd": Decimal("0.004"),
        "monthly_cap_usd": Decimal("50"),
    }
    values.update(kw)
    return BudgetSettings(**values)  # type: ignore[arg-type]


# ---------------------------------------------------------------- code constants


def test_code_constants_have_the_design_values() -> None:
    assert budget.CODE_CEILING_USD == Decimal("50")
    assert budget.MIN_CREDIT_PRICE_USD == Decimal("0.005")
    assert budget.MIN_OVERAGE_PRICE_USD == Decimal("0.004")
    assert budget.MAX_PLAN_INCLUDED == 20_000
    assert budget.PRO_MARGIN_CREDITS == 1_000
    assert budget.MAX_MANUAL_REFRESHES_PER_DAY == 2
    assert budget.ALERT_LEVELS == (50, 80, 95)


# ---------------------------------------------------------------- monthly credit cap


def test_credits_mode_at_0_005_gives_10000() -> None:
    limits = compute_limits(credits_mode("0.005"))
    assert limits.monthly_credit_cap == 10_000
    assert limits.cap_source == "setting"


def test_credits_mode_at_0_0065_gives_7692() -> None:
    assert compute_limits(credits_mode("0.0065")).monthly_credit_cap == 7_692


def test_pro_mode_gives_19000() -> None:
    assert compute_limits(pro_mode()).monthly_credit_cap == 19_000


def test_cap_of_500_is_cut_to_the_code_ceiling() -> None:
    limits = compute_limits(credits_mode("0.005", cap="500"))
    assert limits.monthly_cap_usd == Decimal("50")
    assert limits.monthly_credit_cap == 10_000
    assert limits.cap_source == "code_ceiling"


def test_no_cap_setting_uses_the_code_ceiling() -> None:
    limits = compute_limits(credits_mode("0.005", cap=None))
    assert limits.monthly_credit_cap == 10_000
    assert limits.cap_source == "code_ceiling"


def test_a_lower_cap_gives_a_lower_credit_cap() -> None:
    # E-11 setting: 0.025 USD at 0.005 USD is 5 credits.
    assert compute_limits(credits_mode("0.005", cap="0.025")).monthly_credit_cap == 5
    assert compute_limits(credits_mode("0.005", cap="20")).monthly_credit_cap == 4_000


def test_floor_division_never_rounds_up() -> None:
    # 0.029 / 0.005 = 5.8. The cap must be 5, never 6.
    assert compute_limits(credits_mode("0.005", cap="0.029")).monthly_credit_cap == 5


def test_pro_mode_cap_with_room_for_a_few_overage_credits() -> None:
    # Fee 49 USD and cap 50 USD leave 1 USD = 250 overage credits. The margin rule (19,000) is lower.
    assert compute_limits(pro_mode(plan_included=10_000)).monthly_credit_cap == 9_000


def test_pro_mode_fee_above_the_cap_refuses_each_request() -> None:
    assert compute_limits(pro_mode(monthly_cap_usd=Decimal("40"))).monthly_credit_cap == 0
    assert (
        compute_limits(
            pro_mode(plan_fee_usd=Decimal("60"), monthly_cap_usd=Decimal("500"))
        ).monthly_credit_cap
        == 0
    )


def test_pro_mode_cap_of_500_is_cut_to_the_code_ceiling() -> None:
    limits = compute_limits(pro_mode(monthly_cap_usd=Decimal("500")))
    assert limits.monthly_credit_cap == 19_000
    assert limits.monthly_cap_usd == Decimal("50")


def test_free_mode_has_no_credit_cap() -> None:
    limits = compute_limits(BudgetSettings(key="l2-free", billing_mode="free"))
    assert limits.monthly_credit_cap is None


# ---------------------------------------------------------------- price floors stop the provider


def test_credit_price_below_the_floor_stops_the_provider() -> None:
    with pytest.raises(ProviderSettingsInvalid) as info:
        compute_limits(credits_mode("0.001"))
    assert info.value.outcome == "blocked"
    assert "0.005" in info.value.reason


def test_credit_price_at_the_floor_is_accepted() -> None:
    assert compute_limits(credits_mode("0.005")).monthly_credit_cap == 10_000


def test_missing_credit_price_stops_the_provider() -> None:
    with pytest.raises(ProviderSettingsInvalid):
        compute_limits(BudgetSettings(key="l2-unit", billing_mode="credits"))


def test_overage_price_below_the_floor_stops_the_provider() -> None:
    with pytest.raises(ProviderSettingsInvalid):
        compute_limits(pro_mode(overage_price_usd=Decimal("0.003")))


def test_plan_included_above_the_maximum_stops_the_provider() -> None:
    with pytest.raises(ProviderSettingsInvalid):
        compute_limits(pro_mode(plan_included=20_001))


@pytest.mark.parametrize("field", ["plan_fee_usd", "plan_included", "overage_price_usd"])
def test_missing_pro_setting_stops_the_provider(field: str) -> None:
    with pytest.raises(ProviderSettingsInvalid):
        compute_limits(pro_mode(**{field: None}))


def test_free_mode_with_a_request_cost_stops_the_provider() -> None:
    # A paid provider in free mode would have no money cap. The code refuses this setting.
    with pytest.raises(ProviderSettingsInvalid):
        compute_limits(
            BudgetSettings(key="l2-free", billing_mode="free", cost_per_request_usd=Decimal("0.01"))
        )


def test_unknown_billing_mode_stops_the_provider() -> None:
    with pytest.raises(ProviderSettingsInvalid):
        compute_limits(BudgetSettings(key="l2-unit", billing_mode="prepaid"))


@pytest.mark.parametrize("value", [0, -1, 101])
def test_bad_credits_per_request_stops_the_provider(value: int) -> None:
    with pytest.raises(ProviderSettingsInvalid):
        compute_limits(credits_mode(credits_per_request=value))


# ---------------------------------------------------------------- daily limits


def test_daily_limit_follows_the_budget_phase() -> None:
    steady = credits_mode(daily_credit_limit=300, first_load_daily_credit_limit=1_500)
    assert compute_limits(steady).daily_credit_limit == 300
    first = credits_mode(
        daily_credit_limit=300, first_load_daily_credit_limit=1_500, budget_phase="first_load"
    )
    assert compute_limits(first).daily_credit_limit == 1_500


def test_first_load_phase_without_its_limit_uses_the_steady_limit() -> None:
    first = credits_mode(daily_credit_limit=300, budget_phase="first_load")
    assert compute_limits(first).daily_credit_limit == 300


# ---------------------------------------------------------------- month spend formula


def test_month_spend_in_credits_mode() -> None:
    assert month_spend_usd(credits_mode("0.005"), 2_000) == Decimal("10.000")


def test_month_spend_in_pro_mode() -> None:
    assert month_spend_usd(pro_mode(), 5_000) == Decimal("49")
    assert month_spend_usd(pro_mode(), 20_100) == Decimal("49.400")


def test_month_spend_in_free_mode_is_zero() -> None:
    assert month_spend_usd(BudgetSettings(key="l2-free", billing_mode="free"), 999) == Decimal("0")


# ---------------------------------------------------------------- helpers


def test_search_run_credit_limit() -> None:
    # Number of parts x 1.5, plus 2 (subsystem-listings.md section 5.5). Round up.
    assert budget.search_run_credit_limit(15) == 25
    assert budget.search_run_credit_limit(1) == 4
    assert budget.search_run_credit_limit(8) == 14
    with pytest.raises(ValueError):
        budget.search_run_credit_limit(0)


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"x-credits-remaining": "233"}, 233),
        ({"X-Credits-Remaining": " 17 "}, 17),
        ({"x-credits-remaining": "abc"}, None),
        ({"x-credits-remaining": "-4"}, None),
        ({}, None),
    ],
)
def test_parse_credits_remaining(headers: dict[str, str], expected: int | None) -> None:
    assert budget.parse_credits_remaining(headers) == expected


def test_budget_exceeded_gives_run_outcome_budget() -> None:
    exc = budget.BudgetExceeded("l2-unit", "monthly_cap", "Test.")
    assert exc.outcome == "budget"
    assert exc.limit == "monthly_cap"


# ---------------------------------------------------------------- review fixes: paid providers need billing


def test_needs_billing() -> None:
    assert budget.needs_billing("realtyapi-redfin")
    assert budget.needs_billing("realtyapi-zillow")
    assert not budget.needs_billing("web-push")
    assert not budget.needs_billing("l2-free")


def test_paid_provider_in_free_mode_stops_the_provider() -> None:
    # Free mode has no monthly credit cap. A RealtyAPI provider must use credits or pro (design 5.5).
    with pytest.raises(ProviderSettingsInvalid) as info:
        compute_limits(BudgetSettings(key="realtyapi-redfin"))
    assert info.value.outcome == "blocked"
    assert "billing mode is free" in info.value.reason


def test_paid_provider_in_credits_or_pro_mode_is_accepted() -> None:
    assert compute_limits(credits_mode(key="realtyapi-redfin")).monthly_credit_cap == 10_000
    assert compute_limits(pro_mode(key="realtyapi-redfin")).monthly_credit_cap == 19_000


# ---------------------------------------------------------------- review fixes: billing period


@pytest.mark.parametrize(
    ("day", "cycle_day", "start", "end"),
    [
        (date(2026, 11, 16), None, date(2026, 11, 1), date(2026, 12, 1)),
        (date(2026, 12, 31), 1, date(2026, 12, 1), date(2027, 1, 1)),
        (date(2026, 11, 14), 14, date(2026, 11, 14), date(2026, 12, 14)),
        (date(2026, 12, 13), 14, date(2026, 11, 14), date(2026, 12, 14)),
        (date(2026, 11, 13), 14, date(2026, 10, 14), date(2026, 11, 14)),
        (date(2027, 1, 20), 14, date(2027, 1, 14), date(2027, 2, 14)),
        # A cycle day past the month end uses the last day of the month.
        (date(2027, 2, 27), 31, date(2027, 1, 31), date(2027, 2, 28)),
        (date(2027, 2, 28), 31, date(2027, 2, 28), date(2027, 3, 31)),
    ],
)
def test_billing_period(day: date, cycle_day: int | None, start: date, end: date) -> None:
    assert budget.billing_period(day, cycle_day) == (start, end)


def test_billing_period_refuses_a_bad_cycle_day() -> None:
    with pytest.raises(ValueError):
        budget.billing_period(date(2026, 11, 16), 0)
    with pytest.raises(ValueError):
        budget.billing_period(date(2026, 11, 16), 32)


def test_bad_billing_cycle_day_stops_the_provider() -> None:
    with pytest.raises(ProviderSettingsInvalid):
        compute_limits(credits_mode(billing_cycle_day=32))


# ---------------------------------------------------------------- review fixes: vendor balance guard (pro)


def test_vendor_balance_guard() -> None:
    margin = budget.PRO_MARGIN_CREDITS
    assert budget.vendor_balance_refusal("k", None, open_credits=0, needed=1) is None
    assert budget.vendor_balance_refusal("k", margin + 1, open_credits=0, needed=1) is None
    assert budget.vendor_balance_refusal("k", margin, open_credits=0, needed=1) is not None
    # Credits of requests that the balance does not show yet count as used.
    assert budget.vendor_balance_refusal("k", margin + 5, open_credits=5, needed=1) is not None


# ---------------------------------------------------------------- review fixes: split of a balance drop


@pytest.mark.parametrize(
    ("drop", "reserved", "own_seen", "absorbable", "expected"),
    [
        (1, 1, 0, 0, (1, 0)),  # The request used its reservation.
        (3, 1, 0, 0, (3, 0)),  # The request used 3 credits.
        (0, 1, 0, 0, (0, 0)),  # The vendor did not charge the request.
        (2, 1, 0, 1, (1, 1)),  # An open or failed request used 1 credit of the drop.
        (4, 1, 0, 3, (1, 3)),  # Three failed requests used 3 credits of the drop.
        (3, 1, 0, 1, (2, 1)),  # Only 1 credit of the excess is open elsewhere.
        (1, 1, 1, 0, (2, 0)),  # An earlier settlement took 1 credit for this request. It was not this one.
    ],
)
def test_split_balance_drop(
    drop: int, reserved: int, own_seen: int, absorbable: int, expected: tuple[int, int]
) -> None:
    assert budget.split_balance_drop(drop, reserved, own_seen=own_seen, absorbable=absorbable) == expected
