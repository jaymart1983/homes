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


def register_sink(entity_type: str, sink: EntitySink) -> None:
    """Register the sink of an entity type. A second sink for one type is an error."""
    if entity_type in _SINKS and _SINKS[entity_type] is not sink:
        raise ValueError(f"A sink for the entity type {entity_type!r} exists already.")
    _SINKS[entity_type] = sink


def unregister_sink(entity_type: str) -> None:
    """Remove the sink of an entity type. Tests use this function."""
    _SINKS.pop(entity_type, None)


def get_sink(entity_type: str) -> EntitySink:
    """Return the sink of an entity type. Raise NoSinkError when none exists."""
    try:
        return _SINKS[entity_type]
    except KeyError:
        raise NoSinkError(f"No sink exists for the entity type {entity_type!r}.") from None
