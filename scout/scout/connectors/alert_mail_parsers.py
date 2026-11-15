"""Parsers for the listing alert mail of the portals (work package M9, design subsystem-mail.md 10.1).

One parser for each portal: Redfin, Zillow and Realtor.com. A parser reads the HTML part of one message
(or the text part when no HTML part exists) and returns one item for each listing: address, price, beds,
baths, floor area, the type of the alert and the property ID from a link.

Rules:
1. This module is pure. It opens no connection, reads no database and never opens a link of a message.
   It reads a link address only as text, to find the property ID.
2. The text of a message comes from an outside sender. The module limits each length, removes control
   characters and returns only typed values.
3. A message with no readable listing gives no item and a fail reason. The caller writes one
   parse_failed row for it.

IMPORTANT: the layouts of this version come from synthetic messages. The owner has not saved real alert
messages yet (owner action 4.10). The owner command below counts the result on real saved messages:

    python -m scout.connectors.alert_mail_parsers eval <directory with .eml files>

How a parser finds a listing:
1. The message becomes a list of text lines. Each line keeps the link addresses of its text.
2. Each US address (street, city, state, ZIP code) starts one listing.
3. The parser reads the price and the numbers from the lines next to the address. The setting
   fields_side says where the portal writes them: before or after the address.
4. The parser reads the property ID from the nearest link.
5. The parser drops an address that is not a listing, for example the postal address of the portal in
   the footer. Three rules find such an address:
   a. The line list stops at the first footer line ("Unsubscribe", "All rights reserved") at or after
      the first address.
   b. The setting footer_addresses names the known postal addresses of the portal.
   c. An address with no price, no number field and no property ID in its own link is not a listing.
6. Each pattern for a number accepts only the ASCII digits 0 to 9.
"""

from __future__ import annotations

import argparse
import re
import sys
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from email import message_from_bytes, policy
from email.utils import getaddresses
from html.parser import HTMLParser
from pathlib import Path
from typing import Protocol
from urllib.parse import unquote

MAX_BODY_CHARS = 600_000
MAX_LINES = 6000
MAX_LINE_CHARS = 400
MAX_HREF_CHARS = 2000
MAX_HREFS_IN_LINE = 8
MAX_ITEMS = 100
MAX_ADDRESS_CHARS = 200
# The parser reads the fields of a listing from this many lines next to the address, at most.
WINDOW_LINES = 14
PRICE_MIN = 10_000
PRICE_MAX = 99_999_999

EVENT_TYPES = ("new_listing", "price_change", "status_change", "open_house", "sold", "other")
# The parser gives the first four reasons. The connector gives "error" for a message that it cannot write.
FAIL_REASONS = ("no_parser", "no_body", "no_listing_found", "bad_sender", "error")

_BLOCK_TAGS = frozenset(
    "address article aside blockquote body center dd div dl dt footer form h1 h2 h3 h4 h5 h6 header hr li "
    "main nav ol p pre section table tbody td tfoot th thead tr ul".split()
)
_SKIP_TAGS = frozenset({"head", "script", "style", "title", "template", "noscript", "svg", "select"})
_VOID_TAGS = frozenset("area base br col embed hr img input link meta param source track wbr".split())
_HIDDEN_STYLE_RE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden", re.I)
_SPACE_RE = re.compile(r"\s+")
_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.I)

# Each pattern below has the flag re.ASCII. Without it, \d also accepts a digit of another script, and
# such a digit is not valid in the database (for example in the column postal_code).
_FOOTER_RE = re.compile(r"\bunsubscribe\b|\ball\s+rights\s+reserved\b", re.I | re.ASCII)
_PRICE_RE = re.compile(
    r"\$\s?(?:(?P<full>\d{1,3}(?:,\d{3})+|\d{4,9})(?![\d,])(?!\s?[KkMm]\b)|(?P<short>\d{1,4}(?:\.\d{1,3})?)\s?(?P<unit>[KkMm])\b)",
    re.ASCII,
)
# Words before an amount that is not the price of the home, for example "Price cut: $10,000".
_NOT_PRICE_BEFORE_RE = re.compile(
    r"(?:cut|drop|dropped|reduced|reduction|decrease|decreased|increase|increased|down|off|was|save|saved"
    r"|by|est\.?|estimate|payment|hoa|tax|taxes)\W{0,4}$",
    re.I,
)
_NOT_PRICE_AFTER_RE = re.compile(r"^\s*(?:/\s*mo|per\s+mo|a\s+month|/\s*sq)", re.I)
_BEDS_RE = re.compile(r"(?<![\d.,])(\d{1,2})\s*(?:beds?|bedrooms?|bds?|br)\b", re.I | re.ASCII)
_BATHS_RE = re.compile(
    r"(?<![\d,])(\d{1,2}(?:\.\d{1,2})?)\s*(?:baths?|bathrooms?|ba|bths?)\b", re.I | re.ASCII
)
_SQFT_RE = re.compile(
    r"(?<![\d.])(\d{1,3}(?:,\d{3})+|\d{3,6})\s*(?:sq\.?\s*ft\.?|sqft|square\s+feet)", re.I | re.ASCII
)
_ANY_PRICE_RE = re.compile(r"\$\s?[\d,.]+\s?[KkMm]?\b", re.ASCII)

_UNIT = r"(?:#\s*|(?:apt|unit|ste|suite|lot)\.?\s*#?\s*)[A-Za-z0-9-]{1,8}"
_STREET = r"(?P<street>\d{1,6}[A-Za-z]?(?:\s+(?:#\s*)?[A-Za-z0-9.'/-]+){1,8}?)"
_TAIL = r"(?P<city>[A-Za-z][A-Za-z .'-]{1,40}?),?\s+(?P<state>[A-Z]{2})\s+(?P<zip>\d{5})(?:-\d{4})?(?!\d)"
_ONE_LINE_RE = re.compile(
    r"(?<![\w$,.#])" + _STREET + r"(?:\s*,\s*(?P<unit>" + _UNIT + r"))?\s*,\s*" + _TAIL, re.I | re.ASCII
)
_STREET_LINE_RE = re.compile(
    r"^\W{0,3}" + _STREET + r"(?:\s*,\s*(?P<unit>" + _UNIT + r"))?\s*,?\s*$", re.I | re.ASCII
)
_TAIL_LINE_RE = re.compile(r"^\W{0,3}" + _TAIL, re.I | re.ASCII)
_STATE_RE = re.compile(r"^[A-Z]{2}$")
_HOUSE_NUMBER_RE = re.compile(r"[0-9]+")

# The order matters: the first group with a match gives the type.
_EVENT_WORDS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("open_house", re.compile(r"\bopen\s+house", re.I)),
    (
        "price_change",
        re.compile(
            r"\bprice\s+(?:drop|cut|change|reduc|decreas|increas|improve)|\breduced\b|\bprice\s+is\s+(?:down|up)",
            re.I,
        ),
    ),
    ("sold", re.compile(r"\b(?:just\s+)?sold\b", re.I)),
    (
        "status_change",
        re.compile(
            r"\bpending\b|\bunder\s+contract\b|\bback\s+on\s+(?:the\s+)?market\b|\bcontingent\b|\boff\s+market\b|\bstatus\b",
            re.I,
        ),
    ),
    (
        "new_listing",
        re.compile(
            r"\bnew\s+(?:listing|home|on\b|to\s+market|for\s+you)|\bjust\s+listed\b|\bcoming\s+soon\b", re.I
        ),
    ),
)


# ------------------------------------------------------------------------------------------ data


@dataclass(frozen=True)
class AlertMessage:
    """The parts of one message that a parser reads."""

    from_domain: str
    subject: str
    html: str | None = None
    text: str | None = None


@dataclass(frozen=True)
class AlertItem:
    """One listing of an alert message."""

    street: str
    city: str
    state: str
    postal_code: str
    unit: str | None = None
    price: int | None = None
    beds: int | None = None
    baths: Decimal | None = None
    sqft: int | None = None
    event_type: str = "other"
    external_scheme: str | None = None
    external_id: str | None = None

    @property
    def street_line(self) -> str:
        """Return the street with the unit, for example "12 W Maple Ave #4"."""
        return f"{self.street} #{self.unit}" if self.unit else self.street

    @property
    def address_text(self) -> str:
        return f"{self.street_line}, {self.city}, {self.state} {self.postal_code}"[:MAX_ADDRESS_CHARS]

    @property
    def parse_status(self) -> str:
        return "parsed" if self.price is not None else "partial"


@dataclass(frozen=True)
class ParseResult:
    """The result for one message. A result with no item has a fail reason."""

    portal: str | None
    parser: str | None
    items: tuple[AlertItem, ...] = ()
    fail_reason: str | None = None


@dataclass(frozen=True)
class Line:
    """One text line of a message with the link addresses of its text."""

    text: str
    hrefs: tuple[str, ...] = ()


class AlertParser(Protocol):
    portal: str
    domains: tuple[str, ...]
    version: int

    def parse(self, message: AlertMessage) -> ParseResult: ...


# ------------------------------------------------------------------------------------------ text lines


def clean_text(value: str, limit: int = MAX_LINE_CHARS) -> str:
    """Return the text with no control or format character and with single spaces."""
    kept = "".join(" " if unicodedata.category(ch)[0] in ("C", "Z") else ch for ch in value)
    return _SPACE_RE.sub(" ", kept).strip()[:limit]


class _LineBuilder(HTMLParser):
    """Change HTML into text lines. A block element ends a line. Hidden elements give no text."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.lines: list[Line] = []
        self._parts: list[str] = []
        self._hrefs: list[str] = []
        self._stack: list[tuple[str, bool]] = []
        self._hidden = 0
        self._open_href: str | None = None

    def _flush(self) -> None:
        text = clean_text("".join(self._parts))
        hrefs = list(dict.fromkeys(self._hrefs))
        self._parts = []
        # A link that stays open continues on the next line.
        self._hrefs = [self._open_href] if self._open_href else []
        if (text or hrefs) and len(self.lines) < MAX_LINES:
            self.lines.append(Line(text, tuple(hrefs[:MAX_HREFS_IN_LINE])))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _VOID_TAGS:
            if tag in ("br", "hr"):
                self._flush()
            return
        values = {name: value or "" for name, value in attrs}
        hidden = tag in _SKIP_TAGS or bool(_HIDDEN_STYLE_RE.search(values.get("style", "")))
        hidden = hidden or "hidden" in values
        if tag in _BLOCK_TAGS:
            self._flush()
        self._stack.append((tag, hidden))
        if hidden:
            self._hidden += 1
        elif tag == "a" and not self._hidden:
            href = values.get("href", "").strip()[:MAX_HREF_CHARS]
            if href:
                self._open_href = href
                self._hrefs.append(href)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in _VOID_TAGS:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag in _VOID_TAGS:
            return
        for index in range(len(self._stack) - 1, -1, -1):
            if self._stack[index][0] == tag:
                self._hidden -= sum(1 for _, hidden in self._stack[index:] if hidden)
                del self._stack[index:]
                break
        if tag == "a":
            self._open_href = None
        if tag in _BLOCK_TAGS:
            self._flush()

    def handle_data(self, data: str) -> None:
        if not self._hidden:
            self._parts.append(data)

    def close(self) -> None:
        super().close()
        self._flush()


def html_lines(html: str) -> list[Line]:
    """Return the visible text lines of an HTML document."""
    builder = _LineBuilder()
    builder.feed(html[:MAX_BODY_CHARS])
    builder.close()
    return builder.lines


def text_lines(text: str) -> list[Line]:
    """Return the lines of a plain-text part. A web address becomes a link of its line."""
    lines: list[Line] = []
    for raw in text[:MAX_BODY_CHARS].splitlines():
        hrefs = tuple(h[:MAX_HREF_CHARS] for h in _URL_RE.findall(raw))[:MAX_HREFS_IN_LINE]
        value = clean_text(_URL_RE.sub(" ", raw))
        if (value or hrefs) and len(lines) < MAX_LINES:
            lines.append(Line(value, hrefs))
    return lines


# ------------------------------------------------------------------------------------------ fields


def find_price(text: str) -> int | None:
    """Return the first home price in the text, or None. A price cut or a payment is not a home price."""
    for match in _PRICE_RE.finditer(text):
        if _NOT_PRICE_BEFORE_RE.search(text[max(0, match.start() - 24) : match.start()]):
            continue
        if _NOT_PRICE_AFTER_RE.match(text[match.end() :]):
            continue
        try:
            if match.group("full"):
                value = int(match.group("full").replace(",", ""))
            else:
                scale = 1000 if match.group("unit").lower() == "k" else 1_000_000
                value = int(Decimal(match.group("short")) * scale)
        except (InvalidOperation, ValueError):
            continue
        if PRICE_MIN <= value <= PRICE_MAX:
            return value
    return None


def find_beds(text: str) -> int | None:
    match = _BEDS_RE.search(text)
    return int(match.group(1)) if match and int(match.group(1)) <= 30 else None


def find_baths(text: str) -> Decimal | None:
    match = _BATHS_RE.search(text)
    if not match:
        return None
    value = Decimal(match.group(1)).quantize(Decimal("0.1"))
    return value if value < 30 else None


def find_sqft(text: str) -> int | None:
    match = _SQFT_RE.search(text)
    if not match:
        return None
    value = int(match.group(1).replace(",", ""))
    return value if 100 <= value <= 100_000 else None


def classify(text: str) -> str | None:
    """Return the alert type that the words of the text name, or None."""
    for event_type, pattern in _EVENT_WORDS:
        if pattern.search(text):
            return event_type
    return None


def _address_view(text: str) -> str:
    """Return the line with each price and each number field replaced by a separator."""
    for pattern in (_ANY_PRICE_RE, _SQFT_RE, _BEDS_RE, _BATHS_RE):
        text = pattern.sub(" | ", text)
    return text


@dataclass(frozen=True)
class _Found:
    """One address in the line list. first and last are the line numbers of the address."""

    first: int
    last: int
    street: str
    unit: str | None
    city: str
    state: str
    zip: str


def _unit(value: str | None) -> str | None:
    if not value:
        return None
    return re.sub(r"^(?:#|apt|unit|ste|suite|lot)[.#\s]*", "", value.strip(), flags=re.I).upper()[:8] or None


def _make_found(first: int, last: int, street: str, unit: str | None, tail: re.Match[str]) -> _Found | None:
    state = tail.group("state").upper()
    if not _STATE_RE.fullmatch(state):
        return None
    street = clean_text(street, 120)
    # A unit at the end of the street line stays in the street text. The match step splits it.
    return _Found(
        first, last, street, _unit(unit), clean_text(tail.group("city"), 60), state, tail.group("zip")
    )


def find_addresses(lines: Sequence[Line]) -> list[_Found]:
    """Return each address of the lines, in reading order."""
    found: list[_Found] = []
    views = [_address_view(line.text) for line in lines]
    index = 0
    while index < len(lines):
        view = views[index]
        match = _ONE_LINE_RE.search(view)
        if match:
            item = _make_found(index, index, match.group("street"), match.group("unit"), match)
            if item:
                found.append(item)
            index += 1
            continue
        street = _STREET_LINE_RE.match(view)
        if street and index + 1 < len(lines):
            tail = _TAIL_LINE_RE.match(views[index + 1])
            if tail:
                item = _make_found(index, index + 1, street.group("street"), street.group("unit"), tail)
                if item:
                    found.append(item)
                index += 2
                continue
        index += 1
    return found


# ------------------------------------------------------------------------------------------ parser


@dataclass(frozen=True)
class PortalParser:
    """The parser of one portal.

    domains: the From domains of the portal. A subdomain also matches.
    fields_side: where the portal writes the price and the numbers, "before" or "after" the address.
    label_side: where the portal writes the alert label, "before" or "after" the address.
    id_patterns: patterns for the property ID in a link address. Group 1 is the ID.
    footer_addresses: the postal addresses of the portal, each as (house number, ZIP code). An address
        with these two values is never a listing.
    """

    portal: str
    domains: tuple[str, ...]
    version: int
    fields_side: str
    label_side: str
    id_patterns: tuple[re.Pattern[str], ...]
    id_prefix: str = ""
    footer_addresses: tuple[tuple[str, str], ...] = ()

    @property
    def name(self) -> str:
        return f"{self.portal}/{self.version}"

    def matches(self, domain: str) -> bool:
        return any(domain == d or domain.endswith("." + d) for d in self.domains)

    def link_ids(self, line: Line) -> set[str]:
        """Return the property IDs in the link addresses of one line."""
        ids: set[str] = set()
        for href in line.hrefs:
            text = href
            for _ in range(3):  # A redirect link holds the target with URL encoding, sometimes two times.
                for pattern in self.id_patterns:
                    for match in pattern.finditer(text):
                        ids.add(self.id_prefix + re.sub(r"[^0-9A-Za-z]", "", match.group(1))[:30])
                decoded = unquote(text)
                if decoded == text:
                    break
                text = decoded
        return ids

    def _side(self, side: str, found: Sequence[_Found], n: int, total: int) -> list[int]:
        """Return the line numbers on one side of address n, nearest first, up to the next address."""
        here = found[n]
        if side == "before":
            stop = found[n - 1].last if n > 0 else -1
            numbers = range(here.first - 1, max(stop, here.first - 1 - WINDOW_LINES), -1)
        else:
            stop = found[n + 1].first if n + 1 < len(found) else total
            numbers = range(here.last + 1, min(stop, here.last + 1 + WINDOW_LINES))
        return list(numbers)

    def _external_id(self, lines: Sequence[Line], own: Iterable[int], near: Iterable[int]) -> str | None:
        own_ids: set[str] = set()
        for number in own:
            own_ids |= self.link_ids(lines[number])
        if own_ids:
            return next(iter(own_ids)) if len(own_ids) == 1 else None
        for number in near:
            ids = self.link_ids(lines[number])
            if ids:
                return next(iter(ids)) if len(ids) == 1 else None
        return None

    def parse(self, message: AlertMessage) -> ParseResult:
        if message.html and message.html.strip():
            lines = html_lines(message.html)
        elif message.text and message.text.strip():
            lines = text_lines(message.text)
        else:
            return ParseResult(self.portal, self.name, (), "no_body")
        found = find_addresses(lines)
        if found:
            # The footer starts at the first footer line at or after the first address. A footer line
            # before the first address is a header link, and the parser ignores it.
            cut = next(
                (n for n in range(found[0].first, len(lines)) if _FOOTER_RE.search(lines[n].text)), None
            )
            if cut is not None:
                lines = lines[:cut]
                found = [here for here in found if here.last < cut]
        subject_type = classify(clean_text(message.subject))
        other_side = "after" if self.fields_side == "before" else "before"
        items: dict[tuple[str, str | None, str], AlertItem] = {}
        for n, here in enumerate(found):
            own = list(range(here.first, here.last + 1))
            fields = [*own, *self._side(self.fields_side, found, n, len(lines))]
            labels = [*own, *self._side(self.label_side, found, n, len(lines))]

            def first(finder, numbers=fields):  # noqa: ANN001, ANN202 - small local helper.
                for number in numbers:
                    value = finder(lines[number].text)
                    if value is not None:
                        return value
                return None

            near = [
                *self._side(self.fields_side, found, n, len(lines)),
                *self._side(other_side, found, n, len(lines)),
            ]
            external_id = self._external_id(lines, own, near)
            house = _HOUSE_NUMBER_RE.match(here.street)
            if house and (house.group(), here.zip) in self.footer_addresses:
                continue
            item = AlertItem(
                street=here.street,
                unit=here.unit,
                city=here.city,
                state=here.state,
                postal_code=here.zip,
                price=first(find_price),
                beds=first(find_beds),
                baths=first(find_baths),
                sqft=first(find_sqft),
                event_type=first(classify, labels) or subject_type or "other",
                external_scheme=self.portal if external_id else None,
                external_id=external_id,
            )
            # A listing has a price, a number field or a property ID in its own link. An address with
            # none of these is not a listing. An ID from a link of a line near the address is no signal,
            # because that link can be the link of the listing before.
            fields_found = (item.price, item.beds, item.baths, item.sqft) != (None, None, None, None)
            if not fields_found and not any(self.link_ids(lines[k]) for k in own):
                continue
            key = (re.sub(r"[^a-z0-9]", "", item.street.lower()), item.unit, item.postal_code)
            old = items.get(key)
            if old is None:
                if len(items) >= MAX_ITEMS:
                    break
                items[key] = item
            else:
                items[key] = _merge(old, item)
        if not items:
            return ParseResult(self.portal, self.name, (), "no_listing_found")
        return ParseResult(self.portal, self.name, tuple(items.values()))


def _merge(old: AlertItem, new: AlertItem) -> AlertItem:
    """Fill each empty field of the first item from the second item of the same home."""
    changes = {
        name: getattr(new, name)
        for name in ("price", "beds", "baths", "sqft")
        if getattr(old, name) is None and getattr(new, name) is not None
    }
    if old.external_id is None and new.external_id is not None:
        changes.update(external_scheme=new.external_scheme, external_id=new.external_id)
    if old.event_type == "other" and new.event_type != "other":
        changes["event_type"] = new.event_type
    return replace(old, **changes) if changes else old


# The footer addresses are the postal addresses that each portal writes in the footer of its mail:
#   Redfin       1099 Stewart St, Suite 600, Seattle, WA 98101
#   Zillow       1301 Second Avenue, Floor 31, Seattle, WA 98101
#   Realtor.com  30700 Russell Ranch Rd, Westlake Village, CA 91362 and 3315 Scott Blvd, Santa Clara, CA 95054
# The owner compares them with the real saved messages (runbook mail-alerts.md section 3).
# The id forms are the forms of the public listing addresses of each portal:
#   Redfin       .../home/<propertyId>
#   Zillow       .../<zpid>_zpid/
#   Realtor.com  ..._M<5 digits>-<5 digits>
REDFIN = PortalParser(
    portal="redfin",
    domains=("redfin.com",),
    version=1,
    fields_side="before",
    label_side="before",
    id_patterns=(re.compile(r"/home/(\d{4,12})(?!\d)", re.ASCII),),
    footer_addresses=(("1099", "98101"),),
)
ZILLOW = PortalParser(
    portal="zillow",
    domains=("zillow.com",),
    version=1,
    fields_side="before",
    label_side="after",
    id_patterns=(re.compile(r"(?<!\d)(\d{5,12})_zpid", re.ASCII),),
    footer_addresses=(("1301", "98101"),),
)
REALTOR = PortalParser(
    portal="realtor",
    domains=("realtor.com",),
    version=1,
    fields_side="after",
    label_side="before",
    id_patterns=(re.compile(r"_M(\d{5}-?\d{5})(?!\d)", re.ASCII),),
    id_prefix="M",
    footer_addresses=(("30700", "91362"), ("3315", "95054")),
)
PARSERS: tuple[PortalParser, ...] = (REDFIN, ZILLOW, REALTOR)


def parser_for(domain: str) -> PortalParser | None:
    """Return the parser of the From domain, or None."""
    domain = domain.strip().lower().rstrip(".")
    return next((parser for parser in PARSERS if parser.matches(domain)), None)


def parse_alert(message: AlertMessage) -> ParseResult:
    """Parse one message with the parser of its From domain."""
    parser = parser_for(message.from_domain)
    if parser is None:
        return ParseResult(None, None, (), "no_parser")
    return parser.parse(message)


# ------------------------------------------------------------------------------------------ saved files


def message_from_eml(raw: bytes) -> AlertMessage:
    """Return the parser input of one raw message (an .eml file)."""
    msg = message_from_bytes(raw, policy=policy.default)
    addresses = [addr for _, addr in getaddresses([str(v) for v in msg.get_all("From", [])]) if "@" in addr]
    domain = addresses[0].rsplit("@", 1)[1].lower() if len(addresses) == 1 else ""

    def part(kind: str) -> str | None:
        try:
            body = msg.get_body(preferencelist=(kind,))
            return body.get_content()[:MAX_BODY_CHARS] if body is not None else None
        except (LookupError, ValueError, AttributeError):
            return None

    return AlertMessage(domain, clean_text(str(msg.get("Subject", ""))), part("html"), part("plain"))


def evaluate(
    directory: Path,
    *,
    min_messages: int = 20,
    min_share: float = 0.95,
    no_listing: Iterable[str] = (),
) -> tuple[bool, list[str]]:
    """Count the parser result on each .eml file of a directory. Return (pass, report lines).

    A portal line shows PASS only when each of these conditions is true:
    1. The portal has min_messages alert messages or more.
    2. The parser found one listing or more in each alert message.
    3. min_share or more of the found listings have a price.
    4. The parser found no listing in each file that no_listing names.

    no_listing holds the names of the files that are not listing alerts, for example a market report.
    These files are not alert messages in the count. The command cannot know the number of listings that
    a message shows. Thus the report gives the listing count of each file, and the owner compares it
    with the message.

    The report holds counts and file names only. It holds no text of a message.
    """
    marked = set(no_listing)
    seen: set[str] = set()
    empty = {"messages": 0, "failed": 0, "listings": 0, "complete": 0, "marked": 0, "marked_bad": 0}
    stats: dict[str, dict[str, int]] = {}
    file_lines: list[str] = []
    for path in sorted(directory.glob("*.eml")):
        result = parse_alert(message_from_eml(path.read_bytes()))
        portal = result.portal or "unknown"
        row = stats.setdefault(portal, dict(empty))
        count = len(result.items)
        complete = sum(1 for item in result.items if item.price is not None)
        note = ""
        if path.name in marked:
            seen.add(path.name)
            row["marked"] += 1
            if count:
                row["marked_bad"] += 1
                note = " (FAIL: the file is in --no-listing, but the parser found a listing)"
            else:
                note = " (not a listing alert)"
        else:
            row["messages"] += 1
            row["listings"] += count
            row["complete"] += complete
            if result.fail_reason:
                row["failed"] += 1
                note = f" (FAIL: {result.fail_reason})"
        file_lines.append(f"  {path.name}: {portal}, {count} listings, {complete} with a price{note}")
    lines: list[str] = []
    ok = bool(stats)
    for parser in PARSERS:
        row = stats.get(parser.portal, empty)
        share = row["complete"] / row["listings"] if row["listings"] else 0.0
        good = (
            row["messages"] >= min_messages
            and share >= min_share
            and row["failed"] == 0
            and row["marked_bad"] == 0
        )
        ok = ok and good
        lines.append(
            f"{parser.portal}: {row['messages']} messages, {row['failed']} with no listing, "
            f"{row['listings']} listings, {row['complete']} with address and price "
            f"({share:.1%}), {row['marked']} not a listing alert {'PASS' if good else 'FAIL'}"
        )
    if "unknown" in stats:
        lines.append(f"unknown sender: {stats['unknown']['messages']} messages (no parser)")
    for name in sorted(marked - seen):
        ok = False
        lines.append(f"FAIL: --no-listing names {name}, but the directory has no file with this name.")
    lines.append("Listing count of each file. Compare each count with the count that the message shows:")
    lines.extend(file_lines)
    return ok, lines


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m scout.connectors.alert_mail_parsers",
        description="Count the parser result on saved alert messages. The command sends no request.",
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    ev = sub.add_parser("eval", help="Parse each .eml file of a directory and print the counts.")
    ev.add_argument("directory", type=Path)
    ev.add_argument("--min-messages", type=int, default=20, help="Messages that each portal needs.")
    ev.add_argument(
        "--no-listing",
        action="append",
        default=[],
        metavar="FILE",
        help="Name of a file that is not a listing alert. Use the option one time for each file.",
    )
    args = ap.parse_args(argv)
    if not args.directory.is_dir():
        print(f"Error: {args.directory} is not a directory.", file=sys.stderr)
        return 2
    ok, lines = evaluate(args.directory, min_messages=args.min_messages, no_listing=args.no_listing)
    for line in lines:
        print(line)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
