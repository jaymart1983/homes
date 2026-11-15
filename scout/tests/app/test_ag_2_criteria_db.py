"""AG-2 tests against a real database (set SCOUT_TEST_PG_URL, see conftest.py).

The module makes its own database, so that its rows do not change the counts of other tests.

Covered checks (PLAN.md section 13.7 row AG-2, subsystem-ai-agents.md section 12):
- One change gives version + 1 and one audit row.
- A ninth active criterion is refused (service and trigger).
- The UI and an accepted criterion_suggestion give the same audit rows. There is no MCP write tool
  (row AG-2 delta). The unit test checks the MCP tool list.
- An undo restores the earlier criterion values.
More checks: the 3-search limit, the version check of the editor, a sort-only change, the history,
"Test this criterion", a suggestion that changes nothing before accept, and the contract form of snapshot().
"""

from __future__ import annotations

import asyncio
import json
import secrets
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from jsonschema import Draft202012Validator
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from scout.api.config import Settings, load_settings
from scout.core import criteria
from tests.app.conftest import ROLE_PASSWORD, apply_migrations, make_env
from tests.app.test_aud01_db import Person, _person, _skip_without_db

SCOUT_DIR = Path(__file__).resolve().parents[2]
MANIFEST_SCHEMA = SCOUT_DIR / "contracts" / "agent" / "manifest.schema.json"

SEED_SQL = """
INSERT INTO core.listing (address_line, city, state, postal_code, county, address_key, geom, status,
                          list_price, beds, baths, sqft, property_type, source_id, created_by, updated_by)
SELECT g || ' Criteria St', 'Lehi', 'UT', '84043', 'Utah', g || ' criteria st 84043',
       ST_SetSRID(ST_MakePoint(-111.85 + g * 0.0001, 40.39 + g * 0.0001), 4326)::geography,
       'active', 600000 + g * 1000, 4, 3.0, 3000, 'single_family',
       (SELECT id FROM core.source WHERE slug = 'user'), 'migration:ag-2-test', 'migration:ag-2-test'
  FROM generate_series(1, 3) g;

-- The criteria refer to core.saved_search (AG-1 foreign keys, 0811). The tests use the ids 101 to 106
-- and 201 to 299.
INSERT INTO auth.app_user (username, display_name, role) VALUES ('ag2-searcher', 'AG2 searcher', 'member');
INSERT INTO core.saved_search (id, user_id, name, filters, created_via) OVERRIDING SYSTEM VALUE
SELECT n, (SELECT id FROM auth.app_user WHERE username = 'ag2-searcher'), 'AG2 search ' || n, '{}', 'ui'
  FROM (SELECT generate_series(101, 106) UNION ALL SELECT generate_series(201, 299)) AS ids (n);
SELECT setval(pg_get_serial_sequence('core.saved_search', 'id'), 1000);
"""


def crit(key: str, **over: Any) -> dict[str, Any]:
    base = {
        "key": key,
        "label": f"Label {key}",
        "definition": f"Definition of {key}. A photo of the main area shows it.",
        "importance": "nice",
        "weight": 3,
        "where_visible": "interior",
        "not_evidence": None,
        "keywords": ["one", "two"],
        "photo_tags": ["Living"],
    }
    base.update(over)
    return base


@pytest.fixture(scope="module")
def ag2_db() -> Iterator[dict[str, Any]]:
    url = _skip_without_db()
    name = "ag2_" + secrets.token_hex(4)
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name)))
    params = conninfo_to_dict(url)
    params["dbname"] = name
    dsn = make_conninfo(**params)
    try:
        apply_migrations(dsn)
        with psycopg.connect(dsn, autocommit=True) as conn:
            for role in ("scout_app", "scout_explorer", "scout_readonly"):
                conn.execute(
                    sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
                        sql.Identifier(role), sql.Literal(ROLE_PASSWORD)
                    )
                )
            conn.execute(SEED_SQL)  # type: ignore[arg-type]
        yield {
            "dsn": dsn,
            "host": params.get("host", "127.0.0.1"),
            "port": params.get("port", "5432"),
            "name": name,
        }
    finally:
        with psycopg.connect(url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture(scope="module")
def ag2_settings(ag2_db: dict) -> Settings:
    return load_settings(
        make_env(
            SCOUT_DB_HOST=ag2_db["host"], SCOUT_DB_PORT=str(ag2_db["port"]), SCOUT_DB_NAME=ag2_db["name"]
        )
    )


@pytest.fixture(scope="module")
def owner(ag2_settings: Settings, ag2_db: dict) -> Iterator[Person]:
    yield from _person(ag2_settings, ag2_db["dsn"], "admin")


@pytest.fixture(scope="module")
def wife(ag2_settings: Settings, ag2_db: dict) -> Iterator[Person]:
    yield from _person(ag2_settings, ag2_db["dsn"], "member")


@pytest.fixture
def su(ag2_db: dict) -> Iterator[psycopg.Connection]:
    with psycopg.connect(ag2_db["dsn"], autocommit=True) as conn:
        yield conn


def _role_dsn(db: dict, role: str) -> str:
    return make_conninfo(
        host=db["host"], port=db["port"], dbname=db["name"], user=role, password=ROLE_PASSWORD
    )


def _arun(dsn: str, fn: Any) -> Any:
    async def main() -> Any:
        async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as conn:
            return await fn(conn)

    return asyncio.run(main())


def _version(su: psycopg.Connection, search_id: int) -> int:
    row = su.execute(
        "SELECT version FROM core.criteria_version WHERE saved_search_id = %s", (search_id,)
    ).fetchone()
    return int(row[0]) if row else 1


def _audit(su: psycopg.Connection, cs_id: int) -> list[tuple]:
    return su.execute(
        "SELECT actor, channel, table_name, action, field, old_value, new_value FROM ops.audit_log"
        " WHERE change_set_id = %s AND action <> 'undo' ORDER BY id",
        (cs_id,),
    ).fetchall()


def _only_live(su: psycopg.Connection, keep: set[int]) -> None:
    """Remove the live criteria of each other search, so that the 3-search limit leaves room for a test."""
    su.execute(
        "UPDATE core.photo_criterion SET active = false WHERE active AND NOT (saved_search_id = ANY(%s))",
        (sorted(keep),),
    )


def _add(p: Person, search_id: int, c: dict, **body: Any) -> Any:
    return p.post(f"/api/criteria/{search_id}", {"criterion": c, **body})


def _criterion(su: psycopg.Connection, cid: int) -> dict[str, Any]:
    row = su.execute(
        "SELECT label, definition, weight, importance, keywords, active, hidden_at FROM core.photo_criterion"
        " WHERE id = %s",
        (cid,),
    ).fetchone()
    assert row
    keys = ("label", "definition", "weight", "importance", "keywords", "active", "hidden_at")
    return dict(zip(keys, row, strict=True))


# Version and audit ------------------------------------------------------------------------------


def test_one_change_gives_version_plus_one_and_one_audit_row(owner: Person, su: psycopg.Connection) -> None:
    r = _add(owner, 101, crit("big_windows"))
    assert r.status_code == 200, r.text
    added = r.json()
    assert added["created"] is True
    assert added["criteria_version"] == 2, "A new search starts at version 1. The first change gives 2."
    rows = _audit(su, added["change_set_id"])
    assert len(rows) == 1 and rows[0][3] == "insert"
    assert rows[0][:3] == (f"user:{owner.id}", "ui", "core.photo_criterion")

    cid = added["criterion_id"]
    v0 = _version(su, 101)
    r = owner.post(f"/api/criteria/101/{cid}", {"changes": {"label": "Big windows"}})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["criteria_version"] == v0 + 1 == _version(su, 101)
    assert out["changed"] == ["label"]
    rows = _audit(su, out["change_set_id"])
    assert rows == [
        (
            f"user:{owner.id}",
            "ui",
            "core.photo_criterion",
            "update",
            "label",
            "Label big_windows",
            "Big windows",
        )
    ]
    n_cs = su.execute(
        "SELECT count(*) FROM ops.audit_log WHERE change_set_id = %s", (out["change_set_id"],)
    ).fetchone()
    assert n_cs == (1,)

    # A change with the current value is no change: no version change and no change set.
    r = owner.post(f"/api/criteria/101/{cid}", {"changes": {"label": "Big windows"}})
    assert r.status_code == 200 and r.json()["change_set_id"] is None
    assert _version(su, 101) == v0 + 1

    # A change of sort only does not change the screen and keeps the version.
    r = owner.post(f"/api/criteria/101/{cid}", {"changes": {"sort": 5}})
    assert r.status_code == 200 and r.json()["changed"] == ["sort"]
    assert _version(su, 101) == v0 + 1

    # A change of two fields in one save is one change set and one version step, one audit row per field.
    r = owner.post(f"/api/criteria/101/{cid}", {"changes": {"weight": 5, "importance": "must"}})
    assert r.status_code == 200
    assert _version(su, 101) == v0 + 2
    assert sorted(a[4] for a in _audit(su, r.json()["change_set_id"])) == ["importance", "weight"]


def test_ninth_active_criterion_is_refused(owner: Person, ag2_db: dict, su: psycopg.Connection) -> None:
    for i in range(8):
        r = _add(owner, 102, crit(f"c{i}"))
        assert r.status_code == 200, r.text
    v = _version(su, 102)
    r = _add(owner, 102, crit("c8"))
    assert r.status_code == 409 and "8 active" in r.json()["detail"]
    assert _version(su, 102) == v
    assert su.execute("SELECT count(*) FROM core.photo_criterion WHERE saved_search_id = 102").fetchone() == (
        8,
    )

    # The trigger refuses a direct write too (explorer role).
    with psycopg.connect(_role_dsn(ag2_db, "scout_explorer"), autocommit=True) as ex:
        with pytest.raises(psycopg.errors.CheckViolation) as info:
            ex.execute(
                "INSERT INTO core.photo_criterion (saved_search_id, key, label, definition, importance,"
                " where_visible, source_id, created_by, updated_by)"
                " VALUES (102, 'c9', 'x', 'y', 'nice', 'any', (SELECT id FROM core.source WHERE slug='user'),"
                " 'user:1', 'user:1')"
            )
        assert info.value.diag.constraint_name == "photo_criterion_active_limit"

    # A removed criterion frees a place. A removed criterion cannot come back while 8 are live.
    first = su.execute(
        "SELECT id FROM core.photo_criterion WHERE saved_search_id = 102 AND key = 'c0'"
    ).fetchone()
    assert first
    r = owner.post(f"/api/criteria/102/{first[0]}/remove")
    assert r.status_code == 200 and r.json()["changed"] == ["active"]
    assert _add(owner, 102, crit("c8")).status_code == 200
    r = owner.post(f"/api/criteria/102/{first[0]}", {"changes": {"active": True}})
    assert r.status_code == 409
    r = _add(owner, 102, crit("c0"))
    assert r.status_code == 409


def test_only_three_searches_can_have_live_criteria(owner: Person, su: psycopg.Connection) -> None:
    live = su.execute(
        "SELECT count(DISTINCT saved_search_id) FROM core.photo_criterion WHERE active AND hidden_at IS NULL"
    ).fetchone()
    assert live
    for sid in range(201, 201 + max(0, 3 - int(live[0]))):
        assert _add(owner, sid, crit("x")).status_code == 200
    r = _add(owner, 299, crit("x"))
    assert r.status_code == 409 and "3 saved searches" in r.json()["detail"]
    # Clean up: remove the criteria of the extra searches, so that the next tests can add searches.
    for row in su.execute(
        "SELECT saved_search_id, id FROM core.photo_criterion WHERE saved_search_id BETWEEN 201 AND 298"
    ).fetchall():
        assert owner.post(f"/api/criteria/{row[0]}/{row[1]}/remove").status_code == 200


def test_editor_version_check(owner: Person, su: psycopg.Connection) -> None:
    r = _add(owner, 101, crit("versioned"))
    assert r.status_code == 200
    v = r.json()["criteria_version"]
    cid = r.json()["criterion_id"]
    r = owner.post(f"/api/criteria/101/{cid}", {"changes": {"weight": 1}, "expected_version": v - 1})
    assert r.status_code == 409 and "changed after you opened" in r.json()["detail"]
    r = owner.post(f"/api/criteria/101/{cid}", {"changes": {"weight": 1}, "expected_version": v})
    assert r.status_code == 200


def test_bad_input_and_wrong_search(owner: Person, su: psycopg.Connection) -> None:
    assert _add(owner, 101, crit("Bad Key")).status_code == 400
    assert _add(owner, 101, crit("big_windows")).status_code == 400  # A live criterion with this key exists.
    cid = su.execute(
        "SELECT id FROM core.photo_criterion WHERE saved_search_id = 101 AND key = 'big_windows'"
    ).fetchone()
    assert cid
    assert owner.post(f"/api/criteria/102/{cid[0]}", {"changes": {"weight": 1}}).status_code == 404
    assert owner.post(f"/api/criteria/101/{cid[0]}", {"changes": {"key": "other"}}).status_code == 400
    assert owner.post(f"/api/criteria/101/{cid[0]}", {"changes": {}}).status_code == 400


# Undo -------------------------------------------------------------------------------------------


def test_undo_restores_the_earlier_criterion_values(
    owner: Person, wife: Person, su: psycopg.Connection
) -> None:
    r = _add(owner, 103, crit("finished_basement", keywords=["finished basement"]))
    assert r.status_code == 200
    cid = r.json()["criterion_id"]
    before = _criterion(su, cid)
    r = wife.post(
        f"/api/criteria/103/{cid}",
        {
            "changes": {
                "label": "Basement done",
                "definition": "New words.",
                "weight": 5,
                "keywords": ["rec room"],
            }
        },
    )
    assert r.status_code == 200
    cs_id = r.json()["change_set_id"]
    v_after_change = _version(su, 103)
    assert _criterion(su, cid)["label"] == "Basement done"

    r = owner.post(f"/api/changes/{cs_id}/undo")
    assert r.status_code == 200, r.text
    assert _criterion(su, cid) == before
    # The version never goes back. An undo is a new change of the criteria.
    assert _version(su, 103) == v_after_change + 1

    # Undo of a removal brings the criterion back.
    r = owner.post(f"/api/criteria/103/{cid}/remove")
    assert _criterion(su, cid)["active"] is False
    assert owner.post(f"/api/changes/{r.json()['change_set_id']}/undo").status_code == 200
    assert _criterion(su, cid)["active"] is True

    # Undo of an add hides the criterion. A hidden criterion is not live. The same key can come back.
    r = _add(owner, 103, crit("mountain_view", where_visible="view"))
    new_id = r.json()["criterion_id"]
    assert owner.post(f"/api/changes/{r.json()['change_set_id']}/undo").status_code == 200
    assert _criterion(su, new_id)["hidden_at"] is not None
    detail = owner.get("/api/criteria/103").json()
    assert [c["live"] for c in detail["criteria"] if c["id"] == new_id] == [False]
    assert owner.post(f"/api/criteria/103/{new_id}", {"changes": {"weight": 2}}).status_code == 400
    r = _add(owner, 103, crit("mountain_view", where_visible="view", label="View from the yard"))
    assert r.status_code == 200 and r.json()["criterion_id"] == new_id and r.json()["created"] is False
    row = _criterion(su, new_id)
    assert row["hidden_at"] is None and row["active"] is True and row["label"] == "View from the yard"


def test_history_lists_change_sets_with_undo(owner: Person, wife: Person) -> None:
    detail = owner.get("/api/criteria/103").json()
    hist = detail["history"]
    assert hist, "The editor must show the change history."
    assert hist[0]["at"] >= hist[-1]["at"]
    labels = {h["actor_label"] for h in hist}
    assert any(lbl and lbl.upper() == lbl for lbl in labels)  # Test users have upper-case display names.
    undone = [h for h in hist if h["undone_at"]]
    assert undone and all(not h["can_undo"] for h in undone)
    assert any(h["can_undo"] for h in hist)
    for h in hist:
        for ch in h["changes"]:
            if ch["action"] == "insert":
                assert set(ch["new_value"]) == {*criteria.SCREEN_FIELDS, "active", "sort"}


# Suggestions (send_to_scout) --------------------------------------------------------------------


def _suggest(db: dict, search_id: int, action: str, **kw: Any) -> int:
    return _arun(_role_dsn(db, "scout_app"), lambda conn: criteria.suggest(conn, search_id, action, **kw))


def test_ui_and_accepted_suggestion_give_the_same_audit_rows(
    owner: Person, ag2_db: dict, su: psycopg.Connection
) -> None:
    # Add: the UI on search 104, the suggestion on search 105, with the same values.
    _only_live(su, {104, 105})
    v105 = _version(su, 105)
    item = _suggest(ag2_db, 105, "add", criterion=crit("open_kitchen"), extra_refs={"submission_item_id": 9})
    # A suggestion never changes core.photo_criterion before a person accepts it.
    assert su.execute("SELECT count(*) FROM core.photo_criterion WHERE saved_search_id = 105").fetchone() == (
        0,
    )
    assert _version(su, 105) == v105
    ref = su.execute(
        "SELECT kind, state, summary, refs FROM ops.review_item WHERE id = %s", (item,)
    ).fetchone()
    assert ref and ref[0] == "criterion_suggestion" and ref[1] == "open"
    assert "Label open_kitchen" not in ref[2]
    assert ref[3]["submission_item_id"] == 9 and ref[3]["criterion"]["key"] == "open_kitchen"

    ui = _add(owner, 104, crit("open_kitchen")).json()
    acc = owner.post(f"/api/review/{item}/accept")
    assert acc.status_code == 200, acc.text
    acc_cs = acc.json()["change_set_id"]
    assert acc_cs is not None

    def norm(rows: list[tuple]) -> list[tuple]:
        out = []
        for actor, channel, table, action, fld, old, new in rows:
            if isinstance(new, dict):
                new = {
                    k: v
                    for k, v in new.items()
                    if k in (*criteria.SCREEN_FIELDS, "active", "sort", "created_by")
                }
            out.append((actor, channel, table, action, fld, old, new))
        return out

    assert norm(_audit(su, ui["change_set_id"])) == norm(_audit(su, acc_cs))
    assert _version(su, 105) == v105 + 1

    # Change: the same patch through the UI and through an accepted suggestion.
    id104 = ui["criterion_id"]
    id105 = su.execute(
        "SELECT id FROM core.photo_criterion WHERE saved_search_id = 105 AND key = 'open_kitchen'"
    ).fetchone()[0]
    patch = {"label": "Open kitchen", "weight": 4, "not_evidence": "Dining room only."}
    item = _suggest(ag2_db, 105, "change", criterion_id=id105, criterion=patch)
    ui_cs = owner.post(f"/api/criteria/104/{id104}", {"changes": patch}).json()["change_set_id"]
    acc_cs = owner.post(f"/api/review/{item}/accept").json()["change_set_id"]
    assert _audit(su, ui_cs) == _audit(su, acc_cs)
    assert len(_audit(su, ui_cs)) == 3

    # Remove.
    item = _suggest(ag2_db, 105, "remove", criterion_id=id105)
    ui_cs = owner.post(f"/api/criteria/104/{id104}/remove").json()["change_set_id"]
    acc_cs = owner.post(f"/api/review/{item}/accept").json()["change_set_id"]
    assert _audit(su, ui_cs) == _audit(su, acc_cs)

    # The undo of an accepted suggestion restores the criterion.
    assert owner.post(f"/api/changes/{acc_cs}/undo").status_code == 200
    assert _criterion(su, id105)["active"] is True


def test_suggestion_reject_and_bad_suggestion(owner: Person, ag2_db: dict, su: psycopg.Connection) -> None:
    _only_live(su, {105, 106})
    v = _version(su, 105)
    item = _suggest(ag2_db, 105, "add", criterion=crit("garage_shop"))
    assert owner.post(f"/api/review/{item}/reject").status_code == 200
    assert su.execute(
        "SELECT count(*) FROM core.photo_criterion WHERE saved_search_id = 105 AND key = 'garage_shop'"
    ).fetchone() == (0,)
    assert _version(su, 105) == v

    with pytest.raises(criteria.CriteriaInputError):
        _suggest(ag2_db, 105, "add", criterion={"label": "free text only"})
    with pytest.raises(criteria.CriterionNotFound):
        _suggest(ag2_db, 105, "remove", criterion_id=987654)

    # A suggestion that breaks a limit at accept time gives 400. The review item stays open.
    for i in range(8):
        _add(owner, 106, crit(f"f{i}"))
    item = _suggest(ag2_db, 106, "add", criterion=crit("ninth"))
    r = owner.post(f"/api/review/{item}/accept")
    assert r.status_code == 400 and "8 active" in r.json()["detail"]
    state = su.execute("SELECT state FROM ops.review_item WHERE id = %s", (item,)).fetchone()
    assert state == ("open",)


# Read API, snapshot, "Test this criterion" -------------------------------------------------------


def test_search_list_and_detail(owner: Person) -> None:
    r = owner.get("/api/criteria")
    assert r.status_code == 200
    body = r.json()
    assert body["limits"] == {"max_active": 8, "max_searches": 3}
    by_id = {s["saved_search_id"]: s for s in body["searches"]}
    assert by_id[106]["live_count"] == 8 and by_id[106]["ai_screen"] is True
    assert by_id[101]["ai_screen"] is False and by_id[101]["total_count"] >= 2
    detail = owner.get("/api/criteria/106").json()
    assert detail["live_count"] == 8 and detail["max_active"] == 8
    assert detail["criteria_version"] == by_id[106]["criteria_version"]
    assert owner.get("/api/criteria/0").status_code == 422


def test_snapshot_has_the_contract_form(ag2_db: dict) -> None:
    snap = _arun(_role_dsn(ag2_db, "scout_app"), lambda conn: criteria.snapshot(conn, 106))
    assert len(snap["criteria"]) == 8
    schema = json.loads(MANIFEST_SCHEMA.read_text(encoding="utf-8"))
    sub = {"$schema": schema.get("$schema"), "$defs": schema["$defs"], "$ref": "#/$defs/search"}
    Draft202012Validator(sub).validate({**snap, "name": "Utah main"})


def test_recent_verdicts(owner: Person, su: psycopg.Connection) -> None:
    cid = su.execute(
        "SELECT id FROM core.photo_criterion WHERE saved_search_id = 101 AND key = 'big_windows'"
    ).fetchone()[0]
    job = su.execute(
        "INSERT INTO jobs.agent_job (kind, origin, requested_by)"
        " VALUES ('candidate_screen', 'schedule', 'schedule') RETURNING id"
    ).fetchone()[0]
    run = su.execute(
        "INSERT INTO jobs.agent_run (job_id, task) VALUES (%s, 'candidates') RETURNING id", (job,)
    ).fetchone()[0]
    listing = su.execute("SELECT id FROM core.listing WHERE address_key = '1 criteria st 84043'").fetchone()[
        0
    ]
    for verdict in ("unclear", "yes"):
        su.execute(
            "INSERT INTO core.photo_finding (listing_id, criterion_id, run_id, stage, model,"
            " criteria_version, photo_set, verdict, confidence, evidence, reason, source)"
            " VALUES (%s, %s, %s, 'screen', 'claude-haiku-5-5', 2, 'abc', %s, 'high',"
            " '[{\"photo_key\": \"1_1_1\", \"seq\": 1}]', 'Wall of windows <b>in</b> photo 1.', 'photo')",
            (listing, cid, run, verdict),
        )
    r = owner.get(f"/api/criteria/101/{cid}/recent")
    assert r.status_code == 200
    rows = r.json()["verdicts"]
    assert len(rows) == 1 and rows[0]["verdict"] == "yes" and rows[0]["address_line"] == "1 Criteria St"
    assert owner.get(f"/api/criteria/102/{cid}/recent").status_code == 404


def test_member_needs_a_session_and_csrf(ag2_settings: Settings) -> None:
    from fastapi.testclient import TestClient

    from scout.api.app import create_app
    from tests.app.conftest import ORIGIN

    with TestClient(create_app(ag2_settings), base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        assert c.get("/api/criteria").status_code == 401
        assert c.post("/api/criteria/101", json={"criterion": crit("x")}).status_code == 401


def test_csrf_is_required(owner: Person) -> None:
    r = owner.c.post("/api/criteria/101", json={"criterion": crit("no_csrf")})
    assert r.status_code == 403
