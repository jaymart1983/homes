"""Tests of the SMTP delivery transport (work package M3) with a small SMTP server on the loopback address."""

from __future__ import annotations

import asyncio
import contextlib
import smtplib
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import pytest

from scout.egress.mail_smtp import (
    ACCEPTED,
    PERMANENT,
    TEMPORARY,
    UNKNOWN,
    SmtpDelivery,
    SmtpEndpointRefused,
    check_host,
    dot_stuff,
)


@dataclass
class Server:
    """A scripted SMTP server. replies maps a command word to the reply line."""

    replies: dict[str, str] = field(default_factory=dict)
    greeting: str = "220 mail.test ESMTP"
    extensions: tuple[str, ...] = ("8BITMIME", "SMTPUTF8", "SIZE 52428800")
    close_after_data: bool = False
    commands: list[str] = field(default_factory=list)
    messages: list[bytes] = field(default_factory=list)
    port: int = 0

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        async def say(line: str) -> None:
            writer.write(line.encode() + b"\r\n")
            await writer.drain()

        with contextlib.suppress(ConnectionError):
            await say(self.greeting)
            while True:
                raw = await reader.readline()
                if not raw:
                    break
                line = raw.decode("utf-8").rstrip("\r\n")
                self.commands.append(line)
                word = line.split(" ", 1)[0].split(":", 1)[0].upper()
                if word in self.replies:
                    await say(self.replies[word])
                    continue
                if word == "EHLO":
                    lines = ["mail.test", *self.extensions]
                    for n, text in enumerate(lines):
                        await say(f"250{'-' if n < len(lines) - 1 else ' '}{text}")
                elif word == "DATA":
                    await say("354 go")
                    data = b""
                    while not data.endswith(b"\r\n.\r\n"):
                        chunk = await reader.read(65536)
                        if not chunk:
                            break
                        data += chunk
                    self.messages.append(data)
                    if self.close_after_data:
                        break
                    await say(self.replies.get("END", "250 queued"))
                elif word == "QUIT":
                    await say("221 bye")
                    break
                else:
                    await say("250 ok")
        writer.close()


@contextlib.asynccontextmanager
async def running(server: Server) -> AsyncIterator[SmtpDelivery]:
    srv = await asyncio.start_server(server.handle, "127.0.0.1", 0)
    server.port = srv.sockets[0].getsockname()[1]
    try:
        yield SmtpDelivery("127.0.0.1", server.port, ehlo_name="worker.scoutguide.net", timeout_s=5)
    finally:
        srv.close()
        await srv.wait_closed()


def deliver(server: Server, sender: str, recipient: str, data: bytes):
    async def go():
        async with running(server) as smtp:
            return await smtp.deliver(sender, recipient, data)

    return asyncio.run(go())


def unstuff(wire: bytes) -> bytes:
    assert wire.endswith(b"\r\n.\r\n")
    lines = wire[:-3].split(b"\r\n")
    return b"\r\n".join(line[1:] if line.startswith(b".") else line for line in lines)


RAW = (
    b"Subject: caf\xc3\xa9\r\n\r\n.leading dot\r\n..two dots\r\n"
    b"\xff\xfe binary\r\n.\r\nafter a single dot line\r\n"
)


def test_accepted_and_the_bytes_do_not_change() -> None:
    server = Server()
    result = deliver(server, "pat@example.org", "Owner+Tag@scoutguide.net", RAW)
    assert (result.outcome, result.code, result.stage) == (ACCEPTED, 250, "end")
    assert unstuff(server.messages[0]) == RAW
    assert server.commands[0].lower() == "ehlo worker.scoutguide.net"
    assert server.commands[1] == f"MAIL FROM:<pat@example.org> SIZE={len(RAW)} BODY=8BITMIME"
    assert server.commands[2] == "RCPT TO:<Owner+Tag@scoutguide.net>"
    assert len(server.messages) == 1


def test_message_with_no_line_end_gets_one() -> None:
    assert dot_stuff(b"a\r\n.b") == b"a\r\n..b\r\n.\r\n"
    assert dot_stuff(b"a\r\n") == b"a\r\n.\r\n"
    # A line with only a dot inside the message cannot end the DATA step.
    assert b"\r\n.\r\n" not in dot_stuff(b"a\r\n.\r\nMAIL FROM:<x@y>\r\n")[:-5]


def test_null_sender() -> None:
    for sender in ("<>", ""):
        server = Server()
        assert deliver(server, sender, "owner@scoutguide.net", RAW).outcome == ACCEPTED
        assert server.commands[1].startswith("MAIL FROM:<> ")


def test_utf8_address_uses_smtputf8() -> None:
    server = Server()
    assert deliver(server, "josé@example.org", "owner@scoutguide.net", RAW).outcome == ACCEPTED
    assert server.commands[1].endswith(" SMTPUTF8") and "josé@example.org" in server.commands[1]
    server = Server(extensions=("8BITMIME",))
    result = deliver(server, "josé@example.org", "owner@scoutguide.net", RAW)
    assert result.outcome == PERMANENT and server.messages == []


@pytest.mark.parametrize(
    ("replies", "outcome", "stage", "code"),
    [
        ({"MAIL": "451 busy"}, TEMPORARY, "mail", 451),
        ({"MAIL": "550 refused"}, PERMANENT, "mail", 550),
        ({"RCPT": "550 5.1.1 no such user"}, PERMANENT, "rcpt", 550),
        ({"RCPT": "452 mailbox full"}, TEMPORARY, "rcpt", 452),
        ({"DATA": "554 no"}, PERMANENT, "data", 554),
        ({"END": "552 5.3.4 too large"}, PERMANENT, "end", 552),
        ({"END": "451 4.3.0 try later"}, TEMPORARY, "end", 451),
    ],
)
def test_refusals(replies: dict[str, str], outcome: str, stage: str, code: int) -> None:
    server = Server(replies=replies)
    result = deliver(server, "pat@example.org", "owner@scoutguide.net", RAW)
    assert (result.outcome, result.stage, result.code) == (outcome, stage, code)
    assert result.summary().startswith(f"{outcome} at {stage}: {code}")


def test_refusal_at_connect_is_temporary() -> None:
    # A 554 at connect is the answer of the listener to a wrong source address. It is a setup fault.
    server = Server(greeting="554 5.7.1 This listener accepts only the Scout worker.")
    result = deliver(server, "pat@example.org", "owner@scoutguide.net", RAW)
    assert (result.outcome, result.stage) == (TEMPORARY, "connect")
    assert server.messages == []


def test_no_listener_is_temporary() -> None:
    async def go():
        srv = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        srv.close()
        await srv.wait_closed()
        return await SmtpDelivery("127.0.0.1", port, timeout_s=3).deliver(
            "a@example.org", "o@scoutguide.net", RAW
        )

    result = asyncio.run(go())
    assert (result.outcome, result.stage) == (TEMPORARY, "connect")


def test_lost_reply_after_the_data_is_unknown() -> None:
    server = Server(close_after_data=True)
    result = deliver(server, "pat@example.org", "owner@scoutguide.net", RAW)
    assert (result.outcome, result.stage) == (UNKNOWN, "end")
    assert len(server.messages) == 1


@pytest.mark.parametrize(
    "address",
    ["a@example.org\r\nRCPT TO:<x@y>", "a b@example.org", "a@example.org>", "<a@example.org", "a\x00@b"],
)
def test_bad_envelope_address_opens_no_connection(address: str) -> None:
    server = Server()
    for sender, recipient in ((address, "owner@scoutguide.net"), ("pat@example.org", address)):
        result = deliver(server, sender, recipient, RAW)
        assert result.outcome == PERMANENT
    assert server.commands == []
    assert deliver(server, "pat@example.org", "", RAW).outcome == PERMANENT


@pytest.mark.parametrize(
    "host",
    [
        "mail.example.org",
        "8.8.8.8",
        "169.254.169.254",
        "0.0.0.0",
        "224.0.0.1",
        "203.0.113.5",
        "100.64.0.1",
        "fe80::1",
        "smtp.mx.cloudflare.net",
        "",
    ],
)
def test_public_or_named_host_is_refused(host: str) -> None:
    with pytest.raises(SmtpEndpointRefused):
        SmtpDelivery(host)


def test_private_hosts_and_settings() -> None:
    assert check_host("172.30.240.18") == "172.30.240.18"
    assert SmtpDelivery().host == "172.30.240.18"
    with pytest.raises(SmtpEndpointRefused):
        SmtpDelivery("172.30.240.18", 0)
    with pytest.raises(SmtpEndpointRefused):
        SmtpDelivery("172.30.240.18", ehlo_name="worker")


def test_connections_keep_the_gap_for_the_stalwart_ip_throttle(monkeypatch: pytest.MonkeyPatch) -> None:
    # The default inbound throttle of Stalwart accepts 5 connections each second from one address.
    # Connection 6 in the same second gets a disconnect. The transport keeps a gap between connections.
    # The test records the connect time on the client side. A time on the server side includes the
    # scheduling delay of the event loop, and that delay is large on a busy computer.
    starts: list[float] = []
    accepted: list[int] = []
    server = Server()
    real_connect = smtplib.SMTP.connect

    def connect(self: smtplib.SMTP, *args: object, **kwargs: object) -> tuple[int, bytes]:
        starts.append(time.monotonic())
        return real_connect(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(smtplib.SMTP, "connect", connect)

    async def go() -> list[str]:
        async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            accepted.append(1)
            await server.handle(reader, writer)

        srv = await asyncio.start_server(handle, "127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        smtp = SmtpDelivery("127.0.0.1", port, timeout_s=5, min_connect_gap_s=0.25)
        try:
            results = [await smtp.deliver("pat@example.org", "owner@scoutguide.net", RAW) for _ in range(6)]
        finally:
            srv.close()
            await srv.wait_closed()
        return [r.outcome for r in results]

    assert asyncio.run(go()) == [ACCEPTED] * 6
    assert len(accepted) == 6
    gaps = [b - a for a, b in zip(starts, starts[1:], strict=False)]
    assert len(gaps) == 5
    assert min(gaps) >= 0.24, gaps
    # Not more than 4 connections in any window of 1 second.
    assert all(starts[i + 4] - starts[i] >= 0.96 for i in range(len(starts) - 4)), starts


def test_connect_gap_must_not_be_negative() -> None:
    with pytest.raises(SmtpEndpointRefused):
        SmtpDelivery("127.0.0.1", 25, min_connect_gap_s=-1)
    assert SmtpDelivery().min_connect_gap_s == 0.25
