"""HTML view and attachment lookup of one message (work package M6, design subsystem-mail.md 9.3, 9.4, 11).

Rules:
- Each function reads only the mail server through JMAP. No function requests an address from a message.
- The browser never gives an account ID or a blob ID. The functions find the blob through the message ID
  and the part ID, in the account of the session user.
- In the shared alerts account, only a message in the Inbox is visible.
- An inline "cid:" image becomes a "data:" address. Limits: raster types only, 2 MB for each image,
  5 MB and 30 images for each message.
- A remote image gets a signed proxy URL only when the caller gives a signer.
- A Junk message gets no proxy URL and no link address.
- The sanitizer runs in a worker thread. A slow document does not stop the event loop.
- dmarc_pass() reads the X-Scout-Edge header that the ingest job wrote. The ingest job removes each
  X-Scout-Edge header of the sender, so a sender cannot write this result.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import Any

from scout.mail.accounts import MailAccess
from scout.mail.edge_verdict import EDGE_HEADER
from scout.mail.jmap import JmapAccount, is_id
from scout.mail.sanitize import (
    MAX_HTML_CHARS,
    MAX_INLINE_IMAGE_BYTES,
    MAX_INLINE_IMAGES,
    MAX_INLINE_TOTAL_BYTES,
    RASTER_TYPES,
    HtmlTooComplex,
    InlineImage,
    Signer,
    clean_cid,
    referenced_cids,
    sanitize_html,
)
from scout.mail.service import MailBadRequest, MailNotFound, MailService

PART_PROPS = ["partId", "blobId", "size", "name", "type", "charset", "disposition", "cid"]
# Each X-Scout-Edge header of the message as text (RFC 8621 section 4.1.3).
EDGE_PROP = f"header:{EDGE_HEADER}:asText:all"
PART_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
# The largest attachment that the content origin serves. Cloudflare accepts 25 MiB for each message.
MAX_ATTACHMENT_BYTES = 26 * 1024 * 1024
# The content origin shows only these types in the browser. Each other type is a download.
INLINE_TYPES = frozenset({"application/pdf", "image/jpeg", "image/png", "image/gif", "image/webp"})
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


@dataclass(frozen=True)
class AttachmentRef:
    """One attachment part of a message in the account of the user."""

    blob_id: str
    name: str
    media_type: str
    size: int


def sender_address(email: dict[str, Any]) -> str | None:
    """Return the address of the first From entry in lower case, or None."""
    for item in email.get("from") or []:
        if isinstance(item, dict) and isinstance(item.get("email"), str):
            address = item["email"].strip().lower()
            if re.fullmatch(r"[^@\s]{1,64}@[^@\s]{1,253}", address):
                return address
    return None


def dmarc_pass(email: dict[str, Any]) -> bool:
    """Return True only when the message has exactly one X-Scout-Edge header with one "dmarc=pass" field.

    A message with no header did not come through the ingest job (for example a draft or a sent
    message). It gets False.
    """
    values = email.get(EDGE_PROP)
    if not isinstance(values, list) or len(values) != 1 or not isinstance(values[0], str):
        return False
    fields = [f.strip().lower() for f in values[0].split(";")]
    return [f for f in fields if f.startswith("dmarc=")] == ["dmarc=pass"]


def _media_type(value: Any) -> str:
    text = value.split(";")[0].strip().lower() if isinstance(value, str) else ""
    return (
        text
        if re.fullmatch(r"[a-z0-9][a-z0-9!#$&^_.+-]{0,126}/[a-z0-9][a-z0-9!#$&^_.+-]{0,126}", text)
        else ""
    )


class MailView:
    """Read the HTML body and the attachments of one message."""

    def __init__(self, service: MailService) -> None:
        self.service = service
        self.client = service.client

    async def _email(
        self, access: MailAccess, scope: str, email_id: str, props: list[str], **extra: Any
    ) -> tuple[JmapAccount, dict[str, Any], dict[str, str]]:
        account = self.service.account(access, scope)
        if not is_id(email_id):
            raise MailBadRequest("The message ID is not valid.")
        boxes = await self.service._visible_mailboxes(account, scope)
        (res,) = await self.client.call(
            account,
            [("Email/get", {"ids": [email_id], "properties": props, "bodyProperties": PART_PROPS, **extra})],
        )
        found = [e for e in res.get("list") or [] if isinstance(e, dict) and e.get("id") == email_id]
        if not found:
            raise MailNotFound("The message does not exist in this account.")
        email = found[0]
        box_ids = {m["id"] for m in boxes}
        if scope == "alerts" and not set((email.get("mailboxIds") or {}).keys()) & box_ids:
            raise MailNotFound("The message does not exist in this account.")
        roles = {m["id"]: m["role"] for m in boxes if isinstance(m.get("role"), str)}
        return account, email, roles

    async def _blob(self, account: JmapAccount, blob_id: str, limit: int) -> bytes:
        data = bytearray()
        async for chunk in self.client.download(account, blob_id, limit):
            data.extend(chunk)
        return bytes(data)

    async def message_html(
        self, access: MailAccess, scope: str, email_id: str, *, signer: Signer | None = None
    ) -> dict[str, Any]:
        """Return the safe HTML of one message, with the sender address, the DMARC result and the Junk state.

        Raise MailNotFound when the message has no HTML part or when the HTML is too complex to sanitize.
        """
        account, email, roles = await self._email(
            access,
            scope,
            email_id,
            ["id", "mailboxIds", "from", "htmlBody", "attachments", "bodyValues", EDGE_PROP],
            fetchHTMLBodyValues=True,
            maxBodyValueBytes=MAX_HTML_CHARS,
        )
        values = email.get("bodyValues") or {}
        raw = None
        truncated = False
        for part in email.get("htmlBody") or []:
            if isinstance(part, dict) and part.get("type") == "text/html":
                value = values.get(part.get("partId")) or {}
                if isinstance(value.get("value"), str):
                    raw = value["value"]
                    truncated = bool(value.get("isTruncated"))
                    break
        if raw is None:
            raise MailNotFound("The message has no HTML part.")
        wanted = referenced_cids(raw)
        inline: dict[str, InlineImage] = {}
        total = 0
        parts = [*(email.get("attachments") or []), *(email.get("htmlBody") or [])]
        for part in parts:
            if not isinstance(part, dict) or not isinstance(part.get("cid"), str) or not wanted:
                continue
            cid = clean_cid(part["cid"])
            media = _media_type(part.get("type"))
            size = part.get("size") if isinstance(part.get("size"), int) else MAX_INLINE_IMAGE_BYTES + 1
            if (
                cid not in wanted
                or cid in inline
                or media not in RASTER_TYPES
                or not is_id(part.get("blobId"))
            ):
                continue
            if size > MAX_INLINE_IMAGE_BYTES or total + size > MAX_INLINE_TOTAL_BYTES:
                continue
            if len(inline) >= MAX_INLINE_IMAGES:
                break
            data = await self._blob(account, part["blobId"], MAX_INLINE_IMAGE_BYTES)
            total += len(data)
            inline[cid] = InlineImage(media, data)
        in_junk = any(roles.get(i) == "junk" for i in (email.get("mailboxIds") or {}))
        # A Junk message never gets a proxy URL and never gets a link address.
        # The sanitizer can need seconds for a large document, so it runs in a worker thread.
        try:
            result = await asyncio.to_thread(
                sanitize_html, raw, inline=inline, signer=None if in_junk else signer, links=not in_junk
            )
        except HtmlTooComplex:
            raise MailNotFound("The message has no safe HTML part.") from None
        return {
            "id": email_id,
            "html": result.html,
            "css": result.css,
            "truncated": truncated or result.truncated,
            "blocked_images": result.blocked_images,
            "proxied_images": result.proxied_images,
            "sender": sender_address(email),
            "dmarc_pass": dmarc_pass(email),
            "junk": in_junk,
        }

    async def sender_info(self, access: MailAccess, scope: str, email_id: str) -> tuple[str, bool]:
        """Return the sender address of one message of the user and its DMARC result (dmarc_pass)."""
        _, email, _ = await self._email(access, scope, email_id, ["id", "mailboxIds", "from", EDGE_PROP])
        address = sender_address(email)
        if address is None:
            raise MailBadRequest("The message has no valid sender address.")
        return address, dmarc_pass(email)

    async def sender(self, access: MailAccess, scope: str, email_id: str) -> str:
        """Return the sender address of one message of the user."""
        return (await self.sender_info(access, scope, email_id))[0]

    async def attachment(self, access: MailAccess, scope: str, email_id: str, part_id: str) -> AttachmentRef:
        """Return the blob of one attachment part. Raise MailNotFound when the message has no such part."""
        if not isinstance(part_id, str) or not PART_ID_RE.fullmatch(part_id):
            raise MailBadRequest("The part ID is not valid.")
        _, email, _ = await self._email(access, scope, email_id, ["id", "mailboxIds", "attachments"])
        for part in email.get("attachments") or []:
            if isinstance(part, dict) and part.get("partId") == part_id and is_id(part.get("blobId")):
                size = part.get("size") if isinstance(part.get("size"), int) else 0
                if size > MAX_ATTACHMENT_BYTES:
                    raise MailBadRequest("The attachment is too large.")
                name = part.get("name") if isinstance(part.get("name"), str) else ""
                name = _CONTROL_RE.sub("", name).strip()[:255] or "attachment"
                return AttachmentRef(part["blobId"], name, _media_type(part.get("type")), size)
        raise MailNotFound("The message has no attachment with this part ID.")
