"""AUD-01 unit tests with no database: actor rules, keys, selection lists, handler registry, labels."""

from __future__ import annotations

import asyncio

import pytest

from scout.api.changes import actor_label
from scout.core import changesets, review
from scout.core.changesets import ChangeRefused, ColumnMeta, TableMeta
from scout.explorer.write import parse_choices


@pytest.mark.parametrize(
    "actor",
    [
        "user:1",
        "user:42",
        "ai:2:claude",
        "ai:2:gemini",
        "ai:1:mcp_other",
        "ai:1:scout_parser",
        "ai:1:claude-task",
        "connector:realtyapi-redfin",
        "migration:legacy",
    ],
)
def test_actor_text_accepted(actor: str) -> None:
    assert changesets.check_actor(actor) == actor


@pytest.mark.parametrize(
    "actor",
    ["", "user:", "user:0", "user:x", "ai:1:chatgpt", "ai:claude", "admin", "user:1; DROP TABLE x", "USER:1"],
)
def test_actor_text_refused(actor: str) -> None:
    with pytest.raises(ChangeRefused):
        changesets.check_actor(actor)


def test_create_refuses_unknown_origin() -> None:
    with pytest.raises(ChangeRefused):
        changesets.create(None, "user:1", "web")  # type: ignore[arg-type]
    cs = changesets.create(None, "user:1", "explorer")  # type: ignore[arg-type]
    assert cs.id is None and cs.channel == "explorer"


def test_user_actor_and_ai_flag() -> None:
    assert changesets.user_actor(7) == "user:7"
    for bad in (0, -1, True):
        with pytest.raises(ChangeRefused):
            changesets.user_actor(bad)  # type: ignore[arg-type]
    assert changesets.is_ai_actor("ai:1:gemini")
    assert not changesets.is_ai_actor("user:1")
    assert not changesets.is_ai_actor(None)


def test_source_slug_of_actor() -> None:
    assert changesets.source_slug("user:3") == "user"
    assert changesets.source_slug("ai:3:claude") == "ai-claude"
    assert changesets.source_slug("ai:3:gemini") == "ai-gemini"
    assert changesets.source_slug("ai:3:mcp_other") == "ai-mcp-other"
    assert changesets.source_slug("ai:3:scout_parser") == "ai-scout"
    assert changesets.source_slug("ai:3:claude-task") == "ai-agent"
    assert changesets.source_slug("connector:x") is None


@pytest.mark.parametrize(
    "name",
    [
        "ops.change_set",
        "auth.app_user",
        "raw.record",
        "jobs.run",
        "core.submission",
        "core.submission_item",
        "core",
        "core.Listing",
        "core.listing; x",
        "",
    ],
)
def test_split_table_refuses_other_schemas(name: str) -> None:
    with pytest.raises(ChangeRefused):
        changesets.split_table(name)


def test_split_table_core() -> None:
    assert changesets.split_table("core.listing") == ("core", "listing")


def _meta(pk: list[str]) -> TableMeta:
    m = TableMeta("core", "t")
    for c in [*pk, "v"]:
        m.columns[c] = ColumnMeta(c, "bigint", "int8", False, False)
    m.primary_key = pk
    return m


def test_row_id_round_trip() -> None:
    one = _meta(["id"])
    assert changesets.row_id_text(one, {"id": 12}) == "12"
    assert changesets.key_from_row_id(one, "12") == {"id": "12"}
    two = _meta(["a", "b"])
    rid = changesets.row_id_text(two, {"a": 1, "b": "x"})
    assert changesets.key_from_row_id(two, rid) == {"a": "1", "b": "x"}


def test_key_where_needs_exact_key() -> None:
    m = _meta(["id"])
    with pytest.raises(ChangeRefused):
        changesets.key_where(m, {"id": 1, "v": 2})
    with pytest.raises(ChangeRefused):
        changesets.key_where(m, {"v": 2})
    for bad in (None, True, [1], {"x": 1}):
        with pytest.raises(ChangeRefused):
            changesets.key_where(m, {"id": bad})
    _, params = changesets.key_where(m, {"id": 5})
    assert params == ["5"]


def test_hide_columns() -> None:
    m = _meta(["id"])
    assert m.hide_columns == []
    m.columns["deleted_at"] = ColumnMeta("deleted_at", "timestamptz", "timestamptz", False, False)
    assert m.hide_columns == ["deleted_at"]
    m.columns["hidden_at"] = ColumnMeta("hidden_at", "timestamptz", "timestamptz", False, False)
    m.columns["hidden_by"] = ColumnMeta("hidden_by", "text", "text", False, False)
    assert m.hide_columns == ["hidden_at", "hidden_by"]


def test_person_rows_have_owner_columns() -> None:
    assert changesets.OWNER_COLUMNS["core.note"] == "author_user_id"
    assert changesets.OWNER_COLUMNS["core.scouting_note"] == "author_user_id"
    assert changesets.OWNER_COLUMNS["core.saved_search"] == "user_id"
    assert issubclass(changesets.NotOwner, changesets.ChangeSetError)


def test_other_owner() -> None:
    cols = frozenset({"user_id"})
    assert changesets.other_owner({"user_id": 2}, cols, 1)
    assert not changesets.other_owner({"user_id": 1}, cols, 1)
    # A null person column means a shared row.
    assert not changesets.other_owner({"user_id": None}, cols, 1)
    # A table with no person column has no owner.
    assert not changesets.other_owner({"user_id": 2}, frozenset(), 1)
    # Each person column must name the person.
    both = frozenset({"user_id", "author_user_id"})
    assert changesets.other_owner({"user_id": 1, "author_user_id": 2}, both, 1)


def test_parse_choices() -> None:
    assert parse_choices("CHECK ((status = ANY (ARRAY['active'::text, 'pending'::text])))") == [
        "active",
        "pending",
    ]
    assert parse_choices(
        "CHECK (((state)::text = ANY ((ARRAY['a'::character varying, 'it''s'::character varying])::text[])))"
    ) == ["a", "it's"]
    assert parse_choices("CHECK ((list_price >= 0))") is None
    assert parse_choices("CHECK ((rating IS NULL) OR (entity_type = ANY (ARRAY['listing'::text])))") is None
    assert parse_choices("CHECK ((beds = ANY (ARRAY[1, 2])))") is None


def test_actor_labels() -> None:
    names = {1: "Jason", 2: "Ann"}
    assert actor_label("user:1", names) == "Jason"
    assert actor_label("ai:2:gemini", names) == "Gemini for Ann"
    assert actor_label("ai:2:scout_parser", names) == "Scout AI for Ann"
    assert actor_label("user:9", names) == "user 9"
    assert actor_label("connector:realtyapi-redfin", names) == "Connector realtyapi-redfin"
    assert actor_label(None, names) is None


def test_handler_registry() -> None:
    async def apply(cs, item, choice) -> None:  # noqa: ANN001
        return None

    handler = review.ReviewHandler(apply=apply)
    review.register_handler("aud01_unit", handler)
    try:
        review.register_handler("aud01_unit", handler)  # The same handler again is fine.
        with pytest.raises(ValueError):
            review.register_handler("aud01_unit", review.ReviewHandler(apply=apply))
        item = review.ReviewItem(1, "conflict", {"handler": "aud01_unit"}, "s", "open", None)  # type: ignore[arg-type]
        assert review.get_handler(item) is handler
        d = review.describe(item)
        assert d["has_handler"] and d["choices"] == [{"id": "accept", "label": "Accept"}]
    finally:
        review.unregister_handler("aud01_unit")
    with pytest.raises(ValueError):
        review.register_handler("Bad Key", handler)
    with pytest.raises(ValueError):
        review.register_handler("aud01_empty", review.ReviewHandler(apply=apply, choices=()))
    with pytest.raises(ValueError):
        review.Choice("Bad id", "x")
    # The kind is the key when refs has no handler.
    item = review.ReviewItem(2, "unreviewed_record", {}, "s", "open", None)  # type: ignore[arg-type]
    assert item.handler_key == "unreviewed_record" and review.get_handler(item) is not None


def test_review_create_checks_input_before_the_database() -> None:
    async def run() -> None:
        with pytest.raises(review.ReviewInputError):
            await review.create(None, "nonsense", "x")  # type: ignore[arg-type]
        with pytest.raises(review.ReviewInputError):
            await review.create(None, "conflict", "   ")  # type: ignore[arg-type]

    asyncio.run(run())
