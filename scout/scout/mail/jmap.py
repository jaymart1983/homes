"""Thin asynchronous JMAP client (RFC 8620 core, RFC 8621 mail). Design subsystem-mail.md section 9.2.

The client opens no connection itself. It gives each request to scout.egress.mail_jmap.JmapTransport.

Rules:
- Each method call gets the account ID of the JmapAccount object. The browser never gives an account ID.
- The client numbers the calls "c0", "c1" and so on. ref() makes a back-reference to an earlier call.
- A method error ("error" response) raises JmapMethodError with the JMAP error type.
  The error text holds no description from the server, because that text can repeat request data.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

USING_MAIL = ("urn:ietf:params:jmap:core", "urn:ietf:params:jmap:mail")
USING_SUBMISSION = (*USING_MAIL, "urn:ietf:params:jmap:submission")
# The JMAP Id syntax (RFC 8620 section 1.2). The API checks each ID from the browser with it.
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,255}$")


class Transport(Protocol):
    async def post(self, key: str, payload: dict[str, Any]) -> dict[str, Any]: ...

    async def session(self, key: str) -> dict[str, Any]: ...

    async def upload(
        self, key: str, account_id: str, content_type: str, data: bytes, *, max_bytes: int = ...
    ) -> dict[str, Any]: ...

    def download(
        self, key: str, account_id: str, blob_id: str, *, max_bytes: int = ...
    ) -> AsyncIterator[bytes]: ...


class JmapProtocolError(RuntimeError):
    """The server answer does not have the JMAP response form."""


class JmapMethodError(RuntimeError):
    """One method call returned a JMAP error. error_type is the JMAP type, for example "forbidden"."""

    def __init__(self, method: str, error_type: str) -> None:
        super().__init__(f"The JMAP method {method} returned the error {error_type}.")
        self.method = method
        self.error_type = error_type
        self.account_slot = ""


@dataclass(frozen=True)
class JmapAccount:
    """One JMAP account and the API key that can read it. The repr does not show the key."""

    account_id: str
    key: str = field(repr=False)
    slot: str = ""

    def __post_init__(self) -> None:
        if not ID_RE.fullmatch(self.account_id):
            raise ValueError("The JMAP account ID has a form that is not valid.")


def ref(call_index: int, name: str, path: str) -> dict[str, str]:
    """Return a JMAP back-reference to the result of call number call_index."""
    return {"resultOf": f"c{call_index}", "name": name, "path": path}


def is_id(value: object) -> bool:
    """Return True when the value is a valid JMAP Id text."""
    return isinstance(value, str) and ID_RE.fullmatch(value) is not None


class JmapClient:
    """Send method calls for one account in one JMAP request."""

    def __init__(self, transport: Transport) -> None:
        self.transport = transport

    async def call(
        self,
        account: JmapAccount,
        calls: Sequence[tuple[str, dict[str, Any]]],
        using: Sequence[str] = USING_MAIL,
    ) -> list[dict[str, Any]]:
        """Send the calls. Return the arguments of each response, in call order.

        Each call gets accountId when the arguments have none. A JMAP method error raises JmapMethodError.
        """
        method_calls = []
        for index, (name, args) in enumerate(calls):
            body = dict(args)
            body.setdefault("accountId", account.account_id)
            method_calls.append([name, body, f"c{index}"])
        try:
            answer = await self.transport.post(
                account.key, {"using": list(using), "methodCalls": method_calls}
            )
        except Exception as exc:
            # The caller must know which account failed, for example to mark a refused key.
            exc.account_slot = account.slot  # type: ignore[attr-defined]
            raise
        responses = answer.get("methodResponses")
        if not isinstance(responses, list):
            raise JmapProtocolError("The JMAP response has no methodResponses list.")
        by_id: dict[str, dict[str, Any]] = {}
        for item in responses:
            if not (isinstance(item, list) and len(item) == 3 and isinstance(item[1], dict)):
                raise JmapProtocolError("A JMAP method response does not have the form [name, args, id].")
            name, args, call_id = item
            if str(call_id) in by_id:
                # A call can add more responses, for example the implicit Email/set call of
                # onSuccessUpdateEmail (RFC 8621 section 7.5). Only the first response is the result of
                # the call. An error in a later response does not change that result.
                continue
            if name == "error":
                method = next((c[0] for c in method_calls if c[2] == call_id), "unknown")
                error_type = args.get("type")
                error = JmapMethodError(method, error_type if isinstance(error_type, str) else "unknown")
                error.account_slot = account.slot
                raise error
            # The first response for a call ID is its main response. A call can add more responses.
            by_id.setdefault(str(call_id), args)
        result = []
        for _, _, call_id in method_calls:
            if call_id not in by_id:
                raise JmapProtocolError(f"The JMAP response has no result for the call {call_id}.")
            result.append(by_id[call_id])
        return result

    async def session(self, key: str) -> dict[str, Any]:
        """Return the JMAP session object of the key."""
        return await self.transport.session(key)

    async def upload(
        self, account: JmapAccount, content_type: str, data: bytes, *, max_bytes: int | None = None
    ) -> dict[str, Any]:
        """Upload one file into the account. Return the answer of the server (blobId, type, size).

        max_bytes: a size limit other than the default of the transport (work package M3, Held import).
        """
        try:
            if max_bytes is None:
                return await self.transport.upload(account.key, account.account_id, content_type, data)
            return await self.transport.upload(
                account.key, account.account_id, content_type, data, max_bytes=max_bytes
            )
        except Exception as exc:
            exc.account_slot = account.slot  # type: ignore[attr-defined]
            raise

    def download(self, account: JmapAccount, blob_id: str, max_bytes: int) -> AsyncIterator[bytes]:
        """Return the bytes of one blob of the account in chunks. The read stops above max_bytes."""
        return self.transport.download(account.key, account.account_id, blob_id, max_bytes=max_bytes)
