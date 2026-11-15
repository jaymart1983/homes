"""Relay route of the egress client (optional part OPT-RELAY, PLAN.md section 13.9).

The relay Worker scout-egress (scout/ops/cloudflare/scout-egress/) sends a data request from a
Cloudflare address. The home address then contacts only Cloudflare. Design sketch:
docs/rebuild/research/cloudflare-platform.md section 9. Owner runbook: scout/ops/runbooks/egress-relay.md.

The switch SCOUT_EGRESS_RELAY is off by default. With the switch off, this module changes nothing.

With the switch on, RelayTransport is the transport of EgressHttpClient (http.py). The client runs all its
checks first: deny list, allowlist, path prefixes, global pause, budget, gap and ledger. Only then does the
transport get the request. The transport changes only the destination:
1. It refuses a target host on the deny list in code (a second guard). It sends nothing.
2. A host in SCOUT_EGRESS_RELAY_DIRECT_HOSTS goes direct from the worker. Each direct host needs an owner yes.
3. Each other request goes to <relay>/v1/fetch with the same method, headers and body. Three headers
   carry the target URL, the time and an HMAC signature (scout/contracts/egress-relay.json).
4. The Worker checks the signature, its own host allowlist and its own deny list. Then it sends the request
   and streams the response back with the header "x-scout-relay: ok".
5. A response with no "x-scout-relay: ok" header is a relay refusal or a relay error. The transport raises
   RelayError (an httpx.TransportError). The client then writes the ledger outcome network_error.
   A relay refusal thus never starts the block rule of the provider. An upstream 403 or 429 passes
   through unchanged and starts the block rule as usual.

The ledger keeps the target host, not the relay host (check E-6).
No log line and no error of this module holds a path, a query, a header value or the key.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import ipaddress
import logging
import os
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from scout.egress.deny import is_egress_denied_host

log = logging.getLogger("scout.egress")

RELAY_PATH = "/v1/fetch"
SIGN_PREFIX = "scout-egress-relay/v1"
HEADER_TARGET = "x-scout-relay-target"
HEADER_TIME = "x-scout-relay-time"
HEADER_SIGNATURE = "x-scout-relay-signature"
HEADER_STATE = "x-scout-relay"
HEADER_REASON = "x-scout-relay-reason"
_RELAY_HEADER_PREFIX = "x-scout-relay"
MIN_KEY_BYTES = 32
# The Worker reads the full body to check the signature. Keep this limit equal to the Worker limit.
MAX_BODY_BYTES = 10 * 1024 * 1024

ENV_SWITCH = "SCOUT_EGRESS_RELAY"
ENV_URL = "SCOUT_EGRESS_RELAY_URL"
ENV_KEY = "SCOUT_EGRESS_RELAY_KEY"
ENV_DIRECT = "SCOUT_EGRESS_RELAY_DIRECT_HOSTS"

# The transport does not send these request headers to the relay. httpx sets host and content-length
# again for the relay request. The forwarding headers can carry an address.
_DROP_REQUEST_HEADERS = frozenset(
    {
        "host",
        "content-length",
        "transfer-encoding",
        "connection",
        "keep-alive",
        "te",
        "trailer",
        "upgrade",
        "x-forwarded-for",
        "x-forwarded-host",
        "x-forwarded-proto",
        "forwarded",
        "x-real-ip",
        "true-client-ip",
        "via",
    }
)
_HOST_RE = re.compile(r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,62}$")
_REASON_RE = re.compile(r"[^a-z0-9_]")


class RelayConfigError(RuntimeError):
    """A relay setting is missing or not valid. The worker must not start. The text never holds the key."""


class RelayError(httpx.TransportError):
    """The relay refused the request, or the relay gave no valid answer.

    The egress client records the outcome network_error. The text holds the target host only.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message)


@dataclass(frozen=True)
class RelaySettings:
    """The relay settings of the worker. Repr hides the key."""

    enabled: bool
    url: str = ""
    key: bytes = field(default=b"", repr=False)
    direct_hosts: frozenset[str] = frozenset()

    @property
    def endpoint(self) -> str:
        return self.url + RELAY_PATH


OFF = RelaySettings(enabled=False)


# ---------------------------------------------------------------- signature


def sign(key: bytes, method: str, target: str, at: int | str, body: bytes) -> str:
    """Return the relay signature: HMAC-SHA256, base64url with no padding.

    Message: prefix, method in upper case, target, time and the SHA-256 hex of the body, joined by newlines.
    """
    message = "\n".join([SIGN_PREFIX, method.upper(), target, str(at), hashlib.sha256(body).hexdigest()])
    mac = hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).rstrip(b"=").decode("ascii")


# ---------------------------------------------------------------- settings


def _normalize_host(host: str) -> str:
    return host.strip().lower().rstrip(".")


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return True


def _read(env: Mapping[str, str], name: str) -> str:
    """Return the value of NAME, or the content of the file in NAME_FILE. Return "" when both are empty."""
    value = (env.get(name) or "").strip()
    if value:
        return value
    path = (env.get(f"{name}_FILE") or "").strip()
    if not path:
        return ""
    try:
        return Path(path).read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise RelayConfigError(f"Cannot read the file in {name}_FILE: {exc.strerror}.") from None


def _parse_url(text: str) -> str:
    if not text:
        raise RelayConfigError(f"{ENV_SWITCH} is on, but {ENV_URL} is empty.")
    try:
        url = httpx.URL(text)
    except httpx.InvalidURL:
        raise RelayConfigError(f"{ENV_URL} is not a valid URL.") from None
    host = _normalize_host(url.host or "")
    if url.scheme != "https":
        raise RelayConfigError(f"{ENV_URL} must use https.")
    if url.userinfo:
        raise RelayConfigError(f"{ENV_URL} must not hold a user name or a password.")
    if url.port not in (None, 443):
        raise RelayConfigError(f"{ENV_URL} must not set a port other than 443.")
    if not host or _is_ip(host):
        raise RelayConfigError(f"{ENV_URL} must name a host, not an IP address.")
    if is_egress_denied_host(host):
        raise RelayConfigError(f"The host of {ENV_URL} is on the deny list in code.")
    if url.raw_path not in (b"", b"/") or url.query or url.fragment:
        raise RelayConfigError(f"{ENV_URL} must hold no path, no query and no fragment.")
    return f"https://{host}"


def _parse_key(text: str) -> bytes:
    if not text:
        raise RelayConfigError(f"{ENV_SWITCH} is on, but {ENV_KEY} and {ENV_KEY}_FILE are empty.")
    clean = text.strip().replace("-", "+").replace("_", "/")
    clean += "=" * (-len(clean) % 4)
    try:
        key = base64.b64decode(clean, validate=True)
    except (binascii.Error, ValueError):
        raise RelayConfigError(f"{ENV_KEY} is not valid base64.") from None
    if len(key) < MIN_KEY_BYTES:
        raise RelayConfigError(f"{ENV_KEY} must hold {MIN_KEY_BYTES} bytes or more.")
    return key


def _parse_direct(text: str) -> frozenset[str]:
    hosts: set[str] = set()
    for part in text.split(","):
        host = _normalize_host(part)
        if not host:
            continue
        if _is_ip(host) or not _HOST_RE.match(host):
            raise RelayConfigError(f"{ENV_DIRECT} must hold host names only, separated by commas.")
        if is_egress_denied_host(host):
            raise RelayConfigError(f"{ENV_DIRECT} holds a host on the deny list in code.")
        hosts.add(host)
    return frozenset(hosts)


def load_relay_settings(env: Mapping[str, str] | None = None) -> RelaySettings:
    """Read the relay settings. The switch is off when SCOUT_EGRESS_RELAY is empty or "off".

    Raise RelayConfigError for a bad value when the switch is on.
    """
    env = os.environ if env is None else env
    mode = (env.get(ENV_SWITCH) or "off").strip().lower()
    if mode == "off":
        return OFF
    if mode != "on":
        raise RelayConfigError(f"{ENV_SWITCH} must be 'on' or 'off'.")
    return RelaySettings(
        enabled=True,
        url=_parse_url(_read(env, ENV_URL)),
        key=_parse_key(_read(env, ENV_KEY)),
        direct_hosts=_parse_direct(_read(env, ENV_DIRECT)),
    )


# ---------------------------------------------------------------- transport


def _clean_reason(value: str | None) -> str:
    return _REASON_RE.sub("", (value or "").lower())[:40] or "none"


class RelayTransport(httpx.AsyncBaseTransport):
    """An httpx transport that sends each request through the relay Worker.

    inner: the transport to the relay. direct: the transport for a direct host.
    Tests give an httpx.MockTransport for both. Production uses the default transport with no retry.
    """

    def __init__(
        self,
        settings: RelaySettings,
        *,
        inner: httpx.AsyncBaseTransport | None = None,
        direct: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if not settings.enabled:
            raise ValueError("The relay switch is off. Do not make a relay transport.")
        self._settings = settings
        self._inner = inner or httpx.AsyncHTTPTransport(retries=0)
        # The direct transport starts on first use. Most setups have no direct host.
        self._direct = direct
        self._clock = clock

    def _direct_transport(self) -> httpx.AsyncBaseTransport:
        if self._direct is None:
            self._direct = httpx.AsyncHTTPTransport(retries=0)
        return self._direct

    def relays_host(self, host: str) -> bool:
        """Return True when a request for the host goes through the relay Worker.

        Return False for a direct host. The egress client uses this for the class relay_only.
        """
        return _normalize_host(host) not in self._settings.direct_hosts

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        host = _normalize_host(url.host or "")
        if not host or is_egress_denied_host(host):
            raise RelayError(
                f"The host {host or '(none)'} is on the deny list in code. The request did not leave."
            )
        if url.scheme != "https" or url.userinfo or url.port not in (None, 443) or _is_ip(host):
            raise RelayError(f"The relay sends plain https requests to a host name only. The host is {host}.")
        for name in request.headers:
            if name.lower().startswith(_RELAY_HEADER_PREFIX):
                raise RelayError(
                    f"The request to {host} sets an x-scout-relay header. The request did not leave."
                )

        if not self.relays_host(host):
            return await self._direct_transport().handle_async_request(request)

        body = await request.aread()
        if len(body) > MAX_BODY_BYTES:
            raise RelayError(f"The request body to {host} is larger than {MAX_BODY_BYTES} bytes.")
        target = str(url)
        at = str(int(self._clock()))
        headers = [
            (name, value)
            for name, value in request.headers.multi_items()
            if name.lower() not in _DROP_REQUEST_HEADERS
        ]
        headers += [
            (HEADER_TARGET, target),
            (HEADER_TIME, at),
            (HEADER_SIGNATURE, sign(self._settings.key, request.method, target, at, body)),
        ]
        relay_request = httpx.Request(
            request.method,
            self._settings.endpoint,
            headers=headers,
            content=body if body else None,
            extensions=request.extensions,
        )
        response = await self._inner.handle_async_request(relay_request)
        state = response.headers.get(HEADER_STATE)
        if state != "ok":
            reason = _clean_reason(response.headers.get(HEADER_REASON))
            status = response.status_code
            await response.aclose()
            if state == "error":
                # The Worker sent the request, but no answer came from the target host.
                text = f"The relay got no answer from {host}: {reason}, HTTP {status}."
            else:
                kind = "refused" if state == "refused" else "no relay answer"
                text = f"The relay did not send the request to {host}: {kind}, {reason}, HTTP {status}."
            log.warning("%s", text)
            raise RelayError(text)
        out_headers = [
            (name, value)
            for name, value in response.headers.multi_items()
            if not name.lower().startswith(_RELAY_HEADER_PREFIX)
        ]
        return httpx.Response(
            response.status_code,
            headers=out_headers,
            stream=response.stream,
            extensions=response.extensions,
        )

    async def aclose(self) -> None:
        await self._inner.aclose()
        if self._direct is not None and self._direct is not self._inner:
            await self._direct.aclose()


def relay_transport_from_env(env: Mapping[str, str] | None = None) -> RelayTransport | None:
    """Return the relay transport when the switch is on. Return None when the switch is off.

    Raise RelayConfigError for a bad setting. The worker then does not start.
    """
    settings = load_relay_settings(env)
    if not settings.enabled:
        return None
    direct = ", ".join(sorted(settings.direct_hosts)) or "none"
    log.info(
        "The egress relay is on. Data requests go through %s. Direct hosts: %s.",
        httpx.URL(settings.url).host,
        direct,
    )
    return RelayTransport(settings)


# ---------------------------------------------------------------- command line

_HOSTS_SQL = """
SELECT DISTINCT lower(rtrim(h, '.')) AS host
  FROM jobs.provider, unnest(hosts) AS h
 WHERE (%(all)s OR enabled)
 ORDER BY 1
"""


def relay_hosts(provider_hosts: list[str], direct_hosts: frozenset[str]) -> list[str]:
    """Return the hosts for the Worker setting ALLOWED_HOSTS.

    The list holds no direct host, no denied host and no IP address.
    """
    out = set()
    for raw in provider_hosts:
        host = _normalize_host(raw)
        if host and host not in direct_hosts and not is_egress_denied_host(host) and not _is_ip(host):
            out.add(host)
    return sorted(out)


def main(argv: list[str] | None = None) -> int:
    """Command line for the owner (scout/ops/runbooks/egress-relay.md).

    status: show the switch, the relay host and the direct hosts. It never shows the key.
    hosts [--enabled-only]: print the ALLOWED_HOSTS value for the Worker from jobs.provider.
    """
    import argparse
    import sys

    parser = argparse.ArgumentParser(prog="python -m scout.egress.relay")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="Show the relay switch. The key is never shown.")
    hosts_cmd = sub.add_parser("hosts", help="Print the ALLOWED_HOSTS value for the relay Worker.")
    hosts_cmd.add_argument("--enabled-only", action="store_true", help="Use enabled providers only.")
    args = parser.parse_args(argv)

    try:
        settings = load_relay_settings()
    except RelayConfigError as exc:
        print(f"Relay setting error: {exc}", file=sys.stderr)
        return 2

    if args.command == "status":
        if not settings.enabled:
            print("relay: off")
            return 0
        print("relay: on")
        print(f"relay host: {httpx.URL(settings.url).host}")
        print(f"key: set ({len(settings.key)} bytes)")
        print("direct hosts: " + (", ".join(sorted(settings.direct_hosts)) or "none"))
        return 0

    import psycopg

    from scout.jobs.config import WorkerConfigError, load_worker_settings

    try:
        conninfo = load_worker_settings().conninfo(app_name="scout-relay-hosts")
    except WorkerConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    with psycopg.connect(conninfo) as conn:
        found = [row[0] for row in conn.execute(_HOSTS_SQL, {"all": not args.enabled_only}).fetchall()]
    print(",".join(relay_hosts(found, settings.direct_hosts)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
