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
    blobs: dict[str, tuple[bytes, str]] = field(default_factory=dict)
    # Blob IDs of the upload route. No message refers to them, so the server can remove them.
    upload_blobs: set[str] = field(default_factory=set)
    identities: dict[str, dict[str, Any]] = field(default_factory=dict)
    submissions: list[dict[str, Any]] = field(default_factory=list)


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
        # Send controls of the M7a tests.
        # submission_error: EmailSubmission/set gives this SetError type and sends nothing.
        # drop_submit: "before" loses the request before the server reads it. "after" loses the answer
        #   after the server made the submission. The value clears after one use.
        # fail_on_success_update: the implicit Email/set of onSuccessUpdateEmail gives an error.
        # hide_submissions: EmailSubmission/query finds nothing (the server removed the old objects).
        self.submission_error: str | None = None
        self.drop_submit: str | None = None
        self.fail_on_success_update = False
        self.hide_submissions = False
        self.uploads: list[dict[str, Any]] = []
        # Server time for receivedAt of a new message and sendAt of a new submission.
        self.now = "2026-11-15T12:00:00Z"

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
        iid = self.next_id("i")
        acc.identities[iid] = {"id": iid, "name": "", "email": address, "mayDelete": False}
        self.accounts[account_id] = acc
        self.keys[key] = account_id
        return acc

    def add_blob(self, account_id: str, data: bytes, type_: str = "application/octet-stream") -> str:
        bid = self.next_id("b")
        self.accounts[account_id].blobs[bid] = (data, type_)
        return bid

    def expire_uploads(self, account_id: str) -> None:
        """Remove each upload blob, like a server after the 1 hour of RFC 8620 section 6.

        A blob of a stored message part stays, because the message refers to it.
        """
        acc = self.accounts[account_id]
        for bid in acc.upload_blobs:
            acc.blobs.pop(bid, None)
        acc.upload_blobs.clear()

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
        if request.method == "POST" and request.url.path.startswith("/jmap/upload/"):
            target = request.url.path.removeprefix("/jmap/upload/").strip("/")
            if target != own:
                return httpx.Response(404, json={"type": "about:blank", "status": 404})
            type_ = request.headers.get("content-type", "application/octet-stream")
            bid = self.add_blob(own, request.content, type_)
            self.accounts[own].upload_blobs.add(bid)
            self.uploads.append(
                {"accountId": own, "blobId": bid, "type": type_, "size": len(request.content)}
            )
            return httpx.Response(200, json=self.uploads[-1])
        if request.method != "POST" or request.url.path != "/jmap/":
            return httpx.Response(404)
        payload = json.loads(request.content)
        self.requests.append(payload)
        submits = any(c[0] == "EmailSubmission/set" for c in payload["methodCalls"])
        drop = self.drop_submit if submits else None
        if drop is not None:
            self.drop_submit = None
        if drop == "before":
            raise httpx.ReadTimeout("The test lost the request.")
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
                if name == "EmailSubmission/set" and args.get("onSuccessUpdateEmail") and res.get("created"):
                    # RFC 8621 section 7.5: the server makes an implicit Email/set call with the same call ID.
                    if self.fail_on_success_update:
                        out.append(["error", {"type": "serverFail"}, call_id])
                    else:
                        update = {
                            res["created"][k.removeprefix("#")]["emailId"]: v
                            for k, v in args["onSuccessUpdateEmail"].items()
                            if k.removeprefix("#") in res["created"]
                        }
                        out.append(
                            ["Email/set", self._Email_set(self.accounts[own], {"update": update}), call_id]
                        )
            except _Err as err:
                out.append(["error", {"type": err.type}, call_id])
        if drop == "after":
            raise httpx.ReadTimeout("The test lost the answer.")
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
        if "operator" in flt:
            # FilterOperator of RFC 8620 section 5.5 (work package M10 uses AND and OR).
            hits = [self._matches(e, c) for c in flt.get("conditions") or []]
            if flt["operator"] == "AND":
                return all(hits)
            if flt["operator"] == "OR":
                return any(hits)
            return not any(hits)
        if "after" in flt and not e["receivedAt"] >= flt["after"]:
            return False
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
            item.setdefault("size", len(e["_body"]) + 400)
            for name in ("bcc", "sender", "references"):
                item.setdefault(name, None)
            text_part = {"partId": "1", "type": "text/plain", "size": len(e["_body"]), "name": None}
            item["textBody"] = [text_part]
            item["htmlBody"] = [{"partId": "2", "type": "text/html"}] if e["_html"] else [text_part]
            if e["_html"] and not e["_body"] and args.get("fetchTextBodyValues"):
                # A message with only an HTML body: textBody is the HTML part (RFC 8621 section 4.1.4).
                item["textBody"] = item["htmlBody"]
                item["bodyValues"] = {"2": {"value": e["_html"], "isTruncated": False}}
            elif args.get("fetchTextBodyValues"):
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

    def _create_email(self, acc: FakeAccount, spec: dict[str, Any]) -> dict[str, Any]:
        attachments, raw = [], 0
        new_blobs: dict[str, tuple[bytes, str]] = {}
        # Stalwart refuses some null values. The fake refuses each null value, so the service sends none.
        nulls = [k for k, v in spec.items() if v is None]
        nulls += [f for f in ("from", "to", "cc", "bcc") for a in spec.get(f) or [] if None in a.values()]
        if nulls:
            raise _Err("invalidProperties")
        for index, part in enumerate(spec.get("attachments") or []):
            blob = acc.blobs.get(part.get("blobId"))
            if blob is None:
                raise _Err("blobNotFound")
            raw += 4 * ((len(blob[0]) + 2) // 3)
            # A stored part has its own blob ID. The ID of the source blob is not the ID of the part.
            # The server can remove the source blob later (RFC 8620 section 6).
            stored_id = self.next_id("p")
            new_blobs[stored_id] = blob
            attachments.append(
                {
                    "partId": str(index + 2),
                    "blobId": stored_id,
                    "size": len(blob[0]),
                    "name": part.get("name"),
                    "type": part.get("type") or blob[1],
                    "disposition": part.get("disposition"),
                }
            )
        if any(m not in acc.mailboxes for m in spec.get("mailboxIds") or {}) or not spec.get("mailboxIds"):
            raise _Err("invalidProperties")
        body = "".join(v.get("value", "") for v in (spec.get("bodyValues") or {}).values())
        eid = self.next_id("e")
        now = self.now
        email = {
            "id": eid,
            "threadId": self.next_id("t"),
            "mailboxIds": dict(spec["mailboxIds"]),
            "keywords": dict(spec.get("keywords") or {}),
            "from": spec.get("from"),
            "sender": spec.get("sender"),
            "to": spec.get("to"),
            "cc": spec.get("cc"),
            "bcc": spec.get("bcc"),
            "replyTo": None,
            "subject": spec.get("subject"),
            "sentAt": spec.get("sentAt") or now,
            "receivedAt": now,
            "messageId": spec.get("messageId") or [f"{eid}@generated.test"],
            "inReplyTo": spec.get("inReplyTo"),
            "references": spec.get("references"),
            "preview": body[:256],
            "hasAttachment": bool(attachments),
            "attachments": attachments,
            "size": len(body.encode()) + raw + 400,
            "_body": body,
            "_html": None,
            "_part_blobs": list(new_blobs),
        }
        acc.blobs.update(new_blobs)
        acc.emails[eid] = email
        return email

    def _Email_set(self, acc: FakeAccount, args: dict[str, Any]) -> dict[str, Any]:
        updated, not_updated = {}, {}
        created, not_created, destroyed, not_destroyed = {}, {}, [], {}
        for cid, spec in (args.get("create") or {}).items():
            try:
                e = self._create_email(acc, spec)
                created[cid] = {"id": e["id"], "threadId": e["threadId"], "size": e["size"]}
            except _Err as err:
                not_created[cid] = {"type": err.type}
        for eid in args.get("destroy") or []:
            gone = acc.emails.pop(eid, None)
            if gone is None:
                not_destroyed[eid] = {"type": "notFound"}
            else:
                # No message refers to the part blobs of a removed message. The fake removes them at once.
                for bid in gone.get("_part_blobs") or []:
                    acc.blobs.pop(bid, None)
                destroyed.append(eid)
        for eid, patch in (args.get("update") or {}).items():
            e = acc.emails.get(eid)
            if e is None:
                not_updated[eid] = {"type": "notFound"}
                continue
            for k, v in patch.items():
                if k == "mailboxIds":
                    e["mailboxIds"] = dict(v)
                elif k.startswith("mailboxIds/"):
                    box = k.split("/", 1)[1]
                    if v is None:
                        e["mailboxIds"].pop(box, None)
                    else:
                        e["mailboxIds"][box] = True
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
        if created:
            res["created"] = created
        if not_created:
            res["notCreated"] = not_created
        if destroyed:
            res["destroyed"] = destroyed
        if not_destroyed:
            res["notDestroyed"] = not_destroyed
        return res

    def _Identity_get(self, acc: FakeAccount, args: dict[str, Any]) -> dict[str, Any]:
        return {
            "accountId": acc.account_id,
            "state": "1",
            "list": list(acc.identities.values()),
            "notFound": [],
        }

    def _EmailSubmission_query(self, acc: FakeAccount, args: dict[str, Any]) -> dict[str, Any]:
        wanted = (args.get("filter") or {}).get("emailIds")
        found = [] if self.hide_submissions else acc.submissions
        ids = [s["id"] for s in found if wanted is None or s["emailId"] in wanted]
        return {
            "accountId": acc.account_id,
            "ids": ids[: args.get("limit") or 256],
            "position": 0,
            "queryState": "1",
        }

    def _EmailSubmission_get(self, acc: FakeAccount, args: dict[str, Any]) -> dict[str, Any]:
        ids = args.get("ids") or []
        found = [
            {"id": s["id"], "emailId": s["emailId"], "sendAt": s["sendAt"]}
            for s in acc.submissions
            if s["id"] in ids
        ]
        return {"accountId": acc.account_id, "state": "1", "list": found, "notFound": []}

    def _EmailSubmission_set(self, acc: FakeAccount, args: dict[str, Any]) -> dict[str, Any]:
        created, not_created = {}, {}
        for cid, spec in (args.get("create") or {}).items():
            email = acc.emails.get(spec.get("emailId"))
            if self.submission_error is not None:
                not_created[cid] = {"type": self.submission_error}
            elif email is None:
                not_created[cid] = {"type": "invalidProperties", "properties": ["emailId"]}
            elif spec.get("identityId") not in acc.identities:
                not_created[cid] = {"type": "invalidProperties", "properties": ["identityId"]}
            else:
                sid = self.next_id("s")
                rcpt = [a["email"] for f in ("to", "cc", "bcc") for a in email.get(f) or []]
                acc.submissions.append(
                    {
                        "id": sid,
                        "emailId": email["id"],
                        "identityId": spec["identityId"],
                        "sendAt": self.now,
                        "rcptTo": rcpt,
                        "mailFrom": acc.identities[spec["identityId"]]["email"],
                        # A copy of the headers at the send time, like the message that leaves.
                        "headers": {
                            k: email.get(k) for k in ("messageId", "inReplyTo", "references", "subject")
                        },
                    }
                )
                created[cid] = {"id": sid, "emailId": email["id"]}
        res: dict[str, Any] = {"accountId": acc.account_id, "created": created}
        if not_created:
            res["notCreated"] = not_created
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
