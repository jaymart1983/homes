"""M5a live check against a real Stalwart server. scout/ops/ci/mail-api-live.sh runs this file.

The file runs in the app image on a private Docker network. It is not a pytest module.
Usage: python live_check.py KEY_FILE
Environment: SCOUT_MAIL_JMAP_URL, the JMAP API URL of the test server.

Steps:
1. Read the key file of apply-config.sh form and check each key with the import command code.
2. Put test messages into the accounts with JMAP blob upload and Email/import.
3. Run the M5a checks through scout.mail.service with the real server.
The output holds no key. The last line is "LIVE PASS" or the script exits with 1.
"""

from __future__ import annotations

import asyncio
import io
import logging
import os
import sys
import time
from typing import Any

import httpx

from scout.egress.mail_jmap import JmapTransport, MailAuthFailed
from scout.mail.accounts import MailAccess
from scout.mail.cli import parse_key_file, verify_keys
from scout.mail.jmap import JmapAccount, JmapClient, JmapMethodError
from scout.mail.service import MailNotFound, MailReadOnly, MailService

UNIQUE = "zebrafinchquartz"
LOG = io.StringIO()


def check(condition: bool, text: str) -> None:
    if not condition:
        print(f"LIVE FAIL: {text}")
        sys.exit(1)
    print(f"LIVE PASS: {text}")


def message(to: str, subject: str, body: str, msg_id: str, reply_to: str | None = None) -> bytes:
    lines = [
        "From: Pat Sender <pat@example.org>",
        f"To: {to}",
        f"Subject: {subject}",
        "Date: Sat, 14 Nov 2026 18:00:00 -0700",
        f"Message-ID: <{msg_id}@example.org>",
    ]
    if reply_to:
        lines += [f"In-Reply-To: <{reply_to}@example.org>", f"References: <{reply_to}@example.org>"]
    lines += ["MIME-Version: 1.0", "Content-Type: text/plain; charset=utf-8", "", body, ""]
    return "\r\n".join(lines).encode()


class Seeder:
    """Put messages into one account. It uses httpx directly, because the app transport has no upload."""

    def __init__(self, base: str, account: JmapAccount, client: JmapClient) -> None:
        self.base = base.rstrip("/").removesuffix("/jmap")
        self.account = account
        self.client = client

    async def mailbox(self, role: str | None, name: str | None = None) -> str:
        (res,) = await self.client.call(self.account, [("Mailbox/get", {"ids": None})])
        for m in res["list"]:
            if (role and m.get("role") == role) or (name and m.get("name") == name):
                return m["id"]
        if name is None:
            raise RuntimeError(f"No mailbox with the role {role}.")
        (res,) = await self.client.call(self.account, [("Mailbox/set", {"create": {"n": {"name": name}}})])
        return res["created"]["n"]["id"]

    async def put(self, raw: bytes, mailbox_id: str, seen: bool = False) -> str:
        async with httpx.AsyncClient(trust_env=False, timeout=20) as http:
            r = await http.post(
                f"{self.base}/jmap/upload/{self.account.account_id}/",
                content=raw,
                headers={"Authorization": f"Bearer {self.account.key}", "Content-Type": "message/rfc822"},
            )
        r.raise_for_status()
        blob = r.json()["blobId"]
        (res,) = await self.client.call(
            self.account,
            [
                (
                    "Email/import",
                    {
                        "emails": {
                            "i": {
                                "blobId": blob,
                                "mailboxIds": {mailbox_id: True},
                                "keywords": {"$seen": True} if seen else {},
                            }
                        }
                    },
                )
            ],
        )
        created = (res.get("created") or {}).get("i")
        if not created:
            raise RuntimeError(f"Email/import failed: {res.get('notCreated')}")
        return created["id"]


async def main(key_file: str) -> None:
    url = os.environ["SCOUT_MAIL_JMAP_URL"]
    with open(key_file, encoding="utf-8") as f:
        slots = parse_key_file(f.read())
    keys = [s.key for s in slots.values()]
    client = JmapClient(JmapTransport(url))
    problems = await verify_keys(client, slots)
    check(problems == [], "each app key works and the import command accepts it")
    check(slots["owner"].address == "owner@scoutguide.net", "the JMAP session gives the account address")

    acc = {s: JmapAccount(account_id=v.account_id, key=v.key, slot=s) for s, v in slots.items()}
    seed = {s: Seeder(url, a, client) for s, a in acc.items()}

    owner_inbox = await seed["owner"].mailbox("inbox")
    await seed["owner"].put(
        message("owner@scoutguide.net", "Open house", "Saturday at ten.", "oh1"), owner_inbox
    )
    await seed["owner"].put(
        message("owner@scoutguide.net", "Re: Open house", "See you there.", "oh2", reply_to="oh1"),
        owner_inbox,
        seen=True,
    )
    await seed["owner"].put(
        message("owner@scoutguide.net", "Loan", f"Rate lock {UNIQUE} for 30 days.", "loan"), owner_inbox
    )
    await seed["owner"].put(
        message("owner@scoutguide.net", "Inspection", "Report ready.", "insp"), owner_inbox, seen=True
    )
    wife_inbox = await seed["wife"].mailbox("inbox")
    wife_ids = [
        await seed["wife"].put(
            message("wife@scoutguide.net", f"Wife {i}", f"Private {i}.", f"w{i}"), wife_inbox
        )
        for i in range(8)
    ]
    alerts_inbox = await seed["alerts"].mailbox("inbox")
    quarantine = await seed["alerts"].mailbox(None, "Quarantine")
    await seed["alerts"].put(
        message("alerts@scoutguide.net", "New listing", "3 bed in Millcreek.", "al1"), alerts_inbox
    )
    hidden = await seed["alerts"].put(
        message("alerts@scoutguide.net", "Forged", "Forged alert.", "al2"), quarantine
    )

    svc = MailService(client)
    a = MailAccess(1, acc["owner"], slots["owner"].address, acc["alerts"], slots["alerts"].address)
    b = MailAccess(2, acc["wife"], slots["wife"].address, acc["alerts"], slots["alerts"].address)

    # Check 1: own Inbox with correct counts.
    res = await svc.mailboxes(a)
    inbox = next(m for m in res["own"]["mailboxes"] if m["role"] == "inbox")
    counts = (inbox["total_emails"], inbox["unread_emails"], inbox["total_threads"], inbox["unread_threads"])
    check(counts == (4, 2, 3, 2), f"owner Inbox counts (emails, unread, threads, unread threads) = {counts}")
    res_b = await svc.mailboxes(b)
    inbox_b = next(m for m in res_b["own"]["mailboxes"] if m["role"] == "inbox")
    check(inbox_b["total_emails"] == 8, f"wife Inbox has 8 messages ({inbox_b['total_emails']})")
    threads = await svc.threads(a, "own")
    subjects = sorted(t["subject"] for t in threads["threads"])
    check(subjects == ["Inspection", "Loan", "Re: Open house"], f"thread list collapses threads: {subjects}")
    oh = next(t for t in threads["threads"] if t["subject"] == "Re: Open house")
    check(oh["message_count"] == 2 and oh["unread"], "a thread with two messages counts 2 and shows unread")

    # Check 2: user A cannot read a message of user B.
    (owner_ids,) = await client.call(acc["owner"], [("Email/query", {})])
    foreign = [i for i in wife_ids if i not in owner_ids["ids"]]
    check(bool(foreign), "the wife account has message IDs that the owner account does not have")
    (wife_mail,) = await client.call(
        acc["wife"], [("Email/get", {"ids": [foreign[-1]], "properties": ["threadId"]})]
    )
    foreign_thread = wife_mail["list"][0]["threadId"]
    (owner_threads,) = await client.call(acc["owner"], [("Thread/get", {"ids": [foreign_thread]})])
    if not owner_threads["list"]:
        try:
            await svc.thread(a, "own", foreign_thread)
            check(False, "user A read a thread of user B")
        except MailNotFound:
            check(True, "user A gets not-found for a thread ID of user B")
    for call in (
        svc.set_flags(a, "own", foreign[-1], True, None),
        svc.move_messages(a, "own", foreign[-1], "trash"),
    ):
        try:
            await call
            check(False, "user A changed a message of user B")
        except MailNotFound:
            pass
    check(True, "user A gets not-found for a change on a message ID of user B")
    wrong = JmapAccount(account_id=acc["wife"].account_id, key=acc["owner"].key)
    try:
        await client.call(wrong, [("Mailbox/get", {"ids": None})])
        check(False, "the owner key read the wife account")
    except (JmapMethodError, MailAuthFailed) as exc:
        check(True, f"the owner key cannot read the wife account ({type(exc).__name__})")

    # Check 3: both users read the alerts Inbox. Each change is refused. Quarantine is not visible.
    for who in (a, b):
        r = await svc.threads(who, "alerts")
        check(
            [t["subject"] for t in r["threads"]] == ["New listing"],
            f"user {who.user_id} reads the alerts Inbox",
        )
    (hidden_mail,) = await client.call(
        acc["alerts"], [("Email/get", {"ids": [hidden], "properties": ["threadId"]})]
    )
    try:
        await svc.thread(a, "alerts", hidden_mail["list"][0]["threadId"])
        check(False, "the Quarantine message is visible")
    except MailNotFound:
        check(True, "a Quarantine message of alerts@ is not visible")
    alert_head = (await svc.threads(a, "alerts"))["threads"][0]
    for call in (
        svc.set_flags(a, "alerts", alert_head["email_id"], True, None),
        svc.move_thread(b, "alerts", alert_head["thread_id"], "trash", None),
    ):
        try:
            await call
            check(False, "a change on the alerts mailbox worked")
        except MailReadOnly:
            pass
    check(True, "each change on the alerts mailbox is refused")

    # Check 4: search finds a unique word in 2 seconds or less. Wait for the index first.
    found: dict[str, Any] = {}
    for _ in range(60):
        found = await svc.threads(a, "own", query=UNIQUE)
        if found["threads"]:
            break
        await asyncio.sleep(1)
    start = time.monotonic()
    found = await svc.threads(a, "own", query=UNIQUE)
    elapsed = time.monotonic() - start
    check(
        [t["subject"] for t in found["threads"]] == ["Loan"], "search finds the thread with the unique word"
    )
    check(elapsed <= 2.0, f"search time {elapsed:.3f} s is 2 seconds or less")
    check(
        any(s["mark"] for s in found["threads"][0]["snippet"]), "the snippet marks the hit as a text segment"
    )
    check("<mark>" not in repr(found), "the search result holds no HTML tag")
    other = await svc.threads(b, "own", query=UNIQUE)
    check(other["threads"] == [], "search of user B does not find the word of user A")

    # Changes on the own mailbox.
    loan = found["threads"][0]
    await svc.set_flags(a, "own", loan["email_id"], True, True)
    view = await svc.thread(a, "own", loan["thread_id"])
    msg = view["messages"][0]
    check(not msg["unread"] and msg["flagged"], "set_flags sets $seen and $flagged")
    check(UNIQUE in (msg["body_text"] or ""), "the thread view gives the plain-text body")
    moved = await svc.move_messages(a, "own", loan["email_id"], "archive")
    check(moved["role"] == "archive" and moved["moved"] == [loan["email_id"]], "move to Archive works")
    junk = await svc.move_messages(a, "own", loan["email_id"], "junk")
    (kw,) = await client.call(
        acc["owner"], [("Email/get", {"ids": [loan["email_id"]], "properties": ["keywords"]})]
    )
    check(junk["role"] == "junk" and kw["list"][0]["keywords"].get("$junk"), "move to Junk sets $junk")
    await svc.move_messages(a, "own", loan["email_id"], "inbox")
    (kw,) = await client.call(
        acc["owner"], [("Email/get", {"ids": [loan["email_id"]], "properties": ["keywords"]})]
    )
    check(bool(kw["list"][0]["keywords"].get("$notjunk")), "move from Junk to Inbox sets $notjunk")

    text = LOG.getvalue()
    check(all(k not in text for k in keys), "no log line holds a key")


if __name__ == "__main__":
    logging.basicConfig(level=logging.DEBUG, stream=LOG)
    out = io.StringIO()
    real = sys.stdout
    sys.stdout = out
    code = 0
    try:
        asyncio.run(main(sys.argv[1]))
    except SystemExit as exc:
        code = int(exc.code or 0)
    except Exception as exc:  # noqa: BLE001 - print the error type and stop
        print(f"LIVE FAIL: {type(exc).__name__}: {exc}")
        code = 1
    sys.stdout = real
    printed = out.getvalue()
    with open(sys.argv[1], encoding="utf-8") as f:
        secrets = [line.split("=", 1)[1].strip() for line in f if line.startswith("MAIL_JMAP_KEY_")]
    if any(s and s in printed for s in secrets):
        print("LIVE FAIL: the output held a key. The output is not shown.")
        sys.exit(1)
    print(printed, end="")
    if code == 0:
        print("LIVE PASS")
    sys.exit(code)
