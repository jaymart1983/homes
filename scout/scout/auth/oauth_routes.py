"""OAuth routes of the MCP server (PLAN.md section 7.1, research/mcp-claude.md section 8).

Routes on the root app (not below /mcp):
- GET /.well-known/oauth-protected-resource/mcp and /.well-known/oauth-protected-resource (RFC 9728)
- GET /.well-known/oauth-protected-resource/mcp/agent (RFC 9728, the agent endpoint of AG-4a)
- GET /.well-known/oauth-authorization-server (RFC 8414)
- GET /authorize: the consent page. POST /authorize: approve or deny.
- POST /token: authorization_code and refresh_token grants. Form-encoded.
- POST /register: Dynamic Client Registration, only inside a window that the admin opens (10 minutes or
  less). Outside a window it gives 403, and the metadata lists no registration endpoint.

Each approval needs the user name, the password and a TOTP code, also when a session exists.
A TOTP code works for one approval only. The approval redirect carries the iss parameter (RFC 9207).

Rate limits (MCP-01):
- POST /authorize: 5 failed approvals in 15 minutes for each user name and each address.
- POST /token: 20 failures in 15 minutes for each pair of client ID and address, and 100 for each address.
- /register: 5 failed registrations in 15 minutes for each address.
"""

from __future__ import annotations

import base64
import binascii
import hmac
import json
import logging
import re
from dataclasses import dataclass
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from psycopg.rows import dict_row

from scout.auth import oauth_config as cfg
from scout.auth import oauth_page, oauth_register, passwords, ratelimit, totp
from scout.auth import oauth_resources as res
from scout.auth.crypto import DecryptError, SecretBox, keyed_hash
from scout.auth.deps import client_ip, get_pools, get_settings
from scout.auth.oauth_store import (
    OAuthClient,
    OAuthError,
    create_code,
    exchange_code,
    get_client,
    record_redirect,
    redirect_match,
    refresh_grant,
    verify_client_secret,
)
from scout.auth.routes import totp_context
from scout.auth.sessions import CSRF_COOKIE, SESSION_COOKIE, csrf_hash, lookup_session

log = logging.getLogger("scout.oauth")

router = APIRouter(tags=["oauth"], include_in_schema=False)

NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}
# CORS for the metadata documents and /token only. A browser-based MCP client (for example the MCP
# Inspector) reads them with fetch(). These routes use no cookie, so "*" gives no ambient access.
# /authorize and /mcp get no CORS header.
CORS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "Authorization, Content-Type, MCP-Protocol-Version",
    "Access-Control-Max-Age": "600",
}
METADATA_HEADERS = {"Cache-Control": "max-age=300", "Access-Control-Allow-Origin": "*"}
# While a registration window is open, the metadata names /register. A short cache lets the entry go away
# soon after the window closes. /register itself checks the window on each request.
METADATA_HEADERS_OPEN = {"Cache-Control": "max-age=30", "Access-Control-Allow-Origin": "*"}
REGISTRATION_CHECK_TIMEOUT = 2.0
_PKCE_RE = re.compile(r"^[A-Za-z0-9._~-]{43,128}$")
_CHALLENGE_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")
_AUTH_PARAMS = (
    "response_type",
    "client_id",
    "redirect_uri",
    "code_challenge",
    "code_challenge_method",
    "state",
    "scope",
    "resource",
)
_BAD_LOGIN = (
    "The user name, the password or the TOTP code is not correct. "
    "Each approval needs a new TOTP code. If you used this code a moment ago, wait for the next code."
)


# Metadata documents ---------------------------------------------------------------------------------


def protected_resource_metadata(public_origin: str, resource: res.ProtectedResource = res.COUPLE_MCP) -> dict:
    """Return the RFC 9728 document of one MCP endpoint. The resource is the exact URL with its path."""
    return resource.metadata(public_origin)


def authorization_server_metadata(public_origin: str, registration_open: bool = False) -> dict:
    """Return the RFC 8414 document. It lists /register only while a registration window is open."""
    base = cfg.issuer(public_origin)
    doc = {
        "issuer": base,
        "authorization_endpoint": base + "/authorize",
        "token_endpoint": base + "/token",
        "response_types_supported": ["code"],
        "response_modes_supported": ["query"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        # "none" is necessary for CIMD (Claude). The secret methods are for the manual Gemini client.
        "token_endpoint_auth_methods_supported": ["none", "client_secret_post", "client_secret_basic"],
        "scopes_supported": list(cfg.ALL_SCOPES),
        "client_id_metadata_document_supported": True,
        "authorization_response_iss_parameter_supported": True,
    }
    if registration_open:
        doc["registration_endpoint"] = base + "/register"
    return doc


@router.get("/.well-known/oauth-protected-resource")
@router.get("/.well-known/oauth-protected-resource/mcp")
async def well_known_protected_resource(request: Request) -> JSONResponse:
    settings = get_settings(request)
    return JSONResponse(protected_resource_metadata(settings.public_origin), headers=METADATA_HEADERS)


@router.get("/.well-known/oauth-protected-resource/mcp/agent")
async def well_known_agent_resource(request: Request) -> JSONResponse:
    settings = get_settings(request)
    return JSONResponse(
        protected_resource_metadata(settings.public_origin, res.AGENT_MCP), headers=METADATA_HEADERS
    )


@router.get("/.well-known/oauth-authorization-server")
async def well_known_authorization_server(request: Request) -> JSONResponse:
    settings = get_settings(request)
    is_open = await registration_open(get_pools(request))
    return JSONResponse(
        authorization_server_metadata(settings.public_origin, registration_open=is_open),
        headers=METADATA_HEADERS_OPEN if is_open else METADATA_HEADERS,
    )


async def registration_open(pools) -> bool:
    """Return True while a registration window is open.

    The metadata must stay available. When the database does not answer in 2 seconds, the answer is
    False (closed). /register checks the window again on each request.
    """
    try:
        async with pools.app.connection(timeout=REGISTRATION_CHECK_TIMEOUT) as conn:
            return await oauth_register.open_window_now(conn) is not None
    except psycopg.Error as exc:
        log.warning("The registration window check failed (%s). The metadata shows /register as closed.", exc)
        return False


# Form parsing ---------------------------------------------------------------------------------------


async def read_form(request: Request) -> dict[str, str]:
    """Read a form-encoded body. Refuse a large body and a parameter that occurs more than one time."""
    ctype = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if ctype != "application/x-www-form-urlencoded":
        raise OAuthError("invalid_request", "The body must be application/x-www-form-urlencoded.")
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > cfg.MAX_FORM_BYTES:
            raise OAuthError("invalid_request", "The request body is too large.")
    try:
        pairs = parse_qsl(body.decode("utf-8"), keep_blank_values=True, strict_parsing=False)
    except UnicodeDecodeError:
        raise OAuthError("invalid_request", "The request body is not valid UTF-8.") from None
    form: dict[str, str] = {}
    for name, value in pairs:
        if name in form:
            raise OAuthError("invalid_request", f"The parameter {name} occurs more than one time.")
        form[name] = value
    return form


# Authorization request ------------------------------------------------------------------------------


class PageError(Exception):
    """An authorize error that Scout shows on a page. Scout does not redirect to an unknown URI."""


@dataclass(frozen=True)
class AuthRequest:
    client: OAuthClient
    redirect_uri: str
    # True for a URI that the confidential client does not have yet. The approval adds it.
    new_redirect: bool
    state: str | None
    code_challenge: str
    requested: tuple[str, ...]
    resource: str
    target: res.ProtectedResource
    params: dict[str, str]


class RedirectError(Exception):
    """An authorize error that Scout sends to the validated redirect URI."""

    def __init__(self, redirect_uri: str, state: str | None, error: str, text: str) -> None:
        super().__init__(text)
        self.redirect_uri = redirect_uri
        self.state = state
        self.error = error
        self.text = text


def with_query(uri: str, values: dict[str, str]) -> str:
    """Add query values to a redirect URI. Keep the query that the URI has."""
    sep = "&" if "?" in uri else "?"
    return uri + sep + urlencode(values)


def parse_scope(raw: str | None) -> tuple[str, ...] | None:
    """Return the scopes of a scope string. Return None for an unknown scope."""
    if raw is None or not raw.strip():
        return ()
    out: list[str] = []
    for item in raw.split():
        if item in cfg.IGNORED_SCOPES:
            continue
        if item not in cfg.ALL_SCOPES:
            return None
        if item not in out:
            out.append(item)
    return tuple(out)


async def validate_auth_request(conn, public_origin: str, params: dict[str, str]) -> AuthRequest:
    """Check an authorization request. Raise PageError or RedirectError."""
    client = await get_client(conn, params.get("client_id", ""))
    if client is None or client.disabled:
        raise PageError("Homes does not know this app (client ID), or the admin disabled it.")
    redirect_uri = params.get("redirect_uri", "")
    if not redirect_uri:
        if len(client.redirect_uris) != 1:
            raise PageError("The request has no redirect URI.")
        redirect_uri = client.redirect_uris[0]
    match = redirect_match(client, redirect_uri)
    if match is None:
        raise PageError(
            "The redirect URI is not registered for this app. "
            f"The request sent: {redirect_uri[: cfg.MAX_REDIRECT_URI_LENGTH]}"
        )
    state = params.get("state") or None
    if state is not None and len(state) > cfg.MAX_STATE_LENGTH:
        raise PageError("The state value is too long.")

    def fail(error: str, text: str) -> RedirectError:
        return RedirectError(redirect_uri, state, error, text)

    if params.get("response_type") != "code":
        raise fail("unsupported_response_type", "Homes supports only response_type=code.")
    challenge = params.get("code_challenge", "")
    if params.get("code_challenge_method") != "S256" or not _CHALLENGE_RE.fullmatch(challenge):
        raise fail("invalid_request", "PKCE with code_challenge_method=S256 is necessary.")
    requested = parse_scope(params.get("scope"))
    if requested is None:
        raise fail("invalid_scope", "The request has an unknown scope.")
    # A request with no resource is for the couple endpoint /mcp.
    resource = cfg.normalize_resource(params.get("resource") or cfg.resource_url(public_origin))
    target = res.for_url(public_origin, resource)
    if target is None:
        raise fail("invalid_target", "The resource is not a Homes MCP endpoint.")
    # Scout drops each scope that a token for this resource cannot hold.
    requested = res.granted_scopes(target, requested) or target.challenge_scopes
    kept = {name: params[name] for name in _AUTH_PARAMS if params.get(name)}
    return AuthRequest(
        client=client,
        redirect_uri=redirect_uri,
        new_redirect=match == "new",
        state=state,
        code_challenge=challenge,
        requested=requested,
        resource=resource,
        target=target,
        params=kept,
    )


# Claude on the web or Gemini on the web can open /authorize in a popup. The callback page of the client
# then uses window.opener to report the result. COOP same-origin cuts that link, so these pages send
# unsafe-none. SecurityHeadersMiddleware keeps this value.
# The pages keep frame-ancestors 'none' and X-Frame-Options DENY.
PAGE_HEADERS = dict(NO_STORE, **{"Cross-Origin-Opener-Policy": "unsafe-none"})


def _html(content: str, status: int = 200) -> HTMLResponse:
    """Return a consent page, an error page or a return page of /authorize."""
    return HTMLResponse(content, status_code=status, headers=PAGE_HEADERS)


def _client_label(client: OAuthClient) -> str:
    return client.client_name or oauth_page.KIND_LABELS.get(client.client_kind, "MCP client")


def _redirect_error_page(exc: RedirectError, iss: str) -> HTMLResponse:
    values = {"error": exc.error, "error_description": exc.text}
    if exc.state is not None:
        values["state"] = exc.state
    values["iss"] = iss
    return _html(oauth_page.return_page("the app", with_query(exc.redirect_uri, values), approved=False))


def _query_params(request: Request) -> dict[str, str]:
    params: dict[str, str] = {}
    for name in _AUTH_PARAMS:
        values = request.query_params.getlist(name)
        if len(values) > 1:
            raise PageError(f"The parameter {name} occurs more than one time.")
        if values:
            params[name] = values[0]
    return params


@router.options("/.well-known/oauth-protected-resource")
@router.options("/.well-known/oauth-protected-resource/mcp")
@router.options("/.well-known/oauth-protected-resource/mcp/agent")
@router.options("/.well-known/oauth-authorization-server")
@router.options("/token")
@router.options("/register")
async def cors_preflight() -> Response:
    """Answer a CORS preflight for the metadata documents, /token and /register."""
    return Response(status_code=204, headers=CORS)


def _use_session_consent(settings, target: res.ProtectedResource) -> bool:
    """Human MCP consent uses the active Google-authenticated session when Google OIDC is enabled."""
    return bool(settings.google_enabled and target is not res.AGENT_MCP)


async def _session_from_request(conn, settings, request: Request):
    token = request.cookies.get(SESSION_COOKIE)
    if not token or len(token) > 200:
        return None
    session = await lookup_session(conn, settings.session_key, token)
    if session is None or not session.mfa_passed:
        return None
    return session


@router.get("/authorize")
async def authorize_page(request: Request) -> Response:
    """Show the consent page for a valid authorization request."""
    settings = get_settings(request)
    pools = get_pools(request)
    signed_in_as: str | None = None
    csrf_token: str | None = None
    try:
        params = _query_params(request)
        async with pools.app.connection() as conn:
            req = await validate_auth_request(conn, settings.public_origin, params)
            if _use_session_consent(settings, req.target):
                session = await _session_from_request(conn, settings, request)
                if session is None or session.role not in req.target.roles:
                    next_target = "/authorize"
                    if request.url.query:
                        next_target = f"/authorize?{request.url.query}"
                    return RedirectResponse(
                        f"/auth/google/start?{urlencode({'next': next_target})}",
                        status_code=302,
                        headers=PAGE_HEADERS,
                    )
                signed_in_as = session.email or session.display_name or session.username
                csrf_token = request.cookies.get(CSRF_COOKIE) or ""
    except PageError as exc:
        return _html(oauth_page.error_page(str(exc)), 400)
    except RedirectError as exc:
        return _redirect_error_page(exc, cfg.issuer(settings.public_origin))
    return _html(
        oauth_page.consent_page(
            client_name=_client_label(req.client),
            client_kind=req.client.client_kind,
            redirect_uri=req.redirect_uri,
            new_redirect=req.new_redirect,
            params=req.params,
            requested=req.requested,
            offered=req.target.scopes,
            resource_name=req.target.name,
            pending=req.client.pending,
            signed_in_as=signed_in_as,
            csrf_token=csrf_token,
        )
    )


@dataclass
class _Login:
    user_id: int | None = None
    ok: bool = False
    blocked: bool = False
    role: str | None = None
    signed_in_as: str | None = None


async def _check_session_approval(
    conn, request: Request, settings, form: dict[str, str], roles: frozenset[str]
) -> _Login:
    """Verify the active Google-authenticated session and hidden CSRF form token."""
    session = await _session_from_request(conn, settings, request)
    if session is None or session.role not in roles:
        return _Login(ok=False)
    sent_csrf = form.get("csrf_token", "")
    if (
        not sent_csrf
        or session.csrf_token_hash is None
        or not hmac.compare_digest(csrf_hash(settings.session_key, sent_csrf), session.csrf_token_hash)
    ):
        return _Login(ok=False, signed_in_as=session.email or session.display_name or session.username)
    return _Login(
        user_id=session.user_id,
        ok=True,
        role=session.role,
        signed_in_as=session.email or session.display_name or session.username,
    )


async def _check_login(
    conn, request: Request, settings, form: dict[str, str], roles: frozenset[str]
) -> _Login:
    """Check the user name, the password and the TOTP code. Write one attempt row.

    The role of the user must be a role of the requested resource (oauth_resources.py).
    """
    username = form.get("username", "").strip().lower()[:64]
    password = form.get("password", "")[: passwords.MAX_PASSWORD_LENGTH]
    code = form.get("totp", "")[:10]
    name_hash = keyed_hash(settings.session_key, "login-name", username)
    ip = client_ip(request, settings)
    if await ratelimit.is_blocked(conn, "authorize", name_hash=name_hash, client_ip=ip):
        return _Login(blocked=True)
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT id, pw_hash, role, totp_secret_enc, disabled_at IS NOT NULL AS disabled
              FROM auth.app_user WHERE username = %s
            """,
            (username,),
        )
        user = await cur.fetchone()
    ok = passwords.verify_password(user["pw_hash"] if user else None, password)
    if ok and user is not None:
        ok = not user["disabled"] and user["role"] in roles and user["totp_secret_enc"] is not None
    if ok and user is not None:
        try:
            secret = SecretBox(settings.secret_store_key).decrypt(
                bytes(user["totp_secret_enc"]), totp_context(user["id"])
            )
        except DecryptError:
            secret = None
        step = totp.matched_step(secret, code) if secret is not None else None
        ok = step is not None and await _use_totp_step(conn, user["id"], step)
    user_id = user["id"] if user else None
    await ratelimit.record_attempt(conn, "authorize", ok, user_id=user_id, name_hash=name_hash, client_ip=ip)
    return _Login(user_id=user_id, ok=ok, role=user["role"] if user else None)


async def _use_totp_step(conn, user_id: int, step: int) -> bool:
    """Store the TOTP step of an approval. Return False when this step or a later step was used before."""
    cur = await conn.execute(
        """
        UPDATE auth.app_user SET authorize_totp_step = %(step)s
         WHERE id = %(id)s AND (authorize_totp_step IS NULL OR authorize_totp_step < %(step)s)
        """,
        {"step": step, "id": user_id},
    )
    return cur.rowcount == 1


@router.post("/authorize")
async def authorize_decision(request: Request) -> Response:
    """Approve or deny an authorization request."""
    settings = get_settings(request)
    pools = get_pools(request)
    iss = cfg.issuer(settings.public_origin)
    origin = request.headers.get("origin")
    # A browser can send "Origin: null" under the no-referrer policy. Refuse only a foreign origin.
    if origin not in (None, "null") and origin.rstrip("/") != cfg.issuer(settings.public_origin):
        return _html(oauth_page.error_page("The request came from a different site."), 403)
    try:
        form = await read_form(request)
    except OAuthError as exc:
        return _html(oauth_page.error_page(exc.description), 400)
    params = {name: form[name] for name in _AUTH_PARAMS if name in form}
    decision = form.get("decision")
    result: Response | None = None
    async with pools.app.connection() as conn:
        try:
            req = await validate_auth_request(conn, settings.public_origin, params)
        except PageError as exc:
            return _html(oauth_page.error_page(str(exc)), 400)
        except RedirectError as exc:
            return _redirect_error_page(exc, iss)
        label = _client_label(req.client)
        if decision != "approve":
            values = {"error": "access_denied", "error_description": "The user denied the request."}
            if req.state is not None:
                values["state"] = req.state
            values["iss"] = iss
            return _html(oauth_page.return_page(label, with_query(req.redirect_uri, values), approved=False))
        session_mode = _use_session_consent(settings, req.target)
        if session_mode:
            login = await _check_session_approval(conn, request, settings, form, req.target.roles)
        else:
            login = await _check_login(conn, request, settings, form, req.target.roles)
        if login.blocked or not login.ok or login.user_id is None:
            if session_mode:
                message = "Your Homes session expired or the page token did not match. Reload and try again."
            else:
                message = (
                    "Too many failed attempts. Wait 15 minutes and try again."
                    if login.blocked
                    else _BAD_LOGIN
                )
            result = _html(
                oauth_page.consent_page(
                    client_name=label,
                    client_kind=req.client.client_kind,
                    redirect_uri=req.redirect_uri,
                    new_redirect=req.new_redirect,
                    params=req.params,
                    requested=req.requested,
                    offered=req.target.scopes,
                    resource_name=req.target.name,
                    username=form.get("username", "")[:64],
                    error=message,
                    pending=req.client.pending,
                    signed_in_as=login.signed_in_as if session_mode else None,
                    csrf_token=(request.cookies.get(CSRF_COOKIE) or "") if session_mode else None,
                ),
                429 if login.blocked else 401,
            )
        elif req.client.pending and login.role != "admin":
            # Only an admin can approve a client that registered itself through /register.
            log.info(
                "OAuth approval refused: user %s is no admin and client %s is pending.",
                login.user_id,
                req.client.id,
            )
            result = _html(
                oauth_page.error_page(
                    "This app is new and waits for the approval of the Homes admin. Ask the admin to "
                    "approve it. Then connect the app again."
                ),
                403,
            )
        elif req.client.pending and not await oauth_register.approve_pending(conn, req.client.id):
            result = _html(oauth_page.error_page("This app does not wait for an approval now."), 400)
        else:
            if req.client.pending:
                log.info(
                    "OAuth registration audit: admin user %s approved pending client %s (%s) on the"
                    " consent page. Registration is off.",
                    login.user_id,
                    req.client.id,
                    req.client.client_id,
                )
            if req.new_redirect:
                await record_redirect(conn, req.client, req.redirect_uri)
                log.info(
                    "OAuth redirect audit: user %s added a redirect URI with host %s to client %s.",
                    login.user_id,
                    urlsplit(req.redirect_uri).hostname,
                    req.client.id,
                )
            scopes = [cfg.SCOPE_READ]
            if form.get("grant_write") == "1":
                scopes.append(cfg.SCOPE_WRITE)
            # Keep only the scopes that the requested resource permits.
            scopes = list(res.granted_scopes(req.target, tuple(scopes)))
            code = await create_code(
                conn,
                settings.session_key,
                client=req.client,
                user_id=login.user_id,
                redirect_uri=req.redirect_uri,
                scopes=tuple(scopes),
                resource=req.resource,
                code_challenge=req.code_challenge,
            )
            values = {"code": code}
            if req.state is not None:
                values["state"] = req.state
            values["iss"] = iss
            log.info(
                "OAuth approval: user %s approved client %s (%s) with scopes %s.",
                login.user_id,
                req.client.id,
                req.client.client_kind,
                " ".join(scopes),
            )
            result = _html(oauth_page.return_page(label, with_query(req.redirect_uri, values), approved=True))
    # The block above commits the attempt row and the code before the response goes out.
    return result


# Token endpoint -------------------------------------------------------------------------------------


def _token_error(exc: OAuthError, basic: bool = False) -> JSONResponse:
    headers = dict(NO_STORE, **{"Access-Control-Allow-Origin": "*"})
    if exc.status == 401 and basic:
        headers["WWW-Authenticate"] = 'Basic realm="scout"'
    return JSONResponse(
        {"error": exc.error, "error_description": exc.description}, status_code=exc.status, headers=headers
    )


def _basic_credentials(request: Request) -> tuple[str, str] | None:
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("basic "):
        return None
    try:
        raw = base64.b64decode(header[6:].strip(), validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError):
        raise OAuthError("invalid_client", "The Basic credentials are not valid.", 401) from None
    if ":" not in raw:
        raise OAuthError("invalid_client", "The Basic credentials are not valid.", 401)
    client_id, secret = raw.split(":", 1)
    # RFC 6749 section 2.3.1: the client ID and the secret are form-encoded before Basic encoding.
    return unquote(client_id.replace("+", " ")), unquote(secret.replace("+", " "))


async def _authenticate_client(conn, settings, request: Request, form: dict[str, str]) -> OAuthClient:
    """Return the client of a token request. Raise OAuthError("invalid_client") on each problem."""
    basic = _basic_credentials(request)
    if basic is not None and ("client_secret" in form or form.get("client_id", basic[0]) != basic[0]):
        raise OAuthError("invalid_request", "Use one client authentication method only.")
    client_id = basic[0] if basic else form.get("client_id", "")
    secret = basic[1] if basic else form.get("client_secret")
    bad = OAuthError("invalid_client", "Client authentication failed.", 401)
    client = await get_client(conn, client_id)
    # A pending client waits for the approval of the admin. It cannot get a token.
    if client is None or client.disabled or client.pending:
        raise bad
    if client.confidential:
        box = SecretBox(settings.secret_store_key)
        if not secret or not await verify_client_secret(conn, box, client, secret):
            raise bad
    elif secret:
        # A public client has no secret. A sent secret shows a wrong client configuration.
        raise bad
    return client


def _claimed_client_id(request: Request, form: dict[str, str]) -> str:
    """Return the client ID that a token request names, for the rate-limit key only. Not checked."""
    try:
        basic = _basic_credentials(request)
    except OAuthError:
        basic = None
    return (basic[0] if basic else form.get("client_id", ""))[:300]


@router.post("/token")
async def token(request: Request) -> JSONResponse:
    """Token endpoint: the authorization_code grant and the refresh_token grant."""
    settings = get_settings(request)
    pools = get_pools(request)
    used_basic = request.headers.get("authorization", "").lower().startswith("basic ")
    try:
        form = await read_form(request)
    except OAuthError as exc:
        return _token_error(exc)
    ip = client_ip(request, settings)
    pair_key = keyed_hash(
        settings.session_key, "token-client-ip", f"{_claimed_client_id(request, form)}|{ip}"
    )
    error: OAuthError | None = None
    payload: dict | None = None
    async with pools.app.connection() as conn:
        if await ratelimit.is_blocked(
            conn, "token", name_hash=pair_key, max_failures=cfg.TOKEN_MAX_FAILURES_CLIENT_IP
        ) or await ratelimit.is_blocked(conn, "token", client_ip=ip, max_failures=cfg.TOKEN_MAX_FAILURES_IP):
            error = OAuthError("invalid_request", "Too many failed token requests. Wait 15 minutes.", 429)
        else:
            try:
                client = await _authenticate_client(conn, settings, request, form)
                grant = form.get("grant_type")
                if grant == "authorization_code":
                    code = form.get("code", "")
                    verifier = form.get("code_verifier", "")
                    if not code or not _PKCE_RE.fullmatch(verifier):
                        raise OAuthError(
                            "invalid_request", "The code and a valid code_verifier are necessary."
                        )
                    tokens = await exchange_code(
                        conn,
                        settings.session_key,
                        client=client,
                        code=code,
                        redirect_uri=form.get("redirect_uri") or None,
                        code_verifier=verifier,
                        resource=form.get("resource") or None,
                    )
                elif grant == "refresh_token":
                    refresh = form.get("refresh_token", "")
                    if not refresh.startswith(cfg.REFRESH_PREFIX) or len(refresh) > 200:
                        raise OAuthError(
                            "invalid_grant", "The refresh token is not valid, expired or revoked."
                        )
                    scope = None
                    if form.get("scope"):
                        scope = parse_scope(form["scope"])
                        if scope is None:
                            raise OAuthError("invalid_scope", "The request has an unknown scope.")
                    tokens = await refresh_grant(
                        conn,
                        settings.session_key,
                        client=client,
                        refresh_token=refresh,
                        scope=scope,
                        resource=form.get("resource") or None,
                    )
                else:
                    raise OAuthError(
                        "unsupported_grant_type", "Homes supports authorization_code and refresh_token."
                    )
                payload = {
                    "access_token": tokens.access_token,
                    "token_type": "Bearer",
                    "expires_in": int(cfg.ACCESS_TOKEN_LIFETIME.total_seconds()),
                    "scope": " ".join(tokens.scopes),
                }
                if tokens.refresh_token is not None:
                    payload["refresh_token"] = tokens.refresh_token
            except OAuthError as exc:
                error = exc
            if error is not None and error.error in ("invalid_client", "invalid_grant"):
                await ratelimit.record_attempt(conn, "token", False, name_hash=pair_key, client_ip=ip)
    # The block above commits the used code, a revoke and the attempt row also for an error.
    if error is not None:
        log.info("OAuth token request refused: %s.", error.error)
        return _token_error(error, basic=used_basic)
    return JSONResponse(payload, headers=dict(NO_STORE, **{"Access-Control-Allow-Origin": "*"}))


# Registration ---------------------------------------------------------------------------------------


_REGISTER_CLOSED = {
    "error": "access_denied",
    "error_description": "Client registration is closed. Ask the Homes admin to open it in Settings.",
}
_REGISTER_PENDING = {
    "error": "access_denied",
    "error_description": "One app waits for the approval of the Homes admin. Homes accepts no second "
    "registration until the admin approves or denies it.",
}


# /register uses no cookie. A browser-based client (for example the MCP Inspector) registers with fetch().
REGISTER_HEADERS = dict(NO_STORE, **{"Access-Control-Allow-Origin": "*"})


def _register_error(status: int, error: str, text: str) -> JSONResponse:
    return JSONResponse(
        {"error": error, "error_description": text}, status_code=status, headers=REGISTER_HEADERS
    )


async def _read_json(request: Request) -> object:
    """Read a JSON body of 16 kB or less. Raise OAuthError for a bad body."""
    ctype = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if ctype != "application/json":
        raise OAuthError("invalid_client_metadata", "The body must be application/json.")
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > oauth_register.MAX_BODY_BYTES:
            raise OAuthError("invalid_client_metadata", "The request body is too large.")
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise OAuthError("invalid_client_metadata", "The body is not valid JSON.") from None


@router.post("/register")
async def register(request: Request) -> JSONResponse:
    """Dynamic Client Registration (RFC 7591). It works only inside an open admin window.

    Claude uses CIMD and Gemini uses a manual client, so the window is for a client that needs DCR.
    The new client is pending. The admin approves or denies it. Only one pending client at a time.
    """
    settings = get_settings(request)
    pools = get_pools(request)
    ip = client_ip(request, settings)
    result: JSONResponse
    async with pools.app.connection() as conn:
        if await ratelimit.is_blocked(conn, "register", client_ip=ip):
            return _register_error(429, "access_denied", "Too many failed registrations. Wait 15 minutes.")
        window = await oauth_register.open_window_now(conn, lock=True)
        if window is None:
            await ratelimit.record_attempt(conn, "register", False, client_ip=ip)
            result = JSONResponse(_REGISTER_CLOSED, status_code=403, headers=REGISTER_HEADERS)
        elif await oauth_register.pending_clients(conn):
            await ratelimit.record_attempt(conn, "register", False, client_ip=ip)
            log.info("OAuth registration audit: refused a registration from %s. One client is pending.", ip)
            result = JSONResponse(_REGISTER_PENDING, status_code=403, headers=REGISTER_HEADERS)
        else:
            try:
                meta = oauth_register.check_metadata(await _read_json(request))
            except OAuthError as exc:
                await ratelimit.record_attempt(conn, "register", False, client_ip=ip)
                result = _register_error(400, exc.error, exc.description)
            else:
                async with conn.transaction():
                    body = await oauth_register.register_client(
                        conn, SecretBox(settings.secret_store_key), window, meta, ip
                    )
                await ratelimit.record_attempt(conn, "register", True, client_ip=ip)
                log.info(
                    "OAuth registration audit: client %s (%s) registered from %s in window %s."
                    " It waits for the approval of the admin.",
                    body["client_id"],
                    meta.client_kind,
                    ip,
                    window.id,
                )
                result = JSONResponse(body, status_code=201, headers=REGISTER_HEADERS)
    # The block above commits the attempt row and the new client before the response goes out.
    return result


@router.api_route("/register", methods=["GET", "PUT", "DELETE"])
async def register_other_methods(request: Request) -> JSONResponse:
    """Scout has no client configuration endpoint (RFC 7592). Each other method gives 403."""
    settings = get_settings(request)
    pools = get_pools(request)
    async with pools.app.connection() as conn:
        await ratelimit.record_attempt(conn, "register", False, client_ip=client_ip(request, settings))
    return JSONResponse(_REGISTER_CLOSED, status_code=403, headers=NO_STORE)
