"""Synthetic Zillow rows and pages for the Z-01 tests.

The structure follows the raw files of the first pull (searchResults[].property of /search/byaddress).
Each value is synthetic: test streets, test zpids in the 9000000xx range and made-up prices.
No value comes from a real listing. Photo hosts use the .invalid top-level domain.
"""

from __future__ import annotations

import copy
from datetime import UTC, datetime
from typing import Any

# A point in Salt Lake County (downtown Salt Lake City). The test area polygon contains it.
SLC_LAT, SLC_LON = 40.7600, -111.8900
# 1 m in degrees of latitude.
M_LAT = 1 / 111_320


def ms(year: int, month: int, day: int) -> int:
    return int(datetime(year, month, day, 12, tzinfo=UTC).timestamp() * 1000)


def make_property(
    zpid: int,
    street: str = "100 W Test St",
    *,
    zipcode: str = "84101",
    lat: float | None = SLC_LAT,
    lon: float | None = SLC_LON,
    price: int = 500_000,
    marketing: str = "active",
    listing_status: str = "forSale",
    sub: dict[str, bool] | None = None,
    nc_type: str | None = None,
    changed: int | None = None,
    listed: int | None = None,
    photos: int = 3,
    **extra: Any,
) -> dict[str, Any]:
    """Return one synthetic Zillow row in the raw structure."""
    prop: dict[str, Any] = {
        "zpid": zpid,
        "address": {"streetAddress": street, "zipcode": zipcode, "city": "Test City", "state": "UT"},
        "media": {
            "propertyPhotoLinks": {
                "mediumSizeLink": f"https://photos.example.invalid/fp/{zpid}-m.jpg",
                "highResolutionLink": f"https://photos.example.invalid/fp/{zpid}-h.jpg",
            },
            "allPropertyPhotos": {
                "medium": [f"https://photos.example.invalid/fp/{zpid}-{i}-m.jpg" for i in range(photos)],
                "highResolution": [
                    f"https://photos.example.invalid/fp/{zpid}-{i}-h.jpg" for i in range(photos)
                ],
            },
            "hasVideos": False,
        },
        "isFeatured": False,
        "isShowcaseListing": False,
        "currency": "usd",
        "country": "usa",
        "listingDateTimeOnZillow": listed if listed is not None else ms(2026, 10, 1),
        "isUnmappable": lat is None,
        "listCardRecommendation": {
            "flexFieldRecommendations": [{"displayString": "x", "flexFieldType": "x"}]
        },
        "bathrooms": 2.5,
        "bedrooms": 4,
        "livingArea": 2800,
        "yearBuilt": 2004,
        "propertyType": "singleFamily",
        "lotSizeWithUnit": {"lotSize": 0.25, "lotSizeUnit": "acres"},
        "listing": {
            "listingStatus": listing_status,
            "marketingStatus": marketing,
            "palsId": "test",
            "listingSubType": sub if sub is not None else {"isFSBA": True},
        },
        "daysOnZillow": 12,
        "isPreforeclosureAuction": False,
        "price": {"value": price, "pricePerSquareFoot": 178},
        "estimates": {"zestimate": price},
        "hdpView": {"listingStatus": listing_status, "price": price, "hdpUrl": "/homes/test.htm"},
        "personalizedResult": {"isViewed": False},
        "propertyDisplayRules": {
            "canShowAddress": True,
            "agent": {},
            "mls": {"brokerName": "Test Realty"},
            "builder": {},
            "soldByOffice": {},
            "listingCategory": "category1",
            "providerLogo": "https://photos.example.invalid/logo/test.png",
        },
    }
    if lat is not None and lon is not None:
        prop["location"] = {"latitude": lat, "longitude": lon}
    if changed is not None:
        prop["price"]["changedDate"] = changed
        prop["price"]["priceChange"] = -10_000
    if nc_type is not None:
        prop["newConstruction"] = {"isPremierBuilder": False, "newConstructionType": nc_type}
        prop["propertyDisplayRules"]["builder"] = {"name": "Test Builder"}
    prop.update(extra)
    return prop


def make_page(rows: list[dict[str, Any]], *, total: int | None = None, page: int = 1) -> dict[str, Any]:
    """Return one synthetic response body."""
    total = len(rows) if total is None else total
    return {
        "message": "200",
        "source": "test",
        "resultsCount": {"totalMatchingCount": total, "ungroupedResultCount": 0, "scrapeable_count": total},
        "pagesInfo": {
            "totalPages": -(-total // 200) if total else 0,
            "currentPage": page,
            "resultsPerPage": 200,
        },
        "searchResults": [{"property": copy.deepcopy(r), "resultType": "property"} for r in rows],
    }
