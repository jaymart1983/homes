"""
Single shared stealth-browser session (Patchright/Chromium, headful on Xvfb).

One persistent context keeps cookies/fingerprint stable across scrapes (and lets a
solved CAPTCHA token carry forward). Jobs are serialized with a lock so the relay
only ever has to deal with one challenge at a time.

Memory: Chromium in one never-closed tab grows without bound — every Redfin page
spawns extra out-of-process iframes (ads/trackers) and the site's JS keeps running
between jobs. So the browser is recycled: closed after IDLE_CLOSE_S with no work,
after RECYCLE_JOBS jobs, or once it passes MAX_MB. The profile lives on disk, so
cookies (and a solved CAPTCHA) survive a recycle.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import random
import time

from patchright.async_api import async_playwright

from .config import cfg

_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
       "Chrome/124.0.0.0 Safari/537.36")


# Viewport tracks the Xvfb screen (see entrypoint.sh). Portrait + narrow so the
# CAPTCHA fills a phone screen under noVNC's scale-to-fit; still desktop-width.
_VW = int(os.environ.get("SCRAPER_VIEW_W", "900"))
_VH = int(os.environ.get("SCRAPER_VIEW_H", "1160"))

IDLE_CLOSE_S = int(os.environ.get("SCRAPER_IDLE_CLOSE_S", "600"))   # close after 10 min idle
RECYCLE_JOBS = int(os.environ.get("SCRAPER_RECYCLE_JOBS", "40"))    # fresh browser every N jobs
MAX_MB = int(os.environ.get("SCRAPER_MAX_MB", "1500"))              # ...or once it's this big


def chromium_mb() -> int:
    """Proportional set size of all Chromium processes (PSS counts shared pages once)."""
    total = 0
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                if b"chrom" not in f.read(200):
                    continue
            with open(f"/proc/{pid}/smaps_rollup") as f:
                for line in f:
                    if line.startswith("Pss:"):
                        total += int(line.split()[1])
                        break
        except OSError:
            continue
    return total // 1024


class Browser:
    def __init__(self) -> None:
        self._pw = None
        self._ctx = None
        self._page = None
        self.lock = asyncio.Lock()
        self.jobs = 0              # jobs run on the current browser instance
        self.last_used = 0.0
        self.launched_at = 0.0
        self.recycles = 0
        self._janitor = None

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
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox",
                  "--disk-cache-size=104857600"],   # 100 MB cache cap (the profile is on disk)
        )
        # If Chromium crashes, drop our handles so the next job relaunches instead of
        # failing every request against a dead context.
        self._ctx.on("close", lambda *_: self._forget())
        self._page = self._ctx.pages[0] if self._ctx.pages else await self._ctx.new_page()
        self.jobs, self.launched_at = 0, time.time()
        if self._janitor is None or self._janitor.done():
            self._janitor = asyncio.create_task(self._janitor_loop())

    def _forget(self) -> None:
        self._ctx = self._page = None

    async def page(self):
        await self.start()
        if self._page is None or self._page.is_closed():
            self._page = await self._ctx.new_page()
        return self._page

    @contextlib.asynccontextmanager
    async def job(self):
        """Exclusive use of the browser for one job: `async with browser.job() as page:`.
        Afterwards, recycle the browser if it has done enough work or grown too big."""
        async with self.lock:
            try:
                yield await self.page()
            finally:
                self.jobs += 1
                self.last_used = time.time()
                if self._ctx and (self.jobs >= RECYCLE_JOBS or chromium_mb() > MAX_MB):
                    await self._recycle(f"after {self.jobs} jobs")

    async def _recycle(self, why: str) -> None:
        mb = chromium_mb()
        await self.stop()
        self.recycles += 1
        print(f"[browser] closed ({why}; was {mb} MB)", flush=True)

    async def _janitor_loop(self) -> None:
        """Close the browser once it's been idle a while — between scrape bursts it
        otherwise sits on a live site, holding hundreds of MB for nothing."""
        while True:
            await asyncio.sleep(30)
            if not self._ctx or self.lock.locked():
                continue
            idle = time.time() - max(self.last_used, self.launched_at)
            if idle >= IDLE_CLOSE_S:
                async with self.lock:
                    if self._ctx:
                        await self._recycle(f"idle {int(idle)}s")

    def stats(self) -> dict:
        return {"running": bool(self._ctx), "chromium_mb": chromium_mb() if self._ctx else 0,
                "jobs_this_instance": self.jobs, "recycles": self.recycles,
                "idle_s": round(time.time() - self.last_used) if self.last_used else None,
                "limits": {"idle_close_s": IDLE_CLOSE_S, "recycle_jobs": RECYCLE_JOBS, "max_mb": MAX_MB}}

    async def human_pause(self) -> None:
        await asyncio.sleep(random.uniform(cfg.min_delay, cfg.max_delay))

    async def stop(self) -> None:
        try:
            if self._ctx:
                await self._ctx.close()
        except Exception:  # noqa: BLE001 - already dead is fine
            pass
        try:
            if self._pw:
                await self._pw.stop()
        finally:
            self._ctx = self._page = self._pw = None


browser = Browser()
