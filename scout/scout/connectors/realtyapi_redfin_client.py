"""RealtyAPI Redfin client (work package L4).

Sources: subsystem-listings.md sections 6.2, 6.4, 8.3 and 10.1, research/realtyapi-test.md,
research/realtyapi-source.md section 4.

Rules:
1. The client opens no connection. It sends each request through an HTTP object of scout.egress.
   In a run, that object is ctx.http (GatedHttp -> BudgetedClient -> EgressHttpClient).
   The egress client checks the deny list, the allowlist and the gap, and writes the ledger row.
   The budget wrapper reserves the credits and corrects the counter from x-credits-remaining.
2. The key goes only in the header x-realtyapi-key. It never goes in a URL, a log line or an error text.
3. The client sends one request for each call. It does not retry. Work package L8 holds the stop rules
   of section 8.2. RealtyApiHttpError gives L8 the status code and the Retry-After value.
4. The client reads the body as JSON and validates it with scout.connectors.models_redfin.
   More than 2 percent bad rows on a search page raises SearchSchemaFailure. The page then gives no rows.
5. Endpoints: GET /search/bypolygon, GET /search/bylocation and GET /detailsbyid on redfin.realtyapi.io.

The polygon parameter is "lon lat,lon lat,..." (longitude first), from the OpenAPI example of
/search/bypolygon. Test T4 (section 5.6) confirms this format before the first live polygon search.
"""

from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Protocol

from scout.connectors.models_redfin import (
    ParsedSearch,
    RedfinDetails,
    RedfinSchemaError,
    RowReject,
    SearchRow,
    SearchSchemaFailure,
    detail_subset,
    parse_detail,
    parse_search,
)
from scout.connectors.search_parts import SearchPart, SearchRequest, search_request

log = logging.getLogger(__name__)

PROVIDER_KEY = "realtyapi-redfin"
SOURCE_SLUG = "realtyapi-redfin"
BASE_URL = "https://redfin.realtyapi.io"
KEY_HEADER = "x-realtyapi-key"
CREDITS_LIMIT_HEADER = "x-credits-limit"
CREDITS_REMAINING_HEADER = "x-credits-remaining"
CREDITS_PER_REQUEST = 1
DETAIL_PATH = "/detailsbyid"
SEARCH_TYPE = "For_Sale"

# The key file of the worker container (section 10.1, step 5).
DEFAULT_KEY_FILE = "/run/secrets/realtyapi_key"
KEY_ENV = "SCOUT_REALTYAPI_KEY"
KEY_FILE_ENV = "SCOUT_REALTYAPI_KEY_FILE"

# A key is printable ASCII with no space. This also stops a CR or LF in the header.
_KEY_RE = re.compile(r"^[\x21-\x7e]{8,512}$")
_DIGITS_RE = re.compile(r"^\d{1,20}$")


# ------------------------------------------------------------------------------------------ errors


class RealtyApiError(RuntimeError):
    """Base error of the RealtyAPI client. The text holds no key, no URL and no listing value."""


class RealtyApiKeyError(RealtyApiError):
    """The key is missing or not valid. The client sends no request."""


class RealtyApiHttpError(RealtyApiError):
    """The API returned an HTTP status other than 200.

    category names the action group of section 8.2: auth (401, 403), no_credits (402),
    bad_request (400, 404), rate_limit (429), server (500, 502, 503, 504) or other.
    Work package L8 applies the action.
    """

    def __init__(self, status_code: int, *, retry_after_s: float | None, usage: UsageInfo) -> None:
        self.status_code = status_code
        self.retry_after_s = retry_after_s
        self.usage = usage
        self.category = http_category(status_code)
        super().__init__(
            f"RealtyAPI returned HTTP {status_code} ({self.category}). The client does not retry."
        )


class RealtyApiResponseError(RealtyApiError):
    """The body of a 200 response is not JSON or is not the expected structure."""


class DetailSchemaError(RealtyApiError):
    """The detail response failed the schema check."""


def http_category(status_code: int) -> str:
    """Return the action group of section 8.2 for an HTTP status."""
    if status_code in (401, 403):
        return "auth"
    if status_code == 402:
        return "no_credits"
    if status_code in (400, 404):
        return "bad_request"
    if status_code == 429:
        return "rate_limit"
    if status_code in (500, 502, 503, 504):
        return "server"
    return "other"


# ------------------------------------------------------------------------------------------ key


class ApiKey:
    """The RealtyAPI key. Repr and str hide the value. Only header() gives the value."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        value = value.strip() if isinstance(value, str) else ""
        if not _KEY_RE.match(value):
            raise RealtyApiKeyError(
                "The RealtyAPI key is empty or not valid. "
                "It must be 8 to 512 printable characters with no space."
            )
        self._value = value

    def __repr__(self) -> str:
        return "ApiKey(<hidden>)"

    __str__ = __repr__

    def __reduce__(self) -> Any:
        raise TypeError("The RealtyAPI key cannot be pickled.")

    def header(self) -> dict[str, str]:
        """Return the auth header. Give it only to a request to the RealtyAPI host."""
        return {KEY_HEADER: self._value}

    def last4(self) -> str:
        """Return the last 4 characters for the Jobs page (section 10.1, step 7)."""
        return self._value[-4:]

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> ApiKey:
        """Read the key from SCOUT_REALTYAPI_KEY, or from the file in SCOUT_REALTYAPI_KEY_FILE.

        The default file is /run/secrets/realtyapi_key. Raise RealtyApiKeyError when no key is found.
        The error text gives the variable name or the file path only. It never gives a value.
        """
        env = os.environ if env is None else env
        value = env.get(KEY_ENV)
        if value and value.strip():
            return cls(value)
        path = env.get(KEY_FILE_ENV) or DEFAULT_KEY_FILE
        try:
            text = Path(path).read_text(encoding="utf-8")
        except OSError as exc:
            raise RealtyApiKeyError(
                f"Cannot read the RealtyAPI key file {path}: {exc.strerror}. Set {KEY_ENV} or {KEY_FILE_ENV}."
            ) from None
        return cls(text)


# ------------------------------------------------------------------------------------------ data types


@dataclass(frozen=True)
class UsageInfo:
    """The credit headers of one response. None means that the header is missing or not a number."""

    credits_limit: int | None = None
    credits_remaining: int | None = None


@dataclass(frozen=True)
class ListingRef:
    """The IDs of one listing for a detail request. Both come from the search row."""

    property_id: str
    listing_id: str

    def __post_init__(self) -> None:
        for name in ("property_id", "listing_id"):
            value = getattr(self, name)
            if not isinstance(value, str) or not _DIGITS_RE.match(value):
                raise ValueError(f"{name} must be a string of digits.")


@dataclass(frozen=True)
class SearchPage:
    """One search page. rows are valid rows. No other module reads the vendor JSON (section 6.2)."""

    rows: tuple[SearchRow, ...]
    next_page: bool
    result_count: int | None
    row_count: int
    rejects: tuple[RowReject, ...]
    warnings: Mapping[str, int]
    usage: UsageInfo
    part_id: int | None = None
    page: int = 1


@dataclass(frozen=True)
class DetailRecord:
    """One detail response. payload holds only the sections of section 4.5 (section 4.6, rule 4)."""

    ref: ListingRef
    details: RedfinDetails
    payload: Mapping[str, Any]
    usage: UsageInfo
    warnings: tuple[str, ...] = field(default=())


class HttpResponse(Protocol):
    """The response fields that the client reads. The egress client gives an httpx.Response."""

    status_code: int
    headers: Mapping[str, str]
    content: bytes


class HttpSender(Protocol):
    """ctx.http of a run (GatedHttp), or another object of scout.egress with the same method."""

    async def request(self, method: str, url: str, **kwargs: Any) -> HttpResponse: ...


class ListingProvider(Protocol):
    """The provider interface of section 6.2. A source change is one new module with this interface."""

    key: str
    credits_per_request: int

    async def search(self, part: SearchPart, page: int = 1) -> SearchPage: ...

    async def detail(self, ref: ListingRef) -> DetailRecord: ...

    def usage(self, response_headers: Mapping[str, str]) -> UsageInfo: ...


# ------------------------------------------------------------------------------------------ helpers


def _header(headers: Mapping[str, str], name: str) -> str | None:
    getter = getattr(headers, "get", None)
    if getter is not None:
        value = getter(name)
        if value is not None:
            return str(value)
    for key, value in headers.items():
        if key.lower() == name:
            return str(value)
    return None


def _int_header(headers: Mapping[str, str], name: str) -> int | None:
    text = (_header(headers, name) or "").strip()
    return int(text) if text.isdigit() else None


def parse_usage(headers: Mapping[str, str]) -> UsageInfo:
    """Return the credit limit and the credit balance from x-credits-limit and x-credits-remaining."""
    return UsageInfo(
        credits_limit=_int_header(headers, CREDITS_LIMIT_HEADER),
        credits_remaining=_int_header(headers, CREDITS_REMAINING_HEADER),
    )


def _retry_after(headers: Mapping[str, str]) -> float | None:
    text = (_header(headers, "retry-after") or "").strip()
    try:
        return float(text) if text else None
    except ValueError:
        return None


def polygon_param(ring: Sequence[tuple[float, float]]) -> str:
    """Return the polygon parameter: "lon lat,lon lat,...", longitude first, ring closed."""
    if len(ring) < 4 or tuple(ring[0]) != tuple(ring[-1]):
        raise ValueError("The polygon ring must have 4 or more points and be closed.")
    parts = []
    for lon, lat in ring:
        if not (-180.0 <= lon <= 180.0 and -90.0 <= lat <= 90.0):
            raise ValueError("A polygon point is outside the valid range. Use [longitude, latitude].")
        parts.append(f"{_coord(lon)} {_coord(lat)}")
    return ",".join(parts)


def _coord(value: float) -> str:
    text = f"{float(value):.6f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def search_params(request: SearchRequest) -> dict[str, str | int]:
    """Return the query parameters of a search request. The polygon goes in the parameter "polygon"."""
    params: dict[str, str | int] = {"searchType": SEARCH_TYPE}
    params.update(request.params)
    if request.ring is not None:
        params["polygon"] = polygon_param(request.ring)
    return params


def _decode_json(response: HttpResponse, what: str) -> Any:
    try:
        return json.loads(response.content)
    except (ValueError, UnicodeDecodeError):
        raise RealtyApiResponseError(f"The {what} response is not valid JSON.") from None


# ------------------------------------------------------------------------------------------ client


class RealtyApiRedfinClient:
    """The RealtyAPI Redfin client. One object can serve one run.

    http: ctx.http of the run, or another sender of scout.egress. The client never opens a connection.
    """

    key = PROVIDER_KEY
    credits_per_request = CREDITS_PER_REQUEST

    def __init__(self, http: HttpSender, api_key: ApiKey) -> None:
        if not isinstance(api_key, ApiKey):
            raise RealtyApiKeyError("The client needs an ApiKey object.")
        self._http = http
        self._key = api_key
        # Only the documented host. A test changes the transport of the egress client, never the host.
        self._base = BASE_URL

    def __repr__(self) -> str:
        return f"RealtyApiRedfinClient(base_url={self._base!r}, key=<hidden>)"

    def usage(self, response_headers: Mapping[str, str]) -> UsageInfo:
        return parse_usage(response_headers)

    async def _get(self, path: str, params: Mapping[str, str | int]) -> HttpResponse:
        headers = {"accept": "application/json", **self._key.header()}
        response = await self._http.request("GET", self._base + path, params=dict(params), headers=headers)
        if response.status_code != 200:
            usage = parse_usage(response.headers)
            retry = _retry_after(response.headers)
            log.warning(
                "RealtyAPI %s returned HTTP %s. Credits remaining: %s.",
                path,
                response.status_code,
                usage.credits_remaining,
            )
            raise RealtyApiHttpError(response.status_code, retry_after_s=retry, usage=usage)
        return response

    async def search(self, part: SearchPart, page: int = 1) -> SearchPage:
        """Send one search request for one page of a part. Return the valid rows.

        Raise SearchSchemaFailure when more than 2 percent of the rows fail. Then the page gives no rows.
        """
        if part.provider_key != PROVIDER_KEY:
            raise ValueError(f"The part {part.id} belongs to another provider.")
        page_result = await self.search_request(search_request(part, page))
        return replace(page_result, part_id=part.id, page=page)

    async def search_request(self, request: SearchRequest) -> SearchPage:
        """Send one prepared search request (see scout.connectors.search_parts.search_request)."""
        response = await self._get(request.path, search_params(request))
        usage = parse_usage(response.headers)
        data = _decode_json(response, "search")
        try:
            parsed: ParsedSearch = parse_search(data)
        except SearchSchemaFailure as exc:
            log.error(
                "RealtyAPI search %s failed the schema check: %s rows, %s rejects. Reasons: %s.",
                request.path,
                exc.row_count,
                len(exc.rejects),
                dict(exc.reason_counts.most_common(5)),
            )
            exc.raw = data
            exc.usage = usage
            raise
        if parsed.rejects or parsed.warnings:
            log.warning(
                "RealtyAPI search %s: %s rows, %s rejects, warnings %s.",
                request.path,
                parsed.row_count,
                len(parsed.rejects),
                dict(parsed.warnings),
            )
        return SearchPage(
            rows=parsed.rows,
            next_page=parsed.next_page,
            result_count=parsed.result_count,
            row_count=parsed.row_count,
            rejects=parsed.rejects,
            warnings=parsed.warnings,
            usage=usage,
            page=int(request.params.get("page", 1)),
        )

    async def detail(self, ref: ListingRef) -> DetailRecord:
        """Send one detail request. Raise DetailSchemaError when the response fails the schema check."""
        response = await self._get(
            DETAIL_PATH, {"property_id": ref.property_id, "listing_id": ref.listing_id}
        )
        usage = parse_usage(response.headers)
        data = _decode_json(response, "detail")
        try:
            details = parse_detail(data)
        except RedfinSchemaError as exc:
            log.error("RealtyAPI detail response failed the schema check: %s", exc)
            raise DetailSchemaError(str(exc)) from None
        warnings: list[str] = []
        # The detail response sends the IDs as int. The model gives strings (L4a section 3.2, item 3).
        if details.listing_id is not None and details.listing_id != ref.listing_id:
            warnings.append("detail_listing_id_differs")
        if details.property_id is not None and details.property_id != ref.property_id:
            warnings.append("detail_property_id_differs")
        if warnings:
            log.warning("RealtyAPI detail response warnings: %s.", ", ".join(warnings))
        return DetailRecord(
            ref=ref,
            details=details,
            payload=detail_subset(data["details"]),
            usage=usage,
            warnings=tuple(warnings),
        )
