"""In-memory JMAP transport for the M9 alert parser tests.

It implements the methods that scout.connectors.alert_mail uses: Mailbox/get, Email/get, Email/query
and Email/changes (RFC 8620 and RFC 8621). It opens no socket. It records each method call.
The Email state is a number. Each new or changed message adds one.
"""

from __future__ import annotations

from typing import Any

from scout.mail.jmap import JmapAccount

ACCOUNT = JmapAccount(account_id="accalerts", key="API_m9-test-alerts-key", slot="alerts")
READ_METHODS = frozenset({"Mailbox/get", "Email/get", "Email/query", "Email/changes"})
EDGE_ALLOWED = "spf=pass; dkim=pass; dmarc=pass; alert=allowed"
EDGE_QUARANTINE = "spf=pass; dkim=pass; dmarc=pass; alert=quarantine"


class FakeAlertsJmap:
    """The alerts account of a fake mail server."""

    def __init__(self) -> None:
        self.mailboxes = {
            "mbin": {"id": "mbin", "name": "Inbox", "role": "inbox", "parentId": None},
            "mbq": {"id": "mbq", "name": "Quarantine", "role": None, "parentId": None},
            "mbj": {"id": "mbj", "name": "Junk Mail", "role": "junk", "parentId": None},
        }
        self.emails: dict[str, dict[str, Any]] = {}
        self.changes: list[tuple[int, str]] = []
        self.state = 0
        self.oldest_state = 0
        self.calls: list[str] = []
        self.keys: list[str] = []
        self.fail_on: str | None = None
        self.max_get = 500
        self._n = 0

    # ------------------------------------------------------------------ test setup

    def add(
        self,
        html: str | None,
        *,
        sender: str = "listings@redfin.com",
        subject: str = "New Listing",
        box: str = "mbin",
        edge: str | None = EDGE_ALLOWED,
        thread_id: str | None = None,
        text: str | None = None,
        received_at: str | None = None,
    ) -> str:
        self._n += 1
        eid = f"e{self._n}"
        self.emails[eid] = {
            "id": eid,
            "threadId": thread_id or f"t{self._n}",
            "mailboxIds": {box: True},
            "messageId": [f"m9-{self._n}@msgid.invalid"],
            "from": [{"name": "Portal", "email": sender}],
            "subject": subject,
            "receivedAt": received_at or f"2026-11-15T10:{self._n // 60 % 60:02d}:{self._n % 60:02d}Z",
            "header:X-Scout-Edge:asText:all": [edge] if edge is not None else [],
            "_html": html,
            "_text": text,
        }
        self._touch(eid)
        return eid

    def move(self, email_id: str, box: str) -> None:
        self.emails[email_id]["mailboxIds"] = {box: True}
        self._touch(email_id)

    def _touch(self, email_id: str) -> None:
        self.state += 1
        self.changes.append((self.state, email_id))

    def forget_changes(self) -> None:
        """Drop the change log, like a server that cannot calculate old changes."""
        self.oldest_state = self.state
        self.changes = []

    # ------------------------------------------------------------------ transport

    async def session(self, key: str) -> dict[str, Any]:
        raise AssertionError("The alert parser must not read the JMAP session.")

    async def upload(self, key: str, account_id: str, content_type: str, data: bytes) -> dict[str, Any]:
        raise AssertionError("The alert parser must not upload a file.")

    async def post(self, key: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.keys.append(key)
        responses = []
        for name, args, call_id in payload["methodCalls"]:
            self.calls.append(name)
            assert name in READ_METHODS, f"The alert parser called the method {name}."
            assert args["accountId"] == ACCOUNT.account_id
            if self.fail_on == name:
                raise ConnectionError("The fake mail server is not available.")
            try:
                result = getattr(self, "_" + name.replace("/", "_"))(args)
                responses.append([name, result, call_id])
            except _Err as exc:
                responses.append(["error", {"type": exc.type_}, call_id])
        return {"methodResponses": responses}

    def _Mailbox_get(self, args: dict[str, Any]) -> dict[str, Any]:
        return {"accountId": ACCOUNT.account_id, "state": "mb1", "list": list(self.mailboxes.values())}

    def _Email_query(self, args: dict[str, Any]) -> dict[str, Any]:
        box = (args.get("filter") or {}).get("inMailbox")
        ids = [e["id"] for e in self.emails.values() if box is None or box in e["mailboxIds"]]
        ids.sort(key=lambda i: (self.emails[i]["receivedAt"], i))
        position = int(args.get("position") or 0)
        limit = int(args.get("limit") or 100)
        return {"ids": ids[position : position + limit], "position": position, "queryState": str(self.state)}

    def _Email_changes(self, args: dict[str, Any]) -> dict[str, Any]:
        try:
            since = int(args["sinceState"])
        except ValueError:
            raise _Err("cannotCalculateChanges") from None
        if since < self.oldest_state or since > self.state:
            raise _Err("cannotCalculateChanges")
        limit = int(args.get("maxChanges") or 500)
        later = [(seq, eid) for seq, eid in self.changes if seq > since][:limit]
        new_state = later[-1][0] if later else since
        ids = list(dict.fromkeys(eid for _, eid in later))
        created = [i for i in ids if next(seq for seq, e in self.changes if e == i) > since]
        return {
            "oldState": str(since),
            "newState": str(new_state),
            "hasMoreChanges": new_state < self.state,
            "created": created,
            "updated": [i for i in ids if i not in created],
            "destroyed": [],
        }

    def _Email_get(self, args: dict[str, Any]) -> dict[str, Any]:
        ids = args.get("ids") or []
        if len(ids) > self.max_get:
            raise _Err("requestTooLarge")
        props = args.get("properties") or []
        out = []
        for eid in ids:
            email = self.emails.get(eid)
            if email is None:
                continue
            item = {"id": eid, **{p: email[p] for p in props if p in email}}
            if "bodyValues" in props:
                item["htmlBody"], item["textBody"], item["bodyValues"] = [], [], {}
                if email["_html"] is not None and args.get("fetchHTMLBodyValues"):
                    item["htmlBody"] = [{"partId": "h", "type": "text/html"}]
                    item["bodyValues"]["h"] = {"value": email["_html"], "isTruncated": False}
                if email["_text"] is not None and args.get("fetchTextBodyValues"):
                    item["textBody"] = [{"partId": "p", "type": "text/plain"}]
                    item["bodyValues"]["p"] = {"value": email["_text"], "isTruncated": False}
                if email["_html"] is not None and not item["textBody"]:
                    # RFC 8621: textBody names the HTML part when the message has no text part.
                    item["textBody"] = [{"partId": "h", "type": "text/html"}]
            out.append(item)
        return {"accountId": ACCOUNT.account_id, "state": str(self.state), "list": out, "notFound": []}


class _Err(Exception):
    def __init__(self, type_: str) -> None:
        super().__init__(type_)
        self.type_ = type_
