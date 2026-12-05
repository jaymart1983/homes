"""Unit tests of the relay route of the egress client (optional part OPT-RELAY, PLAN.md section 13.9).

The relay Worker scout-egress is in scout/ops/cloudflare/scout-egress/. The design sketch is in
docs/rebuild/research/cloudflare-platform.md section 9.

Rules of these tests:
- No test sends a request to the network. The relay is an httpx.MockTransport.
- No test uses a real key. The key is the test key of scout/contracts/egress-relay.json.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import re
import socket
from pathlib import Path
from typing import Any

import httpx
import pytest

from scout.egress import relay
from scout.egress.relay import (
    RelayConfigError,
    RelayError,
    RelaySettings,
    RelayTransport,
    load_relay_settings,
    relay_transport_from_env,
    sign,
)

CONTRACT = json.loads(
    (Path(__file__).resolve().parents[2] / "contracts" / "egress-relay.json").read_text(encoding="utf-8")
)
KEY = bytes.fromhex(CONTRACT["test_hmac_hex"])
KEY_B64 = base64.b64encode(KEY).decode()
RELAY_URL = "https://egress.relay.invalid"
T0 = 1767225600


def settings(**values: Any) -> RelaySettings:
    base: dict[str, Any] = {
        "enabled": True,
        "url": RELAY_URL,
        "key": KEY,
        "direct_hosts": frozenset(),
    }
    base.update(values)
    return RelaySettings(**base)


def env(**values: str) -> dict[str, str]:
    base = {
        "SCOUT_EGRESS_RELAY": "on",
        "SCOUT_EGRESS_RELAY_URL": RELAY_URL,
        "SCOUT_EGRESS_RELAY_KEY": KEY_B64,
    }
    base.update(values)
    return base


class Recorder:
    """A mock relay. It records each request and answers with the given response."""

    def __init__(self, response: httpx.Response | None = None) -> None:
        self.requests: list[httpx.Request] = []
        self.bodies: list[bytes] = []
        self.response = response or httpx.Response(
            200, headers={"x-scout-relay": "ok", "content-type": "application/json"}, content=b'{"ok":1}'
        )

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        self.bodies.append(request.read())
        return self.response


def client(rec: Recorder, s: RelaySettings | None = None) -> httpx.AsyncClient:
    inner = httpx.MockTransport(rec)
    transport = RelayTransport(s or settings(), inner=inner, clock=lambda: T0)
    return httpx.AsyncClient(transport=transport, follow_redirects=False, trust_env=False)


@pytest.fixture(autouse=True)
def no_dns(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Each DNS query fails. The relay route must not resolve a target host on the home network."""
    calls: list[str] = []

    def guarded(host: Any, *args: Any, **kwargs: Any) -> Any:
        calls.append(str(host))
        raise OSError("The test refuses each DNS query.")

    monkeypatch.setattr(socket, "getaddrinfo", guarded)
    return calls


# ---------------------------------------------------------------- signature contract


def test_signature_matches_each_contract_vector() -> None:
    for vector in CONTRACT["vectors"]:
        body = base64.b64decode(vector["body_base64"])
        got = sign(KEY, vector["method"], vector["target"], vector["time"], body)
        assert got == vector["signature"], vector["name"]


def test_signature_matches_an_independent_hmac() -> None:
    body = b'{"a":1}'
    message = "\n".join(
        [
            "scout-egress-relay/v1",
            "POST",
            "https://api.neutral.invalid/v1/x?y=1",
            str(T0),
            hashlib.sha256(body).hexdigest(),
        ]
    )
    mac = hmac.new(KEY, message.encode(), hashlib.sha256).digest()
    expected = base64.urlsafe_b64encode(mac).rstrip(b"=").decode()
    assert sign(KEY, "post", "https://api.neutral.invalid/v1/x?y=1", T0, body) == expected


def test_contract_names_match_the_module() -> None:
    assert relay.RELAY_PATH == CONTRACT["path"]
    assert relay.SIGN_PREFIX == CONTRACT["signature"]["prefix"]
    headers = CONTRACT["request_headers"]
    assert relay.HEADER_TARGET == headers["target"]
    assert relay.HEADER_TIME == headers["time"]
    assert relay.HEADER_SIGNATURE == headers["signature"]
    assert relay.HEADER_STATE == CONTRACT["response_headers"]["state"]
    assert relay.HEADER_REASON == CONTRACT["response_headers"]["reason"]


def test_worker_deny_list_equals_the_python_deny_list() -> None:
    from scout.egress.deny import EGRESS_DENIED_DOMAINS

    rules_js = (
        Path(__file__).resolve().parents[2] / "ops" / "cloudflare" / "scout-egress" / "lib" / "rules.js"
    )
    text = rules_js.read_text(encoding="utf-8")
    block = text.split("export const DENIED_DOMAINS = new Set([", 1)[1].split("]);", 1)[0]
    worker_domains = set(re.findall(r'"([a-z0-9.-]+)"', block))
    assert worker_domains == set(EGRESS_DENIED_DOMAINS)


# ---------------------------------------------------------------- the switch


def test_switch_is_off_by_default() -> None:
    s = load_relay_settings({})
    assert s.enabled is False
    assert relay_transport_from_env({}) is None


def test_switch_off_ignores_the_other_values() -> None:
    assert load_relay_settings(env(SCOUT_EGRESS_RELAY="off", SCOUT_EGRESS_RELAY_URL="bad")).enabled is False
    assert load_relay_settings(env(SCOUT_EGRESS_RELAY="")).enabled is False


def test_switch_refuses_an_unknown_value() -> None:
    with pytest.raises(RelayConfigError, match="SCOUT_EGRESS_RELAY"):
        load_relay_settings(env(SCOUT_EGRESS_RELAY="yes"))


def test_switch_on_reads_url_key_and_direct_hosts() -> None:
    s = load_relay_settings(
        env(SCOUT_EGRESS_RELAY="ON", SCOUT_EGRESS_RELAY_DIRECT_HOSTS=" Img.Neutral.invalid. , b.invalid")
    )
    assert s.enabled is True
    assert s.url == RELAY_URL
    assert s.key == KEY
    assert s.direct_hosts == frozenset({"img.neutral.invalid", "b.invalid"})
    assert isinstance(relay_transport_from_env(env()), RelayTransport)


def test_key_can_come_from_a_file(tmp_path: Path) -> None:
    key_file = tmp_path / "egress_relay_key"
    key_file.write_text(KEY_B64 + "\n", encoding="utf-8")
    values = env()
    del values["SCOUT_EGRESS_RELAY_KEY"]
    values["SCOUT_EGRESS_RELAY_KEY_FILE"] = str(key_file)
    assert load_relay_settings(values).key == KEY


@pytest.mark.parametrize(
    ("name", "value", "match"),
    [
        ("SCOUT_EGRESS_RELAY_URL", "", "SCOUT_EGRESS_RELAY_URL"),
        ("SCOUT_EGRESS_RELAY_URL", "http://egress.relay.invalid", "https"),
        ("SCOUT_EGRESS_RELAY_URL", "https://user:pw@egress.relay.invalid", "user"),
        ("SCOUT_EGRESS_RELAY_URL", "https://egress.relay.invalid:8443", "port"),
        ("SCOUT_EGRESS_RELAY_URL", "https://192.0.2.10", "IP address"),
        ("SCOUT_EGRESS_RELAY_URL", "https://egress.relay.invalid/x", "path"),
        ("SCOUT_EGRESS_RELAY_URL", "https://egress.relay.invalid/?a=1", "path"),
        ("SCOUT_EGRESS_RELAY_URL", "https://relay.redfin.com", "deny list"),
        ("SCOUT_EGRESS_RELAY_KEY", "", "SCOUT_EGRESS_RELAY_KEY"),
        ("SCOUT_EGRESS_RELAY_KEY", "c2hvcnQ=", "32 bytes"),
        ("SCOUT_EGRESS_RELAY_KEY", "not base64 !!", "base64"),
        ("SCOUT_EGRESS_RELAY_DIRECT_HOSTS", "www.zillow.com", "deny list"),
        ("SCOUT_EGRESS_RELAY_DIRECT_HOSTS", "a.invalid/path", "host name"),
        ("SCOUT_EGRESS_RELAY_DIRECT_HOSTS", "192.0.2.10", "host name"),
    ],
)
def test_switch_on_refuses_a_bad_value(name: str, value: str, match: str) -> None:
    with pytest.raises(RelayConfigError, match=match):
        load_relay_settings(env(**{name: value}))


def test_config_error_never_shows_the_key() -> None:
    bad = "A" * 20 + "!!secret-text"
    with pytest.raises(RelayConfigError) as info:
        load_relay_settings(env(SCOUT_EGRESS_RELAY_KEY=bad))
    assert "secret-text" not in str(info.value)
    assert "secret-text" not in repr(settings(key=b"secret-text" * 4))


def test_worker_egress_uses_the_relay_only_when_the_switch_is_on(monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.egress import http as egress_http

    captured: dict[str, Any] = {}

    class FakeClient:
        def __init__(self, pool: object, **kwargs: Any) -> None:
            captured.update(kwargs)

    monkeypatch.setattr(egress_http, "EgressHttpClient", FakeClient)
    for name in ("SCOUT_EGRESS_RELAY", "SCOUT_EGRESS_RELAY_URL", "SCOUT_EGRESS_RELAY_KEY"):
        monkeypatch.delenv(name, raising=False)
    egress_http.worker_egress(object())  # type: ignore[arg-type]
    assert captured["container"] == "worker"
    assert captured.get("transport") is None

    for name, value in env().items():
        monkeypatch.setenv(name, value)
    egress_http.worker_egress(object())  # type: ignore[arg-type]
    assert isinstance(captured["transport"], RelayTransport)


def test_parser_egress_uses_the_relay_only_when_the_switch_is_on(monkeypatch: pytest.MonkeyPatch) -> None:
    # Review fix: the Claude API client of the submission parser obeys the relay switch.
    from scout.egress import claude_api

    captured: dict[str, Any] = {}

    class FakeClient:
        def __init__(self, pool: object, **kwargs: Any) -> None:
            captured.update(kwargs)

    monkeypatch.setattr(claude_api, "EgressHttpClient", FakeClient)
    for name in ("SCOUT_EGRESS_RELAY", "SCOUT_EGRESS_RELAY_URL", "SCOUT_EGRESS_RELAY_KEY"):
        monkeypatch.delenv(name, raising=False)
    claude_api.parser_egress(object())
    assert captured["container"] == "worker"
    assert captured["timeout_s"] == claude_api.REQUEST_TIMEOUT_S
    assert captured.get("transport") is None

    for name, value in env().items():
        monkeypatch.setenv(name, value)
    claude_api.parser_egress(object())
    assert isinstance(captured["transport"], RelayTransport)
    assert captured["timeout_s"] == claude_api.REQUEST_TIMEOUT_S

    monkeypatch.setenv("SCOUT_EGRESS_RELAY_KEY", "c2hvcnQ=")
    with pytest.raises(RelayConfigError):
        claude_api.parser_egress(object())


def test_relays_host_is_false_for_a_direct_host() -> None:
    transport = RelayTransport(settings(direct_hosts=frozenset({"direct.relay-test.invalid"})))
    assert transport.relays_host("api.relay-test.invalid")
    assert not transport.relays_host("direct.relay-test.invalid")
    assert not transport.relays_host("Direct.Relay-Test.invalid.")


# ---------------------------------------------------------------- the transport


async def test_get_goes_to_the_relay_with_a_valid_signature() -> None:
    rec = Recorder()
    async with client(rec) as c:
        response = await c.get(
            "https://api.neutral.invalid/v1/search?q=1",
            headers={"x-api-key": "fake-key-relay-0001", "accept": "application/json"},
        )
    assert response.status_code == 200
    assert response.json() == {"ok": 1}
    assert len(rec.requests) == 1
    sent = rec.requests[0]
    assert str(sent.url) == RELAY_URL + "/v1/fetch"
    assert sent.method == "GET"
    assert sent.headers["host"] == "egress.relay.invalid"
    assert sent.headers["x-scout-relay-target"] == "https://api.neutral.invalid/v1/search?q=1"
    assert sent.headers["x-scout-relay-time"] == str(T0)
    assert sent.headers["x-scout-relay-signature"] == sign(
        KEY, "GET", "https://api.neutral.invalid/v1/search?q=1", T0, b""
    )
    # The relay forwards the API key header. The key stays in the Python secret store (design item 6).
    assert sent.headers["x-api-key"] == "fake-key-relay-0001"
    assert sent.headers["accept"] == "application/json"
    assert rec.bodies[0] == b""


async def test_post_body_is_signed_and_forwarded() -> None:
    rec = Recorder()
    body = b'{"model":"x","max_tokens":5}'
    async with client(rec) as c:
        await c.post("https://api.neutral.invalid/v1/messages", content=body)
    sent = rec.requests[0]
    assert sent.method == "POST"
    assert rec.bodies[0] == body
    assert sent.headers["content-length"] == str(len(body))
    assert sent.headers["x-scout-relay-signature"] == sign(
        KEY, "POST", "https://api.neutral.invalid/v1/messages", T0, body
    )


async def test_relay_headers_are_removed_from_the_response() -> None:
    rec = Recorder(
        httpx.Response(
            403,
            headers={"x-scout-relay": "ok", "x-scout-relay-reason": "none", "retry-after": "60"},
            content=b"blocked",
        )
    )
    async with client(rec) as c:
        response = await c.get("https://api.neutral.invalid/v1/x")
    # An upstream 403 passes through unchanged. The block rule of the provider then applies (PLAN.md 6.2).
    assert response.status_code == 403
    assert response.content == b"blocked"
    assert response.headers["retry-after"] == "60"
    assert "x-scout-relay" not in response.headers
    assert "x-scout-relay-reason" not in response.headers


async def test_gzip_body_passes_through_and_decodes() -> None:
    import gzip

    payload = b'{"rows":[1,2,3]}'
    rec = Recorder(
        httpx.Response(
            200,
            headers={"x-scout-relay": "ok", "content-encoding": "gzip"},
            content=gzip.compress(payload),
        )
    )
    async with client(rec) as c:
        response = await c.get("https://api.neutral.invalid/v1/x")
    assert response.content == payload


@pytest.mark.parametrize(
    ("status", "headers"),
    [
        (403, {"x-scout-relay": "refused", "x-scout-relay-reason": "not_allowed"}),
        (401, {"x-scout-relay": "refused", "x-scout-relay-reason": "bad_signature"}),
        (502, {"x-scout-relay": "error", "x-scout-relay-reason": "upstream_failed"}),
        (522, {}),
        (200, {}),
    ],
)
async def test_a_relay_refusal_or_a_foreign_answer_is_a_transport_error(
    status: int, headers: dict[str, str]
) -> None:
    rec = Recorder(httpx.Response(status, headers=headers, content=b"<html>error</html>"))
    async with client(rec) as c:
        with pytest.raises(RelayError) as info:
            await c.get("https://api.neutral.invalid/v1/x?key=fake-key-relay-0002")
    # A relay refusal is not an upstream block. It must not trigger the block rule of the provider.
    assert isinstance(info.value, httpx.TransportError)
    text = str(info.value)
    assert "api.neutral.invalid" in text
    assert "fake-key-relay-0002" not in text
    assert "/v1/x" not in text


async def test_reason_text_from_the_relay_is_cleaned() -> None:
    rec = Recorder(
        httpx.Response(
            403, headers={"x-scout-relay": "refused", "x-scout-relay-reason": "a b\x01<script>" + "x" * 200}
        )
    )
    async with client(rec) as c:
        with pytest.raises(RelayError) as info:
            await c.get("https://api.neutral.invalid/")
    assert "<script>" not in str(info.value)
    assert len(str(info.value)) < 300


async def test_direct_host_skips_the_relay() -> None:
    relay_rec = Recorder()
    direct_rec = Recorder(httpx.Response(200, content=b"direct"))
    transport = RelayTransport(
        settings(direct_hosts=frozenset({"img.neutral.invalid"})),
        inner=httpx.MockTransport(relay_rec),
        direct=httpx.MockTransport(direct_rec),
        clock=lambda: T0,
    )
    async with httpx.AsyncClient(transport=transport) as c:
        response = await c.get("https://img.neutral.invalid/r/m/photo/1.jpg?e=1&s=x")
        await c.get("https://api.neutral.invalid/v1/x")
    assert response.content == b"direct"
    assert [str(r.url) for r in direct_rec.requests] == [
        "https://img.neutral.invalid/r/m/photo/1.jpg?e=1&s=x"
    ]
    assert [str(r.url) for r in relay_rec.requests] == [RELAY_URL + "/v1/fetch"]


@pytest.mark.parametrize(
    "host", ["www.redfin.com", "photos.zillowstatic.com", "ap.rdcpix.com", "x.accela.com"]
)
async def test_transport_refuses_a_denied_host_before_any_send(host: str, no_dns: list[str]) -> None:
    rec = Recorder()
    async with client(rec) as c:
        with pytest.raises(RelayError, match="deny list"):
            await c.get(f"https://{host}/x")
    assert rec.requests == []
    assert no_dns == []


@pytest.mark.parametrize(
    "url",
    [
        "http://api.neutral.invalid/x",
        "https://api.neutral.invalid:8443/x",
        "https://u:p@api.neutral.invalid/x",
    ],
)
async def test_transport_refuses_a_target_that_is_not_plain_https(url: str) -> None:
    rec = Recorder()
    async with client(rec) as c:
        with pytest.raises(RelayError):
            await c.get(url)
    assert rec.requests == []


async def test_caller_cannot_set_relay_headers() -> None:
    rec = Recorder()
    async with client(rec) as c:
        with pytest.raises(RelayError, match="x-scout-relay"):
            await c.get(
                "https://api.neutral.invalid/x", headers={"X-Scout-Relay-Target": "https://a.invalid/"}
            )
    assert rec.requests == []


async def test_forwarding_headers_are_not_sent() -> None:
    rec = Recorder()
    async with client(rec) as c:
        await c.get(
            "https://api.neutral.invalid/x",
            headers={
                "x-forwarded-for": "198.51.100.7",
                "forwarded": "for=198.51.100.7",
                "x-real-ip": "198.51.100.7",
            },
        )
    sent = rec.requests[0]
    for name in ("x-forwarded-for", "forwarded", "x-real-ip"):
        assert name not in sent.headers


async def test_body_over_the_limit_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(relay, "MAX_BODY_BYTES", 10)
    rec = Recorder()
    async with client(rec) as c:
        with pytest.raises(RelayError, match="larger"):
            await c.post("https://api.neutral.invalid/x", content=b"x" * 11)
    assert rec.requests == []


async def test_no_dns_query_for_the_target_host(no_dns: list[str]) -> None:
    rec = Recorder()
    async with client(rec) as c:
        await c.get("https://api.neutral.invalid/x")
    assert no_dns == []


async def test_log_lines_hold_no_key_no_path_and_no_query(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, logger="scout.egress")
    rec = Recorder(
        httpx.Response(403, headers={"x-scout-relay": "refused", "x-scout-relay-reason": "not_allowed"})
    )
    async with client(rec) as c:
        with pytest.raises(RelayError):
            await c.get("https://api.neutral.invalid/secret-path?key=fake-key-relay-0003")
    relay_transport_from_env(env())
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "fake-key-relay-0003" not in text
    assert "secret-path" not in text
    assert KEY_B64 not in text


# ---------------------------------------------------------------- command line


def test_relay_hosts_drops_direct_denied_and_ip_hosts() -> None:
    found = [
        "API.Neutral.invalid.",
        "api.neutral.invalid",
        "img.neutral.invalid",
        "www.redfin.com",
        "x.accela.com",
        "192.0.2.1",
        "",
        "data.neutral.invalid",
    ]
    assert relay.relay_hosts(found, frozenset({"img.neutral.invalid"})) == [
        "api.neutral.invalid",
        "data.neutral.invalid",
    ]


def test_status_command_never_shows_the_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in ("SCOUT_EGRESS_RELAY", "SCOUT_EGRESS_RELAY_URL", "SCOUT_EGRESS_RELAY_KEY"):
        monkeypatch.delenv(name, raising=False)
    assert relay.main(["status"]) == 0
    assert capsys.readouterr().out.strip() == "relay: off"

    for name, value in env(SCOUT_EGRESS_RELAY_DIRECT_HOSTS="img.neutral.invalid").items():
        monkeypatch.setenv(name, value)
    assert relay.main(["status"]) == 0
    out = capsys.readouterr().out
    assert "relay: on" in out
    assert "egress.relay.invalid" in out
    assert "img.neutral.invalid" in out
    assert KEY_B64 not in out

    monkeypatch.setenv("SCOUT_EGRESS_RELAY", "maybe")
    assert relay.main(["status"]) == 2
