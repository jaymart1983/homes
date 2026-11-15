"""API of the Jobs page usage panel (work package L12, subsystem-listings.md section 11, row L12).

Routes:
- GET  /api/jobs/usage                      Usage panel data of each provider.
- POST /api/jobs/providers/{key}/enabled    Enable switch of one provider. Admin only.

The usage panel shows for each provider: credits today, credits this month, the forecast for the month end,
the cost in USD, the vendor balance and the key presence (state and last 4 characters).
PLAN.md section 5 (L12 delta): the forecast of realtyapi-redfin includes the floodInfo credits
(scout.jobs.usage).

Rules:
- Each route needs a full session. The change route needs the admin role, the CSRF token and the app Origin.
- No route sends a request. The routes read the counters of the budget module (scout.egress.budget).
- The app has no key file. The worker writes the key state to jobs.provider (scout.jobs.key_state).
- The enable switch refuses settings that the budget module refuses (for example a RealtyAPI provider in
  billing mode free), and a RealtyAPI provider with no daily credit limit.
  Enable clears the pause and the block count, as the runbook provider-stops.md (step 6) does.
- The purchase advice applies to billing mode credits only. It is cut to the monthly credit cap.
  Each change writes one ops.audit_log row.
- The responses hold no event detail (path or query text) and no full key.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Request, status
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, StrictBool

from scout.api.output_filter import scrub
from scout.auth.deps import check_change, get_pools, require_admin, require_user
from scout.auth.sessions import SessionInfo
from scout.egress.budget import BUDGET_TIMEZONE, BudgetSettings, read_usage
from scout.ingest.provider_state import read_global_pause
from scout.jobs import usage
from scout.jobs.key_state import KEYED_PROVIDERS

router = APIRouter(
    prefix="/api/jobs", tags=["jobs"], dependencies=[Depends(require_user), Depends(check_change)]
)

Admin = Annotated[SessionInfo, Depends(require_admin)]
ProviderKey = Annotated[str, Path(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")]

#: The worker writes the key state each hour. An older state shows as "not reported".
KEY_STATE_STALE = timedelta(hours=3)
EVENTS_PER_PROVIDER = 5
EVENT_DAYS = 30

_BUDGET_COLUMNS = (
    "billing_mode, credit_price_usd, credits_per_request, plan_fee_usd, plan_included, overage_price_usd, "
    "monthly_cap_usd, cost_per_request_usd, daily_request_budget, monthly_request_limit, daily_credit_limit, "
    "first_load_daily_credit_limit, budget_phase, alert_target_credits"
)

_PROVIDERS_SQL = f"""
SELECT key, name, enabled, egress_class, paused_until, pause_reason, block_count,
       key_state, key_last4, key_checked_at, {_BUDGET_COLUMNS},
       now() AS now, (now() AT TIME ZONE %(tz)s)::date AS today
  FROM jobs.provider
"""  # noqa: S608 - constant column list. Values are bound.


class EnableChange(BaseModel):
    """Body of the enable switch."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: StrictBool


def _settings(row: dict[str, Any]) -> BudgetSettings:
    return BudgetSettings(key=row["key"], **{k: row[k] for k in _BUDGET_COLUMNS.replace(" ", "").split(",")})


def _usd(value: Decimal | None) -> float | None:
    return None if value is None else float(Decimal(value).quantize(Decimal("0.01")))


def _num(value: Decimal | None) -> float | None:
    return None if value is None else float(value)


def _iso(value: datetime | date | None) -> str | None:
    return None if value is None else value.isoformat()


async def _flood_info_used(conn: AsyncConnection, today: date) -> int:
    """Return the floodInfo credits of the month: the requests of the runs of the floodInfo source."""
    cur = await conn.execute(
        """
        SELECT coalesce(sum(r.requests_made), 0)
          FROM jobs.run r
          JOIN core.source s ON s.id = r.source_id
         WHERE s.slug = %(slug)s
           AND r.started_at >= (%(month)s::date)::timestamp AT TIME ZONE %(tz)s
        """,
        {"slug": usage.FLOOD_INFO_SOURCE, "month": today.replace(day=1), "tz": BUDGET_TIMEZONE},
    )
    row = await cur.fetchone()
    return int(row[0]) if row else 0


async def _sample_credits(conn: AsyncConnection, key: str, today: date) -> int:
    """Return the credits of the last full days of the runway sample."""
    cur = await conn.execute(
        """
        SELECT coalesce(sum(credits), 0) FROM jobs.provider_usage
         WHERE provider_key = %s AND day >= %s AND day < %s
        """,
        (key, today - timedelta(days=usage.RUNWAY_SAMPLE_DAYS), today),
    )
    row = await cur.fetchone()
    return int(row[0]) if row else 0


async def _events(conn: AsyncConnection) -> dict[str, list[dict[str, Any]]]:
    """Return the last error-rule events of each provider. The detail column stays out."""
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        """
        SELECT provider_key, at, kind, reason_code, status_code, paused_until
          FROM (SELECT e.*, row_number() OVER (PARTITION BY provider_key ORDER BY at DESC, id DESC) AS n
                  FROM jobs.provider_event e
                 WHERE provider_key IS NOT NULL AND at > now() - make_interval(days => %s)) t
         WHERE n <= %s
         ORDER BY provider_key, at DESC
        """,
        (EVENT_DAYS, EVENTS_PER_PROVIDER),
    )
    out: dict[str, list[dict[str, Any]]] = {}
    for r in await cur.fetchall():
        out.setdefault(r["provider_key"], []).append(
            {
                "at": _iso(r["at"]),
                "kind": r["kind"],
                "reason_code": r["reason_code"],
                "status_code": r["status_code"],
                "paused_until": _iso(r["paused_until"]),
            }
        )
    return out


def _key_info(row: dict[str, Any]) -> dict[str, Any] | None:
    if row["key"] not in KEYED_PROVIDERS:
        return None
    checked: datetime | None = row["key_checked_at"]
    stale = checked is None or row["now"] - checked > KEY_STATE_STALE
    return {
        "state": row["key_state"] if not stale else "not_reported",
        "present": row["key_state"] == "present" and not stale,
        "last4": row["key_last4"] if row["key_state"] == "present" and not stale else None,
        "checked_at": _iso(checked),
    }


async def _provider_entry(
    conn: AsyncConnection,
    row: dict[str, Any],
    *,
    flood_used: int,
    events: list[dict[str, Any]],
) -> dict[str, Any]:
    settings = _settings(row)
    today: date = row["today"]
    snap = await read_usage(conn, row["key"])
    include_flood = row["key"] == usage.FLOOD_INFO_PROVIDER
    forecast = usage.forecast_month(
        credits_month=snap.credits_month,
        flood_info_used=flood_used if include_flood else 0,
        day_of_month=snap.day.day,
        days_in_month=usage.days_in_month(snap.day),
        include_flood_info=include_flood,
    )
    sample = await _sample_credits(conn, row["key"], today)
    paid = settings.billing_mode != "free" or usage.needs_billing(row["key"])
    paused = row["paused_until"] is not None and row["paused_until"] > row["now"]
    return {
        "key": row["key"],
        "name": row["name"],
        "enabled": row["enabled"],
        "paused": paused,
        "paused_until": _iso(row["paused_until"]) if paused else None,
        "pause_reason": row["pause_reason"],
        "block_count": row["block_count"],
        "paid": paid,
        "enable_refusal": usage.enable_refusal(settings),
        "billing": {
            "mode": settings.billing_mode,
            "credit_price_usd": _num(settings.credit_price_usd),
            "plan_fee_usd": _usd(settings.plan_fee_usd),
            "plan_included": settings.plan_included,
            "overage_price_usd": _num(settings.overage_price_usd),
            "monthly_cap_usd": _usd(settings.monthly_cap_usd),
            "budget_phase": settings.budget_phase,
            "alert_target_credits": settings.alert_target_credits,
        },
        "usage": {
            "day": snap.day.isoformat(),
            "month": snap.month.isoformat(),
            "requests_today": snap.requests_today,
            "credits_today": snap.credits_today,
            "refused_today": snap.refused_today,
            "requests_month": snap.requests_month,
            "credits_month": snap.credits_month,
            "spend_month_usd": _usd(snap.spend_month_usd),
            "monthly_credit_cap": snap.monthly_credit_cap,
            "daily_credit_limit": snap.daily_credit_limit,
            "cap_source": snap.cap_source,
            "settings_error": snap.settings_error,
        },
        "forecast": {
            "credits": forecast.credits,
            "listing_credits": forecast.listing_credits,
            "flood_info_credits": forecast.flood_info_credits,
            "flood_info_used": forecast.flood_info_used,
            "flood_info_included": include_flood,
            "flood_info_cap": usage.FLOOD_INFO_MONTHLY_CAP if include_flood else None,
            "remaining_credits": forecast.remaining_credits,
            "spend_usd": _usd(usage.forecast_spend_usd(settings, forecast.credits)),
            "day_of_month": forecast.day_of_month,
            "days_in_month": forecast.days_in_month,
            "over_cap": snap.monthly_credit_cap is not None and forecast.credits > snap.monthly_credit_cap,
            "plan_low": usage.PLAN_CREDITS_LOW if include_flood else None,
            "plan_high": usage.PLAN_CREDITS_HIGH if include_flood else None,
        },
        "balance": {
            "credits": snap.vendor_balance,
            "at": _iso(snap.vendor_balance_at),
            "runway_days": usage.runway_days(
                vendor_balance=snap.vendor_balance,
                credits_sample=sample,
                sample_days=usage.RUNWAY_SAMPLE_DAYS,
            ),
            "purchase_need": usage.purchase_need(
                forecast_credits=forecast.credits,
                credits_month=snap.credits_month,
                vendor_balance=snap.vendor_balance,
                monthly_credit_cap=snap.monthly_credit_cap,
                billing_mode=settings.billing_mode,
            ),
        },
        "key_file": _key_info(row),
        "events": events,
    }


def _order(row: dict[str, Any]) -> tuple[int, str]:
    """Paid providers first, then by key."""
    paid = row["billing_mode"] != "free" or usage.needs_billing(row["key"])
    return (0 if paid else 1, row["key"])


async def _read_provider(conn: AsyncConnection, key: str, *, lock: bool = False) -> dict[str, Any] | None:
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        _PROVIDERS_SQL + " WHERE key = %(key)s" + (" FOR NO KEY UPDATE" if lock else ""),
        {"tz": BUDGET_TIMEZONE, "key": key},
    )
    return await cur.fetchone()


async def _entry_for(conn: AsyncConnection, row: dict[str, Any]) -> dict[str, Any]:
    flood = await _flood_info_used(conn, row["today"]) if row["key"] == usage.FLOOD_INFO_PROVIDER else 0
    events = (await _events(conn)).get(row["key"], [])
    return await _provider_entry(conn, row, flood_used=flood, events=events)


@router.get("/usage")
async def jobs_usage(request: Request) -> dict:
    """Return the usage panel data of each provider. Paid providers come first."""
    async with get_pools(request).app.connection() as conn:
        cur = conn.cursor(row_factory=dict_row)
        await cur.execute(_PROVIDERS_SQL, {"tz": BUDGET_TIMEZONE})
        rows = sorted(await cur.fetchall(), key=_order)
        global_pause = await read_global_pause(conn)
        events = await _events(conn)
        today = rows[0]["today"] if rows else None
        flood = await _flood_info_used(conn, today) if today else 0
        providers = [
            await _provider_entry(conn, r, flood_used=flood, events=events.get(r["key"], [])) for r in rows
        ]
    return scrub(
        {
            "global_pause": global_pause,
            "timezone": BUDGET_TIMEZONE,
            "day": _iso(today),
            "providers": providers,
        }
    )


@router.post("/providers/{key}/enabled")
async def set_enabled(key: ProviderKey, change: EnableChange, request: Request, admin: Admin) -> dict:
    """Turn the provider on or off. Return the new panel entry of the provider.

    On: 409 when the budget settings are refused. A provider that was off gets no pause and block count 0.
    Off: the provider sends no request after the current request.
    """
    route = "POST /api/jobs/providers/{key}/enabled"
    async with get_pools(request).app.connection() as conn:
        async with conn.transaction():
            row = await _read_provider(conn, key, lock=True)
            if row is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, f"The provider {key} does not exist.")
            if change.enabled and not row["enabled"]:
                reason = usage.enable_refusal(_settings(row))
                if reason is not None:
                    raise HTTPException(status.HTTP_409_CONFLICT, reason)
                await conn.execute(
                    """
                    UPDATE jobs.provider
                       SET enabled = true, paused_until = NULL, pause_reason = NULL, block_count = 0,
                           updated_at = now()
                     WHERE key = %s
                    """,
                    (key,),
                )
            elif not change.enabled and row["enabled"]:
                await conn.execute(
                    """
                    UPDATE jobs.provider
                       SET enabled = false, pause_reason = %s, updated_at = now()
                     WHERE key = %s
                    """,
                    (f"Turned off on the Jobs page by user {admin.user_id}.", key),
                )
            if change.enabled != row["enabled"]:
                await conn.execute(
                    """
                    INSERT INTO ops.audit_log (actor, channel, route, table_name, row_id, action, field,
                                               old_value, new_value)
                    VALUES (%s, 'ui', %s, 'jobs.provider', %s, 'update', 'enabled', %s, %s)
                    """,
                    (f"user:{admin.user_id}", route, key, Jsonb(row["enabled"]), Jsonb(change.enabled)),
                )
        row = await _read_provider(conn, key)
        assert row is not None
        entry = await _entry_for(conn, row)
    return scrub({"provider": entry})
