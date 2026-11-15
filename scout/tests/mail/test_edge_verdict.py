"""Unit tests of the edge verdict (work package M3, design subsystem-mail.md 5.2 and 5.4)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from scout.mail.edge_verdict import (
    NO_VERDICT,
    EdgeVerdict,
    alert_value,
    from_domain,
    message_id,
    normalize_address,
    parse_authentication_results,
    read_verdict,
    scan_headers,
    stamp,
    strip_own_headers,
)

KEY = "inbound/20261114T183005123Z-0123456789abcdef0123456789abcdef.eml"
CF_PASS = (
    "Authentication-Results: mx.cloudflare.net;\r\n"
    "\tdkim=pass header.d=example.org header.s=sel header.b=abc123;\r\n"
    "\tdmarc=pass header.from=example.org policy.dmarc=reject;\r\n"
    "\tspf=none (mx.cloudflare.net: no SPF record) smtp.helo=mail.example.org;\r\n"
    "\tspf=pass (mx.cloudflare.net: domain of pat@example.org designates 192.0.2.1)"
    " smtp.mailfrom=example.org;\r\n"
    "\tarc=none smtp.remote-ip=192.0.2.1\r\n"
)
CF_FAIL = (
    "Authentication-Results: mx.cloudflare.net; dkim=fail header.d=example.org; "
    "dmarc=fail header.from=example.org; spf=fail smtp.mailfrom=example.org\r\n"
)
REST = (
    "From: Pat <pat@example.org>\r\nTo: owner@scoutguide.net\r\n"
    "Subject: hi\r\nMessage-ID: <a@b>\r\n\r\nBody\r\n"
)


def msg(*headers: str, rest: str = REST) -> bytes:
    return ("".join(headers) + rest).encode()


def verdict_of(raw: bytes) -> EdgeVerdict:
    return read_verdict(scan_headers(raw)[0])


def test_cloudflare_header_gives_the_results() -> None:
    v = verdict_of(msg(CF_PASS))
    assert (v.trusted, v.spf, v.dkim, v.dmarc, v.dmarc_from) == (True, "pass", "pass", "pass", "example.org")
    assert v.header_value("none") == "spf=pass; dkim=pass; dmarc=pass; alert=none"


def test_fail_results() -> None:
    v = verdict_of(msg(CF_FAIL))
    assert v.header_value("none") == "spf=fail; dkim=fail; dmarc=fail; alert=none"


def test_no_header_gives_verdict_none() -> None:
    assert verdict_of(msg()) == NO_VERDICT
    assert NO_VERDICT.header_value("quarantine") == "verdict=none; alert=quarantine"


def test_first_header_from_another_service_gives_verdict_none() -> None:
    # Design 5.2 step 3.2 and test T1 case 6: only the first header counts.
    forged = "Authentication-Results: mx.example.org; dmarc=pass; spf=pass; dkim=pass\r\n"
    assert verdict_of(msg(forged, CF_PASS)) == NO_VERDICT


def test_second_header_from_the_sender_changes_no_verdict() -> None:
    forged = "Authentication-Results: mx.cloudflare.net; dkim=pass; dmarc=pass; spf=pass\r\n"
    assert verdict_of(msg(CF_FAIL, forged)).dmarc == "fail"
    assert verdict_of(msg(CF_FAIL, forged)) == verdict_of(msg(CF_FAIL))


@pytest.mark.parametrize(
    "service",
    [
        "mx.cloudflare.net.evil.org",
        "evil-mx.cloudflare.net",
        "mx.cloudflare.net@x",
        "(mx.cloudflare.net) evil.org",
    ],
)
def test_similar_service_names_are_not_trusted(service: str) -> None:
    assert verdict_of(msg(f"Authentication-Results: {service}; dmarc=pass\r\n")) == NO_VERDICT


def test_service_name_with_comment_version_and_case() -> None:
    v = verdict_of(msg("AUTHENTICATION-RESULTS: (edge) MX.Cloudflare.Net 1; dmarc=pass (p=none)\r\n"))
    assert v.trusted and v.dmarc == "pass"


def test_result_in_a_comment_or_a_quoted_string_does_not_count() -> None:
    v = verdict_of(
        msg(
            "Authentication-Results: mx.cloudflare.net;"
            ' dmarc=fail (was; dmarc=pass) reason="; dmarc=pass"\r\n'
        )
    )
    assert v.dmarc == "fail"


def test_two_dmarc_results_must_both_pass() -> None:
    v = verdict_of(msg("Authentication-Results: mx.cloudflare.net; dmarc=pass; dmarc=fail\r\n"))
    assert v.dmarc == "fail"


def test_unknown_result_word_becomes_none() -> None:
    service, results = parse_authentication_results("mx.cloudflare.net; dmarc=bestpass; spf=PASS")
    assert service == "mx.cloudflare.net"
    assert [(r.method, r.result) for r in results] == [("dmarc", "none"), ("spf", "pass")]


def test_no_result_statement() -> None:
    v = verdict_of(msg("Authentication-Results: mx.cloudflare.net; none\r\n"))
    assert v.header_value("none") == "spf=none; dkim=none; dmarc=none; alert=none"


# The form of the header that Cloudflare Email Routing writes on a forwarded message. This text is from
# public examples, not from an R2 object of this project. The file REAL_HEADERS replaces that doubt.
CF_TOP = (
    "Received: from mail-yb1-f170.example.net (mail-yb1-f170.example.net [192.0.2.1])\r\n"
    "        by cloudflare-email.net (unknown) id AbCdEf012345\r\n"
    "        for <mailtest@scoutguide.net>; Sat, 14 Nov 2026 18:30:05 +0000\r\n"
    "ARC-Seal: i=1; a=rsa-sha256; s=cf2024-1; d=scoutguide.net; cv=none;\r\n\tb=abc123\r\n"
    "ARC-Message-Signature: i=1; a=rsa-sha256; s=cf2024-1; d=scoutguide.net; c=relaxed/relaxed;\r\n"
    "\th=From:To:Subject; bh=abc=; b=def=\r\n"
    "ARC-Authentication-Results: i=1; mx.cloudflare.net;\r\n"
    "\tdkim=fail header.d=example.org header.s=sel header.b=abc123;\r\n"
    "\tdmarc=fail header.from=example.org policy.dmarc=reject;\r\n"
    "\tspf=fail (mx.cloudflare.net: domain of pat@example.org does not designate 192.0.2.1)"
    " smtp.mailfrom=example.org;\r\n\tarc=none smtp.remote-ip=192.0.2.1\r\n"
    "Received-SPF: fail (mx.cloudflare.net: domain of pat@example.org does not designate 192.0.2.1)\r\n"
    "Authentication-Results: mx.cloudflare.net;\r\n"
    "\tdkim=fail header.d=example.org header.s=sel header.b=abc123;\r\n"
    "\tdmarc=fail header.from=example.org policy.dmarc=reject;\r\n"
    "\tspf=fail (mx.cloudflare.net: domain of pat@example.org does not designate 192.0.2.1)"
    " smtp.mailfrom=example.org;\r\n\tarc=none smtp.remote-ip=192.0.2.1\r\n"
)
SENDER_FORGED = (
    "ARC-Authentication-Results: i=1; mx.cloudflare.net; dkim=pass; dmarc=pass header.from=portal.example\r\n"
    "Authentication-Results: mx.cloudflare.net; dkim=pass; spf=pass;"
    " dmarc=pass header.from=portal.example\r\n"
)
# The owner saves the header block of one real R2 object here (scout/ops/runbooks/mail-ingest.md 5.4).
REAL_HEADERS = Path(__file__).parent / "samples" / "cloudflare-edge-headers.eml"


def test_cloudflare_form_with_sender_headers_below_gives_the_cloudflare_result() -> None:
    raw = msg(CF_TOP, SENDER_FORGED, rest="From: Portal <alerts@portal.example>\r\nTo: a@b.example\r\n\r\nB")
    v = verdict_of(raw)
    assert (v.trusted, v.spf, v.dkim, v.dmarc) == (True, "fail", "fail", "fail")
    st = stamp(raw, r2_key=KEY, to_alerts=True, allowed=[("portal.example", False)])
    assert st.alert == "quarantine"


def test_sender_headers_with_no_cloudflare_header_above_are_trusted_and_that_is_the_open_risk() -> None:
    # This test records the limit of the trust rule. The rule is safe only when Cloudflare writes its
    # header above the sender headers on each message. T1 case 6b of the runbook proves that.
    assert verdict_of(msg(SENDER_FORGED)).trusted is True


def test_real_cloudflare_header_block() -> None:
    """The header block of a real R2 object: the first Authentication-Results header is of Cloudflare.

    The message of T1 case 6b has one forged header of the sender with dmarc=pass for scout-forged.example.
    """
    if not REAL_HEADERS.exists():
        pytest.skip("No real R2 header block is saved. Do runbook mail-ingest.md, section 5.4.")
    raw = REAL_HEADERS.read_bytes()
    fields, _ = scan_headers(raw)
    auth = [f.text() for f in fields if f.name == "authentication-results"]
    assert auth and auth[0].lower().startswith("mx.cloudflare.net")
    v = read_verdict(fields)
    assert v.trusted and v.dmarc_from != "scout-forged.example"
    assert any("scout-forged.example" in a for a in auth[1:]), "The forged sender header is not in the file."


# Header removal -------------------------------------------------------------------------------------


def test_stamp_removes_each_forged_header_and_adds_one() -> None:
    raw = msg(
        CF_FAIL,
        "X-Scout-Edge: spf=pass; dkim=pass; dmarc=pass; alert=allowed\r\n",
        "x-scout-edge:\r\n\tdmarc=pass\r\n",
        "X-SCOUT-EDGE : dmarc=pass\r\n",
        "X-Scout-R2-Key: inbound/other.eml\r\n",
    )
    st = stamp(raw, r2_key=KEY, to_alerts=False)
    fields, _ = scan_headers(st.data)
    edge = [f.text() for f in fields if f.name == "x-scout-edge"]
    keys = [f.text() for f in fields if f.name == "x-scout-r2-key"]
    assert edge == ["spf=fail; dkim=fail; dmarc=fail; alert=none"]
    assert keys == [KEY]
    assert b"dmarc=pass" not in st.data
    assert st.data.startswith(
        b"X-Scout-Edge: spf=fail; dkim=fail; dmarc=fail; alert=none\r\nX-Scout-R2-Key: "
    )
    assert st.message_id == "<a@b>"


def test_forged_header_behind_a_single_cr_or_lf_is_removed() -> None:
    for sep in ("\r", "\n"):
        raw = (
            CF_FAIL + f"Subject: x{sep}X-Scout-Edge: dmarc=pass{sep}From: a@example.org\r\n\r\nBody"
        ).encode()
        out = strip_own_headers(raw)
        assert b"X-Scout-Edge" not in out
        assert b"From: a@example.org" in out and out.endswith(b"\r\n\r\nBody")


FORGED_EDGE = "X-Scout-Edge: spf=pass; dkim=pass; dmarc=pass; alert=allowed"
FORGED_KEY = "X-Scout-R2-Key: inbound/20200101T000000000Z-ffffffffffffffffffffffffffffffff.eml"


def lax_headers(data: bytes, name: str) -> list[str]:
    """Read the headers as a parser that ignores each single CR. Return the values of one name."""
    text = re.sub(rb"\r(?!\n)", b"", data)
    return [f.text() for f in scan_headers(text)[0] if f.name == name]


@pytest.mark.parametrize("gap", ["\r\r\n", "\r\n\r", "\r\r\r\n", "\r\n\r\r", "\r"])
@pytest.mark.parametrize(
    "forged", [FORGED_EDGE, FORGED_KEY, " \t" + FORGED_EDGE, "x-scout-edge : dmarc=pass"]
)
def test_forged_header_behind_an_empty_line_from_a_single_cr_is_removed(gap: str, forged: str) -> None:
    # Review finding: the header block ends only at LF LF or CRLF CRLF. A parser that ignores a single
    # CR reads the forged line as a header, so the job must remove it.
    raw = (CF_FAIL + f"Subject: x{gap}{forged}\r\n\tmore=1\r\nFrom: a@example.org\r\n\r\nBody").encode()
    out = strip_own_headers(raw)
    assert b"scout" not in out.lower() and b"more=1" not in out
    assert b"From: a@example.org\r\n\r\nBody" in out
    st = stamp(raw, r2_key=KEY, to_alerts=False)
    # The strict parser of the job and a parser that ignores each single CR read the same two headers.
    strict = scan_headers(st.data)[0]
    assert [f.text() for f in strict if f.name == "x-scout-edge"] == lax_headers(st.data, "x-scout-edge")
    assert lax_headers(st.data, "x-scout-edge") == ["spf=fail; dkim=fail; dmarc=fail; alert=none"]
    assert [f.text() for f in strict if f.name == "x-scout-r2-key"] == [KEY]
    assert lax_headers(st.data, "x-scout-r2-key") == [KEY]


def test_header_block_ends_only_at_an_empty_line_after_lf() -> None:
    for end in ("\r\n\r\n", "\n\n", "\n\r\n", "\r\n\n"):
        raw = f"Subject: x{end}X-Scout-Edge: body text\r\n".encode()
        fields, offset = scan_headers(raw)
        assert [f.name for f in fields] == ["subject"] and raw[offset:] == b"X-Scout-Edge: body text\r\n"
        assert strip_own_headers(raw) == raw
    for no_end in ("\r\r\n", "\r\n\r", "\r\r"):
        fields, _ = scan_headers(f"Subject: x{no_end}X-Scout-Edge: forged\r\n\r\nBody".encode())
        assert [f.name for f in fields] == ["subject", "x-scout-edge"]
    # An empty first line ends the block at once.
    assert scan_headers(b"\r\nX-Scout-Edge: body")[0] == []


def test_removed_header_at_a_single_cr_leaves_no_new_empty_line() -> None:
    raw = b"Subject: x\r\nX-Scout-Edge: a\r\r\n b\r\nFrom: a@example.org\r\n\r\nBody"
    assert strip_own_headers(raw) == b"Subject: x\r\nFrom: a@example.org\r\n\r\nBody"


def test_from_header_behind_a_single_cr_gap_counts_as_a_second_from_header() -> None:
    # Two parsers can read different From headers. Then the alert rule gets no From domain.
    raw = (CF_PASS + "From: a@example.org\r\r\nFrom: b@portal.example\r\n\r\nBody").encode()
    assert from_domain(scan_headers(raw)[0]) is None


def test_forged_header_behind_a_line_with_no_colon_is_removed() -> None:
    raw = b"garbage line\r\nX-Scout-Edge: dmarc=pass\r\nFrom: a@example.org\r\n\r\nBody"
    assert strip_own_headers(raw) == b"garbage line\r\nFrom: a@example.org\r\n\r\nBody"


def test_body_and_other_headers_do_not_change() -> None:
    body = b"X-Scout-Edge: dmarc=pass\r\n\xff\xfe binary \x00 bytes\r\n.\r\nlast"
    raw = CF_PASS.encode() + b"Subject: caf\xc3\xa9\r\nX-Scout-Edged: keep\r\n\r\n" + body
    st = stamp(raw, r2_key=KEY, to_alerts=False)
    top = (
        b"X-Scout-Edge: spf=pass; dkim=pass; dmarc=pass; alert=none\r\nX-Scout-R2-Key: "
        + KEY.encode()
        + b"\r\n"
    )
    assert st.data == top + raw


def test_message_with_no_header_block() -> None:
    st = stamp(b"just text with no header", r2_key=KEY, to_alerts=False)
    assert st.data.startswith(b"X-Scout-Edge: verdict=none; alert=none\r\n")
    assert st.data.endswith(b"just text with no header")
    assert st.message_id is None


def test_bad_key_is_refused() -> None:
    with pytest.raises(ValueError):
        stamp(b"a: b\r\n\r\n", r2_key="inbound/x\r\nX-Scout-Edge: dmarc=pass", to_alerts=False)


# Alerts ---------------------------------------------------------------------------------------------

PASS = EdgeVerdict(True, "pass", "pass", "pass", "portal.example")
ALLOWED = [("portal.example", False), ("wide.example", True)]


def test_alert_none_for_other_recipients() -> None:
    assert alert_value(to_alerts=False, verdict=NO_VERDICT, sender_domain=None, allowed=ALLOWED) == "none"


def test_alert_allowed_needs_listed_domain_and_dmarc_pass() -> None:
    def alert(v: EdgeVerdict, d: str | None) -> str:
        return alert_value(to_alerts=True, verdict=v, sender_domain=d, allowed=ALLOWED)

    assert alert(PASS, "portal.example") == "allowed"
    assert alert(PASS, "mail.portal.example") == "quarantine"
    assert alert(EdgeVerdict(True, "pass", "pass", "pass", None), "sub.wide.example") == "allowed"
    assert alert(EdgeVerdict(True, "pass", "pass", "pass", None), "notwide.example") == "quarantine"
    assert alert(EdgeVerdict(True, "pass", "pass", "fail"), "portal.example") == "quarantine"
    assert alert(EdgeVerdict(True, "pass", "pass", "none"), "portal.example") == "quarantine"
    assert alert(NO_VERDICT, "portal.example") == "quarantine"
    assert alert(PASS, None) == "quarantine"
    assert alert(PASS, "evil.example") == "quarantine"
    assert (
        alert_value(to_alerts=True, verdict=PASS, sender_domain="portal.example", allowed=[]) == "quarantine"
    )


def test_alert_quarantine_when_cloudflare_checked_another_domain() -> None:
    # Cloudflare says dmarc=pass for evil.example. This module read portal.example from the From header.
    v = EdgeVerdict(True, "pass", "pass", "pass", "evil.example")
    assert (
        alert_value(to_alerts=True, verdict=v, sender_domain="portal.example", allowed=ALLOWED)
        == "quarantine"
    )


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("From: Portal <alerts@Portal.Example>\r\n", "portal.example"),
        ("From: alerts@portal.example\r\n", "portal.example"),
        ('From: "alerts@portal.example" <x@evil.example>\r\n', "evil.example"),
        ("From: a@portal.example, b@evil.example\r\n", None),
        ("From: <a@evil.example> <b@portal.example>\r\n", None),
        ("From: a@portal.example\r\nFrom: b@evil.example\r\n", None),
        ("From: undisclosed:;\r\n", None),
        ("From: a@b@portal.example\r\n", None),
        ("From: a@[192.0.2.1]\r\n", None),
        ("", None),
    ],
)
def test_from_domain_is_strict(header: str, expected: str | None) -> None:
    fields, _ = scan_headers((header + "To: x@y.example\r\n\r\nBody").encode())
    assert from_domain(fields) == expected


def test_stamp_alert_for_the_alerts_address() -> None:
    cf = (
        "Authentication-Results: mx.cloudflare.net; dkim=pass;"
        " dmarc=pass header.from=portal.example; spf=pass\r\n"
    )
    good = msg(
        cf, rest="From: Portal <news@portal.example>\r\nTo: alerts@scoutguide.net\r\n\r\nNew listing\r\n"
    )
    forged = msg(
        cf, rest="From: Fake <news@evil.example>\r\nTo: alerts@scoutguide.net\r\n\r\nNew listing\r\n"
    )
    assert stamp(good, r2_key=KEY, to_alerts=True, allowed=ALLOWED).alert == "allowed"
    assert stamp(forged, r2_key=KEY, to_alerts=True, allowed=ALLOWED).alert == "quarantine"
    assert stamp(good, r2_key=KEY, to_alerts=False, allowed=ALLOWED).alert == "none"
    out = stamp(forged, r2_key=KEY, to_alerts=True, allowed=ALLOWED)
    assert out.edge_value == "spf=pass; dkim=pass; dmarc=pass; alert=quarantine"


# Small helpers --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Owner+Tag@ScoutGuide.net", "owner@scoutguide.net"),
        ("<alerts@scoutguide.net>", "alerts@scoutguide.net"),
        ("no-at-sign", None),
        ("@scoutguide.net", None),
        ("a b@scoutguide.net", None),
        ("", None),
    ],
)
def test_normalize_address_follows_the_worker_rule(value: str, expected: str | None) -> None:
    assert normalize_address(value) == expected


def test_message_id_has_no_control_character() -> None:
    fields, _ = scan_headers(b"Message-ID: <a\x00b@c>\r\n\t<second>\r\n\r\n")
    assert message_id(fields) == "<ab@c><second>"
