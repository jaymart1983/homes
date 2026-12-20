"""The email step of the worker: send the notification email rows of ops.outbox (AIR-PLAN section 3.6).

scout.jobs.extensions calls tick(pool, app, egress) in each maintenance step of the worker. One tick:
1. Ends each due mail row of scout.notify that is older than 24 hours ("dead").
2. Holds the rows when the sender has no settings (token, account, sender address) or no egress client.
   The worker logs this one time.
3. Holds the rows when the provider cloudflare-email cannot send (global pause, row off, pause). Such a tick
   sends no request and writes no ledger row (check E-10).
4. Claims up to MAX_SEND_PER_TICK due rows with a lease. For each row, it reads the address from
   ops.user_contact and sends one plain text email through scout.egress.cf_email.

Results: "sent", a retry with back-off ("failed"), or "dead" (a permanent refusal, no address, too many
attempts). HTTP 429 pauses the provider. HTTP 401 or 403 stops the tick: the token or the account is at fault.
No log line holds an address, a token or a message text.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from scout.core import links
from scout.egress import cf_email
from scout.egress.allowlist import EgressDenied
from scout.egress.http import EgressNetworkError
from scout.ingest.provider_state import SendRefused, check_can_send, record_block, record_success
from scout.notify import MAIL_SOURCE

log = logging.getLogger("scout.notify")

MAX_SEND_PER_TICK = 20
CLAIM_LEASE = timedelta(minutes=10)
MAX_AGE = timedelta(hours=24)
MAX_ATTEMPTS = 8
BACKOFF_BASE = timedelta(minutes=1)
BACKOFF_MAX = timedelta(hours=1)
ORIGIN_ENV = "SCOUT_PUBLIC_ORIGIN"


@dataclass
class EmailResult:
    """Result of one email tick."""

    sent: int = 0
    failed: int = 0
    dead: int = 0
    waiting: str | None = None


def backoff(attempts: int) -> timedelta:
    return min(BACKOFF_MAX, BACKOFF_BASE * (2 ** max(0, attempts - 1)))


def email_text(payload: Mapping[str, Any], origin: str) -> tuple[str, str]:
    """Return the subject and the plain text of one notification email."""
    subject = str(payload.get("subject") or "Scout Guide")
    body = str(payload.get("body") or "").strip()
    link = str(payload.get("link") or "/")
    if not link.startswith("/") or link.startswith("//"):
        link = "/"
    url = links.clean_origin(origin) + link
    text = f"{body}\n\nOpen in Scout: {url}\n" if body else f"Open in Scout: {url}\n"
    return subject, text


async def end_old(conn: AsyncConnection) -> int:
    """End each due notification email that is older than MAX_AGE. Return the count."""
    cur = await conn.execute(
        """
        UPDATE ops.outbox
           SET state = 'dead', last_error = 'The email is older than 24 hours.'
         WHERE channel = 'mail' AND payload->>'source' = %s AND state IN ('pending', 'failed')
           AND next_attempt_at <= now() AND now() - created_at > %s
        """,
        (MAIL_SOURCE, MAX_AGE),
    )
    return max(cur.rowcount, 0)


async def _claim(conn: AsyncConnection, limit: int) -> list[dict[str, Any]]:
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        """
        UPDATE ops.outbox o
           SET next_attempt_at = now() + %(lease)s
         WHERE o.id IN (SELECT x.id FROM ops.outbox x
                         WHERE x.channel = 'mail' AND x.payload->>'source' = %(source)s
                           AND x.state IN ('pending', 'failed') AND x.next_attempt_at <= now()
                         ORDER BY x.id
                         LIMIT %(limit)s
                           FOR UPDATE SKIP LOCKED)
        RETURNING o.id, o.user_id, o.payload, o.attempts
        """,
        {"lease": CLAIM_LEASE, "source": MAIL_SOURCE, "limit": limit},
    )
    return sorted(await cur.fetchall(), key=lambda r: r["id"])


async def _finish(
    conn: AsyncConnection,
    row_id: int,
    state: str,
    *,
    attempts: int,
    error: str | None = None,
    retry_in: timedelta | None = None,
) -> None:
    await conn.execute(
        """
        UPDATE ops.outbox
           SET state = %(state)s, attempts = %(attempts)s, last_error = %(error)s,
               sent_at = CASE WHEN %(state)s = 'sent' THEN now() ELSE sent_at END,
               next_attempt_at = CASE WHEN %(retry)s::interval IS NULL THEN next_attempt_at
                                      ELSE now() + %(retry)s::interval END
         WHERE id = %(id)s
        """,
        {"state": state, "attempts": attempts, "error": error, "retry": retry_in, "id": row_id},
    )


async def _release(conn: AsyncConnection, row_ids: list[int], wait: timedelta = CLAIM_LEASE) -> None:
    """Give claimed rows back with no attempt counted."""
    if row_ids:
        await conn.execute(
            "UPDATE ops.outbox SET next_attempt_at = now() + %s WHERE id = ANY(%s)", (wait, row_ids)
        )


async def _retry_or_dead(
    conn: AsyncConnection, row_id: int, attempts: int, error: str, wait: timedelta | None = None
) -> str:
    if attempts >= MAX_ATTEMPTS:
        await _finish(conn, row_id, "dead", attempts=attempts, error=error)
        return "dead"
    await _finish(conn, row_id, "failed", attempts=attempts, error=error, retry_in=wait or backoff(attempts))
    return "failed"


async def _address(conn: AsyncConnection, user_id: int | None) -> str | None:
    if user_id is None:
        return None
    cur = await conn.execute(
        "SELECT email FROM ops.user_contact WHERE user_id = %s AND notify_email AND email IS NOT NULL",
        (user_id,),
    )
    row = await cur.fetchone()
    return str(row[0]) if row else None


async def send_pending(
    pool: AsyncConnectionPool,
    egress: Any,
    config: cf_email.CfEmailConfig | None,
    *,
    origin: str | None = None,
    limit: int = MAX_SEND_PER_TICK,
) -> EmailResult:
    """Send the due notification emails. See the module text for the rules."""
    result = EmailResult()
    async with pool.connection() as conn:
        result.dead += await end_old(conn)
        if config is None:
            result.waiting = "no email settings"
            return result
        if egress is None:
            result.waiting = "no egress client"
            return result
        try:
            await check_can_send(conn, cf_email.PROVIDER_KEY)
        except SendRefused as exc:
            result.waiting = exc.reason
            return result
        rows = await _claim(conn, limit)
        origin = origin if origin is not None else os.environ.get(ORIGIN_ENV)
        for index, row in enumerate(rows):
            outcome = await _send_one(conn, egress, config, row, origin or "")
            if outcome in ("stop", "blocked"):
                rest = rows[index:] if outcome == "stop" else rows[index + 1 :]
                await _release(conn, [r["id"] for r in rest])
                if outcome == "blocked":
                    result.failed += 1
                result.waiting = "The provider cloudflare-email stopped during the tick."
                break
            setattr(result, outcome, getattr(result, outcome) + 1)
    return result


async def _send_one(
    conn: AsyncConnection, egress: Any, config: cf_email.CfEmailConfig, row: Mapping[str, Any], origin: str
) -> str:
    """Send one row. Return "sent", "failed", "dead", "blocked" or "stop"."""
    from scout.notify.welcome import render_welcome_email

    row_id = int(row["id"])
    attempts = int(row["attempts"]) + 1
    payload = row["payload"] if isinstance(row["payload"], dict) else {}
    kind = str(payload.get("kind") or "")
    html_body: str | None = None
    if kind == "welcome":
        to = str(payload.get("to_email") or "").strip() or await _address(conn, row["user_id"])
        if not to:
            await _finish(
                conn, row_id, "dead", attempts=attempts - 1, error="The person has no email address."
            )
            return "dead"
        subject, text, html_body = render_welcome_email(
            origin=origin,
            email=to,
            display_name=payload.get("display_name"),
            invited_by=payload.get("invited_by"),
            app_name=str(payload.get("app_name") or os.environ.get("SCOUT_APP_NAME") or "Scout Guide"),
        )
    else:
        to = await _address(conn, row["user_id"])
        if to is None:
            await _finish(
                conn, row_id, "dead", attempts=attempts - 1, error="The person has no email address."
            )
            return "dead"
        subject, text = email_text(payload, origin)
        raw_html = payload.get("html")
        if isinstance(raw_html, str) and raw_html.strip():
            html_body = raw_html
    try:
        await cf_email.send_email(
            egress,
            token=config.token,
            account_id=config.account_id,
            sender=config.sender,
            to=to,
            subject=subject,
            text=text,
            html=html_body,
        )
    except ValueError as exc:
        if isinstance(exc, cf_email.CfEmailConfigError):
            raise
        await _finish(conn, row_id, "dead", attempts=attempts, error="The email address is not valid.")
        return "dead"
    except cf_email.CfEmailError as exc:
        error = str(exc)
        if exc.kind == "permanent":
            await _finish(conn, row_id, "dead", attempts=attempts, error=error)
            return "dead"
        if exc.kind == "throttled":
            state = await record_block(conn, cf_email.PROVIDER_KEY, exc.status, exc.retry_after)
            wait = (state.paused_until - state.now) if state.paused_until else backoff(attempts)
            outcome = await _retry_or_dead(conn, row_id, attempts, error, wait)
            return "blocked" if outcome == "failed" else outcome
        if exc.kind == "auth":
            log.error("%s Check the token and the Email Sending setup of the account.", error)
            outcome = await _retry_or_dead(conn, row_id, attempts, error)
            return "blocked" if outcome == "failed" else outcome
        return await _retry_or_dead(conn, row_id, attempts, error)
    except EgressDenied:
        log.error("The egress client refused the Cloudflare email host. Check the row cloudflare-email.")
        await _finish(conn, row_id, "dead", attempts=attempts, error="The egress client refused the host.")
        return "dead"
    except SendRefused:
        return "stop"
    except EgressNetworkError as exc:
        return await _retry_or_dead(conn, row_id, attempts, f"Network error: {type(exc).__name__}.")
    await _finish(conn, row_id, "sent", attempts=attempts)
    await record_success(conn, cf_email.PROVIDER_KEY)
    return "sent"


@dataclass
class EmailTick:
    """The email step. It loads the settings one time and logs a missing setting one time."""

    env: Mapping[str, str] | None = None
    _config: cf_email.CfEmailConfig | None = None
    _loaded: bool = False
    _warned: bool = False

    def config(self) -> cf_email.CfEmailConfig | None:
        if not self._loaded:
            self._loaded = True
            try:
                self._config = cf_email.load_config(self.env)
            except cf_email.CfEmailConfigError as exc:
                log.error("The worker sends no notification email. %s", exc)
                self._config = None
        return self._config

    async def __call__(self, pool: AsyncConnectionPool, egress: Any) -> EmailResult:
        config = self.config()
        if config is None and not self._warned:
            self._warned = True
            log.warning(
                "The Cloudflare email settings are not complete. The worker holds the notification emails. "
                "Set %s, %s and %s.",
                cf_email.TOKEN_FILE_ENV,
                cf_email.ACCOUNT_ENV,
                cf_email.FROM_ENV,
            )
        env = os.environ if self.env is None else self.env
        return await send_pending(pool, egress, config, origin=env.get(ORIGIN_ENV))


_TICK = EmailTick()


async def tick(pool: AsyncConnectionPool, app: Any, egress: Any) -> EmailResult:
    """The maintenance tick of the worker (scout.jobs.extensions)."""
    return await _TICK(pool, egress)
