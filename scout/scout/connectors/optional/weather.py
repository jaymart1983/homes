"""Optional weather layer from the National Weather Service API (work package OPT-LAYERS).

The connector reads the grid forecast of each point of the seed file scout/data/optional_layers.yaml
and writes one map point for each forecast point to core.ref_feature (layer weather_forecast).

Rules:
1. The provider row nws-weather is off after install. The schedule row optional.weather is off too.
2. Each request goes through ctx.http, thus through scout.egress. The connector imports no HTTP client.
3. The API needs no key. The egress client sends the User-Agent of Scout.
4. One request covers one point: GET /gridpoints/<office>/<x>,<y>/forecast. The seed file holds the
   grid cell of each point, so a run sends no /points request.
5. The service often returns HTTP 500 or 503 for one grid cell for a short time. The connector then
   skips the point and keeps its old forecast. The run is then not complete and removes no point.
6. The stored forecast holds the first periods only: name, time, temperature, wind, short text and
   the chance of precipitation. The connector stores no icon URL.
7. The connector counts the requests of the day in the ledger. It stops at DAILY_LIMIT requests.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from scout.connectors.events_common import check_daily_limit
from scout.connectors.optional.common import (
    LayerInfo,
    SeedError,
    done_candidate,
    done_item,
    feature_candidate,
    load_seed,
    point,
)
from scout.connectors.ref_layers import DONE_SUFFIX
from scout.egress.http import EgressNetworkError
from scout.ingest.connector import AreaRef, Candidate, Connector, RawItem, RejectRecord
from scout.ingest.context import RunContext
from scout.ingest.registry import register_connector
from scout.jobs.kinds import register_schedule_kind

log = logging.getLogger(__name__)

KEY = "nws-weather"
SCHEDULE_KIND = "optional.weather"
LAYER_KEY = "weather_forecast"
API_HOST = "api.weather.gov"
DAILY_LIMIT = 120
MAX_POINTS = 12
MAX_PERIODS = 14
_KEY_RE = re.compile(r"^[a-z][a-z0-9-]{0,39}$")
_OFFICE_RE = re.compile(r"^[A-Z]{3}$")
# Statuses that mean "this grid cell has no forecast now". The point keeps its old forecast.
SKIP_STATUSES = frozenset({404, 500, 502, 503, 504})


class WeatherError(RuntimeError):
    """The weather service returned a response that the connector cannot use."""


@dataclass(frozen=True)
class ForecastPoint:
    key: str
    name: str
    lat: float
    lon: float
    office: str
    grid_x: int
    grid_y: int

    @property
    def url(self) -> str:
        return f"https://{API_HOST}/gridpoints/{self.office}/{self.grid_x},{self.grid_y}/forecast"


@dataclass(frozen=True)
class WeatherConfig:
    points: tuple[ForecastPoint, ...]
    periods: int

    @property
    def extent(self) -> tuple[float, float, float, float]:
        margin = 0.05
        return (
            min(p.lon for p in self.points) - margin,
            min(p.lat for p in self.points) - margin,
            max(p.lon for p in self.points) + margin,
            max(p.lat for p in self.points) + margin,
        )


def _whole(value: Any, low: int, high: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def _number(value: Any, low: float, high: float) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and low <= value <= high


def parse_config(seed: Mapping[str, Any]) -> WeatherConfig:
    """Check the weather part of the seed file. Raise SeedError for a bad value."""
    raw = seed.get("weather")
    if not isinstance(raw, Mapping):
        raise SeedError("The seed file needs the part weather.")
    entries = raw.get("points")
    if not isinstance(entries, list) or not 1 <= len(entries) <= MAX_POINTS:
        raise SeedError(f"weather: points must be a list of 1 to {MAX_POINTS} points.")
    points = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            raise SeedError("weather: each point must be a mapping.")
        key, name, office = entry.get("key"), entry.get("name"), entry.get("office")
        if not isinstance(key, str) or not _KEY_RE.match(key):
            raise SeedError(f"weather: the point key {key!r} is not valid.")
        if not isinstance(name, str) or not name.strip():
            raise SeedError(f"weather point {key}: the name must be a text that is not empty.")
        if not isinstance(office, str) or not _OFFICE_RE.match(office):
            raise SeedError(f"weather point {key}: the office must be 3 upper-case letters.")
        if not _number(entry.get("lat"), -90, 90) or not _number(entry.get("lon"), -180, 180):
            raise SeedError(f"weather point {key}: lat and lon must be valid WGS 84 numbers.")
        if not _whole(entry.get("grid_x"), 0, 999) or not _whole(entry.get("grid_y"), 0, 999):
            raise SeedError(f"weather point {key}: grid_x and grid_y must be whole numbers from 0 to 999.")
        points.append(
            ForecastPoint(
                key,
                name.strip(),
                float(entry["lat"]),
                float(entry["lon"]),
                office,
                entry["grid_x"],
                entry["grid_y"],
            )
        )
    if len({p.key for p in points}) != len(points):
        raise SeedError("weather: a point key occurs two times.")
    periods = raw.get("periods")
    if not _whole(periods, 1, MAX_PERIODS):
        raise SeedError(f"weather: periods must be a whole number from 1 to {MAX_PERIODS}.")
    return WeatherConfig(tuple(points), periods)


def layer_info(config: WeatherConfig) -> LayerInfo:
    return LayerInfo(
        key=LAYER_KEY,
        name="Weather forecast",
        source=KEY,
        url=f"https://{API_HOST}/gridpoints/",
        attribution="National Weather Service (NOAA)",
        note="Forecast of the grid cell at the point.",
        extent=config.extent,
        map_style={
            "type": "circle",
            "color": "#2c7bb6",
            "label_field": "label",
            "popup": [
                {"field": "short", "label": "Now"},
                {"field": "updated_at", "label": "Updated", "kind": "datetime"},
                {"field": "periods", "label": "Forecast", "kind": "periods"},
            ],
        },
    )


def _iso(value: Any) -> str | None:
    """Return the text when it is an ISO date and time with an offset, else None."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return value if parsed.tzinfo is not None else None


def _text(value: Any, limit: int) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip()[:limit]


def trim_periods(body: Any, limit: int) -> tuple[str | None, list[dict[str, Any]]]:
    """Return the update time and the first periods of a forecast response.

    Raise WeatherError for a body with no period list. A period with no name or no temperature is not used.
    """
    props = body.get("properties") if isinstance(body, Mapping) else None
    periods = props.get("periods") if isinstance(props, Mapping) else None
    if not isinstance(periods, list):
        raise WeatherError("The forecast response has no period list.")
    out: list[dict[str, Any]] = []
    for period in periods:
        if len(out) >= limit:
            break
        if not isinstance(period, Mapping):
            continue
        name = _text(period.get("name"), 40)
        temperature = period.get("temperature")
        if name is None or not _number(temperature, -150, 150):
            continue
        unit = period.get("temperatureUnit")
        chance = period.get("probabilityOfPrecipitation")
        chance = chance.get("value") if isinstance(chance, Mapping) else None
        out.append(
            {
                "name": name,
                "start": _iso(period.get("startTime")),
                "is_daytime": period.get("isDaytime") is True,
                "temperature": round(float(temperature)),
                "unit": unit if unit in ("F", "C") else "F",
                "wind": " ".join(
                    t
                    for t in (_text(period.get("windSpeed"), 30), _text(period.get("windDirection"), 5))
                    if t
                )
                or None,
                "short": _text(period.get("shortForecast"), 120),
                "precipitation": round(float(chance)) if _number(chance, 0, 100) else None,
            }
        )
    return _iso(props.get("updateTime")), out


@dataclass(frozen=True)
class DoneRequest:
    """The end of the layer. It sends no request."""


@register_connector
class NwsWeatherConnector(Connector):
    """Grid forecast of each seed point. One run sends one request for each point."""

    key = KEY
    source_slug = KEY
    provider_key = KEY
    run_kind = "pull"
    max_duration_s = 600.0

    def __init__(self, config: WeatherConfig | None = None) -> None:
        self._config = config
        self._fetched = 0

    @property
    def config(self) -> WeatherConfig:
        if self._config is None:
            self._config = parse_config(load_seed())
        return self._config

    @property
    def layer(self) -> LayerInfo:
        return layer_info(self.config)

    def plan(self, area: AreaRef | None, params: Mapping[str, Any]) -> Sequence[Any]:
        self._fetched = 0
        return [*self.config.points, DoneRequest()]

    async def fetch(self, ctx: RunContext, request: Any) -> Iterable[RawItem]:
        expected = len(self.config.points)
        if isinstance(request, DoneRequest):
            complete = self._fetched == expected
            if complete:
                ctx.mark_complete()
            else:
                ctx.log.warning(
                    "The weather run got %s of %s points. The other points keep the old forecast.",
                    self._fetched,
                    expected,
                )
            return [done_item(self.layer, expected, self._fetched, complete)]
        await check_daily_limit(ctx.http.pool, KEY, DAILY_LIMIT)
        try:
            response = await ctx.http.get(request.url, headers={"Accept": "application/geo+json"})
        except EgressNetworkError as exc:
            ctx.log.warning(
                "The weather point %s got no complete response (%s).", request.key, type(exc).__name__
            )
            return []
        status = response.status_code
        if status in SKIP_STATUSES:
            ctx.log.warning("The weather service returned HTTP %s for the point %s.", status, request.key)
            return []
        if status != 200:
            raise WeatherError(f"The weather service returned HTTP {status} for the point {request.key}.")
        try:
            body = response.json()  # type: ignore[attr-defined]
        except ValueError:
            raise WeatherError(f"The forecast of the point {request.key} is not JSON.") from None
        updated, periods = trim_periods(body, self.config.periods)
        if not periods:
            ctx.log.warning("The forecast of the point %s has no period.", request.key)
            return []
        self._fetched += 1
        return [
            RawItem(
                external_id=f"{LAYER_KEY}:{request.key}",
                payload={
                    "name": request.name,
                    "lat": request.lat,
                    "lon": request.lon,
                    "updated": updated,
                    "periods": periods,
                },
                source_url=request.url,
            )
        ]

    def normalize(self, raw: RawItem) -> Sequence[Candidate]:
        payload = raw.payload
        if not isinstance(payload, Mapping):
            raise RejectRecord("The raw record has no JSON object.")
        if raw.external_id == LAYER_KEY + DONE_SUFFIX:
            try:
                return [done_candidate(self.layer, payload)]
            except ValueError as exc:
                raise RejectRecord(str(exc)) from exc
        prefix, sep, key = raw.external_id.partition(":")
        if prefix != LAYER_KEY or not sep or not key:
            raise RejectRecord("The raw external id is not a weather point id.")
        periods = payload.get("periods")
        lat, lon = payload.get("lat"), payload.get("lon")
        if not isinstance(periods, list) or not periods or not isinstance(periods[0], Mapping):
            raise RejectRecord("The weather point has no forecast period.")
        if not _number(lat, -90, 90) or not _number(lon, -180, 180):
            raise RejectRecord("The weather point has no valid point.")
        first = periods[0]
        props = {
            "temperature": first.get("temperature"),
            "unit": first.get("unit"),
            "label": f"{first.get('temperature')}°{first.get('unit')}",
            "short": first.get("short"),
            "updated_at": payload.get("updated"),
            "periods": [dict(p) for p in periods if isinstance(p, Mapping)],
        }
        name = payload.get("name")
        return [
            feature_candidate(
                self.layer, key, name if isinstance(name, str) else None, point(lon, lat), props
            )
        ]


register_schedule_kind(SCHEDULE_KIND, KEY)
