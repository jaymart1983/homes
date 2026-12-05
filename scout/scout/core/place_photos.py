"""Place card photos from the Google Places API (New) (branch places-photos, owner 2026-11-18).

Flow (lazy: only an open place card asks, never a map pin):
1. The app (POST /api/places/{id}/photos) checks the gate. When the gate passes, it writes one "pending"
   set row and queues the job scout:place_photos.search. The app sends no outbound request.
2. The worker job sends one Text Search, picks the match (similar name, 200 m or nearer), stores the Google
   place ID and writes up to 5 photo names into the set. It also stores the name signal of the location
   check (near, spot or far, name_signal()). A far name (0.9 or more, beyond 200 m, no near match) marks the
   place suspect with the reason google-name-far. No Google coordinate is stored.
   Then it loads photo 0: one media call gives a
   short-lived photoUri, and one free GET gives the bytes. The bytes go into a hand-off row.
3. The app serves the bytes from its own origin (GET /api/places/{id}/photos/{i}/image). The CSP stays the
   E-7 policy, and the browser sends no request to a Google host.
4. An arrow on the card asks for the next photo (POST /api/places/{id}/photos/{i}). Each photo costs one
   media call only when a person looks at it.

Money guard (the tests come first: tests/core/test_place_photos_unit.py, tests/app/test_place_photos_db.py):
- The provider row google-places is off after install. With the row off, with the global pause on, or with
  no key, nothing is sent and the card shows no photo.
- reserve() counts each billable call before it leaves (also a call that fails). It refuses a call at the
  daily cap or at the monthly cap of its kind. The day is a Pacific day, as Google bills.
- The caps come from the settings google_places.<kind>_daily_cap and google_places.<kind>_monthly_cap.
  A setting cannot go above HARD_CEILING (the free events of a month). A bad value gives the default.
- At a cap the card shows no photo. Nothing shows an error.
- A search with no match stores "none". The same place then gets no search for 30 days. A match with no
  photo does the same. An error waits 1 day.

Google terms (Places API policies, checked on 2026-11-18):
- Only the place ID is stored with no time limit (jobs.place_photo_match).
- Photo names expire and must not be cached. The set row keeps them 10 minutes at most (SET_TTL).
- The photoUri is never stored. The bytes stay 10 minutes at most. The browser gets max-age 600.
- The card shows the author attributions of each photo (with the link) and the text "Google Maps".
"""

from __future__ import annotations

import logging
import math
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from scout.core import location_check
from scout.egress import google_places as gp
from scout.ingest.provider_state import read_global_pause

log = logging.getLogger("scout.place_photos")

PROVIDER_KEY = gp.PROVIDER_KEY
KINDS = ("search", "photo")
BILLING_TZ = "America/Los_Angeles"
DEFAULT_CAPS = {"search": (40, 4500), "photo": (40, 900)}
#: The free events of a month: 5,000 Text Search Pro and 1,000 Place Photos. No setting goes above them.
HARD_CEILING = {"search": 5000, "photo": 1000}
NAME_MIN = 0.6
#: A hit beyond MATCH_RADIUS_M with this name similarity or more gives the location signal "far".
FAR_NAME_MIN = 0.9
MATCH_RADIUS_M = 200.0
#: A hit with another name is a match when it is this near and alone. Our place names can be old.
SAME_SPOT_M = 30.0
#: The other hits must be farther than this.
SAME_SPOT_ALONE_M = 100.0
NONE_DAYS = 30
ERROR_DAYS = 1
SET_TTL_MIN = 10
PENDING_TTL_MIN = 2
QUEUE = "interactive"
SEARCH_TASK = "scout:place_photos.search"
IMAGE_TASK = "scout:place_photos.image"
ATTRIBUTION = "Google Maps"

STATE_PENDING, STATE_READY, STATE_NONE = "pending", "ready", "none"


# ---------------------------------------------------------------- caps (money guard)


@dataclass(frozen=True)
class Caps:
    day: int
    month: int


def setting_key(kind: str, period: str) -> str:
    return f"google_places.{kind}_{period}_cap"


SETTING_KEYS = tuple(setting_key(k, p) for k in KINDS for p in ("daily", "monthly"))


def _cap_value(value: Any, default: int, ceiling: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return default
    return min(value, ceiling)


def caps_from_settings(values: Mapping[str, Any]) -> dict[str, Caps]:
    """Return the caps of each kind. A bad value gives the default. No value goes above HARD_CEILING."""
    out: dict[str, Caps] = {}
    for kind in KINDS:
        ceiling = HARD_CEILING[kind]
        day_default, month_default = DEFAULT_CAPS[kind]
        month = _cap_value(values.get(setting_key(kind, "monthly")), month_default, ceiling)
        day = _cap_value(values.get(setting_key(kind, "daily")), day_default, ceiling)
        out[kind] = Caps(day=min(day, month), month=month)
    return out


def within_caps(day_calls: int, month_calls: int, caps: Caps) -> bool:
    """Return True when one more call stays within the daily cap and the monthly cap."""
    return day_calls < caps.day and month_calls < caps.month


async def read_caps(conn: AsyncConnection) -> dict[str, Caps]:
    cur = await conn.execute("SELECT key, value FROM ops.setting WHERE key = ANY(%s)", (list(SETTING_KEYS),))
    return caps_from_settings({str(k): v for k, v in await cur.fetchall()})


# The day of each statement is (now() AT TIME ZONE %(tz)s)::date, the Pacific day of Google billing.
_USAGE_SQL = """
SELECT coalesce(sum(calls) FILTER (WHERE day = (now() AT TIME ZONE %(tz)s)::date), 0)::int,
       coalesce(sum(calls), 0)::int
  FROM jobs.google_places_usage
 WHERE kind = %(kind)s
   AND day >= date_trunc('month', (now() AT TIME ZONE %(tz)s)::date)::date
   AND day <= (now() AT TIME ZONE %(tz)s)::date
"""

_ENSURE_SQL = """
INSERT INTO jobs.google_places_usage (day, kind) VALUES ((now() AT TIME ZONE %(tz)s)::date, %(kind)s)
ON CONFLICT (day, kind) DO NOTHING
"""

_LOCK_SQL = """
SELECT calls FROM jobs.google_places_usage
 WHERE day = (now() AT TIME ZONE %(tz)s)::date AND kind = %(kind)s FOR UPDATE
"""

_ADD_SQL = """
UPDATE jobs.google_places_usage SET calls = calls + 1, updated_at = now()
 WHERE day = (now() AT TIME ZONE %(tz)s)::date AND kind = %(kind)s
"""


def _check_kind(kind: str) -> None:
    if kind not in KINDS:
        raise ValueError(f"The kind {kind!r} is not a billable kind.")


async def usage(conn: AsyncConnection, kind: str) -> tuple[int, int]:
    """Return (calls today, calls this month) of one kind."""
    _check_kind(kind)
    cur = await conn.execute(_USAGE_SQL, {"kind": kind, "tz": BILLING_TZ})  # type: ignore[arg-type]
    row = await cur.fetchone()
    return (int(row[0]), int(row[1])) if row else (0, 0)


async def has_room(conn: AsyncConnection, kind: str) -> bool:
    """Return True when the caps permit one more call of the kind. This check counts nothing."""
    day, month = await usage(conn, kind)
    return within_caps(day, month, (await read_caps(conn))[kind])


async def reserve(conn: AsyncConnection, kind: str) -> bool:
    """Count one billable call before it leaves. Return False at a cap. Then the call must not leave.

    The row lock of the day row serializes the reservations of one kind. Thus two workers cannot both
    take the last call under a cap.
    """
    _check_kind(kind)
    caps = (await read_caps(conn))[kind]
    params = {"kind": kind, "tz": BILLING_TZ}
    async with conn.transaction():
        await conn.execute(_ENSURE_SQL, params)  # type: ignore[arg-type]
        await conn.execute(_LOCK_SQL, params)  # type: ignore[arg-type]
        day, month = await usage(conn, kind)
        if not within_caps(day, month, caps):
            return False
        await conn.execute(_ADD_SQL, params)  # type: ignore[arg-type]
    return True


async def provider_ready(conn: AsyncConnection) -> bool:
    """Return True when the provider row is on and not paused, and the global pause is off."""
    cur = await conn.execute(
        "SELECT enabled AND (paused_until IS NULL OR paused_until <= now())"
        " FROM jobs.provider WHERE key = %s",
        (PROVIDER_KEY,),
    )
    row = await cur.fetchone()
    if row is None or not row[0]:
        return False
    return not await read_global_pause(conn)


# ---------------------------------------------------------------- matcher

_STOP = frozenset({"the", "and", "of", "at", "a", "an"})


def normalize_name(name: str) -> str:
    """Return the name in lower case with no accents, no punctuation and no small words."""
    text = unicodedata.normalize("NFKD", name or "")
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    text = text.replace("&", " and ").replace("'", "").replace("’", "")
    words = re.sub(r"[^a-z0-9]+", " ", text).split()
    return " ".join(w for w in words if w not in _STOP)


def name_similarity(a: str, b: str) -> float:
    """Return a similarity of two place names from 0 to 1.

    1.0: the same name. 0.9: each word of one name is in the other ("Smith's" and "Smith's Marketplace").
    Else the larger of the word overlap and the character ratio of the words that differ. A shared word
    such as "Fitness" thus does not make "Planet Fitness" similar to "Crunch Fitness".
    """
    na, nb = normalize_name(a), normalize_name(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    ta, tb = set(na.split()), set(nb.split())
    if ta <= tb or tb <= ta:
        return 0.9
    overlap = len(ta & tb) / len(ta | tb)
    diff = SequenceMatcher(None, " ".join(sorted(ta - tb)), " ".join(sorted(tb - ta))).ratio()
    return max(overlap, diff)


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Return the great circle distance in meters."""
    r = 6371008.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(h)))


def pick_match(
    name: str, lat: float, lon: float, hits: Sequence[gp.PlaceHit], known_id: str | None = None
) -> gp.PlaceHit | None:
    """Return the Google place of our place, or None.

    A hit must be MATCH_RADIUS_M or nearer. The hit with the stored Google ID wins. Else the hit with the
    most similar name wins (NAME_MIN or more). The nearer hit wins between two equal names.
    With no similar name, a hit SAME_SPOT_M or nearer wins when each other hit is farther
    than SAME_SPOT_ALONE_M.
    """
    near = [(h, distance_m(lat, lon, h.lat, h.lon)) for h in hits]
    near = [(h, d) for h, d in near if d <= MATCH_RADIUS_M]
    if known_id:
        for h, _ in near:
            if h.google_id == known_id:
                return h
    scored = [(name_similarity(name, h.name), -d, h) for h, d in near]
    scored = [s for s in scored if s[0] >= NAME_MIN]
    if scored:
        return max(scored, key=lambda s: (s[0], s[1]))[2]
    # The business at the point can have a new name. Use it when it is the only hit at that spot.
    near.sort(key=lambda hd: hd[1])
    if near and near[0][1] <= SAME_SPOT_M and all(d > SAME_SPOT_ALONE_M for _, d in near[1:]):
        return near[0][0]
    return None


def name_signal(
    name: str, lat: float, lon: float, hits: Sequence[gp.PlaceHit], best: gp.PlaceHit | None
) -> str | None:
    """Return the location signal of one Text Search (scout.core.location_check). A pure function.

    near: the match has a similar name. spot: the match has another name at the same spot.
    far: no match, and a hit with a close name (FAR_NAME_MIN or more) is beyond MATCH_RADIUS_M.
    None: no signal. The signal holds no Google coordinate.
    """
    if best is not None:
        return "near" if name_similarity(name, best.name) >= NAME_MIN else "spot"
    for h in hits:
        if (
            distance_m(lat, lon, h.lat, h.lon) > MATCH_RADIUS_M
            and name_similarity(name, h.name) >= FAR_NAME_MIN
        ):
            return "far"
    return None


# ---------------------------------------------------------------- views (app)


def image_src(place_id: int, index: int, set_id: int) -> str:
    return f"/api/places/{place_id}/photos/{index}/image?v={set_id}"


def build_view(place_id: int, set_row: Mapping[str, Any] | None, images: Mapping[int, str]) -> dict[str, Any]:
    """Return the JSON of the card. It has no photo name and no Google URL other than the author links."""
    if set_row is None:
        return {"place_id": place_id, "state": STATE_NONE, "reason": "off", "photos": [], "attribution": None}
    state = str(set_row["state"])
    photos: list[dict[str, Any]] = []
    if state == STATE_READY:
        for i, p in enumerate(set_row.get("photos") or []):
            photos.append(
                {
                    "index": i,
                    "state": images.get(i, "idle"),
                    "src": image_src(place_id, i, int(set_row["id"]))
                    if images.get(i) == STATE_READY
                    else None,
                    "width": int(p.get("w") or 0),
                    "height": int(p.get("h") or 0),
                    "authors": [{"name": a.get("name"), "uri": a.get("uri")} for a in p.get("authors") or []],
                }
            )
    return {
        "place_id": place_id,
        "state": state,
        "reason": set_row.get("reason"),
        "photos": photos,
        "attribution": ATTRIBUTION if photos else None,
    }


def none_view(place_id: int, reason: str) -> dict[str, Any]:
    return {"place_id": place_id, "state": STATE_NONE, "reason": reason, "photos": [], "attribution": None}


class PlaceMissing(LookupError):
    """The place does not exist or is hidden."""


_SET_SQL = """
SELECT id, state, reason, photos, expires_at FROM jobs.place_photo_set
 WHERE place_id = %s AND expires_at > now()
"""

_MATCH_GATE_SQL = """
SELECT outcome, photo_count,
       looked_up_at > now() - make_interval(days => %(none_days)s) AS fresh,
       looked_up_at > now() - make_interval(days => %(error_days)s) AS fresh_error
  FROM jobs.place_photo_match WHERE place_id = %(place_id)s
"""

_QUEUE_SQL = (
    "INSERT INTO jobs.procrastinate_jobs (queue_name, task_name, lock, args)"
    " VALUES (%s, %s, %s, %s) RETURNING id"
)


async def _place_visible(conn: AsyncConnection, place_id: int) -> bool:
    cur = await conn.execute(
        "SELECT 1 FROM core.place WHERE id = %s AND hidden_at IS NULL AND geom IS NOT NULL", (place_id,)
    )
    return await cur.fetchone() is not None


async def _set_row(conn: AsyncConnection, place_id: int) -> dict[str, Any] | None:
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(_SET_SQL, (place_id,))
    return await cur.fetchone()


async def _images(conn: AsyncConnection, set_id: int) -> dict[int, str]:
    cur = await conn.execute("SELECT idx, state FROM jobs.place_photo_image WHERE set_id = %s", (set_id,))
    return {int(i): str(s) for i, s in await cur.fetchall()}


async def read_view(conn: AsyncConnection, place_id: int) -> dict[str, Any]:
    """Return the card JSON of the current set. No set gives state none. This read changes nothing."""
    row = await _set_row(conn, place_id)
    images = await _images(conn, int(row["id"])) if row else {}
    return build_view(place_id, row, images)


async def gate(conn: AsyncConnection, place_id: int) -> str | None:
    """Return the reason that stops a new search, or None when a search can go."""
    if not await provider_ready(conn):
        return "off"
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        _MATCH_GATE_SQL,  # type: ignore[arg-type]
        {"place_id": place_id, "none_days": NONE_DAYS, "error_days": ERROR_DAYS},
    )
    m = await cur.fetchone()
    if m is not None:
        if m["outcome"] == "none" and m["fresh"]:
            return "no_match"
        if m["outcome"] == "error" and m["fresh_error"]:
            return "error"
        if m["outcome"] == "match" and m["photo_count"] == 0 and m["fresh"]:
            return "no_photos"
    if not await has_room(conn, "search"):
        return "cap"
    return None


async def _queue(conn: AsyncConnection, task: str, place_id: int, args: Mapping[str, Any]) -> int:
    cur = await conn.execute(_QUEUE_SQL, (QUEUE, task, f"place-photos:{place_id}", Jsonb(dict(args))))
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def request_photos(conn: AsyncConnection, place_id: int) -> dict[str, Any]:
    """The card opened. Return the current set, or start a search when the gate passes.

    Raise PlaceMissing for a place that does not exist. The function sends no outbound request.
    """
    async with conn.transaction():
        if not await _place_visible(conn, place_id):
            raise PlaceMissing(place_id)
        await conn.execute(
            "DELETE FROM jobs.place_photo_set WHERE place_id = %s AND expires_at <= now()", (place_id,)
        )
        if await _set_row(conn, place_id) is None:
            reason = await gate(conn, place_id)
            if reason is not None:
                return none_view(place_id, reason)
            cur = await conn.execute(
                "INSERT INTO jobs.place_photo_set (place_id, expires_at)"
                " VALUES (%s, now() + make_interval(mins => %s))"
                " ON CONFLICT (place_id) DO NOTHING RETURNING id",
                (place_id, PENDING_TTL_MIN),
            )
            if await cur.fetchone() is not None:
                await _queue(conn, SEARCH_TASK, place_id, {"place_id": place_id})
    return await read_view(conn, place_id)


async def request_image(conn: AsyncConnection, place_id: int, index: int) -> dict[str, Any]:
    """An arrow moved to photo index. Queue its load once. At the photo cap the photo gets state none."""
    async with conn.transaction():
        row = await _set_row(conn, place_id)
        if row is None or row["state"] != STATE_READY or not 0 <= index < len(row["photos"] or []):
            return await read_view(conn, place_id)
        room = await provider_ready(conn) and await has_room(conn, "photo")
        cur = await conn.execute(
            "INSERT INTO jobs.place_photo_image (set_id, idx, state) VALUES (%s, %s, %s)"
            " ON CONFLICT (set_id, idx) DO NOTHING RETURNING idx",
            (row["id"], index, STATE_PENDING if room else STATE_NONE),
        )
        if room and await cur.fetchone() is not None:
            await _queue(conn, IMAGE_TASK, place_id, {"place_id": place_id, "index": index})
    return await read_view(conn, place_id)


async def read_image(
    conn: AsyncConnection, place_id: int, index: int, set_id: int
) -> tuple[str, bytes] | None:
    """Return (content type, bytes) of a ready photo of the current set, or None."""
    cur = await conn.execute(
        """
        SELECT i.content_type, i.body FROM jobs.place_photo_image i
          JOIN jobs.place_photo_set s ON s.id = i.set_id
         WHERE s.id = %s AND s.place_id = %s AND s.expires_at > now() AND i.idx = %s AND i.state = 'ready'
        """,
        (set_id, place_id, index),
    )
    row = await cur.fetchone()
    return (str(row[0]), bytes(row[1])) if row else None


# ---------------------------------------------------------------- worker


def _describe(exc: BaseException) -> str:
    """Return a safe text of an error. Only the Google errors of this code have a safe message."""
    if isinstance(exc, gp.GooglePlacesError):
        return str(exc)
    return type(exc).__name__


async def _close(conn: AsyncConnection, set_id: int, reason: str) -> str:
    await conn.execute(
        "UPDATE jobs.place_photo_set SET state = 'none', reason = %s, photos = '[]'::jsonb,"
        " expires_at = now() + make_interval(mins => %s) WHERE id = %s",
        (reason, SET_TTL_MIN, set_id),
    )
    return reason


_PLACE_SQL = """
SELECT name, ST_Y(geom::geometry) AS lat, ST_X(geom::geometry) AS lon, google_place_id
  FROM core.place WHERE id = %s AND hidden_at IS NULL AND geom IS NOT NULL
"""

_MATCH_SAVE_SQL = """
INSERT INTO jobs.place_photo_match (place_id, outcome, google_place_id, photo_count, looked_up_at,
                                     name_signal)
VALUES (%(place_id)s, %(outcome)s, %(gid)s, %(count)s, now(), %(signal)s)
ON CONFLICT (place_id) DO UPDATE
   SET outcome = EXCLUDED.outcome, google_place_id = EXCLUDED.google_place_id,
       photo_count = EXCLUDED.photo_count, looked_up_at = EXCLUDED.looked_up_at,
       name_signal = EXCLUDED.name_signal
"""

# A known match keeps its Google ID. A search with no near hit then gives photo_count 0 for 30 days.
_MATCH_KEEP_SQL = """
INSERT INTO jobs.place_photo_match (place_id, outcome, looked_up_at, name_signal)
VALUES (%(place_id)s, %(outcome)s, now(), %(signal)s)
ON CONFLICT (place_id) DO UPDATE
   SET outcome = CASE WHEN jobs.place_photo_match.outcome = 'match' THEN 'match' ELSE EXCLUDED.outcome END,
       photo_count = 0, looked_up_at = now(), name_signal = EXCLUDED.name_signal
"""

_DISABLE_SQL = """
UPDATE jobs.provider SET enabled = false, pause_reason = %(reason)s, updated_at = now() WHERE key = %(key)s
"""

_NOTIFY_SQL = """
INSERT INTO ops.notification (user_id, kind, severity, title, body, link, refs)
VALUES (NULL, 'provider.disabled', 'alert', %(title)s, %(body)s, '/jobs', %(refs)s)
"""

FIELD_MASK_REASON = (
    "A Google answer had a field outside the field mask. The worker disabled the provider, "
    "because such a request can have a higher price."
)


async def _disable_provider(conn: AsyncConnection) -> None:
    log.error("%s", FIELD_MASK_REASON)
    async with conn.transaction():
        await conn.execute(_DISABLE_SQL, {"key": PROVIDER_KEY, "reason": FIELD_MASK_REASON})
        await conn.execute(
            _NOTIFY_SQL,
            {
                "title": f"Provider {PROVIDER_KEY} is disabled",
                "body": FIELD_MASK_REASON
                + " Open the Google Cloud billing report before you enable it again.",
                "refs": Jsonb({"provider": PROVIDER_KEY, "reason": "field_mask"}),
            },
        )


def _photo_json(p: gp.PhotoRef) -> dict[str, Any]:
    return {
        "name": p.name,
        "w": p.width,
        "h": p.height,
        "authors": [{"name": a.name, "uri": a.uri} for a in p.authors],
    }


async def run_search(pool: Any, egress: Any, place_id: int, *, env: Mapping[str, str] | None = None) -> str:
    """The worker job of a pending set. Return a short result code for the job log."""
    async with pool.connection() as conn:
        row = await _set_row(conn, place_id)
        if row is None or row["state"] != STATE_PENDING:
            return "skip"
        set_id = int(row["id"])
        cur = conn.cursor(row_factory=dict_row)
        await cur.execute(_PLACE_SQL, (place_id,))
        place = await cur.fetchone()
        if place is None or not place["name"]:
            return await _close(conn, set_id, "gone")
        key = gp.load_key(env)
        if key is None:
            return await _close(conn, set_id, "no_key")
        if egress is None or not await provider_ready(conn):
            return await _close(conn, set_id, "off")
        if not await reserve(conn, "search"):
            return await _close(conn, set_id, "cap")
        cur = await conn.execute(
            "SELECT google_place_id FROM jobs.place_photo_match WHERE place_id = %s AND outcome = 'match'",
            (place_id,),
        )
        known_row = await cur.fetchone()
        known = (known_row[0] if known_row else None) or place["google_place_id"]
    try:
        hits = await gp.search(egress, key, str(place["name"]), float(place["lat"]), float(place["lon"]))
    except Exception as exc:  # noqa: BLE001 - each failure gives "no photo". The card shows no error.
        log.warning("The Google Text Search of place %s failed: %s", place_id, _describe(exc))
        async with pool.connection() as conn:
            if isinstance(exc, gp.FieldMaskError):
                await _disable_provider(conn)
            await conn.execute(
                "INSERT INTO jobs.place_photo_match (place_id, outcome) VALUES (%s, 'error')"
                " ON CONFLICT (place_id) DO UPDATE SET outcome = 'error', looked_up_at = now()"
                " WHERE jobs.place_photo_match.outcome <> 'match'",
                (place_id,),
            )
            return await _close(conn, set_id, "error")
    best = pick_match(str(place["name"]), float(place["lat"]), float(place["lon"]), hits, known_id=known)
    signal = name_signal(str(place["name"]), float(place["lat"]), float(place["lon"]), hits, best)
    async with pool.connection() as conn:
        async with conn.transaction():
            # The location check reads the signal. A far name marks the place suspect (google-name-far).
            await location_check.note_google_signal(conn, place_id, signal)
            if best is None:
                await conn.execute(
                    _MATCH_KEEP_SQL, {"place_id": place_id, "outcome": "none", "signal": signal}
                )
                return await _close(conn, set_id, "no_match")
            await conn.execute(
                _MATCH_SAVE_SQL,
                {
                    "place_id": place_id,
                    "outcome": "match",
                    "gid": best.google_id,
                    "count": len(best.photos),
                    "signal": signal,
                },
            )
            if not best.photos:
                return await _close(conn, set_id, "no_photos")
            cur = await conn.execute(
                "UPDATE jobs.place_photo_set SET state = 'ready', reason = NULL, photos = %s,"
                " expires_at = now() + make_interval(mins => %s)"
                " WHERE id = %s AND state = 'pending' RETURNING id",
                (Jsonb([_photo_json(p) for p in best.photos[: gp.MAX_PHOTOS]]), SET_TTL_MIN, set_id),
            )
            if await cur.fetchone() is None:
                return "skip"
            await conn.execute(
                "INSERT INTO jobs.place_photo_image (set_id, idx) VALUES (%s, 0) ON CONFLICT DO NOTHING",
                (set_id,),
            )
    await run_image(pool, egress, place_id, 0, env=env, key=key)
    return "ready"


async def _image_none(conn: AsyncConnection, set_id: int, index: int, reason: str) -> str:
    await conn.execute(
        "UPDATE jobs.place_photo_image SET state = 'none'"
        " WHERE set_id = %s AND idx = %s AND state = 'pending'",
        (set_id, index),
    )
    return reason


async def run_image(
    pool: Any,
    egress: Any,
    place_id: int,
    index: int,
    *,
    env: Mapping[str, str] | None = None,
    key: str | None = None,
) -> str:
    """The worker job of one pending photo: one media call (billable) and one free GET of the bytes."""
    async with pool.connection() as conn:
        cur = conn.cursor(row_factory=dict_row)
        await cur.execute(
            """
            SELECT s.id, s.photos, i.state FROM jobs.place_photo_set s
              JOIN jobs.place_photo_image i ON i.set_id = s.id AND i.idx = %s
             WHERE s.place_id = %s AND s.state = 'ready' AND s.expires_at > now()
            """,
            (index, place_id),
        )
        row = await cur.fetchone()
        if row is None or row["state"] != STATE_PENDING:
            return "skip"
        set_id = int(row["id"])
        photos = row["photos"] or []
        if not 0 <= index < len(photos):
            return await _image_none(conn, set_id, index, "gone")
        key = key or gp.load_key(env)
        if key is None:
            return await _image_none(conn, set_id, index, "no_key")
        if egress is None or not await provider_ready(conn):
            return await _image_none(conn, set_id, index, "off")
        if not await reserve(conn, "photo"):
            return await _image_none(conn, set_id, index, "cap")
    try:
        uri = await gp.photo_uri(egress, key, str(photos[index]["name"]))
        data, kind = await gp.photo_bytes(egress, uri)
    except Exception as exc:  # noqa: BLE001 - each failure gives "no photo". The card shows no error.
        log.warning("The Google photo %s of place %s failed: %s", index, place_id, _describe(exc))
        async with pool.connection() as conn:
            return await _image_none(conn, set_id, index, "error")
    async with pool.connection() as conn:
        await conn.execute(
            "UPDATE jobs.place_photo_image SET state = 'ready', content_type = %s, body = %s"
            " WHERE set_id = %s AND idx = %s AND state = 'pending'",
            (kind, data, set_id, index),
        )
    return "ready"


async def purge(conn: AsyncConnection) -> int:
    """Delete each expired set with its images. Return the count of deleted sets."""
    cur = await conn.execute("DELETE FROM jobs.place_photo_set WHERE expires_at <= now()")
    return cur.rowcount or 0
