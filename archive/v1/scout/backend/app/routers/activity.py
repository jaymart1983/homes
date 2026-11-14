"""
Activity + leg-relay control.

  - WS /ws/activity        live activity feed for the Web UI / phone app
  - POST /relay/arrived    app reports arrival at a stop; server advances the
                           itinerary and emits an AdvanceEvent (the "next stop"
                           that becomes the basic Android Auto advance notification)
  - POST /notify/test-advance  emit a fake advance event so the AA notification can
                           be exercised without an actual drive

The AdvanceEvent is delivered two ways:
  1. over the websocket (phone app, when foreground), and
  2. via ntfy (self-hosted push over Tailscale) so the Android app can raise a
     CarAppExtender notification that surfaces on the Android Auto screen.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel

from .. import itinerary_store
from ..config import settings
from ..db import is_up, pool
from ..models import AdvanceEvent, LatLng, RouteStop
from ..notifications import manager, notify, recent
from ..permissions import need, need_any
from ..services import ntfy

router = APIRouter(tags=["activity"])


@router.websocket("/ws/activity")
async def ws_activity(ws: WebSocket) -> None:
    await manager.connect(ws)
    try:
        await ws.send_json({"type": "hello", "msg": "activity stream connected"})
        while True:
            # Clients may send pings; we just keep the socket open.
            await ws.receive_text()
    except WebSocketDisconnect:
        manager.disconnect(ws)


async def _advance_event(conn, itinerary_id: str) -> AdvanceEvent:
    it = await itinerary_store.get(conn, itinerary_id)
    if it is None:
        raise HTTPException(404, "unknown itinerary")
    completed = await itinerary_store.completed(conn, itinerary_id)
    nxt: RouteStop | None = None
    for stop in it.stops:
        if stop.id not in completed:
            nxt = stop
            break
    if nxt is not None:
        msg = f"Next: {nxt.address or f'{nxt.lat:.4f},{nxt.lng:.4f}'}"
    else:
        msg = "Last house done — heading to final destination."
    return AdvanceEvent(
        itinerary_id=itinerary_id,
        next_stop=nxt,
        completed_ids=sorted(completed),
        final_destination=it.destination,
        message=msg,
    )


class ArrivedBody(BaseModel):
    itinerary_id: str
    stop_id: str


@router.post("/relay/arrived", dependencies=[need("route:view")], response_model=AdvanceEvent)
async def relay_arrived(body: ArrivedBody) -> AdvanceEvent:
    """App reports it reached `stop_id`; server advances and emits the next leg."""
    if not is_up():
        raise HTTPException(503, "database unavailable")
    async with pool().acquire() as conn:
        if not await itinerary_store.exists(conn, body.itinerary_id):
            raise HTTPException(404, "unknown itinerary")
        await itinerary_store.mark_arrived(conn, body.itinerary_id, body.stop_id)
        event = await _advance_event(conn, body.itinerary_id)

    payload = {"type": "advance", **event.model_dump()}
    await manager.broadcast(payload)
    nxt = event.next_stop
    await ntfy.push(
        settings.ntfy_topic_advance,
        title="Scout — next stop",
        message=event.message,
        tags=["round_pushpin"],
        extra={
            "itinerary_id": event.itinerary_id,
            "next": None if nxt is None else {"id": nxt.id, "lat": nxt.lat, "lng": nxt.lng},
            "final": {"lat": event.final_destination.lat, "lng": event.final_destination.lng},
        },
    )
    return event


class TestAdvanceBody(BaseModel):
    itinerary_id: str | None = None
    lat: float = 43.6150
    lng: float = -116.2023
    label: str = "123 Test Ave"


@router.post("/notify/test-advance", dependencies=[need("settings:edit")])
async def test_advance(body: TestAdvanceBody) -> dict:
    """
    Emit a synthetic advance event so the Android Auto advance notification can be
    tested end-to-end without a real drive. Pushes to ntfy + websocket.
    """
    stop = RouteStop(id="test", seq=1, lat=body.lat, lng=body.lng, score=1.0,
                     detour_m=0.0, address=body.label)
    event = AdvanceEvent(
        itinerary_id=body.itinerary_id or "test",
        next_stop=stop, completed_ids=[],
        final_destination=LatLng(lat=body.lat, lng=body.lng),
        message=f"Next: {body.label}",
    )
    await manager.broadcast({"type": "advance", **event.model_dump()})
    await notify("system", "Scout — next stop (test)", event.message,
                 data={"next": {"id": "test", "lat": body.lat, "lng": body.lng}})
    return {"emitted": True, "event": event.model_dump()}


@router.get("/notifications")
async def list_notifications(since_id: int = 0, limit: int = 50):
    """App catch-up on (re)connect: notifications newer than since_id."""
    return await recent(since_id, limit)


# --- temporary PushService diagnostics: the app reports its socket lifecycle here
# so we can see server-side whether the background service connects + receives. ---
_PUSH_DEBUG: list[dict] = []


class PushDebugBody(BaseModel):
    event: str            # ws_open | ws_msg | posted | post_error | ws_close
    detail: str = ""


@router.post("/push-debug")
async def push_debug(body: PushDebugBody) -> dict:
    import datetime as _dt
    _PUSH_DEBUG.append({"event": body.event, "detail": body.detail,
                        "at": _dt.datetime.now(_dt.timezone.utc).isoformat()})
    del _PUSH_DEBUG[:-100]
    print(f"[push-debug] {body.event}: {body.detail}")
    return {"ok": True}


@router.get("/push-debug")
async def push_debug_list() -> list:
    return _PUSH_DEBUG[-40:]


class NotifyBody(BaseModel):
    category: str = "system"
    title: str
    message: str = ""
    data: dict = {}


@router.post("/notify", dependencies=[need_any("queue:run", "settings:edit")])
async def post_notify(body: NotifyBody) -> dict:
    """Internal: other services (e.g. the scraper's CAPTCHA relay) push here."""
    return await notify(body.category, body.title, body.message, data=body.data)
