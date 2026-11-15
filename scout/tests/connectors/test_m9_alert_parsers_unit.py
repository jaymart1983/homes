"""Unit tests of the alert mail parsers (work package M9, design subsystem-mail.md section 13, row M9).

The messages are synthetic (tests/mail/alert_samples.py). The check "95 percent or more of the listings
give an address and a price" runs here on that synthetic set. The owner runs the same count on the real
saved messages with: python -m scout.connectors.alert_mail_parsers eval <directory>.
"""

from __future__ import annotations

import ast
from decimal import Decimal
from pathlib import Path

import pytest

from scout.connectors import alert_mail_parsers as p
from scout.connectors.alert_mail_parsers import AlertMessage, parse_alert
from tests.mail import alert_samples as s

PORTALS = ("redfin", "zillow", "realtor")


def _msg(sample: s.Sample) -> AlertMessage:
    return AlertMessage(from_domain=sample.sender.split("@")[1], subject=sample.subject, html=sample.html)


@pytest.mark.parametrize("portal", PORTALS)
def test_95_percent_or_more_of_the_listings_give_an_address_and_a_price(portal: str) -> None:
    samples = s.corpus(portal)
    assert len(samples) == 20
    expected = good = 0
    for sample in samples:
        result = parse_alert(_msg(sample))
        assert result.portal == portal
        assert result.fail_reason is None, sample.subject
        assert len(result.items) == len(sample.homes)
        for item, home in zip(result.items, sample.homes, strict=True):
            expected += 1
            if item.street and item.price is not None:
                good += 1
            assert item.price == home.price
            assert item.postal_code == home.zip
            assert item.city == home.city
            assert item.state == home.state
            assert item.street.startswith(home.street)
            assert item.beds == home.beds
            assert item.baths == Decimal(str(home.baths))
            assert item.sqft == home.sqft
            assert item.parse_status == "parsed"
    assert good / expected >= 0.95


@pytest.mark.parametrize("portal", PORTALS)
def test_the_property_id_comes_from_the_link_of_the_same_card(portal: str) -> None:
    for sample in s.corpus(portal):
        result = parse_alert(_msg(sample))
        for item, home in zip(result.items, sample.homes, strict=True):
            assert item.external_scheme == portal
            want = "M" + home.ext.replace("-", "") if portal == "realtor" else home.ext
            assert item.external_id == want


@pytest.mark.parametrize("portal", PORTALS)
def test_the_event_type_comes_from_the_card_label(portal: str) -> None:
    for sample in s.corpus(portal, 6):
        result = parse_alert(_msg(sample))
        assert {i.event_type for i in result.items} == {s.EVENT_OF_LABEL[sample.label]}


def test_a_price_cut_amount_is_not_the_price() -> None:
    home = s.home(4, "zillow")
    result = parse_alert(
        AlertMessage(
            "mail.zillow.com", "A home you saved", s.zillow_html([home, s.home(5, "zillow")], "Price Drop")
        )
    )
    assert [i.price for i in result.items] == [home.price, s.home(5, "zillow").price]
    assert result.items[0].event_type == "price_change"


def test_an_unknown_layout_gives_a_failure_and_no_item() -> None:
    result = parse_alert(AlertMessage("redfin.com", "Your market report", s.UNKNOWN_LAYOUT_HTML))
    assert result.items == ()
    assert result.fail_reason == "no_listing_found"
    assert result.portal == "redfin"


def test_an_unknown_sender_domain_has_no_parser() -> None:
    sample = s.sample("redfin", 1)
    result = parse_alert(AlertMessage("portal.example", sample.subject, sample.html))
    assert (result.portal, result.items, result.fail_reason) == (None, (), "no_parser")
    # A domain that only ends with the same letters is not the portal.
    assert parse_alert(AlertMessage("notredfin.com", "x", sample.html)).fail_reason == "no_parser"


def test_a_message_with_no_body_fails() -> None:
    assert parse_alert(AlertMessage("zillow.com", "x", None, None)).fail_reason == "no_body"
    assert parse_alert(AlertMessage("zillow.com", "x", "   ", "")).fail_reason == "no_body"


def test_a_listing_with_no_price_is_partial() -> None:
    html = "<div><a href='https://x.invalid/a'>12 W Maple Ave, Lehi, UT 84043</a></div><div>3 bd</div>"
    result = parse_alert(AlertMessage("zillow.com", "New listing", html))
    assert len(result.items) == 1
    item = result.items[0]
    assert (item.parse_status, item.price, item.external_id) == ("partial", None, None)
    assert item.address_text == "12 W Maple Ave, Lehi, UT 84043"


def test_hidden_text_script_and_style_are_not_read() -> None:
    html = (
        "<style>.a{content:'9 Fake St, Lehi, UT 84043'}</style>"
        "<script>var a = '8 Fake St, Lehi, UT 84043 $400,000';</script>"
        "<div style='display: none'>$100,000 7 Fake St, Lehi, UT 84043</div>"
        "<div>$450,000</div><div>3 bd 2 ba</div><div>12 W Maple Ave, Lehi, UT 84043</div>"
    )
    result = parse_alert(AlertMessage("zillow.com", "New listing", html))
    assert [(i.street, i.price) for i in result.items] == [("12 W Maple Ave", 450000)]


def test_the_plain_text_part_is_the_fallback() -> None:
    text = (
        "New Listing\n$450,000\n3 Beds 2 Baths 1,500 Sq. Ft.\n12 W Maple Ave, Lehi, UT 84043\n"
        "https://click.portal.invalid/r?u=https%3A%2F%2Fwww.redfin.com%2FUT%2FLehi%2Fhome%2F12345678\n"
    )
    result = parse_alert(AlertMessage("redfin.com", "New home", None, text))
    assert len(result.items) == 1
    item = result.items[0]
    assert (item.price, item.beds, item.sqft, item.external_id) == (450000, 3, 1500, "12345678")
    assert item.event_type == "new_listing"


def test_the_same_home_two_times_gives_one_item() -> None:
    html = (
        "<div>12 W Maple Ave, Lehi, UT 84043</div>"
        "<div>$450,000</div><div>3 bed 2 bath</div>"
        "<div><a href='https://x.invalid/'>12 W Maple Ave, Lehi, UT 84043</a></div>"
    )
    result = parse_alert(AlertMessage("realtor.com", "New listing", html))
    assert [(i.street, i.price) for i in result.items] == [("12 W Maple Ave", 450000)]


def test_two_ids_in_one_link_line_give_no_id() -> None:
    html = (
        "<div>$450,000</div><div><a href='https://www.redfin.com/UT/Lehi/a/home/111111'>12 W Maple Ave, "
        "Lehi, UT 84043</a> <a href='https://www.redfin.com/UT/Lehi/b/home/222222'>more</a></div>"
    )
    item = parse_alert(AlertMessage("redfin.com", "New", html)).items[0]
    assert (item.external_scheme, item.external_id) == (None, None)


def test_prices_with_a_letter_and_bad_prices() -> None:
    assert p.find_price("$1.2M") == 1200000
    assert p.find_price("$525K") == 525000
    assert p.find_price("$525,000") == 525000
    assert p.find_price("Est. $2,950/mo") is None
    assert p.find_price("Price cut: $10,000") is None
    assert p.find_price("$5") is None
    assert p.find_price("no price") is None


def test_the_text_of_an_item_has_no_control_character_and_a_length_limit() -> None:
    html = "<div>$450,000</div><div>12 W Maple​ Ave" + " Long" * 3 + ", Lehi, UT 84043</div>"
    item = parse_alert(AlertMessage("zillow.com", "New", html)).items[0]
    assert len(item.address_text) <= 200
    assert all(ch.isprintable() for ch in item.address_text)


def test_a_very_large_message_stops_at_the_item_limit() -> None:
    homes = [s.home(i, "zillow") for i in range(p.MAX_ITEMS + 40)]
    result = parse_alert(AlertMessage("zillow.com", "Many", s.zillow_html(homes)))
    assert len(result.items) <= p.MAX_ITEMS


def test_message_from_eml_reads_the_sender_and_the_html_part() -> None:
    sample = s.sample("realtor", 2)
    msg = p.message_from_eml(s.to_eml(sample))
    assert msg.from_domain == "notifications.realtor.com"
    assert msg.subject == sample.subject
    result = parse_alert(msg)
    assert len(result.items) == len(sample.homes)


def test_eval_counts_a_directory_of_saved_messages(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for portal in PORTALS:
        for n, sample in enumerate(s.corpus(portal)):
            (tmp_path / f"{portal}-{n}.eml").write_bytes(s.to_eml(sample))
    assert p.main(["eval", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    for portal in PORTALS:
        assert f"{portal}: 20 messages" in out
    assert "PASS" in out and "FAIL" not in out
    # The output holds counts only. It holds no address of a message.
    assert "Maple" not in out
    # One unknown layout for a portal with few messages makes the check fail.
    (tmp_path / "bad.eml").write_bytes(
        s.to_eml(s.Sample("redfin", s.SENDERS["redfin"], "Report", s.UNKNOWN_LAYOUT_HTML, (), "x"))
    )
    assert p.main(["eval", str(tmp_path), "--min-messages", "25"]) == 1


def test_the_parser_modules_import_no_network_library() -> None:
    """The parser and the connector cannot open a link of a message: they import no client library."""
    banned = {"socket", "ssl", "http", "urllib.request", "httpx", "requests", "aiohttp", "smtplib", "ftplib"}
    root = Path(p.__file__).parent
    for name in ("alert_mail_parsers.py", "alert_mail.py"):
        tree = ast.parse((root / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            for mod in names:
                assert mod not in banned and mod.split(".")[0] not in banned - {"urllib.request"}, (name, mod)
