"""Day-60 reminder for the iPhone build as a system alert (work package MOB-02, PLAN.md section 10 item 3).

A TestFlight build stops 90 days after the upload. The iPhone shell shows a short bar from day 60, but the
bar reaches only the person who opens the iPhone app. The owner uploads the builds, so the owner must get
the reminder also when only the other person uses the iPhone app.

What the step does:
1. The iPhone shell sends its device token with the label "iPhone app <version> (<build>)"
   (scout/mobile/src/shell.ts). The build number has the form YYYYMMDDNN. It holds the build date
   (scout/mobile/scripts/ios-build-number.mjs).
2. The step reads the labels of the enabled iPhone targets in ops.push_subscription. The newest build counts,
   because an older build on an other phone does not need a new upload.
3. At day 60, day 80 and day 90 of that build, the step writes one ops.notification row for the admins
   (user_id NULL). The refs column holds the build and the level, so each alert exists one time.

The day numbers are the same as in scout/mobile/src/reminder.ts. Keep both in agreement.
The step sends no request. The worker runs it at its start and then one time each day.
A phone with no push permission sends no token. Then the step sees no build and writes no alert.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

log = logging.getLogger("scout.build_reminder")

KIND = "mobile.ios_build_age"
REMIND_DAY = 60
URGENT_DAY = 80
EXPIRY_DAY = 90
#: The step reads the database at the first call and then one time in this interval.
INTERVAL_S = 24 * 3600.0
#: App path of the alert. The Settings page lists the push devices with their labels.
LINK = "/settings"
RUNBOOK = "scout/ops/runbooks/mobile-ios.md"

# The label form of the shell. The version is optional. Only ASCII digits are valid in the build number.
_LABEL_RE = re.compile(r"iPhone app(?: [^()\s]{1,40})? \(([0-9]{10})\)")


def build_number(label: str | None) -> str | None:
    """Return the build number of a device label of the iPhone shell, or None for each other label."""
    if not label:
        return None
    match = _LABEL_RE.fullmatch(label)
    return match.group(1) if match else None


def build_date(build: str) -> date | None:
    """Return the build date of a build number in the form YYYYMMDDNN. The year must be 2026 or later."""
    if not re.fullmatch(r"[0-9]{10}", build):
        return None
    try:
        day = date(int(build[0:4]), int(build[4:6]), int(build[6:8]))
    except ValueError:
        return None
    return day if day.year >= 2026 else None


def newest_build(labels: Iterable[str | None]) -> tuple[str, date] | None:
    """Return the newest build number of the labels with its date, or None when no label has a build."""
    best: tuple[str, date] | None = None
    for label in labels:
        build = build_number(label)
        day = build_date(build) if build else None
        if build is None or day is None:
            continue
        if best is None or (day, build) > (best[1], best[0]):
            best = (build, day)
    return best


def level(age_days: int) -> str | None:
    """Return the alert level for the age of a build in days: remind, urgent, stopped or None."""
    if age_days < REMIND_DAY:
        return None
    if age_days < URGENT_DAY:
        return "remind"
    if age_days < EXPIRY_DAY:
        return "urgent"
    return "stopped"


def alert_text(name: str, build: str, built: date) -> tuple[str, str, str]:
    """Return (severity, title, body) of the alert for a level."""
    end = (built + timedelta(days=EXPIRY_DAY)).isoformat()
    steps = (
        f"Upload a new TestFlight build: {RUNBOOK}, section 4. The web app in the browser continues to work."
    )
    if name == "stopped":
        return (
            "alert",
            f"The iPhone build stopped on {end}",
            f"The newest iPhone build on a phone is {build}. TestFlight stops a build after "
            f"{EXPIRY_DAY} days. The iPhone app does not open until a new build is installed. {steps}",
        )
    severity = "alert" if name == "urgent" else "warning"
    return (
        severity,
        f"The iPhone build stops on {end}",
        f"The newest iPhone build on a phone is {build}. TestFlight stops a build after "
        f"{EXPIRY_DAY} days. {steps}",
    )


async def remind(pool: AsyncConnectionPool, *, today: date | None = None) -> str | None:
    """Write the alert that is due for the newest iPhone build. Return its level, or None for no new alert.

    today replaces the current UTC date (tests only). The shell also counts in UTC days.
    """
    day = today or datetime.now(UTC).date()
    async with pool.connection() as conn:
        cur = await conn.execute(
            """
            SELECT device_label FROM ops.push_subscription
             WHERE platform = 'ios' AND disabled_at IS NULL AND device_label IS NOT NULL
            """
        )
        newest = newest_build(row[0] for row in await cur.fetchall())
        if newest is None:
            return None
        build, built = newest
        name = level((day - built).days)
        if name is None:
            return None
        severity, title, body = alert_text(name, build, built)
        refs = {"build": build, "level": name}
        cur = await conn.execute(
            """
            INSERT INTO ops.notification (user_id, kind, severity, title, body, link, refs)
            SELECT NULL, %(kind)s, %(severity)s, %(title)s, %(body)s, %(link)s, %(refs)s
             WHERE NOT EXISTS (SELECT 1 FROM ops.notification WHERE kind = %(kind)s AND refs @> %(refs)s)
            RETURNING id
            """,
            {
                "kind": KIND,
                "severity": severity,
                "title": title[:200],
                "body": body[:4000],
                "link": LINK,
                "refs": Jsonb(refs),
            },
        )
        if await cur.fetchone() is None:
            return None
    log.warning("The iPhone build %s has the level %s. The worker wrote a system alert.", build, name)
    return name


def _utc_today() -> date:
    return datetime.now(UTC).date()


@dataclass
class BuildReminderTick:
    """Maintenance step of the worker: check the build age at the first call and then each interval."""

    interval_s: float = INTERVAL_S
    today: Callable[[], date] = _utc_today
    _last: float = field(default=0.0, repr=False)

    async def __call__(self, pool: AsyncConnectionPool) -> str | None:
        now = time.monotonic()
        if self._last != 0.0 and now - self._last < self.interval_s:
            return None
        self._last = now
        return await remind(pool, today=self.today())
