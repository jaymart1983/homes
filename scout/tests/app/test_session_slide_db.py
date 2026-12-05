"""Sliding full sessions (owner, 2026-11-19) against a real database (set SCOUT_TEST_PG_URL).

Covered checks: a use extends a full session to 90 days and sets the cookies again, at most one time
each day. A pending session does not slide. An expired or revoked session stays ended. Logout still
clears the cookies when the same request slides the session.
"""

from __future__ import annotations

from datetime import timedelta

import psycopg

from scout.api.config import Settings
from scout.auth.sessions import (
    CSRF_COOKIE,
    FULL_SESSION_LIFETIME,
    PENDING_SESSION_LIFETIME,
    SESSION_COOKIE,
)
from tests.app.conftest import PASSWORD, make_user
from tests.app.test_app_db import _csrf, _enroll, _new_client

FULL_MAX_AGE = int(FULL_SESSION_LIFETIME.total_seconds())


def _session_id(conn: psycopg.Connection, username: str) -> int:
    row = conn.execute(
        """
        SELECT s.id FROM auth.session s JOIN auth.app_user u ON u.id = s.user_id
         WHERE u.username = %s AND s.revoked_at IS NULL ORDER BY s.id DESC LIMIT 1
        """,
        (username,),
    ).fetchone()
    assert row is not None
    return row[0]


def _left(conn: psycopg.Connection, session_id: int) -> timedelta:
    """Return expires_at - now() of the session."""
    row = conn.execute("SELECT expires_at - now() FROM auth.session WHERE id = %s", (session_id,)).fetchone()
    assert row is not None
    return row[0]


def _set_left(conn: psycopg.Connection, session_id: int, left: timedelta) -> None:
    conn.execute("UPDATE auth.session SET expires_at = now() + %s WHERE id = %s", (left, session_id))


def _cookie_headers(r, name: str) -> list[str]:
    return [h for h in r.headers.get_list("set-cookie") if h.startswith(name + "=")]


def _max_age(header: str) -> int:
    for part in header.split(";"):
        key, _, value = part.strip().partition("=")
        if key.lower() == "max-age":
            return int(value)
    raise AssertionError(f"No Max-Age in {header!r}")


def test_full_session_slides_once_a_day(db_settings: Settings, superuser: psycopg.Connection) -> None:
    username = make_user(superuser)
    with _new_client(db_settings) as c:
        _enroll(c, username)
        sid = _session_id(superuser, username)
        assert _left(superuser, sid) > FULL_SESSION_LIFETIME - timedelta(minutes=1)

        # Less than one day after the last slide: no slide and no cookie.
        _set_left(superuser, sid, FULL_SESSION_LIFETIME - timedelta(hours=23))
        r = c.get("/api/auth/me")
        assert r.status_code == 200
        assert not _cookie_headers(r, SESSION_COOKIE)
        assert _left(superuser, sid) < FULL_SESSION_LIFETIME - timedelta(hours=22)

        # More than one day after the last slide: the session slides to 90 days.
        _set_left(superuser, sid, timedelta(days=40))
        token, csrf = c.cookies.get(SESSION_COOKIE), c.cookies.get(CSRF_COOKIE)
        r = c.get("/api/auth/me")
        assert r.status_code == 200
        assert _left(superuser, sid) > FULL_SESSION_LIFETIME - timedelta(minutes=1)
        (session_header,) = _cookie_headers(r, SESSION_COOKIE)
        (csrf_header,) = _cookie_headers(r, CSRF_COOKIE)
        assert session_header.startswith(f"{SESSION_COOKIE}={token};")
        assert csrf_header.startswith(f"{CSRF_COOKIE}={csrf};")
        assert _max_age(session_header) == FULL_MAX_AGE and _max_age(csrf_header) == FULL_MAX_AGE
        assert "httponly" in session_header.lower() and "httponly" not in csrf_header.lower()

        # The next use on the same day does not slide again.
        r = c.get("/api/auth/me")
        assert r.status_code == 200
        assert not _cookie_headers(r, SESSION_COOKIE) and not _cookie_headers(r, CSRF_COOKIE)
        # The tokens stay the same. A change request with the old CSRF token still works.
        assert c.post("/api/auth/sessions/999999999/revoke", headers=_csrf(c)).status_code == 404


def test_missing_csrf_cookie_is_not_set_again(db_settings: Settings, superuser: psycopg.Connection) -> None:
    username = make_user(superuser)
    with _new_client(db_settings) as c:
        _enroll(c, username)
        sid = _session_id(superuser, username)
        _set_left(superuser, sid, timedelta(days=10))
        c.cookies.delete(CSRF_COOKIE)
        r = c.get("/api/auth/me")
        assert r.status_code == 200
        assert len(_cookie_headers(r, SESSION_COOKIE)) == 1
        assert not _cookie_headers(r, CSRF_COOKIE)


def test_pending_session_does_not_slide(db_settings: Settings, superuser: psycopg.Connection) -> None:
    username = make_user(superuser)
    with _new_client(db_settings) as c:
        r = c.post("/api/auth/login", json={"username": username, "password": PASSWORD})
        assert r.status_code == 200
        sid = _session_id(superuser, username)
        assert _left(superuser, sid) <= PENDING_SESSION_LIFETIME
        _set_left(superuser, sid, timedelta(minutes=2))
        # The lookup runs. require_user then refuses the pending session.
        assert c.get("/api/auth/me").status_code == 401
        # A route for a pending session also does not slide it.
        r = c.post("/api/auth/totp/enroll/start", json={"password": PASSWORD}, headers=_csrf(c))
        assert r.status_code == 200
        assert not _cookie_headers(r, SESSION_COOKIE)
        assert _left(superuser, sid) <= timedelta(minutes=2)


def test_expired_and_revoked_sessions_stay_ended(
    db_settings: Settings, superuser: psycopg.Connection
) -> None:
    username = make_user(superuser)
    with _new_client(db_settings) as c:
        _enroll(c, username)
        sid = _session_id(superuser, username)
        _set_left(superuser, sid, timedelta(seconds=-1))
        assert c.get("/api/auth/me").status_code == 401
        assert _left(superuser, sid) < timedelta(0)

    username = make_user(superuser)
    with _new_client(db_settings) as c:
        _enroll(c, username)
        sid = _session_id(superuser, username)
        _set_left(superuser, sid, timedelta(days=10))
        superuser.execute("UPDATE auth.session SET revoked_at = now() WHERE id = %s", (sid,))
        assert c.get("/api/auth/me").status_code == 401
        assert _left(superuser, sid) < timedelta(days=11)


def test_logout_clears_cookies_when_the_request_slides(
    db_settings: Settings, superuser: psycopg.Connection
) -> None:
    username = make_user(superuser)
    with _new_client(db_settings) as c:
        _enroll(c, username)
        sid = _session_id(superuser, username)
        _set_left(superuser, sid, timedelta(days=10))
        r = c.post("/api/auth/logout", headers=_csrf(c))
        assert r.status_code == 200
        for name in (SESSION_COOKIE, CSRF_COOKIE):
            headers = _cookie_headers(r, name)
            assert len(headers) == 1 and _max_age(headers[0]) == 0, headers
        assert c.get("/api/auth/me").status_code == 401
        row = superuser.execute("SELECT revoked_at FROM auth.session WHERE id = %s", (sid,)).fetchone()
        assert row is not None and row[0] is not None
