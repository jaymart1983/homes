"""The egress HTTP client (work package L3). It is the only code that sends an outbound HTTP request.

Sources: PLAN.md sections 6.1 to 6.3, subsystem-listings.md sections 6.4 and 6.6,
subsystem-property-context.md section 7 (path prefixes).

Checks before each request, in this order. A refused request does not leave the process,
and no DNS query occurs:
1. The URL is https, with no user name, no password and no port other than 443.
2. The host is not on the deny list in code (deny.py). No setting can change this check.
3. The host is a name, not an IP address.
4. The container is not "app". The app allowlist is empty (PLAN.md section 6.1).
5. The global pause is off. The provider row exists, is enabled and is not paused.
6. The host is one of the hosts of the provider row (exact name, no subdomain match).
7. The path starts with an allowed prefix of the provider row, when the row has prefixes.
   A path with a dot segment, an encoded slash, an encoded dot or a backslash is refused.
8. A provider of class "photo" needs a signed URL (the query values e and s).
9. Only a provider of class "unblocker_api" can get a portal URL, and only in the request body.
   The client refuses a portal host name in the query string for each other class.
10. The caller sends no Cookie header. The client stores no cookie and follows no redirect.
11. A provider of class "relay_only" sends only through the relay Worker (relay.py). The client refuses
    the request when the relay switch is off, or when the host is a direct host of the relay settings.

The money guard: refuse_paid_without_run(). The budget layer of the worker (scout.jobs.run_budget)
calls it for each request with no run id, because such a request gets no credit reservation.
A provider is paid when its jobs.provider row has billing settings or its key starts with "realtyapi-".
The guard writes a "budget" row and raises BudgetExceeded (limit "no_run"). One request is exempt:
the free GET https://redfin.realtyapi.io/openapi.json (FREE_REQUESTS). The guard is not in the admit
step, because a BudgetedClient can reserve credits for a request with no run id.

The per-host gap: a Postgres advisory lock for each host serializes the gap check in jobs.egress_host.
Under the lock, the client reads the next free time of the host. When the time has come, it sets the
next free time, writes the "sent" row, commits and sends at once.
Else it releases the lock, waits and tries again. All worker processes thus keep the gap for each host.

Two gap modes:
1. Class licensed_api (HOLD_CLASSES): one request at a time (subsystem-listings.md section 5.5).
   At admit, the next free time is now + timeout + gap + HOLD_MARGIN_S. This holds the host while the
   request is in flight. After the response, the next free time is the end of the response + the gap.
   A crash frees the host when the hold time ends.
2. Each other class: the gap is between the request starts. The next free time is now + gap at admit.
   After the response, it moves to at least the end of the response + the gap. Two requests to one host
   can overlap when a response takes longer than the gap.
A request that waits for a held host checks the host again each HOLD_POLL_S seconds.

The ledger: the client writes one jobs.request_log row for each request that it sends or refuses.
It writes the row of a sent request with outcome "sent" before the request leaves. After the response,
it changes the row to ok, http_error, network_error or timeout. The ledger stores the host, never the
path, the query or a header. No log line of this module holds a URL, a header or a body.

The budget (budget.py) is a separate layer: GatedHttp -> BudgetedClient -> EgressHttpClient.
SDK adapters (sdk.py) call EgressHttpClient.exchange(), or GuardedExchange.exchange() for a paid provider.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import logging
import os
import re
import time
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from http.cookiejar import CookieJar, DefaultCookiePolicy
from pathlib import Path
from typing import Any

import httpx
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from scout.egress.allowlist import EgressDenied
from scout.egress.budget import BudgetExceeded
from scout.egress.deny import is_egress_denied_host, portal_hosts_in_text
from scout.egress.relay import RelayTransport
from scout.ingest.provider_state import (
    GlobalPauseOn,
    ProviderDisabled,
    ProviderPaused,
    SendRefused,
    read_global_pause,
)

log = logging.getLogger("scout.egress")


class _NoUrlFilter(logging.Filter):
    """Filter of the httpx and httpcore loggers.

    httpx writes the full URL at level INFO, and a URL can hold a key in the query string.
    The filter drops each record below WARNING. It removes the query string from each other record.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if record.levelno < logging.WARNING:
            return False
        record.msg = _QUERY_RE.sub("?[removed]", record.getMessage())
        record.args = ()
        return True


_QUERY_RE = re.compile(r"\?[^\s\"']*")
for _name in ("httpx", "httpcore"):
    _logger = logging.getLogger(_name)
    _logger.setLevel(logging.WARNING)
    _logger.addFilter(_NoUrlFilter())

CONTAINERS = frozenset({"worker", "app", "mail"})
METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"})
EGRESS_CLASSES = frozenset(
    {"direct", "licensed_api", "open_data", "photo", "push", "mail", "unblocker_api", "relay_only"}
)
# Namespace of the per-host advisory lock (pg_advisory_xact_lock(namespace, hashtext(host))).
# The text "SCEG" in ASCII. The run lock of scout/scout/ingest/runner.py uses an other namespace.
GAP_LOCK_NS = 0x53434547
DEFAULT_TIMEOUT_S = 30.0
DEFAULT_MAX_BYTES = 32 * 1024 * 1024
DEFAULT_DOWNLOAD_MAX_BYTES = 4 * 1024 * 1024 * 1024
DEFAULT_DOWNLOAD_TIMEOUT_S = 3600.0
# A request waits for its gap slot at most this long. A longer queue refuses the request.
DEFAULT_MAX_GAP_WAIT_S = 300.0
# Egress classes that send one request at a time to a host. The host stays held while a request is in flight.
HOLD_CLASSES = frozenset({"licensed_api"})
# The hold of a host lasts timeout + gap + this margin. The margin covers the ledger write after a timeout.
HOLD_MARGIN_S = 5.0
# A request that waits for a held host checks the host again after this many seconds.
HOLD_POLL_S = 0.25
# Key prefix of the paid RealtyAPI providers. Keep it equal to scout.jobs.usage.PAID_PREFIX.
PAID_KEY_PREFIX = "realtyapi-"
# Requests with no credit cost: (provider key, host, path). Only GET with no query and the default port.
# Keep this set equal to scout.jobs.run_budget.FREE_REQUESTS.
FREE_REQUESTS = frozenset({("realtyapi-redfin", "redfin.realtyapi.io", "/openapi.json")})
USER_AGENT = "ScoutGuide/2 (personal use)"
_HOST_MAX = 253
#: Hosts that get an HTTP/2 connection (work package M8b). The provider row apns names these hosts.
HTTP2_HOSTS = ("api.push.apple.com", "api.sandbox.push.apple.com")
_BAD_PATH_PARTS = ("%2e", "%2f", "%5c", "\\")
_HOP_HEADERS = frozenset({"cookie", "cookie2", "proxy-authorization", "proxy-connection"})


class EgressNetworkError(RuntimeError):
    """The request left, but no complete response arrived. The ledger row has outcome network_error."""


class EgressTimeout(EgressNetworkError):
    """The request left, but the response did not arrive in time. The ledger row has outcome timeout."""


class EgressResponseTooLarge(EgressNetworkError):
    """The response body is larger than the limit. The client stopped the read."""


class EgressBusy(SendRefused):
    """The gap queue of the host is longer than the wait limit. The request did not leave."""

    outcome = "paused"


@dataclass(frozen=True)
class ProviderRule:
    """The egress columns of one jobs.provider row."""

    key: str
    enabled: bool
    egress_class: str
    hosts: tuple[str, ...]
    path_prefixes: tuple[str, ...]
    min_gap_ms: int
    paused_until: Any
    pause_reason: str | None
    paused: bool


@dataclass(frozen=True)
class RawResult:
    """The response of one request: status, headers and the body bytes as they arrived (not decoded)."""

    status_code: int
    headers: list[tuple[str, str]]
    raw: bytes
    http_version: str

    def to_httpx(self, request: httpx.Request | None = None) -> httpx.Response:
        """Return an httpx response. The response decodes the body (for example gzip) when it is read."""
        return httpx.Response(
            self.status_code,
            headers=self.headers,
            stream=httpx.ByteStream(self.raw),
            request=request,
            extensions={"http_version": self.http_version.encode("ascii", "replace")},
        )

    def decoded_body(self) -> bytes:
        """Return the body after the content decoding of the Content-Encoding header."""
        return self.to_httpx().read()


@dataclass(frozen=True)
class DownloadResult:
    """Result of download()."""

    status_code: int
    path: Path | None
    bytes: int
    sha256: str | None


class _Refusal(Exception):
    """Internal: one check refused the request. outcome is "denied" or "paused"."""

    def __init__(self, outcome: str, reason: str, error: Exception) -> None:
        super().__init__(reason)
        self.outcome = outcome
        self.error = error


def _denied(reason: str) -> _Refusal:
    return _Refusal("denied", reason, EgressDenied(reason))


# ---------------------------------------------------------------- pure checks


def normalize_host(host: str) -> str:
    """Return the host in lower case with no trailing dot."""
    return host.strip().lower().rstrip(".")


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return True


def raw_path(url: httpx.URL) -> str:
    """Return the path of the URL as it goes on the wire, with no query."""
    return url.raw_path.split(b"?", 1)[0].decode("ascii", "replace")


def check_url(url: httpx.URL, *, container: str) -> str:
    """Run the checks that need no database (checks 1 to 4). Return the normalized host.

    Raise _Refusal on a refusal.
    """
    host = normalize_host(url.host or "")
    if not host:
        raise _denied("The URL has no host. The request did not leave.")
    if is_egress_denied_host(host):
        raise _denied(f"The host {host} is on the deny list in code. The request did not leave.")
    if url.scheme != "https":
        raise _denied(f"The egress client sends https requests only. The host is {host}.")
    if url.userinfo:
        raise _denied(f"The URL for {host} has a user name or a password. The request did not leave.")
    if url.port not in (None, 443):
        raise _denied(f"The URL for {host} has the port {url.port}. Only port 443 is permitted.")
    if _is_ip_literal(host):
        raise _denied(f"The host {host} is an IP address. The allowlist holds host names only.")
    if len(host) > _HOST_MAX:
        raise _denied("The host name is too long. The request did not leave.")
    if container == "app":
        raise _denied(f"The app container has an empty allowlist. The request to {host} did not leave.")
    return host


def path_is_clean(path: str) -> bool:
    """Return False for a path with a dot segment, an encoded slash, an encoded dot or a backslash."""
    if not path.startswith("/"):
        return False
    lower = path.lower()
    if any(part in lower for part in _BAD_PATH_PARTS):
        return False
    return all(segment not in (".", "..") for segment in path.split("/"))


def prefixes_for_host(prefixes: Sequence[str], host: str) -> list[str]:
    """Return the path prefixes of the provider row that apply to the host.

    An entry "/p/" applies to each host. An entry "host/p/" applies to that host only.
    """
    found: list[str] = []
    for entry in prefixes:
        if entry.startswith("/"):
            found.append(entry)
            continue
        name, sep, rest = entry.partition("/")
        if sep and normalize_host(name) == host:
            found.append("/" + rest)
    return found


def path_allowed(prefixes: Sequence[str], host: str, path: str) -> bool:
    """Return True when the path passes the path-prefix list of the provider row for this host.

    An empty list allows each clean path. A non-empty list with no entry for the host refuses each path.
    """
    if not path_is_clean(path):
        return False
    if not prefixes:
        return True
    return any(path.startswith(prefix) for prefix in prefixes_for_host(prefixes, host))


def check_rule(rule: ProviderRule, url: httpx.URL, host: str, *, relayed: bool = False) -> None:
    """Run the checks of the provider row (checks 6 to 9 and 11). Raise _Refusal on a refusal.

    relayed: True when the transport of the client sends a request for this host through the relay Worker.
    The default is False, so a caller that does not know the route refuses a relay_only provider.
    """
    if rule.egress_class not in EGRESS_CLASSES:
        raise _denied(f"The provider {rule.key} has the unknown egress class {rule.egress_class!r}.")
    if rule.egress_class == "relay_only" and not relayed:
        raise _denied(
            f"The provider {rule.key} has the egress class relay_only. The request to {host} has no relay "
            "route, because the relay switch is off or the host is a direct host. The request did not leave."
        )
    if host not in {normalize_host(h) for h in rule.hosts}:
        raise _denied(f"The host {host} is not in the allowlist of the provider {rule.key}.")
    if not path_allowed(rule.path_prefixes, host, raw_path(url)):
        raise _denied(
            f"The path of the request to {host} is not in the path-prefix list of the provider {rule.key}."
        )
    query = url.query.decode("ascii", "replace")
    if rule.egress_class == "photo":
        names = {part.split("=", 1)[0] for part in query.split("&") if "=" in part and part.split("=", 1)[1]}
        if not {"e", "s"} <= names:
            raise _denied(f"The provider {rule.key} sends signed photo URLs only. The URL has no signature.")
    if rule.egress_class != "unblocker_api" and portal_hosts_in_text(query):
        raise _denied(
            f"The query string of the request to {host} holds a portal host name. The request did not leave."
        )


def is_free_request(method: str, url: httpx.URL, provider_key: str) -> bool:
    """Return True for a request in FREE_REQUESTS.

    The check is exact: method, scheme, host, port, path and query.
    """
    if method.upper() != "GET" or url.scheme != "https" or url.port not in (None, 443):
        return False
    if url.query or url.fragment:
        return False
    return (provider_key, normalize_host(url.host or ""), raw_path(url)) in FREE_REQUESTS


def check_run(provider_key: str, paid: bool, url: httpx.URL, method: str, run_id: int | None) -> None:
    """Refuse a request with no run id to a paid provider (the money guard). Raise _Refusal on a refusal."""
    if run_id is not None or not paid or is_free_request(method, url, provider_key):
        return
    reason = (
        f"The provider {provider_key} is paid. A paid provider sends only in a run with a budget. "
        "The request has no run id and did not leave."
    )
    raise _Refusal("budget", reason, BudgetExceeded(provider_key, "no_run", reason))


def _check_headers(headers: httpx.Headers, host: str) -> None:
    for name in headers:
        if name.lower() in _HOP_HEADERS:
            raise _denied(f"The request to {host} has the header {name}. The egress client sends no cookie.")


def _cookie_jar() -> CookieJar:
    """Return a cookie jar that stores no cookie."""
    return CookieJar(policy=DefaultCookiePolicy(allowed_domains=[]))


# ---------------------------------------------------------------- database steps


_RULE_SQL = """
SELECT key, enabled, egress_class, hosts, path_prefixes, min_gap_ms, paused_until, pause_reason,
       coalesce(paused_until > now(), false) AS paused
  FROM jobs.provider WHERE key = %s
"""

# A provider is paid when its row has billing settings or its key has the paid prefix.
_PAID_SQL = """
SELECT billing_mode <> 'free' OR credit_price_usd IS NOT NULL OR monthly_cap_usd IS NOT NULL
       OR plan_fee_usd IS NOT NULL OR overage_price_usd IS NOT NULL OR cost_per_request_usd > 0
       OR starts_with(key, %s)
  FROM jobs.provider WHERE key = %s
"""


async def _read_rule(conn: AsyncConnection, key: str) -> ProviderRule | None:
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(_RULE_SQL, (key,))
    row = await cur.fetchone()
    if row is None:
        return None
    row["hosts"] = tuple(row["hosts"] or ())
    row["path_prefixes"] = tuple(row["path_prefixes"] or ())
    return ProviderRule(**row)


async def _write_refusal(
    pool: AsyncConnectionPool,
    *,
    container: str,
    provider_key: str | None,
    run_id: int | None,
    host: str,
    method: str,
    outcome: str,
) -> None:
    """Write one ledger row for a refused request, in its own transaction."""
    try:
        async with pool.connection() as conn:
            await conn.execute(
                """
                INSERT INTO jobs.request_log (container, provider_key, run_id, host, method, outcome)
                VALUES (%(container)s,
                        (SELECT key FROM jobs.provider WHERE key = %(provider)s),
                        (SELECT id FROM jobs.run WHERE id = %(run)s),
                        %(host)s, %(method)s, %(outcome)s)
                """,
                {
                    "container": container,
                    "provider": provider_key,
                    "run": run_id,
                    "host": host[:_HOST_MAX] or "(none)",
                    "method": method if method in METHODS else "GET",
                    "outcome": outcome,
                },
            )
    except Exception:  # noqa: BLE001 - the refusal stays a refusal when the ledger write fails.
        log.exception("The egress client could not write the ledger row of a refused request to %s.", host)


@dataclass(frozen=True)
class _Slot:
    """The gap slot of one request. held_until is the hold time of a held host, else None."""

    log_id: int
    gap: float
    held_until: Any = None


@dataclass(frozen=True)
class _Wait:
    """The host is not free yet. in_flight is True when a request holds the host."""

    seconds: float
    in_flight: bool


async def _admit_once(
    conn: AsyncConnection,
    *,
    container: str,
    provider_key: str,
    run_id: int | None,
    host: str,
    url: httpx.URL,
    method: str,
    timeout_s: float,
    relayed: bool = False,
) -> _Slot | _Wait:
    """One try: check the switches and the provider row, then take the gap slot of the host.

    One transaction. The advisory lock of the host serializes this step for all processes.
    Return the slot when the gap has passed. The slot holds the id of the new "sent" row.
    Else return the wait. The caller sends the request at once after the commit.
    timeout_s is the timeout of the request. A held host stays held for timeout_s + gap + HOLD_MARGIN_S.
    relayed is True when the transport sends this host through the relay Worker (check 11).
    """
    async with conn.transaction():
        if await read_global_pause(conn):
            raise _Refusal(
                "paused",
                "The global pause is on.",
                GlobalPauseOn(provider_key, "The global pause is on. No provider sends a request."),
            )
        rule = await _read_rule(conn, provider_key)
        if rule is None:
            raise _denied(f"The provider {provider_key} does not exist in jobs.provider.")
        if not rule.enabled:
            reason = f"The provider {provider_key} is disabled."
            raise _Refusal("paused", reason, ProviderDisabled(provider_key, reason))
        if rule.paused:
            reason = f"The provider {provider_key} is paused until {rule.paused_until}."
            raise _Refusal("paused", reason, ProviderPaused(provider_key, reason))
        check_rule(rule, url, host, relayed=relayed)

        gap = max(0, rule.min_gap_ms) / 1000.0
        hold = rule.egress_class in HOLD_CLASSES
        await conn.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (GAP_LOCK_NS, host))
        cur = await conn.execute(
            """
            SELECT extract(epoch FROM (next_at - clock_timestamp()))::float8
              FROM jobs.egress_host WHERE host = %s
            """,
            (host,),
        )
        row = await cur.fetchone()
        if row is not None and row[0] > 0:
            wait = float(row[0])
            # After a response, the next free time is at most the gap away. A longer wait thus means
            # that a request holds the host.
            return _Wait(seconds=wait, in_flight=wait > gap + 0.05)
        busy_s = timeout_s + gap + HOLD_MARGIN_S if hold else gap
        cur = await conn.execute(
            """
            INSERT INTO jobs.egress_host (host, next_at)
            VALUES (%(host)s, clock_timestamp() + %(busy)s * interval '1 second')
            ON CONFLICT (host) DO UPDATE SET next_at = EXCLUDED.next_at, updated_at = now()
            RETURNING next_at
            """,
            {"host": host, "busy": busy_s},
        )
        next_row = await cur.fetchone()
        assert next_row is not None
        cur = await conn.execute(
            """
            INSERT INTO jobs.request_log (at, container, provider_key, run_id, host, method, outcome)
            VALUES (clock_timestamp(), %s, %s, (SELECT id FROM jobs.run WHERE id = %s), %s, %s, 'sent')
            RETURNING id
            """,
            (container, provider_key, run_id, host, method),
        )
        id_row = await cur.fetchone()
        assert id_row is not None
    return _Slot(log_id=int(id_row[0]), gap=gap, held_until=next_row[0] if hold else None)


async def _admit(
    pool: AsyncConnectionPool,
    *,
    provider_key: str,
    host: str,
    max_wait_s: float,
    **kwargs: Any,
) -> _Slot:
    """Wait for the gap of the host. Return the slot of the request.

    Each try checks the switches again, so a global pause during the wait stops the request.
    The wait releases the lock and the database connection. Raise _Refusal after max_wait_s.
    A gap wait that ends after max_wait_s refuses at once. A held host can become free early,
    so the request checks a held host again each HOLD_POLL_S seconds until max_wait_s.
    """
    deadline = time.monotonic() + max_wait_s
    while True:
        async with pool.connection() as conn:
            result = await _admit_once(conn, provider_key=provider_key, host=host, **kwargs)
        if isinstance(result, _Slot):
            return result
        remaining = deadline - time.monotonic()
        if remaining <= 0 or (not result.in_flight and result.seconds > remaining):
            reason = (
                f"The gap queue of the host {host} needs more than {max_wait_s:.0f} s. "
                "The request did not leave."
            )
            raise _Refusal("paused", reason, EgressBusy(provider_key, reason))
        if result.in_flight:
            await asyncio.sleep(min(result.seconds, HOLD_POLL_S, remaining))
        else:
            await asyncio.sleep(result.seconds)


async def _finish(
    pool: AsyncConnectionPool,
    slot: _Slot,
    host: str,
    *,
    outcome: str,
    status_code: int | None,
    nbytes: int,
    duration_ms: int,
) -> None:
    """Write the result to the "sent" row. Set the next free time of the host.

    A held host: the next free time is now + gap, when the hold of this request is still in the row.
    Else (no hold, or an other request took the host after the hold ended): at least now + gap.
    """
    try:
        async with pool.connection() as conn, conn.transaction():
            await conn.execute(
                """
                UPDATE jobs.request_log
                   SET outcome = %s, status_code = %s, bytes = %s, duration_ms = %s
                 WHERE id = %s
                """,
                (outcome, status_code, max(0, nbytes), max(0, duration_ms), slot.log_id),
            )
            await conn.execute(
                """
                UPDATE jobs.egress_host
                   SET next_at = CASE
                         WHEN next_at = %(held)s THEN clock_timestamp() + %(gap)s * interval '1 second'
                         ELSE greatest(next_at, clock_timestamp() + %(gap)s * interval '1 second')
                       END,
                       updated_at = now()
                 WHERE host = %(host)s
                """,
                {"held": slot.held_until, "gap": slot.gap, "host": host},
            )
    except Exception:  # noqa: BLE001 - the response is valid. The "sent" row stays as the record.
        log.exception("The egress client could not write the result of ledger row %s.", slot.log_id)


async def refuse_paid_without_run(
    pool: AsyncConnectionPool,
    method: str,
    url: str,
    *,
    provider_key: str,
    run_id: int | None,
    container: str = "worker",
) -> None:
    """The money guard. Refuse a request with no run id to a paid provider.

    Call it for each request that gets no credit reservation. The function writes one "budget" row and
    raises BudgetExceeded (limit "no_run") on a refusal. The free openapi.json request passes.
    An unknown provider passes here. The egress client refuses it later.
    """
    if run_id is not None:
        return
    parsed = httpx.URL(url)
    if is_free_request(method, parsed, provider_key):
        return
    async with pool.connection() as conn:
        cur = await conn.execute(_PAID_SQL, (PAID_KEY_PREFIX, provider_key))
        row = await cur.fetchone()
    try:
        check_run(provider_key, bool(row and row[0]), parsed, method, run_id)
    except _Refusal as refusal:
        await _write_refusal(
            pool,
            container=container,
            provider_key=provider_key,
            run_id=None,
            host=normalize_host(parsed.host or ""),
            method=method.upper(),
            outcome=refusal.outcome,
        )
        log.warning("Egress refusal (%s): %s", refusal.outcome, refusal)
        raise refusal.error from None


async def _one_chunk(data: bytes) -> AsyncIterator[bytes]:
    yield data


def _outcome(status_code: int) -> str:
    return "ok" if status_code < 400 else "http_error"


# ---------------------------------------------------------------- client


class EgressHttpClient:
    """The egress client of one process. It satisfies the EgressClient protocol of scout.ingest.gate.

    transport: tests give an httpx.MockTransport. Production uses the default transport, or a
    RelayTransport when the relay switch is on. Only a RelayTransport gives a relay route (check 11).
    """

    def __init__(
        self,
        pool: AsyncConnectionPool,
        *,
        container: str = "worker",
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        max_bytes: int = DEFAULT_MAX_BYTES,
        max_gap_wait_s: float = DEFAULT_MAX_GAP_WAIT_S,
    ) -> None:
        if container not in CONTAINERS:
            raise ValueError(f"The container {container!r} is not known.")
        self._pool = pool
        self._container = container
        self._timeout_s = timeout_s
        self._max_bytes = max_bytes
        self._max_gap_wait_s = max_gap_wait_s
        # Check 11: only a relay transport can send a request for a relay_only provider.
        self._relay = transport if isinstance(transport, RelayTransport) else None
        # M8b: APNs accepts HTTP/2 only. Each other host keeps HTTP/1.1. A test transport gets no mount.
        mounts: dict[str, httpx.AsyncBaseTransport] = {}
        if transport is None:
            mounts = {
                f"https://{host}": httpx.AsyncHTTPTransport(retries=0, http2=True) for host in HTTP2_HOSTS
            }
        self._http = httpx.AsyncClient(
            transport=transport or httpx.AsyncHTTPTransport(retries=0),
            mounts=mounts,
            trust_env=False,
            follow_redirects=False,
            cookies=httpx.Cookies(_cookie_jar()),
            timeout=httpx.Timeout(timeout_s),
        )

    @property
    def container(self) -> str:
        return self._container

    async def aclose(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> EgressHttpClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    # -- public API

    async def request(
        self,
        method: str,
        url: str,
        *,
        provider_key: str,
        run_id: int | None = None,
        params: Mapping[str, Any] | Sequence[tuple[str, Any]] | None = None,
        headers: Mapping[str, str] | Sequence[tuple[str, str]] | None = None,
        content: bytes | str | None = None,
        data: Mapping[str, Any] | None = None,
        json: Any = None,
        timeout_s: float | None = None,
        max_bytes: int | None = None,
    ) -> httpx.Response:
        """Send one request. Return the response with the body read.

        Raise EgressDenied, SendRefused, EgressNetworkError or EgressTimeout.
        An HTTP error status is not an exception. The caller reads status_code.
        """
        request = self._build(
            method, url, params=params, headers=headers, content=content, data=data, json=json
        )
        result = await self._send(request, provider_key, run_id, timeout_s, max_bytes)
        response = result.to_httpx(request)
        await response.aread()
        return response

    async def exchange(
        self,
        method: str,
        url: str,
        *,
        provider_key: str,
        run_id: int | None = None,
        headers: Sequence[tuple[str, str]] | None = None,
        content: bytes | None = None,
        timeout_s: float | None = None,
        max_bytes: int | None = None,
    ) -> RawResult:
        """Send one prepared request for an SDK adapter. Return the raw result (body not decoded)."""
        request = self._build(method, url, headers=headers, content=content)
        return await self._send(request, provider_key, run_id, timeout_s, max_bytes)

    async def get(self, url: str, **kwargs: Any) -> httpx.Response:
        return await self.request("GET", url, **kwargs)

    async def post(self, url: str, **kwargs: Any) -> httpx.Response:
        return await self.request("POST", url, **kwargs)

    async def download(
        self,
        url: str,
        dest: Path,
        *,
        provider_key: str,
        run_id: int | None = None,
        headers: Mapping[str, str] | None = None,
        timeout_s: float = DEFAULT_DOWNLOAD_TIMEOUT_S,
        max_bytes: int = DEFAULT_DOWNLOAD_MAX_BYTES,
    ) -> DownloadResult:
        """Stream a file to dest. Write dest only for a 2xx response.

        The function writes to "<dest>.part" first and renames the file at the end.
        For another status, it writes no file and returns path None.
        """
        request = self._build("GET", url, headers=headers)
        part = dest.with_name(dest.name + ".part")
        digest = hashlib.sha256()
        written = {"ok": False}

        async def sink(response: httpx.Response) -> int:
            if not 200 <= response.status_code < 300:
                await response.aread()
                return response.num_bytes_downloaded
            count = 0
            with part.open("wb") as handle:
                async for chunk in response.aiter_bytes():
                    count += len(chunk)
                    if max(count, response.num_bytes_downloaded) > max_bytes:
                        raise EgressResponseTooLarge(
                            f"The download is larger than {max_bytes} bytes. The client stopped the read."
                        )
                    digest.update(chunk)
                    handle.write(chunk)
            written["ok"] = True
            return max(count, response.num_bytes_downloaded)

        try:
            result = await self._send(request, provider_key, run_id, timeout_s, max_bytes, sink=sink)
        except BaseException:
            part.unlink(missing_ok=True)
            raise
        if not written["ok"]:
            return DownloadResult(result.status_code, None, len(result.raw), None)
        os.replace(part, dest)
        return DownloadResult(result.status_code, dest, dest.stat().st_size, digest.hexdigest())

    # -- internals

    def _build(
        self,
        method: str,
        url: str,
        *,
        params: Any = None,
        headers: Any = None,
        content: Any = None,
        data: Any = None,
        json: Any = None,
    ) -> httpx.Request:
        method = method.upper()
        if method not in METHODS:
            raise ValueError(f"The HTTP method {method!r} is not permitted.")
        request = httpx.Request(
            method, url, params=params, headers=headers, content=content, data=data, json=json
        )
        request.headers.setdefault("user-agent", USER_AGENT)
        return request

    async def _send(
        self,
        request: httpx.Request,
        provider_key: str,
        run_id: int | None,
        timeout_s: float | None,
        max_bytes: int | None,
        *,
        sink: Any = None,
    ) -> RawResult:
        method = request.method
        host = normalize_host(request.url.host or "")
        timeout = self._timeout_s if timeout_s is None else timeout_s
        try:
            host = check_url(request.url, container=self._container)
            _check_headers(request.headers, host)
            slot = await _admit(
                self._pool,
                container=self._container,
                provider_key=provider_key,
                run_id=run_id,
                host=host,
                url=request.url,
                method=method,
                timeout_s=timeout,
                max_wait_s=self._max_gap_wait_s,
                relayed=self._relay is not None and self._relay.relays_host(host),
            )
        except _Refusal as refusal:
            await _write_refusal(
                self._pool,
                container=self._container,
                provider_key=provider_key,
                run_id=run_id,
                host=host,
                method=method,
                outcome=refusal.outcome,
            )
            log.warning("Egress refusal (%s): %s", refusal.outcome, refusal)
            raise refusal.error from None

        limit = self._max_bytes if max_bytes is None else max_bytes
        started = time.monotonic()
        status_code: int | None = None
        nbytes = 0
        try:
            async with asyncio.timeout(timeout):
                response = await self._http.send(request, stream=True)
                try:
                    status_code = response.status_code
                    if sink is not None:
                        nbytes = await sink(response)
                        raw = b""
                    else:
                        chunks: list[bytes] = []
                        # A transport can give a response with the body already read (for example a
                        # mock). Then the body is in memory and has no wire encoding.
                        source = (
                            _one_chunk(response.content)
                            if response.is_stream_consumed
                            else response.aiter_raw()
                        )
                        async for chunk in source:
                            nbytes += len(chunk)
                            if nbytes > limit:
                                raise EgressResponseTooLarge(
                                    f"The response of {host} is larger than {limit} bytes. "
                                    "The client stopped the read."
                                )
                            chunks.append(chunk)
                        raw = b"".join(chunks)
                finally:
                    await response.aclose()
        except (TimeoutError, httpx.TimeoutException) as exc:
            await self._close_slot(slot, host, "timeout", status_code, nbytes, started)
            log.warning("The request to %s (provider %s) timed out after %s s.", host, provider_key, timeout)
            # "from None": the text of an httpx error can hold the URL, and a URL can hold a key.
            raise EgressTimeout(
                f"The request to {host} timed out after {timeout} s ({type(exc).__name__})."
            ) from None
        except EgressResponseTooLarge:
            await self._close_slot(slot, host, "network_error", status_code, nbytes, started)
            raise
        except httpx.HTTPError as exc:
            await self._close_slot(slot, host, "network_error", status_code, nbytes, started)
            log.warning("The request to %s (provider %s) failed: %s.", host, provider_key, type(exc).__name__)
            raise EgressNetworkError(f"The request to {host} failed: {type(exc).__name__}.") from None
        except BaseException:
            # A cancel or an other error after the send. The row must not stay "sent" with no result.
            await asyncio.shield(self._close_slot(slot, host, "network_error", status_code, nbytes, started))
            raise
        assert status_code is not None
        await self._close_slot(slot, host, _outcome(status_code), status_code, nbytes, started)
        log.info(
            "Egress %s %s (provider %s): HTTP %s, %s bytes, %s ms.",
            method,
            host,
            provider_key,
            status_code,
            nbytes,
            int((time.monotonic() - started) * 1000),
        )
        return RawResult(
            status_code=status_code,
            headers=list(response.headers.multi_items()),
            raw=raw,
            http_version=str(response.http_version or "HTTP/1.1"),
        )

    async def _close_slot(
        self, slot: _Slot, host: str, outcome: str, status_code: int | None, nbytes: int, started: float
    ) -> None:
        await _finish(
            self._pool,
            slot,
            host,
            outcome=outcome,
            status_code=status_code,
            nbytes=nbytes,
            duration_ms=int((time.monotonic() - started) * 1000),
        )


def worker_egress(pool: AsyncConnectionPool) -> EgressHttpClient:
    """Return the egress client of the worker container (the factory of scout.jobs.runtime).

    OPT-RELAY: with SCOUT_EGRESS_RELAY=on, each request goes through the relay Worker (relay.py).
    The switch is off by default. Then the transport is the default transport.
    """
    from scout.egress.relay import relay_transport_from_env

    return EgressHttpClient(pool, container="worker", transport=relay_transport_from_env())
