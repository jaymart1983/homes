"""OPT-RESEARCH tests of the area research API and agent tools against a real database.

The tests need SCOUT_TEST_PG_URL (see conftest.py). The module makes its own database. No test sends a
request. No test starts a cloud agent: the tests call the agent tool functions with an agent context,
as the /mcp/agent endpoint does after its token check.

Checks (PLAN.md section 13.9, optional part "a third cloud task for free-text area research"):
- The part is off after install. With the switch off, the API queues no job and start_agent_job refuses
  the task area with the code paused.
- Only the admin can change the switch.
- A request writes one job (kind area_research, origin button) and one request row. A second open
  request is refused (busy). The daily limit of a person applies. A queued request can be cancelled.
- The agent tools accept only an area_research claim. The listing tools refuse an area claim.
- save_area_research_report refuses a portal URL, a note without refs, a ref to an unknown key and a wrong
  job_id. It stores a non-allowlisted domain with unverified_source = true. One report for each job.
- A run that ends without a report makes the job failed.
- Each tool result validates against the area contract. No result names a portal image host.
- The role scout_app cannot change or delete a request or a report.
"""

from __future__ import annotations

import copy
import json
import secrets
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator, FormatChecker
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from referencing import Registry, Resource

from scout.api.app import create_app
from scout.api.config import Settings, load_settings
from scout.auth.deps import check_change, require_any_session, require_user
from scout.auth.sessions import SessionInfo
from scout.core import area_research as ar
from scout.mcp.tools import agent_area, agent_jobs, agent_report, agent_review
from tests.app.conftest import ORIGIN, ROLE_PASSWORD, apply_migrations, make_env
from tests.app.test_ag_4b_tools_db import Agent
from tests.app.test_aud01_db import _skip_without_db

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "agent" / "area"
SCHEMA = json.loads((CONTRACT / "area_report.schema.json").read_text(encoding="utf-8"))
QUESTION = "What road work and new buildings are planned near 2100 South and 1100 East?"

SEED = """
INSERT INTO core.source (slug, name, kind) VALUES ('optr-test', 'OPT-RESEARCH test rows', 'api');
INSERT INTO core.area (slug, name, kind, region, geom, source_id, created_by, updated_by)
SELECT 'ut-optr-city', 'Research City', 'city', 'utah',
       ST_Multi(ST_MakeEnvelope(-112, 40.6, -111.8, 40.8, 4326))::geography, s.id, 'test', 'test'
  FROM core.source s WHERE s.slug = 'optr-test';
INSERT INTO core.area (slug, name, kind, region, parent_id, geom, source_id, created_by, updated_by)
SELECT 'ut-optr-hood', 'Research Hood', 'neighborhood', 'utah', a.id,
       ST_Multi(ST_MakeEnvelope(-111.9, 40.7, -111.85, 40.75, 4326))::geography, s.id, 'test', 'test'
  FROM core.source s, core.area a WHERE s.slug = 'optr-test' AND a.slug = 'ut-optr-city';
INSERT INTO core.area (slug, name, kind, region, geom, source_id, created_by, updated_by, hidden_at)
SELECT 'ut-optr-hidden', 'Hidden Area', 'custom', 'utah',
       ST_Multi(ST_MakeEnvelope(-111.9, 40.7, -111.85, 40.75, 4326))::geography, s.id, 'test', 'test', now()
  FROM core.source s WHERE s.slug = 'optr-test';
INSERT INTO core.listing (address_line, address_key, geom, status, list_price, source_id, created_by,
                          updated_by)
SELECT '1 Research Way', '1 research way 84106', 'SRID=4326;POINT(-111.86 40.72)', 'active', 650000, s.id,
       'test', 'test'
  FROM core.source s WHERE s.slug = 'optr-test';
INSERT INTO auth.app_user (username, display_name, role) VALUES
  ('optr-admin', 'Owner', 'admin'), ('optr-member', 'Partner', 'member'), ('agent', 'Agent', 'agent');
INSERT INTO auth.oauth_client (client_id, client_kind, redirect_uris, token_auth_method)
VALUES ('https://claude.ai/test-client', 'claude', '{https://claude.ai/cb}', 'none');
UPDATE ops.setting SET value = 'false'::jsonb, updated_by = 'test' WHERE key = 'agents.paused';
"""


def validator(pointer: str) -> Draft202012Validator:
    registry = Registry().with_resource(SCHEMA["$id"], Resource.from_contents(SCHEMA))
    wrapper = {"$schema": SCHEMA["$schema"], "$ref": f"{SCHEMA['$id']}#/$defs/{pointer}"}
    return Draft202012Validator(wrapper, registry=registry, format_checker=FormatChecker())


def example_report() -> dict[str, Any]:
    doc = json.loads((CONTRACT / "examples" / "area_report.example.json").read_text(encoding="utf-8"))
    return copy.deepcopy(doc["report"])


@pytest.fixture(scope="module")
def db() -> Iterator[dict[str, Any]]:
    url = _skip_without_db()
    name = "optr_" + secrets.token_hex(4)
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
            with conn.transaction(), conn.cursor() as cur:
                cur.execute(SEED)  # type: ignore[arg-type]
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
def settings(db: dict) -> Settings:
    return load_settings(
        make_env(SCOUT_DB_HOST=db["host"], SCOUT_DB_PORT=str(db["port"]), SCOUT_DB_NAME=db["name"])
    )


@pytest.fixture
def su(db: dict) -> Iterator[psycopg.Connection]:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        yield conn


@pytest.fixture(autouse=True)
def _clean(db: dict) -> Iterator[None]:
    """Each test starts with no job and no request. The switch is on. test_install_defaults reads it first."""
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        conn.execute(
            """
            DELETE FROM ops.audit_log WHERE channel IN ('agent', 'ui');
            DELETE FROM raw.record WHERE mcp_call_id IS NOT NULL;
            DELETE FROM ops.outbox;
            DELETE FROM core.area_research_report;
            DELETE FROM core.area_research_request;
            DELETE FROM core.research_report;
            DELETE FROM jobs.agent_run;
            DELETE FROM jobs.agent_job;
            DELETE FROM ops.mcp_call;
            UPDATE ops.setting SET value = 'false'::jsonb WHERE key = 'agents.paused';
            DELETE FROM ops.setting WHERE key = 'agents.caps';
            """
        )
    yield


def user_id(su: psycopg.Connection, name: str) -> int:
    return su.execute("SELECT id FROM auth.app_user WHERE username = %s", (name,)).fetchone()[0]


def area_id(su: psycopg.Connection, slug: str = "ut-optr-hood") -> int:
    return su.execute("SELECT id FROM core.area WHERE slug = %s", (slug,)).fetchone()[0]


def switch(su: psycopg.Connection, on: bool) -> None:
    su.execute(
        "UPDATE ops.setting SET value = %s::jsonb WHERE key = %s", ("true" if on else "false", ar.SWITCH_KEY)
    )


class Api:
    """A test client whose session is the named user."""

    def __init__(self, settings: Settings, su_dsn: str) -> None:
        self.app = create_app(settings)
        self.dsn = su_dsn
        self.who = "optr-member"
        self.app.dependency_overrides[require_any_session] = self._session
        self.app.dependency_overrides[require_user] = self._session
        self.app.dependency_overrides[check_change] = lambda: None

    def _session(self) -> SessionInfo:
        with psycopg.connect(self.dsn) as conn:
            uid, role = conn.execute(
                "SELECT id, role FROM auth.app_user WHERE username = %s", (self.who,)
            ).fetchone()
        return SessionInfo(
            id=1,
            user_id=uid,
            username=self.who,
            display_name=self.who,
            role=role,
            mfa_passed=True,
            totp_enrolled=True,
            csrf_token_hash=None,
        )


@pytest.fixture(scope="module")
def api(db: dict, settings: Settings) -> Iterator[tuple[Api, TestClient]]:
    holder = Api(settings, db["dsn"])
    with TestClient(holder.app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as client:
        yield holder, client


@pytest.fixture
def client(api: tuple[Api, TestClient], su: psycopg.Connection) -> Iterator[TestClient]:
    api[0].who = "optr-member"
    switch(su, True)
    yield api[1]
    switch(su, False)


@pytest.fixture
def agent(db: dict, settings: Settings, client: TestClient) -> Agent:
    return Agent(db, settings)


def ask(client: TestClient, **over: Any) -> dict[str, Any]:
    r = client.post("/api/area-research", json={"question": QUESTION, **over})
    assert r.status_code == 201, r.text
    return r.json()


def job_row(su: psycopg.Connection, job_id: int) -> dict[str, Any]:
    cur = su.execute("SELECT * FROM jobs.agent_job WHERE id = %s", (job_id,))
    cols = [d.name for d in cur.description or []]
    return dict(zip(cols, cur.fetchone(), strict=True))


# ---------------------------------------------------------------- install state and the switch


def test_install_defaults(db: dict) -> None:
    with psycopg.connect(db["dsn"]) as conn:
        assert conn.execute("SELECT value FROM ops.setting WHERE key = %s", (ar.SWITCH_KEY,)).fetchone() == (
            False,
        )
        # The part adds no provider. The fire uses the provider row of AG-6, which is disabled after install.
        assert conn.execute(
            "SELECT enabled FROM jobs.provider WHERE key = 'anthropic-agents'"
        ).fetchone() == (False,)
        grants = conn.execute(
            """
            SELECT grantee, string_agg(privilege_type, ',' ORDER BY privilege_type)
              FROM information_schema.role_table_grants
             WHERE table_schema = 'core' AND table_name = 'area_research_report'
               AND grantee LIKE 'scout\\_%' AND grantee <> 'scout_owner'
             GROUP BY grantee ORDER BY grantee
            """
        ).fetchall()
    assert dict(grants) == {
        "scout_app": "INSERT,SELECT",
        "scout_explorer": "SELECT",
        "scout_readonly": "SELECT",
        "scout_worker": "SELECT",
    }


def test_switch_off_refuses_a_request_and_writes_no_row(client: TestClient, su: psycopg.Connection) -> None:
    switch(su, False)
    config = client.get("/api/area-research/config").json()
    assert config["enabled"] is False
    r = client.post("/api/area-research", json={"question": QUESTION})
    assert r.status_code == 409 and "off" in r.json()["detail"]
    assert su.execute("SELECT count(*) FROM jobs.agent_job").fetchone()[0] == 0
    assert su.execute("SELECT count(*) FROM core.area_research_request").fetchone()[0] == 0
    # The read routes still work.
    assert client.get("/api/area-research").json() == {"requests": []}


def test_only_the_admin_can_change_the_switch(
    api: tuple[Api, TestClient], client: TestClient, su: psycopg.Connection
) -> None:
    switch(su, False)
    assert client.put("/api/area-research/config", json={"enabled": True}).status_code == 403
    assert su.execute("SELECT value FROM ops.setting WHERE key = %s", (ar.SWITCH_KEY,)).fetchone() == (False,)
    api[0].who = "optr-admin"
    assert client.put("/api/area-research/config", json={"enabled": "yes"}).status_code == 422
    r = client.put("/api/area-research/config", json={"enabled": True})
    assert r.status_code == 200 and r.json() == {"enabled": True}
    row = su.execute("SELECT value, updated_by FROM ops.setting WHERE key = %s", (ar.SWITCH_KEY,)).fetchone()
    assert row == (True, f"user:{user_id(su, 'optr-admin')}")
    assert client.put("/api/area-research/config", json={"enabled": False}).json() == {"enabled": False}


def test_config_lists_areas_and_limits(client: TestClient, su: psycopg.Connection) -> None:
    config = client.get("/api/area-research/config").json()
    assert config["enabled"] is True
    assert config["week"] == {"used": 0, "limit": ar.WEEKLY_FIRES}
    names = {a["name"] for a in config["areas"]}
    assert {"Research City", "Research Hood"} <= names and "Hidden Area" not in names
    assert config["label"] == ar.REPORT_LABEL


# ---------------------------------------------------------------- requests


def test_request_writes_one_job_and_one_request(client: TestClient, su: psycopg.Connection) -> None:
    out = ask(client, question="  " + QUESTION + "\n", area_id=area_id(su))
    assert out["status"] == {"code": "queued", "text": "Waiting to start"}
    assert out["question"] == QUESTION and out["area"]["name"] == "Research Hood"
    assert out["mine"] is True and out["can_cancel"] is True and out["report"] is None
    job = job_row(su, out["job_id"])
    member = user_id(su, "optr-member")
    assert (job["kind"], job["origin"], job["state"], job["listing_id"]) == (
        "area_research",
        "button",
        "queued",
        None,
    )
    assert job["requested_by"] == f"user:{member}"
    # The question is not in the job row. The fire payload is job:<id> only.
    assert job["params"] == {}
    row = su.execute(
        "SELECT job_id, area_id, question, requested_by FROM core.area_research_request WHERE id = %s",
        (out["request_id"],),
    ).fetchone()
    assert row == (out["job_id"], area_id(su), QUESTION, member)
    audit = su.execute("SELECT actor, table_name, action FROM ops.audit_log WHERE channel = 'ui'").fetchall()
    assert audit == [(f"user:{member}", "core.area_research_request", "insert")]
    listed = client.get("/api/area-research").json()["requests"]
    assert [r["request_id"] for r in listed] == [out["request_id"]]
    assert "sections" not in json.dumps(listed)


def test_second_open_request_is_busy_and_cancel_frees_the_queue(
    api: tuple[Api, TestClient], client: TestClient, su: psycopg.Connection
) -> None:
    first = ask(client)
    api[0].who = "optr-admin"
    r = client.post("/api/area-research", json={"question": QUESTION})
    assert r.status_code == 409 and "open" in r.json()["detail"]
    assert su.execute("SELECT count(*) FROM jobs.agent_job").fetchone()[0] == 1
    assert su.execute("SELECT count(*) FROM core.area_research_request").fetchone()[0] == 1
    # The other person can cancel a queued request.
    done = client.post(f"/api/area-research/{first['request_id']}/cancel").json()
    assert done["status"]["code"] == "cancelled" and done["can_cancel"] is False and done["mine"] is False
    assert job_row(su, first["job_id"])["state"] == "cancelled"
    assert client.post(f"/api/area-research/{first['request_id']}/cancel").status_code == 409
    second = ask(client)
    assert second["job_id"] != first["job_id"]
    # A fired job cannot be cancelled.
    su.execute(
        "UPDATE jobs.agent_job SET state = 'fired', fired_at = now() WHERE id = %s", (second["job_id"],)
    )
    assert client.post(f"/api/area-research/{second['request_id']}/cancel").status_code == 409
    assert client.get(f"/api/area-research/{second['request_id']}").json()["status"]["code"] == "running"
    assert client.post("/api/area-research/999999/cancel").status_code == 404
    assert client.get("/api/area-research/999999").status_code == 404


def test_daily_limit_of_a_person(
    api: tuple[Api, TestClient], client: TestClient, su: psycopg.Connection
) -> None:
    for _ in range(ar.REQUESTS_PER_USER_DAY):
        out = ask(client)
        client.post(f"/api/area-research/{out['request_id']}/cancel")
    r = client.post("/api/area-research", json={"question": QUESTION})
    assert r.status_code == 429
    assert (
        su.execute("SELECT count(*) FROM core.area_research_request").fetchone()[0]
        == ar.REQUESTS_PER_USER_DAY
    )
    # The limit is for each person.
    api[0].who = "optr-admin"
    ask(client)


@pytest.mark.parametrize(
    "body",
    [
        {"question": "short"},
        {"question": "x" * 1001},
        {"question": ""},
        {"question": "Read https://www.zillow.com/salt-lake-city-ut/ and list the homes."},
        {"question": QUESTION + "‮"},
        {"question": QUESTION, "area_id": 999999},
        {"question": QUESTION, "area_id": "1"},
        {"question": QUESTION, "listing_id": 1},
        {"question": ["a", "b"]},
        {},
    ],
)
def test_bad_request_is_refused(client: TestClient, su: psycopg.Connection, body: dict) -> None:
    r = client.post("/api/area-research", json=body)
    assert r.status_code == 422, r.text
    assert su.execute("SELECT count(*) FROM jobs.agent_job").fetchone()[0] == 0
    assert "zillow.com/salt" not in r.text


def test_hidden_area_is_refused(client: TestClient, su: psycopg.Connection) -> None:
    r = client.post(
        "/api/area-research", json={"question": QUESTION, "area_id": area_id(su, "ut-optr-hidden")}
    )
    assert r.status_code == 422


# ---------------------------------------------------------------- agent tools


def test_start_is_refused_while_the_switch_is_off(agent: Agent, client: TestClient, su) -> None:
    out = ask(client)
    switch(su, False)
    agent.fails(agent_jobs.start_agent_job, "paused", job_id=out["job_id"], task="area")
    assert job_row(su, out["job_id"])["state"] == "queued"
    assert su.execute("SELECT count(*) FROM jobs.agent_run").fetchone()[0] == 0
    # The pause of all agents also refuses the task.
    switch(su, True)
    su.execute("UPDATE ops.setting SET value = 'true'::jsonb WHERE key = 'agents.paused'")
    agent.fails(agent_jobs.start_agent_job, "paused", job_id=out["job_id"], task="area")


def test_area_flow_and_report_rules(agent: Agent, client: TestClient, su) -> None:
    out = ask(client, area_id=area_id(su))
    job = out["job_id"]
    agent.fails(agent_jobs.start_agent_job, "wrong_kind", job_id=job, task="favorite")
    agent.fails(agent_jobs.start_agent_job, "wrong_kind", job_id=job, task="candidates")
    start = agent.ok(agent_jobs.start_agent_job, job_id=job, task="area")
    token = start["claim_token"]
    assert start["kind"] == "area_research" and "manifest_url" not in start and "listing_id" not in start
    agent.fails(agent_jobs.start_agent_job, "lease_active", job_id=job, task="area")
    assert job_row(su, job)["state"] == "claimed"
    run = su.execute("SELECT task FROM jobs.agent_run WHERE job_id = %s", (job,)).fetchone()
    assert run == ("area",)

    request = agent.ok(agent_area.get_area_research_request, claim_token=token)
    validator("request").validate(request)
    assert request["untrusted_question"] == QUESTION
    assert request["area"]["name"] == "Research Hood" and request["area"]["parent"] == "Research City"
    assert request["area"]["state"] == "UT"
    assert "slc.gov" in request["research_domains"]

    # The claim has no listing. The listing tools and the candidate tools refuse it.
    lid = su.execute("SELECT id FROM core.listing WHERE address_line = '1 Research Way'").fetchone()[0]
    agent.fails(agent_review.get_listing_for_review, "not_in_claim", claim_token=token, listing_id=lid)
    agent.fails(agent_review.get_listing_photos, "not_in_claim", claim_token=token, listing_id=lid)
    agent.fails(agent_jobs.claim_screen_batch, "wrong_kind", claim_token=token, max_items=5)

    def bad(change, code: str = "validation_failed", job_id: int = job) -> dict:
        data = example_report()
        change(data["items"])
        return agent.fails(
            agent_area.save_area_research_report, code, claim_token=token, job_id=job_id, report=data
        )

    def web(items: list[dict]) -> dict:
        return next(i for i in items if i["type"] == "web")

    def note(items: list[dict]) -> dict:
        return next(i for i in items if i["type"] == "note")

    bad(lambda items: web(items).update(url="https://www.zillow.com/homedetails/1"))
    bad(lambda items: web(items).update(url="https://ssl.cdn-redfin.com/photo/1/a.jpg"))
    bad(lambda items: web(items).update(url="http://www.slc.gov/planning"))
    bad(lambda items: web(items).pop("url"))
    bad(lambda items: note(items).pop("refs"))
    bad(lambda items: note(items).update(refs=["no-such-key"]))
    bad(lambda items: note(items).update(refs=[[i for i in items if i["type"] == "question"][0]["key"]]))
    bad(lambda items: items[0].update(photo_keys=["100001_1_1"]))
    bad(lambda items: None, code="not_in_claim", job_id=job + 1000)
    # The favorite report tool refuses an area claim.
    agent.fails(
        agent_report.save_research_report,
        "validation_failed",
        claim_token=token,
        job_id=job,
        report=example_report(),
    )
    assert su.execute("SELECT count(*) FROM core.area_research_report").fetchone()[0] == 0
    assert su.execute("SELECT count(*) FROM core.research_report").fetchone()[0] == 0
    assert job_row(su, job)["state"] == "claimed"

    saved = agent.ok(
        agent_area.save_area_research_report, claim_token=token, job_id=job, report=example_report()
    )
    validator("response").validate(saved)
    row = su.execute(
        """
        SELECT id, request_id, job_id, model, items, word_count, source_count, created_at
          FROM core.area_research_report WHERE id = %s
        """,
        (saved["report_id"],),
    ).fetchone()
    stored = dict(
        zip(
            ["report_id", "request_id", "job_id", "model", "items", "word_count", "source_count"],
            row[:7],
            strict=True,
        )
    )
    stored["created_at"] = row[7].isoformat().replace("+00:00", "Z")
    validator("stored_report").validate(stored)
    by_key = {i["key"]: i for i in stored["items"]}
    assert by_key["src-slc-2100"]["unverified_source"] is False
    assert by_key["src-group"]["unverified_source"] is True
    assert stored["source_count"] == 4 and stored["request_id"] == out["request_id"]
    assert job_row(su, job)["state"] == "done"

    # One report for each job.
    agent.fails(
        agent_area.save_area_research_report,
        "limit_reached",
        claim_token=token,
        job_id=job,
        report=example_report(),
    )
    fin = agent.ok(agent_jobs.finish_agent_run, claim_token=token, outcome="ok", note="Done.")
    assert fin["job_state"] == "done"
    agent.fails(agent_area.get_area_research_request, "lease_expired", claim_token=token)

    # Provenance: one raw.record of the source ai-agent on the area, audit rows of the agent actor.
    rec = su.execute(
        """
        SELECT s.slug, r.entity_type, r.entity_id, r.payload FROM raw.record r
          JOIN core.source s ON s.id = r.source_id
         WHERE r.payload ->> 'tool' = 'save_area_research_report'
        """
    ).fetchall()
    assert len(rec) == 1 and rec[0][:3] == ("ai-agent", "area", area_id(su))
    assert token not in json.dumps(rec[0][3])
    audits = su.execute(
        "SELECT actor, table_name, action FROM ops.audit_log WHERE table_name = 'core.area_research_report'"
    ).fetchall()
    assert audits == [(f"ai:{user_id(su, 'agent')}:claude-task", "core.area_research_report", "insert")]
    # One push message for each person. None for the agent user.
    pushed = su.execute(
        "SELECT user_id, payload ->> 'title' FROM ops.outbox WHERE dedupe_key LIKE 'area_research_ready:%'"
    ).fetchall()
    assert sorted(pushed) == sorted(
        [
            (user_id(su, "optr-admin"), "Area research ready"),
            (user_id(su, "optr-member"), "Area research ready"),
        ]
    )
    # No tool call row holds the question or the report text.
    for texts in agent.texts:
        assert "cdn-redfin" not in texts.lower()

    # The UI view: sections in the fixed order, a link only for an allowlisted source.
    view = client.get(f"/api/area-research/{out['request_id']}").json()
    assert view["status"]["code"] == "ready" and view["label"] == ar.REPORT_LABEL
    assert [s["section"] for s in view["report"]["sections"]] == list(ar.SECTIONS)
    sources = {i["key"]: i["source"] for s in view["report"]["sections"] for i in s["items"] if i["source"]}
    assert sources["src-slc-2100"]["link"] is True and sources["src-slc-2100"]["unverified"] is False
    assert sources["src-group"]["link"] is False and sources["src-group"]["unverified"] is True
    listed = client.get("/api/area-research").json()["requests"][0]
    assert listed["report"]["report_id"] == saved["report_id"] and "sections" not in listed["report"]


def test_run_without_report_fails_the_job(agent: Agent, client: TestClient, su) -> None:
    out = ask(client)
    token = agent.ok(agent_jobs.start_agent_job, job_id=out["job_id"], task="area")["claim_token"]
    request = agent.ok(agent_area.get_area_research_request, claim_token=token)
    assert request["area"] is None
    validator("request").validate(request)
    fin = agent.ok(agent_jobs.finish_agent_run, claim_token=token, outcome="ok")
    assert fin["job_state"] == "failed"
    job = job_row(su, out["job_id"])
    assert job["state"] == "failed" and "without a report" in job["error"]
    assert client.get(f"/api/area-research/{out['request_id']}").json()["status"]["code"] == "failed"
    assert su.execute("SELECT count(*) FROM ops.outbox").fetchone()[0] == 0


def test_area_tools_refuse_a_favorite_claim_and_a_wrong_token(agent: Agent, su) -> None:
    lid = su.execute("SELECT id FROM core.listing WHERE address_line = '1 Research Way'").fetchone()[0]
    job = su.execute(
        """
        INSERT INTO jobs.agent_job (kind, listing_id, origin, requested_by, state)
        VALUES ('favorite_research', %s, 'button', 'user:1', 'queued') RETURNING id
        """,
        (lid,),
    ).fetchone()[0]
    agent.fails(agent_jobs.start_agent_job, "wrong_kind", job_id=job, task="area")
    token = agent.ok(agent_jobs.start_agent_job, job_id=job, task="favorite")["claim_token"]
    agent.fails(agent_area.get_area_research_request, "wrong_kind", claim_token=token)
    agent.fails(
        agent_area.save_area_research_report,
        "wrong_kind",
        claim_token=token,
        job_id=job,
        report=example_report(),
    )
    from scout.core import agent_rules as rules

    wrong = rules.new_claim_token()
    agent.fails(agent_area.get_area_research_request, "lease_expired", claim_token=wrong)
    agent.fails(
        agent_area.save_area_research_report,
        "lease_expired",
        claim_token=wrong,
        job_id=job,
        report=example_report(),
    )
    assert su.execute("SELECT count(*) FROM core.area_research_report").fetchone()[0] == 0


def test_daily_report_limit(agent: Agent, client: TestClient, su) -> None:
    member = user_id(su, "optr-member")
    for n in range(ar.REPORTS_PER_DAY):
        job = su.execute(
            """
            INSERT INTO jobs.agent_job (kind, origin, requested_by, state, finished_at)
            VALUES ('area_research', 'button', 'test', 'done', now()) RETURNING id
            """
        ).fetchone()[0]
        req = su.execute(
            "INSERT INTO core.area_research_request (job_id, question, requested_by)"
            " VALUES (%s, %s, %s) RETURNING id",
            (job, QUESTION, member),
        ).fetchone()[0]
        su.execute(
            """
            INSERT INTO core.area_research_report (request_id, job_id, model, items, word_count, source_count)
            VALUES (%s, %s, 'opus', %s, 1, 0)
            """,
            (req, job, json.dumps([{"key": f"s{n}", "section": "summary", "type": "gap", "text": "None."}])),
        )
    api_job = su.execute(
        "INSERT INTO jobs.agent_job (kind, origin, requested_by)"
        " VALUES ('area_research', 'button', 'test') RETURNING id"
    ).fetchone()[0]
    su.execute(
        "INSERT INTO core.area_research_request (job_id, question, requested_by) VALUES (%s, %s, %s)",
        (api_job, QUESTION, member),
    )
    token = agent.ok(agent_jobs.start_agent_job, job_id=api_job, task="area")["claim_token"]
    agent.fails(
        agent_area.save_area_research_report,
        "limit_reached",
        claim_token=token,
        job_id=api_job,
        report=example_report(),
    )


def test_app_role_cannot_change_or_delete_a_request_or_a_report(db: dict, client: TestClient, su) -> None:
    ask(client)
    params = conninfo_to_dict(db["dsn"])
    params.update(user="scout_app", password=ROLE_PASSWORD)
    for query in (
        "UPDATE core.area_research_request SET question = question",
        "DELETE FROM core.area_research_request",
        "UPDATE core.area_research_report SET model = model",
        "DELETE FROM core.area_research_report",
    ):
        with (
            psycopg.connect(make_conninfo(**params)) as conn,
            pytest.raises(psycopg.errors.InsufficientPrivilege),
        ):
            conn.execute(query)  # type: ignore[arg-type]


def test_mcp_tool_list_has_no_area_research_tool(db: dict) -> None:
    import asyncio

    from scout.mcp import server as mcp_server

    names = {t.name for t in asyncio.run(mcp_server.build_server().list_tools())}
    assert not any("area_research" in n for n in names)
