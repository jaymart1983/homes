"""The run context that the framework gives to fetch() and to each sink."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from scout.ingest.connector import AreaRef
from scout.ingest.gate import GatedHttp


@dataclass
class RunCounters:
    """Counts of one run. The framework writes them to jobs.run at the end of the run."""

    records_seen: int = 0
    records_changed: int = 0
    rows_created: int = 0
    rows_updated: int = 0
    rejects: int = 0


@dataclass
class RunContext:
    """Values of one run.

    http is the only path to the network. complete_pull is false until the connector calls mark_complete().
    """

    run_id: int
    run_kind: str
    source_id: int
    connector_key: str
    provider_key: str | None
    area: AreaRef | None
    params: Mapping[str, Any]
    http: GatedHttp
    counters: RunCounters = field(default_factory=RunCounters)
    #: Counts of the committed raw pages only. jobs.run gets them when the data transaction rolls back.
    raw_counts: RunCounters = field(default_factory=RunCounters)
    complete_pull: bool = False
    #: Sighting time of the run: now() of the data transaction. The raw writes of a pull run use it too.
    #: Thus raw.record.last_seen_at and core.listing.last_seen_at of one run have the same value.
    seen_at: datetime | None = None
    log: logging.Logger = field(default_factory=lambda: logging.getLogger("scout.ingest.run"))

    def mark_complete(self) -> None:
        """Record that the source returned the full set for the area.

        Only a complete pull can count a miss.
        """
        self.complete_pull = True
