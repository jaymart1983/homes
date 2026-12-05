"""Optional air quality layer from the U.S. EPA AirNow API (work package OPT-LAYERS).

The connector reads the newest AQI values of the monitors in two boxes (Salt Lake County with Lehi,
and Ada County) and writes one map point for each monitor to core.ref_feature (layer air_quality).

Rules:
1. The provider row airnow is off after install. The schedule row optional.air_quality is off too.
2. Each request goes through ctx.http, thus through scout.egress. The connector imports no HTTP client.
3. The AirNow API needs a free key. The key comes from SCOUT_AIRNOW_API_KEY or from the file in
   SCOUT_AIRNOW_API_KEY_FILE (default /run/secrets/airnow_key). Without a key the run stops before
   the first request.
4. The key goes only in the query value API_KEY. The raw record keeps a source URL with no key.
   The egress ledger keeps the host only.
5. One request covers one box. The request asks for the last hours of the seed file. The newest value
   of each monitor and each parameter wins.
6. The AQI of a monitor is the highest AQI of its parameters. The category comes from the AQI
   (the U.S. EPA scale), not from the response.
7. A value of -999 or a value outside 0 to 500 means "no value". A monitor with no value gets no point.
8. The connector counts the requests of the day in the ledger. It stops at DAILY_LIMIT requests.
9. AirNow data are preliminary. The layer note says so.
10. The layer shows live values, so a complete run is the truth. The count of monitors with a value changes
    for normal reasons. Thus a complete run sets allow_shrink: the shrink guard of the reference layer
    sink does not keep old values. A run with a failed box is not complete and removes no point.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

from scout.connectors.events_common import check_daily_limit
from scout.connectors.optional.common import (
    KeyMissing,
    LayerInfo,
    SeedError,
    check_extent,
    done_candidate,
    done_item,
    feature_candidate,
    load_seed,
    point,
    read_secret,
)
from scout.connectors.ref_layers import DONE_SUFFIX
from scout.ingest.connector import AreaRef, Candidate, Connector, RawItem, RejectRecord, TransientError
from scout.ingest.context import RunContext
from scout.ingest.registry import register_connector
from scout.jobs.kinds import register_schedule_kind

log = logging.getLogger(__name__)

KEY = "airnow"
SCHEDULE_KIND = "optional.air_quality"
LAYER_KEY = "air_quality"
API_HOST = "www.airnowapi.org"
API_URL = f"https://{API_HOST}/aq/data/"
KEY_ENV = "SCOUT_AIRNOW_API_KEY"
KEY_FILE_ENV = "SCOUT_AIRNOW_API_KEY_FILE"
DEFAULT_KEY_FILE = "/run/secrets/airnow_key"
# AirNow keys are a UUID in upper case. The check permits letters, digits and "-" only.
_KEY_RE = re.compile(r"^[A-Za-z0-9-]{16,64}$")
_SITE_RE = re.compile(r"^[A-Za-z0-9]{1,24}$")
_BOX_KEY_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
PARAMETERS = frozenset({"OZONE", "PM25", "PM10", "CO", "NO2", "SO2"})
DAILY_LIMIT = 100
MAX_ROWS = 5000
MAX_HOURS = 24
# Upper AQI value of each category of the U.S. EPA scale.
CATEGORIES: tuple[tuple[int, int, str], ...] = (
    (50, 1, "Good"),
    (100, 2, "Moderate"),
    (150, 3, "Unhealthy for sensitive groups"),
    (200, 4, "Unhealthy"),
    (300, 5, "Very unhealthy"),
    (500, 6, "Hazardous"),
)
CATEGORY_COLORS = {
    "1": "#00a651",
    "2": "#e6c700",
    "3": "#ff7e00",
    "4": "#e0282e",
    "5": "#8f3f97",
    "6": "#7e0023",
}


class AirNowError(RuntimeError):
    """The AirNow API returned a response that the connector cannot use."""


def aqi_category(aqi: int) -> tuple[int, str]:
    """Return the category number and name of an AQI value from 0 to 500."""
    for upper, number, name in CATEGORIES:
        if aqi <= upper:
            return number, name
    raise ValueError("The AQI value is more than 500.")


def to_aqi(value: Any) -> int | None:
    """Return the AQI of one cell, or None for no value (-999, a bad type or a value outside 0 to 500)."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if value != value or not 0 <= value <= 500:
        return None
    return int(round(value))


@dataclass(frozen=True)
class Box:
    key: str
    extent: tuple[float, float, float, float]


@dataclass(frozen=True)
class AirConfig:
    boxes: tuple[Box, ...]
    parameters: tuple[str, ...]
    hours: int

    @property
    def extent(self) -> tuple[float, float, float, float]:
        return (
            min(b.extent[0] for b in self.boxes),
            min(b.extent[1] for b in self.boxes),
            max(b.extent[2] for b in self.boxes),
            max(b.extent[3] for b in self.boxes),
        )


def parse_config(seed: Mapping[str, Any]) -> AirConfig:
    """Check the air_quality part of the seed file. Raise SeedError for a bad value."""
    raw = seed.get("air_quality")
    if not isinstance(raw, Mapping):
        raise SeedError("The seed file needs the part air_quality.")
    entries = raw.get("boxes")
    if not isinstance(entries, list) or not 1 <= len(entries) <= 6:
        raise SeedError("air_quality: boxes must be a list of 1 to 6 boxes.")
    boxes = []
    for entry in entries:
        if not isinstance(entry, Mapping) or not isinstance(entry.get("key"), str):
            raise SeedError("air_quality: each box needs a key and an extent.")
        if not _BOX_KEY_RE.match(entry["key"]):
            raise SeedError(f"air_quality: the box key {entry['key']!r} is not valid.")
        boxes.append(Box(entry["key"], check_extent(entry.get("extent"), f"air_quality box {entry['key']}")))
    if len({b.key for b in boxes}) != len(boxes):
        raise SeedError("air_quality: a box key occurs two times.")
    params = raw.get("parameters")
    if not isinstance(params, list) or not params or not set(params) <= PARAMETERS:
        raise SeedError(f"air_quality: parameters must be a list from {sorted(PARAMETERS)}.")
    hours = raw.get("hours")
    if not isinstance(hours, int) or isinstance(hours, bool) or not 1 <= hours <= MAX_HOURS:
        raise SeedError(f"air_quality: hours must be a whole number from 1 to {MAX_HOURS}.")
    return AirConfig(tuple(boxes), tuple(params), hours)


def layer_info(config: AirConfig) -> LayerInfo:
    return LayerInfo(
        key=LAYER_KEY,
        name="Air quality (AQI now)",
        source=KEY,
        url=API_URL,
        attribution="U.S. EPA AirNow and its partner agencies",
        note="Preliminary data. Not fully verified.",
        extent=config.extent,
        map_style={
            "type": "circle",
            "color_field": "category",
            "colors": CATEGORY_COLORS,
            "label_field": "aqi",
            "popup": [
                {"field": "aqi", "label": "AQI"},
                {"field": "category_name", "label": "Level"},
                {"field": "parameter", "label": "Main pollutant"},
                {"field": "observed_at", "label": "Time", "kind": "datetime"},
                {"field": "agency", "label": "Agency"},
            ],
        },
    )


@dataclass(frozen=True)
class BoxRequest:
    box: Box
    start: datetime
    end: datetime

    def query(self, parameters: Sequence[str]) -> dict[str, str]:
        """Return the query values with no key."""
        west, south, east, north = self.box.extent
        return {
            "startDate": self.start.strftime("%Y-%m-%dT%H"),
            "endDate": self.end.strftime("%Y-%m-%dT%H"),
            "parameters": ",".join(parameters),
            "BBOX": f"{west},{south},{east},{north}",
            "dataType": "A",
            "format": "application/json",
            "verbose": "1",
            "monitorType": "0",
            "includerawconcentrations": "0",
        }

    def public_url(self, parameters: Sequence[str]) -> str:
        """Return the URL with no key. The raw record keeps this URL."""
        return f"{API_URL}?{urlencode(self.query(parameters))}"


@dataclass(frozen=True)
class DoneRequest:
    """The end of the layer. It sends no request."""


def _utc_text(value: Any) -> str | None:
    """Return the observation time as ISO text with "Z", or None for a bad value."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.strptime(value.strip()[:16], "%Y-%m-%dT%H:%M")
    except ValueError:
        return None
    return parsed.strftime("%Y-%m-%dT%H:%MZ")


def group_rows(rows: Any, box: Box) -> dict[str, dict[str, Any]]:
    """Return one entry for each monitor of an AirNow response: site code -> name, point and readings.

    The newest reading of each parameter wins. A row with a bad point, a point outside the box or
    no AQI value is not used.
    """
    if not isinstance(rows, list):
        raise AirNowError("The AirNow response is not a list.")
    if len(rows) > MAX_ROWS:
        raise AirNowError(f"The AirNow response has more than {MAX_ROWS} rows.")
    west, south, east, north = box.extent
    sites: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, Mapping):
            raise AirNowError("A row of the AirNow response is not an object.")
        lat, lon = row.get("Latitude"), row.get("Longitude")
        if isinstance(lat, bool) or isinstance(lon, bool):
            continue
        if not isinstance(lat, int | float) or not isinstance(lon, int | float):
            continue
        if not (west <= lon <= east and south <= lat <= north):
            continue
        aqi = to_aqi(row.get("AQI"))
        when = _utc_text(row.get("UTC"))
        parameter = row.get("Parameter")
        if aqi is None or when is None or not isinstance(parameter, str) or not parameter.strip():
            continue
        code = row.get("IntlAQSCode") or row.get("FullAQSCode")
        code = str(code).strip() if code is not None else ""
        if not _SITE_RE.match(code):
            code = f"p{abs(round(lat * 1000)):05d}x{abs(round(lon * 1000)):06d}"
        site = sites.setdefault(
            code,
            {
                "site": str(row.get("SiteName") or "").strip()[:120] or None,
                "agency": str(row.get("AgencyName") or "").strip()[:160] or None,
                "lat": round(float(lat), 6),
                "lon": round(float(lon), 6),
                "readings": {},
            },
        )
        name = parameter.strip()[:20]
        old = site["readings"].get(name)
        if old is None or when > old["utc"]:
            site["readings"][name] = {"aqi": aqi, "utc": when}
    return sites


@register_connector
class AirNowConnector(Connector):
    """Newest AQI of each monitor. One run sends one request for each box."""

    key = KEY
    source_slug = KEY
    provider_key = KEY
    run_kind = "pull"
    max_duration_s = 600.0

    def __init__(
        self,
        config: AirConfig | None = None,
        env: Mapping[str, str] | None = None,
        now: datetime | None = None,
    ) -> None:
        self._config = config
        self._env = env
        self._now = now
        self._seen: set[str] = set()
        self._boxes_done = 0

    @property
    def config(self) -> AirConfig:
        if self._config is None:
            self._config = parse_config(load_seed())
        return self._config

    @property
    def layer(self) -> LayerInfo:
        return layer_info(self.config)

    def plan(self, area: AreaRef | None, params: Mapping[str, Any]) -> Sequence[Any]:
        now = (self._now or datetime.now(UTC)).astimezone(UTC).replace(minute=0, second=0, microsecond=0)
        start = now - timedelta(hours=self.config.hours)
        # The end hour is the next hour, so that the current hour is in the window.
        end = now + timedelta(hours=1)
        self._seen = set()
        self._boxes_done = 0
        return [*(BoxRequest(box, start, end) for box in self.config.boxes), DoneRequest()]

    async def fetch(self, ctx: RunContext, request: Any) -> Iterable[RawItem]:
        if isinstance(request, DoneRequest):
            complete = self._boxes_done == len(self.config.boxes)
            if complete:
                ctx.mark_complete()
                # Rule 10: the sink reads allow_shrink from the params of the run.
                ctx.params = {**ctx.params, "allow_shrink": True}
            return [done_item(self.layer, len(self._seen), len(self._seen), complete)]
        key = read_secret(KEY_ENV, KEY_FILE_ENV, DEFAULT_KEY_FILE, _KEY_RE, self._env)
        if key is None:
            raise KeyMissing(
                f"No AirNow API key. Set {KEY_ENV} or put the key in the file of {KEY_FILE_ENV} "
                f"(default {DEFAULT_KEY_FILE}). The run sent no request."
            )
        await check_daily_limit(ctx.http.pool, KEY, DAILY_LIMIT)
        query = request.query(self.config.parameters)
        response = await ctx.http.get(API_URL, params={**query, "API_KEY": key})
        status = response.status_code
        if status >= 500:
            raise TransientError(f"The AirNow API returned HTTP {status}. Try the run again later.")
        if status != 200:
            raise AirNowError(f"The AirNow API returned HTTP {status}. The key can be wrong.")
        try:
            body = response.json()  # type: ignore[attr-defined]
        except ValueError:
            raise AirNowError("The AirNow API response is not JSON. The key can be wrong.") from None
        if isinstance(body, Mapping):
            # The API reports a bad key or a bad query as an object with WebServiceError.
            raise AirNowError("The AirNow API returned an error object. Check the key and the query.")
        sites = group_rows(body, request.box)
        self._boxes_done += 1
        items: list[RawItem] = []
        for code in sorted(sites):
            if code in self._seen:
                continue
            self._seen.add(code)
            items.append(
                RawItem(
                    external_id=f"{LAYER_KEY}:{code}",
                    payload=sites[code],
                    source_url=request.public_url(self.config.parameters),
                )
            )
        ctx.log.info("The AirNow box %s has %s monitors with a value.", request.box.key, len(items))
        return items

    def normalize(self, raw: RawItem) -> Sequence[Candidate]:
        payload = raw.payload
        if not isinstance(payload, Mapping):
            raise RejectRecord("The raw record has no JSON object.")
        if raw.external_id == LAYER_KEY + DONE_SUFFIX:
            try:
                return [done_candidate(self.layer, payload)]
            except ValueError as exc:
                raise RejectRecord(str(exc)) from exc
        prefix, sep, code = raw.external_id.partition(":")
        if prefix != LAYER_KEY or not sep or not code:
            raise RejectRecord("The raw external id is not an air quality monitor id.")
        readings = payload.get("readings")
        lat, lon = payload.get("lat"), payload.get("lon")
        if not isinstance(readings, Mapping) or not readings:
            raise RejectRecord("The monitor has no reading.")
        if not isinstance(lat, int | float) or not isinstance(lon, int | float):
            raise RejectRecord("The monitor has no point.")
        values: dict[str, int] = {}
        times: dict[str, str] = {}
        for name, reading in readings.items():
            aqi = to_aqi(reading.get("aqi")) if isinstance(reading, Mapping) else None
            when = reading.get("utc") if isinstance(reading, Mapping) else None
            if aqi is not None and isinstance(when, str):
                values[str(name)] = aqi
                times[str(name)] = when
        if not values:
            raise RejectRecord("The monitor has no valid AQI value.")
        main = max(sorted(values), key=lambda n: values[n])
        number, label = aqi_category(values[main])
        props = {
            "aqi": values[main],
            "category": str(number),
            "category_name": label,
            "parameter": main,
            "observed_at": times[main],
            "agency": payload.get("agency"),
            "readings": values,
        }
        site = payload.get("site")
        return [
            feature_candidate(
                self.layer, code, site if isinstance(site, str) else None, point(lon, lat), props
            )
        ]


register_schedule_kind(SCHEDULE_KIND, KEY)
