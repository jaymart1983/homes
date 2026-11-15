"""M7a send API tests against a real database (set SCOUT_TEST_PG_URL, see conftest.py).

The mail server is the in-memory fake of tests/mail/fake_jmap.py. scout/ops/ci/mail-api-live.sh runs
the send flow against a real Stalwart server and a mock relay.

Covered checks of subsystem-mail.md M7a:
- A reply has In-Reply-To and References.
- Two fast send requests with the same draft give one message (the SQL ledger ops.mail_send).
- An attachment total above the compose limit gets a clear error before the send.
Also: each route needs a session and the CSRF token, user B cannot use a draft of user A, the daily
limit works, and the explorer roles cannot read the ledger.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Iterator

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg_pool import AsyncConnectionPool

from scout.api.app import create_app
from scout.api.config import Settings
from scout.auth.crypto import SecretBox
from scout.egress.mail_jmap import JmapTransport
from scout.mail import compose
from scout.mail.cli import SlotKeys, store
from scout.mail.jmap import JmapClient
from scout.mail.outbox import PgSendLedger
from scout.mail.service import MailService
from tests.app.conftest import ORIGIN, ROLE_PASSWORD, make_user
from tests.app.test_app_db import _csrf, _enroll
from tests.mail.fake_jmap import API_URL, FakeJmap

KEYS = {
    "owner": "API_m7a-db-owner-0123456789abcdef",
    "wife": "API_m7a-db-wife-0123456789abcdef",
    "alerts": "API_m7a-db-alerts-0123456789abcdef",
    "scout": "API_m7a-db-scout-0123456789abcdef",
}
DRAFT = {"to": [{"email": "friend@gmail.com", "name": "Fran"}], "subject": "Hello", "body": "Text."}


@pytest.fixture(scope="module")
def world(db_settings: Settings, database: dict) -> Iterator[dict]:
    fake = FakeJmap()
    for slot, key in KEYS.items():
        fake.add_account(f"acc{slot}", f"{slot}@scoutguide.net", key)
    with psycopg.connect(database["dsn"], autocommit=True) as su:
        # Other test modules use the same database. Start with an empty mail setup.
        su.execute("DELETE FROM ops.mail_send")
        su.execute("DELETE FROM ops.mail_accounts")
        owner = make_user(su, "admin")
        wife = make_user(su, "member")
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
        store(conn, SecretBox(db_settings.secret_store_key), slots, {"owner": ids[owner], "wife": ids[wife]})
    service = MailService(JmapClient(JmapTransport(API_URL, transport=fake.transport())))
    clients = {}
    for name, username in (("owner", owner), ("wife", wife)):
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
            "dsn": database["dsn"],
            "app_dsn": app_dsn,
            "ids": ids,
            "owner": owner,
        }
    finally:
        for c in [*clients.values(), anon]:
            c.__exit__(None, None, None)


def _save(c: TestClient, **kw: object) -> dict:
    r = c.post("/api/mail/drafts", json={**DRAFT, **kw}, headers=_csrf(c))
    assert r.status_code == 200, r.text
    return r.json()


def _rows(world: dict, draft_id: str) -> list[tuple]:
    with psycopg.connect(world["dsn"]) as su:
        return su.execute(
            "SELECT status, attempts, recipient_count, submission_id, error_type FROM ops.mail_send"
            " WHERE draft_email_id = %s",
            (draft_id,),
        ).fetchall()


def test_each_route_needs_a_session_and_each_change_needs_csrf(world: dict) -> None:
    anon, c = world["anon"], world["c"]["owner"]
    assert anon.get("/api/mail/compose/limits").status_code == 401
    assert anon.get("/api/mail/drafts/e1").status_code == 401
    for method, path, body in (
        ("post", "/api/mail/drafts", DRAFT),
        ("post", "/api/mail/send", {"draft_id": "e1"}),
        ("post", "/api/mail/uploads", None),
        ("delete", "/api/mail/drafts/e1", None),
        ("delete", "/api/mail/messages/e1", None),
    ):
        kw = {"json": body} if body is not None else {}
        assert getattr(anon, method)(path, **kw).status_code == 401, path
        # A session with no CSRF token cannot change data.
        assert getattr(c, method)(path, **kw).status_code == 403, path
    assert world["fake"].accounts["accowner"].emails == {}
    limits = c.get("/api/mail/compose/limits").json()
    assert limits["max_attachments_bytes"] == compose.MAX_ATTACHMENTS_BYTES


def test_draft_reply_send_flow_and_one_message_for_fast_requests(world: dict) -> None:
    fake, c = world["fake"], world["c"]["owner"]
    acc = fake.accounts["accowner"]
    source = fake.add_email("accowner", "Tour", "Come at 3?", sender=("Fran", "friend@gmail.com"))
    source["messageId"] = ["CAF-1@mail.gmail.com"]
    source["references"] = ["CAF-0@mail.gmail.com"]
    up = c.post(
        "/api/mail/uploads", content=b"file bytes", headers={**_csrf(c), "Content-Type": "text/plain"}
    )
    assert up.status_code == 200, up.text
    first = _save(c)
    draft = _save(
        c,
        subject="Re: Tour",
        reply={"account": "own", "email_id": source["id"]},
        replace_id=first["draft_id"],
        attachments=[{"blob_id": up.json()["blob_id"], "name": "note.txt", "type": "text/plain"}],
    )
    assert first["draft_id"] not in acc.emails
    got = c.get(f"/api/mail/drafts/{draft['draft_id']}").json()
    assert got["attachments"][0]["name"] == "note.txt" and got["in_reply_to"] == ["CAF-1@mail.gmail.com"]
    assert acc.emails[draft["draft_id"]]["from"][0]["email"] == "owner@scoutguide.net"

    before = len(acc.submissions)
    results: list = []
    gate = threading.Barrier(4)

    def click() -> None:
        gate.wait()
        results.append(c.post("/api/mail/send", json={"draft_id": draft["draft_id"]}, headers=_csrf(c)))

    threads = [threading.Thread(target=click) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert [r.status_code for r in results] == [200] * 4, [r.text for r in results]
    assert len(acc.submissions) - before == 1
    assert sorted(r.json()["duplicate"] for r in results) == [False, True, True, True]
    sub = acc.submissions[-1]
    assert sub["headers"]["inReplyTo"] == ["CAF-1@mail.gmail.com"]
    assert sub["headers"]["references"] == ["CAF-0@mail.gmail.com", "CAF-1@mail.gmail.com"]
    assert _rows(world, draft["draft_id"]) == [("sent", 1, 1, sub["id"], None)]
    # A later request with the same draft sends nothing.
    again = c.post("/api/mail/send", json={"draft_id": draft["draft_id"]}, headers=_csrf(c))
    assert again.json() == {"status": "sent", "duplicate": True, "email_id": draft["draft_id"]}
    assert len(acc.submissions) - before == 1
    # The sent message is not a draft now.
    assert c.get(f"/api/mail/drafts/{draft['draft_id']}").status_code == 404
    assert c.delete(f"/api/mail/drafts/{draft['draft_id']}", headers=_csrf(c)).status_code == 404


def test_user_b_cannot_use_a_draft_of_user_a(world: dict) -> None:
    a, b = world["c"]["owner"], world["c"]["wife"]
    draft = _save(a)
    assert b.get(f"/api/mail/drafts/{draft['draft_id']}").status_code == 404
    assert b.post("/api/mail/send", json={"draft_id": draft["draft_id"]}, headers=_csrf(b)).status_code == 404
    assert b.delete(f"/api/mail/drafts/{draft['draft_id']}", headers=_csrf(b)).status_code == 404
    r = b.post("/api/mail/drafts", json={**DRAFT, "replace_id": draft["draft_id"]}, headers=_csrf(b))
    assert r.status_code == 404
    assert _rows(world, draft["draft_id"]) == []
    assert a.delete(f"/api/mail/drafts/{draft['draft_id']}", headers=_csrf(a)).status_code == 200


def test_error_codes(world: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    fake, c = world["fake"], world["c"]["owner"]
    acc = fake.accounts["accowner"]
    bad = c.post("/api/mail/drafts", json={**DRAFT, "to": [{"email": "nobody"}]}, headers=_csrf(c))
    assert bad.status_code == 400 and "address" in bad.json()["detail"]
    extra = c.post("/api/mail/drafts", json={**DRAFT, "from": "ceo@example.org"}, headers=_csrf(c))
    assert extra.status_code == 422
    # Attachments above the limit: a clear error and no send.
    monkeypatch.setattr(compose, "MAX_ATTACHMENTS_BYTES", 8)
    big = c.post("/api/mail/uploads", content=b"123456789", headers=_csrf(c))
    assert big.status_code == 413
    monkeypatch.setattr(compose, "MAX_ATTACHMENTS_BYTES", 10)
    blobs = [
        c.post("/api/mail/uploads", content=b"1234567", headers=_csrf(c)).json()["blob_id"] for _ in range(2)
    ]
    count = len(acc.emails)
    r = c.post(
        "/api/mail/drafts",
        json={**DRAFT, "attachments": [{"blob_id": b, "name": "f.bin"} for b in blobs]},
        headers=_csrf(c),
    )
    assert r.status_code == 413 and "attachments have 14 bytes" in r.json()["detail"]
    assert len(acc.emails) == count
    monkeypatch.undo()
    # A refused submission gives 422. The ledger row is "failed". A second send works.
    draft = _save(c)
    before = len(acc.submissions)
    fake.submission_error = "forbiddenFrom"
    r = c.post("/api/mail/send", json={"draft_id": draft["draft_id"]}, headers=_csrf(c))
    fake.submission_error = None
    assert r.status_code == 422 and "sender address" in r.json()["detail"]
    assert _rows(world, draft["draft_id"]) == [("failed", 1, 1, None, "forbiddenFrom")]
    # A lost request: the claim stays. The draft cannot change. A fast repeat sends nothing.
    fake.drop_submit = "before"
    r = c.post("/api/mail/send", json={"draft_id": draft["draft_id"]}, headers=_csrf(c))
    assert r.status_code == 503
    assert _rows(world, draft["draft_id"])[0][:2] == ("sending", 2)
    r = c.post("/api/mail/drafts", json={**DRAFT, "replace_id": draft["draft_id"]}, headers=_csrf(c))
    assert r.status_code == 409
    r = c.post("/api/mail/send", json={"draft_id": draft["draft_id"]}, headers=_csrf(c))
    assert r.json() == {"status": "sending", "duplicate": True, "email_id": draft["draft_id"]}
    assert len(acc.submissions) == before
    # After the wait time, the repeat sends one message.
    with psycopg.connect(world["dsn"], autocommit=True) as su:
        su.execute(
            "UPDATE ops.mail_send SET claimed_at = now() - interval '10 minutes' WHERE draft_email_id = %s",
            (draft["draft_id"],),
        )
    r = c.post("/api/mail/send", json={"draft_id": draft["draft_id"]}, headers=_csrf(c))
    assert r.json()["status"] == "sent" and r.json()["duplicate"] is False
    assert len(acc.submissions) == before + 1
    assert _rows(world, draft["draft_id"])[0][:2] == ("sent", 3)


def test_delete_in_trash_removes_the_message(world: dict) -> None:
    fake, c = world["fake"], world["c"]["owner"]
    inbox = fake.add_email("accowner", "Keep", "Text.")
    assert c.delete(f"/api/mail/messages/{inbox['id']}", headers=_csrf(c)).status_code == 404
    moved = c.post(f"/api/mail/messages/{inbox['id']}/move", json={"to": "trash"}, headers=_csrf(c))
    assert moved.status_code == 200
    r = c.delete(f"/api/mail/messages/{inbox['id']}", headers=_csrf(c))
    assert r.status_code == 200 and r.json() == {"deleted": [inbox["id"]]}
    assert inbox["id"] not in fake.accounts["accowner"].emails


def test_sql_ledger_rules(world: dict) -> None:
    uid = world["ids"][world["owner"]]

    async def scenario() -> None:
        async with AsyncConnectionPool(world["app_dsn"], min_size=1, max_size=6, open=False) as pool:
            ledger = PgSendLedger(pool)
            kw = {"daily_limit": 1000, "stale_s": 120.0}
            claims = await asyncio.gather(
                *(ledger.claim(uid, "owner", "ledgerA@scoutguide.net", "eA", 2, 100, **kw) for _ in range(6))
            )
            assert sorted(c.outcome for c in claims) == ["busy"] * 5 + ["new"]
            cid = next(c.id for c in claims if c.outcome == "new")
            assert await ledger.state("owner", "ledgerA@scoutguide.net") == "sending"
            assert (
                await ledger.claim(
                    uid, "owner", "ledgerA@scoutguide.net", "eA", 2, 100, daily_limit=1000, stale_s=0.0
                )
            ).outcome == "takeover"
            await ledger.fail(cid, "tooLarge")
            assert await ledger.state("owner", "ledgerA@scoutguide.net") == "failed"
            assert (
                await ledger.claim(uid, "owner", "ledgerA@scoutguide.net", "eA", 2, 100, **kw)
            ).outcome == "new"
            await ledger.finish(cid, "s77")
            # fail() after finish() changes nothing.
            await ledger.fail(cid, "late")
            assert (
                await ledger.claim(uid, "owner", "ledgerA@scoutguide.net", "eA", 2, 100, **kw)
            ).outcome == "sent"
            # confirm() changes only a claim in "sending".
            assert (
                await ledger.claim(uid, "owner", "ledgerB@scoutguide.net", "eB", 1, 5, **kw)
            ).outcome == "new"
            await ledger.confirm("owner", "ledgerB@scoutguide.net")
            assert await ledger.state("owner", "ledgerB@scoutguide.net") == "sent"
            assert await ledger.state("owner", "ledgerNone@scoutguide.net") is None
            # retire() and claim() are exclusive. A key in "sending" or "sent" cannot retire.
            assert await ledger.retire(uid, "owner", "ledgerA@scoutguide.net", "eA") is False
            assert (
                await ledger.claim(uid, "owner", "ledgerR@scoutguide.net", "eR", 1, 5, **kw)
            ).outcome == "new"
            assert await ledger.retire(uid, "owner", "ledgerR@scoutguide.net", "eR") is False
            assert await ledger.state("owner", "ledgerR@scoutguide.net") == "sending"
            # A key with no row, a failed key and a retired key can retire. Then no claim is possible.
            assert await ledger.retire(uid, "owner", "ledgerS@scoutguide.net", "eS") is True
            assert await ledger.retire(uid, "owner", "ledgerS@scoutguide.net", "eS") is True
            assert await ledger.state("owner", "ledgerS@scoutguide.net") == "retired"
            retired = await ledger.claim(uid, "owner", "ledgerS@scoutguide.net", "eS", 1, 5, **kw)
            assert retired.outcome == "retired"
            assert await ledger.state("owner", "ledgerS@scoutguide.net") == "retired"
            failed = await ledger.claim(uid, "owner", "ledgerT@scoutguide.net", "eT", 1, 5, **kw)
            await ledger.fail(failed.id, "tooLarge")
            assert await ledger.retire(uid, "owner", "ledgerT@scoutguide.net", "eT") is True
            assert await ledger.retire(uid, "owner", None, "eU") is True
            # A row of another user is a data fault. It does not retire.
            other = next(v for k, v in world["ids"].items() if k != world["owner"])
            assert await ledger.retire(other, "owner", "ledgerS@scoutguide.net", "eS") is False
            # One claim and one retire at the same time: exactly one of the two gets the key.
            for i in range(5):
                key = f"ledgerRace{i}@scoutguide.net"
                got, gone = await asyncio.gather(
                    ledger.claim(uid, "owner", key, f"eX{i}", 1, 5, **kw),
                    ledger.retire(uid, "owner", key, f"eX{i}"),
                )
                assert (got.outcome, gone) in (("new", False), ("retired", True))
            # The daily limit counts the rows of the user in "sending" and "sent".
            async with pool.connection() as conn:
                cur = await conn.execute(
                    "SELECT count(*) FROM ops.mail_send WHERE user_id = %s AND status IN ('sending', 'sent')"
                    " AND claimed_at > now() - interval '24 hours'",
                    (uid,),
                )
                used = (await cur.fetchone())[0]
            limit = used + 1
            outs = await asyncio.gather(
                *(
                    ledger.claim(
                        uid,
                        "owner",
                        f"ledgerL{i}@scoutguide.net",
                        f"eL{i}",
                        1,
                        5,
                        daily_limit=limit,
                        stale_s=120.0,
                    )
                    for i in range(4)
                )
            )
            assert sorted(c.outcome for c in outs) == ["limit"] * 3 + ["new"]
            assert await ledger.state("owner", "ledgerL0@scoutguide.net") in ("sending", None)

    asyncio.run(scenario())


def test_the_daily_limit_gives_429(world: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    c = world["c"]["owner"]
    draft = _save(c)
    monkeypatch.setattr(c.app.state.mail_compose, "daily_limit", 0)
    r = c.post("/api/mail/send", json={"draft_id": draft["draft_id"]}, headers=_csrf(c))
    assert r.status_code == 429 and "24 hours" in r.json()["detail"]
    assert _rows(world, draft["draft_id"]) == []


def test_the_ledger_is_not_visible_to_the_explorer_roles(
    world: dict, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    with psycopg.connect(world["dsn"], autocommit=True) as su:
        for role in ("scout_explorer", "scout_readonly"):
            assert not su.execute(
                "SELECT has_table_privilege(%s, 'ops.mail_send', 'SELECT')", (role,)
            ).fetchone()[0]
        assert not su.execute(
            "SELECT has_table_privilege('scout_app', 'ops.mail_send', 'DELETE')"
        ).fetchone()[0]
    c = world["c"]["owner"]
    r = c.post("/api/mail/send", json={"draft_id": "e99999"}, headers=_csrf(c))
    assert r.status_code == 404
    for key in KEYS.values():
        assert key not in r.text and key not in caplog.text
