"""SDK adapters of the egress client (PLAN.md section 6.2, "SDKs").

An SDK must not open its own connection. Each adapter in this file gives the SDK a transport
that sends each request through EgressHttpClient.exchange(). Each request thus passes the deny list,
the allowlist, the per-host gap and the ledger.

Adapters:
- async_transport(): an AsyncBaseTransport for an SDK on httpx or httpx2 (for example the Anthropic SDK).
- SyncEgress: a bridge for a blocking SDK. Call the SDK in a worker thread (asyncio.to_thread).
  The bridge runs each request on the event loop of the egress client.
- requests_session(): a requests.Session for the Web Push library (pywebpush, requests_session=...).
- attach_botocore(): a botocore "before-send" hook for the S3 client of R2.
- GuardedExchange: an optional budget and block hook. Give it to an adapter in place of the egress
  client. It reserves the credits before each request (scout.egress.budget), settles them after the
  response and applies the W-01 block rule (HTTP 403 or 429 pauses the provider).
  Use it for each paid provider, for example the Anthropic SDK.

Timeouts: async_transport() reads the timeout of the SDK from request.extensions["timeout"].
requests_session() reads the timeout argument of requests. The egress client gets the largest value,
at most MAX_SDK_TIMEOUT_S. With no value, the egress client uses its own default.

The SDK packages are not dependencies of the image yet. Each adapter imports its SDK only when it runs.
The package that uses an SDK in production adds the SDK to scout/pyproject.toml.
CI check E-2 permits these imports only in scout/scout/egress/.
"""

from __future__ import annotations

import asyncio
import io
import logging
from collections.abc import Iterator, Sequence
from types import ModuleType
from typing import Any, Protocol
from urllib.parse import urlsplit

import httpx
from psycopg_pool import AsyncConnectionPool

from scout.egress.allowlist import EgressDenied
from scout.egress.budget import parse_credits_remaining, release, reserve, settle
from scout.egress.http import DEFAULT_DOWNLOAD_TIMEOUT_S, RawResult
from scout.ingest.errors import retry_after_seconds
from scout.ingest.provider_state import BLOCK_STATUSES, SendRefused, record_block, record_success

log = logging.getLogger("scout.egress")

#: The largest timeout that an SDK can give to the egress client, in seconds.
MAX_SDK_TIMEOUT_S = DEFAULT_DOWNLOAD_TIMEOUT_S

# Headers that describe the body encoding of the wire. An adapter that gives a decoded body removes them.
_ENCODING_HEADERS = frozenset({"content-encoding", "content-length", "transfer-encoding"})

_TRANSPORT_CLASSES: dict[str, type] = {}


def _body_bytes(body: Any) -> bytes | None:
    """Return the request body as bytes. Read a file-like body to the end."""
    if body is None:
        return None
    if isinstance(body, bytes):
        return body
    if isinstance(body, bytearray | memoryview):
        return bytes(body)
    if isinstance(body, str):
        return body.encode("utf-8")
    if hasattr(body, "read"):
        data = body.read()
        return data.encode("utf-8") if isinstance(data, str) else bytes(data)
    if isinstance(body, Iterator) or hasattr(body, "__iter__"):
        return b"".join(part.encode("utf-8") if isinstance(part, str) else bytes(part) for part in body)
    raise TypeError(f"The egress SDK adapter cannot send a body of type {type(body).__name__}.")


def sdk_timeout(value: Any) -> float | None:
    """Return the timeout in seconds for the egress client from an SDK timeout value.

    The value can be a number, a sequence of numbers (requests: connect, read) or a mapping
    (httpx: connect, read, write, pool). The function returns the largest number, at most
    MAX_SDK_TIMEOUT_S. It returns None when the value holds no positive number.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        numbers = [value]
    elif isinstance(value, dict):
        numbers = [v for v in value.values() if isinstance(v, int | float) and not isinstance(v, bool)]
    elif isinstance(value, Sequence) and not isinstance(value, str | bytes):
        numbers = [v for v in value if isinstance(v, int | float) and not isinstance(v, bool)]
    else:
        return None
    positive = [float(v) for v in numbers if v > 0]
    if not positive:
        return None
    return min(max(positive), MAX_SDK_TIMEOUT_S)


class ExchangeClient(Protocol):
    """The interface that an adapter uses: EgressHttpClient or GuardedExchange."""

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
    ) -> RawResult: ...


class GuardedExchange:
    """Budget and block hook for an SDK adapter. It wraps the egress client.

    Order of one request:
    1. budget=True: reserve() reserves the credits and checks the limits of the provider row.
       A refusal raises BudgetExceeded or ProviderSettingsInvalid. The request does not leave.
    2. The egress client sends the request (deny list, allowlist, gap, ledger).
       A refusal of the egress client returns the credits and raises again.
    3. budget=True: settle() corrects the credits from the vendor balance header.
    4. block_rule=True: an HTTP 403 or 429 response pauses the provider (record_block).
       The adapter still returns the response, so the SDK raises its own status error.
       A response below 400 ends a block sequence (record_success).
    """

    def __init__(
        self,
        pool: AsyncConnectionPool,
        inner: ExchangeClient,
        *,
        container: str = "worker",
        budget: bool = True,
        block_rule: bool = True,
    ) -> None:
        self._pool = pool
        self._inner = inner
        self._container = container
        self._budget = budget
        self._block_rule = block_rule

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
        reservation = None
        if self._budget:
            async with self._pool.connection() as conn:
                reservation = await reserve(
                    conn,
                    provider_key,
                    run_id=run_id,
                    host=urlsplit(url).hostname,
                    method=method,
                    container=self._container,
                )
        try:
            result = await self._inner.exchange(
                method,
                url,
                provider_key=provider_key,
                run_id=run_id,
                headers=headers,
                content=content,
                timeout_s=timeout_s,
                max_bytes=max_bytes,
            )
        except (EgressDenied, SendRefused):
            # The egress client refused the request before it left. Return the credits.
            if reservation is not None:
                async with self._pool.connection() as conn:
                    await release(conn, reservation)
            raise
        # Each other error can occur after the request left. The reservation stays (safe side).
        response_headers = httpx.Headers(result.headers)
        async with self._pool.connection() as conn:
            if reservation is not None:
                await settle(conn, reservation, credits_remaining=parse_credits_remaining(response_headers))
            if self._block_rule:
                if result.status_code in BLOCK_STATUSES:
                    await record_block(
                        conn, provider_key, result.status_code, retry_after_seconds(response_headers)
                    )
                    log.warning(
                        "The provider %s returned HTTP %s. The block rule paused the provider.",
                        provider_key,
                        result.status_code,
                    )
                elif result.status_code < 400:
                    await record_success(conn, provider_key)
        return result


def _text_headers(items: Any) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for name, value in items:
        key = name.decode("latin-1") if isinstance(name, bytes) else str(name)
        text = value.decode("latin-1") if isinstance(value, bytes) else str(value)
        pairs.append((key, text))
    return pairs


# ---------------------------------------------------------------- httpx and httpx2


def async_transport(
    egress: ExchangeClient,
    *,
    provider_key: str,
    run_id: int | None = None,
    module: ModuleType = httpx,
) -> Any:
    """Return an async transport of the module (httpx or httpx2) that sends through the egress client.

    Example for the Anthropic SDK:
        import httpx2
        transport = async_transport(egress, provider_key="anthropic", module=httpx2)
        client = anthropic.AsyncAnthropic(api_key=key, http_client=httpx2.AsyncClient(transport=transport))

    For a paid provider, give a GuardedExchange as egress. The transport passes the SDK timeout of each
    request to the egress client.
    """
    cls = _TRANSPORT_CLASSES.get(module.__name__)
    if cls is None:
        cls = _make_transport_class(module)
        _TRANSPORT_CLASSES[module.__name__] = cls
    return cls(egress, provider_key, run_id)


def _make_transport_class(mod: ModuleType) -> type:
    base = mod.AsyncBaseTransport

    class EgressAsyncTransport(base):  # type: ignore[misc, valid-type]
        """Async transport of an httpx-like module. Each request goes through the egress client."""

        def __init__(self, egress: ExchangeClient, provider_key: str, run_id: int | None) -> None:
            self._egress = egress
            self._provider_key = provider_key
            self._run_id = run_id

        async def handle_async_request(self, request: Any) -> Any:
            body = await request.aread()
            result: RawResult = await self._egress.exchange(
                request.method,
                str(request.url),
                provider_key=self._provider_key,
                run_id=self._run_id,
                headers=_text_headers(request.headers.multi_items()),
                content=body or None,
                timeout_s=sdk_timeout(request.extensions.get("timeout")),
            )
            return mod.Response(
                result.status_code,
                headers=result.headers,
                stream=mod.ByteStream(result.raw),
                request=request,
                extensions={"http_version": result.http_version.encode("ascii", "replace")},
            )

    EgressAsyncTransport.__qualname__ = f"EgressAsyncTransport[{mod.__name__}]"
    return EgressAsyncTransport


# ---------------------------------------------------------------- blocking SDKs


class SyncEgress:
    """Bridge from a blocking SDK to the async egress client.

    Create it on the event loop of the egress client. Call the SDK in a worker thread, for example
    with asyncio.to_thread(). A call from the event loop thread raises RuntimeError, because it would block
    the loop.
    """

    def __init__(self, egress: ExchangeClient, loop: asyncio.AbstractEventLoop | None = None) -> None:
        self._egress = egress
        self._loop = loop or asyncio.get_running_loop()

    def exchange(
        self,
        method: str,
        url: str,
        *,
        provider_key: str,
        run_id: int | None = None,
        headers: list[tuple[str, str]] | None = None,
        content: bytes | None = None,
        timeout_s: float | None = None,
    ) -> RawResult:
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self._loop:
            raise RuntimeError(
                "A blocking SDK called the egress bridge on the event loop thread. "
                "Call the SDK with asyncio.to_thread()."
            )
        future = asyncio.run_coroutine_threadsafe(
            self._egress.exchange(
                method,
                url,
                provider_key=provider_key,
                run_id=run_id,
                headers=headers,
                content=content,
                timeout_s=timeout_s,
            ),
            self._loop,
        )
        return future.result()


# ---------------------------------------------------------------- requests (Web Push library)


def requests_session(bridge: SyncEgress, *, provider_key: str, run_id: int | None = None) -> Any:
    """Return a requests.Session that sends each request through the egress client.

    Use it for pywebpush: webpush(..., requests_session=session), called in a worker thread.
    The session ignores proxy settings of the environment and stores no cookie.
    """
    from http.cookiejar import DefaultCookiePolicy

    import requests
    from requests.adapters import BaseAdapter
    from requests.structures import CaseInsensitiveDict
    from requests.utils import get_encoding_from_headers

    class EgressAdapter(BaseAdapter):
        def send(
            self,
            request: Any,
            stream: bool = False,
            timeout: Any = None,
            verify: Any = True,
            cert: Any = None,
            proxies: Any = None,
        ) -> Any:
            result = bridge.exchange(
                request.method,
                request.url,
                provider_key=provider_key,
                run_id=run_id,
                headers=_text_headers(request.headers.items()),
                content=_body_bytes(request.body),
                timeout_s=sdk_timeout(timeout),
            )
            body = result.decoded_body()
            response = requests.Response()
            response.status_code = result.status_code
            response.headers = CaseInsensitiveDict(
                {k: v for k, v in result.headers if k.lower() not in _ENCODING_HEADERS}
            )
            response._content = body
            response._content_consumed = True
            response.raw = io.BytesIO(body)
            response.encoding = get_encoding_from_headers(response.headers)
            response.reason = ""
            response.url = request.url
            response.request = request
            response.connection = self
            return response

        def close(self) -> None:
            return None

    session = requests.Session()
    session.trust_env = False
    session.cookies.set_policy(DefaultCookiePolicy(allowed_domains=[]))
    adapter = EgressAdapter()
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


# ---------------------------------------------------------------- botocore (S3 client of R2)


class _RawBody(io.BytesIO):
    """The raw body of a botocore response. botocore reads it with stream() or read()."""

    def stream(self, amt: int | None = None, decode_content: bool = False, **_: Any) -> Iterator[bytes]:
        while True:
            chunk = self.read(amt or 65536)
            if not chunk:
                return
            yield chunk


def attach_botocore(client: Any, bridge: SyncEgress, *, provider_key: str, run_id: int | None = None) -> None:
    """Send each request of the botocore client through the egress client.

    The "before-send" hook returns the response, so botocore opens no connection.
    Call the client in a worker thread (asyncio.to_thread).
    """
    from botocore.awsrequest import AWSResponse

    config = getattr(client.meta, "config", None)
    timeout_s = sdk_timeout((getattr(config, "connect_timeout", None), getattr(config, "read_timeout", None)))

    def before_send(request: Any, **_: Any) -> Any:
        result = bridge.exchange(
            request.method,
            request.url,
            provider_key=provider_key,
            run_id=run_id,
            headers=_text_headers(request.headers.items()),
            content=_body_bytes(request.body),
            timeout_s=timeout_s,
        )
        return AWSResponse(request.url, result.status_code, dict(result.headers), _RawBody(result.raw))

    client.meta.events.register("before-send", before_send, unique_id=f"scout-egress-{provider_key}")
