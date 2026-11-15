"""Parcel sources for the matcher of PC-2 (work package PC-4).

Each source satisfies scout.records.match.ParcelSource: query_apn() and query_point().
The matcher sends the attribute query first when the listing has an APN. Then the point query.
Then the 5 m buffer query.

- LayerSource: one layer (Lehi LIR, Ada County, or one Salt Lake layer).
- SaltLakeSource: the county layer slco_parcels, plus the city layer slc_parcels for Salt Lake City
  parcels. It applies the precedence rule of subsystem-property-context.md section 5.2.

All requests go through a ParcelHttp. EgressParcelHttp sends them through scout.egress:
GatedHttp (switches, block rule) -> BudgetedClient (daily budget) -> EgressHttpClient (deny list,
allowlist, path prefixes, per-host gap, ledger). This module imports no HTTP library.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, Protocol

from psycopg_pool import AsyncConnectionPool

from scout.connectors.parcels.geometry import distance_m
from scout.connectors.parcels.layers import ADA, ADA_PARCELS, LEHI_LIR, SLC_PARCELS, SLCO, SLCO_PARCELS, UTAH
from scout.connectors.parcels.layers import ParcelLayer as Layer
from scout.connectors.parcels.query import (
    Feature,
    ParcelQueryError,
    QueryResult,
    attribute_params,
    buffer_params,
    check_host_rule,
    parse_response,
    point_params,
)
from scout.egress.allowlist import EgressDenied
from scout.egress.http import EgressNetworkError
from scout.ingest.gate import EgressClient, GatedHttp
from scout.ingest.provider_state import SendRefused
from scout.records.match import ParcelRow

log = logging.getLogger(__name__)

# A buffer result may be this much farther than the buffer. It covers the error of the local projection.
BUFFER_TOLERANCE_M = 0.5


class ParcelHttp(Protocol):
    """Sends one GET query to the query endpoint of a layer. Returns the status and the body bytes."""

    async def fetch(self, layer: Layer, params: Sequence[tuple[str, str]]) -> tuple[int, bytes]: ...


class EgressParcelHttp:
    """ParcelHttp over scout.egress. It keeps one GatedHttp for each provider of the run.

    client: an EgressHttpClient, or a BudgetedClient around it. The gate checks the provider switches
    before each request and applies the block rule (HTTP 403 or 429) after each response.
    """

    def __init__(self, pool: AsyncConnectionPool, client: EgressClient, *, run_id: int | None) -> None:
        self._pool = pool
        self._client = client
        self._run_id = run_id
        self._gates: dict[str, GatedHttp] = {}

    @property
    def requests_made(self) -> int:
        return sum(g.requests_made for g in self._gates.values())

    async def fetch(self, layer: Layer, params: Sequence[tuple[str, str]]) -> tuple[int, bytes]:
        gate = self._gates.get(layer.provider_key)
        if gate is None:
            gate = GatedHttp(
                self._pool, provider_key=layer.provider_key, run_id=self._run_id, client=self._client
            )
            self._gates[layer.provider_key] = gate
        response = await gate.request("GET", layer.query_url, params=list(params))
        return response.status_code, bytes(getattr(response, "content", b""))


@dataclass
class FetchLog:
    """What the sources of one listing fetched: features for raw.record, errors and counts."""

    features: list[tuple[Layer, Feature]] = field(default_factory=list)
    errors: list[ParcelQueryError] = field(default_factory=list)
    queries: int = 0
    rejects: int = 0


def _now() -> datetime:
    return datetime.now(UTC)


class LayerSource:
    """ParcelSource for one layer."""

    def __init__(
        self,
        layer: Layer,
        http: ParcelHttp,
        *,
        fetch_log: FetchLog | None = None,
        clock: Callable[[], datetime] = _now,
    ) -> None:
        self.layer = layer
        self._http = http
        self.log = fetch_log if fetch_log is not None else FetchLog()
        self._clock = clock

    async def _query(self, params: Sequence[tuple[str, str]]) -> tuple[QueryResult, datetime]:
        key = self.layer.key
        check_host_rule(self.layer.host, params)
        self.log.queries += 1
        try:
            status, body = await self._http.fetch(self.layer, params)
        except (EgressDenied, SendRefused) as exc:
            error = ParcelQueryError(key, "refused", f"{type(exc).__name__}: {exc}")
            self.log.errors.append(error)
            raise error from None
        except EgressNetworkError as exc:
            error = ParcelQueryError(key, "network", f"{type(exc).__name__}: {exc}")
            self.log.errors.append(error)
            raise error from None
        fetched_at = self._clock()
        try:
            result = parse_response(key, status, body, self.layer.keep_fields)
        except ParcelQueryError as error:
            self.log.errors.append(error)
            log.warning("Parcel layer %s gave an error: %s", key, error)
            raise
        if result.exceeded:
            log.warning(
                "Parcel layer %s has more rows than one page. The query uses the first page only.", key
            )
        self.log.features.extend((self.layer, f) for f in result.features)
        return result, fetched_at

    def _rows(
        self,
        result: QueryResult,
        fetched_at: datetime,
        *,
        point: tuple[float, float] | None = None,
        buffer_m: float = 0.0,
    ) -> list[ParcelRow]:
        rows: list[ParcelRow] = []
        for feature in result.features:
            try:
                row = self.layer.to_row(feature.attributes, fetched_at)
            except ValueError as exc:
                self.log.rejects += 1
                log.warning(
                    "Parcel layer %s: one feature has no usable parcel number. %s", self.layer.key, exc
                )
                continue
            if point is not None and buffer_m <= 0:
                # The server returned only parcels that intersect the point.
                row = replace(row, contains_point=True, distance_m=0.0)
            elif point is not None and feature.rings:
                d = distance_m(feature.rings, point[0], point[1])
                if d > buffer_m + BUFFER_TOLERANCE_M:
                    continue
                row = replace(row, contains_point=d == 0.0, distance_m=round(d, 2))
            rows.append(row)
        return rows

    async def query_apn(self, apn_norm: str) -> Sequence[ParcelRow]:
        result, at = await self._query(attribute_params(self.layer.id_field, apn_norm, self.layer.out_fields))
        return self._rows(result, at)

    async def query_point(self, lon: float, lat: float, buffer_m: float) -> Sequence[ParcelRow]:
        if buffer_m <= 0:
            params = point_params(lon, lat, self.layer.out_fields)
        else:
            params = buffer_params(self.layer.host, lon, lat, buffer_m, self.layer.out_fields)
        result, at = await self._query(params)
        return self._rows(result, at, point=(lon, lat), buffer_m=buffer_m)


def merge_city(county: ParcelRow, city: ParcelRow | None) -> ParcelRow:
    """Add the Salt Lake City fields to a county row (precedence rule 2).

    Only ZONING, OVERLAYS, FP100YR, WUI, Landmark_Site, the unit and the city change date come from the
    city row. The value, land value, taxable value and tax rate stay the values of the county row.
    """
    if city is None:
        return county
    flags = dict(county.flags)
    for k, v in city.flags.items():
        if k not in ("source_layer", "value_source"):
            flags[k] = v
    flags["context_layer"] = "slc_parcels"
    values = dict(county.values)
    zoning = city.values.get("zoning")
    if zoning is not None:
        values["zoning"] = zoning
    return replace(county, unit=county.unit or city.unit, values=values, flags=flags)


class SaltLakeSource:
    """ParcelSource for Salt Lake County. In Salt Lake City it also queries the city layer.

    - The county layer gives the values. The city layer gives zoning and flags (precedence rules 1 and 2).
    - When the county layer fails, the source uses the city value fields for Salt Lake City parcels
      (rule 3). The flag value_source then names slc_parcels. After one county failure the source
      does not query the county layer again for this listing.
    - A county layer failure is a response error or a network error. The request left the process.
    - A refused county request (kind "refused") is not a layer failure. A provider switch, a pause,
      a block or a budget stopped the request. The source raises ParcelQueryError and sends no city query.
    - Outside Salt Lake City a county failure raises ParcelQueryError.
    """

    def __init__(
        self,
        http: ParcelHttp,
        *,
        in_slc: bool,
        fetch_log: FetchLog | None = None,
        clock: Callable[[], datetime] = _now,
    ) -> None:
        self.log = fetch_log if fetch_log is not None else FetchLog()
        self.county = LayerSource(SLCO_PARCELS, http, fetch_log=self.log, clock=clock)
        self.city = LayerSource(SLC_PARCELS, http, fetch_log=self.log, clock=clock) if in_slc else None
        self.county_failed = False

    async def _combine(self, call: Callable[[LayerSource], Any]) -> Sequence[ParcelRow]:
        county_rows: Sequence[ParcelRow] | None = None
        county_error: ParcelQueryError | None = None
        if not self.county_failed:
            try:
                county_rows = await call(self.county)
            except ParcelQueryError as exc:
                if self.city is None or exc.kind == "refused":
                    # A refused request did not leave. A local switch or a budget stopped it.
                    # This is not a layer failure, thus rule 3 does not apply.
                    raise
                self.county_failed = True
                county_error = exc
                log.warning(
                    "The Salt Lake County layer failed. The source uses the Salt Lake City value fields."
                )
        if self.city is None:
            assert county_rows is not None
            return county_rows
        try:
            city_rows = await call(self.city)
        except ParcelQueryError as city_error:
            if county_rows is None:
                # Both layers failed. Both errors are in the fetch log.
                raise (county_error or city_error) from None
            return county_rows
        if county_rows is None:
            # Rule 3: the county layer failed. The city value fields apply.
            return city_rows
        by_apn = {r.apn_norm: r for r in city_rows}
        return [merge_city(r, by_apn.get(r.apn_norm)) for r in county_rows]

    async def query_apn(self, apn_norm: str) -> Sequence[ParcelRow]:
        return await self._combine(lambda s: s.query_apn(apn_norm))

    async def query_point(self, lon: float, lat: float, buffer_m: float) -> Sequence[ParcelRow]:
        return await self._combine(lambda s: s.query_point(lon, lat, buffer_m))


def build_source(
    county_fips: str,
    http: ParcelHttp,
    *,
    in_slc: bool = False,
    clock: Callable[[], datetime] = _now,
) -> LayerSource | SaltLakeSource:
    """Return the parcel source of a county. in_slc selects the Salt Lake City layer too."""
    if county_fips == SLCO:
        return SaltLakeSource(http, in_slc=in_slc, clock=clock)
    if in_slc:
        raise ValueError("in_slc is valid only for Salt Lake County (49035).")
    if county_fips == UTAH:
        return LayerSource(LEHI_LIR, http, clock=clock)
    if county_fips == ADA:
        return LayerSource(ADA_PARCELS, http, clock=clock)
    raise ValueError(f"The county FIPS code {county_fips!r} has no parcel layer.")
