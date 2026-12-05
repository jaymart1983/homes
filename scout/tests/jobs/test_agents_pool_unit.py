"""Unit tests of the pool builder rules (work package AG-3) that need no database.

Sources: subsystem-ai-agents.md sections 3.3, 5.1, 6.2 and 6.6, PLAN.md section 13.7 row AG-3.
The database tests are in test_agents_pool.py.
"""

from __future__ import annotations

import ast
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from scout.jobs import agents_pool as ap

NOW = datetime(2026, 11, 18, 15, 0, tzinfo=UTC)
SINCE = NOW - timedelta(days=1)
V = 3
P = "a" * 64
P2 = "b" * 64


def ctx(**kw: object) -> ap.SearchContext:
    values: dict[str, object] = {
        "criteria_version": V,
        "since": SINCE,
        "backlog_cutoff": NOW - timedelta(days=30),
    }
    values.update(kw)
    return ap.SearchContext(**values)  # type: ignore[arg-type]


def state(**kw: object) -> ap.ListingState:
    values: dict[str, object] = {
        "photo_set": P,
        "had_text": True,
        "first_seen_at": NOW - timedelta(days=10),
        "list_date": (NOW - timedelta(days=10)).date(),
        "price_entered": False,
        "candidate_new": False,
    }
    values.update(kw)
    return ap.ListingState(**values)  # type: ignore[arg-type]


_next_id = iter(range(1000, 100000))


def item(
    state_: str = "screened",
    *,
    version: int = V,
    photo_set: str = P,
    had_text: bool = True,
    reason: str = "new",
    age_days: int = 5,
) -> ap.ItemRow:
    return ap.ItemRow(
        id=next(_next_id),
        criteria_version=version,
        photo_set=photo_set,
        had_text=had_text,
        state=state_,
        reason=reason,
        queued_at=NOW - timedelta(days=age_days),
    )


# ---------------------------------------------------------------- reasons for a listing with no item


def test_a_listing_first_seen_after_the_last_build_is_new() -> None:
    d = ap.decide([], state(first_seen_at=NOW - timedelta(hours=3), list_date=NOW.date()), ctx())
    assert (d.action, d.reason) == ("insert", "new")


def test_a_listing_from_the_first_full_load_with_an_old_list_date_is_not_new() -> None:
    # The first load saw it today, but it was on the market for 20 days. It goes to the backlog.
    d = ap.decide(
        [], state(first_seen_at=NOW - timedelta(hours=3), list_date=(NOW - timedelta(days=20)).date()), ctx()
    )
    assert (d.action, d.reason) == ("insert", "backlog")


def test_a_listing_added_in_the_last_30_days_goes_to_the_backlog() -> None:
    d = ap.decide([], state(first_seen_at=NOW - timedelta(days=12), list_date=None), ctx())
    assert (d.action, d.reason) == ("insert", "backlog")


def test_an_older_listing_gets_no_item() -> None:
    d = ap.decide([], state(first_seen_at=NOW - timedelta(days=60), list_date=date(2026, 9, 1)), ctx())
    assert d.action == "skip"
    assert d.cause == "older_than_backlog"


def test_a_price_change_into_the_filter_gives_price_band() -> None:
    d = ap.decide(
        [], state(first_seen_at=NOW - timedelta(days=90), list_date=None, price_entered=True), ctx()
    )
    assert (d.action, d.reason) == ("insert", "price_band")


# ---------------------------------------------------------------- listings with an earlier item


def test_the_same_photo_set_and_criteria_version_is_excluded() -> None:
    d = ap.decide([item("screened")], state(), ctx())
    assert d.action == "skip"
    assert d.cause == "reviewed"


def test_an_item_in_the_pool_with_the_same_key_is_not_added_again() -> None:
    pooled = item("pool")
    d = ap.decide([pooled], state(), ctx())
    assert d.action == "skip"
    assert d.cause == "in_pool"
    assert d.item_id == pooled.id


def test_a_claimed_item_stops_a_new_item() -> None:
    d = ap.decide([item("claimed", photo_set=P2)], state(), ctx())
    assert (d.action, d.cause) == ("skip", "claimed")


def test_a_description_after_a_screen_without_text_gives_new_text() -> None:
    d = ap.decide([item("screened", had_text=False)], state(had_text=True), ctx())
    assert (d.action, d.reason) == ("insert", "new_text")


def test_a_lost_description_does_not_give_a_new_screen() -> None:
    d = ap.decide([item("verified", had_text=True)], state(had_text=False), ctx())
    assert (d.action, d.cause) == ("skip", "reviewed")


def test_a_new_photo_set_gives_new_photos() -> None:
    d = ap.decide([item("screened", photo_set=P2)], state(), ctx())
    assert (d.action, d.reason) == ("insert", "new_photos")


def test_new_photos_come_before_new_text() -> None:
    d = ap.decide([item("screened", photo_set=P2, had_text=False)], state(), ctx())
    assert d.reason == "new_photos"


def test_a_criteria_change_screens_an_undecided_candidate_again() -> None:
    d = ap.decide([item("verified", version=V - 1)], state(candidate_new=True), ctx())
    assert (d.action, d.reason) == ("insert", "criteria_change")


def test_a_criteria_change_does_not_screen_the_backlog_again() -> None:
    d = ap.decide([item("screened", version=V - 1)], state(candidate_new=False), ctx())
    assert (d.action, d.cause) == ("skip", "criteria_change_not_candidate")


def test_a_price_change_back_into_the_filter_reopens_the_reviewed_item() -> None:
    old = item("screened")
    d = ap.decide([old], state(price_entered=True), ctx())
    assert (d.action, d.reason, d.item_id) == ("reopen", "price_band", old.id)


def test_a_newer_state_replaces_a_pool_item_and_keeps_its_reason() -> None:
    old = item("pool", had_text=False, reason="backlog")
    d = ap.decide([old], state(had_text=True), ctx())
    assert (d.action, d.reason) == ("insert", "backlog")
    assert d.expire_ids == (old.id,)


def test_an_expired_item_with_the_same_key_comes_back() -> None:
    gone = item("expired", reason="new", age_days=40)
    d = ap.decide(
        [gone], state(first_seen_at=NOW - timedelta(days=60), list_date=None, price_entered=True), ctx()
    )
    assert (d.action, d.reason, d.item_id) == ("revive", "price_band", gone.id)


def test_an_expired_item_is_not_a_review() -> None:
    gone = item("expired", age_days=3)
    d = ap.decide([gone], state(first_seen_at=NOW - timedelta(days=60), list_date=None), ctx())
    assert (d.action, d.cause) == ("skip", "older_than_backlog")


def test_each_reason_has_one_priority() -> None:
    assert ap.REASON_ORDER[:6] == ("new", "price_band", "new_photos", "new_text", "criteria_change", "manual")
    assert ap.REASON_ORDER[-1] == "backlog"
    assert ap.best_reason({"backlog", "new_text"}) == "new_text"


# ---------------------------------------------------------------- price change into the filter


def ev(days_ago: float, kind: str, price: int) -> ap.PriceEvent:
    return ap.PriceEvent(at=NOW - timedelta(days=days_ago), kind=kind, price=price)


def test_price_entered_needs_a_change_after_the_last_build() -> None:
    flt = ap.PoolFilter(price_max=700_000)
    events = [ev(20, "listed", 750_000), ev(0.5, "price_change", 690_000)]
    assert ap.price_entered(events, 690_000, SINCE, flt)
    # The change is older than the last build. The last build saw it already.
    old = [ev(20, "listed", 750_000), ev(3, "price_change", 690_000)]
    assert not ap.price_entered(old, 690_000, SINCE, flt)


def test_price_entered_needs_a_prior_price_outside_the_filter() -> None:
    flt = ap.PoolFilter(price_max=700_000)
    events = [ev(20, "listed", 680_000), ev(0.5, "price_change", 650_000)]
    assert not ap.price_entered(events, 650_000, SINCE, flt)


def test_price_entered_has_no_owner_price_band() -> None:
    # Owner, 2026-11-20: no price band. Only the price filter of the search counts.
    events = [ev(20, "listed", 1_250_000), ev(0.2, "price_change", 1_150_000)]
    assert not ap.price_entered(events, 1_150_000, SINCE, ap.PoolFilter())
    assert ap.price_entered(events, 1_150_000, SINCE, ap.PoolFilter(price_max=1_200_000))


def test_price_entered_is_false_with_no_known_prior_price() -> None:
    assert not ap.price_entered([ev(0.2, "price_change", 500_000)], 500_000, SINCE, ap.PoolFilter())


def test_price_entered_is_false_when_the_new_price_is_outside() -> None:
    flt = ap.PoolFilter(price_min=400_000)
    events = [ev(20, "listed", 300_000), ev(0.2, "price_change", 350_000)]
    assert not ap.price_entered(events, 350_000, SINCE, flt)


# ---------------------------------------------------------------- code signals


def crit(
    key: str, keywords: list[str], tags: list[str], label: str = "Label", definition: str = "Text."
) -> ap.Criterion:
    return ap.Criterion(
        id=1, key=key, label=label, definition=definition, keywords=tuple(keywords), photo_tags=tuple(tags)
    )


def test_keyword_hits_count_whole_phrases_without_case() -> None:
    text = "A WALL OF WINDOWS in the great room. Floor to ceiling glass. Wall-of-windows again. Walloffice."
    hits = ap.keyword_hits(text, ["wall of windows", "floor-to-ceiling", "vaulted", "wall"])
    assert hits == [
        {"word": "wall of windows", "count": 2},
        {"word": "floor-to-ceiling", "count": 1},
        {"word": "wall", "count": 2},
    ]


def test_keyword_hits_with_no_text_are_empty() -> None:
    assert ap.keyword_hits(None, ["vaulted"]) == []
    assert ap.keyword_hits("", ["vaulted"]) == []


def test_keyword_hits_treat_regex_characters_as_text() -> None:
    assert ap.keyword_hits("A 3+ car garage.", ["3+ car", "(x"]) == [{"word": "3+ car", "count": 1}]


def test_code_signals_hold_keyword_hits_and_tag_matches() -> None:
    criteria = [
        crit("living_room_large_windows", ["wall of windows", "vaulted"], ["Living"]),
        crit("finished_basement", ["finished basement"], ["Basement"]),
    ]
    photos = [
        ap.PhotoInfo("2196291_0_4", "Exterior"),
        ap.PhotoInfo("2196291_1_4", "living"),
        ap.PhotoInfo("2196291_2_4", "Living"),
        ap.PhotoInfo(None, "Living"),
        ap.PhotoInfo("2196291_3_4", None),
    ]
    signals = ap.code_signals(criteria, "Vaulted ceilings and a wall of windows.", photos, {})
    assert signals["living_room_large_windows"] == {
        "keyword_hits": [{"word": "wall of windows", "count": 1}, {"word": "vaulted", "count": 1}],
        "tag_photo_keys": ["2196291_1_4", "2196291_2_4"],
    }
    assert signals["finished_basement"] == {"keyword_hits": [], "tag_photo_keys": []}


def test_code_signals_add_the_facts_that_a_criterion_names() -> None:
    criteria = [
        crit("big_yard", [], [], label="Big back yard", definition="A flat back yard for a garden."),
        crit("single_level", [], [], label="Main-floor living", definition="A rambler or one level home."),
        crit("windows", [], [], label="Windows", definition="Big windows."),
    ]
    facts = {"lot.sqft": 10890, "detail.stories": 1, "hoa.monthly": None}
    signals = ap.code_signals(criteria, None, [], facts)
    assert signals["big_yard"]["facts"] == {"lot.sqft": 10890}
    assert signals["single_level"]["facts"] == {"detail.stories": 1}
    assert "facts" not in signals["windows"]


def test_code_signals_validate_against_the_agent_contract() -> None:
    import json

    import jsonschema

    root = Path(__file__).resolve().parents[2]
    schema = json.loads((root / "contracts" / "agent" / "manifest.schema.json").read_text())
    criteria = [crit("living_room_large_windows", ["wall of windows"], ["Living"], label="Big lot windows")]
    signals = ap.code_signals(
        criteria, "A wall of windows.", [ap.PhotoInfo("2196291_1_4", "Living")], {"lot.sqft": 8000}
    )
    sub = {"$defs": schema["$defs"], **schema["$defs"]["screen_item"]["properties"]["code_signals"]}
    jsonschema.validate(signals, sub)


def test_code_signals_cap_the_lists() -> None:
    criteria = [crit("k", [f"word{i}" for i in range(30)], ["Living"])]
    text = " ".join(f"word{i}" for i in range(30))
    photos = [ap.PhotoInfo(f"1_{i}_1", "Living") for i in range(250)]
    s = ap.code_signals(criteria, text, photos, {})["k"]
    assert len(s["keyword_hits"]) == 20
    assert len(s["tag_photo_keys"]) == 200


# ---------------------------------------------------------------- filters


def test_pool_filter_refuses_an_unknown_key() -> None:
    with pytest.raises(ValidationError):
        ap.PoolFilter.model_validate({"price_max": 700000, "pool": True})


def test_pool_filter_refuses_a_bad_range() -> None:
    with pytest.raises(ValidationError):
        ap.PoolFilter.model_validate({"price_min": 800000, "price_max": 700000})


def test_price_ok_applies_the_filter_only() -> None:
    flt = ap.PoolFilter(price_min=400_000, price_max=900_000)
    assert ap.price_ok(500_000, flt)
    assert not ap.price_ok(300_000, flt)
    assert not ap.price_ok(950_000, flt)
    assert not ap.price_ok(None, flt)
    # Owner, 2026-11-20: no price band.
    assert not hasattr(ap, "PRICE_BAND_USD")
    assert ap.price_ok(1_250_000, ap.PoolFilter())
    assert ap.price_ok(40_000, ap.PoolFilter())


@pytest.mark.parametrize(
    "value",
    [
        {},
        {"min_sqft": 2500},
        {"min_sqft": 2500, "min_beds": 3, "min_baths": 2.5},
        {"min_baths": 2},
        {"min_sqft": "2500"},
        {"min_beds": 3.0},
        {"min_beds": True},
        {"min_sqft": -1},
        {"min_sqft": 60000},
        {"min_baths": 21},
        {"min_sqft": 2500, "max_sqft": 4000},
        [],
        "2500",
        None,
    ],
)
def test_the_detail_filter_matches_the_photo_signer(value: object) -> None:
    from scout.api.photos import DetailFilter

    try:
        expected = DetailFilter.model_validate(value).model_dump()
    except ValidationError:
        expected = None
    got = ap.parse_detail_filter(value)
    assert (got.model_dump() if got is not None else None) == expected


# ---------------------------------------------------------------- no outbound request


def test_the_pool_module_imports_no_network_code() -> None:
    root = Path(__file__).resolve().parents[2] / "scout"
    for path in (root / "jobs" / "agents_pool.py", root / "ingest" / "photo_keys.py"):
        tree = ast.parse(path.read_text())
        names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names |= {a.name for a in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module:
                names.add(node.module)
        bad = {n for n in names if n.split(".")[0] in {"httpx", "requests", "socket", "urllib3", "aiohttp"}}
        bad |= {n for n in names if n.startswith(("scout.egress", "scout.ingest.gate", "urllib.request"))}
        assert not bad, f"{path.name} imports network code: {sorted(bad)}"
