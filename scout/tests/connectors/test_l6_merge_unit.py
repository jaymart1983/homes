"""Unit tests of the listing merge rules, the photo URL rules and the snapshot rule (work package L6).

Acceptance checks (subsystem-listings.md section 11, row L6) that a pure function can show:
- A change in day count only gives the same hash basis (so no new raw row).
- A price change gives one price_change event.
- Locked fields survive. A better source wins. A null value does not erase a stored value.
- Photo URLs: only https://ssl.cdn-redfin.com/photo/... is accepted. The index is the seq.

The database tests are in tests/egress/test_l6_merge_db.py. No test opens a connection.
"""

from __future__ import annotations

import copy
from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from scout.connectors import realtyapi_redfin as r
from scout.connectors.models_redfin import parse_row
from scout.ingest import merge as m
from scout.ingest import photos as p
from scout.ingest import sinks
from scout.ingest.raw_store import content_hash
from tests.connectors.test_realtyapi_redfin import MIDVALE, make_home

PHOTO = "https://ssl.cdn-redfin.com/photo/999/islphoto/001/genIslnoResize.SYN00001_0_1.jpg"
BIG = "https://ssl.cdn-redfin.com/photo/999/bigphoto/001/SYN00001_0_1.jpg"

# Source ids and trust ranks as in core.source (a low rank wins).
USER, REDFIN, LEGACY = 1, 20, 7
RANKS = {USER: 10, REDFIN: 50, LEGACY: 90}


# ------------------------------------------------------------------------------------------ snapshot rule


def _raw(home: dict[str, Any]):
    row = parse_row({"homeData": home})
    from scout.ingest.connector import RawItem

    return RawItem(external_id=row.external_id, payload=home, hash_basis=r.hash_basis(row.home))


def test_a_day_count_change_gives_the_same_hash() -> None:
    home = make_home("990600001")
    later = copy.deepcopy(home)
    later["daysOnMarket"]["daysOnMarket"] = "6"
    later["daysOnMarket"]["timeOnRedfin"] = "6 days"
    later["hotnessData"] = {"isHot": True}  # A key that the model does not read.
    assert content_hash(_raw(home)) == content_hash(_raw(later))


@pytest.mark.parametrize(
    "change",
    [
        lambda h: h["priceInfo"].update(amount="399000"),
        lambda h: h["listingMetadata"].update(searchStatus=128),
        lambda h: h.update(beds=4),
        lambda h: h["photoUrls"]["mediumRes"].append(PHOTO.replace("_0_", "_9_")),
        lambda h: h.update(openHouses=[{"openHouseStart": "2026-11-28T13:00:00-07:00"}]),
        lambda h: h["brokers"]["listingBrokerAndAgent"].update(agentName="Other Agent"),
        lambda h: h.update(sashes=[{"sashTypeId": 4, "sashTypeName": "Under Contract"}]),
    ],
)
def test_a_value_change_gives_a_new_hash(change: Any) -> None:
    home = make_home("990600001")
    later = copy.deepcopy(home)
    change(later)
    assert content_hash(_raw(home)) != content_hash(_raw(later))


def test_the_connector_module_registers_the_listing_sink() -> None:
    sink = sinks.get_sink("listing")
    # Z-01 can wrap the L6 sink in its router. The router gives each Redfin candidate to the L6 sink.
    assert getattr(sink, "default", sink) is m.LISTING_SINK


def test_normalize_gives_the_generic_id_keys() -> None:
    connector = r.RealtyApiRedfinConnector(areas=r.AreaIndex.from_seed(), parts=[])
    item = _raw(make_home("990600002", at=MIDVALE))
    (candidate,) = connector.normalize(item)
    assert candidate.data["id_scheme"] == "redfin"
    assert candidate.data["scheme_external_id"] == "990600002"


# ------------------------------------------------------------------------------------------ photo URLs


@pytest.mark.parametrize("url", [PHOTO, BIG, "https://ssl.cdn-redfin.com/photo/1/a.jpg"])
def test_a_redfin_photo_url_is_accepted(url: str) -> None:
    assert p.is_photo_url(url)


@pytest.mark.parametrize(
    "url",
    [
        None,
        "",
        42,
        "http://ssl.cdn-redfin.com/photo/1/a.jpg",
        "https://ssl.cdn-redfin.com/vLATEST/1/a.jpg",
        "https://ssl.cdn-redfin.com:8443/photo/1/a.jpg",
        "https://user@ssl.cdn-redfin.com/photo/1/a.jpg",
        "https://ssl.cdn-redfin.com.example.org/photo/1/a.jpg",
        "https://cdn-redfin.com/photo/1/a.jpg",
        "https://photos.zillowstatic.com/fp/a.jpg",
        "https://ap.rdcpix.com/a.jpg",
        "https://ssl.cdn-redfin.com/photo/../x.jpg",
        "https://ssl.cdn-redfin.com/photo/1/a b.jpg",
        "https://ssl.cdn-redfin.com/photo/1/a.jpg\n",
        "https://ssl.cdn-redfin.com/photo/" + "a" * 2100,
    ],
)
def test_other_urls_are_rejected(url: object) -> None:
    assert not p.is_photo_url(url)


def test_photos_pair_by_index_and_count_rejects() -> None:
    other = "https://photos.zillowstatic.com/fp/a.jpg"
    result = p.accept_photos([(PHOTO, BIG), (other, BIG), (PHOTO, other), (PHOTO, None)])
    assert [(a.seq, a.url_large) for a in result.photos] == [(0, BIG), (2, None), (3, None)]
    # Pair 1: the medium URL and its large URL. Pair 2: the large URL.
    assert result.rejected_urls == 3


# ------------------------------------------------------------------------------------------ merge rules


def _stored(**over: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "address_line": "101 Example Way",
        "unit": None,
        "address_key": "101 example way||84999",
        "lon": MIDVALE[0],
        "lat": MIDVALE[1],
        "city_area_id": 5,
        "zip_area_id": None,
        "city": "Testville",
        "state": "UT",
        "postal_code": "84999",
        "county": "Salt Lake",
        "status": "active",
        "status_detail": None,
        "list_price": 401000,
        "list_date": date(2026, 11, 1),
        "beds": 3,
        "baths": Decimal("2.5"),
        "sqft": 1801,
        "lot_sqft": 6010,
        "year_built": 1991,
        "property_type": "single_family",
        "hoa_fee_monthly": None,
        "mls_number": "SYN00001",
        "listing_agent": "Test Agent",
        "listing_office": "Example Realty",
        "open_house_at": None,
        "photo_count": 3,
        "listing_kind": "mls",
        "is_builder_plan": False,
        "in_band": True,
        "field_source": {},
        "locked_fields": [],
    }
    row.update(over)
    return row


def _data(**over: Any) -> dict[str, Any]:
    data = {k: v for k, v in _stored().items() if k not in ("field_source", "locked_fields")}
    data.update(over)
    return data


def test_the_same_values_give_no_change() -> None:
    assert m.plan_merge(_stored(), _data(), ranks=RANKS, my_rank=50) == {}


def test_a_price_change_is_planned_and_gives_one_event() -> None:
    changes = m.plan_merge(_stored(), _data(list_price=395000), ranks=RANKS, my_rank=50)
    assert changes == {"list_price": (401000, 395000)}
    events = m.plan_events(
        _stored(), changes, old_ref="1", new_ref="1", final_price=395000, final_status="active"
    )
    assert [(e.kind, e.price, dict(e.detail or {})) for e in events] == [
        ("price_change", 395000, {"previous_price": 401000})
    ]


def test_a_locked_field_survives() -> None:
    stored = _stored(locked_fields=["list_price", "beds"])
    changes = m.plan_merge(stored, _data(list_price=395000, beds=4, sqft=1900), ranks=RANKS, my_rank=50)
    assert changes == {"sqft": (1801, 1900)}


def test_a_better_source_wins_and_a_worse_source_loses() -> None:
    stored = _stored(field_source={"beds": USER, "sqft": LEGACY})
    changes = m.plan_merge(stored, _data(beds=4, sqft=1900), ranks=RANKS, my_rank=50)
    assert changes == {"sqft": (1801, 1900)}


def test_a_lock_on_one_column_stops_its_group() -> None:
    stored = _stored(locked_fields=["city_area_id"])
    changes = m.plan_merge(stored, _data(lon=-111.9, lat=40.61, city_area_id=6), ranks=RANKS, my_rank=50)
    assert "geom" not in changes and "city_area_id" not in changes


def test_a_null_does_not_erase_a_value_except_price_detail_and_open_house() -> None:
    changes = m.plan_merge(
        _stored(status_detail="Backup Offers"),
        _data(listing_agent=None, beds=None, list_price=None, status_detail=None, in_band=True),
        ranks=RANKS,
        my_rank=50,
    )
    assert changes == {"list_price": (401000, None), "status_detail": ("Backup Offers", None)}


def test_a_hidden_street_line_keeps_the_stored_address() -> None:
    data = _data(address_line="Address not shown", unit=None, address_key="no-street|redfin:990600001")
    assert m.plan_merge(_stored(), data, ranks=RANKS, my_rank=50) == {}


def test_an_approximate_point_does_not_replace_a_stored_point() -> None:
    # The stored point may be exact (a legacy row or an earlier exact sighting).
    data = _data(
        lon=MIDVALE[0] + 0.01, lat=MIDVALE[1] + 0.01, city_area_id=6, zip_area_id=7, location_approximate=True
    )
    data["list_price"] = 395000
    changes = m.plan_merge(_stored(), data, ranks=RANKS, my_rank=50)
    assert changes == {"list_price": (401000, 395000)}


def test_an_exact_point_replaces_a_stored_point() -> None:
    data = _data(lon=MIDVALE[0] + 0.01, lat=MIDVALE[1], city_area_id=6, location_approximate=False)
    changes = m.plan_merge(_stored(), data, ranks=RANKS, my_rank=50)
    assert changes["geom"] == (MIDVALE, (MIDVALE[0] + 0.01, MIDVALE[1]))
    assert changes["city_area_id"] == (5, 6)


@pytest.mark.parametrize(
    ("over", "plan"),
    [
        ({}, "near"),
        ({"location_approximate": False}, "near"),
        ({"location_approximate": True}, "key"),
        ({"location_approximate": True, "address_key": "101 example way||"}, None),
        ({"address_key": "no-street|redfin:990600001"}, None),
        ({"address_key": "no-street|redfin:990600001", "location_approximate": True}, None),
    ],
)
def test_the_address_match_plan_follows_the_point_and_the_key(over: dict[str, Any], plan: str | None) -> None:
    assert m.address_match_plan(_data(**over)) == plan


def test_in_band_follows_the_price_that_the_row_keeps() -> None:
    stored = _stored(locked_fields=["list_price"], list_price=1_300_000, in_band=False)
    data = _data(list_price=500_000, in_band=True)
    changes = m.plan_merge(stored, data, ranks=RANKS, my_rank=50)
    assert m.final_in_band(stored, data, changes) is False
    stored = _stored(list_price=1_000_000, in_band=True)
    data = _data(list_price=1_300_000, in_band=False)
    changes = m.plan_merge(stored, data, ranks=RANKS, my_rank=50)
    assert m.final_in_band(stored, data, changes) is False


def test_a_return_after_off_market_is_one_relisted_event() -> None:
    stored = _stored(status="off_market")
    changes = m.plan_merge(stored, _data(status="active"), ranks=RANKS, my_rank=50)
    events = m.plan_events(
        stored, changes, old_ref="1", new_ref="1", final_price=401000, final_status="active"
    )
    assert [e.kind for e in events] == ["relisted"]


def test_a_new_listing_ref_is_a_relist() -> None:
    events = m.plan_events(_stored(), {}, old_ref="1", new_ref="2", final_price=401000, final_status="active")
    assert [e.kind for e in events] == ["relisted"]


def test_a_status_change_is_one_status_change_event() -> None:
    stored = _stored()
    changes = m.plan_merge(stored, _data(status="pending"), ranks=RANKS, my_rank=50)
    events = m.plan_events(
        stored, changes, old_ref="1", new_ref="1", final_price=401000, final_status="pending"
    )
    assert [(e.kind, dict(e.detail or {})) for e in events] == [
        ("status_change", {"previous_status": "active"})
    ]


def test_json_values_for_the_audit_log() -> None:
    assert m.json_value(Decimal("2.5")) == 2.5
    assert m.json_value(date(2026, 11, 1)) == "2026-11-01"
    assert m.json_value((-111.9, 40.6)) == {"lon": -111.9, "lat": 40.6}


# ------------------------------------------------------------------------------------------ review fixes


def test_a_reprocess_run_keeps_a_value_that_is_newer_than_the_raw_record() -> None:
    # Merge rule 7. The reconcile wrote off_market after the last sighting of the raw record.
    stored = _stored(status="off_market", field_source={"status": 1})
    data = _data(status="active", sqft=1900)
    changes = m.plan_merge(stored, data, ranks=RANKS, my_rank=50, newer_writes={"status"})
    assert changes == {"sqft": (1801, 1900)}
    events = m.plan_events(
        stored, changes, old_ref="1", new_ref="1", final_price=401000, final_status="off_market"
    )
    assert events == []


def test_a_newer_write_on_one_column_stops_its_group() -> None:
    data = _data(lon=-111.9, lat=40.61, city_area_id=6)
    changes = m.plan_merge(_stored(), data, ranks=RANKS, my_rank=50, newer_writes={"zip_area_id"})
    assert changes == {}


def test_a_rejected_photo_url_and_an_empty_list_are_no_proof_that_a_photo_is_gone() -> None:
    # Only a seq beyond the end of a source list that is not empty is gone.
    assert p.gone_seqs([0, 1, 2], 2) == [2]
    assert p.gone_seqs([0, 1, 2], 3) == []
    assert p.gone_seqs([0, 1, 2], 0) == []
    assert p.gone_seqs([], 5) == []
