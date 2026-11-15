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
    html = "<div>3 bd</div><div><a href='https://x.invalid/a'>12 W Maple Ave, Lehi, UT 84043</a></div>"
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


def _report(html: str = s.UNKNOWN_LAYOUT_HTML) -> bytes:
    return s.to_eml(s.Sample("redfin", s.SENDERS["redfin"], "Report", html, (), "x"))


def test_eval_fails_when_19_of_20_messages_give_no_listing(tmp_path: Path) -> None:
    """The share of the found listings is 100 percent here. The missed messages must make the line FAIL."""
    (tmp_path / "a-00.eml").write_bytes(s.to_eml(s.sample("redfin", 0)))
    for n in range(1, 20):
        (tmp_path / f"a-{n:02d}.eml").write_bytes(_report())
    ok, lines = p.evaluate(tmp_path, min_messages=20)
    assert ok is False
    (line,) = [x for x in lines if x.startswith("redfin:")]
    assert "20 messages, 19 with no listing, 1 listings, 1 with address and price (100.0%)" in line
    assert line.endswith("FAIL")
    assert "  a-01.eml: redfin, 0 listings, 0 with a price (FAIL: no_listing_found)" in lines


def test_eval_fails_for_one_message_with_no_listing_in_a_full_set(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for portal in PORTALS:
        for n, sample in enumerate(s.corpus(portal)):
            (tmp_path / f"{portal}-{n:02d}.eml").write_bytes(s.to_eml(sample))
    (tmp_path / "report.eml").write_bytes(_report())
    assert p.main(["eval", str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert "redfin: 21 messages, 1 with no listing" in out
    # The owner names the file as a message that is not a listing alert. Then the check passes.
    assert p.main(["eval", str(tmp_path), "--no-listing", "report.eml"]) == 0
    out = capsys.readouterr().out
    assert "redfin: 20 messages, 0 with no listing" in out and "1 not a listing alert PASS" in out
    assert "  report.eml: redfin, 0 listings, 0 with a price (not a listing alert)" in out
    # The report gives the listing count of each file.
    sample = s.sample("zillow", 3)
    assert f"  zillow-03.eml: zillow, {len(sample.homes)} listings, {len(sample.homes)} with a price" in out
    assert "Maple" not in out


def test_eval_fails_when_a_no_listing_file_has_a_listing_or_does_not_exist(tmp_path: Path) -> None:
    (tmp_path / "a.eml").write_bytes(s.to_eml(s.sample("redfin", 0)))
    for portal in ("zillow", "realtor"):
        (tmp_path / f"{portal}.eml").write_bytes(s.to_eml(s.sample(portal, 0)))
    assert p.evaluate(tmp_path, min_messages=1)[0] is True
    ok, lines = p.evaluate(tmp_path, min_messages=0, no_listing=["a.eml"])
    assert ok is False
    assert [x.endswith("FAIL") for x in lines[:3]] == [True, False, False]
    assert any("a.eml" in x and "the parser found a listing" in x for x in lines)
    ok, lines = p.evaluate(tmp_path, min_messages=1, no_listing=["other.eml"])
    assert ok is False
    assert any(x.startswith("FAIL: --no-listing names other.eml") for x in lines)


# The footer of a message ---------------------------------------------------------------------------


@pytest.mark.parametrize("portal", PORTALS)
@pytest.mark.parametrize("footer_first", [False, True])
@pytest.mark.parametrize("known", [True, False])
def test_the_company_address_in_the_footer_is_not_a_listing(
    portal: str, footer_first: bool, known: bool
) -> None:
    footer = s.FOOTERS[portal] if known else s.UNKNOWN_FOOTER
    for count in (1, 3):
        homes = [s.home(n, portal) for n in range(count)]
        html = s.BUILDERS[portal](homes, "New Listing", footer, footer_first)
        assert "Seattle" in html or "Westlake" in html or "Denver" in html
        result = parse_alert(AlertMessage(s.SENDERS[portal].split("@")[1], "New Listing", html))
        assert [(i.street, i.price) for i in result.items] == [(h.street, h.price) for h in homes]
        assert all(i.parse_status == "parsed" for i in result.items)


def test_the_redfin_footer_from_the_review_gives_one_item() -> None:
    html = (
        "<div>$450,000</div><div>3 Beds 2 Baths</div>"
        "<div><a href='https://www.redfin.com/UT/Lehi/a/home/12345678'>12 W Maple Ave, Lehi, UT 84043</a>"
        "</div><div><a href='https://www.redfin.com/UT/Lehi/a/home/12345678'>View home</a></div>"
        "<div>Redfin, 1099 Stewart St, Suite 600, Seattle, WA 98101</div>"
    )
    result = parse_alert(AlertMessage("redfin.com", "New", html))
    assert [(i.street, i.external_id) for i in result.items] == [("12 W Maple Ave", "12345678")]


@pytest.mark.parametrize("portal", PORTALS)
def test_a_message_with_only_a_company_footer_has_no_listing(portal: str) -> None:
    """The price of a market report is in the lines before the footer. It is not the price of a home."""
    body = "<h1>Market report</h1><p>Median price in your area: $512,000.</p><p>3 beds 2 baths 1,500 sqft</p>"
    html = s._wrap("Report", body + f"<p>{s.FOOTERS[portal]}</p><p>$498,000 last month</p>")
    result = parse_alert(AlertMessage(s.SENDERS[portal].split("@")[1], "Report", html))
    assert (result.items, result.fail_reason) == ((), "no_listing_found")


def test_a_realtor_footer_does_not_take_the_fields_after_it() -> None:
    home = s.home(1, "realtor")
    html = (
        f"<p>{s.FOOTERS['realtor']}</p><p>$498,000</p>"
        f"<p>{home.street}<br>{home.city}, {home.state} {home.zip}</p><p>${home.price:,}</p>"
    )
    result = parse_alert(AlertMessage("realtor.com", "New", html))
    assert [(i.street, i.price) for i in result.items] == [(home.street, home.price)]


def test_an_address_with_no_listing_signal_is_not_a_listing() -> None:
    plain = "<div>Our office: 12 W Maple Ave, Lehi, UT 84043</div>"
    assert parse_alert(AlertMessage("zillow.com", "x", plain)).fail_reason == "no_listing_found"
    # A property ID in the link of the address is a listing signal.
    linked = (
        "<div><a href='https://www.zillow.com/homedetails/a/12345678_zpid/'>12 W Maple Ave, Lehi, UT 84043"
        "</a></div>"
    )
    (item,) = parse_alert(AlertMessage("zillow.com", "x", linked)).items
    assert (item.parse_status, item.external_id) == ("partial", "12345678")
    # A property ID in a link of a line near the address is no signal: it can be the link of the home before.
    near = (
        "<div>$450,000</div><div>12 W Maple Ave, Lehi, UT 84043</div>"
        "<div><a href='https://www.zillow.com/homedetails/a/12345678_zpid/'>View</a></div>"
        "<div>Office: 500 Corporate Pkwy, Denver, CO 80202</div>"
    )
    assert [i.street for i in parse_alert(AlertMessage("zillow.com", "x", near)).items] == ["12 W Maple Ave"]


def test_an_unsubscribe_link_before_the_first_listing_does_not_stop_the_parser() -> None:
    html = (
        "<div><a href='https://click.portal.invalid/u'>Unsubscribe</a> | View in browser</div>"
        "<div>$450,000</div><div>3 bd 2 ba</div><div>12 W Maple Ave, Lehi, UT 84043</div>"
        "<div>$350,000</div><div>2 bd 1 ba</div><div>14 W Maple Ave, Lehi, UT 84043</div>"
        "<div>Unsubscribe</div><div>$250,000</div><div>16 W Maple Ave, Lehi, UT 84043</div>"
    )
    result = parse_alert(AlertMessage("zillow.com", "New", html))
    assert [(i.street, i.price) for i in result.items] == [
        ("12 W Maple Ave", 450000),
        ("14 W Maple Ave", 350000),
    ]


# Digits ---------------------------------------------------------------------------------------------


def test_only_ascii_digits_are_numbers() -> None:
    arabic_zip = "٨٤١٠٦"
    assert arabic_zip.isdigit() and not arabic_zip.isascii()
    html = (
        f"<div>$450,000</div><div>3 bd 2 ba</div><div>12 W Maple Ave, Salt Lake City, UT {arabic_zip}</div>"
    )
    result = parse_alert(AlertMessage("zillow.com", "New", html))
    assert (result.items, result.fail_reason) == ((), "no_listing_found")
    assert p.find_price("$٤٥٠,٠٠٠") is None
    assert p.find_price("$٤٥٠٠٠٠") is None
    assert p.find_beds("٣ beds") is None
    assert p.find_baths("٢ baths") is None
    assert p.find_sqft("١٥٠٠ sqft") is None
    html = "<div>$450,000</div><div>١٢ W Maple Ave, Lehi, UT 84043</div>"
    assert parse_alert(AlertMessage("zillow.com", "New", html)).items == ()
    line = p.Line("x", ("https://www.redfin.com/UT/Lehi/a/home/١٢٣٤٥٦٧٨",))
    assert p.REDFIN.link_ids(line) == set()
    for parser in p.PARSERS:
        for item in parser.footer_addresses:
            assert all(part.isascii() and part.isdigit() for part in item)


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
