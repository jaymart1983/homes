"""AG-9 tests against a real database (set SCOUT_TEST_PG_URL, see conftest.py).

The module makes its own database, so that its rows do not change the counts of other tests.

Covered checks (PLAN.md section 13.7 row AG-9, subsystem-ai-agents.md section 12 row AG-9):
- The lists New (with its filters), Weak matches, Favorite and Not for us return the right rows.
- Each card has the fixed label. Each chip has its verdict and its evidence photos.
- An evidence photo follows its photo_key after a reorder. A gone photo gives "removed".
- "Favorite" writes the mark of the person and one research job. A second favorite adds no job.
- "Not for us" writes the mark of the person and no job.
- A decision on a weak match creates the candidate row.
- "Wrong" writes one feedback row. "Wrong" off removes it.
- The research view has each section in order. An allowlisted source is a link. Each other source is not.
- No response holds a portal URL or a source photo URL.
- PUT /api/marks runs the favorite hook.
- Settings > AI agents: queue length, expired count, last run, session link, wrong share.
"""

from __future__ import annotations

import base64
import os
import secrets
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.types.json import Jsonb

from scout.api.app import create_app
from scout.api.config import Settings, load_settings
from scout.core import candidates as cand
from scout.ingest.photo_keys import photo_set_hash
from tests.app.conftest import ORIGIN, ROLE_PASSWORD, apply_migrations, make_env, make_user
from tests.app.test_aud01_db import Person, _csrf, _person, _skip_without_db

SEARCH = 501
PHOTO = "https://ssl.cdn-redfin.com/photo/92/bigphoto/123/{n}_{i}.jpg"

SEED_SQL = """
INSERT INTO core.source (slug, name, kind) VALUES ('user', 'Scout users', 'user')
  ON CONFLICT (slug) DO NOTHING;
-- Listings 1 to 9. Listing 7 is hidden.
INSERT INTO core.listing (address_line, city, state, postal_code, county, address_key, geom, status,
                          list_price, beds, baths, sqft, property_type, list_date, source_id, created_by,
                          updated_by, hidden_at, hidden_by)
SELECT g || ' Inbox St', 'Lehi', 'UT', '84043', 'Utah', g || ' inbox st 84043',
       ST_SetSRID(ST_MakePoint(-111.85 + g * 0.001, 40.39 + g * 0.001), 4326)::geography,
       'active', 700000 + g * 10000, 4, 3.0, 3000, 'single_family', DATE '2026-11-01' + g,
       (SELECT id FROM core.source WHERE slug = 'user'), 'migration:ag-9-test', 'migration:ag-9-test',
       CASE WHEN g = 7 THEN now() END, CASE WHEN g = 7 THEN 'user:1' END
  FROM generate_series(1, 9) g;
"""

REPORT_ITEMS = [
    {"key": "s1", "section": "summary", "type": "text", "text": "Good light in the main rooms."},
    {"key": "p1", "section": "photos", "type": "photo", "text": "Stain.", "photo_keys": ["k8_a", "k8_gone"]},
    {"key": "i1", "section": "street", "type": "interpretation", "text": "Low lot.", "refs": ["flood.zone"]},
    {
        "key": "n1",
        "section": "news",
        "type": "web",
        "text": "The city plans a road change.",
        "url": "https://www.slc.gov/planning/agenda-1",
        "accessed": "2026-11-15",
        "unverified_source": False,
    },
    {
        "key": "n2",
        "section": "news",
        "type": "web",
        "text": "A blog names a new store.",
        "url": "https://blog.example.org/store",
        "accessed": "2026-11-15",
        "unverified_source": True,
    },
    {
        "key": "n3",
        "section": "sources",
        "type": "web",
        "text": "A portal page.",
        "url": "https://www.redfin.com/UT/Lehi/8-Inbox-St/home/1",
        "accessed": "2026-11-15",
        "unverified_source": False,
    },
    {"key": "g1", "section": "gaps", "type": "gap", "text": "No basement photo."},
]  # fmt: skip


def _one(conn: psycopg.Connection, query: str, params: Any = None) -> Any:
    row = conn.execute(query, params).fetchone()  # type: ignore[arg-type]
    assert row is not None
    return row[0]


def _seed_results(su: psycopg.Connection) -> dict[str, Any]:
    src = _one(su, "SELECT id FROM core.source WHERE slug = 'user'")
    # The agent tables refer to core.saved_search (AG-1 foreign keys). The search needs a person.
    searcher = _one(su, "SELECT id FROM auth.app_user WHERE username = %s", (make_user(su),))
    su.execute(
        "INSERT INTO core.saved_search (id, user_id, name, filters, created_via) OVERRIDING SYSTEM VALUE"
        " VALUES (%s, %s, 'AG-9 search', '{}', 'ui')",
        (SEARCH, searcher),
    )
    crit = {}
    for key, importance, weight, sort in (("big_windows", "must", 4, 1), ("mountain_view", "nice", 3, 2)):
        crit[key] = _one(
            su,
            "INSERT INTO core.photo_criterion (saved_search_id, key, label, definition, importance, weight,"
            " where_visible, sort, source_id, created_by, updated_by)"
            " VALUES (%s, %s, %s, %s, %s, %s, 'any', %s, %s, 'user:1', 'user:1') RETURNING id",
            (
                SEARCH,
                key,
                key.replace("_", " ").title(),
                f"Definition of {key}.",
                importance,
                weight,
                sort,
                src,
            ),
        )
    job = _one(
        su,
        "INSERT INTO jobs.agent_job (kind, origin, requested_by, state, fired_at, finished_at)"
        " VALUES ('candidate_screen', 'schedule', 'schedule', 'done', now(), now()) RETURNING id",
    )
    run = _one(
        su,
        "INSERT INTO jobs.agent_run"
        " (job_id, task, finished_at, outcome, items_claimed, items_done, session_url)"
        " VALUES (%s, 'candidates', now(), 'ok', 6, 6, 'https://claude.ai/code/session_ag9') RETURNING id",
        (job,),
    )
    # Photos. Listing 1: the key k1_a moved from position 0 to position 2. The key k1_gone is gone.
    photos = [(1, 0, "k1_c", False), (1, 1, "k1_b", False), (1, 2, "k1_a", False), (1, 3, "k1_gone", True),
              (8, 0, "k8_a", False), (8, 1, "k8_gone", True), (2, 0, "k2_a", False)]  # fmt: skip
    for lid, seq, key, gone in photos:
        su.execute(
            "INSERT INTO core.listing_photo (listing_id, seq, url_medium, photo_key, gone_at, source_id,"
            " created_by, updated_by) VALUES (%s, %s, %s, %s, CASE WHEN %s THEN now() END, %s, 'x:1', 'x:1')",
            (lid, seq, PHOTO.format(n=lid, i=seq), key, gone, src),
        )

    def finding(
        lid: int, c: str, stage: str, verdict: str, conf: str, evidence: list, source: str = "photo"
    ) -> int:
        return _one(
            su,
            "INSERT INTO core.photo_finding"
            " (listing_id, criterion_id, run_id, stage, model, criteria_version,"
            " photo_set, verdict, confidence, evidence, reason, source)"
            " VALUES (%s, %s, %s, %s, 'claude-opus-5-5', 1, 'set-aaaaaaaa', %s, %s, %s, %s, %s) RETURNING id",
            (lid, crit[c], run, stage, verdict, conf, Jsonb(evidence), f"Reason {verdict} for {c}.", source),
        )

    f: dict[str, int] = {}
    f["1_screen"] = finding(1, "big_windows", "screen", "unclear", "low", [])
    f["1_win"] = finding(
        1, "big_windows", "verify", "yes", "high", [{"photo_key": "k1_a", "seq": 0, "region": "left half"}]
    )
    f["1_view"] = finding(
        1, "mountain_view", "screen", "unclear", "medium", [{"photo_key": "k1_gone", "seq": 3}]
    )
    f["2_win"] = finding(2, "big_windows", "screen", "not_shown", "medium", [])
    f["3_win"] = finding(3, "big_windows", "screen", "no", "high", [{"photo_key": "k3_x", "seq": 0}])
    f["3_view"] = finding(3, "mountain_view", "screen", "yes", "medium", [], "text")
    f["4_win"] = finding(4, "big_windows", "screen", "unclear", "low", [])

    def candidate(lid: int, state: str, verified: bool, not_shown: bool, score: int, by: str | None) -> None:
        su.execute(
            "INSERT INTO core.candidate (listing_id, saved_search_id, state, verified, not_shown, score,"
            " first_reviewed_at, last_reviewed_at, decided_by, decided_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, now(), now(), %s,"
            " CASE WHEN %s::text IS NOT NULL THEN now() END)",
            (lid, SEARCH, state, verified, not_shown, score, by, by),
        )

    candidate(1, "new", True, False, 6, None)
    candidate(2, "new", False, True, 2, None)
    candidate(5, "favorite", True, False, 5, "user:1")
    candidate(6, "not_for_us", True, False, 4, "user:1")
    candidate(7, "new", True, False, 9, None)

    def item(lid: int, state: str, result: str | None, n: int = 0) -> None:
        su.execute(
            "INSERT INTO core.screen_item"
            " (listing_id, saved_search_id, criteria_version, photo_set, had_text,"
            " reason, state, result, run_id, expired_at)"
            " VALUES (%s, %s, 1, %s, true, 'new', %s, %s, %s, CASE WHEN %s = 'expired' THEN now() END)",
            (lid, SEARCH, f"set-aaaaaaa{n}", state, result, run, state),
        )

    item(1, "verified", "match")
    item(2, "screened", "not_shown")
    item(3, "screened", "weak")
    item(4, "screened", "low_score")
    item(9, "pool", None)
    item(9, "expired", None, 1)
    item(9, "expired", None, 2)

    rjob = _one(
        su,
        "INSERT INTO jobs.agent_job (kind, listing_id, origin, requested_by, state, finished_at)"
        " VALUES ('favorite_research', 8, 'button', 'user:1', 'done', now()) RETURNING id",
    )
    report = _one(
        su,
        "INSERT INTO core.research_report"
        " (listing_id, job_id, model, photo_set, items, word_count, source_count)"
        " VALUES (8, %s, 'claude-opus-5-5', 'set-aaaaaaaa', %s, 30, 3) RETURNING id",
        (rjob, Jsonb(REPORT_ITEMS)),
    )
    return {"crit": crit, "findings": f, "report": report, "run": run}


@pytest.fixture(scope="module")
def db() -> Iterator[dict[str, Any]]:
    url = _skip_without_db()
    name = "ag9_" + secrets.token_hex(4)
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name)))
    params = conninfo_to_dict(url)
    params["dbname"] = name
    dsn = make_conninfo(**params)
    old_key = os.environ.get("SCOUT_IMG_PROXY_KEY")
    os.environ["SCOUT_IMG_PROXY_KEY"] = base64.b64encode(secrets.token_bytes(32)).decode()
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
            seeded = _seed_results(conn)
        yield {
            "dsn": dsn,
            "host": params.get("host", "127.0.0.1"),
            "port": params.get("port", "5432"),
            "name": name,
            **seeded,
        }
    finally:
        if old_key is None:
            os.environ.pop("SCOUT_IMG_PROXY_KEY", None)
        else:
            os.environ["SCOUT_IMG_PROXY_KEY"] = old_key
        with psycopg.connect(url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture(scope="module")
def settings(db: dict) -> Settings:
    return load_settings(
        make_env(SCOUT_DB_HOST=db["host"], SCOUT_DB_PORT=str(db["port"]), SCOUT_DB_NAME=db["name"])
    )


@pytest.fixture(scope="module")
def owner(settings: Settings, db: dict) -> Iterator[Person]:
    yield from _person(settings, db["dsn"], "admin")


@pytest.fixture(scope="module")
def wife(settings: Settings, db: dict) -> Iterator[Person]:
    yield from _person(settings, db["dsn"], "member")


@pytest.fixture
def su(db: dict) -> Iterator[psycopg.Connection]:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        yield conn


def _put(p: Person, path: str, body: Any) -> Any:
    return p.c.put(path, json=body, headers=_csrf(p.c))


def _ids(body: dict) -> list[int]:
    return [i["listing"]["id"] for i in body["items"]]


def _state(p: Person, listing_id: int, state: str, search: int = SEARCH) -> Any:
    return p.post(
        "/api/candidates/state", {"listing_id": listing_id, "saved_search_id": search, "state": state}
    )


def _jobs(su: psycopg.Connection, listing_id: int) -> list[tuple]:
    return su.execute(
        "SELECT origin, state, requested_by, not_before - created_at FROM jobs.agent_job"
        " WHERE listing_id = %s AND kind = 'favorite_research' ORDER BY id",
        (listing_id,),
    ).fetchall()


def _note(su: psycopg.Connection, listing_id: int, user_id: int) -> tuple | None:
    return su.execute(
        "SELECT is_favorite, dismissed, via FROM core.note"
        " WHERE entity_type = 'listing' AND entity_id = %s AND author_user_id = %s AND deleted_at IS NULL",
        (listing_id, user_id),
    ).fetchone()


# Access ---------------------------------------------------------------------------------------------


def test_each_route_needs_a_session_and_a_change_needs_csrf(settings: Settings, owner: Person) -> None:
    with TestClient(create_app(settings), base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        for path in (
            "/api/candidates",
            "/api/candidates/counts",
            "/api/listings/8/research",
            "/api/listings/1/photo-keys",
            "/api/agents/status",
        ):
            assert c.get(path).status_code == 401, path
        body = {"listing_id": 1, "saved_search_id": SEARCH, "state": "favorite"}
        assert c.post("/api/candidates/state", json=body).status_code == 401
        assert c.put("/api/findings/1/feedback", json={"wrong": True}).status_code == 401
        assert c.post("/api/listings/8/research").status_code == 401
    # A session with no CSRF token cannot change a candidate.
    assert owner.c.post("/api/candidates/state", json=body).status_code == 403


# Lists ----------------------------------------------------------------------------------------------


def test_lists_and_filters_show_the_right_rows(owner: Person) -> None:
    new = owner.get("/api/candidates").json()
    assert _ids(new) == [1, 2]  # Sort by score. The hidden listing 7 is not in the list.
    assert new["counts"] == {"new": 2, "weak": 2, "favorite": 1, "not_for_us": 1}
    assert _ids(owner.get("/api/candidates", filter="verified").json()) == [1]
    assert _ids(owner.get("/api/candidates", filter="screen_only").json()) == [2]
    assert _ids(owner.get("/api/candidates", filter="not_shown").json()) == [2]
    weak = owner.get("/api/candidates", list="weak").json()
    assert sorted(_ids(weak)) == [3, 4]
    assert {i["result"] for i in weak["items"]} == {"weak", "low_score"}
    assert all(i["candidate_id"] is None and i["state"] is None for i in weak["items"])
    assert _ids(owner.get("/api/candidates", list="favorite").json()) == [5]
    assert _ids(owner.get("/api/candidates", list="not_for_us").json()) == [6]
    assert owner.get("/api/candidates", list="other").status_code == 422
    assert owner.get("/api/candidates/counts").json()["counts"]["new"] == 2
    # Paging keeps the order.
    first = owner.get("/api/candidates", limit=1).json()
    assert _ids(first) == [1] and first["next_cursor"]
    assert _ids(owner.get("/api/candidates", limit=1, cursor=first["next_cursor"]).json()) == [2]
    assert owner.get("/api/candidates", cursor="junk").status_code == 409


def test_cards_have_the_label_chips_and_evidence(owner: Person, db: dict) -> None:
    r = owner.get("/api/candidates")
    body = r.json()
    assert all(i["label"] == "AI finding. Check the photo." for i in body["items"])
    one, two = body["items"]
    assert one["verified"] is True and two["verified"] is False and two["not_shown"] is True
    assert one["reason"] == "new" and one["saved_search_id"] == SEARCH
    chips = {c["key"]: c for c in one["chips"]}
    assert list(chips) == ["big_windows", "mountain_view"]
    win = chips["big_windows"]
    # The verify finding replaces the screen finding of the same criterion.
    assert win["finding_id"] == db["findings"]["1_win"] and win["stage"] == "verify"
    assert (win["verdict"], win["confidence"], win["model"]) == ("yes", "high", "claude-opus-5-5")
    # The key k1_a was at position 0 at the review. It is at position 2 now.
    assert win["evidence"] == [
        {
            "photo_key": "k1_a",
            "status": "ok",
            "seq": 2,
            "seq_at_review": 0,
            "region": "left half",
            "box": None,
        }
    ]
    assert win["photo_removed"] is False
    view = chips["mountain_view"]
    assert view["verdict"] == "unclear" and view["photo_removed"] is True
    assert view["evidence"][0]["status"] == "removed" and view["reason"]
    assert two["chips"][0]["verdict"] == "not_shown"
    weak = {i["listing"]["id"]: i for i in owner.get("/api/candidates", list="weak").json()["items"]}
    assert [c["verdict"] for c in weak[3]["chips"]] == ["no", "yes"]
    # The cover is a signed proxy URL. No response holds a source photo URL.
    assert one["cover"]["medium"].startswith("https://img.scoutguide.net/r/m/photo/")
    assert "cdn-redfin" not in r.text and "redfin.com" not in r.text


def test_photo_keys_follow_the_position(owner: Person) -> None:
    body = owner.get("/api/listings/1/photo-keys").json()
    assert body["keys"]["k1_a"] == {"seq": 2, "status": "ok"}
    assert body["keys"]["k1_gone"] == {"seq": None, "status": "removed"}
    assert owner.get("/api/listings/7/photo-keys").status_code == 404


# Decisions ------------------------------------------------------------------------------------------


def test_favorite_writes_a_mark_and_one_job(owner: Person, wife: Person, su: psycopg.Connection) -> None:
    r = _state(wife, 1, "favorite")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["candidate"]["state"] == "favorite" and body["job"]["created"] is True
    assert body["mark"]["is_favorite"] is True
    assert body["research"]["text"] == "Research queued"
    assert _note(su, 1, wife.id) == (True, False, "ui")
    assert _jobs(su, 1) == [("favorite", "queued", f"user:{wife.id}", timedelta(minutes=10))]
    assert su.execute(
        "SELECT state, decided_by, decided_at IS NOT NULL FROM core.candidate WHERE listing_id = 1"
    ).fetchone() == ("favorite", f"user:{wife.id}", True)
    audit = su.execute(
        "SELECT actor, field, old_value, new_value FROM ops.audit_log WHERE table_name = 'core.candidate'"
        " AND row_id = (SELECT id::text FROM core.candidate WHERE listing_id = 1)"
    ).fetchall()
    assert audit == [(f"user:{wife.id}", "state", "new", "favorite")]
    # The second person adds a mark and no job.
    again = _state(owner, 1, "favorite").json()
    assert again["job"] is None and again["research"]["code"] == "queued"
    assert len(_jobs(su, 1)) == 1 and _note(su, 1, owner.id) == (True, False, "ui")
    fav = owner.get("/api/candidates", list="favorite").json()
    assert sorted(_ids(fav)) == [1, 5]
    card = next(i for i in fav["items"] if i["listing"]["id"] == 1)
    assert card["research"]["code"] == "queued" and card["decided_by"]
    assert {m["user_id"] for m in card["marks"] if m["is_favorite"]} == {owner.id, wife.id}


def test_new_clears_the_decision_and_the_own_mark_only(
    owner: Person, wife: Person, su: psycopg.Connection
) -> None:
    r = _state(wife, 1, "new")
    assert r.status_code == 200, r.text
    assert su.execute(
        "SELECT state, decided_by, decided_at FROM core.candidate WHERE listing_id = 1"
    ).fetchone() == ("new", None, None)
    assert _note(su, 1, wife.id) == (False, False, "ui")
    assert _note(su, 1, owner.id) == (True, False, "ui")
    assert 1 in _ids(owner.get("/api/candidates").json())


def test_not_for_us_writes_the_mark_and_no_job(owner: Person, su: psycopg.Connection) -> None:
    body = _state(owner, 2, "not_for_us").json()
    assert body["candidate"]["state"] == "not_for_us" and body["job"] is None
    assert body["mark"]["dismissed"] is True and body["mark"]["is_favorite"] is False
    assert _note(su, 2, owner.id) == (False, True, "ui")
    assert _jobs(su, 2) == []
    assert sorted(_ids(owner.get("/api/candidates", list="not_for_us").json())) == [2, 6]


def test_weak_match_decision_creates_the_candidate(owner: Person, su: psycopg.Connection) -> None:
    assert _state(owner, 4, "new").status_code == 409
    assert su.execute("SELECT count(*) FROM core.candidate WHERE listing_id = 4").fetchone() == (0,)
    body = _state(owner, 3, "favorite").json()
    # mountain_view yes with medium confidence: weight 3. big_windows no: 0.
    assert body["candidate"] == {
        "candidate_id": body["candidate"]["candidate_id"],
        "listing_id": 3,
        "saved_search_id": SEARCH,
        "state": "favorite",
        "verified": False,
        "not_shown": False,
        "score": 3,
        "decided_at": body["candidate"]["decided_at"],
        "created": True,
    }
    assert _note(su, 3, owner.id) == (True, False, "ui") and len(_jobs(su, 3)) == 1
    assert _ids(owner.get("/api/candidates", list="weak").json()) == [4]


def test_decision_errors(owner: Person) -> None:
    assert _state(owner, 9, "favorite").status_code == 404  # Not a candidate and not a weak match.
    assert _state(owner, 7, "favorite").status_code == 404  # Hidden listing.
    assert _state(owner, 1, "favorite", search=999).status_code == 404
    assert _state(owner, 1, "maybe").status_code == 422
    r = owner.post("/api/candidates/state", {"listing_id": "1", "saved_search_id": SEARCH, "state": "new"})
    assert r.status_code == 422


def test_put_mark_runs_the_favorite_hook(owner: Person, su: psycopg.Connection) -> None:
    r = _put(owner, "/api/marks/listing/9", {"is_favorite": True})
    assert r.status_code == 200 and r.json()["mark"]["is_favorite"] is True
    assert [j[:3] for j in _jobs(su, 9)] == [("favorite", "queued", f"user:{owner.id}")]
    _put(owner, "/api/marks/listing/9", {"is_favorite": False})
    _put(owner, "/api/marks/listing/9", {"is_favorite": True})
    assert len(_jobs(su, 9)) == 1
    # A mark that is not a favorite queues nothing.
    _put(owner, "/api/marks/listing/6", {"rating": -2})
    assert _jobs(su, 6) == []


def _finish_with_report(su: psycopg.Connection, listing_id: int, photo_set: str) -> None:
    """Set the open research job of the listing to done and add its report."""
    job = _one(
        su,
        "UPDATE jobs.agent_job SET state = 'done', fired_at = now(), finished_at = now()"
        " WHERE listing_id = %s AND kind = 'favorite_research' AND state = 'queued' RETURNING id",
        (listing_id,),
    )
    su.execute(
        "INSERT INTO core.research_report"
        " (listing_id, job_id, model, photo_set, items, word_count, source_count)"
        " VALUES (%s, %s, 'claude-opus-5-5', %s, '[]', 0, 0)",
        (listing_id, job, photo_set),
    )


def test_favorite_after_a_report_adds_no_job(owner: Person, wife: Person, su: psycopg.Connection) -> None:
    # Design 3.2: a favorite from the second person adds no job, also after the first job is done.
    # A new automatic job needs a changed photo set or a report older than 30 days.
    lid = 5
    assert _put(wife, f"/api/marks/listing/{lid}", {"is_favorite": True}).status_code == 200
    assert len(_jobs(su, lid)) == 1
    _finish_with_report(su, lid, photo_set_hash([]))
    assert _put(owner, f"/api/marks/listing/{lid}", {"is_favorite": True}).status_code == 200
    assert len(_jobs(su, lid)) == 1
    # One person only: "Back to New" and a new favorite with the same photo set add no job.
    _put(wife, f"/api/marks/listing/{lid}", {"is_favorite": False})
    _put(owner, f"/api/marks/listing/{lid}", {"is_favorite": False})
    _put(owner, f"/api/marks/listing/{lid}", {"is_favorite": True})
    assert len(_jobs(su, lid)) == 1
    # A changed photo set queues a new job.
    su.execute(
        "INSERT INTO core.listing_photo (listing_id, seq, url_medium, photo_key, source_id, created_by,"
        " updated_by) VALUES (%s, 0, %s, 'k5_a', (SELECT id FROM core.source WHERE slug = 'user'),"
        " 'x:1', 'x:1')",
        (lid, PHOTO.format(n=lid, i=0)),
    )
    _put(owner, f"/api/marks/listing/{lid}", {"is_favorite": False})
    _put(owner, f"/api/marks/listing/{lid}", {"is_favorite": True})
    assert [j[:2] for j in _jobs(su, lid)] == [("favorite", "done"), ("favorite", "queued")]
    _finish_with_report(su, lid, photo_set_hash(["k5_a"]))
    _put(owner, f"/api/marks/listing/{lid}", {"is_favorite": False})
    _put(owner, f"/api/marks/listing/{lid}", {"is_favorite": True})
    assert len(_jobs(su, lid)) == 2
    # A report older than 30 days queues a new job.
    su.execute(
        "UPDATE core.research_report SET created_at = now() - interval '31 days' WHERE listing_id = %s",
        (lid,),
    )
    _put(owner, f"/api/marks/listing/{lid}", {"is_favorite": False})
    _put(owner, f"/api/marks/listing/{lid}", {"is_favorite": True})
    assert [j[1] for j in _jobs(su, lid)] == ["done", "done", "queued"]


# Feedback -------------------------------------------------------------------------------------------


def test_wrong_writes_feedback_and_off_removes_it(
    owner: Person, wife: Person, db: dict, su: psycopg.Connection
) -> None:
    fid = db["findings"]["1_win"]
    r = _put(owner, f"/api/findings/{fid}/feedback", {"wrong": True, "note": "This is a bonus room."})
    assert r.status_code == 200 and r.json()["my_feedback"] == "wrong"
    assert su.execute(
        "SELECT user_id, verdict, note, via FROM core.finding_feedback WHERE finding_id = %s", (fid,)
    ).fetchall() == [(owner.id, "wrong", "This is a bonus room.", "ui")]
    _put(owner, f"/api/findings/{fid}/feedback", {"wrong": True})
    assert su.execute(
        "SELECT count(*) FROM core.finding_feedback WHERE finding_id = %s", (fid,)
    ).fetchone() == (1,)

    def chip(p: Person) -> dict:
        items = p.get("/api/candidates").json()["items"]
        return next(c for i in items for c in i["chips"] if c["finding_id"] == fid)

    assert chip(owner)["my_feedback"] == "wrong" and chip(owner)["wrong_count"] == 1
    assert chip(wife)["my_feedback"] is None and chip(wife)["wrong_count"] == 1
    status = owner.get("/api/agents/status").json()
    win = next(c for c in status["criteria"] if c["criterion_id"] == db["crit"]["big_windows"])
    assert win["wrong"] == 1 and win["findings"] == 5 and win["wrong_share"] == 0.2
    assert _put(owner, f"/api/findings/{fid}/feedback", {"wrong": False}).json()["my_feedback"] is None
    assert su.execute(
        "SELECT count(*) FROM core.finding_feedback WHERE finding_id = %s", (fid,)
    ).fetchone() == (0,)
    assert _put(owner, "/api/findings/999999/feedback", {"wrong": True}).status_code == 404


# Research -------------------------------------------------------------------------------------------


def test_research_view_sections_sources_and_feedback(owner: Person, db: dict, su: psycopg.Connection) -> None:
    r = owner.get("/api/listings/8/research")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["label"] == "AI research. Check each item before you act."
    assert body["status"]["text"] == "Research ready"
    rep = body["report"]
    assert rep["report_id"] == db["report"] and rep["model"] == "claude-opus-5-5"
    assert [s["section"] for s in rep["sections"]] == [name for name, _ in cand.SECTION_TITLES]
    by = {s["section"]: s["items"] for s in rep["sections"]}
    assert by["hoa"] == [] and by["schools"] == []
    assert by["photos"][0]["photos"] == [
        {"photo_key": "k8_a", "status": "ok", "seq": 0},
        {"photo_key": "k8_gone", "status": "removed", "seq": None},
    ]
    assert by["street"][0]["refs"] == [{"key": "flood.zone", "panel": "flood", "label": "Flood"}]
    link, plain = by["news"]
    assert link["source"] == {
        "url": "https://www.slc.gov/planning/agenda-1",
        "host": "www.slc.gov",
        "accessed": "2026-11-15",
        "link": True,
        "unverified": False,
    }
    assert plain["source"]["link"] is False and plain["source"]["unverified"] is True
    assert plain["source"]["host"] == "blog.example.org"
    # A portal URL is not in the answer.
    assert by["sources"][0]["source"] is None and "redfin" not in r.text
    assert body["versions"] == [
        {"report_id": db["report"], "created_at": rep["created_at"], "model": rep["model"]}
    ]

    # "Wrong" on one report item.
    path = f"/api/research-reports/{db['report']}/feedback"
    assert _put(owner, path, {"wrong": True, "item_key": "n2"}).json()["my_feedback"] == "wrong"
    again = owner.get("/api/listings/8/research").json()
    item = {s["section"]: s["items"] for s in again["report"]["sections"]}["news"][1]
    assert item["my_feedback"] == "wrong" and item["wrong_count"] == 1
    assert _put(owner, path, {"wrong": True, "item_key": "nope"}).status_code == 404
    assert _put(owner, path, {"wrong": False, "item_key": "n2"}).json()["my_feedback"] is None
    assert su.execute(
        "SELECT count(*) FROM core.finding_feedback WHERE report_id IS NOT NULL"
    ).fetchone() == (0,)

    # A removed allowlist domain shows as plain text at once.
    old = su.execute("SELECT value FROM ops.setting WHERE key = 'agents.research_domains'").fetchone()
    su.execute(
        "INSERT INTO ops.setting (key, value, updated_by) VALUES ('agents.research_domains', %s, 'user:1')"
        " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
        (Jsonb(["ksl.com"]),),
    )
    try:
        again = owner.get("/api/listings/8/research").json()
        news = {s["section"]: s["items"] for s in again["report"]["sections"]}
        assert news["news"][0]["source"]["link"] is False
    finally:
        if old is None:
            su.execute("DELETE FROM ops.setting WHERE key = 'agents.research_domains'")
        else:
            su.execute(
                "UPDATE ops.setting SET value = %s WHERE key = 'agents.research_domains'", (Jsonb(old[0]),)
            )


def test_research_view_errors_and_empty_state(owner: Person, db: dict) -> None:
    assert owner.get("/api/listings/7/research").status_code == 404
    assert owner.get("/api/listings/8/research", report_id=999999).status_code == 404
    assert owner.get("/api/listings/8/research", report_id=db["report"]).status_code == 200
    empty = owner.get("/api/listings/6/research").json()
    assert empty["report"] is None and empty["status"] is None and empty["versions"] == []


def test_research_again_queues_one_job(owner: Person, su: psycopg.Connection) -> None:
    r = owner.post("/api/listings/8/research")
    assert r.status_code == 200, r.text
    assert r.json()["job"]["created"] is True and r.json()["status"]["text"] == "Research queued"
    assert owner.post("/api/listings/8/research").json()["job"]["created"] is False
    rows = [j for j in _jobs(su, 8) if j[1] == "queued"]
    assert rows == [("button", "queued", f"user:{owner.id}", timedelta(0))]
    # The older report stays ready during the new job.
    assert owner.get("/api/listings/8/research").json()["status"]["report_ready"] is True
    assert owner.post("/api/listings/7/research").status_code == 404


def test_start_research_needs_no_favorite_but_keeps_the_ai_cap(owner: Person, su: psycopg.Connection) -> None:
    # Owner, 2026-11-18: a tap is an explicit request. Listing 4 has no report and no favorite.
    assert _note(su, 4, owner.id) is None
    # A reached AI monthly cap queues no job.
    old = su.execute("SELECT value FROM ops.setting WHERE key = 'ai.monthly_cap_usd'").fetchone()
    su.execute("UPDATE ops.setting SET value = '0'::jsonb WHERE key = 'ai.monthly_cap_usd'")
    try:
        r = owner.post("/api/listings/4/research")
        assert r.status_code == 409, r.text
        assert "monthly limit" in r.json()["detail"]
        assert _jobs(su, 4) == []
    finally:
        su.execute("UPDATE ops.setting SET value = %s WHERE key = 'ai.monthly_cap_usd'", (Jsonb(old[0]),))
    r = owner.post("/api/listings/4/research")
    assert r.status_code == 200, r.text
    assert _jobs(su, 4) == [("button", "queued", f"user:{owner.id}", timedelta(0))]
    # The tap writes no mark.
    assert _note(su, 4, owner.id) is None


# Settings > AI agents -------------------------------------------------------------------------------


def test_agent_status(owner: Person, db: dict) -> None:
    body = owner.get("/api/agents/status").json()
    assert body["agents_paused"] is True  # The install value of AG-1.
    assert body["queue"] == {"pool": 1, "claimed": 0, "expired": 2}
    run = next(r for r in body["last_runs"] if r["task"] == "candidates")
    assert run["run_id"] == db["run"] and run["outcome"] == "ok" and run["items_done"] == 6
    assert run["session_url"] == "https://claude.ai/code/session_ag9" and run["session_link"] is True
    assert body["research_week"]["limit"] >= 1
    assert {j["kind"] for j in body["open_jobs"]} == {"favorite_research"}
    assert {c["label"] for c in body["criteria"]} == {"Big Windows", "Mountain View"}
