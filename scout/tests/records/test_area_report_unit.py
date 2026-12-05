"""Unit tests of the area report job core (work package AI-4). No database and no network.

Acceptance check in this file: "Requests to one host are 2 s or more apart (clock mock)."
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from datetime import date
from typing import Any

import pytest

from scout.connectors.arcgis import ArcgisClient, ArcgisLayer, ArcgisResult, RequestCap
from scout.jobs.area_report import (
    ActivityHandler,
    FetchContext,
    HostPacer,
    LayerHandler,
    LayerOutcome,
    PacedHttp,
    ReportJob,
    cache_days,
    default_query,
    fetch_layers,
    handler_for,
    plan_layers,
    register_handler,
    report_state,
    unregister_handler,
)
from scout.records.activity import LayerSpec
from tests.records.area_report_fixtures import SLC_LAT, SLC_LON, arcgis_json, udot_features
from tests.records.test_activity_unit import CATALOG, spec

TODAY = date(2026, 11, 15)
ALL_PARTS = frozenset({"parcel", "house_permit", "activity", "plan"})
SLC_AREAS = {"ut-salt-lake-city", "ut-salt-lake-county"}


@pytest.fixture(autouse=True)
def _handlers_of_ai_4_only() -> None:
    """Run each test with the handlers of AI-4 only. The worker also installs AI-5 and AI-6."""
    from scout.records import house_permits, parcel_context

    house_permits.uninstall()
    parcel_context.uninstall()


def job(parts: frozenset[str] = ALL_PARTS, radius_m: int = 1609, trigger: str = "button") -> ReportJob:
    return ReportJob(1, 1, parts, radius_m, trigger, "test:ai-4", SLC_LON, SLC_LAT, 1, TODAY)


def slc_catalog() -> dict[str, LayerSpec]:
    return {
        layer.key: spec(layer.key, state="active") for layer in CATALOG.layers if SLC_AREAS & set(layer.areas)
    }


class Clock:
    """A clock mock. sleep() moves the time and gives the control to the other tasks."""

    def __init__(self) -> None:
        self.t = 100.0
        self.sleeps: list[float] = []

    def now(self) -> float:
        return self.t

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += seconds
        await asyncio.sleep(0)


class FakeHttp:
    """Records each request with the time of the clock mock. It sends nothing."""

    def __init__(self, clock: Clock, bodies: dict[str, list[dict[str, Any]]] | None = None) -> None:
        self.clock = clock
        self.bodies = bodies or {}
        self.calls: list[tuple[str, str, float]] = []

    async def get(self, layer: ArcgisLayer, params: Sequence[tuple[str, str]]) -> tuple[int, bytes]:
        self.calls.append((layer.host, layer.key, self.clock.now()))
        await asyncio.sleep(0)
        pages = self.bodies.get(layer.key)
        n = sum(1 for _, key, _ in self.calls if key == layer.key)
        body = pages[min(n, len(pages)) - 1] if pages else {"features": []}
        return 200, json.dumps(body).encode()


def _fetch(http: FakeHttp, clock: Clock, plans: list[LayerSpec], catalog: dict[str, LayerSpec]) -> Any:
    pacer = HostPacer(clock=clock.now, sleep=clock.sleep)
    ctx = FetchContext(job(), ArcgisClient(PacedHttp(http, pacer), cap=RequestCap()), catalog)
    handler = ActivityHandler()
    return asyncio.run(fetch_layers(ctx, [(layer, handler) for layer in plans]))


def test_requests_to_one_host_are_2_s_or_more_apart() -> None:
    catalog = slc_catalog()
    handler = ActivityHandler()
    plans = [layer for layer in plan_layers(catalog, ALL_PARTS) if handler.claims(layer, ALL_PARTS)]
    clock = Clock()
    # The UDOT layer needs 3 pages. The gap applies to each page too.
    # Each page has different features: the client stops when a page repeats the earlier pages (AI-3).
    rows = udot_features()
    pages = [arcgis_json(rows[:2], exceeded=True), arcgis_json(rows[2:4], exceeded=True)]
    http = FakeHttp(clock, {"udot_projects": [*pages, arcgis_json(rows[4:5])]})
    results = _fetch(http, clock, plans, catalog)

    assert set(results) == {layer.key for layer in plans}
    by_host: dict[str, list[float]] = {}
    for host, _, at in http.calls:
        by_host.setdefault(host, []).append(at)
    # services1.arcgis.com has the most layers: 6 plan layers.
    assert len(by_host["services1.arcgis.com"]) == 6
    assert len(by_host["services.arcgis.com"]) == 3
    assert len(by_host["maps.slc.gov"]) == 3
    for host, times in by_host.items():
        gaps = [b - a for a, b in zip(times, times[1:], strict=False)]
        assert all(gap >= 2.0 for gap in gaps), (host, gaps)
    # Different hosts run in parallel: each host sends its first request with no wait.
    assert {times[0] for times in by_host.values()} == {100.0}
    assert results["udot_projects"].requests_made == 3


def test_a_failed_layer_does_not_stop_the_other_layers() -> None:
    class Broken(ActivityHandler):
        async def fetch(self, ctx: FetchContext, layer: LayerSpec) -> ArcgisResult:
            if layer.key == "slc_closures":
                raise RuntimeError("Test failure at https://maps.slc.gov/secret?token=1")
            return await super().fetch(ctx, layer)

    catalog = slc_catalog()
    clock = Clock()
    http = FakeHttp(clock)
    pacer = HostPacer(clock=clock.now, sleep=clock.sleep)
    ctx = FetchContext(job(), ArcgisClient(PacedHttp(http, pacer)), catalog)
    plans = [(catalog["slc_closures"], Broken()), (catalog["slc_petitions"], Broken())]
    results = asyncio.run(fetch_layers(ctx, plans))
    assert results["slc_closures"].outcome == "error"
    assert "token" not in (results["slc_closures"].error_text or "")
    assert results["slc_petitions"].outcome == "empty"


def test_the_host_cap_gives_budget_for_the_remaining_layers() -> None:
    catalog = slc_catalog()
    clock = Clock()
    http = FakeHttp(clock)
    pacer = HostPacer(clock=clock.now, sleep=clock.sleep)
    ctx = FetchContext(job(), ArcgisClient(PacedHttp(http, pacer), cap=RequestCap(limit=2)), catalog)
    keys = ["slc_bldg_permits", "slc_closures", "slc_petitions"]
    results = asyncio.run(fetch_layers(ctx, [(catalog[k], ActivityHandler()) for k in keys]))
    assert [results[k].outcome for k in keys] == ["empty", "empty", "budget"]
    assert len(http.calls) == 2


def test_plan_has_each_layer_one_time_and_no_fallback_layer() -> None:
    lehi = {
        layer.key: spec(layer.key, state="active") for layer in CATALOG.layers if "ut-lehi" in layer.areas
    }
    keys = [layer.key for layer in plan_layers(lehi, ALL_PARTS)]
    assert len(keys) == len(set(keys))
    # P10 serves the parcel part and the plan part. P8 is the fallback of P7.
    assert keys.count("lehi_general_plan") == 1
    assert "ugrc_lir_utah" in lehi and "ugrc_lir_utah" not in keys
    assert [layer.key for layer in plan_layers(lehi, frozenset({"house_permit"}))] == ["lehi_parcels"]


def test_report_state() -> None:
    def o(outcome: str, failed: bool = False) -> LayerOutcome:
        return LayerOutcome("x", outcome, failed=failed)

    assert report_state([o("ok"), o("empty"), o("cached"), o("truncated")]) == "done"
    assert report_state([o("ok"), o("error", True)]) == "partial"
    assert report_state([o("error", True), o("blocked", True)]) == "error"
    # A layer that is off by its state is not a failed layer.
    assert report_state([o("ok"), o("off")]) == "done"
    assert report_state([o("off"), o("off")]) == "error"
    assert report_state([]) == "error"


def test_cache_days_uses_the_shortest_time_of_the_requested_parts() -> None:
    permits = spec("slc_bldg_permits")
    assert cache_days(permits, frozenset({"house_permit"})) == 30
    assert cache_days(permits, ALL_PARTS) == 7
    assert cache_days(spec("slco_parcels"), ALL_PARTS) == 30
    assert cache_days(spec("wfrc_flu"), ALL_PARTS) == 7
    assert cache_days(spec("udot_projects"), frozenset({"parcel"})) == 0


def test_default_query_forms() -> None:
    radius = default_query(spec("udot_projects"), job(radius_m=805))
    assert (radius.mode, radius.radius_m) == ("radius", 805.0)
    assert default_query(spec("wfrc_flu"), job()).mode == "point"
    # apps.saltlakecounty.gov ignores the distance parameter. A radius layer there gets an envelope.
    slco = spec("udot_projects", url="https://apps.saltlakecounty.gov/slcogis/rest/services/X/MapServer/3")
    assert default_query(slco, job()).mode == "envelope"


def test_handler_registry() -> None:
    parts = frozenset({"activity", "plan"})
    assert isinstance(handler_for(spec("udot_projects"), parts), ActivityHandler)
    assert isinstance(handler_for(spec("wfrc_flu"), frozenset({"parcel"})), ActivityHandler)
    # The parcel tables belong to AI-5. A permit layer with only house_permit belongs to AI-6.
    assert handler_for(spec("slco_parcels"), ALL_PARTS) is None
    assert handler_for(spec("slc_bldg_permits"), frozenset({"house_permit"})) is None
    assert handler_for(spec("slc_bldg_permits"), ALL_PARTS) is not None

    class Parcel(LayerHandler):
        def claims(self, layer: LayerSpec, parts: frozenset[str]) -> bool:
            return layer.item_table == "parcel"

    extra = Parcel()
    register_handler(extra)
    try:
        assert handler_for(spec("slco_parcels"), ALL_PARTS) is extra
        assert isinstance(handler_for(spec("udot_projects"), parts), ActivityHandler)
    finally:
        unregister_handler(extra)
    assert handler_for(spec("slco_parcels"), ALL_PARTS) is None
