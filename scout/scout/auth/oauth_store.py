"""OAuth storage: clients, codes and tokens in the schema auth (PLAN.md section 7.1).

Rules:
- The tables hold only HMAC hashes of codes, access tokens and refresh tokens (key: the session key).
- A client secret is encrypted with the secret store key. Scout decrypts it and compares it in
  constant time. Scout never compares a plain secret from the table.
- Each code works one time. A code expires after 5 minutes.
- Each token maps to one Scout user and one OAuth client.
- A refresh with a revoked refresh token of a rotating client revokes each active token of its grant
  (reuse detection). A token from before MCP-01 has no grant, so then each token of that user and that
  client is revoked.
- Each token keeps the hash of the code that started its grant (MCP-01). A used code that comes back
  revokes each token of that grant (RFC 6749 section 4.1.2).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
from dataclasses import dataclass

from psycopg import AsyncConnection
from psycopg.rows import dict_row

from scout.auth import oauth_config as cfg
from scout.auth import oauth_resources
from scout.auth.crypto import DecryptError, SecretBox, keyed_hash, new_token

# Roles that can hold a token for /mcp. The agent role uses only /mcp/agent (oauth_resources.py, AG-4a).
MCP_ROLES = oauth_resources.COUPLE_MCP.roles


class OAuthError(Exception):
    """An OAuth error with the RFC 6749 error code. The description is safe to show to the client."""

    def __init__(self, error: str, description: str, status: int = 400) -> None:
        super().__init__(description)
        self.error = error
        self.description = description
        self.status = status


@dataclass(frozen=True)
class OAuthClient:
    """One OAuth client row."""

    id: int
    client_id: str
    client_kind: str
    client_name: str | None
    redirect_uris: tuple[str, ...]
    token_auth_method: str
    rotate_refresh: bool
    disabled: bool
    # True for a client from /register that waits for the approval of the admin (OAUTH-UI).
    pending: bool = False

    @property
    def confidential(self) -> bool:
        return self.token_auth_method != "none"  # noqa: S105 (a method name, not a secret)


@dataclass(frozen=True)
class Caller:
    """The user and the client of a valid access token."""

    token_id: int
    user_id: int
    username: str
    display_name: str
    role: str
    client_row_id: int
    client_kind: str
    scopes: tuple[str, ...]

    def has_scope(self, scope: str) -> bool:
        """Return True when the token holds the scope. A read-only grant holds only scout:read."""
        return scope in self.scopes


@dataclass(frozen=True)
class TokenSet:
    """Tokens of one grant. refresh_token is None when the grant keeps the old refresh token."""

    access_token: str
    refresh_token: str | None
    scopes: tuple[str, ...]


def code_hash(key: bytes, code: str) -> bytes:
    return keyed_hash(key, "oauth-code", code)


def access_hash(key: bytes, token: str) -> bytes:
    return keyed_hash(key, "oauth-access", token)


def refresh_hash(key: bytes, token: str) -> bytes:
    return keyed_hash(key, "oauth-refresh", token)


def secret_context(client_id: str) -> str:
    """Return the encryption context of the secret of one client."""
    return f"auth.oauth_client.client_secret_enc:{client_id}"


def pkce_matches(verifier: str, challenge: str) -> bool:
    """Return True when BASE64URL(SHA256(verifier)) equals the S256 challenge (RFC 7636)."""
    digest = hashlib.sha256(verifier.encode("ascii", "replace")).digest()
    computed = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    return hmac.compare_digest(computed, challenge)


_CLIENT_SQL = """
SELECT id, client_id, client_kind, client_name, redirect_uris, token_auth_method, rotate_refresh,
       disabled_at IS NOT NULL AS disabled, pending_at IS NOT NULL AS pending
  FROM auth.oauth_client
"""


def _client(row: dict) -> OAuthClient:
    return OAuthClient(
        id=row["id"],
        client_id=row["client_id"],
        client_kind=row["client_kind"],
        client_name=row["client_name"],
        redirect_uris=tuple(row["redirect_uris"] or ()),
        token_auth_method=row["token_auth_method"],
        rotate_refresh=row["rotate_refresh"],
        disabled=row["disabled"],
        pending=row["pending"],
    )


async def get_client(conn: AsyncConnection, client_id: str) -> OAuthClient | None:
    """Return the client with this client ID, or None.

    A client ID in the CIMD allowlist gets a row with the pinned values. The values in the row cannot
    differ from the pinned copy. An admin can still disable the row and change its display name.
    After the admin deletes the row, the next request of the pinned client makes a new row.
    """
    if not client_id or len(client_id) > 300:
        return None
    pinned = cfg.CIMD_ALLOWLIST.get(client_id)
    async with conn.cursor(row_factory=dict_row) as cur:
        if pinned is not None:
            await cur.execute(
                """
                INSERT INTO auth.oauth_client
                       (client_id, client_kind, client_name, redirect_uris, token_auth_method,
                        metadata_url, rotate_refresh)
                VALUES (%(id)s, %(kind)s, %(name)s, %(uris)s, 'none', %(id)s, true)
                ON CONFLICT (client_id) DO UPDATE
                   SET client_kind = EXCLUDED.client_kind,
                       redirect_uris = EXCLUDED.redirect_uris, token_auth_method = 'none',
                       client_secret_enc = NULL, metadata_url = EXCLUDED.metadata_url,
                       rotate_refresh = true, redirect_bind_prefix = NULL, redirect_bind_until = NULL
                 WHERE (auth.oauth_client.client_kind,
                        auth.oauth_client.redirect_uris, auth.oauth_client.token_auth_method)
                       IS DISTINCT FROM
                       (EXCLUDED.client_kind, EXCLUDED.redirect_uris, 'none')
                """,
                {
                    "id": pinned.client_id,
                    "kind": pinned.client_kind,
                    "name": pinned.client_name,
                    "uris": list(pinned.redirect_uris),
                },
            )
        elif client_id.startswith(("https://", "http://")):
            # A URL client ID that is not in the allowlist. Scout does not fetch CIMD documents.
            return None
        # A deleted client stays in the table for the audit rows. It cannot authenticate.
        await cur.execute(_CLIENT_SQL + " WHERE client_id = %s AND deleted_at IS NULL", (client_id,))
        row = await cur.fetchone()
    return _client(row) if row else None


def redirect_match(client: OAuthClient, uri: str) -> str | None:
    """Return "exact" for a registered URI, "new" for a URI that the client can add, else None.

    A public client needs an exact match. A confidential client also accepts a Google redirect URI
    or a known AI app callback (cfg.is_known_ai_redirect). The secret and PKCE protect the code exchange.
    """
    if uri in client.redirect_uris:
        return "exact"
    if client.confidential and cfg.is_known_ai_redirect(uri) and cfg.redirect_uri_problem(uri) is None:
        return "new"
    return None


def with_redirect(uris: tuple[str, ...] | list[str], uri: str) -> list[str]:
    """Return the URIs with this URI at the end. Keep MAX_REDIRECT_URIS or fewer. Drop the oldest URI."""
    kept = [u for u in uris if u != uri] + [uri]
    return kept[-cfg.MAX_REDIRECT_URIS :]


async def record_redirect(conn: AsyncConnection, client: OAuthClient, uri: str) -> None:
    """Add a new redirect URI to a confidential client after an approval.

    A generic client (kind mcp_other and no URI yet) gets its kind and its refresh rule from the URI.
    The row lock makes two approvals at the same time safe.
    """
    cur = await conn.execute(
        "SELECT redirect_uris, client_kind FROM auth.oauth_client WHERE id = %s FOR UPDATE", (client.id,)
    )
    row = await cur.fetchone()
    if row is None:
        return
    uris, kind = list(row[0] or ()), row[1]
    if uri in uris:
        return
    generic = not uris and kind == "mcp_other"
    await conn.execute(
        """
        UPDATE auth.oauth_client
           SET redirect_uris = %(uris)s, redirect_bind_prefix = NULL, redirect_bind_until = NULL,
               client_kind = CASE WHEN %(generic)s THEN %(kind)s ELSE client_kind END,
               rotate_refresh = CASE WHEN %(generic)s THEN %(rotate)s ELSE rotate_refresh END
         WHERE id = %(id)s
        """,
        {
            "uris": with_redirect(uris, uri),
            "generic": generic,
            "kind": cfg.client_kind_for_redirect(uri),
            "rotate": cfg.rotates_refresh([uri]),
            "id": client.id,
        },
    )


async def verify_client_secret(
    conn: AsyncConnection, box: SecretBox, client: OAuthClient, secret: str
) -> bool:
    """Decrypt the stored secret and compare it with the sent secret in constant time."""
    cur = await conn.execute("SELECT client_secret_enc FROM auth.oauth_client WHERE id = %s", (client.id,))
    row = await cur.fetchone()
    if row is None or row[0] is None:
        return False
    try:
        stored = box.decrypt(bytes(row[0]), secret_context(client.client_id))
    except DecryptError:
        return False
    return hmac.compare_digest(stored, secret.encode("utf-8", "replace"))


async def create_code(
    conn: AsyncConnection,
    key: bytes,
    *,
    client: OAuthClient,
    user_id: int,
    redirect_uri: str,
    scopes: tuple[str, ...],
    resource: str,
    code_challenge: str,
) -> str:
    """Store a new authorization code and return it. Only its hash is stored."""
    code = cfg.CODE_PREFIX + new_token(32)
    await conn.execute(
        """
        INSERT INTO auth.oauth_code
               (code_hash, client_id, user_id, redirect_uri, scopes, resource, code_challenge, expires_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, now() + %s)
        """,
        (
            code_hash(key, code),
            client.id,
            user_id,
            redirect_uri,
            list(scopes),
            resource,
            code_challenge,
            cfg.CODE_LIFETIME,
        ),
    )
    return code


async def _user_can_hold_token(conn: AsyncConnection, user_id: int, resource: str) -> bool:
    """Return True when the user is active and the role of the user can hold a token for the resource."""
    cur = await conn.execute("SELECT role, disabled_at IS NULL FROM auth.app_user WHERE id = %s", (user_id,))
    row = await cur.fetchone()
    return row is not None and bool(row[1]) and oauth_resources.role_can_hold(row[0], resource)


async def _issue(
    conn: AsyncConnection,
    key: bytes,
    *,
    client_row_id: int,
    user_id: int,
    scopes: tuple[str, ...],
    resource: str,
    access_parent: int | None,
    new_refresh: bool,
    refresh_parent: int | None,
    grant_code_hash: bytes | None,
) -> tuple[str, str | None]:
    access = cfg.ACCESS_PREFIX + new_token(32)
    await conn.execute(
        """
        INSERT INTO auth.oauth_token
               (kind, token_hash, client_id, user_id, scopes, resource, parent_id, expires_at,
                grant_code_hash)
        VALUES ('access', %s, %s, %s, %s, %s, %s, now() + %s, %s)
        """,
        (
            access_hash(key, access),
            client_row_id,
            user_id,
            list(scopes),
            resource,
            access_parent,
            cfg.ACCESS_TOKEN_LIFETIME,
            grant_code_hash,
        ),
    )
    refresh: str | None = None
    if new_refresh:
        refresh = cfg.REFRESH_PREFIX + new_token(32)
        await conn.execute(
            """
            INSERT INTO auth.oauth_token
               (kind, token_hash, client_id, user_id, scopes, resource, parent_id, expires_at,
                grant_code_hash)
            VALUES ('refresh', %s, %s, %s, %s, %s, %s, now() + %s, %s)
            """,
            (
                refresh_hash(key, refresh),
                client_row_id,
                user_id,
                list(scopes),
                resource,
                refresh_parent,
                cfg.REFRESH_TOKEN_LIFETIME,
                grant_code_hash,
            ),
        )
    return access, refresh


async def exchange_code(
    conn: AsyncConnection,
    key: bytes,
    *,
    client: OAuthClient,
    code: str,
    redirect_uri: str | None,
    code_verifier: str,
    resource: str | None,
) -> TokenSet:
    """Use a code one time and return new tokens. Raise OAuthError("invalid_grant") on each problem.

    A used code that comes back revokes each token of its grant. The caller must commit the
    transaction also when this function raises, so that the revoke stays.
    """
    hashed = code_hash(key, code)
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            UPDATE auth.oauth_code SET used_at = now()
             WHERE code_hash = %s AND used_at IS NULL
            RETURNING client_id, user_id, redirect_uri, scopes, resource, code_challenge,
                      expires_at > now() AS live
            """,
            (hashed,),
        )
        row = await cur.fetchone()
    bad = OAuthError("invalid_grant", "The authorization code is not valid, expired or used.")
    if row is None:
        await revoke_grant_of_used_code(conn, hashed, client.id)
        raise bad
    if not row["live"] or row["client_id"] != client.id:
        raise bad
    if redirect_uri is not None and redirect_uri != row["redirect_uri"]:
        raise bad
    if resource is not None and cfg.normalize_resource(resource) != row["resource"]:
        raise OAuthError("invalid_target", "The resource is not the resource of the code.")
    if not pkce_matches(code_verifier, row["code_challenge"]):
        raise bad
    if not await _user_can_hold_token(conn, row["user_id"], row["resource"]):
        raise bad
    scopes = tuple(row["scopes"])
    access, refresh = await _issue(
        conn,
        key,
        client_row_id=client.id,
        user_id=row["user_id"],
        scopes=scopes,
        resource=row["resource"],
        access_parent=None,
        new_refresh=True,
        refresh_parent=None,
        grant_code_hash=hashed,
    )
    return TokenSet(access, refresh, scopes)


async def revoke_grant_of_used_code(conn: AsyncConnection, hashed: bytes, client_row_id: int) -> int:
    """Revoke each token of the grant of a used code. Return the count.

    Only the client of the code can cause the revoke. A request for an unknown code changes nothing.
    """
    cur = await conn.execute(
        """
        UPDATE auth.oauth_token t SET revoked_at = now()
          FROM auth.oauth_code c
         WHERE c.code_hash = %(h)s AND c.used_at IS NOT NULL AND c.client_id = %(client)s
           AND t.grant_code_hash = %(h)s AND t.client_id = %(client)s AND t.revoked_at IS NULL
        """,
        {"h": hashed, "client": client_row_id},
    )
    return cur.rowcount


async def revoke_grant(conn: AsyncConnection, grant_code_hash: bytes, client_row_id: int) -> int:
    """Revoke each active token of one grant. Return the count."""
    cur = await conn.execute(
        """
        UPDATE auth.oauth_token SET revoked_at = now()
         WHERE grant_code_hash = %s AND client_id = %s AND revoked_at IS NULL
        """,
        (grant_code_hash, client_row_id),
    )
    return cur.rowcount


async def revoke_client_tokens(conn: AsyncConnection, user_id: int, client_row_id: int) -> int:
    """Revoke each active token of one user and one client. Return the count."""
    cur = await conn.execute(
        """
        UPDATE auth.oauth_token SET revoked_at = now()
         WHERE user_id = %s AND client_id = %s AND revoked_at IS NULL
        """,
        (user_id, client_row_id),
    )
    return cur.rowcount


# A password change or a TOTP change ends the OAuth access of the user. scout.auth.cli uses the same SQL.
REVOKE_USER_TOKENS_SQL = (
    "UPDATE auth.oauth_token SET revoked_at = now() WHERE user_id = %s AND revoked_at IS NULL"
)
DELETE_USER_UNUSED_CODES_SQL = "DELETE FROM auth.oauth_code WHERE user_id = %s AND used_at IS NULL"


async def revoke_user_grants(conn: AsyncConnection, user_id: int) -> int:
    """Revoke each active token of one user and remove the unused codes. Return the number of tokens.

    Call it after a password change or a TOTP change. A person who had the old credentials can have
    an approved client. The web session revoke does not stop that client.
    """
    cur = await conn.execute(REVOKE_USER_TOKENS_SQL, (user_id,))
    count = cur.rowcount
    await conn.execute(DELETE_USER_UNUSED_CODES_SQL, (user_id,))
    return count


async def refresh_grant(
    conn: AsyncConnection,
    key: bytes,
    *,
    client: OAuthClient,
    refresh_token: str,
    scope: tuple[str, ...] | None,
    resource: str | None,
) -> TokenSet:
    """Use a refresh token. Rotate it only when the client rotates refresh tokens."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT id, client_id, user_id, scopes, resource, revoked_at IS NOT NULL AS revoked,
                   expires_at > now() AS live, grant_code_hash
              FROM auth.oauth_token
             WHERE token_hash = %s AND kind = 'refresh'
               FOR UPDATE
            """,
            (refresh_hash(key, refresh_token),),
        )
        row = await cur.fetchone()
    bad = OAuthError("invalid_grant", "The refresh token is not valid, expired or revoked.")
    if row is None or row["client_id"] != client.id:
        raise bad
    if row["revoked"]:
        if client.rotate_refresh:
            # A rotated refresh token came back. Somebody can hold a copy. End the grant.
            # A token from before MCP-01 has no grant hash. Then end each grant of the user and the client.
            if row["grant_code_hash"] is not None:
                await revoke_grant(conn, row["grant_code_hash"], client.id)
            else:
                await revoke_client_tokens(conn, row["user_id"], client.id)
        raise bad
    if not row["live"] or not await _user_can_hold_token(conn, row["user_id"], row["resource"]):
        raise bad
    if resource is not None and cfg.normalize_resource(resource) != row["resource"]:
        raise OAuthError("invalid_target", "The resource is not the resource of the refresh token.")
    granted = tuple(row["scopes"])
    if scope is not None:
        if not set(scope) <= set(granted):
            raise OAuthError("invalid_scope", "The scope is larger than the scope of the grant.")
        granted = tuple(s for s in granted if s in scope)
    if client.rotate_refresh:
        await conn.execute("UPDATE auth.oauth_token SET revoked_at = now() WHERE id = %s", (row["id"],))
    access, refresh = await _issue(
        conn,
        key,
        client_row_id=client.id,
        user_id=row["user_id"],
        scopes=granted,
        resource=row["resource"],
        access_parent=row["id"],
        new_refresh=client.rotate_refresh,
        refresh_parent=row["id"],
        grant_code_hash=row["grant_code_hash"],
    )
    return TokenSet(access, refresh, granted)


async def verify_access_token(conn: AsyncConnection, key: bytes, token: str, resource: str) -> Caller | None:
    """Return the caller of a valid access token for this resource. Return None for each problem."""
    if not token.startswith(cfg.ACCESS_PREFIX) or len(token) > 200:
        return None
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT t.id, t.user_id, t.scopes, t.client_id AS client_row_id, c.client_kind,
                   u.username, u.display_name, u.role,
                   t.last_used_at IS NULL OR t.last_used_at < now() - interval '1 minute' AS touch
              FROM auth.oauth_token t
              JOIN auth.oauth_client c ON c.id = t.client_id
              JOIN auth.app_user u ON u.id = t.user_id
             WHERE t.token_hash = %s AND t.kind = 'access' AND t.revoked_at IS NULL
               AND t.expires_at > now() AND t.resource = %s
               AND c.disabled_at IS NULL AND c.pending_at IS NULL AND u.disabled_at IS NULL
            """,
            (access_hash(key, token), resource),
        )
        row = await cur.fetchone()
    if row is None:
        return None
    if row["touch"]:
        await conn.execute("UPDATE auth.oauth_token SET last_used_at = now() WHERE id = %s", (row["id"],))
    return Caller(
        token_id=row["id"],
        user_id=row["user_id"],
        username=row["username"],
        display_name=row["display_name"],
        role=row["role"],
        client_row_id=row["client_row_id"],
        client_kind=row["client_kind"],
        scopes=tuple(row["scopes"]),
    )


async def token_role(conn: AsyncConnection, key: bytes, token: str) -> str | None:
    """Return the role of the user of a valid access token for any resource. Return None if not valid.

    An MCP endpoint calls this only after verify_access_token fails for its own resource.
    The endpoint then gives 403 to a valid token of a wrong role (oauth_resources.bearer_decision).
    """
    if not token.startswith(cfg.ACCESS_PREFIX) or len(token) > 200:
        return None
    cur = await conn.execute(
        """
        SELECT u.role
          FROM auth.oauth_token t
          JOIN auth.oauth_client c ON c.id = t.client_id
          JOIN auth.app_user u ON u.id = t.user_id
         WHERE t.token_hash = %s AND t.kind = 'access' AND t.revoked_at IS NULL
           AND t.expires_at > now() AND c.disabled_at IS NULL AND u.disabled_at IS NULL
        """,
        (access_hash(key, token),),
    )
    row = await cur.fetchone()
    return row[0] if row else None
