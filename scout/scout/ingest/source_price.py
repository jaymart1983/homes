"""The price of each source and the shown price of a listing (work package Z-01).

Owner decision (Listings, "Zillow as a second source"): keep the price of each source. Show the newer price.

Rules of choose_price():
1. Only an active price can be shown (the source shows the listing as for sale).
   A price that the source has not shown for STALE_AFTER is not used.
2. The change time of a price is price_changed_at (the source states it) or price_observed_at
   (Scout saw this source change the price). The time of a price is its change time or, with no change
   time, listed_at (the listing time that the source states).
3. Two prices with no change time: the source with the better (lower) trust_rank wins.
   Redfin (50) wins over Zillow (60). A listing day alone does not show which price is newer.
4. Else the price with the later day wins. The day is the calendar day in UTC. A price with no time loses.
5. Equal days: the better trust_rank wins.
6. A listing with no row of the source that wrote list_price gets an implicit row:
   the current list_price, no change time, listed_at = list_date. Thus the rule works before work
   package L6 writes the Redfin rows of this table. A stored row of that source with another price
   gets the list_price as an observed change (a writer changed list_price with no row in this table).

Owner-and-other Zillow sweep (owner, 2026-11-20): the Zillow search does not return agent listings any
more. The Zillow price of a Redfin listing then stays as it was and is not refreshed. Redfin refreshes its
price each day. The old Zillow price wins only while its change day is newer than the last Redfin change
day (rule 4), and only for STALE_AFTER after its last sighting (rule 1). A Redfin price change that Scout
sees later has a newer day (price_observed_at) and wins. An equal day gives Redfin (rule 5).

refresh_shown_price() writes the chosen price to core.listing.list_price with in_band, field_source and
a price_change event. Before it replaces the price, it stores the row of rule 6, so the price of each
source stays. It never replaces a locked list_price. It never replaces a price with null.

Work package L6 (Redfin merge) must call record_source_price() and refresh_shown_price() for each
Redfin row. Until then the implicit row (rule 6) stands for the Redfin price.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from functools import cmp_to_key

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

STALE_AFTER = timedelta(days=7)
ACTIVE_STATUSES = frozenset({"active", "coming_soon", "pending"})


@dataclass(frozen=True)
class SourcePrice:
    """One price of one source for a listing."""

    source_id: int
    trust_rank: int
    price: int | None
    price_changed_at: datetime | None
    price_observed_at: datetime | None
    listed_at: datetime | None
    is_active: bool
    last_seen_at: datetime | None

    @property
    def effective_at(self) -> datetime | None:
        return self.price_changed_at or self.price_observed_at or self.listed_at


def in_band(price: int | None) -> bool:
    """Return the value of core.listing.in_band for a price.

    The owner has no price band (OWNER-DECISIONS.md, 2026-11-20). Each price is in the band.
    """
    del price
    return True


def _day(value: datetime | None) -> date | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).date()


def choose_price(prices: Sequence[SourcePrice], *, now: datetime) -> SourcePrice | None:
    """Return the price to show, or None when no price can be shown (rules in the module text)."""
    usable = [
        p
        for p in prices
        if p.is_active
        and p.price is not None
        and (p.last_seen_at is None or now - p.last_seen_at <= STALE_AFTER)
    ]
    if not usable:
        return None

    return max(usable, key=cmp_to_key(compare_prices))


def compare_prices(a: SourcePrice, b: SourcePrice) -> int:
    """Return 1 when a is newer than b, -1 when b is newer, 0 when both are the same source (rules 3 to 5)."""
    a_change, b_change = a.price_changed_at or a.price_observed_at, b.price_changed_at or b.price_observed_at
    if a_change is not None or b_change is not None:
        a_day, b_day = _day(a.effective_at), _day(b.effective_at)
        if a_day != b_day:
            if a_day is None or b_day is None:
                return 1 if b_day is None else -1
            return 1 if a_day > b_day else -1
    if a.trust_rank != b.trust_rank:
        return 1 if a.trust_rank < b.trust_rank else -1
    return (a.source_id < b.source_id) - (a.source_id > b.source_id)


async def record_source_price(
    conn: AsyncConnection,
    *,
    listing_id: int,
    source_id: int,
    price: int | None,
    price_changed_at: datetime | None,
    listed_at: datetime | None,
    is_active: bool,
    run_id: int | None,
    raw_record_id: int | None,
    seen_at: datetime | None = None,
) -> None:
    """Write the price of one source. A changed price sets price_observed_at to now.

    seen_at is the time of the sighting. None means now. A reprocess run gives the time of the raw record.
    last_seen_at and last_run_id never move back.
    """
    await conn.execute(
        """
        INSERT INTO core.listing_source_price AS p
               (listing_id, source_id, price, price_changed_at, listed_at, is_active, last_run_id,
                raw_record_id, last_seen_at)
        VALUES (%(listing)s, %(source)s, %(price)s, %(changed)s, %(listed)s, %(active)s, %(run)s, %(raw)s,
                coalesce(%(seen)s::timestamptz, now()))
        ON CONFLICT (listing_id, source_id) DO UPDATE
           SET price_observed_at = CASE WHEN p.price IS DISTINCT FROM excluded.price THEN now()
                                        ELSE p.price_observed_at END,
               price            = excluded.price,
               price_changed_at = excluded.price_changed_at,
               listed_at        = excluded.listed_at,
               is_active        = excluded.is_active,
               last_seen_at     = greatest(p.last_seen_at, excluded.last_seen_at),
               last_run_id      = greatest(p.last_run_id, excluded.last_run_id),
               raw_record_id    = coalesce(excluded.raw_record_id, p.raw_record_id)
        """,
        {
            "listing": listing_id,
            "source": source_id,
            "price": price,
            "changed": price_changed_at,
            "listed": listed_at,
            "active": is_active,
            "run": run_id,
            "raw": raw_record_id,
            "seen": seen_at,
        },
    )


async def refresh_shown_price(
    conn: AsyncConnection,
    listing_id: int,
    *,
    actor: str,
    run_id: int | None = None,
    raw_record_id: int | None = None,
    now: datetime | None = None,
) -> bool:
    """Write the chosen price to core.listing. Return True when list_price changed."""
    cur = await conn.execute(
        """
        SELECT l.list_price, l.field_source, l.locked_fields, l.status, l.list_date, l.source_id,
               coalesce(s.trust_rank, 50), now(), l.last_seen_at
          FROM core.listing l
          LEFT JOIN core.source s ON s.id = coalesce((l.field_source ->> 'list_price')::smallint, l.source_id)
         WHERE l.id = %s
           FOR UPDATE OF l
        """,
        (listing_id,),
    )
    row = await cur.fetchone()
    if row is None:
        return False
    old_price, field_source, locked, status, list_date, row_source, rank, db_now, seen_at = row
    if "list_price" in (locked or []):
        return False
    now = now or db_now
    cur = await conn.execute(
        """
        SELECT p.source_id, s.trust_rank, p.price, p.price_changed_at, p.price_observed_at, p.listed_at,
               p.is_active, p.last_seen_at
          FROM core.listing_source_price p
          JOIN core.source s ON s.id = p.source_id
         WHERE p.listing_id = %s
        """,
        (listing_id,),
    )
    prices = [SourcePrice(*r) for r in await cur.fetchall()]
    current_source = int((field_source or {}).get("list_price") or row_source)
    # Rule 6: the listing value stands for the source that wrote it. A writer that does not use this
    # table (L6 before its change) changes list_price directly. That counts as an observed change.
    own: SourcePrice | None = None
    if old_price is not None:
        stored = next((p for p in prices if p.source_id == current_source), None)
        if stored is None:
            listed = datetime.combine(list_date, time(), tzinfo=UTC) if list_date else None
            own = SourcePrice(
                current_source, int(rank), old_price, None, None, listed, status in ACTIVE_STATUSES, seen_at
            )
        elif stored.price != old_price:
            own = replace(stored, price=old_price, price_observed_at=now, last_seen_at=seen_at)
        if own is not None:
            prices = [p for p in prices if p.source_id != current_source] + [own]
    chosen = choose_price(prices, now=now)
    if chosen is None or chosen.price is None or chosen.price == old_price:
        return False
    if own is not None:
        # Keep the price of the old source before the shown price changes (owner decision).
        await _store(conn, listing_id, own)
    await conn.execute(
        """
        UPDATE core.listing
           SET list_price = %(price)s, in_band = %(band)s,
               field_source = field_source || jsonb_build_object('list_price', %(source)s::int),
               updated_at = now(), updated_by = %(actor)s
         WHERE id = %(id)s
        """,
        {
            "price": chosen.price,
            "band": in_band(chosen.price),
            "source": chosen.source_id,
            "actor": actor,
            "id": listing_id,
        },
    )
    await conn.execute(
        """
        INSERT INTO core.listing_event
               (listing_id, at, kind, price, status, detail, source_id, run_id, raw_record_id)
        VALUES (%s, now(), 'price_change', %s, %s, %s, %s, %s, %s)
        """,
        (
            listing_id,
            chosen.price,
            status,
            Jsonb({"previous_price": old_price, "prices": {str(p.source_id): p.price for p in prices}}),
            chosen.source_id,
            run_id,
            raw_record_id,
        ),
    )
    await conn.execute(
        """
        INSERT INTO ops.audit_log (actor, channel, table_name, row_id, action, field, old_value, new_value)
        VALUES (%s, 'connector', 'core.listing', %s, 'update', 'list_price', %s, %s)
        """,
        (actor, str(listing_id), Jsonb(old_price), Jsonb(chosen.price)),
    )
    return True


async def _store(conn: AsyncConnection, listing_id: int, p: SourcePrice) -> None:
    """Write one price row as it is (no observed-change rule)."""
    await conn.execute(
        """
        INSERT INTO core.listing_source_price AS sp
               (listing_id, source_id, price, price_changed_at, price_observed_at, listed_at, is_active,
                last_seen_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, coalesce(%s, now()))
        ON CONFLICT (listing_id, source_id) DO UPDATE
           SET price = excluded.price, price_changed_at = excluded.price_changed_at,
               price_observed_at = excluded.price_observed_at, listed_at = excluded.listed_at,
               is_active = excluded.is_active, last_seen_at = excluded.last_seen_at
        """,
        (
            listing_id,
            p.source_id,
            p.price,
            p.price_changed_at,
            p.price_observed_at,
            p.listed_at,
            p.is_active,
            p.last_seen_at,
        ),
    )
