"""M8a unit tests: event stream, filter rules, one listener step, the stream loop and the health alerts.

No test needs a database or a network. The mail server is the small fake of this file.

Covered checks of subsystem-mail.md M8a:
- A message that goes to Junk or Quarantine gives no notification. A Held message gives one.
- "Hide sender and subject" gives only "New mail".
- After a stop of the mail server, the listener connects again and the next message notifies.
- A revoked API key gives a health alert.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Mapping, Sequence
from typing import Any

import httpx
import pytest

from scout.egress.mail_events import JmapEventStream, SseParser, StreamEvent, read_event
from scout.egress.mail_jmap import MailAuthFailed, MailEndpointRefused, MailUnavailable
from scout.jobs import push as push_core
from scout.mail import listener as ls
from scout.mail.health import KIND_DOWN, KIND_KEY, ListenerHealth
from scout.mail.jmap import JmapAccount, JmapClient

KEY = "API_m8a-unit-owner-0123456789abcdef"
ACCOUNT = JmapAccount(account_id="accowner", key=KEY, slot="owner")
USER = 7


# ---------------------------------------------------------------- fakes


class FakeMail:
    """A fake JMAP server with Email/changes. The Email state is the count of changes, as text."""

    def __init__(self) -> None:
        self.boxes: dict[str, dict[str, Any]] = {}
        self.emails: dict[str, dict[str, Any]] = {}
        self.log: list[tuple[str, str]] = []  # (created | updated | destroyed, email id)
        self.calls: list[str] = []
        self.fail: Exception | None = None
        self.cannot_calculate = False
        for name, role in (("Inbox", "inbox"), ("Junk", "junk"), ("Sent", "sent"), ("Drafts", "drafts")):
            self.add_box(name, role)
        self.add_box("Quarantine", None)
        self.add_box("Held", None)
        self.add_box("House", None)

    def add_box(self, name: str, role: str | None) -> str:
        box_id = f"m{len(self.boxes) + 1}"
        self.boxes[box_id] = {"id": box_id, "name": name, "role": role, "unreadThreads": 0}
        return box_id

    def box(self, name: str) -> str:
        return next(i for i, b in self.boxes.items() if b["name"] == name)

    def deliver(
        self,
        subject: str = "Hello",
        *,
        box: str = "Inbox",
        sender: str = "Ann Agent",
        thread: str | None = None,
        keywords: Sequence[str] = (),
    ) -> str:
        email_id = f"e{len(self.emails) + 1}"
        self.emails[email_id] = {
            "id": email_id,
            "threadId": thread or f"t{email_id}",
            "mailboxIds": {self.box(box): True},
            "keywords": {k: True for k in keywords},
            "from": [{"name": sender, "email": "ann@example.org"}],
            "subject": subject,
            "bodyValues": {"1": {"value": "SECRET BODY TEXT"}},
        }
        self.log.append(("created", email_id))
        if box == "Inbox":
            self.boxes[self.box("Inbox")]["unreadThreads"] += 1
        return email_id

    def touch(self, email_id: str) -> None:
        self.log.append(("updated", email_id))

    @property
    def state(self) -> str:
        return str(len(self.log))

    async def post(self, key: str, payload: dict[str, Any]) -> dict[str, Any]:
        assert key == KEY
        if self.fail is not None:
            raise self.fail
        out = []
        for name, args, call_id in payload["methodCalls"]:
            self.calls.append(name)
            out.append([*self._call(name, args), call_id])
        return {"methodResponses": out}

    def _call(self, name: str, args: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        if name == "Email/changes":
            if self.cannot_calculate:
                return "error", {"type": "cannotCalculateChanges"}
            since = int(args["sinceState"])
            part = self.log[since : since + args["maxChanges"]]
            return name, {
                "oldState": args["sinceState"],
                "newState": str(since + len(part)),
                "hasMoreChanges": since + len(part) < len(self.log),
                "created": [i for kind, i in part if kind == "created"],
                "updated": [i for kind, i in part if kind == "updated"],
                "destroyed": [i for kind, i in part if kind == "destroyed"],
            }
        if name == "Email/get":
            props = args["properties"]
            assert "bodyValues" not in props and "textBody" not in props and "preview" not in props
            rows = [
                {p: self.emails[i][p] for p in {*props, "id"} if p in self.emails[i]}
                for i in args["ids"]
                if i in self.emails
            ]
            return name, {"state": self.state, "list": rows}
        if name == "Mailbox/get":
            return name, {"list": list(self.boxes.values())}
        if name == "Thread/get":
            return name, {
                "list": [
                    {"id": t, "emailIds": [e["id"] for e in self.emails.values() if e["threadId"] == t]}
                    for t in args["ids"]
                ]
            }
        raise AssertionError(f"The fake has no method {name}.")


class MemoryStore:
    """A store in memory. It also is the health store."""

    def __init__(self) -> None:
        self.states: dict[str, str] = {}
        self.hide = False
        self.admin = False
        self.commits: list[tuple[str, int, str, list[tuple[str, Mapping[str, Any]]]]] = []
        self.seen_keys: set[str] = set()
        self.alerts: list[tuple[str, str, str, dict[str, Any]]] = []
        self.marked: list[str] = []
        self.cleared: list[str] = []
        self.marks: list[tuple[str, str]] = []

    async def load_state(self, slot: str) -> str | None:
        return self.states.get(slot)

    async def hide_content(self, user_id: int) -> bool:
        return self.hide

    async def is_admin(self, user_id: int) -> bool:
        return self.admin

    async def commit(
        self, slot: str, user_id: int, state: str, pushes: Sequence[tuple[str, Mapping[str, Any]]]
    ) -> int:
        new = [(k, p) for k, p in pushes if k not in self.seen_keys]
        self.seen_keys.update(k for k, _ in new)
        self.states[slot] = state
        self.commits.append((slot, user_id, state, list(new)))
        return len(new)

    @property
    def payloads(self) -> list[Mapping[str, Any]]:
        return [p for _, _, _, pushes in self.commits for _, p in pushes]

    async def alert(self, kind: str, title: str, body: str, refs: Mapping[str, Any]) -> None:
        if not any(a[0] == kind and a[3] == dict(refs) for a in self.alerts):
            self.alerts.append((kind, title, body, dict(refs)))

    async def mark_auth_failed(self, slot: str) -> None:
        self.marked.append(slot)

    async def clear_auth_failed(self, slot: str) -> None:
        self.cleared.append(slot)

    async def auth_marks(self) -> list[tuple[str, str]]:
        return list(self.marks)


def _world() -> tuple[FakeMail, MemoryStore, JmapClient]:
    mail = FakeMail()
    return mail, MemoryStore(), JmapClient(mail)  # type: ignore[arg-type]


def _step(mail: FakeMail, store: MemoryStore, client: JmapClient) -> ls.StepResult:
    return asyncio.run(ls.sync_account(client, store, ACCOUNT, USER))


def _started() -> tuple[FakeMail, MemoryStore, JmapClient]:
    """Return a world where the listener already stored its first state."""
    mail, store, client = _world()
    assert _step(mail, store, client).first
    return mail, store, client


# ---------------------------------------------------------------- event stream


def test_parser_reads_events_across_chunks_and_line_ends() -> None:
    parser = SseParser()
    assert parser.feed(b": hello\n\nevent: sta") == []
    assert parser.feed(b'te\r\ndata: {"a":1}\r') == []
    assert parser.feed(b"\n\r\nevent: ping\ndata: {}\n\n") == [("state", '{"a":1}'), ("ping", "{}")]
    assert parser.feed(b"data: one\ndata: two\n\n") == [("message", "one\ntwo")]


def test_parser_refuses_a_line_above_the_limit() -> None:
    with pytest.raises(MailUnavailable):
        SseParser().feed(b"data: " + b"x" * (70 * 1024))


def test_read_event_accepts_only_a_state_change() -> None:
    data = json.dumps(
        {"@type": "StateChange", "changed": {"accowner": {"Email": "s1", "EmailDelivery": "d1"}}}
    )
    assert read_event("state", data) == StreamEvent(
        "state", {"accowner": {"Email": "s1", "EmailDelivery": "d1"}}
    )
    assert read_event("ping", '{"interval":30}') == StreamEvent("ping")
    assert read_event("state", "not json") is None
    assert read_event("state", '{"changed": 5}') is None
    assert read_event("other", "{}") is None


def _collect(stream: JmapEventStream) -> list[StreamEvent]:
    async def run() -> list[StreamEvent]:
        return [e async for e in stream.events(KEY)]

    return asyncio.run(run())


def test_stream_sends_one_get_to_the_fixed_path_with_the_key_in_the_header() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        body = b'event: state\ndata: {"changed":{"accowner":{"Email":"1"}}}\n\nevent: ping\ndata: {}\n\n'
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)

    stream = JmapEventStream("http://172.30.240.18:8080/jmap/", transport=httpx.MockTransport(handler))
    events = _collect(stream)
    assert [e.kind for e in events] == ["open", "state", "ping"]
    assert len(seen) == 1 and seen[0].method == "GET"
    assert str(seen[0].url) == (
        "http://172.30.240.18:8080/jmap/eventsource/?types=Email,EmailDelivery&closeafter=no&ping=30"
    )
    assert seen[0].headers["authorization"] == f"Bearer {KEY}"
    assert KEY not in repr(stream) and KEY not in stream.url


@pytest.mark.parametrize("status", [401, 403])
def test_stream_raises_auth_failed_for_a_refused_key(status: int) -> None:
    stream = JmapEventStream(transport=httpx.MockTransport(lambda r: httpx.Response(status)))
    with pytest.raises(MailAuthFailed) as info:
        _collect(stream)
    assert KEY not in str(info.value)


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500),
        httpx.Response(302, headers={"location": "http://example.org/"}),
        httpx.Response(200, headers={"content-type": "application/json"}, content=b"{}"),
    ],
)
def test_stream_refuses_each_other_answer(response: httpx.Response) -> None:
    stream = JmapEventStream(transport=httpx.MockTransport(lambda r: response))
    with pytest.raises(MailUnavailable):
        _collect(stream)


def test_stream_turns_a_network_fault_into_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    with pytest.raises(MailUnavailable):
        _collect(JmapEventStream(transport=httpx.MockTransport(handler)))


@pytest.mark.parametrize(
    "url", ["http://mail.example.org/jmap/", "http://8.8.8.8/jmap/", "http://169.254.169.254/jmap/"]
)
def test_stream_refuses_an_endpoint_that_is_not_private(url: str) -> None:
    with pytest.raises(MailEndpointRefused):
        JmapEventStream(url)


# ---------------------------------------------------------------- payloads


def test_mail_payload_shows_sender_and_subject_and_no_other_text() -> None:
    payload = push_core.mail_payload("Ann Agent", "Offer accepted", "t12", hide=False, badge=3)
    assert payload == {
        "title": "Ann Agent",
        "body": "Offer accepted",
        "url": "/mail/t12",
        "tag": "mail-t12",
        "badge": 3,
    }


def test_hide_gives_only_new_mail() -> None:
    payload = push_core.mail_payload("Ann Agent", "Offer accepted", "t12", hide=True)
    assert payload["title"] == "New mail" and payload["body"] == ""
    assert "Ann" not in json.dumps(payload) and "Offer" not in json.dumps(payload)


def test_mail_payload_removes_portal_names_and_control_characters() -> None:
    payload = push_core.mail_payload("Redfin‮ <x@redfin.com>", "See zillow.com/home/1", "t1", hide=False)
    assert payload["title"] == "New mail" and payload["body"] == "New mail"
    payload = push_core.mail_payload("Ann‮Agent\x07", "", "t1", hide=False)
    assert payload["title"] == "Ann Agent" and payload["body"] == "(no subject)"
    assert push_core.mail_payload("A", "B", "t1", hide=False, badge=-1).get("badge") is None


def test_held_and_summary_payloads_name_no_sender() -> None:
    assert push_core.mail_held_payload("m6") == {
        "title": "1 message held",
        "body": "Open Held.",
        "url": "/mail?box=m6",
        "tag": "mail-held",
    }
    assert push_core.mail_summary_payload(9, badge=9)["body"] == "9 new messages"


# ---------------------------------------------------------------- one step


def test_first_step_stores_the_state_and_sends_nothing() -> None:
    mail, store, client = _world()
    mail.deliver("Old mail")
    result = _step(mail, store, client)
    assert result.first and store.states == {"owner": "1"} and store.payloads == []


def test_new_inbox_message_gives_one_notification_with_the_badge() -> None:
    mail, store, client = _started()
    mail.deliver("Offer accepted", sender="Ann Agent")
    result = _step(mail, store, client)
    assert (result.created, result.notices, result.queued) == (1, 1, 1)
    assert store.payloads == [
        {"title": "Ann Agent", "body": "Offer accepted", "url": "/mail/te1", "tag": "mail-te1", "badge": 1}
    ]
    assert "SECRET BODY TEXT" not in json.dumps(store.payloads)
    # The same step again finds no change and sends nothing.
    assert _step(mail, store, client).queued == 0 and len(store.payloads) == 1


@pytest.mark.parametrize("box", ["Junk", "Quarantine", "Sent", "Drafts"])
def test_ignored_mailboxes_give_no_notification(box: str) -> None:
    mail, store, client = _started()
    mail.deliver("Spam", box=box)
    result = _step(mail, store, client)
    assert result.created == 1 and result.notices == 0 and store.payloads == []
    assert store.states["owner"] == mail.state


def test_user_folder_gives_a_notification() -> None:
    mail, store, client = _started()
    mail.deliver("Inspection report", box="House")
    assert _step(mail, store, client).notices == 1


def test_seen_and_draft_messages_give_no_notification() -> None:
    mail, store, client = _started()
    mail.deliver("Read on the other phone", keywords=["$seen"])
    mail.deliver("Draft", keywords=["$draft"])
    assert _step(mail, store, client).notices == 0


def test_held_message_gives_one_notice_to_a_member_and_none_to_an_admin() -> None:
    mail, store, client = _started()
    mail.deliver("Refused by the server", box="Held")
    assert _step(mail, store, client).notices == 1
    assert store.payloads[0]["title"] == "1 message held"
    assert store.payloads[0]["url"] == f"/mail?box={mail.box('Held')}"
    assert "Refused" not in json.dumps(store.payloads)
    # The ingest job already writes an admin alert for each held message.
    mail, store, client = _started()
    store.admin = True
    mail.deliver("Refused by the server", box="Held")
    assert _step(mail, store, client).notices == 0


def test_muted_thread_gives_no_notification() -> None:
    mail, store, client = _started()
    mail.deliver("Group chat", thread="tmuted", keywords=["$seen", "$muted"])
    _step(mail, store, client)
    mail.deliver("Re: Group chat", thread="tmuted")
    mail.deliver("Other", thread="tother")
    result = _step(mail, store, client)
    assert result.created == 2 and result.notices == 1
    assert [p["body"] for p in store.payloads] == ["Other"]


def test_hide_setting_of_the_user_applies() -> None:
    mail, store, client = _started()
    store.hide = True
    mail.deliver("Offer accepted")
    _step(mail, store, client)
    assert store.payloads[0]["title"] == "New mail" and store.payloads[0]["body"] == ""


def test_many_new_messages_give_one_summary() -> None:
    mail, store, client = _started()
    for i in range(ls.MAX_SINGLE + 1):
        mail.deliver(f"Mail {i}")
    result = _step(mail, store, client)
    assert result.created == 6 and result.notices == 1
    assert store.payloads[0]["body"] == "6 new messages" and store.payloads[0]["url"] == "/mail"


def test_changes_are_read_in_pages() -> None:
    mail, store, client = _started()
    mail.deliver("First")
    for _ in range(ls.MAX_CHANGES + 5):
        mail.touch("e1")
    mail.deliver("Last")
    result = _step(mail, store, client)
    assert result.created == 2 and store.states["owner"] == mail.state
    assert mail.calls.count("Email/changes") == 2


def test_an_update_with_no_new_message_stores_the_state_and_sends_nothing() -> None:
    mail, store, client = _started()
    mail.deliver("First")
    _step(mail, store, client)
    mail.touch("e1")
    result = _step(mail, store, client)
    assert result.created == 0 and result.queued == 0
    # The commit still happens. It tells the open mail screen to load again.
    assert store.commits[-1][2] == mail.state and store.commits[-1][3] == []


def test_cannot_calculate_changes_starts_again_and_sends_nothing() -> None:
    mail, store, client = _started()
    mail.deliver("Lost")
    mail.cannot_calculate = True
    result = _step(mail, store, client)
    assert result.reset and store.payloads == [] and store.states["owner"] == mail.state


def test_message_in_an_unknown_mailbox_gives_no_notification() -> None:
    boxes = [{"id": "m1", "name": "Inbox", "role": "inbox"}]
    new = ls.NewMail("e1", "t1", ("m1", "m404"), frozenset(), "Ann", "Hello")
    assert ls.select_notices([new], boxes, set(), is_admin=False) == []


# ---------------------------------------------------------------- stream loop


class ScriptedStream:
    """Each call of events() plays the next script. An exception item is raised."""

    def __init__(self, scripts: list[list[Any]]) -> None:
        self.scripts = scripts
        self.opened = 0
        self.done = asyncio.Event()

    async def events(self, key: str) -> AsyncIterator[StreamEvent]:
        assert key == KEY
        if self.opened >= len(self.scripts):
            self.done.set()
            await asyncio.Event().wait()
        script = self.scripts[self.opened]
        self.opened += 1
        for item in script:
            if isinstance(item, Exception):
                raise item
            if callable(item):
                item()
                continue
            yield item


def _state_event(account: str = "accowner", data_type: str = "EmailDelivery") -> StreamEvent:
    return StreamEvent("state", {account: {data_type: "x"}})


def _run_listener(
    stream: ScriptedStream, mail: FakeMail, store: MemoryStore, client: JmapClient, **kwargs: Any
) -> tuple[ls.AccountListener, list[float], list[str]]:
    waits: list[float] = []
    sent: list[str] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    async def send_now() -> None:
        sent.append("send")

    health = kwargs.pop("health", None) or ListenerHealth(store)
    listener = ls.AccountListener(
        ACCOUNT, USER, client, stream, store, health, send_now, sleep=sleep, **kwargs
    )

    async def run() -> None:
        task = asyncio.create_task(listener.run())
        await asyncio.wait_for(stream.done.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    return listener, waits, sent


def test_state_event_gives_a_push_and_sends_it_at_once() -> None:
    mail, store, client = _started()
    stream = ScriptedStream(
        [[StreamEvent("open"), lambda: mail.deliver("Offer"), _state_event(), StreamEvent("ping")]]
    )
    _, _, sent = _run_listener(stream, mail, store, client)
    assert [p["body"] for p in store.payloads] == ["Offer"]
    assert sent == ["send"]


def test_events_of_other_accounts_and_types_start_no_step() -> None:
    mail, store, client = _started()
    stream = ScriptedStream(
        [
            [
                StreamEvent("open"),
                _state_event("accwife"),
                _state_event(data_type="Mailbox"),
                StreamEvent("ping"),
            ]
        ]
    )
    listener, _, _ = _run_listener(stream, mail, store, client)
    # Only the step after "open" ran.
    assert listener.steps == 1


def test_listener_connects_again_after_a_stop_and_the_next_message_notifies() -> None:
    mail, store, client = _started()
    stream = ScriptedStream(
        [
            [StreamEvent("open"), MailUnavailable("The mail event stream stopped (ReadError).")],
            [MailUnavailable("The mail server cannot be reached (ConnectError).")],
            [MailUnavailable("The mail server cannot be reached (ConnectError).")],
            # The message arrived while the stream was down. The step after "open" finds it.
            [
                lambda: mail.deliver("While down"),
                StreamEvent("open"),
                lambda: mail.deliver("After"),
                _state_event(),
            ],
        ]
    )
    _, waits, _ = _run_listener(stream, mail, store, client)
    assert [p["body"] for p in store.payloads] == ["While down", "After"]
    # The wait grows while the server is down. A good connection starts the sequence again.
    assert waits[:3] == [1.0, 2.0, 4.0] and waits[3] == 1.0
    assert store.alerts == []


def test_planned_reconnect_after_the_age_limit_has_no_wait() -> None:
    mail, store, client = _started()
    ticks = iter(range(0, 10_000, 100))
    stream = ScriptedStream(
        [[StreamEvent("open"), StreamEvent("ping")], [StreamEvent("open"), StreamEvent("ping")]]
    )
    listener, waits, _ = _run_listener(
        stream, mail, store, client, clock=lambda: float(next(ticks)), max_stream_age_s=50.0
    )
    assert stream.opened == 2 and waits == [] and listener.steps == 2


def test_revoked_key_gives_one_health_alert_and_keeps_the_loop_alive() -> None:
    mail, store, client = _started()
    refused = MailAuthFailed("The mail server refused the API key (HTTP 401).")
    stream = ScriptedStream([[StreamEvent("open")], [refused], [refused], [StreamEvent("open")]])
    _run_listener(stream, mail, store, client)
    kinds = [a[0] for a in store.alerts]
    assert kinds.count(KIND_KEY) == 1
    assert store.marked == ["owner"] and store.cleared == ["owner"]
    assert KEY not in json.dumps(store.alerts)


def test_refused_key_in_a_jmap_call_gives_the_alert() -> None:
    mail, store, client = _started()
    stream = ScriptedStream(
        [
            [
                lambda: setattr(
                    mail, "fail", MailAuthFailed("The mail server refused the API key (HTTP 403).")
                ),
                StreamEvent("open"),
            ]
        ]
    )
    _run_listener(stream, mail, store, client)
    assert [a[0] for a in store.alerts] == [KIND_KEY]


def test_unknown_fault_does_not_stop_the_loop() -> None:
    mail, store, client = _started()
    stream = ScriptedStream([[RuntimeError("bug")], [StreamEvent("open")]])
    listener, waits, _ = _run_listener(stream, mail, store, client)
    # The second stream ends after "open". That gives the second wait.
    assert stream.opened == 2 and listener.steps == 1 and waits == [1.0, 1.0]


def test_open_stream_with_a_step_that_fails_grows_the_wait_and_gives_the_down_alert() -> None:
    # The mail server accepts the stream, but each JMAP call gives a method error.
    mail, store, client = _started()
    mail.fail = ls.JmapMethodError("Email/changes", "forbidden")
    now = [1000.0]
    health = ListenerHealth(store, clock=lambda: now[0], started_at="2026-11-15T00:00:00Z")
    stream = ScriptedStream([[StreamEvent("open"), StreamEvent("ping")] for _ in range(16)])
    waits: list[float] = []
    alerts_at: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)
        now[0] += seconds
        if store.alerts and not alerts_at:
            alerts_at.append(sum(waits[:-1]))

    listener = ls.AccountListener(ACCOUNT, USER, client, stream, store, health, sleep=sleep)

    async def run() -> None:
        task = asyncio.create_task(listener.run())
        await asyncio.wait_for(stream.done.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    assert waits[:6] == [1.0, 2.0, 4.0, 8.0, 16.0, 30.0] and set(waits[6:]) == {30.0}
    assert listener.steps == 0 and health.is_down("owner")
    # One alert, at the first fault after 300 s of down time.
    assert [a[0] for a in store.alerts] == [KIND_DOWN]
    assert 300.0 <= alerts_at[0] < 331.0
    assert store.cleared == []


def test_open_stream_with_a_refused_jmap_call_gives_exactly_one_key_alert() -> None:
    # The stream gives HTTP 200, but each JMAP call gives HTTP 401.
    mail, store, client = _started()
    mail.fail = MailAuthFailed("The mail server refused the API key (HTTP 401).")
    stream = ScriptedStream([[StreamEvent("open"), StreamEvent("ping")] for _ in range(8)])
    _, waits, _ = _run_listener(stream, mail, store, client)
    assert stream.opened == 8
    assert [a[0] for a in store.alerts] == [KIND_KEY]
    assert store.marked == ["owner"] and store.cleared == []
    assert waits[:6] == [1.0, 2.0, 4.0, 8.0, 16.0, 30.0]


def test_stream_with_only_comment_lines_ends_at_the_age_limit() -> None:
    # The server sends its keep-alive as an SSE comment. The stream client then yields no event.
    mail, store, client = _started()
    opened = 0
    two = asyncio.Event()

    class Comments(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            while True:
                yield b": keep-alive\n\n"
                await asyncio.sleep(0.01)

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal opened
        opened += 1
        if opened >= 3:
            two.set()
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Comments())

    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    async def run() -> ls.AccountListener:
        stream = JmapEventStream(transport=httpx.MockTransport(handler))
        listener = ls.AccountListener(
            ACCOUNT, USER, client, stream, store, ListenerHealth(store), sleep=sleep, max_stream_age_s=0.1
        )
        task = asyncio.create_task(listener.run())
        await asyncio.wait_for(two.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return listener

    listener = asyncio.run(run())
    # Each stream ended at the age limit. That is a planned end: no wait and no alert.
    assert listener.steps >= 2 and waits == [] and store.alerts == []


def test_age_limit_does_not_stop_a_step() -> None:
    mail, store, client = _started()
    done: list[str] = []

    class SlowStream:
        opened = 0

        async def events(self, key: str) -> AsyncIterator[StreamEvent]:
            self.opened += 1
            yield StreamEvent("open")
            await asyncio.Event().wait()

    stream = SlowStream()
    listener = ls.AccountListener(
        ACCOUNT, USER, client, stream, store, ListenerHealth(store), max_stream_age_s=0.05
    )

    async def slow_step() -> ls.StepResult:
        await asyncio.sleep(0.15)
        done.append("step")
        return ls.StepResult()

    listener.step = slow_step  # type: ignore[method-assign]

    async def run() -> bool:
        return await listener.run_stream()

    assert asyncio.run(run()) is True and done == ["step"]


# ---------------------------------------------------------------- health


def test_listener_down_alert_comes_after_five_minutes_and_one_time() -> None:
    store = MemoryStore()
    now = [1000.0]
    health = ListenerHealth(store, clock=lambda: now[0], started_at="2026-11-15T00:00:00Z")

    async def run() -> None:
        await health.failed("owner", "down")
        now[0] += 299
        await health.check()
        assert store.alerts == []
        now[0] += 2
        await health.check()
        await health.failed("owner", "down")
        await health.check()
        assert [a[0] for a in store.alerts] == [KIND_DOWN]
        await health.connected("owner")
        await health.failed("owner", "down again")
        now[0] += 301
        await health.check()

    asyncio.run(run())
    assert [a[0] for a in store.alerts] == [KIND_DOWN, KIND_DOWN]
    assert store.alerts[0][3] != store.alerts[1][3]


def test_health_check_reports_a_refusal_mark_of_the_app() -> None:
    store = MemoryStore()
    store.marks = [("wife", "2026-11-15T10:00:00+00:00")]
    health = ListenerHealth(store)

    async def run() -> None:
        await health.check()
        await health.check()

    asyncio.run(run())
    assert len(store.alerts) == 1 and store.alerts[0][0] == KIND_KEY
    assert store.alerts[0][3] == {"slot": "wife", "container": "app", "at": "2026-11-15T10:00:00+00:00"}


# ---------------------------------------------------------------- settings


def test_listener_is_off_by_default() -> None:
    assert ls.load_listener_settings({}) is None
    assert ls.load_listener_settings({"SCOUT_MAIL_LISTENER": "off"}) is None


def test_listener_settings_read_the_personal_accounts_only() -> None:
    env = {
        "SCOUT_MAIL_LISTENER": "on",
        "MAIL_JMAP_KEY_OWNER": KEY,
        "MAIL_JMAP_ACCOUNT_OWNER": "accowner",
        "MAIL_JMAP_KEY_ALERTS": "API_m8a-unit-alerts-0123456789abcdef",
        "MAIL_JMAP_ACCOUNT_ALERTS": "accalerts",
    }
    settings = ls.load_listener_settings(env)
    assert settings is not None and list(settings.accounts) == ["owner"]
    assert settings.jmap_url == ls.DEFAULT_JMAP_URL
    assert KEY not in repr(settings)


@pytest.mark.parametrize(
    "env",
    [
        {"SCOUT_MAIL_LISTENER": "maybe"},
        {"SCOUT_MAIL_LISTENER": "on"},
        {"SCOUT_MAIL_LISTENER": "on", "MAIL_JMAP_KEY_OWNER": KEY},
        {"SCOUT_MAIL_LISTENER": "on", "MAIL_JMAP_KEY_OWNER": KEY, "MAIL_JMAP_ACCOUNT_OWNER": "bad id!"},
    ],
)
def test_bad_listener_settings_are_refused_with_no_key_in_the_text(env: dict[str, str]) -> None:
    with pytest.raises(ls.ListenerConfigError) as info:
        ls.load_listener_settings(env)
    assert KEY not in str(info.value)


def test_default_url_equals_the_ingest_url() -> None:
    from scout.jobs.mail import DEFAULT_JMAP_URL

    assert ls.DEFAULT_JMAP_URL == DEFAULT_JMAP_URL
