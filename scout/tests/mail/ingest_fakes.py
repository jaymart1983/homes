"""Fakes for the M3 ingest tests: an R2 S3 API behind the egress interface, and a mail server.

FakeR2 answers the three S3 calls of scout.mail.r2 (ListObjectsV2 with pages, GetObject, DeleteObject).
FakeMailServer is the SMTP side and the JMAP side of Stalwart in one object, so a test can count the
copies of each message in the mailboxes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit
from xml.sax.saxutils import escape

from scout.egress.mail_smtp import ACCEPTED, PERMANENT, TEMPORARY, UNKNOWN, SmtpResult
from scout.mail.edge_verdict import scan_headers

ACCOUNT_ID = "0123456789abcdef0123456789abcdef"
BUCKET = "scout-mail-inbound"
HOST = f"{ACCOUNT_ID}.r2.cloudflarestorage.com"


def make_key(n: int, day: str = "20261114") -> str:
    return f"inbound/{day}T18{n // 60000 % 60:02d}{n // 1000 % 60:02d}{n % 1000:03d}Z-{n:032x}.eml"


def make_message(
    n: int,
    *,
    to: str = "owner@scoutguide.net",
    sender: str = "pat@example.org",
    auth: str
    | None = "mx.cloudflare.net; dkim=pass header.d=example.org; dmarc=pass header.from=example.org;"
    " spf=pass smtp.mailfrom=example.org",
    extra_headers: tuple[str, ...] = (),
    body: bytes = b"Hello. The open house is on Saturday.\r\n",
) -> bytes:
    lines = []
    if auth is not None:
        lines.append(f"Authentication-Results: {auth}")
    lines += [
        "Received: from mail.example.org by mx.cloudflare.net",
        *extra_headers,
        f"From: Pat Sender <{sender}>",
        f"To: {to}",
        f"Subject: message {n}",
        f"Message-ID: <m3-{n}@example.org>",
    ]
    return "\r\n".join(lines).encode() + b"\r\n\r\n" + body


@dataclass
class Resp:
    status_code: int
    headers: dict[str, str] = field(default_factory=dict)
    content: bytes = b""


class FakeR2:
    """An egress client that answers as the R2 S3 API of one bucket."""

    def __init__(self, page_size: int = 1000) -> None:
        self.objects: dict[str, tuple[bytes, dict[str, str]]] = {}
        self.page_size = page_size
        self.calls: list[tuple[str, str]] = []
        self.down = False
        self.status: int | None = None
        self.fail_delete = False
        self.list_pages = 0

    def put(self, key: str, data: bytes, *, mail_from: str = "pat@example.org", rcpt_to: str) -> None:
        meta = {
            "edge-version": "1",
            "mail-from": quote(mail_from, safe="!#$&'()*+,/:;=?@[]<>-._~"),
            "rcpt-to": quote(rcpt_to, safe="!#$&'()*+,/:;=?@[]<>-._~"),
            "raw-size": str(len(data)),
            "received-at": "2026-11-14T18:30:05.123Z",
        }
        self.objects[key] = (data, meta)

    async def request(
        self, method: str, url: str, *, provider_key: str, run_id: int | None, **kwargs: Any
    ) -> Resp:
        parts = urlsplit(url)
        assert parts.scheme == "https" and parts.netloc == HOST, url
        assert provider_key == "r2-mail-inbound" and run_id is None
        headers = {k.lower(): v for k, v in dict(kwargs.get("headers") or {}).items()}
        assert headers["authorization"].startswith("AWS4-HMAC-SHA256 Credential=")
        assert re.fullmatch(r"[0-9]{8}T[0-9]{6}Z", headers["x-amz-date"])
        self.calls.append((method, parts.path))
        if self.down:
            raise RuntimeError("network down")
        if self.status is not None:
            return Resp(self.status)
        if parts.path == f"/{BUCKET}" and method == "GET":
            return self._list(parse_qs(parts.query))
        key = parts.path[len(f"/{BUCKET}/") :]
        if method == "GET":
            if key not in self.objects:
                return Resp(404)
            data, meta = self.objects[key]
            headers_out = {"content-length": str(len(data)), "content-type": "message/rfc822"}
            headers_out.update({f"x-amz-meta-{k}": v for k, v in meta.items()})
            return Resp(200, headers_out, data)
        if method == "DELETE":
            if self.fail_delete:
                return Resp(503)
            self.objects.pop(key, None)
            return Resp(204)
        raise AssertionError(f"unexpected request {method} {parts.path}")

    def _list(self, query: dict[str, list[str]]) -> Resp:
        assert query["list-type"] == ["2"]
        prefix = query.get("prefix", [""])[0]
        after = query.get("continuation-token", [""])[0]
        keys = sorted(k for k in self.objects if k.startswith(prefix) and k > after)
        page = keys[: self.page_size]
        truncated = len(keys) > len(page)
        self.list_pages += 1
        body = ['<?xml version="1.0" encoding="UTF-8"?>']
        body.append('<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">')
        body.append(f"<Name>{BUCKET}</Name><IsTruncated>{'true' if truncated else 'false'}</IsTruncated>")
        for key in page:
            size = len(self.objects[key][0])
            body.append(f"<Contents><Key>{escape(key)}</Key><Size>{size}</Size></Contents>")
        if truncated:
            body.append(f"<NextContinuationToken>{escape(page[-1])}</NextContinuationToken>")
        body.append("</ListBucketResult>")
        return Resp(200, {"content-type": "application/xml"}, "".join(body).encode())


@dataclass
class Stored:
    recipient: str
    mailbox: str
    sender: str
    data: bytes
    at: datetime | None = None

    def header(self, name: str) -> list[str]:
        fields, _ = scan_headers(self.data)
        return [f.text() for f in fields if f.name == name.lower()]


class FakeMailServer:
    """The SMTP listener and the mailboxes of the mail server.

    mode: "ok" (250), "down" (no connection), "tempfail" (451), "reject" (550), "lost" (the server
    stores the message, but the client gets no reply), "drop" (no reply and no stored message).
    """

    def __init__(self) -> None:
        self.messages: list[Stored] = []
        self.mode = "ok"
        self.smtp_calls = 0
        self.find_calls = 0
        self.import_fails = False
        self.find_fails = False

    async def deliver(self, sender: str, recipient: str, data: bytes) -> SmtpResult:
        self.smtp_calls += 1
        if self.mode == "down":
            return SmtpResult(TEMPORARY, "connect", None, "ConnectionRefusedError")
        if self.mode == "tempfail":
            return SmtpResult(TEMPORARY, "end", 451, "try again later")
        if self.mode == "reject":
            return SmtpResult(PERMANENT, "rcpt", 550, "no such user")
        if self.mode == "drop":
            return SmtpResult(UNKNOWN, "end", None, "TimeoutError")
        self.messages.append(Stored(recipient, "Inbox", sender, data))
        if self.mode == "lost":
            return SmtpResult(UNKNOWN, "end", None, "TimeoutError")
        return SmtpResult(ACCEPTED, "end", 250, "queued")

    async def find_by_key(self, r2_key: str, since: datetime) -> bool:
        self.find_calls += 1
        if self.find_fails:
            raise RuntimeError("jmap down")
        return any(m.header("X-Scout-R2-Key") == [r2_key] for m in self.messages)

    async def import_held(self, slot: str, data: bytes, received_at: datetime) -> None:
        if self.import_fails:
            raise RuntimeError("import failed")
        self.messages.append(Stored(slot, "Held", "", data, received_at))

    def copies(self) -> dict[str, int]:
        """Return the count of stored messages for each R2 key."""
        counts: dict[str, int] = {}
        for m in self.messages:
            (key,) = m.header("X-Scout-R2-Key")
            counts[key] = counts.get(key, 0) + 1
        return counts
