"""Live mail events and the mail push setting (work package M8a, design subsystem-mail.md section 9.6).

Routes:
  GET /api/mail/events           A text/event-stream response. One event "mail" tells the open mail screen
                                 that the mailbox of the session user changed. The event holds no mail data.
  GET /api/mail/push-settings    {"hide_content": bool}  The setting "Hide sender and subject" of the caller.
  PUT /api/mail/push-settings    {"hide_content": bool}

How the event reaches the app: the mail listener of the worker (scout.mail.listener) sends NOTIFY on the
PostgreSQL channel scout_mail with the user ID. MailEventHub holds one database connection with LISTEN and
gives each event to the streams of that user. No timer polls the mail server or the database.

Rules:
- Each route needs a full session. The PUT route also needs the CSRF token and the app Origin.
- A stream gets only the events of its session user. The NOTIFY text is only a user ID.
- A stream ends after MAX_STREAM_S seconds. The browser then opens a new one, and the app checks the
  session again.
- A user has at most MAX_STREAMS_PER_USER open streams. One more gets HTTP 429.
- The hub connects only while a stream is open. It tells each stream to load again after a new connection,
  because an event can be lost while the connection is down.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Annotated, Any

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict

from scout.api.db import conninfo
from scout.auth.deps import check_change, get_pools, get_settings, require_user
from scout.auth.sessions import SessionInfo
from scout.mail.listener import CHANNEL, hide_setting_key

log = logging.getLogger("scout.api.mail_events")

PING_S = 25.0
MAX_STREAM_S = 30 * 60.0
MAX_STREAMS_PER_USER = 6
RECONNECT_S = 5.0
EVENT_MAIL = b"event: mail\ndata: {}\n\n"
EVENT_PING = b": ping\n\n"
# The browser waits this long before it opens a new stream.
EVENT_RETRY = b"retry: 5000\n\n"

router = APIRouter(
    prefix="/api/mail", tags=["mail"], dependencies=[Depends(require_user), Depends(check_change)]
)

User = Annotated[SessionInfo, Depends(require_user)]
Connect = Callable[[], Awaitable[Any]]


class TooManyStreams(RuntimeError):
    """The user has the maximum count of open streams."""


class MailEventHub:
    """Give the NOTIFY events of the channel scout_mail to the open streams, by user ID."""

    def __init__(self, connect: Connect, *, reconnect_s: float = RECONNECT_S) -> None:
        self._connect = connect
        self._reconnect_s = reconnect_s
        self._subs: dict[int, set[asyncio.Queue[None]]] = {}
        self._task: asyncio.Task[None] | None = None
        self.listening = asyncio.Event()

    def has_room(self, user_id: int) -> bool:
        """Return True when the user can open one more stream. This call adds no stream."""
        return len(self._subs.get(user_id, ())) < MAX_STREAMS_PER_USER

    def subscribe(self, user_id: int) -> asyncio.Queue[None]:
        """Add one stream of the user. The queue holds at most one waiting event."""
        queues = self._subs.setdefault(user_id, set())
        if len(queues) >= MAX_STREAMS_PER_USER:
            raise TooManyStreams
        queue: asyncio.Queue[None] = asyncio.Queue(maxsize=1)
        queues.add(queue)
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="mail event hub")
        return queue

    def unsubscribe(self, user_id: int, queue: asyncio.Queue[None]) -> None:
        """Remove one stream. The hub closes its connection when no stream is open."""
        queues = self._subs.get(user_id)
        if queues is not None:
            queues.discard(queue)
            if not queues:
                del self._subs[user_id]
        if not self._subs and self._task is not None:
            self._task.cancel()
            self._task = None
            self.listening.clear()

    def publish(self, user_id: int | None) -> None:
        """Give one event to each stream of the user. None means each stream of each user."""
        targets = self._subs.values() if user_id is None else [self._subs.get(user_id, set())]
        for queues in list(targets):
            for queue in list(queues):
                # A full queue already holds one event. One event is enough for one load.
                with contextlib.suppress(asyncio.QueueFull):
                    queue.put_nowait(None)

    async def _run(self) -> None:
        while True:
            try:
                conn = await self._connect()
                try:
                    await conn.execute(f"LISTEN {CHANNEL}")
                    self.listening.set()
                    # An event can be lost before this point. Each stream loads again one time.
                    self.publish(None)
                    async for note in conn.notifies():
                        try:
                            self.publish(int(note.payload))
                        except ValueError:
                            continue
                finally:
                    self.listening.clear()
                    with contextlib.suppress(Exception):
                        await conn.close()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - the hub connects again after a wait.
                log.warning("The mail event hub lost its database connection (%s).", type(exc).__name__)
            await asyncio.sleep(self._reconnect_s)


def get_hub(request: Request) -> MailEventHub:
    """Return the event hub of the app. Make it on the first use."""
    hub = getattr(request.app.state, "mail_event_hub", None)
    if hub is None:
        settings = get_settings(request)
        dsn = conninfo(settings, settings.db_app_user, settings.db_app_password, "scout-app-mail-events")

        async def connect() -> Any:
            return await psycopg.AsyncConnection.connect(dsn, autocommit=True)

        hub = MailEventHub(connect)
        request.app.state.mail_event_hub = hub
    return hub


async def event_stream(
    hub: MailEventHub,
    user_id: int,
    *,
    ping_s: float = PING_S,
    max_s: float = MAX_STREAM_S,
) -> AsyncIterator[bytes]:
    """Yield the bytes of one stream: the retry field, then one "mail" event or one ping comment.

    The generator adds the stream to the hub and removes it. A generator that never starts adds nothing,
    so a client that disconnects before the first byte leaves no stream in the hub.
    """
    deadline = time.monotonic() + max_s
    queue: asyncio.Queue[None] | None = None
    try:
        try:
            queue = hub.subscribe(user_id)
        except TooManyStreams:
            # A different request took the last place after the check of the route. End with no event.
            return
        yield EVENT_RETRY
        while time.monotonic() < deadline:
            try:
                await asyncio.wait_for(queue.get(), timeout=ping_s)
            except TimeoutError:
                yield EVENT_PING
            else:
                yield EVENT_MAIL
    finally:
        if queue is not None:
            hub.unsubscribe(user_id, queue)


@router.get("/events")
async def mail_events(request: Request, user: User) -> StreamingResponse:
    """Open the live event stream of the session user."""
    hub = get_hub(request)
    if not hub.has_room(user.user_id):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many mail screens are open. Close one.")
    return StreamingResponse(
        event_stream(hub, user.user_id),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


class PushSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hide_content: bool


@router.get("/push-settings")
async def get_push_settings(request: Request, user: User) -> PushSettings:
    """Return the setting "Hide sender and subject" of the caller."""
    async with get_pools(request).app.connection() as conn:
        cur = await conn.execute(
            "SELECT value FROM ops.setting WHERE key = %s", (hide_setting_key(user.user_id),)
        )
        row = await cur.fetchone()
    return PushSettings(hide_content=bool(row and row[0] is True))


@router.put("/push-settings")
async def put_push_settings(request: Request, user: User, body: PushSettings) -> PushSettings:
    """Store the setting "Hide sender and subject" of the caller."""
    async with get_pools(request).app.connection() as conn:
        await conn.execute(
            """
            INSERT INTO ops.setting (key, value, updated_by) VALUES (%s, %s, %s)
            ON CONFLICT (key) DO UPDATE
               SET value = EXCLUDED.value, updated_at = now(), updated_by = EXCLUDED.updated_by
            """,
            (hide_setting_key(user.user_id), Jsonb(body.hide_content), f"user:{user.user_id}"),
        )
    return body
