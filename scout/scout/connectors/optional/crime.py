"""Optional crime layer (work package OPT-LAYERS, PLAN.md section 13.9 and question Q9).

The connector imports the crime layers of scout/data/ref_layers_optional.yaml into core.ref_layer and
core.ref_feature. The import code and its rules are the code of REF-01 (scout.connectors.ref_layers).

Differences from a reference layer:
1. A crime layer has a time window: {field, days}. The id request asks only for the features with a
   date in the last <days> days. An older feature leaves the layer at the next complete import.
2. The seed stores no address, no case number and no name.

The provider opt-crime-boise is off after install. The schedule optional.crime_boise is off too.
Only scout.egress opens a connection. The connector sends each request through ctx.http.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from scout.connectors.ref_layers import (
    FIELD_RE,
    ArcGISError,
    ArcGISRefLayerConnector,
    CatalogError,
    LayerCatalog,
    LayerSpec,
    find_data_file,
    parse_catalog,
)
from scout.ingest.context import RunContext
from scout.ingest.registry import register_connector
from scout.jobs.kinds import register_schedule_kind

CATALOG_FILE_NAME = "ref_layers_optional.yaml"
KEY = "opt-crime-boise"
SCHEDULE_KIND = "optional.crime_boise"
BOISE_LAYER = "crime_boise"
MAX_WINDOW_DAYS = 365
# A crime layer must not store these fields. The catalog check of REF-01 refuses owner and contact fields.
DENIED_FIELDS = frozenset({"incidentaddress", "address", "drnumber", "casenumber", "case_number", "globalid"})


@dataclass(frozen=True)
class Window:
    """The time window of a crime layer."""

    field: str
    days: int

    def where(self) -> str:
        """Return the ArcGIS where clause. The field and the day count come from the checked seed only."""
        return f"{self.field} >= CURRENT_TIMESTAMP - INTERVAL '{self.days}' DAY"


@dataclass(frozen=True)
class CrimeCatalog:
    catalog: LayerCatalog
    windows: Mapping[str, Window]


def _window(entry: Mapping[str, Any]) -> Window:
    where = f"Layer {entry.get('key')}"
    raw = entry.get("window")
    if not isinstance(raw, Mapping):
        raise CatalogError(f"{where}: a crime layer needs a window with field and days.")
    name, days = raw.get("field"), raw.get("days")
    if not isinstance(name, str) or not FIELD_RE.match(name):
        raise CatalogError(f"{where}: the window field is not a valid field name.")
    if name not in (entry.get("out_fields") or []):
        raise CatalogError(f"{where}: out_fields must include the window field.")
    if not isinstance(days, int) or isinstance(days, bool) or not 1 <= days <= MAX_WINDOW_DAYS:
        raise CatalogError(f"{where}: the window days must be a whole number from 1 to {MAX_WINDOW_DAYS}.")
    return Window(name, days)


def parse_crime_catalog(data: Any) -> CrimeCatalog:
    """Check the content of the crime catalog. Raise CatalogError on an error."""
    catalog = parse_catalog(data)
    windows: dict[str, Window] = {}
    for entry in data["layers"]:
        for name in entry["out_fields"]:
            if name.lower() in DENIED_FIELDS:
                raise CatalogError(f"Layer {entry['key']}: a crime layer must not store the field {name}.")
        if entry["geometry"] != "point":
            raise CatalogError(f"Layer {entry['key']}: a crime layer must have point geometry.")
        windows[entry["key"]] = _window(entry)
    return CrimeCatalog(catalog, windows)


def load_crime_catalog(path: Path | None = None) -> CrimeCatalog:
    path = path or find_data_file(CATALOG_FILE_NAME)
    with path.open(encoding="utf-8") as fh:
        return parse_crime_catalog(yaml.safe_load(fh))


class _CrimeLayers(ArcGISRefLayerConnector):
    """Base of a crime connector. The key, the source slug and the provider key are equal."""

    max_duration_s = 1800.0

    def __init__(self, crime_catalog: CrimeCatalog | None = None) -> None:
        super().__init__(crime_catalog.catalog if crime_catalog else None)
        self._crime = crime_catalog

    @property
    def crime_catalog(self) -> CrimeCatalog:
        if self._crime is None:
            self._crime = load_crime_catalog()
        return self._crime

    @property
    def catalog(self) -> LayerCatalog:
        return self.crime_catalog.catalog

    async def _fetch_ids(self, ctx: RunContext, layer: LayerSpec) -> list[int]:
        """Ask for the object ids of the features in the box and in the time window."""
        west, south, east, north = layer.extent
        body = await self._get_json(
            ctx,
            layer,
            {
                "where": self.crime_catalog.windows[layer.key].where(),
                "geometry": f"{west},{south},{east},{north}",
                "geometryType": "esriGeometryEnvelope",
                "inSR": "4326",
                "spatialRel": "esriSpatialRelIntersects",
                "returnIdsOnly": "true",
                "f": "json",
            },
        )
        raw_ids = body.get("objectIds") or []
        if not isinstance(raw_ids, list) or not all(
            isinstance(i, int) and not isinstance(i, bool) for i in raw_ids
        ):
            raise ArcGISError(f"The id list of the layer {layer.key} is not a list of whole numbers.")
        ids = sorted(set(raw_ids))
        ctx.log.info("The layer %s has %s features in the box and the time window.", layer.key, len(ids))
        return ids


@register_connector
class BoiseCrime(_CrimeLayers):
    key = KEY
    source_slug = KEY
    provider_key = KEY


register_schedule_kind(SCHEDULE_KIND, KEY)
