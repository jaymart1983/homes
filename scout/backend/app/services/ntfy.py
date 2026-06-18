"""
Shared ntfy push (self-hosted, no FCM). Best-effort: a push failure never fails
the calling request. Used by the leg-relay advance, campground alerts, and
new-listing alerts.
"""
from __future__ import annotations

import json

import httpx

from ..config import settings


async def push(topic: str, title: str, message: str,
               *, extra: dict | None = None, tags: list[str] | None = None,
               click: str | None = None) -> bool:
    """POST a message to an ntfy topic. Returns True on success, never raises."""
    url = f"{settings.ntfy_base_url}/{topic}"
    headers = {"Title": title}
    if tags:
        headers["Tags"] = ",".join(tags)
    if click:
        headers["Click"] = click
    if extra:
        headers["X-Scout-Data"] = json.dumps(extra)
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            r = await client.post(url, content=message.encode("utf-8"), headers=headers)
            return r.is_success
    except Exception as exc:  # noqa: BLE001
        print(f"[ntfy] push failed (non-fatal): {exc}")
        return False
