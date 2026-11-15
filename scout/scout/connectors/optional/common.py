"""Shared parts of the optional connectors (work package OPT-LAYERS).

- read_secret(): read an API key from an environment value or a secret file. Never log the value.
- LayerInfo: the values of one map layer that the sink of the reference layers writes to core.ref_layer.
- feature_candidate() and done_candidate(): candidates for that sink (scout.connectors.ref_layers).
- load_seed(): read scout/data/optional_layers.yaml.

The air quality layer and the weather layer use core.ref_layer and core.ref_feature. The sink removes
the old features of a layer only after a complete run. A run that is not complete keeps the old features.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from scout.connectors.ref_layers import DONE_SUFFIX, ENTITY_TYPE, find_data_file
from scout.ingest.connector import Candidate, RawItem

SEED_FILE_NAME = "optional_layers.yaml"


class SeedError(ValueError):
    """The seed file of the optional layers is not valid."""


class KeyMissing(RuntimeError):
    """No API key is set, or the key has a character that is not permitted. The run sent no request."""


def read_secret(
    env_name: str,
    file_env_name: str,
    default_file: str,
    pattern: re.Pattern[str],
    env: Mapping[str, str] | None = None,
) -> str | None:
    """Return the key from the environment value or from the secret file, or None. Never log the value."""
    env = os.environ if env is None else env
    value = (env.get(env_name) or "").strip()
    if not value:
        path = env.get(file_env_name) or default_file
        try:
            value = Path(path).read_text(encoding="utf-8").strip()
        except OSError:
            return None
    if not value:
        return None
    if not pattern.match(value):
        raise KeyMissing(f"The key of {env_name} has characters that are not permitted. Check the key file.")
    return value


def load_seed(path: Path | None = None) -> dict[str, Any]:
    """Read the seed file. The default is scout/data/optional_layers.yaml."""
    path = path or find_data_file(SEED_FILE_NAME)
    with path.open(encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict) or data.get("version") != 1:
        raise SeedError("The seed file of the optional layers must be a mapping with version 1.")
    return data


def check_extent(value: Any, where: str) -> tuple[float, float, float, float]:
    """Return a WGS 84 box [west, south, east, north]. Raise SeedError for a bad value."""
    if not isinstance(value, list) or len(value) != 4:
        raise SeedError(f"{where}: the extent must be a list of 4 numbers [west, south, east, north].")
    if not all(isinstance(v, int | float) and not isinstance(v, bool) for v in value):
        raise SeedError(f"{where}: the extent must hold numbers only.")
    west, south, east, north = (float(v) for v in value)
    if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
        raise SeedError(f"{where}: the extent is not a valid WGS 84 box.")
    return west, south, east, north


@dataclass(frozen=True)
class LayerInfo:
    """One map layer of an optional part. meta() gives the values for core.ref_layer."""

    key: str
    name: str
    source: str
    url: str
    attribution: str
    note: str
    extent: tuple[float, float, float, float]
    map_style: Mapping[str, Any] = field(default_factory=dict)
    group: str = "other"
    refresh_days: int = 1

    def meta(self) -> dict[str, Any]:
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


def point(lon: float, lat: float) -> dict[str, Any]:
    return {"type": "Point", "coordinates": [round(float(lon), 6), round(float(lat), 6)]}


def feature_candidate(
    layer: LayerInfo,
    external_id: str,
    name: str | None,
    geometry: Mapping[str, Any],
    props: Mapping[str, Any],
) -> Candidate:
    return Candidate(
        ENTITY_TYPE,
        {
            "kind": "feature",
            "layer": layer.meta(),
            "external_id": external_id,
            "name": name,
            "geometry": dict(geometry),
            "properties": dict(props),
        },
    )


def done_item(layer: LayerInfo, expected: int, fetched: int, complete: bool) -> RawItem:
    """Return the end record of a layer. The sink removes old features only when complete is true."""
    return RawItem(
        external_id=layer.key + DONE_SUFFIX,
        payload={"layer": layer.key, "expected": expected, "fetched": fetched, "complete": complete},
        source_url=layer.url,
    )


def done_candidate(layer: LayerInfo, payload: Mapping[str, Any]) -> Candidate:
    expected, fetched = payload.get("expected"), payload.get("fetched")
    if not isinstance(expected, int) or not isinstance(fetched, int):
        raise ValueError("The layer end record has no counts.")
    return Candidate(
        ENTITY_TYPE,
        {
            "kind": "layer_done",
            "layer": layer.meta(),
            "expected": expected,
            "fetched": fetched,
            "complete": bool(payload.get("complete")) and expected == fetched,
        },
    )
