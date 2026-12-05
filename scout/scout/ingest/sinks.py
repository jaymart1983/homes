"""Sinks: the resolve, merge and history steps for each entity type.

See proposal-data-first.md section 3.6, steps 3 to 6.

W-01 supplies the interface and the registry only. Each entity work package registers its sink:
listings in L6 (scout/ingest/merge.py), places, events and news in phase 3.
A candidate of a type with no sink stops the run with an error. The run keeps no canonical row.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from psycopg import AsyncConnection

from scout.ingest.connector import Candidate

if TYPE_CHECKING:
    from scout.ingest.context import RunContext


@dataclass(frozen=True)
class SinkResult:
    """Result of one candidate.

    entity_id is the canonical row, or None when the sink skipped the candidate.
    """

    entity_id: int | None
    created: bool = False
    updated: bool = False


class EntitySink(Protocol):
    """Writes one candidate to its canonical table inside the data transaction of the run."""

    async def apply(
        self, conn: AsyncConnection, ctx: RunContext, candidate: Candidate, raw_id: int
    ) -> SinkResult: ...


class NoSinkError(LookupError):
    """No sink exists for the entity type of a candidate."""


_SINKS: dict[str, EntitySink] = {}
# Sinks for one connector only, by (entity type, connector key). Such a sink wins over the sink of the type.
# Work package PLC-02 added it: two place sources (Overture, OSM) need different match and merge rules.
_CONNECTOR_SINKS: dict[tuple[str, str], EntitySink] = {}


def register_sink(entity_type: str, sink: EntitySink, *, connector_key: str | None = None) -> None:
    """Register the sink of an entity type. A second sink for one type is an error.

    With connector_key, the sink applies only to the candidates of that connector.
    """
    if connector_key is not None:
        key = (entity_type, connector_key)
        if key in _CONNECTOR_SINKS and _CONNECTOR_SINKS[key] is not sink:
            raise ValueError(
                f"A sink for the entity type {entity_type!r} and the connector {connector_key!r} "
                "exists already."
            )
        _CONNECTOR_SINKS[key] = sink
        return
    if entity_type in _SINKS and _SINKS[entity_type] is not sink:
        raise ValueError(f"A sink for the entity type {entity_type!r} exists already.")
    _SINKS[entity_type] = sink


def unregister_sink(entity_type: str, *, connector_key: str | None = None) -> None:
    """Remove the sink of an entity type. Tests use this function."""
    if connector_key is not None:
        _CONNECTOR_SINKS.pop((entity_type, connector_key), None)
        return
    _SINKS.pop(entity_type, None)


def get_sink(entity_type: str, connector_key: str | None = None) -> EntitySink:
    """Return the sink of an entity type. Raise NoSinkError when none exists.

    A sink for the connector wins over the sink of the type.
    """
    if connector_key is not None and (entity_type, connector_key) in _CONNECTOR_SINKS:
        return _CONNECTOR_SINKS[(entity_type, connector_key)]
    try:
        return _SINKS[entity_type]
    except KeyError:
        raise NoSinkError(f"No sink exists for the entity type {entity_type!r}.") from None
