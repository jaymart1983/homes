"""Event stream of the shared chat (work package CH-3).

Design: subsystem-shared-chat.md sections 6 and 11 (row CH-3).

- GET /api/events                 Server-sent events for the signed-in person.
  Query "thread": the thread that the client shows. The app writes it to the presence row. Only this
  client gets the chat.delta events of that thread.
  Header "Last-Event-ID" (or the query "last_event_id"): the app first sends the missed events.

Events: ready, chat.message, chat.delta, chat.done, chat.read, chat.job, plan.note and chat.resync
(scout.core.chat.events gives the data of each event).

Rules:
- The route needs a full session of a person. No session gives 401.
  Each person sees each thread (section 9.3).
- The stream checks the session again at each heartbeat. A revoked or expired session ends the stream.
- One comment line goes out every 30 seconds. The response type is text/event-stream. Cloudflare Tunnel
  then does not buffer the response and does not close it.
- One connection of the app listens on the NOTIFY channel scout_chat. A payload gives one row id only.
  The app reads the row. It never sends text from a payload.
- The stream holds no pool connection. Each read takes a pool connection for a short time.
- A slow client with a full queue loses its stream. The client connects again and gets the replay.
- Each event goes through the output filter (E-8). Message text is data. The web app shows it as text.
- The client joins the chat.delta pieces. A portal image URL can start in one piece and end in the next.
  scrub_piece() checks the word across the two pieces. Such a URL changes the start of the later piece
  to the replacement text. chat.done then sends the full filtered text.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Annotated, Any

import psycopg
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.encoders import jsonable_encoder
from starlette.responses import StreamingResponse

from scout.api.config import Settings
from scout.api.db import Pools, conninfo
from scout.api.output_filter import REPLACEMENT, scrub, scrub_text
from scout.api.plan import require_person
from scout.auth.deps import get_pools, get_settings
from scout.auth.sessions import SessionInfo
from scout.core.chat import events as ev
from scout.core.chat import presence

log = logging.getLogger("scout.events")

QUEUE_MAX = 256
MAX_STREAMS_PER_USER = 6
LISTEN_WAIT_S = 5.0
RECONNECT_MIN_S = 0.5
RECONNECT_MAX_S = 15.0
HOUSEKEEPING_S = 600.0
RETRY_MS = 3000
_MESSAGE_EVENTS = frozenset(ev.MESSAGE_EVENTS)

router = APIRouter(prefix="/api/events", tags=["events"], dependencies=[Depends(require_person)])
Person = Annotated[SessionInfo, Depends(require_person)]


class _Close:
    """Queue item that ends a stream."""


CLOSE = _Close()


@dataclass(eq=False)
class Subscriber:
    """One open event stream."""

    user_id: int
    thread_id: int | None
    conn_id: uuid.UUID = field(default_factory=uuid.uuid4)
    queue: asyncio.Queue[ev.Event | _Close] = field(default_factory=lambda: asyncio.Queue(maxsize=QUEUE_MAX))
    beat_at: float = field(default_factory=time.monotonic)


class HubUnavailable(Exception):
    """The app cannot listen for events now."""


class EventHub:
    """Listen on the NOTIFY channel and give each event to each open stream of this process."""

    def __init__(self, settings: Settings, pools: Pools) -> None:
        self.pools = pools
        self._conninfo = conninfo(settings, settings.db_app_user, settings.db_app_password, "scout-events")
        self._subs: dict[uuid.UUID, Subscriber] = {}
        self._task: asyncio.Task[None] | None = None
        self._listening = asyncio.Event()
        self._stopped = False
        self._cleanup: set[asyncio.Task[None]] = set()
        self._housekeeping_at = time.monotonic()

    # Listener -----------------------------------------------------------------------------------

    async def ensure_listening(self) -> None:
        """Start the listener if it does not run. Wait until it listens. Raise HubUnavailable on a timeout."""
        if self._stopped:
            raise HubUnavailable
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._listen_loop(), name="scout-events-listen")
        try:
            await asyncio.wait_for(self._listening.wait(), LISTEN_WAIT_S)
        except TimeoutError:
            raise HubUnavailable from None

    async def _listen_loop(self) -> None:
        delay = RECONNECT_MIN_S
        while not self._stopped:
            try:
                async with await psycopg.AsyncConnection.connect(self._conninfo, autocommit=True) as conn:
                    await conn.execute(f"LISTEN {ev.CHANNEL}")
                    self._listening.set()
                    delay = RECONNECT_MIN_S
                    async for notify in conn.notifies():
                        await self._handle(notify.payload)
            except asyncio.CancelledError:
                raise
            except (psycopg.Error, OSError) as exc:
                log.warning("The event listener lost its database connection (%s).", type(exc).__name__)
            finally:
                self._listening.clear()
                # The listener can miss events now. Each client connects again and gets the replay.
                self._close_all()
            if self._stopped:
                break
            await asyncio.sleep(delay)
            delay = min(delay * 2, RECONNECT_MAX_S)

    async def _handle(self, payload: str) -> None:
        """Read the row that the payload names. Give the event to the streams."""
        parsed = ev.parse_payload(payload)
        if parsed is None or not self._subs:
            return
        kind, row_id = parsed
        try:
            async with self.pools.app.connection() as conn:
                event = await (ev.load_event(conn, row_id) if kind == "e" else ev.load_delta(conn, row_id))
        except (psycopg.Error, OSError) as exc:
            # The clients cannot see this event. End each stream, so that each client gets the replay.
            log.warning("The event hub cannot read the row of an event (%s).", type(exc).__name__)
            self._close_all()
            return
        if event is not None:
            self.publish(event)

    def publish(self, event: ev.Event) -> None:
        """Put the event in the queue of each stream that must get it."""
        for sub in list(self._subs.values()):
            if event.open_thread_only and sub.thread_id != event.thread_id:
                continue
            try:
                sub.queue.put_nowait(event)
            except asyncio.QueueFull:
                log.info("An event stream is too slow. The app closes it.")
                self.close(sub)

    # Streams ------------------------------------------------------------------------------------

    def subscribe(self, user_id: int, thread_id: int | None) -> Subscriber:
        """Add a stream. A person with too many streams loses the oldest stream."""
        own = [s for s in self._subs.values() if s.user_id == user_id]
        for old in own[: max(0, len(own) - MAX_STREAMS_PER_USER + 1)]:
            self.close(old)
        sub = Subscriber(user_id=user_id, thread_id=thread_id)
        self._subs[sub.conn_id] = sub
        return sub

    def close(self, sub: Subscriber) -> None:
        """End one stream. The stream sees the CLOSE item and returns."""
        self._subs.pop(sub.conn_id, None)
        while not sub.queue.empty():
            sub.queue.get_nowait()
        sub.queue.put_nowait(CLOSE)

    def _close_all(self) -> None:
        for sub in list(self._subs.values()):
            self.close(sub)

    def release(self, sub: Subscriber) -> None:
        """Remove a stream that ended. Delete its presence row in a separate task.

        The stream can be cancelled when it calls this function. So the function does not wait.
        """
        self._subs.pop(sub.conn_id, None)
        self._spawn(self._close_presence([sub.conn_id]))

    def _spawn(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._cleanup.add(task)
        task.add_done_callback(self._cleanup.discard)

    async def _close_presence(self, conn_ids: list[uuid.UUID]) -> None:
        try:
            async with self.pools.app.connection() as conn:
                await presence.close_presence(conn, conn_ids)
        except (psycopg.Error, OSError) as exc:
            # The row has no new heartbeat. It stops to count after PRESENCE_TTL_S seconds.
            log.warning("The app cannot delete a presence row (%s).", type(exc).__name__)

    async def heartbeat(self, sub: Subscriber, session_id: int) -> bool:
        """Check the session and set the presence heartbeat. Return False when the stream must end."""
        sub.beat_at = time.monotonic()
        async with self.pools.app.connection() as conn:
            cur = await conn.execute(
                "SELECT 1 FROM auth.session s JOIN auth.app_user u ON u.id = s.user_id"
                " WHERE s.id = %s AND s.user_id = %s AND s.revoked_at IS NULL AND s.expires_at > now()"
                "   AND s.mfa_passed_at IS NOT NULL AND u.disabled_at IS NULL"
                "   AND u.role IN ('admin', 'member')",
                (session_id, sub.user_id),
            )
            if await cur.fetchone() is None:
                return False
            if not await presence.touch(conn, sub.conn_id):
                await presence.open_presence(conn, sub.conn_id, sub.user_id, sub.thread_id)
            if time.monotonic() - self._housekeeping_at > HOUSEKEEPING_S:
                self._housekeeping_at = time.monotonic()
                await ev.prune(conn)
                await presence.prune(conn)
                self._sweep()
        return sub.conn_id in self._subs

    def _sweep(self) -> None:
        """Remove each stream that had no heartbeat for a long time (a response that never started)."""
        limit = time.monotonic() - 4 * ev.HEARTBEAT_S
        for sub in [s for s in self._subs.values() if s.beat_at < limit]:
            self.close(sub)
            self._spawn(self._close_presence([sub.conn_id]))

    async def stop(self) -> None:
        """Stop the listener. End each stream. Delete the presence rows of this process."""
        self._stopped = True
        conn_ids = list(self._subs)
        self._close_all()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
        if self._cleanup:
            await asyncio.gather(*self._cleanup, return_exceptions=True)
        await self._close_presence(conn_ids)


async def get_hub(app: FastAPI) -> EventHub:
    """Return the event hub of the app. The first call makes it."""
    hub: EventHub | None = getattr(app.state, "event_hub", None)
    if hub is None:
        settings, pools = app.state.settings, app.state.pools
        if settings is None or pools is None:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "The app did not start.")
        hub = EventHub(settings, pools)
        app.state.event_hub = hub
    return hub


async def shutdown(app: FastAPI) -> None:
    """Stop the event hub. The lifespan end of the app calls this function before it closes the pools."""
    hub: EventHub | None = getattr(app.state, "event_hub", None)
    if hub is not None:
        app.state.event_hub = None
        await hub.stop()


def scrub_piece(before: str, text: str) -> str:
    """Return the text of one chat.delta piece with no portal image URL (E-8).

    before is the last word of the earlier pieces of the message (ev.last_word). The client puts this piece
    after that word. The function checks the word across the border: before plus the first word of the piece.
    A portal image URL that only the joined word holds changes the first word of the piece to REPLACEMENT.
    """
    before = ev.last_word(before)
    end = 0
    while end < len(text) and not text[end].isspace():
        end += 1
    head = text[:end]
    if before and head:
        word = before + head
        joined = scrub_text(word)
        if joined != word and joined != scrub_text(before) + scrub_text(head):
            return REPLACEMENT + scrub_text(text[len(head) :])
    return scrub_text(text)


def render(event: ev.Event, viewer_id: int) -> bytes:
    """Return the SSE frame of the event for one viewer. A message event gets the can_edit flag."""
    data = scrub(jsonable_encoder(event.data))
    if event.name == "chat.delta" and isinstance(event.data.get("text"), str):
        data["text"] = scrub_piece(event.before, event.data["text"])
    if event.name in _MESSAGE_EVENTS:
        msg = data["message"]
        msg["can_edit"] = (
            msg["author_kind"] == "person" and msg["author_user_id"] == viewer_id and not msg["hidden"]
        )
    return ev.sse_frame(event.name, data, event.id)


async def _stream(
    hub: EventHub, sub: Subscriber, session_id: int, replay_from: int | None
) -> AsyncIterator[bytes]:
    try:
        yield f"retry: {RETRY_MS}\n\n".encode()
        async with hub.pools.app.connection() as conn:
            if replay_from is None:
                missed: list[ev.Event] = []
                base: int | None = await ev.max_event_id(conn)
            else:
                missed, base = await ev.replay(conn, replay_from), None
        # Without Last-Event-ID, the ready event gives the client its first event id.
        yield ev.sse_frame(
            "ready",
            {"heartbeat_s": ev.HEARTBEAT_S, "replayed": len(missed), "thread_id": sub.thread_id},
            base,
        )
        for event in missed:
            yield render(event, sub.user_id)
        next_beat = time.monotonic() + ev.HEARTBEAT_S
        while True:
            item: ev.Event | _Close | None = None
            wait = next_beat - time.monotonic()
            if wait > 0:
                with contextlib.suppress(TimeoutError):
                    item = await asyncio.wait_for(sub.queue.get(), wait)
            if item is None:
                if not await hub.heartbeat(sub, session_id):
                    return
                yield ev.sse_comment("ping")
                next_beat = time.monotonic() + ev.HEARTBEAT_S
            elif isinstance(item, _Close):
                return
            else:
                yield render(item, sub.user_id)
    except (psycopg.Error, OSError) as exc:
        log.warning("An event stream ends after a database error (%s).", type(exc).__name__)
    finally:
        hub.release(sub)


@router.get("")
async def event_stream(
    request: Request,
    session: Person,
    thread: Annotated[int | None, Query(ge=1)] = None,
    last_event_id: Annotated[int | None, Query(ge=0, lt=10**18)] = None,
) -> StreamingResponse:
    """Open the event stream of the person. See the module text."""
    get_settings(request)
    pools = get_pools(request)
    header = request.headers.get("last-event-id")
    replay_from = ev.parse_last_event_id(header) if header is not None else last_event_id
    hub = await get_hub(request.app)
    try:
        await hub.ensure_listening()
    except HubUnavailable:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "The event stream is not ready.",
            headers={"Retry-After": "5"},
        ) from None
    sub = hub.subscribe(session.user_id, thread)
    try:
        async with pools.app.connection() as conn:
            if thread is not None:
                cur = await conn.execute("SELECT 1 FROM core.chat_thread WHERE id = %s", (thread,))
                if await cur.fetchone() is None:
                    raise HTTPException(status.HTTP_404_NOT_FOUND, f"The thread {thread} does not exist.")
            await presence.open_presence(conn, sub.conn_id, session.user_id, thread)
    except BaseException:
        hub.release(sub)
        raise
    return StreamingResponse(
        _stream(hub, sub, session.id, replay_from),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no"},
    )
