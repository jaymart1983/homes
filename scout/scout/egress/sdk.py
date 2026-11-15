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

The SDK packages are not dependencies of the image yet. Each adapter imports its SDK only when it runs.
The package that uses an SDK in production adds the SDK to scout/pyproject.toml.
CI check E-2 permits these imports only in scout/scout/egress/.
"""

from __future__ import annotations

import asyncio
import io
from collections.abc import Iterator
from types import ModuleType
from typing import Any

import httpx

from scout.egress.http import EgressHttpClient, RawResult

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


def _text_headers(items: Any) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for name, value in items:
        key = name.decode("latin-1") if isinstance(name, bytes) else str(name)
        text = value.decode("latin-1") if isinstance(value, bytes) else str(value)
        pairs.append((key, text))
    return pairs


# ---------------------------------------------------------------- httpx and httpx2


def async_transport(
    egress: EgressHttpClient,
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

        def __init__(self, egress: EgressHttpClient, provider_key: str, run_id: int | None) -> None:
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

    def __init__(self, egress: EgressHttpClient, loop: asyncio.AbstractEventLoop | None = None) -> None:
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
                timeout_s=timeout if isinstance(timeout, int | float) else None,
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

    def before_send(request: Any, **_: Any) -> Any:
        result = bridge.exchange(
            request.method,
            request.url,
            provider_key=provider_key,
            run_id=run_id,
            headers=_text_headers(request.headers.items()),
            content=_body_bytes(request.body),
        )
        return AWSResponse(request.url, result.status_code, dict(result.headers), _RawBody(result.raw))

    client.meta.events.register("before-send", before_send, unique_id=f"scout-egress-{provider_key}")
