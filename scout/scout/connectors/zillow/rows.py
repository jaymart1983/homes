"""Zillow search rows: parse, subtype, status and the raw payload rules (work package Z-01).

Input: one element of searchResults[].property of zillow.realtyapi.io/search/byaddress.
Only this module reads Zillow JSON fields. Other modules read ZillowRow.

Subtype rules (owner decision, research/zillow-vs-redfin.md). The first rule that applies wins:
1. builder_plan: newConstruction.newConstructionType is "builderPlan". A plan is not a built house.
2. auction: listingSubType.isForAuction or isPreforeclosureAuction.
3. bank_owned: listingSubType.isBankOwned.
4. fsbo: listingSubType.isFSBO.
5. new_construction: listingSubType.isNewConstruction (a builder spec home).
6. agent: each other row (isFSBA, for sale by agent).

Status rule: only marketingStatus "active" is active. An "offMarket" row is never shown as active.

This module is pure. It has no database access and no network access.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any

from scout.ingest.connector import Candidate, RawItem, RejectRecord

EXTERNAL_PREFIX = "zillow:"
SUBTYPES = ("agent", "fsbo", "auction", "bank_owned", "new_construction", "builder_plan")
# core.listing.listing_kind for each subtype.
LISTING_KIND = {
    "agent": "mls",
    "fsbo": "fsbo",
    "auction": "auction",
    "bank_owned": "bank_owned",
    "new_construction": "new_construction",
    "builder_plan": "builder_plan",
}
SUBTYPE_LABEL = {
    "agent": "agent listing",
    "fsbo": "for sale by owner",
    "auction": "auction",
    "bank_owned": "bank owned",
    "new_construction": "new construction",
    "builder_plan": "builder plan",
}
PROPERTY_TYPES = {
    "singleFamily": "single_family",
    "townhome": "townhouse",
    "townhouse": "townhouse",
    "condo": "condo",
    "apartment": "condo",
    "multiFamily": "multi_family",
    "manufactured": "manufactured",
    "mobile": "manufactured",
    "land": "land",
    "lot": "land",
}
SQFT_PER_ACRE = 43_560
# Time stamps outside these years are bad values. The parser drops them.
_MIN_MS = int(datetime(2000, 1, 1, tzinfo=UTC).timestamp() * 1000)
_MAX_MS = int(datetime(2100, 1, 1, tzinfo=UTC).timestamp() * 1000)


@dataclass(frozen=True)
class ZillowRow:
    """The Scout form of one Zillow row."""

    zpid: str
    street_line: str
    city: str | None
    state: str | None
    postal_code: str | None
    lat: float | None
    lon: float | None
    price: int | None
    price_changed_at: datetime | None
    listed_at: datetime | None
    beds: int | None
    baths: float | None
    sqft: int | None
    lot_sqft: int | None
    year_built: int | None
    property_type: str
    listing_status: str
    marketing_status: str
    subtype: str
    photo_count: int
    broker: str | None
    builder: str | None
    open_houses: tuple[datetime, ...] = field(default_factory=tuple)

    @property
    def is_active(self) -> bool:
        return self.marketing_status == "active"

    @property
    def is_builder_plan(self) -> bool:
        return self.subtype == "builder_plan"

    @property
    def has_point(self) -> bool:
        return self.lat is not None and self.lon is not None

    @property
    def portal_path(self) -> str:
        """Return the Zillow path of the home. A path only. The server never fetches it."""
        return f"/homedetails/{self.zpid}_zpid/"

    def to_data(self) -> dict[str, Any]:
        """Return a JSON form for a Candidate."""
        data = asdict(self)
        for name in ("price_changed_at", "listed_at"):
            value = data[name]
            data[name] = value.isoformat() if value else None
        data["open_houses"] = [t.isoformat() for t in self.open_houses]
        return data

    @classmethod
    def from_data(cls, data: Mapping[str, Any]) -> ZillowRow:
        """Return the row from the form of to_data()."""
        values = dict(data)
        values.pop("source", None)
        for name in ("price_changed_at", "listed_at"):
            if values.get(name):
                values[name] = datetime.fromisoformat(values[name])
        values["open_houses"] = tuple(datetime.fromisoformat(t) for t in values.get("open_houses") or ())
        return cls(**values)


# ---------------------------------------------------------------- small parsers


def _dict(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _int(value: Any, *, low: int = 0, high: int = 2_000_000_000) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float) and math.isfinite(value):
        number = int(round(value))
        return number if low <= number <= high else None
    if isinstance(value, str) and value.strip().isdigit():
        number = int(value.strip())
        return number if low <= number <= high else None
    return None


def _float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    return float(value)


def _ms_time(value: Any) -> datetime | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if not _MIN_MS <= value <= _MAX_MS:
        return None
    return datetime.fromtimestamp(value / 1000, tz=UTC)


def _text(value: Any, limit: int = 200) -> str | None:
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    return text[:limit] or None


def _zpid(value: Any) -> str:
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return str(value)
    if isinstance(value, str) and value.strip().isdigit():
        return value.strip().lstrip("0") or "0"
    raise RejectRecord("The row has no valid zpid.")


def subtype_of(prop: Mapping[str, Any]) -> str:
    """Return the Scout subtype of a Zillow row (rules in the module text)."""
    sub = _dict(_dict(prop.get("listing")).get("listingSubType"))
    if _dict(prop.get("newConstruction")).get("newConstructionType") == "builderPlan":
        return "builder_plan"
    if sub.get("isForAuction") is True or prop.get("isPreforeclosureAuction") is True:
        return "auction"
    if sub.get("isBankOwned") is True:
        return "bank_owned"
    if sub.get("isFSBO") is True:
        return "fsbo"
    if sub.get("isNewConstruction") is True:
        return "new_construction"
    return "agent"


def photo_count_of(prop: Mapping[str, Any]) -> int:
    """Return the photo count. An automatic photo (street view) counts as 0."""
    media = _dict(prop.get("media"))
    if isinstance(media.get("photoCount"), int):
        return max(0, int(media["photoCount"]))
    photos = _dict(media.get("allPropertyPhotos")).get("highResolution")
    if isinstance(photos, list):
        return len(photos)
    links = _dict(media.get("propertyPhotoLinks"))
    if links.get("isAutoGeneratedPhoto") is True:
        return 0
    return 1 if links.get("highResolutionLink") or links.get("mediumSizeLink") else 0


def _lot_sqft(prop: Mapping[str, Any]) -> int | None:
    lot = _dict(prop.get("lotSizeWithUnit"))
    size = _float(lot.get("lotSize"))
    if size is None or size < 0:
        return None
    if lot.get("lotSizeUnit") == "acres":
        size *= SQFT_PER_ACRE
    elif lot.get("lotSizeUnit") not in ("squareFeet", None):
        return None
    return _int(size)


def parse_property(prop: Mapping[str, Any]) -> ZillowRow:
    """Return the ZillowRow of one searchResults[].property object. Raise RejectRecord for a bad row."""
    if not isinstance(prop, Mapping):
        raise RejectRecord("The row is not a JSON object.")
    zpid = _zpid(prop.get("zpid"))
    address = _dict(prop.get("address"))
    street = _text(address.get("streetAddress"))
    if not street:
        raise RejectRecord("The row has no street address.")
    listing = _dict(prop.get("listing"))
    marketing = listing.get("marketingStatus")
    status = listing.get("listingStatus")
    if not isinstance(marketing, str) or not marketing.isidentifier():
        raise RejectRecord("The row has no valid marketing status.")
    if not isinstance(status, str) or not status.isidentifier():
        raise RejectRecord("The row has no valid listing status.")
    location = _dict(prop.get("location"))
    lat, lon = _float(location.get("latitude")), _float(location.get("longitude"))
    if lat is None or lon is None or not (18.0 <= lat <= 72.0 and -180.0 <= lon <= -60.0):
        lat = lon = None
    price_block = _dict(prop.get("price"))
    price = _int(price_block.get("value"), low=1)
    baths = _float(prop.get("bathrooms"))
    year = _int(prop.get("yearBuilt"), low=1700, high=2100)
    rules = _dict(prop.get("propertyDisplayRules"))
    open_houses = tuple(
        sorted(
            t
            for t in (_ms_time(_dict(s).get("startTime")) for s in prop.get("openHouseShowingList") or [])
            if t is not None
        )
    )
    state = _text(address.get("state"), 2)
    return ZillowRow(
        zpid=zpid,
        street_line=street,
        city=_text(address.get("city"), 80),
        state=state if state and len(state) == 2 and state.isalpha() else None,
        postal_code=_text(address.get("zipcode"), 10),
        lat=lat,
        lon=lon,
        price=price,
        price_changed_at=_ms_time(price_block.get("changedDate")),
        listed_at=_ms_time(prop.get("listingDateTimeOnZillow")),
        beds=_int(prop.get("bedrooms"), high=100),
        baths=round(baths, 1) if baths is not None and 0 <= baths < 100 else None,
        sqft=_int(prop.get("livingArea"), high=1_000_000),
        lot_sqft=_lot_sqft(prop),
        year_built=year,
        property_type=PROPERTY_TYPES.get(str(prop.get("propertyType")), "other"),
        listing_status=status,
        marketing_status=marketing,
        subtype=subtype_of(prop),
        photo_count=min(photo_count_of(prop), 32_000),
        broker=_text(_dict(rules.get("mls")).get("brokerName")),
        builder=_text(_dict(rules.get("builder")).get("name")),
        open_houses=open_houses,
    )


# ---------------------------------------------------------------- raw payload


# Keys of a row that Scout does not store. They hold portal image URLs, portal page links or values
# that change each day. The raw store must hold no zillowstatic.com URL (PLAN.md section 13.2, P0-05).
_DROP_KEYS = frozenset(
    {
        "media",
        "richMedia",
        "listCardRecommendation",
        "personalizedResult",
        "estimates",
        "daysOnZillow",
        "hdpView",
        "isFeatured",
        "isShowcaseListing",
        "mapDotTag",
        "ssid",
    }
)


_URL_RE = re.compile(r"(?i)(?:https?:)?//|zillowstatic\.com|zillow\.com")


def _drop_urls(value: Any) -> Any:
    """Return the value with no text that holds a URL or a portal host, at each depth.

    Example: propertyDisplayRules.providerLogo holds a logo URL on a portal image host.
    """
    if isinstance(value, Mapping):
        return {k: _drop_urls(v) for k, v in value.items() if not (isinstance(v, str) and _URL_RE.search(v))}
    if isinstance(value, list):
        return [_drop_urls(v) for v in value if not (isinstance(v, str) and _URL_RE.search(v))]
    return value


def slim_payload(prop: Mapping[str, Any]) -> dict[str, Any]:
    """Return the row with no portal image URL, no portal link, no other URL and no daily values.

    The photo count stays as media.photoCount. parse_property() reads both forms.
    """
    slim = _drop_urls({k: v for k, v in prop.items() if k not in _DROP_KEYS})
    slim["media"] = {"photoCount": photo_count_of(prop)}
    return slim


def hash_basis(slim: Mapping[str, Any]) -> dict[str, Any]:
    """Return the values that decide the content hash: the row with no time-of-day values."""
    return {k: v for k, v in slim.items() if k not in ("listingDateTimeOnZillow",)} | {
        "listingDate": (slim.get("listingDateTimeOnZillow") or 0) // 86_400_000
    }


def raw_item(prop: Mapping[str, Any]) -> RawItem:
    """Return the raw item of one row. Raise RejectRecord if the row has no zpid."""
    zpid = _zpid(_dict(prop).get("zpid"))
    slim = slim_payload(prop)
    return RawItem(external_id=EXTERNAL_PREFIX + zpid, payload=slim, hash_basis=hash_basis(slim))


def normalize(raw: RawItem) -> list[Candidate]:
    """Return the listing candidate of one raw Zillow row. Raise RejectRecord for a bad row."""
    if not isinstance(raw.payload, Mapping):
        raise RejectRecord("The raw Zillow record has no JSON payload.")
    row = parse_property(raw.payload)
    if raw.external_id != EXTERNAL_PREFIX + row.zpid:
        raise RejectRecord("The external id and the zpid of the row differ.")
    return [Candidate("listing", {"source": "zillow", **row.to_data()})]
