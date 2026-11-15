"""Raw record store with the hash rules of proposal-data-first.md section 3.4.

1. Same source, same external id, same hash: update last_seen_at and last_run_id only. Add no row.
2. Changed hash: set is_current = false on the old row and insert a new row.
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
) -> StoredRaw:
    """Write one raw item with the hash rules. Call it inside the data transaction of the run."""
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
            "UPDATE raw.record SET last_seen_at = now(), last_run_id = %s WHERE id = %s",
            (run_id, row[0]),
        )
        return StoredRaw(id=row[0], created=False, changed=False)
    if row is not None:
        await conn.execute("UPDATE raw.record SET is_current = false WHERE id = %s", (row[0],))
    cur = await conn.execute(
        """
        INSERT INTO raw.record (source_id, external_id, content_hash, payload, payload_text, source_url,
                                first_run_id, last_run_id, expires_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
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
