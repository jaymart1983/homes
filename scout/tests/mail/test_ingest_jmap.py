"""Tests of JmapMailbox, the dedupe check and the Held import of the ingest job (work package M3).

The transport is a small in-memory JMAP server with the five methods that JmapMailbox uses.
scout/ops/ci/mail-ingest-live.sh runs the same code against a real Stalwart server.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from scout.mail.edge_verdict import scan_headers, stamp
from scout.mail.ingest import JmapMailbox
from scout.mail.jmap import JmapAccount, JmapClient, JmapMethodError
from tests.mail.ingest_fakes import make_key, make_message

T0 = datetime(2026, 11, 14, 19, 0, 0, tzinfo=UTC)


class MiniJmap:
    """One mail server with accounts. Each key reads only its own account."""

    def __init__(self) -> None:
        self.emails: dict[str, list[dict[str, Any]]] = {
            "a-owner": [],
            "a-wife": [],
            "a-alerts": [],
            "a-scout": [],
        }
        self.mailboxes: dict[str, dict[str, str]] = {acc: {"mb-inbox": "Inbox"} for acc in self.emails}
        self.blobs: dict[str, bytes] = {}
        self.queries = 0
        self.import_error: str | None = None
        self.fail_query_for: str | None = None

    def add(self, account: str, data: bytes, at: datetime, mailbox: str = "mb-inbox") -> None:
        self.emails[account].append(
            {"id": f"e{len(self.emails[account])}", "data": data, "at": at, "mb": mailbox}
        )

    async def session(self, key: str) -> dict[str, Any]:
        return {}

    async def upload(self, key: str, account_id: str, content_type: str, data: bytes) -> dict[str, Any]:
        assert key == "key-" + account_id and content_type == "message/rfc822"
        blob_id = f"blob{len(self.blobs)}"
        self.blobs[blob_id] = data
        return {"blobId": blob_id, "size": len(data), "type": content_type}

    async def post(self, key: str, payload: dict[str, Any]) -> dict[str, Any]:
        out: list[list[Any]] = []
        results: dict[str, dict[str, Any]] = {}
        for name, args, call_id in payload["methodCalls"]:
            account = args["accountId"]
            if key != "key-" + account:
                out.append(["error", {"type": "accountNotFound"}, call_id])
                continue
            if name == "Email/query":
                self.queries += 1
                if self.fail_query_for == account:
                    out.append(["error", {"type": "serverFail"}, call_id])
                    continue
                after = datetime.strptime(args["filter"]["after"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
                hits = sorted(
                    (e for e in self.emails[account] if e["at"] >= after), key=lambda e: e["at"], reverse=True
                )
                ids = [e["id"] for e in hits][args["position"] : args["position"] + args["limit"]]
                res = {"ids": ids}
            elif name == "Email/get":
                ref = args["#ids"]
                if ref["resultOf"] not in results:
                    out.append(["error", {"type": "invalidResultReference"}, call_id])
                    continue
                ids = results[ref["resultOf"]]["ids"]
                (prop,) = args["properties"]
                assert prop == "header:X-Scout-R2-Key:asText"
                rows = []
                for e in self.emails[account]:
                    if e["id"] in ids:
                        fields, _ = scan_headers(e["data"])
                        values = [f.text() for f in fields if f.name == "x-scout-r2-key"]
                        rows.append({"id": e["id"], prop: (" " + values[-1]) if values else None})
                res = {"list": rows}
            elif name == "Mailbox/get":
                res = {
                    "list": [
                        {"id": i, "name": n, "parentId": None, "role": None}
                        for i, n in self.mailboxes[account].items()
                    ]
                }
            elif name == "Mailbox/set":
                ((cid, spec),) = args["create"].items()
                new_id = f"mb-{len(self.mailboxes[account])}"
                self.mailboxes[account][new_id] = spec["name"]
                res = {"created": {cid: {"id": new_id}}}
            elif name == "Email/import":
                ((cid, spec),) = args["emails"].items()
                if self.import_error:
                    res = {"notCreated": {cid: {"type": self.import_error}}}
                else:
                    (mailbox,) = spec["mailboxIds"]
                    at = datetime.strptime(spec["receivedAt"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
                    self.add(account, self.blobs[spec["blobId"]], at, mailbox)
                    res = {"created": {cid: {"id": "new"}}}
            else:
                raise AssertionError(name)
            results[call_id] = res
            out.append([name, res, call_id])
        return {"methodResponses": out}


def make(server: MiniJmap) -> JmapMailbox:
    accounts = {
        slot: JmapAccount(account_id=f"a-{slot}", key=f"key-a-{slot}", slot=slot)
        for slot in ("owner", "wife", "alerts", "scout")
    }
    return JmapMailbox(JmapClient(server), accounts)


def stamped(n: int) -> bytes:
    return stamp(make_message(n), r2_key=make_key(n), to_alerts=False).data


def test_find_by_key_reads_each_account_and_each_page() -> None:
    server = MiniJmap()
    for n in range(250):
        server.add("a-wife", stamped(n), T0 + timedelta(seconds=n))
    server.add("a-alerts", stamped(900), T0)
    server.add("a-owner", make_message(5), T0)  # no key header
    box = make(server)
    assert asyncio.run(box.find_by_key(make_key(3), T0 - timedelta(minutes=10))) is True
    assert asyncio.run(box.find_by_key(make_key(900), T0 - timedelta(minutes=10))) is True
    assert asyncio.run(box.find_by_key(make_key(901), T0 - timedelta(minutes=10))) is False
    # A message that arrived before the search start is not read.
    assert asyncio.run(box.find_by_key(make_key(3), T0 + timedelta(seconds=100))) is False


def test_find_by_key_needs_the_exact_key() -> None:
    server = MiniJmap()
    server.add("a-owner", stamped(12), T0)
    box = make(server)
    assert asyncio.run(box.find_by_key(make_key(1), T0 - timedelta(minutes=1))) is False
    assert asyncio.run(box.find_by_key(make_key(12)[:-1], T0 - timedelta(minutes=1))) is False


def test_find_by_key_raises_when_one_account_cannot_be_read() -> None:
    server = MiniJmap()
    server.fail_query_for = "a-alerts"
    with pytest.raises(JmapMethodError):
        asyncio.run(make(server).find_by_key(make_key(1), T0))


def test_import_held_makes_the_mailbox_one_time_and_the_dedupe_check_finds_the_message() -> None:
    server = MiniJmap()
    box = make(server)
    asyncio.run(box.import_held("wife", stamped(1), T0))
    asyncio.run(box.import_held("wife", stamped(2), T0))
    names = list(server.mailboxes["a-wife"].values())
    assert names == ["Inbox", "Held"]
    held_id = next(i for i, n in server.mailboxes["a-wife"].items() if n == "Held")
    assert [e["mb"] for e in server.emails["a-wife"]] == [held_id, held_id]
    assert server.emails["a-wife"][0]["data"] == stamped(1)
    assert asyncio.run(box.find_by_key(make_key(2), T0 - timedelta(minutes=10))) is True
    # An unknown slot uses the owner account.
    asyncio.run(box.import_held("nobody", stamped(3), T0))
    assert len(server.emails["a-owner"]) == 1


def test_import_error_raises_and_already_exists_is_a_success() -> None:
    server = MiniJmap()
    box = make(server)
    server.import_error = "overQuota"
    with pytest.raises(RuntimeError):
        asyncio.run(box.import_held("owner", stamped(1), T0))
    server.import_error = "alreadyExists"
    asyncio.run(box.import_held("owner", stamped(1), T0))


def test_owner_account_is_required() -> None:
    with pytest.raises(ValueError):
        JmapMailbox(JmapClient(MiniJmap()), {"wife": JmapAccount(account_id="a", key="k", slot="wife")})
