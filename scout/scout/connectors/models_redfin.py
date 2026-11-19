"""Strict models of the RealtyAPI Redfin responses (work package L4).

Sources: subsystem-listings.md sections 4.3, 4.5 and 8.3, research/realtyapi-structure.md (work package L4a).
RealtyAPI publishes no response schema. These models use the measured JSON types of L4a.

Rules:
1. JSON types are strict. A string is not an int, and a bool is not an int. A float field accepts an int.
2. An absent key and a JSON null both give None. An absent bool gives False. An absent list gives ().
3. The amount strings (priceInfo.amount, sqftInfo.amount, lotSize.amount, hoaDues.amount) are numeric strings.
   The model parses them to numbers. It accepts null. It rejects only text that is not numeric.
4. Display level 5 hides a value. A hidden value gives None.
5. A search row must have propertyId, listingId and coordinates in the US box.
6. An unknown status code or a null status gives "unknown" and a warning. The code does not guess.
7. More than 2 percent bad rows on one page is a schema failure. The page then gives no rows.
8. Unknown keys are ignored. The raw payload keeps them.

This module is pure. It has no network access and no database access.
No error text of this module holds a value from a response. Pydantic errors are read with
include_input=False, and each reason holds only a key path and an error type.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError
from pydantic.alias_generators import to_camel

# Display level values (L4a section 5.1). The samples have only 1 and 5.
DISPLAY_SHOWN = 1
DISPLAY_HIDDEN = 5
KNOWN_DISPLAY_LEVELS = frozenset({DISPLAY_SHOWN, DISPLAY_HIDDEN})

# More than this share of bad rows on one page is a schema failure (subsystem-listings.md 8.3, item 5).
SCHEMA_FAIL_RATIO = Decimal("0.02")

# The US box for the coordinate check (section 4.3, geom). It includes Alaska and Hawaii.
US_LAT_MIN, US_LAT_MAX = 18.0, 72.0
US_LON_MIN, US_LON_MAX = -180.0, -66.0

# Status codes of listingMetadata.searchStatus (section 4.3). The meanings are inferred, not documented.
# 1 = active. 2 = active with backup offers. 8 = coming soon. 128 = pending (under contract).
STATUS_BY_CODE: Mapping[int, str] = {1: "active", 2: "active", 8: "coming_soon", 128: "pending"}
STATUS_DETAIL_BY_CODE: Mapping[int, str] = {2: "Backup Offers"}
# Sash type IDs that name a status (L4a section 5.4). The sash name becomes the status detail.
STATUS_SASH_IDS = frozenset({2, 4, 5, 20})
STATUSES = frozenset({"active", "coming_soon", "pending", "off_market", "sold", "unknown"})

# Warning codes. A warning never holds a listing value.
WARN_STATUS_NULL = "status_null"
WARN_STATUS_UNKNOWN = "status_unknown_code"
WARN_DISPLAY_LEVEL_UNKNOWN = "display_level_unknown"

_AMOUNT_RE = re.compile(r"^\s*(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?\s*$")
_DIGITS_RE = re.compile(r"^\d{1,20}$")


class RedfinSchemaError(ValueError):
    """A response or a row does not match the model. The text holds key paths and error types only."""


# ------------------------------------------------------------------------------------------ value parsers


def parse_amount(value: Any) -> Decimal | None:
    """Return the number of an amount field, or None for null.

    Accept a numeric string (digits, optional thousands commas, optional decimal part) or a JSON number.
    Raise ValueError for other text, a negative number, a bool or another JSON type.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("An amount must be a numeric string, not a bool.")
    if isinstance(value, int | float):
        if value != value or value < 0:  # NaN or negative
            raise ValueError("An amount must be a number of 0 or more.")
        return Decimal(str(value))
    if not isinstance(value, str):
        raise ValueError("An amount must be a numeric string.")
    if not _AMOUNT_RE.match(value):
        raise ValueError("The amount text is not numeric.")
    try:
        return Decimal(value.strip().replace(",", ""))
    except InvalidOperation:
        raise ValueError("The amount text is not numeric.") from None


def amount_to_int(value: Decimal | None) -> int | None:
    """Round an amount to a whole number (half up). Return None for None."""
    if value is None:
        return None
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _amount(value: Any) -> Any:
    try:
        return parse_amount(value)
    except ValueError as exc:
        raise ValueError(str(exc)) from None


def _id_text(value: Any) -> Any:
    """Accept an ID as a string of digits or as a JSON int. Return the string."""
    if isinstance(value, bool):
        raise ValueError("An ID must be a string of digits, not a bool.")
    if isinstance(value, int):
        if value < 0:
            raise ValueError("An ID must not be negative.")
        return str(value)
    if isinstance(value, str) and _DIGITS_RE.match(value):
        return value
    raise ValueError("An ID must be a string of digits.")


def _iso_datetime(value: Any) -> Any:
    """Accept an ISO 8601 date and time with a time zone offset. Return a datetime."""
    if value is None or isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        raise ValueError("A date and time must be an ISO 8601 string.")
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        raise ValueError("The date and time text is not ISO 8601.") from None
    if parsed.tzinfo is None:
        raise ValueError("The date and time has no time zone offset.")
    return parsed


Amount = Annotated[Decimal | None, BeforeValidator(_amount)]
IdText = Annotated[str, BeforeValidator(_id_text)]
OptionalIdText = Annotated[str | None, BeforeValidator(lambda v: None if v is None else _id_text(v))]
IsoDateTime = Annotated[datetime | None, BeforeValidator(_iso_datetime)]


def _none_to_false(value: Any) -> Any:
    return False if value is None else value


def _none_to_empty(value: Any) -> Any:
    return () if value is None else value


Flag = Annotated[bool, BeforeValidator(_none_to_false)]


class _Model(BaseModel):
    """Base of each model: strict JSON types, camelCase keys, unknown keys ignored, frozen."""

    model_config = ConfigDict(
        strict=True,
        extra="ignore",
        frozen=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )


def _list_of(item: Any) -> Any:
    """Return the type of a list field: a tuple that accepts a JSON list, an absent key and null."""
    return Annotated[tuple[item, ...], BeforeValidator(_list_value), Field(default=())]


def _list_value(value: Any) -> Any:
    if value is None:
        return ()
    if isinstance(value, list | tuple):
        return tuple(value)
    raise ValueError("The value must be a JSON array.")


def _shown(display_level: int | None, value: Any) -> Any:
    """Return the value when the display level shows it. Display level 5 hides it."""
    if display_level == DISPLAY_HIDDEN:
        return None
    return value


# ------------------------------------------------------------------------------------------ search rows


class LatLon(_Model):
    latitude: float
    longitude: float


class Centroid(_Model):
    centroid: LatLon
    display_level: int | None = None


class AddressInfo(_Model):
    centroid: Centroid
    formatted_street_line: str | None = None
    city: str | None = None
    state: str | None = None
    zip: str | None = None
    unit_number: str | None = None
    country_code: int | None = None
    streetline_display_level: int | None = None
    unit_number_display_level: int | None = None
    postal_code_display_level: int | None = None
    location_display_level: int | None = None


class AmountInfo(_Model):
    """priceInfo, sqftInfo, lotSize and hoaDues: a numeric string and a display level."""

    amount: Amount = None
    display_level: int | None = None

    @property
    def value(self) -> Decimal | None:
        """Return the amount, or None when it is absent or hidden."""
        return _shown(self.display_level, self.amount)


class YearBuiltInfo(_Model):
    year_built: int | None = None
    display_level: int | None = None

    @property
    def value(self) -> int | None:
        return _shown(self.display_level, self.year_built)


class DaysOnMarket(_Model):
    listing_added_date: IsoDateTime = None
    display_level: int | None = None
    # daysOnMarket.daysOnMarket and timeOnRedfin change each day. The models do not read them (section 4.6).


class ListingMetadata(_Model):
    listing_type: int
    search_status: int | None = None
    is_new_construction: Flag = False
    has_virtual_tour: Flag = False
    is_redfin: Flag = False


class Sash(_Model):
    sash_type_id: int | None = None
    sash_type_name: str | None = None


class PhotoUrls(_Model):
    medium_res: _list_of(str)  # type: ignore[valid-type]
    high_res: _list_of(str)  # type: ignore[valid-type]


class OpenHouse(_Model):
    open_house_start: IsoDateTime = None
    open_house_end: IsoDateTime = None


class BrokerAndAgent(_Model):
    agent_name: str | None = None
    broker_name: str | None = None


class Brokers(_Model):
    listing_broker_and_agent: BrokerAndAgent | None = None


class LastSaleData(_Model):
    last_sold_date: IsoDateTime = None


@dataclass(frozen=True)
class ListingStatus:
    """The canonical status of a row. warning is None for a known code."""

    status: str
    detail: str | None
    code: int | None
    warning: str | None = None


class HomeData(_Model):
    """One search row: searchResults[].homeData (section 4.3)."""

    property_id: IdText
    listing_id: IdText
    mls_id: str | None = None
    url: str | None = None
    address_info: AddressInfo
    price_info: AmountInfo = Field(default_factory=AmountInfo)
    sqft_info: AmountInfo = Field(default_factory=AmountInfo)
    lot_size: AmountInfo = Field(default_factory=AmountInfo)
    hoa_dues: AmountInfo = Field(default_factory=AmountInfo)
    year_built: YearBuiltInfo = Field(default_factory=YearBuiltInfo)
    beds: int | None = None
    baths: float | None = None
    days_on_market: DaysOnMarket = Field(default_factory=DaysOnMarket)
    listing_metadata: ListingMetadata
    property_type: int | None = None
    sashes: _list_of(Sash)  # type: ignore[valid-type]
    photo_urls: PhotoUrls = Field(default_factory=PhotoUrls)
    open_houses: _list_of(OpenHouse)  # type: ignore[valid-type]
    brokers: Brokers = Field(default_factory=Brokers)
    last_sale_data: LastSaleData | None = None
    listing_display_level: int | None = None
    is_early_access: Flag = False
    show_mls_id: Flag = False

    # -- canonical values (section 4.3)

    @property
    def external_id(self) -> str:
        """Return the external ID: redfin:<propertyId> (section 4.1)."""
        return f"redfin:{self.property_id}"

    @property
    def latitude(self) -> float:
        return self.address_info.centroid.centroid.latitude

    @property
    def longitude(self) -> float:
        return self.address_info.centroid.centroid.longitude

    @property
    def list_price(self) -> int | None:
        """Return the list price in whole USD, or None when it is absent or hidden."""
        return amount_to_int(self.price_info.value)

    @property
    def sqft(self) -> int | None:
        return amount_to_int(self.sqft_info.value)

    @property
    def lot_sqft(self) -> int | None:
        return amount_to_int(self.lot_size.value)

    @property
    def hoa_fee_monthly(self) -> Decimal | None:
        """Return the HOA fee. None means "not given", not 0."""
        return self.hoa_dues.value

    @property
    def list_date(self) -> datetime | None:
        """Return the list date. Never use the day count (section 4.3)."""
        return _shown(self.days_on_market.display_level, self.days_on_market.listing_added_date)

    @property
    def sash_names(self) -> tuple[str, ...]:
        return tuple(s.sash_type_name for s in self.sashes if s.sash_type_name)

    @property
    def listing_agent(self) -> str | None:
        agent = self.brokers.listing_broker_and_agent
        return agent.agent_name if agent else None

    @property
    def listing_office(self) -> str | None:
        agent = self.brokers.listing_broker_and_agent
        return agent.broker_name if agent else None

    @property
    def photos(self) -> tuple[tuple[str, str | None], ...]:
        """Return the photo URLs as (medium, large) pairs, paired by index (section 4.4, step 1).

        The caller (work package L6) checks the host and the path of each URL.
        """
        medium = self.photo_urls.medium_res
        large = self.photo_urls.high_res
        return tuple((m, large[i] if i < len(large) else None) for i, m in enumerate(medium))

    @property
    def status(self) -> ListingStatus:
        """Return the canonical status (section 4.3). An unknown or null code gives "unknown" and a warning.

        The code does not guess a meaning for an unknown code.
        """
        code = self.listing_metadata.search_status
        if code is None:
            return ListingStatus("unknown", None, None, WARN_STATUS_NULL)
        status = STATUS_BY_CODE.get(code)
        if status is None:
            return ListingStatus("unknown", None, code, f"{WARN_STATUS_UNKNOWN}:{code}")
        detail = STATUS_DETAIL_BY_CODE.get(code)
        for sash in self.sashes:
            if sash.sash_type_id in STATUS_SASH_IDS and sash.sash_type_name:
                detail = sash.sash_type_name
                break
        return ListingStatus(status, detail, code)

    def check(self) -> None:
        """Run the row checks that the types cannot express. Raise ValueError on a failure."""
        lat, lon = self.latitude, self.longitude
        if not (US_LAT_MIN <= lat <= US_LAT_MAX and US_LON_MIN <= lon <= US_LON_MAX):
            raise ValueError("The coordinates are outside the US box.")

    def warnings(self) -> tuple[str, ...]:
        """Return the warning codes of the row. A warning holds no listing value."""
        found: list[str] = []
        status = self.status
        if status.warning:
            found.append(status.warning)
        levels = (
            self.price_info.display_level,
            self.sqft_info.display_level,
            self.lot_size.display_level,
            self.hoa_dues.display_level,
            self.year_built.display_level,
            self.days_on_market.display_level,
        )
        if any(level is not None and level not in KNOWN_DISPLAY_LEVELS for level in levels):
            found.append(WARN_DISPLAY_LEVEL_UNKNOWN)
        return tuple(found)


class SearchEnvelope(_Model):
    """The top level of a search response (L4a section 4.1). The rows are checked one at a time."""

    message: str | None = None
    source: str | None = None
    next_page: bool
    result_count: int | None = None
    search_results: list[Any] | None = None


# ------------------------------------------------------------------------------------------ search page


@dataclass(frozen=True)
class RowReject:
    """One row that failed the schema check. reason holds key paths and error types only.

    payload is the raw homeData object of the row when it is a JSON object. Else it is None.
    The collector stores it as a raw record, so a reprocess after a model fix can read the row.
    repr() does not show it, so a log line holds no listing value.
    """

    index: int
    property_id: str | None
    reason: str
    payload: Mapping[str, Any] | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True)
class SearchRow:
    """One valid row: the model and the raw homeData object for raw.record (section 4.6, rule 1)."""

    home: HomeData
    payload: Mapping[str, Any]
    warnings: tuple[str, ...] = ()

    @property
    def external_id(self) -> str:
        return self.home.external_id


@dataclass(frozen=True)
class ParsedSearch:
    """The result of parse_search(): the valid rows, the rejects and the warning counts."""

    rows: tuple[SearchRow, ...]
    next_page: bool
    result_count: int | None
    row_count: int
    rejects: tuple[RowReject, ...] = ()
    warnings: Mapping[str, int] = field(default_factory=dict)


class SearchSchemaFailure(RedfinSchemaError):
    """More than 2 percent of the rows failed, or the envelope is bad. The page gives no rows.

    The caller keeps the raw response and sends an alert (section 8.3, item 5).
    """

    def __init__(self, message: str, *, row_count: int, rejects: Sequence[RowReject]) -> None:
        super().__init__(message)
        self.row_count = row_count
        self.rejects = tuple(rejects)
        # The client sets these two values: the decoded response (to keep as raw data) and the credit headers.
        self.raw: Any = None
        self.usage: Any = None

    @property
    def reason_counts(self) -> Counter[str]:
        return Counter(r.reason for r in self.rejects)


def error_reason(exc: ValidationError | ValueError) -> str:
    """Return a short reason with key paths and error types. The text holds no input value."""
    if isinstance(exc, ValidationError):
        parts = []
        for err in exc.errors(include_input=False, include_url=False, include_context=False):
            loc = ".".join(str(p) for p in err.get("loc", ())) or "(row)"
            parts.append(f"{loc}: {err.get('type', 'error')}")
        return "; ".join(sorted(set(parts)))[:500]
    return str(exc)[:500]


def row_property_id(row: Any) -> str | None:
    """Return the propertyId of a raw row when it is a string of digits. Else None."""
    if isinstance(row, Mapping):
        home = row.get("homeData")
        if isinstance(home, Mapping):
            pid = home.get("propertyId")
            if isinstance(pid, str) and _DIGITS_RE.match(pid):
                return pid
            if isinstance(pid, int) and not isinstance(pid, bool) and pid >= 0:
                return str(pid)
    return None


def parse_row(row: Any) -> SearchRow:
    """Validate one element of searchResults. Raise RedfinSchemaError on a failure."""
    if not isinstance(row, Mapping):
        raise RedfinSchemaError("(row): the row is not a JSON object")
    payload = row.get("homeData")
    if not isinstance(payload, Mapping):
        raise RedfinSchemaError("homeData: missing or not a JSON object")
    try:
        home = HomeData.model_validate(payload)
        home.check()
    except ValidationError as exc:
        raise RedfinSchemaError(error_reason(exc)) from None
    except ValueError as exc:
        raise RedfinSchemaError(error_reason(exc)) from None
    return SearchRow(home=home, payload=payload, warnings=home.warnings())


def parse_search(data: Any, *, fail_ratio: Decimal = SCHEMA_FAIL_RATIO) -> ParsedSearch:
    """Validate one search response. Return the valid rows.

    Raise SearchSchemaFailure when the envelope is bad or more than fail_ratio of the rows fail.
    Then the page gives no rows. With fail_ratio or less, the bad rows are in ParsedSearch.rejects.
    """
    if not isinstance(data, Mapping):
        raise SearchSchemaFailure("The search response is not a JSON object.", row_count=0, rejects=())
    try:
        envelope = SearchEnvelope.model_validate(data)
    except ValidationError as exc:
        raise SearchSchemaFailure(
            f"The search envelope is not valid: {error_reason(exc)}.", row_count=0, rejects=()
        ) from None
    results = envelope.search_results
    if results is None:
        if envelope.result_count == 0:
            results = []
        else:
            raise SearchSchemaFailure(
                "The search response has no searchResults list.", row_count=0, rejects=()
            )
    rows: list[SearchRow] = []
    rejects: list[RowReject] = []
    warnings: Counter[str] = Counter()
    for index, raw in enumerate(results):
        try:
            parsed = parse_row(raw)
        except RedfinSchemaError as exc:
            home = raw.get("homeData") if isinstance(raw, Mapping) else None
            payload = home if isinstance(home, Mapping) else None
            rejects.append(RowReject(index, row_property_id(raw), str(exc), payload))
            continue
        rows.append(parsed)
        warnings.update(w.split(":", 1)[0] for w in parsed.warnings)
    total = len(results)
    if total and Decimal(len(rejects)) / Decimal(total) > fail_ratio:
        raise SearchSchemaFailure(
            f"{len(rejects)} of {total} rows failed the schema check. "
            f"The limit is {fail_ratio * 100} percent. The page gives no rows.",
            row_count=total,
            rejects=rejects,
        )
    return ParsedSearch(
        rows=tuple(rows),
        next_page=envelope.next_page,
        result_count=envelope.result_count,
        row_count=total,
        rejects=tuple(rejects),
        warnings=dict(warnings),
    )


# ------------------------------------------------------------------------------------------ detail response


class MarketingRemark(_Model):
    marketing_remark: str | None = None
    display_level: int | None = None


class AgentInfo(_Model):
    agent_name: str | None = None


class ListingAgent(_Model):
    agent_info: AgentInfo | None = None
    broker_name: str | None = None


class MlsStatusDisplay(_Model):
    display_value: str | None = None


class MainHouseInfo(_Model):
    listing_id: OptionalIdText = None
    marketing_remarks: _list_of(MarketingRemark)  # type: ignore[valid-type]
    listing_agents: _list_of(ListingAgent)  # type: ignore[valid-type]
    mls_status_display: MlsStatusDisplay | None = None


class HomeViewFacts(_Model):
    property_id: OptionalIdText = None


class AboveTheFold(_Model):
    main_house_info: MainHouseInfo | None = None
    home_view_facts_dto: HomeViewFacts | None = Field(default=None, alias="homeViewFactsDTO")


class BasicInfo(_Model):
    apn: str | None = None
    num_stories: float | None = None
    year_built: int | None = None
    year_renovated: int | None = None
    property_type_name: str | None = None
    beds: int | None = None
    baths: float | None = None
    sq_ft_finished: int | None = None
    lot_sq_ft: int | None = None


class TaxYear(_Model):
    roll_year: int | None = None
    taxes_due: float | None = None
    taxable_land_value: int | None = None
    taxable_improvement_value: int | None = None


class HomeInsuranceData(_Model):
    home_insurance_yearly_estimate: int | None = None


class MortgageCalculatorInfo(_Model):
    property_tax_rate: float | None = None
    home_insurance_data: HomeInsuranceData | None = None


class PublicRecordsInfo(_Model):
    basic_info: BasicInfo | None = None
    all_tax_info: _list_of(TaxYear)  # type: ignore[valid-type]
    mortgage_calculator_info: MortgageCalculatorInfo | None = None


class School(_Model):
    name: str | None = None
    grade_ranges: str | None = None
    great_schools_rating: int | None = None
    distance_in_miles: Amount = None


class SchoolsInfo(_Model):
    serving_this_home_schools: _list_of(School)  # type: ignore[valid-type]


class HistoryEvent(_Model):
    event_date: int | None = None
    event_description: str | None = None
    price: int | None = None
    price_display_level: int | None = None
    source: str | None = None
    source_id: str | None = None
    mls_description: str | None = None

    @property
    def at(self) -> datetime | None:
        """Return the event time. eventDate is in milliseconds since 1970 (UTC)."""
        if self.event_date is None:
            return None
        return datetime.fromtimestamp(self.event_date / 1000, tz=UTC)

    @property
    def shown_price(self) -> int | None:
        return _shown(self.price_display_level, self.price)


class PropertyHistoryInfo(_Model):
    events: _list_of(HistoryEvent)  # type: ignore[valid-type]


class MlsDisclaimerInfo(_Model):
    # The key name has the Redfin spelling "Dislcaimer" (L4a section 7.3).
    mls_dislcaimer_plain_text: str | None = None


class BelowTheFold(_Model):
    public_records_info: PublicRecordsInfo | None = None
    schools_info: SchoolsInfo | None = None
    property_history_info: PropertyHistoryInfo | None = None
    mls_disclaimer_info: MlsDisclaimerInfo | None = None


class AmenityEntry(_Model):
    amenity_name: str | None = None
    reference_name: str | None = None
    amenity_values: _list_of(str)  # type: ignore[valid-type]


class AmenityGroup(_Model):
    group_title: str | None = None
    reference_name: str | None = None
    amenity_entries: _list_of(AmenityEntry)  # type: ignore[valid-type]


class AmenitySuperGroup(_Model):
    title_string: str | None = None
    amenity_groups: _list_of(AmenityGroup)  # type: ignore[valid-type]


class Amenities(_Model):
    super_groups: _list_of(AmenitySuperGroup)  # type: ignore[valid-type]


class Score(_Model):
    value: float | None = None


class WalkScoreData(_Model):
    walk_score: Score | None = None
    bike_score: Score | None = None
    transit_score: Score | None = None


class NeighborhoodStats(_Model):
    walk_score_data: WalkScoreData | None = None


class DataSource(_Model):
    data_source_name: str | None = None


class PanelMainHouseInfo(_Model):
    source: DataSource | None = None
    last_updated_date: int | None = None
    mls_id: str | None = None
    listing_id: OptionalIdText = None


class MainHouseInfoPanelInfo(_Model):
    main_house_info: PanelMainHouseInfo | None = None


class RedfinDetails(_Model):
    """The details object of GET /detailsbyid (section 4.5). Each key is optional (L4a section 7)."""

    above_the_fold: AboveTheFold | None = None
    below_the_fold: BelowTheFold | None = None
    amenities: Amenities | None = None
    neighborhood_stats: NeighborhoodStats | None = None
    main_house_info_panel_info: MainHouseInfoPanelInfo | None = None

    # -- section 4.5 values

    @property
    def _main(self) -> MainHouseInfo | None:
        return self.above_the_fold.main_house_info if self.above_the_fold else None

    @property
    def _records(self) -> PublicRecordsInfo | None:
        return self.below_the_fold.public_records_info if self.below_the_fold else None

    @property
    def property_id(self) -> str | None:
        facts = self.above_the_fold.home_view_facts_dto if self.above_the_fold else None
        return facts.property_id if facts else None

    @property
    def listing_id(self) -> str | None:
        """Return the listing ID as a string. The detail response sends an int (L4a section 3.2, item 3)."""
        if self._main and self._main.listing_id:
            return self._main.listing_id
        panel = self.main_house_info_panel_info
        return panel.main_house_info.listing_id if panel and panel.main_house_info else None

    @property
    def description(self) -> str | None:
        """Return the marketing remarks, joined with a blank line. Hidden remarks are not included."""
        if not self._main:
            return None
        texts = [
            r.marketing_remark.strip()
            for r in self._main.marketing_remarks
            if r.marketing_remark and r.marketing_remark.strip() and r.display_level != DISPLAY_HIDDEN
        ]
        return "\n\n".join(texts) or None

    @property
    def listing_agent(self) -> str | None:
        if not self._main:
            return None
        for agent in self._main.listing_agents:
            if agent.agent_info and agent.agent_info.agent_name:
                return agent.agent_info.agent_name
        return None

    @property
    def listing_office(self) -> str | None:
        """Return listingAgents[].brokerName. It is not under agentInfo (section 4.5)."""
        if not self._main:
            return None
        for agent in self._main.listing_agents:
            if agent.broker_name:
                return agent.broker_name
        return None

    @property
    def basic_info(self) -> BasicInfo | None:
        return self._records.basic_info if self._records else None

    @property
    def stories(self) -> int | None:
        """Return numStories (a float) as a whole number (section 4.5)."""
        info = self.basic_info
        if info is None or info.num_stories is None:
            return None
        return int(Decimal(str(info.num_stories)).quantize(Decimal(1), rounding=ROUND_HALF_UP))

    @property
    def tax_history(self) -> tuple[TaxYear, ...]:
        return self._records.all_tax_info if self._records else ()

    @property
    def insurance_estimate(self) -> int | None:
        calc = self._records.mortgage_calculator_info if self._records else None
        data = calc.home_insurance_data if calc else None
        return data.home_insurance_yearly_estimate if data else None

    @property
    def property_tax_rate(self) -> float | None:
        calc = self._records.mortgage_calculator_info if self._records else None
        return calc.property_tax_rate if calc else None

    @property
    def schools(self) -> tuple[School, ...]:
        info = self.below_the_fold.schools_info if self.below_the_fold else None
        return info.serving_this_home_schools if info else ()

    @property
    def amenity_entries(self) -> tuple[tuple[str | None, AmenityEntry], ...]:
        """Return each amenity entry with the title of its group."""
        if not self.amenities:
            return ()
        return tuple(
            (group.group_title, entry)
            for sg in self.amenities.super_groups
            for group in sg.amenity_groups
            for entry in group.amenity_entries
        )

    @property
    def history_events(self) -> tuple[HistoryEvent, ...]:
        info = self.below_the_fold.property_history_info if self.below_the_fold else None
        return info.events if info else ()

    @property
    def mls_source_name(self) -> str | None:
        panel = self.main_house_info_panel_info
        main = panel.main_house_info if panel else None
        return main.source.data_source_name if main and main.source else None

    @property
    def mls_disclaimer(self) -> str | None:
        info = self.below_the_fold.mls_disclaimer_info if self.below_the_fold else None
        return info.mls_dislcaimer_plain_text if info else None


class DetailEnvelope(_Model):
    status: str | None = None
    message: str | None = None
    details: Mapping[str, Any]


# Sections of the detail response that Scout stores in raw.record (section 4.6, rule 4).
# True keeps the whole value. A mapping keeps only the named keys of the object.
DETAIL_KEEP: Mapping[str, Any] = {
    "aboveTheFold": {
        "mainHouseInfo": {
            "listingId": True,
            "marketingRemarks": True,
            "listingAgents": True,
            "mlsStatusDisplay": True,
        },
        "openHouseInfo": True,
        "homeViewFactsDTO": {"propertyId": True},
        # The photo list of the listing page (detail refresh, 2026-11-18). Builders add photos later.
        "mediaBrowserInfo": {"photos": True},
    },
    "belowTheFold": {
        "publicRecordsInfo": {
            "basicInfo": True,
            "allTaxInfo": True,
            "mortgageCalculatorInfo": {"propertyTaxRate": True, "homeInsuranceData": True},
        },
        "schoolsInfo": {"servingThisHomeSchools": True},
        "propertyHistoryInfo": {"events": True},
        "mlsDisclaimerInfo": {"mlsDislcaimerPlainText": True},
    },
    "amenities": {"superGroups": True},
    "neighborhoodStats": {"walkScoreData": True},
    "mainHouseInfoPanelInfo": {
        "mainHouseInfo": {"source": True, "lastUpdatedDate": True, "mlsId": True, "listingId": True}
    },
}


def detail_subset(details: Mapping[str, Any], keep: Mapping[str, Any] = DETAIL_KEEP) -> dict[str, Any]:
    """Return only the sections of section 4.5. A key that is absent stays absent."""
    out: dict[str, Any] = {}
    for key, rule in keep.items():
        if key not in details:
            continue
        value = details[key]
        if rule is True:
            out[key] = value
        elif isinstance(value, Mapping):
            out[key] = detail_subset(value, rule)
    return out


def parse_detail(data: Any) -> RedfinDetails:
    """Validate one detail response. Return the details model. Raise RedfinSchemaError on a failure."""
    if not isinstance(data, Mapping):
        raise RedfinSchemaError("The detail response is not a JSON object.")
    try:
        envelope = DetailEnvelope.model_validate(data)
        return RedfinDetails.model_validate(envelope.details)
    except ValidationError as exc:
        raise RedfinSchemaError(f"The detail response is not valid: {error_reason(exc)}.") from None
