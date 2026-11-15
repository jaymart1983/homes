"""Tests for the mock relay (work package M4).

The Stalwart relay test in scout/ops/ci/mail.sh trusts this mock. These tests prove that the mock
copies the documented Cloudflare Email Sending rules before the runtime test relies on it.
"""

from __future__ import annotations

import smtplib
import ssl
import time

import pytest

from tests.mailrelay.conftest import TOKEN, Relay

MSG = b"From: Owner <owner@scoutguide.net>\r\nTo: friend@example.com\r\nSubject: hello\r\n\r\nHi.\r\n"


def _client(relay: Relay) -> smtplib.SMTP_SSL:
    ctx = ssl.create_default_context(cafile=str(relay.cert))
    return smtplib.SMTP_SSL("127.0.0.1", relay.port, context=ctx, timeout=10)


def test_good_send_is_recorded(relay: Relay) -> None:
    with _client(relay) as smtp:
        smtp.login("api_token", TOKEN)
        smtp.sendmail("owner@scoutguide.net", ["friend@example.com"], MSG)
    kinds = [e["event"] for e in relay.events()]
    assert kinds[0] == "connect"
    assert "auth_ok" in kinds
    msg = [e for e in relay.events() if e["event"] == "message"]
    assert msg and msg[0]["sender"] == "owner@scoutguide.net" and msg[0]["rcpts"] == ["friend@example.com"]
    assert (relay.out / msg[0]["file"]).read_bytes().startswith(b"From: Owner")


def test_plain_text_connection_fails(relay: Relay) -> None:
    # Implicit TLS only. A plain SMTP client gets no greeting.
    with pytest.raises((smtplib.SMTPServerDisconnected, OSError)):
        smtplib.SMTP("127.0.0.1", relay.port, timeout=2).ehlo()
    deadline = time.monotonic() + 5
    while not relay.events() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert relay.events()[0]["event"] == "tls_error"


def test_untrusted_certificate_fails_on_the_client(relay: Relay) -> None:
    # A client that verifies certificates must refuse the self-signed mock.
    with pytest.raises(ssl.SSLCertVerificationError):
        smtplib.SMTP_SSL("127.0.0.1", relay.port, context=ssl.create_default_context(), timeout=5)


@pytest.mark.parametrize(("user", "password"), [("api_token", "wrong"), ("owner@scoutguide.net", TOKEN)])
def test_bad_login_gets_535(relay: Relay, user: str, password: str) -> None:
    with _client(relay) as smtp, pytest.raises(smtplib.SMTPAuthenticationError) as err:
        smtp.login(user, password)
    assert err.value.smtp_code == 535


def test_mail_before_auth_gets_530(relay: Relay) -> None:
    with _client(relay) as smtp:
        smtp.ehlo()
        code, _ = smtp.mail("owner@scoutguide.net")
    assert code == 530


def test_foreign_sender_domain_gets_550(relay: Relay) -> None:
    with _client(relay) as smtp:
        smtp.login("api_token", TOKEN)
        with pytest.raises(smtplib.SMTPSenderRefused) as err:
            smtp.sendmail("someone@example.org", ["friend@example.com"], MSG)
    assert err.value.smtp_code == 550


def test_suppressed_recipient_fails_the_full_message_after_data(relay: Relay) -> None:
    with _client(relay) as smtp:
        smtp.login("api_token", TOKEN)
        with pytest.raises(smtplib.SMTPDataError) as err:
            smtp.sendmail("owner@scoutguide.net", ["friend@example.com", "suppressed@example.com"], MSG)
    assert err.value.smtp_code == 550
    assert not [e for e in relay.events() if e["event"] == "message"]


def test_softfail_recipient_gets_451(relay: Relay) -> None:
    with _client(relay) as smtp:
        smtp.login("api_token", TOKEN)
        with pytest.raises(smtplib.SMTPDataError) as err:
            smtp.sendmail("owner@scoutguide.net", ["softfail@example.com"], MSG)
    assert err.value.smtp_code == 451


def test_recipient_limit_is_50(relay: Relay) -> None:
    with _client(relay) as smtp:
        smtp.login("api_token", TOKEN)
        smtp.mail("owner@scoutguide.net")
        codes = [smtp.rcpt(f"r{i}@example.com")[0] for i in range(51)]
    assert codes[:50] == [250] * 50
    assert codes[50] == 452
