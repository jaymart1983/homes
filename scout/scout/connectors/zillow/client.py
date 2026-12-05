"""RealtyAPI Zillow client: GET zillow.realtyapi.io/search/byaddress (work package Z-01).

The client sends each request through the request gate of the run (ctx.http). The order is:
GatedHttp (switches) -> BudgetedClient (credits, work package L2) -> SharedBalanceGuard -> egress client (L3).
In the worker, the BudgetedClient is the client of the run in scout.jobs.run_budget.RunBudgetEgress (L9b).
A run has exactly one BudgetedClient (connector.install_budget).
The client imports no HTTP library (CI check E-2).

Request (research/zillow-vs-redfin.md, first pull of 2026-11-14):
- location: a place name, for example "Salt Lake County, UT".
- listingStatus: For_Sale.
- listingType: By_Owner_and_Other (owner, 2026-11-20). The search returns only the homes that are not
  agent listings: owner posted (FSBO), new construction, foreclosures, foreclosed (bank owned),
  pre-foreclosures and auctions. Redfin has the agent listings. The client sends no listingTypeOptions,
  so the search returns each of these kinds. The RealtyAPI OpenAPI gives the values Any, By_Agent and
  By_Owner_and_Other (For_Sale only).
- listPriceRange: "min:<low>, max:<high>" in USD. Both ends are in the range.
- page: 1 to 5. Each page has 200 rows.
The key goes in the header x-realtyapi-key. The key never goes in a URL or a log line.

Shared balance: Redfin and Zillow requests use one RealtyAPI account. L2 corrects the credit count of a
provider from the balance header x-credits-remaining and the last balance of the same provider.
With two providers on one account, that correction would charge the Redfin credits to Zillow.
SharedBalanceGuard thus removes the balance header from the Zillow responses. Each Zillow search
request costs 1 credit, so the reservation of 1 credit is the real use. The guard also lowers the stored
balance of the other providers of the account by the Zillow credits, so their next balance drop is correct.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Protocol

from scout.connectors.zillow.slices import MAX_PAGES, Page, PriceSlice
from scout.ingest.connector import TransientError

PROVIDER_KEY = "realtyapi-zillow"
HOST = "zillow.realtyapi.io"
SEARCH_PATH = "/search/byaddress"
SEARCH_URL = f"https://{HOST}{SEARCH_PATH}"
KEY_HEADER = "x-realtyapi-key"
BALANCE_HEADER = "x-credits-remaining"
LISTING_STATUS = "For_Sale"
# Owner, 2026-11-20: the sweep reads only the homes that Redfin lacks. No full Zillow sweep.
LISTING_TYPE = "By_Owner_and_Other"
KEY_ENV = "SCOUT_REALTYAPI_KEY"
KEY_FILE_DEFAULT = "/run/secrets/realtyapi_key"
_TRANSIENT_STATUSES = frozenset({408, 500, 502, 503, 504})


class ZillowApiError(RuntimeError):
    """The Zillow search gave an answer that the run cannot use. The run stops with outcome "error"."""


class ZillowSchemaError(ZillowApiError):
    """The response has a structure that Scout does not know (schema check)."""


class ZillowKeyMissing(ZillowApiError):
    """The worker has no RealtyAPI key. No request left."""


class _Response(Protocol):
    status_code: int
    headers: Mapping[str, str]

    def json(self) -> Any: ...


class _Http(Protocol):
    async def get(self, url: str, **kwargs: Any) -> _Response: ...


class _Client(Protocol):
    async def request(
        self, method: str, url: str, *, provider_key: str, run_id: int | None, **kwargs: Any
    ) -> _Response: ...


def read_key(env: Mapping[str, str] | None = None) -> str:
    """Return the RealtyAPI key from SCOUT_REALTYAPI_KEY, SCOUT_REALTYAPI_KEY_FILE or the Docker secret.

    The error message never holds the key.
    """
    env = os.environ if env is None else env
    value = (env.get(KEY_ENV) or "").strip()
    if value:
        return value
    path = Path(env.get(f"{KEY_ENV}_FILE") or KEY_FILE_DEFAULT)
    try:
        value = path.read_text(encoding="utf-8").strip()
    except OSError:
        value = ""
    if not value:
        raise ZillowKeyMissing(
            f"The RealtyAPI key is missing. Set {KEY_ENV}_FILE or mount the secret realtyapi_key. "
            "No request left."
        )
    return value


def search_params(location: str, price: PriceSlice, page: int) -> dict[str, str | int]:
    """Return the query values of one search page."""
    if not 1 <= page <= MAX_PAGES:
        raise ValueError(f"The page number must be 1 to {MAX_PAGES}.")
    if not location.strip():
        raise ValueError("The search needs a location.")
    return {
        "location": location.strip(),
        "listingStatus": LISTING_STATUS,
        "listingType": LISTING_TYPE,
        "listPriceRange": f"min:{price.low}, max:{price.high}",
        "page": page,
    }


def _int_field(block: Mapping[str, Any], name: str) -> int:
    value = block.get(name)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ZillowSchemaError(f"The response field {name} is missing or is not a number.")
    return value


def parse_page(body: Any) -> Page:
    """Return the page of one response body. Raise ZillowSchemaError for an unknown structure."""
    if not isinstance(body, Mapping):
        raise ZillowSchemaError("The response body is not a JSON object.")
    results = body.get("searchResults")
    if not isinstance(results, list):
        raise ZillowSchemaError("The response has no list searchResults.")
    counts = body.get("resultsCount")
    pages = body.get("pagesInfo")
    if not isinstance(counts, Mapping) or not isinstance(pages, Mapping):
        raise ZillowSchemaError("The response has no resultsCount or no pagesInfo.")
    rows = []
    for item in results:
        if not isinstance(item, Mapping):
            raise ZillowSchemaError("An element of searchResults is not a JSON object.")
        prop = item.get("property")
        if item.get("resultType", "property") != "property" or not isinstance(prop, Mapping):
            continue
        rows.append(prop)
    total = _int_field(counts, "totalMatchingCount")
    return Page(
        total=total,
        total_pages=_int_field(pages, "totalPages") if total else 0,
        current_page=_int_field(pages, "currentPage") if total else 1,
        rows=rows,
    )


class ZillowClient:
    """Search pages of one run. http is ctx.http of the run (the request gate)."""

    def __init__(self, http: _Http, *, key: str) -> None:
        self._http = http
        self._key = key
        self.requests = 0

    def __repr__(self) -> str:
        return "ZillowClient(key=<hidden>)"

    async def page(self, location: str, price: PriceSlice, page: int) -> Page:
        """Read one page. Raise TransientError for a temporary server error, else ZillowApiError."""
        response = await self._http.get(
            SEARCH_URL, params=search_params(location, price, page), headers={KEY_HEADER: self._key}
        )
        self.requests += 1
        status = response.status_code
        if status in _TRANSIENT_STATUSES:
            raise TransientError(f"The Zillow search answered HTTP {status}. The queue can try again later.")
        if status == 402:
            raise ZillowApiError("The RealtyAPI account has no credits (HTTP 402). The run stops.")
        if status != 200:
            raise ZillowApiError(f"The Zillow search answered HTTP {status}. The run stops.")
        try:
            body = response.json()
        except ValueError as exc:
            raise ZillowSchemaError("The Zillow search response is not JSON.") from exc
        result = parse_page(body)
        if result.total and result.current_page != page:
            raise ZillowSchemaError(f"The response is page {result.current_page}, not page {page}.")
        return result


class _NoBalanceResponse:
    """A response with no vendor balance header. Each other part stays the same."""

    def __init__(self, inner: _Response) -> None:
        self._inner = inner
        self.status_code = inner.status_code
        self.headers = {k: v for k, v in inner.headers.items() if k.lower() != BALANCE_HEADER}

    def json(self) -> Any:
        return self._inner.json()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


# The other providers of the same RealtyAPI account have a key with this prefix.
ACCOUNT_PREFIX = "realtyapi-"
CREDITS_PER_SEARCH = 1

# Lower the last stored vendor balance of each other provider of the account by the Zillow credits.
# The row lock on jobs.provider is the lock that budget.settle() takes. Thus the two steps do not overlap.
_SIBLING_SQL = """
WITH locked AS (
  SELECT key FROM jobs.provider
   WHERE key LIKE %(prefix)s || '%%' AND key <> %(own)s
   ORDER BY key
     FOR UPDATE
), last AS (
  SELECT DISTINCT ON (u.provider_key) u.provider_key, u.day
    FROM jobs.provider_usage u JOIN locked ON locked.key = u.provider_key
   WHERE u.vendor_balance_at IS NOT NULL
   ORDER BY u.provider_key, u.vendor_balance_at DESC
)
UPDATE jobs.provider_usage u
   SET vendor_balance = greatest(0, u.vendor_balance - %(credits)s), updated_at = now()
  FROM last
 WHERE u.provider_key = last.provider_key AND u.day = last.day
"""


class _Pool(Protocol):
    def connection(self) -> Any: ...


class SharedBalanceGuard:
    """Egress client wrapper for the shared RealtyAPI account (see the module text).

    1. It removes the vendor balance header from each Zillow response.
    2. After each HTTP 200 response, it lowers the last stored balance of each other provider of the
       account (realtyapi-redfin, realtyapi-realtor) by the Zillow credits. Without this step, the next
       Redfin response would show a balance drop that includes the Zillow credits. L2 would then charge
       them to Redfin, and the L8 balance rule (more than 2 credits) would stop the Redfin provider.
    Rule that is not sure: RealtyAPI possibly also charges a credit for an error response. The guard
    lowers the balances only for HTTP 200.

    only_provider: the guard applies the two steps only to this provider. A request of each other provider
    passes with no change. The worker egress client serves each provider, so the worker sets it.
    None applies the steps to each request.
    """

    def __init__(
        self,
        inner: _Client,
        pool: _Pool | None = None,
        *,
        credits: int = CREDITS_PER_SEARCH,
        only_provider: str | None = None,
    ) -> None:
        self.inner = inner
        self.pool = pool
        self.credits = credits
        self.only_provider = only_provider

    async def request(
        self, method: str, url: str, *, provider_key: str, run_id: int | None, **kwargs: Any
    ) -> Any:
        response = await self.inner.request(method, url, provider_key=provider_key, run_id=run_id, **kwargs)
        if self.only_provider is not None and provider_key != self.only_provider:
            return response
        if self.pool is not None and response.status_code == 200 and self.credits > 0:
            await self.rebase_siblings(provider_key)
        return _NoBalanceResponse(response)

    async def aclose(self) -> None:
        """Close the inner client. The worker closes its egress client through this wrapper."""
        aclose = getattr(self.inner, "aclose", None)
        if aclose is not None:
            await aclose()

    async def rebase_siblings(self, provider_key: str) -> None:
        """Lower the stored balance of each other provider of the account by the credits of one request."""
        assert self.pool is not None
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute(
                _SIBLING_SQL, {"prefix": ACCOUNT_PREFIX, "own": provider_key, "credits": self.credits}
            )
