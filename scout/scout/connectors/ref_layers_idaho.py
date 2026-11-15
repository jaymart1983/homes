"""Idaho hazard reference layers (work package PC-5, subsystem-property-context.md sections 2 and 10).

Five connectors, one for each source. Each connector imports the layers of its source from
scout/data/ref_layers_idaho.yaml into core.ref_layer and core.ref_feature. The import code and its rules
are the code of REF-01 (scout/scout/connectors/ref_layers.py).

| Connector        | Layer |
|------------------|-------|
| ref-fema-ada     | FEMA NFHL flood zones (layer 28) in the Ada County box |
| ref-ada          | Ada County Wildland_Urban_Fire_Interface |
| ref-boise        | City of Boise WildlandUrbanInterface |
| ref-fema-nri     | FEMA National Risk Index census tracts, version 1.20 |
| ref-usgs         | USGS Quaternary faults, layer "Idaho" |

The connector key, the source slug and the provider key are equal. Migration 0430_pc_5_hazards.sql adds
the provider rows (off after install), the core.source rows and the yearly schedule rows (off after install).
The schedule kinds start with "ref_layers_idaho.". The Utah schedule kinds of REF-01 start with "ref_layers.".

Only scout.egress opens a connection. The connectors send each request through ctx.http.
scout/scout/records/hazards.py reads the stored layers. It sends no request.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any, ClassVar

import yaml

from scout.connectors.ref_layers import (
    ArcGISRefLayerConnector,
    CatalogError,
    LayerCatalog,
    find_data_file,
    load_catalog,
)
from scout.ingest.registry import register_connector
from scout.jobs.kinds import register_schedule_kind

CATALOG_FILE_NAME = "ref_layers_idaho.yaml"

# Layer keys of scout/data/ref_layers_idaho.yaml that scout/scout/records/hazards.py reads.
FLOOD_LAYER = "fema_flood_zones_ada"
ADA_WUI_LAYER = "ada_wildfire_wui"
BOISE_WUI_LAYER = "boise_wildfire_wui"
NRI_TRACT_LAYER = "nri_tracts_ada"
FAULT_LAYER = "usgs_faults_idaho"


def load_idaho_catalog(path: Path | None = None) -> LayerCatalog:
    """Read and check the Idaho catalog file. The default is scout/data/ref_layers_idaho.yaml."""
    return load_catalog(path or find_data_file(CATALOG_FILE_NAME))


def info_urls(path: Path | None = None) -> dict[str, str]:
    """Return the data set page (info_url) of each layer of the Idaho catalog file.

    The design asks for each service URL in the seed. The url value holds the service URL.
    The info_url value holds the page of the data set for a person. Raise CatalogError when one is missing.
    """
    path = path or find_data_file(CATALOG_FILE_NAME)
    with path.open(encoding="utf-8") as fh:
        data: Any = yaml.safe_load(fh)
    found: dict[str, str] = {}
    for entry in data.get("layers") or []:
        if not isinstance(entry, Mapping):
            raise CatalogError("Each layer entry must be a mapping.")
        url = entry.get("info_url")
        if not isinstance(url, str) or not url.startswith("https://"):
            raise CatalogError(f"Layer {entry.get('key')}: info_url must be an https URL.")
        found[str(entry.get("key"))] = url
    return found


class _IdahoRefLayers(ArcGISRefLayerConnector):
    """Base of the Idaho connectors. The key, the source slug and the provider key are equal."""

    key: ClassVar[str]

    @property
    def catalog(self) -> LayerCatalog:
        if self._catalog is None:
            self._catalog = load_idaho_catalog(self.catalog_path)
        return self._catalog


@register_connector
class FemaFloodZonesAda(_IdahoRefLayers):
    key = "ref-fema-ada"
    source_slug = "ref-fema-ada"
    provider_key = "ref-fema-ada"


@register_connector
class AdaWildfire(_IdahoRefLayers):
    key = "ref-ada"
    source_slug = "ref-ada"
    provider_key = "ref-ada"


@register_connector
class BoiseWildfire(_IdahoRefLayers):
    key = "ref-boise"
    source_slug = "ref-boise"
    provider_key = "ref-boise"


@register_connector
class FemaRiskIndex(_IdahoRefLayers):
    key = "ref-fema-nri"
    source_slug = "ref-fema-nri"
    provider_key = "ref-fema-nri"


@register_connector
class UsgsFaults(_IdahoRefLayers):
    key = "ref-usgs"
    source_slug = "ref-usgs"
    provider_key = "ref-usgs"


IDAHO_CONNECTORS: tuple[type[_IdahoRefLayers], ...] = (
    FemaFloodZonesAda,
    AdaWildfire,
    BoiseWildfire,
    FemaRiskIndex,
    UsgsFaults,
)
# Schedule kind of each connector. Migration 0430 adds the schedule rows (off after install).
SCHEDULE_KINDS = {
    "ref_layers_idaho.fema_ada": "ref-fema-ada",
    "ref_layers_idaho.ada": "ref-ada",
    "ref_layers_idaho.boise": "ref-boise",
    "ref_layers_idaho.fema_nri": "ref-fema-nri",
    "ref_layers_idaho.usgs": "ref-usgs",
}
for _kind, _connector in SCHEDULE_KINDS.items():
    register_schedule_kind(_kind, _connector)
