"""Hazard flags for each listing (work package PC-5, subsystem-property-context.md sections 2, 6.2 and 7).

The job reads the reference layers in core.ref_feature at the listing point and writes the flags to
core.listing_context. It sends no request. The layers come from the yearly reference imports:
REF-01 for Utah (scout/data/ref_layers.yaml) and PC-5 for Idaho (scout/data/ref_layers_idaho.yaml).

Rules (decide):
1. A layer gives an answer only for a point inside its import box, after a complete import ("covers").
2. Flood zone: the NFHL polygon at the point. A special flood hazard area (SFHA_TF = T) wins.
   A covering NFHL layer with no polygon at the point gives "unknown", not "X". No covering layer gives
   "unknown" too, with no source.
3. Wildfire (wui_flag): true inside a polygon of the Utah FFSL boundary, the Ada County WUI or the Boise WUI.
   False only when each WUI layer of one region (WUI_GROUPS) covers the point and no polygon contains it.
   Ada County has two WUI layers with the same box. One of them alone cannot give "false".
   None when no WUI layer covers the point, or when only a part of a region group covers it.
   The WUI field of the matched Salt Lake City parcel can set true. A "no" value sets false only when no
   layer covers the point. It never clears a true value of a polygon.
4. Liquefaction (Utah only): the highest SGID class at the point, or None.
5. Fault rupture zone (Utah only): true or false when the UGS layer covers the point, else None.
6. Fault distance: the distance to the nearest fault line of a covering fault layer (UGS or USGS).
7. National Risk Index (Boise area): the tract at the point gives the tract id, the wildfire rating,
   the overall rating and the version. A text that is not a known rating is not stored.
8. value_sources holds the core.source id of each hazard column that has a value from a layer.

Callers:
- The worker job hazards.compute (scout/scout/jobs/hazard_flags.py) calls compute_stale_hazards() on a
  schedule. It calculates each listing that is new, that moved, that got a parcel match, or that is inside
  the box of a layer with a newer complete import. No manual step is necessary.
- compute_all_hazards() calculates each listing. The owner can use it from the runbook.

The SQL is in hazards.sql next to this file.
"""

from __future__ import annotations

import logging
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from scout.connectors import ref_layers_idaho as idaho
from scout.connectors import ref_layers_utah as utah

log = logging.getLogger(__name__)

SQL_FILE = Path(__file__).with_name("hazards.sql")
_NAME_RE = re.compile(r"^-- name: ([a-z_]+)\s*$", re.M)

# Layer groups. Each key is a layer of scout/data/ref_layers.yaml or scout/data/ref_layers_idaho.yaml.
FLOOD_LAYERS: tuple[str, ...] = (utah.FLOOD_LAYER, idaho.FLOOD_LAYER)
IDAHO_WUI_LAYERS: tuple[str, ...] = (idaho.ADA_WUI_LAYER, idaho.BOISE_WUI_LAYER)
# One group for each region. The layers of one group have the same import box.
# A point gets wui_flag = false only when each layer of one group covers it.
WUI_GROUPS: tuple[tuple[str, ...], ...] = ((utah.WUI_LAYER,), IDAHO_WUI_LAYERS)
WUI_LAYERS: tuple[str, ...] = tuple(key for group in WUI_GROUPS for key in group)
LIQUEFACTION_LAYERS: tuple[str, ...] = (utah.LIQUEFACTION_LAYER,)
RUPTURE_LAYERS: tuple[str, ...] = (utah.RUPTURE_LAYER,)
NRI_LAYERS: tuple[str, ...] = (idaho.NRI_TRACT_LAYER,)
FAULT_LAYERS: tuple[str, ...] = (utah.FAULT_LAYER, idaho.FAULT_LAYER)
POLYGON_LAYERS: tuple[str, ...] = (
    FLOOD_LAYERS + WUI_LAYERS + LIQUEFACTION_LAYERS + RUPTURE_LAYERS + NRI_LAYERS
)
ALL_LAYERS: tuple[str, ...] = POLYGON_LAYERS + FAULT_LAYERS
# A layer of this list covers only Idaho points.
IDAHO_LAYERS: frozenset[str] = frozenset(layer.key for layer in idaho.load_idaho_catalog().layers)

# The core.listing_context columns that this module writes. value_sources uses the same names.
HAZARD_COLUMNS: tuple[str, ...] = (
    "flood_zone",
    "flood_zone_subtype",
    "flood_sfha",
    "wui_flag",
    "liquefaction_class",
    "fault_rupture_zone",
    "fault_distance_m",
    "nri_tract",
    "nri_wildfire_rating",
    "nri_risk_rating",
    "nri_version",
)

FLOOD_UNKNOWN = utah.FLOOD_UNKNOWN
# FEMA National Risk Index rating texts, from high to low. The last three are not a level.
NRI_LEVELS: tuple[str, ...] = (
    "Very High",
    "Relatively High",
    "Relatively Moderate",
    "Relatively Low",
    "Very Low",
)
NRI_NO_LEVEL: tuple[str, ...] = ("No Rating", "Not Applicable", "Insufficient Data")
NRI_RATINGS: frozenset[str] = frozenset(NRI_LEVELS + NRI_NO_LEVEL)
# home-insurance.md 9.3: the Idaho wildfire factor applies at "Relatively High" or higher.
NRI_HIGH: frozenset[str] = frozenset({"Very High", "Relatively High"})
TRACT_RE = re.compile(r"^[0-9]{11}$")
_YES = frozenset({"Y", "YES", "TRUE", "T", "1"})
_NO = frozenset({"N", "NO", "FALSE", "F", "0"})
DEFAULT_BATCH = 500


@dataclass(frozen=True)
class InsideFeature:
    """One polygon of a covering layer that contains the point."""

    layer: str
    source_id: int
    properties: Mapping[str, Any]


@dataclass(frozen=True)
class FaultDistance:
    """The nearest fault line of a covering fault layer."""

    layer: str
    source_id: int
    distance_m: float


@dataclass(frozen=True)
class HazardFacts:
    """The layer facts at the point of one listing (statement "facts" of hazards.sql)."""

    listing_id: int
    covered: Mapping[str, int]
    inside: Sequence[InsideFeature] = ()
    nearest_fault: FaultDistance | None = None
    parcel_wui: str | None = None
    parcel_source_id: int | None = None


@dataclass(frozen=True)
class HazardFlags:
    """The hazard values of one listing. The names are the core.listing_context column names."""

    listing_id: int
    flood_zone: str
    flood_zone_subtype: str | None
    flood_sfha: bool | None
    wui_flag: bool | None
    liquefaction_class: str | None
    fault_rupture_zone: bool | None
    fault_distance_m: float | None
    nri_tract: str | None
    nri_wildfire_rating: str | None
    nri_risk_rating: str | None
    nri_version: str | None
    idaho: bool = False
    value_sources: dict[str, int] = field(default_factory=dict)

    @property
    def idaho_wildfire(self) -> bool | None:
        """The Idaho wildfire input of the insurance model (design 6.2, PC-7). None outside Idaho.

        True inside the Ada or Boise WUI polygon, or with a tract wildfire rating "Relatively High" or higher.
        """
        if not self.idaho:
            return None
        high = nri_wildfire_high(self.nri_wildfire_rating)
        if self.wui_flag is True or high is True:
            return True
        if self.wui_flag is None and high is None:
            return None
        return False

    def row(self) -> dict[str, Any]:
        """Return the parameters of the statement "write" of hazards.sql."""
        values: dict[str, Any] = {name: getattr(self, name) for name in HAZARD_COLUMNS}
        values["listing_id"] = self.listing_id
        values["value_sources"] = Jsonb(self.value_sources)
        values["hazard_columns"] = list(HAZARD_COLUMNS)
        return values


# ---------------------------------------------------------------- rules


def parcel_wui_value(text: str | None) -> bool | None:
    """Return the value of the WUI field of a Salt Lake City parcel. An unknown text gives None.

    The field values of the city layer are not verified. The fixture of PC-4 has "N".
    """
    if text is None:
        return None
    value = text.strip().upper()
    if value in _YES:
        return True
    if value in _NO:
        return False
    return None


def nri_wildfire_high(rating: str | None) -> bool | None:
    """Return True for "Relatively High" or "Very High", False for a lower level, None for no level."""
    if rating is None or rating not in NRI_LEVELS:
        return None
    return rating in NRI_HIGH


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _rating(value: Any, listing_id: int, name: str) -> str | None:
    text = _text(value)
    if text is None:
        return None
    if text not in NRI_RATINGS:
        log.warning(
            "Listing %s: the NRI field %s has an unknown rating text. The job does not store it.",
            listing_id,
            name,
        )
        return None
    return text


def _first_covering(covered: Mapping[str, int], layers: Sequence[str]) -> str | None:
    for key in layers:
        if key in covered:
            return key
    return None


def decide(facts: HazardFacts) -> HazardFlags:
    """Return the hazard flags of one listing from its layer facts. The function has no side effects."""
    covered = facts.covered
    sources: dict[str, int] = {}

    def inside(layers: Sequence[str]) -> list[InsideFeature]:
        return [f for f in facts.inside if f.layer in layers and f.layer in covered]

    # Rule 2: flood zone.
    zone, subtype, sfha = FLOOD_UNKNOWN, None, None
    flood_layer = _first_covering(covered, FLOOD_LAYERS)
    if flood_layer is not None:
        polygons = inside(FLOOD_LAYERS)
        zone, subtype, sfha = utah.pick_flood_zone([dict(f.properties) for f in polygons])
        subtype = _text(subtype)
        if zone == FLOOD_UNKNOWN:
            subtype, sfha = None, None
            sources["flood_zone"] = covered[flood_layer]
        else:
            best = next(
                f
                for f in polygons
                if _text(f.properties.get("FLD_ZONE")) == zone
                and (f.properties.get("SFHA_TF") == "T") == (sfha is True)
            )
            for name, value in (("flood_zone", zone), ("flood_zone_subtype", subtype), ("flood_sfha", sfha)):
                if value is not None:
                    sources[name] = best.source_id

    # Rule 3: wildfire.
    wui: bool | None = None
    wui_polygons = inside(WUI_LAYERS)
    wui_layer = _first_covering(covered, WUI_LAYERS)
    if wui_polygons:
        wui = True
        sources["wui_flag"] = wui_polygons[0].source_id
    else:
        # "False" needs each layer of one region group. A group with a missing layer gives no answer.
        full_group = next((g for g in WUI_GROUPS if all(key in covered for key in g)), None)
        if full_group is not None:
            wui = False
            sources["wui_flag"] = covered[full_group[0]]
    parcel = parcel_wui_value(facts.parcel_wui)
    if facts.parcel_source_id is not None and (
        (parcel is True and wui is not True) or (parcel is False and wui_layer is None)
    ):
        wui = parcel
        sources["wui_flag"] = facts.parcel_source_id

    # Rule 4: liquefaction.
    liquefaction: str | None = None
    liq_layer = _first_covering(covered, LIQUEFACTION_LAYERS)
    if liq_layer is not None:
        liquefaction = utah.pick_liquefaction([dict(f.properties) for f in inside(LIQUEFACTION_LAYERS)])
        if liquefaction is not None:
            sources["liquefaction_class"] = covered[liq_layer]

    # Rule 5: fault rupture zone.
    rupture: bool | None = None
    rupture_layer = _first_covering(covered, RUPTURE_LAYERS)
    if rupture_layer is not None:
        rupture = bool(inside(RUPTURE_LAYERS))
        sources["fault_rupture_zone"] = covered[rupture_layer]

    # Rule 6: fault distance.
    distance: float | None = None
    fault = facts.nearest_fault
    if fault is not None and fault.layer in covered:
        if not math.isfinite(fault.distance_m) or fault.distance_m < 0:
            raise ValueError(f"Listing {facts.listing_id}: the fault distance must be a number of 0 or more.")
        distance = float(fault.distance_m)
        sources["fault_distance_m"] = fault.source_id

    # Rule 7: National Risk Index tract.
    tract = wildfire_rating = risk_rating = version = None
    tracts = inside(NRI_LAYERS)
    if tracts:
        row = tracts[0].properties
        tract_text = _text(row.get("TRACTFIPS"))
        tract = tract_text if tract_text is not None and TRACT_RE.match(tract_text) else None
        wildfire_rating = _rating(row.get("WFIR_RISKR"), facts.listing_id, "WFIR_RISKR")
        risk_rating = _rating(row.get("RISK_RATNG"), facts.listing_id, "RISK_RATNG")
        version = _text(row.get("NRI_VER"))
        for name, value in (
            ("nri_tract", tract),
            ("nri_wildfire_rating", wildfire_rating),
            ("nri_risk_rating", risk_rating),
            ("nri_version", version),
        ):
            if value is not None:
                sources[name] = tracts[0].source_id

    return HazardFlags(
        listing_id=facts.listing_id,
        flood_zone=zone,
        flood_zone_subtype=subtype,
        flood_sfha=sfha,
        wui_flag=wui,
        liquefaction_class=liquefaction,
        fault_rupture_zone=rupture,
        fault_distance_m=distance,
        nri_tract=tract,
        nri_wildfire_rating=wildfire_rating,
        nri_risk_rating=risk_rating,
        nri_version=version,
        idaho=any(key in IDAHO_LAYERS for key in covered),
        value_sources=sources,
    )


# ---------------------------------------------------------------- database


def load_statements(path: Path = SQL_FILE) -> dict[str, str]:
    """Return the named statements of hazards.sql. The function removes the comment lines."""
    text = path.read_text(encoding="utf-8")
    marks = list(_NAME_RE.finditer(text))
    found: dict[str, str] = {}
    for i, mark in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        body = "\n".join(
            line for line in text[mark.end() : end].splitlines() if not line.lstrip().startswith("--")
        )
        found[mark.group(1)] = body.strip().rstrip(";").strip()
    return found


_STATEMENTS = load_statements()


def _facts(row: Sequence[Any]) -> HazardFacts:
    listing_id, covered, inside, fault, parcel_wui, parcel_source = row
    return HazardFacts(
        listing_id=int(listing_id),
        covered={str(k): int(v) for k, v in (covered or {}).items()},
        inside=tuple(
            InsideFeature(str(f["layer"]), int(f["source_id"]), f.get("properties") or {})
            for f in inside or ()
        ),
        nearest_fault=None
        if fault is None
        else FaultDistance(str(fault["layer"]), int(fault["source_id"]), float(fault["distance_m"])),
        parcel_wui=parcel_wui,
        parcel_source_id=None if parcel_source is None else int(parcel_source),
    )


async def read_facts(conn: AsyncConnection, listing_ids: Sequence[int]) -> list[HazardFacts]:
    """Read the layer facts of the listings. An unknown listing id gives no row."""
    cur = await conn.execute(
        _STATEMENTS["facts"],
        {
            "listing_ids": [int(i) for i in listing_ids],
            "layer_keys": list(ALL_LAYERS),
            "polygon_layers": list(POLYGON_LAYERS),
            "fault_layers": list(FAULT_LAYERS),
        },
    )
    return [_facts(row) for row in await cur.fetchall()]


async def compute_hazards(conn: AsyncConnection, listing_ids: Sequence[int]) -> list[HazardFlags]:
    """Calculate and store the hazard flags of the listings. Return the flags. The caller commits.

    The function sends no request. It writes only the hazard columns, hazards_at and computed_at of
    core.listing_context. The parcel match of PC-2 stays as it is.
    """
    if not listing_ids:
        return []
    flags = [decide(f) for f in await read_facts(conn, listing_ids)]
    async with conn.transaction():
        async with conn.cursor() as cur:
            await cur.executemany(_STATEMENTS["write"], [f.row() for f in flags])
    log.info("The job stored the hazard flags of %s listings.", len(flags))
    return flags


async def compute_stale_hazards(
    conn: AsyncConnection, *, force: bool = False, batch_size: int = DEFAULT_BATCH
) -> int:
    """Calculate the hazard flags of each listing whose flags are missing or old. Return the count.

    The flags of a listing are old when one of these inputs is newer than hazards_at (statement "stale"):
    1. The listing row (a new listing, or a listing that moved).
    2. The context row or the matched parcel (store_match of PC-2 wrote a parcel match).
    3. A complete import of a hazard layer whose import box contains the point.
    force = True calculates each listing. The caller commits. Each batch runs in one savepoint.
    The function sends no request.
    """
    if batch_size < 1:
        raise ValueError("The batch size must be 1 or more.")
    total = 0
    last = 0
    while True:
        cur = await conn.execute(
            _STATEMENTS["stale"],
            {"after": last, "force": force, "layer_keys": list(ALL_LAYERS), "limit": batch_size},
        )
        ids = [int(r[0]) for r in await cur.fetchall()]
        if not ids:
            return total
        await compute_hazards(conn, ids)
        total += len(ids)
        last = ids[-1]


async def compute_all_hazards(conn: AsyncConnection, *, batch_size: int = DEFAULT_BATCH) -> int:
    """Calculate the hazard flags of each listing in batches. Return the count of listings.

    The job hazards.compute does this work by itself for each changed input. Use this function to
    calculate each listing again. The caller commits. Each batch runs in one savepoint.
    """
    return await compute_stale_hazards(conn, force=True, batch_size=batch_size)
