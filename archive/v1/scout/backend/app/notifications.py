"""
In-app push hub (no FCM, no third-party ntfy app required).

The Scout app holds a WebSocket to /ws/activity from a foreground service and
raises a native Android notification for every message we broadcast here. We also
persist each notification so the app can catch up on reconnect (GET /notifications
?since_id=). ntfy is still pushed best-effort as an optional secondary.

Message shapes broadcast over the socket:
  {"type":"alert","category":"campground|listing|captcha|system",
   "id":..,"title":..,"message":..,"data":{..},"created_at":..}
  {"type":"advance", ...}   # leg-relay next-stop (handled by the relay service)
"""
from __future__ import annotations

import json

from fastapi import WebSocket

from . import db
from .config import settings
from .services import ntfy


class ConnectionManager:
    def __init__(self) -> None:
        self.active: set[WebSocket] = set()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self.active.add(ws)

    def disconnect(self, ws: WebSocket) -> None:
        self.active.discard(ws)

    async def broadcast(self, payload: dict) -> None:
        dead = []
        for ws in list(self.active):
            try:
                await ws.send_json(payload)
            except Exception:  # noqa: BLE001
                dead.append(ws)
        for ws in dead:
            self.disconnect(ws)


manager = ConnectionManager()


async def notify(category: str, title: str, message: str, *,
                 data: dict | None = None, ntfy_topic: str | None = None,
                 also_ntfy: bool = True) -> dict:
    """Persist + broadcast a notification to all connected apps. Best-effort ntfy."""
    payload = {"type": "alert", "category": category, "title": title,
               "message": message, "data": data or {}}
    try:
        if db.is_up():
            async with db.pool().acquire() as conn:
                row = await conn.fetchrow(
                    """INSERT INTO notifications (category, title, message, data)
                       VALUES ($1,$2,$3,$4::jsonb) RETURNING id, created_at""",
                    category, title, message, json.dumps(data or {}))
                payload["id"] = row["id"]
                payload["created_at"] = row["created_at"].isoformat()
    except Exception as exc:  # noqa: BLE001
        print(f"[notify] persist failed (non-fatal): {exc}")
    await manager.broadcast(payload)
    if also_ntfy:
        await ntfy.push(ntfy_topic or settings.ntfy_topic_alerts, title, message,
                        extra=data)
    return payload


async def recent(since_id: int = 0, limit: int = 50) -> list[dict]:
    if not db.is_up():
        return []
    async with db.pool().acquire() as conn:
        rows = await conn.fetch(
            """SELECT id, category, title, message, data, created_at
               FROM notifications WHERE id > $1 ORDER BY id DESC LIMIT $2""",
            since_id, limit)
    out = []
    for r in rows:
        d = dict(r)
        # asyncpg returns JSONB as a str; return it as a real object so replayed
        # alerts match the live-socket shape (e.g. captcha data.novnc_url).
        if isinstance(d.get("data"), str):
            try:
                d["data"] = json.loads(d["data"])
            except ValueError:
                d["data"] = {}
        out.append(d)
    return out
