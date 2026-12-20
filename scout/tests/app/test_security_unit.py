"""P0-06 tests that need no database: start refusal, 401 on each route, CSP, egress, output filter, TOTP."""

from __future__ import annotations

import base64
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from scout.api import output_filter
from scout.api.app import create_app
from scout.api.config import REQUIRED_KEYS, ConfigError, load_settings
from scout.auth import totp
from scout.auth.crypto import DecryptError, SecretBox
from scout.egress import APP_ALLOWLIST, EgressDenied, check_app_host, is_denied_host
from scout.web import security
from tests.app.conftest import ORIGIN, make_env

PACKAGE_DIR = Path(__file__).resolve().parents[2] / "scout"

# The only routes that answer with no session. The login routes check the Origin header and/or OIDC state.
PUBLIC_ROUTES = {
    ("GET", "/healthz"),
    ("POST", "/api/auth/login"),
    ("GET", "/api/auth/config"),
    ("GET", "/auth/google/start"),
    ("GET", "/auth/google/callback"),
    ("POST", "/api/auth/device-code/redeem"),
    ("POST", "/api/auth/dev-login"),
}
# MCP-00: the OAuth routes answer with no session. The approval asks for the password and TOTP.
# /token checks the client and the code or the refresh token. /register is closed (403).
# /mcp is not an APIRoute. It needs a Bearer token (tests/app/test_mcp00_unit.py).
PUBLIC_ROUTES |= {
    ("GET", "/.well-known/oauth-protected-resource"),
    ("GET", "/.well-known/oauth-protected-resource/mcp"),
    ("GET", "/.well-known/oauth-authorization-server"),
    ("GET", "/authorize"),
    ("POST", "/authorize"),
    ("POST", "/token"),
    *{(m, "/register") for m in ("GET", "POST", "PUT", "DELETE")},
    # CORS preflight answers for the metadata documents and /token.
    ("OPTIONS", "/.well-known/oauth-protected-resource"),
    ("OPTIONS", "/.well-known/oauth-protected-resource/mcp"),
    ("OPTIONS", "/.well-known/oauth-authorization-server"),
    ("OPTIONS", "/token"),
    # MCP-01: /register opens only inside a short admin window. Its CORS preflight has no data.
    ("OPTIONS", "/register"),
}
# AG-4a: the metadata document of the agent endpoint. /mcp/agent is not an APIRoute
# (tests/app/test_ag_4a_unit.py).
PUBLIC_ROUTES |= {
    ("GET", "/.well-known/oauth-protected-resource/mcp/agent"),
    ("OPTIONS", "/.well-known/oauth-protected-resource/mcp/agent"),
}
# AG-5: the run manifest of the cloud agents. The manifest token in the path is its credential.
# A wrong token gets 403 (tests/app/test_ag_5_unit.py and test_ag_5_manifest_db.py).
PUBLIC_ROUTES |= {("GET", "/agent/m/{token}"), ("GET", "/agent/m/{token}/{listing}")}
# AiR cloud research: the photo list of one run listing. The manifest token in the path is its credential.
# A wrong token gets 403 (tests/app/test_air_cloud_db.py).
PUBLIC_ROUTES |= {("GET", "/agent/air/{token}/{listing}")}


# Start refusal ----------------------------------------------------------------------------------


@pytest.mark.parametrize("missing", REQUIRED_KEYS)
def test_settings_refuse_each_missing_key(missing: str) -> None:
    env = make_env()
    secret_value = env.pop(missing)
    with pytest.raises(ConfigError) as info:
        load_settings(env)
    assert missing in str(info.value)
    assert secret_value not in str(info.value)


def test_settings_refuse_equal_keys() -> None:
    env = make_env()
    env["SCOUT_SECRET_STORE_KEY"] = env["SCOUT_SESSION_KEY"]
    with pytest.raises(ConfigError):
        load_settings(env)


@pytest.mark.parametrize("other", ["SCOUT_SECRET_STORE_KEY", "SCOUT_SESSION_KEY"])
def test_settings_refuse_an_ai_key_equal_to_another_key(other: str) -> None:
    env = make_env()
    env["SCOUT_AI_KEY_STORE_KEY"] = env[other]
    with pytest.raises(ConfigError) as info:
        load_settings(env)
    assert env[other] not in str(info.value)


def test_settings_ai_key_store_key_is_optional() -> None:
    env = make_env()
    assert load_settings(env).ai_key_store_key is not None
    env.pop("SCOUT_AI_KEY_STORE_KEY")
    assert load_settings(env).ai_key_store_key is None
    env["SCOUT_AI_KEY_STORE_KEY"] = base64.b64encode(b"x" * 16).decode()
    with pytest.raises(ConfigError):
        load_settings(env)


def test_settings_read_file_secrets(tmp_path: Path) -> None:
    env = make_env()
    key_file = tmp_path / "session_key"
    key_file.write_text(env.pop("SCOUT_SESSION_KEY") + "\n")
    env["SCOUT_SESSION_KEY_FILE"] = str(key_file)
    assert len(load_settings(env).session_key) == 32


def test_settings_repr_hides_secrets() -> None:
    env = make_env()
    text = repr(load_settings(env))
    assert env["SCOUT_DB_APP_PASSWORD"] not in text
    assert "session_key" not in text


def test_app_lifespan_refuses_start_without_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in REQUIRED_KEYS:
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(f"{name}_FILE", raising=False)
    with pytest.raises(ConfigError), TestClient(create_app()):
        pass


def test_uvicorn_process_exits_without_keys() -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("SCOUT_")}
    proc = subprocess.run(  # noqa: S603 - fixed arguments, no shell.
        [sys.executable, "-m", "uvicorn", "scout.main:app", "--host", "127.0.0.1", "--port", "0"],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        cwd=PACKAGE_DIR.parent,
        check=False,
    )
    assert proc.returncode != 0
    assert "SCOUT_SESSION_KEY" in proc.stderr + proc.stdout


# No switch turns auth off -------------------------------------------------------------------------


def test_no_auth_switch_in_source() -> None:
    pattern = re.compile(r"(?i)(auth_disabled|disable_auth|auth_enabled|no_auth|skip_auth|AUTH_OFF|DEV_MODE)")
    hits = [
        f"{p.relative_to(PACKAGE_DIR)}: {m.group(0)}"
        for p in PACKAGE_DIR.rglob("*.py")
        for m in pattern.finditer(p.read_text(encoding="utf-8"))
    ]
    assert hits == []


def _api_routes(app) -> list[tuple[str, set[str]]]:
    """Return (path template, methods) for each API route. FastAPI 0.16x wraps included routers."""
    found = []
    for route in app.routes:
        if isinstance(route, APIRoute):
            found.append((route.path, set(route.methods or ())))
        elif hasattr(route, "effective_route_contexts"):
            found.extend((ctx.path, set(ctx.methods or ())) for ctx in route.effective_route_contexts())
    return found


def _route_calls(app) -> list[tuple[str, str, str]]:
    calls = []
    for template, methods in _api_routes(app):
        path = template
        for name in re.findall(r"{(\w+)}", path):
            value = {"schema": "core", "table": "listing"}.get(name, "1")
            path = path.replace("{" + name + "}", value)
        for method in sorted(methods):
            if method == "HEAD":
                continue
            calls.append((method, path, template))
    return calls


@pytest.mark.parametrize(
    "extra_env",
    [{}, {"SCOUT_AUTH_DISABLED": "1", "SCOUT_DISABLE_AUTH": "true", "AUTH_ENABLED": "false", "DEBUG": "1"}],
)
def test_each_route_needs_a_session(extra_env: dict[str, str]) -> None:
    app = create_app(load_settings(make_env(**extra_env)))
    calls = _route_calls(app)
    assert len(calls) >= 15
    client = TestClient(app, base_url=ORIGIN)
    checked = 0
    for method, path, template in calls:
        if (method, template) in PUBLIC_ROUTES:
            continue
        resp = client.request(method, path, headers={"Origin": ORIGIN}, json={})
        assert resp.status_code == 401, f"{method} {path} gave {resp.status_code}"
        checked += 1
    assert checked == len(calls) - len(PUBLIC_ROUTES)


def test_public_routes_are_only_health_and_login() -> None:
    app = create_app(load_settings(make_env()))
    templates = {(m, t) for m, _, t in _route_calls(app)}
    assert PUBLIC_ROUTES <= templates


# Security headers and CSP (E-7) -----------------------------------------------------------------


def test_csp_header_is_exact() -> None:
    app = create_app(load_settings(make_env()))
    client = TestClient(app, base_url=ORIGIN)
    for path in ("/healthz", "/api/auth/me"):
        resp = client.get(path)
        csp = resp.headers["content-security-policy"]
        assert csp == security.CONTENT_SECURITY_POLICY
        directives = [d.strip() for d in csp.split(";")]
        assert [d for d in directives if d.startswith("img-src")] == [
            "img-src 'self' https://img.scoutguide.net data: blob:"
        ]
        assert resp.headers["x-content-type-options"] == "nosniff"
        assert resp.headers["x-frame-options"] == "DENY"
    assert client.get("/api/auth/me").headers["cache-control"] == "no-store"
    for host in ("redfin", "zillow", "realtor", "rdcpix", "homes.com", "trulia", "*"):
        assert host not in csp


def _img_allowed(url: str) -> bool:
    """Apply the img-src source list to an image URL, as a browser does, for host sources only."""
    sources = security.IMG_SRC.split()[1:]
    scheme, _, rest = url.partition(":")
    host = rest.lstrip("/").split("/", 1)[0]
    for src in sources:
        if src == "'self'":
            if f"{scheme}://{host}" == ORIGIN:
                return True
        elif src.endswith(":"):
            if scheme + ":" == src:
                return True
        elif src == f"{scheme}://{host}":
            return True
    return False


def test_csp_blocks_an_image_on_another_host() -> None:
    assert not _img_allowed("https://photos.example.invalid/house.jpg")
    assert not _img_allowed("https://ssl.cdn-redfin.com/photo/1/2.jpg")
    assert not _img_allowed("https://photos.zillowstatic.com/fp/a.jpg")
    assert _img_allowed("https://img.scoutguide.net/p/abc")
    assert _img_allowed(ORIGIN + "/icon.png")
    assert _img_allowed("data:image/png;base64,AAAA")


def test_custom_img_proxy_origin_updates_csp_and_html_meta(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scout.api.app import app_label_response

    monkeypatch.setenv("SCOUT_IMG_PROXY_ORIGIN", "https://photos.example.org")
    app = create_app(load_settings(make_env()))
    client = TestClient(app, base_url=ORIGIN)
    resp = client.get("/healthz")
    directives = [d.strip() for d in resp.headers["content-security-policy"].split(";")]
    assert [d for d in directives if d.startswith("img-src")] == [
        "img-src 'self' https://photos.example.org data: blob:"
    ]
    index = tmp_path / "index.html"
    index.write_text(
        '<!doctype html><html><head><meta name="scout-img-proxy" content="" /></head><body></body></html>',
        encoding="utf-8",
    )
    patched = app_label_response(index, 200, img_proxy_origin="https://photos.example.org")
    assert patched is not None
    assert '<meta name="scout-img-proxy" content="https://photos.example.org" />' in patched.body.decode()


# Egress (app allowlist is empty) ------------------------------------------------------------------


@pytest.mark.parametrize(
    "host",
    [
        "redfin.com",
        "www.redfin.com",
        "ssl.cdn-redfin.com",
        "zillow.com",
        "photos.zillowstatic.com",
        "www.realtor.com",
        "ap.rdcpix.com",
        "homes.com",
        "images.homes.com",
        "www.trulia.com",
        "WWW.REDFIN.COM.",
        "www.redfin.com:443",
    ],
)
def test_deny_list_covers_portals(host: str) -> None:
    assert is_denied_host(host)
    with pytest.raises(EgressDenied, match="deny list"):
        check_app_host(host)


@pytest.mark.parametrize(
    "host", ["example.org", "notredfin.com", "redfin.com.example.org", "img.scoutguide.net"]
)
def test_neutral_host_not_denied_but_app_allowlist_is_empty(host: str) -> None:
    assert not is_denied_host(host)
    with pytest.raises(EgressDenied, match="allowlist"):
        check_app_host(host)


def test_app_allowlist_is_empty() -> None:
    assert APP_ALLOWLIST == frozenset()


# Output filter (E-8) ------------------------------------------------------------------------------


def test_output_filter_removes_portal_image_urls() -> None:
    data = {
        "a": "https://ssl.cdn-redfin.com/photo/92/bigphoto/1.jpg",
        "b": ["see https://photos.zillowstatic.com/fp/x-p_e.jpg now"],
        "c": "https://www.redfin.com/ID/Boise/1-Test-St/home/1",
        "d": "//ap.rdcpix.com/abc/def-m0xd-w1020.jpg",
        "e": "https://www.zillow.com/homedetails/1_zpid/photo.webp?x=1",
        "f": "https://example.org/photo.jpg",
        "g": 5,
    }
    out = output_filter.scrub(data)
    assert out["a"] == output_filter.REPLACEMENT
    assert out["b"] == [f"see {output_filter.REPLACEMENT} now"]
    assert out["c"] == data["c"]
    assert out["d"] == output_filter.REPLACEMENT
    assert out["e"] == output_filter.REPLACEMENT
    assert out["f"] == data["f"]
    assert out["g"] == 5


# TOTP and encryption --------------------------------------------------------------------------------


def test_totp_rfc6238_vectors() -> None:
    secret = b"12345678901234567890"
    assert totp.code_at(secret, 59 // 30) == "287082"
    assert totp.code_at(secret, 1111111109 // 30) == "081804"
    assert totp.verify_code(secret, "081804", now=1111111109)
    assert totp.verify_code(secret, "081804", now=1111111109 + 30)
    assert not totp.verify_code(secret, "081804", now=1111111109 + 90)
    assert not totp.verify_code(secret, "abcdef", now=1111111109)


def test_recovery_codes_are_unique_and_normalized() -> None:
    codes = totp.new_recovery_codes()
    assert len(set(codes)) == totp.RECOVERY_CODE_COUNT
    assert all(re.fullmatch(r"[a-z2-9]{4}-[a-z2-9]{4}-[a-z2-9]{4}", c) for c in codes)
    assert totp.normalize_recovery_code(codes[0].upper().replace("-", " ")) == codes[0]


def test_secret_box_binds_key_and_context() -> None:
    box = SecretBox(b"k" * 32)
    blob = box.encrypt(b"secret", "ctx:1")
    assert b"secret" not in blob
    assert box.decrypt(blob, "ctx:1") == b"secret"
    with pytest.raises(DecryptError):
        box.decrypt(blob, "ctx:2")
    with pytest.raises(DecryptError):
        SecretBox(b"j" * 32).decrypt(blob, "ctx:1")
