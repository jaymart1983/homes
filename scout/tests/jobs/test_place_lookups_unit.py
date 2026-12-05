"""Address point lookup job: settings, limits, the due rule and the lookup order. No database, no request.

The database half (a run, the class write, the alert, the tick) is in tests/app/test_location_check_db.py.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from scout.core import location_check as lc
from scout.jobs import place_lookups as pl

NOW = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)


def test_default_settings() -> None:
    assert pl.settings_from({}) == pl.JobSettings(run_cap=300, daily_cap=1500, interval_min=60)


@pytest.mark.parametrize("bad", [-1, "300", True, None, 999999, 1.5])
def test_a_bad_setting_gives_the_default(bad: object) -> None:
    s = pl.settings_from({pl.SETTING_RUN_CAP: bad, pl.SETTING_DAILY_CAP: bad, pl.SETTING_INTERVAL: bad})
    assert s == pl.settings_from({})


def test_the_interval_has_a_minimum() -> None:
    assert pl.settings_from({pl.SETTING_INTERVAL: 1}).interval_min == 60
    assert pl.settings_from({pl.SETTING_INTERVAL: 5}).interval_min == 5


@pytest.mark.parametrize(
    ("run_cap", "daily_cap", "last_24h", "limit"),
    [
        (300, 1500, 0, 300),
        (300, 1500, 1400, 100),
        (300, 1500, 1500, 0),
        (300, 1500, 1600, 0),
        (0, 1500, 0, 0),
    ],
)
def test_run_limit(run_cap: int, daily_cap: int, last_24h: int, limit: int) -> None:
    assert pl.run_limit(pl.JobSettings(run_cap, daily_cap, 60), last_24h) == limit


def test_due_rule() -> None:
    assert pl.is_due(NOW, None, None, 60) is True
    assert pl.is_due(NOW, NOW - timedelta(minutes=59), None, 60) is False
    assert pl.is_due(NOW, NOW - timedelta(minutes=60), None, 60) is True
    # An Overture load after the last start makes the run due at once (new or changed addresses).
    assert pl.is_due(NOW, NOW - timedelta(minutes=5), NOW - timedelta(minutes=1), 60) is True
    assert pl.is_due(NOW, NOW - timedelta(minutes=5), NOW - timedelta(minutes=10), 60) is False


def _checked(pid: int, address_key: str | None, line: str = "11525 S Jordan Pkwy") -> lc.Checked:
    row = {
        "id": pid,
        "source": "overture",
        "address_line": line,
        "state": "UT",
        "lon": -112.0,
        "lat": 40.5,
        "address_key": address_key,
        "lookup": "none" if address_key else None,
    }
    return lc.evaluate(row)


def test_lookup_order_oldest_place_first_then_changed_then_oldest_lookup() -> None:
    old = NOW - timedelta(days=200)
    older = NOW - timedelta(days=300)
    new_late = _checked(9, None)
    new_early = _checked(3, None)
    changed = _checked(2, "1|N|OTHER|UT")
    stale = _checked(1, "11525|S|JORDAN|UT")
    staler = _checked(5, "11525|S|JORDAN|UT")
    when = {9: None, 3: None, 2: old, 1: old, 5: older}
    order = sorted(
        [stale, new_late, changed, staler, new_early], key=lambda c: lc.lookup_order(c, when[c.id])
    )
    assert [c.id for c in order] == [3, 9, 2, 5, 1]
