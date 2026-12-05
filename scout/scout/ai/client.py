"""The Claude API key file and the call function of the Scout AI features (PLAN.md sections 3.1 and 8.1).

The worker reads the key from a file secret. Compose mounts it at /run/secrets/anthropic_key in the worker
only (scout/ops/compose.yml). The variable SCOUT_ANTHROPIC_KEY_FILE can give another path (tests).
No function of this module logs the key or puts it in an error text.

A feature gets a ClaudeCall. The call takes the keyword arguments of client.beta.messages.create() and
returns the response. Tests give a fake call or the real call on an egress client with a mock transport.

CH-5: the call refuses a Haiku request with a prompt above 100,000 tokens before the send
(budget.guard_haiku_request, PLAN.md section 8.1).
"""

from __future__ import annotations

import os
import re
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

KEY_FILE_ENV = "SCOUT_ANTHROPIC_KEY_FILE"
DEFAULT_KEY_FILE = "/run/secrets/anthropic_key"
# One line of printable characters with no space. A CR or LF would let a bad file inject a header.
_KEY_RE = re.compile(r"^[A-Za-z0-9._~+/=-]{20,256}$")

ClaudeCall = Callable[[Mapping[str, Any]], Awaitable[Any]]


class ClaudeKeyMissing(RuntimeError):
    """The key file is missing, empty or not valid. The message names the path only."""


def read_api_key(env: Mapping[str, str] | None = None) -> str:
    """Return the Claude API key from the key file. Raise ClaudeKeyMissing when it is not usable."""
    env = os.environ if env is None else env
    path = Path(env.get(KEY_FILE_ENV) or DEFAULT_KEY_FILE)
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ClaudeKeyMissing(f"Cannot read the Claude API key file {path}: {exc.strerror}.") from None
    if not text:
        raise ClaudeKeyMissing(f"The Claude API key file {path} is empty.")
    if not _KEY_RE.match(text):
        raise ClaudeKeyMissing(f"The Claude API key file {path} does not hold one valid key line.")
    return text


def egress_call(egress: Any, *, api_key: str, run_id: int | None = None) -> ClaudeCall:
    """Return a ClaudeCall that sends each request through the egress client (provider anthropic-api)."""
    from scout.egress.anthropic_sdk import beta_messages_create

    async def call(request: Mapping[str, Any]) -> Any:
        from scout.ai import budget

        # Money guard. A Haiku prompt above 100,000 tokens costs 5 times more.
        budget.guard_haiku_request(request)
        return await beta_messages_create(egress, api_key=api_key, request=request, run_id=run_id)

    return call
