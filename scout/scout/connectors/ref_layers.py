"""Reference layer import from ArcGIS layers (work package REF-01, proposal-data-first.md section 7.5).

This module holds the parts that each reference-layer connector uses:

- The layer catalog: a YAML seed file (scout/data/ref_layers.yaml) with one entry for each layer.
- ArcGISRefLayerConnector: the base class of a connector that imports the layers of one source.
- RefFeatureSink: the sink of the entity type "ref_feature". It writes core.ref_layer and core.ref_feature.

Rules of one import run:
1. The run imports the layers of one source. The plan has three request kinds for each layer:
   the id list, the feature chunks and the end of the layer.
2. The id request asks for the object ids of each feature that touches the catalog box (returnIdsOnly).
   The chunk requests then ask for the features by object id, as GeoJSON in WGS 84.
   This paging needs no exceededTransferLimit flag, and the run knows the expected count.
3. The plan is lazy. The chunk requests come from the id list that the id request stored.
   The connector holds one chunk at a time. But the runner (scout.ingest.runner, function _pull) keeps
   each fetched feature in memory until the data transaction. Thus the memory of a run grows with the
   size of the layers. A layer with large polygons sets max_offset_deg and a small chunk_size.
4. A chunk answer that is larger than the response limit of scout.egress is not a transient error.
   The connector splits the object id list in two and sends each half.
   One feature alone that is too large stops the run with ArcGISError.
5. A layer is complete only when these two conditions are true:
   - The count of returned features with a usable geometry equals the count of ids.
   - The count of features that the run wrote equals the count of ids. The sink counts the rows.
   Only a complete layer removes the old features that the run did not see, and sets the import time.
6. A complete layer with fewer than half of its earlier features stops the run (shrink guard).
   A complete layer with no feature also stops the run, if the layer had one feature or more.
   The run keeps no partial data. The params value allow_shrink = true permits the change.
7. A feature that a person locked or added stays. A hidden feature stays hidden.

Only scout.egress opens a connection. The connector sends each request through ctx.http.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

import yaml
from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from scout.egress.http import EgressNetworkError, EgressResponseTooLarge
from scout.ingest.connector import (
    AreaRef,
    Candidate,
    Connector,
    RawItem,
    RejectRecord,
    TransientError,
)
from scout.ingest.context import RunContext
from scout.ingest.sinks import SinkResult, register_sink

log = logging.getLogger(__name__)

CATALOG_FILE_NAME = "ref_layers.yaml"
ENTITY_TYPE = "ref_feature"
LAYER_GROUPS = frozenset({"transit", "hazard", "boundary", "school", "other"})
GEOMETRY_TYPES: Mapping[str, frozenset[str]] = {
    "point": frozenset({"Point", "MultiPoint"}),
    "line": frozenset({"LineString", "MultiLineString"}),
    "polygon": frozenset({"Polygon", "MultiPolygon"}),
}
KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
SOURCE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
FIELD_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
URL_RE = re.compile(r"^https://[a-z0-9.-]+(/[A-Za-z0-9_.-]+)+/(FeatureServer|MapServer)/\d+$")
# No owner, applicant or contact field can reach storage. Same pattern as core.gis_layer (migration 0320).
DENIED_FIELD_RE = re.compile(r"owner|own_|care_|applicant|contact|phone|e_?mail|mgr", re.I)
MAX_CHUNK = 2000
DONE_SUFFIX = "#done"
GEOMETRY_PRECISION = 6
# Largest permitted max_offset_deg: 0.001 degrees is about 100 m.
MAX_OFFSET_DEG = 0.001
# The ratio rule of the shrink guard applies to a layer with this many features or more.
SHRINK_MIN_FEATURES = 10
SHRINK_RATIO = 0.5
TRANSIENT_ARCGIS_CODES = frozenset({429, 500, 502, 503, 504})


class CatalogError(ValueError):
    """The layer catalog file is not valid."""


class ArcGISError(RuntimeError):
    """The ArcGIS server returned an error or a body that the import cannot read."""


class ResponseTooLargeError(ArcGISError):
    """The response is larger than the response limit of scout.egress. The same request cannot pass later."""


class LayerShrinkError(RuntimeError):
    """A complete layer has far fewer features than before. The run stops and keeps the old features."""


# ---------------------------------------------------------------- catalog


@dataclass(frozen=True)
class LayerSpec:
    """One layer of the catalog."""

    key: str
    name: str
    group: str
    source: str
    url: str
    geometry: str
    id_field: str
    out_fields: tuple[str, ...]
    chunk_size: int
    timeout_s: float
    attribution: str
    extent: tuple[float, float, float, float]
    name_field: str | None = None
    note: str | None = None
    map_style: Mapping[str, Any] = field(default_factory=dict)
    refresh_days: int = 365
    #: maxAllowableOffset of the chunk requests in degrees. The server removes vertices closer than this.
    max_offset_deg: float | None = None

    @property
    def query_url(self) -> str:
        return self.url + "/query"

    def meta(self) -> dict[str, Any]:
        """Return the layer values that the sink writes to core.ref_layer."""
        return {
            "key": self.key,
            "name": self.name,
            "group": self.group,
            "source": self.source,
            "url": self.url,
            "attribution": self.attribution,
            "note": self.note,
            "map_style": dict(self.map_style),
            "refresh_days": self.refresh_days,
            "extent": list(self.extent),
        }


@dataclass(frozen=True)
class LayerCatalog:
    """All layers of one catalog file."""

    extent: tuple[float, float, float, float]
    layers: tuple[LayerSpec, ...]

    def get(self, key: str) -> LayerSpec | None:
        for layer in self.layers:
            if layer.key == key:
                return layer
        return None

    def for_source(self, source: str) -> list[LayerSpec]:
        return [layer for layer in self.layers if layer.source == source]


def find_data_file(name: str) -> Path:
    """Return the path of a seed file.

    The order: the folder in SCOUT_DATA_DIR, the folder scout/data of the project, /opt/scout/data (image).
    """
    folders: list[Path] = []
    env = os.environ.get("SCOUT_DATA_DIR")
    if env:
        folders.append(Path(env))
    folders.append(Path(__file__).resolve().parents[2] / "data")
    folders.append(Path("/opt/scout/data"))
    for folder in folders:
        path = folder / name
        if path.is_file():
            return path
    raise FileNotFoundError(f"The seed file {name} is not in {', '.join(str(f) for f in folders)}.")


def _extent(value: Any, where: str) -> tuple[float, float, float, float]:
    if not isinstance(value, list) or len(value) != 4:
        raise CatalogError(f"{where}: the extent must be a list of 4 numbers [west, south, east, north].")
    try:
        west, south, east, north = (float(v) for v in value)
    except (TypeError, ValueError) as exc:
        raise CatalogError(f"{where}: the extent must hold numbers only.") from exc
    if not all(math.isfinite(v) for v in (west, south, east, north)):
        raise CatalogError(f"{where}: the extent must hold finite numbers.")
    if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
        raise CatalogError(f"{where}: the extent is not a valid WGS 84 box.")
    return west, south, east, north


def _text(entry: Mapping[str, Any], name: str, where: str, *, required: bool = True) -> str | None:
    value = entry.get(name)
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip():
        raise CatalogError(f"{where}: the value {name} must be a text that is not empty.")
    return value.strip()


def _layer(entry: Any, index: int, extent: tuple[float, float, float, float]) -> LayerSpec:
    where = f"Layer {index + 1}"
    if not isinstance(entry, Mapping):
        raise CatalogError(f"{where}: the entry must be a mapping.")
    key = _text(entry, "key", where)
    assert key is not None
    where = f"Layer {key}"
    if not KEY_RE.match(key):
        raise CatalogError(f"{where}: the key must match {KEY_RE.pattern}.")
    group = _text(entry, "group", where)
    if group not in LAYER_GROUPS:
        raise CatalogError(f"{where}: the group must be one of {sorted(LAYER_GROUPS)}.")
    source = _text(entry, "source", where)
    assert source is not None
    if not SOURCE_RE.match(source):
        raise CatalogError(f"{where}: the source must match {SOURCE_RE.pattern}.")
    url = _text(entry, "url", where)
    assert url is not None
    if not URL_RE.match(url):
        raise CatalogError(f"{where}: the url must be an https ArcGIS layer URL that ends with the layer id.")
    geometry = _text(entry, "geometry", where)
    if geometry not in GEOMETRY_TYPES:
        raise CatalogError(f"{where}: the geometry must be one of {sorted(GEOMETRY_TYPES)}.")
    fields = entry.get("out_fields")
    if not isinstance(fields, list) or not fields:
        raise CatalogError(f"{where}: out_fields must be a list that is not empty.")
    for name in fields:
        if not isinstance(name, str) or not FIELD_RE.match(name):
            raise CatalogError(f"{where}: the field {name!r} is not a valid field name.")
        if DENIED_FIELD_RE.search(name):
            raise CatalogError(f"{where}: the field {name} can hold personal data. Remove it.")
    if len(set(fields)) != len(fields):
        raise CatalogError(f"{where}: out_fields has a field two times.")
    id_field = _text(entry, "id_field", where)
    if id_field not in fields:
        raise CatalogError(f"{where}: out_fields must include the id_field.")
    name_field = _text(entry, "name_field", where, required=False)
    if name_field is not None and name_field not in fields:
        raise CatalogError(f"{where}: out_fields must include the name_field.")
    chunk = entry.get("chunk_size")
    if not isinstance(chunk, int) or isinstance(chunk, bool) or not 1 <= chunk <= MAX_CHUNK:
        raise CatalogError(f"{where}: chunk_size must be a whole number from 1 to {MAX_CHUNK}.")
    timeout = entry.get("timeout_s", 60)
    if not isinstance(timeout, int | float) or isinstance(timeout, bool) or not 1 <= timeout <= 600:
        raise CatalogError(f"{where}: timeout_s must be a number from 1 to 600.")
    refresh = entry.get("refresh_days", 365)
    if not isinstance(refresh, int) or isinstance(refresh, bool) or not 1 <= refresh <= 3650:
        raise CatalogError(f"{where}: refresh_days must be a whole number from 1 to 3650.")
    offset = entry.get("max_offset_deg")
    if offset is not None and (
        not isinstance(offset, int | float)
        or isinstance(offset, bool)
        or not math.isfinite(offset)
        or not 0 < offset <= MAX_OFFSET_DEG
    ):
        raise CatalogError(
            f"{where}: max_offset_deg must be a number above 0 and not above {MAX_OFFSET_DEG}."
        )
    style = entry.get("map_style", {})
    if not isinstance(style, Mapping):
        raise CatalogError(f"{where}: map_style must be a mapping.")
    return LayerSpec(
        key=key,
        name=str(_text(entry, "name", where)),
        group=str(group),
        source=source,
        url=url,
        geometry=str(geometry),
        id_field=str(id_field),
        out_fields=tuple(fields),
        chunk_size=chunk,
        timeout_s=float(timeout),
        attribution=str(_text(entry, "attribution", where)),
        extent=_extent(entry["extent"], where) if "extent" in entry else extent,
        name_field=name_field,
        note=_text(entry, "note", where, required=False),
        map_style=dict(style),
        refresh_days=refresh,
        max_offset_deg=None if offset is None else float(offset),
    )


def parse_catalog(data: Any) -> LayerCatalog:
    """Check the content of a catalog file and return the catalog. Raise CatalogError on an error."""
    if not isinstance(data, Mapping):
        raise CatalogError("The catalog must be a mapping.")
    if data.get("version") != 1:
        raise CatalogError("The catalog must have version 1.")
    extent = _extent(data.get("extent"), "The catalog")
    entries = data.get("layers")
    if not isinstance(entries, list) or not entries:
        raise CatalogError("The catalog must have a list of layers.")
    layers = tuple(_layer(entry, i, extent) for i, entry in enumerate(entries))
    keys = [layer.key for layer in layers]
    if len(set(keys)) != len(keys):
        raise CatalogError("The catalog has a layer key two times.")
    return LayerCatalog(extent=extent, layers=layers)


def load_catalog(path: Path | None = None) -> LayerCatalog:
    """Read and check a catalog file. The default is scout/data/ref_layers.yaml."""
    path = path or find_data_file(CATALOG_FILE_NAME)
    with path.open(encoding="utf-8") as fh:
        return parse_catalog(yaml.safe_load(fh))


# ---------------------------------------------------------------- connector


@dataclass(frozen=True)
class IdsRequest:
    """Request kind 1: the object ids of the features in the box."""

    layer: LayerSpec


@dataclass(frozen=True)
class ChunkRequest:
    """Request kind 2: the features with these object ids."""

    layer: LayerSpec
    object_ids: tuple[int, ...]


@dataclass(frozen=True)
class DoneRequest:
    """Request kind 3: the end of a layer. It sends no request. It gives the layer end record."""

    layer: LayerSpec


def split_external_id(external_id: str) -> tuple[str, str | None]:
    """Return the layer key and the feature id of a raw external id.

    The feature id is None for a layer end record.
    """
    if external_id.endswith(DONE_SUFFIX) and ":" not in external_id:
        return external_id[: -len(DONE_SUFFIX)], None
    key, sep, feature_id = external_id.partition(":")
    if not sep or not feature_id:
        raise RejectRecord("The raw external id has no layer key and feature id.")
    return key, feature_id


def _geometry_ok(geometry: Any, kind: str) -> bool:
    if not isinstance(geometry, Mapping):
        return False
    if geometry.get("type") not in GEOMETRY_TYPES[kind]:
        return False
    coords = geometry.get("coordinates")
    return isinstance(coords, list) and bool(coords)


class ArcGISRefLayerConnector(Connector):
    """Base class of a connector that imports the catalog layers of one source.

    A subclass sets key, source_slug and provider_key. The three values are equal.
    The params of a run can hold these values:
    - layers: a list of layer keys. The run imports only these layers.
      The default is each layer of the source.
    - allow_shrink: true permits a layer with fewer than half of its earlier features, or with no feature.
    """

    run_kind: ClassVar[str] = "import"
    max_duration_s: ClassVar[float] = 2 * 3600.0
    #: The catalog file. None means scout/data/ref_layers.yaml.
    catalog_path: ClassVar[Path | None] = None

    def __init__(self, catalog: LayerCatalog | None = None) -> None:
        self._catalog = catalog
        self._ids: dict[str, list[int]] = {}
        self._fetched: dict[str, int] = {}
        self._seen: dict[str, set[str]] = {}
        self._planned: set[str] = set()
        self._complete: set[str] = set()

    @property
    def catalog(self) -> LayerCatalog:
        if self._catalog is None:
            self._catalog = load_catalog(self.catalog_path)
        return self._catalog

    def layers_for_run(self, params: Mapping[str, Any]) -> list[LayerSpec]:
        """Return the layers of the run. Raise ValueError for an unknown layer key."""
        own = self.catalog.for_source(self.source_slug)
        wanted = params.get("layers")
        if wanted is None:
            return own
        if not isinstance(wanted, list) or not all(isinstance(k, str) for k in wanted):
            raise ValueError("The params value layers must be a list of layer keys.")
        known = {layer.key for layer in own}
        unknown = sorted(set(wanted) - known)
        if unknown:
            raise ValueError(f"The source {self.source_slug} has no layer {', '.join(unknown)}.")
        return [layer for layer in own if layer.key in set(wanted)]

    def plan(self, area: AreaRef | None, params: Mapping[str, Any]) -> Iterator[Any]:  # type: ignore[override]
        """Return the lazy request list of the run. It sends no request.

        The chunk requests of a layer come after fetch() stored the id list of the layer.
        """
        layers = self.layers_for_run(params)
        self._planned = {layer.key for layer in layers}
        return self._requests(layers)

    def _requests(self, layers: Sequence[LayerSpec]) -> Iterator[Any]:
        for layer in layers:
            yield IdsRequest(layer)
            ids = self._ids.get(layer.key)
            if ids is None:
                raise RuntimeError(
                    f"The id list of the layer {layer.key} is not known. "
                    "The runner must read the plan lazily."
                )
            for start in range(0, len(ids), layer.chunk_size):
                yield ChunkRequest(layer, tuple(ids[start : start + layer.chunk_size]))
            yield DoneRequest(layer)

    async def fetch(self, ctx: RunContext, request: Any) -> Iterable[RawItem]:
        if isinstance(request, IdsRequest):
            self._ids[request.layer.key] = await self._fetch_ids(ctx, request.layer)
            self._fetched[request.layer.key] = 0
            self._seen[request.layer.key] = set()
            return []
        if isinstance(request, ChunkRequest):
            return await self._fetch_chunk(ctx, request)
        if isinstance(request, DoneRequest):
            return [self._done_item(ctx, request.layer)]
        raise TypeError(f"The request kind {type(request).__name__} is not known.")

    async def _get_json(self, ctx: RunContext, layer: LayerSpec, params: Mapping[str, str]) -> dict[str, Any]:
        try:
            response = await ctx.http.get(layer.query_url, params=dict(params), timeout_s=layer.timeout_s)
        except EgressResponseTooLarge as exc:
            # The same request gives the same size. Thus this error is not transient.
            raise ResponseTooLargeError(
                f"The response for the layer {layer.key} is larger than the response limit."
            ) from exc
        except EgressNetworkError as exc:
            raise TransientError(
                f"The request for the layer {layer.key} got no complete response ({type(exc).__name__})."
            ) from exc
        status = response.status_code
        if status >= 500:
            raise TransientError(f"The server of the layer {layer.key} returned HTTP {status}.")
        if status >= 400:
            raise ArcGISError(f"The server of the layer {layer.key} returned HTTP {status}.")
        try:
            body = response.json()  # type: ignore[attr-defined]
        except ValueError as exc:
            raise ArcGISError(f"The response for the layer {layer.key} is not JSON.") from exc
        if not isinstance(body, dict):
            raise ArcGISError(f"The response for the layer {layer.key} is not a JSON object.")
        error = body.get("error")
        if error is not None:
            code = error.get("code") if isinstance(error, Mapping) else None
            text = f"The server of the layer {layer.key} returned the ArcGIS error code {code}."
            if code in TRANSIENT_ARCGIS_CODES:
                raise TransientError(text)
            raise ArcGISError(text)
        return body

    async def _fetch_ids(self, ctx: RunContext, layer: LayerSpec) -> list[int]:
        west, south, east, north = layer.extent
        body = await self._get_json(
            ctx,
            layer,
            {
                "where": "1=1",
                "geometry": f"{west},{south},{east},{north}",
                "geometryType": "esriGeometryEnvelope",
                "inSR": "4326",
                "spatialRel": "esriSpatialRelIntersects",
                "returnIdsOnly": "true",
                "f": "json",
            },
        )
        # An id answer always has the two keys. A 200 response with another shape is not an empty layer.
        if "objectIds" not in body or "objectIdFieldName" not in body:
            raise ArcGISError(f"The response for the layer {layer.key} is not an object id list.")
        raw_ids = body["objectIds"]
        if raw_ids is None:
            # ArcGIS returns null for an empty result.
            raw_ids = []
        if not isinstance(raw_ids, list) or not all(
            isinstance(i, int) and not isinstance(i, bool) for i in raw_ids
        ):
            raise ArcGISError(f"The id list of the layer {layer.key} is not a list of whole numbers.")
        ids = sorted(set(raw_ids))
        ctx.log.info("The layer %s has %s features in the box.", layer.key, len(ids))
        return ids

    def _chunk_params(self, layer: LayerSpec, object_ids: Sequence[int]) -> dict[str, str]:
        params = {
            "objectIds": ",".join(str(i) for i in object_ids),
            "outFields": ",".join(layer.out_fields),
            "returnGeometry": "true",
            "outSR": "4326",
            "geometryPrecision": str(GEOMETRY_PRECISION),
            "f": "geojson",
        }
        if layer.max_offset_deg is not None:
            # Fixed notation. The text of a small float can have an exponent.
            params["maxAllowableOffset"] = f"{layer.max_offset_deg:.8f}".rstrip("0")
        return params

    async def _chunk_features(
        self, ctx: RunContext, layer: LayerSpec, object_ids: Sequence[int]
    ) -> list[Any]:
        """Return the features with these object ids.

        If the answer is larger than the response limit, split the id list in two and send each half.
        """
        try:
            body = await self._get_json(ctx, layer, self._chunk_params(layer, object_ids))
        except ResponseTooLargeError:
            if len(object_ids) <= 1:
                raise ResponseTooLargeError(
                    f"The feature {object_ids[0]} of the layer {layer.key} is larger than "
                    "the response limit. "
                    "Set a larger max_offset_deg for the layer in the catalog."
                ) from None
            middle = len(object_ids) // 2
            ctx.log.warning(
                "A chunk of %s features of the layer %s is larger than the response limit. "
                "The run sends two smaller requests.",
                len(object_ids),
                layer.key,
            )
            first = await self._chunk_features(ctx, layer, object_ids[:middle])
            return first + await self._chunk_features(ctx, layer, object_ids[middle:])
        features = body.get("features")
        if body.get("type") != "FeatureCollection" or not isinstance(features, list):
            raise ArcGISError(f"The response for the layer {layer.key} is not a GeoJSON feature collection.")
        return features

    def _usable(self, layer: LayerSpec, feature: Mapping[str, Any]) -> bool:
        """Return true if normalize() accepts the geometry of the feature."""
        return _geometry_ok(feature.get("geometry"), layer.geometry)

    async def _fetch_chunk(self, ctx: RunContext, request: ChunkRequest) -> list[RawItem]:
        layer = request.layer
        features = await self._chunk_features(ctx, layer, request.object_ids)
        wanted = set(request.object_ids)
        items: list[RawItem] = []
        usable = 0
        for feature in features:
            if not isinstance(feature, dict):
                raise ArcGISError(f"A feature of the layer {layer.key} is not a JSON object.")
            oid = feature.get("id")
            if isinstance(oid, int) and oid not in wanted:
                continue
            feature_id = self._feature_id(layer, feature)
            # A feature with no usable geometry stays a raw item, so that the run records the reject.
            # It does not count. Thus its layer is not complete.
            usable += int(self._usable(layer, feature))
            items.append(
                RawItem(external_id=f"{layer.key}:{feature_id}", payload=feature, source_url=layer.url)
            )
        if usable < len(items):
            ctx.log.warning(
                "The layer %s: %s features have no usable geometry.", layer.key, len(items) - usable
            )
        self._fetched[layer.key] += usable
        return items

    def _feature_id(self, layer: LayerSpec, feature: Mapping[str, Any]) -> str:
        """Return the external id of a feature: the id_field value, else the object id.

        A second feature with the same id_field value in one run gets "<value>#<object id>".
        """
        props = feature.get("properties")
        value = props.get(layer.id_field) if isinstance(props, Mapping) else None
        oid = feature.get("id")
        if value is None or (isinstance(value, str) and not value.strip()):
            if oid is None:
                raise ArcGISError(f"A feature of the layer {layer.key} has no id.")
            text = f"oid-{oid}"
        else:
            text = str(value).strip()
        seen = self._seen.setdefault(layer.key, set())
        if text in seen:
            if oid is None:
                raise ArcGISError(
                    f"Two features of the layer {layer.key} have the id {text} and no object id."
                )
            text = f"{text}#{oid}"
        seen.add(text)
        return text

    def _done_item(self, ctx: RunContext, layer: LayerSpec) -> RawItem:
        expected = len(self._ids.get(layer.key, []))
        fetched = self._fetched.get(layer.key, 0)
        complete = fetched == expected
        if complete:
            self._complete.add(layer.key)
            if self._complete >= self._planned:
                ctx.mark_complete()
        else:
            ctx.log.warning(
                "The layer %s is not complete: %s usable features of %s. The run keeps the old features.",
                layer.key,
                fetched,
                expected,
            )
        return RawItem(
            external_id=layer.key + DONE_SUFFIX,
            payload={"layer": layer.key, "expected": expected, "fetched": fetched, "complete": complete},
            source_url=layer.url,
        )

    def normalize(self, raw: RawItem) -> Sequence[Candidate]:
        key, feature_id = split_external_id(raw.external_id)
        layer = self.catalog.get(key)
        if layer is None or layer.source != self.source_slug:
            raise RejectRecord(f"The layer {key} is not in the catalog of the source {self.source_slug}.")
        payload = raw.payload
        if not isinstance(payload, Mapping):
            raise RejectRecord("The raw record has no JSON object.")
        if feature_id is None:
            expected, fetched = payload.get("expected"), payload.get("fetched")
            if not isinstance(expected, int) or not isinstance(fetched, int):
                raise RejectRecord("The layer end record has no counts.")
            return [
                Candidate(
                    ENTITY_TYPE,
                    {
                        "kind": "layer_done",
                        "layer": layer.meta(),
                        "expected": expected,
                        "fetched": fetched,
                        "complete": bool(payload.get("complete")) and expected == fetched,
                    },
                )
            ]
        geometry = payload.get("geometry")
        if not _geometry_ok(geometry, layer.geometry):
            raise RejectRecord(f"The feature has no {layer.geometry} geometry.")
        props = payload.get("properties")
        props = props if isinstance(props, Mapping) else {}
        kept = {name: props.get(name) for name in layer.out_fields if name in props}
        name = props.get(layer.name_field) if layer.name_field else None
        return [
            Candidate(
                ENTITY_TYPE,
                {
                    "kind": "feature",
                    "layer": layer.meta(),
                    "external_id": feature_id,
                    "name": None if name is None else str(name),
                    "geometry": dict(geometry),  # type: ignore[arg-type]
                    "properties": kept,
                },
            )
        ]


# ---------------------------------------------------------------- sink

_GEOM_SQL = "ST_Force2D(ST_MakeValid(ST_SetSRID(ST_GeomFromGeoJSON(%(geom)s), 4326)))::geography"

_LAYER_UPSERT = """
INSERT INTO core.ref_layer AS l (key, name, layer_group, source_id, refresh_interval, attribution, map_style,
                                 service_url, import_extent, note)
VALUES (%(key)s, %(name)s, %(group)s, %(source_id)s, make_interval(days => %(refresh_days)s), %(attribution)s,
        %(map_style)s, %(url)s,
        ST_MakeEnvelope(%(west)s, %(south)s, %(east)s, %(north)s, 4326)::geography, %(note)s)
ON CONFLICT (key) DO UPDATE
   SET name = EXCLUDED.name, layer_group = EXCLUDED.layer_group, source_id = EXCLUDED.source_id,
       refresh_interval = EXCLUDED.refresh_interval, attribution = EXCLUDED.attribution,
       service_url = EXCLUDED.service_url, import_extent = EXCLUDED.import_extent, note = EXCLUDED.note
"""

# The update keeps each locked column. It reports a change of a data column.
# The f-strings below insert only the constant _GEOM_SQL. Each value goes in as a query parameter.
_FEATURE_UPDATE = f"""
WITH n AS (SELECT %(name)s::text AS name, %(props)s::jsonb AS props, {_GEOM_SQL} AS geom),
c AS (
  SELECT f.id, n.name, n.props, n.geom,
         (NOT 'name' = ANY (f.locked_fields) AND f.name IS DISTINCT FROM n.name)
      OR (NOT 'properties' = ANY (f.locked_fields) AND f.properties IS DISTINCT FROM n.props)
      OR (NOT 'geom' = ANY (f.locked_fields) AND ST_AsBinary(f.geom) IS DISTINCT FROM ST_AsBinary(n.geom))
         AS changed
    FROM core.ref_feature f, n
   WHERE f.layer_key = %(layer)s AND f.external_id = %(ext)s
     FOR UPDATE OF f
)
UPDATE core.ref_feature f
   SET name = CASE WHEN 'name' = ANY (f.locked_fields) THEN f.name ELSE c.name END,
       properties = CASE WHEN 'properties' = ANY (f.locked_fields) THEN f.properties ELSE c.props END,
       geom = CASE WHEN 'geom' = ANY (f.locked_fields) THEN f.geom ELSE c.geom END,
       last_seen_at = now(),
       last_run_id = %(run)s,
       updated_at = CASE WHEN c.changed THEN now() ELSE f.updated_at END,
       updated_by = CASE WHEN c.changed THEN %(actor)s ELSE f.updated_by END
  FROM c
 WHERE f.id = c.id
RETURNING f.id, c.changed
"""  # noqa: S608

_FEATURE_INSERT = f"""
INSERT INTO core.ref_feature (layer_key, external_id, name, geom, properties, source_id, last_run_id,
                              created_by, updated_by, field_source)
VALUES (%(layer)s, %(ext)s, %(name)s, {_GEOM_SQL}, %(props)s, %(source_id)s, %(run)s, %(actor)s, %(actor)s,
        jsonb_build_object('name', %(source_id)s, 'geom', %(source_id)s, 'properties', %(source_id)s))
RETURNING id
"""  # noqa: S608


def _allow_shrink(params: Mapping[str, Any]) -> bool:
    return params.get("allow_shrink") is True


class RefFeatureSink:
    """The sink of the entity type ref_feature. It writes inside the data transaction of the run."""

    def __init__(self) -> None:
        # Source id of each (run id, layer key) pair with a written core.ref_layer row.
        self._ready: dict[tuple[int, str], int] = {}

    async def _source_id(self, conn: AsyncConnection, slug: str) -> int:
        cur = await conn.execute("SELECT id FROM core.source WHERE slug = %s", (slug,))
        row = await cur.fetchone()
        if row is None:
            raise LookupError(f"The source {slug!r} does not exist in core.source.")
        return int(row[0])

    async def _ensure_layer(self, conn: AsyncConnection, ctx: RunContext, layer: Mapping[str, Any]) -> int:
        known = self._ready.get((ctx.run_id, layer["key"]))
        if known is not None:
            return known
        source_id = await self._source_id(conn, layer["source"])
        west, south, east, north = layer["extent"]
        await conn.execute(
            _LAYER_UPSERT,
            {
                "key": layer["key"],
                "name": layer["name"],
                "group": layer["group"],
                "source_id": source_id,
                "refresh_days": int(layer["refresh_days"]),
                "attribution": layer["attribution"],
                "map_style": Jsonb(layer.get("map_style") or {}),
                "url": layer["url"],
                "west": west,
                "south": south,
                "east": east,
                "north": north,
                "note": layer.get("note"),
            },
        )
        self._ready[(ctx.run_id, layer["key"])] = source_id
        return source_id

    async def apply(
        self, conn: AsyncConnection, ctx: RunContext, candidate: Candidate, raw_id: int
    ) -> SinkResult:
        data = candidate.data
        layer = data["layer"]
        source_id = await self._ensure_layer(conn, ctx, layer)
        if data.get("kind") == "feature":
            return await self._write_feature(conn, ctx, data, layer["key"], source_id)
        if data.get("kind") == "layer_done":
            await self._finish_layer(conn, ctx, data, layer["key"], source_id)
            return SinkResult(entity_id=None)
        raise ValueError(f"The ref_feature candidate kind {data.get('kind')!r} is not known.")

    async def _write_feature(
        self, conn: AsyncConnection, ctx: RunContext, data: Mapping[str, Any], layer_key: str, source_id: int
    ) -> SinkResult:
        values = {
            "layer": layer_key,
            "ext": data["external_id"],
            "name": data.get("name"),
            "props": Jsonb(data.get("properties") or {}),
            "geom": json.dumps(data["geometry"], separators=(",", ":")),
            "source_id": source_id,
            "run": ctx.run_id,
            "actor": f"connector:{ctx.connector_key}",
        }
        cur = await conn.execute(_FEATURE_UPDATE, values)
        row = await cur.fetchone()
        if row is not None:
            return SinkResult(entity_id=int(row[0]), updated=bool(row[1]))
        cur = await conn.execute(_FEATURE_INSERT, values)
        new = await cur.fetchone()
        assert new is not None
        return SinkResult(entity_id=int(new[0]), created=True)

    async def _finish_layer(
        self, conn: AsyncConnection, ctx: RunContext, data: Mapping[str, Any], layer_key: str, source_id: int
    ) -> None:
        if ctx.run_kind == "reprocess":
            # A reprocess sends no request. It does not know the source state. It removes no feature.
            await conn.execute(
                """UPDATE core.ref_layer
                      SET feature_count = (SELECT count(*) FROM core.ref_feature WHERE layer_key = %(k)s)
                    WHERE key = %(k)s""",
                {"k": layer_key},
            )
            return
        expected = int(data["expected"])
        # Count the rows that this run wrote. A fetched feature that normalize() rejected is not a row.
        cur = await conn.execute(
            "SELECT count(*) FROM core.ref_feature WHERE layer_key = %(k)s AND last_run_id = %(run)s",
            {"k": layer_key, "run": ctx.run_id},
        )
        row = await cur.fetchone()
        written = int(row[0]) if row is not None else 0
        if not data.get("complete") or written < expected:
            # The layer end record can say "complete" when the sink wrote fewer rows. The run is not complete.
            ctx.complete_pull = False
            log.warning(
                "Run %s: the layer %s is not complete (%s ids, %s usable features, %s rows written). "
                "The run keeps the old features and the old import time.",
                ctx.run_id,
                layer_key,
                expected,
                data.get("fetched"),
                written,
            )
            return
        cur = await conn.execute("SELECT feature_count FROM core.ref_layer WHERE key = %s", (layer_key,))
        row = await cur.fetchone()
        previous = row[0] if row is not None else None
        shrunk = previous is not None and (
            (previous >= SHRINK_MIN_FEATURES and written < previous * SHRINK_RATIO)
            or (previous >= 1 and written == 0)
        )
        if shrunk and not _allow_shrink(ctx.params):
            raise LayerShrinkError(
                f"The layer {layer_key} has {written} features. The last import had {previous}. "
                "The run keeps the old features. Start the run with allow_shrink true to accept the change."
            )
        cur = await conn.execute(
            """
            DELETE FROM core.ref_feature
             WHERE layer_key = %(k)s AND last_run_id IS DISTINCT FROM %(run)s
               AND source_id = %(src)s AND created_by LIKE 'connector:%%'
               AND cardinality(locked_fields) = 0
            """,
            {"k": layer_key, "run": ctx.run_id, "src": source_id},
        )
        removed = cur.rowcount
        await conn.execute(
            """
            UPDATE core.ref_layer
               SET imported_at = now(), import_run_id = %(run)s,
                   feature_count = (SELECT count(*) FROM core.ref_feature WHERE layer_key = %(k)s)
             WHERE key = %(k)s
            """,
            {"k": layer_key, "run": ctx.run_id},
        )
        log.info(
            "Run %s: the layer %s is complete with %s features. The run removed %s old features.",
            ctx.run_id,
            layer_key,
            written,
            removed,
        )


REF_FEATURE_SINK = RefFeatureSink()
register_sink(ENTITY_TYPE, REF_FEATURE_SINK)
