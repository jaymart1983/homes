"""In-memory JMAP server for the M5a tests. It implements the methods that scout.mail uses.

It runs as an httpx.MockTransport, so no test opens a socket. The behavior follows RFC 8620 and RFC 8621
and the Stalwart answers seen in scout/ops/ci/mail-api-live.sh:
- A key reads only its own account. Another accountId gives the method error "accountNotFound".
- A wrong key gives HTTP 401.
"""

from __future__ import annotations

import html
import itertools
import json
from dataclasses import dataclass, field
from typing import Any

import httpx

API_URL = "http://172.30.240.2:8080/jmap/"


@dataclass
class FakeAccount:
    account_id: str
    address: str
    mailboxes: dict[str, dict[str, Any]] = field(default_factory=dict)
    emails: dict[str, dict[str, Any]] = field(default_factory=dict)


class FakeJmap:
    """A fake Stalwart. Make accounts with add_account() and messages with add_email()."""

    def __init__(self) -> None:
        self.accounts: dict[str, FakeAccount] = {}
        self.keys: dict[str, str] = {}
        self.requests: list[dict[str, Any]] = []
        self.auth_headers: list[str] = []
        self._ids = itertools.count(1)
        self.fail_status: int | None = None
        # Like the Stalwart limit maxObjectsInGet. A larger "ids" list gives the error requestTooLarge.
        self.max_get: int | None = None

    def next_id(self, prefix: str) -> str:
        return f"{prefix}{next(self._ids)}"

    def add_account(self, account_id: str, address: str, key: str, archive: bool = False) -> FakeAccount:
        acc = FakeAccount(account_id, address)
        roles = [
            ("inbox", "Inbox"),
            ("drafts", "Drafts"),
            ("sent", "Sent Items"),
            ("junk", "Junk Mail"),
            ("trash", "Deleted Items"),
        ]
        if archive:
            roles.append(("archive", "Archive"))
        for role, name in roles:
            mid = self.next_id("m")
            acc.mailboxes[mid] = {"id": mid, "name": name, "role": role, "parentId": None, "sortOrder": 0}
        self.accounts[account_id] = acc
        self.keys[key] = account_id
        return acc

    def add_mailbox(self, account_id: str, name: str, role: str | None = None) -> str:
        mid = self.next_id("m")
        self.accounts[account_id].mailboxes[mid] = {
            "id": mid,
            "name": name,
            "role": role,
            "parentId": None,
            "sortOrder": 10,
        }
        return mid

    def mailbox_id(self, account_id: str, role: str) -> str:
        return next(m["id"] for m in self.accounts[account_id].mailboxes.values() if m["role"] == role)

    def add_email(
        self,
        account_id: str,
        subject: str,
        body: str,
        *,
        role: str = "inbox",
        mailbox_id: str | None = None,
        thread_id: str | None = None,
        seen: bool = False,
        received_at: str = "2026-11-14T10:00:00Z",
        sender: tuple[str, str] = ("Pat Sender", "pat@example.org"),
        html_body: str | None = None,
    ) -> dict[str, Any]:
        acc = self.accounts[account_id]
        eid = self.next_id("e")
        box = mailbox_id or self.mailbox_id(account_id, role)
        email = {
            "id": eid,
            "threadId": thread_id or self.next_id("t"),
            "mailboxIds": {box: True},
            "keywords": {"$seen": True} if seen else {},
            "from": [{"name": sender[0], "email": sender[1]}],
            "to": [{"name": None, "email": acc.address}],
            "cc": None,
            "replyTo": None,
            "subject": subject,
            "sentAt": received_at,
            "receivedAt": received_at,
            "messageId": [f"{eid}@example.org"],
            "inReplyTo": None,
            "preview": body[:256],
            "hasAttachment": False,
            "attachments": [],
            "_body": body,
            "_html": html_body,
        }
        acc.emails[eid] = email
        return email

    # ------------------------------------------------------------ HTTP layer

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        auth = request.headers.get("authorization", "")
        self.auth_headers.append(auth)
        if self.fail_status is not None:
            return httpx.Response(self.fail_status, json={"type": "error"})
        key = auth.removeprefix("Bearer ")
        if key not in self.keys:
            return httpx.Response(401, json={"type": "about:blank", "status": 401})
        own = self.keys[key]
        if request.method == "GET" and request.url.path == "/jmap/session":
            acc = self.accounts[own]
            return httpx.Response(200, json={"accounts": {own: {"name": acc.address}}, "primaryAccounts": {}})
        if request.method != "POST" or request.url.path != "/jmap/":
            return httpx.Response(404)
        payload = json.loads(request.content)
        self.requests.append(payload)
        results: dict[str, tuple[str, Any]] = {}
        out = []
        for name, args, call_id in payload["methodCalls"]:
            try:
                args = self._resolve(args, results)
                if args.get("accountId") != own:
                    raise _Err("accountNotFound")
                ids = args.get("ids")
                if self.max_get is not None and isinstance(ids, list) and len(ids) > self.max_get:
                    raise _Err("requestTooLarge")
                res = getattr(self, "_" + name.replace("/", "_"))(self.accounts[own], args)
                out.append([name, res, call_id])
                results[call_id] = (name, res)
            except _Err as err:
                out.append(["error", {"type": err.type}, call_id])
        return httpx.Response(200, json={"methodResponses": out, "sessionState": "s1"})

    def _resolve(self, args: dict[str, Any], results: dict[str, tuple[str, Any]]) -> dict[str, Any]:
        out = {}
        for k, v in args.items():
            if not k.startswith("#"):
                out[k] = v
                continue
            if v["resultOf"] not in results or results[v["resultOf"]][0] != v["name"]:
                raise _Err("invalidResultReference")
            out[k[1:]] = _path(results[v["resultOf"]][1], v["path"])
        return out

    # ------------------------------------------------------------ methods

    def _counts(self, acc: FakeAccount, mid: str) -> dict[str, int]:
        inbox = [e for e in acc.emails.values() if mid in e["mailboxIds"]]
        unread = [e for e in inbox if not e["keywords"].get("$seen")]
        return {
            "totalEmails": len(inbox),
            "unreadEmails": len(unread),
            "totalThreads": len({e["threadId"] for e in inbox}),
            "unreadThreads": len({e["threadId"] for e in unread}),
        }

    def _Mailbox_get(self, acc: FakeAccount, args: dict[str, Any]) -> dict[str, Any]:
        ids = args.get("ids")
        boxes = [m for m in acc.mailboxes.values() if ids is None or m["id"] in ids]
        lst = [{**m, **self._counts(acc, m["id"])} for m in boxes]
        return {"accountId": acc.account_id, "state": "1", "list": lst, "notFound": []}

    def _Mailbox_set(self, acc: FakeAccount, args: dict[str, Any]) -> dict[str, Any]:
        created = {}
        for cid, spec in (args.get("create") or {}).items():
            mid = self.next_id("m")
            acc.mailboxes[mid] = {
                "id": mid,
                "name": spec["name"],
                "role": spec.get("role"),
                "parentId": None,
                "sortOrder": 0,
            }
            created[cid] = {"id": mid}
        return {"accountId": acc.account_id, "created": created}

    def _matches(self, e: dict[str, Any], flt: dict[str, Any] | None) -> bool:
        if not flt:
            return True
        if "inMailbox" in flt and flt["inMailbox"] not in e["mailboxIds"]:
            return False
        if "text" in flt:
            hay = " ".join([e["subject"], e["_body"], e["from"][0]["email"]]).lower()
            if not all(word in hay for word in flt["text"].lower().split()):
                return False
        return True

    def _Email_query(self, acc: FakeAccount, args: dict[str, Any]) -> dict[str, Any]:
        found = [e for e in acc.emails.values() if self._matches(e, args.get("filter"))]
        found.sort(key=lambda e: e["receivedAt"], reverse=True)
        if args.get("collapseThreads"):
            seen, kept = set(), []
            for e in found:
                if e["threadId"] not in seen:
                    seen.add(e["threadId"])
                    kept.append(e)
            found = kept
        pos, limit = args.get("position", 0), args.get("limit", 256)
        return {
            "accountId": acc.account_id,
            "ids": [e["id"] for e in found[pos : pos + limit]],
            "position": pos,
            "total": len(found),
            "queryState": "1",
        }

    def _Email_get(self, acc: FakeAccount, args: dict[str, Any]) -> dict[str, Any]:
        props = args.get("properties")
        lst, missing = [], []
        for eid in args.get("ids") or []:
            e = acc.emails.get(eid)
            if e is None:
                missing.append(eid)
                continue
            item = {k: v for k, v in e.items() if not k.startswith("_")}
            text_part = {"partId": "1", "type": "text/plain", "size": len(e["_body"]), "name": None}
            item["textBody"] = [text_part]
            item["htmlBody"] = [{"partId": "2", "type": "text/html"}] if e["_html"] else [text_part]
            if args.get("fetchTextBodyValues"):
                limit = args.get("maxBodyValueBytes") or 10**9
                item["bodyValues"] = {
                    "1": {"value": e["_body"][:limit], "isTruncated": len(e["_body"]) > limit}
                }
            else:
                item["bodyValues"] = {}
            if props is not None:
                item = {k: v for k, v in item.items() if k in props or k == "id"}
            lst.append(item)
        return {"accountId": acc.account_id, "state": "1", "list": lst, "notFound": missing}

    def _Thread_get(self, acc: FakeAccount, args: dict[str, Any]) -> dict[str, Any]:
        lst, missing = [], []
        for tid in dict.fromkeys(args.get("ids") or []):
            members = sorted(
                (e for e in acc.emails.values() if e["threadId"] == tid), key=lambda e: e["receivedAt"]
            )
            if members:
                lst.append({"id": tid, "emailIds": [e["id"] for e in members]})
            else:
                missing.append(tid)
        return {"accountId": acc.account_id, "state": "1", "list": lst, "notFound": missing}

    def _Email_set(self, acc: FakeAccount, args: dict[str, Any]) -> dict[str, Any]:
        updated, not_updated = {}, {}
        for eid, patch in (args.get("update") or {}).items():
            e = acc.emails.get(eid)
            if e is None:
                not_updated[eid] = {"type": "notFound"}
                continue
            for k, v in patch.items():
                if k == "mailboxIds":
                    e["mailboxIds"] = dict(v)
                elif k.startswith("keywords/"):
                    kw = k.split("/", 1)[1]
                    if v is None:
                        e["keywords"].pop(kw, None)
                    else:
                        e["keywords"][kw] = True
            updated[eid] = None
        res: dict[str, Any] = {"accountId": acc.account_id, "updated": updated}
        if not_updated:
            res["notUpdated"] = not_updated
        return res

    def _SearchSnippet_get(self, acc: FakeAccount, args: dict[str, Any]) -> dict[str, Any]:
        words = (args.get("filter") or {}).get("text", "").lower().split()
        lst = []
        for eid in args.get("emailIds") or []:
            e = acc.emails.get(eid)
            if e is None:
                continue
            text = html.escape(e["_body"][:200])
            for w in words:
                idx = text.lower().find(w)
                if idx >= 0:
                    text = text[:idx] + "<mark>" + text[idx : idx + len(w)] + "</mark>" + text[idx + len(w) :]
            lst.append({"emailId": eid, "subject": None, "preview": text})
        return {"accountId": acc.account_id, "list": lst, "notFound": []}


class _Err(Exception):
    def __init__(self, type_: str) -> None:
        self.type = type_


def _path(value: Any, path: str) -> Any:
    """Evaluate a JMAP result reference path (RFC 8620 section 3.7). "*" maps over a list and flattens."""
    parts = [p for p in path.split("/") if p]

    def walk(v: Any, rest: list[str]) -> Any:
        if not rest:
            return v
        head, tail = rest[0], rest[1:]
        if head == "*":
            out = []
            for item in v:
                r = walk(item, tail)
                if isinstance(r, list):
                    out.extend(r)
                else:
                    out.append(r)
            return out
        return walk(v[head], tail)

    return walk(value, parts)
