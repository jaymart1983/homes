"""Error stop rules of a provider (work package L8).

Sources: subsystem-listings.md sections 8.1 (rule 4), 8.2 and 8.4, and section 11 (row L8).
PLAN.md section 6.2 (block rule) and section 6.3 (E-5, E-12).

The request gate (scout.ingest.gate.GatedHttp) applies these rules to each response of a provider with
an error policy. The registry below gives the policy of each provider key. A provider with no policy
keeps the block rule of work package W-01 (scout.ingest.provider_state.record_block).

Rules of the listing API policy (design section 8.2):

| Response | Action |
|---|---|
| 401, 403 | Stop the provider (enabled = false). Alert. No retry. |
| 402 | Stop the provider. Alert "no credits". No retry. |
| 400, 404 | No retry. Record the parameters (jobs.provider_event). Stop the run after 5 such errors. |
| 429 | Wait for Retry-After. Retry 2 times at most. Then pause the provider for 1 hour. |
| 500, 502, 503, 504, timeout, network error | Retry 3 times at most, after 10 s, 60 s and 300 s. |
| 5 failures in sequence, or more than 20% failures in a run | Pause the provider until the next day. Alert. |
| 3 pauses in 7 days | Disable the provider. Alert. The owner enables it again. |
| 200 with zero rows for a part that had rows | The connector calls note_failure(). It counts as a failure. |

Counts:
- A failure is one attempt with a rate limit, server, network, timeout or other error status, or one
  failure that the connector reports (an empty part, a schema failure).
- A 400 or 404 response is not a failure of the provider. The run parameters cause it.
  It has its own limit of 5 for each run.
- The share rule needs 10 attempts or more in the run. A run with fewer attempts uses the sequence rule only.
- The pause count starts again after each stop or disable of the provider. Thus the provider that the
  owner enables again gets 3 new pauses.

Balance rule (design section 8.1, rule 4): scout.egress.budget.BudgetedClient adds the credit correction
of each response of a run. A sum of more than BALANCE_DIFF_LIMIT credits stops the provider after that
response (stop_provider with the reason balance_mismatch).

Each database step runs in its own transaction on a pool connection, never in the run transaction.
A rollback of the run data thus keeps each stop, pause, event and alert.
No log line, event or alert of this module holds a key, a URL with a query or a portal image URL.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from scout.ingest.provider_state import ProviderBlocked, SendRefused

log = logging.getLogger(__name__)

#: Day and "next day" are calendar values in this time zone (the same zone as the budget counter).
TIMEZONE = "America/Denver"
#: The balance rule of design section 8.1, rule 4: a difference of more than 2 credits stops the provider.
BALANCE_DIFF_LIMIT = 2
#: Upper limit of a pause. A bad Retry-After value must not pause a provider for years.
MAX_PAUSE = timedelta(days=7)
#: Upper limit of the text of one recorded parameter value.
MAX_PARAM_TEXT = 500
MAX_PARAMS = 20
NOTIFY_LINK = "/jobs"
RUNBOOK = "scout/ops/runbooks/provider-stops.md"

# Response categories (design section 8.2). The RealtyAPI client has the same names (http_category).
OK = "ok"
AUTH = "auth"
NO_CREDITS = "no_credits"
BAD_REQUEST = "bad_request"
RATE_LIMIT = "rate_limit"
SERVER = "server"
NETWORK = "network"
OTHER = "other"
#: Categories that count as a failure of the provider (sequence rule and share rule).
FAILURE_CATEGORIES = frozenset({RATE_LIMIT, SERVER, NETWORK, OTHER})

# Actions of decide().
RETURN = "return"
RETRY = "retry"
STOP = "stop"
PAUSE = "pause"
STOP_RUN = "stop_run"

# Kinds of jobs.provider_event (migration 0150_l8_error_stops.sql has the same list).
EVENT_KINDS = frozenset({"stop", "pause", "disable", "bad_request", "failure", "run_stop"})

#: Parameter names that can hold a secret. The event record leaves them out.
_SECRET_NAME_PARTS = ("key", "token", "secret", "auth", "password", "sig", "cookie")

#: The wait function of the retries. Tests replace it.
sleep = asyncio.sleep


# ------------------------------------------------------------------------------------------ policy


@dataclass(frozen=True)
class ErrorPolicy:
    """Values of the stop rules of design section 8.2."""

    rate_limit_retries: int = 2
    #: Wait before a retry when a 429 response has no valid Retry-After value.
    rate_limit_default_wait_s: float = 60.0
    #: A Retry-After value above this wait is not waited for in the run. The provider pauses at once.
    max_inline_wait_s: float = 300.0
    rate_limit_pause: timedelta = timedelta(hours=1)
    server_retry_delays_s: tuple[float, ...] = (10.0, 60.0, 300.0)
    bad_request_run_limit: int = 5
    failures_in_sequence: int = 5
    failure_share: float = 0.20
    failure_share_min_attempts: int = 10
    pauses_to_disable: int = 3
    pause_window: timedelta = timedelta(days=7)


#: The policy of the listing API (RealtyAPI). Design section 8.2.
LISTING_API_POLICY = ErrorPolicy()

_POLICIES: dict[str, ErrorPolicy] = {
    "realtyapi-redfin": LISTING_API_POLICY,
    "realtyapi-realtor": LISTING_API_POLICY,
}


def register_error_policy(provider_key: str, policy: ErrorPolicy) -> None:
    """Give a provider an error policy. A later package uses this for a new paid API."""
    _POLICIES[provider_key] = policy


def unregister_error_policy(provider_key: str) -> None:
    """Remove the error policy of a provider. Tests use this function."""
    _POLICIES.pop(provider_key, None)


def policy_for(provider_key: str | None) -> ErrorPolicy | None:
    """Return the error policy of the provider, or None for the W-01 block rule."""
    return None if provider_key is None else _POLICIES.get(provider_key)


# ------------------------------------------------------------------------------------------ errors


class ProviderStopped(SendRefused):
    """A stop rule disabled the provider (401, 402, 403 or a balance difference).

    The owner enables the provider again.
    """

    outcome = "blocked"

    def __init__(self, provider_key: str | None, reason: str, reason_code: str) -> None:
        super().__init__(provider_key, reason)
        self.reason_code = reason_code


class ProviderErrorPause(SendRefused):
    """The failure rule paused the provider until the next day."""

    outcome = "blocked"


class RunStopped(RuntimeError):
    """The run reached an error limit (5 responses with 400 or 404). The run ends with outcome "error"."""


# ------------------------------------------------------------------------------------------ pure rules


def status_category(status_code: int) -> str:
    """Return the category of design section 8.2 for an HTTP status."""
    if status_code < 400:
        return OK
    if status_code in (401, 403):
        return AUTH
    if status_code == 402:
        return NO_CREDITS
    if status_code in (400, 404):
        return BAD_REQUEST
    if status_code == 429:
        return RATE_LIMIT
    if status_code in (500, 502, 503, 504):
        return SERVER
    return OTHER


def is_network_error(exc: BaseException) -> bool:
    """Return True for an error after the request left: a timeout or a network error of scout.egress."""
    from scout.egress.http import EgressNetworkError  # Import here: scout.egress imports scout.ingest.

    return isinstance(exc, EgressNetworkError | TimeoutError)


def retry_after_seconds(headers: Mapping[str, str]) -> float | None:
    """Return the Retry-After value in seconds, or None. An HTTP date form gives None."""
    for name, value in headers.items():
        if name.lower() == "retry-after":
            try:
                seconds = float(str(value).strip())
            except ValueError:
                return None
            return seconds if seconds >= 0 else None
    return None


@dataclass
class RunErrorState:
    """Counts of one run for the failure rules."""

    attempts: int = 0
    failures: int = 0
    in_sequence: int = 0
    bad_requests: int = 0

    def record(self, category: str) -> None:
        """Count one attempt with its category."""
        self.attempts += 1
        if category == OK:
            self.in_sequence = 0
        elif category == BAD_REQUEST:
            self.bad_requests += 1
        elif category in FAILURE_CATEGORIES:
            self.failures += 1
            self.in_sequence += 1

    def record_reported_failure(self) -> None:
        """Count one failure that the connector reports. The attempt was counted already."""
        self.failures += 1
        self.in_sequence += 1

    def failure_rule_hit(self, policy: ErrorPolicy) -> str | None:
        """Return "sequence" or "share" when a failure rule starts a pause, else None."""
        if self.in_sequence >= policy.failures_in_sequence:
            return "sequence"
        if (
            self.attempts >= policy.failure_share_min_attempts
            and self.failures > policy.failure_share * self.attempts
        ):
            return "share"
        return None


@dataclass(frozen=True)
class Decision:
    """Result of decide(): the action and its values."""

    action: str
    reason_code: str = ""
    delay_s: float = 0.0
    #: Pause length for a rate limit pause. None with action PAUSE means "until the next day".
    pause: timedelta | None = None


def _pause_length(policy: ErrorPolicy, retry_after_s: float | None) -> timedelta:
    pause = policy.rate_limit_pause
    if retry_after_s is not None and retry_after_s > 0:
        pause = max(pause, timedelta(seconds=retry_after_s))
    return min(pause, MAX_PAUSE)


def decide(
    policy: ErrorPolicy,
    state: RunErrorState,
    category: str,
    *,
    attempt: int,
    retry_after_s: float | None = None,
) -> Decision:
    """Count one attempt and return the action of design section 8.2.

    attempt is 0 for the first send of a request, 1 for the first retry, and so on.
    """
    state.record(category)
    if category == AUTH:
        return Decision(STOP, reason_code="auth")
    if category == NO_CREDITS:
        return Decision(STOP, reason_code="no_credits")
    if category == BAD_REQUEST:
        if state.bad_requests >= policy.bad_request_run_limit:
            return Decision(STOP_RUN, reason_code="bad_request_limit")
        return Decision(RETURN, reason_code="bad_request")
    if category == OK:
        return Decision(RETURN)
    rule = state.failure_rule_hit(policy)
    if rule is not None:
        return Decision(PAUSE, reason_code=f"failures_{rule}", pause=None)
    if category == RATE_LIMIT:
        wait = retry_after_s if retry_after_s is not None else policy.rate_limit_default_wait_s
        if attempt < policy.rate_limit_retries and wait <= policy.max_inline_wait_s:
            return Decision(RETRY, reason_code="rate_limit", delay_s=wait)
        return Decision(PAUSE, reason_code="rate_limit", pause=_pause_length(policy, retry_after_s))
    if category in (SERVER, NETWORK):
        delays = policy.server_retry_delays_s
        if attempt < len(delays):
            return Decision(RETRY, reason_code=category, delay_s=delays[attempt])
        return Decision(RETURN, reason_code=category)
    return Decision(RETURN, reason_code=category)


def safe_params(params: Any) -> dict[str, str]:
    """Return the query parameters for the record of a 400 or 404 response.

    The function leaves out each name that can hold a secret. It replaces each value with a portal host name
    with a fixed text. It clips each value. The key goes in a header, so it is never in this record.
    """
    from scout.egress.deny import portal_hosts_in_text  # Import here: scout.egress imports scout.ingest.

    if params is None:
        return {}
    items = params.items() if isinstance(params, Mapping) else params
    out: dict[str, str] = {}
    try:
        pairs = list(items)
    except TypeError:
        return {}
    for pair in pairs[:MAX_PARAMS]:
        try:
            name, value = pair
        except (TypeError, ValueError):
            continue
        name = str(name)[:64]
        if any(part in name.lower() for part in _SECRET_NAME_PARTS):
            continue
        text = str(value)
        if portal_hosts_in_text(text):
            text = "[portal host removed]"
        out[name] = text[:MAX_PARAM_TEXT]
    return out


def url_path(url: str) -> str:
    """Return the path of the URL with no host, no query and no fragment."""
    return (urlsplit(url).path or "/")[:200]


# ------------------------------------------------------------------------------------------ database steps


async def _event(
    conn: AsyncConnection,
    provider_key: str | None,
    kind: str,
    reason_code: str,
    *,
    run_id: int | None = None,
    status_code: int | None = None,
    paused_until: datetime | None = None,
    detail: Mapping[str, Any] | None = None,
) -> int:
    """Write one jobs.provider_event row. Return its id."""
    if kind not in EVENT_KINDS:
        raise ValueError(f"The event kind {kind!r} is not known.")
    cur = await conn.execute(
        """
        INSERT INTO jobs.provider_event (provider_key, run_id, kind, reason_code, status_code, paused_until,
                                         detail)
        VALUES ((SELECT key FROM jobs.provider WHERE key = %s), (SELECT id FROM jobs.run WHERE id = %s),
                %s, %s, %s, %s, %s)
        RETURNING id
        """,
        (provider_key, run_id, kind, reason_code, status_code, paused_until, Jsonb(dict(detail or {}))),
    )
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def alert(
    conn: AsyncConnection,
    kind: str,
    severity: str,
    title: str,
    body: str,
    refs: Mapping[str, Any],
    *,
    once: bool = False,
) -> bool:
    """Write one in-app notification for the admins (user_id null). Return True when a row was written.

    once: write nothing when a notification of the same kind with the same refs exists.
    scout.jobs.alerts sends a push for each new alert and warning.
    """
    from scout.egress.deny import portal_hosts_in_text  # Import here: scout.egress imports scout.ingest.

    if portal_hosts_in_text(title):
        title = "Scout Guide alert"
    if portal_hosts_in_text(body):
        body = "Open the Jobs page for the details."
    cur = await conn.execute(
        """
        INSERT INTO ops.notification (user_id, kind, severity, title, body, link, refs)
        SELECT NULL, %(kind)s, %(severity)s, %(title)s, %(body)s, %(link)s, %(refs)s
         WHERE NOT %(once)s
            OR NOT EXISTS (SELECT 1 FROM ops.notification WHERE kind = %(kind)s AND refs @> %(refs)s)
        """,
        {
            "kind": kind,
            "severity": severity,
            "title": title[:200],
            "body": body[:4000],
            "link": NOTIFY_LINK,
            "refs": Jsonb(dict(refs)),
            "once": once,
        },
    )
    return cur.rowcount > 0


_STOP_TEXT = {
    "auth": (
        "Provider {key} is stopped: the key was refused",
        "The provider {key} answered with HTTP {status}. The key is not valid, or the vendor blocked it. "
        "The worker disabled the provider and does not retry. Check the key and the vendor account. "
        "Then enable the provider again on the Jobs page.",
    ),
    "no_credits": (
        "Provider {key} is stopped: no credits",
        "The provider {key} answered with HTTP 402 (no credits). The worker disabled the provider and "
        "does not retry. Add credits or wait for the plan renewal. Then enable the provider again.",
    ),
    "balance_mismatch": (
        "Provider {key} is stopped: the vendor balance and the counter do not agree",
        "In run {run}, the vendor balance fell {diff} credits more than the counter recorded. "
        "A request can cost more than expected, or a second user uses the key. The worker disabled the "
        "provider. Compare the vendor dashboard with the Jobs page. Then enable the provider again.",
    ),
}


async def stop_provider(
    conn: AsyncConnection,
    provider_key: str,
    reason_code: str,
    *,
    run_id: int | None = None,
    status_code: int | None = None,
    detail: Mapping[str, Any] | None = None,
) -> str:
    """Disable the provider, write a "stop" event and an alert. Return the reason text.

    The function commits its own transaction. The owner enables the provider again on the Jobs page.
    """
    title_t, body_t = _STOP_TEXT.get(
        reason_code,
        (
            "Provider {key} is stopped",
            "A stop rule disabled the provider {key} (reason {reason}). Find the cause. "
            "Then enable the provider again on the Jobs page.",
        ),
    )
    values = {
        "key": provider_key,
        "status": status_code if status_code is not None else "-",
        "run": run_id if run_id is not None else "-",
        "reason": reason_code,
        "diff": (detail or {}).get("difference", "-"),
    }
    title, body = title_t.format(**values), body_t.format(**values)
    reason = f"Stopped: {title}."
    async with conn.transaction():
        await conn.execute(
            """
            UPDATE jobs.provider
               SET enabled = false, pause_reason = %s, updated_at = now()
             WHERE key = %s
            """,
            (reason[:500], provider_key),
        )
        event_id = await _event(
            conn, provider_key, "stop", reason_code, run_id=run_id, status_code=status_code, detail=detail
        )
        kind = "provider.no_credits" if reason_code == "no_credits" else f"provider.{reason_code}"
        if reason_code == "auth":
            kind = "provider.stopped"
        await alert(
            conn,
            kind,
            "alert",
            title,
            body + f" Runbook: {RUNBOOK}.",
            {"provider": provider_key, "event_id": event_id, "run_id": run_id},
        )
    log.error(
        "The worker stopped the provider %s (reason %s, HTTP %s).", provider_key, reason_code, status_code
    )
    return reason


@dataclass(frozen=True)
class PauseResult:
    """Result of pause_provider()."""

    paused_until: datetime | None
    disabled: bool
    pauses_in_window: int
    reason: str


async def pause_provider(
    conn: AsyncConnection,
    provider_key: str,
    reason_code: str,
    *,
    policy: ErrorPolicy,
    pause: timedelta | None,
    run_id: int | None = None,
    status_code: int | None = None,
    detail: Mapping[str, Any] | None = None,
) -> PauseResult:
    """Pause the provider and write a "pause" event and an alert. Disable it at the pause limit.

    pause None means "until the next day" (00:00 in America/Denver).
    The pause count includes each pause in the window after the last stop or disable of the provider.
    The function commits its own transaction.
    """
    async with conn.transaction():
        cur = conn.cursor(row_factory=dict_row)
        await cur.execute(
            """
            SELECT CASE WHEN %(next_day)s
                        THEN (date_trunc('day', now() AT TIME ZONE %(tz)s) + interval '1 day')
                             AT TIME ZONE %(tz)s
                        ELSE now() + %(pause)s END AS until
            """,
            {"next_day": pause is None, "tz": TIMEZONE, "pause": pause or timedelta(0)},
        )
        row = await cur.fetchone()
        assert row is not None
        until = row["until"]
        await cur.execute(
            """
            UPDATE jobs.provider
               SET paused_until = greatest(coalesce(paused_until, now()), %(until)s),
                   pause_reason = %(reason)s, updated_at = now()
             WHERE key = %(key)s
            RETURNING paused_until
            """,
            {
                "until": until,
                "reason": f"Paused by the error rule {reason_code} (HTTP {status_code or '-'}).",
                "key": provider_key,
            },
        )
        updated = await cur.fetchone()
        paused_until = updated["paused_until"] if updated else None
        await _event(
            conn,
            provider_key,
            "pause",
            reason_code,
            run_id=run_id,
            status_code=status_code,
            paused_until=paused_until,
            detail=detail,
        )
        await cur.execute(
            """
            SELECT count(*) AS n FROM jobs.provider_event
             WHERE provider_key = %(key)s AND kind = 'pause'
               AND at > greatest(now() - %(window)s,
                                 coalesce((SELECT max(at) FROM jobs.provider_event
                                            WHERE provider_key = %(key)s AND kind IN ('stop', 'disable')),
                                          '-infinity'::timestamptz))
            """,
            {"key": provider_key, "window": policy.pause_window},
        )
        count_row = await cur.fetchone()
        pauses = int(count_row["n"]) if count_row else 1
        disabled = pauses >= policy.pauses_to_disable
        days = policy.pause_window.days
        until_text = paused_until.isoformat(timespec="minutes") if paused_until else "unknown"
        if disabled:
            reason = (
                f"Disabled: {pauses} pauses in {days} days (last rule {reason_code}). "
                "The owner enables the provider again."
            )
            await conn.execute(
                "UPDATE jobs.provider SET enabled = false, pause_reason = %s, updated_at = now() "
                "WHERE key = %s",
                (reason, provider_key),
            )
            event_id = await _event(
                conn, provider_key, "disable", "pause_limit", run_id=run_id, detail={"pauses": pauses}
            )
            await alert(
                conn,
                "provider.disabled",
                "alert",
                f"Provider {provider_key} is disabled after {pauses} pauses in {days} days",
                f"The error rules paused the provider {provider_key} {pauses} times in {days} days. "
                f"The last rule was {reason_code}. The worker disabled the provider. Find the cause. "
                f"Then enable the provider again on the Jobs page. Runbook: {RUNBOOK}.",
                {"provider": provider_key, "event_id": event_id, "run_id": run_id},
            )
        else:
            reason = f"Paused until {until_text} by the error rule {reason_code}."
            next_day = pause is None
            await alert(
                conn,
                "provider.paused",
                "alert" if next_day else "warning",
                f"Provider {provider_key} is paused until {until_text}",
                f"The error rule {reason_code} paused the provider {provider_key} until {until_text}. "
                f"This is pause {pauses} of {policy.pauses_to_disable} in {days} days. "
                "The provider starts again by itself after the pause.",
                {"provider": provider_key, "run_id": run_id, "reason": reason_code, "until": until_text},
            )
    log.warning(
        "The worker paused the provider %s until %s (rule %s, pause %s in the window, disabled %s).",
        provider_key,
        paused_until.isoformat() if paused_until else "unknown",
        reason_code,
        pauses,
        disabled,
    )
    return PauseResult(paused_until=paused_until, disabled=disabled, pauses_in_window=pauses, reason=reason)


async def disable_all_providers(conn: AsyncConnection, reason_code: str, reason: str) -> list[str]:
    """Disable each enabled provider (check E-5). Return the keys of the providers that this call disabled.

    The function also writes one "disable" event with no provider. That event marks the time of the action.
    The function commits its own transaction.
    """
    async with conn.transaction():
        cur = await conn.execute(
            """
            UPDATE jobs.provider SET enabled = false, pause_reason = %s, updated_at = now()
             WHERE enabled
            RETURNING key
            """,
            (reason[:500],),
        )
        keys = sorted(str(r[0]) for r in await cur.fetchall())
        await _event(conn, None, "disable", reason_code, detail={"providers": keys})
        for key in keys:
            await _event(conn, key, "disable", reason_code)
    if keys:
        log.error("The worker disabled all providers (%s): %s.", reason_code, ", ".join(keys))
    return keys


# ------------------------------------------------------------------------------------------ run guard


@dataclass
class RunGuard:
    """The error rules of one run of one provider. GatedHttp calls it after each attempt."""

    pool: AsyncConnectionPool
    provider_key: str
    run_id: int | None
    policy: ErrorPolicy
    state: RunErrorState = field(default_factory=RunErrorState)

    async def _pause(self, decision: Decision, status_code: int | None) -> SendRefused:
        async with self.pool.connection() as conn:
            result = await pause_provider(
                conn,
                self.provider_key,
                decision.reason_code,
                policy=self.policy,
                pause=decision.pause,
                run_id=self.run_id,
                status_code=status_code,
                detail={
                    "attempts": self.state.attempts,
                    "failures": self.state.failures,
                    "in_sequence": self.state.in_sequence,
                },
            )
        if result.disabled:
            return ProviderStopped(self.provider_key, result.reason, "pause_limit")
        if decision.reason_code == RATE_LIMIT:
            return ProviderBlocked(self.provider_key, result.reason)
        return ProviderErrorPause(self.provider_key, result.reason)

    async def on_response(
        self,
        status_code: int,
        headers: Mapping[str, str],
        attempt: int,
        *,
        method: str,
        url: str,
        params: Any = None,
    ) -> float | None:
        """Apply the rules to one response. Return the wait before a retry, or None to return the response.

        Raise ProviderStopped, ProviderBlocked, ProviderErrorPause or RunStopped.
        """
        category = status_category(status_code)
        decision = decide(
            self.policy,
            self.state,
            category,
            attempt=attempt,
            retry_after_s=retry_after_seconds(headers),
        )
        if decision.action == STOP:
            async with self.pool.connection() as conn:
                reason = await stop_provider(
                    conn, self.provider_key, decision.reason_code, run_id=self.run_id, status_code=status_code
                )
            raise ProviderStopped(self.provider_key, reason, decision.reason_code)
        if decision.action == PAUSE:
            raise await self._pause(decision, status_code)
        if category == BAD_REQUEST:
            await self._record_bad_request(status_code, method, url, params)
        if decision.action == STOP_RUN:
            await self._stop_run(status_code)
        if decision.action == RETRY:
            log.warning(
                "The provider %s answered with HTTP %s. Retry %s after %.0f s.",
                self.provider_key,
                status_code,
                attempt + 1,
                decision.delay_s,
            )
            return decision.delay_s
        return None

    async def on_network_error(self, exc: BaseException, attempt: int) -> float | None:
        """Apply the rules to a timeout or a network error. Return the wait before a retry, or None.

        None means: raise the error again. Raise ProviderErrorPause or ProviderStopped at a failure rule.
        """
        decision = decide(self.policy, self.state, NETWORK, attempt=attempt)
        if decision.action == PAUSE:
            raise await self._pause(decision, None)
        if decision.action == RETRY:
            log.warning(
                "The request of the provider %s failed (%s). Retry %s after %.0f s.",
                self.provider_key,
                type(exc).__name__,
                attempt + 1,
                decision.delay_s,
            )
            return decision.delay_s
        return None

    async def note_failure(self, reason_code: str, detail: Mapping[str, Any] | None = None) -> None:
        """Count one failure that the connector found in a valid response, for example an empty part.

        A schema failure also writes an alert at once. Raise ProviderErrorPause at a failure rule.
        """
        self.state.record_reported_failure()
        async with self.pool.connection() as conn, conn.transaction():
            event_id = await _event(
                conn, self.provider_key, "failure", reason_code, run_id=self.run_id, detail=detail
            )
            if reason_code == "schema_failure":
                await alert(
                    conn,
                    "provider.schema_failure",
                    "alert",
                    f"Provider {self.provider_key}: a response failed the schema check",
                    f"A response of the provider {self.provider_key} in run {self.run_id} failed the schema "
                    "check. The run writes no canonical row. Compare the response structure with "
                    "docs/rebuild/research/realtyapi-structure.md.",
                    {"provider": self.provider_key, "event_id": event_id, "run_id": self.run_id},
                )
        log.warning(
            "The provider %s gave a failure in run %s: %s.", self.provider_key, self.run_id, reason_code
        )
        rule = self.state.failure_rule_hit(self.policy)
        if rule is not None:
            raise await self._pause(Decision(PAUSE, reason_code=f"failures_{rule}"), None)

    async def _record_bad_request(self, status_code: int, method: str, url: str, params: Any) -> None:
        detail = {"method": method, "path": url_path(url), "params": safe_params(params)}
        async with self.pool.connection() as conn:
            await _event(
                conn,
                self.provider_key,
                "bad_request",
                "bad_request",
                run_id=self.run_id,
                status_code=status_code,
                detail=detail,
            )
        log.warning(
            "The provider %s answered with HTTP %s (%s %s). No retry. Bad requests in this run: %s.",
            self.provider_key,
            status_code,
            method,
            detail["path"],
            self.state.bad_requests,
        )

    async def _stop_run(self, status_code: int) -> None:
        limit = self.policy.bad_request_run_limit
        text = (
            f"The run got {self.state.bad_requests} responses with HTTP 400 or 404. "
            f"The limit is {limit}. The run stops and keeps no data."
        )
        async with self.pool.connection() as conn, conn.transaction():
            event_id = await _event(
                conn,
                self.provider_key,
                "run_stop",
                "bad_request_limit",
                run_id=self.run_id,
                status_code=status_code,
                detail={"bad_requests": self.state.bad_requests},
            )
            await alert(
                conn,
                "provider.run_stopped",
                "alert",
                f"A run of provider {self.provider_key} stopped after {limit} bad requests",
                text + " The parameters are in jobs.provider_event.",
                {"provider": self.provider_key, "event_id": event_id, "run_id": self.run_id},
            )
        raise RunStopped(text)
