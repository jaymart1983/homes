"""The Anthropic SDK on the egress client (PLAN.md sections 6.2 and 8.1, work package JRN-01).

The Scout AI features (journal, parser, chat) send each Messages API request through this module.
The SDK gets a transport that sends each request through EgressHttpClient.exchange(). Each request thus
passes the deny list, the provider allowlist (row anthropic-api), the per-host gap and the ledger.

Rules:
- The SDK does not retry (max_retries 0). The caller decides about a new attempt.
- The API key comes from the caller. This module never logs the key and never puts it in an error text.
- The SDK and httpx2 are imported only here (CLAUDE.md section 3, CI check E-2).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import anthropic
import httpx2

from scout.egress.http import EgressHttpClient, RawResult

PROVIDER_KEY = "anthropic-api"
# A journal request with 8,000 output tokens can take more than the 30 s default of the egress client.
DEFAULT_TIMEOUT_S = 240.0


class ClaudeApiError(Exception):
    """A Messages API request failed. The message holds no key and no response body."""

    def __init__(self, message: str, *, status_code: int | None = None, retryable: bool = False) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable


class _EgressTransport(httpx2.AsyncBaseTransport):
    """Async httpx2 transport. Each request goes through the egress client with a fixed timeout."""

    def __init__(
        self, egress: EgressHttpClient, provider_key: str, run_id: int | None, timeout_s: float
    ) -> None:
        self._egress = egress
        self._provider_key = provider_key
        self._run_id = run_id
        self._timeout_s = timeout_s

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        body = await request.aread()
        headers: list[tuple[str, str]] = []
        for name, value in request.headers.multi_items():
            headers.append((str(name), str(value)))
        result: RawResult = await self._egress.exchange(
            request.method,
            str(request.url),
            provider_key=self._provider_key,
            run_id=self._run_id,
            headers=headers,
            content=body or None,
            timeout_s=self._timeout_s,
        )
        return httpx2.Response(
            result.status_code,
            headers=result.headers,
            stream=httpx2.ByteStream(result.raw),
            request=request,
            extensions={"http_version": result.http_version.encode("ascii", "replace")},
        )


def make_client(
    egress: EgressHttpClient,
    *,
    api_key: str,
    provider_key: str = PROVIDER_KEY,
    run_id: int | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
) -> Any:
    """Return an AsyncAnthropic client that sends each request through the egress client."""
    transport = _EgressTransport(egress, provider_key, run_id, timeout_s)
    return anthropic.AsyncAnthropic(
        api_key=api_key,
        max_retries=0,
        timeout=timeout_s,
        http_client=httpx2.AsyncClient(transport=transport),
    )


async def beta_messages_create(
    egress: EgressHttpClient,
    *,
    api_key: str,
    request: Mapping[str, Any],
    provider_key: str = PROVIDER_KEY,
    run_id: int | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
) -> Any:
    """Send one beta Messages API request. Return the BetaMessage.

    Raise ClaudeApiError for an API error or a network error. Egress refusals (EgressDenied, SendRefused)
    pass through unchanged, because the caller handles a refusal in a different way.
    """
    client = make_client(
        egress, api_key=api_key, provider_key=provider_key, run_id=run_id, timeout_s=timeout_s
    )
    try:
        return await client.beta.messages.create(**dict(request))
    except anthropic.APIStatusError as exc:
        status = int(exc.status_code)
        retryable = status in (408, 409, 429) or status >= 500
        raise ClaudeApiError(
            f"The Messages API returned HTTP {status}.", status_code=status, retryable=retryable
        ) from None
    except anthropic.APIConnectionError as exc:
        cause = exc.__cause__ or exc.__context__
        if cause is not None and not isinstance(cause, httpx2.HTTPError | anthropic.APIError):
            # An egress refusal or an egress network error is the cause. Give it to the caller.
            raise cause from None
        raise ClaudeApiError(
            "The Messages API request did not complete (network error).", retryable=True
        ) from None
    finally:
        await client.close()
