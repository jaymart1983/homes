"""M5a mail API tests against a real database (set SCOUT_TEST_PG_URL, see conftest.py).

The mail server is the in-memory fake of tests/mail/fake_jmap.py. scout/ops/ci/mail-api-live.sh runs
the same checks against a real Stalwart server.

Covered checks of subsystem-mail.md M5a:
- Each user gets the own Inbox with correct counts. User A gets 404 for a message ID of user B.
- Both users can read the alerts Inbox. A change request on it gets 403.
- No API response and no log line contains a mail API key.
- Search through the API finds a unique word in 2 seconds or less.
Also: each route needs a session, each change needs the CSRF token, the explorer cannot read the table.
"""

from __future__ import annotations

import json
import logging
import time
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
    "owner": "API_m5a-db-owner-0123456789abcdef",
    "wife": "API_m5a-db-wife-0123456789abcdef",
    "alerts": "API_m5a-db-alerts-0123456789abcdef",
    "scout": "API_m5a-db-scout-0123456789abcdef",
}
PORTAL_PHOTO = "https://ssl.cdn-redfin.com/photo/1/bigphoto/2/3_0.jpg"


@pytest.fixture(scope="module")
def mail_world(db_settings: Settings, database: dict) -> Iterator[dict]:
    fake = FakeJmap()
    for slot, key in KEYS.items():
        fake.add_account(f"acc{slot}", f"{slot}@scoutguide.net", key)
    quarantine = fake.add_mailbox("accalerts", "Quarantine")
    fake.add_email("accowner", "Open house", "Saturday at ten.", received_at="2026-11-10T10:00:00Z")
    fake.add_email(
        "accowner", "Loan", "Rate lock quokkafern for 30 days.", seen=True, received_at="2026-11-11T10:00:00Z"
    )
    wife_mails = [fake.add_email("accwife", f"Wife {i}", f"Private {i}.") for i in range(4)]
    alert = fake.add_email("accalerts", "New listing", f"3 bed. Photo {PORTAL_PHOTO} here.")
    hidden = fake.add_email("accalerts", "Forged", "Forged alert.", mailbox_id=quarantine)

    with psycopg.connect(database["dsn"], autocommit=True) as su:
        owner = make_user(su, "admin")
        wife = make_user(su, "member")
        other = make_user(su, "member")
        ids = {
            u: su.execute("SELECT id FROM auth.app_user WHERE username = %s", (u,)).fetchone()[0]
            for u in (owner, wife)
        }
    app_dsn = psycopg.conninfo.make_conninfo(database["dsn"], user="scout_app", password=ROLE_PASSWORD)
    slots = {
        s: SlotKeys(slot=s, account_id=f"acc{s}", key=k, address=f"{s}@scoutguide.net")
        for s, k in KEYS.items()
    }
    with psycopg.connect(app_dsn) as conn:
        # The import runs as scout_app, like the owner command.
        store(conn, SecretBox(db_settings.secret_store_key), slots, {"owner": ids[owner], "wife": ids[wife]})
        # A second import replaces the rows and keeps one row for each slot.
        store(conn, SecretBox(db_settings.secret_store_key), slots, {"owner": ids[owner], "wife": ids[wife]})

    service = MailService(JmapClient(JmapTransport(API_URL, transport=fake.transport())))
    clients = {}
    for name, username in (("owner", owner), ("wife", wife), ("other", other)):
        app = create_app(db_settings)
        app.state.mail_service = service
        c = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
        c.__enter__()
        _enroll(c, username)
        clients[name] = c
    anon_app = create_app(db_settings)
    anon_app.state.mail_service = service
    anon = TestClient(anon_app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    anon.__enter__()
    try:
        yield {
            "fake": fake,
            "c": clients,
            "anon": anon,
            "alert": alert,
            "hidden": hidden,
            "wife_mails": wife_mails,
            "app_dsn": app_dsn,
            "dsn": database["dsn"],
        }
    finally:
        for c in [*clients.values(), anon]:
            c.__exit__(None, None, None)


def _inbox(body: dict, scope: str = "own") -> dict:
    return next(m for m in body[scope]["mailboxes"] if m["role"] == "inbox")


def test_each_route_needs_a_session(mail_world: dict) -> None:
    c = mail_world["anon"]
    for path in (
        "/api/mail/mailboxes",
        "/api/mail/threads",
        "/api/mail/threads/t1",
        "/api/mail/threads?account=alerts",
    ):
        assert c.get(path).status_code == 401, path
    for path, body in (
        ("/api/mail/threads/t1/seen", {"seen": True}),
        ("/api/mail/threads/t1/move", {"to": "trash"}),
        ("/api/mail/messages/e1/flags", {"seen": True}),
        ("/api/mail/messages/e1/move", {"to": "trash"}),
    ):
        assert c.post(path, json=body).status_code == 401, path


def test_each_user_gets_the_own_inbox_with_correct_counts(mail_world: dict) -> None:
    owner = mail_world["c"]["owner"].get("/api/mail/mailboxes")
    assert owner.status_code == 200, owner.text
    inbox = _inbox(owner.json())
    assert (
        inbox["total_emails"],
        inbox["unread_emails"],
        inbox["total_threads"],
        inbox["unread_threads"],
    ) == (2, 1, 2, 1)
    assert owner.json()["own"]["address"] == "owner@scoutguide.net"
    wife = mail_world["c"]["wife"].get("/api/mail/mailboxes").json()
    assert _inbox(wife)["total_emails"] == 4
    assert wife["own"]["address"] == "wife@scoutguide.net"
    threads = mail_world["c"]["owner"].get("/api/mail/threads").json()
    assert [t["subject"] for t in threads["threads"]] == ["Loan", "Open house"]


def test_user_a_gets_404_for_an_id_of_user_b(mail_world: dict) -> None:
    c = mail_world["c"]["owner"]
    last = mail_world["wife_mails"][-1]
    assert last["id"] not in mail_world["fake"].accounts["accowner"].emails
    assert c.get(f"/api/mail/threads/{last['threadId']}").status_code == 404
    r = c.post(f"/api/mail/messages/{last['id']}/flags", json={"seen": True}, headers=_csrf(c))
    assert r.status_code == 404
    r = c.post(f"/api/mail/messages/{last['id']}/move", json={"to": "trash"}, headers=_csrf(c))
    assert r.status_code == 404
    wife_inbox = mail_world["fake"].mailbox_id("accwife", "inbox")
    assert c.get(f"/api/mail/threads?mailbox={wife_inbox}").status_code == 404
    assert last["keywords"] == {}
    # The browser cannot choose an account ID.
    assert c.get("/api/mail/threads?account=accwife").status_code == 422


def test_both_users_read_alerts_and_each_change_gets_403(mail_world: dict) -> None:
    alert = mail_world["alert"]
    for name in ("owner", "wife"):
        c = mail_world["c"][name]
        body = c.get("/api/mail/mailboxes").json()
        assert body["alerts"]["read_only"] is True
        assert [m["role"] for m in body["alerts"]["mailboxes"]] == ["inbox"]
        r = c.get("/api/mail/threads?account=alerts")
        assert [t["subject"] for t in r.json()["threads"]] == ["New listing"]
        r = c.get(f"/api/mail/threads/{alert['threadId']}?account=alerts")
        assert r.status_code == 200
        for path, payload in (
            (f"/api/mail/threads/{alert['threadId']}/seen?account=alerts", {"seen": True}),
            (f"/api/mail/threads/{alert['threadId']}/move?account=alerts", {"to": "trash"}),
            (f"/api/mail/messages/{alert['id']}/flags?account=alerts", {"flagged": True}),
            (f"/api/mail/messages/{alert['id']}/move?account=alerts", {"to": "archive"}),
        ):
            r = c.post(path, json=payload, headers=_csrf(c))
            assert r.status_code == 403, (path, r.text)
        # The own key cannot change an alerts message either.
        r = c.post(f"/api/mail/messages/{alert['id']}/flags", json={"seen": True}, headers=_csrf(c))
        assert r.status_code == 404
    assert alert["keywords"] == {}
    assert alert["mailboxIds"] == {mail_world["fake"].mailbox_id("accalerts", "inbox"): True}
    hidden = mail_world["hidden"]
    assert (
        mail_world["c"]["owner"].get(f"/api/mail/threads/{hidden['threadId']}?account=alerts").status_code
        == 404
    )


def test_portal_image_url_in_mail_is_removed(mail_world: dict) -> None:
    alert = mail_world["alert"]
    r = mail_world["c"]["owner"].get(f"/api/mail/threads/{alert['threadId']}?account=alerts")
    assert "cdn-redfin.com" not in r.text
    assert "[portal image URL removed]" in r.json()["messages"][0]["body_text"]


def test_search_finds_a_unique_word_in_2_seconds(mail_world: dict) -> None:
    c = mail_world["c"]["owner"]
    start = time.monotonic()
    r = c.get("/api/mail/threads", params={"q": "quokkafern"})
    elapsed = time.monotonic() - start
    assert r.status_code == 200
    assert elapsed <= 2.0
    assert [t["subject"] for t in r.json()["threads"]] == ["Loan"]
    assert {"text": "quokkafern", "mark": True} in r.json()["threads"][0]["snippet"]
    assert (
        mail_world["c"]["wife"].get("/api/mail/threads", params={"q": "quokkafern"}).json()["threads"] == []
    )


def test_changes_need_csrf_and_work_on_the_own_mailbox(mail_world: dict) -> None:
    c = mail_world["c"]["owner"]
    fake = mail_world["fake"]
    oh = next(e for e in fake.accounts["accowner"].emails.values() if e["subject"] == "Open house")
    assert c.post(f"/api/mail/threads/{oh['threadId']}/seen", json={"seen": True}).status_code == 403
    assert oh["keywords"] == {}
    r = c.post(f"/api/mail/threads/{oh['threadId']}/seen", json={"seen": True}, headers=_csrf(c))
    assert r.status_code == 200, r.text
    assert oh["keywords"] == {"$seen": True}
    r = c.post(f"/api/mail/messages/{oh['id']}/move", json={"to": "archive"}, headers=_csrf(c))
    assert r.status_code == 200
    assert r.json()["role"] == "archive"
    r = c.post(f"/api/mail/messages/{oh['id']}/move", json={"to": "inbox"}, headers=_csrf(c))
    assert r.status_code == 200
    r = c.post(f"/api/mail/messages/{oh['id']}/flags", json={"seen": False, "x": 1}, headers=_csrf(c))
    assert r.status_code == 422
    r = c.post(f"/api/mail/messages/{oh['id']}/flags", json={"seen": False}, headers=_csrf(c))
    assert r.status_code == 200
    assert oh["keywords"] == {}


def test_user_with_no_mail_account_gets_404(mail_world: dict) -> None:
    c = mail_world["c"]["other"]
    assert c.get("/api/mail/mailboxes").status_code == 404
    assert c.get("/api/mail/threads?account=alerts").status_code == 404


def test_no_response_and_no_log_line_holds_a_key(mail_world: dict, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    fake = mail_world["fake"]
    texts = []
    for name in ("owner", "wife"):
        c = mail_world["c"][name]
        for path in (
            "/api/mail/mailboxes",
            "/api/mail/threads",
            "/api/mail/threads?account=alerts",
            "/api/mail/threads?q=quokkafern",
            f"/api/mail/threads/{mail_world['alert']['threadId']}?account=alerts",
        ):
            texts.append(c.get(path).text)
        texts.append(json.dumps(dict(c.get("/api/auth/me").headers)))
    # A refused key gives 502 and marks the account. The answer and the log hold no key.
    fake.keys.pop(KEYS["owner"])
    try:
        r = mail_world["c"]["owner"].get("/api/mail/mailboxes")
        assert r.status_code == 502
        texts.append(r.text)
        with psycopg.connect(mail_world["dsn"]) as su:
            failed = su.execute(
                "SELECT auth_failed_at IS NOT NULL FROM ops.mail_accounts WHERE account_slot = 'owner'"
            ).fetchone()[0]
        assert failed
    finally:
        fake.keys[KEYS["owner"]] = "accowner"
    assert mail_world["c"]["owner"].get("/api/mail/mailboxes").status_code == 200
    with psycopg.connect(mail_world["dsn"]) as su:
        failed = su.execute(
            "SELECT auth_failed_at IS NOT NULL FROM ops.mail_accounts WHERE account_slot = 'owner'"
        ).fetchone()[0]
        stored = [
            bytes(r[0])
            for r in su.execute("SELECT value_enc FROM auth.secret WHERE key LIKE 'mail.jmap.app.%'")
        ]
    assert not failed
    assert len(stored) == 4
    for key in KEYS.values():
        for text in texts:
            assert key not in text
        assert key not in caplog.text
        assert all(key.encode() not in blob for blob in stored)


def test_a_refused_alerts_key_marks_the_alerts_account_only(mail_world: dict) -> None:
    """The folder list reads two accounts. A refused alerts key must mark alerts, not the own account."""
    fake = mail_world["fake"]

    def marks() -> dict[str, bool]:
        with psycopg.connect(mail_world["dsn"]) as su:
            rows = su.execute(
                "SELECT account_slot, auth_failed_at IS NOT NULL FROM ops.mail_accounts"
            ).fetchall()
        return dict(rows)

    fake.keys.pop(KEYS["alerts"])
    try:
        # The own folder list still works. The alerts account is absent from the answer.
        res = mail_world["c"]["owner"].get("/api/mail/mailboxes")
        assert res.status_code == 200
        assert res.json()["alerts"] is None
        assert any(m["role"] == "inbox" for m in res.json()["own"]["mailboxes"])
        assert marks() == {"owner": False, "wife": False, "alerts": True, "scout": False}
        # A second folder list with the same failure does not clear the mark.
        assert mail_world["c"]["owner"].get("/api/mail/mailboxes").status_code == 200
        assert marks()["alerts"] is True
        # A direct read of the alerts account still reports the refused key.
        assert mail_world["c"]["owner"].get("/api/mail/threads?account=alerts").status_code == 502
    finally:
        fake.keys[KEYS["alerts"]] = "accalerts"
    res = mail_world["c"]["owner"].get("/api/mail/mailboxes")
    assert res.status_code == 200 and res.json()["alerts"] is not None
    assert marks()["alerts"] is False


def test_an_alerts_failure_of_another_type_keeps_the_own_folder_list(mail_world: dict) -> None:
    """The mail server refuses the alerts account. The own folder list gives 200 and sets no mark."""
    fake = mail_world["fake"]
    # The alerts key now belongs to a different account. The server gives accountNotFound.
    fake.keys[KEYS["alerts"]] = "accowner"
    try:
        res = mail_world["c"]["wife"].get("/api/mail/mailboxes")
        assert res.status_code == 200
        assert res.json()["alerts"] is None and res.json()["own"]["mailboxes"]
    finally:
        fake.keys[KEYS["alerts"]] = "accalerts"
    with psycopg.connect(mail_world["dsn"]) as su:
        row = su.execute(
            "SELECT auth_failed_at IS NOT NULL FROM ops.mail_accounts WHERE account_slot = 'alerts'"
        ).fetchone()
    assert row == (False,)


def test_mail_server_down_gives_503(mail_world: dict) -> None:
    fake = mail_world["fake"]
    fake.fail_status = 503
    try:
        assert mail_world["c"]["owner"].get("/api/mail/mailboxes").status_code == 503
    finally:
        fake.fail_status = None


def test_table_rows_and_grants(mail_world: dict) -> None:
    with psycopg.connect(mail_world["dsn"]) as su:
        rows = su.execute(
            "SELECT account_slot, kind, user_id IS NOT NULL FROM ops.mail_accounts ORDER BY 1"
        ).fetchall()
    assert rows == [
        ("alerts", "shared_alerts", False),
        ("owner", "personal", True),
        ("scout", "app_sender", False),
        ("wife", "personal", True),
    ]
    for role in ("scout_explorer", "scout_readonly"):
        dsn = psycopg.conninfo.make_conninfo(mail_world["dsn"], user=role, password=ROLE_PASSWORD)
        with psycopg.connect(dsn) as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT 1 FROM ops.mail_accounts").fetchall()
    with psycopg.connect(mail_world["dsn"]) as su:
        assert su.execute(
            "SELECT has_table_privilege('scout_worker', 'ops.mail_accounts', 'SELECT')"
        ).fetchone()[0]
        assert not su.execute(
            "SELECT has_column_privilege('scout_worker', 'ops.mail_accounts', 'app_secret_key', 'UPDATE')"
        ).fetchone()[0]
        with pytest.raises(psycopg.errors.CheckViolation):
            su.execute(
                "INSERT INTO ops.mail_accounts (account_slot, kind, jmap_account_id, app_secret_key)"
                " VALUES ('owner', 'shared_alerts', 'x1', 'x1')"
            )


def test_a_new_import_keeps_the_push_state_of_an_unchanged_account(
    mail_world: dict, db_settings: Settings
) -> None:
    """import-keys runs again after new keys. The JMAP state of the push listener (M8a) must stay
    when the account ID is the same. A new account ID starts with an empty state."""
    with psycopg.connect(mail_world["dsn"], autocommit=True) as su:
        su.execute('UPDATE ops.mail_accounts SET jmap_state = \'{"Email": "s7"}\'')
        users = dict(
            su.execute("SELECT account_slot, user_id FROM ops.mail_accounts WHERE user_id IS NOT NULL")
        )
    slots = {
        s: SlotKeys(slot=s, account_id=f"acc{s}", key=k, address=f"{s}@scoutguide.net")
        for s, k in KEYS.items()
    }
    slots["scout"] = SlotKeys(slot="scout", account_id="accscout2", key=KEYS["scout"], address=None)
    box = SecretBox(db_settings.secret_store_key)
    try:
        with psycopg.connect(mail_world["app_dsn"]) as conn:
            store(conn, box, slots, users)
        with psycopg.connect(mail_world["dsn"]) as su:
            states = dict(su.execute("SELECT account_slot, jmap_state FROM ops.mail_accounts"))
        assert states == {
            "owner": {"Email": "s7"},
            "wife": {"Email": "s7"},
            "alerts": {"Email": "s7"},
            "scout": {},
        }
    finally:
        slots["scout"] = SlotKeys(
            slot="scout", account_id="accscout", key=KEYS["scout"], address="scout@scoutguide.net"
        )
        with psycopg.connect(mail_world["app_dsn"]) as conn:
            store(conn, box, slots, users)
    assert mail_world["c"]["owner"].get("/api/mail/mailboxes").status_code == 200
