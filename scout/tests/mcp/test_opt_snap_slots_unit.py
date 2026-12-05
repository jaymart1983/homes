"""OPT-SNAP: the limit of two parallel snapshots holds when a request is cancelled.

A draw runs in a worker thread. A cancelled request cannot stop that thread.
Thus the thread, not the request, gives the slot back.
"""

from __future__ import annotations

import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from scout.mcp.tools import map_snapshot
from scout.mcp.tools.base import ToolInputError

WAIT_S = 5.0


def free_slots() -> int:
    """Count the free slots. The function leaves the count as it was."""
    held = 0
    while map_snapshot._slots.acquire(blocking=False):
        held += 1
    for _ in range(held):
        map_snapshot._slots.release()
    return held


def wait_for_free_slots(count: int) -> None:
    deadline = time.monotonic() + WAIT_S
    while free_slots() != count and time.monotonic() < deadline:
        time.sleep(0.01)
    assert free_slots() == count


async def draw() -> bytes:
    return await map_snapshot._draw_limited(Path("unused"), None, [])  # type: ignore[arg-type]


async def busy_code() -> str:
    with pytest.raises(ToolInputError) as info:
        await draw()
    return info.value.code


def test_cancelled_call_keeps_its_slot_while_the_thread_runs(monkeypatch) -> None:
    started = threading.Semaphore(0)
    stop = threading.Event()

    def slow_draw(*_args: Any) -> bytes:
        started.release()
        assert stop.wait(WAIT_S)
        return b"png"

    monkeypatch.setattr(map_snapshot, "_draw", slow_draw)

    async def scenario() -> None:
        tasks = [asyncio.create_task(draw()) for _ in range(map_snapshot.MAX_PARALLEL)]
        for _ in tasks:
            assert await asyncio.to_thread(started.acquire, True, WAIT_S)
        assert await busy_code() == "busy"
        # The client disconnects. The two worker threads continue.
        for task in tasks:
            task.cancel()
        assert all(
            isinstance(r, asyncio.CancelledError)
            for r in await asyncio.gather(*tasks, return_exceptions=True)
        )
        assert free_slots() == 0
        assert await busy_code() == "busy"
        stop.set()
        await asyncio.to_thread(wait_for_free_slots, map_snapshot.MAX_PARALLEL)
        assert await draw() == b"png"

    try:
        asyncio.run(scenario())
    finally:
        stop.set()
    wait_for_free_slots(map_snapshot.MAX_PARALLEL)


def test_call_cancelled_before_the_thread_starts_frees_its_slot(monkeypatch) -> None:
    calls: list[int] = []
    monkeypatch.setattr(map_snapshot, "_draw", lambda *_args: calls.append(1) or b"png")
    block = threading.Event()
    executor = ThreadPoolExecutor(max_workers=1)

    async def scenario() -> None:
        loop = asyncio.get_running_loop()
        loop.set_default_executor(executor)
        # One job fills the only worker thread. Thus the draw waits in the queue.
        blocker = loop.run_in_executor(None, block.wait, WAIT_S)
        task = asyncio.create_task(draw())
        await asyncio.sleep(0.05)
        assert free_slots() == map_snapshot.MAX_PARALLEL - 1
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert free_slots() == map_snapshot.MAX_PARALLEL
        block.set()
        await blocker

    try:
        asyncio.run(scenario())
    finally:
        block.set()
        executor.shutdown(wait=True)
    assert calls == []
    assert free_slots() == map_snapshot.MAX_PARALLEL


def test_draw_error_frees_the_slot(monkeypatch) -> None:
    def bad_draw(*_args: Any) -> bytes:
        raise map_snapshot.render.RenderError("too large")

    monkeypatch.setattr(map_snapshot, "_draw", bad_draw)

    async def scenario() -> None:
        with pytest.raises(map_snapshot.render.RenderError):
            await draw()

    asyncio.run(scenario())
    assert free_slots() == map_snapshot.MAX_PARALLEL
