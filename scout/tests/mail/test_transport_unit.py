"""Unit tests of the JMAP transport rules (scout.egress.mail_jmap, work package M5a).

No test opens a socket. Each test uses httpx.MockTransport.
"""

from __future__ import annotations

import asyncio
import logging

import httpx
import pytest

from scout.egress.mail_jmap import (
    MAX_CONCURRENT_PER_KEY,
    JmapTransport,
    MailAuthFailed,
    MailEndpointRefused,
    MailRequestRefused,
    MailUnavailable,
    check_endpoint,
)
from scout.mail.jmap import JmapAccount, JmapClient, JmapMethodError, JmapProtocolError, ref

KEY = "API_m5a-unit-test-key-0123456789abcdef"


@pytest.mark.parametrize(
    "url",
    [
        "http://172.30.240.2:8080/jmap/",
        "https://10.1.2.3/jmap/",
        "http://192.168.1.10:8080/jmap/",
        "http://127.0.0.1:55815/jmap/",
        "http://[fd00::2]:8080/jmap/",
    ],
)
def test_private_endpoints_pass(url: str) -> None:
    assert check_endpoint(url).endswith("/jmap/")


@pytest.mark.parametrize(
    "url",
    [
        "http://mail:8080/jmap/",  # a name needs DNS
        "http://mail.scoutguide.net/jmap/",
        "http://www.redfin.com/jmap/",
        "http://8.8.8.8/jmap/",  # public address
        "http://169.254.169.254/latest/",  # link-local metadata address
        "http://0.0.0.0:8080/jmap/",
        "http://224.0.0.1/jmap/",
        "ftp://172.30.240.2/jmap/",
        "http://user:pw@172.30.240.2:8080/jmap/",
        "http://172.30.240.2:8080/jmap/?x=1",
        "http://172.30.240.2:8080/jmap/#f",
        "http://[fe80::1]/jmap/",
        "not a url",
    ],
)
def test_other_endpoints_are_refused(url: str) -> None:
    with pytest.raises(MailEndpointRefused):
        check_endpoint(url)


def _transport(handler) -> JmapTransport:  # type: ignore[no-untyped-def]
    return JmapTransport("http://172.30.240.2:8080/jmap/", transport=httpx.MockTransport(handler))


def _ok(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"methodResponses": []})


def test_post_sends_bearer_key_to_the_api_url_only() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _ok(request)

    asyncio.run(_transport(handler).post(KEY, {"using": [], "methodCalls": []}))
    (req,) = seen
    assert req.method == "POST"
    assert str(req.url) == "http://172.30.240.2:8080/jmap/"
    assert req.headers["authorization"] == f"Bearer {KEY}"
    assert "cookie" not in req.headers


def test_session_url_is_on_the_same_server() -> None:
    t = _transport(_ok)
    assert t.session_url == "http://172.30.240.2:8080/jmap/session"


@pytest.mark.parametrize("bad", ["API_x\r\nX-Evil: 1", "short", "has space key value", ""])
def test_key_with_bad_form_is_refused_before_send(bad: str) -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return _ok(request)

    with pytest.raises(MailAuthFailed) as info:
        asyncio.run(_transport(handler).post(bad, {}))
    assert calls == []
    if bad:
        assert bad not in str(info.value)


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (401, MailAuthFailed),
        (403, MailAuthFailed),
        (302, MailUnavailable),
        (500, MailUnavailable),
        (503, MailUnavailable),
        (400, MailRequestRefused),
        (413, MailRequestRefused),
    ],
)
def test_status_mapping(status: int, error: type[Exception]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, headers={"location": "http://8.8.8.8/"}, json={})

    with pytest.raises(error) as info:
        asyncio.run(_transport(handler).post(KEY, {}))
    assert KEY not in str(info.value)


def test_redirect_is_not_followed() -> None:
    hosts = []

    def handler(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        return httpx.Response(307, headers={"location": "http://203.0.113.5/jmap/"})

    with pytest.raises(MailUnavailable):
        asyncio.run(_transport(handler).post(KEY, {}))
    assert hosts == ["172.30.240.2"]


def test_network_error_and_timeout_hold_no_key() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot connect with {request.headers['authorization']}")

    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    for handler in (refuse, slow):
        with pytest.raises(MailUnavailable) as info:
            asyncio.run(_transport(handler).post(KEY, {}))
        assert KEY not in str(info.value)
        assert info.value.__cause__ is None


def test_large_response_stops_the_read() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"{" + b" " * 5000 + b"}")

    t = JmapTransport(
        "http://172.30.240.2:8080/jmap/", transport=httpx.MockTransport(handler), max_response_bytes=1000
    )
    with pytest.raises(MailUnavailable):
        asyncio.run(t.post(KEY, {}))


def test_large_request_does_not_leave() -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return _ok(request)

    with pytest.raises(MailRequestRefused):
        asyncio.run(_transport(handler).post(KEY, {"blob": "x" * (11 * 1024 * 1024)}))
    assert calls == []


def test_not_json_is_an_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"<html>")

    with pytest.raises(MailUnavailable):
        asyncio.run(_transport(handler).post(KEY, {}))


def test_at_most_four_requests_at_once_for_each_key() -> None:
    state = {"now": 0, "max": 0}

    async def handler(request: httpx.Request) -> httpx.Response:
        state["now"] += 1
        state["max"] = max(state["max"], state["now"])
        await asyncio.sleep(0.01)
        state["now"] -= 1
        return httpx.Response(200, json={"methodResponses": []})

    t = _transport(handler)

    async def run() -> None:
        await asyncio.gather(*(t.post(KEY, {}) for _ in range(12)))

    asyncio.run(run())
    assert state["max"] == MAX_CONCURRENT_PER_KEY


def test_no_log_line_holds_the_key(caplog: pytest.LogCaptureFixture) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401)

    caplog.set_level(logging.DEBUG)
    with pytest.raises(MailAuthFailed):
        asyncio.run(_transport(handler).post(KEY, {}))
    assert KEY not in caplog.text
    assert KEY not in repr(_transport(handler))
    assert KEY not in repr(JmapAccount(account_id="a1", key=KEY, slot="owner"))


# ---------------------------------------------------------------- JMAP client


class _Echo:
    def __init__(self, answer: dict) -> None:
        self.answer = answer
        self.payloads: list[dict] = []

    async def post(self, key: str, payload: dict) -> dict:
        self.payloads.append(payload)
        return self.answer

    async def session(self, key: str) -> dict:
        return {}


def test_client_sets_the_account_id_and_call_ids() -> None:
    echo = _Echo(
        {"methodResponses": [["Mailbox/get", {"list": []}, "c0"], ["Email/get", {"list": []}, "c1"]]}
    )
    acc = JmapAccount(account_id="acc1", key=KEY)
    res = asyncio.run(
        JmapClient(echo).call(
            acc, [("Mailbox/get", {}), ("Email/get", {"#ids": ref(0, "Mailbox/get", "/ids")})]
        )
    )
    assert res == [{"list": []}, {"list": []}]
    calls = echo.payloads[0]["methodCalls"]
    assert [c[2] for c in calls] == ["c0", "c1"]
    assert all(c[1]["accountId"] == "acc1" for c in calls)
    assert calls[1][1]["#ids"]["resultOf"] == "c0"


def test_client_raises_on_method_error() -> None:
    echo = _Echo({"methodResponses": [["error", {"type": "accountNotFound", "description": "acc x"}, "c0"]]})
    with pytest.raises(JmapMethodError) as info:
        asyncio.run(JmapClient(echo).call(JmapAccount(account_id="a", key=KEY), [("Email/get", {})]))
    assert info.value.error_type == "accountNotFound"
    assert "acc x" not in str(info.value)


def test_client_raises_on_bad_form() -> None:
    for answer in ({}, {"methodResponses": [["Email/get", [], "c0"]]}, {"methodResponses": []}):
        with pytest.raises(JmapProtocolError):
            asyncio.run(
                JmapClient(_Echo(answer)).call(JmapAccount(account_id="a", key=KEY), [("Email/get", {})])
            )


def test_account_id_form_is_checked() -> None:
    with pytest.raises(ValueError):
        JmapAccount(account_id="../x", key=KEY)


def test_errors_name_the_account_slot() -> None:
    """The API marks the account of a refused key. So each error must name the slot of its account."""

    class _Refuse:
        async def post(self, key: str, payload: dict) -> dict:
            raise MailAuthFailed("The mail server refused the API key (HTTP 401).")

    with pytest.raises(MailAuthFailed) as refused:
        asyncio.run(JmapClient(_Refuse()).call(JmapAccount("a", KEY, "alerts"), [("Mailbox/get", {})]))
    assert refused.value.account_slot == "alerts"
    answer = {"methodResponses": [["error", {"type": "forbidden"}, "c0"]]}
    with pytest.raises(JmapMethodError) as method:
        asyncio.run(JmapClient(_Echo(answer)).call(JmapAccount("a", KEY, "wife"), [("Mailbox/get", {})]))
    assert method.value.account_slot == "wife"
    assert KEY not in str(method.value)
