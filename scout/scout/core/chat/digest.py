"""The Scouting plan digest of an AI turn (subsystem-shared-chat.md section 5a.4, work package CH-4).

Before each AI turn the worker finds the subjects of the turn and calls the context function of CH-0
(scout.core.plan_context) for each subject. The 8 notes with the highest score go into the new user turn
as the <scouting_plan_notes> block. The profile items of JRN-01 (preferences) go into the same block
(PLAN.md section 13.7, row CH-4: "The digest includes preferences").

Subjects:
1. The subject of the thread.
2. The record chips of the last 20 messages.
3. Area names in the new person messages: strict_word_similarity(area name, message) of 0.6 or more.
4. Addresses in the new person messages: a house number plus a street name, matched with the listing
   resolver of CH-0.
5. Topic keys: a word list for each key of core.note_topic.

Only new or changed entries go into a turn. core.chat_thread.digest_sent holds what the thread got:
{"<note id>": "<updated_at>", "p<preference id>": "<fingerprint>"}. A summary reset clears it.

Message text is data. This module reads it only to find names, addresses and topic words.
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from psycopg import AsyncConnection

from scout.core import plan_context as pc
from scout.core import plan_notes as pn

log = logging.getLogger(__name__)

MAX_NOTES = 8
MAX_PREFERENCES = 8
MAX_SUBJECTS = 5
RECENT_MESSAGES = 20
AREA_SIMILARITY = 0.6
MAX_TEXT = 4000

# Words that name a topic key of core.note_topic. A word matches as a whole word, in any case.
TOPIC_WORDS: dict[str, tuple[str, ...]] = {
    "schools": ("school", "schools", "elementary", "kindergarten", "teacher", "teachers"),
    "commute": ("commute", "commutes", "drive to work", "traffic", "freeway"),
    "safety": ("safe", "safety", "crime", "police"),
    "noise": ("noise", "noisy", "loud", "quiet"),
    "price": ("price", "prices", "cost", "budget", "afford", "expensive", "cheap"),
    "taxes": ("tax", "taxes"),
    "hoa": ("hoa",),
    "walkability": ("walk", "walkable", "walkability", "sidewalk", "sidewalks"),
    "food_drink": ("restaurant", "restaurants", "coffee", "brewery", "breweries", "bar", "bars", "wine"),
    "outdoors": ("park", "parks", "trail", "trails", "hike", "hiking", "ski", "skiing", "outdoors"),
    "transit": ("train", "trax", "bus", "transit", "station", "frontrunner"),
    "healthcare": ("hospital", "doctor", "clinic", "healthcare"),
    "shopping": ("shop", "shops", "shopping", "grocery", "store", "stores", "mall"),
    "weather": ("weather", "snow", "inversion", "smoke", "heat"),
    "neighbors": ("neighbor", "neighbors", "neighbour", "neighbours"),
    "house_layout": ("layout", "floor plan", "basement", "bedroom", "bedrooms", "kitchen", "garage"),
    "house_condition": ("roof", "foundation", "repair", "repairs", "renovation", "remodel", "condition"),
    "yard": ("yard", "garden", "lawn", "fence"),
    "views": ("view", "views"),
}
_TOPIC_RE = {
    key: re.compile(r"(?<!\w)(?:" + "|".join(re.escape(w) for w in words) + r")(?!\w)", re.IGNORECASE)
    for key, words in TOPIC_WORDS.items()
}
# A house number, an optional direction and one to four street words. Example: "1234 E Example Ave".
ADDRESS_RE = re.compile(
    r"(?<![\w.$,])(\d{2,6}\s+(?:[NSEWnsew]\.?\s+)?[A-Za-z][A-Za-z0-9.]*(?:\s+[A-Za-z][A-Za-z.]*){0,3})"
)


@dataclass
class Digest:
    """The entries of one turn and the new value of core.chat_thread.digest_sent."""

    entries: list[dict[str, Any]] = field(default_factory=list)
    sent: dict[str, str] = field(default_factory=dict)
    subjects: list[tuple[str, int]] = field(default_factory=list)
    topics: list[str] = field(default_factory=list)
    has_ai_note: bool = False


# Pure helpers -----------------------------------------------------------------------------------------


def find_topics(text: str) -> list[str]:
    """Return the topic keys whose words are in the text, in the order of TOPIC_WORDS."""
    return [key for key, rx in _TOPIC_RE.items() if rx.search(text)]


def find_addresses(text: str, limit: int = 3) -> list[str]:
    """Return the address-like parts of the text: a house number plus a street name."""
    out: list[str] = []
    for match in ADDRESS_RE.finditer(text):
        value = " ".join(match.group(1).split())
        if value not in out:
            out.append(value)
        if len(out) >= limit:
            break
    return out


def preference_fingerprint(item: Mapping[str, Any]) -> str:
    text = "|".join(
        str(item.get(k)) for k in ("statement", "polarity", "strength", "locked", "topic", "person")
    )
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def select_new(
    notes: Sequence[Mapping[str, Any]],
    updated: Mapping[int, str],
    preferences: Sequence[Mapping[str, Any]],
    sent: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Return the entries that the thread did not get yet, and the new digest_sent value.

    A note goes again only when its updated_at changed. A preference goes again only when its text,
    its strength or its lock changed.
    """
    out: list[dict[str, Any]] = []
    new_sent = {str(k): str(v) for k, v in sent.items()}
    for note in notes:
        nid = int(note["note_id"])
        stamp = updated.get(nid, "")
        if new_sent.get(str(nid)) == stamp:
            continue
        out.append(dict(note))
        new_sent[str(nid)] = stamp
    for pref in preferences:
        key = f"p{int(pref['preference_id'])}"
        mark = preference_fingerprint(pref)
        if new_sent.get(key) == mark:
            continue
        out.append(dict(pref))
        new_sent[key] = mark
    return out, new_sent


def note_entry(item: Mapping[str, Any], *, criterion: bool = False) -> dict[str, Any]:
    """Return the digest line of one note of the context function."""
    entry: dict[str, Any] = {
        "note_id": int(item["note_id"]),
        "summary_line": item.get("summary_line"),
        "note_text": item.get("note_text") or "",
        "client": item.get("client"),
        "topics": list(item.get("topics") or []),
        "why_matched": item.get("why_matched") or "",
    }
    if item.get("pinned_text"):
        entry["pinned_text"] = item["pinned_text"]
    if criterion:
        entry["household_criterion"] = True
    return entry


# Database -----------------------------------------------------------------------------------------------


async def find_areas(conn: AsyncConnection, text: str, limit: int = 3) -> list[int]:
    """Return the areas whose name is in the text as whole words (strict word similarity 0.6 or more)."""
    text = text[:MAX_TEXT]
    if not text.strip():
        return []
    rows = await pn.fetch_dicts(
        conn,
        "SELECT id, public.strict_word_similarity(lower(name), lower(%s)) AS sim FROM core.area"
        " WHERE NOT is_rule_area AND length(name) >= 3"
        "   AND public.strict_word_similarity(lower(name), lower(%s)) >= %s"
        " ORDER BY sim DESC, length(name) DESC, id LIMIT %s",
        (text, text, AREA_SIMILARITY, limit),
    )
    return [int(r["id"]) for r in rows]


async def find_listings(conn: AsyncConnection, text: str) -> list[int]:
    """Return the listings whose address is in the text. Only a clear match counts."""
    out: list[int] = []
    for address in find_addresses(text):
        # The pattern can take words after the street name. Try shorter texts until one listing matches.
        words = address.split()
        for size in range(len(words), 1, -1):
            res = await pn.resolve_record(conn, "listing", " ".join(words[:size]))
            if res.record is not None:
                if int(res.record["id"]) not in out:
                    out.append(int(res.record["id"]))
                break
    return out


async def find_subjects(
    conn: AsyncConnection, thread: Mapping[str, Any], texts: Sequence[str]
) -> tuple[list[tuple[str, int]], list[str]]:
    """Return the subjects and the topic keys of a turn. The new messages come first."""
    joined = "\n".join(texts)[:MAX_TEXT]
    subjects: list[tuple[str, int]] = []

    def add(kind: str, rid: int) -> None:
        if (kind, rid) not in subjects:
            subjects.append((kind, rid))

    for area_id in await find_areas(conn, joined):
        add("area", area_id)
    for listing_id in await find_listings(conn, joined):
        add("listing", listing_id)
    if thread.get("entity_type") and thread.get("entity_id"):
        add(str(thread["entity_type"]), int(thread["entity_id"]))
    rows = await pn.fetch_dicts(
        conn,
        "SELECT refs FROM (SELECT id, refs FROM core.chat_message WHERE thread_id = %s AND deleted_at IS NULL"
        " ORDER BY id DESC LIMIT %s) m WHERE jsonb_array_length(refs) > 0 ORDER BY id DESC",
        (thread["id"], RECENT_MESSAGES),
    )
    for row in rows:
        for ref in row["refs"] or []:
            if ref.get("entity_type") in pn.ENTITY_TYPES and isinstance(ref.get("entity_id"), int):
                add(ref["entity_type"], int(ref["entity_id"]))
    return subjects[:MAX_SUBJECTS], find_topics(joined)


async def build(
    conn: AsyncConnection, viewer_id: int, thread: Mapping[str, Any], texts: Sequence[str]
) -> Digest:
    """Return the digest of one AI turn. thread needs id, entity_type, entity_id and digest_sent."""
    from scout.mcp.tools.plan import preferences as load_preferences

    subjects, topics = await find_subjects(conn, thread, texts)
    best: dict[int, tuple[int, dict[str, Any]]] = {}

    def take(item: Mapping[str, Any], criterion: bool = False) -> None:
        nid = int(item["note_id"])
        score = int(item.get("score") or 0)
        if nid not in best or score > best[nid][0]:
            best[nid] = (score, note_entry(item, criterion=criterion))

    calls: list[dict[str, Any]] = [{kind: rid} for kind, rid in subjects]
    if not calls and topics:
        calls = [{}]
    for subject in calls:
        try:
            async with conn.transaction():
                ctx = await pc.get_context(conn, viewer_id, topics=topics, max_notes=MAX_NOTES, **subject)
        except pn.PlanNoteError as exc:
            log.info("The digest skipped one subject (%s).", exc.code)
            continue
        for item in (*ctx.get("notes_from_other_person", ()), *ctx.get("notes_from_you", ())):
            take(item)
        for item in ctx.get("household_criteria", ()):
            take(item, criterion=True)

    ranked = sorted(best.values(), key=lambda pair: (-pair[0], pair[1]["note_id"]))[:MAX_NOTES]
    notes = [entry for _, entry in ranked]
    updated: dict[int, str] = {}
    if notes:
        rows = await pn.fetch_dicts(
            conn,
            "SELECT id, updated_at FROM core.scouting_note WHERE id = ANY(%s)",
            ([n["note_id"] for n in notes],),
        )
        updated = {int(r["id"]): r["updated_at"].isoformat() for r in rows}
    prefs = (await load_preferences(conn, topics, MAX_PREFERENCES)) or []
    sent = thread.get("digest_sent") if isinstance(thread.get("digest_sent"), dict) else {}
    entries, new_sent = select_new(notes, updated, prefs, sent or {})
    has_ai = any(e.get("client") not in (None, "ui") for e in entries if "note_id" in e)
    return Digest(entries, new_sent, subjects, topics, has_ai)
