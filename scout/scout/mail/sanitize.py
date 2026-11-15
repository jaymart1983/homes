"""HTML mail safety, layer 1: the backend sanitizer (work package M6, design subsystem-mail.md 9.3 and 11).

sanitize_html() gets the HTML body of one message and returns a safe HTML fragment for the sandboxed
frame of the web app. The browser sanitizes the fragment a second time with DOMPurify (layer 1b).

Rules:
- The module opens no connection and resolves no name. It never requests an address from a message.
- nh3 (the Rust library ammonia) parses the HTML and keeps only the tags and attributes of the allow lists.
  Script, frame, form, object, SVG and MathML elements are removed with their content.
- A link keeps only an http, https or mailto address. A relative address is removed.
  With links=False (a Junk message) each link address is removed.
- nh3 needs quadratic time for deeply nested elements. check_complexity() reads the text one time before
  nh3 and raises HtmlTooComplex for a document with too many levels or too many start tags.
- An image keeps its source only in three cases:
  1. A "cid:" source of an inline part of the same message. It becomes a "data:" address.
  2. A "data:" source with a JPEG, PNG, GIF or WebP type in base64 form.
  3. A remote http or https source, only when the caller gives a signer. The signer returns the signed
     URL of the image proxy. Without a signer the source is removed and counted in blocked_images.
- An inline style keeps only the properties of STYLE_PROPERTIES. A style value with a function that can
  load a resource (for example url) is removed.
- Style sheets (<style> elements) do not pass through nh3. extract_css() reads their text with the
  standard library parser, and sanitize_css() removes each "<", each backslash, each @import rule, each
  @font-face rule and each resource function. The web app puts this text into a style element of the
  frame. Text with no "<" cannot close that element. The parser can read a hostile document in a
  different way than a browser. This is safe, because the result is only CSS text.
- The frame policy (default-src 'none') is the last guard for each rule above.
"""

from __future__ import annotations

import base64
import binascii
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import unquote, urlsplit, urlunsplit

import nh3

from scout.egress.deny import is_denied_host

MAX_HTML_CHARS = 1_048_576
MAX_CSS_CHARS = 200_000
MAX_URL_CHARS = 2000
MAX_DATA_URL_CHARS = 2_800_000
MAX_INLINE_IMAGE_BYTES = 2 * 1024 * 1024
MAX_INLINE_TOTAL_BYTES = 5 * 1024 * 1024
MAX_INLINE_IMAGES = 30
# Limits of check_complexity(). A browser stops at 512 levels. Measured: 20,000 nested elements need
# 1 to 3 seconds in nh3, and 500 levels add no time that you can measure.
MAX_DEPTH = 500
MAX_START_TAGS = 20_000
# Raster types only. SVG is never an image source.
RASTER_TYPES = frozenset({"image/jpeg", "image/png", "image/gif", "image/webp"})
# The image proxy never fetches from these zones. The app zone is here, so that a message cannot make
# the proxy call the app.
PROXY_DENIED_ZONES = ("scoutguide.net", "iamjason.net")

ALLOWED_TAGS = frozenset(
    """a abbr acronym address article aside b bdi bdo big blockquote br caption center cite code col
    colgroup dd del details dfn div dl dt em figcaption figure font footer h1 h2 h3 h4 h5 h6 header
    hgroup hr i img ins kbd li main mark nav ol p pre q rp rt ruby s samp section small span strike
    strong sub summary sup table tbody td tfoot th thead time tr tt u ul var wbr""".split()
)
# These elements are removed with their content.
REMOVED_WITH_CONTENT = frozenset(
    """script style title noscript template iframe frame frameset noframes object embed applet svg math
    select textarea button option optgroup datalist canvas audio video xmp plaintext listing""".split()
)
GLOBAL_ATTRIBUTES = frozenset({"align", "class", "dir", "id", "lang", "style", "title"})
TAG_ATTRIBUTES: dict[str, frozenset[str]] = {
    "a": frozenset({"href"}),
    "img": frozenset({"src", "alt", "width", "height", "border", "hspace", "vspace"}),
    "font": frozenset({"color", "face", "size"}),
    "table": frozenset({"width", "height", "border", "cellpadding", "cellspacing", "bgcolor", "summary"}),
    "td": frozenset({"width", "height", "colspan", "rowspan", "valign", "bgcolor", "nowrap"}),
    "th": frozenset({"width", "height", "colspan", "rowspan", "valign", "bgcolor", "nowrap", "scope"}),
    "tr": frozenset({"height", "valign", "bgcolor"}),
    "tbody": frozenset({"valign"}),
    "thead": frozenset({"valign"}),
    "tfoot": frozenset({"valign"}),
    "col": frozenset({"width", "span", "valign"}),
    "colgroup": frozenset({"width", "span", "valign"}),
    "ol": frozenset({"start", "type"}),
    "ul": frozenset({"type"}),
    "li": frozenset({"value"}),
    "hr": frozenset({"width", "size", "noshade", "color"}),
    "div": frozenset({"bgcolor"}),
    "p": frozenset({"bgcolor"}),
    "time": frozenset({"datetime"}),
}
LINK_SCHEMES = frozenset({"http", "https", "mailto"})
LINK_REL = "noopener noreferrer nofollow"
# Inline style properties. No position, no z-index, no content and no property that names a resource.
STYLE_PROPERTIES = frozenset(
    """background background-color border border-bottom border-bottom-color border-bottom-style
    border-bottom-width border-collapse border-color border-left border-left-color border-left-style
    border-left-width border-radius border-right border-right-color border-right-style
    border-right-width border-spacing border-style border-top border-top-color border-top-style
    border-top-width border-width box-sizing caption-side clear color direction display empty-cells
    float font font-family font-size font-style font-variant font-weight height letter-spacing
    line-height list-style list-style-position list-style-type margin margin-bottom margin-left
    margin-right margin-top max-height max-width min-height min-width opacity overflow overflow-wrap
    padding padding-bottom padding-left padding-right padding-top table-layout text-align
    text-decoration text-indent text-overflow text-transform vertical-align white-space width
    word-break word-spacing word-wrap""".split()
)

_SCHEME_RE = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]{0,15}):")
_CONTROL_RE = re.compile(r"[\x00-\x20\x7f-\x9f​-‏ - ﻿]")
_DATA_IMAGE_RE = re.compile(r"^data:(image/(?:jpeg|png|gif|webp));base64,([A-Za-z0-9+/]+={0,2})$")
_SIZE_RE = re.compile(r"^[0-9]{1,5}%?$")
_HOST_RE = re.compile(r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]$")
_CSS_COMMENT_RE = re.compile(r"/\*.*?(?:\*/|\Z)", re.S)
# A CSS function that can name a resource or run code in an old browser.
_CSS_FUNCTION_RE = re.compile(
    r"(?i)(?:url|image-set|image|cross-fade|element|src|expression|paint|attr)\s*\([^)]*\)?"
)
_CSS_AT_RE = re.compile(r"(?i)@(?:import|charset|namespace)\b[^;{}]*;?")
_CSS_FONT_FACE_RE = re.compile(r"(?i)@font-face\s*\{[^}]*\}?")
_CSS_BAD_WORD_RE = re.compile(r"(?i)(?:-moz-binding|behavior|javascript|vbscript)\s*:")
_CID_RE = re.compile(r"(?i)\bcid:([^\s\"'<>)]{1,500})")
# The start of a start tag or an end tag, with the tag name as the HTML tokenizer reads it.
_TAG_RE = re.compile(r"<(/?)([A-Za-z][^\t\n\f\r />]*)")
# These elements add no level. A void element has no content. The parser closes each other element of
# this set when the same element starts again, so a new level needs one more element that is not here
# (for example ul for li, or table for td).
_NO_LEVEL_TAGS = frozenset(
    """area base basefont bgsound br col embed frame hr img input keygen link meta param source track wbr
    p li dt dd option optgroup tr td th thead tbody tfoot colgroup caption html head body""".split()
)


class HtmlTooComplex(ValueError):
    """The HTML has too many levels or too many start tags. The sanitizer does not read it."""


@dataclass(frozen=True)
class InlineImage:
    """One inline part of the message that an <img src="cid:..."> can show."""

    media_type: str
    data: bytes


@dataclass(frozen=True)
class Sanitized:
    """The result of sanitize_html()."""

    html: str
    css: str
    blocked_images: int
    proxied_images: int
    truncated: bool


Signer = Callable[[str], str | None]


def clean_cid(value: str) -> str:
    """Return a Content-ID in compare form: no angle brackets, no percent code, lower case."""
    return unquote(value.strip()).strip("<>").strip().lower()


def referenced_cids(raw_html: str) -> set[str]:
    """Return each Content-ID that the HTML names in a "cid:" address, in compare form."""
    return {clean_cid(m.group(1)) for m in _CID_RE.finditer(raw_html[:MAX_HTML_CHARS])}


def image_target(url: str) -> str | None:
    """Return the remote image address in normal form, or None when the proxy must not fetch it.

    Accepted: http or https, a DNS name with a dot (no IP address, no single-label name), the default
    port, no user name. Refused: a listing portal or portal image host, and the zones of the owner.
    The Worker applies the same rules again (scout/ops/cloudflare/img-proxy/lib/mail.js).
    """
    if not isinstance(url, str) or not url or len(url) > MAX_URL_CHARS:
        return None
    url = url.strip()
    if _CONTROL_RE.search(url) or "\\" in url:
        return None
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or parts.username is not None or parts.password is not None:
        return None
    if port is not None and port != (443 if scheme == "https" else 80):
        return None
    host = (parts.hostname or "").lower().rstrip(".")
    if len(host) > 253 or not _HOST_RE.fullmatch(host) or not host.isascii():
        return None
    if is_denied_host(host) or any(host == z or host.endswith("." + z) for z in PROXY_DENIED_ZONES):
        return None
    if any(host.endswith(s) for s in (".local", ".localhost", ".internal", ".lan", ".arpa", ".test")):
        return None
    return urlunsplit((scheme, host, parts.path or "/", parts.query, ""))


def link_target(value: str) -> str | None:
    """Return the link address when it is an absolute http, https or mailto address. Else return None."""
    if not isinstance(value, str) or len(value) > MAX_URL_CHARS:
        return None
    value = value.strip()
    if not value or _CONTROL_RE.search(value) or "\\" in value:
        return None
    m = _SCHEME_RE.match(value)
    if m is None or m.group(1).lower() not in LINK_SCHEMES:
        return None
    if m.group(1).lower() == "mailto":
        return value
    try:
        parts = urlsplit(value)
    except ValueError:
        return None
    if not parts.hostname or parts.username is not None or parts.password is not None:
        return None
    return value


def safe_style(value: str) -> str | None:
    """Return the inline style, or None when it holds an escape or a function that can load a resource."""
    if len(value) > 4000 or "\\" in value or "<" in value or "&" in value:
        return None
    text = _CSS_COMMENT_RE.sub("", value)
    if _CSS_FUNCTION_RE.search(text) or _CSS_BAD_WORD_RE.search(text) or "@" in text:
        return None
    return text


def sanitize_css(text: str) -> str:
    """Return style sheet text with no "<", no escape, no @import, no @font-face and no resource function."""
    text = text[:MAX_CSS_CHARS].replace("\x00", "")
    text = text.replace("<!--", "").replace("-->", "")
    text = _CSS_COMMENT_RE.sub("", text)
    text = text.replace("\\", "").replace("<", "")
    # Two passes: the removal of one token must not join two parts into a new token.
    for _ in range(2):
        text = _CSS_FONT_FACE_RE.sub("", text)
        text = _CSS_AT_RE.sub("", text)
        text = _CSS_FUNCTION_RE.sub("none", text)
        text = _CSS_BAD_WORD_RE.sub("x-removed:", text)
    if _CSS_FUNCTION_RE.search(text) or _CSS_AT_RE.search(text):
        return ""
    return text.strip()


class _StyleReader(HTMLParser):
    """Collect the text of each <style> element. The reader makes no other output."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.depth = 0
        self.parts: list[str] = []
        self.size = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "style":
            self.depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag == "style" and self.depth:
            self.depth -= 1

    def handle_data(self, data: str) -> None:
        if self.depth and self.size < MAX_CSS_CHARS:
            self.parts.append(data)
            self.size += len(data)


def extract_css(raw_html: str) -> str:
    """Return the safe text of the style sheets of the document. Return "" when the read fails."""
    reader = _StyleReader()
    try:
        reader.feed(raw_html[:MAX_HTML_CHARS])
        reader.close()
    except Exception:  # noqa: BLE001 - a parse error of a hostile document gives no style sheet.
        return ""
    return sanitize_css("\n".join(reader.parts))


def check_complexity(raw_html: str) -> None:
    """Raise HtmlTooComplex when nh3 can need a long time for the document.

    The scan is linear. It counts each start tag that can add a level, in each context, so the count
    is never below the count of the parser. It decreases the level for each end tag. It cannot know
    that an end tag in a comment or in an attribute value is not a real end tag, so the level can be
    too low for a hostile document. MAX_START_TAGS is the limit that such a document cannot pass.
    """
    depth = 0
    count = 0
    for m in _TAG_RE.finditer(raw_html):
        if m.group(2).lower() in _NO_LEVEL_TAGS:
            continue
        if m.group(1):
            if depth:
                depth -= 1
            continue
        depth += 1
        count += 1
        if depth > MAX_DEPTH:
            raise HtmlTooComplex("The HTML has too many levels.")
        if count > MAX_START_TAGS:
            raise HtmlTooComplex("The HTML has too many start tags.")


def _data_image(value: str) -> str | None:
    compact = re.sub(r"\s+", "", value)
    if len(compact) > MAX_DATA_URL_CHARS:
        return None
    m = _DATA_IMAGE_RE.fullmatch(compact)
    if m is None:
        return None
    try:
        base64.b64decode(m.group(2), validate=True)
    except (binascii.Error, ValueError):
        return None
    return compact


def _attributes() -> dict[str, set[str]]:
    out: dict[str, set[str]] = {"*": set(GLOBAL_ATTRIBUTES)}
    for tag, names in TAG_ATTRIBUTES.items():
        if names:
            out[tag] = set(names)
    return out


def sanitize_html(
    raw_html: str,
    *,
    inline: Mapping[str, InlineImage] | None = None,
    signer: Signer | None = None,
    links: bool = True,
) -> Sanitized:
    """Return the safe form of one HTML body. See the module text for the rules.

    inline maps a Content-ID in compare form (clean_cid) to an inline image part.
    signer gets a remote image address in normal form and returns the signed proxy URL, or None.
    links=False removes each link address. The link text stays.
    Raise HtmlTooComplex when the document has too many levels or too many start tags.
    """
    if not isinstance(raw_html, str):
        raw_html = ""
    truncated = len(raw_html) > MAX_HTML_CHARS
    raw_html = raw_html[:MAX_HTML_CHARS].replace("\x00", "")
    check_complexity(raw_html)
    images = dict(inline or {})
    counts = {"blocked": 0, "proxied": 0}

    def image_source(value: str) -> str | None:
        value = value.strip()
        m = _SCHEME_RE.match(value)
        scheme = m.group(1).lower() if m else ""
        if scheme == "cid":
            part = images.get(clean_cid(value[4:]))
            if part is None or part.media_type not in RASTER_TYPES or len(part.data) > MAX_INLINE_IMAGE_BYTES:
                return None
            return f"data:{part.media_type};base64," + base64.b64encode(part.data).decode("ascii")
        if scheme == "data":
            return _data_image(value)
        if scheme in ("http", "https"):
            target = image_target(value)
            signed = signer(target) if signer is not None and target is not None else None
            if signed:
                counts["proxied"] += 1
                return signed
            counts["blocked"] += 1
        return None

    def attribute_filter(tag: str, name: str, value: str) -> str | None:
        if name == "href":
            return link_target(value) if tag == "a" and links else None
        if name == "src":
            return image_source(value) if tag == "img" else None
        if name == "style":
            return safe_style(value)
        if name in ("width", "height", "border", "hspace", "vspace", "cellpadding", "cellspacing", "size"):
            return value.strip() if _SIZE_RE.fullmatch(value.strip()) else None
        if len(value) > 1000:
            return None
        return value

    html = nh3.clean(
        raw_html,
        tags=set(ALLOWED_TAGS),
        clean_content_tags=set(REMOVED_WITH_CONTENT),
        attributes=_attributes(),
        attribute_filter=attribute_filter,
        strip_comments=True,
        link_rel=LINK_REL,
        url_schemes={"http", "https", "mailto", "cid", "data"},
        set_tag_attribute_values={"a": {"target": "_blank"}},
        filter_style_properties=set(STYLE_PROPERTIES),
        generic_attribute_prefixes=None,
    )
    return Sanitized(
        html=html,
        css=extract_css(raw_html),
        blocked_images=counts["blocked"],
        proxied_images=counts["proxied"],
        truncated=truncated,
    )
