"""Z-02 unit tests: the portal links and the Zillow subtype of the listing API.

OWNER-DECISIONS.md, "Open in Zillow or Redfin". The two link forms:
- Redfin: https://www.redfin.com + the stored Redfin path.
- Zillow: https://www.zillow.com/homedetails/<zpid>_zpid/, built from the zpid.
No test opens a connection.
"""

from __future__ import annotations

import pytest

from scout.api.listings import portal_links, zillow_subtype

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
