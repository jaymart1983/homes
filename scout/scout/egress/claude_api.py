"""The Claude API client of Scout (PLAN.md sections 6.1, 6.2 and 8.1, work package SUB-01).

The Anthropic SDK opens no connection of its own. Its HTTP client gets the egress transport of sdk.py,
so each request passes the deny list, the provider row "anthropic" (host api.anthropic.com, path
/v1/messages), the per-host gap and the request ledger.

The admin can set the API key in Settings, section "AI Service" (stored encrypted, scout.auth.ai_key).
The caller reads that key and gives it to read_api_key as db_key. The fallback is the file secret of the
worker: /run/secrets/anthropic_key (owner action 2.7). The variable SCOUT_SECRETS_DIR can give another
directory. No function of this module logs the key.
The client sets no inference_geo, because that setting multiplies the prices by 1.1.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from scout.egress.http import EgressHttpClient
from scout.egress.sdk import async_transport

PROVIDER_KEY = "anthropic"
API_BASE_URL = "https://api.anthropic.com"
KEY_FILE = "anthropic_key"
# A parser request can take longer than the 30 s default of the egress client.
REQUEST_TIMEOUT_S = 120.0


class ApiKeyMissing(RuntimeError):
    """The worker has no Claude API key (no database key and no key file). No request was sent."""


def secrets_dir() -> Path:
    return Path(os.environ.get("SCOUT_SECRETS_DIR") or "/run/secrets")


def read_api_key(directory: Path | None = None, *, db_key: str | None = None) -> str:
    """Return the API key. Use db_key first. Else read the file secret.

    Raise ApiKeyMissing when db_key is empty and the file is missing or empty.
    """
    if db_key and db_key.strip():
        return db_key.strip()
    path = (directory or secrets_dir()) / KEY_FILE
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        raise ApiKeyMissing(f"The Claude API key file {path} does not exist or cannot be read.") from None
    if not text:
        raise ApiKeyMissing(f"The Claude API key file {path} is empty.")
    return text


def make_client(
    egress: EgressHttpClient,
    api_key: str,
    *,
    run_id: int | None = None,
    base_url: str = API_BASE_URL,
    max_retries: int = 0,
) -> Any:
    """Return an AsyncAnthropic client that sends each request through the egress client.

    The default max_retries is 0. An SDK retry is not visible to the caller, so a billed attempt
    before the retry would get no ops.ai_usage row. The job retries and writes a row for each attempt.
    The caller closes the client with "await client.close()".
    """
    import anthropic
    import httpx2

    transport = async_transport(egress, provider_key=PROVIDER_KEY, run_id=run_id, module=httpx2)
    return anthropic.AsyncAnthropic(
        api_key=api_key,
        base_url=base_url,
        max_retries=max_retries,
        timeout=REQUEST_TIMEOUT_S,
        http_client=httpx2.AsyncClient(transport=transport, trust_env=False),
    )


def classify_error(exc: BaseException) -> str:
    """Return the class of an error of a Claude API request.

    - "egress_refused": the egress rules refused the request. It did not leave.
    - "transient": a network error, a timeout, 429, 529 or a 5xx status. A later attempt can pass.
    - "api_error": each other error (for example 400, 401, 403 or 404). A retry does not help.
    """
    import anthropic

    from scout.egress.allowlist import EgressDenied
    from scout.egress.http import EgressNetworkError
    from scout.ingest.provider_state import SendRefused

    if isinstance(exc, EgressDenied | SendRefused):
        return "egress_refused"
    cause = exc.__cause__ or exc.__context__
    if isinstance(cause, EgressDenied | SendRefused):
        return "egress_refused"
    if isinstance(exc, EgressNetworkError | anthropic.APIConnectionError | anthropic.APITimeoutError):
        return "transient"
    if isinstance(exc, anthropic.APIStatusError):
        if exc.status_code == 429 or exc.status_code >= 500:
            return "transient"
        return "api_error"
    return "api_error"


def maybe_billed(exc: BaseException) -> bool:
    """Return True when a failed request can still be billed, but no usage arrived.

    This is a timeout or a lost connection after the egress rules let the request go.
    The request can reach the API before the error, so Anthropic can bill it.
    An egress refusal and an error status (for example 429, 529 or 400) are not billed.
    """
    import anthropic

    from scout.egress.http import EgressNetworkError

    if classify_error(exc) == "egress_refused":
        return False
    return isinstance(exc, EgressNetworkError | anthropic.APIConnectionError | anthropic.APITimeoutError)


def parser_egress(pool: Any) -> EgressHttpClient:
    """Return an egress client of the worker with the longer timeout of a Claude API request.

    OPT-RELAY: with SCOUT_EGRESS_RELAY=on, each request goes through the relay Worker, the same as
    worker_egress() of http.py. A bad relay setting raises RelayConfigError and no request leaves.
    """
    from scout.egress.relay import relay_transport_from_env

    return EgressHttpClient(
        pool, container="worker", transport=relay_transport_from_env(), timeout_s=REQUEST_TIMEOUT_S
    )
