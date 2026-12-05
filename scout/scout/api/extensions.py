"""Optional API routers of the AiR rebuild (AIR-PLAN section 3.1).

Each stream adds its router module to ROUTER_MODULES once, in this file. A module that does not exist yet is
skipped, so the streams can merge in any order. A module can have an async function shutdown(app). The
lifespan of the app awaits it before the pools close (for example to end server-sent event streams).
"""

from __future__ import annotations

import importlib
import importlib.util
import logging
from collections.abc import Iterable
from types import ModuleType

from fastapi import FastAPI

log = logging.getLogger(__name__)

ROUTER_MODULES: tuple[str, ...] = (
    "scout.api.saved_areas",
    "scout.api.files",
    "scout.api.notifications",
    "scout.api.air",
    "scout.api.place_photos",
    "scout.api.prefs",
    "scout.api.mortgage",
)

_STATE_KEY = "extension_modules"


def _exists(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except ModuleNotFoundError:
        return False


def load_modules(names: Iterable[str] = ROUTER_MODULES) -> list[ModuleType]:
    """Import each module that exists. A module that is missing is skipped."""
    return [importlib.import_module(name) for name in names if _exists(name)]


def include_extensions(app: FastAPI, names: Iterable[str] = ROUTER_MODULES) -> list[ModuleType]:
    """Include the router of each module that exists. Return the included modules."""
    modules = load_modules(names)
    for module in modules:
        app.include_router(module.router)
    setattr(app.state, _STATE_KEY, modules)
    return modules


async def shutdown_extensions(app: FastAPI) -> None:
    """Await shutdown(app) of each included module that has one. A failure is logged."""
    for module in getattr(app.state, _STATE_KEY, None) or ():
        shutdown = getattr(module, "shutdown", None)
        if shutdown is None:
            continue
        try:
            await shutdown(app)
        except Exception:  # noqa: BLE001 - one failed shutdown must not stop the others.
            log.exception("The shutdown of %s failed.", module.__name__)
