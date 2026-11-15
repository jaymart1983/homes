"""Read mail for the MCP mail tools (work package M10, design subsystem-mail.md sections 10.2 and 10.3).

This module reads the mail server through the JMAP client. It applies each read control:
- Only the own account of the user and the shared alerts account.
- Only the folders that visible_mailboxes() permits. The module checks the folders of each message
  again after the read. It does not trust the filter of the mail server.
- A message of the alerts account counts only when its sender domain is in ops.mail_alert_sender.
- The sensitive mail filter omits a message.
- Each text value goes through scout.mail.ai_text (plain text, no link address, no invisible character).

The module has no function that changes, moves, sends or deletes a message.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from scout.mail import ai_text as T
from scout.mail.accounts import MailAccess
from scout.mail.ai_policy import SCOPES, PolicyRow, sender_allowed, visible_mailboxes
from scout.mail.jmap import JmapAccount, JmapClient, is_id, ref
from scout.mail.service import MailNotFound, snippet_segments

log = logging.getLogger("scout.mail.ai")

MAX_RESULTS = 20
MAX_QUERY_CHARS = 200
MAX_DAYS = 365
MAX_THREAD_MESSAGES = 20
MAX_MESSAGE_CHARS = 8_000
MAX_THREAD_CHARS = 30_000
MAX_BODY_BYTES = 64 * 1024
MAX_ATTACHMENT_NAMES = 10
MAX_RECIPIENTS = 10
# Email/query asks for more rows than the result holds, because the filters omit some rows.
FETCH_FACTOR = 3

LIST_PROPS = ["id", "threadId", "mailboxIds", "from", "subject", "preview", "receivedAt", "hasAttachment"]
THREAD_PROPS = [
    "id",
    "threadId",
    "mailboxIds",
    "from",
    "to",
    "subject",
    "receivedAt",
    "preview",
    "attachments",
    "textBody",
    "bodyValues",
]
BODY_PART_PROPS = ["partId", "type", "name", "size"]


@dataclass(frozen=True)
class AiPolicy:
    """The read rules of one user: folder rows, filter keywords and the alert sender list."""

    rows: list[PolicyRow] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)
    alert_senders: list[tuple[str, bool]] = field(default_factory=list)


@dataclass
class _Scope:
    name: str
    account: JmapAccount
    box_names: dict[str, str]

    @property
    def ids(self) -> set[str]:
        return set(self.box_names)


def _utc(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class MailAiReader:
    """Read the AI-visible mail of one user."""

    def __init__(self, client: JmapClient) -> None:
        self.client = client

    async def _scope(self, access: MailAccess, policy: AiPolicy, name: str) -> _Scope | None:
        """Return the account and its visible folders. Return None when no folder is visible."""
        account = access.own if name == "own" else access.alerts
        if account is None:
            return None
        (res,) = await self.client.call(
            account, [("Mailbox/get", {"ids": None, "properties": ["id", "name", "role"]})]
        )
        boxes = [m for m in res.get("list", []) or [] if isinstance(m, dict) and is_id(m.get("id"))]
        visible = visible_mailboxes(name, boxes, policy.rows)
        if not visible:
            return None
        return _Scope(name, account, {m["id"]: T.clean_text(m.get("name"), 100) for m in visible})

    def _accept(self, scope: _Scope, email: dict[str, Any], policy: AiPolicy, text: str) -> bool:
        """Return True when the tools can show the message."""
        if not set((email.get("mailboxIds") or {}).keys()) & scope.ids:
            return False
        sender = T.first_sender(email.get("from"))
        if scope.name == "alerts" and not sender_allowed(T.sender_domain(sender), policy.alert_senders):
            return False
        subject = email.get("subject") if isinstance(email.get("subject"), str) else ""
        return T.sensitive_reason(T.sender_email(sender), subject, text, policy.keywords) is None

    def _folder(self, scope: _Scope, email: dict[str, Any]) -> str:
        ids = sorted(set((email.get("mailboxIds") or {}).keys()) & scope.ids)
        return scope.box_names.get(ids[0], "") if ids else ""

    async def folders(self, access: MailAccess, policy: AiPolicy) -> list[str]:
        """Return the names of the folders that the tools can read, for example 'alerts: Inbox'."""
        out = []
        for name in SCOPES:
            scope = await self._scope(access, policy, name)
            if scope is not None:
                out.extend(f"{name}: {box}" for box in sorted(scope.box_names.values()))
        return out

    async def search(
        self,
        access: MailAccess,
        policy: AiPolicy,
        *,
        query: str | None,
        scope_name: str | None,
        days: int | None,
        limit: int,
        now: datetime,
    ) -> dict[str, Any]:
        """Return the newest visible messages that match, one for each thread."""
        text = T.clean_text(query, MAX_QUERY_CHARS) if query else ""
        limit = max(1, min(limit, MAX_RESULTS))
        rows: list[dict[str, Any]] = []
        folders: list[str] = []
        more = False
        for name in SCOPES:
            if scope_name is not None and name != scope_name:
                continue
            scope = await self._scope(access, policy, name)
            if scope is None:
                continue
            folders.extend(f"{name}: {box}" for box in sorted(scope.box_names.values()))
            found, scope_more = await self._search_scope(scope, policy, text, days, limit, now)
            rows.extend(found)
            more = more or scope_more
        rows.sort(key=lambda r: r["received_at"] or "", reverse=True)
        if len(rows) > limit:
            rows, more = rows[:limit], True
        return {"folders": folders, "results": rows, "has_more": more}

    async def _search_scope(
        self, scope: _Scope, policy: AiPolicy, text: str, days: int | None, limit: int, now: datetime
    ) -> tuple[list[dict[str, Any]], bool]:
        conditions: list[dict[str, Any]] = [
            {"operator": "OR", "conditions": [{"inMailbox": i} for i in sorted(scope.ids)]}
        ]
        if text:
            conditions.append({"text": text})
        if days is not None:
            conditions.append({"after": _utc(now - timedelta(days=max(1, min(days, MAX_DAYS))))})
        condition = {"operator": "AND", "conditions": conditions}
        fetch = limit * FETCH_FACTOR
        calls: list[tuple[str, dict[str, Any]]] = [
            (
                "Email/query",
                {
                    "filter": condition,
                    "sort": [{"property": "receivedAt", "isAscending": False}],
                    # No collapse on the server: a hidden newest message must not hide its thread.
                    "collapseThreads": False,
                    "position": 0,
                    "limit": fetch,
                    "calculateTotal": True,
                },
            ),
            ("Email/get", {"#ids": ref(0, "Email/query", "/ids"), "properties": LIST_PROPS}),
        ]
        if text:
            calls.append(
                ("SearchSnippet/get", {"filter": condition, "#emailIds": ref(0, "Email/query", "/ids")})
            )
        res = await self.client.call(scope.account, calls)
        ids = [i for i in res[0].get("ids", []) or [] if is_id(i)]
        total = res[0].get("total")
        by_id = {e["id"]: e for e in res[1].get("list", []) or [] if isinstance(e, dict) and "id" in e}
        snippets: dict[str, str] = {}
        if text:
            for s in res[2].get("list", []) or []:
                if isinstance(s, dict):
                    parts = snippet_segments(s.get("preview"))
                    snippets[str(s.get("emailId"))] = "".join(p["text"] for p in parts)
        rows = []
        threads: set[str] = set()
        for email_id in ids:
            email = by_id.get(email_id)
            if email is None or email.get("threadId") in threads:
                continue
            preview = email.get("preview") if isinstance(email.get("preview"), str) else ""
            snippet = snippets.get(email_id) or preview
            if not self._accept(scope, email, policy, f"{preview}\n{snippet}"):
                continue
            threads.add(str(email.get("threadId")))
            rows.append(
                {
                    "thread_id": f"{scope.name}:{email.get('threadId')}",
                    "account": scope.name,
                    "folder": self._folder(scope, email),
                    "received_at": email.get("receivedAt"),
                    "has_attachment": bool(email.get("hasAttachment")),
                    "untrusted_from": T.sender_text(T.first_sender(email.get("from"))),
                    "untrusted_subject": T.quoted(email.get("subject"), T.SUBJECT_CHARS),
                    "untrusted_snippet": T.quoted(snippet, T.SNIPPET_CHARS),
                }
            )
        more = isinstance(total, int) and total > len(ids)
        return rows, more

    async def thread(
        self, access: MailAccess, policy: AiPolicy, scope_name: str, thread_id: str
    ) -> dict[str, Any]:
        """Return the visible messages of one thread as plain text, oldest first.

        Raise MailNotFound when the thread does not exist or has no visible message. The two cases give
        the same error, so the error does not show that a hidden message exists.
        """
        if scope_name not in SCOPES or not is_id(thread_id):
            raise MailNotFound("The thread does not exist.")
        scope = await self._scope(access, policy, scope_name)
        if scope is None:
            raise MailNotFound("The thread does not exist.")
        thread_res, emails_res = await self.client.call(
            scope.account,
            [
                ("Thread/get", {"ids": [thread_id]}),
                (
                    "Email/get",
                    {
                        "#ids": ref(0, "Thread/get", "/list/*/emailIds"),
                        "properties": THREAD_PROPS,
                        "bodyProperties": BODY_PART_PROPS,
                        "fetchTextBodyValues": True,
                        "maxBodyValueBytes": MAX_BODY_BYTES,
                    },
                ),
            ],
        )
        if not thread_res.get("list"):
            raise MailNotFound("The thread does not exist.")
        emails = [e for e in emails_res.get("list", []) or [] if isinstance(e, dict)]
        emails.sort(key=lambda e: e.get("receivedAt") or "")
        shown = []
        for email in emails:
            text, cut = _body(email)
            preview = email.get("preview") if isinstance(email.get("preview"), str) else ""
            if self._accept(scope, email, policy, f"{preview}\n{text}"):
                shown.append((email, text, cut))
        if not shown:
            raise MailNotFound("The thread does not exist.")
        omitted = len(emails) - len(shown)
        if len(shown) > MAX_THREAD_MESSAGES:
            omitted += len(shown) - MAX_THREAD_MESSAGES
            shown = shown[-MAX_THREAD_MESSAGES:]
        budget = MAX_THREAD_CHARS
        messages = []
        for email, text, cut in shown:
            if len(text) > budget:
                text, cut = (text[: max(0, budget - 1)].rstrip() + "…" if budget > 0 else ""), True
            budget -= len(text)
            names = [
                T.quoted(p.get("name"), 100)
                for p in (email.get("attachments") or [])[:MAX_ATTACHMENT_NAMES]
                if isinstance(p, dict) and p.get("name")
            ]
            to = email.get("to") if isinstance(email.get("to"), list) else []
            messages.append(
                {
                    "received_at": email.get("receivedAt"),
                    "folder": self._folder(scope, email),
                    "untrusted_from": T.sender_text(T.first_sender(email.get("from"))),
                    "untrusted_to": [T.sender_text(a) for a in to[:MAX_RECIPIENTS]],
                    "untrusted_subject": T.quoted(email.get("subject"), T.SUBJECT_CHARS),
                    "untrusted_body": text,
                    "body_truncated": cut,
                    "untrusted_attachment_names": names,
                }
            )
        return {
            "thread_id": f"{scope.name}:{thread_id}",
            "account": scope.name,
            "messages": messages,
            "omitted_messages": omitted,
        }


def _body(email: dict[str, Any]) -> tuple[str, bool]:
    values = email.get("bodyValues") or {}
    parts = []
    truncated = False
    for part in email.get("textBody") or []:
        if not isinstance(part, dict):
            continue
        value = values.get(part.get("partId")) or {}
        if isinstance(value.get("value"), str):
            parts.append((str(part.get("type") or ""), value["value"]))
            truncated = truncated or bool(value.get("isTruncated"))
    text, cut = T.body_text(parts, MAX_MESSAGE_CHARS)
    return text, cut or truncated
