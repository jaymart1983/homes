"""The AiR API (AIR-PLAN 3.5).

Routes:
- GET  /api/air/thread?file_id=                 The main thread of the user, or the thread of a File.
- POST /api/air/threads/{id}/messages           Send a message. 202 {message, reply_id}. 402 at the cap.
- GET  /api/air/threads/{id}/messages?after=    Poll fallback.
- GET  /api/air/threads/{id}/events             Server-sent events (Last-Event-ID replay).
- POST /api/air/threads/{id}/clear              New model context. The history stays visible.
- POST /api/air/threads/{id}/stop               Stop the reply in progress. {messages: the stopped replies}.
- POST /api/air/threads/{id}/revert             Hide the last exchange. {hidden: [ids], text}.
- GET  /api/air/runs/{id}, POST /api/air/runs/{id}/cancel
- GET  /api/air/spend

Rules:
- Each route needs the full session of a person (role admin or member). A change needs the CSRF token.
- A main thread is private to its owner (decision D6). Another user gets 404. A File thread is shared.
- At the cap the user message is stored, the reply gets the state cap_reached and the route answers 402.
- The stream holds no pool connection. One listener connection of the app listens on scout_air.
  A NOTIFY payload gives one event id. The app reads the row and checks the thread.
- A comment line goes out every 25 seconds. The stream checks the session at each heartbeat.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import logging
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Annotated, Any

import psycopg
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.responses import StreamingResponse

from scout.ai import budget
from scout.air import events, spend, store
from scout.api.db import conninfo
from scout.api.output_filter import scrub
from scout.auth.deps import check_change, get_pools, require_user
from scout.auth.sessions import SessionInfo

log = logging.getLogger("scout.api.air")

PERSON_ROLES = ("admin", "member")
HEARTBEAT_S = 25.0
QUEUE_MAX = 256
MAX_STREAMS_PER_USER = 8
LISTEN_WAIT_S = 5.0
RETRY_MS = 3000


async def require_person(session: Annotated[SessionInfo, Depends(require_user)]) -> SessionInfo:
    """Return the session of a person. An agent user cannot use AiR."""
    if session.role not in PERSON_ROLES:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only the two persons can use AiR.")
    return session


router = APIRouter(
    prefix="/api/air", tags=["air"], dependencies=[Depends(require_person), Depends(check_change)]
)
Person = Annotated[SessionInfo, Depends(require_person)]


class MessageIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    text: Annotated[str, Field(min_length=1, max_length=store.MAX_TEXT)]
    scope: dict[str, Any] | None = None
    client_id: uuid.UUID


def _http(exc: store.AirError) -> HTTPException:
    return HTTPException(exc.status, exc.message, headers={"X-Scout-Error": exc.code})


async def _check_file_thread_access(conn: psycopg.AsyncConnection, file_id: int, user_id: int) -> None:
    from scout.core import files, sharing

    row = await files.get_file(conn, file_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "The File does not exist.")
    owner_id = row.get("owner_user_id")
    if owner_id is not None:
        access = await sharing.check_item_access(
            conn,
            user_id=user_id,
            item_type="file",
            item_id=file_id,
            owner_user_id=int(owner_id),
        )
        if access is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "The File does not exist.")


async def _thread(conn: psycopg.AsyncConnection, thread_id: int, session: SessionInfo) -> dict[str, Any]:
    thread = await store.get_thread(conn, thread_id)
    if thread is None or not store.can_view(thread, session.user_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"The thread {thread_id} does not exist.")
    if thread.get("file_id") is not None:
        await _check_file_thread_access(conn, int(thread["file_id"]), session.user_id)
    return thread


@router.get("/thread")
async def get_thread(
    request: Request, session: Person, file_id: Annotated[int | None, Query(ge=1)] = None
) -> dict[str, Any]:
    async with get_pools(request).app.connection() as conn:
        if file_id is not None:
            await _check_file_thread_access(conn, file_id, session.user_id)
        try:
            async with conn.transaction():
                thread = await store.thread_for(conn, user_id=session.user_id, file_id=file_id)
        except store.AirError as exc:
            raise _http(exc) from None
        messages = await events.load_messages(conn, int(thread["id"]))
        runs = await events.load_runs(conn, int(thread["id"]))
        state = await spend.cap_state(conn)
    return {"thread": store.thread_view(thread), "messages": messages, "runs": runs, "spend": state.as_json()}


@router.post("/threads/{thread_id}/messages", status_code=status.HTTP_202_ACCEPTED)
async def post_message(request: Request, session: Person, thread_id: int, body: MessageIn) -> Any:
    async with get_pools(request).app.connection() as conn:
        thread = await _thread(conn, thread_id, session)
        state = await spend.cap_state(conn)
        cap_body = spend.cap_text(state) if state.paused else None
        try:
            async with conn.transaction():
                result = await store.post_message(
                    conn,
                    thread,
                    user_id=session.user_id,
                    author_name=session.display_name,
                    text=body.text,
                    scope_raw=body.scope,
                    client_id=body.client_id,
                    cap_body=cap_body,
                )
        except store.AirError as exc:
            raise _http(exc) from None
        except psycopg.errors.UniqueViolation:
            # A second send with the same client_id at the same time. Return the first message.
            found = await store.find_by_client_id(conn, thread_id, body.client_id)
            if found is None:
                raise
            result = {**found, "created": False}
    out = {"message": result["message"], "reply_id": result["reply_id"]}
    if cap_body is not None and result["created"]:
        return JSONResponse(
            scrub({"error": "cap_reached", "spend": state.as_json(), **out}),
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
        )
    return out


@router.get("/threads/{thread_id}/messages")
async def list_messages(
    request: Request, session: Person, thread_id: int, after: Annotated[int, Query(ge=0)] = 0
) -> dict[str, Any]:
    async with get_pools(request).app.connection() as conn:
        await _thread(conn, thread_id, session)
        return {"messages": await events.load_messages(conn, thread_id, after=after)}


@router.post("/threads/{thread_id}/clear", status_code=status.HTTP_204_NO_CONTENT)
async def clear_thread(request: Request, session: Person, thread_id: int) -> Response:
    async with get_pools(request).app.connection() as conn:
        await _thread(conn, thread_id, session)
        await store.clear(conn, thread_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/threads/{thread_id}/stop")
async def stop_turn(request: Request, session: Person, thread_id: int) -> dict[str, Any]:
    """Stop the AiR reply in progress. The worker ends the turn at its next write."""
    async with get_pools(request).app.connection() as conn:
        await _thread(conn, thread_id, session)
        async with conn.transaction():
            stopped = await store.stop(conn, thread_id)
    return {"messages": stopped}


@router.post("/threads/{thread_id}/revert")
async def revert_turn(request: Request, session: Person, thread_id: int) -> dict[str, Any]:
    """Undo the last exchange. The last user message and each later message leave the view and the context."""
    async with get_pools(request).app.connection() as conn:
        await _thread(conn, thread_id, session)
        async with conn.transaction():
            return await store.revert(conn, thread_id)


async def _run(conn: psycopg.AsyncConnection, run_id: int, session: SessionInfo) -> dict[str, Any]:
    run = await events.load_run(conn, run_id)
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"The run {run_id} does not exist.")
    await _thread(conn, int(run["thread_id"]), session)
    return run


@router.get("/runs/{run_id}")
async def get_run(request: Request, session: Person, run_id: int) -> dict[str, Any]:
    async with get_pools(request).app.connection() as conn:
        return {"run": await _run(conn, run_id, session)}


@router.post("/runs/{run_id}/cancel")
async def cancel_run(request: Request, session: Person, run_id: int) -> dict[str, Any]:
    async with get_pools(request).app.connection() as conn:
        await _run(conn, run_id, session)
        async with conn.transaction():
            # A queued run ends now. A running run stops after its current listing (the worker checks).
            await conn.execute(
                "UPDATE core.air_run SET state = 'cancelled', updated_at = now(),"
                " finished_at = CASE WHEN state = 'queued' THEN now() ELSE finished_at END"
                " WHERE id = %s AND state IN ('queued', 'running')",
                (run_id,),
            )
            run = await events.emit_run(conn, run_id)
    return {"run": run}


@router.get("/spend")
async def get_spend(request: Request, session: Person) -> dict[str, Any]:
    async with get_pools(request).app.connection() as conn:
        return (await spend.cap_state(conn)).as_json()


# Labels of the AI usage tracker. A feature that is not in this map counts as "Other".
_USAGE_GROUPS = {
    "air_chat": "Chat",
    "air_summary": "Chat",
    "air_research": "Research",
    "air_web": "Web search",
}


@router.get("/usage")
async def get_usage(request: Request, session: Person) -> dict[str, Any]:
    """Return the AI cost of this cycle in dollars: the total, the cost by kind, today, and each day."""
    async with get_pools(request).app.connection() as conn:
        state = await spend.cap_state(conn)
        since = dt.datetime.combine(state.period_start, dt.time(0), budget.LOCAL_TZ)
        cur = await conn.execute(
            "SELECT feature, coalesce(sum(cost_usd), 0) FROM ops.ai_usage"
            " WHERE created_at >= %s GROUP BY feature",
            (since,),
        )
        groups: dict[str, float] = {}
        for feature, usd in await cur.fetchall():
            label = _USAGE_GROUPS.get(str(feature), "Other")
            groups[label] = groups.get(label, 0.0) + float(usd)
        cur = await conn.execute(
            "SELECT (created_at AT TIME ZONE %s)::date AS day, sum(cost_usd)"
            "  FROM ops.ai_usage WHERE created_at >= %s GROUP BY day ORDER BY day",
            (str(budget.LOCAL_TZ), since),
        )
        days = [{"day": d.isoformat(), "usd": round(float(u), 2)} for d, u in await cur.fetchall()]
    today = dt.datetime.now(budget.LOCAL_TZ).date().isoformat()
    return {
        "spend": state.as_json(),
        "by_kind": [{"kind": k, "usd": round(v, 2)} for k, v in sorted(groups.items(), key=lambda g: -g[1])],
        "today_usd": next((d["usd"] for d in days if d["day"] == today), 0.0),
        "days": days,
    }


# ---------------------------------------------------------------- server-sent events


class _Close:
    """Queue item that ends a stream."""


CLOSE = _Close()


@dataclass(eq=False)
class Subscriber:
    user_id: int
    thread_id: int
    key: uuid.UUID = field(default_factory=uuid.uuid4)
    queue: asyncio.Queue[dict[str, Any] | _Close] = field(
        default_factory=lambda: asyncio.Queue(maxsize=QUEUE_MAX)
    )


class AirHub:
    """Listen on the channel scout_air. Give each event to the open streams of its thread."""

    def __init__(self, app: FastAPI) -> None:
        settings = app.state.settings
        self.pools = app.state.pools
        self._conninfo = conninfo(
            settings, settings.db_app_user, settings.db_app_password, "scout-air-events"
        )
        self._subs: dict[uuid.UUID, Subscriber] = {}
        self._task: asyncio.Task[None] | None = None
        self._listening = asyncio.Event()
        self._stopped = False

    async def ensure_listening(self) -> None:
        if self._stopped:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "The event stream is not ready.")
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._listen_loop(), name="scout-air-listen")
        try:
            await asyncio.wait_for(self._listening.wait(), LISTEN_WAIT_S)
        except TimeoutError:
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "The event stream is not ready.",
                headers={"Retry-After": "5"},
            ) from None

    async def _listen_loop(self) -> None:
        delay = 0.5
        while not self._stopped:
            try:
                async with await psycopg.AsyncConnection.connect(self._conninfo, autocommit=True) as conn:
                    await conn.execute(f"LISTEN {events.CHANNEL}")
                    self._listening.set()
                    delay = 0.5
                    async for notify in conn.notifies():
                        await self._handle(notify.payload)
            except asyncio.CancelledError:
                raise
            except (psycopg.Error, OSError) as exc:
                log.warning("The AiR event listener lost its database connection (%s).", type(exc).__name__)
            finally:
                self._listening.clear()
                # The listener can miss events now. Each client connects again and gets the replay.
                self._close_all()
            if self._stopped:
                break
            await asyncio.sleep(delay)
            delay = min(delay * 2, 15.0)

    async def _handle(self, payload: str) -> None:
        event_id = events.parse_payload(payload)
        if event_id is None or not self._subs:
            return
        try:
            async with self.pools.app.connection() as conn:
                row = await events.load_event(conn, event_id)
        except (psycopg.Error, OSError):
            self._close_all()
            return
        if row is not None:
            self.publish(row)

    def publish(self, row: dict[str, Any]) -> None:
        for sub in list(self._subs.values()):
            if sub.thread_id != row["thread_id"]:
                continue
            try:
                sub.queue.put_nowait(row)
            except asyncio.QueueFull:
                self.close(sub)

    def subscribe(self, user_id: int, thread_id: int) -> Subscriber:
        own = [s for s in self._subs.values() if s.user_id == user_id]
        for old in own[: max(0, len(own) - MAX_STREAMS_PER_USER + 1)]:
            self.close(old)
        sub = Subscriber(user_id, thread_id)
        self._subs[sub.key] = sub
        return sub

    def close(self, sub: Subscriber) -> None:
        self._subs.pop(sub.key, None)
        while not sub.queue.empty():
            sub.queue.get_nowait()
        sub.queue.put_nowait(CLOSE)

    def release(self, sub: Subscriber) -> None:
        self._subs.pop(sub.key, None)

    def _close_all(self) -> None:
        for sub in list(self._subs.values()):
            self.close(sub)

    async def session_ok(self, session_id: int, user_id: int) -> bool:
        async with self.pools.app.connection() as conn:
            cur = await conn.execute(
                "SELECT 1 FROM auth.session s JOIN auth.app_user u ON u.id = s.user_id"
                " WHERE s.id = %s AND s.user_id = %s AND s.revoked_at IS NULL AND s.expires_at > now()"
                "   AND s.mfa_passed_at IS NOT NULL AND u.disabled_at IS NULL AND u.role IN ('admin', "
                "'member')",
                (session_id, user_id),
            )
            return await cur.fetchone() is not None

    async def stop(self) -> None:
        self._stopped = True
        self._close_all()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task


def _hub(app: FastAPI) -> AirHub:
    hub: AirHub | None = getattr(app.state, "air_hub", None)
    if hub is None:
        if getattr(app.state, "pools", None) is None:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "The app did not start.")
        hub = AirHub(app)
        app.state.air_hub = hub
    return hub


async def shutdown(app: FastAPI) -> None:
    """Stop the event hub. The lifespan of the app awaits this before the pools close."""
    hub: AirHub | None = getattr(app.state, "air_hub", None)
    if hub is not None:
        app.state.air_hub = None
        await hub.stop()


def render(row: dict[str, Any]) -> bytes:
    return events.sse_frame(row["kind"], scrub(row["payload"]), int(row["id"]))


async def _stream(hub: AirHub, sub: Subscriber, session_id: int, last_id: int | None) -> AsyncIterator[bytes]:
    try:
        yield f"retry: {RETRY_MS}\n\n".encode()
        async with hub.pools.app.connection() as conn:
            if last_id is None:
                cur = await conn.execute("SELECT coalesce(max(id), 0) FROM ops.air_event")
                row = await cur.fetchone()
                missed: list[dict[str, Any]] | None = []
                base: int | None = int(row[0]) if row else 0
            else:
                missed, base = await events.replay(conn, sub.thread_id, last_id), None
        if missed is None:
            # Too many events are missing. The client loads the thread again.
            yield events.sse_frame("resync", {"thread_id": sub.thread_id})
            return
        yield events.sse_frame("ready", {"thread_id": sub.thread_id, "replayed": len(missed)}, base)
        for row in missed:
            yield render(row)
        next_beat = time.monotonic() + HEARTBEAT_S
        while True:
            item: dict[str, Any] | _Close | None = None
            wait = next_beat - time.monotonic()
            if wait > 0:
                with contextlib.suppress(TimeoutError):
                    item = await asyncio.wait_for(sub.queue.get(), wait)
            if item is None:
                if not await hub.session_ok(session_id, sub.user_id):
                    return
                yield b": ping\n\n"
                next_beat = time.monotonic() + HEARTBEAT_S
            elif isinstance(item, _Close):
                return
            else:
                yield render(item)
    except (psycopg.Error, OSError) as exc:
        log.warning("An AiR event stream ends after a database error (%s).", type(exc).__name__)
    finally:
        hub.release(sub)


@router.get("/threads/{thread_id}/events")
async def event_stream(
    request: Request,
    session: Person,
    thread_id: int,
    last_event_id: Annotated[int | None, Query(ge=0, lt=10**18)] = None,
) -> StreamingResponse:
    async with get_pools(request).app.connection() as conn:
        await _thread(conn, thread_id, session)
    header = request.headers.get("last-event-id")
    last = events.parse_last_event_id(header) if header is not None else last_event_id
    hub = _hub(request.app)
    await hub.ensure_listening()
    sub = hub.subscribe(session.user_id, thread_id)
    return StreamingResponse(
        _stream(hub, sub, session.id, last),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no"},
    )
