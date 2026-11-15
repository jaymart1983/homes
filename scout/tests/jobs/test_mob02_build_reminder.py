"""Day-60 reminder for the iPhone build as a system alert (work package MOB-02, PLAN.md section 10 item 3).

A TestFlight build stops 90 days after the upload. The reminder bar of the iPhone shell reaches only the
person who opens the iPhone app. The worker thus writes one system alert for the admins at day 60, at day 80
and at day 90. It reads the build date from the device label of the iPhone push target.

Unit checks (no database):
- The label form "iPhone app <version> (YYYYMMDDNN)" gives the build number. Each other form gives nothing.
- The build date must be a real date from the year 2026.
- The levels agree with scout/mobile/src/reminder.ts: day 60, day 80, day 90.

Database checks (SCOUT_TEST_PG_URL, connection as scout_worker):
- One alert for each level of one build. A second tick writes nothing.
- The newest build on an enabled iPhone target counts. Android, web and disabled targets do not count.
- A new build starts a new cycle.
- The tick of the maintenance loop reads the database one time in each interval.
"""

from __future__ import annotations

import asyncio
from datetime import date

import psycopg
import pytest

from scout.jobs import build_reminder as br
from tests.jobs import fakes

BUILD = "2026111401"
TOKEN = "ab" * 32


def test_build_number_reads_only_the_label_form_of_the_shell() -> None:
    assert br.build_number("iPhone app 1.0 (2026111401)") == BUILD
    assert br.build_number("iPhone app 1.2.3 (2026111402)") == "2026111402"
    # The shell sends no version when the native call fails. The server joins the spaces.
    assert br.build_number("iPhone app (2026111401)") == BUILD
    for bad in (
        None,
        "",
        "iPhone, Safari",
        "Android app 1.0 (2026111401)",
        "iPhone app 1.0 (20261114)",
        "iPhone app 1.0 (20261114011)",
        "iPhone app 1.0 (2026111401) x",
        "x iPhone app 1.0 (2026111401)",
        "iPhone app 1.0 (2026111401)\niPhone app 1.0 (2027010101)",
        "iPhone app 1.0 (abcdefghij)",
        "iPhone app 1.0 (٢٠٢٦١١١٤٠١)",
    ):
        assert br.build_number(bad) is None, repr(bad)


def test_build_date_must_be_a_real_date_from_2026() -> None:
    assert br.build_date(BUILD) == date(2026, 11, 14)
    assert br.build_date("2028022901") == date(2028, 2, 29)
    for bad in ("2026113201", "2026130101", "2027022901", "2025123101", "0000000000", "1", ""):
        assert br.build_date(bad) is None, bad


def test_levels_agree_with_the_shell() -> None:
    assert (br.REMIND_DAY, br.URGENT_DAY, br.EXPIRY_DAY) == (60, 80, 90)
    assert br.level(-1) is None
    assert br.level(59) is None
    assert br.level(60) == "remind"
    assert br.level(79) == "remind"
    assert br.level(80) == "urgent"
    assert br.level(89) == "urgent"
    assert br.level(90) == "stopped"
    assert br.level(400) == "stopped"


def test_newest_build_ignores_labels_with_no_build() -> None:
    labels = ["iPhone, Safari", None, "iPhone app 1.0 (2026111401)", "iPhone app 1.0 (2026120102)", "x"]
    assert br.newest_build(labels) == ("2026120102", date(2026, 12, 1))
    assert br.newest_build(["iPhone app 1.0 (2026111402)", "iPhone app 1.0 (2026111401)"]) == (
        "2026111402",
        date(2026, 11, 14),
    )
    assert br.newest_build([]) is None
    assert br.newest_build(["iPhone app 1.0 (2026139901)"]) is None


def test_alert_text_gives_the_date_and_the_runbook() -> None:
    for name in ("remind", "urgent", "stopped"):
        severity, title, body = br.alert_text(name, BUILD, date(2026, 11, 14))
        assert severity in ("warning", "alert")
        assert "2027-02-12" in title
        assert len(title) <= 200
        assert "mobile-ios.md" in body and BUILD in body
        assert ";" not in title + body
    assert br.alert_text("remind", BUILD, date(2026, 11, 14))[0] == "warning"
    assert br.alert_text("urgent", BUILD, date(2026, 11, 14))[0] == "alert"


# ---------------------------------------------------------------- database


@pytest.fixture
def users(db: dict[str, str]) -> dict[str, int]:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        conn.execute("DELETE FROM ops.push_subscription")
        ids = {}
        for name, role in (("mob02-owner", "admin"), ("mob02-wife", "member")):
            row = conn.execute(
                """
                INSERT INTO auth.app_user (username, display_name, role) VALUES (%s, %s, %s)
                ON CONFLICT (username) DO UPDATE SET role = EXCLUDED.role RETURNING id
                """,
                (name, name, role),
            ).fetchone()
            assert row is not None
            ids[name] = int(row[0])
    return ids


def _target(
    db: dict[str, str], user_id: int, label: str | None, *, platform: str = "ios", disabled: bool = False
) -> None:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        count = conn.execute("SELECT count(*) FROM ops.push_subscription").fetchone()
        assert count is not None
        if platform == "web":
            conn.execute(
                """
                INSERT INTO ops.push_subscription
                       (user_id, platform, endpoint, p256dh, auth_secret, device_label)
                VALUES (%s, 'web', %s, 'k', 'a', %s)
                """,
                (user_id, f"https://push.example.invalid/{count[0]}", label),
            )
            return
        conn.execute(
            """
            INSERT INTO ops.push_subscription (user_id, platform, endpoint, device_label, disabled_at)
            VALUES (%s, %s, %s, %s, CASE WHEN %s THEN now() END)
            """,
            (user_id, platform, f"{TOKEN}{count[0]:02d}", label, disabled),
        )


def _alerts(db: dict[str, str]) -> list[tuple]:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        return conn.execute(
            "SELECT user_id, severity, title, link, refs FROM ops.notification WHERE kind = %s ORDER BY id",
            (br.KIND,),
        ).fetchall()


def _run(db: dict[str, str], today: date) -> str | None:
    async def run() -> str | None:
        pool = fakes.worker_pool(db["worker"])
        await pool.open(wait=True)
        try:
            return await br.remind(pool, today=today)
        finally:
            await pool.close()

    return asyncio.run(run())


def test_one_alert_at_day_60_at_day_80_and_at_day_90(db: dict[str, str], users: dict[str, int]) -> None:
    # Only the wife has the iPhone app. The alert still goes to the admins (user_id NULL).
    _target(db, users["mob02-wife"], f"iPhone app 1.0 ({BUILD})")
    assert _run(db, date(2027, 1, 12)) is None  # day 59
    assert _alerts(db) == []
    assert _run(db, date(2027, 1, 13)) == "remind"  # day 60
    assert _run(db, date(2027, 1, 13)) is None
    assert _run(db, date(2027, 1, 20)) is None
    rows = _alerts(db)
    assert len(rows) == 1
    user_id, severity, title, link, refs = rows[0]
    assert user_id is None
    assert severity == "warning"
    assert title == "The iPhone build stops on 2027-02-12"
    assert link == "/settings"
    assert refs == {"build": BUILD, "level": "remind"}

    assert _run(db, date(2027, 2, 2)) == "urgent"  # day 80
    assert _run(db, date(2027, 2, 3)) is None
    assert _run(db, date(2027, 2, 12)) == "stopped"  # day 90
    assert _run(db, date(2027, 6, 1)) is None
    assert [(r[1], r[4]["level"]) for r in _alerts(db)] == [
        ("warning", "remind"),
        ("alert", "urgent"),
        ("alert", "stopped"),
    ]


def test_the_newest_build_on_an_enabled_iphone_counts(db: dict[str, str], users: dict[str, int]) -> None:
    _target(db, users["mob02-wife"], f"iPhone app 1.0 ({BUILD})")
    # These rows do not count: Android, web, a disabled iPhone target and a label with no build.
    _target(db, users["mob02-owner"], "Android app 1.0 (2026090101)", platform="android")
    _target(db, users["mob02-owner"], "iPhone app 1.0 (2026090101)", platform="web")
    _target(db, users["mob02-owner"], "iPhone app 1.0 (2027013001)", disabled=True)
    _target(db, users["mob02-owner"], None)
    assert _run(db, date(2027, 1, 13)) == "remind"
    # The owner installs a new build. The old build on the other phone gives no more alerts.
    _target(db, users["mob02-owner"], "iPhone app 1.1 (2027012001)")
    assert _run(db, date(2027, 2, 2)) is None
    assert len(_alerts(db)) == 1
    # The new build starts a new cycle.
    assert _run(db, date(2027, 3, 21)) == "remind"  # day 60 of 2027-01-20
    assert [r[4]["build"] for r in _alerts(db)] == [BUILD, "2027012001"]


def test_no_iphone_target_gives_no_alert(db: dict[str, str], users: dict[str, int]) -> None:
    assert _run(db, date(2030, 1, 1)) is None
    _target(db, users["mob02-owner"], "iPhone, Safari", platform="web")
    assert _run(db, date(2030, 1, 1)) is None
    assert _alerts(db) == []


def test_tick_reads_once_each_interval(db: dict[str, str], users: dict[str, int]) -> None:
    _target(db, users["mob02-wife"], f"iPhone app 1.0 ({BUILD})")

    async def run() -> list[str | None]:
        pool = fakes.worker_pool(db["worker"])
        await pool.open(wait=True)
        tick = br.BuildReminderTick(interval_s=3600.0, today=lambda: date(2027, 1, 13))
        try:
            return [await tick(pool) for _ in range(3)]
        finally:
            await pool.close()

    assert asyncio.run(run()) == ["remind", None, None]
    assert len(_alerts(db)) == 1
