"""Unit tests of the listing detail refresh (2026-11-18). No test uses a database or the network.

Money guards:
- The monthly RealtyAPI guard alerts at 15,000 credits and stops the bulk refresh at 20,000.
- A setting cannot raise a guard threshold above the code ceiling of 20,000 credits.
- The bulk run keeps the search reserve and the daily reserve, and never passes the guard room.
- At the guard stop the bulk run takes on-demand rows only.
Rules:
- The on-demand trigger and the 24-hour gap.
- The photo list of a detail payload.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from scout.connectors import realtyapi_redfin_detail as d
from scout.core import listing_refresh as lr
from scout.egress.budget import UsageSnapshot
from scout.jobs import listing_refresh as jobs

NOW = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)
S = lr.RefreshSettings()


# ------------------------------------------------------------------------------------------ money guards


def test_the_guard_alerts_at_15000_and_stops_at_20000() -> None:
    assert lr.month_guard(14_999, S) == lr.MonthGuard(total=14_999, alert=False, stop=False, room=5_001)
    assert lr.month_guard(15_000, S).alert and not lr.month_guard(15_000, S).stop
    stop = lr.month_guard(20_000, S)
    assert stop.alert and stop.stop and stop.room == 0
    assert lr.month_guard(25_000, S).room == 0


def test_a_setting_cannot_raise_the_guard_above_the_code_ceiling() -> None:
    with pytest.raises(ValidationError):
        lr.RefreshSettings(month_stop_credits=lr.MONTH_STOP_MAX + 1)
    with pytest.raises(ValidationError):
        lr.RefreshSettings(month_alert_credits=30_000)
    with pytest.raises(ValidationError):
        lr.RefreshSettings(min_gap_hours=1)
    low = lr.RefreshSettings(month_stop_credits=8_000, month_alert_credits=12_000)
    # The alert never comes after the stop.
    assert lr.month_guard(8_000, low) == lr.MonthGuard(total=8_000, alert=True, stop=True, room=0)


def test_the_bulk_run_keeps_the_reserves_and_the_guard_room() -> None:
    base = {
        "run_max": 60,
        "daily_limit": 600,
        "credits_today": 400,
        "search_reserve": 50,
        "daily_reserve": 100,
        "monthly_cap": 9_000,
        "credits_month": 1_000,
        "month_reserve": 600,
        "guard_room": 10_000,
    }
    # 600 - 400 - 50 - 100 = 50 credits of daily room.
    assert jobs.bulk_size(**base) == 50
    assert jobs.bulk_size(**{**base, "credits_today": 460}) == 0
    assert jobs.bulk_size(**{**base, "credits_today": 0}) == 60
    assert jobs.bulk_size(**{**base, "credits_today": 0, "guard_room": 7}) == 7
    assert jobs.bulk_size(**{**base, "credits_today": 0, "guard_room": 0}) == 0
    # The month room keeps the search reserve of the other days: 9,000 - 8,380 - 600 = 20.
    assert jobs.bulk_size(**{**base, "credits_today": 0, "credits_month": 8_380}) == 20


def _usage(credits_today: int = 0) -> UsageSnapshot:
    return UsageSnapshot(
        provider_key="realtyapi-redfin",
        day=date(2026, 11, 18),
        month=date(2026, 11, 1),
        period_start=date(2026, 11, 1),
        period_end=date(2026, 12, 1),
        requests_today=credits_today,
        credits_today=credits_today,
        refused_today=0,
        requests_month=0,
        credits_month=0,
        spend_month_usd=Decimal(0),
        monthly_credit_cap=15_500,
        daily_credit_limit=600,
        cap_source="setting",
        vendor_balance=None,
        vendor_balance_at=None,
        settings_error=None,
    )


def test_at_the_guard_stop_the_bulk_run_takes_on_demand_rows_only() -> None:
    bulk = jobs.RefreshBulkConnector()
    size, prio = bulk.size(S, _usage(), 50, 0, lr.month_guard(20_001, S))
    assert prio == lr.PRIORITY_ON_DEMAND and size == S.now_run_max
    size, prio = bulk.size(S, _usage(), 50, 0, lr.month_guard(1_000, S))
    assert prio == lr.PRIORITY_WEEKLY and size == S.run_max
    # The on-demand run ignores the guard. The provider limits still apply.
    now = jobs.RefreshNowConnector()
    assert now.size(S, _usage(), 50, 0, lr.month_guard(20_001, S)) == (S.now_run_max, 0)
    assert now.size(S, _usage(credits_today=548), 50, 0, lr.month_guard(0, S)) == (2, 0)


# ------------------------------------------------------------------------------------------ on-demand rule


def facts(**kw: object) -> lr.ListingFacts:
    base: dict[str, object] = {
        "status": "pending",
        "refreshable": True,
        "has_detail": True,
        "detail_at": NOW - timedelta(days=1),
        "live_photos": 25,
        "changed_since_detail": False,
        "queued": False,
        "last_at": None,
    }
    return lr.ListingFacts(**{**base, **kw})  # type: ignore[arg-type]


def test_the_on_demand_triggers_and_the_24_hour_gap() -> None:
    assert lr.on_demand_reason(facts(), S, NOW) is None
    assert lr.on_demand_reason(facts(has_detail=False, detail_at=None), S, NOW) == "no_detail"
    assert lr.on_demand_reason(facts(live_photos=6), S, NOW) == "few_photos"
    assert lr.on_demand_reason(facts(changed_since_detail=True), S, NOW) == "changed"
    assert lr.on_demand_reason(facts(detail_at=NOW - timedelta(days=4)), S, NOW) == "stale"
    # An old detail of a sold listing, or a listing with no Redfin id, gets nothing.
    assert lr.on_demand_reason(facts(status="sold", live_photos=0), S, NOW) is None
    assert lr.on_demand_reason(facts(refreshable=False, has_detail=False), S, NOW) is None
    # At most one refresh in 24 hours.
    assert lr.on_demand_reason(facts(live_photos=6, last_at=NOW - timedelta(hours=23)), S, NOW) is None
    assert (
        lr.on_demand_reason(facts(live_photos=6, last_at=NOW - timedelta(hours=25)), S, NOW) == "few_photos"
    )
    assert lr.on_demand_reason(facts(live_photos=6), lr.RefreshSettings(on_demand=False), NOW) is None


# ------------------------------------------------------------------------------------------ detail photos


def test_the_detail_photo_list_gives_pairs_and_skips_hidden_photos() -> None:
    def item(n: int, level: int = 1) -> dict[str, object]:
        return {
            "displayLevel": level,
            "photoUrls": {
                "fullScreenPhotoUrl": f"https://ssl.cdn-redfin.com/photo/1/bigphoto/1/X_{n}.jpg",
                "nonFullScreenPhotoUrl": f"https://ssl.cdn-redfin.com/photo/1/mbpaddedwide/1/genMid.X_{n}.jpg",
            },
        }

    payload = {"aboveTheFold": {"mediaBrowserInfo": {"photos": [item(0), item(1, 5), item(2), "bad", {}]}}}
    pairs = d.detail_photo_pairs(payload)
    assert [p[1].rsplit("_", 1)[1] for p in pairs if p[1]] == ["0.jpg", "2.jpg"]
    assert d.detail_photo_pairs({"aboveTheFold": {"mediaBrowserInfo": {"videos": []}}}) == ()
    assert d.detail_photo_pairs(None) == ()
