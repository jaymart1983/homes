"""Unit tests of the house permit part of the area report (work package AI-6).

Sources: subsystem-area-intel.md sections 3.2, 3.4 (steps 13 and 14) and row AI-6.
These tests use no database and no network.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from decimal import Decimal

import pytest

from scout.jobs.area_report import ActivityHandler, handler_for
from scout.records import house_permits as hp
from scout.records import parcel_context as pc
from tests.records.area_report_fixtures import SLC_LAT, SLC_LON
from tests.records.test_activity_unit import spec

ALL_PARTS = frozenset({"parcel", "house_permit", "activity", "plan"})
HOUSE = frozenset({"house_permit"})
M_PER_DEG_LAT = 110_574.0


@pytest.fixture
def installed() -> Iterator[None]:
    hp.install()
    try:
        yield
    finally:
        hp.uninstall()
        pc.uninstall()


def test_the_text_of_an_empty_result_is_the_design_text() -> None:
    assert hp.EMPTY_TEXT == (
        "No record in this source. This does not prove that no permit exists. Check the city permit search."
    )


def test_the_handler_serves_the_two_house_permit_layers(installed: None) -> None:
    for key in ("slc_bldg_permits", "boise_hi_permits"):
        assert handler_for(spec(key), HOUSE) is hp.HANDLER
        # A full report sends one query for the layer. The house permit handler sends it.
        assert handler_for(spec(key), ALL_PARTS) is hp.HANDLER
        # A report with no house permit part keeps the handler of AI-4.
        other = handler_for(spec(key), frozenset({"activity", "plan"}))
        assert isinstance(other, ActivityHandler) and other is not hp.HANDLER
    # A right-of-way permit layer is not a house permit layer.
    closures = handler_for(spec("slc_closures"), ALL_PARTS)
    assert closures is not hp.HANDLER
    # The primary parcel layer keeps the handler of AI-5.
    assert handler_for(spec("slco_parcels"), HOUSE) is pc.HANDLER


def test_install_puts_the_parcel_step_before_the_permit_step(installed: None) -> None:
    from scout.jobs import area_report

    steps = area_report._POST_STEPS
    assert steps.index(pc.apply_parcel) < steps.index(hp.apply_house_permits)
    assert hp.shovels_step in area_report._FETCH_STEPS
    hp.install()
    assert steps.count(hp.apply_house_permits) == 1


def test_uninstall_removes_each_part() -> None:
    from scout.jobs import area_report

    hp.install()
    hp.uninstall()
    assert hp.apply_house_permits not in area_report._POST_STEPS
    assert hp.shovels_step not in area_report._FETCH_STEPS
    assert handler_for(spec("slc_bldg_permits"), HOUSE) is None
    pc.uninstall()


def _meters(box: tuple[float, float, float, float]) -> tuple[float, float]:
    return ((box[2] - box[0]) * 84_400.0, (box[3] - box[1]) * M_PER_DEG_LAT)


def test_permit_box_with_no_parcel_is_a_small_box_around_the_listing() -> None:
    box = hp.permit_box(SLC_LON, SLC_LAT, None)
    assert box[0] < SLC_LON < box[2] and box[1] < SLC_LAT < box[3]
    width, height = _meters(box)
    assert 2 * hp.NO_PARCEL_HALF_M - 2 < height < 2 * hp.NO_PARCEL_HALF_M + 2
    assert 100 < width < 140


def test_permit_box_covers_the_parcel_and_the_listing_with_a_margin() -> None:
    dy = 15 / M_PER_DEG_LAT
    parcel = (SLC_LON - 0.0001, SLC_LAT - dy, SLC_LON + 0.0001, SLC_LAT + dy)
    box = hp.permit_box(SLC_LON, SLC_LAT, parcel)
    assert box[0] < parcel[0] and box[1] < parcel[1] and box[2] > parcel[2] and box[3] > parcel[3]
    _, height = _meters(box)
    assert 30 + 2 * hp.PARCEL_MARGIN_M - 1 < height < 30 + 2 * hp.PARCEL_MARGIN_M + 1
    # A parcel that does not contain the listing point (an APN match). The box holds the two.
    away = (SLC_LON + 0.0005, SLC_LAT + 0.0005, SLC_LON + 0.0007, SLC_LAT + 0.0007)
    box = hp.permit_box(SLC_LON, SLC_LAT, away)
    assert box[0] < SLC_LON and box[1] < SLC_LAT and box[2] > away[2] and box[3] > away[3]


def test_permit_box_has_a_maximum_size() -> None:
    huge = (SLC_LON - 0.5, SLC_LAT - 0.5, SLC_LON + 0.5, SLC_LAT + 0.5)
    box = hp.permit_box(SLC_LON, SLC_LAT, huge)
    _, height = _meters(box)
    assert height <= 2 * hp.MAX_HALF_M + 1
    assert box[0] < SLC_LON < box[2] and box[1] < SLC_LAT < box[3]
    # A parcel far from the listing gives the box around the listing, not an invalid box.
    far = (SLC_LON + 0.2, SLC_LAT + 0.2, SLC_LON + 0.3, SLC_LAT + 0.3)
    box = hp.permit_box(SLC_LON, SLC_LAT, far)
    assert box[0] < box[2] and box[1] < box[3] and box[0] < SLC_LON < box[2]


def test_box_of_a_geojson_polygon() -> None:
    polygon = {"type": "Polygon", "coordinates": [[[1.0, 2.0], [3.0, 2.0], [3.0, 5.0], [1.0, 2.0]]]}
    assert hp.geometry_box(polygon) == (1.0, 2.0, 3.0, 5.0)
    assert hp.geometry_box(None) is None
    assert hp.geometry_box({"type": "Point", "coordinates": [1.0, 2.0]}) is None


@pytest.mark.parametrize(
    ("count", "has_layer", "checked", "stale", "status", "text"),
    [
        # No permit links. The empty text shows.
        (0, True, True, False, "empty", True),
        (0, True, True, True, "empty", True),
        # A permit links. The text shows only for a stale source.
        (2, True, True, False, "found", False),
        (2, True, True, True, "found", True),
        # A city with no layer: the link and the APN only.
        (0, False, False, False, "no_layer", False),
        # Each layer failed. The source list shows the failure. The empty text would be false.
        (0, True, False, False, "not_checked", False),
        (0, True, False, True, "not_checked", False),
    ],
)
def test_status_and_text(
    count: int, has_layer: bool, checked: bool, stale: bool, status: str, text: bool
) -> None:
    got = hp.permit_status(count, has_layer=has_layer, checked=checked, stale=stale)
    assert got == (status, hp.EMPTY_TEXT if text else None)


def test_pass_areas_accepts_only_a_list_of_slugs() -> None:
    assert hp.pass_slugs(["ut-lehi", "id-ada-county"]) == ("ut-lehi", "id-ada-county")
    assert hp.pass_slugs([]) == ()
    # A wrong value never enables the query.
    for bad in (None, True, "ut-lehi", {"ut-lehi": True}, ["ut-lehi", 5], ["UT Lehi"], [""]):
        assert hp.pass_slugs(bad) == ()


def test_the_month_cap_is_400_credits() -> None:
    assert hp.SHOVELS_MONTH_CAP == 400
    assert hp.shovels_month(date(2026, 11, 15)) == date(2026, 11, 1)
    assert hp.shovels_month(date(2026, 12, 1)) == date(2026, 12, 1)


@pytest.mark.parametrize("credits", [0, -1, 401, 1.5, True, None])
def test_a_reservation_outside_1_to_400_credits_is_refused_with_no_database(credits: object) -> None:
    with pytest.raises(ValueError, match="credits"):
        hp.check_reservation(credits)  # type: ignore[arg-type]


def test_a_shovels_permit_has_no_person_field() -> None:
    permit = hp.ShovelsPermit(
        number="SH-1",
        permit_type="Roof",
        description="Synthetic roof work",
        status="final",
        job_value=Decimal("9000.00"),
        issued_on=date(2026, 3, 1),
    )
    data = permit.to_json()
    assert data == {
        "number": "SH-1",
        "permit_type": "Roof",
        "description": "Synthetic roof work",
        "status": "final",
        "job_value": "9000.00",
        "applied_on": None,
        "issued_on": "2026-03-01",
        "finaled_on": None,
    }
    assert not any(
        word in name for name in data for word in ("owner", "applicant", "contact", "phone", "mail", "name")
    )
