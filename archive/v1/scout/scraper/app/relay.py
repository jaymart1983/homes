"""
CAPTCHA relay state + helper. When a site challenges the scraper, we:
  1. flip relay state to pending (the Web UI shows a "solve it" banner + noVNC),
  2. push an ntfy notification whose tap opens the live browser (noVNC) on the phone,
  3. poll the page until the challenge clears (you solved it) or we time out,
  4. resume the scrape.

Solving the Press-&-Hold happens in the SAME headful browser session that is
being fingerprinted — that's why the relay mirrors that exact browser rather than
opening a fresh one.
"""
from __future__ import annotations

import asyncio
import time

import httpx

from .config import cfg


class Relay:
    def __init__(self) -> None:
        self.pending = False
        self.site = ""
        self.message = ""
        self.since = 0.0

    def status(self) -> dict:
        return {
            "pending": self.pending,
            "site": self.site,
            "message": self.message,
            "novnc_url": cfg.novnc_public_url,
            "waiting_s": round(time.time() - self.since, 1) if self.pending else 0,
        }

    async def _alert(self, title: str, message: str) -> None:
        # Primary: push through the app via the backend notifications hub.
        try:
            async with httpx.AsyncClient(timeout=5.0) as c:
                await c.post(f"{cfg.backend_url}/notify", json={
                    "category": "captcha", "title": title, "message": message,
                    "data": {"novnc_url": cfg.novnc_public_url, "site": self.site}},
                    headers=cfg.auth_headers())
        except Exception as exc:  # noqa: BLE001
            print(f"[relay] backend notify failed (non-fatal): {exc}")
        # Secondary (optional): ntfy, if you ever subscribe.
        try:
            async with httpx.AsyncClient(timeout=5.0) as c:
                await c.post(f"{cfg.ntfy_base_url}/{cfg.ntfy_topic}",
                             content=message.encode(),
                             headers={"Title": title, "Tags": "warning,robot",
                                      "Click": cfg.novnc_public_url, "Priority": "high"})
        except Exception:  # noqa: BLE001
            pass

    async def wait_until_solved(self, site: str, is_blocked) -> bool:
        """is_blocked() -> awaitable bool. Returns True if cleared, False if timed out."""
        self.pending, self.site, self.since = True, site, time.time()
        self.message = f"{site}: solve the challenge to continue"
        await self._alert("Scout — CAPTCHA", f"{site} challenged the scraper. Tap to solve.")
        try:
            deadline = time.time() + cfg.captcha_wait_s
            while time.time() < deadline:
                await asyncio.sleep(3)
                try:
                    if not await is_blocked():
                        return True
                except Exception:  # noqa: BLE001
                    pass
            return False
        finally:
            self.pending = False
            self.message = ""


relay = Relay()
