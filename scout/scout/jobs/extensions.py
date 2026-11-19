"""Optional worker tasks and maintenance ticks of the AiR rebuild (AIR-PLAN section 3.1).

Each stream adds its module to TASK_MODULES once, in this file. A module that does not exist yet is skipped.
A module can have:
- register_tasks(bp): called from scout.jobs.tasks.build_blueprint.
- async tick(pool, app, egress): called in each maintenance step of the worker (scout.jobs.runtime).
"""

from __future__ import annotations

import importlib
import importlib.util
from collections.abc import Awaitable, Callable, Iterable
from types import ModuleType
from typing import Any

TASK_MODULES: tuple[str, ...] = (
    "scout.notify.jobs",
    "scout.air.jobs",
    "scout.jobs.place_photos",
    "scout.jobs.place_lookups",
    "scout.jobs.mortgage_rates",
)


def _exists(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except ModuleNotFoundError:
        return False


def load_modules(names: Iterable[str] = TASK_MODULES) -> list[ModuleType]:
    """Import each module that exists. A module that is missing is skipped."""
    return [importlib.import_module(name) for name in names if _exists(name)]


def register_extension_tasks(bp: Any, names: Iterable[str] = TASK_MODULES) -> None:
    """Call register_tasks(bp) of each module that has it."""
    for module in load_modules(names):
        register = getattr(module, "register_tasks", None)
        if register is not None:
            register(bp)


Tick = Callable[..., Awaitable[object]]


def extension_ticks(names: Iterable[str] = TASK_MODULES) -> list[tuple[str, Tick]]:
    """Return (name, tick) for each module that has an async tick(pool, app, egress)."""
    ticks: list[tuple[str, Tick]] = []
    for module in load_modules(names):
        tick = getattr(module, "tick", None)
        if tick is not None:
            ticks.append((module.__name__, tick))
    return ticks
