"""M8a unit tests of the live mail event stream of the app (scout.api.mail_events). No database.

Covered check of subsystem-mail.md M8a: an idle mail screen sends no poll request. The stream is one
long response. The server sends only a ping comment while nothing changes.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from scout.api import mail_events as me


class FakeConn:
    """A database connection that gives the scripted NOTIFY texts and then waits."""

    def __init__(self, notes: list[str]) -> None:
        self.notes = notes
        self.sql: list[str] = []
        self.closed = False

    async def execute(self, sql: str) -> None:
        self.sql.append(sql)

    async def notifies(self) -> Any:
        # Let the test read the first event before the notes arrive.
        await asyncio.sleep(0.02)
        for text in self.notes:
            yield type("Note", (), {"payload": text})()
        await asyncio.Event().wait()

    async def close(self) -> None:
        self.closed = True


def test_stream_sends_retry_then_one_event_for_each_change_and_pings_while_idle() -> None:
    async def run() -> tuple[list[bytes], bool]:
        conn = FakeConn([])

        async def connect() -> FakeConn:
            return conn

        hub = me.MailEventHub(connect)
        out: list[bytes] = []
        stream = me.event_stream(hub, 5, ping_s=0.05, max_s=0.4)
        async for chunk in stream:
            out.append(chunk)
            if len(out) == 2:
                # The first event is the load after the hub connected. Then one change of user 5 comes.
                hub.publish(5)
                hub.publish(5)
                hub.publish(6)
        await asyncio.sleep(0)
        return out, conn.closed

    out, closed = asyncio.run(run())
    assert out[0] == me.EVENT_RETRY
    assert out[1] == me.EVENT_MAIL
    # Two fast changes give one event. The event of user 6 does not arrive.
    assert out.count(me.EVENT_MAIL) == 2
    assert out[-1] == me.EVENT_PING and out.count(me.EVENT_PING) >= 2
    # The stream ended at its age limit. The hub then has no stream and closes its connection.
    assert closed
    assert b"data: {}" in me.EVENT_MAIL


def test_hub_listens_on_the_channel_and_reads_only_a_user_id() -> None:
    async def run() -> tuple[FakeConn, bool, bool]:
        conn = FakeConn(["7", "x; DROP", "8"])

        async def connect() -> FakeConn:
            return conn

        hub = me.MailEventHub(connect)
        seven, nine = hub.subscribe(7), hub.subscribe(9)
        await asyncio.wait_for(hub.listening.wait(), 5)
        await asyncio.wait_for(seven.get(), 5)
        await asyncio.wait_for(nine.get(), 5)
        await asyncio.sleep(0.05)
        result = (conn, not seven.empty(), not nine.empty())
        hub.unsubscribe(7, seven)
        hub.unsubscribe(9, nine)
        return result

    conn, got_seven, got_nine = asyncio.run(run())
    assert conn.sql == ["LISTEN scout_mail"]
    assert got_seven and not got_nine


def test_hub_connects_again_and_tells_each_stream_to_load() -> None:
    async def run() -> int:
        calls = 0

        async def connect() -> FakeConn:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise OSError("down")
            return FakeConn([])

        hub = me.MailEventHub(connect, reconnect_s=0.01)
        queue = hub.subscribe(1)
        await asyncio.wait_for(queue.get(), 5)
        hub.unsubscribe(1, queue)
        return calls

    assert asyncio.run(run()) == 2


def test_one_user_has_a_limit_of_open_streams() -> None:
    async def run() -> None:
        async def connect() -> FakeConn:
            return FakeConn([])

        hub = me.MailEventHub(connect)
        queues = [hub.subscribe(1) for _ in range(me.MAX_STREAMS_PER_USER)]
        with pytest.raises(me.TooManyStreams):
            hub.subscribe(1)
        other = hub.subscribe(2)
        for q in queues:
            hub.unsubscribe(1, q)
        hub.unsubscribe(2, other)

    asyncio.run(run())


def test_a_stream_that_never_starts_leaves_no_subscriber() -> None:
    async def run() -> tuple[bool, bool, bool]:
        async def connect() -> FakeConn:
            return FakeConn([])

        hub = me.MailEventHub(connect)
        # The client disconnects before the response reads the generator.
        for _ in range(me.MAX_STREAMS_PER_USER + 1):
            await me.event_stream(hub, 3).aclose()
        never_started = not hub._subs and hub._task is None
        # A stream that started is removed when it closes.
        stream = me.event_stream(hub, 3)
        assert await anext(stream) == me.EVENT_RETRY
        open_now = len(hub._subs[3]) == 1
        await stream.aclose()
        return never_started, open_now, not hub._subs and hub.has_room(3)

    assert asyncio.run(run()) == (True, True, True)


def test_has_room_adds_no_stream_and_a_late_stream_above_the_limit_ends_with_no_event() -> None:
    async def run() -> None:
        async def connect() -> FakeConn:
            return FakeConn([])

        hub = me.MailEventHub(connect)
        assert hub.has_room(1) and not hub._subs
        queues = [hub.subscribe(1) for _ in range(me.MAX_STREAMS_PER_USER)]
        assert not hub.has_room(1) and hub.has_room(2)
        assert [chunk async for chunk in me.event_stream(hub, 1)] == []
        assert len(hub._subs[1]) == me.MAX_STREAMS_PER_USER
        for q in queues:
            hub.unsubscribe(1, q)

    asyncio.run(run())
