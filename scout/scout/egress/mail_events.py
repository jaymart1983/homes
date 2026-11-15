"""JMAP EventSource stream of the Stalwart mail server (work package M8a, RFC 8620 section 7.3).

Design: subsystem-mail.md section 9.6. The worker holds one stream for each personal mail account on the
internal Docker network mail-ingest. That network has no internet route. This is not an internet request,
so the provider allowlist and the request ledger of http.py do not apply. The endpoint rules of
scout.egress.mail_jmap apply instead: an IP address on a private network only, no name, no redirect.

Rules:
- The stream sends one GET to the fixed path /jmap/eventsource/ of the configured server. The path and the
  query come from this module, not from the session object of the server.
- It asks for the data types Email and EmailDelivery only, with a server ping each PING_S seconds.
- It follows no redirect, sends no cookie and reads no proxy variable.
- A stream with no byte for IDLE_TIMEOUT_S seconds is broken. The read stops with MailUnavailable.
- One line of the stream holds at most MAX_LINE_BYTES bytes. One event holds at most MAX_EVENT_BYTES bytes.
- The API key goes only into the Authorization header. No log line, no error and no repr holds the key,
  a header or stream data.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from scout.egress.mail_jmap import (
    DEFAULT_API_URL,
    MailAuthFailed,
    MailUnavailable,
    check_endpoint,
    check_key,
)

log = logging.getLogger("scout.egress.mail_events")

EVENT_PATH = "/jmap/eventsource/"
TYPES = ("Email", "EmailDelivery")
PING_S = 30
# Three missed pings mean a broken stream.
IDLE_TIMEOUT_S = 95.0
CONNECT_TIMEOUT_S = 10.0
MAX_LINE_BYTES = 64 * 1024
MAX_EVENT_BYTES = 256 * 1024


@dataclass(frozen=True)
class StreamEvent:
    """One event of the stream.

    kind is "open" (the server accepted the stream), "state" (a JMAP StateChange object) or "ping".
    changed is {account ID: {data type: state text}} for a "state" event. It is empty for the others.
    """

    kind: str
    changed: dict[str, dict[str, str]] = field(default_factory=dict)


class SseParser:
    """Parse a text/event-stream byte stream (HTML standard, section "Server-sent events").

    feed() takes the next bytes and returns the complete events as (event name, data text).
    A line or an event above the limit raises MailUnavailable.
    """

    def __init__(self) -> None:
        self._buffer = bytearray()
        self._event = ""
        self._data: list[str] = []
        self._size = 0

    def feed(self, chunk: bytes) -> list[tuple[str, str]]:
        self._buffer.extend(chunk)
        out: list[tuple[str, str]] = []
        while True:
            line = self._take_line()
            if line is None:
                break
            if line == "":
                if self._data or self._event:
                    out.append((self._event or "message", "\n".join(self._data)))
                self._event, self._data, self._size = "", [], 0
                continue
            if line.startswith(":"):
                continue
            name, _, value = line.partition(":")
            if value.startswith(" "):
                value = value[1:]
            if name == "event":
                self._event = value
            elif name == "data":
                self._size += len(value) + 1
                if self._size > MAX_EVENT_BYTES:
                    raise MailUnavailable("An event of the mail event stream is larger than the limit.")
                self._data.append(value)
            # The fields "id" and "retry" and each unknown field are ignored.
        if len(self._buffer) > MAX_LINE_BYTES:
            raise MailUnavailable("A line of the mail event stream is larger than the limit.")
        return out

    def _take_line(self) -> str | None:
        """Remove and return the next complete line. The line ends are CRLF, LF or CR."""
        buf = self._buffer
        for index, byte in enumerate(buf):
            if byte == 0x0A:
                end, skip = index, 1
                break
            if byte == 0x0D:
                if index + 1 == len(buf):
                    # The next chunk can start with LF. Wait for it.
                    return None
                end, skip = index, 2 if buf[index + 1] == 0x0A else 1
                break
        else:
            return None
        if end > MAX_LINE_BYTES:
            raise MailUnavailable("A line of the mail event stream is larger than the limit.")
        line = bytes(buf[:end]).decode("utf-8", errors="replace")
        del buf[: end + skip]
        return line


def read_event(name: str, data: str) -> StreamEvent | None:
    """Return the stream event of one parsed event. Return None for an event that is not known."""
    if name == "ping":
        return StreamEvent("ping")
    if name != "state":
        return None
    try:
        decoded: Any = json.loads(data)
    except ValueError:
        return None
    if not isinstance(decoded, dict) or not isinstance(decoded.get("changed"), dict):
        return None
    changed: dict[str, dict[str, str]] = {}
    for account_id, types in decoded["changed"].items():
        if isinstance(account_id, str) and isinstance(types, dict):
            changed[account_id] = {
                str(k): str(v) for k, v in types.items() if isinstance(k, str) and isinstance(v, str)
            }
    return StreamEvent("state", changed)


class JmapEventStream:
    """Open the EventSource stream of one Stalwart server on a private network."""

    def __init__(
        self,
        api_url: str = DEFAULT_API_URL,
        *,
        idle_timeout_s: float = IDLE_TIMEOUT_S,
        connect_timeout_s: float = CONNECT_TIMEOUT_S,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        parts = urlsplit(check_endpoint(api_url))
        query = f"types={','.join(TYPES)}&closeafter=no&ping={PING_S}"
        self.url = urlunsplit((parts.scheme, parts.netloc, EVENT_PATH, query, ""))
        self._timeout = httpx.Timeout(connect_timeout_s, read=idle_timeout_s)
        self._transport = transport

    def __repr__(self) -> str:
        return f"JmapEventStream(host={urlsplit(self.url).netloc!r})"

    async def events(self, key: str) -> AsyncIterator[StreamEvent]:
        """Yield the events of one stream. The first event has the kind "open".

        The iterator ends when the server closes the stream. Raise MailAuthFailed for HTTP 401 or 403.
        Raise MailUnavailable for each other fault.
        """
        check_key(key)
        headers = {
            "Authorization": f"Bearer {key}",
            "Accept": "text/event-stream",
            "Cache-Control": "no-store",
        }
        parser = SseParser()
        try:
            async with (
                httpx.AsyncClient(
                    transport=self._transport, timeout=self._timeout, follow_redirects=False, trust_env=False
                ) as client,
                client.stream("GET", self.url, headers=headers) as response,
            ):
                status_code = response.status_code
                if status_code in (401, 403):
                    raise MailAuthFailed(f"The mail server refused the API key (HTTP {status_code}).")
                if status_code != 200:
                    raise MailUnavailable(f"The mail server refused the event stream (HTTP {status_code}).")
                media = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                if media != "text/event-stream":
                    raise MailUnavailable("The mail server sent no event stream.")
                yield StreamEvent("open")
                async for chunk in response.aiter_bytes():
                    for name, data in parser.feed(chunk):
                        event = read_event(name, data)
                        if event is not None:
                            yield event
        except httpx.TimeoutException:
            raise MailUnavailable("The mail event stream sent no data in time.") from None
        except httpx.HTTPError as exc:
            raise MailUnavailable(f"The mail event stream stopped ({type(exc).__name__}).") from None
