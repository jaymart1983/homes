"""Z-02 unit tests: the portal links and the Zillow subtype of the listing API.

OWNER-DECISIONS.md, "Open in Zillow or Redfin". The two link forms:
- Redfin: https://www.redfin.com + the stored Redfin path.
- Zillow: https://www.zillow.com/homedetails/<zpid>_zpid/, built from the zpid.
  With no zpid: https://www.zillow.com/homes/<address slug>_rb/, built from the address (2026-11-20).
No test opens a connection.
"""

from __future__ import annotations

import pytest

from scout.api.listings import ZILLOW_SLUG_RE, portal_links, zillow_address_url, zillow_subtype

REDFIN_PATH = "/UT/Salt-Lake-City/1-Test-St-84101/home/91000001"


def _zillow(zpid: object, subtype: str | None = "agent", path: str | None = None) -> dict:
    return {"scheme": "zillow", "external_id": zpid, "portal_path": path, "subtype": subtype}


def _redfin(path: object, external_id: str = "91000001") -> dict:
    return {"scheme": "redfin", "external_id": external_id, "portal_path": path, "subtype": None}


def test_the_two_link_forms() -> None:
    links = portal_links([_redfin(REDFIN_PATH), _zillow("12345678")])
    assert links == [
        {"scheme": "redfin", "label": "Redfin", "url": "https://www.redfin.com" + REDFIN_PATH},
        {
            "scheme": "zillow",
            "label": "Zillow",
            "url": "https://www.zillow.com/homedetails/12345678_zpid/",
        },
    ]


def test_the_zillow_link_comes_from_the_zpid_and_not_from_the_stored_path() -> None:
    hostile = _zillow("12345678", path="/homes/for_sale/?q=x")
    assert portal_links([hostile])[0]["url"] == "https://www.zillow.com/homedetails/12345678_zpid/"
    no_path = _zillow("5", path=None)
    assert portal_links([no_path])[0]["url"] == "https://www.zillow.com/homedetails/5_zpid/"


@pytest.mark.parametrize(
    "zpid",
    [
        "",
        "0x1F",
        "12a",
        "-12",
        "1234567890123",
        "12 ",
        "12\n",
        "١٢٣",
        "12/../..",
        "12_zpid/?x=1",
        None,
        12345678,
    ],
)
def test_a_zpid_that_is_not_1_to_12_ascii_digits_gives_no_link(zpid: object) -> None:
    assert portal_links([_zillow(zpid)]) == []
    assert zillow_subtype([_zillow(zpid, "fsbo")]) is None


@pytest.mark.parametrize(
    "path",
    [
        None,
        "",
        "UT/x/home/1",
        "//evil.example.org/x",
        "/UT/x/home/1?utm=1",
        "/UT/x/home/1#photos",
        "/UT/x y/home/1",
        "/UT/x\\home/1",
        "/UT/x/home/1\n",
        "/" + "a" * 401,
        42,
    ],
)
def test_a_redfin_path_that_is_not_a_plain_path_gives_no_link(path: object) -> None:
    assert portal_links([_redfin(path)]) == []


def test_only_the_first_zillow_row_gives_a_link_and_the_subtype() -> None:
    # The SQL of the route sorts the rows: the active Zillow row first, then the newest one.
    rows = [_zillow("222", "fsbo"), _zillow("111", "auction")]
    links = portal_links(rows)
    assert [link["url"] for link in links] == ["https://www.zillow.com/homedetails/222_zpid/"]
    assert zillow_subtype(rows) == "fsbo"
    # A row with a bad zpid is skipped. The link and the subtype come from the same row.
    rows = [_zillow("bad", "fsbo"), _zillow("111", "auction")]
    assert portal_links(rows)[0]["url"] == "https://www.zillow.com/homedetails/111_zpid/"
    assert zillow_subtype(rows) == "auction"


@pytest.mark.parametrize(
    "subtype", ["agent", "fsbo", "auction", "bank_owned", "new_construction", "builder_plan"]
)
def test_each_known_subtype_goes_to_the_response(subtype: str) -> None:
    assert zillow_subtype([_redfin(REDFIN_PATH), _zillow("1", subtype)]) == subtype


def test_no_zillow_row_or_an_unknown_subtype_gives_none() -> None:
    assert zillow_subtype([]) is None
    assert zillow_subtype([_redfin(REDFIN_PATH)]) is None
    assert zillow_subtype([_zillow("1", None)]) is None
    assert zillow_subtype([_zillow("1", "<b>fsbo</b>")]) is None
    # A Redfin row never gives a Zillow subtype.
    assert zillow_subtype([{**_redfin(REDFIN_PATH), "subtype": "fsbo"}]) is None


def test_each_other_scheme_keeps_its_rule() -> None:
    rows = [
        {"scheme": "mls", "external_id": "WFR:1", "portal_path": "/x"},
        {"scheme": "realtor", "external_id": "r1", "portal_path": "/realestateandhomes-detail/M1"},
        {"scheme": "homes", "external_id": "h1", "portal_path": "/property/1"},
    ]
    assert portal_links(rows) == [
        {
            "scheme": "realtor",
            "label": "Realtor.com",
            "url": "https://www.realtor.com/realestateandhomes-detail/M1",
        }
    ]


# Zillow address link of a listing with no zpid (2026-11-20) --------------------------------------------

ADDRESS = {
    "address_line": "11289 S Aqua St",
    "unit": None,
    "city": "South Jordan",
    "state": "UT",
    "postal_code": "84009",
}
ADDRESS_URL = "https://www.zillow.com/homes/11289-S-Aqua-St,-South-Jordan,-UT-84009_rb/"


def test_a_listing_with_no_zpid_gets_the_zillow_address_link() -> None:
    assert zillow_address_url(ADDRESS) == ADDRESS_URL
    links = portal_links([_redfin(REDFIN_PATH)], ADDRESS)
    assert links == [
        {"scheme": "redfin", "label": "Redfin", "url": "https://www.redfin.com" + REDFIN_PATH},
        {"scheme": "zillow", "label": "Zillow", "url": ADDRESS_URL},
    ]
    # The address link has no Zillow subtype.
    assert zillow_subtype([_redfin(REDFIN_PATH)]) is None
    # A row with a bad zpid gives no zpid link. The address link stands in for it.
    assert portal_links([_zillow("bad")], ADDRESS) == [
        {"scheme": "zillow", "label": "Zillow", "url": ADDRESS_URL}
    ]


def test_the_zpid_link_wins_over_the_address_link() -> None:
    links = portal_links([_redfin(REDFIN_PATH), _zillow("12345678")], ADDRESS)
    assert [link["url"] for link in links if link["scheme"] == "zillow"] == [
        "https://www.zillow.com/homedetails/12345678_zpid/"
    ]


@pytest.mark.parametrize(
    ("address", "url"),
    [
        # The unit goes after the street.
        (
            {**ADDRESS, "address_line": "100 W Test St", "unit": "5"},
            "https://www.zillow.com/homes/100-W-Test-St-Unit-5,-South-Jordan,-UT-84009_rb/",
        ),
        # A unit that is already in the street line is not added again. "#" and "." are dropped.
        (
            {**ADDRESS, "address_line": "100 W. Test St #5", "unit": "5"},
            "https://www.zillow.com/homes/100-W-Test-St-5,-South-Jordan,-UT-84009_rb/",
        ),
        # A ZIP+4 code gives the first 5 digits.
        ({**ADDRESS, "postal_code": "84009-1234"}, ADDRESS_URL),
        # Spaces at the ends and double spaces give one "-".
        ({**ADDRESS, "address_line": "  11289  S Aqua St ", "city": " South  Jordan"}, ADDRESS_URL),
        # Other characters are dropped: no "/", no "?", no "#", no "%", no "." and no non-ASCII letter.
        (
            {**ADDRESS, "address_line": "12 O'Brien Ave/../?x=1#top", "city": "Sandy%2F"},
            "https://www.zillow.com/homes/12-O-Brien-Ave-x-1-top,-Sandy-2F,-UT-84009_rb/",
        ),
        # No city: the street and the state with the ZIP code.
        ({**ADDRESS, "city": None}, "https://www.zillow.com/homes/11289-S-Aqua-St,-UT-84009_rb/"),
        # No ZIP code: the state only.
        (
            {**ADDRESS, "postal_code": None},
            "https://www.zillow.com/homes/11289-S-Aqua-St,-South-Jordan,-UT_rb/",
        ),
    ],
)
def test_the_address_slug(address: dict, url: str) -> None:
    assert zillow_address_url(address) == url


@pytest.mark.parametrize(
    "address",
    [
        None,
        {},
        # No house number: no link (for example a builder lot).
        {**ADDRESS, "address_line": "Lot 7 Test Subdivision"},
        {**ADDRESS, "address_line": None},
        {**ADDRESS, "address_line": "#/?."},
        # Only the street: no second part.
        {"address_line": "11289 S Aqua St", "city": None, "state": None, "postal_code": None},
        # A value that is not a text.
        {**ADDRESS, "address_line": 11289},
        # Too long.
        {**ADDRESS, "address_line": "1 " + "A" * 300},
    ],
)
def test_an_address_that_gives_no_slug_gives_no_zillow_link(address: dict | None) -> None:
    assert zillow_address_url(address) is None
    assert portal_links([], address) == []


def test_each_address_link_has_the_strict_form() -> None:
    for address in (ADDRESS, {**ADDRESS, "address_line": "9 Ünïcode Wäy", "unit": "B-2"}):
        url = zillow_address_url(address)
        assert url is not None
        slug = url.removeprefix("https://www.zillow.com/homes/").removesuffix("_rb/")
        assert ZILLOW_SLUG_RE.fullmatch(slug)
        assert not set(slug) - set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-,")
