"""Send service of the mail API: drafts, attachments, reply headers and the send step (work package M7a).

Design: subsystem-mail.md sections 6.1, 9.1 and 9.2. The limits come from scout/contracts/mail-relay.json.
tests/mail/test_compose.py fails when a limit here differs from the contract.

Rules:
- The sender is always the own address of the session user. The browser cannot set From, Sender,
  Message-ID, In-Reply-To or References. The shared alerts account never sends.
- A draft is a message in the Drafts folder with the keyword $draft. JMAP cannot change a stored
  message. So each save makes a new message and then removes the earlier draft.
- A reply gets In-Reply-To and References from the stored source message. The service reads them from
  the mail server. A second save of the same draft keeps them.
- The Date header is the time of the last save. The compose screen saves the draft immediately before
  the send call.
- The send step uses a send ledger (ops.mail_send). The ledger key is the Message-ID of the draft.
  Each save gives the draft a new random Message-ID, so the key names exactly one stored message.
  The JMAP Email ID is not the key, because a mail server can give the ID of a removed message to a
  new message. The ledger gives one claim for each key. Two fast send requests with the same draft
  give one message.
- A save or a delete of a draft first retires its key in the ledger. The claim and the retire step use
  the same lock, so exactly one of the two gets the key. A retired key can never send. A key in the
  send step can never retire. So the destroy call never removes a message that left.
- When the answer of the mail server is lost, the result of the send is not known. The claim stays in
  the state "sending". A later send request first looks for proof on the mail server (a submission of
  the draft, or the draft in Sent with no $draft keyword). With proof, it reports "sent" and sends
  nothing. Without proof, it waits STALE_CLAIM_S seconds from the claim time before it sends again.
- The size checks run when a draft is saved and again before the send. A draft above a limit gets a
  clear error and no send.
- The mail body is plain text (release 1).
- The server never opens a link and never reads an address from a message as a request target.
"""

from __future__ import annotations

import logging
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from scout.egress.mail_jmap import MailAuthFailed, MailEndpointRefused, MailRequestRefused
from scout.mail.accounts import MailAccess
from scout.mail.jmap import USING_SUBMISSION, JmapAccount, JmapClient, JmapMethodError, is_id, ref
from scout.mail.service import (
    MailBadRequest,
    MailError,
    MailNotFound,
    _addresses,
    _role_id,
    _text,
)

log = logging.getLogger("scout.mail.compose")

# Limits of scout/contracts/mail-relay.json, block "compose".
MAX_MESSAGE_BYTES = 25165824
MAX_ATTACHMENTS_BYTES = 17825792
MAX_RECIPIENTS = 50
MAX_SUBJECT_CHARS = 998
# Limits of this module.
MAX_BODY_BYTES = 1024 * 1024
MAX_ATTACHMENTS = 20
MAX_NAME_CHARS = 200
MAX_FILE_NAME_CHARS = 255
MAX_REFERENCES = 20
MAX_SENDS_PER_DAY = 50
# Wait time before a claim with an unknown result can send again. It is much longer than the
# request timeout of the JMAP transport (20 seconds).
STALE_CLAIM_S = 120.0

_LOCAL_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+/=?^_`{|}~.-]{1,64}$")
_DOMAIN_RE = re.compile(
    r"^(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+(?:[A-Za-z]{2,63}|xn--[A-Za-z0-9-]{1,59})$"
)
# A Message-ID value in JMAP form: no angle brackets, no space, printable ASCII only.
_MESSAGE_ID_RE = re.compile(r"^[\x21-\x3b\x3d\x3f\x41-\x7e]{1,200}@[\x21-\x3b\x3d\x3f\x41-\x7e]{1,255}$")
_TYPE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]{0,126}/[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]{0,126}$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f  ]")
_BODY_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_TOKEN_RE = re.compile(r"[^A-Za-z0-9]")

DRAFT_PROPS = ["id", "mailboxIds", "keywords", "messageId", "inReplyTo", "references"]
SOURCE_PROPS = ["id", "mailboxIds", "messageId", "inReplyTo", "references"]
PART_PROPS = ["partId", "blobId", "size", "name", "type", "disposition"]
SEND_PROPS = [
    "id",
    "receivedAt",
    "messageId",
    "mailboxIds",
    "keywords",
    "from",
    "sender",
    "to",
    "cc",
    "bcc",
    "subject",
    "size",
    "attachments",
]
# SetError types of EmailSubmission/set (RFC 8621 section 7.5) with the text for the user.
_REJECT_TEXT = {
    "tooManyRecipients": "The mail server refused the message: it has too many recipients.",
    "noRecipients": "The mail server refused the message: it has no recipient.",
    "invalidRecipients": "The mail server refused the message: one recipient address is not valid.",
    "forbiddenMailFrom": "The mail server refused the sender address.",
    "forbiddenFrom": "The mail server refused the sender address.",
    "forbiddenToSend": "The mail server does not permit this account to send mail.",
    "tooLarge": "The mail server refused the message: it is too large.",
    "overQuota": "The mail server refused the message: the account is above its quota.",
    "invalidEmail": "The mail server refused the message: the draft is not a valid message.",
}
# JMAP method errors that prove that the server did not run the method (RFC 8620 section 3.6.2).
_NOT_RUN_ERRORS = frozenset(
    {
        "unknownMethod",
        "invalidArguments",
        "invalidResultReference",
        "forbidden",
        "accountNotFound",
        "accountNotSupportedByMethod",
        "accountReadOnly",
        "requestTooLarge",
        "stateMismatch",
    }
)


class ComposeInvalid(MailBadRequest):
    """A draft value is not valid. The text says which value."""


class ComposeTooLarge(MailError):
    """The message or its attachments are above a compose limit."""


class SendConflict(MailError):
    """The draft is in the send step, or it was sent. It cannot change."""


class SendRateLimited(MailError):
    """The user reached the daily send limit."""


class SendRejected(MailError):
    """The mail server refused the submission. No message left."""


@dataclass(frozen=True)
class Address:
    email: str
    name: str | None = None


@dataclass(frozen=True)
class AttachmentRef:
    """One uploaded file of the own account (blob ID from upload()), with its name and media type."""

    blob_id: str
    name: str
    type: str = "application/octet-stream"


@dataclass(frozen=True)
class ReplySource:
    """The message that the draft answers. scope is "own" or "alerts"."""

    scope: str
    email_id: str


@dataclass(frozen=True)
class DraftInput:
    to: tuple[Address, ...] = ()
    cc: tuple[Address, ...] = ()
    bcc: tuple[Address, ...] = ()
    subject: str = ""
    body: str = ""
    attachments: tuple[AttachmentRef, ...] = ()
    reply: ReplySource | None = None
    replace_id: str | None = None


@dataclass(frozen=True)
class Claim:
    """Result of SendLedger.claim().

    outcome:
      "new"       The caller has the claim and must send now.
      "takeover"  An earlier claim had no result for stale_s seconds. The caller has it now and must send.
      "busy"      Another request has the claim. Do not send.
      "sent"      The draft was sent. Do not send.
      "limit"     The user reached the daily limit. No claim was made. Do not send.
      "retired"   A save or a delete has the draft and removes it. Do not send.
    """

    outcome: str
    id: int | None


class SendLedger(Protocol):
    """The send ledger. scout.mail.outbox.PgSendLedger keeps it in ops.mail_send."""

    async def state(self, slot: str, key: str | None) -> str | None: ...

    async def claim(
        self,
        user_id: int,
        slot: str,
        key: str,
        draft_id: str,
        recipients: int,
        size: int,
        *,
        daily_limit: int,
        stale_s: float,
    ) -> Claim: ...

    async def retire(self, user_id: int, slot: str, key: str | None, draft_id: str) -> bool:
        """Give the draft to a save or a delete. Return False when the key is in "sending" or "sent".

        After True, each claim of the key gives "retired". The caller can then remove the draft.
        """
        ...

    async def finish(self, claim_id: int, submission_id: str | None) -> None: ...

    async def fail(self, claim_id: int, error_type: str) -> None: ...

    async def confirm(self, slot: str, key: str | None) -> None: ...


def limits() -> dict[str, int]:
    """Return the compose limits for the compose screen."""
    return {
        "max_message_bytes": MAX_MESSAGE_BYTES,
        "max_attachments_bytes": MAX_ATTACHMENTS_BYTES,
        "max_attachments": MAX_ATTACHMENTS,
        "max_recipients": MAX_RECIPIENTS,
        "max_subject_chars": MAX_SUBJECT_CHARS,
        "max_body_bytes": MAX_BODY_BYTES,
        "max_sends_per_day": MAX_SENDS_PER_DAY,
    }


# ---------------------------------------------------------------- checks of the input


def _mib(value: int) -> str:
    return f"{value // (1024 * 1024)} MiB"


def valid_address(email: Any) -> bool:
    """Return True when the text is one plain mail address (ASCII, with a domain that has a dot)."""
    if not isinstance(email, str) or len(email) > 254 or email.count("@") != 1:
        return False
    local, domain = email.split("@")
    if not _LOCAL_RE.fullmatch(local) or local.startswith(".") or local.endswith(".") or ".." in local:
        return False
    return len(domain) <= 253 and _DOMAIN_RE.fullmatch(domain) is not None


def _clean_name(value: Any, limit: int = MAX_NAME_CHARS) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or _CONTROL_RE.search(value) or len(value) > limit:
        raise ComposeInvalid("A recipient name is not valid. Use one line of 200 characters or fewer.")
    return value.strip() or None


def _clean_recipients(draft: DraftInput) -> dict[str, list[dict[str, str | None]]]:
    """Check each address. Remove an address that occurs a second time in To, Cc and Bcc."""
    seen: set[str] = set()
    out: dict[str, list[dict[str, str | None]]] = {"to": [], "cc": [], "bcc": []}
    for field in ("to", "cc", "bcc"):
        for item in getattr(draft, field):
            if not isinstance(item, Address) or not valid_address(item.email):
                raise ComposeInvalid(f"One address in the field {field} is not a valid mail address.")
            name = _clean_name(item.name)
            key = item.email.lower()
            if key in seen:
                continue
            seen.add(key)
            out[field].append({"name": name, "email": item.email})
    if len(seen) > MAX_RECIPIENTS:
        raise ComposeInvalid(f"A message can have {MAX_RECIPIENTS} recipients at most.")
    return out


def _clean_subject(value: Any) -> str:
    if not isinstance(value, str) or _CONTROL_RE.search(value):
        raise ComposeInvalid("The subject must be one line of text.")
    if len(value) > MAX_SUBJECT_CHARS:
        raise ComposeInvalid(f"The subject must have {MAX_SUBJECT_CHARS} characters or fewer.")
    return value.strip()


def _clean_body(value: Any) -> str:
    if not isinstance(value, str):
        raise ComposeInvalid("The message text is not valid.")
    text = _BODY_CONTROL_RE.sub("", value.replace("\r\n", "\n").replace("\r", "\n"))
    if len(text.encode("utf-8", "replace")) > MAX_BODY_BYTES:
        raise ComposeInvalid(f"The message text is larger than {_mib(MAX_BODY_BYTES)}.")
    return text


def _clean_attachments(items: tuple[AttachmentRef, ...]) -> list[dict[str, str]]:
    if len(items) > MAX_ATTACHMENTS:
        raise ComposeInvalid(f"A message can have {MAX_ATTACHMENTS} attachments at most.")
    out = []
    for item in items:
        if not isinstance(item, AttachmentRef) or not is_id(item.blob_id):
            raise ComposeInvalid("An attachment ID is not valid.")
        name = item.name
        if not isinstance(name, str) or _CONTROL_RE.search(name) or len(name) > MAX_FILE_NAME_CHARS:
            raise ComposeInvalid("An attachment name is not valid.")
        name = name.replace("/", "_").replace("\\", "_").strip() or "attachment"
        if not isinstance(item.type, str) or not _TYPE_RE.fullmatch(item.type):
            raise ComposeInvalid("An attachment media type is not valid.")
        out.append({"blobId": item.blob_id, "type": item.type, "name": name, "disposition": "attachment"})
    return out


def _message_ids(value: Any) -> list[str]:
    """Return the valid Message-ID values of a JMAP header list. Drop each other value."""
    if not isinstance(value, list):
        return []
    return [v for v in value if isinstance(v, str) and _MESSAGE_ID_RE.fullmatch(v)]


def thread_headers(source: dict[str, Any]) -> tuple[list[str] | None, list[str] | None]:
    """Return (In-Reply-To, References) for a reply to the source message (RFC 5322 section 3.6.4).

    References is the References of the source (or its In-Reply-To when it has no References) plus the
    Message-ID of the source. A long list keeps the first ID and the last IDs.
    """
    own = _message_ids(source.get("messageId"))[:1]
    if not own:
        return None, _message_ids(source.get("references"))[-MAX_REFERENCES:] or None
    earlier = _message_ids(source.get("references")) or _message_ids(source.get("inReplyTo"))
    refs = [r for r in dict.fromkeys(earlier) if r != own[0]] + own
    if len(refs) > MAX_REFERENCES:
        refs = refs[:1] + refs[-(MAX_REFERENCES - 1) :]
    return own, refs


def _is_draft(email: dict[str, Any], drafts_id: str | None) -> bool:
    boxes = email.get("mailboxIds") or {}
    return drafts_id is not None and drafts_id in boxes and bool((email.get("keywords") or {}).get("$draft"))


def ledger_key(email: dict[str, Any]) -> str | None:
    """Return the ledger key of a stored draft: its one Message-ID. None when it has no valid one."""
    ids = email.get("messageId")
    if (
        isinstance(ids, list)
        and len(ids) == 1
        and isinstance(ids[0], str)
        and _MESSAGE_ID_RE.fullmatch(ids[0])
    ):
        return ids[0]
    return None


def _first(res: dict[str, Any]) -> dict[str, Any] | None:
    found = [e for e in res.get("list") or [] if isinstance(e, dict)]
    return found[0] if found else None


def _token(value: Any) -> str:
    """Return a server error type as a short word with letters and digits only."""
    return _TOKEN_RE.sub("", value if isinstance(value, str) else "")[:40] or "unknown"


def _attachment_total(email: dict[str, Any]) -> int:
    total = 0
    for part in email.get("attachments") or []:
        if isinstance(part, dict) and isinstance(part.get("size"), int):
            total += max(0, part["size"])
    return total


def _stored_attachments(email: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the attachment parts of a stored message, in the stored order, for the compose screen."""
    return [
        {
            "blob_id": p.get("blobId"),
            "name": _text(p.get("name"), MAX_FILE_NAME_CHARS),
            "type": _text(p.get("type"), 255),
            "size": p.get("size"),
        }
        for p in email.get("attachments") or []
        if isinstance(p, dict) and is_id(p.get("blobId"))
    ]


def check_size(email: dict[str, Any]) -> tuple[int, int]:
    """Return (message bytes, attachment bytes). Raise ComposeTooLarge above a compose limit."""
    size = email.get("size") if isinstance(email.get("size"), int) else 0
    total = _attachment_total(email)
    if total > MAX_ATTACHMENTS_BYTES:
        raise ComposeTooLarge(
            f"The attachments have {total} bytes in total. The limit is {MAX_ATTACHMENTS_BYTES} bytes"
            f" ({_mib(MAX_ATTACHMENTS_BYTES)}). Remove an attachment."
        )
    if size > MAX_MESSAGE_BYTES:
        raise ComposeTooLarge(
            f"The message has {size} bytes. The limit is {MAX_MESSAGE_BYTES} bytes"
            f" ({_mib(MAX_MESSAGE_BYTES)}). Make the message smaller."
        )
    return size, total


# ---------------------------------------------------------------- the service


class ComposeService:
    """Save drafts, upload attachments and send mail for one user through JMAP."""

    def __init__(
        self, client: JmapClient, ledger: SendLedger, *, daily_limit: int = MAX_SENDS_PER_DAY
    ) -> None:
        self.client = client
        self.ledger = ledger
        self.daily_limit = daily_limit

    async def _destroy(self, account: JmapAccount, email_ids: list[str]) -> list[str]:
        (res,) = await self.client.call(account, [("Email/set", {"destroy": email_ids})])
        return [i for i in res.get("destroyed") or [] if isinstance(i, str)]

    async def _refuse_in_send(
        self, account: JmapAccount, state: str | None, email: dict[str, Any], boxes: list[dict[str, Any]]
    ) -> None:
        """Raise SendConflict when the ledger state shows that the draft is in the send step or was sent.

        A sent message can still be in Drafts when the folder change of the send failed. Repair it here.
        """
        if state not in ("sending", "sent"):
            return
        if state == "sent":
            await self._move_to_sent(
                account, str(email.get("id")), _role_id(boxes, "drafts"), _role_id(boxes, "sent")
            )
            raise SendConflict("The message was sent. It cannot change.")
        raise SendConflict("The draft is in the send step. It cannot change.")

    # -- attachments

    async def upload(self, access: MailAccess, data: bytes, content_type: str) -> dict[str, Any]:
        """Store one file in the own account. Return its blob ID for the attachment list of a draft."""
        if not data:
            raise ComposeInvalid("The file is empty.")
        if len(data) > MAX_ATTACHMENTS_BYTES:
            raise ComposeTooLarge(
                f"The file has {len(data)} bytes. The limit for the attachments of one message is"
                f" {MAX_ATTACHMENTS_BYTES} bytes ({_mib(MAX_ATTACHMENTS_BYTES)})."
            )
        res = await self.client.upload(access.own, content_type, data)
        blob_id, size = res.get("blobId"), res.get("size")
        if not is_id(blob_id) or not isinstance(size, int):
            raise MailError("The mail server did not store the file.")
        return {"blob_id": blob_id, "size": size, "type": _text(res.get("type"), 255)}

    # -- drafts

    async def _alerts_source(self, access: MailAccess, email_id: str) -> dict[str, Any] | None:
        """Return a message of the shared alerts Inbox. Each other alerts folder is not visible."""
        if access.alerts is None:
            raise MailNotFound("The shared alerts mailbox is not set up.")
        boxes_res, emails_res = await self.client.call(
            access.alerts,
            [
                ("Mailbox/get", {"ids": None, "properties": ["id", "role"]}),
                ("Email/get", {"ids": [email_id], "properties": SOURCE_PROPS}),
            ],
        )
        inbox = _role_id(_box_list(boxes_res), "inbox")
        source = _first(emails_res)
        if source is None or inbox is None or inbox not in (source.get("mailboxIds") or {}):
            return None
        return source

    async def save_draft(
        self, access: MailAccess, draft: DraftInput, from_name: str | None = None
    ) -> dict[str, Any]:
        """Save the draft in the Drafts folder. With replace_id, remove that earlier draft after the save."""
        account = access.own
        recipients = _clean_recipients(draft)
        subject = _clean_subject(draft.subject)
        body = _clean_body(draft.body)
        attachments = _clean_attachments(draft.attachments)
        replace_id, reply = draft.replace_id, draft.reply
        if replace_id is not None and not is_id(replace_id):
            raise ComposeInvalid("The draft ID is not valid.")
        if reply is not None and (reply.scope not in ("own", "alerts") or not is_id(reply.email_id)):
            raise ComposeInvalid("The reply source is not valid.")
        if not valid_address(access.own_address):
            raise MailError("The mail account has no sender address.")
        sender_name = _text(from_name, 100)
        sender_name = _CONTROL_RE.sub("", sender_name).strip() or None if sender_name else None

        calls: list[tuple[str, dict[str, Any]]] = [
            ("Mailbox/get", {"ids": None, "properties": ["id", "role"]}),
            ("Email/get", {"ids": [replace_id] if replace_id else [], "properties": DRAFT_PROPS}),
        ]
        if reply is not None and reply.scope == "own":
            calls.append(("Email/get", {"ids": [reply.email_id], "properties": SOURCE_PROPS}))
        res = await self.client.call(account, calls)
        boxes = _box_list(res[0])
        drafts = _role_id(boxes, "drafts")
        if drafts is None:
            raise MailError("The account has no Drafts folder.")
        old = None
        if replace_id is not None:
            old = _first(res[1])
            if old is None or not _is_draft(old, drafts):
                raise MailNotFound("The draft does not exist in this account.")
            await self._refuse_in_send(
                account, await self.ledger.state(account.slot, ledger_key(old)), old, boxes
            )
        in_reply_to: list[str] | None = None
        references: list[str] | None = None
        if reply is not None:
            source = (
                _first(res[2]) if reply.scope == "own" else await self._alerts_source(access, reply.email_id)
            )
            if source is None:
                raise MailNotFound("The message of the reply does not exist in this account.")
            in_reply_to, references = thread_headers(source)
        elif old is not None:
            in_reply_to = _message_ids(old.get("inReplyTo"))[:1] or None
            references = _message_ids(old.get("references"))[-MAX_REFERENCES:] or None

        own_address = str(access.own_address)
        now = datetime.now(UTC).replace(microsecond=0)
        email: dict[str, Any] = {
            "mailboxIds": {drafts: True},
            "keywords": {"$draft": True, "$seen": True},
            "from": [{"name": sender_name, "email": own_address}],
            "to": recipients["to"] or None,
            "cc": recipients["cc"] or None,
            "bcc": recipients["bcc"] or None,
            "subject": subject,
            "sentAt": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "messageId": [f"{uuid.uuid4().hex}@{own_address.rsplit('@', 1)[1].lower()}"],
            "inReplyTo": in_reply_to,
            "references": references,
            "bodyValues": {"b": {"value": body}},
            "textBody": [{"partId": "b", "type": "text/plain"}],
        }
        if attachments:
            email["attachments"] = attachments
        # Send no null value. A property with no value is absent.
        email = {k: v for k, v in email.items() if v is not None}
        for field in ("from", "to", "cc", "bcc"):
            if field in email:
                email[field] = [{k: v for k, v in a.items() if v is not None} for a in email[field]]
        (made,) = await self.client.call(account, [("Email/set", {"create": {"d": email}})])
        created = (made.get("created") or {}).get("d")
        if not isinstance(created, dict) or not is_id(created.get("id")):
            error = _token(((made.get("notCreated") or {}).get("d") or {}).get("type"))
            if error == "blobNotFound":
                raise ComposeInvalid(
                    "An attachment does not exist on the mail server. Upload the file again."
                )
            if error == "tooLarge":
                raise ComposeTooLarge("The mail server refused the draft: it is too large.")
            if error == "invalidProperties":
                names = ((made.get("notCreated") or {}).get("d") or {}).get("properties")
                names = [_token(n) for n in names[:8]] if isinstance(names, list) else []
                raise ComposeInvalid(
                    "The mail server refused a value of the draft"
                    + (": " + ", ".join(names) if names else "")
                    + "."
                )
            raise MailError(f"The mail server did not save the draft: {error}.")
        new_id = created["id"]
        (got,) = await self.client.call(
            account,
            [
                (
                    "Email/get",
                    {
                        "ids": [new_id],
                        "properties": ["id", "size", "attachments"],
                        "bodyProperties": PART_PROPS,
                    },
                )
            ],
        )
        stored = _first(got) or {}
        try:
            size, total = check_size(stored)
        except ComposeTooLarge:
            # Keep the earlier draft. Remove the draft that is too large.
            await self._destroy(account, [new_id])
            raise
        if old is not None and replace_id is not None:
            # A send request can claim the earlier draft during this save. So retire its key first.
            # The ledger refuses that when a send request has the key. Then keep the earlier draft,
            # because it is the message that leaves, and remove the new draft.
            if not await self.ledger.retire(access.user_id, account.slot, ledger_key(old), replace_id):
                await self._destroy(account, [new_id])
                raise SendConflict("The draft is in the send step. It cannot change.")
            # After the retire step, no send request can get the key. The destroy call is safe.
            await self._destroy(account, [replace_id])
        return {
            "draft_id": new_id,
            "size": size,
            "attachments_bytes": total,
            # The stored parts have new blob IDs. The next save must send these IDs. The mail server
            # can remove the blob of an upload and the blobs of the removed earlier draft.
            "attachments": _stored_attachments(stored),
            "saved_at": email["sentAt"],
        }

    async def get_draft(self, access: MailAccess, draft_id: str) -> dict[str, Any]:
        """Return one draft with its recipients, text and attachments, for the compose screen."""
        account = access.own
        if not is_id(draft_id):
            raise ComposeInvalid("The draft ID is not valid.")
        boxes_res, emails_res = await self.client.call(
            account,
            [
                ("Mailbox/get", {"ids": None, "properties": ["id", "role"]}),
                (
                    "Email/get",
                    {
                        "ids": [draft_id],
                        "properties": [
                            *SEND_PROPS,
                            "sentAt",
                            "inReplyTo",
                            "references",
                            "textBody",
                            "bodyValues",
                        ],
                        "bodyProperties": PART_PROPS,
                        "fetchTextBodyValues": True,
                        "maxBodyValueBytes": MAX_BODY_BYTES,
                    },
                ),
            ],
        )
        e = _first(emails_res)
        if e is None or not _is_draft(e, _role_id(_box_list(boxes_res), "drafts")):
            raise MailNotFound("The draft does not exist in this account.")
        values = e.get("bodyValues") or {}
        parts = [
            (values.get(p.get("partId")) or {}).get("value")
            for p in e.get("textBody") or []
            if isinstance(p, dict) and p.get("type") == "text/plain"
        ]
        return {
            "draft_id": e.get("id"),
            "to": _addresses(e.get("to")),
            "cc": _addresses(e.get("cc")),
            "bcc": _addresses(e.get("bcc")),
            "subject": _text(e.get("subject")) or "",
            "body_text": _BODY_CONTROL_RE.sub("", "\n".join(p for p in parts if isinstance(p, str))),
            "attachments": _stored_attachments(e),
            "attachments_bytes": _attachment_total(e),
            "size": e.get("size"),
            "in_reply_to": _message_ids(e.get("inReplyTo")),
            "saved_at": e.get("sentAt"),
            "send_state": await self.ledger.state(account.slot, ledger_key(e)),
        }

    async def delete_draft(self, access: MailAccess, draft_id: str) -> dict[str, Any]:
        """Remove one draft. The draft does not go to Trash."""
        account = access.own
        if not is_id(draft_id):
            raise ComposeInvalid("The draft ID is not valid.")
        boxes_res, emails_res = await self.client.call(
            account,
            [
                ("Mailbox/get", {"ids": None, "properties": ["id", "role"]}),
                ("Email/get", {"ids": [draft_id], "properties": DRAFT_PROPS}),
            ],
        )
        e = _first(emails_res)
        boxes = _box_list(boxes_res)
        if e is None or not _is_draft(e, _role_id(boxes, "drafts")):
            raise MailNotFound("The draft does not exist in this account.")
        key = ledger_key(e)
        await self._refuse_in_send(account, await self.ledger.state(account.slot, key), e, boxes)
        # The retire step and a send claim are exclusive. After it, no send request can get the key.
        if not await self.ledger.retire(access.user_id, account.slot, key, draft_id):
            raise SendConflict("The draft is in the send step. It cannot change.")
        return {"deleted": await self._destroy(account, [draft_id])}

    async def destroy_trashed(self, access: MailAccess, email_id: str) -> dict[str, Any]:
        """Remove one message for all time. The message must be in Trash and in no other folder."""
        account = access.own
        if not is_id(email_id):
            raise ComposeInvalid("The message ID is not valid.")
        boxes_res, emails_res = await self.client.call(
            account,
            [
                ("Mailbox/get", {"ids": None, "properties": ["id", "role"]}),
                ("Email/get", {"ids": [email_id], "properties": ["id", "mailboxIds"]}),
            ],
        )
        trash = _role_id(_box_list(boxes_res), "trash")
        e = _first(emails_res)
        if e is None or trash is None or set((e.get("mailboxIds") or {}).keys()) != {trash}:
            raise MailNotFound("The message does not exist in the Trash folder of this account.")
        return {"deleted": await self._destroy(account, [email_id])}

    # -- send

    def _check_sendable(self, access: MailAccess, email: dict[str, Any]) -> tuple[int, int]:
        """Check the stored draft again. Return (recipient count, message bytes)."""
        own = (access.own_address or "").lower()
        sender = [a for a in email.get("from") or [] if isinstance(a, dict)]
        if (
            not own
            or len(sender) != 1
            or str(sender[0].get("email") or "").lower() != own
            or email.get("sender")
        ):
            raise ComposeInvalid("The sender of the draft is not the address of this account.")
        seen: set[str] = set()
        for field in ("to", "cc", "bcc"):
            for item in email.get(field) or []:
                address = item.get("email") if isinstance(item, dict) else None
                if not valid_address(address):
                    raise ComposeInvalid(f"One address in the field {field} is not a valid mail address.")
                seen.add(address.lower())
        if not seen:
            raise ComposeInvalid("The message has no recipient.")
        if len(seen) > MAX_RECIPIENTS:
            raise ComposeInvalid(f"A message can have {MAX_RECIPIENTS} recipients at most.")
        subject = email.get("subject")
        if isinstance(subject, str) and len(subject) > MAX_SUBJECT_CHARS:
            raise ComposeInvalid(f"The subject must have {MAX_SUBJECT_CHARS} characters or fewer.")
        size, _ = check_size(email)
        return len(seen), size

    async def _move_to_sent(
        self, account: JmapAccount, email_id: str, drafts: str | None, sent: str | None
    ) -> None:
        """Repair the folder of a sent message that is still in Drafts. A failure changes no result."""
        if drafts is None or sent is None:
            return
        patch = {
            f"mailboxIds/{drafts}": None,
            f"mailboxIds/{sent}": True,
            "keywords/$draft": None,
            "keywords/$seen": True,
        }
        try:
            await self.client.call(account, [("Email/set", {"update": {email_id: patch}})])
        except Exception as exc:  # noqa: BLE001 - the message is sent. Only the folder is wrong.
            log.warning(
                "A sent message is still in Drafts. The folder change failed (%s).", type(exc).__name__
            )

    async def _repair_folder(
        self, account: JmapAccount, email_id: str, drafts: str | None, sent: str | None
    ) -> None:
        """Look at a sent message one time. Move it to Sent when the mail server left it in Drafts.

        The implicit Email/set call of onSuccessUpdateEmail can fail after a good submission. A failure
        here changes no result, because the message is sent.
        """
        try:
            (got,) = await self.client.call(
                account, [("Email/get", {"ids": [email_id], "properties": ["id", "mailboxIds", "keywords"]})]
            )
        except Exception as exc:  # noqa: BLE001 - the message is sent. Only the folder is not known.
            log.warning("The folder check of a sent message failed (%s).", type(exc).__name__)
            return
        stored = _first(got)
        if stored is not None and _is_draft(stored, drafts):
            await self._move_to_sent(account, email_id, drafts, sent)

    async def send(self, access: MailAccess, draft_id: str) -> dict[str, Any]:
        """Send one draft one time. Return {"status": "sent"|"sending", "duplicate": bool, "email_id": ID}.

        "duplicate" is true when this request sent nothing, because another request has or had the claim.
        """
        account = access.own
        slot = account.slot
        if not is_id(draft_id):
            raise ComposeInvalid("The draft ID is not valid.")
        boxes_res, identity_res, emails_res, _, subs_res = await self.client.call(
            account,
            [
                ("Mailbox/get", {"ids": None, "properties": ["id", "role"]}),
                ("Identity/get", {"ids": None}),
                ("Email/get", {"ids": [draft_id], "properties": SEND_PROPS, "bodyProperties": PART_PROPS}),
                ("EmailSubmission/query", {"filter": {"emailIds": [draft_id]}, "limit": 20}),
                (
                    "EmailSubmission/get",
                    {"#ids": ref(3, "EmailSubmission/query", "/ids"), "properties": ["emailId", "sendAt"]},
                ),
            ],
            using=USING_SUBMISSION,
        )
        boxes = _box_list(boxes_res)
        drafts, sent = _role_id(boxes, "drafts"), _role_id(boxes, "sent")
        email = _first(emails_res)
        has_submission = email is not None and _has_submission(email, subs_res)
        done = {"status": "sent", "duplicate": True, "email_id": draft_id}

        if email is None:
            raise MailNotFound("The draft does not exist in this account.")
        key = ledger_key(email)
        if not _is_draft(email, drafts):
            state = await self.ledger.state(slot, key)
            # Only the mail server removes $draft and adds Sent together (onSuccessUpdateEmail).
            moved = sent is not None and sent in (email.get("mailboxIds") or {})
            moved = moved and not (email.get("keywords") or {}).get("$draft")
            if state == "sent" or has_submission or (state == "sending" and moved):
                if state == "sending":
                    await self.ledger.confirm(slot, key)
                return done
            raise MailNotFound("The draft does not exist in this account.")
        if has_submission:
            # The mail server has the submission, but the message is still in Drafts.
            await self.ledger.confirm(slot, key)
            await self._move_to_sent(account, draft_id, drafts, sent)
            return done

        recipients, size = self._check_sendable(access, email)
        if key is None:
            raise ComposeInvalid("The draft has no valid Message-ID. Save the draft again, then send.")
        own = (access.own_address or "").lower()
        identity = next(
            (
                i.get("id")
                for i in identity_res.get("list") or []
                if isinstance(i, dict) and str(i.get("email") or "").lower() == own and is_id(i.get("id"))
            ),
            None,
        )
        if identity is None:
            raise MailError("The mail account has no sending identity for its address.")
        if sent is None:
            raise MailError("The account has no Sent folder.")

        claim = await self.ledger.claim(
            access.user_id,
            slot,
            key,
            draft_id,
            recipients,
            size,
            daily_limit=self.daily_limit,
            stale_s=STALE_CLAIM_S,
        )
        if claim.outcome == "sent":
            await self._move_to_sent(account, draft_id, drafts, sent)
            return done
        if claim.outcome == "busy":
            return {"status": "sending", "duplicate": True, "email_id": draft_id}
        if claim.outcome == "retired":
            # A save or a delete has the draft and removes it. For the caller, the draft is gone.
            raise MailNotFound("The draft does not exist in this account.")
        if claim.outcome == "limit":
            raise SendRateLimited(
                f"The send limit is {self.daily_limit} messages in 24 hours. The message was not sent."
                " The draft is saved."
            )
        if claim.outcome not in ("new", "takeover") or claim.id is None:
            raise MailError("The send ledger gave a result that is not known.")
        if claim.outcome == "takeover":
            log.warning("A send claim of the account %s had no result. The send runs again.", slot)

        update = {
            "#s": {
                f"mailboxIds/{drafts}": None,
                f"mailboxIds/{sent}": True,
                "keywords/$draft": None,
                "keywords/$seen": True,
            }
        }
        try:
            (res,) = await self.client.call(
                account,
                [
                    (
                        "EmailSubmission/set",
                        {
                            "create": {"s": {"identityId": identity, "emailId": draft_id}},
                            "onSuccessUpdateEmail": update,
                        },
                    )
                ],
                using=USING_SUBMISSION,
            )
        except (MailRequestRefused, MailAuthFailed, MailEndpointRefused) as exc:
            # The mail server did not read the request. No message left.
            await self.ledger.fail(claim.id, type(exc).__name__)
            raise
        except JmapMethodError as exc:
            if exc.error_type not in _NOT_RUN_ERRORS:
                # For example serverFail: the result is not known. The claim stays in "sending".
                raise
            await self.ledger.fail(claim.id, _token(exc.error_type))
            raise SendRejected("The mail server refused the send request. The draft is saved.") from None
        # Each other error (no answer, a server error, a bad answer) leaves the claim in "sending".
        created = (res.get("created") or {}).get("s")
        if isinstance(created, dict) and is_id(created.get("id")):
            await self.ledger.finish(claim.id, created["id"])
            log.info("The account %s sent one message to %d recipients.", slot, recipients)
            await self._repair_folder(account, draft_id, drafts, sent)
            return {"status": "sent", "duplicate": False, "email_id": draft_id}
        refused = (res.get("notCreated") or {}).get("s")
        if not isinstance(refused, dict):
            raise MailError("The mail server gave no result for the send request.")
        error = _token(refused.get("type"))
        await self.ledger.fail(claim.id, error)
        log.warning("The mail server refused a submission of the account %s: %s", slot, error)
        raise SendRejected(
            _REJECT_TEXT.get(error, "The mail server refused the message.") + " The draft is saved."
        )


def _time(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None
    return parsed if parsed is not None and parsed.tzinfo is not None else None


def _has_submission(email: dict[str, Any], subs_res: dict[str, Any]) -> bool:
    """Return True when the mail server has a submission of this stored message.

    A mail server can give the ID of a removed message to a new message. So a submission is proof only
    when its send time is not before the time when the server stored this message.
    """
    stored = _time(email.get("receivedAt"))
    if stored is None:
        return False
    for sub in subs_res.get("list") or []:
        if not isinstance(sub, dict) or sub.get("emailId") != email.get("id"):
            continue
        sent_at = _time(sub.get("sendAt"))
        if sent_at is not None and sent_at >= stored:
            return True
    return False


def _box_list(res: dict[str, Any]) -> list[dict[str, Any]]:
    return [m for m in res.get("list") or [] if isinstance(m, dict) and is_id(m.get("id"))]
