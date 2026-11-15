"""MCP-01 unit tests with no database: client kind, registration metadata, TOTP steps, metadata."""

from __future__ import annotations

import pytest

from scout.auth import oauth_config as cfg
from scout.auth import oauth_register, totp
from scout.auth.oauth_routes import authorization_server_metadata
from scout.auth.oauth_store import Caller, OAuthError

GOOGLE = "https://oauth-redirect.googleusercontent.com/r/user_bound_custom-mcp-1"
CLAUDE_CB = cfg.CLAUDE_CIMD.redirect_uris[0]


# Client kind ----------------------------------------------------------------------------------------


def test_client_kind_from_cimd_id_and_redirect_uri() -> None:
    assert cfg.client_kind_for(cfg.CLAUDE_CIMD.client_id, []) == "claude"
    assert cfg.client_kind_for("", [CLAUDE_CB]) == "claude"
    assert cfg.client_kind_for("", [GOOGLE]) == "gemini"
    assert cfg.client_kind_for("", ["https://oauth-redirect.googleusercontent.com/x/1"]) == "mcp_other"
    assert (
        cfg.client_kind_for("", ["https://sandbox.oauth-redirect.googleusercontent.com/r/1"]) == "mcp_other"
    )
    assert cfg.client_kind_for("", ["https://claude.ai/other"]) == "mcp_other"
    assert cfg.client_kind_for("", [GOOGLE, CLAUDE_CB]) == "mcp_other"
    assert cfg.client_kind_for("", []) == "mcp_other"


def test_client_name_never_sets_the_kind() -> None:
    for name in ("Claude", "Gemini", "claude.ai", "Google Gemini"):
        meta = oauth_register.check_metadata({"redirect_uris": ["https://x.example/cb"], "client_name": name})
        assert meta.client_kind == "mcp_other"
        assert meta.client_name == name


def test_refresh_rotation_rule() -> None:
    assert cfg.rotates_refresh([CLAUDE_CB]) is True
    assert cfg.rotates_refresh([GOOGLE]) is False
    assert cfg.rotates_refresh(["https://x.example/cb", GOOGLE]) is False


# Registration metadata ------------------------------------------------------------------------------


def test_check_metadata_defaults() -> None:
    meta = oauth_register.check_metadata({"redirect_uris": [GOOGLE, GOOGLE]})
    assert meta.redirect_uris == (GOOGLE,)
    assert meta.token_auth_method == "client_secret_basic"
    assert meta.grant_types == ("authorization_code",)
    assert meta.client_kind == "gemini" and meta.rotate_refresh is False
    assert meta.client_name is None


@pytest.mark.parametrize(
    ("body", "error"),
    [
        ([], "invalid_client_metadata"),
        ({}, "invalid_redirect_uri"),
        ({"redirect_uris": []}, "invalid_redirect_uri"),
        ({"redirect_uris": "https://x.example/cb"}, "invalid_redirect_uri"),
        ({"redirect_uris": ["http://x.example/cb"]}, "invalid_redirect_uri"),
        ({"redirect_uris": ["https://x.example/cb#f"]}, "invalid_redirect_uri"),
        ({"redirect_uris": ["https://u:p@x.example/cb"]}, "invalid_redirect_uri"),
        ({"redirect_uris": ["javascript:alert(1)"]}, "invalid_redirect_uri"),
        ({"redirect_uris": [f"https://x.example/{i}" for i in range(6)]}, "invalid_redirect_uri"),
        (
            {"redirect_uris": ["https://x.example/cb"], "token_endpoint_auth_method": "private_key_jwt"},
            "invalid_client_metadata",
        ),
        ({"redirect_uris": ["https://x.example/cb"], "grant_types": ["implicit"]}, "invalid_client_metadata"),
        (
            {"redirect_uris": ["https://x.example/cb"], "grant_types": ["refresh_token"]},
            "invalid_client_metadata",
        ),
        ({"redirect_uris": ["https://x.example/cb"], "response_types": ["token"]}, "invalid_client_metadata"),
        ({"redirect_uris": ["https://x.example/cb"], "scope": "scout:admin"}, "invalid_client_metadata"),
        ({"redirect_uris": ["https://x.example/cb"], "client_name": 5}, "invalid_client_metadata"),
        # A Google redirect URI gives no refresh rotation. Thus a public client is refused.
        ({"redirect_uris": [GOOGLE], "token_endpoint_auth_method": "none"}, "invalid_client_metadata"),
        (
            {"redirect_uris": ["https://x.example/cb", GOOGLE], "token_endpoint_auth_method": "none"},
            "invalid_client_metadata",
        ),
    ],
)
def test_check_metadata_refuses(body, error: str) -> None:
    with pytest.raises(OAuthError) as exc:
        oauth_register.check_metadata(body)
    assert exc.value.error == error


def test_google_client_with_secret_method_is_accepted() -> None:
    for method in ("client_secret_post", "client_secret_basic"):
        body = {"redirect_uris": [GOOGLE], "token_endpoint_auth_method": method}
        meta = oauth_register.check_metadata(body)
        assert meta.token_auth_method == method and meta.rotate_refresh is False
    meta = oauth_register.check_metadata(
        {"redirect_uris": ["https://x.example/cb"], "token_endpoint_auth_method": "none"}
    )
    assert meta.token_auth_method == "none" and meta.rotate_refresh is True


def test_client_name_is_cleaned() -> None:
    meta = oauth_register.check_metadata(
        {"redirect_uris": ["http://localhost:6274/cb"], "client_name": "A\u0000B‮" + "x" * 200}
    )
    assert meta.client_name is not None
    assert "\u0000" not in meta.client_name and "‮" not in meta.client_name
    assert len(meta.client_name) == cfg.MAX_CLIENT_NAME_LENGTH


# TOTP steps -----------------------------------------------------------------------------------------


def test_matched_step_gives_the_step() -> None:
    secret = totp.new_secret()
    now = 1_800_000_000.0
    step = int(now // totp.STEP_SECONDS)
    for delta in (-1, 0, 1):
        assert totp.matched_step(secret, totp.code_at(secret, step + delta), now) == step + delta
    assert totp.matched_step(secret, totp.code_at(secret, step + 2), now) is None
    assert totp.matched_step(secret, "12345", now) is None
    assert totp.matched_step(secret, "abcdef", now) is None
    assert totp.verify_code(secret, totp.code_at(secret, step), now)


# Metadata and caller --------------------------------------------------------------------------------


def test_metadata_lists_register_only_when_open() -> None:
    closed = authorization_server_metadata("https://app.example")
    assert "registration_endpoint" not in closed
    assert closed["authorization_response_iss_parameter_supported"] is True
    opened = authorization_server_metadata("https://app.example", registration_open=True)
    assert opened["registration_endpoint"] == "https://app.example/register"


def test_caller_has_scope() -> None:
    caller = Caller(1, 1, "u", "U", "member", 1, "claude", ("scout:read",))
    assert caller.has_scope(cfg.SCOPE_READ)
    assert not caller.has_scope(cfg.SCOPE_WRITE)
    assert not caller.has_scope(cfg.SCOPE_MAIL)
