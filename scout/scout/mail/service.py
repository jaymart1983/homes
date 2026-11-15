"""Mailbox, thread and message functions of the mail API (design subsystem-mail.md sections 9.1 and 9.2).

Scopes:
- "own": the personal mailbox of the session user. The user can read and change it.
- "alerts": the shared alerts account. Each user can read its Inbox only. Each change raises MailReadOnly.
  The other folders of alerts@ (for example Quarantine) are not visible through this API.

Rules:
- Each result is plain data. Subjects, names, snippets and Message-ID values are text, never HTML.
- A search snippet comes as a list of segments {"text": ..., "mark": true|false}, not as HTML.
- The body is the text/plain part only. An HTML body gives has_html = true. Work package M6 adds
  the safe HTML view.
- No function deletes a message. "Delete" is a move to Trash.
"""

from __future__ import annotations

import asyncio
import html
import re
from collections.abc import Iterable
from typing import Any

from scout.egress.mail_jmap import MailJmapError
from scout.mail.accounts import MailAccess
from scout.mail.jmap import JmapAccount, JmapClient, JmapMethodError, JmapProtocolError, is_id, ref

SCOPES = ("own", "alerts")
MOVE_ROLES = ("inbox", "archive", "junk", "trash")
# Folder roles that a thread move with no source folder does not touch.
THREAD_SKIP = ("sent", "drafts", "trash", "junk")
THREAD_SKIP_TO_TRASH = ("sent", "drafts", "trash")
MAX_LIMIT = 100
MAX_QUERY_CHARS = 200
MAX_BODY_BYTES = 256 * 1024
MAX_TEXT_CHARS = 1000
# Mailbox order in the folder list (design 9.1). A custom folder comes after these.
ROLE_ORDER = {"inbox": 0, "drafts": 1, "sent": 2, "archive": 3, "junk": 4, "trash": 6}
MAILBOX_PROPS = [
    "id",
    "name",
    "parentId",
    "role",
    "sortOrder",
    "totalEmails",
    "unreadEmails",
    "totalThreads",
    "unreadThreads",
]
LIST_PROPS = [
    "id",
    "threadId",
    "mailboxIds",
    "keywords",
    "from",
    "subject",
    "preview",
    "receivedAt",
    "hasAttachment",
]
THREAD_EMAIL_PROPS = [
    "id",
    "threadId",
    "mailboxIds",
    "keywords",
    "from",
    "to",
    "cc",
    "replyTo",
    "subject",
    "sentAt",
    "receivedAt",
    "messageId",
    "inReplyTo",
    "preview",
    "hasAttachment",
    "attachments",
    "textBody",
    "htmlBody",
    "bodyValues",
]
BODY_PART_PROPS = ["partId", "size", "name", "type", "charset", "disposition"]
_MARK_RE = re.compile(r"<mark>(.*?)</mark>", re.S)
_TAG_RE = re.compile(r"<[^>]*>")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class MailError(RuntimeError):
    """Base error of the mail service."""


class MailNotFound(MailError):
    """The mailbox, thread or message does not exist in the account of the user."""


class MailReadOnly(MailError):
    """The request tries to change the shared alerts mailbox."""


class MailBadRequest(MailError):
    """The request has a value that is not valid."""


# A failure of these types in the alerts account does not stop the folder list of the own account.
ALERTS_SOFT_ERRORS = (MailJmapError, JmapMethodError, JmapProtocolError, MailError)

# ---------------------------------------------------------------- small helpers


def _text(value: Any, limit: int = MAX_TEXT_CHARS) -> str | None:
    """Return the value as plain text with no control characters, or None."""
    if not isinstance(value, str):
        return None
    return _CONTROL_RE.sub("", value)[:limit]


def _addresses(value: Any) -> list[dict[str, str | None]]:
    if not isinstance(value, list):
        return []
    result = []
    for item in value[:100]:
        if isinstance(item, dict):
            result.append({"name": _text(item.get("name"), 200), "email": _text(item.get("email"), 320)})
    return result


def snippet_segments(value: Any) -> list[dict[str, Any]]:
    """Return a search snippet as text segments. The server marks each hit with <mark>.

    The function removes each other tag and decodes the HTML entities. The result holds no HTML.
    """
    if not isinstance(value, str) or not value:
        return []
    segments: list[dict[str, Any]] = []
    pos = 0
    for m in _MARK_RE.finditer(value):
        if m.start() > pos:
            segments.append({"text": value[pos : m.start()], "mark": False})
        segments.append({"text": m.group(1), "mark": True})
        pos = m.end()
    if pos < len(value):
        segments.append({"text": value[pos:], "mark": False})
    out = []
    for seg in segments:
        text = _text(html.unescape(_TAG_RE.sub("", seg["text"])), 2000) or ""
        if text:
            out.append({"text": text, "mark": seg["mark"]})
    return out


def _roles(mailboxes: Iterable[dict[str, Any]]) -> dict[str, str]:
    """Return {mailbox id: role} for the mailboxes that have a role."""
    return {m["id"]: m["role"] for m in mailboxes if isinstance(m.get("role"), str)}


def _role_id(mailboxes: Iterable[dict[str, Any]], role: str) -> str | None:
    return next((m["id"] for m in mailboxes if m.get("role") == role), None)


def _check_id(value: str, what: str) -> str:
    if not is_id(value):
        raise MailBadRequest(f"The {what} ID is not valid.")
    return value


def _mailbox_out(m: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": m.get("id"),
        "name": _text(m.get("name"), 255),
        "role": m.get("role") if isinstance(m.get("role"), str) else None,
        "parent_id": m.get("parentId"),
        "sort_order": m.get("sortOrder") or 0,
        "total_emails": m.get("totalEmails") or 0,
        "unread_emails": m.get("unreadEmails") or 0,
        "total_threads": m.get("totalThreads") or 0,
        "unread_threads": m.get("unreadThreads") or 0,
    }


def _mailbox_sort_key(m: dict[str, Any]) -> tuple[int, int, str]:
    role = m.get("role")
    rank = ROLE_ORDER.get(role, 5) if isinstance(role, str) else 5
    return (rank, int(m.get("sort_order") or 0), (m.get("name") or "").lower())


# ---------------------------------------------------------------- the service


class MailService:
    """Read and change the mailboxes of one user through JMAP."""

    # IDs in one Email/get call when the service splits a large lookup. Stalwart allows 500 by default.
    get_chunk = 250

    def __init__(self, client: JmapClient) -> None:
        self.client = client

    # -- account selection

    @staticmethod
    def account(access: MailAccess, scope: str) -> JmapAccount:
        """Return the JMAP account of the scope. The browser never gives an account ID."""
        if scope == "own":
            return access.own
        if scope == "alerts":
            if access.alerts is None:
                raise MailNotFound("The shared alerts mailbox is not set up.")
            return access.alerts
        raise MailBadRequest("The account must be own or alerts.")

    @staticmethod
    def writable(access: MailAccess, scope: str) -> JmapAccount:
        """Return the account of the scope for a change. Raise MailReadOnly for the alerts scope."""
        if scope == "alerts":
            raise MailReadOnly("The shared alerts mailbox is read-only.")
        return MailService.account(access, scope)

    async def _mailboxes(self, account: JmapAccount) -> list[dict[str, Any]]:
        (res,) = await self.client.call(
            account, [("Mailbox/get", {"ids": None, "properties": MAILBOX_PROPS})]
        )
        return [m for m in res.get("list", []) if isinstance(m, dict) and is_id(m.get("id"))]

    async def _visible_mailboxes(self, account: JmapAccount, scope: str) -> list[dict[str, Any]]:
        boxes = await self._mailboxes(account)
        if scope == "alerts":
            boxes = [m for m in boxes if m.get("role") == "inbox"]
        return boxes

    # -- mailboxes

    async def mailboxes(
        self, access: MailAccess, errors: dict[str, Exception] | None = None
    ) -> dict[str, Any]:
        """Return the folder list of the own account and the Inbox of the alerts account, with counts.

        A failure of the alerts account does not stop the own folder list. The value "alerts" is then
        None, and errors["alerts"] holds the exception. A failure of the own account is raised.
        """
        tasks = [self._visible_mailboxes(access.own, "own")]
        if access.alerts is not None:
            tasks.append(self._visible_mailboxes(access.alerts, "alerts"))
        results = await asyncio.gather(*tasks, return_exceptions=True)
        if isinstance(results[0], BaseException):
            raise results[0]
        own = sorted((_mailbox_out(m) for m in results[0]), key=_mailbox_sort_key)
        accounts: dict[str, Any] = {
            "own": {"address": access.own_address, "read_only": False, "mailboxes": own},
            "alerts": None,
        }
        if access.alerts is not None:
            alerts = results[1]
            if isinstance(alerts, ALERTS_SOFT_ERRORS):
                if errors is not None:
                    errors["alerts"] = alerts
            elif isinstance(alerts, BaseException):
                # Not a mail error. Do not hide a cancel or a code defect.
                raise alerts
            else:
                accounts["alerts"] = {
                    "address": access.alerts_address,
                    "read_only": True,
                    "mailboxes": [_mailbox_out(m) for m in alerts],
                }
        return accounts

    # -- thread list and search

    async def threads(
        self,
        access: MailAccess,
        scope: str,
        mailbox_id: str | None = None,
        query: str | None = None,
        position: int = 0,
        limit: int = 50,
    ) -> dict[str, Any]:
        """Return one page of threads, newest first. With a query, search the text of each message."""
        account = self.account(access, scope)
        if not 0 <= position <= 100_000:
            raise MailBadRequest("position must be between 0 and 100000.")
        if not 1 <= limit <= MAX_LIMIT:
            raise MailBadRequest(f"limit must be between 1 and {MAX_LIMIT}.")
        text = (query or "").strip()
        if len(text) > MAX_QUERY_CHARS:
            raise MailBadRequest(f"The search text must have {MAX_QUERY_CHARS} characters or fewer.")
        if mailbox_id is not None:
            _check_id(mailbox_id, "mailbox")
        boxes = await self._visible_mailboxes(account, scope)
        box_ids = {m["id"] for m in boxes}
        roles = _roles(boxes)
        if mailbox_id is None and (scope == "alerts" or not text):
            mailbox_id = _role_id(boxes, "inbox")
            if mailbox_id is None:
                raise MailNotFound("The account has no Inbox.")
        if mailbox_id is not None and mailbox_id not in box_ids:
            raise MailNotFound("The mailbox does not exist in this account.")

        condition: dict[str, Any] = {}
        if mailbox_id is not None:
            condition["inMailbox"] = mailbox_id
        if text:
            condition["text"] = text
        calls: list[tuple[str, dict[str, Any]]] = [
            (
                "Email/query",
                {
                    "filter": condition or None,
                    "sort": [{"property": "receivedAt", "isAscending": False}],
                    "collapseThreads": True,
                    "position": position,
                    "limit": limit,
                    "calculateTotal": True,
                },
            ),
            ("Email/get", {"#ids": ref(0, "Email/query", "/ids"), "properties": LIST_PROPS}),
            ("Thread/get", {"#ids": ref(1, "Email/get", "/list/*/threadId")}),
            (
                "Email/get",
                {
                    "#ids": ref(2, "Thread/get", "/list/*/emailIds"),
                    "properties": ["id", "mailboxIds", "keywords"],
                },
            ),
        ]
        if text:
            calls.append(
                ("SearchSnippet/get", {"filter": condition, "#emailIds": ref(0, "Email/query", "/ids")})
            )
        try:
            res = await self.client.call(account, calls)
        except JmapMethodError as exc:
            # A long thread can give more member IDs than the server limit for one Email/get call.
            # Then read the members in smaller calls. The other calls stay the same.
            if exc.error_type != "requestTooLarge":
                raise
            res = await self.client.call(account, calls[:3] + calls[4:])
            ids = [
                i
                for t in res[2].get("list", []) or []
                if isinstance(t, dict)
                for i in t.get("emailIds") or []
            ]
            res = [res[0], res[1], res[2], {"list": await self._get_in_chunks(account, ids)}, *res[3:]]
        query_res, heads, thread_res, members = res[0], res[1], res[2], res[3]
        snippets = {}
        if text:
            for s in res[4].get("list", []) or []:
                if isinstance(s, dict):
                    snippets[s.get("emailId")] = s
        head_by_id = {e["id"]: e for e in heads.get("list", []) if isinstance(e, dict)}
        member_by_id = {e["id"]: e for e in members.get("list", []) if isinstance(e, dict)}
        threads_by_id = {
            t["id"]: t.get("emailIds") or [] for t in thread_res.get("list", []) if isinstance(t, dict)
        }

        def counted(email: dict[str, Any]) -> bool:
            ids = set((email.get("mailboxIds") or {}).keys())
            if mailbox_id is not None:
                return mailbox_id in ids
            return not any(roles.get(i) in ("junk", "trash") for i in ids)

        items = []
        for email_id in query_res.get("ids", []) or []:
            head = head_by_id.get(email_id)
            if head is None:
                continue
            members_of = [
                member_by_id[i] for i in threads_by_id.get(head.get("threadId"), []) if i in member_by_id
            ]
            in_view = [e for e in members_of if counted(e)] or [head]
            keywords = head.get("keywords") or {}
            item = {
                "thread_id": head.get("threadId"),
                "email_id": head.get("id"),
                "subject": _text(head.get("subject")),
                "from": _addresses(head.get("from")),
                "preview": _text(head.get("preview"), 512),
                "received_at": head.get("receivedAt"),
                "unread": any(not (e.get("keywords") or {}).get("$seen") for e in in_view),
                "flagged": bool(keywords.get("$flagged"))
                or any((e.get("keywords") or {}).get("$flagged") for e in in_view),
                "message_count": len(in_view),
                "has_attachment": bool(head.get("hasAttachment")),
            }
            if text:
                snip = snippets.get(email_id) or {}
                item["snippet"] = snippet_segments(snip.get("preview"))
                item["subject_marks"] = snippet_segments(snip.get("subject"))
            items.append(item)
        return {
            "account": scope,
            "mailbox_id": mailbox_id,
            "query": text or None,
            "position": query_res.get("position", position),
            "total": query_res.get("total"),
            "threads": items,
        }

    async def _get_in_chunks(self, account: JmapAccount, email_ids: list[str]) -> list[dict[str, Any]]:
        """Return the mailboxIds and keywords of each message. Send get_chunk IDs at most in each call."""
        ids = [i for i in dict.fromkeys(email_ids) if is_id(i)]
        chunks = [ids[i : i + self.get_chunk] for i in range(0, len(ids), self.get_chunk)]
        found: list[dict[str, Any]] = []
        # Stalwart allows 16 method calls in one request by default. Send 8 calls or fewer in each request.
        for start in range(0, len(chunks), 8):
            calls = [
                ("Email/get", {"ids": chunk, "properties": ["id", "mailboxIds", "keywords"]})
                for chunk in chunks[start : start + 8]
            ]
            for res in await self.client.call(account, calls):
                found.extend(e for e in res.get("list", []) or [] if isinstance(e, dict))
        return found

    # -- thread view

    async def thread(self, access: MailAccess, scope: str, thread_id: str) -> dict[str, Any]:
        """Return each message of one thread, oldest first, with the plain-text body."""
        account = self.account(access, scope)
        _check_id(thread_id, "thread")
        boxes = await self._visible_mailboxes(account, scope)
        box_ids = {m["id"] for m in boxes}
        roles = _roles(boxes)
        res = await self.client.call(
            account,
            [
                ("Thread/get", {"ids": [thread_id]}),
                (
                    "Email/get",
                    {
                        "#ids": ref(0, "Thread/get", "/list/*/emailIds"),
                        "properties": THREAD_EMAIL_PROPS,
                        "bodyProperties": BODY_PART_PROPS,
                        "fetchTextBodyValues": True,
                        "maxBodyValueBytes": MAX_BODY_BYTES,
                    },
                ),
            ],
        )
        thread_res, emails_res = res
        if not thread_res.get("list"):
            raise MailNotFound("The thread does not exist in this account.")
        emails = [e for e in emails_res.get("list", []) if isinstance(e, dict)]
        if scope == "alerts":
            # Only messages in the alerts Inbox are visible. A thread in Quarantine gives 404.
            emails = [e for e in emails if set((e.get("mailboxIds") or {}).keys()) & box_ids]
        if not emails:
            raise MailNotFound("The thread does not exist in this account.")
        emails.sort(key=lambda e: e.get("receivedAt") or "")
        return {
            "account": scope,
            "thread_id": thread_id,
            "read_only": scope == "alerts",
            "messages": [_message_out(e, roles) for e in emails],
        }

    # -- changes (own scope only)

    async def set_flags(
        self, access: MailAccess, scope: str, email_id: str, seen: bool | None, flagged: bool | None
    ) -> dict[str, Any]:
        """Set or clear $seen and $flagged on one message."""
        account = self.writable(access, scope)
        _check_id(email_id, "message")
        patch: dict[str, Any] = {}
        if seen is not None:
            patch["keywords/$seen"] = True if seen else None
        if flagged is not None:
            patch["keywords/$flagged"] = True if flagged else None
        if not patch:
            raise MailBadRequest("Give seen, flagged or both.")
        await self._update(account, {email_id: patch})
        return {"updated": [email_id]}

    async def set_thread_seen(
        self, access: MailAccess, scope: str, thread_id: str, seen: bool
    ) -> dict[str, Any]:
        """Set or clear $seen on each message of one thread."""
        account = self.writable(access, scope)
        _check_id(thread_id, "thread")
        ids = await self._thread_email_ids(account, thread_id)
        await self._update(account, {i: {"keywords/$seen": True if seen else None} for i in ids})
        return {"updated": ids}

    async def move_messages(
        self, access: MailAccess, scope: str, email_id: str, target: str
    ) -> dict[str, Any]:
        """Move one message to the target folder (a role or a mailbox ID)."""
        account = self.writable(access, scope)
        _check_id(email_id, "message")
        return await self._move(account, [email_id], target, None)

    async def move_thread(
        self, access: MailAccess, scope: str, thread_id: str, target: str, from_mailbox: str | None
    ) -> dict[str, Any]:
        """Move the messages of one thread to the target folder.

        With from_mailbox, only the messages in that folder move. Without it, the caller has no folder
        (a search result). Then the messages in Sent and Drafts do not move. The messages in Trash and
        Junk also do not move, with one exception: a move to Trash also takes the messages in Junk.
        """
        account = self.writable(access, scope)
        _check_id(thread_id, "thread")
        if from_mailbox is not None:
            _check_id(from_mailbox, "mailbox")
        ids = await self._thread_email_ids(account, thread_id)
        return await self._move(account, ids, target, from_mailbox, thread_rule=True)

    async def _thread_email_ids(self, account: JmapAccount, thread_id: str) -> list[str]:
        (res,) = await self.client.call(account, [("Thread/get", {"ids": [thread_id]})])
        found = res.get("list") or []
        if not found:
            raise MailNotFound("The thread does not exist in this account.")
        return [i for i in found[0].get("emailIds") or [] if is_id(i)]

    async def _target_id(
        self, account: JmapAccount, boxes: list[dict[str, Any]], target: str
    ) -> tuple[str, str | None]:
        """Return the mailbox ID and role of the target. Make the Archive folder when it does not exist."""
        if target in MOVE_ROLES:
            found = _role_id(boxes, target)
            if found is not None:
                return found, target
            if target != "archive":
                raise MailNotFound(f"The account has no {target} folder.")
            (res,) = await self.client.call(
                account, [("Mailbox/set", {"create": {"a": {"name": "Archive", "role": "archive"}}})]
            )
            created = (res.get("created") or {}).get("a") or {}
            if not is_id(created.get("id")):
                raise MailError("The mail server did not make the Archive folder.")
            return created["id"], "archive"
        _check_id(target, "mailbox")
        box = next((m for m in boxes if m["id"] == target), None)
        if box is None:
            raise MailNotFound("The target mailbox does not exist in this account.")
        return target, box.get("role") if isinstance(box.get("role"), str) else None

    async def _move(
        self,
        account: JmapAccount,
        email_ids: list[str],
        target: str,
        from_mailbox: str | None,
        thread_rule: bool = False,
    ) -> dict[str, Any]:
        """Move the messages. thread_rule applies the skip rule of move_thread when from_mailbox is None."""
        boxes_res, emails_res = await self.client.call(
            account,
            [
                ("Mailbox/get", {"ids": None, "properties": ["id", "name", "role"]}),
                ("Email/get", {"ids": email_ids, "properties": ["id", "mailboxIds"]}),
            ],
        )
        boxes = [m for m in boxes_res.get("list", []) if isinstance(m, dict) and is_id(m.get("id"))]
        roles = _roles(boxes)
        emails = [e for e in emails_res.get("list", []) if isinstance(e, dict)]
        if not emails:
            raise MailNotFound("The message does not exist in this account.")
        target_id, target_role = await self._target_id(account, boxes, target)
        skip_roles: tuple[str, ...] = ()
        if thread_rule and from_mailbox is None:
            # A message that is already in Trash stays there for each target.
            # A message in Junk moves only to Trash. Thus it never gets $notjunk from a thread move
            # that has no folder, and the spam classifier gets no wrong training.
            skip_roles = THREAD_SKIP_TO_TRASH if target_role == "trash" else THREAD_SKIP
        update: dict[str, dict[str, Any]] = {}
        for e in emails:
            current = set((e.get("mailboxIds") or {}).keys())
            if from_mailbox is not None and from_mailbox not in current:
                continue
            if skip_roles and any(roles.get(i) in skip_roles for i in current):
                continue
            patch: dict[str, Any] = {"mailboxIds": {target_id: True}}
            was_junk = any(roles.get(i) == "junk" for i in current)
            if target_role == "junk":
                # Stalwart trains its spam classifier with these keywords.
                patch["keywords/$junk"] = True
                patch["keywords/$notjunk"] = None
            elif was_junk and target_role != "trash":
                patch["keywords/$notjunk"] = True
                patch["keywords/$junk"] = None
            update[e["id"]] = patch
        if update:
            await self._update(account, update)
        return {"moved": sorted(update), "mailbox_id": target_id, "role": target_role}

    async def _update(self, account: JmapAccount, update: dict[str, dict[str, Any]]) -> None:
        (res,) = await self.client.call(account, [("Email/set", {"update": update})])
        failed = res.get("notUpdated") or {}
        if failed:
            types = {(v or {}).get("type") for v in failed.values() if isinstance(v, dict)}
            if types <= {"notFound"}:
                raise MailNotFound("The message does not exist in this account.")
            raise MailError(
                "The mail server did not change the message: " + ", ".join(sorted(map(str, types)))
            )


def _message_out(e: dict[str, Any], roles: dict[str, str]) -> dict[str, Any]:
    keywords = e.get("keywords") or {}
    values = e.get("bodyValues") or {}
    text_parts = []
    truncated = False
    has_html = any(
        isinstance(p, dict) and p.get("type") == "text/html"
        for p in (e.get("htmlBody") or []) + (e.get("textBody") or [])
    )
    for part in e.get("textBody") or []:
        if not isinstance(part, dict) or part.get("type") != "text/plain":
            continue
        value = values.get(part.get("partId")) or {}
        if isinstance(value.get("value"), str):
            text_parts.append(value["value"])
            truncated = truncated or bool(value.get("isTruncated"))
    attachments = []
    for part in e.get("attachments") or []:
        if isinstance(part, dict):
            attachments.append(
                {
                    "part_id": part.get("partId"),
                    "name": _text(part.get("name"), 255),
                    "type": _text(part.get("type"), 255),
                    "size": part.get("size"),
                }
            )
    mailbox_ids = sorted((e.get("mailboxIds") or {}).keys())
    message_ids = e.get("messageId") if isinstance(e.get("messageId"), list) else []
    reply_to = e.get("inReplyTo") if isinstance(e.get("inReplyTo"), list) else []
    return {
        "id": e.get("id"),
        "thread_id": e.get("threadId"),
        "mailbox_ids": mailbox_ids,
        "mailbox_roles": sorted({roles[i] for i in mailbox_ids if i in roles}),
        "unread": not keywords.get("$seen"),
        "flagged": bool(keywords.get("$flagged")),
        "from": _addresses(e.get("from")),
        "to": _addresses(e.get("to")),
        "cc": _addresses(e.get("cc")),
        "reply_to": _addresses(e.get("replyTo")),
        "subject": _text(e.get("subject")),
        "sent_at": e.get("sentAt"),
        "received_at": e.get("receivedAt"),
        "message_id": [_text(m, 998) for m in message_ids[:5]],
        "in_reply_to": [_text(m, 998) for m in reply_to[:5]],
        "preview": _text(e.get("preview"), 512),
        "body_text": _CONTROL_RE.sub("", "\n".join(text_parts)) if text_parts else None,
        "body_truncated": truncated,
        "has_html": has_html,
        "attachments": attachments,
    }
