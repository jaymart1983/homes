"""News feed connectors (work package NEWS-01).

Sources: proposal-data-first.md sections 7.4 and 9.5, PLAN.md row NEWS-01.

Two connectors share one parser and one sink:
1. news-rss reads the enabled publisher feeds of core.news_feed (provider news-publishers).
   The admin edits the feed list in the app. A trigger copies the host and the path of each enabled
   feed to the provider row, so the egress client sends a request only to an enabled feed URL.
2. news-google reads one Google News RSS search for each region (provider news-google).
   The provider is off after install and has its own switch. Its rows expire after 30 days.

Rules:
- Requests: the daily schedule sends one request for each enabled feed (16 or fewer) and 2 Google requests.
  The code counts the ledger rows of the day before each request. It stops at 16 for the publishers,
  at 2 for Google and at 19 for both together. So the news feed sends fewer than 20 requests each day.
- No retry and no redirect. A redirect writes the new address to the feed row. The admin changes the URL.
- XML safety: the parser refuses a document with a DOCTYPE or an ENTITY declaration.
  The XML parser itself reports the declaration, so a comment in the prolog cannot hide it.
- Publisher block: an HTTP 403 or 429 from one feed pauses the provider (framework rule) and stops the
  feed loop. The run keeps the items of the feeds that it read before the block. The feed row shows the
  status. The next run reads a feed with a block status last, so one feed cannot stop the other feeds
  each day.
- Google News rows expire after 30 days. The publisher run and the Google run each start the purge,
  so the purge does not depend on the Google provider switch.
- URL scheme check: each item link must be http or https with a host name and no user name.
  A link with another scheme (for example javascript:) is a reject. A link to a listing portal is a reject.
  An image URL must be https and not on a portal host. Else the item gets no image.
- Area rule: an item of a boise feed must name a Boise-area place (Ada County). A utah feed with
  area_filter true must name a place of Salt Lake County or Lehi. Else normalize() returns no candidate.
- The sink writes core.news_item. It finds the row by the URL hash first, then by the title key of the
  same region within 3 days. A source with a lower trust_rank (publisher) wins over Google News.
  A hidden row stays hidden. A locked column never changes.

The connectors send requests only through ctx.http (scout.egress). The parser is a pure function.
"""

from __future__ import annotations

import hashlib
import html
import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any, ClassVar
from urllib.parse import parse_qsl, quote_plus, urlencode, urlsplit, urlunsplit
from xml.etree import ElementTree as ET  # noqa: S405 - parse_feed() refuses DOCTYPE and ENTITY.
from xml.parsers import expat  # noqa: S407 - parse_feed() refuses DOCTYPE and ENTITY.

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from scout.egress.allowlist import EgressDenied
from scout.egress.deny import is_denied_host
from scout.egress.http import EgressNetworkError
from scout.ingest.connector import Candidate, Connector, RawItem, RejectRecord
from scout.ingest.context import RunContext
from scout.ingest.provider_state import BLOCK_STATUSES, ProviderBlocked, SendRefused
from scout.ingest.registry import register_connector
from scout.ingest.sinks import SinkResult, register_sink
from scout.jobs.kinds import register_schedule_kind

log = logging.getLogger(__name__)

PUBLISHER_CONNECTOR = "news-rss"
GOOGLE_CONNECTOR = "news-google"
PUBLISHER_PROVIDER = "news-publishers"
GOOGLE_PROVIDER = "news-google"
PUBLISHER_SCHEDULE = "news.publishers"
GOOGLE_SCHEDULE = "news.google"
NEWS_PROVIDERS = (PUBLISHER_PROVIDER, GOOGLE_PROVIDER)

#: Code limits of requests each day. A provider setting can lower a limit only.
PUBLISHER_DAILY_LIMIT = 16
GOOGLE_DAILY_LIMIT = 2
#: Both providers together. The plan row says "fewer than 20 requests each day".
NEWS_DAILY_LIMIT = 19
#: The same value as the trigger core.news_feed_check_limit().
MAX_ENABLED_FEEDS = 16
SENT_OUTCOMES = ("sent", "ok", "http_error", "network_error", "timeout")
DAY_TIMEZONE = "America/Denver"

HTTP_TIMEOUT_S = 30.0
MAX_FEED_BYTES = 5 * 1024 * 1024
MAX_ITEMS_PER_FEED = 50
#: An item older than this is not stored.
MAX_AGE_DAYS = 30
#: Google News rows expire after this time (core.source news-google, retention_days).
GOOGLE_RETENTION_DAYS = 30
#: The sink joins two items of one region with the same title key within this time.
DUPLICATE_WINDOW = timedelta(days=3)

MAX_URL_LEN = 2048
MAX_TITLE_LEN = 300
MAX_PUBLISHER_LEN = 120
MAX_SUMMARY_LEN = 500
REGIONS = ("utah", "boise")
CATEGORIES = (
    "local",
    "real_estate",
    "development",
    "government",
    "transportation",
    "business",
    "community",
)
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})

#: Default place terms of the area rule (word match, no case). Boise area = Ada County.
#: "Star" alone is not a term, because the word has other meanings.
AREA_TERMS: Mapping[str, tuple[str, ...]] = {
    "boise": (
        "boise",
        "meridian",
        "eagle",
        "kuna",
        "garden city",
        "star, idaho",
        "city of star",
        "ada county",
        "barber valley",
        "harris ranch",
        "southeast boise",
    ),
    "utah": (
        "salt lake",
        "slc",
        "lehi",
        "sandy",
        "draper",
        "west valley",
        "west jordan",
        "south jordan",
        "murray",
        "millcreek",
        "holladay",
        "cottonwood heights",
        "taylorsville",
        "midvale",
        "riverton",
        "herriman",
        "bluffdale",
        "magna",
        "kearns",
        "south salt lake",
        "trax",
        "frontrunner",
    ),
}

#: Keyword rules of the category, in priority order. The first match wins. Else the feed category.
CATEGORY_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "development",
        re.compile(
            r"\b(zoning|rezon\w*|development|developer|subdivision|groundbreaking|construction|"
            r"planning commission|annexation|mixed-use|apartments? (complex|project|tower))\b",
            re.I,
        ),
    ),
    (
        "real_estate",
        re.compile(
            r"\b(housing|home prices?|home sales|real estate|mortgage|homebuyers?|rent(s|al)?|"
            r"affordab\w+|property tax(es)?|condos?)\b",
            re.I,
        ),
    ),
    (
        "transportation",
        re.compile(
            r"\b(udot|trax|frontrunner|uta|itd|achd|valley regional transit|highway|interstate|"
            r"i-15|i-80|i-84|road work|transit|bike lanes?)\b",
            re.I,
        ),
    ),
    (
        "government",
        re.compile(
            r"\b(city council|county commission|legislature|lawmakers|ordinance|mayor|ballot|"
            r"election|school board|bond)\b",
            re.I,
        ),
    ),
    (
        "business",
        re.compile(r"\b(restaurant|opens|opening|closes|closing|business|brewery|store|shop)\b", re.I),
    ),
)

#: One Google News search for each region. The query names no portal host (the egress client refuses one).
GOOGLE_QUERIES: Mapping[str, str] = {
    "utah": (
        '("Salt Lake City" OR "Salt Lake County" OR Lehi) '
        '(housing OR "real estate" OR zoning OR development OR construction) when:7d'
    ),
    "boise": (
        '(Boise OR Meridian OR "Ada County") '
        '(housing OR "real estate" OR zoning OR development OR construction) when:7d'
    ),
}
GOOGLE_RSS_URL = "https://news.google.com/rss/search"

_TRACKING_PARAMS = re.compile(r"^(utm_[a-z]+|fbclid|gclid|mc_cid|mc_eid|ocid|cmpid)$", re.I)
_HOST_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$")
_TAG_RE = re.compile(r"<[^>]*>")
_SPACE_RE = re.compile(r"\s+")
_CONTROL_RE = re.compile(r"[\x00-\x20\x7f]")
#: The HTTP status in the pause reason of a block (scout.ingest.provider_state.record_block).
_BLOCK_STATUS_RE = re.compile(r"\bHTTP (\d{3})\b")


def google_feed_url(region: str) -> str:
    """Return the Google News RSS search URL of a region."""
    query = urlencode(
        {"q": GOOGLE_QUERIES[region], "hl": "en-US", "gl": "US", "ceid": "US:en"}, quote_via=quote_plus
    )
    return f"{GOOGLE_RSS_URL}?{query}"


# ------------------------------------------------------------------ pure checks


class UnsafeLink(ValueError):
    """The link fails the URL scheme check."""


def safe_link(value: Any) -> str:
    """Return the normalized link. Raise UnsafeLink when the link fails the URL scheme check.

    Rules: http or https, a host name (not an IP address), no user name, no password,
    no control character, 2048 characters or fewer, not a listing portal host.
    The function removes the fragment and the tracking parameters (utm_*, fbclid, gclid and others).
    """
    if not isinstance(value, str):
        raise UnsafeLink("The link is not a text value.")
    text = value.strip()
    if not text:
        raise UnsafeLink("The link is empty.")
    if len(text) > MAX_URL_LEN:
        raise UnsafeLink("The link is longer than 2048 characters.")
    if _CONTROL_RE.search(text):
        raise UnsafeLink("The link has a space or a control character.")
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError as exc:
        raise UnsafeLink("The link is not a valid URL.") from exc
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise UnsafeLink(f"The link has the scheme {scheme or 'none'!r}. Only http and https are permitted.")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise UnsafeLink("The link has a user name or a password.")
    host = (parts.hostname or "").rstrip(".")
    if not _HOST_RE.match(host) or host.replace(".", "").isdigit():
        raise UnsafeLink("The link has no valid host name.")
    if is_denied_host(host):
        raise UnsafeLink(f"The link goes to the listing portal {host}. The feed does not show it.")
    netloc = host if port in (None, 80 if scheme == "http" else 443) else f"{host}:{port}"
    query = urlencode(
        [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not _TRACKING_PARAMS.match(k)]
    )
    return urlunsplit((scheme, netloc, parts.path or "/", query, ""))


def safe_image(value: Any) -> str | None:
    """Return an https image URL that is not on a portal host, or None."""
    try:
        url = safe_link(value)
    except UnsafeLink:
        return None
    return url if url.startswith("https://") else None


def url_hash(url: str) -> bytes:
    """Return the SHA-256 of the normalized URL (core.news_item.url_hash)."""
    return hashlib.sha256(url.encode("utf-8")).digest()


def clean_text(value: Any, limit: int) -> str | None:
    """Remove HTML tags and entities. Join the white space. Cut to the limit. Return None for empty text."""
    if not isinstance(value, str):
        return None
    text = html.unescape(_TAG_RE.sub(" ", html.unescape(value)))
    text = _SPACE_RE.sub(" ", _TAG_RE.sub(" ", text)).strip()
    if not text:
        return None
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def parse_time(value: Any) -> datetime | None:
    """Parse an RSS date (RFC 822) or an Atom date (ISO 8601). A time with no zone is UTC."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    parsed: datetime | None
    try:
        parsed = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        parsed = None
    if parsed is None:
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def area_match(region: str, text: str, terms: Sequence[str] | None = None) -> bool:
    """Return True when the text names one of the place terms (whole words, no case)."""
    use = [t for t in (terms or ()) if isinstance(t, str) and t.strip()] or list(AREA_TERMS[region])
    lower = text.lower()
    return any(
        re.search(r"(?<![a-z0-9])" + re.escape(t.strip().lower()) + r"(?![a-z0-9])", lower) for t in use
    )


def classify(title: str, summary: str | None, default: str) -> str:
    """Return the category of an item: the first keyword rule that matches, else the default."""
    text = f"{title} {summary or ''}"
    for category, pattern in CATEGORY_RULES:
        if pattern.search(text):
            return category
    return default if default in CATEGORIES else "local"


# ------------------------------------------------------------------ feed parser


def _local(tag: Any) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1].lower()


def _child_text(el: ET.Element, *names: str) -> str | None:
    for name in names:
        for child in el:
            if _local(child.tag) == name:
                text = "".join(child.itertext()).strip()
                if text:
                    return text
    return None


def _link(el: ET.Element) -> str | None:
    for child in el:
        if _local(child.tag) != "link":
            continue
        href = child.get("href")
        if href is not None:
            if child.get("rel", "alternate") == "alternate":
                return href.strip()
            continue
        text = (child.text or "").strip()
        if text:
            return text
    about = next((v for k, v in el.attrib.items() if _local(k) == "about"), None)
    return about.strip() if about else None


def _image(el: ET.Element) -> str | None:
    for child in el.iter():
        name = _local(child.tag)
        url = child.get("url")
        if not url:
            continue
        kind = (child.get("type") or "").lower()
        medium = (child.get("medium") or "").lower()
        if name == "thumbnail" or (name == "content" and (medium == "image" or kind.startswith("image/"))):
            return url.strip()
        if name == "enclosure" and kind.startswith("image/"):
            return url.strip()
    return None


class FeedParseError(ValueError):
    """The feed body is not a safe RSS or Atom document."""


@dataclass(frozen=True)
class FeedEntry:
    """One item of a feed, as text values from the XML."""

    title: str | None
    link: str | None
    guid: str | None
    summary: str | None
    published: str | None
    image: str | None
    source_name: str | None
    categories: tuple[str, ...]


def _refuse_declaration(*_args: Any) -> None:
    raise FeedParseError("The feed has a DOCTYPE or an ENTITY declaration. The parser refuses it.")


def _qname(name: str) -> str:
    """Return the ElementTree form of an expat name: "{namespace}local" or "local"."""
    return "{" + name if "}" in name else name


def _parse_xml(body: bytes) -> ET.Element:
    """Parse the body. Raise FeedParseError at the first DOCTYPE or ENTITY declaration.

    The expat parser calls the handlers when it finds the declaration. The check thus does not depend
    on a text search of the prolog. The parser stops before it expands an entity.
    The function uses expat directly, because the ElementTree parser of CPython does not give its handlers.
    """
    builder = ET.TreeBuilder()
    parser = expat.ParserCreate(namespace_separator="}")
    parser.buffer_text = True
    parser.StartDoctypeDeclHandler = _refuse_declaration
    parser.EntityDeclHandler = _refuse_declaration
    parser.UnparsedEntityDeclHandler = _refuse_declaration
    parser.StartElementHandler = lambda name, attrs: builder.start(
        _qname(name), {_qname(k): v for k, v in attrs.items()}
    )
    parser.EndElementHandler = lambda name: builder.end(_qname(name))
    parser.CharacterDataHandler = builder.data
    try:
        parser.Parse(body, True)
        return builder.close()
    except expat.ExpatError as exc:
        raise FeedParseError(f"The feed is not valid XML: {exc}") from None


def parse_feed(body: bytes, *, max_items: int = MAX_ITEMS_PER_FEED) -> list[FeedEntry]:
    """Parse an RSS 2.0, RSS 1.0 or Atom document. Return the items in feed order.

    The function refuses a document with a DOCTYPE or an ENTITY declaration (entity expansion).
    """
    if b"\x00" in body[:4096]:
        raise FeedParseError("The feed is not UTF-8 or a one-byte encoding. The parser refuses it.")
    root = _parse_xml(body)
    if _local(root.tag) not in ("rss", "rdf", "feed"):
        raise FeedParseError(f"The document is not an RSS or Atom feed (root element {_local(root.tag)!r}).")
    entries: list[FeedEntry] = []
    for el in root.iter():
        if _local(el.tag) not in ("item", "entry"):
            continue
        source = next((c for c in el if _local(c.tag) == "source"), None)
        source_name = "".join(source.itertext()).strip() if source is not None else None
        entries.append(
            FeedEntry(
                title=_child_text(el, "title"),
                link=_link(el),
                guid=_child_text(el, "guid", "id"),
                summary=_child_text(el, "description", "summary"),
                published=_child_text(el, "pubdate", "published", "date", "updated"),
                image=_image(el),
                source_name=source_name or None,
                categories=tuple(
                    t
                    for t in (
                        ("".join(c.itertext()).strip() or c.get("term") or "")
                        for c in el
                        if _local(c.tag) == "category"
                    )
                    if t
                )[:10],
            )
        )
        if len(entries) >= max_items:
            break
    return entries


# ------------------------------------------------------------------ raw items and normalize


@dataclass(frozen=True)
class FeedConfig:
    """The values of one feed that the raw item keeps (the publisher feed row or one Google search)."""

    kind: str
    region: str
    name: str
    category: str
    area_filter: bool
    match_terms: tuple[str, ...] = ()
    feed_id: int | None = None


def raw_items(entries: Iterable[FeedEntry], feed: FeedConfig, fetched_at: datetime) -> list[RawItem]:
    """Return one raw item for each feed entry. The hash ignores the fetch time."""
    items: list[RawItem] = []
    for e in entries:
        basis = {
            "kind": feed.kind,
            "feed_id": feed.feed_id,
            "feed_name": feed.name,
            "region": feed.region,
            "default_category": feed.category,
            "area_filter": feed.area_filter,
            "match_terms": list(feed.match_terms),
            "title": e.title,
            "link": e.link,
            "guid": e.guid,
            "summary": e.summary,
            "published": e.published,
            "image": e.image,
            "source_name": e.source_name,
            "categories": list(e.categories),
        }
        key_text = e.link or e.guid or f"{feed.kind}:{feed.feed_id}:{e.title}"
        try:
            key_text = safe_link(e.link)
        except UnsafeLink:
            pass
        external_id = "news:" + hashlib.sha256(key_text.encode("utf-8")).hexdigest()[:40]
        items.append(
            RawItem(
                external_id=external_id,
                payload={**basis, "fetched_at": fetched_at.isoformat()},
                hash_basis=basis,
            )
        )
    return items


def normalize_item(raw: RawItem) -> Sequence[Candidate]:
    """Return one news_item candidate, or no candidate for an old item or an item outside the area.

    This is a pure function. Raise RejectRecord for an item with no title or with a link that fails
    the URL scheme check.
    """
    p = raw.payload
    if not isinstance(p, Mapping):
        raise RejectRecord("The raw news item has no JSON payload.")
    region = p.get("region")
    if region not in REGIONS:
        raise RejectRecord(f"The raw news item has the unknown region {region!r}.")
    kind = p.get("kind")
    try:
        url = safe_link(p.get("link"))
    except UnsafeLink as exc:
        raise RejectRecord(f"URL scheme check: {exc}") from None
    publisher = clean_text(p.get("source_name"), MAX_PUBLISHER_LEN) or clean_text(
        p.get("feed_name"), MAX_PUBLISHER_LEN
    )
    title = clean_text(p.get("title"), MAX_TITLE_LEN * 2)
    if not title:
        raise RejectRecord("The news item has no title.")
    if kind == "google" and publisher and title.endswith(f" - {publisher}"):
        title = title[: -len(f" - {publisher}")].rstrip()
    title = clean_text(title, MAX_TITLE_LEN) or title[:MAX_TITLE_LEN]
    # The description of a Google News item is a list of links, not a summary.
    summary = None if kind == "google" else clean_text(p.get("summary"), MAX_SUMMARY_LEN)

    fetched = parse_time(p.get("fetched_at")) or datetime.now(UTC)
    published = parse_time(p.get("published"))
    if published is not None:
        if published > fetched + timedelta(days=1):
            published = fetched
        if published < fetched - timedelta(days=MAX_AGE_DAYS):
            return []

    terms = tuple(t for t in (p.get("match_terms") or ()) if isinstance(t, str))
    must_match = region == "boise" or bool(p.get("area_filter"))
    if must_match and not area_match(region, f"{title} {summary or ''}", terms):
        return []

    category = classify(title, summary, str(p.get("default_category") or "local"))
    return [
        Candidate(
            "news_item",
            {
                "url": url,
                "title": title,
                "publisher": publisher,
                "summary": summary,
                "image_url": safe_image(p.get("image")),
                "category": category,
                "published_at": published.isoformat() if published else None,
                "region": region,
            },
        )
    ]


# ------------------------------------------------------------------ daily limit


class NewsDailyLimit(SendRefused):
    """The news providers reached the request limit of the day. The request did not leave.

    The run outcome is "budget".
    """

    outcome = "budget"


_DAY_COUNT_SQL = f"""
SELECT l.provider_key, count(*) FROM jobs.request_log l
 WHERE l.provider_key = ANY(%(keys)s)
   AND l.outcome IN ({", ".join(f"'{o}'" for o in SENT_OUTCOMES)})
   AND l.at >= (date_trunc('day', now() AT TIME ZONE %(tz)s) AT TIME ZONE %(tz)s)
 GROUP BY l.provider_key
"""  # noqa: S608 - the IN list is built from constants.


def remaining_today(provider_key: str, sent: Mapping[str, int], budget: int | None) -> int:
    """Return how many more requests the provider can send today.

    The limits: the code limit of the provider, a lower provider setting, and the limit of both
    news providers together (NEWS_DAILY_LIMIT).
    """
    code = PUBLISHER_DAILY_LIMIT if provider_key == PUBLISHER_PROVIDER else GOOGLE_DAILY_LIMIT
    own = code if budget is None else max(0, min(code, budget))
    total = sum(sent.get(k, 0) for k in NEWS_PROVIDERS)
    return max(0, min(own - sent.get(provider_key, 0), NEWS_DAILY_LIMIT - total))


async def _remaining(ctx: RunContext, provider_key: str) -> int:
    async with ctx.http.pool.connection() as conn:
        cur = await conn.execute(_DAY_COUNT_SQL, {"keys": list(NEWS_PROVIDERS), "tz": DAY_TIMEZONE})
        sent = {str(k): int(n) for k, n in await cur.fetchall()}
        cur = await conn.execute(
            "SELECT daily_request_budget FROM jobs.provider WHERE key = %s", (provider_key,)
        )
        row = await cur.fetchone()
    return remaining_today(provider_key, sent, row[0] if row else None)


# ------------------------------------------------------------------ fetch


@dataclass(frozen=True)
class FetchResult:
    """Result of one feed read."""

    status: str
    http_status: int | None = None
    body: bytes | None = None
    error: str | None = None


def _no_query(url: str) -> str:
    try:
        parts = urlsplit(url)
    except ValueError:
        return "(not a valid URL)"
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))[:400]


async def fetch_feed(ctx: RunContext, url: str) -> FetchResult:
    """Read one feed through ctx.http. Return the result.

    A switch refusal (SendRefused) propagates. An HTTP 403 or 429 propagates as ProviderBlocked.
    """
    try:
        response = await ctx.http.get(
            url,
            headers={
                "Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, text/xml;q=0.8"
            },
            timeout_s=HTTP_TIMEOUT_S,
            max_bytes=MAX_FEED_BYTES,
        )
    except EgressDenied as exc:
        return FetchResult("denied", error=str(exc)[:500])
    except EgressNetworkError as exc:
        return FetchResult("network_error", error=type(exc).__name__)
    code = int(response.status_code)
    if code in REDIRECT_STATUSES:
        location = next((v for k, v in response.headers.items() if k.lower() == "location"), "")
        return FetchResult(
            "redirect",
            http_status=code,
            error=(
                f"The feed moved to {_no_query(location)}. Change the feed URL. "
                "The worker follows no redirect."
            ),
        )
    if code != 200:
        return FetchResult("http_error", http_status=code, error=f"The feed answered HTTP {code}.")
    return FetchResult("ok", http_status=code, body=bytes(response.content))


_FEEDS_SQL = """
SELECT id, name, feed_url, region, category, area_filter, match_terms
  FROM core.news_feed WHERE enabled
 ORDER BY (last_status = 'http_error' AND last_http_status IN (403, 429)) IS TRUE, id
"""
# A feed with a block status (HTTP 403 or 429) at its last read comes last. A block stops the feed loop,
# so this order lets the run read each other feed first.


def _block_status(exc: ProviderBlocked) -> int | None:
    """Return the HTTP status of a block from its pause reason, or None."""
    found = _BLOCK_STATUS_RE.search(exc.reason or "")
    code = int(found.group(1)) if found else None
    return code if code in BLOCK_STATUSES else None


async def _write_feed_status(
    ctx: RunContext, feed_id: int, status: str, http_status: int | None, items: int | None, error: str | None
) -> None:
    """Write the result of one feed read in its own transaction. A rollback of the run keeps it."""
    async with ctx.http.pool.connection() as conn:
        await conn.execute(
            """
            UPDATE core.news_feed
               SET last_fetched_at = now(), last_status = %s, last_http_status = %s,
                   last_item_count = coalesce(%s, last_item_count), last_error = %s
             WHERE id = %s
            """,
            (status, http_status, items, (error or None) and error[:500], feed_id),
        )


@register_connector
class NewsRssConnector(Connector):
    """Daily read of the enabled publisher feeds (core.news_feed)."""

    key: ClassVar[str] = PUBLISHER_CONNECTOR
    source_slug: ClassVar[str] = "news-rss"
    provider_key: ClassVar[str | None] = PUBLISHER_PROVIDER
    max_duration_s: ClassVar[float] = 1800.0

    async def fetch(self, ctx: RunContext, request: Any) -> Iterable[RawItem]:
        # The Google News rows expire also when the Google provider is off.
        await purge_expired_google(ctx)
        async with ctx.http.pool.connection() as conn:
            cur = await conn.execute(_FEEDS_SQL)
            feeds = await cur.fetchall()
        only = request.get("feed_id") if isinstance(request, Mapping) else None
        if only is not None:
            feeds = [f for f in feeds if f[0] == only]
        items: list[RawItem] = []
        sent = 0
        read_ok = 0
        for index, (feed_id, name, feed_url, region, category, area_filter, terms) in enumerate(
            feeds[:MAX_ENABLED_FEEDS]
        ):
            if await _remaining(ctx, PUBLISHER_PROVIDER) <= 0:
                for rest in feeds[index:MAX_ENABLED_FEEDS]:
                    await _write_feed_status(
                        ctx, rest[0], "skipped_limit", None, None, "The daily request limit stopped the read."
                    )
                if sent == 0:
                    raise NewsDailyLimit(
                        PUBLISHER_PROVIDER,
                        "The news providers reached the request limit of the day. No request left. "
                        "The next daily run reads the feeds again.",
                    )
                log.warning("The daily request limit stopped the feed read after %s feeds.", sent)
                break
            sent += 1
            try:
                result = await fetch_feed(ctx, feed_url)
            except ProviderBlocked as exc:
                # The framework paused the provider. No more request can leave in this run.
                code = _block_status(exc)
                await _write_feed_status(
                    ctx,
                    feed_id,
                    "http_error",
                    code,
                    None,
                    f"The publisher blocked the read (HTTP {code or 'unknown'}). The worker paused the "
                    "news provider. The next run reads this feed last. Disable the feed if the block stays.",
                )
                log.warning(
                    "Feed %s (%s) blocked the read. The feed read stopped after %s requests.",
                    feed_id,
                    name,
                    sent,
                )
                if read_ok == 0:
                    # No feed gave data. The run ends "blocked".
                    raise
                # Keep the items of the feeds that the run read before the block.
                break
            if result.status != "ok" or result.body is None:
                log.warning("Feed %s (%s) failed: %s.", feed_id, name, result.status)
                await _write_feed_status(ctx, feed_id, result.status, result.http_status, None, result.error)
                continue
            try:
                entries = parse_feed(result.body)
            except FeedParseError as exc:
                await _write_feed_status(ctx, feed_id, "parse_error", result.http_status, None, str(exc))
                continue
            config = FeedConfig(
                kind="publisher",
                region=region,
                name=name,
                category=category,
                area_filter=bool(area_filter),
                match_terms=tuple(terms or ()),
                feed_id=int(feed_id),
            )
            items.extend(raw_items(entries, config, datetime.now(UTC)))
            read_ok += 1
            await _write_feed_status(ctx, feed_id, "ok", result.http_status, len(entries), None)
        log.info("The publisher feed read sent %s requests and found %s items.", sent, len(items))
        return items

    def normalize(self, raw: RawItem) -> Sequence[Candidate]:
        return normalize_item(raw)


@register_connector
class GoogleNewsConnector(Connector):
    """Daily Google News RSS search for each region. The provider is off after install."""

    key: ClassVar[str] = GOOGLE_CONNECTOR
    source_slug: ClassVar[str] = "news-google"
    provider_key: ClassVar[str | None] = GOOGLE_PROVIDER
    max_duration_s: ClassVar[float] = 600.0

    def plan(self, area: Any, params: Mapping[str, Any]) -> Sequence[Any]:
        return [{"region": r} for r in REGIONS]

    async def fetch(self, ctx: RunContext, request: Any) -> Iterable[RawItem]:
        region = request["region"]
        if region == REGIONS[0]:
            await purge_expired_google(ctx)
        if await _remaining(ctx, GOOGLE_PROVIDER) <= 0:
            raise NewsDailyLimit(
                GOOGLE_PROVIDER,
                "The news providers reached the request limit of the day. The request did not leave.",
            )
        result = await fetch_feed(ctx, google_feed_url(region))
        if result.status != "ok" or result.body is None:
            raise RuntimeError(
                f"The Google News search of the region {region} failed: {result.status} "
                f"(HTTP {result.http_status}). The run kept no partial data."
            )
        try:
            entries = parse_feed(result.body)
        except FeedParseError as exc:
            raise RuntimeError(f"The Google News answer of the region {region} is not valid: {exc}") from None
        config = FeedConfig(
            kind="google",
            region=region,
            name="Google News",
            category="real_estate",
            area_filter=region == "boise",
        )
        return raw_items(entries, config, datetime.now(UTC))

    def normalize(self, raw: RawItem) -> Sequence[Candidate]:
        return normalize_item(raw)


async def purge_expired_google(ctx: RunContext) -> int:
    """Delete the Google News rows and raw records older than the retention time. Return the row count.

    The delete runs in its own transaction. A failed run thus still removes the expired rows.
    The function finds the source by its slug. The publisher run calls it also, so the rows expire
    when the Google News provider or its schedule is off.
    """
    async with ctx.http.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT id FROM core.source WHERE slug = %s", (GoogleNewsConnector.source_slug,)
        )
        source = await cur.fetchone()
        if source is None:
            return 0
        source_id = int(source[0])
        cur = await conn.execute(
            """
            WITH gone AS (
              DELETE FROM core.news_item
               WHERE source_id = %(src)s
                 AND coalesce(published_at, first_seen_at) < now() - make_interval(days => %(days)s)
              RETURNING id)
            SELECT count(*) FROM gone
            """,
            {"src": source_id, "days": GOOGLE_RETENTION_DAYS},
        )
        row = await cur.fetchone()
        await conn.execute(
            """
            DELETE FROM raw.record
             WHERE source_id = %s AND last_seen_at < now() - make_interval(days => %s)
            """,
            (source_id, GOOGLE_RETENTION_DAYS),
        )
    count = int(row[0]) if row else 0
    if count:
        log.info("The Google News purge removed %s rows older than %s days.", count, GOOGLE_RETENTION_DAYS)
    return count


# ------------------------------------------------------------------ sink

DATA_COLUMNS = ("url", "title", "publisher", "summary", "image_url", "category", "published_at")
CURRENT_COLUMNS = ("title", "publisher", "summary", "image_url", "category", "published_at", "url")


class NewsItemSink:
    """Writes one news_item candidate to core.news_item."""

    async def apply(
        self, conn: AsyncConnection, ctx: RunContext, candidate: Candidate, raw_id: int
    ) -> SinkResult:
        d = candidate.data
        actor = f"connector:{ctx.connector_key}"
        digest = url_hash(d["url"])
        cur = await conn.execute(
            """
            SELECT n.id, n.hidden_at, n.locked_fields, s.trust_rank, n.url_hash = %(h)s AS same_url,
                   n.title, n.publisher, n.summary, n.image_url, n.category, n.published_at, n.url
              FROM core.news_item n JOIN core.source s ON s.id = n.source_id
             WHERE n.url_hash = %(h)s
                OR (n.region = %(region)s
                    AND core.news_title_key(n.title) = core.news_title_key(%(title)s)
                    AND abs(extract(epoch FROM coalesce(n.published_at, n.first_seen_at)
                                    - coalesce(%(pub)s::timestamptz, now()))) <= %(window)s)
             ORDER BY (n.url_hash = %(h)s) DESC, n.id
             LIMIT 1
             FOR UPDATE OF n
            """,
            {
                "h": digest,
                "region": d["region"],
                "title": d["title"],
                "pub": d["published_at"],
                "window": DUPLICATE_WINDOW.total_seconds(),
            },
        )
        row = await cur.fetchone()
        if row is None:
            cur = await conn.execute(
                """
                INSERT INTO core.news_item (url, url_hash, title, publisher, summary, image_url, category,
                                            published_at, region, source_id, last_run_id, created_by,
                                            updated_by, field_source)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (url_hash) DO NOTHING
                RETURNING id
                """,
                (
                    d["url"],
                    digest,
                    d["title"],
                    d["publisher"],
                    d["summary"],
                    d["image_url"],
                    d["category"],
                    d["published_at"],
                    d["region"],
                    ctx.source_id,
                    ctx.run_id,
                    actor,
                    actor,
                    Jsonb({c: ctx.source_id for c in DATA_COLUMNS if d.get(c) is not None}),
                ),
            )
            new = await cur.fetchone()
            return SinkResult(int(new[0]), created=True) if new else SinkResult(None)

        item_id, hidden_at, locked, rank, same_url = row[0], row[1], set(row[2] or ()), int(row[3]), row[4]
        current = dict(zip(CURRENT_COLUMNS, row[5:], strict=True))
        cur = await conn.execute("SELECT trust_rank FROM core.source WHERE id = %s", (ctx.source_id,))
        own = await cur.fetchone()
        own_rank = int(own[0]) if own else 100
        changes: dict[str, Any] = {}
        # A hidden row stays as it is. A source with a worse rank (a higher number) changes nothing.
        # A title match from a source of the same rank (the same story in two feeds) changes nothing.
        if hidden_at is None and (own_rank < rank or (same_url and own_rank == rank)):
            for col in DATA_COLUMNS:
                new = d.get(col)
                if col in locked or new is None:
                    continue
                if col == "published_at":
                    # Keep the first publish time. Fill it only when it is empty.
                    if current["published_at"] is None:
                        changes[col] = new
                    continue
                if col == "url" and not same_url:
                    # The better source replaces the link only when no other row holds the new link.
                    taken = await conn.execute("SELECT 1 FROM core.news_item WHERE url_hash = %s", (digest,))
                    if await taken.fetchone():
                        continue
                if current.get(col) != new:
                    changes[col] = new
        if changes:
            sets = ", ".join(f"{c} = %({c})s" for c in changes)
            extra = ", url_hash = %(url_hash)s" if "url" in changes else ""
            source_set = ", source_id = %(src)s" if own_rank < rank else ""
            params = {
                **changes,
                "url_hash": digest,
                "src": ctx.source_id,
                "run": ctx.run_id,
                "actor": actor,
                "id": item_id,
                "fs": Jsonb({c: ctx.source_id for c in changes}),
            }
            await conn.execute(
                f"""
                UPDATE core.news_item
                   SET {sets}{extra}{source_set}, field_source = field_source || %(fs)s,
                       last_seen_at = now(), last_run_id = %(run)s, updated_at = now(), updated_by = %(actor)s
                 WHERE id = %(id)s
                """,  # noqa: S608 - the column names come from DATA_COLUMNS.
                params,
            )
            return SinkResult(int(item_id), updated=True)
        await conn.execute(
            "UPDATE core.news_item SET last_seen_at = now(), last_run_id = %s WHERE id = %s",
            (ctx.run_id, item_id),
        )
        return SinkResult(int(item_id))


SINK = NewsItemSink()
register_sink("news_item", SINK)
register_schedule_kind(PUBLISHER_SCHEDULE, PUBLISHER_CONNECTOR)
register_schedule_kind(GOOGLE_SCHEDULE, GOOGLE_CONNECTOR)
