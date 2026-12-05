"""Provider budget and request counter (work package L2).

Sources: subsystem-listings.md sections 5.5 and 8.1, PLAN.md section 6.2, check E-11.

Rules:
1. Before each request, reserve() reads the counters, compares them with the limits and reserves the credits.
   It does these steps in one transaction with a row lock on the jobs.provider row.
   Parallel reservations thus never pass a limit.
2. A refused reservation raises BudgetExceeded. The request does not leave.
   The run ends with outcome "budget".
3. After each response, settle() corrects the credit count from the vendor balance (x-credits-remaining).
4. All limits count credits, not requests. The request limits of jobs.provider apply too.
5. The code holds the hard limits. A setting can lower a limit.
   No setting can raise a limit above these values:
   - Month spend ceiling: CODE_CEILING_USD (50 USD) for each provider.
   - Price floors: credit_price_usd 0.005 USD or more, overage_price_usd 0.004 USD or more.
   - plan_included: 20,000 or less.
   A setting below a floor stops the provider (ProviderSettingsInvalid). A wrong price cannot raise the cap.
   A provider with the key prefix PAID_PREFIX uses paid credits. Billing mode free stops it, because
   that mode has no monthly credit cap.
6. The day is a calendar day in America/Denver time. The month window of the monthly limits is the billing
   period: it starts on jobs.provider.billing_cycle_day. With no cycle day, it is the calendar month.
7. PRO mode also has a vendor balance guard: the last stored vendor balance of the period, minus the
   credits of open requests, must keep PRO_MARGIN_CREDITS after the request. The guard uses a balance only
   for VENDOR_BALANCE_MAX_AGE, so a plan renewal cannot block the provider for longer than that.
   The guard assumes that x-credits-remaining shows the included plan credits that remain (owner check).
8. Each reservation has a row in jobs.provider_reservation until settle() or release() removes it.
   abandon() marks the row of a request that ended with an error after it possibly left.
   settle() uses these rows to split a vendor balance drop (split_balance_drop()):
   the credits of failed requests and overlapping requests do not count 2 times.
   settle() stores a higher balance than the stored balance only for a plan renewal or a purchase:
   the rise is more than PRO_MARGIN_CREDITS, or the stored balance is older than the reservation of
   this request. In the second case no other response arrived while this request was open, so the rise
   is real. Each other rise comes from an older response of an overlapping request.

Use a separate connection for each call, not the connection of the run transaction.
A rollback of the run data must not remove a reservation, a ledger row or an alert.

Work package L3 (scout.egress HTTP client) and L8 (error stops) use this module.
L8 compares the vendor balance change of a run with the counter and stops the provider at a difference:
BudgetedClient adds the correction of each response of a run (the real use minus the reservation).
A sum of more than scout.ingest.errors.BALANCE_DIFF_LIMIT (2) credits stops the provider after that response.
"""

from __future__ import annotations

import calendar
import logging
import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Protocol
from urllib.parse import urlsplit

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from scout.egress.allowlist import EgressDenied
from scout.ingest.errors import BALANCE_DIFF_LIMIT, ProviderStopped, stop_provider
from scout.ingest.provider_state import SendRefused

log = logging.getLogger(__name__)

# Hard limits in code (subsystem-listings.md section 5.5). Do not move these values to a setting.
CODE_CEILING_USD = Decimal("50")
MIN_CREDIT_PRICE_USD = Decimal("0.005")
MIN_OVERAGE_PRICE_USD = Decimal("0.004")
MAX_PLAN_INCLUDED = 20_000
# In pro mode the credit cap stays this many credits below the plan, so no overage occurs.
PRO_MARGIN_CREDITS = 1_000
MAX_CREDITS_PER_REQUEST = 100
MAX_MANUAL_REFRESHES_PER_DAY = 2
# Usage alerts at these percentages of alert_target_credits (subsystem-listings.md section 8.4).
ALERT_LEVELS = (50, 80, 95)
BUDGET_TIMEZONE = "America/Denver"
CREDITS_HEADER = "x-credits-remaining"
#: A provider key with this prefix uses paid RealtyAPI credits. Billing mode free is refused for it.
PAID_PREFIX = "realtyapi-"
#: The PRO vendor balance guard uses a stored balance for this time only (rule 7).
VENDOR_BALANCE_MAX_AGE = timedelta(hours=24)
#: An open reservation with no settlement after this time counts as a failed request.
OPEN_RESERVATION_MAX_AGE = timedelta(minutes=15)
#: settle() deletes reservation rows older than this time.
RESERVATION_KEEP = timedelta(days=1)

BILLING_MODES = frozenset({"free", "credits", "pro"})
BUDGET_PHASES = frozenset({"first_load", "steady"})
MONTHLY_LIMITS = frozenset({"monthly_cap", "code_ceiling", "monthly_requests"})
METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"})


class BudgetExceeded(SendRefused):
    """A budget limit refuses the request. The request did not leave. The run outcome is "budget".

    limit is one of: monthly_cap, code_ceiling, daily_credits, daily_requests, monthly_requests,
    manual_refresh.
    """

    outcome = "budget"

    def __init__(self, provider_key: str | None, limit: str, reason: str) -> None:
        super().__init__(provider_key, reason)
        self.limit = limit


class ProviderSettingsInvalid(SendRefused):
    """The budget settings of the provider are not valid. The provider does not start."""

    outcome = "blocked"


class RunCreditLimitExceeded(RuntimeError):
    """The run used its credit limit (search_run_credit_limit). The run ends with outcome "error"."""


@dataclass(frozen=True)
class BudgetSettings:
    """The budget columns of one jobs.provider row."""

    key: str
    billing_mode: str = "free"
    credit_price_usd: Decimal | None = None
    credits_per_request: int = 1
    plan_fee_usd: Decimal | None = None
    plan_included: int | None = None
    overage_price_usd: Decimal | None = None
    monthly_cap_usd: Decimal | None = None
    cost_per_request_usd: Decimal = Decimal("0")
    daily_request_budget: int | None = None
    monthly_request_limit: int | None = None
    daily_credit_limit: int | None = None
    first_load_daily_credit_limit: int | None = None
    budget_phase: str = "steady"
    alert_target_credits: int | None = None
    billing_cycle_day: int | None = None


@dataclass(frozen=True)
class Limits:
    """The limits that apply to one provider after the code ceiling and the price floors."""

    monthly_credit_cap: int | None
    monthly_cap_usd: Decimal | None
    cap_source: str
    daily_credit_limit: int | None
    daily_request_limit: int | None
    monthly_request_limit: int | None
    credits_per_request: int
    credit_price_usd: Decimal
    alert_target_credits: int | None


@dataclass(frozen=True)
class Reservation:
    """Credits that reserve() booked for one request."""

    provider_key: str
    day: date
    credits: int
    run_id: int | None
    id: int | None = None  # Row of jobs.provider_reservation.


@dataclass(frozen=True)
class Settlement:
    """Result of settle()."""

    credits_used: int
    correction: int
    vendor_balance: int | None


@dataclass(frozen=True)
class UsageSnapshot:
    """Counters and limits of one provider for the Jobs page (work package L12)."""

    provider_key: str
    day: date
    month: date  # First day of the calendar month.
    period_start: date  # First day of the billing period. The *_month counters count from this day.
    period_end: date  # First day of the next billing period.
    requests_today: int
    credits_today: int
    refused_today: int
    requests_month: int
    credits_month: int
    spend_month_usd: Decimal
    monthly_credit_cap: int | None
    daily_credit_limit: int | None
    cap_source: str | None
    vendor_balance: int | None
    vendor_balance_at: datetime | None
    settings_error: str | None


# ---------------------------------------------------------------- pure rules


def _invalid(key: str, text: str) -> ProviderSettingsInvalid:
    return ProviderSettingsInvalid(key, f"The budget settings of the provider {key} are not valid: {text}")


def needs_billing(provider_key: str) -> bool:
    """Return True for a provider that uses paid credits and thus needs billing mode credits or pro."""
    return provider_key.startswith(PAID_PREFIX)


def billing_period(day: date, cycle_day: int | None) -> tuple[date, date]:
    """Return the first day of the billing period of the day and the first day of the next period.

    cycle_day None means the calendar month. A cycle day past the month end means the last day of the month.
    """
    if cycle_day is not None and not 1 <= cycle_day <= 31:
        raise ValueError("The billing cycle day must be 1 to 31.")
    first = cycle_day or 1

    def start_in(year: int, month: int) -> date:
        return date(year, month, min(first, calendar.monthrange(year, month)[1]))

    def shift(year: int, month: int, by: int) -> tuple[int, int]:
        index = year * 12 + month - 1 + by
        return index // 12, index % 12 + 1

    start = start_in(day.year, day.month)
    if day < start:
        start = start_in(*shift(day.year, day.month, -1))
    return start, start_in(*shift(start.year, start.month, 1))


def vendor_balance_refusal(key: str, balance: int | None, *, open_credits: int, needed: int) -> str | None:
    """Return the refusal reason of the PRO vendor balance guard (rule 7), or None.

    balance is the last stored vendor balance of the period. open_credits are the credits of requests that
    the balance does not show yet.
    """
    if balance is None or balance - open_credits - needed >= PRO_MARGIN_CREDITS:
        return None
    return (
        f"The vendor balance of the provider {key} is {balance} credits, and {open_credits} credits of other "
        f"requests are not in it yet. The plan must keep {PRO_MARGIN_CREDITS} credits, so no overage occurs. "
        "The request did not leave."
    )


def split_balance_drop(drop: int, reserved: int, *, own_seen: int, absorbable: int) -> tuple[int, int]:
    """Split a vendor balance drop. Return (credits of this request, credits of other requests).

    drop is the change from the stored balance to the balance of this response. own_seen are the credits that
    an earlier settlement took for this request. That was wrong, because this response shows a new drop.
    absorbable are the credits of open and failed requests that no balance showed yet.
    A drop above the reservation goes first to those requests, and only the rest to this request.
    """
    total = drop + own_seen
    if total <= reserved:
        return total, 0
    absorbed = min(total - reserved, absorbable)
    return total - absorbed, absorbed


def compute_limits(s: BudgetSettings) -> Limits:
    """Return the limits of the provider.

    Raise ProviderSettingsInvalid for a setting that the code refuses.
    """
    if s.billing_mode not in BILLING_MODES:
        raise _invalid(s.key, f"the billing mode {s.billing_mode!r} is not known.")
    if needs_billing(s.key) and s.billing_mode == "free":
        raise _invalid(
            s.key,
            "the provider uses paid credits, but its billing mode is free. "
            "Billing mode free has no monthly credit cap. "
            "Set billing mode credits or pro with the measured prices first (owner action O1).",
        )
    if s.billing_cycle_day is not None and not 1 <= s.billing_cycle_day <= 31:
        raise _invalid(s.key, "billing_cycle_day must be 1 to 31.")
    if s.budget_phase not in BUDGET_PHASES:
        raise _invalid(s.key, f"the budget phase {s.budget_phase!r} is not known.")
    if not 1 <= s.credits_per_request <= MAX_CREDITS_PER_REQUEST:
        raise _invalid(s.key, f"credits_per_request must be 1 to {MAX_CREDITS_PER_REQUEST}.")
    if s.monthly_cap_usd is not None and s.monthly_cap_usd < 0:
        raise _invalid(s.key, "monthly_cap_usd must not be negative.")

    if s.monthly_cap_usd is None or s.monthly_cap_usd > CODE_CEILING_USD:
        cap_usd, cap_source = CODE_CEILING_USD, "code_ceiling"
    else:
        cap_usd, cap_source = s.monthly_cap_usd, "setting"

    credit_cap: int | None
    price = Decimal("0")
    if s.billing_mode == "free":
        if s.cost_per_request_usd and s.cost_per_request_usd > 0:
            raise _invalid(s.key, "a provider with a request cost must use billing mode credits or pro.")
        credit_cap, money_cap = None, None
    elif s.billing_mode == "credits":
        if s.credit_price_usd is None:
            raise _invalid(s.key, "billing mode credits needs credit_price_usd.")
        if s.credit_price_usd < MIN_CREDIT_PRICE_USD:
            raise _invalid(
                s.key,
                f"credit_price_usd {s.credit_price_usd} is below the floor of {MIN_CREDIT_PRICE_USD} USD.",
            )
        price = s.credit_price_usd
        credit_cap, money_cap = int(cap_usd // price), cap_usd
    else:
        if s.plan_fee_usd is None or s.plan_included is None or s.overage_price_usd is None:
            raise _invalid(s.key, "billing mode pro needs plan_fee_usd, plan_included and overage_price_usd.")
        if s.plan_fee_usd < 0:
            raise _invalid(s.key, "plan_fee_usd must not be negative.")
        if s.overage_price_usd < MIN_OVERAGE_PRICE_USD:
            raise _invalid(
                s.key,
                f"overage_price_usd {s.overage_price_usd} is below the floor of {MIN_OVERAGE_PRICE_USD} USD.",
            )
        if not 0 < s.plan_included <= MAX_PLAN_INCLUDED:
            raise _invalid(s.key, f"plan_included must be 1 to {MAX_PLAN_INCLUDED}.")
        if s.plan_fee_usd > cap_usd:
            # The plan fee alone passes the cap. Each request is refused.
            credit_cap = 0
        else:
            by_money = s.plan_included + int((cap_usd - s.plan_fee_usd) // s.overage_price_usd)
            credit_cap = max(0, min(s.plan_included - PRO_MARGIN_CREDITS, by_money))
        money_cap = cap_usd

    daily = s.daily_credit_limit
    if s.budget_phase == "first_load" and s.first_load_daily_credit_limit is not None:
        daily = s.first_load_daily_credit_limit
    return Limits(
        monthly_credit_cap=credit_cap,
        monthly_cap_usd=money_cap,
        cap_source=cap_source,
        daily_credit_limit=daily,
        daily_request_limit=s.daily_request_budget,
        monthly_request_limit=s.monthly_request_limit,
        credits_per_request=s.credits_per_request,
        credit_price_usd=price,
        alert_target_credits=s.alert_target_credits,
    )


def month_spend_usd(s: BudgetSettings, credits_month: int) -> Decimal:
    """Return the month spend in USD (subsystem-listings.md section 5.5, month spend formula)."""
    if s.billing_mode == "credits":
        return credits_month * (s.credit_price_usd or Decimal("0"))
    if s.billing_mode == "pro":
        over = max(0, credits_month - (s.plan_included or 0))
        return (s.plan_fee_usd or Decimal("0")) + over * (s.overage_price_usd or Decimal("0"))
    return Decimal("0")


def search_run_credit_limit(parts: int) -> int:
    """Return the credit limit of one search run: the number of parts x 1.5, plus 2, rounded up."""
    if parts < 1:
        raise ValueError("A search run needs one part or more.")
    return math.ceil(parts * 3 / 2) + 2


def parse_credits_remaining(headers: Mapping[str, str]) -> int | None:
    """Return the vendor credit balance from the response headers, or None for a missing or bad value."""
    for name, value in headers.items():
        if name.lower() == CREDITS_HEADER:
            text = str(value).strip()
            return int(text) if text.isdigit() else None
    return None


@dataclass(frozen=True)
class _Usage:
    requests_day: int
    credits_day: int
    requests_month: int
    credits_month: int


def _refusal(key: str, limits: Limits, usage: _Usage, needed: int) -> tuple[str, str] | None:
    """Return (limit, reason) when a limit refuses the reservation, else None."""
    cap = limits.monthly_credit_cap
    if cap is not None and usage.credits_month + needed > cap:
        name = "code_ceiling" if limits.cap_source == "code_ceiling" else "monthly_cap"
        money = f" ({limits.monthly_cap_usd} USD)" if limits.monthly_cap_usd is not None else ""
        return name, (
            f"The provider {key} reached its monthly credit cap of {cap} credits{money}. "
            f"Used this month: {usage.credits_month}. The request did not leave."
        )
    if limits.daily_credit_limit is not None and usage.credits_day + needed > limits.daily_credit_limit:
        return "daily_credits", (
            f"The provider {key} reached its daily limit of {limits.daily_credit_limit} credits. "
            "The request did not leave. The queue continues the next day."
        )
    if limits.daily_request_limit is not None and usage.requests_day + 1 > limits.daily_request_limit:
        return "daily_requests", (
            f"The provider {key} reached its daily limit of {limits.daily_request_limit} requests. "
            "The request did not leave."
        )
    if limits.monthly_request_limit is not None and usage.requests_month + 1 > limits.monthly_request_limit:
        return "monthly_requests", (
            f"The provider {key} reached its monthly limit of {limits.monthly_request_limit} requests. "
            "The request did not leave."
        )
    return None


# ---------------------------------------------------------------- database steps

_SETTINGS_SQL = """
SELECT key, billing_mode, credit_price_usd, credits_per_request, plan_fee_usd, plan_included,
       overage_price_usd, monthly_cap_usd, cost_per_request_usd, daily_request_budget, monthly_request_limit,
       daily_credit_limit, first_load_daily_credit_limit, budget_phase, alert_target_credits,
       billing_cycle_day,
       (coalesce(%(at)s::timestamptz, now()) AT TIME ZONE %(tz)s)::date AS today
  FROM jobs.provider
 WHERE key = %(key)s
"""


async def _read_settings(
    conn: AsyncConnection, key: str, at: datetime | None, *, lock: bool
) -> tuple[BudgetSettings, date] | None:
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        _SETTINGS_SQL + (" FOR NO KEY UPDATE" if lock else ""), {"at": at, "tz": BUDGET_TIMEZONE, "key": key}
    )
    row = await cur.fetchone()
    if row is None:
        return None
    today = row.pop("today")
    return BudgetSettings(**row), today


def _period(settings: BudgetSettings, day: date) -> tuple[date, date]:
    """Return the billing period of the day.

    A bad cycle day gives the calendar month here. compute_limits() refuses the setting.
    """
    cycle_day = settings.billing_cycle_day
    if cycle_day is not None and not 1 <= cycle_day <= 31:
        cycle_day = None
    return billing_period(day, cycle_day)


async def _read_usage(conn: AsyncConnection, key: str, day: date, period: tuple[date, date]) -> _Usage:
    """Return the counters of the day and of the billing period."""
    cur = await conn.execute(
        """
        SELECT coalesce(sum(requests) FILTER (WHERE day = %(day)s), 0),
               coalesce(sum(credits) FILTER (WHERE day = %(day)s), 0),
               coalesce(sum(requests), 0),
               coalesce(sum(credits), 0)
          FROM jobs.provider_usage
         WHERE provider_key = %(key)s AND day >= %(start)s AND day < %(end)s
        """,
        {"key": key, "day": day, "start": period[0], "end": period[1]},
    )
    row = await cur.fetchone()
    assert row is not None
    return _Usage(*(int(v) for v in row))


async def _read_vendor_room(
    conn: AsyncConnection, key: str, period: tuple[date, date]
) -> tuple[int | None, int]:
    """Return the last fresh vendor balance of the period and the credits of the open reservations."""
    cur = await conn.execute(
        """
        SELECT (SELECT vendor_balance FROM jobs.provider_usage
                 WHERE provider_key = %(key)s AND vendor_balance_at IS NOT NULL
                   AND day >= %(start)s AND day < %(end)s AND vendor_balance_at > now() - %(age)s
                 ORDER BY vendor_balance_at DESC LIMIT 1),
               (SELECT coalesce(sum(credits - seen_credits), 0) FROM jobs.provider_reservation
                 WHERE provider_key = %(key)s)
        """,
        {"key": key, "start": period[0], "end": period[1], "age": VENDOR_BALANCE_MAX_AGE},
    )
    row = await cur.fetchone()
    assert row is not None
    return row[0], int(row[1])


async def _notify_once(
    conn: AsyncConnection, kind: str, severity: str, title: str, body: str, refs: dict[str, Any]
) -> None:
    """Write one in-app notification for the admins. Write nothing when the same notification exists."""
    await conn.execute(
        """
        INSERT INTO ops.notification (user_id, kind, severity, title, body, link, refs)
        SELECT NULL, %(kind)s, %(severity)s, %(title)s, %(body)s, '/jobs', %(refs)s
         WHERE NOT EXISTS (SELECT 1 FROM ops.notification WHERE kind = %(kind)s AND refs @> %(refs)s)
        """,
        {"kind": kind, "severity": severity, "title": title[:200], "body": body[:4000], "refs": Jsonb(refs)},
    )


async def _record_refusal(
    conn: AsyncConnection,
    key: str,
    day: date,
    *,
    run_id: int | None,
    host: str | None,
    method: str,
    container: str,
) -> None:
    """Count the refusal and write one ledger row with outcome "budget" when the host is known."""
    await conn.execute(
        """
        INSERT INTO jobs.provider_usage (provider_key, day, refused) VALUES (%s, %s, 1)
        ON CONFLICT (provider_key, day)
        DO UPDATE SET refused = jobs.provider_usage.refused + 1, updated_at = now()
        """,
        (key, day),
    )
    if host:
        await conn.execute(
            """
            INSERT INTO jobs.request_log (container, provider_key, run_id, host, method, outcome)
            VALUES (%s, %s, %s, %s, %s, 'budget')
            """,
            (container, key, run_id, host.strip().lower().rstrip("."), method),
        )


async def _usage_alerts(
    conn: AsyncConnection, key: str, limits: Limits, period_start: date, credits_month: int
) -> None:
    """Write the usage alerts at 50, 80 and 95 percent of the monthly target. Each level once a period."""
    target = limits.alert_target_credits
    if not target:
        return
    month = period_start.isoformat()
    for level in ALERT_LEVELS:
        if credits_month * 100 >= target * level:
            await _notify_once(
                conn,
                "provider.usage",
                "warning",
                f"Provider {key} used {level} percent of its monthly target",
                f"The provider {key} used {credits_month} credits this month. "
                f"The monthly target is {target} credits.",
                {"provider": key, "month": month, "level": level},
            )


def _credit_price(s: BudgetSettings) -> Decimal:
    """Return the price of one credit for the day cost, or 0 when the day cost does not apply."""
    if s.billing_mode == "credits" and s.credit_price_usd is not None:
        return s.credit_price_usd
    return Decimal("0")


async def reserve(
    conn: AsyncConnection,
    provider_key: str,
    *,
    credits: int | None = None,
    run_id: int | None = None,
    host: str | None = None,
    method: str = "GET",
    container: str = "worker",
    at: datetime | None = None,
) -> Reservation:
    """Reserve the credits of one request. Raise BudgetExceeded or ProviderSettingsInvalid on a refusal.

    The function commits its own transaction. A refusal writes the refusal count, one ledger row
    (when host is given) and one alert, and then raises.
    """
    method = method.upper()
    if method not in METHODS:
        raise ValueError(f"The HTTP method {method!r} is not permitted.")
    if credits is not None and credits < 1:
        raise ValueError("A reservation needs one credit or more.")
    error: SendRefused | None = None
    reservation_id: int | None = None
    async with conn.transaction():
        found = await _read_settings(conn, provider_key, at, lock=True)
        if found is None:
            raise ProviderSettingsInvalid(
                provider_key, f"The provider {provider_key} does not exist in jobs.provider."
            )
        settings, day = found
        try:
            limits = compute_limits(settings)
        except ProviderSettingsInvalid as exc:
            await _record_refusal(
                conn, provider_key, day, run_id=run_id, host=host, method=method, container=container
            )
            await _notify_once(
                conn,
                "provider.budget_settings",
                "alert",
                f"Provider {provider_key} cannot start",
                exc.reason + " Correct the setting on the Jobs page.",
                {"provider": provider_key, "month": day.replace(day=1).isoformat()},
            )
            error = exc
        else:
            needed = credits if credits is not None else limits.credits_per_request
            billing = _period(settings, day)
            usage = await _read_usage(conn, provider_key, day, billing)
            refusal = _refusal(provider_key, limits, usage, needed)
            if refusal is None and settings.billing_mode == "pro":
                balance, open_credits = await _read_vendor_room(conn, provider_key, billing)
                text = vendor_balance_refusal(provider_key, balance, open_credits=open_credits, needed=needed)
                if text is not None:
                    refusal = "code_ceiling", text
            if refusal is not None:
                name, reason = refusal
                await _record_refusal(
                    conn, provider_key, day, run_id=run_id, host=host, method=method, container=container
                )
                period = billing[0] if name in MONTHLY_LIMITS else day
                await _notify_once(
                    conn,
                    "provider.budget",
                    "alert" if name in MONTHLY_LIMITS else "info",
                    f"Provider {provider_key} reached a budget limit",
                    reason,
                    {"provider": provider_key, "limit": name, "period": period.isoformat()},
                )
                error = BudgetExceeded(provider_key, name, reason)
            else:
                await conn.execute(
                    """
                    INSERT INTO jobs.provider_usage (provider_key, day, requests, credits, cost_usd)
                    VALUES (%(key)s, %(day)s, 1, %(n)s, round(%(n)s * %(price)s, 4))
                    ON CONFLICT (provider_key, day) DO UPDATE
                       SET requests   = jobs.provider_usage.requests + 1,
                           credits    = jobs.provider_usage.credits + %(n)s,
                           cost_usd   = round((jobs.provider_usage.credits + %(n)s) * %(price)s, 4),
                           updated_at = now()
                    """,
                    {"key": provider_key, "day": day, "n": needed, "price": _credit_price(settings)},
                )
                cur = await conn.execute(
                    "INSERT INTO jobs.provider_reservation (provider_key, credits) VALUES (%s, %s)"
                    " RETURNING id",
                    (provider_key, needed),
                )
                row = await cur.fetchone()
                assert row is not None
                reservation_id = int(row[0])
                await _usage_alerts(conn, provider_key, limits, billing[0], usage.credits_month + needed)
    if error is not None:
        log.warning("Budget refusal: %s", error.reason)
        raise error
    return Reservation(provider_key=provider_key, day=day, credits=needed, run_id=run_id, id=reservation_id)


async def _change_day(conn: AsyncConnection, r: Reservation, delta_credits: int, delta_requests: int) -> None:
    await conn.execute(
        """
        UPDATE jobs.provider_usage u
           SET credits            = u.credits + %(dc)s,
               requests           = u.requests + %(dr)s,
               credit_corrections = u.credit_corrections + CASE WHEN %(dr)s = 0 THEN %(dc)s ELSE 0 END,
               cost_usd           = CASE WHEN p.billing_mode = 'credits'
                                         THEN round((u.credits + %(dc)s) * p.credit_price_usd, 4) ELSE 0 END,
               updated_at         = now()
          FROM jobs.provider p
         WHERE p.key = u.provider_key AND u.provider_key = %(key)s AND u.day = %(day)s
        """,
        {"dc": delta_credits, "dr": delta_requests, "key": r.provider_key, "day": r.day},
    )


async def settle(
    conn: AsyncConnection,
    reservation: Reservation,
    *,
    credits_remaining: int | None = None,
    credits_used: int | None = None,
) -> Settlement:
    """Correct the counter after the response. Return the credits that the request used.

    credits_used, when given, is the real use. Else the function calculates the use from the last stored
    vendor balance and credits_remaining (rule 8):
    - No earlier balance: the reservation stays as the use. The balance is stored.
    - A lower or equal balance: split_balance_drop() splits the drop between this request and the open and
      failed requests. The balance is stored.
    - A rise of more than PRO_MARGIN_CREDITS (a plan renewal or a purchase): the reservation stays as the use.
      The balance is stored.
    - A smaller rise, and the stored balance is older than the reservation of this request: no other
      response arrived while this request was open. The rise is a small purchase or a small renewal.
      The reservation stays as the use. The balance is stored.
    - A smaller rise, and the stored balance is newer than the reservation (or the reservation row is
      missing): an overlapping request stored a newer balance first. The reservation stays as the use.
      The balance is not stored.
    """
    if credits_used is not None and credits_used < 0:
        raise ValueError("credits_used must not be negative.")
    key = reservation.provider_key
    async with conn.transaction():
        found = await _read_settings(conn, key, None, lock=True)
        if found is None:
            raise ProviderSettingsInvalid(key, f"The provider {key} does not exist in jobs.provider.")
        settings, _ = found
        own_seen = 0
        own_reserved_at: datetime | None = None
        if reservation.id is not None:
            cur = await conn.execute(
                "DELETE FROM jobs.provider_reservation WHERE id = %s AND provider_key = %s"
                " RETURNING seen_credits, reserved_at",
                (reservation.id, key),
            )
            row = await cur.fetchone()
            if row is not None:
                own_seen = int(row[0])
                own_reserved_at = row[1]
        actual = reservation.credits
        store_balance = False
        if credits_used is not None:
            actual = credits_used
        elif credits_remaining is not None:
            cur = await conn.execute(
                """
                SELECT vendor_balance, vendor_balance_at FROM jobs.provider_usage
                 WHERE provider_key = %s AND vendor_balance_at IS NOT NULL
                 ORDER BY vendor_balance_at DESC LIMIT 1
                """,
                (key,),
            )
            row = await cur.fetchone()
            last = None if row is None else int(row[0])
            # Both times are clock_timestamp() values that were written with the provider row lock held.
            # A stored balance that is older than the reservation thus comes from an earlier response.
            sequential = row is not None and own_reserved_at is not None and row[1] < own_reserved_at
            if last is None:
                store_balance = True
            elif credits_remaining <= last:
                store_balance = True
                actual = await _split_drop(conn, key, last - credits_remaining, reservation.credits, own_seen)
            elif credits_remaining - last > PRO_MARGIN_CREDITS or sequential:
                store_balance = True
                # A new plan cycle or a purchase. The failed requests belong to the old balance.
                await conn.execute(
                    """
                    DELETE FROM jobs.provider_reservation
                     WHERE provider_key = %s AND (failed_at IS NOT NULL OR reserved_at < now() - %s)
                    """,
                    (key, OPEN_RESERVATION_MAX_AGE),
                )
            else:
                log.info(
                    "The provider %s response shows the balance %s. The stored balance %s is newer. "
                    "The counter keeps the reservation.",
                    key,
                    credits_remaining,
                    last,
                )
        await conn.execute(
            "DELETE FROM jobs.provider_reservation WHERE provider_key = %s AND reserved_at < now() - %s",
            (key, RESERVATION_KEEP),
        )
        delta = actual - reservation.credits
        if delta:
            await _change_day(conn, reservation, delta, 0)
        if store_balance:
            await conn.execute(
                """
                UPDATE jobs.provider_usage SET vendor_balance = %s, vendor_balance_at = clock_timestamp()
                 WHERE provider_key = %s AND day = %s
                """,
                (credits_remaining, reservation.provider_key, reservation.day),
            )
        price = _credit_price(settings)
        if reservation.run_id is not None and actual and price:
            await conn.execute(
                "UPDATE jobs.run SET cost_usd = cost_usd + %s WHERE id = %s",
                (actual * price, reservation.run_id),
            )
    if delta:
        log.info(
            "The provider %s request used %s credits. The counter reserved %s. The counter is corrected.",
            reservation.provider_key,
            actual,
            reservation.credits,
        )
    return Settlement(credits_used=actual, correction=delta, vendor_balance=credits_remaining)


async def _split_drop(conn: AsyncConnection, key: str, drop: int, reserved: int, own_seen: int) -> int:
    """Split a balance drop with the open reservations (rule 8). Return the credits of this request.

    The caller holds the provider row lock and already deleted the row of this request.
    Failed requests, and open requests older than OPEN_RESERVATION_MAX_AGE, take their part first.
    Their charges are now in the balance, so the function deletes their rows.
    Open requests then take their part as seen_credits.
    """
    cur = await conn.execute(
        """
        SELECT id, credits - seen_credits, (failed_at IS NOT NULL OR reserved_at < now() - %s) AS done
          FROM jobs.provider_reservation
         WHERE provider_key = %s
         ORDER BY done DESC, reserved_at, id
        """,
        (OPEN_RESERVATION_MAX_AGE, key),
    )
    rows = [(int(r[0]), int(r[1]), bool(r[2])) for r in await cur.fetchall()]
    actual, absorbed = split_balance_drop(
        drop, reserved, own_seen=own_seen, absorbable=sum(free for _, free, _ in rows)
    )
    for row_id, free, done in rows:
        if absorbed <= 0:
            break
        take = min(free, absorbed)
        absorbed -= take
        if not done and take:
            await conn.execute(
                "UPDATE jobs.provider_reservation SET seen_credits = seen_credits + %s WHERE id = %s",
                (take, row_id),
            )
    done_ids = [row_id for row_id, _, done in rows if done]
    if done_ids:
        await conn.execute("DELETE FROM jobs.provider_reservation WHERE id = ANY(%s)", (done_ids,))
    return actual


async def release(conn: AsyncConnection, reservation: Reservation) -> None:
    """Return the credits of a request that did not leave the process."""
    async with conn.transaction():
        await conn.execute(
            "SELECT 1 FROM jobs.provider WHERE key = %s FOR NO KEY UPDATE", (reservation.provider_key,)
        )
        if reservation.id is not None:
            await conn.execute("DELETE FROM jobs.provider_reservation WHERE id = %s", (reservation.id,))
        await _change_day(conn, reservation, -reservation.credits, -1)


async def abandon(conn: AsyncConnection, reservation: Reservation) -> None:
    """Mark the reservation of a request that ended with an error after it possibly left.

    The counter keeps the credits (safe side). The next settlement with a vendor balance takes the charge of
    this request, if any, from the balance drop. The charge thus does not count 2 times.
    """
    if reservation.id is None:
        return
    async with conn.transaction():
        await conn.execute(
            "UPDATE jobs.provider_reservation SET failed_at = clock_timestamp()"
            " WHERE id = %s AND failed_at IS NULL",
            (reservation.id,),
        )


async def claim_manual_refresh(
    conn: AsyncConnection, provider_key: str, *, at: datetime | None = None
) -> None:
    """Count one manual refresh. Raise BudgetExceeded at the daily maximum (MAX_MANUAL_REFRESHES_PER_DAY).

    The requests of the refresh count against the same limits as each other request.
    """
    error: BudgetExceeded | None = None
    async with conn.transaction():
        found = await _read_settings(conn, provider_key, at, lock=True)
        if found is None:
            raise ProviderSettingsInvalid(
                provider_key, f"The provider {provider_key} does not exist in jobs.provider."
            )
        _, day = found
        cur = await conn.execute(
            "SELECT manual_refreshes FROM jobs.provider_usage WHERE provider_key = %s AND day = %s",
            (provider_key, day),
        )
        row = await cur.fetchone()
        if row is not None and row[0] >= MAX_MANUAL_REFRESHES_PER_DAY:
            error = BudgetExceeded(
                provider_key,
                "manual_refresh",
                f"Scout permits {MAX_MANUAL_REFRESHES_PER_DAY} manual refreshes of {provider_key} each day. "
                "Try again tomorrow.",
            )
        else:
            await conn.execute(
                """
                INSERT INTO jobs.provider_usage (provider_key, day, manual_refreshes) VALUES (%s, %s, 1)
                ON CONFLICT (provider_key, day)
                DO UPDATE SET manual_refreshes = jobs.provider_usage.manual_refreshes + 1, updated_at = now()
                """,
                (provider_key, day),
            )
    if error is not None:
        raise error


async def check_provider_start(
    conn: AsyncConnection, provider_key: str, *, at: datetime | None = None
) -> Limits:
    """Check the budget settings before a provider starts. Return the limits.

    A setting that the code refuses raises ProviderSettingsInvalid and writes one alert each month.
    """
    async with conn.transaction():
        found = await _read_settings(conn, provider_key, at, lock=False)
        if found is None:
            raise ProviderSettingsInvalid(
                provider_key, f"The provider {provider_key} does not exist in jobs.provider."
            )
        settings, day = found
        try:
            return compute_limits(settings)
        except ProviderSettingsInvalid as exc:
            await _notify_once(
                conn,
                "provider.budget_settings",
                "alert",
                f"Provider {provider_key} cannot start",
                exc.reason + " Correct the setting on the Jobs page.",
                {"provider": provider_key, "month": day.replace(day=1).isoformat()},
            )
            error = exc
    log.error("%s", error.reason)
    raise error


async def read_usage(
    conn: AsyncConnection, provider_key: str, *, at: datetime | None = None
) -> UsageSnapshot:
    """Return the counters and the limits of the provider for today and this billing period."""
    found = await _read_settings(conn, provider_key, at, lock=False)
    if found is None:
        raise ProviderSettingsInvalid(
            provider_key, f"The provider {provider_key} does not exist in jobs.provider."
        )
    settings, day = found
    billing = _period(settings, day)
    usage = await _read_usage(conn, provider_key, day, billing)
    cur = await conn.execute(
        """
        SELECT coalesce((SELECT refused FROM jobs.provider_usage
                          WHERE provider_key = %(key)s AND day = %(day)s), 0),
               b.vendor_balance, b.vendor_balance_at
          FROM (SELECT 1) AS one
          LEFT JOIN LATERAL (
                SELECT vendor_balance, vendor_balance_at FROM jobs.provider_usage
                 WHERE provider_key = %(key)s AND vendor_balance_at IS NOT NULL
                 ORDER BY vendor_balance_at DESC LIMIT 1) AS b ON true
        """,
        {"key": provider_key, "day": day},
    )
    row = await cur.fetchone()
    assert row is not None
    limits: Limits | None = None
    settings_error: str | None = None
    try:
        limits = compute_limits(settings)
    except ProviderSettingsInvalid as exc:
        settings_error = exc.reason
    return UsageSnapshot(
        provider_key=provider_key,
        day=day,
        month=day.replace(day=1),
        period_start=billing[0],
        period_end=billing[1],
        requests_today=usage.requests_day,
        credits_today=usage.credits_day,
        refused_today=int(row[0]),
        requests_month=usage.requests_month,
        credits_month=usage.credits_month,
        spend_month_usd=month_spend_usd(settings, usage.credits_month),
        monthly_credit_cap=limits.monthly_credit_cap if limits else None,
        daily_credit_limit=limits.daily_credit_limit if limits else None,
        cap_source=limits.cap_source if limits else None,
        vendor_balance=row[1],
        vendor_balance_at=row[2],
        settings_error=settings_error,
    )


# ---------------------------------------------------------------- client wrapper


class _Response(Protocol):
    status_code: int
    headers: Mapping[str, str]


class _Client(Protocol):
    async def request(
        self, method: str, url: str, *, provider_key: str, run_id: int | None, **kwargs: Any
    ) -> _Response: ...


class BudgetedClient:
    """Egress client wrapper: reserve before each request, settle after each response.

    The order in a run: GatedHttp (switches) -> BudgetedClient (budget) -> egress client of L3
    (deny list, allowlist, gap, ledger). One object serves one run. run_credits counts the credits of the run.

    Balance rule (work package L8, subsystem-listings.md section 8.1, rule 4): balance_difference holds the
    sum of the corrections of each run (by run id). A sum of more than balance_limit credits stops the
    provider after that response and raises ProviderStopped.
    """

    def __init__(
        self,
        pool: AsyncConnectionPool,
        inner: _Client,
        *,
        run_credit_limit: int | None = None,
        container: str = "worker",
        balance_limit: int = BALANCE_DIFF_LIMIT,
    ) -> None:
        self._pool = pool
        self._inner = inner
        self._run_credit_limit = run_credit_limit
        self._container = container
        self._balance_limit = balance_limit
        self.run_credits = 0
        self.balance_difference: dict[int | None, int] = {}

    async def request(
        self, method: str, url: str, *, provider_key: str, run_id: int | None, **kwargs: Any
    ) -> _Response:
        if self._run_credit_limit is not None and self.run_credits >= self._run_credit_limit:
            raise RunCreditLimitExceeded(
                f"The run used its limit of {self._run_credit_limit} credits. The request did not leave."
            )
        host = urlsplit(url).hostname
        async with self._pool.connection() as conn:
            reservation = await reserve(
                conn, provider_key, run_id=run_id, host=host, method=method, container=self._container
            )
        try:
            response = await self._inner.request(
                method, url, provider_key=provider_key, run_id=run_id, **kwargs
            )
        except (EgressDenied, SendRefused):
            # The egress client refused the request before it left. Return the credits.
            async with self._pool.connection() as conn:
                await release(conn, reservation)
            raise
        except Exception:
            # The error can occur after the request left, for example a timeout. The reservation stays
            # (safe side) and counts for the run. abandon() marks it, so the next settlement does not
            # count its charge 2 times.
            self.run_credits += reservation.credits
            try:
                async with self._pool.connection() as conn:
                    await abandon(conn, reservation)
            except Exception:  # noqa: BLE001 - the request error is the error to raise. The mark is extra.
                log.warning(
                    "The budget module could not mark the reservation %s of the provider %s as failed.",
                    reservation.id,
                    provider_key,
                )
            raise
        async with self._pool.connection() as conn:
            settlement = await settle(
                conn, reservation, credits_remaining=parse_credits_remaining(response.headers)
            )
        self.run_credits += settlement.credits_used
        if settlement.correction:
            await self._check_balance(provider_key, run_id, settlement)
        return response

    async def _check_balance(self, provider_key: str, run_id: int | None, settlement: Settlement) -> None:
        """Stop the provider when the vendor balance of the run differs from the counter (L8)."""
        difference = self.balance_difference.get(run_id, 0) + settlement.correction
        self.balance_difference[run_id] = difference
        if difference <= self._balance_limit:
            return
        async with self._pool.connection() as conn:
            reason = await stop_provider(
                conn,
                provider_key,
                "balance_mismatch",
                run_id=run_id,
                detail={
                    "difference": difference,
                    "limit": self._balance_limit,
                    "vendor_balance": settlement.vendor_balance,
                },
            )
        raise ProviderStopped(provider_key, reason, "balance_mismatch")
