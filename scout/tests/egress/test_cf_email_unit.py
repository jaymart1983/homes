"""Unit tests of the Cloudflare email sender (scout.egress.cf_email, AIR-PLAN S4, decision D5).

Checks:
- The request shape: POST to /client/v4/accounts/<account>/email/sending/send, provider cloudflare-email,
  a Bearer token, a JSON body with to, from, subject and text.
- The answers: 200 ok, success false, permanent bounces, 400, 401, 403, 429 and 5xx.
- The settings: the token file, a missing setting, a bad account id.
- The token is never in a log line, an error text or a repr.
No test sends a request. A fake egress client records each call.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

import httpx
import pytest

from scout.egress import cf_email

ACCOUNT = "0123456789abcdef0123456789abcdef"
TOKEN = "cfTestToken_0123456789abcdefghijKLMNOP"
SENDER = "notify@scoutguide.net"
TO = "person@example.org"


class FakeEgress:
    """Records each request and answers with one fixed response."""

    def __init__(self, status: int = 200, body: Any = None, headers: dict[str, str] | None = None) -> None:
        self.status = status
        self.body = (
            body if body is not None else {"success": True, "errors": [], "result": {"delivered": [TO]}}
        )
        self.headers = headers or {}
        self.calls: list[dict[str, Any]] = []

    async def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        self.calls.append({"method": method, "url": url, **kwargs})
        return httpx.Response(self.status, json=self.body, headers=self.headers)


def _send(egress: FakeEgress, **extra: Any) -> None:
    args = {
        "token": TOKEN,
        "account_id": ACCOUNT,
        "sender": SENDER,
        "to": TO,
        "subject": "Hi",
        "text": "Body",
    }
    args.update(extra)
    asyncio.run(cf_email.send_email(egress, **args))


def test_the_request_has_the_documented_shape() -> None:
    egress = FakeEgress()
    _send(egress, subject="Review:  Boise   house", text="Open the File.")
    assert len(egress.calls) == 1
    call = egress.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT}/email/sending/send"
    assert call["provider_key"] == "cloudflare-email"
    assert call["run_id"] is None
    assert call["headers"]["authorization"] == f"Bearer {TOKEN}"
    assert call["headers"]["content-type"] == "application/json"
    assert call["json"] == {
        "to": TO,
        "from": SENDER,
        "subject": "Review: Boise house",
        "text": "Open the File.",
    }


@pytest.mark.parametrize(
    ("status", "body", "kind"),
    [
        (200, {"success": False, "errors": [{"code": 10001, "message": "x"}], "result": None}, "permanent"),
        (200, {"success": True, "errors": [], "result": {"permanent_bounces": [TO]}}, "permanent"),
        (400, {"success": False, "errors": [{"code": 10001, "message": "bad"}]}, "permanent"),
        (401, {"success": False, "errors": [{"code": 10101, "message": "token"}]}, "auth"),
        (403, {"success": False, "errors": [{"code": 10102, "message": "forbidden"}]}, "auth"),
        (429, {"success": False, "errors": [{"code": 10004, "message": "throttled"}]}, "throttled"),
        (500, {"success": False, "errors": [{"code": 10002, "message": "server"}]}, "retry"),
        (503, {"success": False, "errors": [{"code": 10100, "message": "upstream"}]}, "retry"),
    ],
)
def test_each_answer_gives_its_error_kind(status: int, body: dict, kind: str) -> None:
    egress = FakeEgress(status, body, {"retry-after": "30"} if status == 429 else None)
    with pytest.raises(cf_email.CfEmailError) as info:
        _send(egress)
    assert info.value.kind == kind
    assert info.value.status == status
    assert info.value.codes == tuple(e["code"] for e in body["errors"])
    if status == 429:
        assert info.value.retry_after == 30.0
    assert TOKEN not in str(info.value) and TO not in str(info.value)


def test_a_bad_address_is_refused_before_the_request() -> None:
    egress = FakeEgress()
    with pytest.raises(ValueError):
        _send(egress, to="two@example.org, three@example.org")
    with pytest.raises(cf_email.CfEmailConfigError):
        _send(egress, account_id="not-an-account")
    assert egress.calls == []


def test_long_values_are_clipped() -> None:
    egress = FakeEgress()
    _send(egress, subject="s" * 500, text="t" * 30000)
    body = egress.calls[0]["json"]
    assert len(body["subject"]) == cf_email.MAX_SUBJECT and len(body["text"]) == cf_email.MAX_TEXT


def test_load_config_reads_the_token_file(tmp_path: Path) -> None:
    token_file = tmp_path / "cf_email_token"
    token_file.write_text(TOKEN + "\n", encoding="utf-8")
    env = {
        "SCOUT_CF_EMAIL_TOKEN_FILE": str(token_file),
        "SCOUT_CF_ACCOUNT_ID": ACCOUNT.upper(),
        "SCOUT_MAIL_FROM": SENDER,
    }
    config = cf_email.load_config(env)
    assert config is not None
    assert config.token == TOKEN and config.account_id == ACCOUNT and config.sender == SENDER
    assert TOKEN not in repr(config)


def test_load_config_gives_none_for_a_missing_setting(tmp_path: Path) -> None:
    assert cf_email.load_config({}) is None
    assert cf_email.load_config({"SCOUT_CF_ACCOUNT_ID": ACCOUNT, "SCOUT_MAIL_FROM": SENDER}) is None
    missing = {
        "SCOUT_CF_EMAIL_TOKEN_FILE": str(tmp_path / "none"),
        "SCOUT_CF_ACCOUNT_ID": ACCOUNT,
        "SCOUT_MAIL_FROM": SENDER,
    }
    assert cf_email.load_config(missing) is None


def test_load_config_refuses_bad_values_and_never_shows_the_token() -> None:
    base = {"SCOUT_CF_EMAIL_TOKEN": TOKEN, "SCOUT_CF_ACCOUNT_ID": ACCOUNT, "SCOUT_MAIL_FROM": SENDER}
    for key, value in (
        ("SCOUT_CF_ACCOUNT_ID", "abc"),
        ("SCOUT_MAIL_FROM", "a, b"),
        ("SCOUT_CF_EMAIL_TOKEN", "x y"),
    ):
        with pytest.raises(cf_email.CfEmailConfigError) as info:
            cf_email.load_config({**base, key: value})
        assert TOKEN not in str(info.value)


def test_the_token_is_never_logged(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    for status in (200, 401, 429, 500):
        egress = FakeEgress(status, {"success": status == 200, "errors": [{"code": 1, "message": "m"}]})
        try:
            _send(egress)
        except cf_email.CfEmailError:
            pass
    text = caplog.text + json.dumps([str(r.args) for r in caplog.records])
    assert TOKEN not in text
    assert TO not in text
