"""Unit tests of the push rules of the shared chat (work package CH-10). No test needs a database.

Checks (subsystem-shared-chat.md section 6 and section 11 row CH-10):
- Two events in 2 minutes for one thread give one push, with the count.
- An event in an open window gives no second push. A read mark at the pushed message ends the window.
- A note gives at most one push each hour. The next push carries the count of the notes of the window.
- A push payload holds a count, a name and an app path. It holds no message text and no thread title.
- Only a person message and a complete AI reply count as a thread event.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from scout.jobs import push_rules as pr

T0 = datetime(2026, 11, 15, 12, 0, tzinfo=UTC)


def ev(ref: int, seconds: float, author: int | None = 1) -> pr.Event:
    return pr.Event(ref_id=ref, at=T0 + timedelta(seconds=seconds), author_user_id=author)


def window(start_s: float, last_ref: int, count: int = 1, carried: int = 0) -> pr.Window:
    return pr.Window(
        start=T0 + timedelta(seconds=start_s),
        count=count,
        carried=carried,
        last_ref_id=last_ref,
        dedupe_prefix=f"push:th:1:u:2:m:{last_ref}",
    )


# Thread windows ---------------------------------------------------------------------------------------


def test_one_event_gives_one_push() -> None:
    d = pr.decide_thread(None, [ev(10, 0)], last_read_id=0)
    assert d.push_count == 1 and d.first_ref_id == 10
    assert d.window is not None and d.window.start == T0 and d.window.last_ref_id == 10


def test_two_events_in_two_minutes_give_one_push_with_the_count() -> None:
    d = pr.decide_thread(None, [ev(10, 0), ev(11, 119)], last_read_id=0)
    assert d.push_count == 2 and d.first_ref_id == 10
    assert d.window is not None and d.window.count == 2 and d.window.last_ref_id == 11


def test_an_event_in_an_open_window_gives_no_second_push() -> None:
    d = pr.decide_thread(window(0, 10), [ev(11, 60)], last_read_id=0)
    assert d.push_count == 0 and d.added == 1
    assert d.window is not None and d.window.count == 2 and d.window.last_ref_id == 11
    assert d.window.start == T0


def test_an_event_after_the_window_gives_a_new_push() -> None:
    d = pr.decide_thread(window(0, 10), [ev(11, 120)], last_read_id=0)
    assert d.push_count == 1 and d.first_ref_id == 11
    assert d.window is not None and d.window.start == T0 + timedelta(seconds=120)


def test_a_read_mark_at_the_pushed_message_ends_the_window() -> None:
    # The person saw message 10. The old notification is used. Message 11 thus gives a new push.
    d = pr.decide_thread(window(0, 10), [ev(11, 30)], last_read_id=10)
    assert d.push_count == 1 and d.first_ref_id == 11


def test_events_of_one_step_give_one_push_also_when_they_span_more_than_two_minutes() -> None:
    # The worker was off for some minutes. One step still writes one push for the thread.
    d = pr.decide_thread(None, [ev(10, 0), ev(11, 60), ev(12, 200)], last_read_id=0)
    assert d.push_count == 3 and d.first_ref_id == 10
    assert d.window is not None and d.window.start == T0 + timedelta(seconds=200)
    assert d.window.last_ref_id == 12


def test_a_step_with_an_old_window_and_a_new_window_counts_only_the_new_events() -> None:
    d = pr.decide_thread(window(0, 10), [ev(11, 30), ev(12, 150), ev(13, 160)], last_read_id=0)
    assert d.push_count == 2 and d.first_ref_id == 12 and d.added == 1


def test_no_event_gives_no_change() -> None:
    d = pr.decide_thread(window(0, 10), [], last_read_id=0)
    assert d.push_count == 0 and d.added == 0 and d.window is None


# Presence (review fix: an open stream does not prove that the person sees the thread) -----------------


def test_a_person_with_no_open_connection_gets_the_decision_at_once() -> None:
    assert pr.send_now([ev(10, 0)], present=False, now=T0) is True


def test_a_present_person_holds_a_new_event() -> None:
    assert pr.send_now([ev(10, 0)], present=True, now=T0 + timedelta(seconds=119)) is False


def test_a_present_person_gets_the_push_when_the_oldest_event_is_two_minutes_old() -> None:
    events = [ev(10, 0), ev(11, 100)]
    assert pr.send_now(events, present=True, now=T0 + timedelta(seconds=120)) is True


def test_no_event_is_never_sent() -> None:
    assert pr.send_now([], present=False, now=T0) is False


# Note windows -----------------------------------------------------------------------------------------


def test_the_first_note_gives_a_push() -> None:
    d = pr.decide_notes(None, [ev(5, 0)], now=T0)
    assert d.push_count == 1 and d.window is not None and d.window.start == T0 and d.window.carried == 0


def test_a_note_in_the_hour_gives_no_push_and_is_carried() -> None:
    d = pr.decide_notes(window(0, 5), [ev(6, 600), ev(7, 700)], now=T0 + timedelta(minutes=59))
    assert d.push_count == 0
    assert d.window is not None and d.window.carried == 2 and d.window.last_ref_id == 7
    assert d.window.start == T0


def test_the_push_after_the_hour_carries_the_count() -> None:
    now = T0 + timedelta(minutes=61)
    d = pr.decide_notes(window(0, 7, carried=2), [ev(8, 3650)], now=now)
    assert d.push_count == 3
    assert d.window is not None and d.window.start == now and d.window.carried == 0
    assert d.window.last_ref_id == 8


def test_carried_notes_give_a_push_after_the_hour_with_no_new_note() -> None:
    d = pr.decide_notes(window(0, 7, carried=1), [], now=T0 + timedelta(hours=1))
    assert d.push_count == 1 and d.window is not None and d.window.last_ref_id == 7


def test_an_old_window_with_no_carried_note_gives_no_push() -> None:
    d = pr.decide_notes(window(0, 7), [], now=T0 + timedelta(hours=3))
    assert d.push_count == 0 and d.window is None


# Which message counts ----------------------------------------------------------------------------------


def msg(**kw: object) -> dict[str, object]:
    row: dict[str, object] = {
        "event": "chat.message",
        "op": "insert",
        "author_kind": "person",
        "kind": "text",
        "state": "done",
        "thread_kind": "chat",
        "deleted": False,
        "has_done": False,
    }
    row.update(kw)
    return row


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        (msg(), True),
        (msg(op="update"), False),  # An edit gives no push.
        (msg(deleted=True), False),
        (msg(thread_kind="journal"), False),
        (msg(author_kind="ai", state="streaming"), False),
        (msg(author_kind="ai", state="pending"), False),
        (msg(author_kind="ai", state="failed", event="chat.done", op="update"), False),
        (msg(author_kind="ai", state="done", event="chat.done", op="update"), True),
        (msg(author_kind="ai", state="stopped", event="chat.done", op="update"), True),
        # The insert event of a streamed reply. The chat.done event of the same message counts, not this one.
        (msg(author_kind="ai", state="done", has_done=True), False),
        # A proposal card is complete at the insert.
        (msg(author_kind="ai", kind="proposal", state="done"), True),
        # Job cards and job results follow the job rule, not the message rule.
        (msg(author_kind="ai", kind="job_status"), False),
        (msg(author_kind="ai", kind="job_result"), False),
        (msg(author_kind="system", kind="system"), False),
    ],
)
def test_which_message_event_counts(row: dict[str, object], expected: bool) -> None:
    assert pr.counts_as_message(row) is expected


# Payloads ----------------------------------------------------------------------------------------------


def test_thread_payload_of_one_person_message() -> None:
    p = pr.thread_payload(7, 1, "Anna")
    assert p == {
        "title": "Scout chat",
        "body": "Anna sent a message.",
        "url": "/plan/threads/7",
        "tag": "th-7",
    }


def test_thread_payload_of_one_ai_reply() -> None:
    assert pr.thread_payload(7, 1, None)["body"] == "Scout replied."


def test_thread_payload_with_a_count() -> None:
    assert pr.thread_payload(7, 3, "Anna")["body"] == "3 new messages."


def test_note_payload() -> None:
    one = pr.note_payload(1, 42)
    assert one["body"] == "1 new note." and one["url"] == "/n/42" and one["tag"] == "notes"
    many = pr.note_payload(4, 42)
    assert many["body"] == "4 new notes." and many["url"] == "/plan"


@pytest.mark.parametrize(
    ("kind", "state", "thread_id", "listing_id", "body", "url"),
    [
        ("candidate_screen", "done", None, None, "The listing scan is done.", "/feed"),
        ("candidate_screen", "failed", 9, None, "The listing scan failed.", "/plan/threads/9"),
        ("favorite_research", "failed", None, 12, "The house research failed.", "/l/12"),
        ("favorite_research", "done", 9, 12, "The house research is done.", "/plan/threads/9"),
    ],
)
def test_job_payload(
    kind: str, state: str, thread_id: int | None, listing_id: int | None, body: str, url: str
) -> None:
    p = pr.job_payload(31, kind, state, thread_id=thread_id, listing_id=listing_id)
    assert p["body"] == body and p["url"] == url and p["tag"] == "job-31"


def test_a_portal_host_in_a_name_is_removed() -> None:
    p = pr.thread_payload(7, 1, "see www.zillow.com/x")
    assert "zillow" not in p["body"]


def test_user_row_payload_reads_the_link_field() -> None:
    # The AG-12 trigger writes "link". The service worker reads "url".
    p = pr.user_row_payload(
        {"kind": "research_ready", "title": "Research ready", "body": "x", "link": "/l/3?tab=research"}, 55
    )
    assert p["url"] == "/l/3?tab=research" and p["title"] == "Research ready"
    assert p["tag"] == "research_ready-55"
    assert pr.user_row_payload({"url": "https://evil.example/x"}, 1)["url"] == "/"
