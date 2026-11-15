"""NowPlayingUtah iCal feed (work package EVT-01).

Sources: proposal-data-first.md section 7.3, research/events.md sections 6, 7 and Verification,
PLAN.md section 5 (row "NowPlayingUtah iCal"), judge must_fix (cost-safety, requirements), Q22.

The provider is disabled. It stays disabled until the Utah Cultural Alliance gives permission for a daily
read and names the client name (owner action 0.11). Two gates must both be open before a request leaves:
1. The provider row nowplayingutah is enabled. The migration installs it disabled.
2. The setting events.nowplayingutah holds the permission note and the client name
   ({"permission": "...", "client_name": "..."}). The code refuses a browser client name, for example a
   name with "Mozilla" or "Safari". The connector never sends a browser name to pass a block.

What the connector does (daily schedule events.nowplayingutah):
1. It sends one GET request for the full feed (about 10.5 MB).
2. It keeps each VEVENT that has not ended. One raw record for each occurrence (external id npu:<UID>).
3. normalize() makes one event candidate for each VEVENT. It is a pure function.
   The feed has street addresses and no coordinates. The sink uses ops.geocode_cache for the point.
   A new address waits for the job events.geocode. The next run stores the event.
4. The first part of the UID is the event id of the series. Repeated occurrences share the series_key.

Stop rule: an HTTP 403 or 429 response pauses the provider for 24 hours. Three blocks in sequence
disable it. The research measured HTTP 403 for a custom client name, so the first run can disable it.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any, ClassVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from scout.connectors.events_common import check_daily_limit, extend_pause
from scout.egress.http import EgressNetworkError
from scout.ingest import event_match
from scout.ingest.connector import Candidate, Connector, RawItem, RejectRecord, TransientError
from scout.ingest.context import RunContext
from scout.ingest.event_match import EventFacts, event_candidate
from scout.ingest.provider_state import ProviderBlocked
from scout.ingest.registry import register_connector
from scout.ingest.sinks import register_sink
from scout.jobs.kinds import register_schedule_kind

log = logging.getLogger(__name__)

CONNECTOR_KEY = "nowplayingutah"
SOURCE_SLUG = "nowplayingutah"
PROVIDER_KEY = "nowplayingutah"
SCHEDULE_KIND = "events.nowplayingutah"
SETTING_KEY = "events.nowplayingutah"
FEED_URL = "https://nowplayingutah.com/wp-json/apollo/v1/calendar/subscribe/all?format=ics"
DAILY_LIMIT = 2
DEFAULT_TZ = "America/Denver"
HTTP_TIMEOUT_S = 180.0
MAX_RESPONSE_BYTES = 48 * 1024 * 1024
#: A VEVENT that ended before now minus this time stays out of the store.
KEEP_AFTER_END = timedelta(days=1)

_BROWSER_NAMES = re.compile(r"mozilla|safari|chrome|applewebkit|gecko|firefox|edge/|opera|msie|trident", re.I)
_CLIENT_NAME = re.compile(r"^[\x21-\x7e][\x20-\x7e]{2,149}$")
_UID_SERIES = re.compile(r"^(\d+)-")
_CATEGORY_WORDS: tuple[tuple[str, str], ...] = (
    ("festival", "festival"),
    ("market", "market"),
    ("sport", "sports"),
    ("music", "music"),
    ("concert", "music"),
    ("theat", "theatre"),
    ("dance", "theatre"),
    ("opera", "theatre"),
    ("comedy", "theatre"),
    ("family", "family"),
    ("kid", "family"),
    ("children", "family"),
    ("art", "arts"),
    ("museum", "arts"),
    ("exhibit", "arts"),
    ("gallery", "arts"),
    ("film", "arts"),
    ("community", "community"),
    ("class", "community"),
    ("workshop", "community"),
    ("lecture", "community"),
)


class NowPlayingUtahNotPermitted(RuntimeError):
    """The permission or the client name is missing or not valid. The connector sends no request."""


def check_client_name(name: Any) -> str:
    """Return the client name. Refuse an empty name and a browser name."""
    if not isinstance(name, str) or not _CLIENT_NAME.match(name.strip()):
        raise NowPlayingUtahNotPermitted(
            "The setting events.nowplayingutah has no valid client_name. "
            "Use the client name that the Utah Cultural Alliance gave."
        )
    name = name.strip()
    if _BROWSER_NAMES.search(name):
        raise NowPlayingUtahNotPermitted(
            "The client_name of the setting events.nowplayingutah looks like a browser name. "
            "The connector never sends a browser name."
        )
    return name


def check_setting(value: Any) -> str:
    """Return the client name of the setting. Raise NowPlayingUtahNotPermitted for a missing gate."""
    if not isinstance(value, Mapping):
        raise NowPlayingUtahNotPermitted(
            "The setting events.nowplayingutah does not exist. The feed stays off until the Utah Cultural "
            "Alliance gives permission and a client name (runbook events.md)."
        )
    permission = value.get("permission")
    if not isinstance(permission, str) or len(permission.strip()) < 3:
        raise NowPlayingUtahNotPermitted(
            "The setting events.nowplayingutah has no permission note. The feed stays off."
        )
    return check_client_name(value.get("client_name"))


# ------------------------------------------------------------------ iCal parser


@dataclass(frozen=True)
class Prop:
    name: str
    params: Mapping[str, str]
    value: str


def unfold(text: str) -> list[str]:
    """Return the logical lines of an iCal text (RFC 5545 section 3.1)."""
    lines: list[str] = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line[:1] in (" ", "\t") and lines:
            lines[-1] += line[1:]
        elif line:
            lines.append(line)
    return lines


def unescape(value: str) -> str:
    out, i = [], 0
    while i < len(value):
        c = value[i]
        if c == "\\" and i + 1 < len(value):
            n = value[i + 1]
            out.append("\n" if n in "nN" else n)
            i += 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


def parse_line(line: str) -> Prop | None:
    """Split one content line into name, parameters and value. Quoted parameter values can hold ':'."""
    quoted, colon = False, -1
    for i, c in enumerate(line):
        if c == '"':
            quoted = not quoted
        elif c == ":" and not quoted:
            colon = i
            break
    if colon <= 0:
        return None
    head, value = line[:colon], line[colon + 1 :]
    parts = head.split(";")
    params: dict[str, str] = {}
    for part in parts[1:]:
        if "=" in part:
            k, v = part.split("=", 1)
            params[k.upper()] = v.strip('"')
    return Prop(parts[0].upper(), params, value)


def calendar_tz(text: str) -> str:
    """Return the X-WR-TIMEZONE of the calendar, or America/Denver."""
    match = re.search(r"^X-WR-TIMEZONE:([^\r\n]+)", text, re.M)
    if match:
        try:
            ZoneInfo(match.group(1).strip())
            return match.group(1).strip()
        except (ZoneInfoNotFoundError, ValueError):
            pass
    return DEFAULT_TZ


def split_events(text: str) -> list[str]:
    """Return the text of each VEVENT block, with its BEGIN and END lines."""
    blocks: list[str] = []
    current: list[str] | None = None
    for raw_line in text.replace("\r\n", "\n").split("\n"):
        line = raw_line.rstrip("\r")
        if line.upper() == "BEGIN:VEVENT":
            current = [line]
        elif current is not None:
            current.append(line)
            if line.upper() == "END:VEVENT":
                blocks.append("\n".join(current))
                current = None
    return blocks


def props(block: str) -> dict[str, Prop]:
    """Return the first property of each name in a VEVENT block."""
    out: dict[str, Prop] = {}
    for line in unfold(block):
        prop = parse_line(line)
        if prop is not None and prop.name not in out:
            out[prop.name] = prop
    return out


def parse_when(prop: Prop | None, tz: str) -> tuple[datetime, bool] | None:
    """Return (time, all day) of a DTSTART or DTEND property. A time with no zone is a local time."""
    if prop is None:
        return None
    value = prop.value.strip()
    zone_name = prop.params.get("TZID", tz)
    try:
        zone = ZoneInfo(zone_name)
    except (ZoneInfoNotFoundError, ValueError):
        zone = ZoneInfo(tz)
    try:
        if prop.params.get("VALUE", "").upper() == "DATE" or re.fullmatch(r"\d{8}", value):
            return datetime.combine(datetime.strptime(value[:8], "%Y%m%d").date(), time(0), zone), True
        if value.endswith("Z"):
            return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC), False
        return datetime.strptime(value, "%Y%m%dT%H%M%S").replace(tzinfo=zone), False
    except ValueError:
        return None


def category_of(text: str | None) -> str:
    if not text:
        return "other"
    low = text.lower()
    for word, category in _CATEGORY_WORDS:
        if word in low:
            return category
    return "other"


def _https(value: str | None) -> str | None:
    if value and re.match(r"^https?://\S{1,2000}$", value):
        return value
    return None


def normalize_vevent(raw: RawItem) -> list[Candidate]:
    """Return the event candidate of one VEVENT. Raise RejectRecord for a bad record."""
    text = raw.payload_text or ""
    tz = DEFAULT_TZ
    first, _, rest = text.partition("\n")
    if first.startswith("X-SCOUT-TZ:"):
        tz, text = first.split(":", 1)[1].strip() or DEFAULT_TZ, rest
    p = props(text)
    title = unescape(p["SUMMARY"].value).strip() if "SUMMARY" in p else ""
    if not title:
        raise RejectRecord("The VEVENT has no SUMMARY.")
    start = parse_when(p.get("DTSTART"), tz)
    if start is None:
        raise RejectRecord("The VEVENT has no valid DTSTART.")
    starts_at, all_day = start
    local = starts_at.astimezone(ZoneInfo(DEFAULT_TZ))
    # A local start of exactly 00:00 means "no start time" in this feed (research/events.md section 6).
    if not all_day and local.time() == time(0):
        all_day = True
    end = parse_when(p.get("DTEND"), tz)
    ends_at = end[0] if end is not None and end[0] >= starts_at else None
    uid = p["UID"].value.strip() if "UID" in p else ""
    series = _UID_SERIES.match(uid)
    address = unescape(p["LOCATION"].value).strip() if "LOCATION" in p else ""
    if not address:
        raise RejectRecord("The VEVENT has no LOCATION.")
    url = _https(unescape(p["URL"].value).strip()) if "URL" in p else None
    categories = unescape(p["CATEGORIES"].value) if "CATEGORIES" in p else None
    description = unescape(p["DESCRIPTION"].value).strip() if "DESCRIPTION" in p else None
    status = (
        {"CANCELLED": "cancelled"}.get(p["STATUS"].value.strip().upper(), "scheduled")
        if "STATUS" in p
        else "scheduled"
    )
    try:
        facts = EventFacts(
            title=" ".join(title.split())[: event_match.MAX_TITLE],
            starts_at=starts_at,
            ends_at=ends_at,
            tz=DEFAULT_TZ,
            local_date=local.date(),
            all_day=all_day,
            status=status,
            category=category_of(categories),
            url=url,
            description=description[: event_match.MAX_DESCRIPTION] if description else None,
            series_key=f"npu:{series.group(1)}" if series else None,
            address_text=" ".join(address.split())[:300],
            address_line=" ".join(address.split(",")[0].split())[:200] or None,
        )
    except ValueError as exc:
        raise RejectRecord(f"The VEVENT is not valid: {exc}") from exc
    candidate = event_candidate(facts)
    return [Candidate(entity_type="event", data={**candidate.data, "external_id": raw.external_id})]


def location_of(payload_text: str) -> str | None:
    """Return the LOCATION text of a stored VEVENT. The geocode job uses it."""
    p = props(payload_text)
    if "LOCATION" not in p:
        return None
    text = " ".join(unescape(p["LOCATION"].value).split())
    return text[:300] or None


def raw_items(text: str, now: datetime) -> list[RawItem]:
    """Return one raw item for each VEVENT that has not ended."""
    tz = calendar_tz(text)
    items: list[RawItem] = []
    seen: set[str] = set()
    for block in split_events(text):
        p = props(block)
        uid = p["UID"].value.strip() if "UID" in p else ""
        if not uid or uid in seen:
            continue
        start = parse_when(p.get("DTSTART"), tz)
        end = parse_when(p.get("DTEND"), tz)
        last = (end or start or (now, False))[0]
        if last < now - KEEP_AFTER_END:
            continue
        seen.add(uid)
        url = unescape(p["URL"].value).strip() if "URL" in p else None
        items.append(
            RawItem(
                external_id=f"npu:{uid}"[:300],
                payload_text=f"X-SCOUT-TZ:{tz}\n{block}",
                source_url=_https(url),
            )
        )
    return items


# ------------------------------------------------------------------ connector


async def read_setting(ctx: RunContext) -> Any:
    async with ctx.http.pool.connection() as conn:
        cur = await conn.execute("SELECT value FROM ops.setting WHERE key = %s", (SETTING_KEY,))
        row = await cur.fetchone()
    return None if row is None else row[0]


@register_connector
class NowPlayingUtahConnector(Connector):
    """Daily NowPlayingUtah feed read. Off until the permission and the client name exist."""

    key: ClassVar[str] = CONNECTOR_KEY
    source_slug: ClassVar[str] = SOURCE_SLUG
    provider_key: ClassVar[str | None] = PROVIDER_KEY
    max_duration_s: ClassVar[float] = 3600.0

    async def fetch(self, ctx: RunContext, request: Any) -> Iterable[RawItem]:
        client_name = check_setting(await read_setting(ctx))
        await check_daily_limit(ctx.http.pool, PROVIDER_KEY, DAILY_LIMIT)
        try:
            response = await ctx.http.get(
                FEED_URL,
                headers={"User-Agent": client_name, "Accept": "text/calendar"},
                timeout_s=HTTP_TIMEOUT_S,
                max_bytes=MAX_RESPONSE_BYTES,
            )
        except ProviderBlocked:
            await extend_pause(ctx.http.pool, PROVIDER_KEY)
            raise
        except EgressNetworkError as exc:
            raise TransientError(f"The NowPlayingUtah request failed ({type(exc).__name__}).") from exc
        if response.status_code >= 500:
            raise TransientError(f"NowPlayingUtah answered HTTP {response.status_code}.")
        if response.status_code != 200:
            raise RuntimeError(f"NowPlayingUtah answered HTTP {response.status_code}. The run kept no data.")
        text = response.text
        if "BEGIN:VCALENDAR" not in text[:2000]:
            raise RuntimeError("The NowPlayingUtah answer is not an iCal calendar.")
        items = raw_items(text, datetime.now(UTC))
        log.info("The NowPlayingUtah feed has %s current events.", len(items))
        ctx.mark_complete()
        return items

    def normalize(self, raw: RawItem) -> Sequence[Candidate]:
        return normalize_vevent(raw)


register_sink("event", event_match.SINK, connector_key=CONNECTOR_KEY)
register_schedule_kind(SCHEDULE_KIND, CONNECTOR_KEY)
