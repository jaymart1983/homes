"""Connector base class and the data types of the framework (proposal-data-first.md section 3.6)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar

if TYPE_CHECKING:
    from psycopg import AsyncConnection

    from scout.ingest.context import RunContext

QUEUE_DEFAULT = "default"
QUEUE_INTERACTIVE = "interactive"

# Entity types of raw.record.entity_type (scout/db/migrations/0004_p0_03_provenance.sql).
ENTITY_TYPES = frozenset(
    {"listing", "place", "event", "news_item", "area", "ref_feature", "market_stat", "submission"}
)


@dataclass(frozen=True)
class AreaRef:
    """The area of a run. plan() reads it. The framework reads it from core.area."""

    id: int
    slug: str
    name: str
    region: str


@dataclass(frozen=True)
class RawItem:
    """One source record as fetch() returns it.

    Give payload (JSON) or payload_text (iCal, RSS item, CSV row). hash_basis is optional.
    When it is set, the content hash uses hash_basis, not the payload. Use it to ignore a field
    that changes each day, for example a day count.
    """

    external_id: str
    payload: Any = None
    payload_text: str | None = None
    source_url: str | None = None
    hash_basis: Any = None

    def __post_init__(self) -> None:
        if not self.external_id:
            raise ValueError("A raw item must have an external id.")
        if self.payload is None and self.payload_text is None:
            raise ValueError("A raw item must have a payload or a payload text.")


@dataclass(frozen=True)
class Candidate:
    """One typed result of normalize(): a listing, a place, an event, a news item or a feature."""

    entity_type: str
    data: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.entity_type not in ENTITY_TYPES:
            raise ValueError(f"The entity type {self.entity_type!r} is not known.")


class RejectRecord(Exception):
    """normalize() raises this error for a record that it cannot parse.

    The framework keeps the raw record with parse_status 'reject' and the reason. No record is lost.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class SkipRecord(Exception):
    """normalize() raises this error for a valid record that the connector does not keep.

    Examples: a point outside each collection area, or a new listing with a price outside the band.
    The framework keeps the raw record with parse_status 'skipped' and the reason in parse_error.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class TransientError(Exception):
    """A temporary failure, for example a network timeout.

    The queue can retry the job a limited number of times.
    """


class Connector(ABC):
    """Base class of each connector.

    A subclass sets the class values and writes fetch() and normalize(). plan() is optional.
    """

    #: Unique key of the connector, for example "realtyapi-redfin".
    key: ClassVar[str]
    #: Slug of the core.source row of the data.
    source_slug: ClassVar[str]
    #: Key of the jobs.provider row. None means that the connector sends no request.
    provider_key: ClassVar[str | None] = None
    #: Queue of the run job. Long jobs use "default". Only short report jobs use "interactive".
    queue: ClassVar[str] = QUEUE_DEFAULT
    #: Kind of the jobs.run row of a fetch run: "pull", "enrich", "import" or "deliver".
    #: A reprocess run always has the kind "reprocess".
    run_kind: ClassVar[str] = "pull"
    #: Time limit of one run in seconds. A run over the limit ends with outcome "timeout".
    max_duration_s: ClassVar[float] = 2 * 3600.0

    async def prepare(self, conn: AsyncConnection, ctx: RunContext) -> None:  # noqa: B027
        """Read the database state that plan() and normalize() need. The default does nothing.

        The framework calls this function once at the start of each run (pull and reprocess),
        inside the data transaction and before plan(). It must send no request and write no row.
        """

    def plan(self, area: AreaRef | None, params: Mapping[str, Any]) -> Sequence[Any]:
        """Return the list of requests of one run. The default is one request with the params.

        The function reads the area and the params. It sends no request.
        """
        return [dict(params)]

    async def finish(self, conn: AsyncConnection, ctx: RunContext) -> None:  # noqa: B027
        """Run the end step of a pull run, for example the listing reconcile (L7). The default does nothing.

        The framework calls this function once after the last item of a pull run, inside the data
        transaction. A reprocess run does not call it. An error stops the run. The run then keeps no data.
        The function can set ctx.complete_pull to false. It sends no request.
        """

    @abstractmethod
    async def fetch(self, ctx: RunContext, request: Any) -> Iterable[RawItem]:
        """Send the request through ctx.http and return the raw items.

        Use only ctx.http. Do not import an HTTP client (CI check E-2).
        Call ctx.mark_complete() only when the source returned the full set for the area.
        """

    @abstractmethod
    def normalize(self, raw: RawItem) -> Sequence[Candidate]:
        """Return the typed candidates of one raw item.

        This is a pure function. It has no network access and no database access.
        Raise RejectRecord for a record that the function cannot parse.
        """
