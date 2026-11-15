"""Unit tests of the send service scout.mail.compose (work package M7a). The tests were written first.

Covered checks of subsystem-mail.md M7a, at the service level with the fake JMAP server:
- A reply has In-Reply-To and References, so the recipient sees it in the same conversation.
- Two fast send requests with the same draft give one message.
- An attachment total above the compose limit gets a clear error before the send.
Also: the sender is always the own address, the alerts account cannot send, a lost answer of the mail
server never gives a second message, and no error text holds a JMAP key.
scout/ops/ci/mail-api-live.sh runs the same flow against a real Stalwart server and a mock relay.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

import pytest

from scout.egress.mail_jmap import JmapTransport, MailJmapError, MailRequestRefused
from scout.mail import compose
from scout.mail.accounts import MailAccess
from scout.mail.compose import (
    Address,
    AttachmentRef,
    ComposeInvalid,
    ComposeService,
    ComposeTooLarge,
    DraftInput,
    ReplySource,
    SendConflict,
    SendRateLimited,
    SendRejected,
)
from scout.mail.jmap import JmapAccount, JmapClient
from scout.mail.service import MailNotFound
from tests.mail.fake_jmap import API_URL, FakeJmap
from tests.mail.memory_ledger import MemorySendLedger

KEY_A = "API_m7a-user-a-0123456789"
KEY_B = "API_m7a-user-b-0123456789"
KEY_ALERTS = "API_m7a-alerts-0123456789"
FRIEND = Address("friend@gmail.com", "Fran Friend")


class World:
    def __init__(self) -> None:
        self.fake = FakeJmap()
        self.fake.add_account("accA", "owner@scoutguide.net", KEY_A)
        self.fake.add_account("accB", "wife@scoutguide.net", KEY_B)
        self.fake.add_account("accAl", "alerts@scoutguide.net", KEY_ALERTS)
        self.ledger = MemorySendLedger()
        self.transport = JmapTransport(API_URL, transport=self.fake.transport())
        self.svc = ComposeService(JmapClient(self.transport), self.ledger)
        alerts = JmapAccount("accAl", KEY_ALERTS, "alerts")
        self.a = MailAccess(
            1, JmapAccount("accA", KEY_A, "owner"), "owner@scoutguide.net", alerts, "alerts@scoutguide.net"
        )
        self.b = MailAccess(
            2, JmapAccount("accB", KEY_B, "wife"), "wife@scoutguide.net", alerts, "alerts@scoutguide.net"
        )

    @property
    def acc(self) -> Any:
        return self.fake.accounts["accA"]

    def box(self, role: str, account: str = "accA") -> str:
        return self.fake.mailbox_id(account, role)

    def draft(self, **kw: Any) -> DraftInput:
        values: dict[str, Any] = {"to": (FRIEND,), "subject": "Hello", "body": "First line.\nSecond line."}
        values.update(kw)
        return DraftInput(**values)

    def save(self, access: MailAccess | None = None, **kw: Any) -> dict[str, Any]:
        return run(self.svc.save_draft(access or self.a, self.draft(**kw), from_name="Owner Name"))

    def gmail_message(self) -> dict[str, Any]:
        """Put a message from Gmail with an earlier reference into the Inbox of user A."""
        mail = self.fake.add_email(
            "accA", "Tour on Friday", "Can you come at 3?", sender=("Fran Friend", "friend@gmail.com")
        )
        mail["messageId"] = ["CAF-abc123@mail.gmail.com"]
        mail["inReplyTo"] = ["first-1@mail.gmail.com"]
        mail["references"] = ["first-0@mail.gmail.com", "first-1@mail.gmail.com"]
        return mail


def run(coro: Any) -> Any:
    return asyncio.run(coro)


@pytest.fixture
def w() -> World:
    return World()


# ---------------------------------------------------------------- limits


def test_the_compose_limits_equal_the_relay_contract() -> None:
    contract = json.loads((Path(__file__).resolve().parents[2] / "contracts/mail-relay.json").read_text())
    c = contract["compose"]
    assert compose.MAX_MESSAGE_BYTES == c["max_message_bytes"]
    assert compose.MAX_ATTACHMENTS_BYTES == c["max_attachments_bytes"]
    assert compose.MAX_RECIPIENTS == c["max_recipients"]
    assert compose.MAX_SUBJECT_CHARS == c["max_subject_chars"]
    assert compose.limits()["max_attachments_bytes"] == c["max_attachments_bytes"]


# ---------------------------------------------------------------- drafts


def test_a_draft_is_saved_in_drafts_with_the_own_sender(w: World) -> None:
    res = w.save(cc=(Address("c@example.org"),), bcc=(Address("hidden@example.org"),))
    mail = w.acc.emails[res["draft_id"]]
    assert mail["mailboxIds"] == {w.box("drafts"): True}
    assert mail["keywords"] == {"$draft": True, "$seen": True}
    assert mail["from"] == [{"name": "Owner Name", "email": "owner@scoutguide.net"}]
    assert mail["to"] == [{"name": "Fran Friend", "email": "friend@gmail.com"}]
    assert mail["bcc"] == [{"email": "hidden@example.org"}]
    assert mail["messageId"][0].endswith("@scoutguide.net")
    assert mail["inReplyTo"] is None and mail["references"] is None
    assert w.acc.submissions == []
    got = run(w.svc.get_draft(w.a, res["draft_id"]))
    assert got["to"] == [{"name": "Fran Friend", "email": "friend@gmail.com"}]
    assert got["bcc"] == [{"name": None, "email": "hidden@example.org"}]
    assert got["subject"] == "Hello" and got["body_text"] == "First line.\nSecond line."


def test_a_draft_can_have_no_recipient_but_a_send_cannot(w: World) -> None:
    res = w.save(to=())
    with pytest.raises(ComposeInvalid, match="recipient"):
        run(w.svc.send(w.a, res["draft_id"]))
    assert w.acc.submissions == [] and w.ledger.rows == {}


def test_a_second_save_replaces_the_draft(w: World) -> None:
    first = w.save()
    second = w.save(body="New text.", replace_id=first["draft_id"])
    assert first["draft_id"] not in w.acc.emails
    assert w.acc.emails[second["draft_id"]]["_body"] == "New text."
    assert len([e for e in w.acc.emails.values() if w.box("drafts") in e["mailboxIds"]]) == 1


def test_a_save_cannot_replace_a_message_that_is_not_a_draft(w: World) -> None:
    inbox_mail = w.fake.add_email("accA", "Keep me", "Text.")
    with pytest.raises(MailNotFound):
        w.save(replace_id=inbox_mail["id"])
    assert inbox_mail["id"] in w.acc.emails
    # A message that the user moved into Drafts has no $draft keyword. It stays too.
    inbox_mail["mailboxIds"] = {w.box("drafts"): True}
    with pytest.raises(MailNotFound):
        w.save(replace_id=inbox_mail["id"])
    with pytest.raises(MailNotFound):
        run(w.svc.delete_draft(w.a, inbox_mail["id"]))
    assert inbox_mail["id"] in w.acc.emails
    assert len(w.acc.emails) == 1  # no new draft was left behind


def test_user_b_cannot_read_replace_or_send_a_draft_of_user_a(w: World) -> None:
    res = w.save()
    for call in (
        w.svc.get_draft(w.b, res["draft_id"]),
        w.svc.delete_draft(w.b, res["draft_id"]),
        w.svc.send(w.b, res["draft_id"]),
        w.svc.save_draft(w.b, w.draft(replace_id=res["draft_id"])),
    ):
        with pytest.raises(MailNotFound):
            run(call)
    assert res["draft_id"] in w.acc.emails
    assert w.acc.submissions == [] and w.fake.accounts["accB"].submissions == []


def test_delete_draft_removes_only_a_draft(w: World) -> None:
    res = w.save()
    assert run(w.svc.delete_draft(w.a, res["draft_id"])) == {"deleted": [res["draft_id"]]}
    assert res["draft_id"] not in w.acc.emails


@pytest.mark.parametrize(
    "bad",
    [
        {"to": (Address("no-at-sign"),)},
        {"to": (Address("a@b"),)},
        {"to": (Address("a b@example.org"),)},
        {"to": (Address("a@example.org\r\nBcc: x@evil.example"),)},
        {"to": (Address("a@example.org", "Name\r\nBcc: x@evil.example"),)},
        {"to": (Address(".a@example.org"),)},
        {"to": (Address("a..b@example.org"),)},
        {"subject": "Line one\r\nBcc: x@evil.example"},
        {"subject": "x" * 999},
        {"body": "x" * (compose.MAX_BODY_BYTES + 1)},
        {"to": tuple(Address(f"p{i}@example.org") for i in range(51))},
        {"attachments": tuple(AttachmentRef("b1", f"f{i}.txt", "text/plain") for i in range(21))},
        {"attachments": (AttachmentRef("not a blob id", "f.txt", "text/plain"),)},
        {"attachments": (AttachmentRef("b1", "bad\r\nname.txt", "text/plain"),)},
        {"attachments": (AttachmentRef("b1", "f.txt", "text/plain; x=\r\ny"),)},
        {"replace_id": "not an id"},
        {"reply": ReplySource("other", "e1")},
    ],
)
def test_bad_draft_values_are_refused_before_any_request(w: World, bad: dict) -> None:
    with pytest.raises(ComposeInvalid):
        w.save(**bad)
    assert w.fake.requests == []


def test_recipients_are_deduplicated_and_50_are_accepted(w: World) -> None:
    many = tuple(Address(f"p{i}@example.org") for i in range(50))
    res = w.save(to=many, cc=(Address("P0@example.org"),))
    mail = w.acc.emails[res["draft_id"]]
    assert len(mail["to"]) == 50 and not mail["cc"]


def test_an_unknown_attachment_blob_gives_a_clear_error(w: World) -> None:
    other = w.fake.add_blob("accB", b"private file of user B")
    with pytest.raises(ComposeInvalid, match="Upload the file again"):
        w.save(attachments=(AttachmentRef(other, "b.txt", "text/plain"),))
    assert w.acc.emails == {}


# ---------------------------------------------------------------- threading


def test_a_reply_has_in_reply_to_and_references(w: World) -> None:
    source = w.gmail_message()
    res = w.save(subject="Re: Tour on Friday", reply=ReplySource("own", source["id"]))
    run(w.svc.send(w.a, res["draft_id"]))
    (sub,) = w.acc.submissions
    assert sub["headers"]["inReplyTo"] == ["CAF-abc123@mail.gmail.com"]
    assert sub["headers"]["references"] == [
        "first-0@mail.gmail.com",
        "first-1@mail.gmail.com",
        "CAF-abc123@mail.gmail.com",
    ]
    assert sub["rcptTo"] == ["friend@gmail.com"] and sub["mailFrom"] == "owner@scoutguide.net"


def test_a_reply_to_a_message_with_no_references_uses_its_in_reply_to(w: World) -> None:
    source = w.gmail_message()
    source["references"] = None
    res = w.save(reply=ReplySource("own", source["id"]))
    mail = w.acc.emails[res["draft_id"]]
    assert mail["references"] == ["first-1@mail.gmail.com", "CAF-abc123@mail.gmail.com"]


def test_a_long_reference_list_keeps_the_first_and_the_last_ids(w: World) -> None:
    source = w.gmail_message()
    source["references"] = [f"r{i}@example.org" for i in range(60)]
    res = w.save(reply=ReplySource("own", source["id"]))
    refs = w.acc.emails[res["draft_id"]]["references"]
    assert len(refs) == compose.MAX_REFERENCES
    assert refs[0] == "r0@example.org" and refs[-1] == "CAF-abc123@mail.gmail.com"
    assert refs[-2] == "r59@example.org"


def test_a_second_save_keeps_the_thread_headers(w: World) -> None:
    source = w.gmail_message()
    first = w.save(reply=ReplySource("own", source["id"]))
    second = w.save(body="Edited.", replace_id=first["draft_id"])
    mail = w.acc.emails[second["draft_id"]]
    assert mail["inReplyTo"] == ["CAF-abc123@mail.gmail.com"]
    assert mail["references"][-1] == "CAF-abc123@mail.gmail.com"
    got = run(w.svc.get_draft(w.a, second["draft_id"]))
    assert got["in_reply_to"] == ["CAF-abc123@mail.gmail.com"]


def test_a_reply_source_must_be_visible_to_the_user(w: World) -> None:
    theirs = w.fake.add_email("accB", "Private", "Text of user B.")
    with pytest.raises(MailNotFound):
        w.save(reply=ReplySource("own", theirs["id"]))
    alert = w.fake.add_email("accAl", "New listing", "3 bed.")
    quarantine = w.fake.add_mailbox("accAl", "Quarantine")
    hidden = w.fake.add_email("accAl", "Forged", "Forged.", mailbox_id=quarantine)
    with pytest.raises(MailNotFound):
        w.save(reply=ReplySource("alerts", hidden["id"]))
    res = w.save(reply=ReplySource("alerts", alert["id"]))
    assert w.acc.emails[res["draft_id"]]["inReplyTo"] == alert["messageId"]
    assert w.acc.emails == {res["draft_id"]: w.acc.emails[res["draft_id"]]}
    # The draft is in the own account. The alerts account gets no draft and no change.
    assert set(w.fake.accounts["accAl"].emails) == {alert["id"], hidden["id"]}


def test_a_hostile_message_id_is_not_copied(w: World) -> None:
    source = w.gmail_message()
    source["messageId"] = ["bad id\r\nBcc: x@evil.example"]
    source["references"] = ["ok@example.org", "x" * 2000, "also bad <"]
    res = w.save(reply=ReplySource("own", source["id"]))
    mail = w.acc.emails[res["draft_id"]]
    assert mail["inReplyTo"] is None
    assert mail["references"] == ["ok@example.org"]


# ---------------------------------------------------------------- send


def test_send_moves_the_draft_to_sent_and_makes_one_submission(w: World) -> None:
    res = w.save()
    out = run(w.svc.send(w.a, res["draft_id"]))
    assert out == {"status": "sent", "duplicate": False, "email_id": res["draft_id"]}
    mail = w.acc.emails[res["draft_id"]]
    assert mail["mailboxIds"] == {w.box("sent"): True}
    assert "$draft" not in mail["keywords"]
    assert len(w.acc.submissions) == 1
    row = w.ledger.by_draft(res["draft_id"])
    assert row["status"] == "sent" and row["recipients"] == 1 and row["submission_id"]


def test_two_fast_send_requests_with_the_same_draft_give_one_message(w: World) -> None:
    res = w.save()

    async def both() -> list[Any]:
        return await asyncio.gather(
            *(w.svc.send(w.a, res["draft_id"]) for _ in range(5)), return_exceptions=True
        )

    outs = run(both())
    assert len(w.acc.submissions) == 1, outs
    assert all(isinstance(o, dict) for o in outs), outs
    assert sorted(o["duplicate"] for o in outs) == [False, True, True, True, True]
    assert {o["status"] for o in outs} <= {"sent", "sending"}


def test_a_repeated_send_after_success_gives_no_second_message(w: World) -> None:
    res = w.save()
    run(w.svc.send(w.a, res["draft_id"]))
    again = run(w.svc.send(w.a, res["draft_id"]))
    assert again == {"status": "sent", "duplicate": True, "email_id": res["draft_id"]}
    assert len(w.acc.submissions) == 1
    # The same holds when the mail server no longer lists the old submission.
    w.fake.hide_submissions = True
    assert run(w.svc.send(w.a, res["draft_id"]))["duplicate"] is True
    assert len(w.acc.submissions) == 1


def test_a_new_draft_with_the_id_of_a_removed_sent_message_is_sent(w: World) -> None:
    # A mail server can give the ID of a removed message to a new message. The ledger key is the
    # Message-ID, so the new draft is a new message for the ledger.
    res = w.save()
    run(w.svc.send(w.a, res["draft_id"]))
    old = w.acc.emails.pop(res["draft_id"])
    with pytest.raises(MailNotFound):
        run(w.svc.send(w.a, res["draft_id"]))
    w.fake.now = "2026-11-16T09:00:00Z"
    new = w.save(subject="Other mail")
    mail = w.acc.emails.pop(new["draft_id"])
    mail["id"] = old["id"]
    w.acc.emails[old["id"]] = mail
    out = run(w.svc.send(w.a, old["id"]))
    assert out == {"status": "sent", "duplicate": False, "email_id": old["id"]}
    assert [s["headers"]["subject"] for s in w.acc.submissions] == ["Hello", "Other mail"]


def test_a_draft_with_no_single_message_id_is_not_sent(w: World) -> None:
    res = w.save()
    w.acc.emails[res["draft_id"]]["messageId"] = ["a@example.org", "b@example.org"]
    with pytest.raises(ComposeInvalid, match="Message-ID"):
        run(w.svc.send(w.a, res["draft_id"]))
    assert w.acc.submissions == [] and w.ledger.rows == {}


def _send_at_retire(w: World, draft_id: str, when: str) -> list[Any]:
    """Make a send request run immediately before or immediately after the retire step of the ledger."""
    real_retire = w.ledger.retire
    outs: list[Any] = []

    async def send() -> None:
        try:
            outs.append(await w.svc.send(w.a, draft_id))
        except Exception as exc:  # noqa: BLE001 - the test examines the error.
            outs.append(exc)

    async def retire(user_id: int, slot: str, key: str | None, email_id: str) -> bool:
        if when == "before":
            await send()
        ok = await real_retire(user_id, slot, key, email_id)
        if when == "after":
            await send()
        return ok

    w.ledger.retire = retire  # type: ignore[method-assign]
    return outs


def test_a_send_during_a_save_keeps_the_sent_message(w: World) -> None:
    # The send request claims the earlier draft after the first ledger check of the save.
    res = w.save()
    outs = _send_at_retire(w, res["draft_id"], "before")
    with pytest.raises(SendConflict):
        w.save(replace_id=res["draft_id"], body="Edited during the send.")
    assert outs == [{"status": "sent", "duplicate": False, "email_id": res["draft_id"]}]
    assert set(w.acc.emails) == {res["draft_id"]}
    assert w.acc.emails[res["draft_id"]]["mailboxIds"] == {w.box("sent"): True}
    assert len(w.acc.submissions) == 1


def test_a_send_after_the_last_check_of_a_save_sends_nothing(w: World) -> None:
    # The send request comes after the last ledger step of the save and before the destroy call.
    # The save has the draft. The send gets "not found" and the new draft stays.
    res = w.save()
    outs = _send_at_retire(w, res["draft_id"], "after")
    new = w.save(replace_id=res["draft_id"], body="Edited during the send.")
    assert len(outs) == 1 and isinstance(outs[0], MailNotFound)
    assert w.acc.submissions == []
    assert set(w.acc.emails) == {new["draft_id"]}
    assert w.ledger.by_draft(res["draft_id"])["status"] == "retired"
    # The new draft has a new key. The user can send it one time.
    w.ledger.retire = MemorySendLedger.retire.__get__(w.ledger)  # type: ignore[method-assign]
    assert run(w.svc.send(w.a, new["draft_id"]))["duplicate"] is False
    assert len(w.acc.submissions) == 1


def test_a_send_during_a_delete_keeps_the_sent_message(w: World) -> None:
    res = w.save()
    outs = _send_at_retire(w, res["draft_id"], "before")
    with pytest.raises(SendConflict):
        run(w.svc.delete_draft(w.a, res["draft_id"]))
    assert outs[0]["status"] == "sent"
    assert w.acc.emails[res["draft_id"]]["mailboxIds"] == {w.box("sent"): True}
    assert len(w.acc.submissions) == 1


def test_a_send_after_the_last_check_of_a_delete_sends_nothing(w: World) -> None:
    res = w.save()
    outs = _send_at_retire(w, res["draft_id"], "after")
    assert run(w.svc.delete_draft(w.a, res["draft_id"])) == {"deleted": [res["draft_id"]]}
    assert len(outs) == 1 and isinstance(outs[0], MailNotFound)
    assert w.acc.submissions == [] and w.acc.emails == {}


def test_a_retired_draft_that_still_exists_can_be_removed_but_not_sent(w: World) -> None:
    # The destroy call failed after the retire step. The draft is still in Drafts.
    res = w.save()
    key = compose.ledger_key(w.acc.emails[res["draft_id"]])
    assert run(w.ledger.retire(1, "owner", key, res["draft_id"])) is True
    with pytest.raises(MailNotFound):
        run(w.svc.send(w.a, res["draft_id"]))
    assert w.acc.submissions == []
    assert run(w.svc.delete_draft(w.a, res["draft_id"])) == {"deleted": [res["draft_id"]]}


def test_retire_is_refused_for_a_claim_and_a_claim_is_refused_after_retire(w: World) -> None:
    kw = {"daily_limit": 50, "stale_s": 120.0}
    claim = run(w.ledger.claim(1, "owner", "k1@scoutguide.net", "e1", 1, 10, **kw))
    assert claim.outcome == "new"
    assert run(w.ledger.retire(1, "owner", "k1@scoutguide.net", "e1")) is False
    run(w.ledger.finish(claim.id, "s1"))
    assert run(w.ledger.retire(1, "owner", "k1@scoutguide.net", "e1")) is False
    run(w.ledger.fail(run(w.ledger.claim(1, "owner", "k2@scoutguide.net", "e2", 1, 10, **kw)).id, "tooLarge"))
    assert run(w.ledger.retire(1, "owner", "k2@scoutguide.net", "e2")) is True
    assert run(w.ledger.retire(1, "owner", "k2@scoutguide.net", "e2")) is True
    assert run(w.ledger.claim(1, "owner", "k2@scoutguide.net", "e2", 1, 10, **kw)).outcome == "retired"
    # A retired row does not count for the daily limit.
    assert run(w.ledger.retire(1, "owner", "k3@scoutguide.net", "e3")) is True
    assert run(w.ledger.claim(1, "owner", "k4@scoutguide.net", "e4", 1, 10, daily_limit=2, stale_s=120.0)).id
    # A draft with no key cannot be sent, so it needs no row.
    assert run(w.ledger.retire(1, "owner", None, "e5")) is True


def test_a_sent_draft_cannot_be_replaced_or_deleted_as_a_draft(w: World) -> None:
    res = w.save()
    run(w.svc.send(w.a, res["draft_id"]))
    with pytest.raises((SendConflict, MailNotFound)):
        w.save(replace_id=res["draft_id"])
    with pytest.raises((SendConflict, MailNotFound)):
        run(w.svc.delete_draft(w.a, res["draft_id"]))
    assert res["draft_id"] in w.acc.emails


def test_a_draft_in_the_send_step_cannot_change(w: World) -> None:
    res = w.save()
    w.fake.drop_submit = "before"
    with pytest.raises(MailJmapError):
        run(w.svc.send(w.a, res["draft_id"]))
    assert w.ledger.by_draft(res["draft_id"])["status"] == "sending"
    with pytest.raises(SendConflict):
        w.save(replace_id=res["draft_id"], body="Other text.")
    with pytest.raises(SendConflict):
        run(w.svc.delete_draft(w.a, res["draft_id"]))
    assert w.acc.emails[res["draft_id"]]["_body"] == "First line.\nSecond line."


def test_a_lost_answer_after_the_submission_gives_no_second_message(w: World) -> None:
    res = w.save()
    w.fake.drop_submit = "after"
    with pytest.raises(MailJmapError):
        run(w.svc.send(w.a, res["draft_id"]))
    assert len(w.acc.submissions) == 1
    assert w.ledger.by_draft(res["draft_id"])["status"] == "sending"
    out = run(w.svc.send(w.a, res["draft_id"]))
    assert out["status"] == "sent" and out["duplicate"] is True
    assert len(w.acc.submissions) == 1
    assert w.ledger.by_draft(res["draft_id"])["status"] == "sent"


def test_a_lost_answer_with_a_failed_folder_move_gives_no_second_message(w: World) -> None:
    # The submission exists, but the message is still in Drafts. The submission list is the proof.
    res = w.save()
    w.fake.drop_submit = "after"
    w.fake.fail_on_success_update = True
    with pytest.raises(MailJmapError):
        run(w.svc.send(w.a, res["draft_id"]))
    assert w.box("drafts") in w.acc.emails[res["draft_id"]]["mailboxIds"]
    w.ledger.clock += 10 * compose.STALE_CLAIM_S
    out = run(w.svc.send(w.a, res["draft_id"]))
    assert out["status"] == "sent" and out["duplicate"] is True
    assert len(w.acc.submissions) == 1
    # The repeat also repairs the folder.
    assert w.acc.emails[res["draft_id"]]["mailboxIds"] == {w.box("sent"): True}


def test_a_failed_folder_move_alone_still_reports_sent_once(w: World) -> None:
    res = w.save()
    w.fake.fail_on_success_update = True
    out = run(w.svc.send(w.a, res["draft_id"]))
    assert out["status"] == "sent" and out["duplicate"] is False
    w.fake.fail_on_success_update = False
    w.fake.hide_submissions = True
    again = run(w.svc.send(w.a, res["draft_id"]))
    assert again["duplicate"] is True and len(w.acc.submissions) == 1
    assert w.acc.emails[res["draft_id"]]["mailboxIds"] == {w.box("sent"): True}


def test_a_failed_folder_move_is_repaired_in_the_same_send(w: World) -> None:
    # The implicit Email/set of onSuccessUpdateEmail fails. The send call moves the message itself.
    res = w.save()
    w.fake.fail_on_success_update = True
    out = run(w.svc.send(w.a, res["draft_id"]))
    assert out == {"status": "sent", "duplicate": False, "email_id": res["draft_id"]}
    mail = w.acc.emails[res["draft_id"]]
    assert mail["mailboxIds"] == {w.box("sent"): True}
    assert "$draft" not in mail["keywords"]
    assert len(w.acc.submissions) == 1


def test_a_sent_message_that_is_still_a_draft_goes_to_sent_at_a_delete_or_a_save(w: World) -> None:
    # The repair in the send call can fail also. Then a delete or a save of the "draft" repairs the folder.
    for action in ("delete", "save"):
        res = w.save()
        run(w.svc.send(w.a, res["draft_id"]))
        mail = w.acc.emails[res["draft_id"]]
        mail["mailboxIds"] = {w.box("drafts"): True}
        mail["keywords"]["$draft"] = True
        with pytest.raises(SendConflict):
            if action == "delete":
                run(w.svc.delete_draft(w.a, res["draft_id"]))
            else:
                w.save(replace_id=res["draft_id"], body="Other text.")
        assert mail["mailboxIds"] == {w.box("sent"): True}
        assert "$draft" not in mail["keywords"]
    assert len(w.acc.submissions) == 2


def test_a_lost_request_waits_and_then_sends_one_time(w: World) -> None:
    res = w.save()
    w.fake.drop_submit = "before"
    with pytest.raises(MailJmapError):
        run(w.svc.send(w.a, res["draft_id"]))
    assert w.acc.submissions == []
    # An immediate repeat does not send. The result of the first request is not known yet.
    out = run(w.svc.send(w.a, res["draft_id"]))
    assert out == {"status": "sending", "duplicate": True, "email_id": res["draft_id"]}
    assert w.acc.submissions == []
    # After the wait time, the mail server shows no submission. The repeat sends the message.
    w.ledger.clock += compose.STALE_CLAIM_S + 1
    out = run(w.svc.send(w.a, res["draft_id"]))
    assert out["status"] == "sent" and len(w.acc.submissions) == 1
    assert w.ledger.by_draft(res["draft_id"])["attempts"] == 2


@pytest.mark.parametrize(
    "error", ["forbiddenFrom", "tooManyRecipients", "invalidRecipients", "weird\r\nType"]
)
def test_a_refused_submission_is_reported_and_can_be_sent_again(w: World, error: str) -> None:
    res = w.save()
    w.fake.submission_error = error
    with pytest.raises(SendRejected) as info:
        run(w.svc.send(w.a, res["draft_id"]))
    assert "\n" not in str(info.value)
    assert w.acc.submissions == []
    row = w.ledger.by_draft(res["draft_id"])
    assert row["status"] == "failed" and "\n" not in row["error_type"]
    # The draft is still a draft. The user can change it and send again.
    assert w.box("drafts") in w.acc.emails[res["draft_id"]]["mailboxIds"]
    w.fake.submission_error = None
    out = run(w.svc.send(w.a, res["draft_id"]))
    assert out["status"] == "sent" and out["duplicate"] is False and len(w.acc.submissions) == 1


def test_only_a_real_draft_of_the_own_address_can_be_sent(w: World) -> None:
    drafts = w.box("drafts")
    # 1. An inbound message that the user moved to Drafts. It has no $draft keyword.
    moved = w.fake.add_email("accA", "Pay now", "Hostile text.", mailbox_id=drafts)
    with pytest.raises(MailNotFound):
        run(w.svc.send(w.a, moved["id"]))
    # 2. A draft with another From address (made by another tool).
    res = w.save()
    w.acc.emails[res["draft_id"]]["from"] = [{"name": None, "email": "ceo@example.org"}]
    with pytest.raises(ComposeInvalid, match="sender"):
        run(w.svc.send(w.a, res["draft_id"]))
    # 3. A draft with a Sender header.
    res2 = w.save()
    w.acc.emails[res2["draft_id"]]["sender"] = [{"name": None, "email": "ceo@example.org"}]
    with pytest.raises(ComposeInvalid, match="sender"):
        run(w.svc.send(w.a, res2["draft_id"]))
    # 4. A message in the Inbox.
    inbox = w.fake.add_email("accA", "Hi", "Text.")
    with pytest.raises(MailNotFound):
        run(w.svc.send(w.a, inbox["id"]))
    with pytest.raises(ComposeInvalid):
        run(w.svc.send(w.a, "not an id"))
    assert w.acc.submissions == [] and w.ledger.rows == {}


def test_a_draft_with_a_bad_stored_recipient_is_refused_at_the_send(w: World) -> None:
    res = w.save()
    w.acc.emails[res["draft_id"]]["cc"] = [{"name": None, "email": "not-an-address"}]
    with pytest.raises(ComposeInvalid, match="address"):
        run(w.svc.send(w.a, res["draft_id"]))
    w.acc.emails[res["draft_id"]]["cc"] = [{"name": None, "email": f"p{i}@example.org"} for i in range(50)]
    with pytest.raises(ComposeInvalid, match="50"):
        run(w.svc.send(w.a, res["draft_id"]))
    assert w.acc.submissions == [] and w.ledger.rows == {}


def test_the_daily_send_limit_stops_the_send(w: World) -> None:
    svc = ComposeService(w.svc.client, w.ledger, daily_limit=3)
    for i in range(3):
        d = w.save(subject=f"Mail {i}")
        run(svc.send(w.a, d["draft_id"]))
    d = w.save(subject="One more")
    with pytest.raises(SendRateLimited, match="3"):
        run(svc.send(w.a, d["draft_id"]))
    assert len(w.acc.submissions) == 3
    # The limit is for each user. User B can still send.
    db = w.save(w.b)
    assert run(svc.send(w.b, db["draft_id"]))["status"] == "sent"
    # After 24 hours, user A can send again.
    w.ledger.clock += 86401
    assert run(svc.send(w.a, d["draft_id"]))["status"] == "sent"


# ---------------------------------------------------------------- attachments


def test_upload_and_attach(w: World) -> None:
    up = run(w.svc.upload(w.a, b"%PDF-1.7 test", "application/pdf"))
    assert up == {"blob_id": up["blob_id"], "size": 13, "type": "application/pdf"}
    assert w.fake.uploads[-1]["accountId"] == "accA"
    res = w.save(attachments=(AttachmentRef(up["blob_id"], "Offer letter.pdf", "application/pdf"),))
    assert res["attachments_bytes"] == 13
    got = run(w.svc.get_draft(w.a, res["draft_id"]))
    # The stored part has its own blob ID. The save returns the same list.
    assert got["attachments"] == res["attachments"]
    assert got["attachments"] == [
        {
            "blob_id": got["attachments"][0]["blob_id"],
            "name": "Offer letter.pdf",
            "type": "application/pdf",
            "size": 13,
        }
    ]
    assert got["attachments"][0]["blob_id"] != up["blob_id"]
    # A second save keeps the attachment by the blob ID of the stored part.
    stored = got["attachments"][0]["blob_id"]
    again = w.save(
        replace_id=res["draft_id"], attachments=(AttachmentRef(stored, "o.pdf", "application/pdf"),)
    )
    part = w.acc.emails[again["draft_id"]]["attachments"][0]["blobId"]
    assert w.acc.blobs[part][0] == b"%PDF-1.7 test"


def test_an_upload_above_the_limit_is_refused_before_any_request(w: World) -> None:
    with pytest.raises(ComposeTooLarge, match="17 MiB"):
        run(w.svc.upload(w.a, b"x" * (compose.MAX_ATTACHMENTS_BYTES + 1), "application/zip"))
    with pytest.raises(ComposeInvalid):
        run(w.svc.upload(w.a, b"", "text/plain"))
    assert w.fake.uploads == [] and w.fake.requests == []
    # A bad content type becomes application/octet-stream. It never reaches a header as given.
    up = run(w.svc.upload(w.a, b"abc", "text/html\r\nX-Evil: 1"))
    assert up["type"] == "application/octet-stream"


def test_an_attachment_total_above_the_limit_gets_a_clear_error_before_the_send(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(compose, "MAX_ATTACHMENTS_BYTES", 1000)
    blobs = [w.fake.add_blob("accA", b"x" * 600) for _ in range(2)]
    one = w.save(attachments=(AttachmentRef(blobs[0], "a.bin", "application/octet-stream"),))
    with pytest.raises(ComposeTooLarge, match="attachments") as info:
        w.save(
            replace_id=one["draft_id"],
            attachments=tuple(
                AttachmentRef(b, f"{i}.bin", "application/octet-stream") for i, b in enumerate(blobs)
            ),
        )
    assert "1200" in str(info.value) and "1000" in str(info.value)
    # The earlier draft is still there. The large draft is gone. Nothing was sent.
    assert set(w.acc.emails) == {one["draft_id"]}
    assert w.acc.submissions == []


def test_a_large_draft_from_another_source_is_refused_at_the_send(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    blobs = [w.fake.add_blob("accA", b"x" * 600) for _ in range(2)]
    res = w.save(
        attachments=tuple(
            AttachmentRef(b, f"{i}.bin", "application/octet-stream") for i, b in enumerate(blobs)
        )
    )
    monkeypatch.setattr(compose, "MAX_ATTACHMENTS_BYTES", 1000)
    with pytest.raises(ComposeTooLarge, match="attachments"):
        run(w.svc.send(w.a, res["draft_id"]))
    monkeypatch.setattr(compose, "MAX_ATTACHMENTS_BYTES", 10**9)
    monkeypatch.setattr(compose, "MAX_MESSAGE_BYTES", 1000)
    with pytest.raises(ComposeTooLarge, match="message"):
        run(w.svc.send(w.a, res["draft_id"]))
    assert w.acc.submissions == [] and w.ledger.rows == {}


# ---------------------------------------------------------------- Trash


def test_delete_forever_works_only_in_trash(w: World) -> None:
    inbox = w.fake.add_email("accA", "Keep", "Text.")
    trashed = w.fake.add_email("accA", "Old", "Text.", role="trash")
    with pytest.raises(MailNotFound):
        run(w.svc.destroy_trashed(w.a, inbox["id"]))
    theirs = w.fake.add_email("accB", "B", "Text.", role="trash")
    with pytest.raises(MailNotFound):
        run(w.svc.destroy_trashed(w.a, theirs["id"]))
    assert run(w.svc.destroy_trashed(w.a, trashed["id"])) == {"deleted": [trashed["id"]]}
    assert set(w.acc.emails) == {inbox["id"]} and theirs["id"] in w.fake.accounts["accB"].emails


# ---------------------------------------------------------------- secrets and transport


def test_no_error_and_no_log_line_holds_a_key(w: World, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    res = w.save()
    w.fake.submission_error = "forbiddenToSend"
    texts = []
    for call in (w.svc.send(w.a, res["draft_id"]), w.svc.send(w.a, "e999"), w.svc.get_draft(w.a, "e999")):
        try:
            run(call)
        except Exception as exc:  # noqa: BLE001 - the test reads each error text
            texts.append(repr(exc) + str(exc))
    w.fake.fail_status = 500
    try:
        run(w.svc.upload(w.a, b"abc", "text/plain"))
    except Exception as exc:  # noqa: BLE001
        texts.append(repr(exc) + str(exc))
    assert len(texts) == 4
    everything = " ".join(texts) + caplog.text
    assert KEY_A not in everything and "Bearer" not in everything


def test_the_upload_goes_only_to_the_fixed_upload_path(w: World) -> None:
    with pytest.raises(MailRequestRefused):
        run(w.transport.upload(KEY_A, "../session", "text/plain", b"abc"))
    with pytest.raises(MailRequestRefused):
        run(w.transport.upload(KEY_A, "accA", "text/plain", b"x" * (18 * 1024 * 1024 + 1)))
    assert w.fake.uploads == []
    # The key of user A cannot upload into the account of user B.
    with pytest.raises(MailRequestRefused):
        run(w.transport.upload(KEY_A, "accB", "text/plain", b"abc"))
    assert w.fake.accounts["accB"].blobs == {}
