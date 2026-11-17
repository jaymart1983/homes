"""Unit tests of the extension hooks of the AiR rebuild (AIR-PLAN section 3.1). No database."""

from __future__ import annotations

import asyncio
import sys
import types

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from scout.api import extensions as api_ext
from scout.jobs import extensions as job_ext


@pytest.fixture
def fake_module(monkeypatch: pytest.MonkeyPatch) -> types.ModuleType:
    """A module scout_test_ext_mod with a router, a shutdown, register_tasks and tick."""
    mod = types.ModuleType("scout_test_ext_mod")
    router = APIRouter()

    @router.get("/api/test-ext")
    async def ping() -> dict[str, bool]:
        return {"ok": True}

    calls: list[str] = []

    async def shutdown(app: FastAPI) -> None:
        calls.append("shutdown")

    def register_tasks(bp: object) -> None:
        calls.append("register")

    async def tick(pool: object, app: object, egress: object) -> None:
        calls.append("tick")

    mod.router = router  # type: ignore[attr-defined]
    mod.shutdown = shutdown  # type: ignore[attr-defined]
    mod.register_tasks = register_tasks  # type: ignore[attr-defined]
    mod.tick = tick  # type: ignore[attr-defined]
    mod.calls = calls  # type: ignore[attr-defined]
    mod.__spec__ = types.SimpleNamespace(name="scout_test_ext_mod")  # type: ignore[assignment]
    monkeypatch.setitem(sys.modules, "scout_test_ext_mod", mod)
    return mod


def test_missing_modules_are_skipped() -> None:
    app = FastAPI()
    included = api_ext.include_extensions(app, ("scout.no_such_module_xyz", "scout.no_such_pkg.sub"))
    assert included == []
    assert job_ext.load_modules(("scout.no_such_pkg.jobs",)) == []
    assert job_ext.extension_ticks(("scout.no_such_pkg.jobs",)) == []


def test_default_lists_do_not_fail() -> None:
    # The modules of the streams may not exist yet. Loading the default lists must not raise.
    api_ext.load_modules()
    job_ext.load_modules()


def test_present_module_is_included(fake_module: types.ModuleType) -> None:
    app = FastAPI()
    included = api_ext.include_extensions(app, ("scout.no_such_module_xyz", "scout_test_ext_mod"))
    assert included == [fake_module]
    with TestClient(app) as client:
        assert client.get("/api/test-ext").json() == {"ok": True}


def test_shutdown_is_awaited(fake_module: types.ModuleType) -> None:
    app = FastAPI()
    api_ext.include_extensions(app, ("scout_test_ext_mod",))
    asyncio.run(api_ext.shutdown_extensions(app))
    assert fake_module.calls == ["shutdown"]  # type: ignore[attr-defined]


def test_tasks_and_ticks(fake_module: types.ModuleType) -> None:
    job_ext.register_extension_tasks(object(), ("scout_test_ext_mod",))
    ticks = job_ext.extension_ticks(("scout_test_ext_mod",))
    assert [name for name, _ in ticks] == ["scout_test_ext_mod"]
    asyncio.run(ticks[0][1](None, None, None))
    assert fake_module.calls == ["register", "tick"]  # type: ignore[attr-defined]
