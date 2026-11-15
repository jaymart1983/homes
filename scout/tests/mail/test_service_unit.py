"""Unit tests of scout.mail.service against the fake JMAP server (work package M5a).

Covered checks of subsystem-mail.md M5a, at the service level:
- Each user gets the own Inbox with correct counts. User A cannot read a message ID of user B.
- Both users can read the alerts Inbox. Each change on it is refused. Quarantine is not visible.
- Search finds a unique word. The snippet holds no HTML.
"""

from __future__ import annotations

import asyncio
import json
import time

import pytest

from scout.egress.mail_jmap import JmapTransport, MailAuthFailed
from scout.mail.accounts import MailAccess
from scout.mail.jmap import JmapAccount, JmapClient, JmapMethodError
from scout.mail.service import MailBadRequest, MailNotFound, MailReadOnly, MailService, snippet_segments
from tests.mail.fake_jmap import API_URL, FakeJmap

KEY_A = "API_m5a-user-a-0123456789"
KEY_B = "API_m5a-user-b-0123456789"
KEY_ALERTS = "API_m5a-alerts-0123456789"


@pytest.fixture
def world() -> dict:
    fake = FakeJmap()
    fake.add_account("accA", "owner@scoutguide.net", KEY_A)
    fake.add_account("accB", "wife@scoutguide.net", KEY_B)
    fake.add_account("accAl", "alerts@scoutguide.net", KEY_ALERTS)
    quarantine = fake.add_mailbox("accAl", "Quarantine")
    # User A: 3 Inbox threads, 2 unread. One thread has two messages. One message in Junk.
    t = fake.add_email(
        "accA", "Open house", "The open house is Saturday.", received_at="2026-11-10T10:00:00Z"
    )
    fake.add_email(
        "accA",
        "Re: Open house",
        "See you there.",
        thread_id=t["threadId"],
        seen=True,
        received_at="2026-11-11T10:00:00Z",
    )
    fake.add_email(
        "accA", "Inspection", "The inspection report is ready.", seen=True, received_at="2026-11-12T10:00:00Z"
    )
    fake.add_email("accA", "Loan", "Rate lock zebracorn for 30 days.", received_at="2026-11-13T10:00:00Z")
    fake.add_email("accA", "Win money", "Spam text.", role="junk")
    # User B: 5 messages, so B has message IDs that A does not have.
    b_ids = [fake.add_email("accB", f"B mail {i}", f"Private text {i}.")["id"] for i in range(5)]
    alert = fake.add_email("accAl", "New listing", "3 bed in Millcreek <b>bold</b>.")
    hidden = fake.add_email("accAl", "Fake alert", "Forged alert.", mailbox_id=quarantine)
    client = JmapClient(JmapTransport(API_URL, transport=fake.transport()))
    access_a = MailAccess(
        1,
        JmapAccount("accA", KEY_A, "owner"),
        "owner@scoutguide.net",
        JmapAccount("accAl", KEY_ALERTS, "alerts"),
        "alerts@scoutguide.net",
    )
    access_b = MailAccess(
        2,
        JmapAccount("accB", KEY_B, "wife"),
        "wife@scoutguide.net",
        JmapAccount("accAl", KEY_ALERTS, "alerts"),
        "alerts@scoutguide.net",
    )
    return {
        "fake": fake,
        "svc": MailService(client),
        "a": access_a,
        "b": access_b,
        "b_ids": b_ids,
        "alert": alert,
        "hidden": hidden,
        "quarantine": quarantine,
    }


def run(coro):  # type: ignore[no-untyped-def]
    return asyncio.run(coro)


def _inbox(result: dict, scope: str = "own") -> dict:
    return next(m for m in result[scope]["mailboxes"] if m["role"] == "inbox")


def test_own_inbox_counts(world: dict) -> None:
    res = run(world["svc"].mailboxes(world["a"]))
    inbox = _inbox(res)
    assert (
        inbox["total_emails"],
        inbox["unread_emails"],
        inbox["total_threads"],
        inbox["unread_threads"],
    ) == (4, 2, 3, 2)
    junk = next(m for m in res["own"]["mailboxes"] if m["role"] == "junk")
    assert junk["total_emails"] == 1
    assert res["own"]["address"] == "owner@scoutguide.net"
    assert [m["role"] for m in res["own"]["mailboxes"]][0] == "inbox"
    res_b = run(world["svc"].mailboxes(world["b"]))
    assert _inbox(res_b)["total_emails"] == 5


def test_alerts_show_only_the_inbox_read_only(world: dict) -> None:
    for who in ("a", "b"):
        res = run(world["svc"].mailboxes(world[who]))
        assert res["alerts"]["read_only"] is True
        assert [m["role"] for m in res["alerts"]["mailboxes"]] == ["inbox"]
        assert res["alerts"]["mailboxes"][0]["total_emails"] == 1


def test_thread_list_collapses_threads_and_counts_unread(world: dict) -> None:
    res = run(world["svc"].threads(world["a"], "own"))
    assert res["total"] == 3
    subjects = [t["subject"] for t in res["threads"]]
    assert subjects == ["Loan", "Inspection", "Re: Open house"]
    open_house = res["threads"][2]
    assert open_house["message_count"] == 2
    assert open_house["unread"] is True  # the first message is unread
    assert res["threads"][1]["unread"] is False
    page = run(world["svc"].threads(world["a"], "own", position=1, limit=1))
    assert [t["subject"] for t in page["threads"]] == ["Inspection"]


def test_user_a_cannot_read_a_message_or_thread_of_user_b(world: dict) -> None:
    fake = world["fake"]
    b_email = fake.accounts["accB"].emails[world["b_ids"][-1]]
    assert b_email["id"] not in fake.accounts["accA"].emails
    with pytest.raises(MailNotFound):
        run(world["svc"].thread(world["a"], "own", b_email["threadId"]))
    with pytest.raises(MailNotFound):
        run(world["svc"].set_flags(world["a"], "own", b_email["id"], True, None))
    with pytest.raises(MailNotFound):
        run(world["svc"].move_messages(world["a"], "own", b_email["id"], "trash"))
    b_inbox = fake.mailbox_id("accB", "inbox")
    with pytest.raises(MailNotFound):
        run(world["svc"].threads(world["a"], "own", mailbox_id=b_inbox))
    assert b_email["keywords"] == {}
    # Each request of user A used the key of A only.
    assert all(h in (f"Bearer {KEY_A}", f"Bearer {KEY_ALERTS}") for h in fake.auth_headers)


def test_both_users_read_the_alerts_inbox(world: dict) -> None:
    for who in ("a", "b"):
        res = run(world["svc"].threads(world[who], "alerts"))
        assert [t["subject"] for t in res["threads"]] == ["New listing"]
        thread = run(world["svc"].thread(world[who], "alerts", world["alert"]["threadId"]))
        assert thread["read_only"] is True
        assert thread["messages"][0]["body_text"].startswith("3 bed in Millcreek")


def test_alerts_quarantine_is_not_visible(world: dict) -> None:
    with pytest.raises(MailNotFound):
        run(world["svc"].thread(world["a"], "alerts", world["hidden"]["threadId"]))
    with pytest.raises(MailNotFound):
        run(world["svc"].threads(world["a"], "alerts", mailbox_id=world["quarantine"]))
    res = run(world["svc"].threads(world["a"], "alerts", query="forged"))
    assert res["threads"] == []


def test_each_change_on_alerts_is_refused(world: dict) -> None:
    svc, a, alert = world["svc"], world["a"], world["alert"]
    before = len(world["fake"].requests)
    for call in (
        svc.set_flags(a, "alerts", alert["id"], True, None),
        svc.set_thread_seen(a, "alerts", alert["threadId"], True),
        svc.move_messages(a, "alerts", alert["id"], "trash"),
        svc.move_thread(a, "alerts", alert["threadId"], "archive", None),
    ):
        with pytest.raises(MailReadOnly):
            run(call)
    assert len(world["fake"].requests) == before
    assert alert["keywords"] == {}


def test_search_finds_a_unique_word_fast(world: dict) -> None:
    start = time.monotonic()
    res = run(world["svc"].threads(world["a"], "own", query="zebracorn"))
    assert time.monotonic() - start < 2.0
    assert [t["subject"] for t in res["threads"]] == ["Loan"]
    segments = res["threads"][0]["snippet"]
    assert {"text": "zebracorn", "mark": True} in segments
    assert "<" not in json.dumps(segments)
    # Search in user B finds nothing of user A.
    assert run(world["svc"].threads(world["b"], "own", query="zebracorn"))["threads"] == []


def test_snippet_segments_remove_html() -> None:
    segs = snippet_segments("a &lt;script&gt; <mark>hit</mark> <img src=x onerror=1> end")
    assert segs == [
        {"text": "a <script> ", "mark": False},
        {"text": "hit", "mark": True},
        {"text": "  end", "mark": False},
    ]
    assert snippet_segments(None) == []


def test_thread_view_gives_text_body_and_no_seen_change(world: dict) -> None:
    fake = world["fake"]
    e = fake.add_email("accA", "Newsletter", "Plain part.", html_body="<p>HTML part</p>")
    res = run(world["svc"].thread(world["a"], "own", e["threadId"]))
    msg = res["messages"][0]
    assert msg["body_text"] == "Plain part."
    assert msg["has_html"] is True
    assert msg["unread"] is True
    assert e["keywords"] == {}  # a read does not set $seen


def test_flags_and_thread_seen(world: dict) -> None:
    fake, svc, a = world["fake"], world["svc"], world["a"]
    loan = next(e for e in fake.accounts["accA"].emails.values() if e["subject"] == "Loan")
    run(svc.set_flags(a, "own", loan["id"], True, True))
    assert loan["keywords"] == {"$seen": True, "$flagged": True}
    run(svc.set_flags(a, "own", loan["id"], None, False))
    assert loan["keywords"] == {"$seen": True}
    with pytest.raises(MailBadRequest):
        run(svc.set_flags(a, "own", loan["id"], None, None))
    oh = next(e for e in fake.accounts["accA"].emails.values() if e["subject"] == "Open house")
    run(svc.set_thread_seen(a, "own", oh["threadId"], True))
    assert all(
        e["keywords"].get("$seen")
        for e in fake.accounts["accA"].emails.values()
        if e["threadId"] == oh["threadId"]
    )


def test_move_to_junk_and_back_sets_the_keywords(world: dict) -> None:
    fake, svc, a = world["fake"], world["svc"], world["a"]
    loan = next(e for e in fake.accounts["accA"].emails.values() if e["subject"] == "Loan")
    res = run(svc.move_messages(a, "own", loan["id"], "junk"))
    assert res["role"] == "junk"
    assert loan["mailboxIds"] == {fake.mailbox_id("accA", "junk"): True}
    assert loan["keywords"].get("$junk") is True
    run(svc.move_messages(a, "own", loan["id"], "inbox"))
    assert loan["mailboxIds"] == {fake.mailbox_id("accA", "inbox"): True}
    assert loan["keywords"].get("$notjunk") is True and "$junk" not in loan["keywords"]


def test_archive_folder_is_made_when_missing(world: dict) -> None:
    fake, svc, a = world["fake"], world["svc"], world["a"]
    insp = next(e for e in fake.accounts["accA"].emails.values() if e["subject"] == "Inspection")
    res = run(svc.move_thread(a, "own", insp["threadId"], "archive", None))
    archive_id = fake.mailbox_id("accA", "archive")
    assert res["mailbox_id"] == archive_id
    assert insp["mailboxIds"] == {archive_id: True}
    # A second archive uses the same folder.
    loan = next(e for e in fake.accounts["accA"].emails.values() if e["subject"] == "Loan")
    run(svc.move_messages(a, "own", loan["id"], "archive"))
    assert sum(1 for m in fake.accounts["accA"].mailboxes.values() if m["role"] == "archive") == 1


def test_thread_move_keeps_sent_copies(world: dict) -> None:
    fake, svc, a = world["fake"], world["svc"], world["a"]
    first = fake.add_email("accA", "Offer", "Our offer.", received_at="2026-11-14T08:00:00Z")
    sent = fake.add_email(
        "accA",
        "Re: Offer",
        "Reply.",
        role="sent",
        thread_id=first["threadId"],
        received_at="2026-11-14T09:00:00Z",
    )
    sent_box = dict(sent["mailboxIds"])
    res = run(svc.move_thread(a, "own", first["threadId"], "trash", None))
    assert res["moved"] == [first["id"]]
    assert sent["mailboxIds"] == sent_box


def _mixed_thread(fake: FakeJmap) -> dict:
    """Make one thread of user A with a member in Inbox, in Trash, in Junk and in Sent."""
    trash_box = fake.mailbox_id("accA", "trash")
    first = fake.add_email("accA", "Tour", "Tour at noon.", received_at="2026-11-14T08:00:00Z")
    tid = first["threadId"]
    trashed = fake.add_email(
        "accA",
        "Re: Tour",
        "Old reply.",
        mailbox_id=trash_box,
        thread_id=tid,
        received_at="2026-11-14T09:00:00Z",
    )
    junk = fake.add_email(
        "accA", "Re: Tour", "Spam reply.", role="junk", thread_id=tid, received_at="2026-11-14T10:00:00Z"
    )
    sent = fake.add_email(
        "accA", "Re: Tour", "My reply.", role="sent", thread_id=tid, received_at="2026-11-14T11:00:00Z"
    )
    return {"tid": tid, "inbox": first, "trash": trashed, "junk": junk, "sent": sent}


@pytest.mark.parametrize("target", ["archive", "inbox", "folder"])
def test_thread_move_with_no_folder_keeps_trash_and_junk_members(world: dict, target: str) -> None:
    """A move from a search result has no folder. A member in Trash or Junk must not come back."""
    fake, svc, a = world["fake"], world["svc"], world["a"]
    m = _mixed_thread(fake)
    if target == "inbox":
        # Put the visible member in Archive first, so that the move to Inbox changes it.
        run(svc.move_messages(a, "own", m["inbox"]["id"], "archive"))
    before = {k: dict(m[k]["mailboxIds"]) for k in ("trash", "junk", "sent")}
    junk_keywords = dict(m["junk"]["keywords"])
    to = fake.add_mailbox("accA", "Houses") if target == "folder" else target
    res = run(svc.move_thread(a, "own", m["tid"], to, None))
    assert res["moved"] == [m["inbox"]["id"]]
    assert m["inbox"]["mailboxIds"] == {res["mailbox_id"]: True}
    for k in ("trash", "junk", "sent"):
        assert m[k]["mailboxIds"] == before[k]
    # The junk member gets no $notjunk. That keyword trains the spam classifier.
    assert m["junk"]["keywords"] == junk_keywords
    assert "$notjunk" not in m["junk"]["keywords"]


def test_thread_move_to_trash_with_no_folder_takes_the_junk_member(world: dict) -> None:
    fake, svc, a = world["fake"], world["svc"], world["a"]
    m = _mixed_thread(fake)
    trash_box = fake.mailbox_id("accA", "trash")
    sent_box = dict(m["sent"]["mailboxIds"])
    res = run(svc.move_thread(a, "own", m["tid"], "trash", None))
    # The member that is already in Trash is not in the result.
    assert res["moved"] == sorted([m["inbox"]["id"], m["junk"]["id"]])
    for k in ("inbox", "junk", "trash"):
        assert m[k]["mailboxIds"] == {trash_box: True}
    assert m["sent"]["mailboxIds"] == sent_box
    assert "$notjunk" not in m["junk"]["keywords"]


def test_thread_move_to_junk_with_no_folder_keeps_the_trash_member(world: dict) -> None:
    fake, svc, a = world["fake"], world["svc"], world["a"]
    m = _mixed_thread(fake)
    trash_box = fake.mailbox_id("accA", "trash")
    res = run(svc.move_thread(a, "own", m["tid"], "junk", None))
    assert res["moved"] == [m["inbox"]["id"]]
    assert m["trash"]["mailboxIds"] == {trash_box: True}
    assert m["inbox"]["keywords"].get("$junk") is True


def test_thread_move_with_a_folder_still_moves_the_members_of_that_folder(world: dict) -> None:
    """With from_mailbox, the user sees the folder. A move out of Junk or Trash must work."""
    fake, svc, a = world["fake"], world["svc"], world["a"]
    m = _mixed_thread(fake)
    junk_box = fake.mailbox_id("accA", "junk")
    res = run(svc.move_thread(a, "own", m["tid"], "inbox", junk_box))
    assert res["moved"] == [m["junk"]["id"]]
    assert m["junk"]["keywords"].get("$notjunk") is True


def test_a_refused_alerts_key_does_not_stop_the_own_folder_list(world: dict) -> None:
    fake, svc, a = world["fake"], world["svc"], world["a"]
    fake.keys.pop(KEY_ALERTS)
    errors: dict[str, Exception] = {}
    res = run(svc.mailboxes(a, errors))
    assert res["alerts"] is None
    assert [m["role"] for m in res["own"]["mailboxes"]][0] == "inbox"
    assert isinstance(errors["alerts"], MailAuthFailed)
    assert getattr(errors["alerts"], "account_slot", "") == a.alerts.slot


def test_an_alerts_method_error_does_not_stop_the_own_folder_list(world: dict) -> None:
    fake, svc, a = world["fake"], world["svc"], world["a"]
    # The alerts key now belongs to a different account. The server gives accountNotFound.
    fake.keys[KEY_ALERTS] = "accB"
    errors: dict[str, Exception] = {}
    res = run(svc.mailboxes(a, errors))
    assert res["alerts"] is None and res["own"]["mailboxes"]
    assert isinstance(errors["alerts"], JmapMethodError)


def test_a_refused_own_key_still_fails_the_folder_list(world: dict) -> None:
    fake, svc, a = world["fake"], world["svc"], world["a"]
    fake.keys.pop(KEY_A)
    errors: dict[str, Exception] = {}
    with pytest.raises(MailAuthFailed):
        run(svc.mailboxes(a, errors))


def test_the_folder_list_gives_no_error_when_both_accounts_answer(world: dict) -> None:
    svc, a = world["svc"], world["a"]
    errors: dict[str, Exception] = {}
    res = run(svc.mailboxes(a, errors))
    assert res["alerts"] is not None and errors == {}


def test_bad_values_are_refused(world: dict) -> None:
    svc, a = world["svc"], world["a"]
    with pytest.raises(MailBadRequest):
        run(svc.thread(a, "own", "../etc"))
    with pytest.raises(MailBadRequest):
        run(svc.threads(a, "own", limit=1000))
    with pytest.raises(MailBadRequest):
        run(svc.threads(a, "own", query="x" * 201))
    with pytest.raises(MailBadRequest):
        run(svc.threads(a, "everyone"))
    with pytest.raises(MailNotFound):
        run(svc.move_messages(a, "own", "e999999", "nowhere1"))


def test_thread_list_works_when_the_member_lookup_is_too_large(world: dict) -> None:
    """Stalwart refuses an Email/get with more IDs than maxObjectsInGet (500 by default).

    The service must then read the thread members in smaller calls. The result must be the same.
    """
    fake, svc, a = world["fake"], world["svc"], world["a"]
    first = run(svc.threads(a, "own"))
    t = fake.add_email("accA", "Long thread", "Message 0.", received_at="2026-11-14T09:00:00Z")
    for i in range(1, 7):
        fake.add_email(
            "accA",
            "Re: Long thread",
            f"Message {i}.",
            thread_id=t["threadId"],
            seen=True,
            received_at=f"2026-11-14T09:0{i}:00Z",
        )
    fake.max_get = 5
    svc.get_chunk = 5
    res = run(svc.threads(a, "own"))
    by_subject = {x["subject"]: x for x in res["threads"]}
    assert by_subject["Re: Long thread"]["message_count"] == 7
    assert by_subject["Re: Long thread"]["unread"] is True
    assert by_subject["Re: Open house"]["message_count"] == 2
    assert len(res["threads"]) == len(first["threads"]) + 1
    found = run(svc.threads(a, "own", query="zebracorn"))
    assert [x["subject"] for x in found["threads"]] == ["Loan"]
    assert any(s["mark"] for s in found["threads"][0]["snippet"])
