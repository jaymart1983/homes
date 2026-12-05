"""MCP-00 unit tests with no database: metadata, the 401 challenge, client rules and PKCE."""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

from scout.api.app import create_app
from scout.api.config import Settings
from scout.auth import oauth_config as cfg
from scout.auth.oauth_routes import authorization_server_metadata, parse_scope, protected_resource_metadata
from scout.auth.oauth_store import OAuthClient, pkce_matches, redirect_match, with_redirect
from scout.mcp import server as mcp_server
from tests.app.conftest import ORIGIN

GOOGLE_URI = "https://oauth-redirect.googleusercontent.com/r/user_bound_custom-mcp-1234567890-testserver"
# The URI that Gemini sent on 2026-11-15 to a client with a closed bind window.
GEMINI_SEEN_URI = (
    "https://oauth-redirect.googleusercontent.com/r/user_bound_custom-mcp-39cda54858c24808b6240fda"
)
CLAUDE_CALLBACK = cfg.CLAUDE_CIMD.redirect_uris[0]


@pytest.fixture(scope="module")
def client(settings_module: Settings):
    with TestClient(create_app(settings_module), base_url=ORIGIN) as c:
        yield c


@pytest.fixture(scope="module")
def settings_module() -> Settings:
    from scout.api.config import load_settings
    from tests.app.conftest import make_env

    # Port 9 (discard) on loopback: no database listens there. The pools retry in the background.
    return load_settings(make_env(SCOUT_DB_HOST="127.0.0.1", SCOUT_DB_PORT="9"))


def _client(**overrides) -> OAuthClient:
    values = dict(
        id=1,
        client_id="scout-gemini-abc",
        client_kind="mcp_other",
        client_name="Generic (test)",
        redirect_uris=(),
        token_auth_method="client_secret_post",
        rotate_refresh=True,
        disabled=False,
    )
    values.update(overrides)
    return OAuthClient(**values)


def test_mcp_without_token_gives_401_with_resource_metadata(client: TestClient) -> None:
    for method in ("POST", "GET", "HEAD"):
        r = client.request(method, "/mcp", follow_redirects=False)
        assert r.status_code == 401, (method, r.status_code)
        header = r.headers["www-authenticate"]
        assert header.startswith("Bearer ")
        assert f'resource_metadata="{ORIGIN}/.well-known/oauth-protected-resource/mcp"' in header
        assert "error=" not in header


def test_mcp_with_bad_token_gives_invalid_token(client: TestClient) -> None:
    # A token with a wrong prefix fails before any database read.
    r = client.post("/mcp", headers={"Authorization": "Bearer not-a-scout-token"}, follow_redirects=False)
    assert r.status_code == 401
    assert 'error="invalid_token"' in r.headers["www-authenticate"]


def test_mcp_path_has_no_redirect(client: TestClient) -> None:
    r = client.post("/mcp", follow_redirects=False)
    assert r.status_code not in (301, 302, 303, 307, 308)


def test_well_known_documents(client: TestClient) -> None:
    for path in ("/.well-known/oauth-protected-resource/mcp", "/.well-known/oauth-protected-resource"):
        r = client.get(path)
        assert r.status_code == 200, path
        doc = r.json()
        assert doc["resource"] == f"{ORIGIN}/mcp"
        assert doc["authorization_servers"] == [ORIGIN]
    r = client.get("/.well-known/oauth-authorization-server")
    assert r.status_code == 200
    doc = r.json()
    assert doc["issuer"] == ORIGIN
    assert doc["authorization_endpoint"] == f"{ORIGIN}/authorize"
    assert doc["token_endpoint"] == f"{ORIGIN}/token"
    assert doc["code_challenge_methods_supported"] == ["S256"]
    assert "none" in doc["token_endpoint_auth_methods_supported"]
    assert doc["client_id_metadata_document_supported"] is True
    assert doc["authorization_response_iss_parameter_supported"] is True
    assert doc["response_types_supported"] == ["code"]
    # /register is closed. The metadata must not point a client to it.
    assert "registration_endpoint" not in doc


def test_cors_only_on_metadata_and_token(client: TestClient) -> None:
    for path in (
        "/.well-known/oauth-authorization-server",
        "/.well-known/oauth-protected-resource/mcp",
        "/token",
    ):
        r = client.options(path, headers={"Origin": "http://localhost:6274"})
        assert r.status_code == 204, path
        assert r.headers["access-control-allow-origin"] == "*"
        assert "MCP-Protocol-Version" in r.headers["access-control-allow-headers"]
    assert client.get("/.well-known/oauth-authorization-server").headers["access-control-allow-origin"] == "*"
    assert "access-control-allow-origin" not in client.post("/mcp").headers


def test_authorize_pages_allow_a_popup_opener(client: TestClient) -> None:
    # A duplicate parameter and a foreign Origin both fail before the database read.
    pages = [
        client.get("/authorize?client_id=a&client_id=b"),
        client.post("/authorize", data={"decision": "approve"}, headers={"Origin": "https://evil.example"}),
    ]
    assert [r.status_code for r in pages] == [400, 403]
    for r in pages:
        assert r.headers["cross-origin-opener-policy"] == "unsafe-none"
        # Only COOP changes. The page still cannot be framed.
        assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
        assert r.headers["x-frame-options"] == "DENY"
        assert r.headers["cache-control"] == "no-store"
    # Each other route keeps COOP same-origin.
    metadata = client.get("/.well-known/oauth-authorization-server")
    for r in (client.get("/healthz"), metadata, client.post("/mcp")):
        assert r.headers["cross-origin-opener-policy"] == "same-origin"


def test_metadata_functions_use_the_origin() -> None:
    prm = protected_resource_metadata("https://app.scoutguide.net")
    assert prm["resource"] == "https://app.scoutguide.net/mcp"
    asm = authorization_server_metadata("https://app.scoutguide.net")
    assert asm["issuer"] == "https://app.scoutguide.net"


def test_pkce_rfc7636_example() -> None:
    verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
    assert pkce_matches(verifier, "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM")
    assert not pkce_matches(verifier + "x", "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM")


def test_google_redirect_rule() -> None:
    assert cfg.is_google_redirect(GOOGLE_URI)
    assert cfg.is_google_redirect("https://oauth-redirect.googleusercontent.com/a/some-app")
    assert not cfg.is_google_redirect("https://oauth-redirect.googleusercontent.com/x/abc")
    assert not cfg.is_google_redirect("https://oauth-redirect.googleusercontent.com.evil.example/r/abc")
    assert not cfg.is_google_redirect("https://oauth-redirect-sandbox.googleusercontent.com/r/abc")
    assert not cfg.is_google_redirect(GOOGLE_URI + "?x=1")
    assert not cfg.is_google_redirect("http://oauth-redirect.googleusercontent.com/r/abc")


def test_confidential_client_accepts_a_gemini_uri_with_no_bind_window() -> None:
    # The client of the 2026-11-15 report: no redirect URI and no open bind window.
    fresh = _client()
    assert redirect_match(fresh, GEMINI_SEEN_URI) == "new"
    assert redirect_match(fresh, GOOGLE_URI) == "new"
    # A client with a URI also accepts a second Google URI.
    bound = _client(redirect_uris=(GOOGLE_URI,), client_kind="gemini", rotate_refresh=False)
    assert redirect_match(bound, GOOGLE_URI) == "exact"
    assert redirect_match(bound, GEMINI_SEEN_URI) == "new"


def test_confidential_client_refuses_an_unknown_uri() -> None:
    fresh = _client()
    bound = _client(redirect_uris=(GOOGLE_URI,))
    for uri in (
        "https://evil.example/r/x",
        "https://oauth-redirect.googleusercontent.com/x/abc",
        "https://oauth-redirect.googleusercontent.com.evil.example/r/abc",
        "https://oauth-redirect-sandbox.googleusercontent.com/r/abc",
        GOOGLE_URI + "?x=1",
        GOOGLE_URI + "#x",
        CLAUDE_CALLBACK + "/x",
        "http://localhost:6274/oauth/callback",
    ):
        assert redirect_match(fresh, uri) is None, uri
        assert redirect_match(bound, uri) is None, uri


def test_confidential_client_accepts_the_claude_callback() -> None:
    assert CLAUDE_CALLBACK in cfg.AI_APP_REDIRECT_URIS
    assert redirect_match(_client(), CLAUDE_CALLBACK) == "new"
    assert redirect_match(_client(redirect_uris=(CLAUDE_CALLBACK,)), CLAUDE_CALLBACK) == "exact"


def test_public_client_needs_an_exact_match() -> None:
    claude = _client(
        client_id=cfg.CLAUDE_CIMD.client_id,
        client_kind="claude",
        redirect_uris=(CLAUDE_CALLBACK,),
        token_auth_method="none",
    )
    assert redirect_match(claude, CLAUDE_CALLBACK) == "exact"
    assert redirect_match(claude, GOOGLE_URI) is None
    public = _client(token_auth_method="none", redirect_uris=("http://localhost:6274/oauth/callback",))
    assert redirect_match(public, "http://localhost:6274/oauth/callback") == "exact"
    assert redirect_match(public, CLAUDE_CALLBACK) is None
    assert redirect_match(public, GOOGLE_URI) is None


def test_with_redirect_keeps_the_newest_uris() -> None:
    assert with_redirect((), GOOGLE_URI) == [GOOGLE_URI]
    # A known URI moves to the end. No URI occurs two times.
    assert with_redirect((GOOGLE_URI, CLAUDE_CALLBACK), GOOGLE_URI) == [CLAUDE_CALLBACK, GOOGLE_URI]
    full = tuple(
        f"https://oauth-redirect.googleusercontent.com/r/app-{n}" for n in range(cfg.MAX_REDIRECT_URIS)
    )
    out = with_redirect(full, GEMINI_SEEN_URI)
    assert len(out) == cfg.MAX_REDIRECT_URIS
    # The oldest URI goes out.
    assert out == [*full[1:], GEMINI_SEEN_URI]


def test_client_kind_never_from_name() -> None:
    assert cfg.client_kind_for_redirect(GOOGLE_URI) == "gemini"
    assert cfg.client_kind_for_redirect("https://claude.ai/api/mcp/auth_callback") == "claude"
    assert cfg.client_kind_for_redirect("http://localhost:6274/oauth/callback") == "mcp_other"


def test_redirect_uri_rules() -> None:
    assert cfg.redirect_uri_problem("https://example.org/cb") is None
    assert cfg.redirect_uri_problem("http://localhost:6274/oauth/callback") is None
    assert cfg.redirect_uri_problem("http://example.org/cb") is not None
    assert cfg.redirect_uri_problem("https://example.org/cb#x") is not None
    assert cfg.redirect_uri_problem("https://user:pw@example.org/cb") is not None


def test_parse_scope() -> None:
    assert parse_scope(None) == ()
    assert parse_scope("scout:read offline_access") == ("scout:read",)
    assert parse_scope("scout:read scout:write mail:read") == cfg.ALL_SCOPES
    assert parse_scope("scout:admin") is None


def test_resource_normalize() -> None:
    assert cfg.normalize_resource("https://app.scoutguide.net/mcp/") == "https://app.scoutguide.net/mcp"
    assert cfg.normalize_resource("https://app.scoutguide.net/mcp") == "https://app.scoutguide.net/mcp"


def test_tool_list_and_annotations() -> None:
    server = mcp_server.build_server()
    tools = asyncio.run(server.list_tools())
    # Compare is gone (AIR-PLAN S1). Each tool is a read tool.
    names = {t.name for t in tools}
    assert "get_overview" in names
    assert not names & {"compare_areas", "get_market_trend", "send_to_scout", "get_scout_context"}
    tool = next(t for t in tools if t.name == "get_overview")
    assert tool.annotations is not None
    wire = tool.annotations.model_dump(by_alias=True, exclude_none=True)
    assert wire["readOnlyHint"] is True
    assert wire["openWorldHint"] is False
    assert wire["destructiveHint"] is False
    assert tool.title
    assert tool.description and tool.description.startswith("Use when:")
    assert "Do not use when:" in tool.description and "Returns:" in tool.description


def test_instructions_are_short() -> None:
    assert len(mcp_server.INSTRUCTIONS) < 2000


def test_host_check_settings() -> None:
    sec = mcp_server.transport_security("https://app.scoutguide.net")
    assert sec.enable_dns_rebinding_protection is True
    assert sec.allowed_hosts == ["app.scoutguide.net"]


def test_state_limit_accepts_the_long_gemini_state() -> None:
    # Gemini sent a state value of 1,036 characters on 2026-11-15. A limit of 1,024 refused it.
    from scout.auth import oauth_config

    assert oauth_config.MAX_STATE_LENGTH >= 2048
