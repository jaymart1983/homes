"""SMTP delivery to the Stalwart mail server on the internal network mail-ingest (work package M3).

Design: subsystem-mail.md sections 5.2 and 5.3. The ingest job of the worker delivers each inbound
message to the SMTP delivery listener of Stalwart. The fixed address of that listener is 172.30.240.18:25
(scout/ops/mail/stalwart/README.md, "Fixed addresses"). The network has no internet route.

This is not an internet request, so the provider allowlist and the request ledger of http.py do not apply.
This module has its own narrow rules, as mail_jmap.py has:
1. The host must be an IP address. A name needs a DNS query, and DNS could point it to the internet.
2. The address must be private (RFC 1918, unique local IPv6) or loopback. Each other address is
   refused. So this module can never reach a public mail server.
3. The module sends one message to one recipient in one session. It uses no TLS and no sign-in,
   because the listener accepts only the fixed worker address on a private network.
   The default inbound throttle of Stalwart accepts 5 connections each second from one address.
   So the module keeps a gap of min_connect_gap_s (default 0.25 s) between two connections.
4. The module does not change the message bytes. It only adds the dot stuffing of SMTP.

The result tells the caller what is known about the delivery:
- accepted: the server sent 250 after the message data.
- temporary: the server did not accept the message. A later attempt can succeed (4xx, no connection).
- permanent: the server refused the message with a 5xx reply.
- unknown: the connection failed after the message data left. The server possibly accepted the message.
  The caller must check the mailbox before it sends the message again.

No log line of this module holds an address or a message byte.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import smtplib
import threading
import time
from dataclasses import dataclass

DEFAULT_HOST = "172.30.240.18"
DEFAULT_PORT = 25
# A bare name gives the spam tag HELO_NOT_FQDN at Stalwart (README, "Contract for the ingest job").
DEFAULT_EHLO_NAME = "worker.scoutguide.net"
DEFAULT_TIMEOUT_S = 120.0
# Stalwart refuses connection 6 in one second from one address ("Sender IP throttle", 5 each second).
# A gap of 0.25 s gives at most 4 connections in each second.
DEFAULT_CONNECT_GAP_S = 0.25
REPLY_TEXT_MAX = 200

ACCEPTED = "accepted"
TEMPORARY = "temporary"
PERMANENT = "permanent"
UNKNOWN = "unknown"

# The private ranges of RFC 1918, the unique local IPv6 range and loopback. No other address is permitted.
_ALLOWED_NETWORKS = tuple(
    ipaddress.ip_network(net)
    for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "fc00::/7", "::1/128")
)
_EHLO_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9-]{0,62})(\.[A-Za-z0-9]([A-Za-z0-9-]{0,62}))+$")
# An envelope address must not hold a character that can end the command or the address.
_BAD_ADDRESS_RE = re.compile(r"[\x00-\x20\x7f<>]")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]+")
_DOT_RE = re.compile(rb"(?m)^\.")


class SmtpEndpointRefused(RuntimeError):
    """The configured SMTP endpoint breaks a rule of this module. No connection was opened."""


@dataclass(frozen=True)
class SmtpResult:
    """The result of one delivery. stage is connect, mail, rcpt, data or end."""

    outcome: str
    stage: str
    code: int | None = None
    text: str = ""

    def summary(self) -> str:
        """Return a short text for a status row, for example "permanent at rcpt: 550 no such user"."""
        code = f" {self.code}" if self.code is not None else ""
        text = f" {self.text}" if self.text else ""
        return f"{self.outcome} at {self.stage}:{code}{text}"[:REPLY_TEXT_MAX]


def check_host(host: str) -> str:
    """Return the address in normal form. Raise SmtpEndpointRefused when it breaks a rule."""
    try:
        address = ipaddress.ip_address(host.strip())
    except ValueError:
        raise SmtpEndpointRefused(
            "The SMTP host must be an IP address on a private network, for example 172.30.240.18."
        ) from None
    if not any(address.version == net.version and address in net for net in _ALLOWED_NETWORKS):
        raise SmtpEndpointRefused("The SMTP host must be a private or loopback address.")
    return str(address)


def _clean(text: bytes | str) -> str:
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    return _CONTROL_RE.sub(" ", text).strip()[:REPLY_TEXT_MAX]


def _classify(code: int, text: bytes, stage: str) -> SmtpResult:
    if 500 <= code < 600:
        return SmtpResult(PERMANENT, stage, code, _clean(text))
    return SmtpResult(TEMPORARY, stage, code, _clean(text))


def dot_stuff(data: bytes) -> bytes:
    """Return the message in SMTP DATA form: dot stuffing, CRLF at the end, then the end line."""
    out = _DOT_RE.sub(b"..", data)
    if not out.endswith(b"\r\n"):
        out += b"\r\n"
    return out + b".\r\n"


class SmtpDelivery:
    """Deliver messages to one SMTP listener on a private network."""

    def __init__(
        self,
        host: str = DEFAULT_HOST,
        port: int = DEFAULT_PORT,
        *,
        ehlo_name: str = DEFAULT_EHLO_NAME,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        min_connect_gap_s: float = DEFAULT_CONNECT_GAP_S,
    ) -> None:
        self.host = check_host(host)
        if not 0 <= min_connect_gap_s <= 10:
            raise SmtpEndpointRefused("The connect gap must be a number of seconds from 0 to 10.")
        if not isinstance(port, int) or not 1 <= port <= 65535:
            raise SmtpEndpointRefused("The SMTP port must be a number from 1 to 65535.")
        if not _EHLO_RE.fullmatch(ehlo_name):
            raise SmtpEndpointRefused("The EHLO name must be a fully qualified host name.")
        self.port = port
        self.ehlo_name = ehlo_name
        self.timeout_s = timeout_s
        self.min_connect_gap_s = float(min_connect_gap_s)
        self._gap_lock = threading.Lock()
        self._last_connect: float | None = None

    def __repr__(self) -> str:
        return f"SmtpDelivery(host={self.host!r}, port={self.port})"

    async def deliver(self, sender: str, recipient: str, data: bytes) -> SmtpResult:
        """Deliver one message. sender is the envelope sender, "<>" or "" for a null sender."""
        return await asyncio.to_thread(self._deliver, sender, recipient, data)

    def _deliver(self, sender: str, recipient: str, data: bytes) -> SmtpResult:
        sender = "" if sender.strip() in ("", "<>") else sender.strip()
        recipient = recipient.strip()
        if _BAD_ADDRESS_RE.search(sender) or not recipient or _BAD_ADDRESS_RE.search(recipient):
            return SmtpResult(
                PERMANENT, "mail", None, "The envelope address has a character that is not valid."
            )
        smtp = smtplib.SMTP(timeout=self.timeout_s)
        try:
            return self._session(smtp, sender, recipient, data)
        finally:
            try:
                smtp.close()
            except OSError:
                pass

    def _connect(self, smtp: smtplib.SMTP) -> tuple[int, bytes]:
        """Open the connection one gap or more after the end of the last connect.

        The lock makes parallel deliveries connect in turn. The time of the last connect is the time
        after connect() returns or fails. Thus the server sees two connections at least one gap apart,
        also when a thread or the connect is slow.
        """
        with self._gap_lock:
            if self._last_connect is not None:
                wait = self._last_connect + self.min_connect_gap_s - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
            try:
                return smtp.connect(self.host, self.port)
            finally:
                self._last_connect = time.monotonic()

    def _session(self, smtp: smtplib.SMTP, sender: str, recipient: str, data: bytes) -> SmtpResult:
        stage = "connect"
        try:
            code, text = self._connect(smtp)
            if code != 220:
                # A refusal at connect is a fault of the setup, not of this message. Try again later.
                return SmtpResult(TEMPORARY, stage, code, _clean(text))
            code, text = smtp.ehlo(self.ehlo_name)
            if not 200 <= code < 300:
                return SmtpResult(TEMPORARY, stage, code, _clean(text))
            options = [f"SIZE={len(data)}"] if smtp.has_extn("size") else []
            if smtp.has_extn("8bitmime"):
                options.append("BODY=8BITMIME")
            if not (sender + recipient).isascii():
                if not smtp.has_extn("smtputf8"):
                    return SmtpResult(PERMANENT, "mail", None, "The server does not support SMTPUTF8.")
                options.append("SMTPUTF8")
                smtp.command_encoding = "utf-8"
            stage = "mail"
            code, text = smtp.docmd("MAIL", f"FROM:<{sender}>" + "".join(f" {o}" for o in options))
            if code != 250:
                return _classify(code, text, stage)
            stage = "rcpt"
            code, text = smtp.docmd("RCPT", f"TO:<{recipient}>")
            if code not in (250, 251):
                return _classify(code, text, stage)
            stage = "data"
            code, text = smtp.docmd("DATA")
            if code != 354:
                return _classify(code, text, stage)
        except (OSError, smtplib.SMTPException) as exc:
            # No message byte left. The server did not accept the message.
            return SmtpResult(TEMPORARY, stage, None, type(exc).__name__)
        stage = "end"
        try:
            smtp.send(dot_stuff(data))
            code, text = smtp.getreply()
        except (OSError, smtplib.SMTPException) as exc:
            # The message data left. The server possibly accepted it.
            return SmtpResult(UNKNOWN, stage, None, type(exc).__name__)
        if code == 250:
            try:
                smtp.docmd("QUIT")
            except (OSError, smtplib.SMTPException):
                pass
            return SmtpResult(ACCEPTED, stage, code, _clean(text))
        if code < 0:
            return SmtpResult(UNKNOWN, stage, None, "no reply")
        return _classify(code, text, stage)
