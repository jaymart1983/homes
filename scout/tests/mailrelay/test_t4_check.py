"""Tests for the T4 header check (scout/ops/mail/relay/t4-check.py, work package M4).

The owner saves the raw message from Gmail, Outlook.com and iCloud ("Show original") and runs the
check. The check must find the home address in each Received header and must read the receiver's
own Authentication-Results headers only. The addresses are documentation addresses (RFC 5737, RFC 3849).
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

SCOUT_ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("t4_check", SCOUT_ROOT / "ops/mail/relay/t4-check.py")
assert _spec and _spec.loader
t4 = importlib.util.module_from_spec(_spec)
sys.modules["t4_check"] = t4
_spec.loader.exec_module(t4)

HOME = "203.0.113.7"
HOME6 = "2001:db8:aa::/48"

GMAIL_AR = (
    "Authentication-Results: mx.google.com;\r\n"
    "       dkim=pass header.i=@scoutguide.net header.s=cf-bounce header.b=AbCd;\r\n"
    "       spf=pass (google.com: domain of bounce@cf-bounce.scoutguide.net designates 104.30.0.1"
    " as permitted sender) smtp.mailfrom=bounce@cf-bounce.scoutguide.net;\r\n"
    "       dmarc=pass (p=NONE sp=NONE dis=NONE) header.from=scoutguide.net\r\n"
)


def _msg(received: list[str], ar: str = GMAIL_AR, extra: str = "") -> bytes:
    lines = "".join(f"Received: {r}\r\n" for r in received)
    head = (
        "Delivered-To: friend@gmail.com\r\n"
        + lines
        + ar
        + "DKIM-Signature: v=1; a=rsa-sha256; d=scoutguide.net; s=cf-bounce; h=from:to:subject; bh=x; b=y\r\n"
        + extra
        + "From: Owner <owner@scoutguide.net>\r\nTo: friend@gmail.com\r\nSubject: T4\r\n\r\nHello.\r\n"
    )
    return head.encode()


CLEAN = [
    "by 2002:a05:6000:1:b0:1 with SMTP id x; Sat, 14 Nov 2026 10:00:01 -0800 (PST)",
    "from cf-mta.example (cf-mta.example. [104.30.0.1]) by mx.google.com with ESMTPS id y;"
    " Sat, 14 Nov 2026 10:00:00 -0800 (PST)",
    "from mail.scoutguide.net (172.30.240.34) by smtp.mx.cloudflare.net; Sat, 14 Nov 2026 17:59:59 +0000",
]


def _by_id(report: list) -> dict:
    return {r.check: r for r in report}


def test_clean_gmail_message_passes() -> None:
    report = t4.check(_msg(CLEAN), [HOME, HOME6], "scoutguide.net")
    res = _by_id(report)
    assert res["home-ip"].ok
    assert res["dkim"].ok and res["dmarc"].ok
    assert t4.passed(report)


def test_home_ipv4_in_a_received_header_fails() -> None:
    hops = [*CLEAN, f"from mail.scoutguide.net (unknown [{HOME}]) by smtp.mx.cloudflare.net with ESMTPSA"]
    report = t4.check(_msg(hops), [HOME], "scoutguide.net")
    res = _by_id(report)
    assert not res["home-ip"].ok
    # The report never prints the home address.
    assert HOME not in res["home-ip"].detail
    assert not t4.passed(report)


def test_home_ipv6_prefix_in_a_received_header_fails() -> None:
    hops = [*CLEAN, "from mail.scoutguide.net ([IPv6:2001:db8:aa:1::25]) by smtp.mx.cloudflare.net"]
    assert not _by_id(t4.check(_msg(hops), [HOME6], "scoutguide.net"))["home-ip"].ok


def test_an_address_that_only_contains_the_home_digits_passes() -> None:
    # 203.0.113.70 is not 203.0.113.7.
    hops = [*CLEAN, "from x (x [203.0.113.70]) by y"]
    assert _by_id(t4.check(_msg(hops), [HOME], "scoutguide.net"))["home-ip"].ok


def test_dkim_of_another_domain_fails() -> None:
    ar = GMAIL_AR.replace("header.i=@scoutguide.net", "header.i=@cloudflare-email.net")
    report = t4.check(_msg(CLEAN, ar=ar), [HOME], "scoutguide.net")
    assert not _by_id(report)["dkim"].ok
    assert not t4.passed(report)


def test_subdomain_dkim_is_not_d_equal_domain() -> None:
    ar = GMAIL_AR.replace("header.i=@scoutguide.net", "header.i=@cf-bounce.scoutguide.net")
    assert not _by_id(t4.check(_msg(CLEAN, ar=ar), [HOME], "scoutguide.net"))["dkim"].ok


def test_dmarc_fail_fails() -> None:
    ar = GMAIL_AR.replace("dmarc=pass", "dmarc=fail")
    assert not _by_id(t4.check(_msg(CLEAN, ar=ar), [HOME], "scoutguide.net"))["dmarc"].ok


def test_only_the_receiver_authentication_results_headers_count() -> None:
    # A sender can add a fake header lower in the message. The receiver header is the first one.
    fake = (
        "Authentication-Results: mx.google.com; dkim=pass header.d=scoutguide.net;"
        " dmarc=pass header.from=scoutguide.net\r\n"
    )
    top = (
        "Authentication-Results: mx.google.com; dkim=none; spf=pass smtp.mailfrom=x.example;"
        " dmarc=fail header.from=scoutguide.net\r\n"
    )
    report = t4.check(_msg(CLEAN, ar=top, extra=fake), [HOME], "scoutguide.net")
    res = _by_id(report)
    assert not res["dkim"].ok and not res["dmarc"].ok


@pytest.mark.parametrize(
    "ar",
    [
        # Outlook.com form.
        "Authentication-Results: spf=pass (sender IP is 104.30.0.1) smtp.mailfrom=cf-bounce.scoutguide.net;"
        " dkim=pass (signature was verified) header.d=scoutguide.net;dmarc=pass action=none"
        " header.from=scoutguide.net;compauth=pass reason=100\r\n",
        # iCloud form.
        "Authentication-Results: dmarc.icloud.com; dmarc=pass header.from=scoutguide.net\r\n"
        "Authentication-Results: dkim-verifier.icloud.com; dkim=pass (2048-bit key) header.d=scoutguide.net"
        " header.i=@scoutguide.net header.b=AbCd\r\n",
    ],
)
def test_outlook_and_icloud_forms_pass(ar: str) -> None:
    report = t4.check(_msg(CLEAN, ar=ar), [HOME], "scoutguide.net")
    assert t4.passed(report), [(r.check, r.ok, r.detail) for r in report]


# The iCloud layout: one Authentication-Results header for each method, with other headers between them.
# The layout comes from the review of M4 (memory of real iCloud messages), not from a live message.
ICLOUD_REAL_AR = (
    'Authentication-Results: bimi.icloud.com; bimi=skipped reason="insufficient dmarc"\r\n'
    "X-ARC-Info: policy=fail; arc=none\r\n"
    "Authentication-Results: arc.icloud.com; arc=none\r\n"
    "Authentication-Results: dmarc.icloud.com; dmarc=pass header.from=scoutguide.net\r\n"
    "X-DMARC-Info: pass=pass; dmarc-policy=none; s=r1; d=r1; pdomain=scoutguide.net\r\n"
    "X-DMARC-Policy: v=DMARC1; p=none\r\n"
    "Authentication-Results: dkim-verifier.icloud.com;\r\n"
    "\tdkim=pass (2048-bit key) header.d=scoutguide.net header.i=@scoutguide.net header.b=AbCd\r\n"
    "Authentication-Results: spf.icloud.com; spf=pass (spf.icloud.com: domain of"
    " bounce@cf-bounce.scoutguide.net designates 104.30.0.1 as permitted sender)"
    " smtp.mailfrom=bounce@cf-bounce.scoutguide.net\r\n"
    "Received-SPF: pass (spf.icloud.com: 104.30.0.1 is permitted) receiver=spf.icloud.com\r\n"
)

FAKE_AR = (
    "Authentication-Results: mx.google.com; dkim=pass header.d=scoutguide.net;"
    " dmarc=pass header.from=scoutguide.net\r\n"
)


def test_real_icloud_layout_passes() -> None:
    # Other headers are between the Authentication-Results headers. The check must read each one.
    report = t4.check(_msg(CLEAN, ar=ICLOUD_REAL_AR), [HOME], "scoutguide.net")
    res = _by_id(report)
    assert res["dkim"].ok and res["dmarc"].ok, [(r.check, r.ok, r.detail) for r in report]
    assert "pass mailfrom=cf-bounce.scoutguide.net" in res["spf"].detail
    assert t4.passed(report)


def test_real_icloud_layout_with_a_fail_result_fails() -> None:
    ar = ICLOUD_REAL_AR.replace("dkim=pass", "dkim=fail").replace("dmarc=pass", "dmarc=fail")
    # A fake header from the sender is below the DKIM-Signature header. It must not count.
    res = _by_id(t4.check(_msg(CLEAN, ar=ar, extra=FAKE_AR), [HOME], "scoutguide.net"))
    assert not res["dkim"].ok and not res["dmarc"].ok


def test_fake_header_below_other_headers_and_the_signature_does_not_count() -> None:
    top = (
        "Authentication-Results: mx.example; dkim=none\r\n"
        "X-ARC-Info: policy=fail; arc=none\r\n"
        "Authentication-Results: mx.example; dmarc=fail header.from=scoutguide.net\r\n"
    )
    extra = "X-Mailer: test\r\n" + FAKE_AR
    res = _by_id(t4.check(_msg(CLEAN, ar=top, extra=extra), [HOME], "scoutguide.net"))
    assert not res["dkim"].ok and not res["dmarc"].ok


@pytest.mark.parametrize("stop", ["From", "Message-ID", "Subject"])
def test_with_no_signature_the_block_ends_at_the_first_sender_header(stop: str) -> None:
    # The message has no DKIM-Signature header. A fake header below a sender header must not count.
    raw = (
        "Received: from a (a [104.30.0.1]) by mx.example\r\n"
        "Authentication-Results: mx.example; dkim=none\r\n"
        "X-Other: 1\r\n"
        "Authentication-Results: mx.example; dmarc=fail header.from=scoutguide.net\r\n"
        f"{stop}: <value@scoutguide.net>\r\n" + FAKE_AR + "To: friend@example.com\r\n\r\nHello.\r\n"
    ).encode()
    res = _by_id(t4.check(raw, [HOME], "scoutguide.net"))
    assert "none" in res["dkim"].detail and not res["dkim"].ok
    assert "fail from=scoutguide.net" in res["dmarc"].detail and not res["dmarc"].ok


def test_only_fake_headers_below_the_signature_gives_no_result() -> None:
    report = t4.check(_msg(CLEAN, ar="", extra=FAKE_AR), [HOME], "scoutguide.net")
    assert not t4.passed(report)


def test_no_authentication_results_fails() -> None:
    report = t4.check(_msg(CLEAN, ar=""), [HOME], "scoutguide.net")
    assert not t4.passed(report)


def test_public_addresses_are_listed_for_the_record() -> None:
    res = _by_id(t4.check(_msg(CLEAN), [HOME], "scoutguide.net"))
    assert "104.30.0.1" in res["received-addresses"].detail
    assert "172.30.240.34" not in res["received-addresses"].detail


def test_cli_exit_codes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    good, bad = tmp_path / "good.eml", tmp_path / "bad.eml"
    good.write_bytes(_msg(CLEAN))
    bad.write_bytes(_msg([*CLEAN, f"from x (x [{HOME}]) by y"]))
    assert t4.main([str(good), "--home-ip", HOME]) == 0
    assert t4.main([str(bad), "--home-ip", HOME]) == 1
    assert HOME not in capsys.readouterr().out


def test_cli_needs_a_home_address(tmp_path: Path) -> None:
    good = tmp_path / "good.eml"
    good.write_bytes(_msg(CLEAN))
    with pytest.raises(SystemExit):
        t4.main([str(good)])
