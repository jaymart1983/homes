"""Login sessions (proposal-data-first.md section 12.1, subsystem-mail.md section 9.3).

- The session cookie has the __Host- prefix, HttpOnly, Secure, Path=/, no Domain and SameSite=Lax.
- The table auth.session holds only HMAC hashes of the session token and the CSRF token.
- A session starts in the pending state after the password step. The TOTP step makes it a full session.
  The full session gets a new token (no session fixation).
- A pending session lasts 10 minutes. It does not slide.
- A full session slides (owner, 2026-11-19). Each use moves expires_at to now() + 90 days.
  The lookup does this at most one time each day for each session. Thus a session ends after 90 days
  with no use, and the installed app stays signed in.
- When the lookup extends a session, the route guard sets the session cookie and the CSRF cookie again
  with the new Max-Age (scout.auth.deps).
- Logout and revoke set revoked_at. The lookup refuses a revoked or expired session. It never extends one.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from fastapi import Response
from psycopg import AsyncConnection
from psycopg.rows import dict_row

from scout.auth.crypto import keyed_hash, new_token

SESSION_COOKIE = "__Host-scout_session"
# The web app reads this cookie and sends its value in the CSRF header. The cookie is not HttpOnly.
CSRF_COOKIE = "__Host-scout_csrf"
CSRF_HEADER = "X-CSRF-Token"

FULL_SESSION_LIFETIME = timedelta(days=90)
PENDING_SESSION_LIFETIME = timedelta(minutes=10)
LAST_SEEN_UPDATE_SECONDS = 60
# The lookup extends a full session at most one time in this interval.
SESSION_EXTEND_INTERVAL = timedelta(days=1)


@dataclass(frozen=True)
class SessionInfo:
    """A valid session and its user."""

    id: int
    user_id: int
    username: str
    display_name: str
    role: str
    mfa_passed: bool
    totp_enrolled: bool
    csrf_token_hash: bytes | None
    email: str | None = None
    avatar_url: str = ""
    # True when this lookup moved expires_at to now() + FULL_SESSION_LIFETIME.
    extended: bool = False


def token_hash(key: bytes, token: str) -> bytes:
    """Return the stored hash of a session token."""
    return keyed_hash(key, "session-token", token)


def csrf_hash(key: bytes, token: str) -> bytes:
    """Return the stored hash of a CSRF token."""
    return keyed_hash(key, "csrf-token", token)


async def create_session(
    conn: AsyncConnection, key: bytes, user_id: int, device_label: str | None, mfa_passed: bool
) -> tuple[str, str, timedelta]:
    """Insert a new session. Return the session token, the CSRF token and the lifetime."""
    token, csrf = new_token(), new_token()
    lifetime = FULL_SESSION_LIFETIME if mfa_passed else PENDING_SESSION_LIFETIME
    await conn.execute(
        """
        INSERT INTO auth.session
               (user_id, token_hash, csrf_token_hash, device_label, mfa_passed_at, expires_at)
        VALUES (%s, %s, %s, %s, CASE WHEN %s THEN now() END, now() + %s)
        """,
        (user_id, token_hash(key, token), csrf_hash(key, csrf), device_label, mfa_passed, lifetime),
    )
    return token, csrf, lifetime


async def upgrade_session(conn: AsyncConnection, key: bytes, session_id: int) -> tuple[str, str, timedelta]:
    """Mark the TOTP step as passed and give the session a new token and a new CSRF token."""
    token, csrf = new_token(), new_token()
    await conn.execute(
        """
        UPDATE auth.session
           SET token_hash = %s, csrf_token_hash = %s, mfa_passed_at = now(),
               expires_at = now() + %s, last_seen_at = now()
         WHERE id = %s AND revoked_at IS NULL
        """,
        (token_hash(key, token), csrf_hash(key, csrf), FULL_SESSION_LIFETIME, session_id),
    )
    return token, csrf, FULL_SESSION_LIFETIME


async def lookup_session(conn: AsyncConnection, key: bytes, token: str) -> SessionInfo | None:
    """Return the session for the token. Return None when it is unknown, expired or revoked."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT s.id, s.user_id, u.username, u.email, u.display_name, u.avatar_url, u.role,
                   s.mfa_passed_at IS NOT NULL AS mfa_passed,
                   u.totp_enrolled_at IS NOT NULL AS totp_enrolled,
                   s.csrf_token_hash,
                   s.last_seen_at < now() - make_interval(secs => %s) AS stale,
                   (s.mfa_passed_at IS NOT NULL AND s.expires_at < now() + %s - %s) AS extend
              FROM auth.session s
              JOIN auth.app_user u ON u.id = s.user_id
             WHERE s.token_hash = %s
               AND s.revoked_at IS NULL
               AND s.expires_at > now()
               AND u.disabled_at IS NULL
               AND u.role IN ('admin', 'member')
            """,
            (
                LAST_SEEN_UPDATE_SECONDS,
                FULL_SESSION_LIFETIME,
                SESSION_EXTEND_INTERVAL,
                token_hash(key, token),
            ),
        )
        row = await cur.fetchone()
    if row is None:
        return None
    stale = row.pop("stale")
    if row.pop("extend"):
        # Slide the full session. The WHERE clause repeats the checks. Thus a session that a parallel
        # request revoked does not get a new end.
        cur = await conn.execute(
            """
            UPDATE auth.session SET last_seen_at = now(), expires_at = now() + %s
             WHERE id = %s AND revoked_at IS NULL AND mfa_passed_at IS NOT NULL AND expires_at > now()
            """,
            (FULL_SESSION_LIFETIME, row["id"]),
        )
        return SessionInfo(**row, extended=cur.rowcount > 0)
    if stale:
        await conn.execute("UPDATE auth.session SET last_seen_at = now() WHERE id = %s", (row["id"],))
    return SessionInfo(**row)


async def revoke_session(conn: AsyncConnection, session_id: int, user_id: int | None = None) -> bool:
    """Revoke one session. When user_id is given, the session must belong to that user."""
    cur = await conn.execute(
        """
        UPDATE auth.session SET revoked_at = now()
         WHERE id = %s AND revoked_at IS NULL AND (%s::int IS NULL OR user_id = %s::int)
        """,
        (session_id, user_id, user_id),
    )
    return cur.rowcount > 0


async def revoke_other_sessions(conn: AsyncConnection, user_id: int, keep_session_id: int) -> None:
    """Revoke each session of the user except one."""
    await conn.execute(
        "UPDATE auth.session SET revoked_at = now() WHERE user_id = %s AND id <> %s AND revoked_at IS NULL",
        (user_id, keep_session_id),
    )


def set_session_cookies(response: Response, token: str, csrf: str, lifetime: timedelta) -> None:
    """Set the session cookie and the CSRF cookie. Both are host-only cookies with the __Host- prefix."""
    max_age = int(lifetime.total_seconds())
    response.set_cookie(
        SESSION_COOKIE, token, max_age=max_age, path="/", secure=True, httponly=True, samesite="lax"
    )
    response.set_cookie(
        CSRF_COOKIE, csrf, max_age=max_age, path="/", secure=True, httponly=False, samesite="lax"
    )


def refresh_session_cookies(response: Response, token: str, csrf: str | None) -> None:
    """Set the cookies of an extended session again with the full Max-Age.

    The server keeps only hashes. Thus the values come from the cookies of the request.
    When csrf is None, only the session cookie gets the new Max-Age.
    """
    max_age = int(FULL_SESSION_LIFETIME.total_seconds())
    response.set_cookie(
        SESSION_COOKIE, token, max_age=max_age, path="/", secure=True, httponly=True, samesite="lax"
    )
    if csrf is not None:
        response.set_cookie(
            CSRF_COOKIE, csrf, max_age=max_age, path="/", secure=True, httponly=False, samesite="lax"
        )


def _drop_set_cookie(response: Response, name: str) -> None:
    prefix = name.encode("latin-1") + b"="
    # Change the list in place. The cached MutableHeaders object uses the same list.
    response.raw_headers[:] = [
        (k, v) for k, v in response.raw_headers if not (k == b"set-cookie" and v.startswith(prefix))
    ]


def clear_session_cookies(response: Response) -> None:
    """Remove the session cookie and the CSRF cookie.

    A route guard can set these cookies earlier in the same response (a slide). Remove those headers first.
    """
    for name in (SESSION_COOKIE, CSRF_COOKIE):
        _drop_set_cookie(response, name)
    for name, http_only in ((SESSION_COOKIE, True), (CSRF_COOKIE, False)):
        response.delete_cookie(name, path="/", secure=True, httponly=http_only, samesite="lax")
