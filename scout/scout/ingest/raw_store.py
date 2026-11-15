"""Raw record store with the hash rules of proposal-data-first.md section 3.4.

1. Same source, same external id, same hash: update last_seen_at and last_run_id only. Add no row.
2. Changed hash: set is_current = false on the old row and insert a new row.
3. The runner writes the raw records of each fetched page in a short transaction of their own.
   A request costs credits, so a run that stops later keeps the raw records (section 3.4 rule 4).
   A new or changed row gets parse_status 'skipped' and NOT_PARSED_TEXT until normalize() runs on it.
   The data transaction of the run then sets the real parse result.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from scout.ingest.connector import RawItem

# parse_error of a raw record that normalize() did not read yet. The run stopped before its data step.
NOT_PARSED_TEXT = (
    "Not parsed. The run stopped before normalize. The next run or a reprocess run sets the parse result."
)


def canonical_json(value: Any) -> bytes:
    """Return a stable JSON form: sorted keys, no spaces, UTF-8."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode()


def content_hash(item: RawItem) -> bytes:
    """Return the SHA-256 of the normalized payload. hash_basis replaces the payload when it is set."""
    if item.hash_basis is not None:
        data = b"basis:" + canonical_json(item.hash_basis)
    elif item.payload is not None:
        data = b"json:" + canonical_json(item.payload)
    else:
        data = b"text:" + (item.payload_text or "").encode()
    return hashlib.sha256(data).digest()


@dataclass(frozen=True)
class StoredRaw:
    """Result of store_raw()."""

    id: int
    created: bool
    changed: bool


async def store_raw(
    conn: AsyncConnection,
    *,
    source_id: int,
    run_id: int,
    item: RawItem,
    expires_at: datetime | None = None,
    seen_at: datetime | None = None,
) -> StoredRaw:
    """Write one raw item with the hash rules.

    seen_at: the sighting time of the run. None uses now() of the transaction of conn.

    A new or changed row gets parse_status 'skipped' with NOT_PARSED_TEXT. Call set_parse_result() later.
    A row with the same hash keeps its parse result.
    """
    digest = content_hash(item)
    cur = await conn.execute(
        """
        SELECT id, content_hash FROM raw.record
         WHERE source_id = %s AND external_id = %s AND is_current
         FOR UPDATE
        """,
        (source_id, item.external_id),
    )
    row = await cur.fetchone()
    if row is not None and bytes(row[1]) == digest:
        await conn.execute(
            "UPDATE raw.record SET last_seen_at = coalesce(%s, now()), last_run_id = %s WHERE id = %s",
            (seen_at, run_id, row[0]),
        )
        return StoredRaw(id=row[0], created=False, changed=False)
    if row is not None:
        await conn.execute("UPDATE raw.record SET is_current = false WHERE id = %s", (row[0],))
    cur = await conn.execute(
        """
        INSERT INTO raw.record (source_id, external_id, content_hash, payload, payload_text, source_url,
                                first_run_id, last_run_id, expires_at, parse_status, parse_error,
                                first_seen_at, last_seen_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'skipped', %s, coalesce(%s, now()), coalesce(%s, now()))
        RETURNING id
        """,
        (
            source_id,
            item.external_id,
            digest,
            None if item.payload is None else Jsonb(item.payload),
            item.payload_text,
            item.source_url,
            run_id,
            run_id,
            expires_at,
            NOT_PARSED_TEXT,
            seen_at,
            seen_at,
        ),
    )
    new = await cur.fetchone()
    assert new is not None
    return StoredRaw(id=new[0], created=row is None, changed=row is not None)


async def set_parse_result(
    conn: AsyncConnection,
    raw_id: int,
    *,
    status: str,
    error: str | None = None,
    entity_type: str | None = None,
    entity_id: int | None = None,
) -> None:
    """Record the parse result and the canonical row of one raw record."""
    await conn.execute(
        """
        UPDATE raw.record
           SET parse_status = %s, parse_error = %s,
               entity_type = coalesce(%s, entity_type), entity_id = coalesce(%s, entity_id)
         WHERE id = %s
        """,
        (status, error, entity_type, entity_id, raw_id),
    )
