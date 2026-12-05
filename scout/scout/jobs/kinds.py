"""Map from jobs.schedule.kind to a connector.

proposal-data-first.md section 1.5: timers are rows in jobs.schedule.

A package registers each schedule kind of its connector, for example
register_schedule_kind("listings.refresh", "realtyapi-redfin") in work package L9b.
The scheduler skips a row with an unknown kind and logs a warning.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ScheduleKind:
    """One schedule kind: the connector that it runs, and if the run is a reprocess."""

    kind: str
    connector: str
    reprocess: bool = False


_KINDS: dict[str, ScheduleKind] = {}


def register_schedule_kind(kind: str, connector: str, *, reprocess: bool = False) -> ScheduleKind:
    """Register a schedule kind. A second registration with other values is an error."""
    entry = ScheduleKind(kind=kind, connector=connector, reprocess=reprocess)
    if kind in _KINDS and _KINDS[kind] != entry:
        raise ValueError(f"The schedule kind {kind!r} exists already with other values.")
    _KINDS[kind] = entry
    return entry


def unregister_schedule_kind(kind: str) -> None:
    """Remove a schedule kind. Tests use this function."""
    _KINDS.pop(kind, None)


def get_schedule_kind(kind: str) -> ScheduleKind | None:
    return _KINDS.get(kind)
