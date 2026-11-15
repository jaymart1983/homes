"""Alerts to the owner and the ledger checks (work package L8).

Sources: subsystem-listings.md sections 6.6 (P3, P4) and 8.4, PLAN.md section 6.3 (E-5, E-6).

The worker runs AlertTick in its maintenance loop, one time each minute:

1. push_alerts() (each minute): each new admin notification (user_id null) with severity "alert" or
   "warning" gets one Web Push to each enabled web target of each admin user (ops.admin_user_ids()).
   The modules that find a problem write ops.notification only: the budget counter (L2), the block rule
   (W-01), the reconcile (L7), the photo breaker (L10) and the error rules (scout.ingest.errors).
   The outbox dedupe key "alert:<notification id>" stops a second push. The MOB-01 push step sends them.
2. ledger_check() (each hour, window of the last 24 hours):
   - E-5 (P3): a ledger row to a listing portal or a portal image host with an outcome that shows that the
     request left (sent, ok, http_error, network_error, timeout) disables all providers and writes an
     alert at once. Refused rows (denied, budget, paused) write a warning.
     Exception: a provider of egress class push stays enabled, so the push of the E-5 alert can leave.
     Its allowlist holds only the Web Push hosts. It is disabled too when the portal row is its own row.
   - E-6 (P4): each host of a request that left must be in the host list of its provider row.
     An unknown host writes an alert at once.
3. balance_runway() (each hour): a vendor balance that covers less than 7 days of use writes a warning.
4. daily_summary() (each hour, one row each day): credits of the last day, credits this month, the
   forecast for the month end, the cost in USD and the vendor balance, for each paid provider.

Alerts hold no portal image URL and no portal host name (P7). The E-5 alert gives counts only.
Command line (worker container): python -m scout.jobs.alerts ledger
    Print the E-5 and E-6 report as JSON. The command reads only. It changes no provider.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from scout.egress.budget import read_usage
from scout.egress.deny import is_egress_denied_host
from scout.ingest import errors
from scout.jobs.push import make_payload, queue_messages

log = logging.getLogger("scout.alerts")

#: Ledger outcomes that show that the request left the worker.
LEFT_OUTCOMES = ("sent", "ok", "http_error", "network_error", "timeout")
#: Ledger outcomes of a request that did not leave.
REFUSED_OUTCOMES = ("denied", "budget", "paused")
LEDGER_WINDOW = timedelta(days=1)
PUSH_SEVERITIES = ("alert", "warning")
#: Notifications older than this get no push. A new target does not get old alerts.
PUSH_WINDOW = timedelta(hours=24)
HOURLY_S = 3600.0
#: A vendor balance below this many days of use gives a warning (design section 8.4).
RUNWAY_DAYS = 7
RUNWAY_SAMPLE_DAYS = 7


# ------------------------------------------------------------------------------------------ push of alerts


async def admin_user_ids(conn: AsyncConnection) -> list[int]:
    """Return the ids of the enabled admin users (ops.admin_user_ids(), migration 0150)."""
    cur = await conn.execute("SELECT ops.admin_user_ids()")
    row = await cur.fetchone()
    return [int(v) for v in (row[0] if row and row[0] else [])]


async def push_alerts(pool: AsyncConnectionPool, *, window: timedelta = PUSH_WINDOW) -> int:
    """Queue one push for each new admin alert and warning. Return the count of new outbox rows."""
    count = 0
    async with pool.connection() as conn, conn.transaction():
        admins = await admin_user_ids(conn)
        if not admins:
            return 0
        cur = conn.cursor(row_factory=dict_row)
        await cur.execute(
            """
            SELECT n.id, n.kind, n.title, coalesce(n.body, '') AS body, coalesce(n.link, '/jobs') AS link
              FROM ops.notification n
             WHERE n.user_id IS NULL AND n.severity = ANY(%s) AND n.created_at > now() - %s
             ORDER BY n.id
            """,
            (list(PUSH_SEVERITIES), window),
        )
        for row in await cur.fetchall():
            payload = make_payload(row["title"], row["body"], row["link"], f"alert-{row['kind']}")
            for user_id in admins:
                count += await queue_messages(conn, payload, f"alert:{row['id']}", user_id=user_id)
    if count:
        log.info("The worker queued %s alert push messages.", count)
    return count


# ------------------------------------------------------------------------------------------ ledger checks


@dataclass(frozen=True)
class HostCount:
    """Ledger rows of one host, provider and outcome."""

    host: str
    provider_key: str | None
    outcome: str
    rows: int
    last_at: str


@dataclass
class LedgerReport:
    """Result of the ledger checks E-5 (P3) and E-6 (P4)."""

    since: str
    portal_left: list[HostCount] = field(default_factory=list)
    portal_refused: list[HostCount] = field(default_factory=list)
    unknown_hosts: list[HostCount] = field(default_factory=list)
    disabled: list[str] = field(default_factory=list)

    @property
    def e5_pass(self) -> bool:
        return not self.portal_left

    @property
    def e6_pass(self) -> bool:
        return not self.unknown_hosts

    def as_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["e5_pass"] = self.e5_pass
        data["e6_pass"] = self.e6_pass
        return data


async def _counts(conn: AsyncConnection, since: datetime) -> list[HostCount]:
    cur = await conn.execute(
        """
        SELECT host, provider_key, outcome, count(*), max(at)
          FROM jobs.request_log
         WHERE at >= %s
         GROUP BY host, provider_key, outcome
         ORDER BY host, provider_key NULLS FIRST, outcome
        """,
        (since,),
    )
    return [
        HostCount(host=r[0], provider_key=r[1], outcome=r[2], rows=int(r[3]), last_at=r[4].isoformat())
        for r in await cur.fetchall()
    ]


async def _unknown_hosts(conn: AsyncConnection, since: datetime) -> list[HostCount]:
    """E-6: requests that left to a host that is not in the host list of their provider row."""
    cur = await conn.execute(
        """
        SELECT l.host, l.provider_key, l.outcome, count(*), max(l.at)
          FROM jobs.request_log l
          LEFT JOIN jobs.provider p ON p.key = l.provider_key
         WHERE l.at >= %s
           AND l.outcome = ANY(%s)
           AND (p.key IS NULL
                OR NOT EXISTS (SELECT 1 FROM unnest(p.hosts) AS h(name)
                                WHERE lower(rtrim(h.name, '.')) = lower(rtrim(l.host, '.'))))
         GROUP BY l.host, l.provider_key, l.outcome
         ORDER BY l.host
        """,
        (since, list(LEFT_OUTCOMES)),
    )
    return [
        HostCount(host=r[0], provider_key=r[1], outcome=r[2], rows=int(r[3]), last_at=r[4].isoformat())
        for r in await cur.fetchall()
    ]


async def _since(conn: AsyncConnection, window: timedelta) -> tuple[datetime, datetime]:
    """Return the start of the window and the time of the last E-5 action (or the window start)."""
    cur = await conn.execute(
        """
        SELECT now() - %s,
               greatest(now() - %s,
                        coalesce((SELECT max(at) FROM jobs.provider_event
                                   WHERE provider_key IS NULL AND kind = 'disable'
                                     AND reason_code = 'portal_sent'),
                                 '-infinity'::timestamptz))
        """,
        (window, window),
    )
    row = await cur.fetchone()
    assert row is not None
    return row[0], row[1]


async def ledger_report(conn: AsyncConnection, *, window: timedelta = LEDGER_WINDOW) -> LedgerReport:
    """Return the E-5 and E-6 report of the window. The function reads only."""
    since, _ = await _since(conn, window)
    report = LedgerReport(since=since.isoformat())
    for item in await _counts(conn, since):
        if not is_egress_denied_host(item.host):
            continue
        if item.outcome in LEFT_OUTCOMES:
            report.portal_left.append(item)
        else:
            report.portal_refused.append(item)
    report.unknown_hosts = await _unknown_hosts(conn, since)
    return report


async def ledger_check(pool: AsyncConnectionPool, *, window: timedelta = LEDGER_WINDOW) -> LedgerReport:
    """Run the checks E-5 and E-6 and apply the actions. Return the report.

    A portal row that left after the last E-5 action disables all providers again. Thus a row that the
    owner already handled does not disable the providers each hour of its 24 hours in the window.
    """
    async with pool.connection() as conn:
        report = await ledger_report(conn, window=window)
        _, act_since = await _since(conn, window)
        cur = await conn.execute("SELECT (now() AT TIME ZONE %s)::date", (errors.TIMEZONE,))
        row = await cur.fetchone()
        day = (row[0] if row else date.today()).isoformat()
        new_left = [i for i in report.portal_left if datetime.fromisoformat(i.last_at) > act_since]
        if new_left:
            rows = sum(i.rows for i in new_left)
            # The Web Push provider stays enabled, so the push of this alert can leave. Its allowlist holds
            # only the Web Push hosts. A Web Push provider with a portal row is disabled too.
            report.disabled = await errors.disable_all_providers(
                conn,
                "portal_sent",
                "Disabled: the ledger shows a request to a listing portal (check E-5).",
                always={i.provider_key for i in new_left if i.provider_key is not None},
            )
            await errors.alert(
                conn,
                "egress.portal_sent",
                "alert",
                "A request to a listing portal left the worker",
                f"The ledger shows {rows} requests to a listing portal or a portal image host with an "
                "outcome that shows that the request left. The worker disabled all providers except "
                "the Web Push provider, which sends this alert. "
                f"Do not enable a provider before you find the cause. Runbook: {errors.RUNBOOK}.",
                {"check": "E-5", "day": day, "rows": rows},
            )
            log.error("Check E-5 failed: %s ledger rows to a portal host left the worker.", rows)
        if report.portal_refused:
            rows = sum(i.rows for i in report.portal_refused)
            await errors.alert(
                conn,
                "egress.portal_denied",
                "warning",
                "The egress client refused requests to a listing portal",
                f"The ledger shows {rows} refused requests to a listing portal or a portal image host in "
                "the last 24 hours. No request left. Find the code that tried to send them.",
                {"check": "E-5", "day": day},
                once=True,
            )
            log.warning("Check E-5: %s refused ledger rows to a portal host.", rows)
        if report.unknown_hosts:
            rows = sum(i.rows for i in report.unknown_hosts)
            await errors.alert(
                conn,
                "egress.unknown_host",
                "alert",
                "A request went to a host outside the provider host lists",
                f"The ledger shows {rows} requests in the last 24 hours to a host that is not in the host "
                "list of its provider row (check E-6). Compare jobs.request_log with jobs.provider.hosts. "
                f"Runbook: {errors.RUNBOOK}.",
                {"check": "E-6", "day": day},
                once=True,
            )
            log.error("Check E-6 failed: %s ledger rows to unknown hosts.", rows)
    return report


# ------------------------------------------------------------------------------- balance and summary


async def _paid_providers(conn: AsyncConnection) -> list[str]:
    cur = await conn.execute("SELECT key FROM jobs.provider WHERE billing_mode <> 'free' ORDER BY key")
    return [str(r[0]) for r in await cur.fetchall()]


async def balance_runway(pool: AsyncConnectionPool) -> list[str]:
    """Write a warning for each paid provider whose vendor balance covers less than 7 days of use.

    The use is the mean of the credits of the last 7 full days. Return the provider keys of the warnings.
    """
    warned: list[str] = []
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT (now() AT TIME ZONE %s)::date", (errors.TIMEZONE,))
        row = await cur.fetchone()
        today: date = row[0] if row else date.today()
        for key in await _paid_providers(conn):
            cur = await conn.execute(
                """
                SELECT (SELECT vendor_balance FROM jobs.provider_usage
                         WHERE provider_key = %(key)s AND vendor_balance_at IS NOT NULL
                         ORDER BY vendor_balance_at DESC LIMIT 1),
                       (SELECT coalesce(sum(credits), 0) FROM jobs.provider_usage
                         WHERE provider_key = %(key)s AND day >= %(start)s AND day < %(today)s)
                """,
                {"key": key, "start": today - timedelta(days=RUNWAY_SAMPLE_DAYS), "today": today},
            )
            values = await cur.fetchone()
            if values is None or values[0] is None:
                continue
            balance, used = int(values[0]), int(values[1])
            per_day = used / RUNWAY_SAMPLE_DAYS
            if per_day <= 0 or balance >= per_day * RUNWAY_DAYS:
                continue
            days_left = balance / per_day
            written = await errors.alert(
                conn,
                "provider.balance_low",
                "warning",
                f"Provider {key}: the vendor balance covers about {days_left:.1f} days",
                f"The vendor balance of {key} is {balance} credits. The mean use of the last "
                f"{RUNWAY_SAMPLE_DAYS} days is {per_day:.0f} credits each day. Buy credits or lower the use.",
                {"provider": key, "day": today.isoformat()},
                once=True,
            )
            if written:
                warned.append(key)
    return warned


def forecast_credits(credits_month: int, day_of_month: int, days_in_month: int) -> int:
    """Return the credit forecast for the month end: the mean use of each day x the days of the month."""
    if day_of_month < 1:
        return credits_month
    return round(credits_month * days_in_month / day_of_month)


def _days_in_month(day: date) -> int:
    first_next = (day.replace(day=28) + timedelta(days=4)).replace(day=1)
    return (first_next - timedelta(days=1)).day


async def daily_summary(pool: AsyncConnectionPool) -> list[str]:
    """Write one summary notification (severity info) for each paid provider for the last full day.

    Return the provider keys of the new summaries. A second call on the same day writes nothing.
    """
    written: list[str] = []
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT now() - interval '1 day'")
        row = await cur.fetchone()
        assert row is not None
        at: datetime = row[0]
        for key in await _paid_providers(conn):
            snap = await read_usage(conn, key, at=at)
            if snap.requests_month == 0 and snap.vendor_balance is None:
                continue
            forecast = forecast_credits(snap.credits_month, snap.day.day, _days_in_month(snap.day))
            balance = "unknown" if snap.vendor_balance is None else str(snap.vendor_balance)
            spend = Decimal(snap.spend_month_usd).quantize(Decimal("0.01"))
            ok = await errors.alert(
                conn,
                "provider.daily_summary",
                "info",
                f"Provider {key}: summary of {snap.day.isoformat()}",
                f"Credits on {snap.day.isoformat()}: {snap.credits_today}. "
                f"Credits this month: {snap.credits_month}. Forecast for the month end: {forecast}. "
                f"Cost this month: {spend} USD. Vendor balance: {balance}.",
                {"provider": key, "day": snap.day.isoformat()},
                once=True,
            )
            if ok:
                written.append(key)
    return written


# ------------------------------------------------------------------------------------------ maintenance step


@dataclass
class AlertTick:
    """The alert step of the worker maintenance loop. Each call pushes the alerts. Each hour: the checks."""

    hourly_s: float = HOURLY_S
    _last_hourly: float = field(default=0.0, repr=False)

    async def __call__(self, pool: AsyncConnectionPool) -> None:
        now = time.monotonic()
        if self._last_hourly == 0.0 or now - self._last_hourly >= self.hourly_s:
            self._last_hourly = now
            steps: Sequence[tuple[str, Any]] = (
                ("ledger check", ledger_check),
                ("balance runway", balance_runway),
                ("daily summary", daily_summary),
            )
            for name, step in steps:
                try:
                    await step(pool)
                except Exception:  # noqa: BLE001 - one failed check must not stop the other checks.
                    log.exception("The alert check %r failed. The worker tries again in one hour.", name)
        await push_alerts(pool)


# ------------------------------------------------------------------------------------------ command line


async def _print_ledger_report() -> int:
    from scout.jobs.config import WorkerConfigError, load_worker_settings

    try:
        settings = load_worker_settings()
    except WorkerConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    pool = AsyncConnectionPool(settings.conninfo("scout-alerts"), kwargs={"autocommit": True}, open=False)
    await pool.open(wait=True, timeout=30)
    try:
        async with pool.connection() as conn:
            report = await ledger_report(conn)
    finally:
        await pool.close()
    print(json.dumps(report.as_dict(), indent=2))
    return 0 if report.e5_pass and report.e6_pass else 1


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args != ["ledger"]:
        print("Usage: python -m scout.jobs.alerts ledger", file=sys.stderr)
        return 2
    return asyncio.run(_print_ledger_report())


if __name__ == "__main__":
    raise SystemExit(main())
