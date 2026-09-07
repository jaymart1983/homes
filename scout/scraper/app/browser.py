"""
Single shared stealth-browser session (Patchright/Chromium, headful on Xvfb).

One persistent context keeps cookies/fingerprint stable across scrapes (and lets a
solved CAPTCHA token carry forward). Jobs are serialized with a lock so the relay
only ever has to deal with one challenge at a time.
"""
from __future__ import annotations

import os

import asyncio
import random

from patchright.async_api import async_playwright

from .config import cfg

_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
       "Chrome/124.0.0.0 Safari/537.36")


# Viewport tracks the Xvfb screen (see entrypoint.sh). Portrait + narrow so the
# CAPTCHA fills a phone screen under noVNC's scale-to-fit; still desktop-width.
_VW = int(os.environ.get("SCRAPER_VIEW_W", "900"))
_VH = int(os.environ.get("SCRAPER_VIEW_H", "1160"))


class Browser:
    def __init__(self) -> None:
        self._pw = None
        self._ctx = None
        self._page = None
        self.lock = asyncio.Lock()

    async def start(self) -> None:
        if self._ctx:
            return
        self._pw = await async_playwright().start()
        # Persistent context = real profile on disk (cookies survive restarts).
        self._ctx = await self._pw.chromium.launch_persistent_context(
            user_data_dir="/tmp/scout-profile",  # nosec B108 - deliberate ephemeral profile in the container
            headless=False,                      # headful so noVNC mirrors it
            channel="chromium",
            viewport={"width": _VW, "height": _VH},
            user_agent=_UA,
            locale="en-US",
            timezone_id="America/Boise",
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
        )
        self._page = self._ctx.pages[0] if self._ctx.pages else await self._ctx.new_page()

    async def page(self):
        await self.start()
        return self._page

    async def human_pause(self) -> None:
        await asyncio.sleep(random.uniform(cfg.min_delay, cfg.max_delay))

    async def stop(self) -> None:
        try:
            if self._ctx:
                await self._ctx.close()
            if self._pw:
                await self._pw.stop()
        finally:
            self._ctx = self._page = self._pw = None


browser = Browser()
