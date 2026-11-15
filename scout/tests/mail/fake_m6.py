"""Fake Stalwart for the M6 tests: HTML body values, attachment parts and the blob download path."""

from __future__ import annotations

import email
import email.policy
import re
from pathlib import Path
from typing import Any

import httpx

from tests.mail.fake_jmap import FakeAccount, FakeJmap

HOSTILE_DIR = Path(__file__).resolve().parent / "hostile"
NEWSLETTER = Path(__file__).resolve().parent / "samples" / "newsletter.eml"
# A message with 200,000 nested elements. The sanitizer must refuse it. It is not in the hostile set,
# because it has no HTML view.
NESTED_200K = Path(__file__).resolve().parent / "hostile_slow" / "43-nested-200k.eml"
EDGE_PROP = "header:X-Scout-Edge:asText:all"


def hostile_files() -> list[Path]:
    return sorted(HOSTILE_DIR.glob("*.eml"))


class FakeJmapM6(FakeJmap):
    def __init__(self) -> None:
        super().__init__()
        self.paths: list[str] = []
        self.hosts: set[str] = set()

    def add_eml(self, account_id: str, raw: bytes, **kwargs: Any) -> dict[str, Any]:
        """Add one RFC 5322 message. The parts become JMAP body parts with blobs."""
        msg = email.message_from_bytes(raw, policy=email.policy.default)
        html = None
        text = ""
        parts = []
        for n, part in enumerate(msg.walk()):
            if part.is_multipart():
                continue
            kind = part.get_content_type()
            disposition = part.get_content_disposition()
            if kind == "text/html" and html is None and disposition != "attachment":
                html = part.get_content()
            elif kind == "text/plain" and not text and disposition != "attachment":
                text = part.get_content()
            else:
                data = part.get_payload(decode=True) or b""
                cid = part.get("Content-ID")
                parts.append(
                    {
                        "partId": f"p{n}",
                        "blobId": self.add_blob(account_id, data, kind),
                        "size": len(data),
                        "name": part.get_filename(),
                        "type": kind,
                        "charset": None,
                        "disposition": disposition,
                        "cid": cid.strip("<>") if cid else None,
                    }
                )
        frm = msg.get("From")
        address = frm.addresses[0] if frm is not None and frm.addresses else None
        sender = (address.display_name, address.addr_spec) if address else ("", "nobody@hostile.test")
        item = self.add_email(
            account_id, str(msg.get("Subject", "")), text, sender=sender, html_body=html or None, **kwargs
        )
        item["attachments"] = parts
        item["hasAttachment"] = any(p["disposition"] == "attachment" for p in parts)
        item["messageId"] = [str(msg.get("Message-ID", "")).strip().strip("<>")]
        # The values of the X-Scout-Edge headers. The ingest job leaves exactly one.
        item["_edge"] = [" " + str(v) for v in msg.get_all("X-Scout-Edge") or []]
        return item

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.paths.append(request.url.path)
        self.hosts.add(request.url.host)
        m = re.fullmatch(r"/jmap/download/([^/]+)/([^/]+)/blob", request.url.path)
        if request.method == "GET" and m:
            key = request.headers.get("authorization", "").removeprefix("Bearer ")
            if self.keys.get(key) != m.group(1):
                return httpx.Response(401 if key not in self.keys else 404)
            blob = self.accounts[m.group(1)].blobs.get(m.group(2))
            if blob is None:
                return httpx.Response(404)
            return httpx.Response(200, content=blob[0], headers={"Content-Type": blob[1]})
        return super().handle(request)

    def _Email_get(self, acc: FakeAccount, args: dict[str, Any]) -> dict[str, Any]:
        res = super()._Email_get(acc, args)
        if args.get("fetchHTMLBodyValues"):
            limit = args.get("maxBodyValueBytes") or 10**9
            for item in res["list"]:
                html = acc.emails[item["id"]].get("_html")
                if html and "bodyValues" in item:
                    item["bodyValues"]["2"] = {"value": html[:limit], "isTruncated": len(html) > limit}
        if EDGE_PROP in (args.get("properties") or []):
            for item in res["list"]:
                item[EDGE_PROP] = list(acc.emails[item["id"]].get("_edge") or [])
        return res
