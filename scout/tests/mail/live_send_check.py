"""M7a live check: the send service against a real Stalwart server and the mock relay.

scout/ops/ci/mail-api-live.sh runs this file in the app image on a private Docker network. It is not a
pytest module. The mock relay (tests/mailrelay/mock_relay.py) writes each message that it gets to a
folder. This script reads that folder. No message leaves the computer.
Usage: python live_send_check.py KEY_FILE RELAY_OUT_DIR
Environment: SCOUT_MAIL_JMAP_URL, the JMAP API URL of the test server.

Checks of subsystem-mail.md M7a:
1. The raw message of a reply has In-Reply-To and References. It has no Bcc header.
2. Fast send requests with the same draft give one message at the relay.
3. An attachment total above the compose limit gets a clear error before the send.
4. A relay rejection gives a bounce in the Inbox of the sender (the failure is visible).
The send ledger is the in-memory ledger of the tests. tests/app/test_m7a_mail_send_db.py checks the
SQL ledger.
"""

from __future__ import annotations

import asyncio
import email
import hashlib
import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Any

from scout.egress.mail_jmap import JmapTransport
from scout.mail import compose
from scout.mail.accounts import MailAccess
from scout.mail.cli import parse_key_file
from scout.mail.compose import (
    Address,
    AttachmentRef,
    ComposeService,
    ComposeTooLarge,
    DraftInput,
    ReplySource,
)
from scout.mail.jmap import USING_SUBMISSION, JmapAccount, JmapClient
from scout.mail.service import MailNotFound, MailService
from tests.mail.live_check import LOG, Seeder, check
from tests.mail.memory_ledger import MemorySendLedger

GMAIL_ID = "CAF-m7a-live-2"
GMAIL_FIRST = "CAF-m7a-live-1"


def gmail_message() -> bytes:
    lines = [
        "From: Fran Friend <friend@example.com>",
        "To: owner@scoutguide.net",
        "Subject: Tour on Friday",
        "Date: Sat, 14 Nov 2026 18:00:00 -0700",
        f"Message-ID: <{GMAIL_ID}@mail.gmail.com>",
        f"In-Reply-To: <{GMAIL_FIRST}@mail.gmail.com>",
        f"References: <{GMAIL_FIRST}@mail.gmail.com>",
        "MIME-Version: 1.0",
        "Content-Type: text/plain; charset=utf-8",
        "",
        "Can you come at 3?",
        "",
    ]
    return "\r\n".join(lines).encode()


def relay_events(out: Path) -> list[dict[str, Any]]:
    path = out / "events.ndjson"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


async def wait_for(out: Path, rcpt: str, kind: str, seconds: int = 90) -> list[dict[str, Any]]:
    """Wait until the relay has an event of the kind for the recipient. Return each such event."""
    found: list[dict[str, Any]] = []
    for _ in range(seconds):
        found = [e for e in relay_events(out) if e.get("event") == kind and rcpt in (e.get("rcpts") or [])]
        if found:
            # Give a second message time to arrive, so a duplicate cannot hide.
            await asyncio.sleep(8)
            return [e for e in relay_events(out) if e.get("event") == kind and rcpt in (e.get("rcpts") or [])]
        await asyncio.sleep(1)
    return found


async def main(key_file: str, relay_dir: str) -> None:
    out = Path(relay_dir)
    url = os.environ["SCOUT_MAIL_JMAP_URL"]
    with open(key_file, encoding="utf-8") as f:
        slots = parse_key_file(f.read())
    client = JmapClient(JmapTransport(url))
    acc = {s: JmapAccount(account_id=v.account_id, key=v.key, slot=s) for s, v in slots.items()}
    a = MailAccess(1, acc["owner"], "owner@scoutguide.net", acc["alerts"], "alerts@scoutguide.net")
    b = MailAccess(2, acc["wife"], "wife@scoutguide.net", acc["alerts"], "alerts@scoutguide.net")
    ledger = MemorySendLedger()
    svc = ComposeService(client, ledger)
    mail = MailService(client)

    seeder = Seeder(url, acc["owner"], client)
    source_id = await seeder.put(gmail_message(), await seeder.mailbox("inbox"))

    # Attachments, draft, second save, draft read.
    file_a = os.urandom(300_000)
    file_b = b"Offer notes.\nLine 2.\n"
    up_a = await svc.upload(a, file_a, "application/pdf")
    up_b = await svc.upload(a, file_b, "text/plain")
    check(up_a["size"] == len(file_a) and up_b["size"] == len(file_b), "upload stores two files")
    first = await svc.save_draft(
        a,
        DraftInput(
            to=(Address("friend@example.com", "Fran Friend"),), subject="Re: Tour on Friday", body="Draft."
        ),
        "Owner Name",
    )
    draft = await svc.save_draft(
        a,
        DraftInput(
            to=(Address("friend@example.com", "Fran Friend"),),
            bcc=(Address("hidden@example.com"),),
            subject="Re: Tour on Friday",
            body="Yes, 3 is good.\n\n> Can you come at 3?\n",
            attachments=(
                AttachmentRef(up_a["blob_id"], "Offer letter.pdf", "application/pdf"),
                AttachmentRef(up_b["blob_id"], "notes.txt", "text/plain"),
            ),
            reply=ReplySource("own", source_id),
            replace_id=first["draft_id"],
        ),
        "Owner Name",
    )
    check(draft["attachments_bytes"] == len(file_a) + len(file_b), "the draft reports the attachment total")
    try:
        await svc.get_draft(a, first["draft_id"])
        check(False, "the replaced draft still exists")
    except MailNotFound:
        check(True, "a second save removes the earlier draft")
    got = await svc.get_draft(a, draft["draft_id"])
    check(
        [x["name"] for x in got["attachments"]] == ["Offer letter.pdf", "notes.txt"]
        and got["bcc"] == [{"name": None, "email": "hidden@example.com"}]
        and got["body_text"].startswith("Yes, 3 is good.")
        and got["in_reply_to"] == [f"{GMAIL_ID}@mail.gmail.com"],
        "the stored draft gives recipients, text, attachments and the reply header",
    )
    again = await svc.save_draft(
        a,
        DraftInput(
            to=(Address("friend@example.com", "Fran Friend"),),
            bcc=(Address("hidden@example.com"),),
            subject="Re: Tour on Friday",
            body="Yes, 3 is good.\n\n> Can you come at 3?\n",
            attachments=tuple(AttachmentRef(x["blob_id"], x["name"], x["type"]) for x in got["attachments"]),
            replace_id=draft["draft_id"],
        ),
        "Owner Name",
    )
    check(
        again["attachments_bytes"] == draft["attachments_bytes"],
        "a later save keeps the attachments of the draft",
    )
    draft_id = again["draft_id"]
    try:
        await svc.send(b, draft_id)
        check(False, "user B sent a draft of user A")
    except MailNotFound:
        check(True, "user B gets not-found for a draft of user A")

    # Check 2: fast send requests give one message.
    results = await asyncio.gather(*(svc.send(a, draft_id) for _ in range(4)))
    check(
        sorted(r["duplicate"] for r in results) == [False, True, True, True],
        "one of four fast requests sends",
    )
    events = await wait_for(out, "friend@example.com", "message")
    check(len(events) == 1, f"the relay got one message for four fast send requests ({len(events)})")
    later = await svc.send(a, draft_id)
    check(
        later == {"status": "sent", "duplicate": True, "email_id": draft_id}, "a later request sends nothing"
    )
    (subs,) = await client.call(
        acc["owner"],
        [("EmailSubmission/query", {"filter": {"emailIds": [draft_id]}})],
        using=USING_SUBMISSION,
    )
    print(
        f"LIVE INFO: EmailSubmission/query lists {len(subs.get('ids') or [])} submission(s) of the sent draft"
    )
    ledger.rows.clear()
    proof = await svc.send(a, draft_id)
    check(
        proof["duplicate"] is True,
        "with an empty ledger, the submission on the mail server stops a second send",
    )
    await asyncio.sleep(5)
    events = [e for e in relay_events(out) if e.get("event") == "message"]
    check(len(events) == 1, "the relay still has one message")
    event = events[0]
    check(event["sender"] == "owner@scoutguide.net", "MAIL FROM is the own address")
    check(
        sorted(event["rcpts"]) == ["friend@example.com", "hidden@example.com"],
        "the envelope has To and Bcc recipients",
    )

    # Check 1: the raw message.
    raw = (out / event["file"]).read_bytes()
    msg = email.message_from_bytes(raw)
    check(
        msg["In-Reply-To"].strip() == f"<{GMAIL_ID}@mail.gmail.com>", f"In-Reply-To = {msg['In-Reply-To']!r}"
    )
    refs = (msg["References"] or "").split()
    check(refs == [f"<{GMAIL_FIRST}@mail.gmail.com>", f"<{GMAIL_ID}@mail.gmail.com>"], f"References = {refs}")
    check(
        msg["Bcc"] is None and b"hidden@example.com" not in raw,
        "the raw message has no Bcc header and no Bcc address",
    )
    check("owner@scoutguide.net" in msg["From"] and "Owner Name" in msg["From"], f"From = {msg['From']!r}")
    check(msg["Sender"] is None, "the raw message has no Sender header")
    check(
        (msg["Message-ID"] or "").strip().endswith("@scoutguide.net>"), f"Message-ID = {msg['Message-ID']!r}"
    )
    check(msg["Date"] is not None and msg["Subject"] == "Re: Tour on Friday", "Date and Subject are present")
    parts = {p.get_filename(): p.get_payload(decode=True) for p in msg.walk() if p.get_filename()}
    check(
        hashlib.sha256(parts.get("Offer letter.pdf") or b"").hexdigest() == hashlib.sha256(file_a).hexdigest()
        and parts.get("notes.txt") == file_b,
        "each attachment arrives with an equal SHA-256",
    )
    text = next(
        p.get_payload(decode=True).decode()
        for p in msg.walk()
        if p.get_content_type() == "text/plain" and not p.get_filename()
    )
    check(
        text.replace("\r\n", "\n").startswith("Yes, 3 is good.\n\n> Can you come at 3?"),
        "the text body arrives unchanged",
    )

    # The sent message is in Sent, with no $draft keyword, in the thread of the source.
    (sent_mail,) = await client.call(
        acc["owner"],
        [("Email/get", {"ids": [draft_id, source_id], "properties": ["mailboxIds", "keywords", "threadId"]})],
    )
    by_id = {e["id"]: e for e in sent_mail["list"]}
    sent_box = await seeder.mailbox("sent")
    check(
        list(by_id[draft_id]["mailboxIds"]) == [sent_box] and "$draft" not in by_id[draft_id]["keywords"],
        "the sent message is in Sent with no $draft keyword",
    )
    check(
        by_id[draft_id]["threadId"] == by_id[source_id]["threadId"],
        "the reply is in the thread of the source message",
    )

    # Check 3: attachments above the limit.
    real_limit = compose.MAX_ATTACHMENTS_BYTES
    compose.MAX_ATTACHMENTS_BYTES = 200_000
    try:
        await svc.save_draft(
            a,
            DraftInput(
                to=(Address("big@example.com"),),
                subject="Too large",
                body="x",
                attachments=(AttachmentRef(up_a["blob_id"], "big.pdf", "application/pdf"),),
            ),
        )
        check(False, "a draft above the attachment limit was saved")
    except ComposeTooLarge as exc:
        check("300000 bytes" in str(exc), f"clear error above the limit: {exc}")
    finally:
        compose.MAX_ATTACHMENTS_BYTES = real_limit
    drafts = await mail.threads(a, "own", mailbox_id=await seeder.mailbox("drafts"))
    check(drafts["threads"] == [], "no draft stays in Drafts after the size error")
    check(
        not [e for e in relay_events(out) if "big@example.com" in (e.get("rcpts") or [])],
        "the relay got nothing",
    )

    # Check 4: a relay rejection is visible as a bounce in the Inbox.
    before = {t["thread_id"] for t in (await mail.threads(a, "own"))["threads"]}
    bad = await svc.save_draft(
        a, DraftInput(to=(Address("suppressed@example.com"),), subject="m7a-bounce-check", body="Text.")
    )
    sent = await svc.send(a, bad["draft_id"])
    check(
        sent["status"] == "sent" and not sent["duplicate"],
        "the mail server accepts the message for a bad recipient",
    )
    rejected = await wait_for(out, "suppressed@example.com", "rejected")
    check(len(rejected) >= 1, "the relay rejects the suppressed recipient")
    bounce: list[dict[str, Any]] = []
    start = time.monotonic()
    while time.monotonic() - start < 120 and not bounce:
        await asyncio.sleep(3)
        bounce = [t for t in (await mail.threads(a, "own"))["threads"] if t["thread_id"] not in before]
    check(bool(bounce), "a bounce arrives in the Inbox of the sender")
    print(f"LIVE INFO: bounce subject = {bounce[0]['subject']!r}, unread = {bounce[0]['unread']}")

    # Delete for all time works only in Trash.
    try:
        await svc.destroy_trashed(a, source_id)
        check(False, "a message in the Inbox was removed")
    except MailNotFound:
        pass
    await mail.move_messages(a, "own", source_id, "trash")
    gone = await svc.destroy_trashed(a, source_id)
    check(gone == {"deleted": [source_id]}, "a message in Trash is removed for all time")

    keys = [s.key for s in slots.values()]
    check(all(k not in LOG.getvalue() for k in keys), "no log line holds a key")


if __name__ == "__main__":
    logging.basicConfig(level=logging.DEBUG, stream=LOG)
    try:
        asyncio.run(main(sys.argv[1], sys.argv[2]))
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001 - print the error type and stop
        print(f"LIVE FAIL: {type(exc).__name__}: {exc}")
        sys.exit(1)
    print("LIVE PASS")
