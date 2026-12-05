"""OAUTH-UI tests against a real database: delete TOTP and the rule "one authenticator app at a time".

- POST /api/auth/totp/delete needs a full session, the CSRF token, the password and a current TOTP code.
- The delete removes the TOTP secret and the recovery codes. The other sessions of the user end.
- An enrolled user cannot start a new enroll. The user deletes the old authenticator app first.
- A user with no TOTP cannot approve an AI app on the OAuth consent page.
"""

from __future__ import annotations

import psycopg

from scout.api.config import Settings
from tests.app.conftest import PASSWORD, make_user
from tests.app.test_app_db import _code, _csrf, _enroll, _new_client
from tests.app.test_mcp00_oauth_db import CLAUDE_ID, CLAUDE_REDIRECT, approve, auth_params, new_verifier

URL = "/api/auth/totp/delete"


def _state(superuser: psycopg.Connection, username: str) -> tuple:
    return superuser.execute(
        "SELECT u.totp_secret_enc IS NULL, u.totp_enrolled_at IS NULL,"
        " (SELECT count(*) FROM auth.recovery_code r WHERE r.user_id = u.id),"
        " (SELECT count(*) FROM auth.session s WHERE s.user_id = u.id AND s.revoked_at IS NULL)"
        " FROM auth.app_user u WHERE u.username = %s",
        (username,),
    ).fetchone()


def test_delete_totp_needs_password_code_session_and_csrf(db_settings: Settings, superuser) -> None:
    username = make_user(superuser)
    with _new_client(db_settings) as c, _new_client(db_settings) as other, _new_client(db_settings) as anon:
        secret, codes = _enroll(c, username)
        assert len(codes) > 0
        # A second full session of the same user.
        other.post("/api/auth/login", json={"username": username, "password": PASSWORD})
        r = other.post("/api/auth/totp", json={"code": _code(secret)}, headers=_csrf(other))
        assert r.status_code == 200, r.text
        assert _state(superuser, username)[:2] == (False, False)
        assert _state(superuser, username)[3] == 2

        good = {"password": PASSWORD, "code": _code(secret)}
        # No session, no CSRF token, wrong password, wrong code, missing value: nothing changes.
        assert anon.post(URL, json=good).status_code == 401
        assert c.post(URL, json=good).status_code == 403
        r = c.post(URL, json={"password": "wrong password!", "code": _code(secret)}, headers=_csrf(c))
        assert r.status_code == 401 and "password" in r.json()["detail"]
        r = c.post(URL, json={"password": PASSWORD, "code": "000000"}, headers=_csrf(c))
        assert r.status_code == 401 and "TOTP" in r.json()["detail"]
        assert c.post(URL, json={"password": PASSWORD}, headers=_csrf(c)).status_code == 422
        assert c.post(URL, json={"code": _code(secret)}, headers=_csrf(c)).status_code == 422
        assert _state(superuser, username)[:2] == (False, False)

        # One authenticator app at a time: an enrolled user cannot start a new enroll.
        r = c.post("/api/auth/totp/enroll/start", json={"password": PASSWORD}, headers=_csrf(c))
        assert r.status_code == 409 and "Delete it first" in r.json()["detail"]

        # The delete with the password and a current code.
        r = c.post(URL, json=good, headers=_csrf(c))
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "deleted" and r.json()["user"]["totp_enrolled"] is False
        # The secret and the recovery codes are gone. The other session ended. This session stays.
        assert _state(superuser, username) == (True, True, 0, 1)
        assert other.get("/api/auth/me").status_code == 401
        me = c.get("/api/auth/me")
        assert me.status_code == 200 and me.json()["totp_enrolled"] is False
        # A second delete has nothing to delete.
        assert c.post(URL, json=good, headers=_csrf(c)).status_code == 409

        # The user cannot approve an AI app with no TOTP.
        params = auth_params(CLAUDE_ID, CLAUDE_REDIRECT, new_verifier())
        r = approve(anon, params, username, PASSWORD, _code(secret))
        assert r.status_code == 401

        # The setup flow works again in the same session. The new app replaces nothing.
        r = c.post("/api/auth/totp/enroll/start", json={"password": PASSWORD}, headers=_csrf(c))
        assert r.status_code == 200, r.text
        start = r.json()
        assert start["secret"] != secret
        r = c.post(
            "/api/auth/totp/enroll/confirm",
            json={"enroll_token": start["enroll_token"], "code": _code(start["secret"])},
            headers=_csrf(c),
        )
        assert r.status_code == 200, r.text
        assert len(r.json()["recovery_codes"]) > 0
        assert _state(superuser, username)[:2] == (False, False)
        # The enroll token of a finished setup cannot enroll one more time.
        r = c.post(
            "/api/auth/totp/enroll/confirm",
            json={"enroll_token": start["enroll_token"], "code": _code(start["secret"])},
            headers=_csrf(c),
        )
        assert r.status_code == 409


def test_after_delete_the_next_login_starts_with_the_setup(db_settings: Settings, superuser) -> None:
    username = make_user(superuser)
    with _new_client(db_settings) as c:
        secret, codes = _enroll(c, username)
        r = c.post(URL, json={"password": PASSWORD, "code": _code(secret)}, headers=_csrf(c))
        assert r.status_code == 200, r.text
    with _new_client(db_settings) as c:
        r = c.post("/api/auth/login", json={"username": username, "password": PASSWORD})
        assert r.status_code == 200 and r.json()["next"] == "enroll"
        # The old code and the old recovery codes do not work.
        assert c.post("/api/auth/totp", json={"code": _code(secret)}, headers=_csrf(c)).status_code == 409
        assert c.post("/api/auth/recovery", json={"code": codes[0]}, headers=_csrf(c)).status_code in (
            401,
            409,
        )
        assert c.get("/api/auth/me").status_code == 401


def test_pending_session_cannot_delete_totp(db_settings: Settings, superuser) -> None:
    username = make_user(superuser)
    with _new_client(db_settings) as c:
        secret, _ = _enroll(c, username)
    with _new_client(db_settings) as c:
        c.post("/api/auth/login", json={"username": username, "password": PASSWORD})
        r = c.post(URL, json={"password": PASSWORD, "code": _code(secret)}, headers=_csrf(c))
        assert r.status_code == 401
    assert _state(superuser, username)[:2] == (False, False)
