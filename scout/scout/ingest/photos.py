"""Photo rows of a listing (work package L6, subsystem-listings.md section 4.4).

Rules:
1. The connector gives the photo URLs as (medium, large) pairs, paired by index. The index is the seq.
2. The module accepts a URL only if the scheme is https, the host is ssl.cdn-redfin.com and the path
   starts with /photo/. It rejects each other URL and counts it. A pair with a rejected medium URL
   gives no row. A rejected large URL gives a row with url_large null.
3. The module upserts by (listing_id, seq). Each seen row gets last_seen_at and last_run_id.
   A row that comes back gets gone_at null.
4. A seq that is beyond the end of the complete photo list of the listing gets gone_at. The row stays.
   Each search row of the source holds the complete photo list of its listing. The caller passes
   complete=False when the list is not complete. Then no row gets gone_at.
   A rejected URL is not proof that the photo is gone. The stored row of its seq stays as it is.
   An empty list is not proof also. The source gives no photo count, so an empty list can be a fault
   of the source. Then no row gets gone_at.
5. The module writes no ops.audit_log row. A photo row holds portal image URLs, and the role
   scout_readonly can read ops.audit_log (check E-8).

The server never downloads a photo. No log line and no error of this module holds a URL.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from psycopg import AsyncConnection

#: The only photo host that the image proxy accepts (subsystem-listings.md section 7.1).
PHOTO_HOST = "ssl.cdn-redfin.com"
PHOTO_PATH_PREFIX = "/photo/"
#: A longer URL is not a normal photo URL. The module rejects it.
MAX_URL_LENGTH = 2048
#: The column core.listing_photo.seq is a smallint.
MAX_SEQ = 32_767


def is_photo_url(url: object) -> bool:
    """Return True if the URL is a Redfin photo URL that the image proxy can serve (section 4.4, step 2)."""
    if not isinstance(url, str) or not url or len(url) > MAX_URL_LENGTH:
        return False
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in url):
        return False
    if not url.startswith(f"https://{PHOTO_HOST}{PHOTO_PATH_PREFIX}"):
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    # The netloc must be the bare host: no user, no password and no port.
    return (
        parts.scheme == "https"
        and parts.netloc == PHOTO_HOST
        and parts.path.startswith(PHOTO_PATH_PREFIX)
        and ".." not in parts.path.split("/")
    )


@dataclass(frozen=True)
class AcceptedPhoto:
    """One photo that passed the URL check."""

    seq: int
    url_medium: str
    url_large: str | None


@dataclass(frozen=True)
class PhotoSet:
    """The accepted photos of one listing and the count of rejected URLs."""

    photos: tuple[AcceptedPhoto, ...]
    rejected_urls: int


def accept_photos(pairs: Sequence[tuple[object, object]]) -> PhotoSet:
    """Check each (medium, large) pair. The index of the pair is the seq (section 4.4, steps 1 and 2)."""
    accepted: list[AcceptedPhoto] = []
    rejected = 0
    for seq, pair in enumerate(pairs):
        if seq > MAX_SEQ:
            rejected += 1
            continue
        medium, large = pair
        if not is_photo_url(medium):
            rejected += 1
            if large is not None:
                rejected += 1
            continue
        if large is not None and not is_photo_url(large):
            rejected += 1
            large = None
        accepted.append(AcceptedPhoto(seq, str(medium), None if large is None else str(large)))
    return PhotoSet(tuple(accepted), rejected)


def gone_seqs(live_seqs: Iterable[int], source_length: int) -> list[int]:
    """Return the stored seqs that the complete source list proves gone (rule 4).

    live_seqs holds the stored seqs with gone_at null. source_length is the length of the source list,
    with the rejected pairs. Only a seq beyond the end of a list that is not empty is gone.
    """
    if source_length <= 0:
        return []
    return sorted(seq for seq in live_seqs if seq >= source_length)


@dataclass(frozen=True)
class PhotoResult:
    """Counts of one photo upsert. They hold no URL."""

    created: int = 0
    changed: int = 0
    restored: int = 0
    gone: int = 0
    rejected_urls: int = 0

    @property
    def any_change(self) -> bool:
        return bool(self.created or self.changed or self.restored or self.gone)


async def upsert_photos(
    conn: AsyncConnection,
    *,
    listing_id: int,
    pairs: Sequence[tuple[object, object]],
    source_id: int,
    run_id: int | None,
    actor: str,
    seen_at: datetime,
    complete: bool = True,
) -> PhotoResult:
    """Write the photo rows of one listing inside the data transaction of the run.

    seen_at is the time of the sighting. A reprocess run passes the time of the raw record.
    """
    photo_set = accept_photos(pairs)
    cur = await conn.execute(
        """
        SELECT seq, url_medium, url_large, gone_at FROM core.listing_photo
         WHERE listing_id = %s
         ORDER BY seq
           FOR UPDATE
        """,
        (listing_id,),
    )
    stored = {int(r[0]): (r[1], r[2], r[3]) for r in await cur.fetchall()}

    created = changed = restored = 0
    seqs: list[int] = []
    mediums: list[str] = []
    larges: list[str | None] = []
    for photo in photo_set.photos:
        seqs.append(photo.seq)
        mediums.append(photo.url_medium)
        larges.append(photo.url_large)
        old = stored.get(photo.seq)
        if old is None:
            created += 1
            continue
        if (old[0], old[1]) != (photo.url_medium, photo.url_large):
            changed += 1
        if old[2] is not None:
            restored += 1

    if seqs:
        await conn.execute(
            """
            INSERT INTO core.listing_photo AS p (
              listing_id, seq, url_medium, url_large, source_id, first_seen_at, last_seen_at, last_run_id,
              created_by, updated_by, field_source)
            SELECT %(listing)s, t.seq, t.medium, t.large, %(source)s, %(seen)s, %(seen)s, %(run)s,
                   %(actor)s, %(actor)s,
                   jsonb_build_object('url_medium', %(source)s::int, 'url_large', %(source)s::int)
              FROM unnest(%(seqs)s::smallint[], %(mediums)s::text[], %(larges)s::text[])
                   AS t(seq, medium, large)
            ON CONFLICT (listing_id, seq) DO UPDATE
               SET url_medium   = EXCLUDED.url_medium,
                   url_large    = EXCLUDED.url_large,
                   gone_at      = NULL,
                   last_seen_at = greatest(p.last_seen_at, EXCLUDED.last_seen_at),
                   last_run_id  = coalesce(EXCLUDED.last_run_id, p.last_run_id),
                   field_source = CASE
                     WHEN (p.url_medium, p.url_large)
                          IS DISTINCT FROM (EXCLUDED.url_medium, EXCLUDED.url_large)
                     THEN p.field_source || EXCLUDED.field_source ELSE p.field_source END,
                   updated_at   = CASE
                     WHEN (p.url_medium, p.url_large, p.gone_at)
                          IS DISTINCT FROM (EXCLUDED.url_medium, EXCLUDED.url_large, NULL::timestamptz)
                     THEN now() ELSE p.updated_at END,
                   updated_by   = CASE
                     WHEN (p.url_medium, p.url_large, p.gone_at)
                          IS DISTINCT FROM (EXCLUDED.url_medium, EXCLUDED.url_large, NULL::timestamptz)
                     THEN EXCLUDED.updated_by ELSE p.updated_by END
            """,
            {
                "listing": listing_id,
                "source": source_id,
                "seen": seen_at,
                "run": run_id,
                "actor": actor,
                "seqs": seqs,
                "mediums": mediums,
                "larges": larges,
            },
        )

    gone = 0
    if complete:
        missing = gone_seqs((seq for seq, old in stored.items() if old[2] is None), len(pairs))
        if missing:
            await conn.execute(
                """
                UPDATE core.listing_photo
                   SET gone_at = %s, updated_at = now(), updated_by = %s
                 WHERE listing_id = %s AND seq = ANY(%s::smallint[]) AND gone_at IS NULL
                """,
                (seen_at, actor, listing_id, missing),
            )
            gone = len(missing)

    return PhotoResult(
        created=created,
        changed=changed,
        restored=restored,
        gone=gone,
        rejected_urls=photo_set.rejected_urls,
    )
