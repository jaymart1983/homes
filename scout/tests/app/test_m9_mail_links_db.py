"""M9 mail link API tests against a real database (set SCOUT_TEST_PG_URL, see conftest.py).

The mail server is the in-memory fake of tests/mail/fake_jmap.py.

Covered check of subsystem-mail.md M9: "A linked thread shows on the listing panel, also after a new
reply." The API part of the check runs here. The panel part is the web component MailLinks.svelte.
Also: each route needs a session, each change needs the CSRF token, a link of a personal mailbox is
private, a thread in Quarantine cannot get a link.
"""

from __future__ import annotations

from collections.abc import Iterator

import psycopg
import pytest
from fastapi.testclient import TestClient

from scout.api.app import create_app
from scout.api.config import Settings
from scout.auth.crypto import SecretBox
from scout.egress.mail_jmap import JmapTransport
from scout.mail.cli import SlotKeys, store
from scout.mail.jmap import JmapClient
from scout.mail.service import MailService
from tests.app.conftest import ORIGIN, ROLE_PASSWORD, make_user
from tests.app.test_app_db import _csrf, _enroll
from tests.mail.fake_jmap import API_URL, FakeJmap

KEYS = {
    "owner": "API_m9-db-owner-0123456789abcdef",
    "wife": "API_m9-db-wife-0123456789abcdef",
    "alerts": "API_m9-db-alerts-0123456789abcdef",
    "scout": "API_m9-db-scout-0123456789abcdef",
}


@pytest.fixture(scope="module")
def world(db_settings: Settings, database: dict) -> Iterator[dict]:
    fake = FakeJmap()
    for slot, key in KEYS.items():
        fake.add_account(f"acc{slot}", f"{slot}@scoutguide.net", key)
    quarantine = fake.add_mailbox("accalerts", "Quarantine")
    agent = fake.add_email("accowner", "Showing on Saturday", "Ten o'clock works.", thread_id="tagent")
    wife_mail = fake.add_email("accwife", "Private", "Private text.", thread_id="twife")
    alert = fake.add_email("accalerts", "New listing: 1 home", "3 bed.", thread_id="talert")
    hidden = fake.add_email(
        "accalerts", "Forged", "Forged alert.", mailbox_id=quarantine, thread_id="tforged"
    )

    with psycopg.connect(database["dsn"], autocommit=True) as su:
        owner = make_user(su, "admin")
        wife = make_user(su, "member")
        other = make_user(su, "member")
        ids = {
            u: su.execute("SELECT id FROM auth.app_user WHERE username = %s", (u,)).fetchone()[0]
            for u in (owner, wife)
        }
        su.execute("DELETE FROM ops.mail_accounts")
        su.execute("DELETE FROM core.mail_link")
        listing = su.execute("SELECT id FROM core.listing ORDER BY id LIMIT 1").fetchone()[0]
        place = su.execute(
            "INSERT INTO core.place (category, name, source_id, created_by, updated_by)"
            " VALUES ((SELECT key FROM core.place_category ORDER BY key LIMIT 1), 'M9 Test Park',"
            " (SELECT id FROM core.source WHERE slug = 'user'), 'm9-test', 'm9-test') RETURNING id"
        ).fetchone()[0]
    app_dsn = psycopg.conninfo.make_conninfo(database["dsn"], user="scout_app", password=ROLE_PASSWORD)
    slots = {
        s: SlotKeys(slot=s, account_id=f"acc{s}", key=k, address=f"{s}@scoutguide.net")
        for s, k in KEYS.items()
    }
    with psycopg.connect(app_dsn) as conn:
        store(conn, SecretBox(db_settings.secret_store_key), slots, {"owner": ids[owner], "wife": ids[wife]})

    service = MailService(JmapClient(JmapTransport(API_URL, transport=fake.transport())))
    clients = {}
    for name, username in (("owner", owner), ("wife", wife), ("other", other), ("anon", None)):
        app = create_app(db_settings)
        app.state.mail_service = service
        c = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
        c.__enter__()
        if username:
            _enroll(c, username)
        clients[name] = c
    try:
        yield {
            "fake": fake,
            "c": clients,
            "listing": listing,
            "place": place,
            "agent": agent,
            "wife_mail": wife_mail,
            "alert": alert,
            "hidden": hidden,
            "dsn": database["dsn"],
            "owner_id": ids[owner],
        }
    finally:
        for c in clients.values():
            c.__exit__(None, None, None)
        with psycopg.connect(database["dsn"], autocommit=True) as su:
            su.execute("DELETE FROM core.mail_link")
            su.execute("DELETE FROM ops.mail_accounts")


def _post(c: TestClient, **body: object):
    return c.post("/api/mail/links", json=body, headers=_csrf(c))


def _links(c: TestClient, entity_type: str, entity_id: int) -> list[dict]:
    r = c.get(f"/api/mail/links?entity_type={entity_type}&entity_id={entity_id}")
    assert r.status_code == 200, r.text
    return r.json()["links"]


def test_each_route_needs_a_session_and_each_change_needs_the_csrf_token(world: dict) -> None:
    anon, owner = world["c"]["anon"], world["c"]["owner"]
    body = {"account": "own", "thread_id": "tagent", "entity_type": "listing", "entity_id": world["listing"]}
    assert anon.get("/api/mail/links?entity_type=listing&entity_id=1").status_code == 401
    assert anon.get("/api/mail/links/thread/tagent").status_code == 401
    assert anon.post("/api/mail/links", json=body).status_code == 401
    assert anon.delete("/api/mail/links/1").status_code == 401
    assert owner.post("/api/mail/links", json=body).status_code == 403
    assert owner.delete("/api/mail/links/1").status_code == 403


def test_a_linked_thread_shows_on_the_listing_panel_also_after_a_new_reply(world: dict) -> None:
    owner = world["c"]["owner"]
    r = _post(owner, account="own", thread_id="tagent", entity_type="listing", entity_id=world["listing"])
    assert r.status_code == 201, r.text
    link = r.json()["link"]
    assert (link["account"], link["thread_id"], link["kind"], link["subject"]) == (
        "own",
        "tagent",
        "manual",
        "Showing on Saturday",
    )
    assert [x["id"] for x in _links(owner, "listing", world["listing"])] == [link["id"]]
    # A new reply arrives in the same thread. The link stays, and no second row appears.
    world["fake"].add_email("accowner", "Re: Showing on Saturday", "See you there.", thread_id="tagent")
    again = _post(owner, account="own", thread_id="tagent", entity_type="listing", entity_id=world["listing"])
    assert again.status_code == 200 and again.json()["link"]["id"] == link["id"]
    shown = _links(owner, "listing", world["listing"])
    assert [(x["id"], x["thread_id"]) for x in shown] == [(link["id"], "tagent")]
    # The thread view lists the linked row with its label.
    by_thread = owner.get("/api/mail/links/thread/tagent").json()["links"]
    assert [(x["entity_type"], x["entity_id"]) for x in by_thread] == [("listing", world["listing"])]
    assert by_thread[0]["label"]


def test_a_link_of_a_personal_mailbox_is_private(world: dict) -> None:
    owner, wife = world["c"]["owner"], world["c"]["wife"]
    mine = _links(owner, "listing", world["listing"])
    assert mine and _links(wife, "listing", world["listing"]) == []
    assert wife.get("/api/mail/links/thread/tagent").json()["links"] == []
    # The wife cannot remove the link of the owner. She cannot link a thread of the owner.
    assert wife.delete(f"/api/mail/links/{mine[0]['id']}", headers=_csrf(wife)).status_code == 404
    r = _post(wife, account="own", thread_id="tagent", entity_type="listing", entity_id=world["listing"])
    assert r.status_code == 404
    assert _links(owner, "listing", world["listing"]) == mine


def test_both_users_see_a_link_of_the_alerts_mailbox_and_a_quarantine_thread_gets_none(world: dict) -> None:
    owner, wife, other = world["c"]["owner"], world["c"]["wife"], world["c"]["other"]
    r = _post(wife, account="alerts", thread_id="talert", entity_type="place", entity_id=world["place"])
    assert r.status_code == 201, r.text
    assert r.json()["link"]["label"] == "M9 Test Park"
    for c in (owner, wife):
        assert [x["thread_id"] for x in _links(c, "place", world["place"])] == ["talert"]
    # A user with no mail account sees no link.
    assert _links(other, "place", world["place"]) == []
    forged = _post(
        owner, account="alerts", thread_id="tforged", entity_type="place", entity_id=world["place"]
    )
    assert forged.status_code == 404
    # The owner can remove the link that the wife made in the shared mailbox.
    link_id = r.json()["link"]["id"]
    assert owner.delete(f"/api/mail/links/{link_id}", headers=_csrf(owner)).status_code == 204
    assert owner.delete(f"/api/mail/links/{link_id}", headers=_csrf(owner)).status_code == 404
    assert _links(wife, "place", world["place"]) == []


def test_an_auto_link_of_the_alert_parser_shows_for_both_users(world: dict) -> None:
    with psycopg.connect(world["dsn"], autocommit=True) as su:
        su.execute(
            "INSERT INTO core.mail_link (scope, thread_id, entity_type, entity_id, kind, subject, created_by)"
            " VALUES ('alerts', 'talert', 'listing', %s, 'auto', 'New listing: 1 home',"
            " 'connector:alert-mail')",
            (world["listing"],),
        )
    for name in ("owner", "wife"):
        shown = [x for x in _links(world["c"][name], "listing", world["listing"]) if x["kind"] == "auto"]
        assert [(x["account"], x["thread_id"], x["subject"]) for x in shown] == [
            ("alerts", "talert", "New listing: 1 home")
        ]


def test_bad_values_get_an_error(world: dict) -> None:
    owner = world["c"]["owner"]
    ok = {"account": "own", "thread_id": "tagent", "entity_type": "listing", "entity_id": world["listing"]}
    assert _post(owner, **{**ok, "entity_id": 999999999}).status_code == 404
    assert _post(owner, **{**ok, "thread_id": "tmissing"}).status_code == 404
    assert _post(owner, **{**ok, "entity_type": "user"}).status_code == 422
    assert _post(owner, **{**ok, "account": "wife"}).status_code == 422
    assert _post(owner, **{**ok, "thread_id": "bad id!"}).status_code == 422
    assert _post(owner, **ok, kind="auto").status_code == 422
    assert owner.get("/api/mail/links?entity_type=user&entity_id=1").status_code == 422
    assert owner.get("/api/mail/links?entity_type=listing&entity_id=0").status_code == 422


def test_no_response_holds_a_mail_key(world: dict) -> None:
    text = world["c"]["owner"].get(f"/api/mail/links?entity_type=listing&entity_id={world['listing']}").text
    assert "API_" not in text
