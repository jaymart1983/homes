"""Database integration tests for Google OIDC provisioning, Admin Users invites, device codes, and sharing."""

from __future__ import annotations

import asyncio
import base64
import secrets
import time

import psycopg
import pytest
from fastapi.testclient import TestClient

from scout.api.app import create_app
from scout.api.config import Settings
from scout.auth import google_oidc, totp
from scout.auth.sessions import CSRF_COOKIE, CSRF_HEADER
from tests.app.conftest import ORIGIN, PASSWORD, make_user


def _login_client(client: TestClient, username: str, password: str = PASSWORD) -> dict[str, str]:
    r1 = client.post(
        "/api/auth/login",
        headers={"Origin": ORIGIN},
        json={"username": username, "password": password},
    )
    assert r1.status_code == 200, r1.text
    csrf = client.cookies[CSRF_COOKIE]
    hdr = {"Origin": ORIGIN, CSRF_HEADER: csrf}
    if r1.json()["next"] == "enroll":
        start = client.post("/api/auth/totp/enroll/start", headers=hdr, json={"password": password})
        assert start.status_code == 200, start.text
        secret_b32 = start.json()["secret"]
        token = start.json()["enroll_token"]
        secret = base64.b32decode(secret_b32 + "=" * (-len(secret_b32) % 8))
        code = totp.code_at(secret, int(time.time() // totp.STEP_SECONDS))
        conf = client.post(
            "/api/auth/totp/enroll/confirm",
            headers=hdr,
            json={"enroll_token": token, "code": code},
        )
        assert conf.status_code == 200, conf.text
    return {"Origin": ORIGIN, CSRF_HEADER: client.cookies[CSRF_COOKIE]}


def test_admin_invite_queues_welcome_email_and_oidc_binds_sub(
    db_settings: Settings, superuser: psycopg.Connection
) -> None:
    admin_user = make_user(superuser, role="admin")
    invite_email = f"friend-{secrets.token_hex(4)}@example.org"
    app = create_app(db_settings)

    with TestClient(app, base_url=ORIGIN) as client:
        hdr = _login_client(client, admin_user)
        resp = client.post(
            "/api/admin/users",
            headers=hdr,
            json={
                "email": invite_email,
                "display_name": "Jordan Friend",
                "role": "member",
                "send_welcome": True,
            },
        )
        assert resp.status_code == 201, resp.text
        data = resp.json()
        assert data["welcome_queued"] is True
        uid = data["user"]["id"]
        assert data["user"]["email"] == invite_email
        assert data["user"]["google_linked"] is False
        assert data["user"]["welcome_status"] == "pending"

        # Trigger synced ops.user_contact.email and queued ops.outbox row.
        contact = superuser.execute(
            "SELECT email FROM ops.user_contact WHERE user_id = %s", (uid,)
        ).fetchone()
        assert contact is not None and contact[0] == invite_email
        outbox = superuser.execute(
            "SELECT payload FROM ops.outbox WHERE user_id = %s AND channel = 'mail' ORDER BY id DESC LIMIT 1",
            (uid,),
        ).fetchone()
        assert outbox is not None
        assert outbox[0]["kind"] == "welcome"
        assert outbox[0]["to_email"] == invite_email

        # OIDC first login binds immutable google_sub for the invited email.
        async def _bind() -> dict:
            async with await psycopg.AsyncConnection.connect(
                host=db_settings.db_host,
                port=db_settings.db_port,
                dbname=db_settings.db_name,
                user=db_settings.db_app_user,
                password=db_settings.db_app_password,
                autocommit=True,
            ) as aconn:
                ident = google_oidc.GoogleIdentity(
                    sub=f"sub-{secrets.token_hex(6)}",
                    email=invite_email,
                    display_name="Jordan Google",
                    avatar_url="",
                )
                return await google_oidc.resolve_or_provision_user(aconn, db_settings, ident)

        bound = asyncio.run(_bind())
        assert bound["id"] == uid
        assert bound["email"] == invite_email

        # Uninvited Google email is rejected.
        async def _reject() -> None:
            async with await psycopg.AsyncConnection.connect(
                host=db_settings.db_host,
                port=db_settings.db_port,
                dbname=db_settings.db_name,
                user=db_settings.db_app_user,
                password=db_settings.db_app_password,
                autocommit=True,
            ) as aconn:
                ident = google_oidc.GoogleIdentity(
                    sub=f"sub-other-{secrets.token_hex(6)}",
                    email="stranger@example.org",
                    display_name="Stranger",
                    avatar_url="",
                )
                await google_oidc.resolve_or_provision_user(aconn, db_settings, ident)

        with pytest.raises(google_oidc.OidcError) as exc_info:
            asyncio.run(_reject())
        assert exc_info.value.status_code == 403

        # Device login code works once and establishes a full session on another client.
        gen = client.post("/api/auth/device-code", headers=hdr)
        assert gen.status_code == 200, gen.text
        code = gen.json()["code"]
        assert len(code) == 6 and code.isdigit()

        pwa_client = TestClient(app, base_url=ORIGIN)
        redeem = pwa_client.post(
            "/api/auth/device-code/redeem",
            headers={"Origin": ORIGIN},
            json={"code": code},
        )
        assert redeem.status_code == 200, redeem.text
        assert pwa_client.get("/api/auth/me").status_code == 200

        # Second redemption of same code is rejected.
        again = pwa_client.post(
            "/api/auth/device-code/redeem",
            headers={"Origin": ORIGIN},
            json={"code": code},
        )
        assert again.status_code == 401


def test_per_user_isolation_and_granular_plus_account_sharing(
    db_settings: Settings, superuser: psycopg.Connection
) -> None:
    alice = make_user(superuser, role="admin")
    bob = make_user(superuser, role="member")
    app = create_app(db_settings)

    with TestClient(app, base_url=ORIGIN) as c_alice, TestClient(app, base_url=ORIGIN) as c_bob:
        h_alice = _login_client(c_alice, alice)
        h_bob = _login_client(c_bob, bob)
        alice_id = c_alice.get("/api/auth/me").json()["id"]
        bob_id = c_bob.get("/api/auth/me").json()["id"]

        # 1. Alice creates a File, Saved Area, Saved Search, Listing Rating, and Mortgage Profile.
        f_resp = c_alice.post(
            "/api/files",
            headers=h_alice,
            json={"title": "Alice Secret House", "kind": "house", "body_md": "Private notes"},
        )
        assert f_resp.status_code == 201, f_resp.text
        file_id = f_resp.json()["file"]["id"]

        area_resp = c_alice.post(
            "/api/saved-areas",
            headers=h_alice,
            json={"name": f"Alice Area {secrets.token_hex(3)}", "bounds": [-116.3, 43.5, -116.1, 43.7]},
        )
        assert area_resp.status_code == 201, area_resp.text
        area_id = area_resp.json()["id"]

        ss_resp = c_alice.post(
            "/api/saved-searches",
            headers=h_alice,
            json={"name": f"Alice Search {secrets.token_hex(3)}", "filters": {}, "notify": "feed"},
        )
        assert ss_resp.status_code == 201, ss_resp.text
        search_id = ss_resp.json()["saved_search"]["id"]

        m_resp = c_alice.put("/api/marks/listing/1", headers=h_alice, json={"rating": 4})
        assert m_resp.status_code == 200, m_resp.text

        mort_resp = c_alice.put(
            "/api/mortgage/profile",
            headers=h_alice,
            json={
                "profile": {"income_amount": 180000, "income_period": "annual", "down_pct": 20},
                "offers": [{"kind": "fixed", "lender": "Alice Credit Union", "rate_pct": 6.125}],
            },
        )
        assert mort_resp.status_code == 200, mort_resp.text

        # 2. By default, Bob sees NONE of Alice's private items.
        assert file_id not in [x["id"] for x in c_bob.get("/api/files").json()["files"]]
        assert c_bob.get(f"/api/files/{file_id}").status_code == 404
        assert area_id not in [x["id"] for x in c_bob.get("/api/saved-areas").json()["areas"]]
        assert search_id not in [x["id"] for x in c_bob.get("/api/saved-searches").json()["saved_searches"]]
        assert not any(
            x["user_id"] == alice_id
            for x in c_bob.get("/api/marks?entity_type=listing&entity_id=1").json()["marks"]
        )
        bob_mort = c_bob.get("/api/mortgage/profile").json()
        assert bob_mort["profile"] is None
        assert c_bob.get(f"/api/mortgage/profile?owner_id={alice_id}").status_code == 403

        # 3. Granular item shares: Alice shares the File, Listing Mark, and Mortgage (all view-only).
        for item_type, item_id in (("file", file_id), ("listing_mark", 1), ("mortgage", alice_id)):
            s = c_alice.post(
                "/api/sharing/items",
                headers=h_alice,
                json={"user_id": bob_id, "item_type": item_type, "item_id": item_id, "permission": "view"},
            )
            assert s.status_code == 201, s.text

        # Bob can read the shared File (shows in all & shared, NOT mine), cannot edit or delete it.
        assert file_id in [x["id"] for x in c_bob.get("/api/files?scope=shared").json()["files"]]
        assert file_id not in [x["id"] for x in c_bob.get("/api/files?scope=mine").json()["files"]]
        assert c_bob.get(f"/api/files/{file_id}").status_code == 200
        assert (
            c_bob.patch(
                f"/api/files/{file_id}", headers=h_bob, json={"version": 1, "title": "Nope"}
            ).status_code
            == 403
        )
        assert c_bob.delete(f"/api/files/{file_id}", headers=h_bob).status_code == 403

        # Bob sees Alice's rating on listing 1 and Alice's mortgage profile (view-only).
        assert any(
            x["user_id"] == alice_id
            for x in c_bob.get("/api/marks?entity_type=listing&entity_id=1").json()["marks"]
        )
        shared_mort = c_bob.get(f"/api/mortgage/profile?owner_id={alice_id}")
        assert shared_mort.status_code == 200
        assert shared_mort.json()["profile"]["income_amount"] == 180000
        assert shared_mort.json()["access"] == "view"
        assert (
            c_bob.put(
                f"/api/mortgage/profile?owner_id={alice_id}",
                headers=h_bob,
                json={"profile": {"income_amount": 999999}, "offers": []},
            ).status_code
            == 403
        )

        # Saved area and saved search are still private to Alice.
        assert area_id not in [x["id"] for x in c_bob.get("/api/saved-areas").json()["areas"]]
        assert search_id not in [x["id"] for x in c_bob.get("/api/saved-searches").json()["saved_searches"]]

        # 4. Whole-account share (edit): Alice shares her full account with Bob.
        acct = c_alice.post(
            "/api/sharing/account",
            headers=h_alice,
            json={"user_id": bob_id, "permission": "edit"},
        )
        assert acct.status_code == 201, acct.text

        assert area_id in [x["id"] for x in c_bob.get("/api/saved-areas?scope=shared").json()["areas"]]
        assert search_id in [
            x["id"] for x in c_bob.get("/api/saved-searches?scope=shared").json()["saved_searches"]
        ]
        # Bob can now edit the File (but still cannot delete it — owner only).
        assert (
            c_bob.patch(
                f"/api/files/{file_id}", headers=h_bob, json={"version": 1, "title": "Edited by Bob"}
            ).status_code
            == 200
        )
        assert c_bob.delete(f"/api/files/{file_id}", headers=h_bob).status_code == 403

        # Revoking the account share removes access to the un-individually-shared area & search again.
        assert c_alice.delete(f"/api/sharing/account/{bob_id}", headers=h_alice).status_code == 200
        assert area_id not in [x["id"] for x in c_bob.get("/api/saved-areas").json()["areas"]]
        assert search_id not in [x["id"] for x in c_bob.get("/api/saved-searches").json()["saved_searches"]]
